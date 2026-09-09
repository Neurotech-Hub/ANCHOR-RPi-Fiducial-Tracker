"""Baseline (zero-pose) estimation (spec §15)."""

from __future__ import annotations

import numpy as np

from ..config import TrackingConfig
from ..geometry import RigidTransform, average_transforms


class BaselineAccumulator:
    """Collects stable pose samples and averages them into a baseline
    transform (mean translation, quaternion-averaged rotation)."""

    def __init__(self, cfg: TrackingConfig):
        self._cfg = cfg
        self._samples: list[RigidTransform] = []

    def reset(self) -> None:
        self._samples.clear()

    def add(self, transform: RigidTransform) -> None:
        self._samples.append(transform)

    @property
    def count(self) -> int:
        return len(self._samples)

    @property
    def has_enough(self) -> bool:
        return len(self._samples) >= self._cfg.baseline_frames

    @property
    def exhausted(self) -> bool:
        return len(self._samples) >= self._cfg.baseline_max_frames

    def _inliers(self) -> list[RigidTransform]:
        """Drop translation outliers relative to the median position."""
        ts = np.array([s.t for s in self._samples])
        median = np.median(ts, axis=0)
        dists = np.linalg.norm(ts - median, axis=1)
        limit = max(2.0 * self._cfg.baseline_stability_mm, 1e-6)
        return [s for s, d in zip(self._samples, dists) if d <= limit]

    def is_stable(self) -> bool:
        """Head sufficiently still: inlier translation spread within limits."""
        if not self.has_enough:
            return False
        inliers = self._inliers()
        if len(inliers) < self._cfg.baseline_frames:
            return False
        ts = np.array([s.t for s in inliers])
        spread = float(np.linalg.norm(ts.std(axis=0)))
        return spread <= self._cfg.baseline_stability_mm

    def quality(self) -> dict:
        if not self._samples:
            return {"samples": 0}
        ts = np.array([s.t for s in self._samples])
        return {
            "samples": len(self._samples),
            "inliers": len(self._inliers()),
            "translation_std_mm": [round(float(v), 4) for v in ts.std(axis=0)],
        }

    def compute(self, *, use_all_samples: bool = False) -> RigidTransform:
        """Average baseline samples.

        ``use_all_samples=True`` skips the stillness inlier gate — needed for
        intentionally-moving fixture playback where every sample would otherwise
        be rejected as an outlier.
        """
        samples = list(self._samples) if use_all_samples else self._inliers()
        if not samples:
            raise RuntimeError("no baseline samples")
        return average_transforms(samples)
