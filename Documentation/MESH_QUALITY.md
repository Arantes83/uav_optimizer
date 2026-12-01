# Mesh quality analysis

The **Mesh Quality Analysis** block reports topology, face shape, UV data, and an optional distance estimate against a reference mesh. It does not alter the mesh. Reports can be exported as JSON or CSV. The source signature includes topology, positions, the active UV map, world transform, and modifier settings. If a reference comparison was used, its signature is checked too. Export is blocked when an input changed after analysis.

## Report fields

- **Topology:** vertex, edge, face, loop, loose geometry, boundaries, non-manifold geometry, degenerates, duplicate faces, inconsistent normals, and connected components. Face and UV metrics use the base mesh. Reference comparison uses evaluated objects and modifiers. Mesh health uses the existing readiness analyzer. Self-intersection is omitted here; use the separate bounded mesh diagnosis for that check.
- **Face types:** triangles, quads, n-gons, and triangle-equivalent count.
- **Vertex valence:** count per valence, mean valence, and share of valence-four vertices.
- **Face aspect ratio:** longest edge divided by shortest nonzero edge on each face. The report gives mean, median, 95th percentile, and maximum.
- **Face skewness:** mean normalized difference between each corner angle and the regular polygon angle for that face's side count.
- **Quad regularity:** mean of an explicit 0–1 formula. It uses edge-length coefficient of variation and mean deviation from 90-degree corners. No score is reported when the mesh has no quads.
- **UV stretch:** absolute log of each face's UV-to-surface area ratio relative to the geometric-mean ratio. UV density follows the existing MeshForge area-ratio convention.
- **UV overlap and coverage:** deterministic triangle-center raster sampling on the 0–1 tile. Small overlaps or thin triangles can be missed. This is not an exact polygon intersection check. UDIM tiles are not combined.
- **UV margin:** minimum gap between sampled island axis-aligned bounding boxes, in UV units and at the selected texture resolution. This is a lower bound. It is not an exact chart-edge margin.
- **Reference comparison:** evaluated surfaces are sampled in both directions. The report includes mean, RMSE, and maximum sampled distance in world-space Blender units. The maximum sampled value is not an exact Hausdorff distance.

## Scores

The default **Metrics Only** profile shows no quality score. **Closed Asset** and **Open Surface** use the explicit targets stored in the JSON report. The boundary limit differs between these profiles. Each category score shows its component terms, target values, and formula version. An overall score requires topology, shape, and completed UV-overlap sampling. It is a heuristic profile result, not a calibrated probability or a universal grade.

## Limits and omitted metrics

`Sample Limit` bounds reference surface queries and UV raster work. Reference comparison skips source or reference meshes above 250,000 base faces. It also checks the evaluated face count before building each BVH. UV overlap rastering uses a deterministic triangle subset when the triangle count exceeds its cap. Island AABB margin is omitted when the full pairwise comparison exceeds its cap. The report records each omitted or partial metric with a reason. A missing measurement never means zero defects.

The mesh geometry measurements use local mesh units. Reference comparison uses world coordinates. Density uses local surface area. UV margin uses the configured texture resolution. Read these units before comparing reports from different object scales.

## Manual checks

Run analysis on a clean cube, a non-manifold mesh, a quad grid, a UV overlap example, a UV map with negative coordinates, and an open terrain mesh. Compare a mesh to itself, then to a simplified result. Change a vertex or UV coordinate after analysis and confirm that report export asks for a new analysis. Open both JSON and CSV and review the formula version, units, targets, sample counts, and omitted-metric reasons.
