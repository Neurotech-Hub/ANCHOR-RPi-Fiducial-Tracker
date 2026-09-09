"""Global constellation search: automatic marker correspondence acquisition.

Matches detected blob candidates to the known 3D fiducial geometry with no
positional prior (hypothesize-and-verify):

1. anchor triples — a few well-spread marker triples chosen so any single
   marker dropout leaves at least one usable triple;
2. for every ordered candidate triple that survives cheap pixel-distance
   pruning, P3P yields up to four pose hypotheses;
3. each hypothesis is verified by projecting all markers, greedily matching
   the remaining candidates, LM-refining on the matched set, and scoring by
   reprojection RMS;
4. hypotheses are ranked by a confidence that discounts ambiguity (a rival
   hypothesis with a different correspondence and comparable RMS).

The search runs while the tracker has no pose lock (SETUP and LOST), so the
array can be acquired or re-acquired anywhere in the frame.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations, permutations

import cv2
import numpy as np

from ..config import ConstellationConfig, PoseConfig
from ..geometry import RigidTransform, rot_x, rotation_angle_deg
from ..models import BlobCandidate, CameraCalibration, HeadgearModel
from .pose import estimate_pose, project_points

# Head/array facing the camera: headgear +Z (toward camera per the headgear
# convention) is anti-parallel to the camera optical axis, which is Rx(180°).
NOMINAL_FACING = rot_x(np.pi)


@dataclass
class Hypothesis:
    transform: RigidTransform  # T_CH
    correspondences: dict[int, BlobCandidate] = field(default_factory=dict)
    rms_px: float = float("inf")
    confidence: float = 0.0

    @property
    def matched_count(self) -> int:
        return len(self.correspondences)


def anchor_triples(headgear: HeadgearModel) -> list[tuple[int, int, int]]:
    """Well-spread marker triples such that every marker is absent from at
    least one triple (any single dropout leaves a usable anchor)."""
    ids = headgear.marker_ids
    scored: list[tuple[float, tuple[int, int, int]]] = []
    for tri in combinations(ids, 3):
        a, b, c = (headgear.point_for(m) for m in tri)
        area = 0.5 * float(np.linalg.norm(np.cross(b - a, c - a)))
        scored.append((area, tri))
    scored.sort(key=lambda s: -s[0])

    chosen: list[tuple[int, int, int]] = []
    uncovered = set(ids)  # markers not yet absent from any chosen triple
    for _area, tri in scored:
        newly_covered = uncovered - set(tri)
        if not chosen or newly_covered:
            chosen.append(tri)
            uncovered -= newly_covered
        if not uncovered:
            break
    return chosen


def _pair_bounds_px(
    d_mm: float, focal_px: float, cfg: ConstellationConfig
) -> tuple[float, float]:
    """Plausible projected pixel distance range for a marker pair d_mm apart,
    over the working-distance range, with generous margins for tilt
    foreshortening (low side) and calibration error (high side)."""
    hi = focal_px * d_mm / cfg.min_distance_mm * 1.2
    lo = focal_px * d_mm / cfg.max_distance_mm * 0.2
    return lo, hi


def _greedy_match(
    projected: np.ndarray,
    marker_ids: list[int],
    candidates: list[BlobCandidate],
    gate_px: float,
) -> dict[int, BlobCandidate]:
    """Unique nearest-neighbour matching of projected markers to candidates."""
    pairs: list[tuple[float, int, int]] = []
    for mi, (u, v) in enumerate(projected):
        for ci, cand in enumerate(candidates):
            d = float(np.hypot(cand.u - u, cand.v - v))
            if d <= gate_px:
                pairs.append((d, mi, ci))
    pairs.sort(key=lambda p: (p[0], p[1], p[2]))
    matched: dict[int, BlobCandidate] = {}
    used_c: set[int] = set()
    used_m: set[int] = set()
    for _d, mi, ci in pairs:
        if mi in used_m or ci in used_c:
            continue
        used_m.add(mi)
        used_c.add(ci)
        matched[marker_ids[mi]] = candidates[ci]
    return matched


def _plausible_transform(t: RigidTransform, cfg: ConstellationConfig) -> bool:
    if not (cfg.min_distance_mm * 0.5 <= t.t[2] <= cfg.max_distance_mm * 1.5):
        return False
    tilt = rotation_angle_deg(NOMINAL_FACING.T @ t.R)
    return tilt <= cfg.max_rotation_deg


def search(
    candidates: list[BlobCandidate],
    headgear: HeadgearModel,
    calibration: CameraCalibration,
    cfg: ConstellationConfig,
    pose_cfg: PoseConfig,
) -> list[Hypothesis]:
    """Return hypotheses ranked by confidence (best first)."""
    cands = candidates[: cfg.max_candidates]
    if len(cands) < 3:
        return []

    focal_px = float(calibration.camera_matrix[0, 0])
    cand_uv = np.array([[c.u, c.v] for c in cands])
    # Pairwise candidate pixel distances (symmetric, computed once).
    diff = cand_uv[:, None, :] - cand_uv[None, :, :]
    cand_dist = np.linalg.norm(diff, axis=2)

    # Deduplicate by correspondence mapping; keep the best RMS per mapping.
    by_mapping: dict[tuple, Hypothesis] = {}

    for tri in anchor_triples(headgear):
        obj3 = np.ascontiguousarray(
            headgear.points_for(list(tri)), dtype=np.float64
        ).reshape(-1, 1, 3)
        d3 = [
            float(np.linalg.norm(headgear.point_for(tri[i]) - headgear.point_for(tri[j])))
            for i, j in ((0, 1), (1, 2), (0, 2))
        ]
        bounds = [_pair_bounds_px(d, focal_px, cfg) for d in d3]

        for ca, cb, cc in permutations(range(len(cands)), 3):
            ok = True
            for (i, j), (lo, hi) in zip(((ca, cb), (cb, cc), (ca, cc)), bounds):
                if not (lo <= cand_dist[i, j] <= hi):
                    ok = False
                    break
            if not ok:
                continue

            img3 = np.ascontiguousarray(cand_uv[[ca, cb, cc]], dtype=np.float64).reshape(-1, 1, 2)
            try:
                n, rvecs, tvecs = cv2.solveP3P(
                    obj3, img3, calibration.camera_matrix,
                    calibration.distortion_coefficients, flags=cv2.SOLVEPNP_P3P,
                )
            except cv2.error:
                continue
            for rvec, tvec in zip(rvecs[:n], tvecs[:n]):
                r_mat, _ = cv2.Rodrigues(rvec)
                hyp_t = RigidTransform(r_mat, np.asarray(tvec).reshape(3))
                if not _plausible_transform(hyp_t, cfg):
                    continue
                # Cheirality: every marker must be in front of the camera.
                if np.any(hyp_t.apply(headgear.points_mm)[:, 2] <= 0):
                    continue

                projected = project_points(headgear.points_mm, hyp_t, calibration)
                matched = _greedy_match(projected, headgear.marker_ids, cands, cfg.match_gate_px)
                if len(matched) < cfg.min_matched:
                    continue

                refined = estimate_pose(
                    {m: (c.u, c.v) for m, c in matched.items()},
                    headgear, calibration, pose_cfg, initial=hyp_t,
                )
                if refined is None or refined.rms_px > cfg.accept_rms_px:
                    continue
                if not _plausible_transform(refined.transform, cfg):
                    continue
                # Restrict the correspondence set to markers the refinement kept.
                kept = {m: matched[m] for m in refined.used_marker_ids if m in matched}
                if len(kept) < cfg.min_matched:
                    continue

                key = tuple(sorted((m, cands.index(c)) for m, c in kept.items()))
                prev = by_mapping.get(key)
                if prev is None or refined.rms_px < prev.rms_px:
                    by_mapping[key] = Hypothesis(refined.transform, kept, refined.rms_px)

        # A clean full match ends the search: rival mappings over the same
        # candidates were already generated within this anchor triple.
        best_so_far = min(by_mapping.values(), key=lambda h: h.rms_px, default=None)
        if (
            best_so_far is not None
            and best_so_far.matched_count == len(headgear.marker_ids)
            and best_so_far.rms_px <= cfg.accept_rms_px * 0.5
        ):
            break

    hyps = sorted(by_mapping.values(), key=lambda h: (-h.matched_count, h.rms_px))
    _score(hyps, headgear, cfg)
    hyps.sort(key=lambda h: -h.confidence)
    return hyps


def _score(hyps: list[Hypothesis], headgear: HeadgearModel, cfg: ConstellationConfig) -> None:
    """Confidence: RMS quality x match completeness, discounted when a rival
    correspondence explains the scene nearly as well (ambiguity)."""
    n_markers = len(headgear.marker_ids)
    for i, h in enumerate(hyps):
        match_factor = 1.0 if h.matched_count >= n_markers else 0.85
        rms_factor = max(0.0, 1.0 - 0.5 * h.rms_px / cfg.accept_rms_px)
        confidence = match_factor * rms_factor
        # Best rival with a different mapping (list is rms/match sorted).
        rival = next(
            (o for j, o in enumerate(hyps) if j != i and o.correspondences != h.correspondences),
            None,
        )
        if rival is not None and rival.rms_px <= h.rms_px * 2.0:
            ratio = rival.rms_px / max(h.rms_px, 1e-3)
            ambiguity = min(max((ratio - 1.0) / 1.0, 0.0), 1.0)
            confidence *= 0.4 + 0.6 * ambiguity
        h.confidence = round(confidence, 3)
