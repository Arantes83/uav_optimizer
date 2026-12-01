"""Geometry-aware seam segmentation for MeshForge UAV.

The first version builds charts on the mesh dual graph. It merges adjacent
faces in increasing feature-aware cost order, then marks chart boundaries as
seams. This is a deterministic heuristic, not a disk-topology guarantee.
"""

from __future__ import annotations

import math
import heapq
import time

import numpy as np


def _validate_inputs(
    face_count,
    edge_indices,
    face_a,
    face_b,
    edge_lengths,
    dihedral_angles,
    face_areas,
    existing_seams,
):
    if int(face_count) < 0:
        raise ValueError("face_count must be non-negative")
    face_count = int(face_count)
    arrays = {
        "edge_indices": np.asarray(edge_indices, dtype=np.int64).reshape(-1),
        "face_a": np.asarray(face_a, dtype=np.int64).reshape(-1),
        "face_b": np.asarray(face_b, dtype=np.int64).reshape(-1),
        "edge_lengths": np.asarray(edge_lengths, dtype=np.float64).reshape(-1),
        "dihedral_angles": np.asarray(dihedral_angles, dtype=np.float64).reshape(-1),
        "face_areas": np.asarray(face_areas, dtype=np.float64).reshape(-1),
        "existing_seams": np.asarray(existing_seams, dtype=np.bool_).reshape(-1),
    }
    edge_count = len(arrays["edge_indices"])
    for name in ("face_a", "face_b", "edge_lengths", "dihedral_angles", "existing_seams"):
        if len(arrays[name]) != edge_count:
            raise ValueError(f"{name} must have one value per manifold edge")
    if len(arrays["face_areas"]) != face_count:
        raise ValueError("face_areas must have one value per face")
    if edge_count and (
        np.any(arrays["face_a"] < 0)
        or np.any(arrays["face_a"] >= face_count)
        or np.any(arrays["face_b"] < 0)
        or np.any(arrays["face_b"] >= face_count)
    ):
        raise ValueError("edge face index is outside the mesh")
    if np.any(arrays["edge_lengths"] < 0.0) or np.any(arrays["face_areas"] < 0.0):
        raise ValueError("lengths and areas must be non-negative")
    for name in ("edge_lengths", "dihedral_angles", "face_areas"):
        if not np.all(np.isfinite(arrays[name])):
            raise ValueError(f"{name} contains a non-finite value")
    return face_count, arrays


def _find(parent, index):
    root = index
    while parent[root] != root:
        root = int(parent[root])
    while index != root:
        next_index = int(parent[index])
        parent[index] = root
        index = next_index
    return root


def _union(parent, root_area, first, second):
    first_root = _find(parent, first)
    second_root = _find(parent, second)
    if first_root == second_root:
        return False, first_root

    # Keep the larger root. This limits path depth and keeps area accumulation
    # stable when many small regions are absorbed by a large chart.
    if root_area[first_root] < root_area[second_root]:
        first_root, second_root = second_root, first_root
    parent[second_root] = first_root
    root_area[first_root] += root_area[second_root]
    root_area[second_root] = 0.0
    return True, first_root


def _feature_costs(
    edge_lengths,
    dihedral_angles,
    signed_dihedral_angles,
    narrowness,
    feature_angle,
    curvature_sensitivity,
    concavity_sensitivity,
    narrowness_sensitivity,
    seam_length_weight,
    feature_preservation_weight,
):
    if not len(edge_lengths):
        return np.empty(0, dtype=np.float64), 0.0

    mean_length = float(np.mean(edge_lengths))
    length_scale = max(mean_length, np.finfo(np.float64).eps)
    length_preference = edge_lengths / (edge_lengths + length_scale)

    angle_scale = max(math.radians(float(feature_angle)), math.radians(0.1))
    angle_feature = np.clip(dihedral_angles / angle_scale, 0.0, 2.0)
    curvature_proxy = np.clip(
        (dihedral_angles * length_scale / np.maximum(edge_lengths, 1e-12)) / angle_scale,
        0.0,
        2.0,
    )
    curvature_weight = float(np.clip(curvature_sensitivity, 0.0, 1.0))
    concavity_weight = float(np.clip(concavity_sensitivity, 0.0, 1.0))
    narrowness_weight = float(np.clip(narrowness_sensitivity, 0.0, 1.0))
    concavity_saliency = np.clip(
        np.maximum(-signed_dihedral_angles, 0.0) / angle_scale,
        0.0,
        2.0,
    )
    feature_saliency = (
        angle_feature * (
            1.0 - 0.25 * curvature_weight
            - 0.2 * concavity_weight
            - 0.15 * narrowness_weight
        )
        + curvature_proxy * (0.25 * curvature_weight)
        + concavity_saliency * (0.2 * concavity_weight)
        + narrowness * (0.15 * narrowness_weight)
    )
    costs = (
        1.0
        + float(np.clip(feature_preservation_weight, 0.0, 4.0)) * feature_saliency
        - float(np.clip(seam_length_weight, 0.0, 2.0)) * length_preference
    )
    # A small positive floor avoids negative costs while preserving their order.
    np.maximum(costs, 1e-6, out=costs)
    return costs, mean_length


def segment_face_graph(
    *,
    face_count,
    edge_indices,
    face_a,
    face_b,
    edge_lengths,
    dihedral_angles,
    face_areas,
    face_centers=None,
    signed_dihedral_angles=None,
    narrowness=None,
    existing_seams,
    fixed_seams=None,
    target_islands=8,
    feature_angle=60.0,
    curvature_sensitivity=0.5,
    concavity_sensitivity=0.35,
    narrowness_sensitivity=0.25,
    minimum_island_area=0.0,
    seam_length_weight=0.5,
    feature_preservation_weight=2.0,
    preserve_existing=True,
    deadline=None,
):
    """Partition manifold face adjacency and return seam edge indices.

    Inputs describe only two-face manifold edges. Boundary and non-manifold
    edges do not connect face regions. ``minimum_island_area`` is an absolute
    3D area in the mesh's local coordinate units.
    """
    face_count, arrays = _validate_inputs(
        face_count,
        edge_indices,
        face_a,
        face_b,
        edge_lengths,
        dihedral_angles,
        face_areas,
        existing_seams,
    )
    edge_indices = arrays["edge_indices"]
    face_a = arrays["face_a"]
    face_b = arrays["face_b"]
    edge_lengths = arrays["edge_lengths"]
    dihedral_angles = arrays["dihedral_angles"]
    face_areas = arrays["face_areas"]
    existing_seams = arrays["existing_seams"]
    signed_dihedral_angles = (
        np.zeros(len(edge_indices), dtype=np.float64)
        if signed_dihedral_angles is None
        else np.asarray(signed_dihedral_angles, dtype=np.float64).reshape(-1)
    )
    narrowness = (
        np.zeros(len(edge_indices), dtype=np.float64)
        if narrowness is None
        else np.asarray(narrowness, dtype=np.float64).reshape(-1)
    )
    if len(signed_dihedral_angles) != len(edge_indices) or len(narrowness) != len(edge_indices):
        raise ValueError("signed_dihedral_angles and narrowness must have one value per manifold edge")
    if not np.all(np.isfinite(signed_dihedral_angles)) or not np.all(np.isfinite(narrowness)):
        raise ValueError("concavity and narrowness signals must be finite")
    narrowness = np.clip(narrowness, 0.0, 2.0)
    fixed_seams = (
        np.zeros(len(edge_indices), dtype=np.bool_)
        if fixed_seams is None
        else np.asarray(fixed_seams, dtype=np.bool_).reshape(-1)
    )
    if len(fixed_seams) != len(edge_indices):
        raise ValueError("fixed_seams must have one value per manifold edge")

    if face_centers is None:
        face_centers = np.arange(face_count, dtype=np.float64).reshape((-1, 1))
    else:
        face_centers = np.asarray(face_centers, dtype=np.float64)
        if face_centers.ndim != 2 or len(face_centers) != face_count:
            raise ValueError("face_centers must have one row per face")
        if not np.all(np.isfinite(face_centers)):
            raise ValueError("face_centers contains a non-finite value")

    if face_count == 0:
        return {
            "seam_edge_indices": np.empty(0, dtype=np.int64),
            "face_labels": np.empty(0, dtype=np.int32),
            "chart_count": 0,
            "requested_chart_count": max(1, int(target_islands)),
            "effective_chart_target": 0,
            "source_component_count": 0,
            "seam_length": 0.0,
            "normalized_seam_length": 0.0,
            "mean_feature_saliency": 0.0,
            "mean_cut_feature_saliency": 0.0,
            "mean_concavity_saliency": 0.0,
            "mean_narrowness_saliency": 0.0,
        }

    started = time.perf_counter()
    merge_costs, mean_edge_length = _feature_costs(
        edge_lengths,
        dihedral_angles,
        signed_dihedral_angles,
        narrowness,
        feature_angle,
        curvature_sensitivity,
        concavity_sensitivity,
        narrowness_sensitivity,
        seam_length_weight,
        feature_preservation_weight,
    )
    feature_angle_rad = max(math.radians(float(feature_angle)), math.radians(0.1))
    curvature_weight = float(np.clip(curvature_sensitivity, 0.0, 1.0))
    angle_feature = np.clip(dihedral_angles / feature_angle_rad, 0.0, 2.0)
    curvature_proxy = np.clip(
        (dihedral_angles * max(mean_edge_length, 1e-12)
         / np.maximum(edge_lengths, 1e-12)) / feature_angle_rad,
        0.0,
        2.0,
    )
    concavity_saliency = np.clip(
        np.maximum(-signed_dihedral_angles, 0.0) / feature_angle_rad,
        0.0,
        2.0,
    )
    feature_saliency = (
        angle_feature * (
            1.0
            - 0.25 * curvature_weight
            - 0.2 * float(np.clip(concavity_sensitivity, 0.0, 1.0))
            - 0.15 * float(np.clip(narrowness_sensitivity, 0.0, 1.0))
        )
        + curvature_proxy * (0.25 * curvature_weight)
        + concavity_saliency * (0.2 * float(np.clip(concavity_sensitivity, 0.0, 1.0)))
        + narrowness * (0.15 * float(np.clip(narrowness_sensitivity, 0.0, 1.0)))
    )

    # Existing seams are barriers when preservation is enabled. Stable sorting
    # makes equal-cost results reproducible across runs.
    eligible = (~existing_seams if preserve_existing else np.ones(len(edge_indices), dtype=np.bool_))
    eligible &= ~fixed_seams
    eligible_positions = np.flatnonzero(eligible)
    if len(eligible_positions):
        order_local = np.lexsort((edge_indices[eligible_positions], merge_costs[eligible_positions]))
        ordered_positions = eligible_positions[order_local]
    else:
        ordered_positions = eligible_positions

    # Find graph components first. A component needs at least one seed because
    # a UV seam cannot connect disconnected source geometry.
    component_parent = np.arange(face_count, dtype=np.int64)
    component_area = np.asarray(face_areas, dtype=np.float64).copy()
    for index, position in enumerate(eligible_positions):
        if index % 8192 == 0 and deadline is not None and time.perf_counter() >= deadline:
            raise TimeoutError("Adaptive Seams reached its processing time limit")
        _union(component_parent, component_area, int(face_a[position]), int(face_b[position]))
    component_roots = np.fromiter(
        (_find(component_parent, i) for i in range(face_count)),
        dtype=np.int64,
        count=face_count,
    )
    _unique_components, component_ids = np.unique(component_roots, return_inverse=True)
    component_count = len(_unique_components)
    requested = max(1, min(int(target_islands), face_count))
    seed_count = max(requested, component_count)

    # Start each source component at its largest face. Additional seeds use
    # deterministic farthest-point sampling in world-space face centers.
    best_area = np.full(component_count, -np.inf, dtype=np.float64)
    np.maximum.at(best_area, component_ids, face_areas)
    best_face = np.full(component_count, face_count, dtype=np.int64)
    is_best = face_areas == best_area[component_ids]
    np.minimum.at(best_face, component_ids[is_best], np.flatnonzero(is_best))
    seed_faces = best_face.tolist()
    selected_seeds = np.zeros(face_count, dtype=np.bool_)
    selected_seeds[best_face] = True

    if seed_count > component_count:
        minimum_distance_sq = np.full(face_count, np.inf, dtype=np.float64)
        for index, seed in enumerate(seed_faces):
            if index % 64 == 0 and deadline is not None and time.perf_counter() >= deadline:
                raise TimeoutError("Adaptive Seams reached its processing time limit")
            delta = face_centers - face_centers[seed]
            distance_sq = np.einsum("ij,ij->i", delta, delta)
            np.minimum(minimum_distance_sq, distance_sq, out=minimum_distance_sq)
        while len(seed_faces) < seed_count:
            if deadline is not None and time.perf_counter() >= deadline:
                raise TimeoutError("Adaptive Seams reached its processing time limit")
            candidates = np.where(selected_seeds, -1.0, minimum_distance_sq)
            seed = int(np.argmax(candidates))
            if selected_seeds[seed]:
                break
            selected_seeds[seed] = True
            seed_faces.append(seed)
            delta = face_centers - face_centers[seed]
            distance_sq = np.einsum("ij,ij->i", delta, delta)
            np.minimum(minimum_distance_sq, distance_sq, out=minimum_distance_sq)
        seed_count = len(seed_faces)

    labels = np.full(face_count, -1, dtype=np.int32)
    distances = np.full(face_count, np.inf, dtype=np.float64)
    for seed_id, face_index in enumerate(seed_faces):
        labels[face_index] = seed_id
        distances[face_index] = 0.0

    # Compact CSR adjacency keeps memory bounded for scans and terrain meshes.
    if len(eligible_positions):
        csr_faces = np.concatenate((face_a[eligible_positions], face_b[eligible_positions]))
        csr_neighbors = np.concatenate((face_b[eligible_positions], face_a[eligible_positions]))
        csr_edge_positions = np.concatenate((eligible_positions, eligible_positions))
        csr_order = np.argsort(csr_faces, kind="stable")
        csr_neighbors = csr_neighbors[csr_order]
        csr_edge_positions = csr_edge_positions[csr_order]
        degrees = np.bincount(csr_faces, minlength=face_count)
        offsets = np.empty(face_count + 1, dtype=np.int64)
        offsets[0] = 0
        np.cumsum(degrees, out=offsets[1:])

        length_scale = max(mean_edge_length, 1e-12)
        seam_length_weight = float(np.clip(seam_length_weight, 0.0, 2.0))
        length_ratio = edge_lengths / length_scale
        length_traversal_discount = 1.0 / (1.0 + seam_length_weight * length_ratio)
        path_costs = np.maximum(edge_lengths, 1e-12) * (
            1.0 + float(np.clip(feature_preservation_weight, 0.0, 4.0)) * feature_saliency
        ) * length_traversal_discount
        queue = []
        for seed_id, face_index in enumerate(seed_faces):
            if degrees[face_index]:
                heapq.heappush(queue, (0.0, seed_id, face_index))
        pop_count = 0
        while queue:
            current_distance, seed_id, face_index = heapq.heappop(queue)
            if current_distance > distances[face_index] + 1e-12 or labels[face_index] != seed_id:
                continue
            pop_count += 1
            if pop_count % 8192 == 0 and deadline is not None and time.perf_counter() >= deadline:
                raise TimeoutError("Adaptive Seams reached its processing time limit")
            for adjacency_index in range(int(offsets[face_index]), int(offsets[face_index + 1])):
                neighbor = int(csr_neighbors[adjacency_index])
                edge_position = int(csr_edge_positions[adjacency_index])
                candidate_distance = current_distance + float(path_costs[edge_position])
                current_best = distances[neighbor]
                if (
                    candidate_distance < current_best - 1e-12
                    or (
                        abs(candidate_distance - current_best) <= 1e-12
                        and (labels[neighbor] < 0 or seed_id < labels[neighbor])
                    )
                ):
                    distances[neighbor] = candidate_distance
                    labels[neighbor] = seed_id
                    heapq.heappush(queue, (candidate_distance, seed_id, neighbor))
    if np.any(labels < 0):
        raise RuntimeError("Adaptive Seams could not assign every face to a chart")

    chart_count = seed_count
    minimum_area = max(0.0, float(minimum_island_area))
    if minimum_area > 0.0 and chart_count > component_count and len(ordered_positions):
        chart_parent = np.arange(chart_count, dtype=np.int64)
        chart_area = np.bincount(labels, weights=face_areas, minlength=chart_count).astype(np.float64)
        for index, position in enumerate(ordered_positions):
            if index % 8192 == 0 and deadline is not None and time.perf_counter() >= deadline:
                raise TimeoutError("Adaptive Seams reached its processing time limit")
            first_root = _find(chart_parent, int(labels[face_a[position]]))
            second_root = _find(chart_parent, int(labels[face_b[position]]))
            if first_root == second_root:
                continue
            if chart_area[first_root] < minimum_area or chart_area[second_root] < minimum_area:
                _union(chart_parent, chart_area, first_root, second_root)
        labels = np.fromiter(
            (_find(chart_parent, int(label)) for label in labels),
            dtype=np.int64,
            count=face_count,
        )
        _unique_labels, labels = np.unique(labels, return_inverse=True)
        chart_count = len(_unique_labels)
        labels = labels.astype(np.int32, copy=False)

    boundary = labels[face_a] != labels[face_b] if len(edge_indices) else np.zeros(0, dtype=np.bool_)
    seam_edge_indices = edge_indices[boundary]
    if np.any(fixed_seams):
        seam_edge_indices = np.concatenate((seam_edge_indices, edge_indices[fixed_seams]))
    if preserve_existing and np.any(existing_seams):
        seam_edge_indices = np.concatenate((seam_edge_indices, edge_indices[existing_seams]))
    seam_edge_indices = np.unique(seam_edge_indices.astype(np.int64, copy=False))

    seam_length = float(np.sum(edge_lengths[boundary]))
    total_area = float(np.sum(face_areas))
    normalized_seam_length = seam_length / max(math.sqrt(total_area), 1e-12)
    mean_cut_feature = float(np.mean(feature_saliency[boundary])) if np.any(boundary) else 0.0
    mean_feature = float(np.mean(feature_saliency)) if len(feature_saliency) else 0.0

    return {
        "seam_edge_indices": seam_edge_indices,
        "face_labels": labels.astype(np.int32, copy=False),
        "chart_count": chart_count,
        "requested_chart_count": requested,
        "effective_chart_target": seed_count,
        "source_component_count": component_count,
        "seam_length": seam_length,
        "normalized_seam_length": normalized_seam_length,
        "mean_feature_saliency": mean_feature,
        "mean_cut_feature_saliency": mean_cut_feature,
        "mean_concavity_saliency": float(np.mean(concavity_saliency)) if len(concavity_saliency) else 0.0,
        "mean_narrowness_saliency": float(np.mean(narrowness)) if len(narrowness) else 0.0,
        "elapsed_seconds": time.perf_counter() - started,
    }


def score_uv_candidate(uv_stats, segmentation, target_islands):
    """Return a bounded, documented heuristic score for unwrap candidates."""
    face_count = max(1, int(uv_stats.get("faces", 1)))
    avg_stretch = max(0.0, float(uv_stats.get("avg_stretch", 0.0)))
    density_values = [
        max(0.0, float(uv_stats.get("min_density", 0.0))),
        max(0.0, float(uv_stats.get("max_density", 0.0))),
    ]
    average_density = max(1e-12, float(uv_stats.get("avg_density", 0.0)))
    density_variation = (density_values[1] - density_values[0]) / average_density
    island_penalty = abs(int(uv_stats.get("islands", 0)) - max(1, int(target_islands))) / max(
        1, int(target_islands)
    )
    feature_saliency = float(segmentation.get("mean_feature_saliency", 0.0))
    cut_saliency = float(segmentation.get("mean_cut_feature_saliency", 0.0))
    bad_cut_penalty = max(0.0, feature_saliency - cut_saliency)
    invalid_uv_faces = int(uv_stats.get("flipped", 0)) + int(uv_stats.get("degenerate_uv_faces", 0))
    invalid_penalty = 1000.0 * invalid_uv_faces / face_count

    terms = {
        "distortion": math.log1p(avg_stretch),
        "normalized_seam_length": float(segmentation.get("normalized_seam_length", 0.0)),
        "island_fragmentation": island_penalty,
        "feature_cut_penalty": bad_cut_penalty,
        "density_variation": max(0.0, density_variation),
        "invalid_uv_penalty": invalid_penalty,
    }
    score = (
        terms["distortion"]
        + 0.5 * terms["normalized_seam_length"]
        + 0.25 * terms["island_fragmentation"]
        + 0.5 * terms["feature_cut_penalty"]
        + 0.25 * terms["density_variation"]
        + terms["invalid_uv_penalty"]
    )
    return {"score": float(score), "terms": terms}
