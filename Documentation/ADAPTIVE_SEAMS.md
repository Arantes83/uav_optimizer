# Adaptive and Hybrid UV Seams

## Status

This document describes the first working implementation of MeshForge Adaptive Seams and Hybrid Seams. The feature targets Blender 4.5.10 LTS. The algorithm is a Python and NumPy implementation. It adds no external geometry library.

The current implementation is a measured heuristic. It is not a new scientific method, and its preset values are starting points rather than universal optima.

## CleanSeams investigation

The supplied `Rebuilt-main.zip` was inspected. The archive contains Python integration and runtime-loading code for CleanSeams. It does not contain the CleanSeams C++ source or a native CleanSeams binary. The bundled notice identifies license terms for code in that archive, but it does not establish the identity, version, source revision, or license of the missing native engine.

The public Rebuilt repository could not be inspected from the available network results. No independent CleanSeams source repository, native CLI contract, author, commit, or license was verified. This is not proof that no such source exists. It means the material available for this change was not enough to establish permission or build a reproducible dependency. MeshForge therefore does not copy or load CleanSeams.

The Python bridge and a native engine are separate components. A bridge that calls a loader is not the native implementation. MeshForge uses its own implementation below.

## Related methods and library choices

SeamCut describes segmentation and seam curves as input to surface parameterization. It supports the design distinction used here: seam generation chooses chart boundaries, while unwrapping assigns 2D coordinates afterward. The current MeshForge method is much simpler and fully automatic; it does not reproduce SeamCut's field-based interactive curves.

The evaluated libraries solve adjacent, but different, parts of this workflow:

| Project | Relevant scope | License or fit | Decision |
| --- | --- | --- | --- |
| xatlas | Charting, parameterization, and atlas packing | MIT. Its main API combines chart generation and parameterization; packing is a separate stage. | Not used. MeshForge needs a seam-only method that preserves its Blender unwrap and packing choices. |
| libigl | C++ geometry-processing functions | The project describes an MPL-2.0 base and also contains GPL-3.0 files. Each selected file and dependency needs review. | Not used. It would add native build and distribution work without a required operation. |
| CGAL | Broad computational-geometry packages | Dual GPL/LGPL and commercial terms. The license depends on the package. | Not used. Its footprint and package-level license review are not justified for this first version. |
| Geogram | C++ geometry processing | BSD 3-Clause in its repository license. | Not used. It would still add a native dependency for an operation already expressible with the current mesh graph. |
| OpenMesh | Half-edge mesh data structures | Current versions from 4.0 use BSD 3-Clause; older versions have different terms. | Not used. Blender's mesh API and compact arrays are sufficient for the present implementation. |
| Blender UV tools | Unwrap and pack operations | Already available through the host Blender installation. | Used downstream. Existing MeshForge UV and packing operators remain responsible for those stages. |

These license notes are screening information, not a legal opinion. Review the exact version, source files, and transitive dependencies before distributing any third-party code.

## Methods

### Grid Seams

Grid Seams remains the existing `uav.trace_grid_seams` operator. It slices the mesh with BMesh bisect planes and marks cut edges. Because it bisects geometry, it can add vertices and faces along cuts. Its current behavior and controls remain separate from Adaptive and Hybrid.

### Adaptive Seams

Adaptive Seams builds a dual graph from the source mesh:

- Each polygon is a graph node.
- Each manifold edge shared by two faces is a graph edge.
- Boundary and non-manifold edges do not connect graph nodes.
- Existing seam edges act as barriers when `Preserve Existing Seams` is enabled.
- Disconnected source components stay disconnected.

The graph records world-space face centers, areas, edge lengths, unsigned and signed dihedral angles, and a local edge-to-face scale ratio. The feature score combines normalized normal change, a curvature proxy based on normal change per edge length, concave turns, and short edges relative to adjacent face scale. `Curvature Sensitivity`, `Concavity Sensitivity`, and `Narrowness Sensitivity` control these terms. They are geometric proxies; they do not identify semantic body parts or estimate principal curvature.

The method first assigns at least one seed to each graph component, using its largest face. It places more seeds with deterministic farthest-point sampling until it reaches the requested chart target. A multi-source Dijkstra pass grows connected regions across the graph. Its path cost increases across stronger features and favors short, continuous traversal. It does not mark every edge above `Feature Angle` as a seam. That angle scales a feature cost.

Small connected charts can merge into the adjacent chart with the lowest eligible merge cost. Seams are the manifold edges between final face labels. Preserved existing seams are retained. Boundary and non-manifold edges are counted in metrics but are not repaired.

This implementation produces a connected face partition. It does not guarantee each chart is disk-like or free of topological handles. Blender unwrap results can therefore contain more UV islands than the graph chart count.

### Hybrid Seams

Hybrid bins world-space face centers into the requested X, Y, and Z grid cells. It marks existing manifold edges where adjacent faces fall into different cells. Those edges remain fixed boundaries while Adaptive segmentation runs inside the regions.

Hybrid does not bisect faces, insert vertices, or move a cut along a face. A cell boundary is only represented where an existing mesh edge separates face centers in different cells. This is an approximation of a grid cut, not the geometric slicing performed by Grid Seams.

During Generate Seams and Unwrap, Hybrid checks a bounded sequence of candidates. It pairs chart targets with the base grid and small X/Y boundary-bin offsets. An offset changes face-center bin classification; it does not relocate an edge or split geometry. The best candidate under the score below is retained.

## Candidate score and unwrap search

Generate Seams and Unwrap uses the selected MeshForge native unwrap method. It evaluates up to five candidates, subject to `Maximum Iterations` and `Maximum Processing Time`. The default maximum is three candidates and 30 seconds. The candidates vary the chart target around the requested value. Hybrid candidates also test small boundary-bin shifts.

Each completed candidate gets a heuristic score:

```text
score = log1p(average_stretch)
      + 0.50 * normalized_seam_length
      + 0.25 * island_count_deviation
      + 0.50 * feature_cut_penalty
      + 0.25 * density_variation
      + invalid_uv_penalty
```

The invalid UV penalty is 1000 times the fraction of flipped and degenerate faces. The other terms are normalized in code. Their weights are fixed in this version. `Feature Preservation Weight` and `Seam Length Weight` affect segmentation costs; they are not score weights.

The search runs a full unwrap for each candidate. It does not yet update only the affected regions. The time limit is best-effort: mesh array extraction and sorting are not interruptible, and the limit is checked between phases, candidates, and graph traversal batches. Smart UV Project is treated as a reference because its chart generation does not use the supplied seam layout.

## Controls and presets

The controls appear in `4. Generate UV Seams` in the MeshForge UAV sidebar.

| Control | Behavior |
| --- | --- |
| Seam Method | Selects Grid, Adaptive, or Hybrid. Grid remains the default workflow. |
| Feature Angle | Scales normal-change sensitivity. It is a cost scale, not a hard threshold. |
| Curvature Sensitivity | Blends the normal-change-per-edge-length proxy into feature scoring. |
| Concavity Sensitivity | Adds cost preference for concave turns, based on the oriented edge and face normals. Consistent face winding is needed for a stable sign. |
| Narrowness Sensitivity | Adds cost preference for edges shorter than the local scale of their two adjacent faces. This is a local scale proxy, not a semantic neck detector. |
| Island Count Preference | Requests 1 to 128 connected face charts. Disconnected components can force a higher result. |
| Minimum Island Area | Merges small charts below this percentage of total world-space surface area. |
| Seam Length Weight | Favors shorter cuts in segmentation. |
| Feature Preservation Weight | Favors chart boundaries near stronger geometric features. |
| Preserve Existing Seams | Uses old manual seams as chart boundaries when enabled. Manual seams remain in the output either way. |
| Distortion Threshold | Stops candidate search once average stretch reaches this value and there are no flipped or degenerate UV faces. |
| Maximum Iterations | Limits the number of candidate layouts to five. |
| Maximum Processing Time | Sets a best-effort processing limit from 1 to 600 seconds. |
| Preview | Draws a sampled seam preview. Enter applies it; Esc cancels. |
| Clear Preview | Removes only the temporary preview handler and drawing. |
| Generate Seams | Generates seams only. It does not unwrap or pack. |
| Generate Seams and Unwrap | Generates candidates, unwraps them, and keeps the best valid-scored result. |
| Restore Previous | Restores the seam flags captured before the latest MeshForge apply. |
| Remove Generated | Removes only seam edges marked as generated by MeshForge. Manual seam flags remain. |

Hybrid adds grid-cell counts and a boundary shift from 0 to 0.45 of a cell. The shift is used only by the candidate search.

All preset values are experimental:

| Preset | Feature angle | Curvature | Concavity | Narrowness | Chart target | Minimum area (%) | Seam length | Feature preservation |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Terrain | 70 | 0.25 | 0.30 | 0.55 | 12 | 0.15 | 0.8 | 1.1 |
| Architecture | 35 | 0.30 | 0.25 | 0.20 | 12 | 0.25 | 0.45 | 3.2 |
| Organic | 105 | 0.90 | 0.45 | 0.30 | 8 | 0.20 | 0.7 | 1.4 |
| Hard Surface | 28 | 0.55 | 0.20 | 0.35 | 14 | 0.20 | 0.4 | 3.6 |
| Balanced | 60 | 0.50 | 0.35 | 0.25 | 8 | 0.25 | 0.55 | 2.0 |

## UV and mesh safety

Adaptive and Hybrid only mark existing mesh edges. They do not alter vertex positions, edge count, face count, object transforms, materials, or georeferenced coordinates. Seam-only generation does not create or replace UV maps. Generate Seams and Unwrap creates or updates an `AdaptiveUV` layer and leaves existing layers intact.

MeshForge stores ownership and previous seam state in Boolean edge attributes. It stores a signature of the vertex and edge topology with those attributes. If the topology changes, Restore Previous and Remove Generated are blocked. Recalculation drops the stale ownership data but keeps every current seam flag; the new result then receives a fresh ownership record. Old generated seams are treated as existing user seams after a topology change because their edge ownership can no longer be trusted. Preview handlers are removed when the user clears or cancels the preview, changes the active object, loads a file, or unregisters the add-on.

When a mesh datablock is shared, Adaptive and Hybrid make the active object a private mesh copy before changing seams. Linked objects are rejected. The operators support Blender Undo. If unwrap evaluation fails, the operator restores the prior seams and removes its temporary UV layer.

Non-manifold edges remain non-manifold. The tool does not clean or close holes. Blender unwrap or later baking can still fail or create poor results on defective input.

## Metrics

The metrics panel and JSON/CSV export report available values. The stage is explicit:

- Before unwrap: vertex and face counts, boundary/non-manifold/loose edge counts, manual and generated seam counts, seam lengths, graph chart count, disconnected components, chart area range, feature, concavity, and narrowness saliency, analysis time, and segmentation time.
- Before packing: unwrap method, UV island count and area range, coverage, average stretch, average/minimum/maximum density, flipped faces, degenerate UV faces, out-of-bounds faces, candidate score, and candidate count.
- After packing: UV island count, occupancy, coverage, stretch, density range, flipped and out-of-bounds faces, packing method, and packing time.

Angular distortion and UV overlap are not computed in this version. Their metric fields are `null` where exported. Peak memory is also not measured. A packing result updates the stored seam metrics only when it belongs to the same object and is the latest adaptive result.

## Test evidence

The Blender background integration test was run with Blender 4.5.10 LTS. It verified seam generation and unwrap on a cube, sphere, cylinder, torus, Suzanne, roofed building, open terrain, non-manifold input, and disconnected components. It checked that Adaptive and Hybrid preserve source vertex coordinates and mesh edge/face counts; it also checked existing UV map retention, preservation of old seams, shared-mesh isolation, metrics export, and the packing metrics hook.

Measured graph generation on this test machine:

| Input | Faces | Adaptive processing time | Seams |
| --- | ---: | ---: | ---: |
| Open terrain | 10,952 | 0.067 s | 324 |
| Open terrain | 99,458 | 0.606 s | 910 |

These are single-run figures. The machine specification was not recorded, so these values are not performance guarantees. A one-million-face mesh and a controlled comparison against Grid, Smart UV Project, and xatlas were not tested. Blender Native packing completed in the integration run without changing the UV layout, so the test proves metric integration, not improved packing quality.

The ownership and concavity/narrowness changes in this revision have not been validated in Blender. Use the manual scenarios above before relying on the new restore and remove actions.

Pure Python tests:

```text
python -m unittest tests.test_adaptive_seams_core tests.test_adaptive_seams_ui -v
Ran 9 tests ... OK
```

Blender integration command:

```text
blender --background --factory-startup --python tests/blender/test_adaptive_seams_integration.py
```

## References

- Lucquin, Deguy, and Boubekeur, [SeamCut: Interactive Mesh Segmentation for Parameterization](https://perso.telecom-paristech.fr/boubek/papers/SeamCut/), ACM SIGGRAPH Asia Technical Brief, 2017.
- [xatlas repository and README](https://github.com/jpcy/xatlas): charting, parameterization, and packing API; [MIT license](https://github.com/jpcy/xatlas/blob/master/LICENSE).
- [libigl repository](https://github.com/libigl/libigl): C++ geometry processing; repository contains MPL-2.0 and GPL-3.0 licensed files.
- [CGAL license guide](https://doc.cgal.org/6.2/Manual/license.html): package-dependent GPL/LGPL and commercial licensing.
- [Geogram license](https://github.com/BrunoLevy/geogram/blob/main/LICENSE): BSD 3-Clause.
- [OpenMesh license](https://www.graphics.rwth-aachen.de/software/openmesh/license/): version-specific terms; versions from 4.0 use BSD 3-Clause.
- [Blender seam manual](https://docs.blender.org/manual/en/5.3/modeling/meshes/uv/unwrapping/seams.html): seams guide UV island boundaries during unwrap.
