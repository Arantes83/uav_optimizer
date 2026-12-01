"""Pure helpers for the official AutoRemesher command-line interface."""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
from pathlib import Path


AUTOREMESHER_VERSION = "1.2.0"
AUTOREMESHER_COMMIT = "d9ef96bd72f0b134dd7e51acf5904f32a5679704"
AUTOREMESHER_REPOSITORY = "https://github.com/huxingyi/autoremesher"
WINDOWS_RUNTIME_RELATIVE_PATH = Path(
    "third_party",
    "autoremesher",
    "runtime",
    "windows-x64",
    AUTOREMESHER_VERSION,
    "autoremesher.exe",
)
WINDOWS_MESHFORGE_RUNTIME_RELATIVE_PATH = Path(
    "third_party",
    "autoremesher",
    "runtime",
    "windows-x64",
    "meshforge",
    AUTOREMESHER_VERSION,
    "meshforge_autoremesher.exe",
)


def resolve_target_quads(
    mode,
    current_triangle_equivalent,
    surface_area_m2,
    target_quad_count,
    target_ratio,
    target_density,
):
    """Convert MeshForge target modes to AutoRemesher's native quad target."""
    mode = str(mode).upper()
    if mode in {"QUAD_COUNT", "COUNT"}:
        target = int(target_quad_count)
    elif mode == "RATIO":
        ratio = min(1.0, max(0.001, float(target_ratio)))
        target = int(round(max(1, int(current_triangle_equivalent)) * ratio / 2.0))
    elif mode == "DENSITY":
        area = float(surface_area_m2)
        density = float(target_density)
        if area <= 0.0:
            raise ValueError("The evaluated mesh has no measurable surface area.")
        if density <= 0.0:
            raise ValueError("Target quad density must be greater than zero.")
        target = int(round(area * density))
    else:
        raise ValueError(f"Unsupported AutoRemesher target mode: {mode}")

    return max(4, target)


def calculate_face_metrics(face_vertex_counts, target_quads, tolerance_percent=5.0):
    """Return face composition and quad-target error for an imported mesh."""
    sizes = [int(size) for size in face_vertex_counts]
    face_count = len(sizes)
    quad_count = sum(1 for size in sizes if size == 4)
    triangle_count = sum(1 for size in sizes if size == 3)
    ngon_count = sum(1 for size in sizes if size > 4)
    other_face_count = face_count - quad_count - triangle_count - ngon_count
    triangle_equivalent_count = sum(max(0, size - 2) for size in sizes if size >= 3)
    target = int(target_quads)
    tolerance = max(0.0, float(tolerance_percent))
    if target <= 0:
        raise ValueError("Target quad count must be greater than zero.")

    error_percent = abs(quad_count - target) / target * 100.0
    return {
        "face_count": face_count,
        "quad_count": quad_count,
        "triangle_count": triangle_count,
        "ngon_count": ngon_count,
        "other_face_count": other_face_count,
        "non_quad_count": face_count - quad_count,
        "triangle_equivalent_count": triangle_equivalent_count,
        "quad_percent": (quad_count / face_count * 100.0) if face_count else 0.0,
        "target_quad_count": target,
        "target_error_percent": error_percent,
        "tolerance_percent": tolerance,
        "within_tolerance": error_percent <= tolerance,
    }


def _number(value):
    return format(float(value), ".12g")


def build_cli_args(
    executable,
    input_path,
    output_path,
    report_path,
    target_quads,
    edge_scaling,
    sharp_edge_degrees,
    smooth_normal_degrees,
    adaptivity,
    anisotropy,
):
    """Build argv using only documented flags from upstream AutoRemesher."""
    return [
        os.fspath(executable),
        "--input",
        os.fspath(input_path),
        "--output",
        os.fspath(output_path),
        "--report",
        os.fspath(report_path),
        "--target-quads",
        str(max(4, int(target_quads))),
        "--edge-scaling",
        _number(edge_scaling),
        "--sharp-edge",
        _number(sharp_edge_degrees),
        "--smooth-normal",
        _number(smooth_normal_degrees),
        "--adaptivity",
        _number(adaptivity),
        "--anisotropy",
        _number(anisotropy),
    ]


def _windows_short_path(path):
    if sys.platform != "win32":
        return None
    try:
        get_short_path = ctypes.windll.kernel32.GetShortPathNameW
    except (AttributeError, OSError):
        return None

    buffer = ctypes.create_unicode_buffer(32768)
    length = get_short_path(str(path), buffer, len(buffer))
    if length <= 0 or length >= len(buffer):
        return None
    return buffer.value


def to_legacy_cli_path(path, platform=None, short_path_resolver=None):
    """Return an AutoRemesher-compatible path, avoiding Windows ANSI-path failures."""
    value = os.fspath(path)
    platform = platform or sys.platform
    if value.isascii() or platform != "win32":
        return value

    resolver = short_path_resolver or _windows_short_path
    short_path = resolver(value)
    if short_path and str(short_path).isascii():
        return str(short_path)

    raise UnicodeError(
        "AutoRemesher 1.2.0 cannot open Windows paths with Unicode characters. "
        "Windows did not provide an ASCII short-path alias for the temporary folder."
    )


def resolve_executable(addon_dir, manual_path="", platform=None):
    """Resolve the manual override, bundled MeshForge build, then official fallback."""
    platform = platform or sys.platform
    addon_dir = Path(addon_dir)
    if str(manual_path).strip():
        expanded = os.path.expandvars(os.path.expanduser(str(manual_path).strip()))
        manual = Path(expanded)
        if not manual.is_absolute():
            manual = addon_dir / manual
        return manual.resolve() if manual.is_file() else None

    if platform == "win32":
        candidates = [
            addon_dir / WINDOWS_MESHFORGE_RUNTIME_RELATIVE_PATH,
            addon_dir / WINDOWS_RUNTIME_RELATIVE_PATH,
        ]
    elif platform.startswith("linux"):
        candidates = [
            addon_dir / "third_party" / "autoremesher" / "runtime" / "linux-x64" / AUTOREMESHER_VERSION / "autoremesher"
        ]
    elif platform == "darwin":
        candidates = [
            addon_dir / "third_party" / "autoremesher" / "runtime" / "macos-arm64" / AUTOREMESHER_VERSION / "autoremesher",
            addon_dir / "third_party" / "autoremesher" / "runtime" / "macos-x64" / AUTOREMESHER_VERSION / "autoremesher",
        ]
    else:
        candidates = []

    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def parse_cli_report(text):
    """Read the stable count and time fields written by AutoRemesher 1.2.0."""
    patterns = {
        "quad_count": r"^\s*Quads:\s*(\d+)\s*$",
        "non_quad_count": r"^\s*Non-quads:\s*(\d+)\s*$",
        "vertex_count": r"^\s*Vertices:\s*(\d+)\s*$",
        "elapsed_seconds": r"^\s*Time:\s*([0-9]+(?:\.[0-9]+)?)\s*(?:seconds|s)\s*$",
    }
    result = {}
    source = str(text or "")
    for key, pattern in patterns.items():
        match = re.search(pattern, source, flags=re.MULTILINE | re.IGNORECASE)
        if match is None:
            result[key] = None
        elif key == "elapsed_seconds":
            result[key] = float(match.group(1))
        else:
            result[key] = int(match.group(1))
    return result


def start_process(argv, cwd, log_path, env=None):
    """Start a process without a shell and send both output streams to a log."""
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle = open(log_path, "w", encoding="utf-8", errors="replace")
    process_env = os.environ.copy()
    if env:
        process_env.update({str(key): str(value) for key, value in env.items()})

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        process = subprocess.Popen(
            [os.fspath(part) for part in argv],
            cwd=os.fspath(cwd) if cwd else None,
            env=process_env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            shell=False,
            creationflags=creationflags,
        )
    except Exception:
        log_handle.close()
        raise
    return process, log_handle


def terminate_process(process, grace_seconds=2.0):
    """Terminate a child safely and force-kill it when the grace period expires."""
    if process is None or process.poll() is not None:
        return None if process is None else process.returncode

    process.terminate()
    try:
        return process.wait(timeout=max(0.0, float(grace_seconds)))
    except subprocess.TimeoutExpired:
        process.kill()
        return process.wait(timeout=5.0)
