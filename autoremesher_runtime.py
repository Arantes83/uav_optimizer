"""Runtime discovery, temporary files and child-process support."""

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import tempfile
import uuid

import bpy

try:
    from . import autoremesher_core
except ImportError:
    import autoremesher_core


@dataclass(frozen=True)
class RuntimeStatus:
    executable: Path | None
    source: str
    message: str


def addon_directory():
    return Path(__file__).resolve().parent


def get_addon_preferences(context=None):
    context = context or bpy.context
    addon_key = __package__.split(".", 1)[0]
    addon = context.preferences.addons.get(addon_key)
    return addon.preferences if addon else None


def resolve_runtime(context=None, manual_path=None):
    """Return the configured executable or the relative local runtime."""
    if manual_path is None:
        preferences = get_addon_preferences(context)
        manual_path = getattr(preferences, "executable_path", "") if preferences else ""

    executable = autoremesher_core.resolve_executable(
        addon_directory(),
        manual_path=manual_path,
    )
    if executable is not None:
        if str(manual_path).strip():
            source = "manual"
            runtime_label = "manual executable"
        elif executable.name.casefold() == "meshforge_autoremesher.exe":
            source = "bundled"
            runtime_label = "bundled MeshForge build"
        else:
            source = "local"
            runtime_label = "official fallback"
        return RuntimeStatus(
            executable=executable,
            source=source,
            message=f"AutoRemesher {autoremesher_core.AUTOREMESHER_VERSION} ready ({runtime_label}).",
        )

    if str(manual_path).strip():
        return RuntimeStatus(
            executable=None,
            source="manual",
            message="The configured AutoRemesher executable does not exist or is not a file.",
        )

    return RuntimeStatus(
        executable=None,
        source="missing",
        message=(
            "The bundled AutoRemesher runtime is missing. Reinstall the Windows x64 MeshForge UAV package "
            "or set an external executable in Add-on Preferences."
        ),
    )


def create_working_directory():
    """Create safe OBJ paths; upstream 1.2.0 requires ASCII paths on Windows."""
    directory = tempfile.TemporaryDirectory(prefix="MeshForge AutoRemesher ")
    try:
        cli_directory = Path(autoremesher_core.to_legacy_cli_path(directory.name))
    except Exception:
        directory.cleanup()
        raise
    return directory, cli_directory


def create_log_path(object_name="mesh"):
    """Create a persistent user-data log path without using the object name."""
    log_root = bpy.utils.user_resource(
        'DATAFILES',
        path=os.path.join("MeshForge UAV", "AutoRemesher", "logs"),
        create=True,
    )
    if not log_root:
        raise RuntimeError("Blender could not create the AutoRemesher log folder.")
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Path(log_root) / f"autoremesher-{timestamp}-{uuid.uuid4().hex[:8]}.log"


def process_environment():
    """Select Qt's offscreen platform for the upstream CLI process."""
    return {"QT_QPA_PLATFORM": "offscreen"}


def start_autoremesher(executable, input_path, output_path, report_path, log_path, settings, cwd=None):
    """Start the official command line with a disk-backed combined log."""
    argv = autoremesher_core.build_cli_args(
        executable=executable,
        input_path=input_path,
        output_path=output_path,
        report_path=report_path,
        target_quads=settings["target_quads"],
        edge_scaling=settings["edge_scaling"],
        sharp_edge_degrees=settings["sharp_edge_degrees"],
        smooth_normal_degrees=settings["smooth_normal_degrees"],
        adaptivity=settings["adaptivity"],
        anisotropy=settings["anisotropy"],
    )
    return autoremesher_core.start_process(
        argv,
        cwd=cwd or Path(executable).parent,
        log_path=log_path,
        env=process_environment(),
    )


def read_process_log(log_path):
    try:
        return Path(log_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def parse_report_file(report_path):
    try:
        text = Path(report_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "", {}
    return text, autoremesher_core.parse_cli_report(text)


def stop_process(process, grace_seconds=2.0):
    return autoremesher_core.terminate_process(process, grace_seconds=grace_seconds)
