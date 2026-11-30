# AutoRemesher integration

MeshForge UAV calls the official AutoRemesher command-line program as a separate process. The integration uses the Windows x64 release `1.2.0`, pinned to upstream commit `d9ef96bd72f0b134dd7e51acf5904f32a5679704`.

The source mesh stays in the scene. MeshForge evaluates it, writes a temporary OBJ, runs AutoRemesher, imports the result, checks it, and adds it to a result collection. After success, Blender hides the source and selects the result. A failed run keeps the source and restores the previous selection.

## Install the runtime

The runtime is local and ignored by Git. From the add-on root, run:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_autoremesher.ps1
```

The installer downloads the pinned upstream ZIP. It checks the archive SHA-256, builds a sibling staging folder, and verifies each payload and the generated manifest before it activates the runtime. If the directory swap fails, it restores the prior runtime. If the rollback operation also fails, it keeps the old runtime in a backup folder and prints that path for manual recovery. The expected executable path is:

```text
third_party/autoremesher/runtime/windows-x64/1.2.0/autoremesher.exe
```

To use another official-compatible executable, set its path in **Edit > Preferences > Add-ons > MeshForge UAV > AutoRemesher Runtime**. An empty field selects the local runtime. The add-on currently discovers the local binary on Windows x64; the code has candidate paths for other platforms, but this package does not include those builds.

The release ZIP includes the runtime libraries. The project retains the upstream MIT license, acknowledgements, and notices under `third_party/autoremesher/licenses/`. The manifest records the upstream repository, version, commit, archive and file hashes, platform, license, dependencies, and upstream build instructions.

The official release already contains a working CLI, so this integration does not compile a fork or provide a custom driver. If rebuilding the upstream project is needed, use the pinned source and build instructions in `third_party/autoremesher/manifest.template.json`.

## Run a retopology

1. Select a mesh object in Object Mode.
2. Open **MeshForge UAV > Quad Retopology**.
3. Choose **AutoRemesher**.
4. Check the runtime status.
5. Choose a target mode and set the supported options.
6. Select **Run AutoRemesher**.

The operator processes the evaluated mesh, including evaluated modifiers. It uses world-space coordinates, recenters large coordinates for the CLI, and restores the original position and object transform on import. It writes the OBJ in chunks and polls the external process without holding Blender's UI. Blender imports and analyzes the finished OBJ on its main thread, so a very large result can still pause the UI during that final stage. Temporary OBJ and report files are removed after the run. A persistent combined stdout/stderr log is written under Blender's user data folder at `MeshForge UAV/AutoRemesher/logs`.

### Target modes

- **Quad Count** sends the requested number of quads to the native `--target-quads` option.
- **Ratio** converts the evaluated source's triangle-equivalent count to a quad target. It multiplies the count by the ratio and divides by two.
- **Density** multiplies Blender's evaluated polygon area in world-space square metres by the requested quads per square metre.
- **Target Tolerance** defaults to 5%. MeshForge reports the measured error and warns when it exceeds this value. The upstream target is approximate; MeshForge does not run repeated remeshes to force the result into tolerance.

### Native controls

The panel exposes options supported by the pinned CLI:

- **Edge Scaling** (`--edge-scaling`)
- **Sharp Edge Angle** (`--sharp-edge`)
- **Smooth Normal Angle** (`--smooth-normal`)
- **Adaptive Density** (`--adaptivity`)
- **Anisotropy** (`--anisotropy`)
- **Maximum Time**: MeshForge timeout for the export and external process

The upstream CLI does not expose separate controls for preserving boundaries, symmetry, or detail. The panel does not present these as supported switches. The integration does not fill holes or smooth the source automatically.

## Validation and output

The operator rejects empty input, loose edges or vertices, degenerate source faces, non-finite coordinates, and zero-area surfaces before starting the CLI. Open boundaries and non-manifold edges are measured and retained as input; AutoRemesher may change them. The imported result is rejected if it has no surface, loose geometry, degenerate faces, or no measurable area.

For density, MeshForge uses Blender's polygon areas and converts them through the object's world transform. This conversion assumes each polygon is planar. Warped non-planar n-gons can produce an approximate area.

After a successful run, the panel reports vertices, edges, faces, quads, triangles, n-gons, quad percentage, non-manifold edges, degenerate faces, connected components, surface area, quad density, target error, and elapsed time. Use **Export Metrics JSON** to save the run data. The report includes the source and result metrics, settings, upstream version and commit, native report, executable path, log path, and measurement notes.

The result uses the existing MeshForge pipeline metadata and can continue to UV unwrap, packing, baking, LOD, and engine export. The original source remains available as a bake reference. Blender OBJ transfer carries geometry; do not expect source materials, custom attributes, or UV maps to transfer to the remeshed result.

## Compatibility notes

- AutoRemesher `1.2.0` fails to read some Windows paths containing non-ASCII characters. MeshForge creates temporary paths with an ASCII prefix and uses a Windows short-path alias when needed. If Windows cannot provide that alias, the run stops with a clear error.
- Target counts are approximate. Check the actual quad count and error for each asset.
- The external process is isolated from Blender and can be cancelled. MeshForge also stops it when the configured timeout expires.
- Runtime status and logs help diagnose a missing executable or process failure. A successful process exit alone does not prove the imported mesh is suitable for a specific game asset; inspect important results before baking or export.

## Validation performed

The integration was exercised with Blender 4.5.10 LTS and the official runtime on synthetic meshes: subdivided cube, triangulated sphere, sharp cylinder, organic monkey, open terrain, disconnected components, and large world coordinates. Degenerate input and import failure were checked. The actual CLI was also tested with a path containing spaces.

Separate Blender smoke runs also completed QuadriFlow on a subdivided cube, QuadWild on a subdivided cube, and the QEM single-object processing path on a subdivided cube. These runs checked that the existing methods still produce output after add-on registration changes.

The tested small meshes did not meet the default 5% quad-count tolerance. MeshForge reported the actual count and target error. This is an observed limitation of approximate targets, not a test pass for target accuracy. The native UV pack operation completed without changing the tested UV layout. LOD preview and engine export were exercised; LOD generation and texture baking were not part of this validation run.

Run the add-on test suite from the repository root:

```powershell
python -m unittest discover -s tests -v
```

Run the Blender integration script with the Blender executable installed on the machine:

```powershell
& 'C:\Program Files\Blender Foundation\Blender 4.5\blender.exe' --background --python tests\blender\test_autoremesher_integration.py
```
