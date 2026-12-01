# Third-party license audit

This audit covers the Windows x64 Blender test ZIP. It records what was checked during the AutoRemesher build. It does not approve a public release.

## AutoRemesher runtime built for MeshForge

The executable is built from the official AutoRemesher repository at pinned commit `d9ef96bd72f0b134dd7e51acf5904f32a5679704`. The runtime folder includes the upstream MIT license, acknowledgement file, and notice. The executable is a MeshForge headless front end over the upstream algorithm sources. Its source and the MeshForge GPL-3.0 license are included in the package.

The runtime includes `tbb.dll` and the Apache-2.0 license from the pinned TBB source. It also includes `msvcp140.dll`, `vcruntime140.dll`, and `vcruntime140_1.dll`, copied unmodified from the Visual Studio 2026 x64 Redistributable directory. The runtime folder includes Microsoft's `Redist.txt` notice. Microsoft limits redistribution to licensed Visual Studio users and its license terms.

The headless executable has no Qt imports. The Qt DLLs and plugins used to validate the upstream GUI/CLI build are not in the package.

## Components already present in the add-on

The package also contains native and Python components that were already in the repository before this build:

- `quadwild_lib/*.dll` and its configuration files. The official QuadWild project identifies its source as GPL-3.0. The repository does not record the exact source revision or corresponding source for these DLLs. The project GPL text is included, but that does not establish that it is the matching source for those binaries.
- `uvpm3_vendor/` Python files used by the optional UVPackmaster bridge. The repository does not include their upstream provenance or a separate license notice. The proprietary UVPackmaster engine is not included; users install and license it separately.
- `uvpack_lib/*.dll` is the project's native packer. Its source is in `uvpack_cpp/`, and the project's GPL-3.0 text is included.

The missing QuadWild binary provenance and UVPM vendor notices remain unresolved. Do not use this test ZIP for public redistribution until those records are confirmed and the required matching source and notices are added. This build does not add, replace, or modify those existing components.
