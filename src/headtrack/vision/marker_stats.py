"""Live marker size / circularity statistics for provider tuning guidance."""

from __future__ import annotations

import math
from typing import Iterable

from ..models import MarkerObservation


def _mean_std(values: list[float], decimals: int) -> dict:
    n = len(values)
    if n == 0:
        return {"mean": None, "std": None}
    mean = sum(values) / n
    if n < 2:
        return {"mean": round(mean, decimals), "std": None}
    var = sum((v - mean) ** 2 for v in values) / (n - 1)  # sample std
    return {"mean": round(mean, decimals), "std": round(math.sqrt(var), decimals)}


def compute_marker_stats(observations: Iterable[MarkerObservation] | dict) -> dict:
    """Mean ± sample std of size (equiv. diameter), area, and circularity.

    Only observations with an attached blob candidate contribute. Std is
    omitted (null) when fewer than two samples are available.
    """
    if isinstance(observations, dict):
        obs_iter = observations.values()
    else:
        obs_iter = observations

    diameters: list[float] = []
    areas: list[float] = []
    circs: list[float] = []
    for obs in obs_iter:
        cand = getattr(obs, "candidate", None)
        if cand is None:
            continue
        diameters.append(float(cand.equiv_diameter_px))
        areas.append(float(cand.area_px))
        circs.append(float(cand.circularity))

    return {
        "n": len(diameters),
        "equiv_diameter_px": _mean_std(diameters, 1),
        "area_px": _mean_std(areas, 1),
        "circularity": _mean_std(circs, 3),
    }
