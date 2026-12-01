bl_info = {
    "name": "MeshForge UAV",
    "author": "Rodrigo Arantes",
    "version": (1, 0, 0),
    "blender": (4, 5, 10),
    "location": "View3D > UI > MeshForge UAV",
    "description": (
        "MeshForge UAV photogrammetry / LiDAR post-processing pipeline. "
        "Mesh diagnosis, quality analysis, pre-processing, QEM decimation, quad retopology (QuadriFlow, QuadWild, AutoRemesher, "
        "Voxel, Grid Projection), grid seam generation, native Blender UV unwrap, "
        "advanced UV island packing, Albedo / AO / Normal map baking, LOD generation, "
        "and multi-format engine-ready asset export."
    ),
    "warning": "Release candidate build; APIs and generated outputs may change.",
    "category": "3D View",
}

import os
import sys
import bpy

# ---------------------------------------------------------------------------
# Native DLL discovery — retain DLL directory handles for this module's lifetime
# ---------------------------------------------------------------------------
_addon_dir = os.path.dirname(os.path.abspath(__file__))
_dll_dir   = os.path.join(_addon_dir, "quadwild_lib")
_uvpack_dll_dir = os.path.join(_addon_dir, "uvpack_lib")
_autoremesher_runtime_dir = os.path.join(
    _addon_dir,
    "third_party",
    "autoremesher",
    "runtime",
    "windows-x64",
    "meshforge",
    "1.2.0",
)
_DLL_SEARCH_HANDLES = locals().get("_DLL_SEARCH_HANDLES", [])
_DLL_SEARCHED_PATHS = locals().get("_DLL_SEARCHED_PATHS", set())

for _d in (_dll_dir, _uvpack_dll_dir, _autoremesher_runtime_dir):
    if os.path.isdir(_d):
        _normalized_dir = os.path.normcase(os.path.abspath(_d))
        _normalized_path_entries = {
            os.path.normcase(os.path.abspath(_entry.strip('"')))
            for _entry in os.environ.get("PATH", "").split(os.pathsep)
            if _entry.strip('"')
        }
        if _normalized_dir not in _normalized_path_entries:
            os.environ["PATH"] = _d + os.pathsep + os.environ.get("PATH", "")
        if (
            sys.platform == "win32"
            and hasattr(os, "add_dll_directory")
            and _normalized_dir not in _DLL_SEARCHED_PATHS
        ):
            try:
                _DLL_SEARCH_HANDLES.append(os.add_dll_directory(_d))
                _DLL_SEARCHED_PATHS.add(_normalized_dir)
            except OSError:
                pass

# ---------------------------------------------------------------------------
# Reload support (hot-reload without restarting Blender)
# ---------------------------------------------------------------------------
if "bpy" in locals():
    import importlib
    from . import (
        addon_images, properties, autoremesher_core, autoremesher_runtime,
        qem_core, uv_utils, mesh_health, mesh_diagnostics, mesh_quality, geometry_classification, retopo_adapters, adaptive_retopology, uvpm_bridge, uvpm_addon, op_preprocess, op_mesh_quality, op_qem, op_quadriflow, op_quadwild, op_autoremesher, op_adaptive_retopology, op_geometry_classification, pipeline_stages, pipeline_controller, op_pipeline,
        op_shrinkwrap, op_voxel, adaptive_seams_core, op_seam, op_adaptive_seams,
        op_uv, op_packing, op_bake, op_lod, export_core, op_export, ui,
    )
    importlib.reload(addon_images)
    importlib.reload(properties)
    importlib.reload(autoremesher_core)
    importlib.reload(autoremesher_runtime)
    importlib.reload(qem_core)
    importlib.reload(uv_utils)
    importlib.reload(mesh_health)
    importlib.reload(mesh_diagnostics)
    importlib.reload(mesh_quality)
    importlib.reload(geometry_classification)
    importlib.reload(retopo_adapters)
    importlib.reload(adaptive_retopology)
    importlib.reload(uvpm_bridge)
    importlib.reload(uvpm_addon)
    importlib.reload(op_preprocess)
    importlib.reload(op_mesh_quality)
    importlib.reload(op_qem)
    importlib.reload(op_quadriflow)
    importlib.reload(op_quadwild)
    importlib.reload(op_autoremesher)
    importlib.reload(op_adaptive_retopology)
    importlib.reload(op_geometry_classification)
    importlib.reload(pipeline_stages)
    importlib.reload(pipeline_controller)
    importlib.reload(op_pipeline)
    importlib.reload(op_shrinkwrap)
    importlib.reload(op_voxel)
    importlib.reload(adaptive_seams_core)
    importlib.reload(op_seam)
    importlib.reload(op_adaptive_seams)
    importlib.reload(op_uv)
    importlib.reload(op_packing)
    importlib.reload(op_bake)
    importlib.reload(op_lod)
    importlib.reload(export_core)
    importlib.reload(op_export)
    importlib.reload(ui)

from . import uv_utils
from . import addon_images
from . import mesh_diagnostics
from . import op_adaptive_seams as adaptive_seam_operators
from . import op_adaptive_retopology as adaptive_retopology_operators

from .properties import (
    UAVOptimizerProperties, UAVQuadWildProperties,
    UAVAutoRemesherProperties, UAVAutoRemesherPreferences,
    UAVUVStandardMethodsProperties,
    UAVUVPackProperties, UAVBakeProperties, UAVLODProperties,
    UAVMeshQualityProperties, UAVAdaptiveRetopologyProperties,
    UAVGeometryClassificationProperties,
    UAVPipelineProperties,
    UAVExportProperties,
)
from .op_uv  import (
    UAV_OT_uv_unwrap,
    UAV_OT_uv_equalize_texel, UAV_OT_uv_island_stats,
)
from .op_packing import UAV_OT_uv_pack, UAV_OT_uv_pack_reset, UAV_OT_uvpm_sync_props
from .op_bake import UAV_OT_detail_baking
from .op_lod  import UAV_OT_generate_lods, UAV_OT_lod_preview
from .op_export import UAV_OT_export_engine_asset
from .ui import UAV_PT_main_panel
from .op_preprocess import UAV_OT_preprocess
from .op_mesh_quality import UAV_OT_analyze_mesh_quality, UAV_OT_export_mesh_quality
from .op_adaptive_retopology import UAV_OT_adaptive_retopology
from .op_geometry_classification import (
    UAV_OT_classify_geometry,
    UAV_OT_apply_geometry_presets,
    register_handlers as register_geometry_classification_handlers,
    unregister_handlers as unregister_geometry_classification_handlers,
)
from .op_pipeline import (
    UAV_OT_apply_pipeline_preset,
    UAV_OT_pipeline_start,
    UAV_OT_pipeline_resume,
    UAV_OT_pipeline_cancel,
    UAV_OT_pipeline_discard_checkpoint,
)
from .mesh_diagnostics import (
    UAV_OT_mesh_diagnose,
    UAV_OT_mesh_diagnostics_clear,
    UAV_OT_select_diagnostic_category,
    UAV_OT_focus_diagnostic_selection,
    UAV_OT_repair_diagnostics_on_copy,
)
from .op_qem        import UAV_OT_qem_simplify
from .op_quadriflow import UAV_OT_quadriflow
from .op_quadwild   import UAV_OT_quadwild
from .op_autoremesher import UAV_OT_autoremesher_retopo, UAV_OT_autoremesher_export_metrics
from .op_shrinkwrap import UAV_OT_shrinkwrap_retopo
from .op_voxel      import UAV_OT_voxel_retopo
from .op_seam       import UAV_OT_trace_grid_seams
from .op_adaptive_seams import (
    UAV_OT_generate_adaptive_seams,
    UAV_OT_generate_adaptive_seams_and_unwrap,
    UAV_OT_preview_adaptive_seams,
    UAV_OT_clear_adaptive_seam_preview,
    UAV_OT_restore_adaptive_seams,
    UAV_OT_remove_generated_adaptive_seams,
    UAV_OT_export_adaptive_seam_metrics,
)

classes = (
    # PropertyGroups must come before any operator or panel that uses them
    UAVOptimizerProperties,
    UAVQuadWildProperties,
    UAVAutoRemesherProperties,
    UAVAutoRemesherPreferences,
    UAVUVStandardMethodsProperties,
    UAVUVPackProperties,
    UAVBakeProperties,
    UAVLODProperties,
    UAVExportProperties,
    UAVMeshQualityProperties,
    UAVAdaptiveRetopologyProperties,
    UAVGeometryClassificationProperties,
    UAVPipelineProperties,

    # UI
    UAV_PT_main_panel,

    # Pre-Processing
    UAV_OT_preprocess,
    UAV_OT_analyze_mesh_quality,
    UAV_OT_export_mesh_quality,
    UAV_OT_adaptive_retopology,
    UAV_OT_classify_geometry,
    UAV_OT_apply_geometry_presets,
    UAV_OT_apply_pipeline_preset,
    UAV_OT_pipeline_start,
    UAV_OT_pipeline_resume,
    UAV_OT_pipeline_cancel,
    UAV_OT_pipeline_discard_checkpoint,
    UAV_OT_mesh_diagnose,
    UAV_OT_mesh_diagnostics_clear,
    UAV_OT_select_diagnostic_category,
    UAV_OT_focus_diagnostic_selection,
    UAV_OT_repair_diagnostics_on_copy,

    # Retopology
    UAV_OT_qem_simplify,
    UAV_OT_quadriflow,
    UAV_OT_quadwild,
    UAV_OT_autoremesher_retopo,
    UAV_OT_autoremesher_export_metrics,
    UAV_OT_shrinkwrap_retopo,
    UAV_OT_voxel_retopo,

    # UV & Unwrapping
    UAV_OT_trace_grid_seams,
    UAV_OT_preview_adaptive_seams,
    UAV_OT_generate_adaptive_seams,
    UAV_OT_generate_adaptive_seams_and_unwrap,
    UAV_OT_clear_adaptive_seam_preview,
    UAV_OT_restore_adaptive_seams,
    UAV_OT_remove_generated_adaptive_seams,
    UAV_OT_export_adaptive_seam_metrics,
    UAV_OT_uv_unwrap,
    UAV_OT_uv_equalize_texel,
    UAV_OT_uv_island_stats,
    UAV_OT_uv_pack,
    UAV_OT_uv_pack_reset,
    UAV_OT_uvpm_sync_props,

    # Baking
    UAV_OT_detail_baking,
    UAV_OT_generate_lods,
    UAV_OT_lod_preview,
    UAV_OT_export_engine_asset,
)


SCENE_PROPS = (
    ("uav_props", UAVOptimizerProperties),
    ("uav_quadwild_props", UAVQuadWildProperties),
    ("uav_autoremesher_props", UAVAutoRemesherProperties),
    ("uav_uvpack_props", UAVUVPackProperties),
    ("uav_bake_props", UAVBakeProperties),
    ("uav_lod_props", UAVLODProperties),
    ("uav_export_props", UAVExportProperties),
    ("uav_quality_props", UAVMeshQualityProperties),
    ("uav_retopo_props", UAVAdaptiveRetopologyProperties),
    ("uav_geometry_props", UAVGeometryClassificationProperties),
    ("uav_pipeline_props", UAVPipelineProperties),
    ("uav_std_uv_props", UAVUVStandardMethodsProperties),
)

LEGACY_CLASS_NAMES = (
    "UAV_OT_split_chunks",
    "UAV_OT_uvpm_detect_engine",
)


def _safe_unregister_class(cls):
    registered_cls = getattr(bpy.types, cls.__name__, None)
    for candidate in (registered_cls, cls):
        if candidate is None:
            continue
        try:
            bpy.utils.unregister_class(candidate)
            return
        except (RuntimeError, ValueError):
            continue


def _safe_unregister_class_name(class_name):
    registered_cls = getattr(bpy.types, class_name, None)
    if registered_cls is None:
        return
    try:
        bpy.utils.unregister_class(registered_cls)
    except (RuntimeError, ValueError):
        pass


def _safe_register_class(cls):
    _safe_unregister_class(cls)
    try:
        bpy.utils.register_class(cls)
    except (RuntimeError, ValueError) as exc:
        if "already registered" not in str(exc):
            raise
        _safe_unregister_class(cls)
        bpy.utils.register_class(cls)


def _safe_unregister_scene_prop(name):
    if hasattr(bpy.types.Scene, name):
        try:
            delattr(bpy.types.Scene, name)
        except AttributeError:
            pass


def _safe_register_scene_prop(name, prop_type):
    _safe_unregister_scene_prop(name)
    setattr(bpy.types.Scene, name, bpy.props.PointerProperty(type=prop_type))


def register():
    unregister()

    addon_images.register()
    for cls in classes:
        _safe_register_class(cls)

    for name, prop_type in SCENE_PROPS:
        _safe_register_scene_prop(name, prop_type)
    mesh_diagnostics.register_handlers()
    adaptive_seam_operators.register_handlers()
    adaptive_retopology_operators.register_handlers()
    register_geometry_classification_handlers()
    pipeline_controller.register_handlers()


def unregister():
    pipeline_controller.unregister_handlers()
    unregister_geometry_classification_handlers()
    adaptive_retopology_operators.unregister_handlers()
    adaptive_seam_operators.unregister_handlers()
    mesh_diagnostics.unregister_handlers()
    for name, _prop_type in reversed(SCENE_PROPS):
        _safe_unregister_scene_prop(name)

    for class_name in LEGACY_CLASS_NAMES:
        _safe_unregister_class_name(class_name)

    for cls in reversed(classes):
        _safe_unregister_class(cls)

    addon_images.unregister()


if __name__ == "__main__":
    register()
