# Mesh diagnosis and safe repair

MeshForge UAV adds a visual diagnosis block to the Mesh Pre-Processing panel. Run it on the active mesh in Object Mode. The scan does not change mesh topology, UV layers, materials, or vertex coordinates. It stores the report in the current scene properties and can store counts on the object when Store Health Report is enabled.

## Diagnosis categories

The viewport overlay uses separate colors for open boundary edges, non-manifold edges, non-manifold vertices, degenerate faces, zero-length edges, duplicate vertices, duplicate faces, inconsistent face winding, loose geometry, disconnected components, small components, and self-intersections.

Open boundaries are edges with one linked face. They can be valid on terrain and other open surfaces. They are reported separately and are not closed by the repair operation.

Duplicate vertices use the local-space Duplicate Distance setting. The scan verifies the distance after finding candidates in a spatial grid. Duplicate faces use the geometric vertex groups found by that same scan. Identical faces with different subdivisions are not treated as duplicates.

Inconsistent Winding highlights manifold edges whose two adjacent faces traverse the shared edge in the same direction. This indicates inconsistent face orientation; it does not prove that all normals on the object point outward.

Disconnected Components highlights face components other than the largest one. Small Components uses the current fixed diagnostic threshold of 32 faces. These categories report geometry. They do not decide whether the parts are unwanted.

Self-intersection checking is optional. It uses Blender's BVH tree and skips neighboring faces that share an edge. It is skipped when the face limit is exceeded. A skipped or failed check is reported as not analyzed, not as a clean result. This check does not repair intersections.

## Viewport controls

- Diagnose and Show runs a new scan and adds temporary viewport markers.
- Viewport Category filters the overlay and sets the category used by Select.
- Select switches the active object to Edit Mode and selects matching vertices, edges, or faces.
- Focus centers a 3D View on the current selection.
- Clear Markers removes only the temporary overlay. It does not edit seams or mesh data.
- A geometry update invalidates the finding indices and removes the overlay. Run diagnosis again before selecting those findings.

For large categories, the viewport draws a bounded sample to control GPU memory and draw time. Counts and Select still use every finding.

The overlay uses a temporary SpaceView3D draw handler. It is removed when cleared, when the diagnosed mesh changes, when a new file loads, or when the add-on unregisters.

## Repair on Copy

Repair on Copy creates a single-user mesh copy and preserves the source mesh. It welds vertices using the existing Merge Distance setting, then applies the enabled safe cleanup actions: loose geometry, degenerate faces, zero-length edges, duplicate faces, optional small components, optional small-hole filling, and normal recalculation.

The output stores before/after reports and repair counts. The source is hidden after success to avoid coincident surfaces; it remains in the scene and can be unhidden. Blender Undo can remove the generated copy and restore the prior scene state.

Non-manifold edges and vertices are diagnosed but are not automatically repaired. Automatic welding, splitting, or closing can change a valid open surface or destroy a scan. Review the report and use a dedicated modeling operation for those cases.

## Limits

The diagnostics use the object's local units. Adjust Duplicate Distance for the model's scale. Detailed duplicate checks add CPU work on large meshes. Self-intersection checks have a face limit and can require additional memory. The original topology remains the final authority for production use; these checks do not certify a mesh as universally suitable for every remesher or game engine.
