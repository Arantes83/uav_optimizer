import bpy
from bpy.props import (
    IntProperty, FloatProperty, BoolProperty,
    EnumProperty, StringProperty, FloatVectorProperty,
    PointerProperty,
)
from bpy.types import AddonPreferences, Collection, Object, PropertyGroup


UV_PACK_ENGINE_ITEMS = (
    ('AUTO', "Auto (Optimized)",
     "Prefer UVPackmaster addon, then C++ Native, then Blender Native"),
    ('UVPACKMASTER_ADDON', "UVPackmaster Addon",
     "Delegate packing to the UVPackmaster addon installed in Blender"),
    ('BLENDER_NATIVE', "Blender Native",
     "Blender's built-in Pack Islands operator - reliable baseline"),
    ('CPP_NATIVE', "C++ Native",
     "Native C++ packing. Optional CUDA candidate checks are available for large Pixel Perfect jobs. "
     "Requires lib_uvpack compiled from uvpack_cpp/ with CMake"),
)


def _apply_adaptive_seam_preset(self, _context):
    values = {
        "TERRAIN": (70.0, 0.25, 0.3, 0.55, 12, 0.15, 0.8, 1.1),
        "ARCHITECTURE": (35.0, 0.3, 0.25, 0.2, 12, 0.25, 0.45, 3.2),
        "ORGANIC": (105.0, 0.9, 0.45, 0.3, 8, 0.2, 0.7, 1.4),
        "HARD_SURFACE": (28.0, 0.55, 0.2, 0.35, 14, 0.2, 0.4, 3.6),
        "BALANCED": (60.0, 0.5, 0.35, 0.25, 8, 0.25, 0.55, 2.0),
    }.get(self.adaptive_seam_preset)
    if values is None:
        return
    (
        self.adaptive_feature_angle,
        self.adaptive_curvature_sensitivity,
        self.adaptive_concavity_sensitivity,
        self.adaptive_narrowness_sensitivity,
        self.adaptive_island_count_preference,
        self.adaptive_minimum_island_area,
        self.adaptive_seam_length_weight,
        self.adaptive_feature_preservation_weight,
    ) = values


def _apply_uv_pack_quality_preset(self, _context):
    values = {
        "FAST": (120, 4.0, '90', 64),
        "BALANCED": (500, 15.0, '45', 128),
        "HIGH_QUALITY": (2500, 60.0, '15', 256),
    }.get(self.quality_preset)
    if values is None:
        return
    self.precision, self.search_time, self.rotation_step, self.pixel_resolution = values

class UAVOptimizerProperties(PropertyGroup):

    # ==========================================
    # UI Foldouts
    # ==========================================
    ui_show_preprocess: BoolProperty(
        name="Show Pre-Processing",
        description="Expand or collapse the mesh cleanup section",
        default=True,
    )
    ui_show_qem: BoolProperty(
        name="Show QEM",
        description="Expand or collapse the QEM simplification section",
        default=True,
    )
    ui_show_retopo: BoolProperty(
        name="Show Retopology",
        description="Expand or collapse the quad retopology section",
        default=False,
    )
    ui_show_grid_seams: BoolProperty(
        name="Show Grid Seams",
        description="Expand or collapse the UV grid seam generation section",
        default=False,
    )
    ui_show_uv_unwrap: BoolProperty(
        name="Show UV Unwrap",
        description="Expand or collapse the native UV unwrapping section",
        default=False,
    )
    ui_show_uv_pack: BoolProperty(
        name="Show UV Pack",
        description="Expand or collapse the island packing section",
        default=False,
    )
    ui_show_bake: BoolProperty(
        name="Show Bake",
        description="Expand or collapse the texture baking section",
        default=False,
    )
    ui_show_lod: BoolProperty(
        name="Show LOD Generation",
        description="Expand or collapse the LOD generation section",
        default=False,
    )
    ui_show_export: BoolProperty(
        name="Show Engine Export",
        description="Expand or collapse the engine export section",
        default=False,
    )


    # ==========================================
    # 1. Pre-Processing (Cleanup)
    # ==========================================
    pre_smooth_iterations: IntProperty(
        name="Smooth Iterations",
        description="Fixes 'sunken' vertices and surface noise. High values may melt real details (Recommended: 1-3)",
        default=2, min=0, max=20
    )
    pre_smooth_factor: FloatProperty(
        name="Smooth Factor",
        description="Strength of the smoothing (0.0 to 1.0)",
        default=0.5, min=0.0, max=1.0, precision=2
    )
    pre_merge_distance: FloatProperty(
        name="Merge Distance",
        description="Threshold for welding overlapping vertices in the pre-processing step",
        default=0.001, min=0.0, max=1.0, precision=5, subtype='DISTANCE', unit='LENGTH'
    )
    pre_degenerate_threshold: FloatProperty(
        name="Degenerate Threshold",
        description="Minimum edge length below which degenerate geometry is dissolved during pre-processing",
        default=0.0001, min=0.0, max=0.1, precision=6, subtype='DISTANCE', unit='LENGTH'
    )
    pre_despike_threshold: FloatProperty(
        name="Despike Threshold",
        description="Flattens extreme spikes. Set to 0 to disable. (Try 0.2m)",
        default=0.2, min=0.0, max=10.0, subtype='DISTANCE', unit='LENGTH'
    )
    pre_despike_passes: IntProperty(
        name="Despike Passes",
        description="Number of smoothing passes applied to spike vertices. More passes = stronger correction, but may erode real details (Recommended: 1-3)",
        default=2, min=1, max=10
    )
    pre_despike_lerp: FloatProperty(
        name="Despike Strength",
        description="How aggressively a spike vertex is pulled towards its neighbours' average (0.0 = no move, 1.0 = snap to average)",
        default=0.8, min=0.0, max=1.0, precision=2
    )
    pre_topology_enable: BoolProperty(
        name="Topology Check",
        description="Analyze mesh topology during pre-processing and store a readiness report on the generated _PREP object",
        default=True,
    )
    pre_repair_mode: EnumProperty(
        name="Repair Mode",
        description="Topology repair policy applied inside pre-processing before simplification and retopology",
        items=[
            ('DIAGNOSE', "Diagnose Only", "Analyze topology but do not repair it"),
            ('SAFE', "Safe Repair", "Remove loose/degenerate geometry and recalculate normals"),
            ('SURFACE_REPAIR', "Surface Repair", "Safe repair plus optional small hole filling"),
            ('VOXEL_PREP', "Voxel Prep", "Prepare open surfaces more aggressively for voxel remeshing"),
            ('AGGRESSIVE', "Aggressive", "Attempt stronger cleanup; may alter photogrammetry surfaces"),
        ],
        default='SAFE',
    )
    pre_delete_loose_geometry: BoolProperty(
        name="Delete Loose Geometry",
        description="Remove vertices and edges that are not part of any valid surface before retopology",
        default=True,
    )
    pre_recalculate_normals: BoolProperty(
        name="Recalculate Normals",
        description="Recalculate face normals after cleanup to reduce shading, unwrap and baking errors",
        default=True,
    )
    pre_remove_small_components: BoolProperty(
        name="Remove Small Components",
        description="Remove tiny disconnected mesh fragments after cleanup. Disabled by default because photogrammetry details may be real geometry",
        default=False,
    )
    pre_min_component_faces: IntProperty(
        name="Min Component Faces",
        description="Connected components with fewer faces than this value may be removed when Remove Small Components is enabled",
        default=32,
        min=1,
        max=100000,
    )
    pre_fill_small_holes: BoolProperty(
        name="Fill Small Holes",
        description="Fill only small boundary loops. Keep disabled for open terrain unless the asset is expected to be a closed object",
        default=False,
    )
    pre_fill_hole_max_edges: IntProperty(
        name="Max Hole Edges",
        description="Maximum number of sides in holes eligible for automatic filling. Do not set to zero for terrain unless you want Blender to fill all holes",
        default=8,
        min=0,
        max=1000,
    )
    pre_warn_if_not_watertight: BoolProperty(
        name="Warn If Not Watertight",
        description="Store a warning when the preprocessed mesh is open. This is useful for voxel remesh, but open terrain should not fail automatically",
        default=True,
    )
    pre_store_health_report: BoolProperty(
        name="Store Health Report",
        description="Write topology analysis results as custom properties on the generated _PREP object",
        default=True,
    )
    pre_diagnostic_duplicate_distance: FloatProperty(
        name="Duplicate Distance",
        description="Maximum local-space distance used to find coincident vertices and duplicate faces",
        default=0.000001,
        min=0.0,
        max=1.0,
        precision=6,
    )
    pre_diagnostic_check_intersections: BoolProperty(
        name="Check Self-Intersections",
        description="Run an optional BVH surface-intersection check. Large meshes may skip this check at the configured face limit",
        default=False,
    )
    pre_diagnostic_intersection_face_limit: IntProperty(
        name="Intersection Face Limit",
        description="Skip the optional self-intersection check when the mesh has more faces than this limit",
        default=100000,
        min=100,
        max=2000000,
    )
    pre_diagnostic_category: EnumProperty(
        name="Overlay Category",
        description="Choose which diagnosed elements to display and select",
        items=[
            ('ALL', "All Categories", "Display all findings with different colors"),
            ('BOUNDARY_EDGES', "Open Boundaries", "Legitimate one-face edges; not automatically repaired"),
            ('NON_MANIFOLD_EDGES', "Non-Manifold Edges", "Edges shared by more than two faces"),
            ('NON_MANIFOLD_VERTICES', "Non-Manifold Vertices", "Vertices with disconnected or invalid face fans"),
            ('DEGENERATE_FACES', "Degenerate Faces", "Faces with zero or near-zero area"),
            ('ZERO_LENGTH_EDGES', "Zero-Length Edges", "Edges shorter than the diagnostic threshold"),
            ('DUPLICATE_VERTICES', "Duplicate Vertices", "Vertices within the configured distance"),
            ('DUPLICATE_FACES', "Duplicate Faces", "Faces with the same geometric vertex set"),
            ('INCONSISTENT_NORMALS', "Inconsistent Winding", "Adjacent faces traversing a shared edge in the same direction"),
            ('LOOSE_GEOMETRY', "Loose Geometry", "Vertices and edges that are not part of a face surface"),
            ('DISCONNECTED_COMPONENTS', "Disconnected Components", "Face components other than the largest connected component"),
            ('SMALL_COMPONENTS', "Small Components", "Face components below the current diagnostic threshold"),
            ('SELF_INTERSECTIONS', "Self-Intersections", "BVH intersection results when that check was requested"),
        ],
        default='ALL',
    )
    pre_diagnostic_stale: BoolProperty(
        name="Diagnosis Stale",
        description="The mesh changed after the last diagnosis and must be analyzed again",
        default=False,
        options={'HIDDEN'},
    )
    pre_repair_dissolve_zero_length: BoolProperty(
        name="Dissolve Zero-Length Edges",
        description="Dissolve zero-length edges on the generated repair copy",
        default=True,
    )
    pre_repair_remove_duplicate_faces: BoolProperty(
        name="Remove Duplicate Faces",
        description="Remove repeated faces after vertex welding on the generated repair copy",
        default=True,
    )
    pre_last_report_title: StringProperty(
        name="Last Preprocess Report Title",
        description="UI title for the last preprocess or diagnose report",
        default="",
    )
    pre_last_report_status: StringProperty(
        name="Last Preprocess Report Status",
        description="Aggregated status from the last preprocess or diagnose run",
        default="",
    )
    pre_last_report_body: StringProperty(
        name="Last Preprocess Report Body",
        description="Detailed preprocess or diagnose report shown below the run button",
        default="",
    )

    # ==========================================
    # 2. QEM Simplification
    # ==========================================
    qem_engine: EnumProperty(
        name="Engine",
        description="Simplification backend. Fast Decimate uses Blender's native modifier; True QEM uses an explicit quadric-error solver; Edge Length uses the imported isotropic-style heap collapse",
        items=[
            ('FAST_DECIMATE', "Fast Decimate", "Stable fallback using Blender's Decimate Collapse modifier"),
            ('TRUE_QEM', "True QEM", "Explicit quadric error metric simplification adapted from mesh_simplification"),
            ('EDGE_LENGTH', "Edge Length", "Edge-length / isotropic heap simplification adapted from mesh_simplification"),
        ],
        default='FAST_DECIMATE'
    )
    qem_target_mode: EnumProperty(
        name="Target Mode",
        description="How the simplification target is defined",
        items=[
            ('DENSITY', "Density", "Compute the target from triangle density and surface area"),
            ('RATIO', "Ratio", "Keep a percentage of the current triangles"),
            ('TRIANGLE_COUNT', "Triangle Count", "Use an explicit target triangle count"),
            ('VERTEX_COUNT', "Vertex Count", "Use an explicit target vertex count"),
        ],
        default='DENSITY'
    )
    qem_density_unit: EnumProperty(
        name="Unit",
        description="Surface-area unit used by Density target mode",
        items=[('M2', "m^2", "Triangles per square meter"),
               ('CM2', "cm^2", "Triangles per square centimeter")],
        default='M2'
    )
    qem_target_density: FloatProperty(
        name="Density",
        description="Target triangle density used to compute the simplification target automatically",
        default=4.0, min=0.0001, max=1000000.0
    )
    qem_target_ratio: FloatProperty(
        name="Keep Ratio",
        description="Fraction of the current vertices to keep when Target Mode = Ratio",
        default=0.5, min=0.001, max=1.0, precision=4
    )
    qem_target_vertex_count: IntProperty(
        name="Target Vertices",
        description="Explicit target vertex count used by the true QEM / edge-length solvers",
        default=10000, min=4, max=10000000
    )
    qem_target_triangle_count: IntProperty(
        name="Target Triangles",
        description="Explicit target triangle count. Ratio and Density targets are also enforced as triangle counts",
        default=50000, min=4, max=10000000
    )
    qem_valence_aware: BoolProperty(
        name="Valence Aware",
        description="Penalise collapses that create poor valence, especially valence 3",
        default=True
    )
    qem_midpoint_fallback: BoolProperty(
        name="Midpoint Fallback",
        description="When the optimal quadric solve is singular, place the merged vertex at the edge midpoint",
        default=True
    )
    qem_preserve_seams: BoolProperty(
        name="Preserve Seams",
        description="Protect UV seam edges during simplification. Disable this for seam-free LiDAR meshes to reduce overhead and simplify more freely",
        default=True
    )
    qem_boundary_action: EnumProperty(
        name="Boundary Handling",
        description="The imported mesh_simplification core assumes closed two-manifold topology. Choose how open boundaries are handled",
        items=[
            ('FALLBACK', "Fallback to Fast Decimate", "Use Blender Decimate whenever an open boundary is detected"),
            ('CANCEL', "Cancel", "Abort the operation if an open boundary is detected"),
        ],
        default='FALLBACK'
    )
    qem_merge_distance: FloatProperty(
        name="Pre-Merge Distance",
        description="Weld threshold applied before decimation to avoid degenerate input to QEM",
        default=0.001, min=0.0, max=100.0, subtype='DISTANCE', unit='LENGTH'
    )
    qem_post_merge_distance: FloatProperty(
        name="Post-Merge Distance",
        description="Weld threshold applied after decimation to clean up micro-slivers created by QEM",
        default=0.0001, min=0.0, max=1.0, precision=6, subtype='DISTANCE', unit='LENGTH'
    )
    qem_degenerate_threshold: FloatProperty(
        name="Degenerate Threshold",
        description="Edge-length limit for dissolving degenerate faces in both pre and post QEM passes",
        default=0.0001, min=0.0, max=0.1, precision=6
    )
    qem_sliver_filter: FloatProperty(
        name="Sliver Filter",
        description="Post-QEM dissolve threshold that removes needle-thin triangles left by aggressive decimation",
        default=0.001, min=0.0, max=1.0, precision=4
    )
    qem_collection_suffix: StringProperty(
        name="Collection Suffix",
        description="Text appended to the output collection name. Change this when running QEM multiple times to avoid overwriting previous results",
        default="QEM_Simplified"
    )

    # ==========================================
    # 3. Quad Retopology
    # ==========================================
    remesh_method: EnumProperty(
        name="Algorithm",
        description="Select the mathematical algorithm used to generate the quad-based mesh",
        items=[
            ('QUADRIFLOW', "QuadriFlow", "Native flow-based algorithm. Excellent for organic terrain"),
            ('QUADWILD',   "QuadWild",   "Feature-preserving algorithm. Best for architecture and sharp cliffs"),
            ('AUTOREMESHER', "AutoRemesher", "External official AutoRemesher CLI. Flexible quad remeshing"),
            ('VOXEL',      "Voxel Remesh","Blender's native fast projection. Best for quick prototyping"),
            ('SHRINKWRAP', "Grid Projection","Top-down Z-axis projection. Perfect XYZ alignment for terrains, but stretches on vertical cliffs"),
        ],
        default='QUADRIFLOW'
    )
    target_quad_count: IntProperty(
        name="Target Quads", default=50000, min=100, max=1000000,
        description="Total quad count for QuadriFlow/QuadWild"
    )
    quadriflow_target_mode: EnumProperty(
        name="Target Mode",
        description="How the QuadriFlow target is defined",
        items=[
            ('QUAD_COUNT', "Quad Count", "Use an explicit target quad count"),
            ('RATIO', "Ratio", "Keep an approximate percentage of the current triangle-equivalent count"),
            ('DENSITY', "Density", "Compute an approximate target from triangle density and surface area"),
        ],
        default='QUAD_COUNT',
    )
    quadriflow_target_ratio: FloatProperty(
        name="Keep Ratio",
        description="Approximate fraction of the current triangle-equivalent count to keep before converting to quads",
        default=1.0, min=0.001, max=1.0, precision=4,
    )
    quadriflow_density_unit: EnumProperty(
        name="Unit",
        description="Surface-area unit used by QuadriFlow density targeting",
        items=[
            ('M2', "m^2", "Triangles per square meter"),
            ('CM2', "cm^2", "Triangles per square centimeter"),
        ],
        default='M2',
    )
    quadriflow_target_density: FloatProperty(
        name="Density",
        description="Approximate triangle density used to compute the QuadriFlow target automatically",
        default=4.0, min=0.0001, max=1000000.0,
    )
    feature_angle: FloatProperty(
        name="Feature Angle", default=45.0, min=0.0, max=180.0,
        description="Angle threshold to preserve sharp edges in QuadWild"
    )

    # --- Voxel ---
    voxel_size: FloatProperty(
        name="Voxel Size", default=0.1, min=0.001, max=10.0, subtype='DISTANCE', unit='LENGTH',
        description="Physical size of each voxel. Smaller = more detail, heavier mesh"
    )
    voxel_solidify_thickness: FloatProperty(
        name="Solidify Thickness",
        description="Thickness (metres) added downward before Voxel Remesh to close open terrain surfaces and prevent holes",
        default=2.0, min=0.01, max=50.0, subtype='DISTANCE', unit='LENGTH'
    )

    # --- Grid Projection (Shrinkwrap) ---
    grid_resolution: IntProperty(
        name="Grid Resolution", default=500, min=10, max=5000,
        description="Number of subdivisions for the projection grid. Higher = more detail but heavier mesh"
    )
    grid_spawn_offset: FloatProperty(
        name="Spawn Height Offset",
        description="How many metres above the terrain's highest peak the projection grid is spawned. Increase for very mountainous terrain to ensure full coverage",
        default=10.0, min=0.1, max=500.0, subtype='DISTANCE', unit='LENGTH'
    )
    grid_miss_tolerance: FloatProperty(
        name="Miss Tolerance",
        description="Vertices still within this distance of the spawn height after projection are considered 'misses' and deleted. Increase if flat areas are incorrectly removed",
        default=1.0, min=0.01, max=50.0, subtype='DISTANCE', unit='LENGTH'
    )
    grid_safety_margin: FloatProperty(
        name="Safety Margin",
        description="Extra scale factor applied to the grid so its edges always cover the full terrain bounding box (1.02 = 2% larger). Prevents floating-point gaps at borders",
        default=1.02, min=1.0, max=1.5, precision=3
    )

    # ==========================================
    # 4. UV Seams
    # ==========================================
    seam_method: EnumProperty(
        name="Seam Method",
        description="Choose grid cuts or geometry-aware adaptive segmentation",
        items=[
            ('GRID', "Grid", "Trace seams along regular X/Y/Z planes"),
            ('ADAPTIVE', "Adaptive", "Segment face adjacency using geometry-aware costs"),
            ('HYBRID', "Hybrid", "Keep spatial grid regions and refine seams by geometry inside each region"),
        ],
        default='GRID',
    )
    chunk_cols: IntProperty(
        name="Columns (X)",
        description="Number of vertical slices along the X-axis to mathematically cut the mesh and trace UV seams",
        default=2, min=1, max=100
    )
    chunk_rows: IntProperty(
        name="Rows (Y)",
        description="Number of horizontal slices along the Y-axis to mathematically cut the mesh and trace UV seams",
        default=2, min=1, max=100
    )
    chunk_levels: IntProperty(
        name="Levels (Z)",
        description="Number of depth slices along the Z-axis to mathematically cut the mesh and trace UV seams",
        default=1, min=1, max=100
    )
    chunk_timer_interval: FloatProperty(
        name="Timer Interval (s)",
        description="Seconds between each bisect cut in the modal loop. Lower = faster total time but less UI responsiveness on heavy meshes",
        default=0.01, min=0.001, max=1.0, precision=3
    )
    adaptive_seam_preset: EnumProperty(
        name="Preset",
        description="Experimental starting values for common mesh types",
        items=[
            ('BALANCED', "Balanced", "General starting values"),
            ('TERRAIN', "Terrain", "Fewer seams and low fragmentation for open terrain"),
            ('ARCHITECTURE', "Architecture", "Protect planar transitions and architectural edges"),
            ('ORGANIC', "Organic", "Increase curvature response for rounded forms"),
            ('HARD_SURFACE', "Hard Surface", "Strongly preserve sharp changes in surface direction"),
        ],
        default='BALANCED',
        update=_apply_adaptive_seam_preset,
    )
    adaptive_feature_angle: FloatProperty(
        name="Feature Angle",
        description="Angle scale used to score normal changes. This is a cost input, not a hard seam threshold",
        default=60.0, min=1.0, max=179.0, precision=1,
    )
    adaptive_curvature_sensitivity: FloatProperty(
        name="Curvature Sensitivity",
        description="Weight of the edge-normal-change per edge-length proxy in feature scoring",
        default=0.5, min=0.0, max=1.0, precision=2,
    )
    adaptive_concavity_sensitivity: FloatProperty(
        name="Concavity Sensitivity",
        description="Prefer seam candidates along concave turns, based on consistent face winding",
        default=0.35, min=0.0, max=1.0, precision=2,
    )
    adaptive_narrowness_sensitivity: FloatProperty(
        name="Narrowness Sensitivity",
        description="Prefer seam candidates at edges that are short relative to their adjacent face scale",
        default=0.25, min=0.0, max=1.0, precision=2,
    )
    adaptive_island_count_preference: IntProperty(
        name="Island Count Preference",
        description="Preferred number of connected face charts. Existing boundaries can force a higher count",
        default=8, min=1, max=128,
    )
    adaptive_minimum_island_area: FloatProperty(
        name="Minimum Island Area (%)",
        description="Merge connected charts smaller than this percentage of total mesh surface area",
        default=0.25, min=0.0, max=25.0, precision=2,
    )
    adaptive_seam_length_weight: FloatProperty(
        name="Seam Length Weight",
        description="Prefer shorter physical cuts when the chart count is held constant",
        default=0.55, min=0.0, max=2.0, precision=2,
    )
    adaptive_feature_preservation_weight: FloatProperty(
        name="Feature Preservation Weight",
        description="Prefer chart boundaries at stronger geometric features",
        default=2.0, min=0.0, max=4.0, precision=2,
    )
    adaptive_preserve_existing_seams: BoolProperty(
        name="Preserve Existing Seams",
        description="Keep existing seam edges as fixed chart boundaries",
        default=True,
    )
    adaptive_distortion_threshold: FloatProperty(
        name="Distortion Threshold",
        description="Stop candidate comparison when average normalized UV stretch reaches this value",
        default=0.25, min=0.0, max=5.0, precision=3,
    )
    adaptive_max_iterations: IntProperty(
        name="Maximum Iterations",
        description="Maximum distinct island-count candidates tested by Generate Seams and Unwrap",
        default=3, min=1, max=5,
    )
    adaptive_max_processing_time: FloatProperty(
        name="Maximum Processing Time (s)",
        description="Stop before starting another candidate when the time limit is reached",
        default=30.0, min=1.0, max=600.0, precision=1, subtype='TIME',
    )
    hybrid_grid_cols: IntProperty(
        name="Grid Cells X",
        description="Number of spatial regions along world X; Hybrid marks existing mesh edges at region transitions",
        default=2, min=1, max=100,
    )
    hybrid_grid_rows: IntProperty(
        name="Grid Cells Y",
        description="Number of spatial regions along world Y; Hybrid marks existing mesh edges at region transitions",
        default=2, min=1, max=100,
    )
    hybrid_grid_levels: IntProperty(
        name="Grid Cells Z",
        description="Number of spatial regions along world Z; Hybrid marks existing mesh edges at region transitions",
        default=1, min=1, max=100,
    )
    hybrid_boundary_shift: FloatProperty(
        name="Boundary Shift",
        description="Maximum grid-cell fraction used to test small boundary moves during seam-and-unwrap search",
        default=0.25, min=0.0, max=0.45, precision=2,
    )
    adaptive_last_summary: StringProperty(
        name="Last Adaptive Result", default="", options={'HIDDEN'},
    )
    adaptive_last_metrics_json: StringProperty(
        name="Adaptive Metrics JSON", default="", options={'HIDDEN'}, maxlen=32767,
    )
    adaptive_last_object: PointerProperty(
        name="Last Adaptive Mesh", type=bpy.types.Object, options={'HIDDEN'},
    )

    # ==========================================
    # 5 & 6. UV Mapping & Packing
    # ==========================================
    uv_method: EnumProperty(
        name="Method",
        description="Mathematical approach used to flatten the 3D mesh into 2D space",
        items=[
            ('ANGLE_BASED', "Angle Based", "Minimises angular distortion. Best for organic shapes, mountains, and natural terrain"),
            ('CONFORMAL',   "Conformal",   "Preserves original edge lengths and proportions. Best for architecture and hard-surface models"),
        ],
        default='ANGLE_BASED'
    )
    uv_margin: FloatProperty(
        name="Unwrap Margin",
        description="Initial microscopic spacing generated between UV islands during the flattening process to prevent texture bleeding",
        default=0.001, min=0.0, max=1.0, precision=4
    )
    pack_margin: FloatProperty(
        name="Pack Margin",
        description="Safety gap between packed islands in the final UV space. Crucial to avoid mip-map bleeding in game engines",
        default=0.005, min=0.0, max=1.0, precision=4
    )

    # ==========================================
    # 7. Detail Baking
    # ==========================================
    bake_resolution: EnumProperty(
        name="Resolution",
        description="Resolution of the output baked textures (Normals, Albedo, etc.)",
        items=[
            ('1024', "1K (1024x1024)",  "Fastest bake, low detail"),
            ('2048', "2K (2048x2048)",  "Good balance for medium assets"),
            ('4096', "4K (4096x4096)",  "Industry standard for high quality"),
            ('8192', "8K (8192x8192)",  "Maximum fidelity for massive terrains (Requires high VRAM)"),
        ],
        default='4096'
    )
    use_mikktspace: BoolProperty(
        name="MikkTSpace Normal Basis",
        description="Computes tangent space using the industry standard MikkTSpace. Leave this ON to guarantee correct shading in Unreal Engine and Unity",
        default=True
    )

    # UV Pack and QuadWild settings live in their own PropertyGroups
    # (UAVUVPackProperties in op_uv.py, UAVQuadWildProperties below).

    # -- Placeholder to avoid blank class body -----------------
    # (bpy.props are defined above; this comment keeps the block valid)



class UAVQuadWildProperties(PropertyGroup):

    # -- General ----------------------------------------------
    enable_preprocess: BoolProperty(
        name="Preprocess",
        description="Decimate, triangulate and fix common geometry issues before field computation",
        default=True,
    )
    enable_smoothing: BoolProperty(
        name="Smoothing",
        description="Apply Laplacian smoothing after quadrangulation",
        default=True,
    )
    enable_sharp: BoolProperty(
        name="Sharp Detection",
        description="Detect sharp features from angle threshold, seams, boundaries and material/face-set changes",
        default=True,
    )
    sharp_angle: FloatProperty(
        name="Angle Threshold",
        description="Dihedral angle above which an edge is considered sharp",
        min=0.0, soft_min=0.1, max=180.0, soft_max=179.9,
        default=35.0, precision=1, step=10, subtype='UNSIGNED',
    )

    # -- Symmetry ---------------------------------------------
    symmetry_x: BoolProperty(name="X", description="Enable symmetry on the X axis", default=False)
    symmetry_y: BoolProperty(name="Y", description="Enable symmetry on the Y axis", default=False)
    symmetry_z: BoolProperty(name="Z", description="Enable symmetry on the Z axis", default=False)

    # -- Cache / Debug -----------------------------------------
    use_cache: BoolProperty(
        name="Use Cache",
        description="Skip remeshAndField+trace and reuse intermediate files on disk. "
                    "Must have run the full pipeline at least once first",
        default=False,
    )
    debug: BoolProperty(
        name="Debug Mode",
        description="Import intermediate OBJ files as hidden objects for inspection",
        default=False,
    )

    # -- Quad density -----------------------------------------
    target_mode: EnumProperty(
        name="Target Mode",
        description="How the approximate QuadWild density target is defined",
        items=[
            ('RATIO', "Ratio", "Keep an approximate percentage of the current triangle-equivalent count"),
            ('DENSITY', "Density", "Compute an approximate target from triangle density and surface area"),
            ('TRIANGLE_COUNT', "Triangle Count", "Use an explicit approximate triangle-equivalent target"),
            ('VERTEX_COUNT', "Vertex Count", "Use an explicit approximate vertex target"),
        ],
        default='RATIO',
    )
    density_unit: EnumProperty(
        name="Unit",
        description="Surface-area unit used by Density target mode",
        items=[
            ('M2', "m^2", "Triangles per square meter"),
            ('CM2', "cm^2", "Triangles per square centimeter"),
        ],
        default='M2',
    )
    target_density: FloatProperty(
        name="Density",
        description="Approximate target triangle density used to compute QuadWild scale",
        default=4.0, min=0.0001, max=1000000.0,
    )
    target_ratio: FloatProperty(
        name="Keep Ratio",
        description="Approximate fraction of the current triangle-equivalent count to keep",
        default=1.0, min=0.001, max=1.0, precision=4,
    )
    target_vertex_count: IntProperty(
        name="Target Vertices",
        description="Approximate final vertex target. QuadWild maps this to a scale factor internally",
        default=10000, min=4, max=10000000,
    )
    target_triangle_count: IntProperty(
        name="Target Triangles",
        description="Approximate final triangle-equivalent target. QuadWild maps this to a scale factor internally",
        default=50000, min=4, max=10000000,
    )
    scale_fact: FloatProperty(
        name="Scale Factor",
        description="Values >1 produce larger quads; <1 preserves more detail",
        min=0.01, max=10.0, default=1.0, subtype='FACTOR',
    )
    fixed_chart_clusters: IntProperty(
        name="Fixed Chart Clusters",
        description="Fix the number of chart clusters (0 = automatic)",
        min=0, default=0,
    )

    # -- ILP solver -------------------------------------------
    alpha: FloatProperty(
        name="Alpha",
        description="Blends between isometry (alpha) and regularity (1-alpha)",
        default=0.005, min=0.0, max=0.999, precision=3, step=0.5, subtype='FACTOR',
    )
    ilp_method: EnumProperty(
        name="ILP Method",
        description="Integer Linear Programming solver variant",
        items=[
            ('LEASTSQUARES', "Least Squares", "Use least-squares ILP", 1),
            ('ABS',          "Absolute",      "Use absolute ILP",       2),
        ],
        default='LEASTSQUARES',
    )
    time_limit: IntProperty(
        name="Time Limit (s)",
        description="Maximum solver time in seconds",
        default=200, min=1,
    )
    gap_limit: FloatProperty(
        name="Gap Limit",
        description="Solver stops when optimality gap reaches this value",
        default=0.0, min=0.0,
    )
    minimum_gap: FloatProperty(
        name="Minimum Gap",
        description="Solver must reach at least this gap before early stopping",
        default=0.4, min=0.0,
    )

    # -- Solver flags -----------------------------------------
    isometry: BoolProperty(
        name="Isometry", description="Enable isometry term", default=True)
    regularity_quads: BoolProperty(
        name="Regularity Quads", description="Enable regularity for quadrilaterals", default=True)
    regularity_non_quads: BoolProperty(
        name="Regularity Non-Quads", description="Enable regularity for non-quadrilaterals", default=True)
    regularity_non_quads_weight: FloatProperty(
        name="Non-Quad Regularity Weight",
        description="Weight applied to the non-quad regularity term",
        default=0.9, min=0.0, max=1.0,
    )
    align_singularities: BoolProperty(
        name="Align Singularities", description="Enable singularity alignment", default=True)
    align_singularities_weight: FloatProperty(
        name="Singularity Alignment Weight",
        description="Weight for the singularity alignment term",
        default=0.1, min=0.0, max=1.0,
    )
    repeat_losing_iters: BoolProperty(
        name="Repeat Losing Iters",
        description="Repeat iterations when constraints are lost", default=True)
    repeat_losing_quads: BoolProperty(
        name="Repeat Losing Quads",
        description="Retry when quad regularity constraints are lost",
        default=False,
    )
    repeat_losing_non_quads: BoolProperty(
        name="Repeat Losing Non-Quads",
        description="Retry when non-quad regularity constraints are lost",
        default=False,
    )
    repeat_losing_align: BoolProperty(
        name="Repeat Losing Align",
        description="Retry when singularity alignment constraints are lost",
        default=True,
    )
    hard_parity: BoolProperty(
        name="Hard Parity Constraint", description="Enforce hard parity constraint", default=True)

    # -- Flow / Satsuma configs --------------------------------
    flow_config: EnumProperty(
        name="Flow Config",
        description="Preset used for the flow field stage of QuadWild",
        items=[
            ("SIMPLE", "Simple", "flow_virtual_simple.json", 1),
            ("HALF",   "Half",   "flow_virtual_half.json",   2),
        ],
        default="SIMPLE",
    )
    satsuma_config: EnumProperty(
        name="Satsuma Config",
        description="Clustering algorithm for Satsuma solver",
        items=[
            ("DEFAULT",    "Default",          "Default clustering algorithm"),
            ("MST",        "Approx-MST",       "Approximate Minimum Spanning Tree"),
            ("ROUND2EVEN", "Approx-Round2Even", "Round-to-Even approximation"),
            ("SYMMDC",     "Approx-Symmdc",    "Symmetric decomposition"),
            ("EDGETHRU",   "Edge Through",     "Edge-through clustering"),
            ("LEMON",      "Lemon",            "Lemon algorithm"),
            ("NODETHRU",   "Node Through",     "Node-through clustering"),
        ],
        default="DEFAULT",
    )

    # -- Solver callback schedule (8 checkpoints) --------------------
    callback_time_limit: FloatVectorProperty(
        name="Callback Time Limit",
        description="8 time checkpoints (seconds) at which the solver re-evaluates the gap",
        size=8,
        default=[3.0, 5.0, 10.0, 20.0, 30.0, 60.0, 90.0, 120.0],
    )
    callback_gap_limit: FloatVectorProperty(
        name="Callback Gap Limit",
        description="Gap thresholds corresponding to each time checkpoint",
        size=8, precision=3,
        default=[0.005, 0.02, 0.05, 0.10, 0.15, 0.20, 0.25, 0.3],
    )


class UAVAutoRemesherProperties(PropertyGroup):
    """Controls and last-run measurements for the official AutoRemesher CLI."""

    target_mode: EnumProperty(
        name="Target Mode",
        description="Convert a quad count, source ratio or real surface density to the native target",
        items=[
            ('QUAD_COUNT', "Quad Count", "Set the native target quad count"),
            ('RATIO', "Ratio", "Convert a fraction of the source triangle-equivalent count to quads"),
            ('DENSITY', "Density", "Compute quads from world surface area in square metres"),
        ],
        default='QUAD_COUNT',
    )
    target_quad_count: IntProperty(
        name="Target Quads",
        description="Native AutoRemesher quad target. The actual count can differ from this target",
        default=50000, min=4, max=1000000,
    )
    target_ratio: FloatProperty(
        name="Keep Ratio",
        description="Approximate fraction of source triangle-equivalent count, converted to quads",
        default=0.25, min=0.001, max=1.0, precision=3,
    )
    target_density: FloatProperty(
        name="Density",
        description="Desired quads per square metre of evaluated world-space surface",
        default=100.0, min=0.0001, max=1000000.0, precision=3,
    )
    target_tolerance_percent: FloatProperty(
        name="Target Tolerance (%)",
        description="Warn when the final quad count differs from the target by more than this percentage",
        default=5.0, min=0.0, max=100.0, precision=1,
    )
    edge_scaling: FloatProperty(
        name="Edge Scaling",
        description="Native AutoRemesher edge scaling factor (1 to 4)",
        default=1.0, min=1.0, max=4.0, precision=2,
    )
    sharp_edge_degrees: FloatProperty(
        name="Sharp Edge Angle",
        description="Native dihedral angle threshold for sharp features (30 to 180 degrees)",
        default=90.0, min=30.0, max=180.0, precision=1,
    )
    smooth_normal_degrees: FloatProperty(
        name="Smooth Normal Angle",
        description="Native normal smoothing angle (0 to 180 degrees)",
        default=0.0, min=0.0, max=180.0, precision=1,
    )
    adaptive_density: FloatProperty(
        name="Adaptive Density",
        description="Native adaptivity value (0 to 1). Higher values allow more local quad-size variation",
        default=1.0, min=0.0, max=1.0, precision=2, subtype='FACTOR',
    )
    anisotropy: FloatProperty(
        name="Anisotropy",
        description="Native anisotropy value (0 to 1)",
        default=1.0, min=0.0, max=1.0, precision=2, subtype='FACTOR',
    )
    max_processing_seconds: IntProperty(
        name="Maximum Time (s)",
        description="MeshForge process timeout. The external process is stopped when this time expires",
        default=600, min=1, max=7200,
    )

    last_run_ok: BoolProperty(name="Last Run OK", default=False, options={'HIDDEN'})
    last_run_state: EnumProperty(
        name="AutoRemesher Job State",
        items=[
            ('IDLE', "Idle", "No AutoRemesher job is active"),
            ('RUNNING', "Running", "AutoRemesher is exporting or processing a mesh"),
            ('SUCCEEDED', "Succeeded", "The last AutoRemesher job completed"),
            ('FAILED', "Failed", "The last AutoRemesher job failed"),
            ('CANCELLED', "Cancelled", "The last AutoRemesher job was cancelled"),
        ],
        default='IDLE',
        options={'HIDDEN'},
    )
    last_object_name: StringProperty(name="Last Object", default="", options={'HIDDEN'})
    last_message: StringProperty(name="Last Message", default="", options={'HIDDEN'})
    last_log_path: StringProperty(name="Last Log", default="", subtype='FILE_PATH', options={'HIDDEN'})
    last_cli_report: StringProperty(name="CLI Report", default="", options={'HIDDEN'})
    last_metrics_json: StringProperty(name="Metrics JSON", default="", maxlen=65535, options={'HIDDEN'})
    last_processing_seconds: FloatProperty(name="Last Processing Time", default=0.0, min=0.0, options={'HIDDEN'})
    last_vertex_count: IntProperty(name="Last Vertices", default=0, min=0, options={'HIDDEN'})
    last_edge_count: IntProperty(name="Last Edges", default=0, min=0, options={'HIDDEN'})
    last_face_count: IntProperty(name="Last Faces", default=0, min=0, options={'HIDDEN'})
    last_quad_count: IntProperty(name="Last Quads", default=0, min=0, options={'HIDDEN'})
    last_triangle_count: IntProperty(name="Last Triangles", default=0, min=0, options={'HIDDEN'})
    last_ngon_count: IntProperty(name="Last N-gons", default=0, min=0, options={'HIDDEN'})
    last_quad_percent: FloatProperty(name="Last Quad Percent", default=0.0, min=0.0, max=100.0, options={'HIDDEN'})
    last_area_m2: FloatProperty(name="Last Area", default=0.0, min=0.0, options={'HIDDEN'})
    last_density: FloatProperty(name="Last Density", default=0.0, min=0.0, options={'HIDDEN'})
    last_non_manifold_edges: IntProperty(name="Last Non-manifold", default=0, min=0, options={'HIDDEN'})
    last_degenerate_faces: IntProperty(name="Last Degenerate", default=0, min=0, options={'HIDDEN'})
    last_component_count: IntProperty(name="Last Components", default=0, min=0, options={'HIDDEN'})
    last_target_error_percent: FloatProperty(name="Last Target Error", default=0.0, min=0.0, options={'HIDDEN'})


class UAVAdaptiveRetopologyProperties(PropertyGroup):
    """Controls, progress, and retained candidates for adaptive retopology."""

    engine: EnumProperty(
        name="Engine",
        description="Choose a registered engine or use a readiness-based recommendation",
        items=[
            ('AUTO', "Recommend", "Choose an available engine from topology readiness and mesh size"),
            ('AUTOREMESHER', "AutoRemesher", "Use the bundled or configured CLI runtime"),
            ('QUADRIFLOW', "QuadriFlow", "Use Blender's native QuadriFlow remesher"),
            ('QUADWILD', "QuadWild", "Use the bundled feature-aware QuadWild engine"),
        ],
        default='AUTO',
    )
    budget_mode: EnumProperty(
        name="Budget Mode",
        description="Select a bounded attempt schedule and ranking weights",
        items=[
            ('STRICT_BUDGET', "Strict Budget", "Run one candidate at the exact target"),
            ('ADAPTIVE_BUDGET', "Adaptive Budget", "Try the exact target and bounded lower targets"),
            ('QUALITY_FIRST', "Quality First", "Try higher targets within the requested tolerance, then compare candidates"),
            ('PERFORMANCE_FIRST', "Performance First", "Prefer lower targets within tolerance and shorter processing time"),
        ],
        default='ADAPTIVE_BUDGET',
    )
    target_quads: IntProperty(
        name="Target Quads",
        description="Common target passed only through parameters supported by the selected engine",
        default=5000,
        min=4,
        max=1000000,
    )
    target_tolerance_percent: FloatProperty(
        name="Target Tolerance (%)",
        description="Maximum target variation used to build candidates for non-strict modes",
        default=10.0,
        min=0.0,
        max=50.0,
        precision=1,
    )
    max_attempts: IntProperty(
        name="Maximum Attempts",
        description="Maximum candidate runs; strict budget always runs once",
        default=2,
        min=1,
        max=5,
    )
    time_budget_seconds: IntProperty(
        name="Time Budget (s)",
        description="Do not start another attempt after this elapsed time; synchronous native calls finish before the controller can check the budget",
        default=1200,
        min=1,
        max=7200,
    )
    last_state: EnumProperty(
        name="Controller State",
        items=[
            ('IDLE', "Idle", "No adaptive retopology job is active"),
            ('RUNNING', "Running", "The controller is preparing or comparing candidates"),
            ('SUCCEEDED', "Succeeded", "At least one valid candidate was selected"),
            ('PARTIAL', "Partial", "The job stopped with a valid candidate before all attempts completed"),
            ('FAILED', "Failed", "No valid candidate was produced"),
            ('CANCELLED', "Cancelled", "The controller was cancelled; valid candidates remain available"),
        ],
        default='IDLE',
    )
    last_summary: StringProperty(name="Last Result", default="", maxlen=2048)
    last_report_json: StringProperty(name="Last Report JSON", default="", maxlen=0, options={'HIDDEN'})
    last_best_object: PointerProperty(name="Best Candidate", type=Object)
    last_candidate_collection: PointerProperty(name="Candidate Collection", type=Collection)
    last_job_id: StringProperty(name="Last Job ID", default="", options={'HIDDEN'})


class UAVAutoRemesherPreferences(AddonPreferences):
    bl_idname = __package__.split(".", 1)[0]

    executable_path: StringProperty(
        name="AutoRemesher Executable",
        description="Optional path to an external official AutoRemesher executable. Empty uses the local versioned runtime",
        subtype='FILE_PATH',
        default="",
    )

    def draw(self, context):
        layout = self.layout
        layout.label(text="AutoRemesher Runtime", icon='PLUGIN')
        layout.prop(self, "executable_path")
        layout.label(
            text="An empty path detects third_party/autoremesher/runtime automatically.",
            icon='INFO',
        )


class UAVUVStandardMethodsProperties(PropertyGroup):
    """Properties for the native Blender UV tools exposed by the addon."""

    unwrap_method: EnumProperty(
        name="Method",
        description="Native Blender UV tool to execute",
        items=[
            ('SMART', "Smart UV Project", "Automatic seam placement based on angle"),
            ('ANGLE_BASED', "Angle Based", "ABF++ unwrap that favors low angular distortion"),
            ('CONFORMAL', "Conformal", "LSCM unwrap that preserves local proportions"),
            ('MINIMUM_STRETCH', "Minimum Stretch", "Relax an unwrap to minimize distortion"),
        ],
        default='SMART',
    )

    smart_uv_angle_limit: FloatProperty(
        name="Angle Limit",
        description="Angle threshold used by Smart UV Project",
        default=66.0, min=1.0, max=180.0, precision=1,
    )
    smart_uv_island_margin: FloatProperty(
        name="Island Margin",
        description="Gap created between islands by Smart UV Project",
        default=0.0, min=0.0, max=1.0, precision=4,
    )
    smart_uv_area_weight: FloatProperty(
        name="Area Weight",
        description="Area weighting used by Smart UV Project when clustering faces",
        default=0.0, min=0.0, max=1.0, precision=2,
    )

    unwrap_fill_holes: BoolProperty(
        name="Fill Holes",
        description="Fill holes while running unwrap/minimum stretch",
        default=True,
    )
    unwrap_correct_aspect: BoolProperty(
        name="Correct Aspect",
        description="Correct for image aspect ratio during unwrap",
        default=True,
    )
    unwrap_use_subsurf: BoolProperty(
        name="Use Subsurf Data",
        description="Use subdivision data while unwrapping",
        default=False,
    )
    unwrap_margin: FloatProperty(
        name="Margin",
        description="Island margin used by Angle Based and Conformal unwrap",
        default=0.001, min=0.0, max=1.0, precision=4,
    )

    min_stretch_iterations: IntProperty(
        name="Iterations",
        description="Iterations used by Blender's Minimum Stretch solver",
        default=10, min=1, max=1000,
    )
    min_stretch_blend: FloatProperty(
        name="Blend",
        description="Blend between the current layout and the relaxed result",
        default=0.0, min=0.0, max=1.0, precision=2,
    )

    density_mode: EnumProperty(
        name="Density Mode",
        description="How the texel density target is computed",
        items=[
            ('UNIFORM', "Uniform", "Match density across all islands"),
            ('ADAPTIVE', "Adaptive", "Give larger islands slightly more density"),
            ('MANUAL', "Manual", "Use an explicit pixels-per-meter target"),
        ],
        default='UNIFORM',
    )
    target_density: FloatProperty(
        name="Target Density (px/m)",
        description="Pixels per meter used by the manual texel density mode",
        default=512.0, min=1.0, max=16384.0,
    )
    density_bake_resolution: IntProperty(
        name="Reference Resolution",
        description="Texture resolution used to interpret the manual density target",
        default=4096, min=64, max=8192,
    )

    last_method_used: StringProperty(
        name="Last Method",
        description="Last native unwrap method executed by the addon",
        default="",
    )
    last_islands: IntProperty(
        name="Islands",
        description="Number of UV islands measured in the last analysis run",
        default=0,
    )
    last_stretch: FloatProperty(
        name="Stretch",
        description="Average UV stretch measured in the last analysis run",
        default=0.0, precision=3,
    )
    last_coverage: FloatProperty(
        name="Coverage",
        description="Atlas coverage percentage measured in the last analysis run",
        default=0.0, precision=1,
    )
    last_time: FloatProperty(
        name="Time",
        description="Execution time of the last unwrap-related operation",
        default=0.0, precision=2,
    )
    last_flipped: IntProperty(
        name="Flipped",
        description="Number of flipped UV faces detected in the last analysis run",
        default=0,
    )
    last_oob: IntProperty(
        name="OOB",
        description="Number of faces found outside the 0-1 UV range in the last analysis run",
        default=0,
    )
    last_avg_density: FloatProperty(
        name="Avg Density",
        description="Average texel density from the last analysis run",
        default=0.0, precision=4,
    )
    last_min_density: FloatProperty(
        name="Min Density",
        description="Lowest texel density from the last analysis run",
        default=0.0, precision=4,
    )
    last_max_density: FloatProperty(
        name="Max Density",
        description="Highest texel density from the last analysis run",
        default=0.0, precision=4,
    )



class UAVUVPackProperties(PropertyGroup):
    """All UV packing parameters. Registered as Scene.uav_uvpack_props."""

    pack_engine: EnumProperty(
        name="Engine",
        description="Which packing backend to use",
        items=UV_PACK_ENGINE_ITEMS,
        default='AUTO',
    )
    quality_preset: EnumProperty(
        name="Quality Preset",
        description="Set practical iteration, time, rotation, and mask-resolution defaults",
        items=[
            ('FAST', "Fast", "Short search with coarse pixel masks"),
            ('BALANCED', "Balanced", "Moderate search settings for typical assets"),
            ('HIGH_QUALITY', "High Quality", "Longer search with finer masks and more rotations"),
        ],
        default='BALANCED',
        update=_apply_uv_pack_quality_preset,
    )
    packing_backend: EnumProperty(
        name="Native Backend",
        description="Use CUDA for Pixel Perfect candidate checks when a compatible device and optional backend are available",
        items=[
            ('AUTO', "Auto", "Use CUDA only for large Pixel Perfect jobs; otherwise use CPU"),
            ('CPU', "CPU", "Use the native CPU backend"),
            ('CUDA', "CUDA", "Request the optional CUDA backend with automatic CPU fallback"),
        ],
        default='AUTO',
    )
    cuda_min_islands: IntProperty(
        name="CUDA Island Threshold",
        description="Auto backend uses CUDA only when at least this many islands are present",
        default=256, min=16, max=1000000,
    )
    cuda_min_resolution: IntProperty(
        name="CUDA Mask Threshold",
        description="Auto backend uses CUDA only at or above this pixel mask resolution",
        default=128, min=32, max=1024,
    )
    uvpm_engine_path: StringProperty(
        name="UVPackmaster Path",
        description=(
            "Optional UVPackmaster install root or direct engine3 path. "
            "If empty, the addon auto-detects the installation from registry or the default Program Files path"
        ),
        default="",
        subtype='DIR_PATH',
    )
    native_shape_method: EnumProperty(
        name="Shape Method",
        description="Island shape used by Blender's native packer",
        items=[
            ('CONCAVE', "Concave",      "Best fit using concave outlines"),
            ('CONVEX',  "Convex",       "Fit using convex hulls"),
            ('AABB',    "Bounding Box", "Fast axis-aligned bounding boxes"),
        ],
        default='CONCAVE',
    )
    native_merge_overlap: BoolProperty(
        name="Merge Overlap",
        description="Treat overlapping islands as a single unit before packing",
        default=False,
    )
    lock_overlapping_enable: BoolProperty(
        name="Lock Overlapping",
        description="Forward overlapping-island lock mode to UVPackmaster addon",
        default=False,
    )
    lock_overlapping_mode: EnumProperty(
        name="Lock Overlapping Mode",
        description="UVPackmaster overlapping-island lock mode",
        items=[
            ('0', "Any Part", "Lock islands when any UV area overlaps"),
            ('1', "Exact", "Lock exactly overlapping islands"),
            ('2', "UV Island", "Use UV island based overlap locking"),
        ],
        default='0',
    )
    uvp3_packing_method: StringProperty(
        name="UVPM3 Mode",
        description="UVPackmaster 3 mode_id used for versions before the 3.4 option-set API",
        default="pack.single_tile",
    )

    packing_method: EnumProperty(
        name="Algorithm",
        description="Base rectangle-packing algorithm",
        items=[
            ('MAXRECTS', "MaxRects",
             "Maximum Rectangles: tracks all free regions and picks the best fit. "
             "Generally achieves the highest packing density"),
            ('SKYLINE',  "Skyline",
             "Skyline Bottom-Left: fast heuristic that maintains a horizon line. "
             "Good results with lower overhead"),
            ('PIXEL',    "Pixel Perfect",
             "Rasterized island packing with pixel-accurate overlap tests"),
            ('HORIZON',  "Horizon Best Fit",
             "Mask-based horizon search that scores candidate placements to minimize final atlas height. "
             "Best choice when you want the packer to occupy as much UV space as possible"),
        ],
        default='MAXRECTS',
    )
    maxrects_heuristic: EnumProperty(
        name="Heuristic",
        description="Scoring function used by MaxRects to choose a free rectangle",
        items=[
            ('BSSF', "Best Short Side",  "Minimizes the shorter leftover side - usually the best default"),
            ('BLSF', "Best Long Side",   "Minimises the longer leftover side"),
            ('BAF',  "Best Area Fit",    "Minimises wasted area in the chosen free rectangle"),
            ('BL',   "Bottom-Left",      "Lowest then leftmost position"),
            ('CP',   "Contact Point",    "Maximises contact perimeter with borders and islands"),
        ],
        default='BSSF',
    )
    optimizer: EnumProperty(
        name="Optimizer",
        description="Search strategy for island order and rotation",
        items=[
            ('ITERATIVE', "Iterative",
             "Systematic search through sort strategies and random variations. Fast"),
            ('SA',        "Simulated Annealing",
             "Physics-inspired optimizer that escapes local optima. "
             "Slower but often finds better solutions"),
            ('NONE',      "None",
             "No optimization - area-descending order, no rotation. Fastest"),
        ],
        default='ITERATIVE',
    )
    precision: IntProperty(
        name="Precision",
        description="Maximum number of optimisation iterations",
        default=500, min=1, max=10000,
    )
    margin: FloatProperty(
        name="Margin (UV)",
        description="Gap between UV islands in UV space to prevent texture bleeding",
        default=0.003, min=0.0, max=0.1, precision=4, step=0.01,
    )
    rotation_enable: BoolProperty(
        name="Allow Rotation",
        description="Allow islands to be rotated for a better fit",
        default=True,
    )
    rotation_step: EnumProperty(
        name="Rotation Step",
        description="Angle increment tested during rotation search",
        items=[
            ('90', "90 deg", "Test 0 and 90 degrees only - fastest"),
            ('45', "45 deg", "Test every 45 degrees"),
            ('30', "30 deg", "Test every 30 degrees"),
            ('15', "15 deg", "Test every 15 degrees - slowest"),
        ],
        default='45',
    )
    scale_mode: EnumProperty(
        name="Scale Mode",
        description="How to scale islands after packing",
        items=[
            ('MAX_SCALE', "Max Scale",
             "Scale up to fill the entire UV 0-1 space. Maximizes texel density"),
            ('LOCKED',    "Locked",
             "Keep the relative scale from packing; do not enlarge"),
            ('CUSTOM',    "Custom",
             "Apply a user-defined scale factor after packing"),
        ],
        default='MAX_SCALE',
    )
    custom_scale: FloatProperty(
        name="Custom Scale",
        description="Manual scale factor applied after packing (Scale Mode = Custom)",
        default=1.0, min=0.01, max=10.0, precision=3,
    )
    density_weight: FloatProperty(
        name="Density Weight",
        description="Blend between the current UV scale and a texel-density-aware island scale",
        default=0.0, min=0.0, max=1.0, precision=2,
    )
    pixel_margin_enable: BoolProperty(
        name="Pixel Margin",
        description="Define margin in pixels instead of UV units",
        default=False,
    )
    pixel_margin: IntProperty(
        name="Margin (px)",
        description="Gap between islands in pixels",
        default=5, min=0, max=64,
    )
    texture_size: IntProperty(
        name="Texture Size",
        description="Target texture resolution used to convert pixel margin to UV units",
        default=1024, min=64, max=8192,
    )
    pixel_resolution: IntProperty(
        name="Pixel Resolution",
        description="Resolution of the pixel-accurate raster mask used by the Pixel Perfect solver",
        default=128, min=32, max=256,
    )
    search_time: FloatProperty(
        name="Search Time (s)",
        description=(
            "Maximum wall-clock time for the optimiser. 0 = no limit for C++; "
            "UVPackmaster addon direct calls use a safe 10s heuristic timeout"
        ),
        default=15.0, min=0.0, max=120.0, precision=1,
    )
    advanced_heuristic: BoolProperty(
        name="Advanced Heuristic",
        description="Enable UVPackmaster heuristic search and the C++ per-island rotation refinement pass",
        default=True,
    )
    sa_initial_temp: FloatProperty(
        name="Initial Temperature",
        description="Starting temperature for Simulated Annealing",
        default=1.0, min=0.01, max=10.0, precision=2,
    )
    sa_cooling_rate: FloatProperty(
        name="Cooling Rate",
        description="Temperature multiplier per step (0.9-0.999)",
        default=0.997, min=0.9, max=0.9999, precision=4,
    )
    last_occupancy: FloatProperty(
        name="Last Occupancy",
        description="Occupancy reached by the last completed packing run",
        default=0.0, precision=2,
    )
    last_iterations: IntProperty(
        name="Last Iterations",
        description="Number of iterations executed in the last completed packing run",
        default=0,
    )
    last_time: FloatProperty(
        name="Last Time",
        description="Execution time of the last completed packing run",
        default=0.0, precision=2,
    )
    last_method: StringProperty(
        name="Last Method",
        description="Packing method or backend used in the last completed run",
        default="",
    )
    run_counter: IntProperty(
        name="Run Counter",
        description="How many packing runs have been executed in this session",
        default=0,
    )
    best_ever_occupancy: FloatProperty(
        name="Best Ever Occupancy",
        description="Best UV occupancy achieved across all packing runs.",
        default=0.0, precision=4,
    )


class UAVBakeProperties(PropertyGroup):
    """All baking parameters. Registered as Scene.uav_bake_props."""

    # -- Source / target objects ---------------------------------
    highpoly_object: PointerProperty(
        name="High-Poly Source",
        description="The dense source mesh to project detail FROM. "
                    "Select the low-poly object as active before baking",
        type=bpy.types.Object,
        poll=lambda self, obj: obj.type == 'MESH',
    )

    # -- Bake type -----------------------------------------------
    bake_type: EnumProperty(
        name="Bake Type",
        description="Which map to bake",
        items=[
            ('ALBEDO', "Albedo",
             "Diffuse colour only (no lighting). "
             "Saved with suffix _albedo"),
            ('AO',     "Ambient Occlusion",
             "Occlusion pass. Saved with suffix _ao"),
            ('NORMAL', "Normal",
             "Tangent-space normal map. Saved with suffix _normal"),
            ('ROUGHNESS', "Roughness",
             "Surface roughness. Saved with suffix _roughness"),
            ('METALLIC', "Metallic",
             "Metallic / metalness mask. Saved with suffix _metallic"),
            ('EMISSION', "Emission",
             "Emission colour. Saved with suffix _emission"),
            ('PBR', "PBR Set",
             "Bake a full PBR texture set and wire the maps into the low-poly materials"),
        ],
        default='NORMAL',
    )
    pbr_use_albedo: BoolProperty(
        name="Albedo",
        description="Bake the base colour map in PBR mode",
        default=True,
    )
    pbr_use_ao: BoolProperty(
        name="AO",
        description="Bake ambient occlusion in PBR mode",
        default=True,
    )
    pbr_use_normal: BoolProperty(
        name="Normal",
        description="Bake the normal map in PBR mode",
        default=True,
    )
    pbr_use_roughness: BoolProperty(
        name="Roughness",
        description="Bake roughness in PBR mode",
        default=True,
    )
    pbr_use_metallic: BoolProperty(
        name="Metallic",
        description="Bake metallic / metalness in PBR mode",
        default=False,
    )
    pbr_use_emission: BoolProperty(
        name="Emission",
        description="Bake emission colour in PBR mode",
        default=False,
    )

    # -- Output --------------------------------------------------
    texture_name: StringProperty(
        name="Texture Name",
        description="Base name for the baked texture. "
                    "The appropriate suffix is appended automatically",
        default="",
    )
    texture_size: EnumProperty(
        name="Texture Size",
        description="Resolution of the output texture",
        items=[
            ('512',  "512 x 512",   "Low resolution - fast bake"),
            ('1024', "1K (1024)",   "Medium resolution"),
            ('2048', "2K (2048)",   "High resolution - recommended"),
            ('4096', "4K (4096)",   "Ultra - requires more VRAM and time"),
        ],
        default='2048',
    )
    output_dir: StringProperty(
        name="Output Folder",
        description="Where to save the PNG. Leave empty to save next to the .blend file",
        default="",
        subtype='DIR_PATH',
    )

    # -- Bake quality --------------------------------------------
    samples: IntProperty(
        name="Samples",
        description="Cycles samples used during baking. "
                    "Higher = less noise (AO). Normal/Albedo only need 1-4",
        default=16, min=1, max=1024,
    )
    margin: IntProperty(
        name="Margin (px)",
        description="Island edge bleed in pixels to avoid seam artefacts",
        default=16, min=0, max=64,
    )
    cage_extrusion: FloatProperty(
        name="Cage Extrusion",
        description="How far rays are cast outward from the low-poly surface "
                    "to intersect the high-poly. Increase for meshes with large "
                    "displacement",
        default=0.05, min=0.0, max=10.0, precision=3,
        subtype='DISTANCE', unit='LENGTH',
    )
    max_ray_distance: FloatProperty(
        name="Max Ray Distance",
        description="Maximum ray length for selected-to-active projection. "
                    "0 = unlimited",
        default=0.0, min=0.0, max=100.0, precision=3,
        subtype='DISTANCE', unit='LENGTH',
    )

    # -- Normal map options --------------------------------------
    normal_space: EnumProperty(
        name="Normal Space",
        description="Coordinate space for the normal map",
        items=[
            ('TANGENT', "Tangent", "Standard tangent-space normals (for game engines)"),
            ('OBJECT',  "Object",  "Object-space normals"),
        ],
        default='TANGENT',
    )

    # -- Results (read-only display) -----------------------------
    last_bake_type: StringProperty(
        name="Last Type",
        description="Type of map baked in the most recent bake run",
        default="",
    )
    last_bake_path: StringProperty(
        name="Last Path",
        description="Output path from the most recent bake run",
        default="",
    )
    last_bake_time: FloatProperty(
        name="Last Time (s)",
        description="Execution time of the most recent bake run",
        default=0.0, precision=2,
    )
    last_bake_count: IntProperty(
        name="Last Count",
        description="Number of maps produced in the most recent bake run",
        default=0,
    )
    last_bake_ok: BoolProperty(
        name="Last OK",
        description="Whether the most recent bake run finished successfully",
        default=False,
    )


class UAVLODProperties(PropertyGroup):
    """Parameters for LOD generation. Registered as Scene.uav_lod_props."""

    lod_ratio: FloatProperty(
        name="Reduction Ratio",
        description=(
            "Fraction of triangles kept at each level. "
            "0.5 means each new LOD keeps about half of the previous triangle count"
        ),
        default=0.5, min=0.1, max=0.9, precision=2, step=5, subtype='FACTOR',
    )
    lod_min_polycount: IntProperty(
        name="Min Polycount (Final LOD)",
        description="Target triangle count for the simplest generated LOD",
        default=1000, min=4, max=10000000,
    )
    lod_max_levels: IntProperty(
        name="Max Levels",
        description="Maximum number of generated LOD levels",
        default=8, min=1, max=16,
    )
    lod_collection_name: StringProperty(
        name="Collection Name",
        description="Collection used to store generated LOD objects. Leave empty to use '<object>_LOD'",
        default="",
    )

    preview_base_tris: IntProperty(
        name="Base Tris",
        description="Triangle count of the source mesh used for the last preview",
        default=0,
    )
    preview_levels: IntProperty(
        name="Levels",
        description="How many LOD levels would be generated by the last preview",
        default=0,
    )
    preview_final_tris: IntProperty(
        name="Final Tris",
        description="Estimated triangle count of the final generated LOD from the last preview",
        default=0,
    )


class UAVMeshQualityProperties(PropertyGroup):
    """Settings and last report for bounded mesh quality analysis."""

    reference_object: PointerProperty(
        name="Compare To",
        description="Optional reference mesh for bidirectional sampled surface distance",
        type=Object,
    )
    sample_limit: IntProperty(
        name="Sample Limit",
        description="Maximum deterministic surface samples per direction and UV raster budget",
        default=20000,
        min=256,
        max=200000,
    )
    uv_texel_resolution: IntProperty(
        name="Reference Resolution",
        description="Texture resolution used to express the sampled lower-bound UV island gap in texels",
        default=1024,
        min=1,
        max=32768,
    )
    score_profile: EnumProperty(
        name="Score Profile",
        description="Optional explicit target profile. No general score is shown by default",
        items=[
            ("NONE", "Metrics Only", "Report measurements without a score"),
            ("CLOSED_ASSET", "Closed Asset", "Score against explicit closed-asset targets"),
            ("OPEN_SURFACE", "Open Surface", "Allow open boundaries and score other declared targets"),
        ],
        default="NONE",
    )
    last_report_json: StringProperty(
        name="Last Report JSON",
        description="Last machine-readable quality report",
        default="",
        maxlen=0,
    )
    last_summary: StringProperty(
        name="Last Summary",
        description="Short description of the last quality analysis",
        default="",
        maxlen=2048,
    )
    last_report_path: StringProperty(
        name="Last Export Path",
        description="Path of the last exported quality report",
        default="",
        subtype="FILE_PATH",
    )
    last_report_ok: BoolProperty(
        name="Last Report OK",
        description="Whether a quality report is available for export",
        default=False,
    )
    last_mesh_signature: StringProperty(
        name="Last Mesh Signature",
        description="Signature used to detect mesh or active UV changes after analysis",
        default="",
    )


class UAVGeometryClassificationProperties(PropertyGroup):
    """Heuristic mesh class, manual override, and last descriptor report."""

    manual_override: EnumProperty(
        name="Geometry Class Override",
        description="Override the heuristic label used for recommendations; this does not alter geometry",
        items=[
            ('AUTO', "Automatic", "Use the deterministic geometry heuristic"),
            ('ORGANIC', "Organic", "Organic or smoothly varying shapes"),
            ('HARD_SURFACE', "Hard Surface", "Sharp edges and engineered shapes"),
            ('ARCHITECTURE', "Architecture", "Buildings and axis-aligned structures"),
            ('TERRAIN', "Terrain", "Terrain, ground, or broad open surfaces"),
            ('VEGETATION', "Vegetation", "Thin, irregular, or disconnected plant-like geometry"),
            ('THIN_SURFACE', "Thin Surface", "Sheet-like or very flat geometry"),
            ('MIXED_GEOMETRY', "Mixed Geometry", "Several different geometric patterns"),
            ('SCAN_PHOTOGRAMMETRY', "Scan / Photogrammetry", "Irregular topology often found in scans"),
            ('UNKNOWN', "Unknown", "Do not apply a specific geometry class"),
        ],
        default='AUTO',
    )
    last_report_json: StringProperty(
        name="Classification Report JSON",
        description="Last machine-readable geometry descriptors and heuristic labels",
        default="",
        maxlen=0,
        options={'HIDDEN'},
    )
    last_summary: StringProperty(name="Last Classification", default="", maxlen=1024)
    last_object: PointerProperty(name="Classified Object", type=Object, options={'HIDDEN'})
    last_mesh_signature: StringProperty(name="Last Mesh Signature", default="", options={'HIDDEN'})
    last_manual_override: StringProperty(name="Last Override", default="", options={'HIDDEN'})
    last_report_ok: BoolProperty(name="Classification Available", default=False, options={'HIDDEN'})
    presets_applied: BoolProperty(name="Suggested Presets Applied", default=False, options={'HIDDEN'})


class UAVPipelineProperties(PropertyGroup):
    """Controls and persisted checkpoint state for the modular asset pipeline."""

    preset: EnumProperty(
        name="Workflow Preset",
        description="Choose a workflow, then click Apply Preset to update its stages and settings",
        items=[
            ('GAME_READY', "Game Ready", "Retopology, UVs, bake, LODs, and optional export for a game asset"),
            ('HIGH_FIDELITY', "High Fidelity", "Higher retopology and packing budgets for close-up assets"),
            ('FAST_PROCESSING', "Fast Processing", "Fast QEM, UV generation, and short packing search"),
            ('MOBILE', "Mobile", "Lower retopology and texture targets with LOD generation"),
            ('ENVIRONMENT', "Environment", "Open-surface quality scoring and terrain-aware seams"),
            ('ARCHITECTURE', "Architecture", "Architecture seam preset and higher packing quality"),
            ('ORGANIC', "Organic", "Organic seam preset and higher packing quality"),
            ('TERRAIN', "Terrain", "Open-surface scoring, terrain seams, and fast packing"),
            ('CUSTOM', "Custom", "Use the individual stage switches and current MeshForge settings"),
        ],
        default='CUSTOM',
    )
    allow_repair: BoolProperty(
        name="Allow Repair",
        description="Run the selected repair policy on the job copy. This does not change the original mesh data",
        default=False,
    )
    use_qem: BoolProperty(name="QEM Simplification", default=False)
    use_retopology: BoolProperty(name="Adaptive Retopology", default=False)
    use_seams: BoolProperty(name="Adaptive Seams", default=True)
    use_unwrap: BoolProperty(name="UV Unwrap", default=True)
    use_packing: BoolProperty(name="UV Packing", default=True)
    use_bake: BoolProperty(name="Bake Textures", default=False)
    use_lods: BoolProperty(name="Generate LODs", default=False)
    use_export: BoolProperty(name="Export Asset", default=False)

    state: EnumProperty(
        name="Pipeline State",
        items=[
            ('IDLE', "Idle", "No pipeline job is active"),
            ('RUNNING', "Running", "Pipeline stages are running"),
            ('SUCCEEDED', "Succeeded", "All enabled stages completed"),
            ('PARTIAL', "Partial", "The pipeline completed with one or more partial stage results"),
            ('FAILED', "Failed", "A stage failed; the last valid checkpoint can be retried"),
            ('CANCELLED', "Cancelled", "The pipeline stopped at a saved checkpoint"),
        ],
        default='IDLE',
    )
    progress: FloatProperty(name="Progress", default=0.0, min=0.0, max=1.0, subtype='FACTOR')
    stage_count: IntProperty(name="Stage Count", default=0, min=0, options={'HIDDEN'})
    next_stage_index: IntProperty(name="Next Stage", default=0, min=0, options={'HIDDEN'})
    current_stage_id: StringProperty(name="Current Stage ID", default="", options={'HIDDEN'})
    current_stage_name: StringProperty(name="Current Stage", default="")
    awaiting_stage_id: StringProperty(name="Awaiting Operator", default="", options={'HIDDEN'})
    last_completed_stage_id: StringProperty(name="Last Completed Stage", default="", options={'HIDDEN'})
    last_summary: StringProperty(name="Pipeline Result", default="", maxlen=2048)
    stage_plan_json: StringProperty(name="Stage Plan JSON", default="[]", maxlen=0, options={'HIDDEN'})
    stage_log_json: StringProperty(name="Stage Log JSON", default="[]", maxlen=0, options={'HIDDEN'})

    job_id: StringProperty(name="Job ID", default="", options={'HIDDEN'})
    source_object: PointerProperty(name="Original Source", type=Object, options={'HIDDEN'})
    work_object: PointerProperty(name="Current Work Mesh", type=Object, options={'HIDDEN'})
    checkpoint_work_object: PointerProperty(name="Checkpoint Object", type=Object, options={'HIDDEN'})
    output_collection: PointerProperty(name="Pipeline Output Collection", type=Collection, options={'HIDDEN'})
    checkpoint_mesh: PointerProperty(name="Checkpoint Mesh Data", type=bpy.types.Mesh, options={'HIDDEN'})
    source_signature: StringProperty(name="Source Signature", default="", options={'HIDDEN'})
    source_was_hidden: BoolProperty(name="Source Was Hidden", default=False, options={'HIDDEN'})
    checkpoint_signature: StringProperty(name="Checkpoint Signature", default="", options={'HIDDEN'})
    configuration_signature: StringProperty(name="Configuration Signature", default="", options={'HIDDEN'})
    resume_available: BoolProperty(name="Resume Available", default=False, options={'HIDDEN'})
    cancel_requested: BoolProperty(name="Cancel Requested", default=False, options={'HIDDEN'})


class UAVExportProperties(PropertyGroup):
    """Parameters for engine export. Registered as Scene.uav_export_props."""

    export_format: EnumProperty(
        name="Format",
        description="Asset file format. Blender exporter availability is checked at runtime",
        items=[
            ("FBX", "FBX", "Export an FBX package"),
            ("GLTF", "glTF", "Export glTF JSON, binary buffer, and texture files"),
            ("GLB", "GLB", "Export a binary glTF package"),
            ("OBJ", "OBJ", "Export OBJ with MTL and external textures"),
        ],
        default="FBX",
    )
    target_engine: EnumProperty(
        name="Target Engine",
        description="Target engine. Export settings are applied only where the format supports them",
        items=[
            ("UNREAL", "Unreal Engine", "Z-up FBX preset with -X forward"),
            ("UNITY", "Unity", "Y-up FBX preset with -Z forward"),
            ("GODOT", "Godot", "Y-up scene convention"),
            ("GENERIC", "Generic", "Use common asset interchange settings"),
        ],
        default="UNREAL",
    )
    scope: EnumProperty(
        name="Scope",
        description="Which objects are exported",
        items=[
            ("ACTIVE", "Active Object", "Export only the active object"),
            ("SELECTED", "Selected Objects", "Export all selected mesh, armature and empty objects"),
            ("LOD_COLLECTION", "LOD Collection", "Export the generated LOD collection"),
        ],
        default="LOD_COLLECTION",
    )
    output_dir: StringProperty(
        name="Output Folder",
        description="Destination folder for the FBX package. Leave empty to use the .blend folder",
        default="",
        subtype="DIR_PATH",
    )
    asset_name: StringProperty(
        name="Asset Name",
        description="Base filename for the export package. Leave empty to derive it from the object or LOD collection",
        default="",
    )
    collection_name: StringProperty(
        name="LOD Collection",
        description="Collection exported when Scope is LOD Collection. Leave empty to reuse the LOD stage collection",
        default="",
    )
    collection_ref: PointerProperty(
        name="LOD Collection",
        description="Collection exported when Scope is LOD Collection",
        type=Collection,
    )
    global_scale: FloatProperty(
        name="Global Scale",
        description="Scale multiplier for formats whose active exporter exposes this option",
        default=1.0, min=0.0001, max=100000.0, precision=4,
    )
    include_textures: BoolProperty(
        name="Copy Material Textures",
        description="Include material textures in the package. glTF and OBJ omit materials when disabled",
        default=True,
    )
    texture_profile: EnumProperty(
        name="Texture Profile",
        description="Create a separate non-destructive channel-packed map from baked data maps",
        items=[
            ("NONE", "Individual Maps", "Keep each baked map as a separate image"),
            ("GLTF_ORM", "glTF ORM Sidecar", "Write AO to R, Roughness to G, and Metallic to B"),
        ],
        default="NONE",
    )
    embed_textures: BoolProperty(
        name="Embed Textures",
        description="Embed textures in FBX only when the installed FBX exporter supports it",
        default=False,
    )
    texture_subdir: StringProperty(
        name="Texture Folder",
        description="Subfolder used for copied material textures",
        default="Textures",
    )
    apply_modifiers: BoolProperty(
        name="Apply Modifiers",
        description="Evaluate mesh modifiers when the selected exporter supports this option",
        default=True,
    )
    export_tangents: BoolProperty(
        name="Export Tangents",
        description="Export tangent-space data for normal maps",
        default=True,
    )
    triangulate: BoolProperty(
        name="Triangulate",
        description="Triangulate faces when the selected exporter supports this option",
        default=False,
    )
    use_custom_props: BoolProperty(
        name="Custom Properties",
        description="Include Blender custom properties in the FBX metadata",
        default=False,
    )
    last_export_path: StringProperty(
        name="Last Path",
        description="Primary asset file produced by the most recent engine export",
        default="",
    )
    last_texture_dir: StringProperty(
        name="Last Texture Folder",
        description="Texture folder produced by the most recent engine export",
        default="",
    )
    last_export_time: FloatProperty(
        name="Last Time (s)",
        description="Execution time of the most recent engine export",
        default=0.0, precision=2,
    )
    last_object_count: IntProperty(
        name="Last Object Count",
        description="Number of objects exported in the most recent engine export",
        default=0,
    )
    last_export_ok: BoolProperty(
        name="Last OK",
        description="Whether the most recent engine export finished successfully",
        default=False,
    )
