"""Bounded, explainable mesh and UV quality measurements."""

from array import array
from bisect import bisect_left
import hashlib
import math

import bmesh
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from .mesh_health import analyze_mesh_health
from .uv_utils import _get_uv_islands


FORMULA_VERSION = "mesh-quality-v1"
UV_RASTER_METHOD = "deterministic triangle-center raster sampling"
COMPARISON_METHOD = "bidirectional deterministic area-stratified surface samples"
MAX_COMPARISON_FACES = 250_000

SCORE_PROFILES = {
    "CLOSED_ASSET": {
        "label": "Closed Asset",
        "weights": {"topology": 0.4, "shape": 0.3, "uv": 0.3},
        "limits": {
            "boundary_edge_rate": 0.0,
            "non_manifold_edge_rate": 0.0,
            "non_manifold_vertex_rate": 0.0,
            "loose_edge_rate": 0.0,
            "degenerate_face_rate": 0.001,
            "loose_vertex_rate": 0.001,
            "zero_length_edge_rate": 0.0,
            "duplicate_face_rate": 0.0,
            "mean_face_aspect_ratio": 8.0,
            "mean_face_skewness": 0.35,
            "quad_irregularity": 0.35,
            "degenerate_uv_face_rate": 0.001,
            "flipped_uv_face_rate": 0.001,
            "out_of_bounds_uv_face_rate": 0.0,
            "sampled_uv_overlap_rate": 0.005,
        },
    },
    "OPEN_SURFACE": {
        "label": "Open Surface",
        "weights": {"topology": 0.4, "shape": 0.3, "uv": 0.3},
        "limits": {
            "boundary_edge_rate": 0.15,
            "non_manifold_edge_rate": 0.0,
            "non_manifold_vertex_rate": 0.0,
            "loose_edge_rate": 0.0,
            "degenerate_face_rate": 0.001,
            "loose_vertex_rate": 0.001,
            "zero_length_edge_rate": 0.0,
            "duplicate_face_rate": 0.0,
            "mean_face_aspect_ratio": 10.0,
            "mean_face_skewness": 0.4,
            "quad_irregularity": 0.4,
            "degenerate_uv_face_rate": 0.001,
            "flipped_uv_face_rate": 0.001,
            "out_of_bounds_uv_face_rate": 0.0,
            "sampled_uv_overlap_rate": 0.005,
        },
    },
}


def mesh_signature(obj):
    """Hash topology, positions, active UVs, and world transform for cache checks."""
    mesh = getattr(obj, "data", None)
    if mesh is None:
        return ""
    digest = hashlib.blake2b(digest_size=16)
    digest.update((str(len(mesh.vertices)) + ":" + str(len(mesh.edges)) + ":" + str(len(mesh.polygons))).encode())

    coords = array("f", [0.0]) * (len(mesh.vertices) * 3)
    if coords:
        mesh.vertices.foreach_get("co", coords)
        digest.update(coords.tobytes())

    edge_data = array("i", [0]) * (len(mesh.edges) * 2)
    if edge_data:
        mesh.edges.foreach_get("vertices", edge_data)
        digest.update(edge_data.tobytes())

    loop_indices = array("i", [0]) * len(mesh.loops)
    if loop_indices:
        mesh.loops.foreach_get("vertex_index", loop_indices)
        digest.update(loop_indices.tobytes())

    if len(mesh.polygons):
        polygon_starts = array("i", [0]) * len(mesh.polygons)
        polygon_sizes = array("i", [0]) * len(mesh.polygons)
        mesh.polygons.foreach_get("loop_start", polygon_starts)
        mesh.polygons.foreach_get("loop_total", polygon_sizes)
        digest.update(polygon_starts.tobytes())
        digest.update(polygon_sizes.tobytes())

    active_uv = mesh.uv_layers.active if mesh.uv_layers else None
    digest.update((active_uv.name if active_uv else "<no-active-uv>").encode("utf-8", errors="replace"))
    if active_uv is not None and len(active_uv.data):
        uv_values = array("f", [0.0]) * (len(active_uv.data) * 2)
        active_uv.data.foreach_get("uv", uv_values)
        digest.update(uv_values.tobytes())

    try:
        digest.update(array("f", [float(value) for row in obj.matrix_world for value in row]).tobytes())
    except (AttributeError, TypeError, ValueError):
        pass

    for modifier in getattr(obj, "modifiers", ()):
        digest.update(f"{modifier.name}:{modifier.type}:{modifier.show_viewport}:{modifier.show_render}".encode("utf-8", errors="replace"))
        try:
            properties = modifier.bl_rna.properties
        except AttributeError:
            continue
        for property_def in properties:
            identifier = property_def.identifier
            if identifier in {"rna_type", "name", "type"}:
                continue
            try:
                value = getattr(modifier, identifier)
                if value is None:
                    stable_value = "None"
                elif isinstance(value, (bool, int, float, str)):
                    stable_value = repr(value)
                elif hasattr(value, "bl_rna") and hasattr(value, "name"):
                    stable_value = f"{value.bl_rna.identifier}:{value.name}"
                elif hasattr(value, "__iter__") and not isinstance(value, (bytes, bytearray)):
                    value_length = len(value)
                    stable_value = (
                        repr(tuple(value)) if value_length <= 64
                        else f"collection:{value_length}"
                    )
                else:
                    continue
                digest.update(f"{identifier}={stable_value}".encode("utf-8", errors="replace"))
            except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
                continue
    return digest.hexdigest()


def _finite_stats(values):
    clean = sorted(float(value) for value in values if math.isfinite(float(value)))
    if not clean:
        return {"count": 0, "mean": None, "median": None, "p95": None, "max": None}
    p95_index = min(len(clean) - 1, int(math.ceil(0.95 * len(clean))) - 1)
    middle = len(clean) // 2
    median = clean[middle] if len(clean) % 2 else (clean[middle - 1] + clean[middle]) * 0.5
    return {
        "count": len(clean),
        "mean": sum(clean) / len(clean),
        "median": median,
        "p95": clean[p95_index],
        "max": clean[-1],
    }


def _face_angles(points):
    angles = []
    for index, point in enumerate(points):
        previous = points[index - 1] - point
        following = points[(index + 1) % len(points)] - point
        if previous.length_squared <= 1e-24 or following.length_squared <= 1e-24:
            continue
        cosine = max(-1.0, min(1.0, previous.normalized().dot(following.normalized())))
        angles.append(math.degrees(math.acos(cosine)))
    return angles


def _geometry_metrics(mesh):
    vertices = mesh.vertices
    vertex_valence = [0] * len(vertices)
    for edge in mesh.edges:
        first, second = edge.vertices
        vertex_valence[first] += 1
        vertex_valence[second] += 1

    face_sizes = [len(poly.vertices) for poly in mesh.polygons]
    triangles = sum(1 for size in face_sizes if size == 3)
    quads = sum(1 for size in face_sizes if size == 4)
    ngons = sum(1 for size in face_sizes if size > 4)
    face_aspects = []
    face_skewness = []
    quad_regularity = []
    zero_edge_faces = 0

    for polygon in mesh.polygons:
        indices = list(polygon.vertices)
        if len(indices) < 3:
            continue
        points = [vertices[index].co for index in indices]
        edge_lengths = [
            (points[(index + 1) % len(points)] - point).length
            for index, point in enumerate(points)
        ]
        positive_edges = [value for value in edge_lengths if value > 1e-12]
        if len(positive_edges) != len(edge_lengths):
            zero_edge_faces += 1
        if positive_edges:
            face_aspects.append(max(positive_edges) / min(positive_edges))

        angles = _face_angles(points)
        if angles:
            ideal_angle = (len(indices) - 2) * 180.0 / len(indices)
            normalization = max(1.0, min(ideal_angle, 180.0 - ideal_angle))
            face_skewness.append(
                sum(abs(angle - ideal_angle) / normalization for angle in angles) / len(angles)
            )

        if len(indices) == 4 and positive_edges:
            edge_mean = sum(positive_edges) / len(positive_edges)
            edge_variance = sum((value - edge_mean) ** 2 for value in positive_edges) / len(positive_edges)
            edge_cv = math.sqrt(edge_variance) / max(edge_mean, 1e-12)
            angle_error = (
                sum(abs(angle - 90.0) / 90.0 for angle in angles) / len(angles)
                if angles else 1.0
            )
            regularity = 1.0 - 0.5 * min(1.0, edge_cv) - 0.5 * min(1.0, angle_error)
            quad_regularity.append(max(0.0, min(1.0, regularity)))

    valence_counts = {}
    for value in vertex_valence:
        key = str(value)
        valence_counts[key] = valence_counts.get(key, 0) + 1

    return {
        "face_types": {
            "triangles": triangles,
            "quads": quads,
            "n_gons": ngons,
            "other": len(face_sizes) - triangles - quads - ngons,
            "triangle_equivalent_count": sum(max(0, size - 2) for size in face_sizes),
        },
        "vertex_valence": {
            "counts": valence_counts,
            "mean": sum(vertex_valence) / len(vertex_valence) if vertex_valence else 0.0,
            "valence_4_percent": (
                100.0 * sum(1 for value in vertex_valence if value == 4) / len(vertex_valence)
                if vertex_valence else 0.0
            ),
        },
        "face_aspect_ratio": _finite_stats(face_aspects),
        "face_skewness": _finite_stats(face_skewness),
        "quad_regularity": {
            "mean": sum(quad_regularity) / len(quad_regularity) if quad_regularity else None,
            "quad_count": len(quad_regularity),
            "formula": "1 - 0.5*min(1, edge-length coefficient of variation) - 0.5*min(1, mean angle deviation / 90 degrees)",
        },
        "faces_with_zero_length_edges": zero_edge_faces,
        "units": "local mesh units; dimensionless ratios",
    }


def _triangle_uv_area(a, b, c):
    return 0.5 * ((b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1]))


def _point_in_triangle(u, v, a, b, c, epsilon=1e-8):
    denominator = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
    if abs(denominator) <= 1e-15:
        return False
    wa = ((b[1] - c[1]) * (u - c[0]) + (c[0] - b[0]) * (v - c[1])) / denominator
    wb = ((c[1] - a[1]) * (u - c[0]) + (a[0] - c[0]) * (v - c[1])) / denominator
    wc = 1.0 - wa - wb
    return wa > epsilon and wb > epsilon and wc > epsilon


def _sample_uv_overlap(mesh, uv_layer_data, sample_limit):
    triangles = mesh.loop_triangles
    triangle_count = len(triangles)
    if not triangle_count:
        return {"status": "omitted", "reason": "No tessellated faces."}
    sample_limit = max(256, int(sample_limit))
    triangle_step = max(1, int(math.ceil(triangle_count / sample_limit)))
    sampled_count = int(math.ceil(triangle_count / triangle_step))
    resolution = min(512, max(32, int(math.sqrt(sample_limit))))
    cell_count = resolution * resolution
    owners = array("i", [-1]) * cell_count
    overlap_cells = set()
    work_limit = max(250_000, sample_limit * 32)
    tested_cells = 0

    for triangle_index in range(0, triangle_count, triangle_step):
        triangle = triangles[triangle_index]
        loop_ids = tuple(int(index) for index in triangle.loops)
        points = [
            (float(uv_layer_data[index].uv.x), float(uv_layer_data[index].uv.y))
            for index in loop_ids
        ]
        min_x = max(0, int(math.floor(min(point[0] for point in points) * resolution)))
        max_x = min(resolution - 1, int(math.floor(max(point[0] for point in points) * resolution)))
        min_y = max(0, int(math.floor(min(point[1] for point in points) * resolution)))
        max_y = min(resolution - 1, int(math.floor(max(point[1] for point in points) * resolution)))
        if min_x > max_x or min_y > max_y:
            continue
        tested_cells += (max_x - min_x + 1) * (max_y - min_y + 1)
        if tested_cells > work_limit:
            return {
                "status": "omitted",
                "reason": f"Raster work exceeded the {work_limit:,} cell-check budget.",
                "triangle_count": triangle_count,
                "triangles_sampled": sampled_count,
                "resolution": resolution,
            }

        triangle_owner = int(triangle_index)
        for y in range(min_y, max_y + 1):
            v = (y + 0.5) / resolution
            row = y * resolution
            for x in range(min_x, max_x + 1):
                u = (x + 0.5) / resolution
                if not _point_in_triangle(u, v, points[0], points[1], points[2]):
                    continue
                cell = row + x
                owner = owners[cell]
                if owner == -1:
                    owners[cell] = triangle_owner
                elif owner != triangle_owner:
                    overlap_cells.add(cell)

    occupied = sum(1 for owner in owners if owner >= 0)
    return {
        "status": "sampled",
        "method": UV_RASTER_METHOD,
        "resolution": resolution,
        "triangle_count": triangle_count,
        "triangles_sampled": sampled_count,
        "complete_triangle_set": sampled_count == triangle_count,
        "tested_cell_candidates": tested_cells,
        "covered_cells": occupied,
        "overlap_cells": len(overlap_cells),
        "coverage_percent": 100.0 * occupied / cell_count,
        "overlap_percent_of_covered_cells": 100.0 * len(overlap_cells) / max(1, occupied),
        "note": "Raster sampling can miss small or thin overlaps; it is not an exact polygon-intersection test.",
    }


def _uv_island_aabb_margin(bm, uv_layer, sample_limit, texel_resolution):
    islands = _get_uv_islands(bm, uv_layer)
    boxes = []
    for faces in islands:
        coords = [tuple(float(value) for value in loop[uv_layer].uv) for face in faces for loop in face.loops]
        if coords:
            boxes.append((
                min(item[0] for item in coords), min(item[1] for item in coords),
                max(item[0] for item in coords), max(item[1] for item in coords),
            ))
    if len(boxes) < 2:
        return {
            "status": "not_applicable",
            "island_count": len(boxes),
            "minimum_aabb_gap_uv": None,
            "minimum_aabb_gap_texels": None,
        }

    max_boxes = max(64, min(1200, int(sample_limit) // 4))
    if len(boxes) > max_boxes:
        return {
            "status": "omitted",
            "island_count": len(boxes),
            "limit": max_boxes,
            "reason": "Island AABB comparison exceeded its bounded pairwise limit.",
        }

    minimum_gap = float("inf")
    for first_index, first in enumerate(boxes):
        for second in boxes[first_index + 1:]:
            dx = max(0.0, first[0] - second[2], second[0] - first[2])
            dy = max(0.0, first[1] - second[3], second[1] - first[3])
            gap = math.hypot(dx, dy)
            if gap < minimum_gap:
                minimum_gap = gap
                if minimum_gap <= 0.0:
                    break
        if minimum_gap <= 0.0:
            break

    return {
        "status": "sampled",
        "method": "minimum distance between island axis-aligned bounding boxes; lower bound, not exact seam margin",
        "island_count": len(islands),
        "islands_compared": len(boxes),
        "minimum_aabb_gap_uv": minimum_gap,
        "minimum_aabb_gap_texels": minimum_gap * max(1, int(texel_resolution)),
        "texel_resolution": int(texel_resolution),
    }


def _uv_metrics(mesh, sample_limit, texel_resolution):
    active_uv = mesh.uv_layers.active if mesh.uv_layers else None
    if active_uv is None:
        return {"status": "unavailable", "reason": "No active UV map."}, []

    mesh.calc_loop_triangles()
    face_uv_areas = [0.0] * len(mesh.polygons)
    face_uv_signed_areas = [0.0] * len(mesh.polygons)
    for triangle in mesh.loop_triangles:
        loop_ids = tuple(int(index) for index in triangle.loops)
        points = [
            (float(active_uv.data[index].uv.x), float(active_uv.data[index].uv.y))
            for index in loop_ids
        ]
        signed = _triangle_uv_area(points[0], points[1], points[2])
        polygon_index = int(triangle.polygon_index)
        face_uv_areas[polygon_index] += abs(signed)
        face_uv_signed_areas[polygon_index] += signed

    face_count = len(mesh.polygons)
    area_epsilon = 1e-12
    degenerate_uv_faces = 0
    flipped_uv_faces = 0
    out_of_bounds_faces = 0
    face_area_ratios = []
    for index, polygon in enumerate(mesh.polygons):
        uv_area = face_uv_areas[index]
        if uv_area <= area_epsilon or polygon.area <= area_epsilon:
            degenerate_uv_faces += 1
        else:
            face_area_ratios.append(uv_area / float(polygon.area))
        if face_uv_signed_areas[index] < -area_epsilon:
            flipped_uv_faces += 1
        if any(
            float(active_uv.data[loop_index].uv.x) < 0.0
            or float(active_uv.data[loop_index].uv.x) > 1.0
            or float(active_uv.data[loop_index].uv.y) < 0.0
            or float(active_uv.data[loop_index].uv.y) > 1.0
            for loop_index in polygon.loop_indices
        ):
            out_of_bounds_faces += 1

    stretch_values = []
    if face_area_ratios:
        reference_ratio = math.exp(sum(math.log(max(value, 1e-30)) for value in face_area_ratios) / len(face_area_ratios))
        for ratio in face_area_ratios:
            stretch_values.append(abs(math.log(max(ratio, 1e-30) / reference_ratio)))

    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.faces.ensure_lookup_table()
        bm.faces.index_update()
        bm_uv_layer = bm.loops.layers.uv.active
        island_count = 0
        densities = []
        total_uv_area = 0.0
        if bm_uv_layer is not None:
            islands = _get_uv_islands(bm, bm_uv_layer)
            island_count = len(islands)
            for faces in islands:
                area_3d = sum(float(face.calc_area()) for face in faces)
                area_uv = sum(
                    face_uv_areas[int(face.index)]
                    for face in faces
                    if 0 <= int(face.index) < len(face_uv_areas)
                )
                total_uv_area += area_uv
                if area_3d > area_epsilon:
                    densities.append(math.sqrt(max(0.0, area_uv / area_3d)))
            margin = _uv_island_aabb_margin(bm, bm_uv_layer, sample_limit, texel_resolution)
        else:
            margin = {"status": "unavailable", "reason": "BMesh has no active UV layer."}
    finally:
        bm.free()

    raster = _sample_uv_overlap(mesh, active_uv.data, sample_limit)
    uv_area_total = sum(face_uv_areas)
    return {
        "status": "available",
        "active_uv_map": active_uv.name,
        "units": {
            "stretch": "absolute log ratio relative to the geometric mean face area ratio",
            "density": "sqrt(UV area / local 3D area), in UV units per local mesh unit",
            "coverage": "sampled percent of the 0-1 UV tile; UDIM tiles are not combined",
            "margin": "UV units and texels at the configured reference resolution",
        },
        "island_count": island_count,
        "summed_uv_area": uv_area_total,
        "summed_uv_area_percent_capped": min(100.0, uv_area_total * 100.0),
        "average_stretch": _finite_stats(stretch_values),
        "density": {
            "mean": sum(densities) / len(densities) if densities else None,
            "min": min(densities) if densities else None,
            "max": max(densities) if densities else None,
            "islands_measured": len(densities),
        },
        "degenerate_faces": degenerate_uv_faces,
        "inverted_faces": flipped_uv_faces,
        "out_of_bounds_faces": out_of_bounds_faces,
        "island_margin": margin,
        "overlap_sampling": raster,
        "sample_limit": int(sample_limit),
        "overlap_method": UV_RASTER_METHOD,
        "note": "Stretch and texel density follow the add-on's existing area-ratio convention. Overlap, coverage, and island margin are bounded approximations.",
    }, face_area_ratios


def _radical_inverse(index, base):
    value = 0.0
    factor = 1.0 / base
    while index:
        value += (index % base) * factor
        index //= base
        factor /= base
    return value


def _surface_snapshot(obj, depsgraph, face_limit=MAX_COMPARISON_FACES):
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        if len(mesh.polygons) > face_limit:
            raise ValueError(
                f"'{obj.name}' has {len(mesh.polygons):,} evaluated faces; limit is {face_limit:,}."
            )
        mesh.calc_loop_triangles()
        matrix = evaluated.matrix_world
        world_vertices = [matrix @ vertex.co for vertex in mesh.vertices]
        triangles = [tuple(int(index) for index in triangle.vertices) for triangle in mesh.loop_triangles]
        cumulative = []
        total_area = 0.0
        for first, second, third in triangles:
            area = (world_vertices[second] - world_vertices[first]).cross(
                world_vertices[third] - world_vertices[first]
            ).length * 0.5
            total_area += area
            cumulative.append(total_area)
        if not triangles or total_area <= 1e-15:
            raise ValueError(f"'{obj.name}' has no valid evaluated surface triangles.")
        tree = BVHTree.FromPolygons(world_vertices, triangles, all_triangles=True)
        if tree is None:
            raise ValueError(f"Could not build a BVH for '{obj.name}'.")
        return {
            "tree": tree,
            "vertices": world_vertices,
            "triangles": triangles,
            "cumulative_area": cumulative,
            "total_area": total_area,
        }
    finally:
        evaluated.to_mesh_clear()


def _sample_surface(snapshot, sample_count):
    cumulative = snapshot["cumulative_area"]
    triangles = snapshot["triangles"]
    vertices = snapshot["vertices"]
    total_area = snapshot["total_area"]
    samples = []
    for sample_index in range(max(1, int(sample_count))):
        target_area = (sample_index + 0.5) * total_area / sample_count
        triangle_index = min(len(triangles) - 1, bisect_left(cumulative, target_area))
        first, second, third = triangles[triangle_index]
        a, b, c = vertices[first], vertices[second], vertices[third]
        root = math.sqrt(_radical_inverse(sample_index + 1, 2))
        offset = _radical_inverse(sample_index + 1, 3)
        samples.append(a * (1.0 - root) + b * (root * (1.0 - offset)) + c * (root * offset))
    return samples


def _distance_stats(source, target, sample_count):
    distances = []
    for point in _sample_surface(source, sample_count):
        nearest = target["tree"].find_nearest(point)
        if nearest is None or nearest[3] is None:
            raise RuntimeError("BVH nearest-point query returned no result.")
        distances.append(float(nearest[3]))
    return {
        "sample_count": len(distances),
        "mean": sum(distances) / len(distances),
        "rmse": math.sqrt(sum(value * value for value in distances) / len(distances)),
        "maximum_sampled": max(distances),
    }, distances


def _compare_surfaces(obj, reference_obj, depsgraph, sample_limit):
    if reference_obj is None:
        return {"status": "not_requested", "method": COMPARISON_METHOD}
    if getattr(reference_obj, "type", None) != "MESH":
        return {"status": "unavailable", "reason": "Reference object is not a mesh."}
    if len(obj.data.polygons) > MAX_COMPARISON_FACES:
        return {
            "status": "unavailable",
            "reason": f"Source has more than the {MAX_COMPARISON_FACES:,} face comparison limit.",
        }
    if len(reference_obj.data.polygons) > MAX_COMPARISON_FACES:
        return {
            "status": "unavailable",
            "reason": f"Reference has more than the {MAX_COMPARISON_FACES:,} face comparison limit.",
        }
    try:
        first = _surface_snapshot(obj, depsgraph)
        second = _surface_snapshot(reference_obj, depsgraph)
        sample_count = max(256, min(int(sample_limit), 200_000))
        first_to_second, distances_a = _distance_stats(first, second, sample_count)
        second_to_first, distances_b = _distance_stats(second, first, sample_count)
        combined = distances_a + distances_b
        return {
            "status": "sampled",
            "method": COMPARISON_METHOD,
            "reference_object": reference_obj.name,
            "reference_mesh_signature": mesh_signature(reference_obj),
            "units": "world-space Blender units",
            "sample_limit_per_direction": sample_count,
            "source_to_reference": first_to_second,
            "reference_to_source": second_to_first,
            "bidirectional": {
                "mean": sum(combined) / len(combined),
                "rmse": math.sqrt(sum(value * value for value in combined) / len(combined)),
                "maximum_sampled": max(combined),
            },
            "note": "These deterministic surface samples are approximations. maximum_sampled is not an exact Hausdorff distance.",
        }
    except Exception as exc:
        return {
            "status": "unavailable",
            "reference_object": reference_obj.name,
            "method": COMPARISON_METHOD,
            "reason": str(exc),
        }


def compare_mesh_surfaces(context, source_obj, reference_obj, sample_limit=512):
    """Compare evaluated surfaces with bounded deterministic samples in both directions."""
    return _compare_surfaces(
        source_obj,
        reference_obj,
        context.evaluated_depsgraph_get(),
        sample_limit,
    )


def _profile_score(report, profile):
    if profile not in SCORE_PROFILES:
        return {"profile": "NONE", "overall": None, "category_scores": {}, "targets": {}, "formula_version": FORMULA_VERSION}

    settings = SCORE_PROFILES[profile]
    limits = settings["limits"]
    topology = report["topology"]
    shape = report["geometry"]
    uv = report["uv"]
    face_count = max(1, report["counts"]["faces"])
    edge_count = max(1, report["counts"]["edges"])
    vertex_count = max(1, report["counts"]["vertices"])
    uv_available = uv.get("status") == "available"

    values = {
        "boundary_edge_rate": topology["boundary_edges"] / edge_count,
        "non_manifold_edge_rate": topology["non_manifold_edges"] / edge_count,
        "non_manifold_vertex_rate": topology["non_manifold_vertices"] / vertex_count,
        "loose_edge_rate": topology["loose_edges"] / edge_count,
        "degenerate_face_rate": topology["degenerate_faces"] / face_count,
        "loose_vertex_rate": topology["loose_vertices"] / vertex_count,
        "zero_length_edge_rate": topology["zero_length_edges"] / edge_count,
        "duplicate_face_rate": topology["duplicate_faces"] / face_count,
        "mean_face_aspect_ratio": shape["face_aspect_ratio"]["mean"] or 0.0,
        "mean_face_skewness": shape["face_skewness"]["mean"] or 0.0,
    }
    quad_regularity = shape["quad_regularity"].get("mean")
    if quad_regularity is not None:
        values["quad_irregularity"] = 1.0 - float(quad_regularity)
    if uv_available:
        raster = uv.get("overlap_sampling", {})
        values.update({
            "degenerate_uv_face_rate": uv["degenerate_faces"] / face_count,
            "flipped_uv_face_rate": uv["inverted_faces"] / face_count,
            "out_of_bounds_uv_face_rate": uv["out_of_bounds_faces"] / face_count,
            "sampled_uv_overlap_rate": (
                raster.get("overlap_percent_of_covered_cells", 100.0) / 100.0
                if raster.get("status") == "sampled" else 1.0
            ),
        })

    def score_for(key):
        value = values[key]
        limit = float(limits[key])
        if limit <= 0.0:
            return 100.0 if value <= 0.0 else 0.0
        baseline = 1.0 if key == "mean_face_aspect_ratio" else 0.0
        if value <= baseline:
            return 100.0
        return max(0.0, 100.0 * (1.0 - min(1.0, (value - baseline) / max(limit - baseline, 1e-12))))

    category_inputs = {
        "topology": (
            "boundary_edge_rate", "non_manifold_edge_rate", "non_manifold_vertex_rate",
            "loose_edge_rate", "degenerate_face_rate", "loose_vertex_rate",
            "zero_length_edge_rate", "duplicate_face_rate",
        ),
        "shape": ("mean_face_aspect_ratio", "mean_face_skewness"),
    }
    if "quad_irregularity" in values:
        category_inputs["shape"] += ("quad_irregularity",)
    uv_overlap_complete = (
        uv_available
        and uv.get("overlap_sampling", {}).get("status") == "sampled"
        and uv.get("overlap_sampling", {}).get("complete_triangle_set", False)
    )
    if uv_available:
        category_inputs["uv"] = (
            "degenerate_uv_face_rate", "flipped_uv_face_rate",
            "out_of_bounds_uv_face_rate",
        )
        if uv_overlap_complete:
            category_inputs["uv"] += ("sampled_uv_overlap_rate",)

    category_scores = {}
    score_terms = {}
    for category, keys in category_inputs.items():
        terms = {key: score_for(key) for key in keys}
        score_terms[category] = terms
        category_scores[category] = sum(terms.values()) / len(terms)

    if uv_available and uv_overlap_complete:
        weights = settings["weights"]
        overall = sum(category_scores[key] * weights[key] for key in weights) / sum(weights.values())
    else:
        overall = None
    return {
        "profile": profile,
        "profile_label": settings["label"],
        "overall": overall,
        "category_scores": category_scores,
        "term_scores": score_terms,
        "targets": limits,
        "weights": settings["weights"],
        "formula_version": FORMULA_VERSION,
        "note": "Heuristic profile score. Review raw metrics and targets; it is not a calibrated probability or universal quality grade.",
        "overall_unavailable_reason": (
            "UV overlap sampling did not complete; overall score requires all three categories."
            if uv_available and not uv_overlap_complete else
            "An active UV map and completed overlap sampling are required for an overall score."
            if not uv_available else ""
        ),
    }


def analyze_mesh_quality(context, obj, *, reference_obj=None, sample_limit=20000, texel_resolution=1024, profile="NONE"):
    if obj is None or getattr(obj, "type", None) != "MESH":
        raise ValueError("Select a mesh object to analyze.")
    mesh = obj.data
    mesh.calc_loop_triangles()
    geometry = _geometry_metrics(mesh)
    health = analyze_mesh_health(obj, detailed=True, check_intersections=False)
    health_data = {
        "status": health.status,
        "boundary_edges": int(health.boundary_edges),
        "non_manifold_edges": int(health.non_manifold_edges),
        "non_manifold_vertices": int(health.non_manifold_vertices),
        "loose_vertices": int(health.loose_vertices),
        "loose_edges": int(health.loose_edges),
        "degenerate_faces": int(health.degenerate_faces),
        "duplicate_faces": int(health.duplicate_faces),
        "zero_length_edges": int(health.zero_length_edges),
        "inconsistent_normal_edges": int(health.inconsistent_normal_edges),
        "components": int(health.component_count),
        "small_components": int(health.small_components),
        "self_intersections": "not analyzed; run the separate bounded mesh diagnosis for this check",
    }
    uv, _area_ratios = _uv_metrics(mesh, sample_limit, texel_resolution)
    comparison = _compare_surfaces(
        obj,
        reference_obj,
        context.evaluated_depsgraph_get(),
        sample_limit,
    )
    report = {
        "schema_version": 1,
        "formula_version": FORMULA_VERSION,
        "object": obj.name,
        "mesh_signature": mesh_signature(obj),
        "geometry_scope": "base mesh data; modifiers are included in the signature but not applied to these counts",
        "counts": {
            "vertices": len(mesh.vertices),
            "edges": len(mesh.edges),
            "faces": len(mesh.polygons),
            "loops": len(mesh.loops),
        },
        "topology": health_data,
        "geometry": geometry,
        "uv": uv,
        "comparison": comparison,
        "sampling": {
            "sample_limit": int(sample_limit),
            "texel_resolution": int(texel_resolution),
            "deterministic_seed": "fixed low-discrepancy sequence; no random state",
            "omitted_metrics": [],
        },
    }
    if uv.get("status") != "available":
        report["sampling"]["omitted_metrics"].append({"metric": "UV metrics", "reason": uv.get("reason", "Unavailable")})
    elif uv.get("overlap_sampling", {}).get("status") == "omitted":
        report["sampling"]["omitted_metrics"].append({
            "metric": "UV overlap and sampled coverage",
            "reason": uv["overlap_sampling"].get("reason", "Sampling limit exceeded."),
        })
    elif not uv.get("overlap_sampling", {}).get("complete_triangle_set", True):
        report["sampling"]["omitted_metrics"].append({
            "metric": "UV overlap triangle coverage",
            "reason": "Only a deterministic subset of loop triangles was rasterized.",
        })
    if uv.get("island_margin", {}).get("status") == "omitted":
        report["sampling"]["omitted_metrics"].append({
            "metric": "UV island AABB margin",
            "reason": uv["island_margin"].get("reason", "The island count exceeded the comparison limit."),
        })
    if comparison.get("status") == "unavailable":
        report["sampling"]["omitted_metrics"].append({
            "metric": "Reference surface distance",
            "reason": comparison.get("reason", "Comparison could not be completed."),
        })
    report["score"] = _profile_score(report, profile)
    return report


def format_quality_summary(report):
    counts = report.get("counts", {})
    topology = report.get("topology", {})
    uv = report.get("uv", {})
    score = report.get("score", {})
    summary = (
        f"{report.get('object', 'Mesh')}: {counts.get('vertices', 0):,} verts, "
        f"{counts.get('faces', 0):,} faces; {topology.get('status', 'UNKNOWN')} topology"
    )
    if uv.get("status") == "available":
        summary += f"; {uv.get('island_count', 0):,} UV islands"
    if score.get("overall") is not None:
        summary += f"; profile score {score['overall']:.1f}/100"
    return summary
