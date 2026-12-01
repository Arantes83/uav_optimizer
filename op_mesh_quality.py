"""Mesh quality analysis and report export operators."""

import csv
import json
import os

import bpy
from bpy.props import EnumProperty, StringProperty
from bpy.types import Operator

from .mesh_quality import analyze_mesh_quality, format_quality_summary, mesh_signature


def _safe_filename(value):
    result = "".join(character if character.isalnum() or character in "._-" else "_" for character in value)
    return result.strip("._") or "mesh"


def _csv_metadata(metric_path, report):
    lowered = metric_path.casefold()
    if lowered.startswith("comparison."):
        return "world-space Blender units", report.get("comparison", {}).get("method", "sampled surface distance")
    if "density" in lowered:
        return "UV units per local mesh unit", "sqrt(UV area / local 3D area)"
    if "aspect_ratio" in lowered or "skewness" in lowered or "regularity" in lowered or "rate" in lowered or "percent" in lowered:
        return "dimensionless", report.get("formula_version", "")
    if lowered.startswith("geometry.face_types") or lowered.startswith("geometry.vertex_valence") or lowered.startswith("counts."):
        return "count", "direct mesh topology count"
    if "margin" in lowered:
        return "UV units or texels", report.get("uv", {}).get("island_margin", {}).get("method", "bounded island AABB estimate")
    if lowered.startswith("topology."):
        return "count or status", "MeshForge mesh health diagnosis"
    return "", report.get("formula_version", "")


def _flatten_csv_rows(value, prefix=""):
    if isinstance(value, dict):
        for key in sorted(value):
            child_path = f"{prefix}.{key}" if prefix else key
            yield from _flatten_csv_rows(value[key], child_path)
    elif isinstance(value, list):
        yield prefix, json.dumps(value, ensure_ascii=False, allow_nan=False)
    elif value is None:
        yield prefix, ""
    elif isinstance(value, bool):
        yield prefix, str(value).lower()
    else:
        yield prefix, value


def _update_quality_export_filter(self, _context):
    self.filter_glob = "*.csv" if self.file_format == "CSV" else "*.json"


class UAV_OT_analyze_mesh_quality(Operator):
    """Analyze topology, face quality, UVs, and an optional reference surface."""

    bl_idname = "uav.analyze_mesh_quality"
    bl_label = "Analyze Mesh Quality"
    bl_description = "Measure topology, face shape, UV quality, and optional bidirectional surface distance"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        return context.active_object is not None and context.active_object.type == "MESH"

    def execute(self, context):
        props = context.scene.uav_quality_props
        obj = context.active_object
        try:
            report = analyze_mesh_quality(
                context,
                obj,
                reference_obj=props.reference_object,
                sample_limit=props.sample_limit,
                texel_resolution=props.uv_texel_resolution,
                profile=props.score_profile,
            )
            encoded = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            summary = format_quality_summary(report)
            props.last_report_json = encoded
            props.last_summary = summary
            props.last_mesh_signature = report["mesh_signature"]
            props.last_report_ok = True
            self.report({"INFO"}, summary)
            return {"FINISHED"}
        except Exception as exc:
            props.last_report_ok = False
            props.last_report_json = ""
            props.last_summary = ""
            self.report({"ERROR"}, f"Mesh quality analysis failed: {exc}")
            return {"CANCELLED"}


class UAV_OT_export_mesh_quality(Operator):
    """Write the last quality report as JSON or a flattened CSV."""

    bl_idname = "uav.export_mesh_quality"
    bl_label = "Export Mesh Quality Report"
    bl_description = "Export the current, non-stale mesh quality report"
    bl_options = {"REGISTER"}

    filepath: StringProperty(name="File Path", subtype="FILE_PATH")
    file_format: EnumProperty(
        name="Format",
        items=[
            ("JSON", "JSON", "Write the structured quality report"),
            ("CSV", "CSV", "Write one metric per row"),
        ],
        default="JSON",
        update=_update_quality_export_filter,
    )
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        props = getattr(context.scene, "uav_quality_props", None)
        return props is not None and bool(props.last_report_ok and props.last_report_json)

    def invoke(self, context, _event):
        props = context.scene.uav_quality_props
        try:
            report = json.loads(props.last_report_json)
            name = _safe_filename(report.get("object", "mesh"))
        except (TypeError, ValueError):
            name = "mesh"
        extension = ".csv" if self.file_format == "CSV" else ".json"
        if not self.filepath:
            base_dir = os.path.dirname(bpy.data.filepath) if bpy.data.filepath else bpy.app.tempdir
            self.filepath = os.path.join(base_dir, name + "_quality" + extension)
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        props = context.scene.uav_quality_props
        try:
            report = json.loads(props.last_report_json)
            obj = bpy.data.objects.get(report.get("object", ""))
            if obj is None or obj.type != "MESH":
                raise RuntimeError("The analyzed mesh no longer exists.")
            current_signature = mesh_signature(obj)
            if current_signature != props.last_mesh_signature:
                props.last_report_ok = False
                raise RuntimeError("The mesh or active UV map changed. Run the analysis again.")
            comparison = report.get("comparison", {})
            if comparison.get("status") == "sampled":
                reference_obj = bpy.data.objects.get(comparison.get("reference_object", ""))
                if (
                    reference_obj is None
                    or reference_obj.type != "MESH"
                    or mesh_signature(reference_obj) != comparison.get("reference_mesh_signature")
                ):
                    props.last_report_ok = False
                    raise RuntimeError("The reference mesh changed or was removed. Run the analysis again.")

            extension = ".csv" if self.file_format == "CSV" else ".json"
            filepath = bpy.path.abspath(self.filepath)
            root, current_extension = os.path.splitext(filepath)
            if current_extension.casefold() != extension:
                filepath = root + extension
            os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
            temporary_path = filepath + ".tmp"
            if self.file_format == "JSON":
                with open(temporary_path, "w", encoding="utf-8", newline="\n") as stream:
                    json.dump(report, stream, ensure_ascii=False, allow_nan=False, indent=2)
                    stream.write("\n")
            else:
                with open(temporary_path, "w", encoding="utf-8-sig", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(("metric", "value", "unit", "method", "formula_version"))
                    for metric, value in _flatten_csv_rows(report):
                        unit, method = _csv_metadata(metric, report)
                        writer.writerow((metric, value, unit, method, report.get("formula_version", "")))
            os.replace(temporary_path, filepath)
            props.last_report_path = filepath
            self.report({"INFO"}, f"Mesh quality report exported: {filepath}")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, f"Could not export mesh quality report: {exc}")
            return {"CANCELLED"}
