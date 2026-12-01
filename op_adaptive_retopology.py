"""Modal, bounded controller for multiple retopology candidate attempts."""

import json
import time
import uuid

import bpy
from bpy.app.handlers import persistent
from bpy.types import Operator

from . import adaptive_retopology, mesh_quality, retopo_adapters
from .op_autoremesher import autoremesher_is_active, cancel_active_autoremesher


_ADAPTIVE_JOB_ACTIVE = False
_ACTIVE_ADAPTIVE_OPERATOR = None


def _is_adaptive_load_handler(handler):
    return (
        getattr(handler, "__module__", None) == __name__
        and getattr(handler, "__name__", None) == "_reset_interrupted_adaptive_job"
    )


@persistent
def _reset_interrupted_adaptive_job(_unused=None):
    """Release stale modal state when Blender loads a different project."""
    global _ADAPTIVE_JOB_ACTIVE, _ACTIVE_ADAPTIVE_OPERATOR

    message = "Adaptive retopology was interrupted when this project was loaded. Run it again."
    operator = _ACTIVE_ADAPTIVE_OPERATOR
    job = getattr(operator, "_job", None) if operator is not None else None
    if job is not None:
        job["interrupted_by_file_load"] = True
        if job.get("auto_waiting"):
            try:
                cancel_active_autoremesher(bpy.context, message)
            except Exception:
                pass
        window_manager = job.get("window_manager")
        timer = job.get("timer")
        if timer is not None and window_manager is not None:
            try:
                window_manager.event_timer_remove(timer)
            except (AttributeError, ReferenceError, RuntimeError):
                pass
            job["timer"] = None
        if window_manager is not None:
            try:
                window_manager.progress_end()
            except (AttributeError, ReferenceError, RuntimeError):
                pass
        try:
            operator._set_status(bpy.context, None)
        except (AttributeError, ReferenceError, RuntimeError):
            pass

    # Blender runs add-on registration with restricted data access. In that
    # context bpy.data exists, but it may not expose the scene collection yet.
    scenes = getattr(getattr(bpy, "data", None), "scenes", ())
    for scene in tuple(scenes):
        props = getattr(scene, "uav_retopo_props", None)
        if props is not None and props.last_state == 'RUNNING':
            props.last_state = 'CANCELLED'
            props.last_summary = message
            props.last_report_json = ""

    _ACTIVE_ADAPTIVE_OPERATOR = None
    _ADAPTIVE_JOB_ACTIVE = False


def register_handlers():
    handlers = bpy.app.handlers.load_post
    for handler in tuple(handlers):
        if _is_adaptive_load_handler(handler):
            handlers.remove(handler)
    handlers.append(_reset_interrupted_adaptive_job)
    _reset_interrupted_adaptive_job()


def unregister_handlers():
    handlers = bpy.app.handlers.load_post
    for handler in tuple(handlers):
        if _is_adaptive_load_handler(handler):
            handlers.remove(handler)
    _reset_interrupted_adaptive_job()


class UAV_OT_adaptive_retopology(Operator):
    bl_idname = "uav.adaptive_retopology"
    bl_label = "Run Adaptive Retopology"
    bl_description = (
        "Recommend a supported retopology engine, run bounded attempts on copies, "
        "and retain the best valid candidate"
    )
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (
            obj is not None
            and obj.type == 'MESH'
            and not _ADAPTIVE_JOB_ACTIVE
        )

    def _initialize(self, context):
        props = context.scene.uav_retopo_props
        source_obj = context.active_object
        job_started_at = time.perf_counter()
        source_state = adaptive_retopology.capture_view_state(context)
        if source_obj.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        if not source_obj.data.polygons:
            raise RuntimeError("The active mesh has no faces.")

        engine, capabilities, recommendation = retopo_adapters.choose_engine(
            props.engine,
            context,
            source_obj,
        )
        if engine == "QUADWILD" and context.scene.uav_quadwild_props.use_cache:
            raise RuntimeError("Disable QuadWild Use Cache before adaptive runs. Cached field data may belong to another mesh.")
        if engine == "AUTOREMESHER" and autoremesher_is_active():
            raise RuntimeError("An AutoRemesher job is already running.")
        auto_props = context.scene.uav_autoremesher_props
        attempts = retopo_adapters.build_attempts(
            engine,
            props.budget_mode,
            props.target_quads,
            props.target_tolerance_percent,
            props.max_attempts,
            auto_props.adaptive_density,
        )
        if not attempts:
            raise RuntimeError("The selected budget produced no supported candidate attempts.")

        job_id = uuid.uuid4().hex[:8]
        collection = adaptive_retopology.create_candidate_collection(context, source_obj, job_id)
        props.last_state = 'RUNNING'
        props.last_summary = f"Preparing {len(attempts)} candidate attempt(s) with {retopo_adapters.ENGINE_LABELS[engine]}…"
        props.last_report_json = ""
        props.last_best_object = None
        props.last_candidate_collection = collection
        props.last_job_id = job_id
        return {
            "id": job_id,
            "source_obj": source_obj,
            "source_signature": mesh_quality.mesh_signature(source_obj),
            "source_state": source_state,
            "candidate_collection": collection,
            "collection_snapshot": adaptive_retopology.collection_pointers(),
            "object_snapshot": adaptive_retopology.object_pointers(),
            "engine": engine,
            "engine_label": retopo_adapters.ENGINE_LABELS[engine],
            "capabilities": capabilities,
            "recommendation": recommendation,
            "attempts": attempts,
            "attempt_records": [],
            "candidates": [],
            "best_candidate": None,
            "best_evaluation": None,
            "props": props,
            "bake_reference_before": context.scene.uav_bake_props.highpoly_object,
            "started_at": job_started_at,
            "time_budget": int(props.time_budget_seconds),
            "target_tolerance": float(props.target_tolerance_percent),
            "policy": props.budget_mode,
            "current_index": 0,
            "trial_input": None,
            "phase": "NEXT",
            "auto_waiting": False,
            "attempt_started_at": 0.0,
            "attempt_object_snapshot": set(),
            "attempt_collection_snapshot": set(),
            "cancel_requested": False,
            "budget_exhausted": False,
            "stop_reason": "",
            "timer": None,
            "window_manager": context.window_manager,
        }

    def _remaining_seconds(self):
        job = self._job
        return max(0.0, job["time_budget"] - (time.perf_counter() - job["started_at"]))

    def _set_status(self, context, text):
        workspace = getattr(context, "workspace", None)
        if workspace is not None:
            try:
                workspace.status_text_set(text)
            except (ReferenceError, RuntimeError):
                pass

    def _remove_attempt_artifacts(self, job, keep=()):
        keep_ptrs = {obj.as_pointer() for obj in keep if obj is not None}
        created = adaptive_retopology.find_new_mesh_objects(
            job["attempt_object_snapshot"],
            exclude=(job.get("trial_input"),),
        )
        for obj in created:
            if obj.as_pointer() not in keep_ptrs:
                adaptive_retopology.remove_object(obj)
        adaptive_retopology.remove_new_collections(job["attempt_collection_snapshot"])

    def _restore_bake_reference(self, context, job):
        bake_props = context.scene.uav_bake_props
        trial = job.get("trial_input")
        if trial is not None and bake_props.highpoly_object == trial:
            bake_props.highpoly_object = job["bake_reference_before"]

    def _new_outputs(self, job):
        trial = job.get("trial_input")
        created = adaptive_retopology.find_new_mesh_objects(
            job["attempt_object_snapshot"],
            exclude=(trial,),
        )
        prefix = trial.name if trial else ""
        engine_suffix = {
            "QUADRIFLOW": "_QuadriFlow",
            "QUADWILD": "_QuadWild",
            "AUTOREMESHER": "_AutoRemesher",
        }.get(job["engine"], "")
        base = prefix.replace("_QEM", "")
        if job["engine"] in {"QUADWILD", "AUTOREMESHER"}:
            base = base.replace("_Voxel", "")
        expected_prefix = base + engine_suffix
        matching = [obj for obj in created if expected_prefix and obj.name.startswith(expected_prefix)]
        return matching or created

    def _record_attempt_failure(self, context, reason):
        job = self._job
        attempt = job["attempts"][job["current_index"]]
        job["attempt_records"].append({
            "index": attempt["index"],
            "target_quads": attempt["target_quads"],
            "parameters": attempt["parameters"],
            "status": "FAILED",
            "reason": str(reason),
            "elapsed_seconds": max(0.0, time.perf_counter() - job["attempt_started_at"]),
        })
        self._remove_attempt_artifacts(job)
        self._restore_bake_reference(context, job)
        adaptive_retopology.remove_object(job.get("trial_input"))
        job["trial_input"] = None
        job["current_index"] += 1
        job["phase"] = "NEXT"
        self._set_status(context, f"Adaptive retopology: attempt failed — {reason}")

    def _complete_attempt(self, context):
        job = self._job
        attempt = job["attempts"][job["current_index"]]
        outputs = self._new_outputs(job)
        if not outputs:
            self._record_attempt_failure(context, "The engine returned without a separate mesh candidate.")
            return

        candidate = outputs[0]
        for extra in outputs[1:]:
            adaptive_retopology.remove_object(extra)
        adaptive_retopology.move_object_to_collection(candidate, job["candidate_collection"])
        elapsed = max(0.0, time.perf_counter() - job["attempt_started_at"])
        try:
            evaluation = retopo_adapters.evaluate_candidate(
                context,
                job["source_obj"],
                candidate,
                attempt["target_quads"],
                job["policy"],
                elapsed,
                job["time_budget"],
                job["target_tolerance"],
            )
        except Exception as exc:
            adaptive_retopology.remove_object(candidate)
            self._record_attempt_failure(context, f"Candidate evaluation failed: {exc}")
            return

        adaptive_retopology.mark_candidate(
            candidate,
            job["source_obj"],
            job["id"],
            job["engine"],
            attempt["index"],
            evaluation,
        )
        job["candidates"].append((candidate, evaluation))
        job["attempt_records"].append({
            "index": attempt["index"],
            "target_quads": attempt["target_quads"],
            "parameters": attempt["parameters"],
            "status": "VALID" if evaluation["valid"] else "INVALID",
            "candidate": candidate.name,
            "evaluation": evaluation,
        })
        if evaluation["valid"] and (
            job["best_evaluation"] is None
            or evaluation["score"] > job["best_evaluation"]["score"]
        ):
            job["best_candidate"] = candidate
            job["best_evaluation"] = evaluation

        self._remove_attempt_artifacts(job, keep=(candidate,))
        self._restore_bake_reference(context, job)
        adaptive_retopology.remove_object(job.get("trial_input"))
        job["trial_input"] = None
        job["current_index"] += 1
        job["phase"] = "NEXT"
        self._set_status(
            context,
            f"Adaptive retopology: evaluated candidate {attempt['index']}/{len(job['attempts'])} "
            f"(score {evaluation['score']:.1f})…",
        )
        try:
            job["window_manager"].progress_update(job["current_index"])
        except (AttributeError, ReferenceError, RuntimeError):
            pass

    def _invoke_engine(self, context):
        job = self._job
        attempt = job["attempts"][job["current_index"]]
        remaining = self._remaining_seconds()
        if remaining <= 0.0:
            job["budget_exhausted"] = True
            return False

        if mesh_quality.mesh_signature(job["source_obj"]) != job["source_signature"]:
            raise RuntimeError("The source mesh changed during the job. The current attempt was stopped.")

        trial = adaptive_retopology.create_trial_input(
            job["source_obj"],
            job["candidate_collection"],
            job["id"],
            attempt["index"],
        )
        job["trial_input"] = trial
        adaptive_retopology.activate_only(context, trial)
        job["attempt_object_snapshot"] = adaptive_retopology.object_pointers()
        job["attempt_collection_snapshot"] = adaptive_retopology.collection_pointers()
        job["attempt_started_at"] = time.perf_counter()
        job["phase"] = "RUNNING_ENGINE"
        self._set_status(
            context,
            f"Adaptive retopology: {job['engine_label']} candidate "
            f"{attempt['index']}/{len(job['attempts'])}… Press Esc to cancel between stages.",
        )

        parameters = attempt["parameters"]
        if job["engine"] == "QUADRIFLOW":
            result = bpy.ops.uav.quadriflow_retopo(
                'EXEC_DEFAULT',
                target_quads_override=parameters["target_faces"],
            )
            if 'FINISHED' not in result:
                self._record_attempt_failure(context, "QuadriFlow did not finish this candidate.")
            else:
                self._complete_attempt(context)
            return True

        if job["engine"] == "QUADWILD":
            qw_props = context.scene.uav_quadwild_props
            old_debug = bool(qw_props.debug)
            old_time_limit = int(qw_props.time_limit)
            qw_props.time_limit = min(old_time_limit, max(1, int(remaining)))
            parameters["time_limit_seconds"] = int(qw_props.time_limit)
            qw_props.debug = False
            try:
                result = bpy.ops.uav.quadwild_retopo(
                    'EXEC_DEFAULT',
                    target_tri_equivalent_override=parameters["target_triangle_equivalent"],
                )
            finally:
                qw_props.debug = old_debug
                qw_props.time_limit = old_time_limit
            if 'FINISHED' not in result:
                self._record_attempt_failure(context, "QuadWild did not finish this candidate.")
            else:
                self._complete_attempt(context)
            return True

        if job["engine"] == "AUTOREMESHER":
            auto_props = context.scene.uav_autoremesher_props
            auto_props.last_run_state = 'IDLE'
            result = bpy.ops.uav.autoremesher_retopo(
                'INVOKE_DEFAULT' if not bpy.app.background else 'EXEC_DEFAULT',
                target_quads_override=parameters["target_quads_override"],
                adaptivity_override=parameters["adaptivity_override"],
                maximum_seconds_override=max(1, int(remaining)),
            )
            if 'RUNNING_MODAL' in result:
                job["auto_waiting"] = True
                job["phase"] = "WAIT_AUTOREMESHER"
                return True
            if 'FINISHED' in result:
                self._complete_attempt(context)
            else:
                self._record_attempt_failure(
                    context,
                    auto_props.last_message or "AutoRemesher did not finish this candidate.",
                )
            return True

        raise RuntimeError(f"No adapter is implemented for {job['engine']}.")

    def _poll_autoremesher(self, context):
        job = self._job
        auto_props = context.scene.uav_autoremesher_props
        state = auto_props.last_run_state
        if state == 'RUNNING':
            elapsed = time.perf_counter() - job["attempt_started_at"]
            self._set_status(context, f"Adaptive retopology: AutoRemesher running ({elapsed:.1f}s)… Press Esc to cancel")
            return
        if state == 'SUCCEEDED':
            if mesh_quality.mesh_signature(job["source_obj"]) != job["source_signature"]:
                job["stop_reason"] = "The source mesh changed while AutoRemesher was running."
                self._record_attempt_failure(context, job["stop_reason"])
            else:
                self._complete_attempt(context)
        else:
            self._record_attempt_failure(context, auto_props.last_message or f"AutoRemesher job state: {state}.")
        job["auto_waiting"] = False

    def _finish(self, context, requested_state):
        job = getattr(self, "_job", None)
        if not job:
            global _ADAPTIVE_JOB_ACTIVE, _ACTIVE_ADAPTIVE_OPERATOR
            _ADAPTIVE_JOB_ACTIVE = False
            if _ACTIVE_ADAPTIVE_OPERATOR is self:
                _ACTIVE_ADAPTIVE_OPERATOR = None
            return {'CANCELLED'}
        if job.get("auto_waiting"):
            auto_state = context.scene.uav_autoremesher_props.last_run_state
            if auto_state == 'SUCCEEDED':
                self._complete_attempt(context)
            else:
                cancel_active_autoremesher(context, "AutoRemesher was cancelled by the adaptive controller.")
                self._remove_attempt_artifacts(job)
            job["auto_waiting"] = False
        if job.get("trial_input") is not None:
            self._restore_bake_reference(context, job)
            adaptive_retopology.remove_object(job["trial_input"])
            job["trial_input"] = None

        candidates = job["candidates"]
        best = job["best_candidate"]
        if candidates:
            adaptive_retopology.retain_best_candidates(candidates, best)
        elif job["candidate_collection"] is not None:
            collection = job["candidate_collection"]
            if len(collection.objects) == 0:
                try:
                    context.scene.collection.children.unlink(collection)
                    bpy.data.collections.remove(collection)
                    job["candidate_collection"] = None
                except (ReferenceError, RuntimeError):
                    pass

        elapsed = max(0.0, time.perf_counter() - job["started_at"])
        if requested_state == 'CANCELLED':
            state = 'CANCELLED'
        elif best is None:
            state = 'FAILED'
        elif job["budget_exhausted"] or job["stop_reason"]:
            state = 'PARTIAL'
        else:
            state = 'SUCCEEDED'

        report = {
            "schema_version": 1,
            "formula_version": "adaptive-retopo-v1",
            "job_id": job["id"],
            "source_object": job["source_obj"].name,
            "source_signature": job["source_signature"],
            "engine": job["engine"],
            "engine_label": job["engine_label"],
            "recommendation": job["recommendation"],
            "capabilities": job["capabilities"],
            "budget_mode": job["policy"],
            "budget_seconds": job["time_budget"],
            "elapsed_seconds": elapsed,
            "max_attempts": len(job["attempts"]),
            "attempts_completed": len(job["attempt_records"]),
            "budget_exhausted": bool(job["budget_exhausted"]),
            "stop_reason": job["stop_reason"],
            "attempt_records": job["attempt_records"],
            "candidate_collection": job["candidate_collection"].name if job["candidate_collection"] else "",
            "best_candidate": best.name if best else "",
            "best_evaluation": job["best_evaluation"],
            "cancellation_limits": {
                "QuadriFlow": "The Blender operator is synchronous and cannot be interrupted during its native call.",
                "QuadWild": "The field tracing and ILP calls are synchronous and cannot be interrupted during their native call.",
                "AutoRemesher": "The external process can be terminated by the controller between modal events.",
            },
        }
        props = job["props"]
        props.last_state = state
        props.last_best_object = best
        props.last_candidate_collection = job["candidate_collection"]
        props.last_summary = adaptive_retopology.summarize_job(
            job["engine_label"],
            len(job["attempt_records"]),
            elapsed,
            best,
            job["best_evaluation"],
            state,
        )
        props.last_report_json = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if best is not None:
            self.report({'INFO'}, props.last_summary)
        else:
            self.report({'WARNING'}, props.last_summary)

        adaptive_retopology.restore_view_state(context, job["source_state"])
        try:
            from .pipeline_controller import complete_external_stage

            complete_external_stage(
                context,
                "RETOPOLOGY",
                state,
                props.last_summary,
                result_object=best,
                created_objects=(
                    tuple(job["candidate_collection"].objects)
                    if job.get("candidate_collection") is not None
                    else ()
                ),
                result_collection=job.get("candidate_collection"),
            )
        except Exception as exc:
            print(f"MeshForge pipeline retopology callback failed: {exc}")
        self._set_status(context, None)
        timer = job.get("timer")
        if timer is not None:
            try:
                job["window_manager"].event_timer_remove(timer)
            except (ReferenceError, RuntimeError):
                pass
            job["timer"] = None
        if hasattr(job["window_manager"], "progress_end"):
            try:
                job["window_manager"].progress_end()
            except (ReferenceError, RuntimeError):
                pass
        self._job = None
        _ADAPTIVE_JOB_ACTIVE = False
        if _ACTIVE_ADAPTIVE_OPERATOR is self:
            _ACTIVE_ADAPTIVE_OPERATOR = None
        return {'CANCELLED'} if state == 'CANCELLED' else {'FINISHED'}

    def _advance(self, context):
        job = self._job
        if job["phase"] == "WAIT_AUTOREMESHER":
            self._poll_autoremesher(context)
            if job.get("cancel_requested") and job["phase"] != "WAIT_AUTOREMESHER":
                return self._finish(context, 'CANCELLED')
            return {'RUNNING_MODAL'}

        if mesh_quality.mesh_signature(job["source_obj"]) != job["source_signature"]:
            if job.get("auto_waiting"):
                cancel_active_autoremesher(context, "The source mesh changed; AutoRemesher was stopped.")
                job["auto_waiting"] = False
            job["stop_reason"] = "The source mesh changed during the job."
            return self._finish(context, 'FAILED')

        if job["current_index"] >= len(job["attempts"]):
            return self._finish(context, 'FINISHED')

        if self._remaining_seconds() <= 0.0:
            job["budget_exhausted"] = True
            return self._finish(context, 'FINISHED')

        try:
            self._invoke_engine(context)
        except Exception as exc:
            self._record_attempt_failure(context, str(exc))
        return {'RUNNING_MODAL'}

    def invoke(self, context, _event):
        global _ADAPTIVE_JOB_ACTIVE, _ACTIVE_ADAPTIVE_OPERATOR
        if context.window is None or bpy.app.background:
            self.report({'ERROR'}, "Adaptive retopology needs an interactive Blender window.")
            return {'CANCELLED'}
        try:
            initial_view_state = adaptive_retopology.capture_view_state(context)
            self._job = self._initialize(context)
            _ADAPTIVE_JOB_ACTIVE = True
            _ACTIVE_ADAPTIVE_OPERATOR = self
            self._job["timer"] = context.window_manager.event_timer_add(0.1, window=context.window)
            context.window_manager.modal_handler_add(self)
            context.window_manager.progress_begin(0, len(self._job["attempts"]))
            self._set_status(context, "Adaptive retopology: ready… Press Esc to cancel between stages.")
        except Exception as exc:
            _ADAPTIVE_JOB_ACTIVE = False
            if _ACTIVE_ADAPTIVE_OPERATOR is self:
                _ACTIVE_ADAPTIVE_OPERATOR = None
            job = getattr(self, "_job", None)
            if job:
                if job.get("timer") is not None:
                    try:
                        job["window_manager"].event_timer_remove(job["timer"])
                    except (ReferenceError, RuntimeError):
                        pass
                try:
                    job["window_manager"].progress_end()
                except (AttributeError, ReferenceError, RuntimeError):
                    pass
                if job.get("trial_input") is not None:
                    adaptive_retopology.remove_object(job["trial_input"])
                collection = job.get("candidate_collection")
                if collection is not None and len(collection.objects) == 0:
                    try:
                        context.scene.collection.children.unlink(collection)
                        bpy.data.collections.remove(collection)
                    except (ReferenceError, RuntimeError):
                        pass
                adaptive_retopology.restore_view_state(context, job.get("source_state", {}))
            elif 'initial_view_state' in locals():
                adaptive_retopology.restore_view_state(context, initial_view_state)
            props = context.scene.uav_retopo_props
            props.last_state = 'FAILED'
            props.last_summary = f"Adaptive retopology could not start: {exc}"
            props.last_report_json = ""
            self.report({'ERROR'}, props.last_summary)
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}

    def execute(self, context):
        if not bpy.app.background and context.window is not None:
            return self.invoke(context, None)
        self.report({'ERROR'}, "Adaptive retopology currently requires an interactive Blender window.")
        return {'CANCELLED'}

    def modal(self, context, event):
        job = getattr(self, "_job", None)
        if job is None:
            return {'CANCELLED'}
        if job.get("interrupted_by_file_load"):
            self._job = None
            return {'CANCELLED'}

        pipeline_props = getattr(context.scene, "uav_pipeline_props", None)
        if (
            pipeline_props is not None
            and pipeline_props.state == 'RUNNING'
            and pipeline_props.awaiting_stage_id == "RETOPOLOGY"
            and pipeline_props.cancel_requested
            and not job.get("cancel_requested")
        ):
            if job.get("auto_waiting"):
                cancel_active_autoremesher(context, "AutoRemesher was stopped by the MeshForge pipeline controller.")
                job["cancel_requested"] = True
                return {'RUNNING_MODAL'}
            return self._finish(context, 'CANCELLED')
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            if job.get("auto_waiting"):
                cancel_active_autoremesher(context, "AutoRemesher was cancelled by the adaptive controller.")
                job["cancel_requested"] = True
                return {'PASS_THROUGH'}
            return self._finish(context, 'CANCELLED')
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        try:
            return self._advance(context)
        except Exception as exc:
            message = f"Adaptive retopology stopped after an internal error: {exc}"
            job = getattr(self, "_job", None)
            if job is not None:
                job["stop_reason"] = message
                try:
                    return self._finish(context, 'FAILED')
                except Exception as finish_exc:
                    message += f" Cleanup also failed: {finish_exc}"
                    self._emergency_release(context, message)
            else:
                self._emergency_release(context, message)
            self.report({'ERROR'}, message)
            return {'CANCELLED'}

    def _emergency_release(self, context, message):
        global _ADAPTIVE_JOB_ACTIVE, _ACTIVE_ADAPTIVE_OPERATOR
        job = getattr(self, "_job", None)
        if job is not None:
            if job.get("auto_waiting"):
                try:
                    cancel_active_autoremesher(context, message)
                except Exception:
                    pass
            try:
                self._restore_bake_reference(context, job)
            except Exception:
                pass
            try:
                adaptive_retopology.remove_object(job.get("trial_input"))
            except Exception:
                pass
            try:
                if job.get("candidates"):
                    adaptive_retopology.retain_best_candidates(
                        job["candidates"], job.get("best_candidate")
                    )
            except Exception:
                pass
            try:
                adaptive_retopology.restore_view_state(context, job.get("source_state", {}))
            except Exception:
                pass
            props = job.get("props")
            if props is not None:
                try:
                    props.last_state = 'PARTIAL' if job.get("best_candidate") else 'FAILED'
                    props.last_summary = message
                    props.last_report_json = ""
                    props.last_best_object = job.get("best_candidate")
                    props.last_candidate_collection = job.get("candidate_collection")
                except (ReferenceError, RuntimeError, TypeError):
                    pass
            window_manager = job.get("window_manager")
            timer = job.get("timer")
            if timer is not None and window_manager is not None:
                try:
                    window_manager.event_timer_remove(timer)
                except (AttributeError, ReferenceError, RuntimeError):
                    pass
            if window_manager is not None:
                try:
                    window_manager.progress_end()
                except (AttributeError, ReferenceError, RuntimeError):
                    pass
        try:
            self._set_status(context, None)
        except Exception:
            pass
        self._job = None
        _ADAPTIVE_JOB_ACTIVE = False
        if _ACTIVE_ADAPTIVE_OPERATOR is self:
            _ACTIVE_ADAPTIVE_OPERATOR = None

    def cancel(self, context):
        if getattr(self, "_job", None):
            self._finish(context, 'CANCELLED')
