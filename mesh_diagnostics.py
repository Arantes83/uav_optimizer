"""Viewport diagnosis and copy-based repair for MeshForge UAV."""

import bpy
import bmesh
import gpu
from bpy.app.handlers import persistent
from bpy.types import Operator
from gpu_extras.batch import batch_for_shader

from .mesh_health import (
    analyze_mesh_health,
    format_report_details,
    repair_mesh_safely,
    write_report_to_object,
)


_RUNTIME_KEY = "meshforge_uav_mesh_diagnostics"
_MAX_DRAW_VERTICES = 200000
_MAX_DRAW_EDGES = 200000
_MAX_DRAW_FACES = 50000
_CATEGORY_LABELS = (
    ("BOUNDARY_EDGES", "Open Boundaries"),
    ("NON_MANIFOLD_EDGES", "Non-Manifold Edges"),
    ("NON_MANIFOLD_VERTICES", "Non-Manifold Vertices"),
    ("DEGENERATE_FACES", "Degenerate Faces"),
    ("ZERO_LENGTH_EDGES", "Zero-Length Edges"),
    ("DUPLICATE_VERTICES", "Duplicate Vertices"),
    ("DUPLICATE_FACES", "Duplicate Faces"),
    ("INCONSISTENT_NORMALS", "Inconsistent Winding"),
    ("LOOSE_GEOMETRY", "Loose Geometry"),
    ("DISCONNECTED_COMPONENTS", "Disconnected Components"),
    ("SMALL_COMPONENTS", "Small Components"),
    ("SELF_INTERSECTIONS", "Self-Intersections"),
)

_CATEGORY_COLORS = {
    "BOUNDARY_EDGES": (1.0, 0.58, 0.08, 1.0),
    "NON_MANIFOLD_EDGES": (1.0, 0.08, 0.08, 1.0),
    "NON_MANIFOLD_VERTICES": (1.0, 0.08, 0.78, 1.0),
    "DEGENERATE_FACES": (1.0, 0.91, 0.08, 1.0),
    "ZERO_LENGTH_EDGES": (0.05, 0.72, 1.0, 1.0),
    "DUPLICATE_VERTICES": (0.72, 0.22, 1.0, 1.0),
    "DUPLICATE_FACES": (0.12, 1.0, 0.34, 1.0),
    "INCONSISTENT_NORMALS": (1.0, 0.28, 0.04, 1.0),
    "LOOSE_GEOMETRY": (0.08, 1.0, 0.92, 1.0),
    "DISCONNECTED_COMPONENTS": (0.35, 0.82, 0.18, 1.0),
    "SMALL_COMPONENTS": (0.72, 0.48, 0.16, 1.0),
    "SELF_INTERSECTIONS": (1.0, 0.12, 0.44, 1.0),
}

_CATEGORY_SOURCES = {
    "BOUNDARY_EDGES": (None, "boundary_edges", None),
    "NON_MANIFOLD_EDGES": (None, "non_manifold_edges", None),
    "NON_MANIFOLD_VERTICES": ("non_manifold_vertices", None, None),
    "DEGENERATE_FACES": (None, None, "degenerate_faces"),
    "ZERO_LENGTH_EDGES": (None, "zero_length_edges", None),
    "DUPLICATE_VERTICES": ("duplicate_vertices", None, None),
    "DUPLICATE_FACES": (None, None, "duplicate_faces"),
    "INCONSISTENT_NORMALS": (None, "inconsistent_normals", "inconsistent_normals"),
    "LOOSE_GEOMETRY": ("loose_geometry", "loose_geometry", None),
    "DISCONNECTED_COMPONENTS": (None, None, "disconnected_components"),
    "SMALL_COMPONENTS": (None, None, "small_components"),
    "SELF_INTERSECTIONS": (None, None, "self_intersections"),
}


def _runtime_namespace():
    return bpy.app.driver_namespace


def _runtime_state():
    return _runtime_namespace().get(_RUNTIME_KEY)


def _mesh_signature(obj):
    mesh = obj.data
    return (
        int(mesh.as_pointer()),
        len(mesh.vertices),
        len(mesh.edges),
        len(mesh.polygons),
    )


def _remove_draw_handler(state):
    handler = state.get("draw_handler")
    if handler is None:
        return
    try:
        bpy.types.SpaceView3D.draw_handler_remove(handler, "WINDOW")
    except (ReferenceError, RuntimeError, ValueError):
        pass
    state["draw_handler"] = None


def clear_diagnostic_overlay(remove_results=False):
    """Remove viewport markers, retaining findings unless asked to remove them."""
    state = _runtime_state()
    if state is None:
        return
    _remove_draw_handler(state)
    state["visible"] = False
    state["batches"] = {}
    state["shader"] = None
    if remove_results:
        _runtime_namespace().pop(_RUNTIME_KEY, None)


def _mark_state_stale(scene=None):
    state = _runtime_state()
    if state is None:
        return
    state["stale"] = True
    clear_diagnostic_overlay(remove_results=False)
    if scene is None:
        scene = getattr(bpy.context, "scene", None)
    if scene is not None and hasattr(scene, "uav_props"):
        try:
            scene.uav_props.pre_diagnostic_stale = True
        except (AttributeError, ReferenceError):
            pass


def _batch_positions(mesh, report, category):
    vertex_indices = list(report.diagnostic_vertices.get(category, ()))
    edge_indices = list(report.diagnostic_edges.get(category, ()))
    face_indices = list(report.diagnostic_faces.get(category, ()))
    sampled = False

    def bounded(indices, limit):
        nonlocal sampled
        if len(indices) <= limit:
            return indices
        sampled = True
        stride = (len(indices) + limit - 1) // limit
        return indices[::stride]

    vertex_indices = bounded(vertex_indices, _MAX_DRAW_VERTICES)
    edge_indices = bounded(edge_indices, _MAX_DRAW_EDGES)
    face_indices = bounded(face_indices, _MAX_DRAW_FACES)
    lines = []
    points = []

    for index in vertex_indices:
        if 0 <= index < len(mesh.vertices):
            points.append(mesh.vertices[index].co[:])

    for index in edge_indices:
        if 0 <= index < len(mesh.edges):
            first, second = mesh.edges[index].vertices
            lines.extend((mesh.vertices[first].co[:], mesh.vertices[second].co[:]))

    for index in face_indices:
        if 0 <= index < len(mesh.polygons):
            vertices = mesh.polygons[index].vertices
            if len(vertices) < 2:
                continue
            for offset, first in enumerate(vertices):
                second = vertices[(offset + 1) % len(vertices)]
                lines.extend((mesh.vertices[first].co[:], mesh.vertices[second].co[:]))

    return lines, points, sampled


def _build_batches(obj, report):
    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    batches = {}
    sampled = False
    for category, _label in _CATEGORY_LABELS:
        lines, points, was_sampled = _batch_positions(obj.data, report, category)
        sampled = sampled or was_sampled
        if not lines and not points:
            continue
        batches[category] = {
            "color": _CATEGORY_COLORS[category],
            "lines": batch_for_shader(shader, "LINES", {"pos": lines}) if lines else None,
            "points": batch_for_shader(shader, "POINTS", {"pos": points}) if points else None,
        }
    return shader, batches, sampled


def _draw_diagnostics():
    state = _runtime_state()
    if state is None or not state.get("visible") or state.get("stale"):
        return

    obj = bpy.data.objects.get(state.get("object_name", ""))
    if obj is None:
        _mark_state_stale()
        return
    try:
        if obj.as_pointer() != state.get("object_pointer"):
            _mark_state_stale()
            return
        if _mesh_signature(obj) != state.get("mesh_signature"):
            _mark_state_stale()
            return
        if obj.hide_get():
            return
    except ReferenceError:
        _mark_state_stale()
        return

    try:
        scene = bpy.context.scene
        props = getattr(scene, "uav_props", None)
        selected_category = getattr(props, "pre_diagnostic_category", "ALL")
        shader = state.get("shader")
        if shader is None:
            return

        gpu.matrix.push()
        try:
            gpu.matrix.multiply_matrix(obj.matrix_world)
            gpu.state.depth_test_set("LESS_EQUAL")
            gpu.state.blend_set("ALPHA")
            gpu.state.line_width_set(2.5)
            gpu.state.point_size_set(8.0)
            for category, batch_data in state.get("batches", {}).items():
                if selected_category not in {"ALL", category}:
                    continue
                shader.bind()
                shader.uniform_float("color", batch_data["color"])
                if batch_data["lines"] is not None:
                    batch_data["lines"].draw(shader)
                if batch_data["points"] is not None:
                    batch_data["points"].draw(shader)
        finally:
            gpu.state.line_width_set(1.0)
            gpu.state.point_size_set(1.0)
            gpu.state.depth_test_set("NONE")
            gpu.state.blend_set("NONE")
            gpu.matrix.pop()
    except (ReferenceError, RuntimeError, ValueError):
        _mark_state_stale()


def _install_overlay(obj, report):
    clear_diagnostic_overlay(remove_results=True)
    shader, batches, sampled = _build_batches(obj, report)
    state = {
        "object_name": obj.name,
        "object_pointer": int(obj.as_pointer()),
        "mesh_signature": _mesh_signature(obj),
        "diagnostic_vertices": report.diagnostic_vertices,
        "diagnostic_edges": report.diagnostic_edges,
        "diagnostic_faces": report.diagnostic_faces,
        "shader": shader,
        "batches": batches,
        "sampled": sampled,
        "visible": bool(batches),
        "stale": False,
        "draw_handler": None,
    }
    _runtime_namespace()[_RUNTIME_KEY] = state
    if batches:
        state["draw_handler"] = bpy.types.SpaceView3D.draw_handler_add(
            _draw_diagnostics, (), "WINDOW", "POST_VIEW"
        )
        screen = bpy.context.screen
        if screen is not None:
            for area in screen.areas:
                if area.type == "VIEW_3D":
                    area.tag_redraw()


def _remove_handlers_by_name(handler_list, function_name):
    for handler in tuple(handler_list):
        if getattr(handler, "__name__", None) == function_name:
            handler_list.remove(handler)


@persistent
def _meshforge_diagnostics_load_post(_unused):
    clear_diagnostic_overlay(remove_results=True)


@persistent
def _meshforge_diagnostics_depsgraph_post(scene, depsgraph):
    state = _runtime_state()
    if state is None or state.get("stale"):
        return
    mesh_pointer = state.get("mesh_signature", (None,))[0]
    tracked_pointers = {mesh_pointer, state.get("object_pointer")}
    for update in depsgraph.updates:
        try:
            updated_id = update.id
            updated_pointer = int(updated_id.as_pointer())
            if updated_pointer in tracked_pointers and bool(update.is_updated_geometry):
                _mark_state_stale(scene)
                return
        except (AttributeError, ReferenceError, TypeError, ValueError):
            continue


def register_handlers():
    # An add-on module reload can leave a draw handle stored in Blender's
    # driver namespace. Remove that handle before registering fresh callbacks.
    clear_diagnostic_overlay(remove_results=True)
    load_post = bpy.app.handlers.load_post
    depsgraph_post = bpy.app.handlers.depsgraph_update_post
    _remove_handlers_by_name(load_post, "_meshforge_diagnostics_load_post")
    _remove_handlers_by_name(depsgraph_post, "_meshforge_diagnostics_depsgraph_post")
    load_post.append(_meshforge_diagnostics_load_post)
    depsgraph_post.append(_meshforge_diagnostics_depsgraph_post)


def unregister_handlers():
    clear_diagnostic_overlay(remove_results=True)
    _remove_handlers_by_name(
        bpy.app.handlers.load_post, "_meshforge_diagnostics_load_post"
    )
    _remove_handlers_by_name(
        bpy.app.handlers.depsgraph_update_post,
        "_meshforge_diagnostics_depsgraph_post",
    )


def _state_object_and_validate(context):
    state = _runtime_state()
    if state is None:
        return None, None, "Run mesh diagnosis first."
    if state.get("stale"):
        return None, state, "The mesh changed after diagnosis. Run diagnosis again."

    obj = bpy.data.objects.get(state.get("object_name", ""))
    if obj is None:
        return None, state, "The diagnosed object no longer exists. Run diagnosis again."
    try:
        if obj.as_pointer() != state.get("object_pointer"):
            return None, state, "The diagnosed object changed. Run diagnosis again."
        if _mesh_signature(obj) != state.get("mesh_signature"):
            return None, state, "The mesh topology changed. Run diagnosis again."
    except ReferenceError:
        return None, state, "The diagnosed object is no longer available."

    active = context.view_layer.objects.active
    if active is not obj:
        return None, state, "Select the diagnosed object before using its findings."
    return obj, state, ""


def _indices_for_category(state, category):
    vertex_indices = set()
    edge_indices = set()
    face_indices = set()
    categories = (
        [name for name, _label in _CATEGORY_LABELS]
        if category == "ALL"
        else [category]
    )
    for name in categories:
        sources = _CATEGORY_SOURCES.get(name)
        if sources is None:
            continue
        vertex_key, edge_key, face_key = sources
        if vertex_key:
            vertex_indices.update(state["diagnostic_vertices"].get(vertex_key, ()))
        if edge_key:
            edge_indices.update(state["diagnostic_edges"].get(edge_key, ()))
        if face_key:
            face_indices.update(state["diagnostic_faces"].get(face_key, ()))
    return vertex_indices, edge_indices, face_indices


class UAV_OT_mesh_diagnose(Operator):
    bl_idname = "uav.mesh_diagnose"
    bl_label = "Diagnose and Show Mesh Issues"
    bl_description = "Analyze the active mesh and show temporary color-coded findings in the viewport"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        return bool(
            context.active_object
            and context.active_object.type == "MESH"
            and context.active_object.mode == "OBJECT"
        )

    def execute(self, context):
        obj = context.active_object
        props = context.scene.uav_props
        try:
            report = analyze_mesh_health(
                obj,
                detailed=True,
                duplicate_distance=props.pre_diagnostic_duplicate_distance,
                check_intersections=props.pre_diagnostic_check_intersections,
                intersection_face_limit=props.pre_diagnostic_intersection_face_limit,
            )
            _install_overlay(obj, report)
        except Exception as exc:
            clear_diagnostic_overlay(remove_results=True)
            self.report({"ERROR"}, f"Mesh diagnosis failed: {exc}")
            return {"CANCELLED"}

        props.pre_diagnostic_stale = False
        props.pre_last_report_title = f"Visual Mesh Diagnosis: {report.status}"
        props.pre_last_report_status = report.status
        report_lines = format_report_details(report)
        state = _runtime_state()
        if state and state.get("sampled"):
            report_lines.append(
                "Viewport overlay is sampled for large categories; counts and selection use all findings."
            )
        props.pre_last_report_body = "\n".join(report_lines)
        if props.pre_store_health_report:
            write_report_to_object(obj, report)

        self.report(
            {"INFO"},
            f"Diagnosed {obj.name}: {report.vertex_count} vertices, "
            f"{report.edge_count} edges, {report.face_count} faces. "
            "Choose an overlay category to filter the viewport.",
        )
        return {"FINISHED"}


class UAV_OT_mesh_diagnostics_clear(Operator):
    bl_idname = "uav.mesh_diagnostics_clear"
    bl_label = "Clear Diagnostic Markers"
    bl_description = "Remove temporary viewport markers without changing the mesh"
    bl_options = {"REGISTER"}

    def execute(self, _context):
        clear_diagnostic_overlay(remove_results=False)
        return {"FINISHED"}


class UAV_OT_select_diagnostic_category(Operator):
    bl_idname = "uav.select_diagnostic_category"
    bl_label = "Select Diagnostic Elements"
    bl_description = "Select mesh elements from the chosen diagnosis category"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return bool(context.active_object and context.active_object.type == "MESH")

    def execute(self, context):
        obj, state, error = _state_object_and_validate(context)
        if error:
            self.report({"ERROR"}, error)
            return {"CANCELLED"}

        vertex_indices, edge_indices, face_indices = _indices_for_category(
            state, context.scene.uav_props.pre_diagnostic_category
        )
        if not vertex_indices and not edge_indices and not face_indices:
            self.report({"INFO"}, "The selected category has no elements to select.")
            return {"CANCELLED"}

        try:
            if obj.mode != "EDIT":
                bpy.ops.object.mode_set(mode="EDIT")
            bm = bmesh.from_edit_mesh(obj.data)
            bm.verts.ensure_lookup_table()
            bm.edges.ensure_lookup_table()
            bm.faces.ensure_lookup_table()
            select_mode = (
                bool(vertex_indices),
                bool(edge_indices),
                bool(face_indices),
            )
            if not any(select_mode):
                select_mode = (True, False, False)
            context.tool_settings.mesh_select_mode = select_mode
            for face in bm.faces:
                face.select_set(False)
            for edge in bm.edges:
                edge.select_set(False)
            for vert in bm.verts:
                vert.select_set(False)

            for index in sorted(vertex_indices):
                if 0 <= index < len(bm.verts):
                    bm.verts[index].select_set(True)
            for index in sorted(edge_indices):
                if 0 <= index < len(bm.edges):
                    bm.edges[index].select_set(True)
            for index in sorted(face_indices):
                if 0 <= index < len(bm.faces):
                    bm.faces[index].select_set(True)

            bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
        except Exception as exc:
            self.report({"ERROR"}, f"Could not select diagnostic elements: {exc}")
            return {"CANCELLED"}

        self.report(
            {"INFO"},
            f"Selected {len(vertex_indices)} vertices, {len(edge_indices)} edges, "
            f"and {len(face_indices)} faces.",
        )
        return {"FINISHED"}


class UAV_OT_focus_diagnostic_selection(Operator):
    bl_idname = "uav.focus_diagnostic_selection"
    bl_label = "Focus Diagnostic Selection"
    bl_description = "Center the 3D View on the selected diagnostic elements"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        return context.active_object is not None

    def execute(self, context):
        area = context.area
        if area is None or area.type != "VIEW_3D":
            area = next(
                (candidate for candidate in context.screen.areas if candidate.type == "VIEW_3D"),
                None,
            ) if context.screen else None
        if area is None:
            self.report({"ERROR"}, "Open a 3D View to focus the selection.")
            return {"CANCELLED"}
        region = next((item for item in area.regions if item.type == "WINDOW"), None)
        if region is None:
            self.report({"ERROR"}, "The 3D View has no window region.")
            return {"CANCELLED"}
        try:
            with context.temp_override(area=area, region=region):
                bpy.ops.view3d.view_selected(use_all_regions=False)
        except Exception as exc:
            self.report({"ERROR"}, f"Could not focus the selection: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


class UAV_OT_repair_diagnostics_on_copy(Operator):
    bl_idname = "uav.repair_diagnostics_on_copy"
    bl_label = "Repair on Copy"
    bl_description = "Create a repaired mesh copy and keep the source mesh intact"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return bool(
            context.active_object
            and context.active_object.type == "MESH"
            and context.active_object.mode == "OBJECT"
        )

    def execute(self, context):
        source = context.active_object
        props = context.scene.uav_props
        if props.pre_repair_mode == "DIAGNOSE":
            self.report({"ERROR"}, "Choose a repair mode before creating a repaired copy.")
            return {"CANCELLED"}

        before = analyze_mesh_health(
            source,
            detailed=True,
            duplicate_distance=props.pre_diagnostic_duplicate_distance,
            check_intersections=props.pre_diagnostic_check_intersections,
            intersection_face_limit=props.pre_diagnostic_intersection_face_limit,
        )
        new_obj = source.copy()
        new_obj.data = source.data.copy()
        new_obj.name = f"{source.name}_REPAIR"
        new_obj.data.name = new_obj.name
        target_collections = list(source.users_collection) or [context.scene.collection]
        for collection in target_collections:
            collection.objects.link(new_obj)
        new_obj.hide_set(False)

        repair_result = None
        try:
            bm = bmesh.new()
            try:
                bm.from_mesh(new_obj.data)
                if props.pre_merge_distance > 0.0 and bm.verts:
                    vertex_count_before = len(bm.verts)
                    bmesh.ops.remove_doubles(
                        bm,
                        verts=list(bm.verts),
                        dist=props.pre_merge_distance,
                    )
                    repair_result_merged = vertex_count_before - len(bm.verts)
                else:
                    repair_result_merged = 0
                bm.to_mesh(new_obj.data)
                new_obj.data.update()
            finally:
                bm.free()

            repair_result = repair_mesh_safely(new_obj, props, before)
            repair_result.merged_vertices = repair_result_merged
            after = analyze_mesh_health(
                new_obj,
                detailed=True,
                duplicate_distance=props.pre_diagnostic_duplicate_distance,
                check_intersections=props.pre_diagnostic_check_intersections,
                intersection_face_limit=props.pre_diagnostic_intersection_face_limit,
            )
            write_report_to_object(new_obj, after)
            new_obj["uav_role"] = "PREPROCESS"
            new_obj["uav_stage"] = "REPAIR"
            new_obj["uav_source_object"] = source.name
            new_obj["uav_can_continue_pipeline"] = True
            new_obj["uav_can_be_bake_source"] = False
            new_obj["uav_repair_removed_loose_vertices"] = repair_result.removed_loose_vertices
            new_obj["uav_repair_removed_loose_edges"] = repair_result.removed_loose_edges
            new_obj["uav_repair_removed_degenerate_faces"] = repair_result.removed_degenerate_faces
            new_obj["uav_repair_removed_duplicate_faces"] = repair_result.removed_duplicate_faces
            new_obj["uav_repair_dissolved_zero_length_edges"] = repair_result.dissolved_zero_length_edges
            new_obj["uav_repair_merged_vertices"] = repair_result.merged_vertices
            new_obj["uav_repair_removed_small_components"] = repair_result.removed_small_components
            new_obj["uav_repair_filled_holes"] = repair_result.filled_holes
            new_obj["uav_repair_recalculated_normals"] = repair_result.recalculated_normals
        except Exception as exc:
            bpy.data.objects.remove(new_obj, do_unlink=True)
            self.report({"ERROR"}, f"Repair failed; the source mesh is unchanged: {exc}")
            return {"CANCELLED"}

        for selected in context.selected_objects:
            selected.select_set(False)
        new_obj.select_set(True)
        context.view_layer.objects.active = new_obj
        source.hide_set(True)
        clear_diagnostic_overlay(remove_results=True)
        props.pre_diagnostic_stale = True
        props.pre_last_report_title = f"Repair Report: {source.name} → {new_obj.name}"
        props.pre_last_report_status = after.status
        props.pre_last_report_body = "\n".join((
            "Before repair:",
            *format_report_details(before),
            "",
            "After repair:",
            *format_report_details(after, repair_result),
        ))
        self.report({"INFO"}, f"Created {new_obj.name}; source mesh preserved and hidden.")
        return {"FINISHED"}
