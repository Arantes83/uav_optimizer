"""Modal Blender integration for the official AutoRemesher CLI."""

from array import array
import json
from pathlib import Path
import time

import bpy
import numpy as np
from bpy.props import FloatProperty, IntProperty, StringProperty
from bpy.types import Operator

try:
    from . import autoremesher_core, autoremesher_runtime, mesh_health
except ImportError:
    import autoremesher_core
    import autoremesher_runtime
    import mesh_health


EXPORT_VERTICES_PER_TICK = 25000
EXPORT_FACES_PER_TICK = 25000
DEGENERATE_AREA_EPSILON = 1.0e-12
_ACTIVE_AUTO_OPERATORS = []


def _numpy_matrix(matrix):
    return np.asarray(matrix, dtype=np.float64)


def _world_surface_metrics(mesh, world_matrix_values):
    """Measure Blender's polygon areas in world space without a fan approximation."""
    polygon_count = len(mesh.polygons)
    area_buffer = array('f', [0.0]) * polygon_count
    normal_buffer = array('f', [0.0]) * (polygon_count * 3)
    mesh.polygons.foreach_get("area", area_buffer)
    mesh.polygons.foreach_get("normal", normal_buffer)

    local_areas = np.frombuffer(area_buffer, dtype=np.float32).astype(np.float64)
    local_normals = np.frombuffer(normal_buffer, dtype=np.float32).astype(np.float64).reshape((-1, 3))
    linear_transform = world_matrix_values[:3, :3]
    try:
        inverse_transform = np.linalg.inv(linear_transform)
    except np.linalg.LinAlgError as exc:
        raise ValueError("The evaluated source has a singular world transform.") from exc

    determinant = abs(float(np.linalg.det(linear_transform)))
    area_scale = determinant * np.linalg.norm(local_normals @ inverse_transform, axis=1)
    world_areas = local_areas * area_scale
    if not np.isfinite(world_areas).all():
        raise ValueError("The evaluated source has a non-finite surface area.")

    return (
        float(world_areas.sum(dtype=np.float64)),
        int(np.count_nonzero(world_areas <= DEGENERATE_AREA_EPSILON)),
    )


def _read_evaluated_geometry(context, source_obj):
    depsgraph = context.evaluated_depsgraph_get()
    evaluated_obj = source_obj.evaluated_get(depsgraph)
    evaluated_mesh = evaluated_obj.to_mesh(preserve_all_data_layers=False, depsgraph=depsgraph)
    try:
        vertex_count = len(evaluated_mesh.vertices)
        edge_count = len(evaluated_mesh.edges)
        face_count = len(evaluated_mesh.polygons)
        if vertex_count == 0 or face_count == 0:
            raise ValueError("The evaluated source has no surface faces.")

        vertex_buffer = array('f', [0.0]) * (vertex_count * 3)
        evaluated_mesh.vertices.foreach_get("co", vertex_buffer)
        coordinates = np.frombuffer(vertex_buffer, dtype=np.float32).astype(np.float64).reshape((-1, 3))
        world_matrix = evaluated_obj.matrix_world.copy()
        matrix_values = _numpy_matrix(world_matrix)
        coordinates = coordinates @ matrix_values[:3, :3].T + matrix_values[:3, 3]
        if not np.isfinite(coordinates).all():
            raise ValueError("The evaluated source contains non-finite vertex coordinates.")

        loop_vertex_buffer = array('i', [0]) * len(evaluated_mesh.loops)
        loop_edge_buffer = array('i', [0]) * len(evaluated_mesh.loops)
        evaluated_mesh.loops.foreach_get("vertex_index", loop_vertex_buffer)
        evaluated_mesh.loops.foreach_get("edge_index", loop_edge_buffer)
        loop_vertex_indices = np.frombuffer(loop_vertex_buffer, dtype=np.int32).copy()
        loop_edge_indices = np.frombuffer(loop_edge_buffer, dtype=np.int32).copy()

        loop_start_buffer = array('i', [0]) * face_count
        loop_total_buffer = array('i', [0]) * face_count
        evaluated_mesh.polygons.foreach_get("loop_start", loop_start_buffer)
        evaluated_mesh.polygons.foreach_get("loop_total", loop_total_buffer)
        loop_starts = np.frombuffer(loop_start_buffer, dtype=np.int32).copy()
        loop_totals = np.frombuffer(loop_total_buffer, dtype=np.int32).copy()

        edge_valence = np.bincount(loop_edge_indices, minlength=edge_count)
        vertex_use = np.bincount(loop_vertex_indices, minlength=vertex_count)
        loose_edges = int(np.count_nonzero(edge_valence == 0))
        loose_vertices = int(np.count_nonzero(vertex_use == 0))
        if loose_edges or loose_vertices:
            raise ValueError(
                f"The evaluated source has {loose_edges} loose edges and {loose_vertices} loose vertices. "
                "Remove loose geometry or run Mesh Pre-Processing first."
            )

        surface_area_bu2, degenerate_faces = _world_surface_metrics(evaluated_mesh, matrix_values)
        if degenerate_faces:
            raise ValueError(
                f"The evaluated source has {degenerate_faces} degenerate faces. "
                "Run Mesh Pre-Processing before retopology."
            )
        if surface_area_bu2 <= 0.0:
            raise ValueError("The evaluated source has no measurable surface area.")

        boundary_edges = int(np.count_nonzero(edge_valence == 1))
        non_manifold_edges = int(np.count_nonzero(edge_valence > 2))
        center = (coordinates.min(axis=0) + coordinates.max(axis=0)) * 0.5
        coordinates -= center

        return {
            "coordinates": np.ascontiguousarray(coordinates),
            "loop_vertex_indices": loop_vertex_indices,
            "loop_starts": loop_starts,
            "loop_totals": loop_totals,
            "source_matrix": world_matrix,
            "center": center,
            "vertex_count": vertex_count,
            "edge_count": edge_count,
            "face_count": face_count,
            "triangle_equivalent_count": int(np.maximum(0, loop_totals - 2).sum(dtype=np.int64)),
            "surface_area_bu2": surface_area_bu2,
            "boundary_edge_count": boundary_edges,
            "non_manifold_edge_count": non_manifold_edges,
        }
    finally:
        evaluated_obj.to_mesh_clear()


def _selection_state(context, source_obj):
    metadata_keys = ("uav_role", "uav_stage", "uav_can_be_bake_source")
    return {
        "selected_names": [obj.name for obj in context.selected_objects],
        "selected_hidden": {obj.name: obj.hide_get() for obj in context.selected_objects},
        "active_name": context.view_layer.objects.active.name if context.view_layer.objects.active else "",
        "source_hidden": source_obj.hide_get(),
        "source_metadata": {
            key: (key in source_obj, source_obj.get(key))
            for key in metadata_keys
        },
        "bake_highpoly_object": context.scene.uav_bake_props.highpoly_object,
    }


def _restore_selection(context, state, source_obj):
    for obj in tuple(context.view_layer.objects):
        try:
            obj.select_set(False)
        except (ReferenceError, RuntimeError):
            pass

    for name in state.get("selected_names", []):
        obj = bpy.data.objects.get(name)
        if obj is not None:
            try:
                was_hidden = bool(state.get("selected_hidden", {}).get(name, False))
                obj.hide_set(was_hidden)
                obj.select_set(not was_hidden)
            except (ReferenceError, RuntimeError):
                pass

    active = bpy.data.objects.get(state.get("active_name", ""))
    if active is not None:
        context.view_layer.objects.active = active
    try:
        source_is_valid = source_obj is not None and source_obj.name in bpy.data.objects
    except ReferenceError:
        source_is_valid = False
    if source_is_valid:
        source_obj.hide_set(state.get("source_hidden", False))
        for key, (was_present, value) in state.get("source_metadata", {}).items():
            if was_present:
                source_obj[key] = value
            elif key in source_obj:
                del source_obj[key]

    bake_props = getattr(context.scene, "uav_bake_props", None)
    if bake_props is not None and "bake_highpoly_object" in state:
        bake_props.highpoly_object = state["bake_highpoly_object"]


def _remove_imported_objects(job):
    if not job.get("import_started"):
        return
    for obj in tuple(bpy.data.objects):
        try:
            if obj.as_pointer() not in job.get("objects_before_import", set()):
                bpy.data.objects.remove(obj, do_unlink=True)
        except ReferenceError:
            pass


def _source_bake_reference(source_obj):
    current = source_obj
    visited = set()
    while current is not None and current.name not in visited:
        visited.add(current.name)
        if bool(current.get("uav_can_be_bake_source", False)):
            return current
        source_name = current.get("uav_source_object")
        if not isinstance(source_name, str) or not source_name:
            break
        current = bpy.data.objects.get(source_name)
    return source_obj


def _create_job(
    context,
    source_obj,
    props,
    *,
    target_quads_override=0,
    adaptivity_override=-1.0,
    maximum_seconds_override=0,
):
    runtime_status = autoremesher_runtime.resolve_runtime(context)
    if runtime_status.executable is None:
        raise RuntimeError(runtime_status.message)

    try:
        evaluated = _read_evaluated_geometry(context, source_obj)
        evaluated["source_matrix"].inverted()
    except ValueError:
        raise
    except Exception as exc:
        raise RuntimeError(f"Could not prepare the evaluated source mesh: {exc}") from exc

    scale_length = max(1.0e-12, float(context.scene.unit_settings.scale_length))
    surface_area_m2 = evaluated["surface_area_bu2"] * scale_length * scale_length
    target_quads = (
        int(target_quads_override)
        if int(target_quads_override) > 0
        else autoremesher_core.resolve_target_quads(
            mode=props.target_mode,
            current_triangle_equivalent=evaluated["triangle_equivalent_count"],
            surface_area_m2=surface_area_m2,
            target_quad_count=props.target_quad_count,
            target_ratio=props.target_ratio,
            target_density=props.target_density,
        )
    )
    adaptivity = (
        float(adaptivity_override)
        if float(adaptivity_override) >= 0.0
        else float(props.adaptive_density)
    )
    maximum_seconds = (
        int(maximum_seconds_override)
        if int(maximum_seconds_override) > 0
        else int(props.max_processing_seconds)
    )

    try:
        temp_dir, cli_dir = autoremesher_runtime.create_working_directory()
        input_path = cli_dir / "input.obj"
        output_path = cli_dir / "result.obj"
        report_path = cli_dir / "report.txt"
        log_path = autoremesher_runtime.create_log_path(source_obj.name)
        input_stream = open(input_path, "w", encoding="ascii", newline="\n")
    except Exception:
        if "temp_dir" in locals():
            temp_dir.cleanup()
        raise

    started_at = time.perf_counter()
    return {
        "source_obj": source_obj,
        "source_state": _selection_state(context, source_obj),
        "source_matrix": evaluated["source_matrix"],
        "center": evaluated["center"],
        "coordinates": evaluated["coordinates"],
        "loop_vertex_indices": evaluated["loop_vertex_indices"],
        "loop_starts": evaluated["loop_starts"],
        "loop_totals": evaluated["loop_totals"],
        "source_metrics": {
            "vertex_count": evaluated["vertex_count"],
            "edge_count": evaluated["edge_count"],
            "face_count": evaluated["face_count"],
            "triangle_equivalent_count": evaluated["triangle_equivalent_count"],
            "surface_area_m2": surface_area_m2,
            "boundary_edge_count": evaluated["boundary_edge_count"],
            "non_manifold_edge_count": evaluated["non_manifold_edge_count"],
        },
        "runtime": runtime_status,
        "settings": {
            "target_mode": "QUAD_COUNT" if int(target_quads_override) > 0 else props.target_mode,
            "target_quads": target_quads,
            "target_ratio": float(props.target_ratio),
            "target_density_quads_per_m2": float(props.target_density),
            "target_tolerance_percent": float(props.target_tolerance_percent),
            "edge_scaling": float(props.edge_scaling),
            "sharp_edge_degrees": float(props.sharp_edge_degrees),
            "smooth_normal_degrees": float(props.smooth_normal_degrees),
            "adaptivity": adaptivity,
            "anisotropy": float(props.anisotropy),
            "max_processing_seconds": maximum_seconds,
        },
        "temp_dir": temp_dir,
        "input_path": input_path,
        "output_path": output_path,
        "report_path": report_path,
        "log_path": log_path,
        "input_stream": input_stream,
        "vertex_offset": 0,
        "face_offset": 0,
        "phase": "EXPORT",
        "started_at": started_at,
        "process": None,
        "log_handle": None,
        "objects_before_import": set(),
        "import_started": False,
        "imported_obj": None,
        "collection": None,
        "collection_created": False,
    }


def _write_export_chunk(job):
    stream = job["input_stream"]
    if job["vertex_offset"] == 0 and job["face_offset"] == 0:
        stream.write("# MeshForge UAV evaluated mesh\n")

    coordinates = job["coordinates"]
    if job["vertex_offset"] < len(coordinates):
        start = job["vertex_offset"]
        end = min(len(coordinates), start + EXPORT_VERTICES_PER_TICK)
        chunk = coordinates[start:end]
        stream.writelines(
            f"v {float(x):.9g} {float(y):.9g} {float(z):.9g}\n"
            for x, y, z in chunk
        )
        job["vertex_offset"] = end
        return False

    loop_starts = job["loop_starts"]
    if job["face_offset"] < len(loop_starts):
        start = job["face_offset"]
        end = min(len(loop_starts), start + EXPORT_FACES_PER_TICK)
        starts = loop_starts[start:end]
        totals = job["loop_totals"][start:end]
        loops = job["loop_vertex_indices"]
        for loop_start, loop_total in zip(starts, totals):
            indices = loops[int(loop_start):int(loop_start) + int(loop_total)]
            stream.write("f " + " ".join(str(int(index) + 1) for index in indices) + "\n")
        job["face_offset"] = end
        return False

    stream.close()
    job["input_stream"] = None
    return True


def _start_process(job):
    settings = dict(job["settings"])
    process, log_handle = autoremesher_runtime.start_autoremesher(
        executable=job["runtime"].executable,
        input_path=job["input_path"],
        output_path=job["output_path"],
        report_path=job["report_path"],
        log_path=job["log_path"],
        settings=settings,
    )
    job["process"] = process
    job["log_handle"] = log_handle
    job["phase"] = "PROCESS"


def _tail_log(path, limit=1800):
    text = autoremesher_runtime.read_process_log(path)
    return text[-limit:].strip()


def _import_result(context, job):
    if not job["output_path"].is_file() or job["output_path"].stat().st_size <= 0:
        raise RuntimeError("AutoRemesher completed without creating a non-empty OBJ result.")

    job["objects_before_import"] = {obj.as_pointer() for obj in bpy.data.objects}
    job["import_started"] = True
    try:
        bpy.ops.wm.obj_import(
            filepath=str(job["output_path"]),
            forward_axis='Y',
            up_axis='Z',
            use_split_objects=False,
            use_split_groups=False,
            validate_meshes=True,
        )
    except Exception as exc:
        _remove_imported_objects(job)
        raise RuntimeError(f"Blender could not import the AutoRemesher OBJ: {exc}") from exc

    created = [
        obj for obj in bpy.data.objects
        if obj.as_pointer() not in job["objects_before_import"]
    ]
    mesh_objects = [obj for obj in created if obj.type == 'MESH']
    if len(mesh_objects) != 1 or len(created) != 1:
        _remove_imported_objects(job)
        raise RuntimeError(
            f"Expected one mesh object from the AutoRemesher OBJ; Blender imported {len(mesh_objects)} mesh object(s)."
        )

    output_obj = mesh_objects[0]
    if not output_obj.data.vertices or not output_obj.data.polygons:
        _remove_imported_objects(job)
        raise RuntimeError("The imported AutoRemesher mesh has no surface faces.")
    job["imported_obj"] = output_obj
    return output_obj


def _read_polygon_sizes(mesh):
    values = array('i', [0]) * len(mesh.polygons)
    mesh.polygons.foreach_get("loop_total", values)
    return np.frombuffer(values, dtype=np.int32).astype(np.int64)


def _world_area_m2(mesh, scale_length):
    values = array('f', [0.0]) * len(mesh.polygons)
    mesh.polygons.foreach_get("area", values)
    area_bu2 = float(np.frombuffer(values, dtype=np.float32).sum(dtype=np.float64))
    return area_bu2 * scale_length * scale_length


def _convert_result_to_source_space(output_obj, source_matrix, center):
    inverse = _numpy_matrix(source_matrix.inverted())
    mesh = output_obj.data
    vertex_count = len(mesh.vertices)
    values = array('f', [0.0]) * (vertex_count * 3)
    mesh.vertices.foreach_get("co", values)
    world_coordinates = np.frombuffer(values, dtype=np.float32).astype(np.float64).reshape((-1, 3))
    world_coordinates += center
    local_coordinates = world_coordinates @ inverse[:3, :3].T + inverse[:3, 3]
    mesh.vertices.foreach_set("co", np.ascontiguousarray(local_coordinates, dtype=np.float32).ravel())
    mesh.update()
    output_obj.matrix_world = source_matrix


def _result_collection(context, source_obj):
    base_name = source_obj.name.replace("_QEM", "").replace("_Voxel", "")
    collection_name = f"{base_name}_AutoRemesher"
    collection = bpy.data.collections.get(collection_name)
    created = collection is None
    if collection is None:
        collection = bpy.data.collections.new(collection_name)
        context.scene.collection.children.link(collection)
    return collection, created


def _publish_result(context, props, job, output_obj, cli_report, cli_summary):
    source_obj = job["source_obj"]
    mesh = output_obj.data
    face_sizes = _read_polygon_sizes(mesh)
    target = job["settings"]["target_quads"]
    metrics = autoremesher_core.calculate_face_metrics(
        face_sizes,
        target_quads=target,
        tolerance_percent=job["settings"]["target_tolerance_percent"],
    )
    health = mesh_health.analyze_mesh_health(output_obj)
    if health.degenerate_faces or health.loose_edges or health.loose_vertices:
        raise RuntimeError(
            "The imported result contains degenerate faces or loose geometry. "
            "The source mesh was kept unchanged."
        )

    scale_length = max(1.0e-12, float(context.scene.unit_settings.scale_length))
    area_m2 = _world_area_m2(mesh, scale_length)
    if area_m2 <= 0.0:
        raise RuntimeError("The imported result has no measurable surface area.")
    density = metrics["quad_count"] / area_m2
    processing_seconds = max(0.0, time.perf_counter() - job["started_at"])

    collection, collection_created = _result_collection(context, source_obj)
    job["collection"] = collection
    job["collection_created"] = collection_created
    output_obj.name = f"{source_obj.name.replace('_QEM', '').replace('_Voxel', '')}_AutoRemesher"
    for user_collection in tuple(output_obj.users_collection):
        user_collection.objects.unlink(output_obj)
    collection.objects.link(output_obj)

    _convert_result_to_source_space(output_obj, job["source_matrix"], job["center"])
    output_obj["uav_role"] = "AUTOREMESHER_RESULT"
    output_obj["uav_stage"] = "RETOPO"
    output_obj["uav_source_object"] = source_obj.name
    output_obj["uav_can_continue_pipeline"] = True
    output_obj["uav_can_be_bake_source"] = False
    output_obj["uav_autoremesher_version"] = autoremesher_core.AUTOREMESHER_VERSION
    output_obj["uav_autoremesher_commit"] = autoremesher_core.AUTOREMESHER_COMMIT
    output_obj["uav_autoremesher_target_quads"] = int(target)
    output_obj["uav_autoremesher_actual_quads"] = int(metrics["quad_count"])

    report_data = {
        "component": "AutoRemesher",
        "version": autoremesher_core.AUTOREMESHER_VERSION,
        "upstream_commit": autoremesher_core.AUTOREMESHER_COMMIT,
        "repository": autoremesher_core.AUTOREMESHER_REPOSITORY,
        "source_object": source_obj.name,
        "result_object": output_obj.name,
        "result_collection": collection.name,
        "runtime_executable": str(job["runtime"].executable),
        "log_path": str(job["log_path"]),
        "processing_seconds": processing_seconds,
        "parameters": job["settings"],
        "source_metrics": job["source_metrics"],
        "result_metrics": {
            **metrics,
            "vertex_count": len(mesh.vertices),
            "edge_count": len(mesh.edges),
            "surface_area_m2": area_m2,
            "density_quads_per_m2": density,
            "non_manifold_edge_count": int(health.non_manifold_edges),
            "boundary_edge_count": int(health.boundary_edges),
            "degenerate_face_count": int(health.degenerate_faces),
            "loose_edge_count": int(health.loose_edges),
            "loose_vertex_count": int(health.loose_vertices),
            "component_count": int(health.component_count),
        },
        "native_report": cli_summary,
        "native_report_text": cli_report,
        "measurements": {
            "source_surface_area": "Blender polygon areas transformed to world space with a normal-based affine scale; assumes each input polygon is planar",
            "surface_area": "computed from the imported polygon mesh in world-area units",
            "quad_density": "quad count divided by surface area in square metres",
            "components": "face-connected components from MeshForge mesh health analysis",
        },
    }
    metrics_json = json.dumps(report_data, ensure_ascii=False, indent=2, sort_keys=True)
    output_obj["uav_autoremesher_metrics_json"] = metrics_json
    props.last_metrics_json = metrics_json
    props.last_cli_report = cli_report[-60000:]
    props.last_run_ok = True
    props.last_run_state = 'SUCCEEDED'
    props.last_object_name = output_obj.name
    props.last_log_path = str(job["log_path"])
    props.last_processing_seconds = processing_seconds
    props.last_vertex_count = len(mesh.vertices)
    props.last_edge_count = len(mesh.edges)
    props.last_face_count = metrics["face_count"]
    props.last_quad_count = metrics["quad_count"]
    props.last_triangle_count = metrics["triangle_count"]
    props.last_ngon_count = metrics["ngon_count"]
    props.last_quad_percent = metrics["quad_percent"]
    props.last_area_m2 = area_m2
    props.last_density = density
    props.last_non_manifold_edges = health.non_manifold_edges
    props.last_degenerate_faces = health.degenerate_faces
    props.last_component_count = health.component_count
    props.last_target_error_percent = metrics["target_error_percent"]

    if "uav_source_object" not in source_obj and "uav_stage" not in source_obj:
        source_obj["uav_role"] = "HIGH_SOURCE"
        source_obj["uav_stage"] = "SOURCE"
        source_obj["uav_can_be_bake_source"] = True
    bake_props = context.scene.uav_bake_props
    if bake_props.highpoly_object is None:
        bake_props.highpoly_object = _source_bake_reference(source_obj)

    for obj in tuple(context.view_layer.objects):
        try:
            obj.select_set(False)
        except (ReferenceError, RuntimeError):
            pass
    source_obj.hide_set(True)
    output_obj.hide_set(False)
    output_obj.select_set(True)
    context.view_layer.objects.active = output_obj

    props.last_message = (
        f"Created {metrics['quad_count']:,} quads; target error "
        f"{metrics['target_error_percent']:.1f}%."
    )
    return report_data


def _record_failure(props, message, log_path="", state='FAILED'):
    props.last_run_ok = False
    props.last_run_state = state
    props.last_message = str(message)[:1024]
    props.last_metrics_json = ""
    props.last_cli_report = ""
    props.last_log_path = str(log_path or "")


class UAV_OT_autoremesher_retopo(Operator):
    bl_idname = "uav.autoremesher_retopo"
    bl_label = "Run AutoRemesher"
    bl_description = (
        "Run the official AutoRemesher CLI on an evaluated copy. "
        "The source mesh remains available for baking and rollback"
    )
    bl_options = {'REGISTER', 'UNDO'}

    target_quads_override: IntProperty(
        name="Target Quads Override",
        description="Internal target used by the adaptive retopology controller; zero uses the panel settings",
        default=0,
        min=0,
        max=1000000,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    adaptivity_override: FloatProperty(
        name="Adaptivity Override",
        description="Internal native adaptivity value used by the adaptive retopology controller; negative uses the panel setting",
        default=-1.0,
        min=-1.0,
        max=1.0,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    maximum_seconds_override: IntProperty(
        name="Maximum Time Override",
        description="Internal time limit used by the adaptive retopology controller; zero uses the panel setting",
        default=0,
        min=0,
        max=7200,
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (
            obj is not None
            and obj.type == 'MESH'
            and obj.mode == 'OBJECT'
            and not _ACTIVE_AUTO_OPERATORS
        )

    def _prepare(self, context):
        props = context.scene.uav_autoremesher_props
        props.last_run_state = 'RUNNING'
        props.last_run_ok = False
        self._job = _create_job(
            context,
            context.active_object,
            props,
            target_quads_override=self.target_quads_override,
            adaptivity_override=self.adaptivity_override,
            maximum_seconds_override=self.maximum_seconds_override,
        )
        self._window_manager = context.window_manager
        self._timer = None
        self._failure_reported = False

    def _close_log(self):
        job = getattr(self, "_job", None)
        if job and job.get("log_handle") is not None:
            try:
                job["log_handle"].close()
            except OSError:
                pass
            job["log_handle"] = None

    def _cleanup(self, context, terminate=False, restore=False):
        job = getattr(self, "_job", None)
        if not job:
            return
        process = job.get("process")
        if terminate and process is not None and process.poll() is None:
            try:
                autoremesher_runtime.stop_process(process, grace_seconds=1.0)
            except Exception as exc:
                print(f"AutoRemesher process stop failed: {exc}")
        self._close_log()
        stream = job.get("input_stream")
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
            job["input_stream"] = None

        if restore:
            _remove_imported_objects(job)
            _restore_selection(context, job["source_state"], job.get("source_obj"))

        collection = job.get("collection")
        if job.get("collection_created") and collection is not None and len(collection.objects) == 0:
            try:
                context.scene.collection.children.unlink(collection)
                bpy.data.collections.remove(collection)
            except (RuntimeError, ReferenceError):
                pass

        timer = getattr(self, "_timer", None)
        if timer is not None:
            try:
                self._window_manager.event_timer_remove(timer)
            except (ReferenceError, RuntimeError):
                pass
            self._timer = None

        try:
            _ACTIVE_AUTO_OPERATORS.remove(self)
        except ValueError:
            pass

        workspace = getattr(context, "workspace", None)
        if workspace is not None:
            try:
                workspace.status_text_set(None)
            except (ReferenceError, RuntimeError):
                pass

        temp_dir = job.get("temp_dir")
        if temp_dir is not None:
            try:
                temp_dir.cleanup()
            except OSError as exc:
                print(f"AutoRemesher temporary cleanup failed: {exc}")
            job["temp_dir"] = None

    def _fail(self, context, message, terminate=False):
        job = getattr(self, "_job", None)
        log_path = str(job["log_path"]) if job else ""
        props = context.scene.uav_autoremesher_props
        _record_failure(props, message, log_path)
        self._cleanup(context, terminate=terminate, restore=True)
        self.report({'ERROR'}, str(message))
        return {'CANCELLED'}

    def _write_one_chunk(self):
        if time.perf_counter() - self._job["started_at"] > self._job["settings"]["max_processing_seconds"]:
            raise TimeoutError("AutoRemesher exceeded the maximum processing time while exporting the OBJ.")
        return _write_export_chunk(self._job)

    def _finish_process(self, context):
        job = self._job
        self._close_log()
        report_text, cli_summary = autoremesher_runtime.parse_report_file(job["report_path"])
        return_code = job["process"].returncode
        if return_code != 0:
            tail = _tail_log(job["log_path"])
            detail = f"AutoRemesher exited with code {return_code}."
            if tail:
                detail += " " + tail
            raise RuntimeError(detail)

        output_obj = _import_result(context, job)
        report_data = _publish_result(
            context,
            context.scene.uav_autoremesher_props,
            job,
            output_obj,
            report_text,
            cli_summary,
        )
        metrics = report_data["result_metrics"]
        tolerance = job["settings"]["target_tolerance_percent"]
        if metrics["target_error_percent"] > tolerance:
            self.report(
                {'WARNING'},
                f"AutoRemesher created {metrics['quad_count']} quads; "
                f"target error {metrics['target_error_percent']:.1f}% exceeds {tolerance:.1f}%.",
            )
        else:
            self.report(
                {'INFO'},
                f"AutoRemesher created {metrics['quad_count']} quads in "
                f"{report_data['processing_seconds']:.2f}s.",
            )

    def _run_blocking(self, context):
        try:
            while not _write_export_chunk(self._job):
                if time.perf_counter() - self._job["started_at"] > self._job["settings"]["max_processing_seconds"]:
                    raise TimeoutError("AutoRemesher exceeded the maximum processing time while exporting the OBJ.")
            _start_process(self._job)
            while self._job["process"].poll() is None:
                if time.perf_counter() - self._job["started_at"] > self._job["settings"]["max_processing_seconds"]:
                    autoremesher_runtime.stop_process(self._job["process"], grace_seconds=1.0)
                    raise TimeoutError("AutoRemesher exceeded the maximum processing time and was stopped.")
                time.sleep(0.05)
            self._finish_process(context)
        except Exception as exc:
            return self._fail(context, str(exc), terminate=True)
        self._cleanup(context)
        return {'FINISHED'}

    def invoke(self, context, event):
        try:
            self._prepare(context)
        except Exception as exc:
            _record_failure(context.scene.uav_autoremesher_props, str(exc))
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}

        if bpy.app.background or context.window is None:
            return self._run_blocking(context)

        try:
            self._timer = context.window_manager.event_timer_add(0.05, window=context.window)
            context.window_manager.modal_handler_add(self)
            _ACTIVE_AUTO_OPERATORS.append(self)
            context.workspace.status_text_set("AutoRemesher: exporting evaluated mesh…")
        except Exception as exc:
            return self._fail(context, f"Could not start the modal AutoRemesher job: {exc}")
        return {'RUNNING_MODAL'}

    def execute(self, context):
        if not bpy.app.background and context.window is not None:
            return self.invoke(context, None)
        try:
            self._prepare(context)
        except Exception as exc:
            _record_failure(context.scene.uav_autoremesher_props, str(exc))
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return self._run_blocking(context)

    def modal(self, context, event):
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self._cleanup(context, terminate=True, restore=True)
            _record_failure(
                context.scene.uav_autoremesher_props,
                "AutoRemesher was cancelled.",
                self._job["log_path"],
                state='CANCELLED',
            )
            self.report({'WARNING'}, "AutoRemesher was cancelled; the source mesh was kept.")
            return {'CANCELLED'}

        if event.type != 'TIMER':
            return {'PASS_THROUGH'}

        try:
            if self._job["phase"] == "EXPORT":
                finished_export = self._write_one_chunk()
                if finished_export:
                    _start_process(self._job)
                else:
                    total_vertices = len(self._job["coordinates"])
                    exported_vertices = min(self._job["vertex_offset"], total_vertices)
                    context.workspace.status_text_set(
                        f"AutoRemesher: exporting {exported_vertices:,}/{total_vertices:,} vertices…"
                    )
                return {'RUNNING_MODAL'}

            if time.perf_counter() - self._job["started_at"] > self._job["settings"]["max_processing_seconds"]:
                autoremesher_runtime.stop_process(self._job["process"], grace_seconds=1.0)
                return self._fail(context, "AutoRemesher exceeded the maximum processing time and was stopped.")

            return_code = self._job["process"].poll()
            if return_code is None:
                elapsed = time.perf_counter() - self._job["started_at"]
                context.workspace.status_text_set(f"AutoRemesher: processing ({elapsed:.1f}s)… Press Esc to cancel")
                return {'RUNNING_MODAL'}

            self._finish_process(context)
        except Exception as exc:
            return self._fail(context, str(exc), terminate=True)

        self._cleanup(context)
        return {'FINISHED'}

    def cancel(self, context):
        if getattr(self, "_job", None):
            _record_failure(
                context.scene.uav_autoremesher_props,
                "AutoRemesher was cancelled.",
                self._job["log_path"],
                state='CANCELLED',
            )
            self._cleanup(context, terminate=True, restore=True)


def cancel_active_autoremesher(context, reason="Cancelled by the adaptive retopology controller."):
    """Stop the modal AutoRemesher child job when its controller is cancelled."""
    if not _ACTIVE_AUTO_OPERATORS:
        return False
    operator = _ACTIVE_AUTO_OPERATORS[-1]
    job = getattr(operator, "_job", None)
    log_path = str(job.get("log_path", "")) if job else ""
    _record_failure(
        context.scene.uav_autoremesher_props,
        reason,
        log_path,
        state='CANCELLED',
    )
    operator._cleanup(context, terminate=True, restore=True)
    return True


def autoremesher_is_active():
    return bool(_ACTIVE_AUTO_OPERATORS)


class UAV_OT_autoremesher_export_metrics(Operator):
    bl_idname = "uav.autoremesher_export_metrics"
    bl_label = "Export AutoRemesher Metrics"
    bl_description = "Save the last AutoRemesher parameters and mesh measurements as JSON"
    bl_options = {'REGISTER'}

    filepath: StringProperty(subtype='FILE_PATH', default="autoremesher_metrics.json")
    filter_glob: StringProperty(default="*.json", options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        props = getattr(context.scene, "uav_autoremesher_props", None)
        return bool(props and props.last_run_ok and props.last_metrics_json)

    def invoke(self, context, event):
        if not self.poll(context):
            self.report({'WARNING'}, "Run AutoRemesher before exporting metrics.")
            return {'CANCELLED'}
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        props = context.scene.uav_autoremesher_props
        if not props.last_run_ok or not props.last_metrics_json:
            self.report({'WARNING'}, "Run AutoRemesher before exporting metrics.")
            return {'CANCELLED'}
        path = Path(bpy.path.abspath(self.filepath))
        if path.suffix.lower() != ".json":
            path = path.with_suffix(".json")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(props.last_metrics_json, encoding="utf-8")
        except OSError as exc:
            self.report({'ERROR'}, f"Could not write metrics JSON: {exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Metrics saved to {path}.")
        return {'FINISHED'}
