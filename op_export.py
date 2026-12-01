"""Multi-format asset export for the MeshForge UAV pipeline."""

import os
import re
import shutil
import tempfile
import time
from array import array

import bpy
from bpy.types import Operator
from . import export_core


_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tga", ".tif", ".tiff", ".exr", ".hdr"}
_PIPELINE_SUFFIX_RE = re.compile(r"(_LOD\d+|_PREP|_FASTDECIMATE|_TRUEQEM|_EDGELENGTH|_QEM_Simplified)$")


class ExportInstallRollbackError(RuntimeError):
    """Raised when staged-file rollback needs manual recovery."""


def _safe_name(value, fallback="asset"):
    name = _SAFE_NAME_RE.sub("_", (value or "").strip())
    name = name.strip("._")
    return name or fallback


def _canonical_pipeline_name(value):
    name = (value or "").strip()
    if not name:
        return ""

    while True:
        stripped = _PIPELINE_SUFFIX_RE.sub("", name)
        if stripped == name:
            break
        name = stripped
    return name


def _resolve_source_name(obj):
    visited = set()
    current = obj

    while current is not None and current.name not in visited:
        visited.add(current.name)
        source_name = current.get("uav_source_object") if hasattr(current, "get") else None
        if isinstance(source_name, str) and source_name:
            source_obj = bpy.data.objects.get(source_name)
            if source_obj is not None:
                current = source_obj
                continue
        break

    return _canonical_pipeline_name(current.name if current is not None else getattr(obj, "name", ""))


def _collection_candidates(name):
    base = (name or "").strip()
    if not base:
        return []
    canonical = _canonical_pipeline_name(base)
    candidates = [base]
    if canonical and canonical not in candidates:
        candidates.append(canonical)
    if canonical:
        for suffix in ("_LOD", "_LODs"):
            candidate = f"{canonical}{suffix}"
            if candidate not in candidates:
                candidates.append(candidate)
    return candidates


def _resolve_output_dir(props):
    if props.output_dir.strip():
        return bpy.path.abspath(props.output_dir.strip())
    if bpy.data.filepath:
        return os.path.dirname(os.path.abspath(bpy.data.filepath))
    return bpy.app.tempdir


def _find_lod_collection(context, props):
    collection_ref = getattr(props, "collection_ref", None)
    if collection_ref is not None:
        return collection_ref

    for candidate in _collection_candidates(props.collection_name):
        collection = bpy.data.collections.get(candidate)
        if collection is not None:
            return collection

    lod_props = getattr(context.scene, "uav_lod_props", None)
    if lod_props:
        for candidate in _collection_candidates(lod_props.lod_collection_name):
            collection = bpy.data.collections.get(candidate)
            if collection is not None:
                return collection

    active = context.active_object
    if active is not None:
        base_name = _resolve_source_name(active)
        for candidate in _collection_candidates(base_name):
            collection = bpy.data.collections.get(candidate)
            if collection is not None:
                return collection
    return None


def _objects_from_collection(collection):
    objects = []
    for obj in collection.all_objects:
        if obj.type in {"MESH", "ARMATURE", "EMPTY"}:
            objects.append(obj)
    return sorted(objects, key=_export_sort_key)


def _export_sort_key(obj):
    match = re.match(r"^(.+)_LOD(\d+)$", obj.name)
    if match:
        return (0, int(match.group(2)), obj.name)
    return (1, obj.name)


def _collect_export_objects(context, props):
    if props.scope == "ACTIVE":
        obj = context.active_object
        return [obj] if obj is not None and obj.type in {"MESH", "ARMATURE", "EMPTY"} else []

    if props.scope == "SELECTED":
        return [
            obj for obj in context.selected_objects
            if obj.type in {"MESH", "ARMATURE", "EMPTY"}
        ]

    collection = _find_lod_collection(context, props)
    if collection is None:
        return []
    return _objects_from_collection(collection)


def _default_asset_name(context, props, objects):
    if props.asset_name.strip():
        return _safe_name(props.asset_name)
    if props.scope == "LOD_COLLECTION":
        collection = _find_lod_collection(context, props)
        if collection is not None:
            return _safe_name(collection.name)
    if objects:
        return _safe_name(_resolve_source_name(objects[0]) or objects[0].name)
    return "uav_asset"


def _iter_image_nodes(node_tree, visited=None):
    if node_tree is None:
        return
    if visited is None:
        visited = set()
    pointer = node_tree.as_pointer()
    if pointer in visited:
        return
    visited.add(pointer)

    for node in node_tree.nodes:
        if node.type == "TEX_IMAGE" and getattr(node, "image", None) is not None:
            yield node.image
        elif node.type == "GROUP" and getattr(node, "node_tree", None) is not None:
            yield from _iter_image_nodes(node.node_tree, visited)


def _collect_material_images(objects):
    images = []
    seen = set()
    for obj in objects:
        if obj.type != "MESH":
            continue
        for slot in obj.material_slots:
            material = slot.material
            if material is None or material.node_tree is None:
                continue
            for image in _iter_image_nodes(material.node_tree):
                pointer = image.as_pointer()
                if pointer not in seen:
                    seen.add(pointer)
                    images.append(image)
    return images


def _capture_material_state(objects):
    state = {}
    for obj in objects:
        if obj.type != "MESH" or obj.data is None:
            continue
        state[obj.name] = list(obj.data.materials)
    return state


def _restore_material_state(state):
    for name, materials in state.items():
        obj = bpy.data.objects.get(name)
        if obj is None or obj.type != "MESH" or obj.data is None:
            continue
        obj.data.materials.clear()
        for material in materials:
            obj.data.materials.append(material)


def _propagate_lod_materials(objects):
    mesh_objects = [obj for obj in objects if obj.type == "MESH" and obj.data is not None]
    if len(mesh_objects) < 2:
        return None

    source_obj = next((obj for obj in mesh_objects if obj.name.endswith("_LOD0")), mesh_objects[0])
    template_materials = list(source_obj.data.materials)
    if not template_materials:
        return None

    state = _capture_material_state(mesh_objects)
    for obj in mesh_objects:
        if obj is source_obj:
            continue
        obj.data.materials.clear()
        for material in template_materials:
            obj.data.materials.append(material)
    return state


def _image_filename(image):
    raw_path = bpy.path.abspath(image.filepath) if image.filepath else ""
    raw_name = os.path.basename(raw_path) if raw_path else image.name
    stem, ext = os.path.splitext(raw_name)
    ext = ext.lower()
    if ext not in _IMAGE_EXTENSIONS:
        ext = ".png"
    return _safe_name(stem, fallback="texture") + ext


def _save_generated_image(image, target_path):
    original_path = getattr(image, "filepath_raw", "")
    original_format = getattr(image, "file_format", "PNG")
    _, ext = os.path.splitext(target_path)
    format_map = {
        ".jpg": "JPEG",
        ".jpeg": "JPEG",
        ".tga": "TARGA",
        ".tif": "TIFF",
        ".tiff": "TIFF",
        ".exr": "OPEN_EXR",
        ".hdr": "HDR",
    }
    try:
        image.filepath_raw = target_path
        image.file_format = format_map.get(ext.lower(), "PNG")
        image.save()
    finally:
        try:
            image.filepath_raw = original_path
            image.file_format = original_format
        except Exception:
            pass


def _restore_image_paths(image_state):
    for image, filepath, filepath_raw in image_state:
        try:
            image.filepath = filepath
            image.filepath_raw = filepath_raw
        except Exception:
            pass


def _stage_export_textures(objects, stage_dir, texture_subdir):
    texture_dir = os.path.join(stage_dir, _safe_name(texture_subdir, fallback="Textures"))
    copied = []
    image_state = []
    used_targets = set()
    try:
        for image in _collect_material_images(objects):
            os.makedirs(texture_dir, exist_ok=True)
            filename = _image_filename(image)
            target_path = os.path.join(texture_dir, filename)
            stem, ext = os.path.splitext(target_path)
            counter = 1
            while os.path.normcase(target_path) in used_targets:
                target_path = f"{stem}_{counter:02d}{ext}"
                counter += 1
            used_targets.add(os.path.normcase(target_path))

            source_path = bpy.path.abspath(image.filepath) if image.filepath else ""
            if source_path and os.path.isfile(source_path):
                shutil.copy2(source_path, target_path)
            else:
                _save_generated_image(image, target_path)
            if not os.path.isfile(target_path) or os.path.getsize(target_path) == 0:
                raise RuntimeError(f"A textura '{image.name}' não foi gravada no pacote.")

            image_state.append((image, image.filepath, image.filepath_raw))
            image.filepath = target_path
            image.filepath_raw = target_path
            copied.append(target_path)
    except Exception:
        _restore_image_paths(image_state)
        raise
    return texture_dir if copied else "", copied, image_state


def _create_gltf_orm_sidecar(objects, stage_dir, asset_name, texture_subdir):
    suffixes = {"AO": "_ao", "ROUGHNESS": "_roughness", "METALLIC": "_metallic"}
    defaults = {"AO": 1.0, "ROUGHNESS": 1.0, "METALLIC": 0.0}
    candidates = {key: [] for key in suffixes}
    for image in _collect_material_images(objects):
        stem = os.path.splitext(image.name)[0].casefold()
        for map_id, suffix in suffixes.items():
            if stem.endswith(suffix):
                candidates[map_id].append(image)
    if not any(candidates.values()):
        raise RuntimeError(
            "O perfil glTF ORM precisa de pelo menos um mapa baked com sufixo _ao, _roughness ou _metallic."
        )

    sources = {}
    dimensions = []
    used_defaults = []
    for map_id, images in candidates.items():
        if len(images) > 1:
            names = ", ".join(sorted(image.name for image in images))
            raise RuntimeError(f"Ha mais de um mapa {map_id} no material: {names}.")
        if not images:
            used_defaults.append(map_id)
            continue
        image = images[0]
        if image.size[0] <= 0 or image.size[1] <= 0 or not image.has_data:
            raise RuntimeError(f"O mapa {map_id} ({image.name}) nao tem pixels carregados.")
        color_space = getattr(image.colorspace_settings, "name", "")
        if color_space not in {"Non-Color", "Raw"}:
            raise RuntimeError(
                f"O mapa {image.name} precisa usar Non-Color ou Raw; encontrado: {color_space or 'desconhecido'}."
            )
        width, height = int(image.size[0]), int(image.size[1])
        pixels = array("f", [0.0]) * (width * height * 4)
        image.pixels.foreach_get(pixels)
        sources[map_id] = (width, height, pixels)
        dimensions.append((width, height))

    source_width = max((item[0] for item in dimensions), default=1)
    source_height = max((item[1] for item in dimensions), default=1)
    max_pixels = 4_194_304
    scale = min(1.0, (max_pixels / float(source_width * source_height)) ** 0.5)
    width = max(1, int(round(source_width * scale)))
    height = max(1, int(round(source_height * scale)))
    output_pixels = array("f", [0.0]) * (width * height * 4)

    for y in range(height):
        for x in range(width):
            out_index = (y * width + x) * 4
            for channel, map_id in enumerate(("AO", "ROUGHNESS", "METALLIC")):
                source = sources.get(map_id)
                if source is None:
                    value = defaults[map_id]
                else:
                    source_width, source_height, pixels = source
                    source_x = min(source_width - 1, x * source_width // width)
                    source_y = min(source_height - 1, y * source_height // height)
                    value = pixels[(source_y * source_width + source_x) * 4]
                output_pixels[out_index + channel] = min(1.0, max(0.0, value))
            output_pixels[out_index + 3] = 1.0

    texture_dir = os.path.join(stage_dir, _safe_name(texture_subdir, fallback="Textures"))
    os.makedirs(texture_dir, exist_ok=True)
    output_path = os.path.join(texture_dir, _safe_name(asset_name) + "_orm.png")
    image = bpy.data.images.new(
        name=_safe_name(asset_name) + "_ORM",
        width=width,
        height=height,
        alpha=True,
        float_buffer=False,
    )
    try:
        image.colorspace_settings.name = "Non-Color"
        image.pixels.foreach_set(output_pixels)
        image.filepath_raw = output_path
        image.file_format = "PNG"
        image.save()
    finally:
        bpy.data.images.remove(image)
    if not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
        raise RuntimeError("Nao foi possivel gravar o mapa ORM.")

    profile = {
        "name": "glTF ORM sidecar",
        "channels": {"R": "AO", "G": "Roughness", "B": "Metallic", "A": "1.0"},
        "colorspace": "Non-Color",
        "resampling": "nearest",
        "size": [width, height],
        "defaulted_channels": used_defaults,
        "material_nodes_rewired": False,
    }
    return output_path, profile


def _install_staged_files(stage_dir, output_dir):
    staged_files = []
    for root, _dirs, filenames in os.walk(stage_dir):
        for filename in filenames:
            source_path = os.path.join(root, filename)
            relative_path = os.path.relpath(source_path, stage_dir)
            if relative_path.startswith(".backup" + os.sep):
                continue
            staged_files.append((source_path, relative_path))

    backup_root = os.path.join(stage_dir, ".backup")
    backups = []
    installed = []
    try:
        for source_path, relative_path in staged_files:
            destination = os.path.join(output_dir, relative_path)
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            if os.path.exists(destination):
                backup = os.path.join(backup_root, relative_path)
                os.makedirs(os.path.dirname(backup), exist_ok=True)
                os.replace(destination, backup)
                backups.append((backup, destination))
            os.replace(source_path, destination)
            installed.append(destination)
    except Exception as install_error:
        rollback_errors = []
        for destination in reversed(installed):
            try:
                os.remove(destination)
            except OSError as exc:
                rollback_errors.append(f"{destination}: {exc}")
        for backup, destination in reversed(backups):
            try:
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                os.replace(backup, destination)
            except OSError as exc:
                rollback_errors.append(f"{destination}: {exc} (backup: {backup})")
        if rollback_errors:
            details = "\n".join(rollback_errors)
            raise ExportInstallRollbackError(
                f"A exportacao falhou e o rollback nao restaurou todos os arquivos. "
                f"Os backups foram mantidos em '{backup_root}'.\n{details}"
            ) from install_error
        raise


def _stash_context(context):
    return {
        "active_object": context.view_layer.objects.active,
        "selected_objects": list(context.selected_objects),
        "mode": context.object.mode if context.object is not None else "OBJECT",
    }


def _restore_context(context, state):
    try:
        if context.object is not None and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
    except Exception:
        pass

    bpy.ops.object.select_all(action="DESELECT")
    for obj in state["selected_objects"]:
        if obj is not None and obj.name in bpy.data.objects:
            obj.select_set(True)
    active = state["active_object"]
    if active is not None and active.name in bpy.data.objects:
        context.view_layer.objects.active = active

    if state["mode"] != "OBJECT" and context.view_layer.objects.active is not None:
        try:
            bpy.ops.object.mode_set(mode=state["mode"])
        except Exception:
            pass


class UAV_OT_export_engine_asset(Operator):
    """Export the processed asset through an available Blender file exporter."""

    bl_idname = "uav.export_engine_asset"
    bl_label = "Export Engine Asset"
    bl_description = "Export active, selected, or generated LOD assets as FBX, glTF, GLB, or OBJ packages"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return context.scene is not None

    def _validate(self, props, objects, output_dir):
        errors = []
        if not objects:
            errors.append("Nenhum objeto valido encontrado para exportacao.")
        if not output_dir:
            errors.append("Diretorio de saida invalido.")
        if props.export_format not in export_core.FORMAT_EXTENSIONS:
            errors.append(f"Formato de exportacao desconhecido: {props.export_format}.")
        elif not export_core.export_format_available(bpy, props.export_format):
            errors.append(
                f"O exportador {props.export_format} nao esta ativo nesta instalacao do Blender."
            )
        if props.texture_profile != "NONE":
            if props.texture_profile != "GLTF_ORM":
                errors.append(f"Perfil de textura desconhecido: {props.texture_profile}.")
            elif props.export_format not in {"GLTF", "GLB"}:
                errors.append("O perfil glTF ORM requer exportacao glTF ou GLB.")
            elif not props.include_textures:
                errors.append("O perfil glTF ORM requer Copy Material Textures ativo.")
        mesh_count = sum(1 for obj in objects if obj.type == "MESH")
        if mesh_count == 0:
            errors.append("A exportacao precisa conter pelo menos uma malha.")
        if props.export_tangents and props.export_format in {"FBX", "GLTF", "GLB"}:
            for obj in objects:
                if obj.type == "MESH" and obj.data.uv_layers.active is None:
                    errors.append(f"'{obj.name}' precisa de UV map ativo para exportar tangentes.")
        return errors

    def execute(self, context):
        props = context.scene.uav_export_props
        state = _stash_context(context)
        start_time = time.perf_counter()

        props.last_export_ok = False
        props.last_export_path = ""
        props.last_texture_dir = ""
        props.last_object_count = 0

        objects = _collect_export_objects(context, props)
        output_dir = _resolve_output_dir(props)
        asset_name = _default_asset_name(context, props, objects)
        extension = export_core.FORMAT_EXTENSIONS.get(props.export_format, "")
        filepath = os.path.join(output_dir, asset_name + extension)
        material_state = None
        image_state = []
        stage_dir = ""
        preserve_stage = False
        texture_profile_data = None

        errors = self._validate(props, objects, output_dir)
        if errors:
            for error in errors:
                self.report({"ERROR"}, error)
            return {"CANCELLED"}

        try:
            os.makedirs(output_dir, exist_ok=True)
            stage_dir = tempfile.mkdtemp(prefix=".meshforge_export_", dir=output_dir)
            staged_filepath = os.path.join(stage_dir, asset_name + extension)
            if context.object is not None and context.object.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")

            bpy.ops.object.select_all(action="DESELECT")
            for obj in objects:
                obj.select_set(True)
            context.view_layer.objects.active = next((obj for obj in objects if obj.type == "MESH"), objects[0])

            if props.scope == "LOD_COLLECTION":
                material_state = _propagate_lod_materials(objects)

            texture_dir = ""
            copied_textures = []
            if props.include_textures:
                texture_dir, copied_textures, image_state = _stage_export_textures(
                    objects, stage_dir, props.texture_subdir
                )
            if props.texture_profile == "GLTF_ORM":
                orm_path, texture_profile_data = _create_gltf_orm_sidecar(
                    objects, stage_dir, asset_name, props.texture_subdir
                )
                copied_textures.append(orm_path)

            operator, kwargs, _rna_properties, _operator_path = export_core.build_operator_call(
                bpy, props, staged_filepath
            )
            result = operator(**kwargs)
            if "FINISHED" not in set(result or ()):
                raise RuntimeError(f"O exportador terminou com o estado {result}.")
            if not os.path.isfile(staged_filepath) or os.path.getsize(staged_filepath) == 0:
                raise RuntimeError("O exportador nao criou o arquivo principal esperado.")

            references = export_core.validate_export_references(
                props.export_format, staged_filepath
            )
            staged_files = []
            for root, _dirs, filenames in os.walk(stage_dir):
                for filename in filenames:
                    candidate = os.path.join(root, filename)
                    if os.path.commonpath((os.path.abspath(stage_dir), os.path.abspath(candidate))) == os.path.abspath(stage_dir):
                        staged_files.append(candidate)
            file_records = [
                export_core.file_record(candidate, stage_dir)
                for candidate in sorted(staged_files)
            ]
            staged_manifest = os.path.join(stage_dir, asset_name + ".manifest.json")
            export_core.write_package_manifest(
                staged_manifest,
                props.export_format,
                props.target_engine,
                objects,
                file_records,
                references,
                texture_profile_data,
            )

            _restore_image_paths(image_state)
            image_state = []
            _install_staged_files(stage_dir, output_dir)

            props.last_export_ok = True
            props.last_export_path = filepath
            props.last_texture_dir = (
                os.path.join(output_dir, _safe_name(props.texture_subdir, fallback="Textures"))
                if copied_textures else ""
            )
            props.last_object_count = len(objects)
            props.last_export_time = time.perf_counter() - start_time

            self.report(
                {"INFO"},
                (
                    f"Exportado {asset_name}{extension} para {props.target_engine} "
                    f"({len(objects)} objeto(s), {len(copied_textures)} textura(s), "
                    f"{len(references)} referencia(s) verificada(s))"
                ),
            )
            return {"FINISHED"}
        except ExportInstallRollbackError as exc:
            preserve_stage = True
            self.report({"ERROR"}, str(exc))
            import traceback
            traceback.print_exc()
            return {"CANCELLED"}
        except Exception as exc:
            self.report({"ERROR"}, f"Exportacao falhou: {exc}")
            import traceback
            traceback.print_exc()
            return {"CANCELLED"}
        finally:
            _restore_image_paths(image_state)
            if material_state is not None:
                _restore_material_state(material_state)
            _restore_context(context, state)
            if stage_dir and os.path.isdir(stage_dir) and not preserve_stage:
                shutil.rmtree(stage_dir, ignore_errors=True)
