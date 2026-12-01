"""Deterministic geometric descriptors and heuristic multi-label suggestions."""

from array import array
from collections import OrderedDict
import copy
import math

from . import mesh_health
from .mesh_quality import mesh_signature


FORMULA_VERSION = "geometry-classification-v1"
MAX_FACE_SAMPLES = 50_000
MAX_EDGE_SAMPLES = 50_000
MAX_VERTEX_SAMPLES = 5_000
MAX_LOOP_EDGE_SCAN = 1_000_000
CACHE_LIMIT = 32
NORMAL_BIN_CAPACITY = 125  # 5 quantized values on each world-space axis.

LABELS = (
    "ORGANIC",
    "HARD_SURFACE",
    "ARCHITECTURE",
    "TERRAIN",
    "VEGETATION",
    "THIN_SURFACE",
    "MIXED_GEOMETRY",
    "SCAN_PHOTOGRAMMETRY",
    "UNKNOWN",
)

_CACHE = OrderedDict()


def _clamp01(value):
    return max(0.0, min(1.0, float(value)))


def _indices(count, limit):
    count = int(count)
    if count <= 0:
        return []
    step = max(1, int(math.ceil(count / max(1, int(limit)))))
    return list(range(0, count, step))


def _stats(values):
    values = [float(value) for value in values if math.isfinite(float(value))]
    if not values:
        return {"count": 0, "mean": 0.0, "cv": 0.0}
    mean = sum(values) / len(values)
    variance = sum((value - mean) ** 2 for value in values) / len(values)
    return {
        "count": len(values),
        "mean": mean,
        "cv": math.sqrt(variance) / max(abs(mean), 1e-12),
    }


def _entropy_ratio(counts):
    total = sum(counts.values())
    if total <= 1:
        return 0.0
    entropy = -sum(
        (count / total) * math.log(count / total)
        for count in counts.values()
        if count > 0
    )
    return _clamp01(entropy / math.log(NORMAL_BIN_CAPACITY))


def _mesh_dimensions(obj):
    try:
        dimensions = sorted(abs(float(value)) for value in obj.dimensions)
    except (AttributeError, ReferenceError, TypeError, ValueError):
        dimensions = [0.0, 0.0, 0.0]
    while len(dimensions) < 3:
        dimensions.insert(0, 0.0)
    major = max(dimensions[-1], 1e-12)
    return {
        "axes": dimensions,
        "flatness_ratio": dimensions[0] / major,
        "elongation_ratio": dimensions[1] / major,
        "world_space": True,
    }


def _sample_vertex_positions(obj):
    mesh = obj.data
    sample_indices = _indices(len(mesh.vertices), MAX_VERTEX_SAMPLES)
    positions = []
    matrix = obj.matrix_world
    for index in sample_indices:
        try:
            positions.append(matrix @ mesh.vertices[index].co)
        except (ReferenceError, RuntimeError, TypeError):
            continue
    return sample_indices, positions


def _approximate_symmetry(positions, dimensions):
    if len(positions) < 8:
        return {"status": "insufficient_samples", "axes": {}, "sample_count": len(positions)}
    center = [
        (min(float(point[axis]) for point in positions) + max(float(point[axis]) for point in positions)) * 0.5
        for axis in range(3)
    ]
    diagonal = math.sqrt(sum(value * value for value in dimensions["axes"]))
    tolerance = max(1e-8, diagonal * 0.01)
    inverse_tolerance = 1.0 / tolerance
    grid = {}
    for point in positions:
        key = tuple(int(round(float(value) * inverse_tolerance)) for value in point)
        grid.setdefault(key, []).append(point)

    offsets = tuple((x, y, z) for x in (-1, 0, 1) for y in (-1, 0, 1) for z in (-1, 0, 1))
    axis_scores = {}
    for axis_index, axis_name in enumerate(("X", "Y", "Z")):
        matched = 0
        for point in positions:
            reflected = point.copy()
            reflected[axis_index] = 2.0 * center[axis_index] - reflected[axis_index]
            base_key = tuple(int(round(float(value) * inverse_tolerance)) for value in reflected)
            found = False
            for offset in offsets:
                key = tuple(base_key[index] + offset[index] for index in range(3))
                if any((candidate - reflected).length <= tolerance for candidate in grid.get(key, ())):
                    found = True
                    break
            matched += int(found)
        axis_scores[axis_name] = matched / len(positions)
    return {
        "status": "sampled",
        "axes": axis_scores,
        "sample_count": len(positions),
        "tolerance_world_units": tolerance,
        "note": "Approximate reflected-vertex occupancy; it is not a proof of symmetry.",
    }


def _sample_dihedral_features(obj, dimensions, normal_matrix):
    mesh = obj.data
    edge_count = len(mesh.edges)
    loop_count = len(mesh.loops)
    if not edge_count or not loop_count:
        return {
            "status": "unavailable",
            "sample_count": 0,
            "mean_dihedral_degrees": 0.0,
            "planar_edge_ratio": 0.0,
            "sharp_edge_ratio": 0.0,
            "curvature_proxy": 0.0,
        }
    if loop_count > MAX_LOOP_EDGE_SCAN:
        return {
            "status": "omitted",
            "reason": f"The {loop_count:,} loop edge references exceed the {MAX_LOOP_EDGE_SCAN:,} scan limit.",
            "sample_count": 0,
            "mean_dihedral_degrees": 0.0,
            "planar_edge_ratio": 0.0,
            "sharp_edge_ratio": 0.0,
            "curvature_proxy": 0.0,
        }

    sampled_edge_ids = set(_indices(edge_count, MAX_EDGE_SAMPLES))
    loop_edges = array("i", [0]) * loop_count
    mesh.loops.foreach_get("edge_index", loop_edges)
    first_normals = {}
    edge_face_counts = {}
    edge_dihedrals = {}
    for polygon in mesh.polygons:
        normal = normal_matrix @ polygon.normal if normal_matrix is not None else polygon.normal.copy()
        if normal.length_squared > 1e-24:
            normal.normalize()
        for loop_index in polygon.loop_indices:
            edge_index = int(loop_edges[loop_index])
            if edge_index not in sampled_edge_ids:
                continue
            first = first_normals.get(edge_index)
            if first is None:
                first_normals[edge_index] = (int(polygon.index), normal.copy())
                edge_face_counts[edge_index] = 1
                continue
            if first[0] == int(polygon.index) or edge_face_counts[edge_index] >= 3:
                continue
            edge_face_counts[edge_index] += 1
            if edge_face_counts[edge_index] == 2:
                cosine = max(-1.0, min(1.0, float(first[1].dot(normal))))
                edge_dihedrals[edge_index] = math.degrees(math.acos(cosine))
            else:
                edge_dihedrals.pop(edge_index, None)

    edge_lengths = []
    dihedrals = []
    curvature = []
    for edge_index, angle in edge_dihedrals.items():
        edge = mesh.edges[edge_index]
        first, second = edge.vertices
        length = (
            obj.matrix_world @ mesh.vertices[first].co
            - obj.matrix_world @ mesh.vertices[second].co
        ).length
        if length > 1e-12:
            edge_lengths.append(length)
            dihedrals.append(angle)
            curvature.append(math.radians(angle) / length)

    diagonal = max(1e-12, math.sqrt(sum(value * value for value in dimensions["axes"])))
    mean_angle = sum(dihedrals) / len(dihedrals) if dihedrals else 0.0
    edge_stats = _stats(edge_lengths)
    curvature_stats = _stats(value * diagonal for value in curvature)
    return {
        "status": "sampled",
        "sample_count": len(dihedrals),
        "edge_sample_count": len(edge_lengths),
        "mean_dihedral_degrees": mean_angle,
        "planar_edge_ratio": sum(angle <= 10.0 for angle in dihedrals) / max(1, len(dihedrals)),
        "sharp_edge_ratio": sum(angle >= 45.0 for angle in dihedrals) / max(1, len(dihedrals)),
        "edge_length_cv": edge_stats["cv"],
        "curvature_proxy": curvature_stats["mean"],
        "note": "Sampled manifold edge-normal angle divided by edge length; it is a geometric proxy, not a principal-curvature field.",
    }


def _extract_descriptors(context, obj, signature):
    mesh = obj.data
    face_count = len(mesh.polygons)
    vertex_count = len(mesh.vertices)
    edge_count = len(mesh.edges)
    health = mesh_health.analyze_mesh_health(obj, detailed=False, check_intersections=False)
    dimensions = _mesh_dimensions(obj)
    try:
        normal_matrix = obj.matrix_world.to_3x3().inverted().transposed()
    except (AttributeError, ReferenceError, RuntimeError, ValueError):
        normal_matrix = None
    try:
        linear_matrix = obj.matrix_world.to_3x3()
        area_determinant = abs(float(linear_matrix.determinant()))
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        area_determinant = None

    face_indices = _indices(face_count, MAX_FACE_SAMPLES)
    normal_bins = {}
    face_size_counts = {}
    axis_aligned = 0
    horizontal = 0
    sampled_area = 0.0
    sample_triangles = 0
    for index in face_indices:
        polygon = mesh.polygons[index]
        normal = normal_matrix @ polygon.normal if normal_matrix is not None else polygon.normal.copy()
        if normal.length_squared > 1e-24:
            normal.normalize()
        absolute = [abs(float(value)) for value in normal]
        face_axis = max(range(3), key=lambda axis: absolute[axis])
        axis_aligned += int(absolute[face_axis] >= 0.9)
        horizontal += int(absolute[2] >= 0.7)
        key = tuple(int(round(float(value) * 2.0)) for value in normal)
        normal_bins[key] = normal_bins.get(key, 0) + 1
        size = len(polygon.vertices)
        face_size_counts[size] = face_size_counts.get(size, 0) + 1
        if normal_matrix is None or area_determinant is None:
            sampled_area += float(polygon.area)
        else:
            area_scale = area_determinant * float((normal_matrix @ polygon.normal).length)
            sampled_area += float(polygon.area) * area_scale
        sample_triangles += max(0, size - 2)

    face_size_stats = _stats([
        size
        for size, count in face_size_counts.items()
        for _ in range(count)
    ])
    edge_features = _sample_dihedral_features(obj, dimensions, normal_matrix)
    vertex_sample_ids, vertex_positions = _sample_vertex_positions(obj)
    symmetry = _approximate_symmetry(vertex_positions, dimensions)
    normal_entropy = _entropy_ratio(normal_bins)
    max_axis_symmetry = max(symmetry.get("axes", {}).values(), default=0.0)
    boundary_rate = int(health.boundary_edges) / max(1, edge_count)
    non_manifold_rate = int(health.non_manifold_edges) / max(1, edge_count)
    loose_rate = (int(health.loose_edges) + int(health.loose_vertices)) / max(1, edge_count + vertex_count)
    flatness = _clamp01(dimensions["flatness_ratio"])
    axis_ratio = axis_aligned / max(1, len(face_indices))
    horizontal_ratio = horizontal / max(1, len(face_indices))
    sharp_ratio = float(edge_features.get("sharp_edge_ratio", 0.0))
    planar_ratio = float(edge_features.get("planar_edge_ratio", 0.0))
    curvature = _clamp01(float(edge_features.get("curvature_proxy", 0.0)) / 4.0)
    edge_irregularity = _clamp01(float(edge_features.get("edge_length_cv", 0.0)) / 2.0)
    component_complexity = _clamp01(math.log1p(max(0, int(health.component_count))) / math.log(33.0))
    face_size_variation = _clamp01(float(face_size_stats["cv"]) / 1.5)
    score_inputs = {
        "axis_alignment": axis_ratio,
        "horizontal_normal_share": horizontal_ratio,
        "normal_entropy": normal_entropy,
        "sharp_edge_ratio": sharp_ratio,
        "planar_edge_ratio": planar_ratio,
        "curvature_proxy_normalized": curvature,
        "edge_length_irregularity": edge_irregularity,
        "face_size_variation": face_size_variation,
        "component_complexity": component_complexity,
        "flatness": flatness,
        "boundary_edge_rate": boundary_rate,
        "non_manifold_edge_rate": non_manifold_rate,
        "loose_geometry_rate": loose_rate,
        "symmetry_max_axis": max_axis_symmetry,
    }

    descriptor_warnings = []
    if edge_features["status"] != "sampled":
        descriptor_warnings.append(edge_features.get("reason", "Local edge-curvature proxy was unavailable."))
    if len(face_indices) < face_count:
        descriptor_warnings.append("Face-normal and face-size descriptors use deterministic samples.")
    if len(vertex_sample_ids) < vertex_count:
        descriptor_warnings.append("Vertex symmetry uses deterministic samples.")
    if normal_matrix is None or area_determinant is None:
        descriptor_warnings.append("World-space face-area scaling was unavailable; sampled area uses local mesh units.")

    return {
        "object": obj.name,
        "mesh_signature": signature,
        "counts": {"vertices": vertex_count, "edges": edge_count, "faces": face_count},
        "readiness": {
            "status": health.status,
            "boundary_edges": int(health.boundary_edges),
            "non_manifold_edges": int(health.non_manifold_edges),
            "non_manifold_vertices": int(health.non_manifold_vertices),
            "degenerate_faces": int(health.degenerate_faces),
            "loose_edges": int(health.loose_edges),
            "loose_vertices": int(health.loose_vertices),
            "components": int(health.component_count),
            "small_components": int(health.small_components),
        },
        "descriptors": {
            "world_bounds": dimensions,
            "face_sampling": {"method": "evenly spaced polygon indices", "sample_count": len(face_indices), "total_count": face_count},
            "vertex_sampling": {"method": "evenly spaced vertex indices", "sample_count": len(vertex_positions), "total_count": vertex_count},
            "normal_distribution_entropy": normal_entropy,
            "axis_aligned_face_ratio": axis_ratio,
            "horizontal_normal_share": horizontal_ratio,
            "normal_bins": len(normal_bins),
            "face_size": face_size_stats,
            "sampled_surface_area_world_units_squared": sampled_area,
            "sampled_surface_area_is_extrapolated": False,
            "sampled_triangle_equivalent_count": sample_triangles,
            "edge_geometry": edge_features,
            "symmetry": symmetry,
            "score_inputs": score_inputs,
        },
        "sampling": {
            "deterministic": True,
            "limits": {
                "faces": MAX_FACE_SAMPLES,
                "edges": MAX_EDGE_SAMPLES,
                "vertices_for_symmetry": MAX_VERTEX_SAMPLES,
                "loop_references_for_dihedral": MAX_LOOP_EDGE_SCAN,
            },
            "warnings": descriptor_warnings,
        },
    }


def _label_scores(features):
    axis = features["axis_alignment"]
    horizontal = features["horizontal_normal_share"]
    entropy = features["normal_entropy"]
    sharp = features["sharp_edge_ratio"]
    planar = features["planar_edge_ratio"]
    curvature = features["curvature_proxy_normalized"]
    irregularity = features["edge_length_irregularity"]
    face_variation = features["face_size_variation"]
    component = features["component_complexity"]
    flatness = features["flatness"]
    boundary = _clamp01(features["boundary_edge_rate"] * 3.0)
    nonmanifold = _clamp01(features["non_manifold_edge_rate"] * 8.0)
    symmetry = features["symmetry_max_axis"]
    nonmanifold_signal = _clamp01(nonmanifold + boundary * 0.5 + features["loose_geometry_rate"] * 3.0)
    mixed_planar_curved = 4.0 * planar * (1.0 - planar)

    return {
        "ORGANIC": 100.0 * (
            0.30 * entropy + 0.24 * curvature + 0.20 * (1.0 - axis)
            + 0.16 * (1.0 - sharp) + 0.10 * (1.0 - symmetry)
        ),
        "HARD_SURFACE": 100.0 * (
            0.34 * sharp + 0.27 * axis + 0.20 * planar + 0.11 * symmetry + 0.08 * (1.0 - entropy)
        ),
        "ARCHITECTURE": 100.0 * (
            0.46 * axis + 0.28 * planar + 0.14 * symmetry + 0.12 * (1.0 - irregularity)
        ),
        "TERRAIN": 100.0 * (
            0.24 * horizontal + 0.22 * boundary + 0.20 * (1.0 - component)
            + 0.18 * curvature + 0.16 * (1.0 - flatness)
        ),
        "VEGETATION": 100.0 * (
            0.30 * component + 0.24 * curvature + 0.20 * (1.0 - flatness)
            + 0.16 * irregularity + 0.10 * (1.0 - axis)
        ),
        "THIN_SURFACE": 100.0 * (0.72 * (1.0 - flatness) + 0.28 * boundary),
        "MIXED_GEOMETRY": 100.0 * (
            0.28 * entropy + 0.24 * mixed_planar_curved + 0.20 * component
            + 0.16 * face_variation + 0.12 * sharp
        ),
        "SCAN_PHOTOGRAMMETRY": 100.0 * (
            0.36 * nonmanifold_signal + 0.22 * irregularity + 0.18 * entropy
            + 0.14 * face_variation + 0.10 * component
        ),
    }


def _evidence(label, features):
    evidence_map = {
        "ORGANIC": [
            ("normal_entropy", "Normal distribution has broad variation"),
            ("curvature_proxy_normalized", "Sampled local normal changes are stronger"),
            ("axis_alignment", "Few sampled faces align to a main axis"),
        ],
        "HARD_SURFACE": [
            ("sharp_edge_ratio", "Many sampled shared edges have a sharp normal change"),
            ("axis_alignment", "Many faces align to a main axis"),
            ("planar_edge_ratio", "Many sampled shared edges join similar normals"),
        ],
        "ARCHITECTURE": [
            ("axis_alignment", "Many faces align to principal axes"),
            ("planar_edge_ratio", "Sampled adjacent faces are often coplanar or nearly coplanar"),
            ("symmetry_max_axis", "Reflected vertex samples align on at least one axis"),
        ],
        "TERRAIN": [
            ("horizontal_normal_share", "Many sampled face normals point mostly along world Z"),
            ("boundary_edge_rate", "Open boundary edges are present"),
            ("curvature_proxy_normalized", "Sampled surface normals change across shared edges"),
        ],
        "VEGETATION": [
            ("component_complexity", "The mesh contains several disconnected surface components"),
            ("flatness", "The world-space bounds are elongated or thin"),
            ("edge_length_irregularity", "Sampled edge lengths vary"),
        ],
        "THIN_SURFACE": [
            ("flatness", "One world-space bound is small relative to the largest bound"),
            ("boundary_edge_rate", "Open boundary edges support a sheet-like interpretation"),
        ],
        "MIXED_GEOMETRY": [
            ("normal_entropy", "Face-normal directions vary across the mesh"),
            ("planar_edge_ratio", "Planar and curved edge signals are mixed"),
            ("component_complexity", "Several surface components or regions are present"),
        ],
        "SCAN_PHOTOGRAMMETRY": [
            ("non_manifold_edge_rate", "Non-manifold edges remain"),
            ("edge_length_irregularity", "Sampled edge lengths are irregular"),
            ("face_size_variation", "Sampled polygon sizes vary"),
        ],
    }
    result = []
    for key, text in evidence_map.get(label, ()):
        value = features.get(key)
        result.append({"descriptor": key, "value": value, "evidence": text})
    return result


def _recommendations(primary_label, descriptors, readiness):
    seam = {
        "ARCHITECTURE": "ARCHITECTURE",
        "HARD_SURFACE": "HARD_SURFACE",
        "ORGANIC": "ORGANIC",
        "TERRAIN": "TERRAIN",
    }.get(primary_label, "BALANCED")
    packing = {
        "ARCHITECTURE": "HIGH_QUALITY",
        "HARD_SURFACE": "HIGH_QUALITY",
        "TERRAIN": "FAST",
        "VEGETATION": "FAST",
        "SCAN_PHOTOGRAMMETRY": "FAST",
    }.get(primary_label, "BALANCED")
    quality_profile = (
        "OPEN_SURFACE"
        if readiness.get("boundary_edges", 0) > 0 or primary_label in {"TERRAIN", "THIN_SURFACE"}
        else "CLOSED_ASSET"
    )
    reasons = [
        f"Adaptive Seams preset {seam} follows the heuristic label {primary_label}.",
        f"UV packing preset {packing} is a starting point for the estimated mesh scale and shape.",
        f"Quality profile {quality_profile} follows the boundary count and estimated surface class.",
    ]
    return {
        "adaptive_seam_preset": seam,
        "uv_pack_quality_preset": packing,
        "mesh_quality_profile": quality_profile,
        "retopology_label_bias": primary_label,
        "reasons": reasons,
    }


def classify_geometry(context, obj, manual_override="AUTO", *, use_cache=True):
    """Return heuristic multi-label classification; the score is not a probability."""
    if obj is None or getattr(obj, "type", None) != 'MESH':
        raise ValueError("Select a mesh object to classify.")
    signature = mesh_signature(obj)
    key = (obj.as_pointer(), signature)
    descriptors = _CACHE.get(key) if use_cache else None
    cache_hit = descriptors is not None
    if descriptors is None:
        descriptors = _extract_descriptors(context, obj, signature)
        _CACHE[key] = copy.deepcopy(descriptors)
        _CACHE.move_to_end(key)
        while len(_CACHE) > CACHE_LIMIT:
            _CACHE.popitem(last=False)
    else:
        _CACHE.move_to_end(key)
        descriptors = copy.deepcopy(descriptors)

    features = descriptors["descriptors"]["score_inputs"]
    scores = _label_scores(features)
    sorted_scores = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    heuristic_labels = [
        {
            "label": label,
            "heuristic_strength": round(float(score), 2),
            "evidence": _evidence(label, features),
        }
        for label, score in sorted_scores
        if score >= 40.0
    ]
    heuristic_primary = sorted_scores[0][0] if sorted_scores and sorted_scores[0][1] >= 35.0 else "UNKNOWN"
    manual_override = manual_override if manual_override in LABELS else "AUTO"
    primary = heuristic_primary if manual_override == "AUTO" else manual_override
    if manual_override != "AUTO" and not any(item["label"] == manual_override for item in heuristic_labels):
        heuristic_labels.append({
            "label": manual_override,
            "heuristic_strength": None,
            "evidence": [{
                "descriptor": "manual_override",
                "value": None,
                "evidence": "The user selected this label. It does not claim that geometry proves the class.",
            }],
        })
    if primary == "UNKNOWN" and manual_override == "AUTO":
        heuristic_labels = [{
            "label": "UNKNOWN",
            "heuristic_strength": 0.0,
            "evidence": [{
                "descriptor": "classification_threshold",
                "value": 35.0,
                "evidence": "No heuristic label reached the display threshold.",
            }],
        }]

    readiness = descriptors["readiness"]
    return {
        "schema_version": 1,
        "formula_version": FORMULA_VERSION,
        "object": obj.name,
        "mesh_signature": signature,
        "primary_label": primary,
        "manual_override": manual_override,
        "classification_kind": "manual override" if manual_override != "AUTO" else "deterministic geometry heuristic",
        "heuristic_labels": heuristic_labels,
        "all_heuristic_scores": {label: round(float(score), 2) for label, score in sorted_scores},
        "descriptors": descriptors["descriptors"],
        "readiness": readiness,
        "sampling": descriptors["sampling"],
        "cache": {"hit": cache_hit, "key": "object pointer + mesh signature", "capacity": CACHE_LIMIT},
        "score_note": "Heuristic strength is a rule-based descriptor score. It is not a calibrated probability or a certain source-mesh identity.",
        "recommendations": _recommendations(primary, descriptors["descriptors"], readiness),
    }


def cached_classification(context, obj, manual_override="AUTO"):
    return classify_geometry(context, obj, manual_override=manual_override, use_cache=True)
