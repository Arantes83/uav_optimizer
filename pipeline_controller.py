"""Timer-driven controller for isolated, resumable MeshForge pipeline jobs."""

import json
import re
import time
import uuid

import bpy
from bpy.app.handlers import persistent

from . import mesh_quality, pipeline_stages


TIMER_INTERVAL = 0.15
ACTIVE_JOBS = {}
JOB_ID_KEY = "_meshforge_pipeline_job_id"
KEEP_OUTPUT_KEY = "_meshforge_pipeline_keep_output"


def _safe_name(value):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value)).strip("._") or "Mesh"


def _json_write(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _remove_mesh_if_unused(mesh):
    if mesh is None:
        return
    try:
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)
    except (ReferenceError, RuntimeError, TypeError):
        pass


def _remove_object(obj):
    if obj is None:
        return
    try:
        mesh = obj.data if obj.type == "MESH" else None
        bpy.data.objects.remove(obj, do_unlink=True)
        _remove_mesh_if_unused(mesh)
    except (ReferenceError, RuntimeError, TypeError):
        pass


def _link_job_object(job, obj):
    if obj is None or job.get("collection") is None:
        return
    try:
        if job["collection"] not in obj.users_collection:
            job["collection"].objects.link(obj)
    except (ReferenceError, RuntimeError):
        pass


def _tag_objects(job, objects, *, keep=False):
    cleaned = []
    for obj in objects or ():
        if obj is None:
            continue
        try:
            obj[JOB_ID_KEY] = job["id"]
            if keep:
                obj[KEEP_OUTPUT_KEY] = True
            _link_job_object(job, obj)
            job["owned_objects"][obj.as_pointer()] = obj
            if obj not in cleaned:
                cleaned.append(obj)
            if keep and obj not in job["preserved_outputs"]:
                job["preserved_outputs"].append(obj)
        except (ReferenceError, RuntimeError, TypeError):
            continue
    return cleaned


def _activate(context, obj):
    if context.mode != "OBJECT":
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except (RuntimeError, TypeError):
            pass
    for candidate in context.view_layer.objects:
        try:
            if candidate.select_get():
                candidate.select_set(False)
        except (ReferenceError, RuntimeError):
            pass
    if obj is not None:
        obj.hide_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj


def _save_ui_state(job, message=None):
    props = job["props"]
    props.stage_log_json = _json_write(job["records"])
    props.stage_plan_json = _json_write(job["plan"])
    props.next_stage_index = int(job["index"])
    props.stage_count = len(job["plan"])
    props.progress = min(1.0, job["index"] / max(1, len(job["plan"])))
    props.current_stage_id = job.get("active_stage_id", "")
    props.current_stage_name = job.get("active_stage_name", "")
    props.awaiting_stage_id = job.get("awaiting_stage_id", "")
    props.last_summary = message or props.last_summary
    props.resume_available = bool(job.get("checkpoint_mesh") and job.get("checkpoint_work_obj"))
    props.work_object = job.get("work_obj")
    props.source_object = job.get("source_obj")
    props.output_collection = job.get("collection")
    props.checkpoint_work_object = job.get("checkpoint_work_obj")
    props.checkpoint_mesh = job.get("checkpoint_mesh")
    props.checkpoint_signature = job.get("checkpoint_signature", "")
    props.configuration_signature = job.get("configuration_signature", "")
    props.job_id = job.get("id", "")


def _capture_checkpoint(job, next_index, stage_id):
    work = job.get("work_obj")
    if work is None or work.type != "MESH" or work.data is None:
        raise RuntimeError("The current pipeline work object is not a mesh.")
    old_mesh = job.get("checkpoint_mesh")
    mesh_copy = work.data.copy()
    mesh_copy.name = f"{_safe_name(work.name)}_PipelineCheckpoint_{job['id'][:8]}"
    signature = mesh_quality.mesh_signature(work)
    job["checkpoint_mesh"] = mesh_copy
    job["checkpoint_work_obj"] = work
    job["checkpoint_signature"] = signature
    job["index"] = int(next_index)
    job["checkpoint_stage_id"] = stage_id
    _save_ui_state(job)
    if old_mesh is not None and old_mesh != mesh_copy:
        _remove_mesh_if_unused(old_mesh)


def _restore_checkpoint(job):
    target = job.get("checkpoint_work_obj")
    checkpoint = job.get("checkpoint_mesh")
    if target is None or checkpoint is None:
        return False
    try:
        if target.data != checkpoint:
            old_mesh = target.data
            target.data = checkpoint.copy()
            _remove_mesh_if_unused(old_mesh)
        target.hide_set(False)
        target[JOB_ID_KEY] = job["id"]
        _link_job_object(job, target)
        job["work_obj"] = target
        job["props"].work_object = target
        return mesh_quality.mesh_signature(target) == job.get("checkpoint_signature", "")
    except (ReferenceError, RuntimeError, TypeError):
        return False


def _cleanup_job_objects(job, keep_objects=()):
    keep_ids = set()
    for obj in keep_objects:
        try:
            if obj is not None:
                keep_ids.add(obj.as_pointer())
        except (ReferenceError, RuntimeError):
            pass
    for obj in tuple(bpy.data.objects):
        try:
            if obj.get(JOB_ID_KEY) != job["id"] or obj.as_pointer() in keep_ids:
                continue
            _remove_object(obj)
        except (ReferenceError, RuntimeError):
            continue
    job["owned_objects"] = {
        obj.as_pointer(): obj
        for obj in bpy.data.objects
        if obj.get(JOB_ID_KEY) == job["id"]
    }


def _remove_collection_if_empty(collection):
    if collection is None:
        return
    try:
        if collection.objects or collection.get(JOB_ID_KEY) is None:
            return
        for parent in bpy.data.collections:
            if collection in parent.children:
                parent.children.unlink(collection)
        bpy.data.collections.remove(collection)
    except (ReferenceError, RuntimeError):
        pass


def _cleanup_external_collections(job, *, keep_nonempty=True):
    for collection in tuple(bpy.data.collections):
        try:
            if collection.get(JOB_ID_KEY) != job["id"] or collection == job.get("collection"):
                continue
            if collection.objects and keep_nonempty:
                continue
            if not collection.objects:
                _remove_collection_if_empty(collection)
        except (ReferenceError, RuntimeError):
            continue


def _clear_checkpoint(props):
    mesh = props.checkpoint_mesh
    props.checkpoint_mesh = None
    props.checkpoint_work_object = None
    props.checkpoint_signature = ""
    _remove_mesh_if_unused(mesh)


def _restore_source_visibility(job):
    source = job.get("source_obj")
    if source is None:
        return
    try:
        source.hide_set(bool(job.get("source_was_hidden", False)))
    except (ReferenceError, RuntimeError):
        pass


def _restore_original_selection(context, job):
    _restore_source_visibility(job)
    for obj in context.view_layer.objects:
        try:
            if obj.select_get():
                obj.select_set(False)
        except (ReferenceError, RuntimeError):
            pass
    for obj in job.get("original_selection", ()):
        try:
            if obj.name in context.view_layer.objects:
                obj.select_set(True)
        except (ReferenceError, RuntimeError):
            pass
    active = job.get("original_active")
    try:
        if active is not None and active.name in context.view_layer.objects:
            context.view_layer.objects.active = active
    except (ReferenceError, RuntimeError):
        pass
    original_mode = job.get("original_mode", "OBJECT")
    if original_mode != "OBJECT" and context.view_layer.objects.active is not None:
        try:
            bpy.ops.object.mode_set(mode=original_mode)
        except (RuntimeError, TypeError):
            pass


def _progress_step(job):
    job["props"].next_stage_index = int(job["index"])
    job["props"].progress = min(1.0, job["index"] / max(1, len(job["plan"])))
    job["props"].stage_log_json = _json_write(job["records"])


def _record_start(job, stage):
    record = {
        "id": stage["id"],
        "name": stage["name"],
        "status": "RUNNING",
        "input_contract": stage["input_contract"],
        "output_contract": stage["output_contract"],
        "input_signature": mesh_quality.mesh_signature(job["work_obj"]),
        "output_signature": "",
        "message": "",
        "elapsed_seconds": 0.0,
    }
    job["records"].append(record)
    job["current_record"] = record
    job["attempt_started"] = time.perf_counter()
    job["attempt_created"] = []
    job["active_stage_id"] = stage["id"]
    job["active_stage_name"] = stage["name"]
    job["props"].current_stage_id = stage["id"]
    job["props"].current_stage_name = stage["name"]
    _save_ui_state(job, f"Running: {stage['name']}")


def _restore_bake_setting(context, job):
    if "bake_highpoly_before" in job:
        try:
            context.scene.uav_bake_props.highpoly_object = job.pop("bake_highpoly_before")
        except (ReferenceError, RuntimeError):
            job.pop("bake_highpoly_before", None)
    source = job.get("source_obj")
    if source is not None:
        try:
            source.hide_set(True)
        except (ReferenceError, RuntimeError):
            pass


def _restore_export_lod_setting(context, job):
    if "export_lod_before" not in job:
        return
    export_props = context.scene.uav_export_props
    previous_name, previous_collection = job.pop("export_lod_before")
    try:
        export_props.collection_name = previous_name
        export_props.collection_ref = previous_collection
    except (ReferenceError, RuntimeError):
        pass


def _finalize_stage(job, context, state, message, result_object=None, created_objects=(), result_collection=None):
    stage = job["plan"][job["index"]]
    stage_id = stage["id"]
    created = _tag_objects(
        job,
        created_objects,
        keep=(state in {"SUCCEEDED", "PARTIAL"} and stage_id in {"RETOPOLOGY", "LODS"}),
    )
    job["attempt_created"].extend(obj for obj in created if obj not in job["attempt_created"])
    record = job.get("current_record")
    if record is None:
        raise RuntimeError("The current stage has no running record.")
    record["status"] = state
    record["message"] = str(message or state.title())
    record["elapsed_seconds"] = max(0.0, time.perf_counter() - job.get("attempt_started", time.perf_counter()))
    if result_collection is not None and result_collection != job.get("collection"):
        try:
            result_collection[JOB_ID_KEY] = job["id"]
            if result_collection not in job["external_collections"]:
                job["external_collections"].append(result_collection)
        except (ReferenceError, RuntimeError, TypeError):
            pass

    if state in {"SUCCEEDED", "PARTIAL"}:
        if stage_id in {"QEM", "RETOPOLOGY"}:
            if result_object is None or getattr(result_object, "type", None) != "MESH":
                state = "FAILED"
                record["status"] = state
                record["message"] = f"{stage['name']} did not return a mesh candidate."
            else:
                tagged = _tag_objects(job, (result_object,), keep=(stage_id == "RETOPOLOGY"))
                job["attempt_created"].extend(obj for obj in tagged if obj not in job["attempt_created"])
                job["work_obj"] = result_object
                result_object.hide_set(False)
                context.scene.uav_pipeline_props.work_object = result_object
        if stage_id == "LODS":
            job["lod_collection"] = result_collection or bpy.data.collections.get(context.scene.uav_lod_props.lod_collection_name)
            if job.get("lod_collection") is not None:
                job["lod_collection"][JOB_ID_KEY] = job["id"]
        if stage_id == "RETOPOLOGY" and result_collection is not None:
            job["retopo_collection"] = result_collection
        if stage_id == "BAKE":
            _restore_bake_setting(context, job)

    if state in {"SUCCEEDED", "PARTIAL"}:
        if state == "PARTIAL":
            job["had_partial"] = True
        record["output_signature"] = mesh_quality.mesh_signature(job["work_obj"])
        job["props"].last_completed_stage_id = stage_id
        for obj in job["attempt_created"]:
            try:
                obj[KEEP_OUTPUT_KEY] = bool(obj.get(KEEP_OUTPUT_KEY, False))
            except (ReferenceError, RuntimeError):
                pass
        job["attempt_created"] = []
        job["index"] += 1
        job["active_stage_id"] = ""
        job["active_stage_name"] = ""
        job["current_record"] = None
        job["awaiting_stage_id"] = ""
        job["external_result"] = None
        job["props"].awaiting_stage_id = ""
        _capture_checkpoint(job, job["index"], stage_id)
        _progress_step(job)
        _save_ui_state(job, f"Completed: {stage['name']}")
        return True

    if stage_id == "BAKE":
        _restore_bake_setting(context, job)
    if stage_id == "LODS":
        _restore_export_lod_setting(context, job)
    for obj in tuple(job.get("attempt_created", ())):
        if obj != job.get("checkpoint_work_obj"):
            _remove_object(obj)
    job["attempt_created"] = []
    restored = _restore_checkpoint(job)
    if restored:
        _cleanup_job_objects(
            job,
            keep_objects=(job.get("checkpoint_work_obj"), *job.get("preserved_outputs", ())),
        )
        _cleanup_external_collections(job)
    else:
        _cleanup_job_objects(job)
        _cleanup_external_collections(job, keep_nonempty=False)
        _clear_checkpoint(job["props"])
        _remove_collection_if_empty(job.get("collection"))
        job["checkpoint_mesh"] = None
        job["checkpoint_work_obj"] = None
        job["checkpoint_signature"] = ""
        job["work_obj"] = None
        job["props"].work_object = None
        job["props"].output_collection = None
        job["props"].resume_available = False
    record["output_signature"] = job.get("checkpoint_signature", "")
    job["active_stage_id"] = ""
    job["active_stage_name"] = ""
    job["awaiting_stage_id"] = ""
    job["props"].awaiting_stage_id = ""
    job["external_result"] = None
    requested_cancel = state == "CANCELLED" or job["props"].cancel_requested
    terminal_state = "CANCELLED" if requested_cancel else "FAILED"
    job["props"].cancel_requested = False
    job["props"].state = terminal_state
    job["props"].resume_available = bool(restored)
    if restored:
        try:
            job["work_obj"].hide_set(True)
        except (ReferenceError, RuntimeError):
            pass
    _restore_original_selection(context, job)
    _save_ui_state(job, f"{terminal_state.title()}: {record['message']}")
    _stop_runtime(job)
    return False


def _stop_runtime(job):
    timer = job.get("timer")
    if timer is not None:
        try:
            job["window_manager"].event_timer_remove(timer)
        except (ReferenceError, RuntimeError):
            pass
        job["timer"] = None
    try:
        job["props"].awaiting_stage_id = ""
    except (ReferenceError, RuntimeError):
        pass
    ACTIVE_JOBS.pop(job["id"], None)


def _finalize_job(job, context, state):
    props = job["props"]
    _restore_bake_setting(context, job)
    if state in {"SUCCEEDED", "PARTIAL"}:
        keep = [job.get("work_obj"), *job.get("preserved_outputs", ())]
        _cleanup_job_objects(job, keep_objects=keep)
        _cleanup_external_collections(job)
        final_obj = job.get("work_obj")
        if final_obj is not None:
            try:
                final_obj.hide_set(False)
                final_obj.select_set(True)
                context.view_layer.objects.active = final_obj
            except (ReferenceError, RuntimeError):
                pass
        source = job.get("source_obj")
        if source is not None:
            try:
                source.hide_set(True)
            except (ReferenceError, RuntimeError):
                pass
        _clear_checkpoint(props)
        job["checkpoint_mesh"] = None
        job["checkpoint_work_obj"] = None
        props.state = "PARTIAL" if state == "PARTIAL" or job.get("had_partial") else "SUCCEEDED"
        props.resume_available = False
        props.cancel_requested = False
        props.progress = 1.0
        props.current_stage_id = ""
        props.current_stage_name = ""
        message = (
            f"Pipeline {props.state.lower()}: {len(job['records'])} stage records. "
            f"Final work mesh: {final_obj.name if final_obj else 'unavailable'}."
        )
        _save_ui_state(job, message)
    else:
        if job.get("resume_invalid"):
            _cleanup_job_objects(job)
            _cleanup_external_collections(job, keep_nonempty=False)
            _clear_checkpoint(props)
            _remove_collection_if_empty(job.get("collection"))
            job["checkpoint_mesh"] = None
            job["checkpoint_work_obj"] = None
            job["checkpoint_signature"] = ""
            job["work_obj"] = None
            props.work_object = None
            props.output_collection = None
            restored = False
        else:
            restored = _restore_checkpoint(job)
            if restored:
                _cleanup_job_objects(
                    job,
                    keep_objects=(job.get("checkpoint_work_obj"), *job.get("preserved_outputs", ())),
                )
                _cleanup_external_collections(job)
            else:
                _cleanup_job_objects(job)
                _cleanup_external_collections(job, keep_nonempty=False)
                _clear_checkpoint(props)
                _remove_collection_if_empty(job.get("collection"))
                job["checkpoint_mesh"] = None
                job["checkpoint_work_obj"] = None
                job["checkpoint_signature"] = ""
                job["work_obj"] = None
                props.work_object = None
                props.output_collection = None
        props.state = state
        props.resume_available = restored
        props.cancel_requested = False
        work = job.get("checkpoint_work_obj")
        if work is not None:
            try:
                work.hide_set(True)
            except (ReferenceError, RuntimeError):
                pass
        _restore_original_selection(context, job)
        _save_ui_state(job, f"{state.title()}: pipeline stopped at stage {job.get('active_stage_name') or 'checkpoint'}. Resume retries the current stage.")
    _stop_runtime(job)


def _fail_before_stage(job, context, message, *, resume_allowed=True):
    props = job["props"]
    record = job.get("current_record")
    if record is not None:
        record["status"] = "FAILED"
        record["message"] = str(message)
        record["elapsed_seconds"] = max(0.0, time.perf_counter() - job.get("attempt_started", time.perf_counter()))
    props.last_summary = str(message)
    job["resume_invalid"] = not resume_allowed
    _finalize_job(job, context, "FAILED")


def _advance(job, context):
    props = job["props"]
    if job.get("external_result") is not None:
        payload = job.pop("external_result")
        _finalize_stage(
            job,
            context,
            payload["state"],
            payload.get("message", ""),
            result_object=payload.get("result_object"),
            created_objects=payload.get("created_objects", ()),
            result_collection=payload.get("result_collection"),
        )
        if props.state in {"FAILED", "CANCELLED"}:
            return {"CANCELLED"}

    if job.get("awaiting_stage_id"):
        return {"RUNNING_MODAL"}
    if props.cancel_requested:
        _finalize_job(job, context, "CANCELLED")
        return {"CANCELLED"}

    try:
        if mesh_quality.mesh_signature(job["source_obj"]) != job["source_signature"]:
            _fail_before_stage(
                job,
                context,
                "The original mesh changed during the pipeline. Its edits were preserved; job data was cleaned and the checkpoint was discarded.",
                resume_allowed=False,
            )
            return {"CANCELLED"}
    except (ReferenceError, RuntimeError, TypeError) as exc:
        _fail_before_stage(job, context, f"Could not verify the original mesh: {exc}")
        props.resume_available = False
        return {"CANCELLED"}

    if job["index"] >= len(job["plan"]):
        _finalize_job(job, context, "PARTIAL" if job.get("had_partial") else "SUCCEEDED")
        return {"FINISHED"}

    stage = job["plan"][job["index"]]
    if not stage["enabled"]:
        job["records"].append({
            "id": stage["id"], "name": stage["name"], "status": "SKIPPED",
            "input_contract": stage["input_contract"], "output_contract": stage["output_contract"],
            "input_signature": mesh_quality.mesh_signature(job["work_obj"]),
            "output_signature": mesh_quality.mesh_signature(job["work_obj"]),
            "message": stage["skip_reason"], "elapsed_seconds": 0.0,
        })
        job["index"] += 1
        _progress_step(job)
        _save_ui_state(job, f"Skipped: {stage['name']} — {stage['skip_reason']}")
        return {"RUNNING_MODAL"}

    try:
        _activate(context, job["work_obj"])
        _record_start(job, stage)
        if stage["id"] == "BAKE":
            job["bake_highpoly_before"] = context.scene.uav_bake_props.highpoly_object
        if stage["id"] == "LODS":
            export_props = context.scene.uav_export_props
            job["export_lod_before"] = (export_props.collection_name, export_props.collection_ref)
        result = pipeline_stages.run_stage(context, job, stage)
        if result.get("state") == "ASYNC":
            job["awaiting_stage_id"] = stage["id"]
            props.awaiting_stage_id = stage["id"]
            _save_ui_state(job, f"Waiting: {stage['name']}")
            return {"RUNNING_MODAL"}
        if result.get("state") == "SKIPPED":
            record = job["current_record"]
            record["status"] = "SKIPPED"
            record["message"] = result.get("message", "Skipped by stage preflight.")
            record["elapsed_seconds"] = max(0.0, time.perf_counter() - job["attempt_started"])
            record["output_signature"] = mesh_quality.mesh_signature(job["work_obj"])
            job["records"][-1] = record
            job["index"] += 1
            job["current_record"] = None
            job["active_stage_id"] = ""
            job["active_stage_name"] = ""
            _progress_step(job)
            _save_ui_state(job, f"Skipped: {stage['name']} — {record['message']}")
            return {"RUNNING_MODAL"}
        _finalize_stage(
            job,
            context,
            result.get("state", "FAILED"),
            result.get("message", "Stage returned no result message."),
            result_object=result.get("result_object"),
            created_objects=result.get("created_objects", ()),
            result_collection=result.get("result_collection"),
        )
        return {"CANCELLED" if props.state in {"FAILED", "CANCELLED"} else "RUNNING_MODAL"}
    except Exception as exc:
        _finalize_stage(job, context, "FAILED", f"{stage['name']} failed: {exc}")
        return {"CANCELLED"}


def _start_modal_runtime(operator, context, job):
    if context.window is None or bpy.app.background:
        raise RuntimeError("The pipeline needs an interactive Blender window.")
    job["operator"] = operator
    job["window_manager"] = context.window_manager
    job["timer"] = context.window_manager.event_timer_add(TIMER_INTERVAL, window=context.window)
    job["last_tick"] = time.monotonic()
    operator._pipeline_job_id = job["id"]
    context.window_manager.modal_handler_add(operator)
    ACTIVE_JOBS[job["id"]] = job


def start_new(operator, context):
    props = context.scene.uav_pipeline_props
    if context.window is None or bpy.app.background:
        operator.report({"ERROR"}, "The pipeline needs an interactive Blender window.")
        return {"CANCELLED"}
    source = context.active_object
    if source is None or source.type != "MESH" or source.data is None:
        operator.report({"ERROR"}, "Select an active mesh object first.")
        return {"CANCELLED"}
    if props.state == "RUNNING" or props.resume_available:
        operator.report({"ERROR"}, "Resume or discard the saved pipeline checkpoint before starting a new job.")
        return {"CANCELLED"}

    original_mode = source.mode
    if original_mode != "OBJECT":
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except RuntimeError as exc:
            operator.report({"ERROR"}, f"Could not switch the source to Object Mode: {exc}")
            return {"CANCELLED"}
    job_id = uuid.uuid4().hex
    collection = None
    work = None
    try:
        source_signature = mesh_quality.mesh_signature(source)
        collection = bpy.data.collections.new(f"MeshForge_{_safe_name(source.name)}_Pipeline_{job_id[:8]}")
        collection[JOB_ID_KEY] = job_id
        context.scene.collection.children.link(collection)
        work = source.copy()
        work.data = source.data.copy()
        work.name = f"{_safe_name(source.name)}_Pipeline_{job_id[:8]}"
        work.data.name = work.name
        collection.objects.link(work)
        work[JOB_ID_KEY] = job_id
        source_was_hidden = source.hide_get()
        original_selection = tuple(context.selected_objects)
        original_active = context.view_layer.objects.active
        source.hide_set(True)
        _activate(context, work)
        job = {
            "id": job_id,
            "props": props,
            "source_obj": source,
            "work_obj": work,
            "source_signature": source_signature,
            "source_was_hidden": source_was_hidden,
            "original_selection": original_selection,
            "original_active": original_active,
            "original_mode": original_mode,
            "collection": collection,
            "plan": pipeline_stages.build_stage_plan(props),
            "records": [],
            "index": 0,
            "checkpoint_mesh": None,
            "checkpoint_work_obj": None,
            "checkpoint_signature": "",
            "configuration_signature": pipeline_stages.configuration_signature(context),
            "owned_objects": {},
            "preserved_outputs": [],
            "external_collections": [],
            "attempt_created": [],
            "awaiting_stage_id": "",
            "external_result": None,
            "had_partial": False,
            "lod_collection": None,
            "timer": None,
        }
        props.job_id = job_id
        props.source_object = source
        props.work_object = work
        props.output_collection = collection
        props.source_signature = source_signature
        props.source_was_hidden = source_was_hidden
        props.state = "RUNNING"
        props.cancel_requested = False
        props.resume_available = False
        props.next_stage_index = 0
        props.stage_log_json = "[]"
        props.stage_plan_json = _json_write(job["plan"])
        props.current_stage_id = ""
        props.current_stage_name = ""
        props.last_completed_stage_id = ""
        props.configuration_signature = job["configuration_signature"]
        _tag_objects(job, (work,))
        _capture_checkpoint(job, 0, "START")
        _start_modal_runtime(operator, context, job)
        props.last_summary = "Pipeline started. The source mesh data is preserved in its original object."
        return {"RUNNING_MODAL"}
    except Exception as exc:
        if work is not None:
            _remove_object(work)
        _remove_collection_if_empty(collection)
        try:
            source.hide_set(bool(props.source_was_hidden))
            context.view_layer.objects.active = source
            if original_mode != "OBJECT":
                bpy.ops.object.mode_set(mode=original_mode)
        except (ReferenceError, RuntimeError, UnboundLocalError):
            pass
        props.state = "FAILED"
        props.last_summary = f"Pipeline could not start: {exc}"
        operator.report({"ERROR"}, props.last_summary)
        return {"CANCELLED"}


def _job_from_properties(context):
    props = context.scene.uav_pipeline_props
    source = props.source_object
    work = props.checkpoint_work_object
    collection = props.output_collection
    checkpoint = props.checkpoint_mesh
    if source is None or work is None or collection is None or checkpoint is None:
        raise RuntimeError("A complete saved pipeline checkpoint is not available.")
    plan = json.loads(props.stage_plan_json)
    records = json.loads(props.stage_log_json or "[]")
    owned = {
        obj.as_pointer(): obj
        for obj in bpy.data.objects
        if obj.get(JOB_ID_KEY) == props.job_id
    }
    preserved = [obj for obj in owned.values() if obj.get(KEEP_OUTPUT_KEY)]
    return {
        "id": props.job_id,
        "props": props,
        "source_obj": source,
        "work_obj": work,
        "source_signature": props.source_signature,
        "source_was_hidden": bool(props.source_was_hidden),
        "original_selection": (source,),
        "original_active": source,
        "original_mode": "OBJECT",
        "collection": collection,
        "plan": plan,
        "records": records,
        "index": int(props.next_stage_index),
        "checkpoint_mesh": checkpoint,
        "checkpoint_work_obj": work,
        "checkpoint_signature": props.checkpoint_signature,
        "configuration_signature": props.configuration_signature,
        "owned_objects": owned,
        "preserved_outputs": preserved,
        "external_collections": [
            candidate_collection for candidate_collection in bpy.data.collections
            if candidate_collection.get(JOB_ID_KEY) == props.job_id and candidate_collection != collection
        ],
        "attempt_created": [],
        "awaiting_stage_id": "",
        "external_result": None,
        "had_partial": any(record.get("status") == "PARTIAL" for record in records),
        "lod_collection": bpy.data.collections.get(context.scene.uav_lod_props.lod_collection_name),
        "timer": None,
    }


def can_resume(context):
    props = getattr(context.scene, "uav_pipeline_props", None)
    if props is None or not props.resume_available or props.state not in {"FAILED", "CANCELLED", "PARTIAL"}:
        return False
    try:
        if props.source_object is None or props.checkpoint_work_object is None or props.checkpoint_mesh is None:
            return False
        if mesh_quality.mesh_signature(props.source_object) != props.source_signature:
            return False
        if mesh_quality.mesh_signature(props.checkpoint_work_object) != props.checkpoint_signature:
            return False
        if pipeline_stages.configuration_signature(context) != props.configuration_signature:
            return False
        return True
    except (ReferenceError, RuntimeError, TypeError, ValueError, json.JSONDecodeError):
        return False


def resume(operator, context):
    props = context.scene.uav_pipeline_props
    if not can_resume(context):
        operator.report({"ERROR"}, "The source, work mesh, or pipeline settings changed. Discard this checkpoint or restore its inputs.")
        return {"CANCELLED"}
    try:
        job = _job_from_properties(context)
        if job["index"] < len(job["plan"]):
            stage = job["plan"][job["index"]]
            if job["records"] and job["records"][-1].get("id") == stage["id"] and job["records"][-1].get("status") in {"FAILED", "CANCELLED", "RUNNING"}:
                job["records"][-1]["status"] = "RETRYING"
                job["records"][-1]["message"] = "Retrying from the saved mesh checkpoint."
        props.state = "RUNNING"
        props.cancel_requested = False
        props.awaiting_stage_id = ""
        _restore_checkpoint(job)
        _cleanup_job_objects(job, keep_objects=(job["checkpoint_work_obj"], *job["preserved_outputs"]))
        job["owned_objects"] = {
            obj.as_pointer(): obj
            for obj in bpy.data.objects
            if obj.get(JOB_ID_KEY) == job["id"]
        }
        _activate(context, job["work_obj"])
        job["source_obj"].hide_set(True)
        _start_modal_runtime(operator, context, job)
        _save_ui_state(job, "Resuming from the last valid mesh checkpoint.")
        return {"RUNNING_MODAL"}
    except Exception as exc:
        props.state = "FAILED"
        props.last_summary = f"Pipeline checkpoint could not resume: {exc}"
        operator.report({"ERROR"}, props.last_summary)
        return {"CANCELLED"}


def complete_external_stage(context, stage_id, state, message="", *, result_object=None, created_objects=(), result_collection=None):
    """Queue a completion from an existing modal operator for the pipeline timer."""
    props = getattr(context.scene, "uav_pipeline_props", None)
    if props is None:
        return False
    job = ACTIVE_JOBS.get(props.job_id)
    if job is None or job.get("awaiting_stage_id") != stage_id:
        return False
    normalized = state if state in {"SUCCEEDED", "PARTIAL", "FAILED", "CANCELLED"} else "FAILED"
    job["external_result"] = {
        "state": normalized,
        "message": str(message),
        "result_object": result_object,
        "created_objects": tuple(created_objects or ()),
        "result_collection": result_collection,
    }
    return True


def modal(operator, context, event):
    job_id = getattr(operator, "_pipeline_job_id", "")
    job = ACTIVE_JOBS.get(job_id)
    if job is None:
        return {"CANCELLED"}
    if event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS":
        job["props"].cancel_requested = True
        if job.get("awaiting_stage_id"):
            job["props"].last_summary = "Cancellation requested. Waiting for the current operator to stop safely."
            return {"PASS_THROUGH"}
        _finalize_job(job, context, "CANCELLED")
        return {"CANCELLED"}
    if event.type != "TIMER":
        return {"PASS_THROUGH"}
    now = time.monotonic()
    if now - job.get("last_tick", 0.0) < TIMER_INTERVAL * 0.8:
        return {"PASS_THROUGH"}
    job["last_tick"] = now
    return _advance(job, context)


def request_cancel(context):
    props = context.scene.uav_pipeline_props
    job = ACTIVE_JOBS.get(props.job_id)
    if job is None:
        props.cancel_requested = True
        return bool(props.resume_available)
    props.cancel_requested = True
    if job.get("awaiting_stage_id"):
        props.last_summary = "Cancellation requested. The active Blender operator must reach a safe stop point."
    return True


def discard_checkpoint(context):
    props = context.scene.uav_pipeline_props
    if props.state == "RUNNING":
        raise RuntimeError("Cancel the active pipeline before discarding its checkpoint.")
    job_id = props.job_id
    collection = props.output_collection
    for obj in tuple(bpy.data.objects):
        try:
            if obj.get(JOB_ID_KEY) == job_id:
                _remove_object(obj)
        except (ReferenceError, RuntimeError):
            continue
    for candidate_collection in tuple(bpy.data.collections):
        try:
            if candidate_collection.get(JOB_ID_KEY) == job_id and not candidate_collection.objects:
                _remove_collection_if_empty(candidate_collection)
        except (ReferenceError, RuntimeError):
            continue
    _clear_checkpoint(props)
    _remove_collection_if_empty(collection)
    source = props.source_object
    if source is not None:
        try:
            source.hide_set(bool(props.source_was_hidden))
        except (ReferenceError, RuntimeError):
            pass
    props.state = "IDLE"
    props.resume_available = False
    props.cancel_requested = False
    props.source_object = None
    props.work_object = None
    props.checkpoint_work_object = None
    props.output_collection = None
    props.job_id = ""
    props.source_signature = ""
    props.configuration_signature = ""
    props.checkpoint_signature = ""
    props.stage_plan_json = "[]"
    props.stage_log_json = "[]"
    props.progress = 0.0
    props.next_stage_index = 0
    props.stage_count = 0
    props.current_stage_id = ""
    props.current_stage_name = ""
    props.awaiting_stage_id = ""
    props.last_summary = "Pipeline checkpoint discarded. The source mesh was kept."


@persistent
def _recover_saved_pipeline(_unused):
    """Convert interrupted saved jobs into resumable checkpoints after file load."""
    for scene in bpy.data.scenes:
        props = getattr(scene, "uav_pipeline_props", None)
        if props is None or props.state != "RUNNING":
            continue
        source = props.source_object
        work = props.checkpoint_work_object
        checkpoint = props.checkpoint_mesh
        if source is None or work is None or checkpoint is None:
            props.state = "FAILED"
            props.resume_available = False
            props.last_summary = "The saved pipeline had no valid checkpoint and cannot resume."
            continue
        try:
            old_mesh = work.data
            work.data = checkpoint.copy()
            _remove_mesh_if_unused(old_mesh)
            work[JOB_ID_KEY] = props.job_id
            props.work_object = work
            props.next_stage_index = max(0, int(props.next_stage_index))
            props.awaiting_stage_id = ""
            props.cancel_requested = False
            props.state = "PARTIAL"
            props.resume_available = True
            props.last_summary = "Blender reopened an interrupted job at its last mesh checkpoint. Resume retries its current stage."
        except (ReferenceError, RuntimeError, TypeError) as exc:
            props.state = "FAILED"
            props.resume_available = False
            props.last_summary = f"Could not restore the saved pipeline checkpoint: {exc}"


def register_handlers():
    handlers = bpy.app.handlers.load_post
    for handler in tuple(handlers):
        if getattr(handler, "__name__", "") == _recover_saved_pipeline.__name__:
            handlers.remove(handler)
    handlers.append(_recover_saved_pipeline)


def unregister_handlers():
    handlers = bpy.app.handlers.load_post
    for handler in tuple(handlers):
        if getattr(handler, "__name__", "") == _recover_saved_pipeline.__name__:
            handlers.remove(handler)
