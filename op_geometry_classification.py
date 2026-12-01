"""Operators for deterministic geometry labels and explicit preset suggestions."""

import json

import bpy
from bpy.app.handlers import persistent
from bpy.types import Operator

from . import geometry_classification, mesh_quality


@persistent
def _invalidate_geometry_classification(_scene, depsgraph):
    """Invalidate a stored report when its object or mesh data changes."""
    for scene in bpy.data.scenes:
        props = getattr(scene, "uav_geometry_props", None)
        obj = getattr(props, "last_object", None) if props else None
        if not props or not props.last_report_ok or obj is None:
            continue
        mesh = getattr(obj, "data", None)
        for update in depsgraph.updates:
            updated_id = update.id
            object_geometry_changed = (
                updated_id == obj
                and (
                    bool(getattr(update, "is_updated_transform", False))
                    or bool(getattr(update, "is_updated_geometry", False))
                )
            )
            if object_geometry_changed or (mesh is not None and updated_id == mesh):
                props.last_report_ok = False
                props.presets_applied = False
                props.last_summary = "Geometry changed. Analyze the shape again."
                break


def register_handlers():
    handlers = bpy.app.handlers.depsgraph_update_post
    for handler in tuple(handlers):
        if getattr(handler, "__name__", "") == _invalidate_geometry_classification.__name__:
            handlers.remove(handler)
    handlers.append(_invalidate_geometry_classification)


def unregister_handlers():
    handlers = bpy.app.handlers.depsgraph_update_post
    for handler in tuple(handlers):
        if getattr(handler, "__name__", "") == _invalidate_geometry_classification.__name__:
            handlers.remove(handler)


class UAV_OT_classify_geometry(Operator):
    bl_idname = "uav.classify_geometry"
    bl_label = "Classify Geometry"
    bl_description = "Measure geometric descriptors and show heuristic multi-label suggestions"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'MESH'

    def execute(self, context):
        props = context.scene.uav_geometry_props
        try:
            report = geometry_classification.classify_geometry(
                context,
                context.active_object,
                manual_override=props.manual_override,
            )
            props.last_report_json = json.dumps(
                report,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            )
            props.last_mesh_signature = report["mesh_signature"]
            props.last_object = context.active_object
            props.last_manual_override = props.manual_override
            props.last_summary = (
                f"{report['primary_label']} — {report['classification_kind']}"
            )
            props.last_report_ok = True
            props.presets_applied = False
            self.report({'INFO'}, props.last_summary)
            return {'FINISHED'}
        except Exception as exc:
            props.last_report_ok = False
            props.last_report_json = ""
            props.last_summary = f"Geometry classification failed: {exc}"
            self.report({'ERROR'}, props.last_summary)
            return {'CANCELLED'}


class UAV_OT_apply_geometry_presets(Operator):
    bl_idname = "uav.apply_geometry_presets"
    bl_label = "Apply Suggested Presets"
    bl_description = "Apply non-destructive starting presets for seams, UV packing, and mesh-quality scoring"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        props = getattr(context.scene, "uav_geometry_props", None)
        return bool(props and props.last_report_ok and props.last_report_json)

    def execute(self, context):
        props = context.scene.uav_geometry_props
        try:
            report = json.loads(props.last_report_json)
            obj = context.active_object
            if obj is None or obj.type != 'MESH':
                raise RuntimeError("Select the mesh that was classified.")
            if obj != props.last_object:
                props.last_report_ok = False
                raise RuntimeError("The active object is different from the classified mesh. Analyze the active mesh again.")
            if mesh_quality.mesh_signature(obj) != props.last_mesh_signature:
                props.last_report_ok = False
                raise RuntimeError("The mesh changed after classification. Classify it again before applying suggestions.")
            if props.manual_override != props.last_manual_override:
                props.last_report_ok = False
                raise RuntimeError("The class override changed after classification. Classify the mesh again.")

            suggestions = report["recommendations"]
            context.scene.uav_props.adaptive_seam_preset = suggestions["adaptive_seam_preset"]
            context.scene.uav_uvpack_props.quality_preset = suggestions["uv_pack_quality_preset"]
            context.scene.uav_quality_props.score_profile = suggestions["mesh_quality_profile"]
            props.presets_applied = True
            self.report(
                {'INFO'},
                "Applied seam, UV packing, and mesh-quality starting presets. Review them before processing.",
            )
            return {'FINISHED'}
        except (KeyError, TypeError, ValueError, RuntimeError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
