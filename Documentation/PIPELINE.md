# One-Click Asset Pipeline

The pipeline runs existing MeshForge stages in order on a separate working copy. It keeps the original object and mesh data. The pipeline does not use a background Python thread to access Blender data.

## Start a job

1. Select one mesh object in Object Mode.
2. Open `View3D > Sidebar > MeshForge UAV`.
3. Choose a workflow preset and click **Apply Preset**, or choose **Custom** and set the stage switches.
4. Review the repair policy, retopology controls, bake path, and export path for the stages you enable.
5. Click **Start**.

The pipeline makes an object and mesh copy in a job-owned collection. It hides the source while the job runs. On success, the work mesh becomes active and the source stays hidden. On failure or cancellation, the source's prior visibility is restored.

## Stage order

The controller uses this fixed order. Disabled optional stages are recorded as skipped.

1. Validate the input mesh.
2. Classify geometry and store its evidence report.
3. Diagnose topology. This stage reports readiness; it does not repair the mesh.
4. Repair the work copy only when **Allow Repair** is enabled and the selected policy permits changes.
5. Run optional QEM simplification.
6. Run optional adaptive retopology.
7. Analyze mesh quality against the source reference.
8. Generate optional Adaptive Seams.
9. Unwrap UVs.
10. Pack UV islands.
11. Analyze UV quality.
12. Bake textures when enabled and when a high-poly source and active UV map are available.
13. Report baked material image nodes.
14. Generate optional LODs when the triangle count is above the configured minimum.
15. Run final mesh and UV quality analysis.
16. Export when enabled and an explicit export folder is set.

Stages with missing prerequisites are marked **SKIPPED** with a reason. A stage error is marked **FAILED** and stops the pipeline. The last successful mesh checkpoint remains available when it can be restored.

## Presets

Presets map to controls already present in MeshForge. They set stage switches and a limited set of existing options. Review every setting before starting.

| Preset | Intended use | Main behavior |
| --- | --- | --- |
| Game Ready | General game asset | Adaptive retopology, seams, UVs, bake, LODs, export |
| High Fidelity | Close-up asset | Higher quad and texture targets; no LOD or export by default |
| Fast Processing | Faster iteration | Fast QEM, seams, UVs, and shorter packing search |
| Mobile | Lower-cost asset | Lower quad and texture targets, LODs, export |
| Environment | Environment asset | Environment-oriented seams and open-surface quality profile |
| Architecture | Building or hard-surface asset | Architecture seams and higher packing quality |
| Organic | Organic asset | Organic seams and higher packing quality |
| Terrain | Terrain mesh | Terrain seams and open-surface quality profile |
| Custom | User-selected stages | Uses the stage switches and current MeshForge settings |

Preset choices are suggestions. Geometry classification does not start a destructive operation by itself. Repair is off by default unless the selected preset or user enables it.

## Checkpoints, retry, and cleanup

The pipeline saves a mesh copy after each completed stage. A failed or cancelled job can use **Resume / Retry** when all of these still match:

- The original source mesh signature.
- The work mesh signature at the checkpoint.
- The pipeline settings, including active retopology controls and the AutoRemesher executable override.

Resume retries the current failed or cancelled stage from the last saved mesh checkpoint. If an input signature or setting changed, the button is unavailable. Use **Discard Checkpoint** to remove only objects and mesh data owned by that incomplete job.

Successful QEM/retopology candidates and generated LODs remain as outputs. Other job-owned temporary objects are removed at completion. A job does not delete the original source object or its mesh data.

## Cancellation and limits

Use **Cancel**, `Esc`, or the right mouse button to request cancellation. The controller stops between stages. QEM, bake, LOD generation, and AutoRemesher provide safe modal stop points. AutoRemesher can stop its external process through the existing cancellation path.

Blender's native QuadriFlow and the current QuadWild call can block the UI while their internal operation runs. The pipeline cannot interrupt those synchronous calls or enforce its time budget until control returns to Blender. Do not interpret the time budget as a hard timeout for those operations.

## Output paths

- Bake uses the selected bake output folder. If that field is empty, save the `.blend` file first so baked images do not go to Blender's temporary directory.
- Export requires an explicit output folder.
- Export scope is temporarily adjusted to select the work mesh or generated LOD collection, then restored. If LOD generation succeeds, its generated collection remains selected in the export settings.
- The source remains available for quality comparison and baking.

## Validation status

This branch has not been run inside Blender. The user should validate the modal stages, checkpoint retry, cancellation, saved-project bake path, and export output in Blender before relying on the pipeline for production assets.
