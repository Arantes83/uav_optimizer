import json

import bpy
from bpy.types import Panel
from . import addon_images
from . import autoremesher_runtime
from . import export_core
from . import uvpm_addon


def _pack_best_occ_key(obj):
    if obj is None or obj.type != 'MESH' or obj.data.uv_layers.active is None:
        return None
    return f"_uav_best_uv_occupancy::{obj.data.uv_layers.active.name}"


def _get_pack_best_occupancy(obj):
    key = _pack_best_occ_key(obj)
    if not key:
        return 0.0
    try:
        return max(0.0, min(1.0, float(obj.get(key, 0.0))))
    except (TypeError, ValueError):
        return 0.0


def _enabled_pbr_maps(bake):
    enabled = []
    for map_id, attr in (
        ("ALBEDO", "pbr_use_albedo"),
        ("AO", "pbr_use_ao"),
        ("NORMAL", "pbr_use_normal"),
        ("ROUGHNESS", "pbr_use_roughness"),
        ("METALLIC", "pbr_use_metallic"),
        ("EMISSION", "pbr_use_emission"),
    ):
        if getattr(bake, attr, False):
            enabled.append(map_id)
    return enabled


def _preprocess_report_icon(status):
    return {
        "READY": 'CHECKMARK',
        "WARNING": 'ERROR',
        "RISKY": 'ERROR',
        "FAILED": 'CANCEL',
        "UNKNOWN": 'INFO',
    }.get(status, 'INFO')


class UAV_PT_main_panel(Panel):
    bl_label       = "MeshForge UAV"
    bl_idname      = "UAV_PT_main_panel"
    bl_space_type  = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category    = 'MeshForge UAV'

    def _draw_foldout_header(self, layout, props, attr, label, icon='NONE'):
        row = layout.row(align=True)
        is_open = getattr(props, attr)
        tri_icon = 'DISCLOSURE_TRI_DOWN' if is_open else 'DISCLOSURE_TRI_RIGHT'
        row.prop(props, attr, text=label, icon=tri_icon, emboss=False)
        if icon != 'NONE':
            row.label(text="", icon=icon)
        return is_open

    def draw(self, context):
        layout = self.layout
        scene  = context.scene
        props  = getattr(scene, "uav_props", None)
        qw     = getattr(scene, "uav_quadwild_props", None)
        autoremesher = getattr(scene, "uav_autoremesher_props", None)
        uvp    = getattr(scene, "uav_uvpack_props", None)
        bake   = getattr(scene, "uav_bake_props", None)
        lod    = getattr(scene, "uav_lod_props", None)
        export = getattr(scene, "uav_export_props", None)
        quality = getattr(scene, "uav_quality_props", None)
        adaptive_retopo = getattr(scene, "uav_retopo_props", None)
        geometry = getattr(scene, "uav_geometry_props", None)
        pipeline = getattr(scene, "uav_pipeline_props", None)
        std_uv = getattr(scene, "uav_std_uv_props", None)

        missing = [
            name for name, value in (
                ("uav_props", props),
                ("uav_quadwild_props", qw),
                ("uav_autoremesher_props", autoremesher),
                ("uav_uvpack_props", uvp),
                ("uav_bake_props", bake),
                ("uav_lod_props", lod),
                ("uav_export_props", export),
                ("uav_quality_props", quality),
                ("uav_retopo_props", adaptive_retopo),
                ("uav_geometry_props", geometry),
                ("uav_pipeline_props", pipeline),
                ("uav_std_uv_props", std_uv),
            )
            if value is None
        ]
        if missing:
            box = layout.box()
            box.label(text="Addon registration incomplete.", icon='ERROR')
            box.label(text="Disable and re-enable the addon.")
            box.label(text="Missing: " + ", ".join(missing))
            return

        banner_icon = addon_images.get_banner_icon_id()
        if banner_icon:
            banner = layout.box()
            row = banner.row()
            row.scale_y = 2.0
            row.template_icon(icon_value=banner_icon, scale=3.0)
        else:
            banner = layout.box()
            banner.label(text="MeshForge UAV", icon='INFO')

        pipeline_box = layout.box()
        pipeline_box.label(text="One-Click Asset Pipeline", icon='PLAY')
        pipeline_box.prop(pipeline, "preset", text="Workflow")
        pipeline_box.operator(
            "uav.apply_pipeline_preset",
            text="Apply Preset",
            icon='CHECKMARK',
        )
        pipeline_box.label(text="Presets map to existing controls. Review stage switches before starting.", icon='INFO')

        switches = pipeline_box.column(align=True)
        row = switches.row(align=True)
        row.prop(pipeline, "allow_repair")
        row.prop(pipeline, "use_qem")
        row = switches.row(align=True)
        row.prop(pipeline, "use_retopology")
        row.prop(pipeline, "use_seams")
        row = switches.row(align=True)
        row.prop(pipeline, "use_unwrap")
        row.prop(pipeline, "use_packing")
        row = switches.row(align=True)
        row.prop(pipeline, "use_bake")
        row.prop(pipeline, "use_lods")
        row.prop(pipeline, "use_export")

        if pipeline.allow_repair:
            pipeline_box.prop(props, "pre_repair_mode", text="Repair Policy")
        if pipeline.use_retopology:
            retopo_box = pipeline_box.box()
            retopo_box.label(text="Retopology Settings")
            retopo_box.prop(adaptive_retopo, "engine")
            retopo_box.prop(adaptive_retopo, "budget_mode")
            row = retopo_box.row(align=True)
            row.prop(adaptive_retopo, "target_quads")
            row.prop(adaptive_retopo, "max_attempts")
        if pipeline.use_bake:
            pipeline_box.prop(bake, "output_dir", text="Bake Output")
        if pipeline.use_export:
            pipeline_box.prop(export, "output_dir", text="Export Output")

        row = pipeline_box.row(align=True)
        row.operator("uav.pipeline_start", text="Start", icon='PLAY')
        row.operator("uav.pipeline_resume", text="Resume / Retry", icon='FILE_REFRESH')
        row.operator("uav.pipeline_cancel", text="Cancel", icon='CANCEL')
        if pipeline.resume_available and pipeline.state != 'RUNNING':
            pipeline_box.operator("uav.pipeline_discard_checkpoint", icon='TRASH', text="Discard Checkpoint")
        pipeline_box.prop(pipeline, "progress", text="Progress", slider=True)
        state_icon = {
            'IDLE': 'RADIOBUT_OFF',
            'RUNNING': 'TIME',
            'SUCCEEDED': 'CHECKMARK',
            'PARTIAL': 'ERROR',
            'FAILED': 'CANCEL',
            'CANCELLED': 'CANCEL',
        }.get(pipeline.state, 'INFO')
        pipeline_box.label(text=f"{pipeline.state.title()}: {pipeline.current_stage_name or pipeline.last_summary}", icon=state_icon)
        if pipeline.state == 'RUNNING':
            pipeline_box.label(text="Cancel takes effect between stages or at an operator's safe stop point.", icon='INFO')
        if pipeline.last_summary and pipeline.state != 'IDLE':
            pipeline_box.label(text=pipeline.last_summary)
        try:
            pipeline_records = json.loads(pipeline.stage_log_json or "[]")
            for record in pipeline_records[-5:]:
                status = record.get("status", "UNKNOWN")
                record_icon = 'CHECKMARK' if status == 'SUCCEEDED' else 'ERROR' if status in {'FAILED', 'PARTIAL'} else 'INFO'
                message = str(record.get("message", ""))
                if len(message) > 96:
                    message = message[:93] + "..."
                pipeline_box.label(text=f"{record.get('name', record.get('id', 'Stage'))}: {status} — {message}", icon=record_icon)
        except (TypeError, ValueError):
            pipeline_box.label(text="The saved stage log could not be read.", icon='ERROR')

        # -- 1. Pre-Processing ----------------------------------------
        box = layout.box()
        if self._draw_foldout_header(box, props, "ui_show_preprocess", "1. Mesh Pre-Processing", icon='MOD_SMOOTH'):
            col = box.column(align=True)
            col.prop(props, "pre_merge_distance",        text="Merge Distance")
            col.prop(props, "pre_degenerate_threshold",  text="Degenerate Threshold")
            box.separator(factor=0.4)
            row = box.row(align=True)
            row.prop(props, "pre_smooth_iterations", text="Smooth Iters")
            row.prop(props, "pre_smooth_factor",     text="Factor")
            box.separator(factor=0.4)
            col = box.column(align=True)
            col.prop(props, "pre_despike_threshold", text="Despike Limit")
            row = col.row(align=True)
            row.prop(props, "pre_despike_passes", text="Passes")
            row.prop(props, "pre_despike_lerp",   text="Strength")
            box.separator(factor=0.4)
            topo = box.box()
            topo.label(text="Topology Safety", icon='MESH_DATA')
            topo_col = topo.column(align=True)
            topo_col.use_property_split    = True
            topo_col.use_property_decorate = False
            topo_col.prop(props, "pre_topology_enable", text="Topology Check")
            if props.pre_topology_enable:
                topo_col.prop(props, "pre_repair_mode", text="Repair Mode")
                topo_col.prop(props, "pre_delete_loose_geometry", text="Delete Loose Geometry")
                topo_col.prop(props, "pre_repair_dissolve_zero_length", text="Dissolve Zero-Length Edges")
                topo_col.prop(props, "pre_repair_remove_duplicate_faces", text="Remove Duplicate Faces")
                topo_col.prop(props, "pre_recalculate_normals", text="Recalculate Normals")
                topo_col.prop(props, "pre_remove_small_components", text="Remove Small Components")
                if props.pre_remove_small_components:
                    topo_col.prop(props, "pre_min_component_faces", text="Min Component Faces")
                topo_col.prop(props, "pre_fill_small_holes", text="Fill Small Holes")
                if props.pre_fill_small_holes:
                    topo_col.prop(props, "pre_fill_hole_max_edges", text="Max Hole Edges")
                topo_col.prop(props, "pre_warn_if_not_watertight", text="Warn If Not Watertight")
                topo_col.prop(props, "pre_store_health_report", text="Store Health Report")

            diagnosis = box.box()
            diagnosis.label(text="Visual Diagnosis and Safe Repair", icon='OVERLAY')
            row = diagnosis.row(align=True)
            row.operator("uav.mesh_diagnose", icon='VIEWZOOM', text="Diagnose and Show")
            row.operator("uav.mesh_diagnostics_clear", icon='X', text="Clear Markers")
            diagnosis.prop(props, "pre_diagnostic_category", text="Viewport Category")
            row = diagnosis.row(align=True)
            row.operator("uav.select_diagnostic_category", icon='RESTRICT_SELECT_OFF', text="Select")
            row.operator("uav.focus_diagnostic_selection", icon='ZOOM_SELECTED', text="Focus")
            diagnosis.operator("uav.repair_diagnostics_on_copy", icon='MODIFIER', text="Repair on Copy")
            diagnosis.prop(props, "pre_diagnostic_duplicate_distance", text="Duplicate Distance")
            diagnosis.prop(props, "pre_diagnostic_check_intersections", text="Check Self-Intersections")
            if props.pre_diagnostic_check_intersections:
                diagnosis.prop(props, "pre_diagnostic_intersection_face_limit", text="Face Limit")
            if props.pre_diagnostic_stale:
                diagnosis.label(text="Mesh changed. Run diagnosis again.", icon='ERROR')

            geometry_box = box.box()
            geometry_box.label(text="Geometry Classification", icon='OUTLINER_OB_MESH')
            geometry_box.prop(geometry, "manual_override", text="Class Override")
            row = geometry_box.row(align=True)
            row.operator("uav.classify_geometry", icon='VIEWZOOM', text="Analyze Shape")
            apply_row = row.row(align=True)
            classification_current = (
                geometry.last_object == context.active_object
                and geometry.manual_override == geometry.last_manual_override
            )
            apply_row.enabled = geometry.last_report_ok and classification_current
            apply_row.operator("uav.apply_geometry_presets", icon='PREFERENCES', text="Apply Suggestions")
            geometry_box.label(text="Labels are heuristic evidence, not probabilities or certain identities.", icon='INFO')
            if geometry.last_report_ok and not classification_current:
                geometry_box.label(text="The mesh or manual override changed. Analyze again.", icon='ERROR')
            if geometry.last_report_ok and classification_current and geometry.last_summary:
                geometry_result = geometry_box.box()
                geometry_result.label(text=geometry.last_summary, icon='CHECKMARK')
                try:
                    classification = json.loads(geometry.last_report_json)
                    geometry_result.label(
                        text=f"Method: {classification.get('classification_kind', 'unknown')} | {classification.get('formula_version', 'unknown')}"
                    )
                    for item in classification.get("heuristic_labels", [])[:3]:
                        strength = item.get("heuristic_strength")
                        suffix = "manual" if strength is None else f"heuristic {strength:.0f}/100"
                        geometry_result.label(text=f"{item.get('label', 'Unknown')}: {suffix}")
                        for evidence in item.get("evidence", [])[:2]:
                            value = evidence.get("value")
                            formatted = f"{value:.3f}" if isinstance(value, (int, float)) else str(value)
                            geometry_result.label(
                                text=f"  {evidence.get('descriptor', 'evidence')}: {formatted}"
                            )
                    suggestions = classification.get("recommendations", {})
                    geometry_result.label(
                        text=(
                            f"Suggested: seams {suggestions.get('adaptive_seam_preset', 'BALANCED')} | "
                            f"packing {suggestions.get('uv_pack_quality_preset', 'BALANCED')} | "
                            f"quality {suggestions.get('mesh_quality_profile', 'CLOSED_ASSET')}"
                        ),
                        icon='PREFERENCES',
                    )
                    if geometry.presets_applied:
                        geometry_result.label(text="Suggested starting presets applied.", icon='CHECKMARK')
                    for warning in classification.get("sampling", {}).get("warnings", [])[:2]:
                        geometry_result.label(text=warning, icon='INFO')
                except (TypeError, ValueError, AttributeError):
                    geometry_result.label(text="The saved classification report could not be read.", icon='ERROR')

            quality_box = box.box()
            quality_box.label(text="Mesh Quality Analysis", icon='INFO')
            quality_box.prop(quality, "reference_object", text="Compare To")
            quality_box.prop(quality, "sample_limit", text="Sample Limit")
            quality_box.prop(quality, "uv_texel_resolution", text="UV Texel Resolution")
            quality_box.prop(quality, "score_profile", text="Score Profile")
            row = quality_box.row(align=True)
            row.operator("uav.analyze_mesh_quality", icon='VIEWZOOM', text="Analyze Quality")
            export_row = row.row(align=True)
            export_row.enabled = quality.last_report_ok
            export_row.operator("uav.export_mesh_quality", icon='EXPORT', text="Export Report")
            if quality.last_report_ok and quality.last_summary:
                quality_result = quality_box.box()
                quality_result.label(text=quality.last_summary, icon='CHECKMARK')
                try:
                    quality_report = json.loads(quality.last_report_json)
                    topology_metrics = quality_report.get("topology", {})
                    quality_result.label(
                        text=(
                            f"Boundary {topology_metrics.get('boundary_edges', 0)} | "
                            f"Non-manifold {topology_metrics.get('non_manifold_edges', 0)} | "
                            f"Degenerate {topology_metrics.get('degenerate_faces', 0)} | "
                            f"Components {topology_metrics.get('components', 0)}"
                        ),
                        icon='MESH_DATA',
                    )
                    quality_score = quality_report.get("score", {})
                    if quality_score.get("overall") is not None:
                        quality_result.label(
                            text=(
                                f"{quality_score.get('profile_label', quality_score.get('profile'))}: "
                                f"{quality_score['overall']:.1f}/100"
                            ),
                            icon='SOLO_ON',
                        )
                    uv_metrics = quality_report.get("uv", {})
                    if uv_metrics.get("status") == "available":
                        quality_result.label(
                            text=(
                                f"UV: {uv_metrics.get('island_count', 0)} islands | "
                                f"Stretch {uv_metrics.get('average_stretch', {}).get('mean') or 0.0:.3f} | "
                                f"Density {uv_metrics.get('density', {}).get('mean') or 0.0:.4f}"
                            ),
                            icon='GROUP_UVS',
                        )
                        uv_overlap = uv_metrics.get("overlap_sampling", {})
                        if uv_overlap.get("status") == "sampled":
                            sampling_label = (
                                "UV sample" if uv_overlap.get("complete_triangle_set", False)
                                else "UV triangle subset"
                            )
                            quality_result.label(
                                text=(
                                    f"{sampling_label}: coverage {uv_overlap.get('coverage_percent', 0.0):.1f}% | "
                                    f"Overlap {uv_overlap.get('overlap_percent_of_covered_cells', 0.0):.3f}%"
                                ),
                                icon='UV',
                            )
                    comparison = quality_report.get("comparison", {})
                    if comparison.get("status") == "sampled":
                        distance = comparison.get("bidirectional", {})
                        quality_result.label(
                            text=(
                                f"Surface distance: mean {distance.get('mean', 0.0):.6g} | "
                                f"RMSE {distance.get('rmse', 0.0):.6g} | "
                                f"max sampled {distance.get('maximum_sampled', 0.0):.6g}"
                            ),
                            icon='MOD_SHRINKWRAP',
                        )
                    omitted = quality_report.get("sampling", {}).get("omitted_metrics", [])
                    for item in omitted[:3]:
                        quality_result.label(
                            text=f"Not measured: {item.get('metric', 'metric')} — {item.get('reason', '')}",
                            icon='ERROR',
                        )
                except (TypeError, ValueError, AttributeError):
                    quality_result.label(text="The saved quality report could not be read.", icon='ERROR')

            box.operator("uav.preprocess", icon='PLAY', text="Run Pre-Processing")
            if props.pre_last_report_body.strip():
                report_box = box.box()
                report_box.label(
                    text=props.pre_last_report_title or "Last Pre-Processing Report",
                    icon=_preprocess_report_icon(props.pre_last_report_status),
                )
                report_col = report_box.column(align=True)
                for line in props.pre_last_report_body.splitlines():
                    report_col.label(text=line or " ")

        # -- 2. QEM --------------------------------------------------
        box = layout.box()
        if self._draw_foldout_header(box, props, "ui_show_qem", "2. QEM Simplification", icon='MOD_DECIM'):
            box.prop(props, "qem_engine", text="Engine")
            box.prop(props, "qem_target_mode", text="Target")

            if props.qem_target_mode == 'DENSITY':
                row = box.row(align=True)
                row.prop(props, "qem_target_density")
                row.prop(props, "qem_density_unit", text="")
            elif props.qem_target_mode == 'RATIO':
                box.prop(props, "qem_target_ratio", text="Keep Ratio")
            elif props.qem_target_mode == 'TRIANGLE_COUNT':
                box.prop(props, "qem_target_triangle_count", text="Target Triangles")
            else:
                box.prop(props, "qem_target_vertex_count", text="Target Vertices")

            if props.qem_engine != 'FAST_DECIMATE':
                adv = box.box()
                adv.label(text="Imported mesh_simplification Options", icon='PREFERENCES')
                adv.prop(props, "qem_valence_aware", text="Valence Aware")
                if props.qem_engine == 'TRUE_QEM':
                    adv.prop(props, "qem_midpoint_fallback", text="Midpoint Fallback")
                adv.prop(props, "qem_preserve_seams", text="Preserve Seams")
                adv.prop(props, "qem_boundary_action", text="Boundary Handling")
            else:
                box.prop(props, "qem_preserve_seams", text="Preserve Seams")

            col = box.column(align=True)
            col.prop(props, "qem_merge_distance",       text="Pre-Merge Distance")
            col.prop(props, "qem_post_merge_distance",  text="Post-Merge Distance")
            col.prop(props, "qem_degenerate_threshold", text="Degenerate Threshold")
            col.prop(props, "qem_sliver_filter",        text="Sliver Filter")
            box.prop(props, "qem_collection_suffix", text="Collection Suffix")
            box.operator("uav.qem_simplify", icon='PLAY', text="Run QEM")

        # -- 3. Quad Retopology ---------------------------------------
        box = layout.box()
        if self._draw_foldout_header(box, props, "ui_show_retopo", "3. Quad Retopology", icon='MOD_REMESH'):
            box.prop(props, "remesh_method", text="Algorithm")

            if props.remesh_method == 'QUADRIFLOW':
                box.prop(props, "quadriflow_target_mode", text="Target")
                if props.quadriflow_target_mode == 'DENSITY':
                    row = box.row(align=True)
                    row.prop(props, "quadriflow_target_density")
                    row.prop(props, "quadriflow_density_unit", text="")
                elif props.quadriflow_target_mode == 'RATIO':
                    box.prop(props, "quadriflow_target_ratio", text="Keep Ratio")
                else:
                    box.prop(props, "target_quad_count", text="Target Quads")
                box.operator("uav.quadriflow_retopo", icon='PLAY', text="Run QuadriFlow")

            elif props.remesh_method == 'QUADWILD':
                self._draw_quadwild(box, qw)

            elif props.remesh_method == 'AUTOREMESHER':
                self._draw_autoremesher(box, autoremesher, context)

            elif props.remesh_method == 'VOXEL':
                col = box.column(align=True)
                col.prop(props, "voxel_size")
                col.prop(props, "voxel_solidify_thickness", text="Solidify Thickness")
                box.operator("uav.voxel_retopo", icon='PLAY', text="Run Voxel Remesh")

            elif props.remesh_method == 'SHRINKWRAP':
                col = box.column(align=True)
                col.prop(props, "grid_resolution")
                col.prop(props, "grid_spawn_offset",   text="Spawn Offset")
                col.prop(props, "grid_miss_tolerance", text="Miss Tolerance")
                col.prop(props, "grid_safety_margin",  text="Safety Margin")
                box.operator("uav.shrinkwrap_retopo", icon='PLAY', text="Run Grid Projection")

            adaptive_box = box.box()
            adaptive_box.label(text="Adaptive Retopology Controller", icon='PREFERENCES')
            adaptive_box.prop(adaptive_retopo, "engine", text="Engine")
            adaptive_box.prop(adaptive_retopo, "budget_mode", text="Budget Mode")
            adaptive_box.prop(adaptive_retopo, "target_quads", text="Target Quads")
            if adaptive_retopo.budget_mode != 'STRICT_BUDGET':
                row = adaptive_box.row(align=True)
                row.prop(adaptive_retopo, "target_tolerance_percent")
                row.prop(adaptive_retopo, "max_attempts")
            adaptive_box.prop(adaptive_retopo, "time_budget_seconds")
            adaptive_box.operator("uav.adaptive_retopology", icon='PLAY', text="Run Adaptive Retopology")
            adaptive_box.label(text="Esc stops AutoRemesher. Native calls finish before cancellation.", icon='INFO')
            if adaptive_retopo.last_summary:
                result = adaptive_box.box()
                result.label(
                    text=adaptive_retopo.last_summary,
                    icon={
                        'SUCCEEDED': 'CHECKMARK',
                        'PARTIAL': 'ERROR',
                        'FAILED': 'CANCEL',
                        'CANCELLED': 'CANCEL',
                    }.get(adaptive_retopo.last_state, 'INFO'),
                )
                if adaptive_retopo.last_best_object:
                    result.label(text=f"Best candidate: {adaptive_retopo.last_best_object.name}", icon='MESH_DATA')
                if adaptive_retopo.last_candidate_collection:
                    result.label(text=f"Candidates: {adaptive_retopo.last_candidate_collection.name}", icon='OUTLINER_COLLECTION')

        # -- 4. UV Seams ----------------------------------------------
        box = layout.box()
        if self._draw_foldout_header(box, props, "ui_show_grid_seams", "4. Generate UV Seams", icon='MESH_GRID'):
            box.prop(props, "seam_method", text="Method")
            if props.seam_method == 'GRID':
                row = box.row(align=True)
                row.prop(props, "chunk_cols", text="Cols (X)")
                row.prop(props, "chunk_rows", text="Rows (Y)")
                row.prop(props, "chunk_levels", text="Levels (Z)")
                box.prop(props, "chunk_timer_interval", text="Timer Interval (s)")
                box.operator("uav.trace_grid_seams", icon='MOD_BOOLEAN', text="Trace Grid Seams")
            else:
                if props.seam_method == 'HYBRID':
                    box.label(text="Spatial grid regions", icon='MESH_GRID')
                    row = box.row(align=True)
                    row.prop(props, "hybrid_grid_cols", text="Cells (X)")
                    row.prop(props, "hybrid_grid_rows", text="Cells (Y)")
                    row.prop(props, "hybrid_grid_levels", text="Cells (Z)")
                    box.prop(props, "hybrid_boundary_shift")
                box.prop(props, "adaptive_seam_preset", text="Preset")
                column = box.column(align=True)
                column.use_property_split = True
                column.use_property_decorate = False
                column.prop(props, "adaptive_feature_angle")
                column.prop(props, "adaptive_curvature_sensitivity")
                column.prop(props, "adaptive_concavity_sensitivity")
                column.prop(props, "adaptive_narrowness_sensitivity")
                column.prop(props, "adaptive_island_count_preference")
                column.prop(props, "adaptive_minimum_island_area")
                column.prop(props, "adaptive_seam_length_weight")
                column.prop(props, "adaptive_feature_preservation_weight")
                column.prop(props, "adaptive_preserve_existing_seams")

                box.separator()
                box.label(text="Unwrap candidate search", icon='MODIFIER')
                column = box.column(align=True)
                column.use_property_split = True
                column.use_property_decorate = False
                column.prop(props, "adaptive_distortion_threshold")
                column.prop(props, "adaptive_max_iterations")
                column.prop(props, "adaptive_max_processing_time")

                row = box.row(align=True)
                row.operator("uav.preview_adaptive_seams", icon='HIDE_OFF', text="Preview")
                row.operator("uav.clear_adaptive_seam_preview", icon='X', text="Clear Preview")
                generate_label = "Generate Hybrid Seams" if props.seam_method == 'HYBRID' else "Generate Adaptive Seams"
                row.operator("uav.generate_adaptive_seams", icon='MOD_BOOLEAN', text=generate_label)
                row = box.row(align=True)
                row.operator("uav.restore_adaptive_seams", text="Restore Previous")
                row.operator("uav.remove_generated_adaptive_seams", text="Remove Generated")
                box.operator(
                    "uav.generate_adaptive_seams_and_unwrap",
                    icon='UV',
                    text=("Generate Hybrid Seams and Unwrap" if props.seam_method == 'HYBRID'
                          else "Generate Adaptive Seams and Unwrap"),
                )
                if props.adaptive_last_summary:
                    box.label(text=f"Last result: {props.adaptive_last_summary}", icon='INFO')
                    box.operator(
                        "uav.export_adaptive_seam_metrics",
                        icon='EXPORT',
                        text="Export Metrics (JSON / CSV)",
                    )

        # -- 5. UV Unwrapping -----------------------------------------
        box = layout.box()
        if self._draw_foldout_header(box, props, "ui_show_uv_unwrap", "5. UV Unwrapping", icon='UV'):
            self._draw_uv_unwrap(box, std_uv)

        # -- 6. UV Island Packing -------------------------------------
        box = layout.box()
        if self._draw_foldout_header(box, props, "ui_show_uv_pack", "6. Island Packing", icon='GROUP_UVS'):
            self._draw_uv_pack(box, uvp, context.active_object, context)

        # -- 7. Baking ------------------------------------------------
        box = layout.box()
        if self._draw_foldout_header(box, props, "ui_show_bake", "7. Texture Baking", icon='RENDER_STILL'):
            self._draw_bake(box, bake)

        # -- 8. LOD Generation ----------------------------------------
        box = layout.box()
        if self._draw_foldout_header(box, props, "ui_show_lod", "8. LOD Generation", icon='COMMUNITY'):
            self._draw_lod(box, lod)

        # -- 9. Engine Export -----------------------------------------
        box = layout.box()
        if self._draw_foldout_header(box, props, "ui_show_export", "9. Engine Export", icon='EXPORT'):
            self._draw_export(box, export)

    # -----------------------------------------------------------------
    # 7. Baking sub-panel
    # -----------------------------------------------------------------
    def _draw_bake(self, box, bake):
        col = box.column(align=True)
        col.use_property_split    = True
        col.use_property_decorate = False

        # -- Objects -----------------------------------------------
        col.prop(bake, "highpoly_object", text="High-Poly Source")
        col.separator(factor=0.3)

        # -- Bake type + size + name --------------------------------
        col.prop(bake, "bake_type",     text="Bake Type")
        col.prop(bake, "texture_size",  text="Texture Size")
        col.prop(bake, "texture_name",  text="Texture Name")
        col.separator(factor=0.3)

        if bake.bake_type == 'PBR':
            pbr_box = box.box()
            pbr_box.label(text="PBR Maps", icon='NODE_MATERIAL')
            row = pbr_box.row(align=True)
            row.prop(bake, "pbr_use_albedo", toggle=True)
            row.prop(bake, "pbr_use_ao", toggle=True)
            row.prop(bake, "pbr_use_normal", toggle=True)
            row = pbr_box.row(align=True)
            row.prop(bake, "pbr_use_roughness", toggle=True)
            row.prop(bake, "pbr_use_metallic", toggle=True)
            row.prop(bake, "pbr_use_emission", toggle=True)
            pbr_box.label(text="Creates separate images and links them to the low-poly materials.", icon='INFO')
            col.separator(factor=0.3)

        # -- Normal space (only when baking normals) ----------------
        if bake.bake_type in {'NORMAL', 'PBR'}:
            col.prop(bake, "normal_space", text="Normal Space")
            col.separator(factor=0.3)

        # -- Quality -----------------------------------------------
        q_box = box.box()
        q_box.label(text="Quality", icon='SETTINGS')
        q_col = q_box.column(align=True)
        q_col.use_property_split    = True
        q_col.use_property_decorate = False
        q_col.prop(bake, "samples",          text="Samples")
        q_col.prop(bake, "margin",           text="Margin (px)")
        q_col.prop(bake, "cage_extrusion",   text="Cage Extrusion")
        q_col.prop(bake, "max_ray_distance", text="Max Ray Distance")

        # -- Output ------------------------------------------------
        out_box = box.box()
        out_box.label(text="Output", icon='FILE_FOLDER')
        out_col = out_box.column(align=True)
        out_col.use_property_split    = True
        out_col.use_property_decorate = False
        out_col.prop(bake, "output_dir", text="Output Folder")

        # -- Suffix preview ----------------------------------------
        base   = bake.texture_name.strip() or "<object_name>"
        suffix_map = {
            'ALBEDO': '_albedo',
            'AO': '_ao',
            'NORMAL': '_normal',
            'ROUGHNESS': '_roughness',
            'METALLIC': '_metallic',
            'EMISSION': '_emission',
        }
        out_col.separator(factor=0.2)
        if bake.bake_type == 'PBR':
            enabled_maps = _enabled_pbr_maps(bake)
            if enabled_maps:
                for map_id in enabled_maps:
                    out_col.label(text=f"{base}{suffix_map[map_id]}.png", icon='FILE_IMAGE')
            else:
                out_col.label(text="Enable at least one PBR map.", icon='ERROR')
        else:
            suffix = suffix_map.get(bake.bake_type, '')
            out_col.label(text=f"File: {base}{suffix}.png", icon='FILE_IMAGE')

        box.separator(factor=0.5)

        # -- Action button -----------------------------------------
        op_row = box.row(align=True)
        op_row.scale_y = 1.4
        op_row.operator(
            "uav.detail_baking",
            icon='RENDER_STILL',
            text="Bake PBR Set" if bake.bake_type == 'PBR' else "Bake Texture",
        )

        # -- Last result -------------------------------------------
        if bake.last_bake_ok and bake.last_bake_path:
            res_box = box.box()
            res_col = res_box.column(align=True)
            row = res_col.row()
            row.label(text="Last baked:", icon='CHECKMARK')
            row.label(text=bake.last_bake_type)
            if bake.last_bake_count > 1:
                row = res_col.row()
                row.label(text="Maps:")
                row.label(text=str(bake.last_bake_count))
            row = res_col.row()
            row.label(text=f"Time: {bake.last_bake_time:.1f}s")
            res_col.separator(factor=0.2)
            res_col.label(
                text=bake.last_bake_path,
                icon='FILE_FOLDER' if bake.last_bake_count > 1 else 'FILE_TICK',
            )

    def _draw_uv_unwrap(self, box, std_uv):
        col = box.column(align=True)
        col.use_property_split    = True
        col.use_property_decorate = False

        col.prop(std_uv, "unwrap_method", text="Method")

        if std_uv.unwrap_method == 'SMART':
            col.prop(std_uv, "smart_uv_angle_limit", text="Angle Limit")
            col.prop(std_uv, "smart_uv_island_margin", text="Island Margin")
            col.prop(std_uv, "smart_uv_area_weight", text="Area Weight")
        else:
            col.prop(std_uv, "unwrap_fill_holes", text="Fill Holes")
            col.prop(std_uv, "unwrap_correct_aspect", text="Correct Aspect")
            col.prop(std_uv, "unwrap_use_subsurf", text="Use Subsurf Data")
            col.prop(std_uv, "unwrap_margin", text="Margin")

            if std_uv.unwrap_method == 'MINIMUM_STRETCH':
                col.prop(std_uv, "min_stretch_iterations", text="Iterations")
                col.prop(std_uv, "min_stretch_blend", text="Blend")
                box.label(text="Seeds Angle Based if no UVs exist", icon='INFO')

        box.separator(factor=0.5)

        run_row = box.row(align=True)
        run_row.scale_y = 1.3
        run_row.operator("uav.uv_unwrap", icon='PLAY', text="Run Native Unwrap")

        td_box = box.box()
        td_box.label(text="Texel Density", icon='TEXTURE')
        td_col = td_box.column(align=True)
        td_col.use_property_split    = True
        td_col.use_property_decorate = False
        td_col.prop(std_uv, "density_mode", text="Mode")
        if std_uv.density_mode == 'MANUAL':
            td_col.prop(std_uv, "target_density", text="Target (px/m)")
            td_col.prop(std_uv, "density_bake_resolution", text="Reference Resolution")
        td_box.operator("uav.uv_equalize_texel", icon='MOD_UVPROJECT', text="Equalize Density")

        box.operator("uav.uv_island_stats", icon='INFO', text="Refresh UV Stats")

        if std_uv.last_islands > 0 or std_uv.last_time > 0.01:
            res_box = box.box()
            res_col = res_box.column(align=True)

            row = res_col.row()
            row.label(text="Method:")
            row.label(text=std_uv.last_method_used or "Not run yet")

            row = res_col.row()
            row.label(text="Islands:")
            row.label(text=str(std_uv.last_islands))

            row = res_col.row()
            row.label(text="Coverage:")
            row.label(text=f"{std_uv.last_coverage:.1f}%")

            row = res_col.row()
            row.label(text="Avg Stretch:")
            row.label(text=f"{std_uv.last_stretch:.3f}")

            row = res_col.row()
            row.label(text="Avg Density:")
            row.label(text=f"{std_uv.last_avg_density:.4f}")

            row = res_col.row()
            row.label(text="Min / Max Density:")
            row.label(text=f"{std_uv.last_min_density:.4f} / {std_uv.last_max_density:.4f}")

            row = res_col.row()
            row.label(text="Time:")
            row.label(text=f"{std_uv.last_time:.2f}s")

            if std_uv.last_flipped > 0:
                res_col.label(text=f"{std_uv.last_flipped} flipped faces", icon='ERROR')
            if std_uv.last_oob > 0:
                res_col.label(text=f"{std_uv.last_oob} faces out of bounds", icon='ERROR')

    def _draw_uvpm_addon_block(self, box, uvp, context):
        version = uvpm_addon.UVPmAddonData.version()
        uvpm_box = box.box()
        status_col = uvpm_box.column(align=True)
        status_col.use_property_split = True
        status_col.use_property_decorate = False
        status_col.label(text="UVPackmaster Addon", icon='MODIFIER')

        if not version:
            status_col.label(text="Not enabled as a Blender addon.", icon='ERROR')
            return False

        status_col.label(text=f"Detected: v{'.'.join(str(part) for part in version)}", icon='CHECKMARK')
        status_col.operator("uav.uvpm_sync_props", icon='FILE_REFRESH', text="Sync to UVPackmaster")

        if uvpm_addon.UVPmAddonPoll.since_3_4_0():
            try:
                prefs = uvpm_addon.UVPmAddonData.prefs()
                if prefs:
                    active_mode = prefs.get_active_main_mode(context)
                    row = status_col.row(align=True)
                    row.label(text="Packing Mode:")
                    row.menu("UVPM3_MT_BrowseModes", text=type(active_mode).enum_name(), icon='COLLAPSEMENU')
            except Exception as exc:
                status_col.label(text=f"UVPM mode UI unavailable: {exc}", icon='ERROR')
        elif uvpm_addon.UVPmAddonPoll.since_3():
            status_col.prop(uvp, "uvp3_packing_method", text="UVPM Mode")

        status_col.separator(factor=0.5)
        status_col.prop(uvp, "margin", text="Margin (UV)")
        status_col.prop(uvp, "rotation_enable", text="Allow Rotation")
        if uvp.rotation_enable:
            status_col.prop(uvp, "rotation_step", text="Rotation Step")

        status_col.prop(uvp, "scale_mode", text="Scale Mode")
        if uvp.scale_mode == 'CUSTOM':
            status_col.prop(uvp, "custom_scale", text="Custom Scale")

        status_col.prop(uvp, "lock_overlapping_enable", text="Lock Overlapping")
        if uvp.lock_overlapping_enable:
            status_col.prop(uvp, "lock_overlapping_mode", text="Lock Mode")

        status_col.prop(uvp, "advanced_heuristic", text="Advanced Heuristic")
        if uvp.advanced_heuristic:
            status_col.prop(uvp, "search_time", text="Search Time (s)")
            if uvp.search_time <= 0.01:
                status_col.label(text="UVPM direct pack uses a safe 10s heuristic timeout.", icon='TIME')

        return True

    def _draw_uv_pack(self, box, uvp, obj, context):
        col = box.column(align=True)
        col.use_property_split    = True
        col.use_property_decorate = False
        best_ever = _get_pack_best_occupancy(obj)

        col.prop(uvp, "pack_engine", text="Engine")

        if uvp.pack_engine == 'AUTO':
            info = box.box()
            info.label(text="Auto prefers UVPackmaster Addon, then C++ Native, then Blender Native.", icon='INFO')

        uvpm_controls_active = False
        if uvp.pack_engine in {'AUTO', 'UVPACKMASTER_ADDON'}:
            uvpm_controls_active = self._draw_uvpm_addon_block(box, uvp, context)

        draw_general_controls = not uvpm_controls_active
        if draw_general_controls:
            col.prop(uvp, "margin", text="Margin (UV)")
            col.prop(uvp, "rotation_enable", text="Allow Rotation")
            if uvp.rotation_enable:
                col.prop(uvp, "rotation_step", text="Rotation Step")

        draw_cpp_controls = (
            uvp.pack_engine == 'CPP_NATIVE' or
            (uvp.pack_engine == 'AUTO' and not uvpm_controls_active)
        )

        if draw_cpp_controls:
            col.prop(uvp, "quality_preset", text="Quality Preset")
            col.prop(uvp, "scale_mode", text="Scale Mode")
            if uvp.scale_mode == 'CUSTOM':
                col.prop(uvp, "custom_scale", text="Custom Scale")
            col.prop(uvp, "advanced_heuristic", text="Advanced Heuristic")

        if uvp.pack_engine == 'BLENDER_NATIVE':
            col.prop(uvp, "native_shape_method",   text="Shape")
            col.prop(uvp, "native_merge_overlap",  text="Merge Overlap")
        elif draw_cpp_controls:
            col.prop(uvp, "packing_method",      text="Algorithm")
            if uvp.packing_method == 'MAXRECTS':
                col.prop(uvp, "maxrects_heuristic", text="Heuristic")
            elif uvp.packing_method in {'PIXEL', 'HORIZON'}:
                col.prop(uvp, "pixel_resolution", text="Pixel Resolution")
            if uvp.packing_method == 'PIXEL':
                col.prop(uvp, "packing_backend", text="Candidate Backend")
                if uvp.packing_backend == 'AUTO':
                    col.prop(uvp, "cuda_min_islands", text="CUDA Island Threshold")
                    col.prop(uvp, "cuda_min_resolution", text="CUDA Mask Threshold")
                info = box.box()
                info.label(text="CUDA checks Pixel Perfect placement candidates only; CPU remains the fallback.", icon='INFO')

            col.prop(uvp, "optimizer",       text="Optimizer")
            col.prop(uvp, "precision",       text="Precision")
            col.prop(uvp, "density_weight", text="Density Weight")

            col.prop(uvp, "pixel_margin_enable", text="Use Pixel Margin")
            if uvp.pixel_margin_enable:
                col.prop(uvp, "pixel_margin", text="Margin (px)")
                col.prop(uvp, "texture_size", text="Texture Size")

            col.prop(uvp, "search_time",        text="Search Time (s)")

        if draw_cpp_controls and uvp.optimizer == 'SA':
            sa_box = box.box()
            sa_box.label(text="Simulated Annealing", icon='MOD_PHYSICS')
            sa_col = sa_box.column(align=True)
            sa_col.use_property_split    = True
            sa_col.use_property_decorate = False
            sa_col.prop(uvp, "sa_initial_temp", text="Initial Temp")
            sa_col.prop(uvp, "sa_cooling_rate", text="Cooling Rate")

        box.separator(factor=0.5)

        row = box.row(align=True)
        row.scale_y = 1.3
        row.operator("uav.uv_pack",       icon='FULLSCREEN_ENTER', text="Pack Islands")
        row.operator("uav.uv_pack_reset", icon='LOOP_BACK',        text="Reset Best")

        if uvp.last_iterations > 0:
            res_box = box.box()
            res_col = res_box.column(align=True)
            row = res_col.row()
            row.label(text="Occupancy:")
            row.label(text=f"{uvp.last_occupancy:.1f}%")

            row = res_col.row()
            row.label(text="Best Ever:")
            row.label(text=f"{best_ever * 100:.1f}%")

            row = res_col.row()
            row.label(text="Iterations:")
            row.label(text=str(uvp.last_iterations))

            row = res_col.row()
            row.label(text="Method:")
            row.label(text=uvp.last_method)

            row = res_col.row()
            row.label(text="Time:")
            row.label(text=f"{uvp.last_time:.2f}s")

    # -----------------------------------------------------------------
    # 8. LOD sub-panel
    # -----------------------------------------------------------------
    def _draw_lod(self, box, lod):
        col = box.column(align=True)
        col.use_property_split    = True
        col.use_property_decorate = False

        col.prop(lod, "lod_ratio",          text="Ratio per Level")
        col.prop(lod, "lod_min_polycount",  text="Min Polycount")
        col.prop(lod, "lod_max_levels",     text="Max Levels")
        col.prop(lod, "lod_collection_name",text="Collection Name")

        box.separator(factor=0.4)

        # Preview
        row = box.row(align=True)
        row.operator("uav.lod_preview", icon='HIDE_OFF', text="Preview LOD Table")

        if lod.preview_base_tris > 0:
            info = box.box()
            col2 = info.column(align=True)
            r = col2.row()
            r.label(text="LOD0 (original):")
            r.label(text=f"{lod.preview_base_tris:,} tris")
            r = col2.row()
            r.label(text="Levels to generate:")
            r.label(text=str(lod.preview_levels))
            r = col2.row()
            r.label(text="Final LOD:")
            r.label(text=f"{lod.preview_final_tris:,} tris")

        box.separator(factor=0.4)
        gen_row = box.row(align=True)
        gen_row.scale_y = 1.4
        gen_row.operator("uav.generate_lods", icon='COMMUNITY', text="Generate LODs")

    # -----------------------------------------------------------------
    # 9. Engine export sub-panel
    # -----------------------------------------------------------------
    def _draw_export(self, box, export):
        col = box.column(align=True)
        col.use_property_split    = True
        col.use_property_decorate = False

        col.prop(export, "export_format", text="Format")
        col.prop(export, "target_engine", text="Target")
        col.prop(export, "scope", text="Scope")
        if export.scope == 'LOD_COLLECTION':
            col.prop(export, "collection_ref", text="LOD Collection")
        col.prop(export, "output_dir", text="Output Folder")
        col.prop(export, "asset_name", text="Asset Name")

        box.separator(factor=0.4)

        opt_box = box.box()
        opt_box.label(text=f"{export.export_format} Export", icon='FILE_3D')
        opt_col = opt_box.column(align=True)
        opt_col.use_property_split    = True
        opt_col.use_property_decorate = False
        opt_col.prop(export, "apply_modifiers", text="Apply Modifiers")
        if export.export_format in {'FBX', 'OBJ'}:
            opt_col.prop(export, "global_scale", text="Global Scale")
            opt_col.prop(export, "triangulate", text="Triangulate")
        if export.export_format in {'FBX', 'GLTF', 'GLB'}:
            opt_col.prop(export, "export_tangents", text="Tangents")
        if export.export_format == 'FBX':
            opt_col.prop(export, "use_custom_props", text="Custom Props")
            if export_core.export_parameter_available(bpy, 'FBX', 'embed_textures'):
                opt_col.prop(export, "embed_textures", text="Embed Textures")

        tex_box = box.box()
        tex_box.label(text="Textures", icon='TEXTURE')
        tex_col = tex_box.column(align=True)
        tex_col.use_property_split    = True
        tex_col.use_property_decorate = False
        tex_col.prop(export, "include_textures", text="Copy Textures")
        if export.include_textures:
            tex_col.prop(export, "texture_subdir", text="Folder")
            if export.export_format in {'GLTF', 'GLB'}:
                tex_col.prop(export, "texture_profile", text="Channel Profile")

        box.separator(factor=0.5)
        run_row = box.row(align=True)
        run_row.scale_y = 1.4
        available = export_core.export_format_available(bpy, export.export_format)
        run_row.enabled = available
        run_row.operator(
            "uav.export_engine_asset",
            icon='EXPORT',
            text=f"Export {export.export_format} Package",
        )
        if not available:
            box.label(
                text=f"Blender has no active {export.export_format} exporter.",
                icon='ERROR',
            )

        if export.last_export_ok and export.last_export_path:
            res_box = box.box()
            res_col = res_box.column(align=True)
            row = res_col.row()
            row.label(text="Last export:", icon='CHECKMARK')
            row.label(text=f"{export.last_object_count} object(s)")
            row = res_col.row()
            row.label(text="Time:")
            row.label(text=f"{export.last_export_time:.2f}s")
            res_col.separator(factor=0.2)
            res_col.label(text=export.last_export_path, icon='FILE_TICK')
            if export.last_texture_dir:
                res_col.label(text=export.last_texture_dir, icon='FILE_FOLDER')

    # -----------------------------------------------------------------
    # QuadWild sub-panel (UNCHANGED)
    # -----------------------------------------------------------------
    def _draw_quadwild(self, box, qw):
        col = box.column(align=True)
        col.use_property_split    = True
        col.use_property_decorate = False

        row = col.row(align=True)
        row.prop(qw, "enable_preprocess", text="Preprocess")
        row.prop(qw, "enable_smoothing",  text="Smoothing")
        col.prop(qw, "target_mode", text="Target")
        if qw.target_mode == 'DENSITY':
            density_row = col.row(align=True)
            density_row.prop(qw, "target_density")
            density_row.prop(qw, "density_unit", text="")
        elif qw.target_mode == 'RATIO':
            col.prop(qw, "target_ratio", text="Keep Ratio")
        elif qw.target_mode == 'TRIANGLE_COUNT':
            col.prop(qw, "target_triangle_count", text="Target Triangles")
        else:
            col.prop(qw, "target_vertex_count", text="Target Vertices")

        box.separator(factor=0.4)

        row = box.row(align=True)
        row.prop(qw, "enable_sharp", text="Sharp Detection")
        if qw.enable_sharp:
            sub = box.column(align=True)
            sub.use_property_split    = True
            sub.use_property_decorate = False
            sub.prop(qw, "sharp_angle", text="Angle")

        box.separator(factor=0.4)
        box.operator("uav.quadwild_retopo", icon='PLAY', text="Run QuadWild")

    def _draw_autoremesher(self, box, props, context):
        runtime = autoremesher_runtime.resolve_runtime(context)
        status = box.box()
        status_col = status.column(align=True)
        status_col.label(text="Official AutoRemesher CLI", icon='CONSOLE')
        status_col.label(
            text=runtime.message,
            icon='CHECKMARK' if runtime.executable else 'ERROR',
        )
        if runtime.executable:
            status_col.label(text=str(runtime.executable), icon='FILE')
        else:
            status_col.label(
                text="Install the local runtime or set a manual path below.",
                icon='INFO',
            )

        preferences = autoremesher_runtime.get_addon_preferences(context)
        if preferences:
            status_col.prop(preferences, "executable_path", text="External executable")

        col = box.column(align=True)
        col.use_property_split = True
        col.use_property_decorate = False
        col.prop(props, "target_mode", text="Target")
        if props.target_mode == 'QUAD_COUNT':
            col.prop(props, "target_quad_count", text="Target Quads")
        elif props.target_mode == 'RATIO':
            col.prop(props, "target_ratio", text="Keep Ratio")
        else:
            col.prop(props, "target_density", text="Quads / m²")
        col.prop(props, "target_tolerance_percent")

        native = box.box()
        native.label(text="Supported AutoRemesher Parameters", icon='PREFERENCES')
        native_col = native.column(align=True)
        native_col.use_property_split = True
        native_col.use_property_decorate = False
        native_col.prop(props, "edge_scaling")
        native_col.prop(props, "sharp_edge_degrees")
        native_col.prop(props, "smooth_normal_degrees")
        native_col.prop(props, "adaptive_density")
        native_col.prop(props, "anisotropy")
        native_col.prop(props, "max_processing_seconds")

        info = box.box()
        info.label(text="The source mesh stays intact and is hidden after success.", icon='INFO')
        info.label(text="Boundary, symmetry and detail toggles are not in the official CLI.")

        run_row = box.row(align=True)
        run_row.enabled = runtime.executable is not None
        run_row.scale_y = 1.4
        run_row.operator(
            "uav.autoremesher_retopo",
            icon='PLAY',
            text="Run AutoRemesher",
        )

        if props.last_message:
            result = box.box()
            result.label(
                text="Last run: " + props.last_message,
                icon='CHECKMARK' if props.last_run_ok else 'ERROR',
            )
            if props.last_run_ok:
                result.label(text=f"Faces {props.last_face_count:,} | Quads {props.last_quad_count:,} ({props.last_quad_percent:.1f}%)")
                result.label(text=f"Vertices {props.last_vertex_count:,} | Edges {props.last_edge_count:,}")
                result.label(text=f"Triangles {props.last_triangle_count:,} | N-gons {props.last_ngon_count:,}")
                result.label(text=f"Non-manifold edges {props.last_non_manifold_edges:,} | Degenerate faces {props.last_degenerate_faces:,}")
                result.label(text=f"Components {props.last_component_count:,} | Area {props.last_area_m2:.3f} m²")
                result.label(text=f"Density {props.last_density:.2f} quads/m² | Target error {props.last_target_error_percent:.1f}%")
                result.label(text=f"Time {props.last_processing_seconds:.2f}s")
                if props.last_log_path:
                    result.label(text=props.last_log_path, icon='FILE_TEXT')
                result.operator(
                    "uav.autoremesher_export_metrics",
                    icon='EXPORT',
                    text="Export Metrics JSON",
                )
            elif props.last_log_path:
                result.label(text=props.last_log_path, icon='FILE_TEXT')

