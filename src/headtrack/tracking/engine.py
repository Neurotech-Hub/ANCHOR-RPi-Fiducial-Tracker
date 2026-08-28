"""Tracking engine: the real-time measurement loop (spec §9, §25).

Runs capture -> detect -> associate -> pose -> filter -> metrics in a worker
thread and publishes the newest :class:`TrackingResult` into a thread-safe
latest-value container. Web/video/logging consumers read that container and
can never block frame processing.
"""

from __future__ import annotations

import logging
import threading
import time

import numpy as np

from ..camera.capture import Frame, FrameSource
from ..camera.controls import CameraControlState
from ..config import AppConfig, ConfigStore
from ..geometry import RigidTransform, matrix_from_euler_deg, rotation_angle_deg
from ..models import (
    CameraCalibration,
    HeadgearModel,
    MarkerObservation,
    MarkerTrack,
    Pose6DOF,
    RejectedBlob,
    TrackingQuality,
    TrackingResult,
    TrackingState,
)
from ..sessionlog.schemas import build_metadata, new_session_id, utc_now_iso
from ..sessionlog.session import SessionLogger
from ..vision.association import associate, snap_to_candidate
from ..vision.detector import detect_blobs
from ..vision.filtering import PoseFilterBank
from ..vision.metrics import effective_motion_mm, patient_feedback_mm, relative_pose_6dof
from ..vision.pose import estimate_pose
from .baseline import BaselineAccumulator
from .state_machine import TRACKING_STATES, TrackingStateMachine

log = logging.getLogger(__name__)

S = TrackingState


class TrackingEngine:
    def __init__(
        self,
        source: FrameSource,
        calibration: CameraCalibration,
        headgear: HeadgearModel,
        config_store: ConfigStore,
    ):
        self.source = source
        self.calibration = calibration
        self.headgear = headgear
        self.config_store = config_store
        self.controls = CameraControlState()

        self._lock = threading.RLock()
        self._sm = TrackingStateMachine(on_transition=self._on_transition)
        self._running = False
        self._thread: threading.Thread | None = None

        # Session-setup state (guarded by _lock).
        self._manual_assignments: dict[int, tuple[float, float]] = {}
        self._tracks: dict[int, MarkerTrack] = {
            m: MarkerTrack(marker_id=m) for m in headgear.marker_ids
        }
        self._last_pose: RigidTransform | None = None  # last accepted T_CH
        self._baseline: RigidTransform | None = None
        self._baseline_acc = BaselineAccumulator(config_store.config.tracking)
        self._filters = PoseFilterBank(config_store.config.filter)
        self._invalid_streak = 0
        self._session: SessionLogger | None = None

        # Published state.
        self._frame_id = 0
        self._fps_ema: float | None = None
        self._last_frame_t: float | None = None
        self._latest: TrackingResult = TrackingResult(
            frame_id=0, timestamp_monotonic_s=0.0, utc_time=utc_now_iso(), state=S.IDLE
        )
        self._latest_gray: np.ndarray | None = None
        self._version = 0

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        self.source.start()
        with self._lock:
            # Setup/validation runs whenever no session is active, so the
            # provider never has to explicitly "prepare"; IDLE only exists
            # before the camera loop starts.
            if self._sm.state is S.IDLE:
                self._sm.transition(S.SETUP)
        self._running = True
        self._thread = threading.Thread(target=self._run, name="tracking-engine", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=5)
        with self._lock:
            if self._session is not None:
                self._session.log_event("session_stopped", {"reason": "shutdown"})
                self._session.close()
                self._session = None
        self.source.stop()

    # ------------------------------------------------------------------
    # Consumer API (web layer)
    # ------------------------------------------------------------------

    def latest(self) -> tuple[int, TrackingResult]:
        with self._lock:
            return self._version, self._latest

    def latest_frame(self) -> tuple[int, np.ndarray | None, TrackingResult]:
        with self._lock:
            return self._version, self._latest_gray, self._latest

    def status(self) -> dict:
        with self._lock:
            result = self._latest
            return {
                "state": self._sm.state.value,
                "session_id": self._session.session_id if self._session else None,
                "fps": round(result.fps, 2),
                "frame_id": result.frame_id,
                "marker_count": result.quality.marker_count,
                "visible_marker_ids": result.quality.visible_marker_ids,
                "assignments": {str(k): list(v) for k, v in self._manual_assignments.items()},
                "camera": self.source.get_status(),
                "controls": self.controls.snapshot(),
                "calibration": {
                    "camera_model": self.calibration.camera_model,
                    "resolution": list(self.calibration.resolution),
                    "rms_reprojection_error_px": self.calibration.rms_reprojection_error_px,
                    "notes": self.calibration.notes,
                },
                "headgear": {
                    "name": self.headgear.name,
                    "marker_ids": self.headgear.marker_ids,
                },
                "session_log": self._session.stats if self._session else None,
            }

    # ------------------------------------------------------------------
    # Command API (web layer) — all guarded by the engine lock
    # ------------------------------------------------------------------

    def prepare(self) -> None:
        with self._lock:
            if self._sm.state in (S.IDLE, S.STOPPED):
                self._sm.transition(S.SETUP)

    def assign_marker(self, marker_id: int, u: float, v: float) -> dict:
        with self._lock:
            if marker_id not in self.headgear.marker_ids:
                raise ValueError(f"unknown marker id {marker_id}")
            if self._sm.state not in (S.SETUP, S.READY):
                raise PermissionError("marker assignment only allowed during SETUP/READY")
            cfg = self.config_store.config
            cand = snap_to_candidate(u, v, self._latest.candidates, cfg.association.assign_snap_px)
            if cand is None:
                raise LookupError("no detected candidate near that position")
            self._manual_assignments[marker_id] = (cand.u, cand.v)
            # Assignments (re)define the initial correspondence set; force the
            # initial pose to be re-derived from them.
            self._last_pose = None
            if self._sm.state == S.READY:
                self._sm.transition(S.SETUP)
            return {"marker_id": marker_id, "snapped_to": [cand.u, cand.v]}

    def clear_assignments(self) -> None:
        with self._lock:
            if self._sm.state not in (S.SETUP, S.READY):
                raise PermissionError("clear assignments only allowed during SETUP/READY")
            self._manual_assignments.clear()
            self._last_pose = None
            for track in self._tracks.values():
                track.visible = False
                track.predicted_uv = None
            if self._sm.state == S.READY:
                self._sm.transition(S.SETUP)

    def start_tracking(self) -> str:
        with self._lock:
            if self._sm.state != S.READY:
                raise PermissionError(f"start requires READY (current: {self._sm.state.value})")
            session_id = new_session_id()
            cfg = self.config_store.config
            metadata = build_metadata(
                session_id=session_id,
                config_dump=cfg.model_dump(exclude={"source_path"}),
                camera_status=self.source.get_status(),
                calibration_path=self.calibration.source_path,
                headgear_path=self.headgear.source_path,
                headgear_checksum=self.headgear.checksum,
            )
            if cfg.logging.enabled:
                self._session = SessionLogger(
                    session_id, cfg.logging.directory, metadata, cfg.logging.queue_size
                )
                self._session.log_event("tracking_started")
            self.controls.set_locked(True)
            self._baseline = None
            self._baseline_acc = BaselineAccumulator(cfg.tracking)
            self._filters = PoseFilterBank(cfg.filter)
            self._invalid_streak = 0
            self._sm.transition(S.BASELINING)
            return session_id

    def stop_tracking(self) -> None:
        with self._lock:
            if self._sm.state not in TRACKING_STATES:
                raise PermissionError("no active tracking session to stop")
            self._sm.transition(S.STOPPED)
            self.controls.set_locked(False)
            if self._session is not None:
                self._session.log_event("session_stopped")
                self._session.close()
                self._session = None
            # STOPPED is transient: assignments are kept and setup/validation
            # resumes immediately, so READY re-emerges without re-preparing.
            self._sm.transition(S.SETUP)

    def rezero(self) -> None:
        with self._lock:
            if self._sm.state not in (S.TRACKING_GOOD, S.TRACKING_DEGRADED):
                raise PermissionError("re-zero requires active tracking")
            if self._session is not None:
                self._session.log_event("rezero")
            self._baseline = None
            self._baseline_acc = BaselineAccumulator(self.config_store.config.tracking)
            self._filters.reset()
            self._sm.transition(S.BASELINING)

    def reset(self) -> None:
        """Reset to SETUP from any state, closing any active session."""
        with self._lock:
            if self._session is not None:
                self._session.log_event("session_stopped", {"reason": "reset"})
                self._session.close()
                self._session = None
            self.controls.set_locked(False)
            self._manual_assignments.clear()
            self._last_pose = None
            self._baseline = None
            self._baseline_acc.reset()
            self._filters.reset()
            self._invalid_streak = 0
            for track in self._tracks.values():
                track.visible = False
                track.predicted_uv = None
                track.last_diameter_px = None
            if self._sm.state in TRACKING_STATES:
                # LOST cannot legally jump to SETUP through STOPPED-only paths;
                # route via STOPPED for a clean event trail.
                if self._sm.can(S.SETUP):
                    self._sm.transition(S.SETUP)
                else:
                    self._sm.transition(S.STOPPED)
                    self._sm.transition(S.SETUP)
            elif self._sm.state != S.SETUP:
                self._sm.transition(S.SETUP)

    def set_camera_controls(self, exposure_us: int | None, analogue_gain: float | None) -> dict:
        values = self.controls.request(exposure_us, analogue_gain)  # raises if locked/invalid
        self.source.set_controls(values.exposure_us, values.analogue_gain)
        if self._session is not None:
            self._session.log_event(
                "camera_controls_changed",
                {"exposure_us": values.exposure_us, "analogue_gain": values.analogue_gain},
            )
        return self.controls.snapshot()

    def config_changed(self, sections: list[str]) -> None:
        with self._lock:
            cfg = self.config_store.config
            if "filter" in sections:
                self._filters = PoseFilterBank(cfg.filter)
            if self._session is not None:
                self._session.log_event("configuration_changed", {"sections": sections})

    # ------------------------------------------------------------------
    # Worker loop
    # ------------------------------------------------------------------

    def _on_transition(self, prev: TrackingState, new: TrackingState) -> None:
        log.info("tracking state: %s -> %s", prev.value, new.value)
        if self._session is not None and new in (S.TRACKING_DEGRADED, S.LOST, S.TRACKING_GOOD, S.BASELINING):
            self._session.log_event("state_change", {"from": prev.value, "to": new.value})

    def _run(self) -> None:
        while self._running:
            try:
                frame = self.source.get_frame()
            except Exception:
                log.exception("camera failure")
                with self._lock:
                    if self._sm.state in TRACKING_STATES and self._sm.can(S.LOST):
                        self._sm.transition(S.LOST)
                        if self._session is not None:
                            self._session.log_event("camera_error")
                    self._publish_locked(None, self._make_result(None, {}, {}, TrackingQuality()))
                time.sleep(0.5)
                continue
            try:
                self._process(frame)
            except Exception:
                log.exception("tracking loop error on frame %s", frame.frame_index)

    def _process(self, frame: Frame) -> None:
        cfg = self.config_store.config
        t_start = time.perf_counter()

        rejects: list[RejectedBlob] = []
        candidates = detect_blobs(frame.gray, cfg.detector, rejects=rejects)
        detect_ms = (time.perf_counter() - t_start) * 1000.0

        with self._lock:
            self._frame_id += 1
            state = self._sm.state

            observations: dict[int, MarkerObservation] = {}
            predicted_uv: dict[int, tuple[float, float]] = {}
            quality = TrackingQuality()
            associate_ms = 0.0
            pose_ms = 0.0

            run_pipeline = state not in (S.IDLE, S.STOPPED)
            if run_pipeline:
                t_a = time.perf_counter()
                if self._last_pose is None:
                    observations = self._snap_manual_assignments(candidates, cfg)
                else:
                    predicted_uv = self._predict_all(self._last_pose)
                    assoc = associate(candidates, predicted_uv, self._tracks, cfg.association)
                    observations = assoc.observations
                    quality.visible_marker_ids = sorted(observations.keys())
                    if assoc.ambiguous_ids and self._session is not None:
                        self._session.log_event(
                            "ambiguous_markers", {"marker_ids": sorted(assoc.ambiguous_ids)}
                        )
                associate_ms = (time.perf_counter() - t_a) * 1000.0

                t_p = time.perf_counter()
                solution = None
                if len(observations) >= 4:
                    solution = estimate_pose(
                        {m: (o.u, o.v) for m, o in observations.items()},
                        self.headgear,
                        self.calibration,
                        cfg.pose,
                        initial=self._last_pose,
                    )
                pose_ms = (time.perf_counter() - t_p) * 1000.0

                self._advance(frame, candidates, observations, solution, quality, cfg)

            result = self._make_result(frame, observations, predicted_uv, quality)
            result.candidates = candidates
            result.rejects = rejects
            result.timing.capture_monotonic_s = frame.monotonic_s
            result.timing.detect_ms = round(detect_ms, 3)
            result.timing.associate_ms = round(associate_ms, 3)
            result.timing.pose_ms = round(pose_ms, 3)
            result.timing.total_ms = round((time.perf_counter() - t_start) * 1000.0, 3)
            self._publish_locked(frame.gray, result)
            self._log_row(result)

    # -- helpers (called with lock held) -------------------------------------

    def _snap_manual_assignments(self, candidates, cfg: AppConfig) -> dict[int, MarkerObservation]:
        """While no pose exists, keep manual assignments snapped to the
        nearest current candidate (small inter-frame motion assumption)."""
        observations: dict[int, MarkerObservation] = {}
        for marker_id, (u, v) in list(self._manual_assignments.items()):
            cand = snap_to_candidate(u, v, candidates, cfg.association.max_distance_px)
            if cand is not None:
                self._manual_assignments[marker_id] = (cand.u, cand.v)
                observations[marker_id] = MarkerObservation(marker_id, cand.u, cand.v, cand)
        return observations

    def _predict_all(self, pose: RigidTransform) -> dict[int, tuple[float, float]]:
        from ..vision.pose import project_points  # local to avoid cycle at import time

        projected = project_points(self.headgear.points_mm, pose, self.calibration)
        predicted: dict[int, tuple[float, float]] = {}
        width, height = self.calibration.resolution
        margin = 20.0
        for marker_id, (u, v) in zip(self.headgear.marker_ids, projected):
            track = self._tracks[marker_id]
            # v1: only explicitly assigned markers are tracked. Unassigned
            # markers are ignored even when visible so the provider stays in
            # full control (e.g. a marker expected to be compromised).
            # Automatic acquisition of all markers is future work.
            if marker_id not in self._manual_assignments:
                track.visible = False
                track.predicted_uv = None
                continue
            predicted[marker_id] = (float(u), float(v))
            track.predicted_uv = (float(u), float(v))
            # Markers projected far outside the frame cannot be observed;
            # they stay in the model and rejoin when they re-enter (spec §13.4).
            if not (-margin <= u <= width + margin and -margin <= v <= height + margin):
                track.visible = False
        return predicted

    def _advance(self, frame, candidates, observations, solution, quality: TrackingQuality, cfg: AppConfig) -> None:
        """Apply quality gates, update pose/tracks, and drive state."""
        state = self._sm.state
        pose_cfg = cfg.pose

        quality.marker_count = len(observations)
        quality.visible_marker_ids = sorted(observations.keys())

        valid = solution is not None
        degraded_reason: str | None = None

        if solution is not None:
            quality.reprojection_rms_px = round(solution.rms_px, 4)
            quality.max_marker_error_px = round(solution.max_error_px, 4)
            quality.rejected_marker_id = solution.rejected_marker_id
            if solution.rejected_marker_id is not None:
                quality.marker_count = len(solution.used_marker_ids)
                quality.visible_marker_ids = sorted(solution.used_marker_ids)
                degraded_reason = "outlier_rejected"

            if solution.rms_px > pose_cfg.max_reprojection_rms_px * 2.0:
                valid = False
            elif solution.rms_px > pose_cfg.max_reprojection_rms_px:
                degraded_reason = "high_reprojection_error"
            if solution.max_error_px > pose_cfg.max_marker_reprojection_px * 2.0:
                valid = False

            # Implausible frame-to-frame jump (spec §14.4).
            if valid and self._last_pose is not None:
                dt_mm = float(np.linalg.norm(solution.transform.t - self._last_pose.t))
                dr_deg = rotation_angle_deg(self._last_pose.R.T @ solution.transform.R)
                if dt_mm > pose_cfg.max_jump_mm or dr_deg > pose_cfg.max_jump_deg:
                    valid = False
                    if self._session is not None:
                        self._session.log_event(
                            "pose_jump_rejected", {"jump_mm": round(dt_mm, 3), "jump_deg": round(dr_deg, 3)}
                        )

        if valid and solution is not None:
            self._last_pose = solution.transform
            self._invalid_streak = 0
            self._update_tracks(observations, frame.frame_index)
            quality.confidence = self._confidence(quality, degraded_reason)
        else:
            self._invalid_streak += 1
            quality.confidence = 0.0
            # Keep last_pose for prediction/reacquisition; do not update it.

        # ---- state transitions ------------------------------------------
        if state == S.SETUP:
            if valid and quality.marker_count >= cfg.tracking.min_markers and degraded_reason is None:
                self._sm.transition(S.READY)
        elif state == S.READY:
            if not valid or quality.marker_count < cfg.tracking.min_markers:
                self._sm.transition(S.SETUP)
        elif state == S.BASELINING:
            if valid and solution is not None and degraded_reason is None:
                self._baseline_acc.add(solution.transform)
                if self._baseline_acc.has_enough and self._baseline_acc.is_stable():
                    self._baseline = self._baseline_acc.compute()
                    if self._session is not None:
                        self._session.set_baseline_quality(self._baseline_acc.quality())
                        self._session.log_event("baseline_established", self._baseline_acc.quality())
                    self._filters.reset()
                    self._sm.transition(S.TRACKING_GOOD)
                elif self._baseline_acc.exhausted:
                    if self._session is not None:
                        self._session.log_event("baseline_failed", self._baseline_acc.quality())
                    self._baseline_acc.reset()
            elif self._invalid_streak > cfg.tracking.lost_grace_frames:
                self._sm.transition(S.LOST)
        elif state in (S.TRACKING_GOOD, S.TRACKING_DEGRADED):
            if valid and degraded_reason is None:
                self._sm.transition(S.TRACKING_GOOD)
            elif valid:
                self._sm.transition(S.TRACKING_DEGRADED)
            else:
                if self._invalid_streak > cfg.tracking.lost_grace_frames:
                    self._sm.transition(S.LOST)
                    if self._session is not None:
                        self._session.log_event("tracking_lost")
                else:
                    self._sm.transition(S.TRACKING_DEGRADED)
        elif state == S.LOST:
            # Reacquisition: a fresh valid solve brings tracking back.
            if valid:
                if self._session is not None:
                    self._session.log_event("tracking_reacquired")
                self._sm.transition(S.TRACKING_GOOD if degraded_reason is None else S.TRACKING_DEGRADED)

    def _update_tracks(self, observations: dict[int, MarkerObservation], frame_index: int) -> None:
        for marker_id, track in self._tracks.items():
            obs = observations.get(marker_id)
            if obs is not None and obs.candidate is not None:
                if not track.visible and track.last_seen_frame is not None and self._session is not None:
                    self._session.log_event("marker_reacquired", {"marker_id": marker_id})
                track.visible = True
                track.last_seen_frame = frame_index
                track.last_diameter_px = obs.candidate.equiv_diameter_px
            else:
                if track.visible and self._session is not None:
                    self._session.log_event("marker_lost", {"marker_id": marker_id})
                track.visible = False

    def _confidence(self, quality: TrackingQuality, degraded_reason: str | None) -> float:
        """Transparent engineering score (spec §24); raw metrics stay logged."""
        base = 1.0 if quality.marker_count >= 5 else 0.85 if quality.marker_count == 4 else 0.0
        rms = quality.reprojection_rms_px or 0.0
        max_rms = self.config_store.config.pose.max_reprojection_rms_px
        rms_factor = max(0.0, min(1.0, 1.0 - rms / (2.0 * max_rms)))
        conf = base * (0.5 + 0.5 * rms_factor)
        if degraded_reason is not None:
            conf *= 0.7
        return round(conf, 3)

    def _make_result(self, frame, observations, predicted_uv, quality: TrackingQuality) -> TrackingResult:
        cfg = self.config_store.config
        state = self._sm.state
        now = frame.monotonic_s if frame is not None else time.monotonic()

        if self._last_frame_t is not None and now > self._last_frame_t:
            inst = 1.0 / (now - self._last_frame_t)
            self._fps_ema = inst if self._fps_ema is None else 0.9 * self._fps_ema + 0.1 * inst
        self._last_frame_t = now

        result = TrackingResult(
            frame_id=self._frame_id,
            timestamp_monotonic_s=round(now, 4),
            utc_time=utc_now_iso(),
            state=state,
            observations=observations,
            predicted_uv=predicted_uv,
            quality=quality,
            pose_camera=self._last_pose,
            exposure_us=frame.exposure_us if frame is not None else None,
            analogue_gain=frame.analogue_gain if frame is not None else None,
            fps=self._fps_ema or 0.0,
            session_id=self._session.session_id if self._session else None,
        )

        # Relative pose + metrics only when a baseline exists and the pose is
        # currently trustworthy (never publish stale motion as live, spec §29).
        if (
            self._baseline is not None
            and self._last_pose is not None
            and state in (S.TRACKING_GOOD, S.TRACKING_DEGRADED)
            and quality.confidence > 0.0
        ):
            t_rel = self._last_pose.relative_to(self._baseline)
            raw6 = relative_pose_6dof(t_rel)
            filtered6 = self._filters.filter_pose(raw6, now)
            t_rel_filtered = RigidTransform(
                matrix_from_euler_deg(filtered6.roll_deg, filtered6.pitch_deg, filtered6.yaw_deg),
                np.array([filtered6.x_mm, filtered6.y_mm, filtered6.z_mm]),
            )
            result.raw_pose = raw6
            result.filtered_pose = filtered6
            result.effective_motion_mm = round(effective_motion_mm(t_rel_filtered, cfg.motion), 4)
            px, py = patient_feedback_mm(t_rel, cfg.feedback)
            fx, fy = self._filters.filter_patient(px, py, now)
            result.patient_x_mm = round(fx, 4)
            result.patient_y_mm = round(fy, 4)
        return result

    def _publish_locked(self, gray: np.ndarray | None, result: TrackingResult) -> None:
        self._latest = result
        if gray is not None:
            self._latest_gray = gray
        self._version += 1

    def _log_row(self, result: TrackingResult) -> None:
        if self._session is None or result.state not in TRACKING_STATES:
            return
        raw = result.raw_pose or Pose6DOF()
        filt = result.filtered_pose or Pose6DOF()
        raw_effective = None
        if result.raw_pose is not None and self._baseline is not None and self._last_pose is not None:
            raw_effective = round(
                effective_motion_mm(
                    self._last_pose.relative_to(self._baseline), self.config_store.config.motion
                ),
                4,
            )
        self._session.log_row(
            {
                "utc_time": result.utc_time,
                "monotonic_s": result.timestamp_monotonic_s,
                "frame_id": result.frame_id,
                "tracking_state": result.state.value,
                "marker_count": result.quality.marker_count,
                "visible_marker_ids": " ".join(str(m) for m in result.quality.visible_marker_ids),
                "reprojection_rms_px": result.quality.reprojection_rms_px,
                "confidence": result.quality.confidence,
                "raw_x_mm": raw.x_mm if result.raw_pose else None,
                "raw_y_mm": raw.y_mm if result.raw_pose else None,
                "raw_z_mm": raw.z_mm if result.raw_pose else None,
                "raw_roll_deg": raw.roll_deg if result.raw_pose else None,
                "raw_pitch_deg": raw.pitch_deg if result.raw_pose else None,
                "raw_yaw_deg": raw.yaw_deg if result.raw_pose else None,
                "filtered_x_mm": filt.x_mm if result.filtered_pose else None,
                "filtered_y_mm": filt.y_mm if result.filtered_pose else None,
                "filtered_z_mm": filt.z_mm if result.filtered_pose else None,
                "filtered_roll_deg": filt.roll_deg if result.filtered_pose else None,
                "filtered_pitch_deg": filt.pitch_deg if result.filtered_pose else None,
                "filtered_yaw_deg": filt.yaw_deg if result.filtered_pose else None,
                "effective_motion_mm": result.effective_motion_mm,
                "raw_effective_motion_mm": raw_effective,
                "patient_x_mm": result.patient_x_mm,
                "patient_y_mm": result.patient_y_mm,
                "exposure_us": result.exposure_us,
                "analogue_gain": result.analogue_gain,
                "processing_time_ms": result.timing.total_ms,
            }
        )
