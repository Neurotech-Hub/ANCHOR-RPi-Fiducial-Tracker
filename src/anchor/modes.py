"""Tracking-mode manager: one active engine (fiducial or IMU) at a time.

The web layer talks to the manager for anything mode-agnostic (status,
session control, the latest TrackingResult) and to the specific engines for
mode-specific concerns (camera controls -> fiducial, BLE device -> IMU).
Switching modes closes any active session, shuts the outgoing engine down
(camera or BLE released), and starts the incoming one.
"""

from __future__ import annotations

import logging
import threading

from .models import TrackingResult
from .tracking.engine import TrackingEngine

log = logging.getLogger(__name__)

MODE_FIDUCIAL = "fiducial"
MODE_IMU = "imu"

# Version-space offset per switch so the WebSocket broadcaster never mistakes
# the new engine's counter for an already-published version.
_EPOCH_STRIDE = 1 << 48


class ModeManager:
    def __init__(
        self,
        fiducial: TrackingEngine,
        imu=None,
        initial: str = MODE_FIDUCIAL,
    ):
        self._engines = {MODE_FIDUCIAL: fiducial}
        if imu is not None:
            self._engines[MODE_IMU] = imu
        if initial not in self._engines:
            raise ValueError(f"initial mode '{initial}' has no engine")
        self._mode = initial
        self._epoch = 0
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    @property
    def available_modes(self) -> list[str]:
        return list(self._engines)

    @property
    def active(self):
        with self._lock:
            return self._engines[self._mode]

    @property
    def fiducial(self) -> TrackingEngine:
        return self._engines[MODE_FIDUCIAL]

    @property
    def imu(self):
        return self._engines.get(MODE_IMU)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        self.active.start()

    def shutdown(self) -> None:
        self.active.shutdown()

    # ------------------------------------------------------------------
    # Web-layer surface
    # ------------------------------------------------------------------

    def latest(self) -> tuple[int, TrackingResult]:
        with self._lock:
            version, result = self._engines[self._mode].latest()
            return version + self._epoch * _EPOCH_STRIDE, result

    def status(self) -> dict:
        status = self.active.status()
        status["mode"] = self.mode
        status["available_modes"] = self.available_modes
        return status

    def config_changed(self, sections: list[str]) -> None:
        for engine in self._engines.values():
            engine.config_changed(sections)

    def switch(self, mode: str) -> dict:
        """Switch the active tracking mode; stops any active session."""
        with self._lock:
            if mode not in self._engines:
                raise KeyError(f"unknown or unavailable mode '{mode}'")
            if mode == self._mode:
                return self.status()
            outgoing = self._engines[self._mode]
            incoming = self._engines[mode]
            log.info("switching tracking mode: %s -> %s", self._mode, mode)
            # Close any session and land in SETUP before releasing hardware.
            outgoing.reset()
            outgoing.shutdown()
            incoming.start()
            self._mode = mode
            self._epoch += 1
        return self.status()
