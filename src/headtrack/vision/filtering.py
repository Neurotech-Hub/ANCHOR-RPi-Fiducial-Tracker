"""Low-latency pose filtering (spec §16). One Euro filter implementation."""

from __future__ import annotations

import math

from ..config import FilterConfig, OneEuroParams
from ..models import Pose6DOF


class OneEuroFilter:
    """Standard One Euro filter (Casiez et al. 2012).

    min_cutoff: baseline smoothing (lower = smoother, more lag at rest).
    beta: speed coefficient (higher = less lag during fast movement).
    """

    def __init__(self, params: OneEuroParams):
        self.min_cutoff = params.min_cutoff
        self.beta = params.beta
        self.d_cutoff = params.d_cutoff
        self._prev_x: float | None = None
        self._prev_dx: float = 0.0
        self._prev_t: float | None = None

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def reset(self) -> None:
        self._prev_x = None
        self._prev_dx = 0.0
        self._prev_t = None

    def filter(self, x: float, t: float) -> float:
        if self._prev_x is None or self._prev_t is None or t <= self._prev_t:
            self._prev_x = x
            self._prev_t = t
            self._prev_dx = 0.0
            return x
        dt = t - self._prev_t
        dx = (x - self._prev_x) / dt
        a_d = self._alpha(self.d_cutoff, dt)
        dx_hat = a_d * dx + (1.0 - a_d) * self._prev_dx
        cutoff = self.min_cutoff + self.beta * abs(dx_hat)
        a = self._alpha(cutoff, dt)
        x_hat = a * x + (1.0 - a) * self._prev_x
        self._prev_x = x_hat
        self._prev_dx = dx_hat
        self._prev_t = t
        return x_hat


class VectorOneEuro:
    def __init__(self, params: OneEuroParams, n: int):
        self._filters = [OneEuroFilter(params) for _ in range(n)]

    def reset(self) -> None:
        for f in self._filters:
            f.reset()

    def filter(self, values: list[float], t: float) -> list[float]:
        return [f.filter(v, t) for f, v in zip(self._filters, values)]


class PoseFilterBank:
    """Independent filters for translation, rotation, and patient display
    (spec §16.2). Raw values are never overwritten; callers keep both."""

    def __init__(self, cfg: FilterConfig):
        self._cfg = cfg
        self._translation = VectorOneEuro(cfg.translation, 3)
        self._rotation = VectorOneEuro(cfg.rotation, 3)
        self._patient = VectorOneEuro(cfg.patient, 2)

    @property
    def enabled(self) -> bool:
        return self._cfg.enabled

    def reset(self) -> None:
        self._translation.reset()
        self._rotation.reset()
        self._patient.reset()

    def filter_pose(self, raw: Pose6DOF, t: float) -> Pose6DOF:
        if not self._cfg.enabled:
            return raw
        tx, ty, tz = self._translation.filter([raw.x_mm, raw.y_mm, raw.z_mm], t)
        roll, pitch, yaw = self._rotation.filter([raw.roll_deg, raw.pitch_deg, raw.yaw_deg], t)
        return Pose6DOF(tx, ty, tz, roll, pitch, yaw)

    def filter_patient(self, x_mm: float, y_mm: float, t: float) -> tuple[float, float]:
        if not self._cfg.enabled:
            return (x_mm, y_mm)
        fx, fy = self._patient.filter([x_mm, y_mm], t)
        return (fx, fy)
