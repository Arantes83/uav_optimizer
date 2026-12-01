# Geometry Classification

MeshForge UAV builds deterministic geometric descriptors for the active mesh. It uses the result to show one primary label, additional labels, evidence, and starting presets.

## Labels and interpretation

The available labels are Organic, Hard Surface, Architecture, Terrain, Vegetation, Thin Surface, Mixed Geometry, Scan / Photogrammetry, and Unknown. Several heuristic labels can appear at the same time.

The score is a rule-based heuristic strength from 0 to 100. It is not a calibrated probability. It does not prove how a mesh was made or what it represents. The manual override selects a label for recommendations, but it does not change geometry.

Each report records the formula version, mesh signature, classification method, descriptor values, evidence, readiness checks, and sampling limits. A changed object or mesh datablock invalidates the report. The user must analyze it again before applying suggestions.

## Descriptors

- World-space bounds and flatness.
- Deterministically sampled face normals, axis alignment, horizontal normal share, and normal-distribution entropy.
- Sampled face-size variation and sampled surface area in world units squared. Surface area is a sample sum, not an extrapolated total.
- Sampled manifold edge angles, edge-length variation, and a curvature proxy. The proxy is normal change divided by edge length. It is not a principal-curvature field.
- Mesh readiness: boundary and non-manifold edges or vertices, loose geometry, degenerate faces, and components.
- Approximate symmetry from reflected world-space vertex samples. This is not proof of symmetry.

## Sampling and cache

Sampling is deterministic and bounded to 50,000 faces, 50,000 edges, 5,000 symmetry vertices, and 1,000,000 loop-edge references. The report names omitted metrics and sampling warnings. Health counts come from the existing topology analyzer.

Descriptors are cached by Blender object pointer and a signature of topology, coordinates, active UVs, world transform, and modifiers. The least-recently-used cache holds at most 32 entries. The signature is recomputed before a cache lookup so edits cannot reuse stale descriptors.

## Suggestions

The classifier may suggest an Adaptive Seams preset, a UV packing quality preset, a mesh-quality scoring profile, and a retopology label bias. Suggestions do not run an operation. The user must select **Apply Suggestions** to change the three exposed scene settings. Retopology uses geometry labels only as a low-weight tie-break after engine availability, topology readiness, and mesh size.

Review the settings before processing. Terrain and thin or open meshes may need an open-surface quality profile. A label alone cannot decide whether a mesh is ready for retopology.

## Limits

The formulas use sampled geometric patterns. They can mislabel sparse, stylized, deformed, or mixed meshes. The feature scores are intended to guide an operator, not replace visual review. Run-time behavior in Blender remains a manual validation step.
