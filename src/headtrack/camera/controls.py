"""Camera control state shared between the web API and the frame source.

Spec §7.3: exposure/gain are adjusted during SETUP and then locked before
quantitative tracking. The engine consults `locked` to refuse changes while
a session is active.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass


@dataclass
class ControlValues:
    exposure_us: int | None = None
    analogue_gain: float | None = None


class CameraControlState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values = ControlValues()
        self._locked = False

    @property
    def locked(self) -> bool:
        with self._lock:
            return self._locked

    def set_locked(self, locked: bool) -> None:
        with self._lock:
            self._locked = locked

    def seed(self, exposure_us: int | None, analogue_gain: float | None) -> ControlValues:
        """Set initial control values without lock checks (startup only)."""
        with self._lock:
            if exposure_us is not None:
                if not (10 <= exposure_us <= 1_000_000):
                    raise ValueError("exposure_us out of range [10, 1000000]")
                self._values.exposure_us = int(exposure_us)
            if analogue_gain is not None:
                if not (1.0 <= analogue_gain <= 64.0):
                    raise ValueError("analogue_gain out of range [1, 64]")
                self._values.analogue_gain = float(analogue_gain)
            return ControlValues(self._values.exposure_us, self._values.analogue_gain)

    def request(self, exposure_us: int | None, analogue_gain: float | None) -> ControlValues:
        """Validate and record a manual control request. Raises if locked."""
        with self._lock:
            if self._locked:
                raise PermissionError("camera controls are locked during active tracking")
            if exposure_us is not None:
                if not (10 <= exposure_us <= 1_000_000):
                    raise ValueError("exposure_us out of range [10, 1000000]")
                self._values.exposure_us = int(exposure_us)
            if analogue_gain is not None:
                if not (1.0 <= analogue_gain <= 64.0):
                    raise ValueError("analogue_gain out of range [1, 64]")
                self._values.analogue_gain = float(analogue_gain)
            return ControlValues(self._values.exposure_us, self._values.analogue_gain)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "exposure_us": self._values.exposure_us,
                "analogue_gain": self._values.analogue_gain,
                "locked": self._locked,
            }
