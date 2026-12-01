import bpy
import bmesh
import mathutils
import math
from dataclasses import dataclass, field
from collections import deque
from mathutils.bvhtree import BVHTree


STATUS_READY = "READY"
STATUS_WARNING = "WARNING"
STATUS_RISKY = "RISKY"
STATUS_FAILED = "FAILED"
STATUS_UNKNOWN = "UNKNOWN"

DEFAULT_AREA_EPSILON = 1.0e-12
DEFAULT_LENGTH_EPSILON = 1.0e-9
DEFAULT_SMALL_COMPONENT_FACES = 32


@dataclass
class MeshHealthReport:
    object_name: str
    vertex_count: int = 0
    edge_count: int = 0
    face_count: int = 0

    loose_vertices: int = 0
    loose_edges: int = 0
    boundary_edges: int = 0
    manifold_edges: int = 0
    non_manifold_edges: int = 0

    degenerate_faces: int = 0
    zero_area_faces: int = 0
    zero_length_edges: int = 0
    non_manifold_vertices: int = 0
    duplicate_vertices: int = 0
    duplicate_vertex_groups: int = 0
    duplicate_faces: int = 0
    inconsistent_normal_edges: int = 0
    self_intersection_pairs: int = 0
    detailed_diagnostics: bool = False
    self_intersections_analyzed: bool = False
    self_intersections_message: str = "Not requested."

    diagnostic_vertices: dict[str, list[int]] = field(default_factory=dict)
    diagnostic_edges: dict[str, list[int]] = field(default_factory=dict)
    diagnostic_faces: dict[str, list[int]] = field(default_factory=dict)

    component_count: int = 0
    small_components: int = 0
    largest_component_faces: int = 0

    is_watertight: bool = False
    is_two_manifold: bool = False
    has_loose_geometry: bool = False
    has_degenerate_geometry: bool = False

    status: str = STATUS_UNKNOWN
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class MeshRepairResult:
    removed_loose_vertices: int = 0
    removed_loose_edges: int = 0
    removed_degenerate_faces: int = 0
    removed_duplicate_faces: int = 0
    dissolved_zero_length_edges: int = 0
    merged_vertices: int = 0
    removed_small_components: int = 0
    filled_holes: int = 0
    recalculated_normals: bool = False


def _failed_report(object_name, message):
    report = MeshHealthReport(object_name=object_name, status=STATUS_FAILED)
    report.errors.append(message)
    return report


def _compute_face_component_sizes(bm):
    visited = set()
    sizes = []

    for face in bm.faces:
        if face in visited:
            continue

        queue = deque([face])
        visited.add(face)
        count = 0

        while queue:
            current = queue.popleft()
            count += 1

            for edge in current.edges:
                for linked_face in edge.link_faces:
                    if linked_face not in visited:
                        visited.add(linked_face)
                        queue.append(linked_face)

        sizes.append(count)

    return sizes


def _compute_face_components(bm):
    visited = set()
    components = []

    for face in bm.faces:
        if face in visited:
            continue

        queue = deque([face])
        visited.add(face)
        faces = []

        while queue:
            current = queue.popleft()
            faces.append(current)

            for edge in current.edges:
                for linked_face in edge.link_faces:
                    if linked_face not in visited:
                        visited.add(linked_face)
                        queue.append(linked_face)

        components.append(faces)

    return components


def _vertex_is_non_manifold(vert):
    """Return whether the incident face fan is not one disk or half-disk."""
    linked_faces = set(vert.link_faces)
    if not linked_faces:
        return False

    adjacency = {face: set() for face in linked_faces}
    boundary_edges = 0
    for edge in vert.link_edges:
        edge_faces = [face for face in edge.link_faces if face in linked_faces]
        if len(edge_faces) > 2:
            return True
        if len(edge_faces) == 0:
            return True
        if len(edge_faces) == 1:
            boundary_edges += 1
        elif len(edge_faces) == 2:
            adjacency[edge_faces[0]].add(edge_faces[1])
            adjacency[edge_faces[1]].add(edge_faces[0])

    if boundary_edges not in {0, 2}:
        return True

    first_face = next(iter(linked_faces))
    visited = {first_face}
    queue = deque([first_face])
    while queue:
        face = queue.popleft()
        for neighbor in adjacency[face]:
            if neighbor not in visited:
                visited.add(neighbor)
                queue.append(neighbor)
    if len(visited) != len(linked_faces):
        return True

    degrees = [len(neighbors) for neighbors in adjacency.values()]
    if any(degree > 2 for degree in degrees):
        return True
    if boundary_edges == 0:
        return any(degree != 2 for degree in degrees)
    if len(linked_faces) == 1:
        return False
    return sum(degree == 1 for degree in degrees) != 2


def _find_duplicate_vertex_groups(bm, tolerance):
    """Find near-coincident vertices with a spatial grid and verify distance."""
    tolerance = max(float(tolerance), DEFAULT_LENGTH_EPSILON)
    tolerance_squared = tolerance * tolerance
    buckets = {}
    representative = {}
    groups = {}
    offsets = tuple(
        (x, y, z)
        for x in (-1, 0, 1)
        for y in (-1, 0, 1)
        for z in (-1, 0, 1)
    )

    for vert in bm.verts:
        index = int(vert.index)
        if not all(math.isfinite(float(value)) for value in vert.co):
            representative[index] = index
            continue
        cell = tuple(math.floor(float(value) / tolerance) for value in vert.co)
        match = None
        for dx, dy, dz in offsets:
            neighbor_cell = (cell[0] + dx, cell[1] + dy, cell[2] + dz)
            for candidate in buckets.get(neighbor_cell, ()):
                other = bm.verts[candidate]
                if (vert.co - other.co).length_squared <= tolerance_squared:
                    match = representative.get(candidate, candidate)
                    break
            if match is not None:
                break

        if match is None:
            representative[index] = index
            buckets.setdefault(cell, []).append(index)
        else:
            representative[index] = match
            groups.setdefault(match, [match]).append(index)

    return groups, representative


def _face_edge_direction(face, edge):
    for loop in face.loops:
        if loop.edge is edge:
            return loop.vert.index, loop.link_loop_next.vert.index
    return None


def _collect_self_intersections(bm, face_limit):
    if len(bm.faces) > int(face_limit):
        return set(), 0, False, (
            f"Skipped: {len(bm.faces)} faces exceed the {int(face_limit)} face limit."
        )
    if len(bm.faces) < 2:
        return set(), 0, True, "Checked; no intersecting face pairs found."

    try:
        bm.faces.ensure_lookup_table()
        bm.faces.index_update()
        tree = BVHTree.FromBMesh(bm)
        pairs = tree.overlap(tree)
        intersecting_faces = set()
        valid_pairs = set()
        for first_index, second_index in pairs:
            first_index = int(first_index)
            second_index = int(second_index)
            if first_index == second_index:
                continue
            pair = tuple(sorted((first_index, second_index)))
            if pair in valid_pairs:
                continue

            first_face = bm.faces[first_index]
            second_face = bm.faces[second_index]
            if any(edge in second_face.edges for edge in first_face.edges):
                continue

            valid_pairs.add(pair)
            intersecting_faces.update(pair)

        return (
            intersecting_faces,
            len(valid_pairs),
            True,
            f"Checked; {len(valid_pairs)} intersecting face pair(s) found.",
        )
    except Exception as exc:
        return set(), 0, False, f"Could not complete the BVH check: {exc}"


def _collect_detailed_diagnostics(
    bm,
    report,
    *,
    duplicate_distance,
    check_intersections,
    intersection_face_limit,
    area_epsilon,
    length_epsilon,
):
    report.detailed_diagnostics = True
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.verts.index_update()
    bm.edges.index_update()
    bm.faces.index_update()

    diagnostic_vertices = {
        "loose_geometry": [],
        "non_manifold_vertices": [],
        "duplicate_vertices": [],
    }
    diagnostic_edges = {
        "boundary_edges": [],
        "non_manifold_edges": [],
        "zero_length_edges": [],
        "inconsistent_normals": [],
        "loose_geometry": [],
    }
    diagnostic_faces = {
        "degenerate_faces": [],
        "duplicate_faces": [],
        "inconsistent_normals": [],
        "disconnected_components": [],
        "small_components": [],
        "self_intersections": [],
    }

    for vert in bm.verts:
        if not vert.link_edges and not vert.link_faces:
            diagnostic_vertices["loose_geometry"].append(int(vert.index))
        if _vertex_is_non_manifold(vert):
            diagnostic_vertices["non_manifold_vertices"].append(int(vert.index))

    for edge in bm.edges:
        face_count = len(edge.link_faces)
        if face_count == 0:
            diagnostic_edges["loose_geometry"].append(int(edge.index))
        elif face_count == 1:
            diagnostic_edges["boundary_edges"].append(int(edge.index))
        elif face_count > 2:
            diagnostic_edges["non_manifold_edges"].append(int(edge.index))

        if edge.calc_length() <= length_epsilon:
            diagnostic_edges["zero_length_edges"].append(int(edge.index))

        if face_count == 2:
            first_direction = _face_edge_direction(edge.link_faces[0], edge)
            second_direction = _face_edge_direction(edge.link_faces[1], edge)
            if first_direction is not None and second_direction is not None:
                same_direction = first_direction == second_direction
                reverse_direction = first_direction == second_direction[::-1]
                if same_direction and not reverse_direction:
                    diagnostic_edges["inconsistent_normals"].append(int(edge.index))
                    diagnostic_faces["inconsistent_normals"].extend(
                        (int(edge.link_faces[0].index), int(edge.link_faces[1].index))
                    )

    for face in bm.faces:
        if face.calc_area() < area_epsilon:
            diagnostic_faces["degenerate_faces"].append(int(face.index))

    duplicate_groups, representative = _find_duplicate_vertex_groups(
        bm, duplicate_distance
    )
    diagnostic_vertices["duplicate_vertices"] = sorted(
        index for members in duplicate_groups.values() for index in members
    )

    faces_by_key = {}
    for face in bm.faces:
        key = tuple(
            sorted(representative.get(int(vert.index), int(vert.index)) for vert in face.verts)
        )
        faces_by_key.setdefault(key, []).append(int(face.index))
    duplicate_face_count = 0
    for face_indices in faces_by_key.values():
        if len(face_indices) > 1:
            duplicate_face_count += len(face_indices) - 1
            diagnostic_faces["duplicate_faces"].extend(face_indices)

    components = _compute_face_components(bm)
    small_face_indices = []
    disconnected_face_indices = []
    largest_component_index = (
        max(range(len(components)), key=lambda index: len(components[index]))
        if components else -1
    )
    for component_index, component in enumerate(components):
        if len(component) < DEFAULT_SMALL_COMPONENT_FACES:
            small_face_indices.extend(int(face.index) for face in component)
        if len(components) > 1 and component_index != largest_component_index:
            disconnected_face_indices.extend(int(face.index) for face in component)
    diagnostic_faces["disconnected_components"] = disconnected_face_indices
    diagnostic_faces["small_components"] = small_face_indices

    if check_intersections:
        intersecting_faces, pair_count, checked, message = _collect_self_intersections(
            bm, intersection_face_limit
        )
        diagnostic_faces["self_intersections"] = sorted(intersecting_faces)
        report.self_intersections_analyzed = checked
        report.self_intersections_message = message
        report.self_intersection_pairs = pair_count
    else:
        report.self_intersections_analyzed = False
        report.self_intersections_message = "Not requested."

    report.zero_length_edges = len(diagnostic_edges["zero_length_edges"])
    report.non_manifold_vertices = len(diagnostic_vertices["non_manifold_vertices"])
    report.duplicate_vertices = sum(len(members) - 1 for members in duplicate_groups.values())
    report.duplicate_vertex_groups = len(duplicate_groups)
    report.duplicate_faces = duplicate_face_count
    report.inconsistent_normal_edges = len(diagnostic_edges["inconsistent_normals"])
    report.diagnostic_vertices = diagnostic_vertices
    report.diagnostic_edges = diagnostic_edges
    report.diagnostic_faces = diagnostic_faces
    report.is_two_manifold = (
        report.non_manifold_edges == 0
        and report.non_manifold_vertices == 0
        and report.loose_edges == 0
    )
    report.is_watertight = (
        report.edge_count > 0
        and report.boundary_edges == 0
        and report.loose_edges == 0
        and report.non_manifold_edges == 0
        and report.non_manifold_vertices == 0
    )


def analyze_mesh_health(
    obj,
    area_epsilon=DEFAULT_AREA_EPSILON,
    length_epsilon=DEFAULT_LENGTH_EPSILON,
    *,
    detailed=False,
    duplicate_distance=1.0e-6,
    check_intersections=False,
    intersection_face_limit=100000,
):
    if obj is None or getattr(obj, "type", None) != 'MESH':
        return _failed_report(getattr(obj, "name", "<invalid>"), "Object is not a mesh.")

    report = MeshHealthReport(object_name=obj.name)
    bm = bmesh.new()

    try:
        bm.from_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        bm.faces.ensure_lookup_table()

        report.vertex_count = len(bm.verts)
        report.edge_count = len(bm.edges)
        report.face_count = len(bm.faces)

        for vert in bm.verts:
            if len(vert.link_edges) == 0 and len(vert.link_faces) == 0:
                report.loose_vertices += 1

        for edge in bm.edges:
            face_valence = len(edge.link_faces)
            if face_valence == 0:
                report.loose_edges += 1
            elif face_valence == 1:
                report.boundary_edges += 1
            elif face_valence == 2:
                report.manifold_edges += 1
            else:
                report.non_manifold_edges += 1

        for face in bm.faces:
            if face.calc_area() < area_epsilon:
                report.degenerate_faces += 1
                report.zero_area_faces += 1

        component_sizes = _compute_face_component_sizes(bm)
        report.component_count = len(component_sizes)
        report.small_components = sum(1 for size in component_sizes if size < DEFAULT_SMALL_COMPONENT_FACES)
        report.largest_component_faces = max(component_sizes) if component_sizes else 0

        report.is_watertight = (
            report.edge_count > 0
            and report.boundary_edges == 0
            and report.loose_edges == 0
            and report.non_manifold_edges == 0
        )
        report.is_two_manifold = (
            report.non_manifold_edges == 0
            and report.loose_edges == 0
        )
        report.has_loose_geometry = report.loose_vertices > 0 or report.loose_edges > 0
        report.has_degenerate_geometry = report.degenerate_faces > 0

        if detailed:
            _collect_detailed_diagnostics(
                bm,
                report,
                duplicate_distance=duplicate_distance,
                check_intersections=check_intersections,
                intersection_face_limit=intersection_face_limit,
                area_epsilon=area_epsilon,
                length_epsilon=length_epsilon,
            )

        classify_retopo_readiness(report)
        return report
    finally:
        bm.free()


def repair_mesh_safely(obj, props, report=None):
    result = MeshRepairResult()
    if obj is None or getattr(obj, "type", None) != 'MESH':
        return result

    repair_mode = getattr(props, "pre_repair_mode", "SAFE")
    if repair_mode == "DIAGNOSE":
        return result

    area_epsilon = DEFAULT_AREA_EPSILON
    remove_loose = getattr(props, "pre_delete_loose_geometry", True)
    recalc_normals = getattr(props, "pre_recalculate_normals", True)
    remove_small_components = getattr(props, "pre_remove_small_components", False)
    min_component_faces = getattr(props, "pre_min_component_faces", DEFAULT_SMALL_COMPONENT_FACES)
    fill_small_holes = (
        getattr(props, "pre_fill_small_holes", False)
        and repair_mode in {"SURFACE_REPAIR", "VOXEL_PREP", "AGGRESSIVE"}
    )
    max_hole_edges = getattr(props, "pre_fill_hole_max_edges", 8)

    bm = bmesh.new()
    try:
        bm.from_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        bm.verts.index_update()
        bm.edges.index_update()
        bm.faces.index_update()

        if remove_loose:
            loose_edges = [edge for edge in bm.edges if len(edge.link_faces) == 0]
            result.removed_loose_edges = len(loose_edges)
            if loose_edges:
                bmesh.ops.delete(bm, geom=loose_edges, context='EDGES')
                bm.verts.ensure_lookup_table()
                bm.edges.ensure_lookup_table()
                bm.faces.ensure_lookup_table()

            loose_vertices = [
                vert for vert in bm.verts
                if len(vert.link_edges) == 0 and len(vert.link_faces) == 0
            ]
            result.removed_loose_vertices = len(loose_vertices)
            if loose_vertices:
                bmesh.ops.delete(bm, geom=loose_vertices, context='VERTS')
                bm.verts.ensure_lookup_table()
                bm.edges.ensure_lookup_table()
                bm.faces.ensure_lookup_table()

        degenerate_faces = [face for face in bm.faces if face.calc_area() < area_epsilon]
        result.removed_degenerate_faces = len(degenerate_faces)
        if degenerate_faces:
            bmesh.ops.delete(bm, geom=degenerate_faces, context='FACES')
            bm.verts.ensure_lookup_table()
            bm.edges.ensure_lookup_table()
            bm.faces.ensure_lookup_table()

        if getattr(props, "pre_repair_dissolve_zero_length", True):
            zero_length_edges = [
                edge for edge in bm.edges if edge.calc_length() <= DEFAULT_LENGTH_EPSILON
            ]
            if zero_length_edges:
                bmesh.ops.dissolve_degenerate(
                    bm,
                    edges=zero_length_edges,
                    dist=DEFAULT_LENGTH_EPSILON,
                )
                result.dissolved_zero_length_edges = len(zero_length_edges)
                bm.verts.ensure_lookup_table()
                bm.edges.ensure_lookup_table()
                bm.faces.ensure_lookup_table()

        if getattr(props, "pre_repair_remove_duplicate_faces", True):
            bm.verts.index_update()
            bm.faces.index_update()
            seen_face_keys = set()
            duplicate_faces = []
            for face in bm.faces:
                key = tuple(sorted(int(vert.index) for vert in face.verts))
                if key in seen_face_keys:
                    duplicate_faces.append(face)
                else:
                    seen_face_keys.add(key)
            result.removed_duplicate_faces = len(duplicate_faces)
            if duplicate_faces:
                bmesh.ops.delete(bm, geom=duplicate_faces, context='FACES_ONLY')
                bm.verts.ensure_lookup_table()
                bm.edges.ensure_lookup_table()
                bm.faces.ensure_lookup_table()

        if remove_small_components and bm.faces:
            components = _compute_face_components(bm)
            faces_to_delete = []
            for component in components:
                if len(component) < min_component_faces:
                    faces_to_delete.extend(component)
                    result.removed_small_components += 1

            if faces_to_delete:
                bmesh.ops.delete(bm, geom=faces_to_delete, context='FACES')
                bm.verts.ensure_lookup_table()
                bm.edges.ensure_lookup_table()
                bm.faces.ensure_lookup_table()

        if remove_loose:
            loose_edges = [edge for edge in bm.edges if len(edge.link_faces) == 0]
            result.removed_loose_edges += len(loose_edges)
            if loose_edges:
                bmesh.ops.delete(bm, geom=loose_edges, context='EDGES')
                bm.verts.ensure_lookup_table()
                bm.edges.ensure_lookup_table()
                bm.faces.ensure_lookup_table()

            loose_vertices = [
                vert for vert in bm.verts
                if len(vert.link_edges) == 0 and len(vert.link_faces) == 0
            ]
            result.removed_loose_vertices += len(loose_vertices)
            if loose_vertices:
                bmesh.ops.delete(bm, geom=loose_vertices, context='VERTS')
                bm.verts.ensure_lookup_table()
                bm.edges.ensure_lookup_table()
                bm.faces.ensure_lookup_table()

        if fill_small_holes and bm.edges:
            boundary_edges_before = sum(1 for edge in bm.edges if len(edge.link_faces) == 1)
            fill_sides = max(0, int(max_hole_edges))
            filled = bmesh.ops.holes_fill(
                bm,
                edges=[edge for edge in bm.edges if len(edge.link_faces) == 1],
                sides=fill_sides,
            )
            result.filled_holes = sum(1 for elem in filled.get("geom", []) if isinstance(elem, bmesh.types.BMFace))
            if result.filled_holes == 0 and boundary_edges_before > 0:
                result.filled_holes = max(0, boundary_edges_before - sum(1 for edge in bm.edges if len(edge.link_faces) == 1))
            bm.verts.ensure_lookup_table()
            bm.edges.ensure_lookup_table()
            bm.faces.ensure_lookup_table()

        if recalc_normals and bm.faces:
            bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
            result.recalculated_normals = True

        bm.to_mesh(obj.data)
        obj.data.update()
        return result
    finally:
        bm.free()


def classify_retopo_readiness(report, props=None):
    report.warnings.clear()
    report.errors.clear()

    if report.face_count == 0 or report.vertex_count == 0:
        report.status = STATUS_FAILED
        report.errors.append("Mesh has no valid surface faces.")
        return report.status

    if report.degenerate_faces > 0:
        report.status = STATUS_FAILED
        report.errors.append("Degenerate faces remain after pre-processing.")
        return report.status

    if report.loose_edges > 0:
        report.status = STATUS_FAILED
        report.errors.append("Loose edges remain after pre-processing.")
        return report.status

    if report.non_manifold_edges > 0:
        report.status = STATUS_RISKY
        report.warnings.append("Non-manifold edges remain; QuadriFlow and QuadWild may fail or produce unstable patches.")
        return report.status

    if report.non_manifold_vertices > 0:
        report.status = STATUS_RISKY
        report.warnings.append("Non-manifold vertices remain; retopology may fail or produce unstable patches.")
        return report.status

    if report.zero_length_edges > 0 or report.duplicate_faces > 0:
        report.status = STATUS_RISKY
        report.warnings.append("Zero-length edges or duplicate faces remain after diagnosis.")
        return report.status

    if report.self_intersections_analyzed and report.self_intersection_pairs > 0:
        report.status = STATUS_RISKY
        report.warnings.append("Self-intersections were detected; retopology may fail or produce unstable patches.")
        return report.status

    if report.inconsistent_normal_edges > 0:
        report.status = STATUS_WARNING
        report.warnings.append("Inconsistent face winding was detected on manifold edges.")
        return report.status

    if report.loose_vertices > 0:
        report.status = STATUS_RISKY
        report.warnings.append("Loose vertices remain after pre-processing.")
        return report.status

    if report.component_count > 32 and report.small_components > 0:
        report.status = STATUS_RISKY
        report.warnings.append("Many disconnected small components detected.")
        return report.status

    warn_if_open = True if props is None else getattr(props, "pre_warn_if_not_watertight", True)
    if report.boundary_edges > 0 or (warn_if_open and not report.is_watertight):
        if report.is_two_manifold:
            report.status = STATUS_WARNING
            report.warnings.append("Open but two-manifold surface. OK for QEM/Grid Projection; caution for Voxel Remesh.")
        else:
            report.status = STATUS_RISKY
            report.warnings.append("Open surface is not two-manifold.")
        return report.status

    report.status = STATUS_READY
    return report.status


def write_report_to_object(obj, report):
    if obj is None:
        return

    obj["uav_health_status"] = report.status
    obj["uav_health_vertex_count"] = int(report.vertex_count)
    obj["uav_health_edge_count"] = int(report.edge_count)
    obj["uav_health_face_count"] = int(report.face_count)
    obj["uav_health_loose_vertices"] = int(report.loose_vertices)
    obj["uav_health_loose_edges"] = int(report.loose_edges)
    obj["uav_health_boundary_edges"] = int(report.boundary_edges)
    obj["uav_health_manifold_edges"] = int(report.manifold_edges)
    obj["uav_health_non_manifold_edges"] = int(report.non_manifold_edges)
    obj["uav_health_degenerate_faces"] = int(report.degenerate_faces)
    obj["uav_health_zero_area_faces"] = int(report.zero_area_faces)
    obj["uav_health_zero_length_edges"] = int(report.zero_length_edges)
    obj["uav_health_non_manifold_vertices"] = int(report.non_manifold_vertices)
    obj["uav_health_duplicate_vertices"] = int(report.duplicate_vertices)
    obj["uav_health_duplicate_vertex_groups"] = int(report.duplicate_vertex_groups)
    obj["uav_health_duplicate_faces"] = int(report.duplicate_faces)
    obj["uav_health_inconsistent_normal_edges"] = int(report.inconsistent_normal_edges)
    obj["uav_health_self_intersection_pairs"] = int(report.self_intersection_pairs)
    obj["uav_health_component_count"] = int(report.component_count)
    obj["uav_health_small_components"] = int(report.small_components)
    obj["uav_health_largest_component_faces"] = int(report.largest_component_faces)
    obj["uav_health_is_watertight"] = bool(report.is_watertight)
    obj["uav_health_is_two_manifold"] = bool(report.is_two_manifold)
    obj["uav_health_has_loose_geometry"] = bool(report.has_loose_geometry)
    obj["uav_health_has_degenerate_geometry"] = bool(report.has_degenerate_geometry)
    obj["uav_health_summary"] = format_report_summary(report)


def format_report_summary(report):
    if report.errors:
        return " ".join(report.errors)
    if report.warnings:
        return " ".join(report.warnings)
    if report.status == STATUS_READY:
        return "Closed two-manifold surface. Ready for QEM, Quad Retopology, UV and Bake target stages."
    if report.status == STATUS_UNKNOWN:
        return "Topology analysis did not produce a readiness classification."
    return f"Topology status: {report.status}."


def format_report_details(report, repair_result=None):
    lines = [
        f"Object: {report.object_name}",
        f"Status: {report.status}",
        f"Vertices={report.vertex_count} Edges={report.edge_count} Faces={report.face_count}",
        (
            "Loose Vertices={0} Loose Edges={1} Boundary Edges={2} "
            "Non-Manifold Edges={3}"
        ).format(
            report.loose_vertices,
            report.loose_edges,
            report.boundary_edges,
            report.non_manifold_edges,
        ),
        (
            "Degenerate Faces={0} Components={1} Small Components={2} "
            "Largest Component Faces={3}"
        ).format(
            report.degenerate_faces,
            report.component_count,
            report.small_components,
            report.largest_component_faces,
        ),
        f"Watertight={report.is_watertight} Two-Manifold={report.is_two_manifold}",
    ]

    if report.detailed_diagnostics:
        lines.extend((
            (
                "Detailed: Zero-Length Edges={0} Non-Manifold Vertices={1} "
                "Duplicate Vertices={2} Groups={3} Duplicate Faces={4}"
            ).format(
                report.zero_length_edges,
                report.non_manifold_vertices,
                report.duplicate_vertices,
                report.duplicate_vertex_groups,
                report.duplicate_faces,
            ),
            f"Detailed: Inconsistent Normal Edges={report.inconsistent_normal_edges}",
            f"Self-Intersections={report.self_intersection_pairs}; {report.self_intersections_message}",
        ))

    if repair_result is not None:
        lines.append(
            (
                "Repair: Loose Verts Removed={0} Loose Edges Removed={1} "
                "Degenerate Faces Removed={2} Duplicate Faces Removed={3} "
                "Zero-Length Edges Dissolved={4} Vertices Merged={5}"
            ).format(
                repair_result.removed_loose_vertices,
                repair_result.removed_loose_edges,
                repair_result.removed_degenerate_faces,
                repair_result.removed_duplicate_faces,
                repair_result.dissolved_zero_length_edges,
                repair_result.merged_vertices,
            )
        )
        lines.append(
            (
                "Repair: Small Components Removed={0} Holes Filled={1} "
                "Normals Recalculated={2}"
            ).format(
                repair_result.removed_small_components,
                repair_result.filled_holes,
                repair_result.recalculated_normals,
            )
        )

    summary = format_report_summary(report)
    if summary:
        lines.append(f"Summary: {summary}")

    return lines
