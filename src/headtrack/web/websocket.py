"""WebSocket tracking-state publisher (spec §20.2, §21).

A single broadcaster task polls the engine's latest-value container and
pushes the newest packet to every connected client. Slow clients are sent
the latest state only (never a queue of stale samples); send failures
disconnect that client without affecting others.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from fastapi import WebSocket

from ..models import Pose6DOF, TrackingResult

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1


def _pose_dict(pose: Pose6DOF | None, imu_mode: bool) -> dict | None:
    """Pose as JSON; IMU mode is rotation-only so translations are null."""
    if pose is None:
        return None
    d = pose.as_dict()
    if imu_mode:
        d["x_mm"] = d["y_mm"] = d["z_mm"] = None
    return d


def build_packet(result: TrackingResult) -> dict:
    imu_mode = result.mode == "imu"
    if imu_mode:
        patient = (
            {"x_deg": result.patient_x_deg, "y_deg": result.patient_y_deg}
            if result.patient_x_deg is not None
            else None
        )
    else:
        patient = (
            {"x_mm": result.patient_x_mm, "y_mm": result.patient_y_mm}
            if result.patient_x_mm is not None
            else None
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "tracking_mode": result.mode,
        "session_id": result.session_id,
        "frame_id": result.frame_id,
        "timestamp_monotonic_s": result.timestamp_monotonic_s,
        "tracking_state": result.state.value,
        "markers_visible": result.quality.visible_marker_ids,
        "marker_count": result.quality.marker_count,
        "reprojection_rms_px": result.quality.reprojection_rms_px,
        "max_marker_error_px": result.quality.max_marker_error_px,
        "rejected_marker_id": result.quality.rejected_marker_id,
        "confidence": result.quality.confidence,
        "acquisition": {
            "locked": result.locked,
            "confidence": result.search_confidence,
        },
        "raw_pose": _pose_dict(result.raw_pose, imu_mode),
        "filtered_pose": _pose_dict(result.filtered_pose, imu_mode),
        "effective_motion_mm": result.effective_motion_mm,
        "effective_rotation_deg": result.effective_rotation_deg,
        "angular_velocity_dps": result.angular_velocity_dps,
        "patient_feedback": patient,
        "imu": result.imu,
        "fps": round(result.fps, 2),
        "timing_ms": {
            "detect": result.timing.detect_ms,
            "associate": result.timing.associate_ms,
            "pose": result.timing.pose_ms,
            "total": result.timing.total_ms,
        },
    }


class TrackingBroadcaster:
    def __init__(self, engine, poll_interval_s: float = 0.01):
        """``engine`` is anything exposing ``latest() -> (version, result)``
        (a TrackingEngine, IMUTrackingEngine, or ModeManager)."""
        self._engine = engine
        self._poll_interval_s = poll_interval_s
        self._clients: set[WebSocket] = set()
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def handle_client(self, websocket: WebSocket) -> None:
        await websocket.accept()
        # Immediately send current state so a new client renders instantly.
        _, result = self._engine.latest()
        with contextlib.suppress(Exception):
            await websocket.send_json(build_packet(result))
        self._clients.add(websocket)
        try:
            # Client messages are ignored; the receive loop just detects close.
            while True:
                await websocket.receive_text()
        except Exception:
            pass
        finally:
            self._clients.discard(websocket)

    async def _run(self) -> None:
        last_version = -1
        while True:
            await asyncio.sleep(self._poll_interval_s)
            version, result = self._engine.latest()
            if version == last_version or not self._clients:
                continue
            last_version = version
            packet = build_packet(result)
            dead: list[WebSocket] = []
            for ws in list(self._clients):
                try:
                    await ws.send_json(packet)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                self._clients.discard(ws)
