"""UI operators for starting, resuming, cancelling, and configuring the pipeline."""

import bpy
from bpy.types import Operator

from . import pipeline_controller, pipeline_stages


class UAV_OT_apply_pipeline_preset(Operator):
    bl_idname = "uav.apply_pipeline_preset"
    bl_label = "Apply Pipeline Preset"
    bl_description = "Map this workflow to settings already supported by MeshForge UAV"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        message = pipeline_stages.apply_preset(
            context,
            context.scene.uav_pipeline_props.preset,
        )
        self.report({'INFO'}, message)
        return {'FINISHED'}


class UAV_OT_pipeline_start(Operator):
    bl_idname = "uav.pipeline_start"
    bl_label = "Start Pipeline"
    bl_description = "Create an isolated work copy and run the enabled MeshForge stages"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        props = getattr(context.scene, "uav_pipeline_props", None)
        obj = context.active_object
        return bool(
            props is not None
            and props.state != 'RUNNING'
            and not props.resume_available
            and obj is not None
            and obj.type == 'MESH'
        )

    def execute(self, context):
        return pipeline_controller.start_new(self, context)

    def modal(self, context, event):
        return pipeline_controller.modal(self, context, event)


class UAV_OT_pipeline_resume(Operator):
    bl_idname = "uav.pipeline_resume"
    bl_label = "Resume / Retry Pipeline"
    bl_description = "Resume after the last valid checkpoint or retry the failed stage"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        try:
            props = getattr(context.scene, "uav_pipeline_props", None)
            return bool(
                props is not None
                and props.resume_available
                and props.state in {"FAILED", "CANCELLED", "PARTIAL"}
                and props.source_object is not None
                and props.checkpoint_work_object is not None
                and props.checkpoint_mesh is not None
            )
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            return False

    def execute(self, context):
        return pipeline_controller.resume(self, context)

    def modal(self, context, event):
        return pipeline_controller.modal(self, context, event)


class UAV_OT_pipeline_cancel(Operator):
    bl_idname = "uav.pipeline_cancel"
    bl_label = "Cancel Pipeline"
    bl_description = "Stop between stages or ask the current modal operator to cancel safely"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        props = getattr(context.scene, "uav_pipeline_props", None)
        return props is not None and props.state == 'RUNNING'

    def execute(self, context):
        if not pipeline_controller.request_cancel(context):
            self.report({'WARNING'}, "No active pipeline job was found.")
            return {'CANCELLED'}
        self.report({'INFO'}, "Cancellation requested. The current operation will stop at its next safe point.")
        return {'FINISHED'}


class UAV_OT_pipeline_discard_checkpoint(Operator):
    bl_idname = "uav.pipeline_discard_checkpoint"
    bl_label = "Discard Pipeline Checkpoint"
    bl_description = "Delete only objects and checkpoint data owned by this incomplete pipeline job"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        props = getattr(context.scene, "uav_pipeline_props", None)
        return bool(props and props.state != 'RUNNING' and props.resume_available)

    def execute(self, context):
        try:
            pipeline_controller.discard_checkpoint(context)
        except RuntimeError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, "The incomplete pipeline checkpoint was discarded. The original source was kept.")
        return {'FINISHED'}
