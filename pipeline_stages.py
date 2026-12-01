"""Stage contracts and adapters for the configurable MeshForge pipeline."""

import hashlib
import json

import bpy

from . import geometry_classification, mesh_health, mesh_quality


STAGE_DEFINITIONS = (
    ("VALIDATE", "Validate Input", "A linked mesh object with polygon data.", "Validated source and work-copy signatures."),
    ("CLASSIFY", "Classify Geometry", "The current work mesh.", "Versioned heuristic labels, evidence, and preset suggestions."),
    ("DIAGNOSE", "Diagnose Topology", "The current work mesh.", "Topology readiness counts and a risk status."),
    ("REPAIR", "Repair Authorized Copy", "The job-owned work copy and explicit repair permission.", "A repaired work copy; the original mesh data stays untouched."),
    ("QEM", "QEM Simplification", "The current work mesh and existing QEM settings.", "A separate simplified candidate selected as the next work mesh."),
    ("RETOPOLOGY", "Adaptive Retopology", "The current work mesh and adaptive retopology settings.", "The best valid candidate selected as the next work mesh."),
    ("QUALITY", "Mesh Quality", "The current work mesh and optional high-poly reference.", "A mesh-quality report with explicit sampling limits."),
    ("SEAMS", "Generate Adaptive Seams", "The current work mesh.", "Managed geometry-aware seam flags on the work mesh."),
    ("UNWRAP", "Unwrap UVs", "The current work mesh and its unwrap settings.", "An active UV map on the work mesh."),
    ("PACK", "Pack UV Islands", "An active UV map and the selected packing backend.", "Packed UV coordinates and packing metrics."),
    ("UV_QUALITY", "Evaluate UV Quality", "The current work mesh with an active UV map.", "UV metrics from the mesh-quality service."),
    ("BAKE", "Bake Textures", "A distinct high-poly source, an active UV map, and bake settings.", "Texture files and connected image nodes on the work mesh."),
    ("MATERIALS", "Check Baked Materials", "A successful bake result.", "A count of image nodes connected to work-mesh materials."),
    ("LODS", "Generate LODs", "The current work mesh, an active UV map, and LOD settings.", "A job-specific LOD collection."),
    ("FINAL_QUALITY", "Final Quality", "The final work mesh and the original high-poly reference.", "The final mesh and UV quality report."),
    ("EXPORT", "Export Asset", "A final work mesh and an explicit output folder.", "A validated engine asset package."),
)


PRESETS = {
    "GAME_READY": {
        "stages": {"use_retopology": True, "use_seams": True, "use_unwrap": True, "use_packing": True, "use_bake": True, "use_lods": True, "use_export": True},
        "retopo": {"target_quads": 5000, "max_attempts": 2, "budget_mode": "ADAPTIVE_BUDGET"},
        "seam": "HARD_SURFACE",
        "packing": "HIGH_QUALITY",
        "bake": {"bake_type": "PBR", "texture_size": "2048"},
        "lod": {"lod_ratio": 0.5, "lod_max_levels": 6},
        "engine": "UNREAL",
        "class": "AUTO",
    },
    "HIGH_FIDELITY": {
        "stages": {"use_retopology": True, "use_seams": True, "use_unwrap": True, "use_packing": True, "use_bake": True, "use_lods": False, "use_export": False},
        "retopo": {"target_quads": 25000, "max_attempts": 3, "budget_mode": "QUALITY_FIRST"},
        "seam": "ORGANIC",
        "packing": "HIGH_QUALITY",
        "bake": {"bake_type": "PBR", "texture_size": "4096"},
        "quality": "CLOSED_ASSET",
        "class": "AUTO",
    },
    "FAST_PROCESSING": {
        "stages": {"use_qem": True, "use_seams": True, "use_unwrap": True, "use_packing": True, "use_bake": False, "use_lods": False, "use_export": False},
        "qem": {"qem_engine": "FAST_DECIMATE", "qem_target_mode": "RATIO", "qem_target_ratio": 0.5},
        "seam": "BALANCED",
        "packing": "FAST",
        "retopo": {"max_attempts": 1, "budget_mode": "PERFORMANCE_FIRST"},
        "class": "AUTO",
    },
    "MOBILE": {
        "stages": {"use_retopology": True, "use_seams": True, "use_unwrap": True, "use_packing": True, "use_bake": True, "use_lods": True, "use_export": True},
        "retopo": {"target_quads": 2500, "max_attempts": 2, "budget_mode": "PERFORMANCE_FIRST"},
        "seam": "BALANCED",
        "packing": "FAST",
        "bake": {"bake_type": "PBR", "texture_size": "1024"},
        "lod": {"lod_ratio": 0.45, "lod_max_levels": 5},
        "engine": "UNITY",
        "class": "AUTO",
    },
    "ENVIRONMENT": {
        "stages": {"use_retopology": True, "use_seams": True, "use_unwrap": True, "use_packing": True, "use_bake": True, "use_lods": False, "use_export": False},
        "retopo": {"target_quads": 10000, "max_attempts": 2},
        "seam": "TERRAIN",
        "packing": "BALANCED",
        "bake": {"bake_type": "PBR", "texture_size": "2048"},
        "quality": "OPEN_SURFACE",
        "class": "AUTO",
    },
    "ARCHITECTURE": {
        "stages": {"use_retopology": True, "use_seams": True, "use_unwrap": True, "use_packing": True, "use_bake": True, "use_lods": False, "use_export": False},
        "retopo": {"target_quads": 12000, "max_attempts": 2},
        "seam": "ARCHITECTURE",
        "packing": "HIGH_QUALITY",
        "bake": {"bake_type": "PBR", "texture_size": "2048"},
        "class": "ARCHITECTURE",
    },
    "ORGANIC": {
        "stages": {"use_retopology": True, "use_seams": True, "use_unwrap": True, "use_packing": True, "use_bake": True, "use_lods": False, "use_export": False},
        "retopo": {"target_quads": 8000, "max_attempts": 2},
        "seam": "ORGANIC",
        "packing": "HIGH_QUALITY",
        "bake": {"bake_type": "PBR", "texture_size": "2048"},
        "class": "ORGANIC",
    },
    "TERRAIN": {
        "stages": {"use_qem": True, "use_seams": True, "use_unwrap": True, "use_packing": True, "use_bake": False, "use_lods": False, "use_export": False},
        "qem": {"qem_engine": "FAST_DECIMATE", "qem_target_mode": "RATIO", "qem_target_ratio": 0.65},
        "seam": "TERRAIN",
        "packing": "FAST",
        "quality": "OPEN_SURFACE",
        "class": "TERRAIN",
    },
}

STAGE_DEFAULTS = {
    "allow_repair": False,
    "use_qem": False,
    "use_retopology": False,
    "use_seams": True,
    "use_unwrap": True,
    "use_packing": True,
    "use_bake": False,
    "use_lods": False,
    "use_export": False,
}


def apply_preset(context, preset_id):
    """Map a named workflow to controls that already exist in the add-on."""
    preset = PRESETS.get(preset_id)
    if preset is None:
        return "Custom settings were kept."
    scene = context.scene
    pipeline = scene.uav_pipeline_props
    for name, value in STAGE_DEFAULTS.items():
        setattr(pipeline, name, value)
    for name, value in preset.get("stages", {}).items():
        setattr(pipeline, name, value)
    for group_name, values in (
        ("uav_props", preset.get("qem", {})),
        ("uav_retopo_props", preset.get("retopo", {})),
        ("uav_bake_props", preset.get("bake", {})),
        ("uav_lod_props", preset.get("lod", {})),
    ):
        group = getattr(scene, group_name, None)
        if group:
            for name, value in values.items():
                setattr(group, name, value)
    if "seam" in preset:
        scene.uav_props.adaptive_seam_preset = preset["seam"]
    if "packing" in preset:
        scene.uav_uvpack_props.quality_preset = preset["packing"]
    if "quality" in preset:
        scene.uav_quality_props.score_profile = preset["quality"]
    if "engine" in preset:
        scene.uav_export_props.target_engine = preset["engine"]
    if "class" in preset:
        scene.uav_geometry_props.manual_override = preset["class"]
    return f"Applied {preset_id.replace('_', ' ').title()} using supported MeshForge controls."


def build_stage_plan(pipeline_props):
    optional_flags = {
        "REPAIR": ("allow_repair", "Repair permission is off."),
        "QEM": ("use_qem", "QEM simplification is off."),
        "RETOPOLOGY": ("use_retopology", "Adaptive retopology is off."),
        "SEAMS": ("use_seams", "Adaptive seam generation is off."),
        "UNWRAP": ("use_unwrap", "UV unwrapping is off."),
        "PACK": ("use_packing", "UV packing is off."),
        "BAKE": ("use_bake", "Texture baking is off."),
        "MATERIALS": ("use_bake", "Texture baking is off."),
        "LODS": ("use_lods", "LOD generation is off."),
        "EXPORT": ("use_export", "Engine export is off."),
    }
    plan = []
    for stage_id, name, input_contract, output_contract in STAGE_DEFINITIONS:
        flag = optional_flags.get(stage_id)
        enabled = True if flag is None else bool(getattr(pipeline_props, flag[0]))
        reason = "" if enabled else flag[1]
        plan.append({
            "id": stage_id,
            "name": name,
            "enabled": enabled,
            "skip_reason": reason,
            "input_contract": input_contract,
            "output_contract": output_contract,
        })
    return plan


def _rna_input_snapshot(group):
    """Serialize stable input properties while excluding runtime result fields."""
    result = {}
    for property_def in group.bl_rna.properties:
        identifier = property_def.identifier
        if identifier == "rna_type" or identifier.startswith(("last_", "preview_")):
            continue
        try:
            value = getattr(group, identifier)
            if property_def.type == "POINTER":
                value = f"{value.bl_rna.identifier}:{value.name}" if value is not None else ""
            elif int(getattr(property_def, "array_length", 0)) > 0:
                value = tuple(float(item) for item in value)
            elif property_def.type in {"BOOLEAN", "INT", "FLOAT", "ENUM", "STRING"}:
                value = value
            else:
                continue
            result[identifier] = value
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
            continue
    return result


def configuration_signature(context):
    """Hash stage toggles and controls that affect a saved checkpoint."""
    scene = context.scene
    pipeline = scene.uav_pipeline_props
    addon_preferences = None
    try:
        addon = context.preferences.addons.get(__package__.split(".", 1)[0])
        addon_preferences = getattr(addon, "preferences", None)
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass
    settings = {
        "preset": pipeline.preset,
        "flags": {
            name: bool(getattr(pipeline, name))
            for name in (
                "allow_repair", "use_qem", "use_retopology", "use_seams",
                "use_unwrap", "use_packing", "use_bake", "use_lods", "use_export",
            )
        },
        "repair": {name: repr(getattr(scene.uav_props, name)) for name in (
            "pre_repair_mode", "pre_delete_loose_geometry", "pre_recalculate_normals",
            "pre_remove_small_components", "pre_min_component_faces", "pre_fill_small_holes",
            "pre_fill_hole_max_edges", "pre_repair_dissolve_zero_length", "pre_repair_remove_duplicate_faces",
        )},
        "qem": {name: repr(getattr(scene.uav_props, name)) for name in (
            "qem_engine", "qem_target_mode", "qem_target_ratio", "qem_target_vertex_count",
            "qem_target_triangle_count", "qem_target_density", "qem_density_unit", "qem_collection_suffix",
            "qem_merge_distance",
            "qem_post_merge_distance", "qem_degenerate_threshold", "qem_sliver_filter",
            "qem_preserve_seams", "qem_boundary_action", "qem_valence_aware", "qem_midpoint_fallback",
        )},
        "remesh": {name: repr(getattr(scene.uav_props, name)) for name in (
            "remesh_method", "target_quad_count", "quadriflow_target_mode",
            "quadriflow_target_ratio", "quadriflow_density_unit", "quadriflow_target_density",
            "feature_angle",
        )},
        "quadwild": _rna_input_snapshot(scene.uav_quadwild_props),
        "autoremesher": _rna_input_snapshot(scene.uav_autoremesher_props),
        "autoremesher_executable_override": getattr(addon_preferences, "executable_path", ""),
        "retopo": {name: repr(getattr(scene.uav_retopo_props, name)) for name in (
            "engine", "budget_mode", "target_quads", "target_tolerance_percent", "max_attempts", "time_budget_seconds",
        )},
        "seams": {name: repr(getattr(scene.uav_props, name)) for name in (
            "adaptive_seam_preset", "adaptive_feature_angle", "adaptive_curvature_sensitivity",
            "adaptive_concavity_sensitivity", "adaptive_narrowness_sensitivity", "adaptive_island_count_preference",
            "adaptive_minimum_island_area", "adaptive_seam_length_weight", "adaptive_feature_preservation_weight",
        )},
        "unwrap": {name: repr(getattr(scene.uav_std_uv_props, name)) for name in (
            "unwrap_method", "smart_uv_angle_limit", "smart_uv_island_margin", "unwrap_fill_holes",
            "unwrap_correct_aspect", "unwrap_use_subsurf", "unwrap_margin", "min_stretch_iterations",
        )},
        "packing": {name: repr(getattr(scene.uav_uvpack_props, name)) for name in (
            "pack_engine", "quality_preset", "packing_backend", "native_shape_method", "margin",
            "rotation_enable", "rotation_step", "scale_mode", "texture_size", "search_time",
        )},
        "bake": {name: repr(getattr(scene.uav_bake_props, name)) for name in (
            "bake_type", "pbr_use_albedo", "pbr_use_ao", "pbr_use_normal", "pbr_use_roughness",
            "pbr_use_metallic", "pbr_use_emission", "texture_size", "output_dir", "samples", "margin",
            "cage_extrusion", "max_ray_distance", "normal_space",
        )},
        "lod": {name: repr(getattr(scene.uav_lod_props, name)) for name in (
            "lod_ratio", "lod_min_polycount", "lod_max_levels",
        )},
        "export": {name: repr(getattr(scene.uav_export_props, name)) for name in (
            "export_format", "target_engine", "output_dir", "asset_name", "global_scale", "include_textures",
            "texture_profile", "texture_subdir", "embed_textures", "triangulate", "export_tangents",
        )},
        "geometry": {"manual_override": scene.uav_geometry_props.manual_override},
        "quality": {
            "sample_limit": scene.uav_quality_props.sample_limit,
            "uv_texel_resolution": scene.uav_quality_props.uv_texel_resolution,
            "score_profile": scene.uav_quality_props.score_profile,
            "reference_object": scene.uav_quality_props.reference_object.name if scene.uav_quality_props.reference_object else "",
        },
    }
    encoded = json.dumps(settings, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _store_quality_report(context, job, report):
    props = context.scene.uav_quality_props
    props.last_report_json = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    props.last_summary = mesh_quality.format_quality_summary(report)
    props.last_mesh_signature = report["mesh_signature"]
    props.last_report_ok = True
    job["last_quality_report"] = report


def _analyze_quality(context, job):
    quality = context.scene.uav_quality_props
    reference = job["source_obj"] if job["source_obj"] != job["work_obj"] else None
    report = mesh_quality.analyze_mesh_quality(
        context,
        job["work_obj"],
        reference_obj=reference,
        sample_limit=quality.sample_limit,
        texel_resolution=quality.uv_texel_resolution,
        profile=quality.score_profile,
    )
    _store_quality_report(context, job, report)
    uv = report.get("uv", {})
    uv_status = uv.get("status", "unavailable")
    return {
        "state": "SUCCEEDED",
        "message": f"{mesh_quality.format_quality_summary(report)} UV status: {uv_status}.",
    }


def _operator_result(result, stage_id):
    flags = set(result or ())
    if "RUNNING_MODAL" in flags:
        return {"state": "ASYNC", "stage_id": stage_id, "message": "Waiting for the Blender operator."}
    if "FINISHED" in flags:
        return {"state": "SUCCEEDED", "message": f"{stage_id.replace('_', ' ').title()} completed."}
    if "CANCELLED" in flags:
        return {"state": "FAILED", "message": f"{stage_id.replace('_', ' ').title()} returned CANCELLED."}
    return {"state": "FAILED", "message": f"{stage_id.replace('_', ' ').title()} returned {sorted(flags)}."}


def run_stage(context, job, stage):
    """Run one service or existing operator on the isolated work object."""
    stage_id = stage["id"]
    scene = context.scene
    work = job["work_obj"]

    if stage_id == "VALIDATE":
        if work is None or work.type != "MESH" or work.data is None:
            return {"state": "FAILED", "message": "The work object is not a valid mesh."}
        if not len(work.data.polygons):
            return {"state": "FAILED", "message": "The work mesh has no polygons."}
        health = mesh_health.analyze_mesh_health(work, detailed=False, check_intersections=False)
        if health.status == mesh_health.STATUS_FAILED:
            return {"state": "FAILED", "message": "Mesh health returned FAILED for the work mesh."}
        return {"state": "SUCCEEDED", "message": f"Validated {len(work.data.vertices):,} vertices, {len(work.data.edges):,} edges, and {len(work.data.polygons):,} faces. Topology: {health.status}."}

    if stage_id == "CLASSIFY":
        geometry_props = scene.uav_geometry_props
        report = geometry_classification.classify_geometry(
            context,
            work,
            manual_override=geometry_props.manual_override,
        )
        geometry_props.last_report_json = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        geometry_props.last_mesh_signature = report["mesh_signature"]
        geometry_props.last_object = work
        geometry_props.last_manual_override = geometry_props.manual_override
        geometry_props.last_summary = f"{report['primary_label']} — {report['classification_kind']}"
        geometry_props.last_report_ok = True
        geometry_props.presets_applied = False
        labels = ", ".join(item["label"] for item in report["heuristic_labels"][:3]) or "Unknown"
        return {"state": "SUCCEEDED", "message": f"{labels}. {report['formula_version']}."}

    if stage_id == "DIAGNOSE":
        health = mesh_health.analyze_mesh_health(work, detailed=True, check_intersections=False)
        message = (
            f"{health.status}: boundary {health.boundary_edges}, non-manifold {health.non_manifold_edges}, "
            f"degenerate {health.degenerate_faces}, loose edges {health.loose_edges}, "
            f"components {health.component_count}. Self-intersections were not checked."
        )
        return {"state": "SUCCEEDED", "message": message}

    if stage_id == "REPAIR":
        settings = scene.uav_props
        if settings.pre_repair_mode == "DIAGNOSE":
            return {"state": "SKIPPED", "message": "Repair permission is on, but the selected repair mode is Diagnose Only."}
        before = mesh_health.analyze_mesh_health(work, detailed=False, check_intersections=False)
        repair = mesh_health.repair_mesh_safely(work, settings, before)
        work.data.update()
        after = mesh_health.analyze_mesh_health(work, detailed=False, check_intersections=False)
        counts = {
            key: int(value)
            for key, value in vars(repair).items()
            if isinstance(value, (int, float)) and value
        }
        return {
            "state": "SUCCEEDED",
            "message": f"Repair ran on the job copy. Changes: {counts or 'none'}. Topology: {before.status} -> {after.status}.",
        }

    if stage_id == "QEM":
        return _operator_result(bpy.ops.uav.qem_simplify('INVOKE_DEFAULT'), stage_id)

    if stage_id == "RETOPOLOGY":
        return _operator_result(bpy.ops.uav.adaptive_retopology('INVOKE_DEFAULT'), stage_id)

    if stage_id in {"QUALITY", "UV_QUALITY", "FINAL_QUALITY"}:
        if stage_id == "UV_QUALITY" and work.data.uv_layers.active is None:
            return {"state": "SKIPPED", "message": "The work mesh has no active UV map."}
        return _analyze_quality(context, job)

    if stage_id == "SEAMS":
        return _operator_result(bpy.ops.uav.generate_adaptive_seams(), stage_id)

    if stage_id == "UNWRAP":
        return _operator_result(bpy.ops.uav.uv_unwrap(), stage_id)

    if stage_id == "PACK":
        if work.data.uv_layers.active is None:
            return {"state": "SKIPPED", "message": "No active UV map is available to pack."}
        return _operator_result(bpy.ops.uav.uv_pack(), stage_id)

    if stage_id == "BAKE":
        scene.uav_bake_props.last_bake_ok = False
        if job["source_obj"] == work:
            return {"state": "FAILED", "message": "The high-poly source and work mesh must be separate objects."}
        if work.data.uv_layers.active is None:
            return {"state": "SKIPPED", "message": "The work mesh has no active UV map."}
        if not scene.uav_bake_props.output_dir.strip() and not bpy.data.filepath:
            return {"state": "SKIPPED", "message": "Choose a bake output folder or save the Blender project before baking."}
        job["source_obj"].hide_set(False)
        scene.uav_bake_props.highpoly_object = job["source_obj"]
        return _operator_result(bpy.ops.uav.detail_baking('INVOKE_DEFAULT'), stage_id)

    if stage_id == "MATERIALS":
        if not scene.uav_bake_props.last_bake_ok:
            return {"state": "SKIPPED", "message": "No successful bake result is available for material review."}
        image_nodes = 0
        for slot in work.material_slots:
            material = slot.material
            if material and material.use_nodes and material.node_tree:
                image_nodes += sum(1 for node in material.node_tree.nodes if node.type == "TEX_IMAGE" and node.image)
        return {"state": "SUCCEEDED", "message": f"Found {image_nodes} image texture node(s) on the work-mesh materials."}

    if stage_id == "LODS":
        if work.data.uv_layers.active is None:
            return {"state": "SKIPPED", "message": "The work mesh has no active UV map for LOD output."}
        work.data.calc_loop_triangles()
        triangle_count = len(work.data.loop_triangles)
        lod_props = scene.uav_lod_props
        if triangle_count <= lod_props.lod_min_polycount:
            return {"state": "SKIPPED", "message": f"The mesh has {triangle_count:,} triangles, already at or below the LOD target."}
        lod_props.lod_collection_name = f"{job['source_obj'].name}_Pipeline_{job['id'][:8]}_LOD"
        return _operator_result(bpy.ops.uav.generate_lods('INVOKE_DEFAULT'), stage_id)

    if stage_id == "EXPORT":
        export_props = scene.uav_export_props
        if not export_props.output_dir.strip():
            return {"state": "SKIPPED", "message": "Choose an output folder in Engine Export before enabling pipeline export."}
        previous = (export_props.scope, export_props.collection_name, export_props.collection_ref)
        try:
            if job.get("lod_collection") is not None:
                export_props.scope = "LOD_COLLECTION"
                export_props.collection_ref = job["lod_collection"]
                export_props.collection_name = job["lod_collection"].name
            else:
                export_props.scope = "ACTIVE"
                export_props.collection_ref = None
            return _operator_result(bpy.ops.uav.export_engine_asset(), stage_id)
        finally:
            export_props.scope, export_props.collection_name, export_props.collection_ref = previous

    return {"state": "FAILED", "message": f"No adapter exists for stage {stage_id}."}
