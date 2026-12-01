"""Scene-safe helpers for the adaptive retopology controller."""

import bpy
import json


def object_pointers():
    return {obj.as_pointer() for obj in bpy.data.objects}


def collection_pointers():
    return {collection.as_pointer() for collection in bpy.data.collections}


def capture_view_state(context):
    view_layer_objects = tuple(context.view_layer.objects)
    return {
        "active": context.view_layer.objects.active,
        "mode": context.mode,
        "selected": {obj.as_pointer() for obj in view_layer_objects if obj.select_get()},
        "hidden": {obj.as_pointer(): obj.hide_get() for obj in view_layer_objects},
    }


def restore_view_state(context, state):
    active = state.get("active")
    for obj in tuple(context.view_layer.objects):
        try:
            pointer = obj.as_pointer()
            if pointer in state.get("hidden", {}):
                obj.hide_set(bool(state["hidden"][pointer]))
            obj.select_set(pointer in state.get("selected", set()))
        except (ReferenceError, RuntimeError):
            continue
    try:
        context.view_layer.objects.active = active if active and active.name in bpy.data.objects else None
    except (ReferenceError, RuntimeError):
        context.view_layer.objects.active = None
    if active is not None and context.view_layer.objects.active is active:
        previous_mode = str(state.get("mode", "OBJECT"))
        try:
            if previous_mode == 'EDIT_MESH' and active.type == 'MESH' and active.mode != 'EDIT':
                bpy.ops.object.mode_set(mode='EDIT')
            elif previous_mode in {'SCULPT', 'VERTEX_PAINT', 'WEIGHT_PAINT', 'TEXTURE_PAINT'} and active.mode != previous_mode:
                bpy.ops.object.mode_set(mode=previous_mode)
        except (RuntimeError, TypeError):
            pass


def create_candidate_collection(context, source_obj, job_id):
    name = f"{source_obj.name}_AdaptiveRetopo_{job_id}"
    collection = bpy.data.collections.new(name)
    context.scene.collection.children.link(collection)
    return collection


def create_trial_input(source_obj, collection, job_id, attempt_index):
    trial = source_obj.copy()
    trial.data = source_obj.data.copy()
    trial.name = f"{source_obj.name}_AdaptiveInput_{job_id}_{attempt_index:02d}"
    trial.data.name = trial.name + "_Mesh"
    collection.objects.link(trial)
    trial.hide_set(False)
    return trial


def activate_only(context, obj):
    for candidate in tuple(context.view_layer.objects):
        try:
            candidate.select_set(False)
        except (ReferenceError, RuntimeError):
            pass
    obj.hide_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj


def find_new_mesh_objects(pointer_snapshot, exclude=()):
    excluded = {obj.as_pointer() for obj in exclude if obj is not None}
    return [
        obj for obj in bpy.data.objects
        if obj.type == 'MESH'
        and obj.as_pointer() not in pointer_snapshot
        and obj.as_pointer() not in excluded
    ]


def move_object_to_collection(obj, collection):
    for previous in tuple(obj.users_collection):
        previous.objects.unlink(obj)
    collection.objects.link(obj)


def remove_object(obj):
    if obj is None:
        return
    data = getattr(obj, "data", None)
    try:
        bpy.data.objects.remove(obj, do_unlink=True)
    except (ReferenceError, RuntimeError, TypeError):
        return
    if data is not None and getattr(data, "users", 1) == 0:
        try:
            bpy.data.meshes.remove(data)
        except (ReferenceError, RuntimeError, TypeError):
            pass


def remove_new_collections(pointer_snapshot):
    for collection in tuple(bpy.data.collections):
        if collection.as_pointer() in pointer_snapshot or len(collection.objects) != 0:
            continue
        try:
            for scene in tuple(bpy.data.scenes):
                if any(child == collection for child in scene.collection.children):
                    scene.collection.children.unlink(collection)
            for parent in tuple(collection.users_collection):
                parent.children.unlink(collection)
            bpy.data.collections.remove(collection)
        except (ReferenceError, RuntimeError):
            pass


def mark_candidate(candidate, source_obj, job_id, engine, attempt, evaluation):
    candidate["uav_role"] = "ADAPTIVE_RETOPO_CANDIDATE"
    candidate["uav_stage"] = "RETOPO"
    candidate["uav_source_object"] = source_obj.name
    candidate["uav_adaptive_job_id"] = job_id
    candidate["uav_adaptive_engine"] = engine
    candidate["uav_adaptive_attempt"] = int(attempt)
    candidate["uav_adaptive_score"] = float(evaluation["score"])
    candidate["uav_adaptive_valid"] = bool(evaluation["valid"])
    candidate["uav_adaptive_candidate_state"] = "PENDING"
    candidate["uav_can_continue_pipeline"] = True
    candidate["uav_can_be_bake_source"] = False
    candidate["uav_adaptive_evaluation_json"] = json.dumps(
        evaluation,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )


def retain_best_candidates(candidates, best_candidate):
    for candidate, evaluation in candidates:
        is_best = candidate == best_candidate
        candidate["uav_adaptive_candidate_state"] = (
            "BEST" if is_best else "ALTERNATE" if evaluation.get("valid") else "INVALID"
        )
        candidate.hide_set(not is_best)
        candidate.hide_render = not is_best


def summarize_job(engine, attempt_count, elapsed_seconds, best_candidate, best_evaluation, state):
    if best_candidate is None:
        return (
            f"{state.title()}: {attempt_count} attempt(s) with {engine}; "
            f"no valid candidate. Time {elapsed_seconds:.1f}s."
        )
    return (
        f"{state.title()}: {attempt_count} attempt(s) with {engine}; "
        f"best candidate {best_candidate.name}, score {best_evaluation['score']:.1f}/100, "
        f"{best_evaluation['actual_quads']:,} quads. Time {elapsed_seconds:.1f}s."
    )
