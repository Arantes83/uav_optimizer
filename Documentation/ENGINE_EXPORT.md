# Engine export packages

MeshForge keeps the `uav.export_engine_asset` operator and checks Blender's registered exporters at runtime. It supports FBX, glTF JSON, binary glTF (GLB), and OBJ when the matching operator is available. The button is disabled when Blender has no exporter for the selected format.

## Engine targets

- **Unreal:** FBX uses the existing Z-up, `-X` forward preset. OBJ uses the equivalent axes when the active operator exposes them.
- **Unity:** FBX and OBJ use the Y-up, `-Z` forward preset.
- **Godot:** glTF/GLB are the preferred interchange formats. Blender's glTF exporter writes Y-up data. The target label does not change unsupported format options.
- **Generic:** uses common interchange settings.

The add-on filters each operator argument against its live RNA properties. This handles Blender builds where an exporter is absent or its operator options differ. The glTF add-on may need to be enabled or installed by the Blender user.

## Package contents and validation

The exporter writes into a temporary directory in the output folder. It checks the primary file and local references before it installs the package. If installation fails, it restores files that existed at the destination. A `<asset>.manifest.json` file records the engine, format, object names, file sizes, SHA-256 hashes, and validated local references.

- **FBX:** writes an `.fbx` file. The embed option appears only when the installed FBX operator exposes `embed_textures`. MeshForge copies referenced images when `Copy Material Textures` is enabled.
- **glTF:** writes a `.gltf`, its buffer, and external image files. The add-on checks each buffer and image URI.
- **GLB:** writes a `.glb` and checks its binary header and JSON chunk. Embedded data URIs need no sidecar file.
- **OBJ:** writes `.obj` and, when materials are enabled, `.mtl` plus its referenced textures. MeshForge checks material and image paths.

`Copy Material Textures` also controls whether glTF and OBJ export materials. Turning it off exports geometry without materials so the package does not point to source textures outside the package. Original images and material nodes are restored after export.

The optional **glTF ORM Sidecar** profile writes a separate `*_orm.png` beside the copied maps. Its channels are R = AO, G = Roughness, and B = Metallic. The image uses Non-Color space. Missing maps use AO = 1, Roughness = 1, or Metallic = 0. MeshForge samples the source maps with nearest-neighbor resampling and limits the sidecar to about four million pixels. The profile does not modify source images or material nodes. The manifest records the channels and defaults. Assign the sidecar in the target engine if its material workflow supports ORM maps.

The exporter preserves UV maps, normals, materials, and supported tangents. It evaluates modifiers only when the selected exporter has a matching option. It does not create Opacity maps. The bake stage still produces individual Albedo, AO, Normal, Roughness, Metallic, and Emission maps.

## Manual checks

Export a UV-mapped mesh with image textures in each available format. Open the glTF JSON, inspect the OBJ/MTL files, and confirm all listed sidecar files exist. Reopen the exported asset in Blender. For engine import checks, verify units, forward/up axes, material slots, UVs, tangents, LOD names, and texture color spaces in the target engine.

Runtime availability is authoritative. Blender may not ship or enable every exporter in every installation. MeshForge does not install exporters automatically.
