"""Capability checks, engine recommendations, and bounded retopology attempts."""

import math

import bpy

from . import autoremesher_runtime, geometry_classification, mesh_health


ENGINE_LABELS = {
    "QUADRIFLOW": "QuadriFlow",
    "QUADWILD": "QuadWild",
    "AUTOREMESHER": "AutoRemesher",
}


def available_engines(context):
    """Report only engines that are registered and ready for this Blender session."""
    engines = {}
    quadriflow = getattr(bpy.ops.object, "quadriflow_remesh", None)
    engines["QUADRIFLOW"] = {
        "available": quadriflow is not None,
        "reason": "Blender's native QuadriFlow operator is registered." if quadriflow else "Blender's QuadriFlow operator is not available.",
        "parameters": ["target_faces", "preserve_sharp", "preserve_boundary"],
        "interruptible": False,
    }

    quadwild = getattr(getattr(bpy.ops, "uav", None), "quadwild_retopo", None)
    engines["QUADWILD"] = {
        "available": quadwild is not None,
        "reason": "The bundled QuadWild operator is registered." if quadwild else "The QuadWild operator is not registered.",
        "parameters": ["target_triangle_equivalent", "sharp_angle", "solver_time_limit"],
        "interruptible": False,
    }

    runtime = autoremesher_runtime.resolve_runtime(context)
    engines["AUTOREMESHER"] = {
        "available": runtime.executable is not None,
        "reason": runtime.message,
        "parameters": ["target_quads", "adaptivity", "edge_scaling", "maximum_time"],
        "interruptible": True,
        "runtime_source": runtime.source,
    }
    return engines


def recommend_engine(context, obj, engines=None):
    """Recommend an available engine from topology readiness and input size."""
    engines = engines or available_engines(context)
    geometry_props = getattr(context.scene, "uav_geometry_props", None)
    classification = geometry_classification.classify_geometry(
        context,
        obj,
        manual_override=getattr(geometry_props, "manual_override", "AUTO"),
    )
    readiness = classification["readiness"]
    face_count = len(obj.data.polygons)
    risky = bool(
        readiness["non_manifold_edges"]
        or readiness["non_manifold_vertices"]
        or readiness["degenerate_faces"]
        or readiness["loose_edges"]
        or readiness["loose_vertices"]
    )
    scores = {engine: 0 for engine in ENGINE_LABELS}
    reasons = {engine: [] for engine in ENGINE_LABELS}

    if engines["AUTOREMESHER"]["available"]:
        scores["AUTOREMESHER"] += 4
        reasons["AUTOREMESHER"].append("the local CLI runtime is ready")
        if risky or readiness["boundary_edges"]:
            scores["AUTOREMESHER"] += 3
            reasons["AUTOREMESHER"].append("input has open or risky topology")
        if face_count >= 100_000:
            scores["AUTOREMESHER"] += 2
            reasons["AUTOREMESHER"].append("the input is large and the CLI supports a process timeout")

    if engines["QUADRIFLOW"]["available"]:
        scores["QUADRIFLOW"] += 2
        reasons["QUADRIFLOW"].append("the native operator is available")
        if not risky and not readiness["boundary_edges"]:
            scores["QUADRIFLOW"] += 3
            reasons["QUADRIFLOW"].append("the input passes the closed-manifold readiness checks")
        else:
            scores["QUADRIFLOW"] -= 4
            reasons["QUADRIFLOW"].append("open or non-manifold input can prevent topology changes")
        if face_count > 500_000:
            scores["QUADRIFLOW"] -= 1
            reasons["QUADRIFLOW"].append("large native calls block Blender until they return")

    if engines["QUADWILD"]["available"]:
        scores["QUADWILD"] += 1
        reasons["QUADWILD"].append("the bundled feature-aware engine is registered")
        if not risky and not readiness["boundary_edges"]:
            scores["QUADWILD"] += 3
            reasons["QUADWILD"].append("the input passes the closed-manifold readiness checks")
        else:
            scores["QUADWILD"] -= 5
            reasons["QUADWILD"].append("field tracing is at higher risk on open or non-manifold input")
        if face_count > 250_000:
            scores["QUADWILD"] -= 2
            reasons["QUADWILD"].append("the input is large for its synchronous field and ILP stages")

    class_label = classification["primary_label"]
    class_strength = classification["all_heuristic_scores"].get(class_label, 0.0)
    if classification["manual_override"] != "AUTO":
        class_strength = 100.0
    if class_strength >= 35.0:
        if class_label in {"ARCHITECTURE", "HARD_SURFACE"}:
            scores["QUADWILD"] += 2
            scores["QUADRIFLOW"] -= 1
            reasons["QUADWILD"].append(f"geometry label {class_label} supports testing the feature-aware engine")
        elif class_label == "ORGANIC":
            scores["QUADRIFLOW"] += 2
            reasons["QUADRIFLOW"].append("organic geometry heuristic supports testing QuadriFlow")
        elif class_label in {"SCAN_PHOTOGRAMMETRY", "VEGETATION", "MIXED_GEOMETRY"}:
            scores["AUTOREMESHER"] += 2
            reasons["AUTOREMESHER"].append(f"geometry label {class_label} supports the CLI's adaptive target controls")
        elif class_label == "TERRAIN":
            scores["AUTOREMESHER"] += 1
            scores["QUADRIFLOW"] += 1
            reasons["AUTOREMESHER"].append("terrain heuristic favors a bounded comparison with the CLI")
        if class_strength < 55.0 and classification["manual_override"] == "AUTO":
            for engine in reasons:
                reasons[engine].append(f"weak geometry heuristic label {class_label}; use as a tie-break only")

    candidates = [name for name, details in engines.items() if details["available"]]
    selected = max(candidates, key=lambda name: (scores[name], name == "AUTOREMESHER")) if candidates else None
    return {
        "engine": selected,
        "engine_label": ENGINE_LABELS.get(selected, "None"),
        "scores": scores,
        "reasons": reasons.get(selected, []) if selected else [],
        "readiness": {
            "status": readiness["status"],
            "faces": face_count,
            "boundary_edges": int(readiness["boundary_edges"]),
            "non_manifold_edges": int(readiness["non_manifold_edges"]),
            "non_manifold_vertices": int(readiness["non_manifold_vertices"]),
            "degenerate_faces": int(readiness["degenerate_faces"]),
            "loose_edges": int(readiness["loose_edges"]),
            "loose_vertices": int(readiness["loose_vertices"]),
        },
        "geometry_classification": classification,
    }


def choose_engine(preference, context, obj):
    engines = available_engines(context)
    if preference != "AUTO":
        if preference not in engines or not engines[preference]["available"]:
            reason = engines.get(preference, {}).get("reason", "Unknown engine.")
            raise RuntimeError(f"{ENGINE_LABELS.get(preference, preference)} is unavailable: {reason}")
        recommendation = recommend_engine(context, obj, engines)
        return preference, engines, recommendation

    recommendation = recommend_engine(context, obj, engines)
    if recommendation["engine"] is None:
        details = "; ".join(
            f"{ENGINE_LABELS[name]}: {engines[name]['reason']}" for name in ENGINE_LABELS
        )
        raise RuntimeError("No retopology engine is available. " + details)
    return recommendation["engine"], engines, recommendation


def build_attempts(engine, policy, target_quads, tolerance_percent, max_attempts, adaptivity=1.0):
    """Vary only targets or native parameters that the selected engine exposes."""
    target_quads = min(1_000_000, max(4, int(target_quads)))
    tolerance = min(0.5, max(0.0, float(tolerance_percent) / 100.0))
    max_attempts = max(1, min(5, int(max_attempts)))

    if policy == "STRICT_BUDGET":
        target_factors = [1.0]
    elif policy == "QUALITY_FIRST":
        target_factors = [1.0 + tolerance, 1.0, max(0.5, 1.0 - tolerance)]
    elif policy == "PERFORMANCE_FIRST":
        target_factors = [max(0.5, 1.0 - tolerance), 1.0]
    else:
        target_factors = [1.0, max(0.5, 1.0 - tolerance * 0.5), 1.0 + tolerance * 0.5]

    attempts = []
    seen = set()
    for index, factor in enumerate(target_factors[:max_attempts], start=1):
        target = min(1_000_000, max(4, int(round(target_quads * factor))))
        parameters = {"target_quads": target}
        if engine == "QUADRIFLOW":
            parameters["target_faces"] = target
        elif engine == "QUADWILD":
            parameters["target_triangle_equivalent"] = target * 2
        else:
            parameters["target_quads_override"] = target
            if index == 1 or policy in {"STRICT_BUDGET", "PERFORMANCE_FIRST"}:
                parameters["adaptivity_override"] = min(1.0, max(0.0, float(adaptivity)))
            else:
                direction = -1.0 if policy == "QUALITY_FIRST" else 1.0
                parameters["adaptivity_override"] = min(
                    1.0,
                    max(0.0, float(adaptivity) + direction * 0.15 * ((index + 1) // 2)),
                )
        signature = tuple(sorted(parameters.items()))
        if signature in seen:
            continue
        seen.add(signature)
        attempts.append({"index": index, "target_quads": target, "parameters": parameters})
    return attempts


def evaluate_candidate(context, source_obj, candidate_obj, target_quads, policy, elapsed_seconds, budget_seconds, tolerance_percent, sample_limit=512):
    """Compute a transparent ranking from topology, quad share, target error and sampled fidelity."""
    health = mesh_health.analyze_mesh_health(candidate_obj, detailed=True, check_intersections=False)
    mesh = candidate_obj.data
    face_count = len(mesh.polygons)
    quad_count = sum(1 for face in mesh.polygons if len(face.vertices) == 4)
    tri_count = sum(1 for face in mesh.polygons if len(face.vertices) == 3)
    ngon_count = face_count - quad_count - tri_count
    actual_quad_count = quad_count
    target_error = abs(actual_quad_count - max(1, int(target_quads))) / max(1, int(target_quads))
    edge_count = max(1, len(mesh.edges))
    vertex_count = max(1, len(mesh.vertices))
    topology_penalty = min(
        1.0,
        (int(health.non_manifold_edges) / edge_count) * 2.0
        + (int(health.non_manifold_vertices) / vertex_count)
        + (int(health.degenerate_faces) / max(1, face_count)) * 4.0
        + (int(health.loose_edges) / edge_count)
        + (int(health.loose_vertices) / vertex_count),
    )
    topology_score = 100.0 * (1.0 - topology_penalty)
    quad_score = 100.0 * quad_count / max(1, face_count)
    target_band = max(0.01, float(tolerance_percent) / 100.0)
    target_score = 100.0 * max(0.0, 1.0 - target_error / target_band)
    time_score = 100.0 * max(0.0, 1.0 - float(elapsed_seconds) / max(0.001, float(budget_seconds)))

    distance = mesh_quality_distance(context, source_obj, candidate_obj, sample_limit)
    fidelity_score = None
    if distance.get("status") == "sampled":
        rmse = float(distance["bidirectional"]["rmse"])
        scale = float(source_obj.dimensions.length)
        if math.isfinite(rmse) and math.isfinite(scale):
            scale = max(1e-6, scale)
            fidelity_score = 100.0 * math.exp(-rmse / (0.1 * scale))

    weights = {
        "STRICT_BUDGET": {"topology": 0.35, "quads": 0.25, "target": 0.20, "fidelity": 0.20},
        "ADAPTIVE_BUDGET": {"topology": 0.30, "quads": 0.20, "target": 0.20, "fidelity": 0.30},
        "QUALITY_FIRST": {"topology": 0.30, "quads": 0.15, "target": 0.10, "fidelity": 0.45},
        "PERFORMANCE_FIRST": {"topology": 0.15, "quads": 0.10, "target": 0.30, "time": 0.45},
    }.get(policy, {})
    terms = {"topology": topology_score, "quads": quad_score, "target": target_score}
    if fidelity_score is not None:
        terms["fidelity"] = fidelity_score
    if policy == "PERFORMANCE_FIRST":
        terms["time"] = time_score
    active_weights = {key: value for key, value in weights.items() if key in terms}
    score = sum(terms[key] * active_weights[key] for key in active_weights) / max(1e-12, sum(active_weights.values()))
    valid = bool(
        health.status != mesh_health.STATUS_FAILED
        and face_count > 0
        and not health.degenerate_faces
        and not health.loose_edges
        and not health.loose_vertices
    )
    return {
        "valid": valid,
        "score": score if valid else 0.0,
        "policy": policy,
        "formula": "weighted mean of topology, quad share, target fit, optional sampled fidelity, and policy time; see term scores and active weights",
        "term_scores": terms,
        "active_weights": active_weights,
        "target_quads": int(target_quads),
        "actual_quads": int(actual_quad_count),
        "target_error_percent": 100.0 * target_error,
        "quad_percent": 100.0 * quad_count / max(1, face_count),
        "face_counts": {"faces": face_count, "quads": quad_count, "triangles": tri_count, "n_gons": ngon_count},
        "topology": {
            "status": health.status,
            "boundary_edges": int(health.boundary_edges),
            "non_manifold_edges": int(health.non_manifold_edges),
            "non_manifold_vertices": int(health.non_manifold_vertices),
            "degenerate_faces": int(health.degenerate_faces),
            "loose_edges": int(health.loose_edges),
            "loose_vertices": int(health.loose_vertices),
            "components": int(health.component_count),
        },
        "fidelity": distance,
        "elapsed_seconds": float(elapsed_seconds),
        "omissions": [] if distance.get("status") == "sampled" else [distance.get("reason", "Surface comparison was unavailable.")],
    }


def mesh_quality_distance(context, source_obj, candidate_obj, sample_limit):
    from .mesh_quality import compare_mesh_surfaces

    return compare_mesh_surfaces(context, source_obj, candidate_obj, sample_limit=sample_limit)
