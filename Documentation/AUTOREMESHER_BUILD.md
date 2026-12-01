# AutoRemesher build and package

## Build inputs

The build uses the AutoRemesher source pinned at commit `d9ef96bd72f0b134dd7e51acf5904f32a5679704` from the official repository. The build script downloads that commit and its required submodules into the ignored `build/autoremesher/` folder.

The tested Windows setup was:

- Visual Studio 2026 Community `18.5.2`.
- MSVC toolset `14.50.35717`, compiler `19.50.35730`, x64.
- Windows SDK `10.0.26100.0`.
- CMake `4.5.1`.
- Qt `5.15.2` for MSVC 2019 x64, with `qmake` and `windeployqt`.
- Git with recursive submodule support.

The script finds Visual Studio with `vswhere.exe` and runs `vcvars64.bat`. It does not depend on a terminal that was opened from Developer PowerShell. It uses the installed Qt kit at `C:\Qt\5.15.2\msvc2019_64` when available. Pass `-QtRoot` or `-BuildRoot` to use another path.

## Build

From the repository root, run:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build_autoremesher.ps1
```

The script builds the pinned TBB dependency with CMake, then builds two Release x64 programs:

1. The upstream Qt command-line program. This is a compatibility reference and stays under `build/autoremesher/`.
2. The MeshForge headless command-line program. It calls the upstream AutoRemesher algorithms and reads and writes OBJ without Qt.

The build script checks that the headless executable has no Qt imports. It copies only imported runtime dependencies into:

```text
third_party/autoremesher/runtime/windows-x64/meshforge/1.2.0/
```

The runtime folder contains the executable, `tbb.dll`, the three required Microsoft C++ runtime DLLs, a hash manifest, and license files. The official local runtime at `third_party/autoremesher/runtime/windows-x64/1.2.0/` is not overwritten. The install ZIP does not include this larger Qt runtime.

## Package

After the build succeeds, run:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\package_meshforge.ps1
```

The script creates `dist/MeshForge_UAV_1.0.0_Windows_x64_AutoRemesher_Test.zip`. The archive has a top-level `uav_optimizer` folder for Blender's **Install from Disk** action. It includes the custom runtime and its notices, and excludes tests, build files, the official Qt runtime, and unrelated Git data. Use `-OutputZip` to select another output path and `-Force` to replace an existing ZIP.

## Local validation

The local comparison run generated six OBJ meshes and tested three executables at target budgets of 64 and 256 quads. The three executables were the official release, the upstream-source Qt CLI build, and the MeshForge headless build. It recorded output counts, run time, peak working set, and sampled symmetric surface distance. All 36 runs wrote both an OBJ and a report. A separate 500,000-triangle terrain run was terminated during processing.

The JSON report and test driver are local build artifacts. They are not included in the Blender ZIP. The comparison showed close results in most cases, but it did not prove identical output. Quad count is approximate, and a few cases differed by up to 26 quads. The user must test the ZIP in Blender with their own meshes.

## Distribution audit

The custom AutoRemesher runtime preserves its MIT license and upstream acknowledgements. The package also includes the TBB Apache-2.0 license and the Visual Studio Redistributable notice. The project license and the headless frontend source are included.

Some older components already present in the repository need more provenance before a public release. See [the third-party license audit](THIRD_PARTY_LICENSE_AUDIT.md). This ZIP is prepared for local Blender testing. It is not a public release package.
