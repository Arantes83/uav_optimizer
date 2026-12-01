"""MeshForge adaptive UV seam operators and Blender mesh bridge."""

import csv
import hashlib
import json
import math
import os
import time

import bmesh
import bpy
import numpy as np
from bpy.props import EnumProperty, FloatProperty, StringProperty
from bpy.types import Operator
from bpy.app.handlers import persistent

from . import adaptive_seams_core


_GENERATED_SEAMS_ATTRIBUTE = "_meshforge_adaptive_seam_generated"
_PREVIOUS_SEAMS_ATTRIBUTE = "_meshforge_adaptive_seam_previous"
_SEAMS_SIGNATURE_KEY = "_meshforge_adaptive_seam_topology"
_PREVIEW_RUNTIME_KEY = "meshforge_uav_adaptive_seams_preview"


def clear_adaptive_seam_preview():
    state = bpy.app.driver_namespace.pop(_PREVIEW_RUNTIME_KEY, None)
    if state is None:
        return
    handler = state.get("draw_handler")
    if handler is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(handler, "WINDOW")
        except (ReferenceError, RuntimeError, ValueError):
            pass
    area = state.get("area")
    if area is not None:
        try:
            area.header_text_set(None)
            area.tag_redraw()
        except ReferenceError:
            pass


@persistent
def _meshforge_adaptive_seams_load_pre(_unused):
    clear_adaptive_seam_preview()


def _remove_adaptive_handler_by_name(handler_list, function_name):
    for handler in tuple(handler_list):
        if getattr(handler, "__name__", None) == function_name:
            handler_list.remove(handler)


def register_handlers():
    clear_adaptive_seam_preview()
    handlers = bpy.app.handlers.load_pre
    _remove_adaptive_handler_by_name(handlers, "_meshforge_adaptive_seams_load_pre")
    handlers.append(_meshforge_adaptive_seams_load_pre)


def unregister_handlers():
    clear_adaptive_seam_preview()
    _remove_adaptive_handler_by_name(
        bpy.app.handlers.load_pre,
        "_meshforge_adaptive_seams_load_pre",
    )


def _topology_signature(mesh):
    edge_vertices = np.empty(len(mesh.edges) * 2, dtype=np.int32)
    if edge_vertices.size:
        mesh.edges.foreach_get("vertices", edge_vertices)
    digest = hashlib.blake2b(digest_size=16)
    digest.update(np.asarray((len(mesh.vertices), len(mesh.edges)), dtype=np.int64).tobytes())
    digest.update(edge_vertices.tobytes())
    return digest.hexdigest()


def _read_edge_boolean_attribute(mesh, name):
    attribute = mesh.attributes.get(name)
    if attribute is None:
        return None
    if attribute.domain != "EDGE" or attribute.data_type != "BOOLEAN":
        raise RuntimeError(f"Managed seam attribute '{name}' has an unexpected type")
    values = np.empty(len(mesh.edges), dtype=np.bool_)
    if values.size:
        attribute.data.foreach_get("value", values)
    return values


def _managed_seam_attributes(mesh, strict=False):
    signature = mesh.get(_SEAMS_SIGNATURE_KEY)
    generated_attribute = mesh.attributes.get(_GENERATED_SEAMS_ATTRIBUTE)
    previous_attribute = mesh.attributes.get(_PREVIOUS_SEAMS_ATTRIBUTE)
    has_managed_state = (
        signature is not None
        or generated_attribute is not None
        or previous_attribute is not None
    )
    if not has_managed_state:
        return np.zeros(len(mesh.edges), dtype=np.bool_), None, True
    is_current = signature == _topology_signature(mesh)
    if has_managed_state and not is_current:
        if strict:
            raise RuntimeError(
                "Mesh topology changed after adaptive seams were applied. "
                "Recalculate seams before restoring or removing generated seams."
            )
        return np.zeros(len(mesh.edges), dtype=np.bool_), None, False

    generated = _read_edge_boolean_attribute(mesh, _GENERATED_SEAMS_ATTRIBUTE)
    previous = _read_edge_boolean_attribute(mesh, _PREVIOUS_SEAMS_ATTRIBUTE)
    if generated is not None and len(generated) != len(mesh.edges):
        if strict:
            raise RuntimeError("Generated seam data no longer matches the mesh topology")
        return np.zeros(len(mesh.edges), dtype=np.bool_), None, False
    if previous is not None and len(previous) != len(mesh.edges):
        if strict:
            raise RuntimeError("Previous seam data no longer matches the mesh topology")
        return np.zeros(len(mesh.edges), dtype=np.bool_), None, False
    return (
        generated if generated is not None else np.zeros(len(mesh.edges), dtype=np.bool_),
        previous,
        True,
    )


def _write_edge_boolean_attribute(mesh, name, values):
    attribute = mesh.attributes.get(name)
    if attribute is None:
        attribute = mesh.attributes.new(name=name, type="BOOLEAN", domain="EDGE")
    if attribute.domain != "EDGE" or attribute.data_type != "BOOLEAN":
        raise RuntimeError(f"Managed seam attribute '{name}' has an unexpected type")
    values = np.asarray(values, dtype=np.bool_)
    if len(values) != len(mesh.edges):
        raise RuntimeError(f"Managed seam data '{name}' does not match the mesh edge count")
    if values.size:
        attribute.data.foreach_set("value", values)


def _remove_managed_seam_attributes(mesh):
    for name in (_GENERATED_SEAMS_ATTRIBUTE, _PREVIOUS_SEAMS_ATTRIBUTE):
        attribute = mesh.attributes.get(name)
        if attribute is not None:
            mesh.attributes.remove(attribute)
    if _SEAMS_SIGNATURE_KEY in mesh:
        del mesh[_SEAMS_SIGNATURE_KEY]


def _discard_stale_managed_seam_state(mesh):
    signature = mesh.get(_SEAMS_SIGNATURE_KEY)
    has_attributes = any(
        mesh.attributes.get(name) is not None
        for name in (_GENERATED_SEAMS_ATTRIBUTE, _PREVIOUS_SEAMS_ATTRIBUTE)
    )
    if (signature is not None or has_attributes) and signature != _topology_signature(mesh):
        # Keep the seam flags as they are, but stop claiming edge ownership
        # after topology indices have changed.
        _remove_managed_seam_attributes(mesh)
        return True
    return False


def _apply_managed_seams(mesh, requested_seams, previous_seams=None):
    actual_seams = _read_mesh_array(mesh.edges, "use_seam", np.bool_)
    generated, _previous, _is_current = _managed_seam_attributes(mesh, strict=True)
    baseline_seams = (
        actual_seams
        if previous_seams is None
        else np.asarray(previous_seams, dtype=np.bool_)
    )
    if len(baseline_seams) != len(mesh.edges):
        raise RuntimeError("Previous seam state no longer matches the mesh edge count")
    manual_seams = baseline_seams & ~generated
    requested_seams = np.asarray(requested_seams, dtype=np.bool_)
    if len(requested_seams) != len(mesh.edges):
        raise RuntimeError("Adaptive seam output does not match the mesh edge count")
    final_seams = manual_seams | requested_seams
    if np.array_equal(final_seams, baseline_seams):
        if not np.array_equal(final_seams, actual_seams):
            _write_seams(mesh, final_seams)
        return 0

    new_generated = final_seams & ~manual_seams
    try:
        _write_edge_boolean_attribute(mesh, _GENERATED_SEAMS_ATTRIBUTE, new_generated)
        _write_edge_boolean_attribute(mesh, _PREVIOUS_SEAMS_ATTRIBUTE, baseline_seams)
        mesh[_SEAMS_SIGNATURE_KEY] = _topology_signature(mesh)
        _write_seams(mesh, final_seams)
    except Exception:
        _remove_managed_seam_attributes(mesh)
        _write_seams(mesh, baseline_seams)
        raise
    return int(np.count_nonzero(new_generated))


def _restore_previous_seams(mesh):
    _generated, previous, _is_current = _managed_seam_attributes(mesh, strict=True)
    if previous is None:
        raise RuntimeError("No previous seam state is available to restore")
    _write_seams(mesh, previous)
    _remove_managed_seam_attributes(mesh)


def _remove_generated_seams(mesh):
    generated, _previous, _is_current = _managed_seam_attributes(mesh, strict=True)
    if not np.any(generated):
        raise RuntimeError("No MeshForge-generated seams are available to remove")
    current = _read_mesh_array(mesh.edges, "use_seam", np.bool_)
    current[generated] = False
    _write_seams(mesh, current)
    _remove_managed_seam_attributes(mesh)


def _read_mesh_array(collection, attribute, dtype, width=1):
    values = np.empty(len(collection) * width, dtype=dtype)
    if values.size:
        collection.foreach_get(attribute, values)
    return values


def _build_mesh_graph(mesh, matrix_world=None, deadline=None):
    """Read polygon adjacency and geometry into compact NumPy arrays."""
    started = time.perf_counter()
    face_count = len(mesh.polygons)
    edge_count = len(mesh.edges)
    loop_count = len(mesh.loops)

    if face_count:
        face_areas = _read_mesh_array(mesh.polygons, "area", np.float64)
        face_normals = _read_mesh_array(mesh.polygons, "normal", np.float64, 3).reshape((-1, 3))
        face_centers = _read_mesh_array(mesh.polygons, "center", np.float64, 3).reshape((-1, 3))
    else:
        face_areas = np.empty(0, dtype=np.float64)
        face_normals = np.empty((0, 3), dtype=np.float64)
        face_centers = np.empty((0, 3), dtype=np.float64)

    loop_edge_indices = _read_mesh_array(mesh.loops, "edge_index", np.int32)
    loop_vertex_indices = _read_mesh_array(mesh.loops, "vertex_index", np.int32)
    face_loop_counts = _read_mesh_array(mesh.polygons, "loop_total", np.int32)
    if int(np.sum(face_loop_counts, dtype=np.int64)) != loop_count:
        raise RuntimeError("Mesh polygon loops are inconsistent; update the mesh and retry")

    if loop_count:
        loop_face_indices = np.repeat(np.arange(face_count, dtype=np.int32), face_loop_counts)
        order = np.argsort(loop_edge_indices, kind="stable")
        sorted_edge_indices = loop_edge_indices[order]
        sorted_face_indices = loop_face_indices[order]
        starts = np.r_[0, np.flatnonzero(sorted_edge_indices[1:] != sorted_edge_indices[:-1]) + 1]
        counts = np.diff(np.r_[starts, loop_count])
        grouped_edge_indices = sorted_edge_indices[starts]
        manifold_groups = counts == 2
        boundary_groups = counts == 1
        nonmanifold_groups = counts > 2
        edge_indices = grouped_edge_indices[manifold_groups].astype(np.int32, copy=False)
        face_a = sorted_face_indices[starts[manifold_groups]].astype(np.int32, copy=False)
        face_b = sorted_face_indices[starts[manifold_groups] + 1].astype(np.int32, copy=False)
        face_a_loop_indices = order[starts[manifold_groups]]
        face_a_edge_vertices = loop_vertex_indices[face_a_loop_indices]
        boundary_edge_count = int(np.count_nonzero(boundary_groups))
        nonmanifold_edge_count = int(np.count_nonzero(nonmanifold_groups))
        attached_edge_count = int(len(grouped_edge_indices))
    else:
        edge_indices = np.empty(0, dtype=np.int32)
        face_a = np.empty(0, dtype=np.int32)
        face_b = np.empty(0, dtype=np.int32)
        face_a_edge_vertices = np.empty(0, dtype=np.int32)
        boundary_edge_count = 0
        nonmanifold_edge_count = 0
        attached_edge_count = 0

    vertex_coordinates = _read_mesh_array(mesh.vertices, "co", np.float64, 3).reshape((-1, 3))
    edge_vertices = _read_mesh_array(mesh.edges, "vertices", np.int32, 2).reshape((-1, 2))
    if matrix_world is not None:
        transform = np.asarray(matrix_world, dtype=np.float64)
        linear = transform[:3, :3]
        try:
            inverse_transpose = np.linalg.inv(linear).T
            determinant = abs(float(np.linalg.det(linear)))
            face_normals_unscaled = face_normals @ inverse_transpose.T
            normal_lengths = np.linalg.norm(face_normals_unscaled, axis=1)
            face_areas = face_areas * determinant * normal_lengths
            face_normals = face_normals_unscaled / np.maximum(normal_lengths[:, None], 1e-12)
            vertex_coordinates = vertex_coordinates @ linear.T + transform[:3, 3]
            face_centers = face_centers @ linear.T + transform[:3, 3]
        except np.linalg.LinAlgError:
            # Zero-scale transforms cannot produce a stable world-space normal.
            # Use local geometry for this analysis and leave the mesh untouched.
            pass
    all_edge_lengths = np.zeros(edge_count, dtype=np.float64)
    if edge_count:
        edge_deltas = vertex_coordinates[edge_vertices[:, 1]] - vertex_coordinates[edge_vertices[:, 0]]
        all_edge_lengths = np.linalg.norm(edge_deltas, axis=1)
    edge_lengths = all_edge_lengths[edge_indices] if len(edge_indices) else np.empty(0, dtype=np.float64)

    if len(edge_indices):
        normal_dot = np.einsum("ij,ij->i", face_normals[face_a], face_normals[face_b])
        dihedral_angles = np.arccos(np.clip(normal_dot, -1.0, 1.0))
        edge_vertex_pairs = edge_vertices[edge_indices]
        edge_orientation = np.where(
            face_a_edge_vertices == edge_vertex_pairs[:, 0],
            1.0,
            -1.0,
        )
        oriented_edge_vectors = (
            vertex_coordinates[edge_vertex_pairs[:, 1]]
            - vertex_coordinates[edge_vertex_pairs[:, 0]]
        ) * edge_orientation[:, None]
        oriented_edge_vectors /= np.maximum(
            np.linalg.norm(oriented_edge_vectors, axis=1)[:, None],
            1.0e-12,
        )
        normal_cross = np.cross(face_normals[face_a], face_normals[face_b])
        signed_dihedral_angles = np.arctan2(
            np.einsum("ij,ij->i", oriented_edge_vectors, normal_cross),
            normal_dot,
        )
        adjacent_face_scale = 0.5 * (
            np.sqrt(np.maximum(face_areas[face_a], 0.0))
            + np.sqrt(np.maximum(face_areas[face_b], 0.0))
        )
        edge_scale_ratio = edge_lengths / np.maximum(adjacent_face_scale, 1.0e-12)
        narrowness = np.clip((0.8 - edge_scale_ratio) / 0.8, 0.0, 1.0)
    else:
        dihedral_angles = np.empty(0, dtype=np.float64)
        signed_dihedral_angles = np.empty(0, dtype=np.float64)
        narrowness = np.empty(0, dtype=np.float64)

    all_existing_seams = _read_mesh_array(mesh.edges, "use_seam", np.bool_)
    generated_seams, _previous_seams, managed_state_current = _managed_seam_attributes(mesh)
    if not managed_state_current:
        generated_seams = np.zeros(edge_count, dtype=np.bool_)
    user_seams = all_existing_seams & ~generated_seams
    existing_seams = user_seams[edge_indices] if len(edge_indices) else np.empty(0, dtype=np.bool_)
    loose_edge_count = max(0, edge_count - attached_edge_count)
    world_bounds = (
        (np.min(vertex_coordinates, axis=0), np.max(vertex_coordinates, axis=0))
        if len(vertex_coordinates)
        else (np.zeros(3, dtype=np.float64), np.zeros(3, dtype=np.float64))
    )

    if deadline is not None and time.perf_counter() >= deadline:
        raise TimeoutError("Adaptive Seams reached its processing time limit during mesh analysis")

    return {
        "face_count": face_count,
        "edge_count": edge_count,
        "edge_indices": edge_indices,
        "face_a": face_a,
        "face_b": face_b,
        "edge_lengths": edge_lengths,
        "all_edge_lengths": all_edge_lengths,
        "dihedral_angles": dihedral_angles,
        "signed_dihedral_angles": signed_dihedral_angles,
        "narrowness": narrowness,
        "face_areas": face_areas,
        "face_centers": face_centers,
        "world_bounds": world_bounds,
        "existing_seams": existing_seams,
        "all_existing_seams": user_seams,
        "boundary_edge_count": boundary_edge_count,
        "nonmanifold_edge_count": nonmanifold_edge_count,
        "loose_edge_count": loose_edge_count,
        "analysis_seconds": time.perf_counter() - started,
    }


def _spatial_grid_fixed_seams(graph, props, offsets=(0.0, 0.0, 0.0)):
    edge_count = len(graph["edge_indices"])
    if edge_count == 0 or graph["face_count"] == 0:
        return np.zeros(edge_count, dtype=np.bool_)

    dimensions = np.asarray((
        props.hybrid_grid_cols,
        props.hybrid_grid_rows,
        props.hybrid_grid_levels,
    ), dtype=np.int32)
    minimum, maximum = graph["world_bounds"]
    extent = maximum - minimum
    usable_extent = np.where(extent > 1e-12, extent, 1.0)
    normalized = (graph["face_centers"] - minimum) / usable_extent
    grid_coordinates = np.floor(
        normalized * dimensions[None, :] - np.asarray(offsets, dtype=np.float64)[None, :]
    ).astype(np.int64)
    grid_coordinates = np.minimum(np.maximum(grid_coordinates, 0), dimensions[None, :] - 1)
    region_ids = (
        (grid_coordinates[:, 0] * int(dimensions[1]) + grid_coordinates[:, 1])
        * int(dimensions[2])
        + grid_coordinates[:, 2]
    )
    return region_ids[graph["face_a"]] != region_ids[graph["face_b"]]


def _segment_mesh(graph, props, target_islands=None, deadline=None, fixed_seams=None):
    target = target_islands if target_islands is not None else props.adaptive_island_count_preference
    minimum_area = float(np.sum(graph["face_areas"])) * (props.adaptive_minimum_island_area / 100.0)
    if fixed_seams is None:
        fixed_seams = np.zeros(len(graph["edge_indices"]), dtype=np.bool_)
    segmentation = adaptive_seams_core.segment_face_graph(
        face_count=graph["face_count"],
        edge_indices=graph["edge_indices"],
        face_a=graph["face_a"],
        face_b=graph["face_b"],
        edge_lengths=graph["edge_lengths"],
        dihedral_angles=graph["dihedral_angles"],
        signed_dihedral_angles=graph["signed_dihedral_angles"],
        narrowness=graph["narrowness"],
        face_areas=graph["face_areas"],
        face_centers=graph["face_centers"],
        existing_seams=graph["existing_seams"],
        fixed_seams=fixed_seams,
        target_islands=target,
        feature_angle=props.adaptive_feature_angle,
        curvature_sensitivity=props.adaptive_curvature_sensitivity,
        concavity_sensitivity=props.adaptive_concavity_sensitivity,
        narrowness_sensitivity=props.adaptive_narrowness_sensitivity,
        minimum_island_area=minimum_area,
        seam_length_weight=props.adaptive_seam_length_weight,
        feature_preservation_weight=props.adaptive_feature_preservation_weight,
        preserve_existing=props.adaptive_preserve_existing_seams,
        deadline=deadline,
    )

    seam_flags = np.zeros(graph["edge_count"], dtype=np.bool_)
    # Existing manual cuts remain in the output even when the user asks the
    # segmentation to ignore them as chart barriers.
    seam_flags[:] = graph["all_existing_seams"]
    seam_indices = segmentation["seam_edge_indices"]
    if len(seam_indices):
        seam_flags[seam_indices] = True

    face_areas = graph["face_areas"]
    if segmentation["chart_count"] and len(face_areas):
        island_areas = np.bincount(
            segmentation["face_labels"], weights=face_areas,
            minlength=segmentation["chart_count"],
        )
        island_areas = island_areas[island_areas > 0.0]
    else:
        island_areas = np.empty(0, dtype=np.float64)

    seam_count = int(np.count_nonzero(seam_flags))
    manual_seam_count = int(np.count_nonzero(graph["all_existing_seams"]))
    generated_seam_count = int(np.count_nonzero(seam_flags & ~graph["all_existing_seams"]))
    seam_length = float(np.sum(graph["all_edge_lengths"][seam_flags]))
    total_area = float(np.sum(face_areas))
    total_edge_length = float(np.sum(graph["all_edge_lengths"]))
    metrics = {
        "stage": "before_unwrap",
        "faces": graph["face_count"],
        "vertices": 0,
        "topology_boundary_edges": graph["boundary_edge_count"],
        "nonmanifold_edges": graph["nonmanifold_edge_count"],
        "loose_edges": graph["loose_edge_count"],
        "seam_count": seam_count,
        "manual_seam_count": manual_seam_count,
        "generated_seam_count": generated_seam_count,
        "seam_length": seam_length,
        "normalized_seam_length": seam_length / max(math.sqrt(total_area), 1e-12),
        "seam_length_over_total_edge_length": seam_length / max(total_edge_length, 1e-12),
        "charts_from_face_graph": segmentation["chart_count"],
        "requested_charts": segmentation["requested_chart_count"],
        "effective_chart_target": segmentation["effective_chart_target"],
        "source_face_components": segmentation["source_component_count"],
        "surface_area": total_area,
        "island_area_min": float(np.min(island_areas)) if len(island_areas) else 0.0,
        "island_area_mean": float(np.mean(island_areas)) if len(island_areas) else 0.0,
        "island_area_max": float(np.max(island_areas)) if len(island_areas) else 0.0,
        "mean_feature_saliency": segmentation["mean_feature_saliency"],
        "mean_cut_feature_saliency": segmentation["mean_cut_feature_saliency"],
        "mean_concavity_saliency": segmentation["mean_concavity_saliency"],
        "mean_narrowness_saliency": segmentation["mean_narrowness_saliency"],
        "hybrid_grid_boundaries": int(np.count_nonzero(fixed_seams)),
        "grid_boundary_offsets": None,
        "mesh_analysis_seconds": graph["analysis_seconds"],
        "segmentation_seconds": segmentation.get("elapsed_seconds", 0.0),
        "packing": {"status": "not run", "occupancy": None},
    }
    return {"seam_flags": seam_flags, "segmentation": segmentation, "metrics": metrics}


def _read_seams(mesh):
    return _read_mesh_array(mesh.edges, "use_seam", np.bool_)


def _write_seams(mesh, seam_flags):
    if len(seam_flags) != len(mesh.edges):
        raise RuntimeError("Seam output does not match the mesh edge count")
    mesh.edges.foreach_set("use_seam", np.asarray(seam_flags, dtype=np.bool_))
    mesh.update()


def _acquire_writable_mesh(obj):
    if obj.library is not None:
        raise RuntimeError("Linked objects cannot receive local seam changes")
    source = obj.data
    mesh_is_editable = getattr(source, "is_editable", True)
    if source.users > 1 or source.library is not None or not mesh_is_editable:
        working = source.copy()
        working.name = f"{source.name} Adaptive Seams"
        obj.data = working
        return source, working, True
    return source, source, False


def _restore_mesh_data(obj, source, working, copied):
    if copied and obj.data is working:
        obj.data = source
        if working.users == 0:
            bpy.data.meshes.remove(working)


def _apply_seam_result(obj, result):
    source, working, copied = _acquire_writable_mesh(obj)
    try:
        _apply_managed_seams(working, result["seam_flags"])
    except Exception:
        _restore_mesh_data(obj, source, working, copied)
        raise
    return source, working, copied


def _set_object_mode(obj, mode):
    if obj.mode != mode:
        bpy.ops.object.mode_set(mode=mode)


def _compute_candidate(mesh, graph, props, target_islands, deadline, grid_offsets=(0.0, 0.0, 0.0)):
    fixed_seams = (
        _spatial_grid_fixed_seams(graph, props, grid_offsets)
        if props.seam_method == "HYBRID"
        else np.zeros(len(graph["edge_indices"]), dtype=np.bool_)
    )
    result = _segment_mesh(
        graph,
        props,
        target_islands=target_islands,
        deadline=deadline,
        fixed_seams=fixed_seams,
    )
    result["metrics"]["vertices"] = len(mesh.vertices)
    result["metrics"]["seam_method"] = props.seam_method
    result["metrics"]["grid_boundary_offsets"] = list(grid_offsets) if props.seam_method == "HYBRID" else None
    result["metrics"]["algorithm"] = (
        "MeshForge Hybrid Seams" if props.seam_method == "HYBRID"
        else "MeshForge Adaptive Seams"
    )
    return result


def _collect_unwrap_metrics(bm, uv_layer, uv_stats):
    from .op_uv import _area_3d, _face_area_ratio
    from .uv_utils import _get_uv_islands

    islands = _get_uv_islands(bm, uv_layer)
    areas = [_area_3d(faces) for faces in islands]
    degenerate = sum(1 for face in bm.faces if _face_area_ratio(face, uv_layer) is None)
    uv_stats["faces"] = len(bm.faces)
    uv_stats["island_area_min"] = min(areas) if areas else 0.0
    uv_stats["island_area_mean"] = sum(areas) / len(areas) if areas else 0.0
    uv_stats["island_area_max"] = max(areas) if areas else 0.0
    uv_stats["degenerate_uv_faces"] = degenerate
    uv_stats["angular_distortion"] = None
    uv_stats["uv_overlap_faces"] = None
    uv_stats["packing_occupancy"] = None
    uv_stats["packing_stage"] = "not run"
    return uv_stats


def _candidate_variants(props, face_count):
    target_offsets = (0, 1, -1, 2, -2)
    shift = float(props.hybrid_boundary_shift) if props.seam_method == "HYBRID" else 0.0
    grid_offsets = (
        (0.0, 0.0, 0.0),
        (shift, 0.0, 0.0),
        (-shift, 0.0, 0.0),
        (0.0, shift, 0.0),
        (0.0, -shift, 0.0),
    )
    seen = set()
    for index in range(max(1, min(5, int(props.adaptive_max_iterations)))):
        target = max(
            1,
            min(
                face_count,
                int(props.adaptive_island_count_preference) + target_offsets[index],
            ),
        )
        variant = (target, grid_offsets[index])
        if variant not in seen:
            seen.add(variant)
            yield variant


def _generate_and_unwrap(context, obj, props, graph, deadline):
    from .op_uv import _collect_uv_stats, _run_native_uv_method

    mesh = obj.data
    std_props = context.scene.uav_std_uv_props
    original_mode = obj.mode
    old_active_index = mesh.uv_layers.active_index if len(mesh.uv_layers) else -1
    old_seam_flags = _read_seams(mesh)
    selection_snapshot = {
        "vertices": _read_mesh_array(mesh.vertices, "select", np.bool_),
        "edges": _read_mesh_array(mesh.edges, "select", np.bool_),
        "polygons": _read_mesh_array(mesh.polygons, "select", np.bool_),
    }
    uv_layer = None
    best = None
    candidates_run = 0
    started = time.perf_counter()

    try:
        _set_object_mode(obj, "OBJECT")
        uv_layer = mesh.uv_layers.new(name="AdaptiveUV", do_init=False)
        uv_index = len(mesh.uv_layers) - 1
        mesh.uv_layers.active_index = uv_index
        uv_zero = np.zeros(len(mesh.loops) * 2, dtype=np.float32)

        for target, grid_offsets in _candidate_variants(props, graph["face_count"]):
            if candidates_run and time.perf_counter() >= deadline:
                break
            candidate = _compute_candidate(
                mesh, graph, props, target, deadline, grid_offsets=grid_offsets,
            )
            _write_seams(mesh, candidate["seam_flags"])
            mesh.uv_layers[uv_index].data.foreach_set("uv", uv_zero)
            mesh.update()
            _set_object_mode(obj, "EDIT")

            bm = bmesh.from_edit_mesh(mesh)
            uv_layer_bm = bm.loops.layers.uv.active
            if uv_layer_bm is None:
                raise RuntimeError("Blender did not activate the AdaptiveUV layer")
            bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
            bpy.ops.mesh.select_all(action="SELECT")
            method_name = _run_native_uv_method(obj, std_props)

            bm = bmesh.from_edit_mesh(mesh)
            uv_layer_bm = bm.loops.layers.uv.active
            uv_stats = _collect_uv_stats(bm, uv_layer_bm)
            uv_stats = _collect_unwrap_metrics(bm, uv_layer_bm, uv_stats)
            score = adaptive_seams_core.score_uv_candidate(
                uv_stats,
                candidate["segmentation"],
                target,
            )
            bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
            _set_object_mode(obj, "OBJECT")

            uv_coordinates = np.empty(len(mesh.uv_layers[uv_index].data) * 2, dtype=np.float32)
            mesh.uv_layers[uv_index].data.foreach_get("uv", uv_coordinates)
            candidates_run += 1
            candidate_metrics = dict(candidate["metrics"])
            candidate_metrics.update(uv_stats)
            candidate_metrics.update(score)
            candidate_metrics.update({
                "stage": "before_packing",
                "unwrap_method": method_name,
                "candidate_target_islands": target,
                "grid_boundary_offsets": candidate["metrics"]["grid_boundary_offsets"],
                "iterations_run": candidates_run,
                "candidate_score": score["score"],
                "processing_seconds": time.perf_counter() - started,
                "packing": {"status": "not run", "occupancy": None},
                "before_packing": {
                    "islands": uv_stats["islands"],
                    "coverage_percent": uv_stats["coverage"],
                    "average_stretch": uv_stats["avg_stretch"],
                    "average_density": uv_stats["avg_density"],
                    "minimum_density": uv_stats["min_density"],
                    "maximum_density": uv_stats["max_density"],
                    "flipped_faces": uv_stats["flipped"],
                    "out_of_bounds_faces": uv_stats["out_of_bounds"],
                },
                "after_packing": None,
            })
            candidate_state = {
                "result": candidate,
                "uv_coordinates": uv_coordinates,
                "metrics": candidate_metrics,
                "score": score["score"],
                "target": target,
            }
            if best is None or candidate_state["score"] < best["score"]:
                best = candidate_state

            if (
                uv_stats["avg_stretch"] <= props.adaptive_distortion_threshold
                and uv_stats["flipped"] == 0
                and uv_stats["degenerate_uv_faces"] == 0
            ):
                break
            if std_props.unwrap_method == "SMART":
                # Smart UV Project chooses its own chart layout, so changing the
                # input seams cannot improve this comparison.
                break

        if best is None:
            raise TimeoutError("No Adaptive Seams candidate completed before the time limit")

        _set_object_mode(obj, "OBJECT")
        mesh.uv_layers[uv_index].data.foreach_set("uv", best["uv_coordinates"])
        mesh.uv_layers.active_index = uv_index
        _apply_managed_seams(
            mesh,
            best["result"]["seam_flags"],
            previous_seams=old_seam_flags,
        )
        mesh.update()
        best["metrics"]["iterations_run"] = candidates_run
        best["metrics"]["processing_seconds"] = time.perf_counter() - started
        best["metrics"]["distortion_threshold_met"] = (
            best["metrics"]["avg_stretch"] <= props.adaptive_distortion_threshold
            and best["metrics"]["flipped"] == 0
            and best["metrics"]["degenerate_uv_faces"] == 0
        )
        return best["metrics"]
    except Exception:
        if obj.mode != "OBJECT":
            _set_object_mode(obj, "OBJECT")
        if uv_layer is not None:
            current_layer = mesh.uv_layers.get(uv_layer.name)
            if current_layer is not None:
                mesh.uv_layers.remove(current_layer)
        if old_active_index >= 0 and len(mesh.uv_layers):
            mesh.uv_layers.active_index = min(old_active_index, len(mesh.uv_layers) - 1)
        _write_seams(mesh, old_seam_flags)
        mesh.update()
        raise
    finally:
        if obj.mode != original_mode:
            _set_object_mode(obj, original_mode)
        for collection_name, selection in selection_snapshot.items():
            collection = getattr(mesh, collection_name)
            if len(collection) == len(selection):
                collection.foreach_set("select", selection)
        mesh.update()


def _store_metrics(props, metrics, obj=None):
    props.adaptive_last_summary = (
        f"{metrics.get('seam_count', 0):,} seams | "
        f"{metrics.get('charts_from_face_graph', metrics.get('islands', 0)):,} charts"
    )
    props.adaptive_last_metrics_json = json.dumps(
        metrics, ensure_ascii=False, allow_nan=False, indent=2,
    )
    if obj is not None:
        props.adaptive_last_object = obj


def _metric_report(metrics):
    algorithm = metrics.get("algorithm", "MeshForge Adaptive Seams")
    return (
        f"{algorithm}: {metrics.get('seam_count', 0):,} seams, "
        f"{metrics.get('charts_from_face_graph', metrics.get('islands', 0)):,} charts, "
        f"{metrics.get('normalized_seam_length', 0.0):.4f} normalized length."
    )


class _AdaptiveSeamOperator:
    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == "MESH"

    def _prepare(self, context):
        obj = context.active_object
        props = context.scene.uav_props
        original_mode = obj.mode
        _set_object_mode(obj, "OBJECT")
        source, mesh, copied = _acquire_writable_mesh(obj)
        return obj, props, original_mode, source, mesh, copied


class UAV_OT_generate_adaptive_seams(_AdaptiveSeamOperator, Operator):
    """Generate selected Adaptive or Hybrid seams without UV unwrapping."""

    bl_idname = "uav.generate_adaptive_seams"
    bl_label = "Generate Seams"
    bl_description = "Create Adaptive or Hybrid seams without changing mesh topology or existing UV maps"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = context.active_object
        props = context.scene.uav_props
        original_mode = obj.mode
        source = working = None
        copied = False
        started = time.perf_counter()
        deadline = started + props.adaptive_max_processing_time
        try:
            _set_object_mode(obj, "OBJECT")
            source, working, copied = _acquire_writable_mesh(obj)
            _discard_stale_managed_seam_state(working)
            graph = _build_mesh_graph(working, matrix_world=obj.matrix_world, deadline=deadline)
            result = _compute_candidate(
                working, graph, props,
                props.adaptive_island_count_preference,
                deadline,
            )
            generated_count = _apply_managed_seams(working, result["seam_flags"])
            result["metrics"].update({
                "processing_seconds": time.perf_counter() - started,
                "before_packing": {"status": "unwrap not run"},
                "after_packing": None,
                "parameters": {
                    "feature_angle_degrees": props.adaptive_feature_angle,
                    "curvature_sensitivity": props.adaptive_curvature_sensitivity,
                    "concavity_sensitivity": props.adaptive_concavity_sensitivity,
                    "narrowness_sensitivity": props.adaptive_narrowness_sensitivity,
                    "island_count_preference": props.adaptive_island_count_preference,
                    "minimum_island_area_percent": props.adaptive_minimum_island_area,
                    "seam_length_weight": props.adaptive_seam_length_weight,
                    "feature_preservation_weight": props.adaptive_feature_preservation_weight,
                    "preserve_existing_seams": props.adaptive_preserve_existing_seams,
                    "seam_method": props.seam_method,
                    "hybrid_grid_cells": [
                        props.hybrid_grid_cols,
                        props.hybrid_grid_rows,
                        props.hybrid_grid_levels,
                    ] if props.seam_method == "HYBRID" else None,
                },
            })
            result["metrics"]["generated_seam_count"] = generated_count
            _store_metrics(props, result["metrics"], obj=obj)
            self.report({"INFO"}, _metric_report(result["metrics"]))
        except Exception as exc:
            _restore_mesh_data(obj, source, working, copied)
            self.report({"ERROR"}, f"Adaptive Seams failed; mesh seams were retained: {exc}")
            return {"CANCELLED"}
        finally:
            if obj.mode != original_mode:
                _set_object_mode(obj, original_mode)
        return {"FINISHED"}


class UAV_OT_generate_adaptive_seams_and_unwrap(_AdaptiveSeamOperator, Operator):
    """Generate Adaptive or Hybrid seams and keep the best bounded unwrap candidate."""

    bl_idname = "uav.generate_adaptive_seams_and_unwrap"
    bl_label = "Generate Seams and Unwrap"
    bl_description = "Generate and compare bounded Adaptive or Hybrid seam layouts with the selected native UV method"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = context.active_object
        props = context.scene.uav_props
        original_mode = obj.mode
        source = working = None
        copied = False
        started = time.perf_counter()
        deadline = started + props.adaptive_max_processing_time
        old_seam_flags = None
        try:
            _set_object_mode(obj, "OBJECT")
            source, working, copied = _acquire_writable_mesh(obj)
            _discard_stale_managed_seam_state(working)
            old_seam_flags = _read_seams(working)
            graph = _build_mesh_graph(working, matrix_world=obj.matrix_world, deadline=deadline)
            metrics = _generate_and_unwrap(context, obj, props, graph, deadline)
            metrics.update({
                "parameters": {
                    "feature_angle_degrees": props.adaptive_feature_angle,
                    "curvature_sensitivity": props.adaptive_curvature_sensitivity,
                    "concavity_sensitivity": props.adaptive_concavity_sensitivity,
                    "narrowness_sensitivity": props.adaptive_narrowness_sensitivity,
                    "island_count_preference": props.adaptive_island_count_preference,
                    "minimum_island_area_percent": props.adaptive_minimum_island_area,
                    "seam_length_weight": props.adaptive_seam_length_weight,
                    "feature_preservation_weight": props.adaptive_feature_preservation_weight,
                    "preserve_existing_seams": props.adaptive_preserve_existing_seams,
                    "maximum_iterations": props.adaptive_max_iterations,
                    "maximum_processing_time_seconds": props.adaptive_max_processing_time,
                    "distortion_threshold": props.adaptive_distortion_threshold,
                    "seam_method": props.seam_method,
                    "hybrid_grid_cells": [
                        props.hybrid_grid_cols,
                        props.hybrid_grid_rows,
                        props.hybrid_grid_levels,
                    ] if props.seam_method == "HYBRID" else None,
                    "hybrid_boundary_shift": props.hybrid_boundary_shift
                    if props.seam_method == "HYBRID" else None,
                },
            })
            _store_metrics(props, metrics, obj=obj)
            self.report({"INFO"}, _metric_report(metrics) + f" Score {metrics['score']:.4f}.")
        except Exception as exc:
            if obj.mode != "OBJECT":
                _set_object_mode(obj, "OBJECT")
            if working is not None and old_seam_flags is not None and obj.data is working:
                _write_seams(working, old_seam_flags)
            _restore_mesh_data(obj, source, working, copied)
            self.report({"ERROR"}, f"Adaptive Seams / unwrap failed; previous UV maps were kept: {exc}")
            return {"CANCELLED"}
        finally:
            if obj.mode != original_mode:
                _set_object_mode(obj, original_mode)
        return {"FINISHED"}


class UAV_OT_preview_adaptive_seams(_AdaptiveSeamOperator, Operator):
    """Show a non-destructive viewport preview; Enter applies, Esc cancels."""

    bl_idname = "uav.preview_adaptive_seams"
    bl_label = "Preview Adaptive Seams"
    bl_description = "Preview candidate seams in the viewport; press Enter to apply or Esc to cancel"
    bl_options = {"REGISTER", "UNDO"}

    def invoke(self, context, event):
        obj = context.active_object
        if context.area is None or context.area.type != "VIEW_3D":
            self.report({"ERROR"}, "Open the preview from a 3D View")
            return {"CANCELLED"}
        if obj.mode != "OBJECT":
            self.report({"ERROR"}, "Switch to Object Mode before previewing seams")
            return {"CANCELLED"}

        self.obj = obj
        self.props = context.scene.uav_props
        self.original_mesh = obj.data
        deadline = time.perf_counter() + self.props.adaptive_max_processing_time
        try:
            graph = _build_mesh_graph(obj.data, matrix_world=obj.matrix_world, deadline=deadline)
            self.result = _compute_candidate(
                obj.data, graph, self.props,
                self.props.adaptive_island_count_preference,
                deadline,
            )
            seam_indices = np.flatnonzero(self.result["seam_flags"])
            if len(seam_indices) == 0:
                self.report({"INFO"}, "Preview contains no new seams")
                return {"CANCELLED"}

            edge_vertices = _read_mesh_array(obj.data.edges, "vertices", np.int32, 2).reshape((-1, 2))
            if len(seam_indices) > 200000:
                stride = int(math.ceil(len(seam_indices) / 200000.0))
                seam_indices = seam_indices[::stride]
                self.preview_sampled = True
            else:
                self.preview_sampled = False
            vertex_coordinates = _read_mesh_array(obj.data.vertices, "co", np.float32, 3).reshape((-1, 3))
            self.positions = vertex_coordinates[edge_vertices[seam_indices]].reshape((-1, 3))
            self.world_matrix = obj.matrix_world.copy()

            import gpu
            from gpu_extras.batch import batch_for_shader

            self.shader = gpu.shader.from_builtin("UNIFORM_COLOR")
            self.batch = batch_for_shader(self.shader, "LINES", {"pos": self.positions})
            self._draw_handler = bpy.types.SpaceView3D.draw_handler_add(
                self._draw_preview, (), "WINDOW", "POST_VIEW",
            )
            self._preview_area = context.area
            bpy.app.driver_namespace[_PREVIEW_RUNTIME_KEY] = {
                "owner": self,
                "draw_handler": self._draw_handler,
                "area": self._preview_area,
                "object_pointer": int(obj.as_pointer()),
                "mesh_pointer": int(obj.data.as_pointer()),
            }
            self._preview_area.header_text_set("Adaptive Seams preview · Enter applies · Esc cancels")
            self._preview_area.tag_redraw()
            context.window_manager.modal_handler_add(self)
            sampled_note = " (display sample)" if self.preview_sampled else ""
            self.report({"INFO"}, _metric_report(self.result["metrics"]) + sampled_note + " Enter applies; Esc cancels.")
            return {"RUNNING_MODAL"}
        except Exception as exc:
            self.report({"ERROR"}, f"Adaptive Seams preview failed: {exc}")
            self._remove_preview()
            return {"CANCELLED"}

    def _draw_preview(self):
        import gpu

        gpu.matrix.push()
        try:
            gpu.matrix.multiply_matrix(self.world_matrix)
            gpu.state.depth_test_set("LESS_EQUAL")
            gpu.state.line_width_set(2.0)
            self.shader.bind()
            self.shader.uniform_float("color", (1.0, 0.22, 0.04, 1.0))
            self.batch.draw(self.shader)
        finally:
            gpu.state.line_width_set(1.0)
            gpu.state.depth_test_set("NONE")
            gpu.matrix.pop()

    def _remove_preview(self):
        state = bpy.app.driver_namespace.get(_PREVIEW_RUNTIME_KEY)
        if state is not None and state.get("owner") is self:
            clear_adaptive_seam_preview()
            self._draw_handler = None
            self._preview_area = None
            return
        handler = getattr(self, "_draw_handler", None)
        if handler is not None:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(handler, "WINDOW")
            except (ReferenceError, RuntimeError, ValueError):
                pass
            self._draw_handler = None
        area = getattr(self, "_preview_area", None)
        if area is not None:
            try:
                area.header_text_set(None)
                area.tag_redraw()
            except ReferenceError:
                pass

    def modal(self, context, event):
        state = bpy.app.driver_namespace.get(_PREVIEW_RUNTIME_KEY)
        try:
            source_is_current = (
                state is not None
                and state.get("owner") is self
                and self.obj.as_pointer() == state.get("object_pointer")
                and self.obj.data.as_pointer() == state.get("mesh_pointer")
                and context.view_layer.objects.active is self.obj
            )
        except ReferenceError:
            source_is_current = False
        if not source_is_current:
            self._remove_preview()
            return {"CANCELLED"}
        if event.type in {"ESC", "RIGHTMOUSE"}:
            self._remove_preview()
            return {"CANCELLED"}
        if event.type in {"RET", "NUMPAD_ENTER"} and event.value == "PRESS":
            self._remove_preview()
            if self.obj.data is not self.original_mesh:
                self.report({"ERROR"}, "The preview source changed; generate seams again")
                return {"CANCELLED"}
            source = working = None
            copied = False
            try:
                source, working, copied = _acquire_writable_mesh(self.obj)
                _discard_stale_managed_seam_state(working)
                generated_count = _apply_managed_seams(working, self.result["seam_flags"])
                metrics = dict(self.result["metrics"])
                metrics.update({
                    "algorithm": metrics.get("algorithm", "MeshForge Adaptive Seams"),
                    "stage": "before_unwrap",
                    "preview_sampled": self.preview_sampled,
                    "generated_seam_count": generated_count,
                })
                _store_metrics(context.scene.uav_props, metrics, obj=self.obj)
                self.report({"INFO"}, _metric_report(metrics))
                return {"FINISHED"}
            except Exception as exc:
                _restore_mesh_data(self.obj, source, working, copied)
                self.report({"ERROR"}, f"Could not apply preview seams: {exc}")
                return {"CANCELLED"}
        if context.area is not None:
            context.area.tag_redraw()
        return {"PASS_THROUGH"}


class UAV_OT_clear_adaptive_seam_preview(Operator):
    bl_idname = "uav.clear_adaptive_seam_preview"
    bl_label = "Clear Adaptive Seam Preview"
    bl_description = "Remove only the temporary seam preview and its viewport handler"
    bl_options = {"REGISTER"}

    def execute(self, _context):
        clear_adaptive_seam_preview()
        self.report({"INFO"}, "Adaptive seam preview cleared; mesh seams were not changed.")
        return {"FINISHED"}


class UAV_OT_restore_adaptive_seams(Operator):
    bl_idname = "uav.restore_adaptive_seams"
    bl_label = "Restore Previous Seams"
    bl_description = "Restore the seam flags that were present before the last MeshForge seam apply"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == "MESH" and obj.mode == "OBJECT"

    def execute(self, context):
        try:
            _restore_previous_seams(context.active_object.data)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        self.report({"INFO"}, "Previous seam flags restored.")
        return {"FINISHED"}


class UAV_OT_remove_generated_adaptive_seams(Operator):
    bl_idname = "uav.remove_generated_adaptive_seams"
    bl_label = "Remove Generated Seams"
    bl_description = "Remove only MeshForge-owned seam edges; preserve manual seams"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == "MESH" and obj.mode == "OBJECT"

    def execute(self, context):
        try:
            _remove_generated_seams(context.active_object.data)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        self.report({"INFO"}, "Generated seam flags removed; manual seams were retained.")
        return {"FINISHED"}


class UAV_OT_export_adaptive_seam_metrics(Operator):
    """Export the last Adaptive Seams metrics as JSON or CSV."""

    bl_idname = "uav.export_adaptive_seam_metrics"
    bl_label = "Export Adaptive Seam Metrics"
    bl_description = "Export the latest Adaptive Seams and unwrap metrics"
    bl_options = {"REGISTER"}

    filepath: StringProperty(name="File Path", subtype="FILE_PATH")
    export_format: EnumProperty(
        name="Format",
        items=[("JSON", "JSON", "Nested metrics object"), ("CSV", "CSV", "Metric and value columns")],
        default="JSON",
    )

    def invoke(self, context, event):
        extension = ".json" if self.export_format == "JSON" else ".csv"
        if not self.filepath:
            self.filepath = bpy.path.abspath(f"//adaptive-seam-metrics{extension}")
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        raw = context.scene.uav_props.adaptive_last_metrics_json
        if not raw:
            self.report({"ERROR"}, "Generate Adaptive Seams before exporting metrics")
            return {"CANCELLED"}
        try:
            metrics = json.loads(raw)
            output_path = bpy.path.abspath(self.filepath)
            os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
            if self.export_format == "JSON":
                with open(output_path, "w", encoding="utf-8", newline="\n") as stream:
                    json.dump(metrics, stream, ensure_ascii=False, allow_nan=False, indent=2)
                    stream.write("\n")
            else:
                with open(output_path, "w", encoding="utf-8-sig", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(("metric", "value"))
                    for key, value in metrics.items():
                        if isinstance(value, (dict, list)):
                            value = json.dumps(value, ensure_ascii=False, allow_nan=False)
                        writer.writerow((key, value))
        except Exception as exc:
            self.report({"ERROR"}, f"Could not export Adaptive Seams metrics: {exc}")
            return {"CANCELLED"}
        self.report({"INFO"}, f"Adaptive Seams metrics exported to {self.filepath}")
        return {"FINISHED"}
