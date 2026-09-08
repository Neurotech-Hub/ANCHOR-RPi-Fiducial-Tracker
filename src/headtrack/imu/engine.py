"""IMU tracking engine: Movesense BLE samples -> fused orientation -> the
same TrackingResult / state-machine contract as the fiducial engine.

Mirrors :class:`headtrack.tracking.engine.TrackingEngine`'s public surface
(start/shutdown/latest/status/start_tracking/stop_tracking/rezero/reset/
prepare/config_changed) so the web layer can drive either engine through the
mode manager. There is no camera, no markers, and no metric translation —
output is head *rotation* in degrees relative to a captured baseline.

State mapping:
- SETUP: no device streaming (disconnected or no fresh samples)
- READY: connected and samples are fresh
- BASELINING: capturing gyro bias + zero orientation while the head is still
- TRACKING_GOOD / TRACKING_DEGRADED: fresh / briefly-stale samples
- LOST: no samples past imu.lost_after_ms (auto-reacquires on reconnect)
"""

from __future__ import annotations

import logging
import threading
import time

import numpy as np

from .. import __version__
from ..config import ConfigStore
from ..geometry import matrix_from_euler_deg, rotation_angle_deg
from ..models import Pose6DOF, TrackingQuality, TrackingResult, TrackingState
from ..sessionlog.schemas import (
    IMU_CSV_COLUMNS,
    build_metadata,
    new_session_id,
    utc_now_iso,
)
from ..sessionlog.session import SessionLogger
from ..tracking.state_machine import TRACKING_STATES, TrackingStateMachine
from ..vision.filtering import PoseFilterBank
from .ble import IMUBatch, MovesenseClient
from .fusion import IMUBaselineAccumulator, OrientationFusion, RollingOrientationWindow, relative_angles_deg

log = logging.getLogger(__name__)

S = TrackingState

# Heartbeat publish rate while no samples are flowing (keeps the WebSocket
# state stream alive so provider/patient UIs reflect disconnects promptly).
_IDLE_PUBLISH_INTERVAL_S = 0.1


class IMUTrackingEngine:
    def __init__(self, config_store: ConfigStore, client: MovesenseClient | None = None):
        self.config_store = config_store
        cfg = config_store.config
        self.client = client if client is not None else MovesenseClient(cfg.imu)

        self._lock = threading.RLock()
        self._sm = TrackingStateMachine(on_transition=self._on_transition)
        self._running = False
        self._thread: threading.Thread | None = None

        self._fusion = OrientationFusion(cfg.imu.fusion)
        self._baseline_r: np.ndarray | None = None
        self._preview_r: np.ndarray | None = None
        self._roll_window = RollingOrientationWindow()
        self._baseline_acc = IMUBaselineAccumulator(cfg.imu, float(cfg.imu.sample_rate_hz))
        self._filters = PoseFilterBank(cfg.filter)
        self._session: SessionLogger | None = None

        self._sample_id = 0
        self._rate_ema: float | None = None
        self._last_sample_monotonic: float | None = None
        self._angular_velocity_dps = 0.0
        self._yaw_drift_deg = 0.0
        self._last_angles: tuple[float, float, float] | None = None  # raw roll/pitch/yaw
        self._was_connected = False
        self._latest: TrackingResult = TrackingResult(
            frame_id=0,
            timestamp_monotonic_s=0.0,
            utc_time=utc_now_iso(),
            state=S.IDLE,
            mode="imu",
        )
        self._version = 0

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        self.client.start()
        with self._lock:
            if self._sm.state is S.IDLE:
                self._sm.transition(S.SETUP)
        self._running = True
        self._thread = threading.Thread(target=self._run, name="imu-engine", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        with self._lock:
            if self._session is not None:
                self._session.log_event("session_stopped", {"reason": "shutdown"})
                self._session.close()
                self._session = None
        self.client.stop()

    # ------------------------------------------------------------------
    # Consumer API (web layer)
    # ------------------------------------------------------------------

    def latest(self) -> tuple[int, TrackingResult]:
        with self._lock:
            return self._version, self._latest

    def status(self) -> dict:
        with self._lock:
            result = self._latest
            return {
                "version": __version__,
                "mode": "imu",
                "state": self._sm.state.value,
                "session_id": self._session.session_id if self._session else None,
                "fps": round(result.fps, 2),
                "frame_id": result.frame_id,
                "imu": self.client.status(),
                "baseline_established": self._baseline_r is not None,
                "session_log": self._session.stats if self._session else None,
            }

    # ------------------------------------------------------------------
    # Command API (web layer)
    # ------------------------------------------------------------------

    def prepare(self) -> None:
        with self._lock:
            if self._sm.state in (S.IDLE, S.STOPPED):
                self._sm.transition(S.SETUP)

    def scan(self, timeout_s: float | None = None) -> list[dict]:
        return self.client.scan(timeout_s)

    def connect_device(self, address: str, name: str | None = None) -> dict:
        self.client.connect(address, name)
        if self._session is not None:
            self._session.log_event("imu_connect_requested", {"address": address, "name": name})
        return self.client.status()

    def disconnect_device(self) -> dict:
        self.client.disconnect()
        return self.client.status()

    def start_tracking(self) -> str:
        with self._lock:
            if self._sm.state != S.READY:
                raise PermissionError(f"start requires READY (current: {self._sm.state.value})")
            session_id = new_session_id()
            cfg = self.config_store.config
            metadata = build_metadata(
                session_id=session_id,
                config_dump=cfg.model_dump(exclude={"source_path"}),
                camera_status=None,
                calibration_path=None,
                headgear_path=None,
                headgear_checksum=None,
                tracking_mode="imu",
                imu_status=self.client.status(),
            )
            if cfg.logging.enabled:
                self._session = SessionLogger(
                    session_id,
                    cfg.logging.directory,
                    metadata,
                    cfg.logging.queue_size,
                    columns=IMU_CSV_COLUMNS,
                )
                self._session.log_event("tracking_started", {"mode": "imu"})
            self._baseline_r = None
            self._baseline_acc = IMUBaselineAccumulator(
                cfg.imu, float(cfg.imu.sample_rate_hz)
            )
            self._filters = PoseFilterBank(cfg.filter)
            self._yaw_drift_deg = 0.0
            self._sm.transition(S.BASELINING)
            return session_id

    def stop_tracking(self) -> None:
        with self._lock:
            if self._sm.state not in TRACKING_STATES:
                raise PermissionError("no active tracking session to stop")
            self._sm.transition(S.STOPPED)
            if self._session is not None:
                self._session.log_event("session_stopped")
                self._session.close()
                self._session = None
            self._sm.transition(S.SETUP)

    def rezero(self) -> None:
        with self._lock:
            if self._sm.state not in (S.TRACKING_GOOD, S.TRACKING_DEGRADED):
                raise PermissionError("re-zero requires active tracking")
            if self._session is not None:
                self._session.log_event("rezero")
            self._baseline_r = None
            self._baseline_acc = IMUBaselineAccumulator(
                self.config_store.config.imu,
                float(self.config_store.config.imu.sample_rate_hz),
            )
            self._filters.reset()
            self._yaw_drift_deg = 0.0
            self._sm.transition(S.BASELINING)

    def reset(self) -> None:
        """Reset to SETUP from any state, closing any active session."""
        with self._lock:
            if self._session is not None:
                self._session.log_event("session_stopped", {"reason": "reset"})
                self._session.close()
                self._session = None
            self._baseline_r = None
            self._preview_r = None
            self._roll_window.reset()
            self._baseline_acc.reset()
            self._filters.reset()
            self._yaw_drift_deg = 0.0
            self._last_angles = None
            if self._sm.state in TRACKING_STATES:
                if self._sm.can(S.SETUP):
                    self._sm.transition(S.SETUP)
                else:
                    self._sm.transition(S.STOPPED)
                    self._sm.transition(S.SETUP)
            elif self._sm.state != S.SETUP:
                self._sm.transition(S.SETUP)

    def config_changed(self, sections: list[str]) -> None:
        with self._lock:
            cfg = self.config_store.config
            if "filter" in sections:
                self._filters = PoseFilterBank(cfg.filter)
            if "imu" in sections:
                self._fusion.set_config(cfg.imu.fusion)
                self.client.set_sample_rate(int(cfg.imu.sample_rate_hz))
            if self._session is not None:
                self._session.log_event("configuration_changed", {"sections": sections})

    # ------------------------------------------------------------------
    # Worker loop
    # ------------------------------------------------------------------

    def _on_transition(self, prev: TrackingState, new: TrackingState) -> None:
        log.info("imu tracking state: %s -> %s", prev.value, new.value)
        if self._session is not None and new in (
            S.TRACKING_DEGRADED, S.LOST, S.TRACKING_GOOD, S.BASELINING,
        ):
            self._session.log_event("state_change", {"from": prev.value, "to": new.value})

    def _run(self) -> None:
        last_publish = 0.0
        while self._running:
            batch = self.client.get_batch(timeout_s=0.05)
            now = time.monotonic()
            try:
                with self._lock:
                    if batch is not None:
                        self._ingest(batch)
                    self._track_connection_events()
                    self._advance(now)
                    if batch is not None or now - last_publish >= _IDLE_PUBLISH_INTERVAL_S:
                        result = self._make_result(now)
                        self._publish_locked(result)
                        self._log_row(result)
                        last_publish = now
            except Exception:  # pragma: no cover - never kill the worker
                log.exception("imu tracking loop error")

    # -- helpers (called with lock held) -------------------------------------

    def _ingest(self, batch: IMUBatch) -> None:
        cfg = self.config_store.config.imu
        rate = float(cfg.sample_rate_hz)
        dt = 1.0 / rate
        n = batch.acc.shape[0]
        t0 = batch.received_monotonic_s - dt * (n - 1)
        for i in range(n):
            self._sample_id += 1
            R = self._fusion.update(batch.acc[i], batch.gyro[i], dt)
            if self._preview_r is None:
                self._preview_r = R
            self._roll_window.add(t0 + i * dt, R)
            if self._sm.state == S.BASELINING:
                self._baseline_acc.add(batch.gyro[i])
        # Smoothed angular speed, corrected by the live bias estimate.
        gyro_last = batch.gyro[-1]
        speed = float(np.linalg.norm(gyro_last - self._fusion.bias_dps))
        self._angular_velocity_dps = 0.7 * self._angular_velocity_dps + 0.3 * speed
        # Sample-rate EMA from batch arrival spacing.
        if self._last_sample_monotonic is not None:
            gap = batch.received_monotonic_s - self._last_sample_monotonic
            if gap > 0:
                inst = n / gap
                self._rate_ema = (
                    inst if self._rate_ema is None else 0.9 * self._rate_ema + 0.1 * inst
                )
        self._last_sample_monotonic = batch.received_monotonic_s
        # Relative angles vs rolling-window mean or session/connect baseline.
        ref = self._reference_r()
        if ref is not None and self._fusion.initialized:
            roll, pitch, yaw, _total = relative_angles_deg(ref, self._fusion.rotation)
            if not self.config_store.config.imu.rolling_baseline:
                yaw = self._apply_yaw_decay(yaw, dt * n)
            self._last_angles = (roll, pitch, yaw)

    def _reference_r(self) -> np.ndarray | None:
        cfg = self.config_store.config.imu
        if cfg.rolling_baseline:
            mean = self._roll_window.mean_rotation(cfg.rolling_baseline_s)
            if mean is not None:
                return mean
        if self._baseline_r is not None:
            return self._baseline_r
        return self._preview_r

    def _apply_yaw_decay(self, yaw_deg: float, dt_s: float) -> float:
        """Optional leaky drift estimator pulling yaw toward the baseline."""
        tau = self.config_store.config.imu.fusion.yaw_decay_s
        if tau <= 0:
            return yaw_deg
        k = dt_s / (tau + dt_s)
        self._yaw_drift_deg += k * (yaw_deg - self._yaw_drift_deg)
        return yaw_deg - self._yaw_drift_deg

    def _track_connection_events(self) -> None:
        connected = self.client.status()["connected"]
        if connected != self._was_connected:
            self._was_connected = connected
            if not connected:
                self._preview_r = None
                self._roll_window.reset()
                self._last_angles = None
            if self._session is not None:
                self._session.log_event(
                    "imu_connected" if connected else "imu_disconnected"
                )

    def _sample_age_ms(self, now: float) -> float | None:
        if self._last_sample_monotonic is None:
            return None
        return (now - self._last_sample_monotonic) * 1000.0

    def _advance(self, now: float) -> None:
        cfg = self.config_store.config.imu
        state = self._sm.state
        age_ms = self._sample_age_ms(now)
        fresh = age_ms is not None and age_ms <= cfg.stale_after_ms
        gone = age_ms is None or age_ms > cfg.lost_after_ms

        if state == S.SETUP:
            if fresh and self._fusion.initialized:
                self._sm.transition(S.READY)
        elif state == S.READY:
            if gone:
                self._sm.transition(S.SETUP)
        elif state == S.BASELINING:
            if gone:
                self._sm.transition(S.LOST)
            elif self._baseline_acc.has_enough and self._baseline_acc.is_stable():
                self._fusion.set_bias(self._baseline_acc.gyro_bias_dps())
                self._baseline_r = self._fusion.rotation
                self._last_angles = (0.0, 0.0, 0.0)
                if self._session is not None:
                    quality = self._baseline_acc.quality()
                    self._session.set_baseline_quality(quality)
                    self._session.log_event("baseline_established", quality)
                self._filters.reset()
                self._sm.transition(S.TRACKING_GOOD)
            elif self._baseline_acc.exhausted:
                if self._session is not None:
                    self._session.log_event(
                        "baseline_failed", self._baseline_acc.quality()
                    )
                self._baseline_acc.reset()
        elif state in (S.TRACKING_GOOD, S.TRACKING_DEGRADED):
            if gone:
                self._sm.transition(S.LOST)
                if self._session is not None:
                    self._session.log_event("tracking_lost", {"reason": "no_imu_data"})
            elif fresh:
                self._sm.transition(S.TRACKING_GOOD)
            else:
                self._sm.transition(S.TRACKING_DEGRADED)
        elif state == S.LOST:
            if fresh:
                if self._session is not None:
                    self._session.log_event("tracking_reacquired")
                self._sm.transition(S.TRACKING_GOOD)

    def _patient_xy_deg(self, roll: float, pitch: float, yaw: float) -> tuple[float, float]:
        fb = self.config_store.config.imu.feedback
        angles = {"roll": roll, "pitch": pitch, "yaw": yaw}
        x = angles[fb.x_source]
        y = angles[fb.y_source]
        if fb.invert_x:
            x = -x
        if fb.invert_y:
            y = -y
        r = float(np.hypot(x, y))
        if fb.deadband_deg > 0 and r > 0:
            scaled = max(0.0, r - fb.deadband_deg) / r
            x *= scaled
            y *= scaled
        return x, y

    def _make_result(self, now: float) -> TrackingResult:
        state = self._sm.state
        quality = TrackingQuality()
        result = TrackingResult(
            frame_id=self._sample_id,
            timestamp_monotonic_s=round(now, 4),
            utc_time=utc_now_iso(),
            state=state,
            quality=quality,
            fps=self._rate_ema or 0.0,
            session_id=self._session.session_id if self._session else None,
            mode="imu",
            imu=self.client.status(),
        )
        age_ms = self._sample_age_ms(now)
        fresh = age_ms is not None and age_ms <= self.config_store.config.imu.stale_after_ms
        if (
            self._last_angles is not None
            and state in (S.READY, S.BASELINING, S.TRACKING_GOOD, S.TRACKING_DEGRADED)
        ):
            quality.confidence = 1.0 if fresh else 0.7
            roll, pitch, yaw = self._last_angles
            raw = Pose6DOF(0.0, 0.0, 0.0, roll, pitch, yaw)
            filtered = self._filters.filter_pose(raw, now)
            result.raw_pose = raw
            result.filtered_pose = filtered
            result.raw_effective_rotation_deg = round(
                rotation_angle_deg(matrix_from_euler_deg(roll, pitch, yaw)), 4
            )
            result.effective_rotation_deg = round(
                rotation_angle_deg(
                    matrix_from_euler_deg(
                        filtered.roll_deg, filtered.pitch_deg, filtered.yaw_deg
                    )
                ),
                4,
            )
            px, py = self._patient_xy_deg(
                filtered.roll_deg, filtered.pitch_deg, filtered.yaw_deg
            )
            fx, fy = self._filters.filter_patient(px, py, now)
            result.patient_x_deg = round(fx, 4)
            result.patient_y_deg = round(fy, 4)
        result.angular_velocity_dps = round(self._angular_velocity_dps, 4)
        return result

    def _publish_locked(self, result: TrackingResult) -> None:
        self._latest = result
        self._version += 1

    def _log_row(self, result: TrackingResult) -> None:
        if self._session is None or result.state not in TRACKING_STATES:
            return
        raw = result.raw_pose or Pose6DOF()
        filt = result.filtered_pose or Pose6DOF()
        imu = result.imu or {}
        self._session.log_row(
            {
                "utc_time": result.utc_time,
                "monotonic_s": result.timestamp_monotonic_s,
                "sample_id": result.frame_id,
                "tracking_state": result.state.value,
                "connected": imu.get("connected"),
                "confidence": result.quality.confidence,
                "raw_roll_deg": raw.roll_deg if result.raw_pose else None,
                "raw_pitch_deg": raw.pitch_deg if result.raw_pose else None,
                "raw_yaw_deg": raw.yaw_deg if result.raw_pose else None,
                "filtered_roll_deg": filt.roll_deg if result.filtered_pose else None,
                "filtered_pitch_deg": filt.pitch_deg if result.filtered_pose else None,
                "filtered_yaw_deg": filt.yaw_deg if result.filtered_pose else None,
                "effective_rotation_deg": result.effective_rotation_deg,
                "raw_effective_rotation_deg": result.raw_effective_rotation_deg,
                "angular_velocity_dps": result.angular_velocity_dps,
                "patient_x_deg": result.patient_x_deg,
                "patient_y_deg": result.patient_y_deg,
                "sample_rate_hz": round(result.fps, 2),
            }
        )
