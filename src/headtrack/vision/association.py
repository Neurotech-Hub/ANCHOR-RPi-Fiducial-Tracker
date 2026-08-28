"""Predictive marker association (spec §13).

Given predicted pixel locations for each known marker (projected from the
previous pose), assign detected blob candidates to marker identities using a
deterministic small-N greedy assignment with distance/size gating.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..config import AssociationConfig
from ..models import BlobCandidate, MarkerObservation, MarkerTrack


@dataclass
class AssociationResult:
    observations: dict[int, MarkerObservation] = field(default_factory=dict)
    ambiguous_ids: set[int] = field(default_factory=set)

    @property
    def valid_count(self) -> int:
        return len(self.observations)


def _gated_cost(
    candidate: BlobCandidate,
    predicted: tuple[float, float],
    track: MarkerTrack | None,
    cfg: AssociationConfig,
) -> float | None:
    """Cost of assigning candidate to a marker, or None if outside gates."""
    du = candidate.u - predicted[0]
    dv = candidate.v - predicted[1]
    dist = (du * du + dv * dv) ** 0.5
    if dist > cfg.max_distance_px:
        return None
    cost = dist
    if track is not None and track.last_diameter_px:
        change = abs(candidate.equiv_diameter_px - track.last_diameter_px) / track.last_diameter_px
        if change > cfg.max_radius_change_fraction:
            return None
        # Mild preference for size-consistent candidates.
        cost += change * 5.0
    return cost


def associate(
    candidates: list[BlobCandidate],
    predicted_uv: dict[int, tuple[float, float]],
    tracks: dict[int, MarkerTrack],
    cfg: AssociationConfig,
) -> AssociationResult:
    result = AssociationResult()

    # All gated (cost, marker, candidate) pairs.
    pairs: list[tuple[float, int, int]] = []
    gated_by_marker: dict[int, list[int]] = {m: [] for m in predicted_uv}
    for marker_id, predicted in predicted_uv.items():
        track = tracks.get(marker_id)
        for ci, cand in enumerate(candidates):
            cost = _gated_cost(cand, predicted, track, cfg)
            if cost is not None:
                pairs.append((cost, marker_id, ci))
                gated_by_marker[marker_id].append(ci)

    # Deterministic greedy assignment by ascending cost.
    pairs.sort(key=lambda p: (p[0], p[1], p[2]))
    assigned_marker_for_candidate: dict[int, int] = {}
    assigned_candidate_for_marker: dict[int, int] = {}
    for cost, marker_id, ci in pairs:
        if marker_id in assigned_candidate_for_marker or ci in assigned_marker_for_candidate:
            continue
        assigned_candidate_for_marker[marker_id] = ci
        assigned_marker_for_candidate[ci] = marker_id

    # Merged-blob / contention detection (spec §13.5): if an unassigned
    # marker's only gated candidates were claimed by other markers, the blob
    # may be two merged fiducials. Do not invent a second centroid — mark
    # both markers ambiguous and drop the contested observation.
    for marker_id, gated in gated_by_marker.items():
        if marker_id in assigned_candidate_for_marker or not gated:
            continue
        for ci in gated:
            other = assigned_marker_for_candidate.get(ci)
            if other is not None and other != marker_id:
                result.ambiguous_ids.add(marker_id)
                result.ambiguous_ids.add(other)
                del assigned_candidate_for_marker[other]
                del assigned_marker_for_candidate[ci]
                break

    for marker_id, ci in assigned_candidate_for_marker.items():
        cand = candidates[ci]
        result.observations[marker_id] = MarkerObservation(
            marker_id=marker_id, u=cand.u, v=cand.v, candidate=cand
        )
    return result


def snap_to_candidate(
    u: float, v: float, candidates: list[BlobCandidate], max_distance_px: float
) -> BlobCandidate | None:
    """Snap a provider click to the nearest detected candidate (spec §12.2)."""
    best: BlobCandidate | None = None
    best_dist = max_distance_px
    for cand in candidates:
        dist = ((cand.u - u) ** 2 + (cand.v - v) ** 2) ** 0.5
        if dist <= best_dist:
            best = cand
            best_dist = dist
    return best
