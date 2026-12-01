"""Format-aware export helpers with runtime operator discovery."""

import hashlib
import json
import os
import shlex
import struct
from urllib.parse import unquote, urlsplit


FORMAT_EXTENSIONS = {
    "FBX": ".fbx",
    "GLTF": ".gltf",
    "GLB": ".glb",
    "OBJ": ".obj",
}

_OPERATOR_PATHS = {
    "FBX": (("export_scene", "fbx"),),
    "GLTF": (("export_scene", "gltf"),),
    "GLB": (("export_scene", "gltf"),),
    "OBJ": (("wm", "obj_export"), ("export_scene", "obj")),
}

_TEXTURE_DIRECTIVES = {
    "map_ka", "map_kd", "map_ks", "map_ke", "map_ns", "map_d",
    "map_pr", "map_pm", "map_ps", "map_bump", "bump", "norm",
    "disp", "decal", "refl",
}
_MTL_OPTION_ARGUMENTS = {
    "-blendu": 1, "-blendv": 1, "-boost": 1, "-bm": 1,
    "-cc": 1, "-clamp": 1, "-imfchan": 1, "-mm": 2,
    "-o": 3, "-s": 3, "-t": 3, "-texres": 1, "-type": 1,
}


def _operator_candidates(bpy, export_format):
    for module_name, operator_name in _OPERATOR_PATHS.get(export_format, ()):
        try:
            operator = getattr(getattr(bpy.ops, module_name), operator_name)
            rna = operator.get_rna_type()
            properties = {item.identifier: item for item in rna.properties}
            if "rna_type" in properties:
                properties.pop("rna_type")
            yield operator, properties, (module_name, operator_name)
        except (AttributeError, RuntimeError, TypeError):
            continue


def resolve_export_operator(bpy, export_format):
    return next(_operator_candidates(bpy, export_format), (None, {}, None))


def export_format_available(bpy, export_format):
    operator, _properties, _path = resolve_export_operator(bpy, export_format)
    return operator is not None


def export_parameter_available(bpy, export_format, parameter):
    _operator, properties, _path = resolve_export_operator(bpy, export_format)
    return parameter in properties


def _filtered(kwargs, properties):
    return {key: value for key, value in kwargs.items() if key in properties}


def _enum_choice(properties, key, preferred, fallback=None):
    prop = properties.get(key)
    if prop is None:
        return None
    try:
        valid = {item.identifier for item in prop.enum_items}
    except (AttributeError, TypeError):
        valid = set()
    for value in (preferred, fallback):
        if value is not None and (not valid or value in valid):
            return value
    return None


def _axis_values(target_engine):
    if target_engine == "UNREAL":
        return "-X", "Z"
    if target_engine in {"UNITY", "GODOT"}:
        return "-Z", "Y"
    return "-Z", "Y"


def _material_export_value(properties, enabled):
    prop = properties.get("export_materials")
    if prop is not None and getattr(prop, "type", "") == "BOOLEAN":
        return bool(enabled)
    return "EXPORT" if enabled else "NONE"


def build_operator_call(bpy, props, filepath):
    export_format = props.export_format
    operator, properties, operator_path = resolve_export_operator(bpy, export_format)
    if operator is None:
        raise RuntimeError(
            f"O exportador {export_format} não está disponível nesta instalação do Blender."
        )

    forward, up = _axis_values(props.target_engine)
    if export_format == "FBX":
        scale_mode = "FBX_SCALE_NONE" if props.target_engine == "UNREAL" else "FBX_SCALE_UNITS"
        kwargs = {
            "filepath": filepath,
            "check_existing": False,
            "filter_glob": "*.fbx",
            "use_selection": True,
            "global_scale": props.global_scale,
            "apply_unit_scale": True,
            "apply_scale_options": scale_mode,
            "bake_space_transform": False,
            "object_types": {"EMPTY", "MESH", "ARMATURE"},
            "use_mesh_modifiers": props.apply_modifiers,
            "use_mesh_modifiers_render": props.apply_modifiers,
            "mesh_smooth_type": "FACE",
            "use_tspace": props.export_tangents,
            "use_triangles": props.triangulate,
            "use_custom_props": props.use_custom_props,
            "add_leaf_bones": False,
            "primary_bone_axis": "Y",
            "secondary_bone_axis": "X",
            "use_armature_deform_only": True,
            "bake_anim": False,
            "path_mode": _enum_choice(
                properties,
                "path_mode",
                "COPY" if props.include_textures else "AUTO",
                "AUTO",
            ),
            "embed_textures": bool(props.embed_textures and props.include_textures),
            "batch_mode": "OFF",
            "use_batch_own_dir": True,
            "use_metadata": True,
            "axis_forward": forward,
            "axis_up": up,
        }
    elif export_format in {"GLTF", "GLB"}:
        desired_format = "GLB" if export_format == "GLB" else "GLTF_SEPARATE"
        selected_format = _enum_choice(properties, "export_format", desired_format)
        if selected_format is None:
            raise RuntimeError(
                f"O exportador glTF nao oferece o modo {desired_format} nesta instalacao."
            )
        kwargs = {
            "filepath": filepath,
            "check_existing": False,
            "export_format": selected_format,
            "export_selected": True,
            "export_apply": props.apply_modifiers,
            "export_tangents": props.export_tangents,
            "export_normals": True,
            "export_texcoords": True,
            "export_yup": True,
            "export_materials": _material_export_value(properties, props.include_textures),
            "export_image_format": "AUTO",
            "export_cameras": False,
            "export_lights": False,
            "export_animations": False,
            "export_skins": True,
            "export_morph": False,
        }
    else:
        forward_value = _enum_choice(
            properties, "forward_axis", forward, forward.replace("-", "NEGATIVE_")
        )
        up_value = _enum_choice(properties, "up_axis", up, up.replace("-", "NEGATIVE_"))
        modern_obj = operator_path == ("wm", "obj_export")
        kwargs = {
            "filepath": filepath,
            "check_existing": False,
            "export_selected_objects" if modern_obj else "use_selection": True,
            "apply_modifiers": props.apply_modifiers,
            "export_uv": True,
            "export_normals": True,
            "export_materials": _material_export_value(properties, props.include_textures),
            "export_triangulated_mesh" if modern_obj else "use_triangles": props.triangulate,
            "forward_axis": forward_value,
            "up_axis": up_value,
            "global_scale": props.global_scale,
            "path_mode": "RELATIVE",
        }

    return operator, _filtered(kwargs, properties), properties, operator_path


def _resolve_local_reference(base_dir, uri):
    parsed = urlsplit(uri)
    if parsed.scheme == "data":
        return None
    if parsed.scheme or parsed.netloc:
        raise RuntimeError(f"Referência externa não empacotada: {uri}")
    decoded = unquote(parsed.path)
    if not decoded:
        raise RuntimeError("O exportador gerou uma referência vazia.")
    path = os.path.normpath(os.path.join(base_dir, decoded.replace("/", os.sep)))
    try:
        inside_package = os.path.commonpath((os.path.abspath(base_dir), os.path.abspath(path))) == os.path.abspath(base_dir)
    except ValueError:
        inside_package = False
    if not inside_package:
        raise RuntimeError(f"A referência aponta para fora do pacote: {uri}")
    if not os.path.isfile(path):
        raise RuntimeError(f"Arquivo referenciado não encontrado: {uri}")
    return path


def _mtl_texture_filename(value):
    try:
        tokens = shlex.split(value, posix=True)
    except ValueError:
        tokens = value.strip().strip('"').split()
    index = 0
    while index < len(tokens) and tokens[index].startswith("-"):
        count = _MTL_OPTION_ARGUMENTS.get(tokens[index].lower())
        if count is None:
            index += 1
        else:
            index += count + 1
    if index >= len(tokens):
        return ""
    return " ".join(tokens[index:])


def validate_export_references(export_format, filepath):
    base_dir = os.path.dirname(filepath)
    references = []
    if export_format in {"GLTF", "GLB"}:
        if export_format == "GLTF":
            with open(filepath, "r", encoding="utf-8") as stream:
                document = json.load(stream)
        else:
            with open(filepath, "rb") as stream:
                header = stream.read(12)
                if len(header) != 12:
                    raise RuntimeError("O arquivo GLB nao tem um cabecalho completo.")
                magic, version, total_length = struct.unpack("<4sII", header)
                if magic != b"glTF" or version != 2 or total_length != os.path.getsize(filepath):
                    raise RuntimeError("O cabecalho GLB e invalido ou incompleto.")
                document = None
                while stream.tell() + 8 <= total_length:
                    chunk_length, chunk_type = struct.unpack("<II", stream.read(8))
                    chunk = stream.read(chunk_length)
                    if len(chunk) != chunk_length:
                        raise RuntimeError("O arquivo GLB tem um bloco incompleto.")
                    if chunk_type == 0x4E4F534A:
                        document = json.loads(chunk.decode("utf-8").rstrip(" \t\r\n\0"))
                        break
                if document is None:
                    raise RuntimeError("O arquivo GLB nao contem um bloco JSON.")
        for item in document.get("buffers", ()):
            uri = item.get("uri")
            if uri:
                references.append(uri)
        for item in document.get("images", ()):
            uri = item.get("uri")
            if uri:
                references.append(uri)
        local_references = []
        for uri in references:
            if _resolve_local_reference(base_dir, uri) is not None:
                local_references.append(uri)
        references = local_references
    elif export_format == "OBJ":
        material_files = []
        with open(filepath, "r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                stripped = line.strip()
                if stripped.lower().startswith("mtllib "):
                    raw = stripped[7:].strip().strip('"')
                    material_path = _resolve_local_reference(base_dir, raw)
                    material_files.append(material_path)
                    references.append(os.path.relpath(material_path, base_dir).replace(os.sep, "/"))
        for material_path in material_files:
            with open(material_path, "r", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    parts = line.strip().split(None, 1)
                    if len(parts) != 2 or parts[0].lower() not in _TEXTURE_DIRECTIVES:
                        continue
                    texture = _mtl_texture_filename(parts[1])
                    if texture:
                        references.append(os.path.relpath(
                            _resolve_local_reference(os.path.dirname(material_path), texture),
                            base_dir,
                        ).replace(os.sep, "/"))
    return references


def file_record(filepath, package_root):
    digest = hashlib.sha256()
    with open(filepath, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return {
        "path": os.path.relpath(filepath, package_root).replace(os.sep, "/"),
        "size_bytes": os.path.getsize(filepath),
        "sha256": digest.hexdigest(),
    }


def write_package_manifest(
    filepath, export_format, target_engine, objects, files, references, texture_profile=None
):
    document = {
        "manifest_format": 1,
        "package": "MeshForge UAV asset export",
        "target_engine": target_engine,
        "format": export_format,
        "primary_file": os.path.basename(filepath),
        "objects": [obj.name for obj in objects],
        "validated_local_references": references,
        "files": files,
    }
    if texture_profile is not None:
        document["texture_profile"] = texture_profile
    with open(filepath, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(document, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
