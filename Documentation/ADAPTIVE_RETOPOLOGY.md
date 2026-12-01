# Adaptive retopology controller

The **Adaptive Retopology Controller** recommends one available engine from topology readiness and base face count. The recommendation is a heuristic. It does not identify semantic shape classes and does not guarantee success. You can select an engine manually.

## Engine capabilities

| Engine | Input used by its existing operator | Controller parameter | Cancellation |
|---|---|---|---|
| QuadriFlow | A duplicated base mesh | `target_faces` / target quads | Cannot stop during Blender's synchronous native call |
| QuadWild | An evaluated mesh with modifiers; adaptive runs disable debug imports and reject stale cache mode | target triangle-equivalent count, mapped to the existing scale factor | Cannot stop during field tracing or ILP calls |
| AutoRemesher | An evaluated mesh exported to the bundled or configured CLI | target quads, native adaptivity, remaining time budget | The external process can be terminated between modal events |

The controller passes only parameters supported by the selected engine. It does not invent local density, boundary, symmetry, or feature controls.

## Budget modes

- **Strict Budget:** one candidate at the exact target.
- **Adaptive Budget:** start at the target, then try lower targets within the tolerance.
- **Quality First:** try a higher target within tolerance, then the exact target and a lower target if the attempt limit allows it.
- **Performance First:** try a lower target within tolerance first. Candidate ranking also uses elapsed time.

The target limit is 1,000,000 quads. `Maximum Attempts` is capped at five. The controller checks its time budget before it starts another attempt. A synchronous QuadriFlow or QuadWild call can exceed that budget because Blender cannot interrupt it. AutoRemesher receives the remaining time as a process timeout.

## Candidate handling and ranking

Every attempt runs on a private object and mesh copy. The source mesh stays unchanged. Successful engine outputs move into a unique `*_AdaptiveRetopo_<job>` collection. The controller keeps alternate candidates hidden, shows the best valid candidate, and writes the selected engine, parameters, topology checks, score terms, and reasons to the report JSON.

A candidate is valid when it has faces and has no degenerate faces, loose edges, loose vertices, or failed topology analysis. Open boundaries and non-manifold edges are reported and penalized. They do not automatically invalidate a candidate because open surfaces can be intentional.

The score is a transparent weighted mean of topology, quad share, target fit, and optional sampled surface fidelity. **Quality First** gives more weight to fidelity. **Performance First** also includes elapsed time. Fidelity uses 512 deterministic samples in each direction when the mesh-size limit allows it. It is an approximation, not a Hausdorff distance. If the comparison is unavailable, the report records the omission and the score renormalizes the remaining terms. Read the term scores and weights before comparing candidates.

## Cancellation and state

Press **Esc** to stop between stages. AutoRemesher can be terminated. QuadriFlow and QuadWild cannot be stopped while their synchronous native work is running. A cancellation retains candidates already evaluated and does not remove the source. A changed source signature stops further attempts. The controller restores the previous selection, active object, visibility, and mode when it finishes.

Adaptive AutoRemesher runs use a private source copy. The controller restores the previous high-poly bake reference after each attempt so a temporary copy is not left as the bake source. Adaptive QuadWild requires **Use Cache** to be off because cached field files can belong to another mesh.

## Manual review

Run a clean closed mesh, an open surface, a non-manifold scan, a hard-surface asset, and a large mesh. Check the engine recommendation and reason, inspect each retained candidate, compare the report's target and topology terms, cancel during AutoRemesher, and confirm the source and bake reference remain unchanged. Also confirm that the time budget does not start another candidate after it expires. Blender tests remain a user-run step for this package.
