"""Provider MJPEG preview with marker overlays (spec §19.1, §20.2).

Rendering/encoding happens outside the tracking thread. A per-frame-id JPEG
cache means N provider clients cost one encode per frame, and stale frames
are simply skipped (freshness over completeness, spec §25.3).
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable

import cv2
import numpy as np

from ..config import DetectorConfig
from ..geometry import RigidTransform
from ..models import CameraCalibration, HeadgearModel, TrackingResult, TrackingState
from ..tracking.engine import TrackingEngine

_COLOR_CANDIDATE = (0, 200, 255)   # amber
_COLOR_ASSIGNED = (80, 220, 80)    # green
_COLOR_PREDICTED = (255, 160, 40)  # blue-ish (BGR)
_COLOR_RESIDUAL = (60, 60, 230)    # red
_COLOR_REJECT = (50, 50, 230)      # red
_COLOR_TEXT = (240, 240, 240)
_COLOR_WIRE_LOCKED = (80, 220, 80)     # green — pose lock held
_COLOR_WIRE_SEARCH = (0, 200, 255)     # amber — best live search hypothesis


def _draw_wireframe(
    img: np.ndarray,
    transform: RigidTransform,
    headgear: HeadgearModel,
    calibration: CameraCalibration,
    color: tuple[int, int, int],
    label: str | None = None,
    *,
    draw_ids: bool = True,
) -> None:
    """Project the full fiducial geometry from a pose and draw it: sphere
    outlines (radius from the projected physical diameter) joined by the
    skeleton edges — so the fitted/hypothesized constellation is visible."""
    from ..vision.pose import project_points  # noqa: PLC0415 — avoid import cycle

    cam_pts = transform.apply(headgear.points_mm)
    if np.any(cam_pts[:, 2] <= 0):
        return
    projected = project_points(headgear.points_mm, transform, calibration)
    fx = float(calibration.camera_matrix[0, 0])
    uv: dict[int, tuple[int, int]] = {}
    radius: dict[int, int] = {}
    for marker_id, (u, v), z in zip(headgear.marker_ids, projected, cam_pts[:, 2]):
        uv[marker_id] = (int(round(u)), int(round(v)))
        radius[marker_id] = max(int(round(fx * headgear.marker_diameter_mm / 2.0 / z)), 4)

    for a, b in headgear.skeleton_edges():
        cv2.line(img, uv[a], uv[b], color, 2, cv2.LINE_AA)
    for marker_id, p in uv.items():
        cv2.circle(img, p, radius[marker_id], color, 2, cv2.LINE_AA)
        if draw_ids:
            cv2.putText(img, str(marker_id), (p[0] - radius[marker_id] - 16, p[1] + 6),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2, cv2.LINE_AA)
    if label:
        anchor = min(uv.values(), key=lambda p: p[1])
        cv2.putText(img, label, (anchor[0] - 40, anchor[1] - 24),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2, cv2.LINE_AA)


_WIRE_LOCKED_STATES = {
    TrackingState.READY,
    TrackingState.BASELINING,
    TrackingState.TRACKING_GOOD,
    TrackingState.TRACKING_DEGRADED,
}


def render_overlay(
    gray: np.ndarray,
    result: TrackingResult,
    headgear: HeadgearModel | None = None,
    calibration: CameraCalibration | None = None,
) -> np.ndarray:
    img = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)

    # Constellation wireframe: green when the pose lock is held, amber for
    # the best live search hypothesis (watch the auto-detection converge).
    if headgear is not None and calibration is not None:
        if result.locked and result.pose_camera is not None and result.state in _WIRE_LOCKED_STATES:
            # IDs are drawn on observation blobs below — skip wireframe numbers
            # so markers are not labeled twice.
            _draw_wireframe(
                img, result.pose_camera, headgear, calibration, _COLOR_WIRE_LOCKED,
                draw_ids=False,
            )
        elif result.search_pose is not None:
            conf = result.search_confidence
            label = f"auto-detect {conf:.2f}" if conf is not None else "auto-detect"
            _draw_wireframe(img, result.search_pose, headgear, calibration,
                            _COLOR_WIRE_SEARCH, label=label)

    for cand in result.candidates:
        radius = max(int(cand.equiv_diameter_px / 2) + 4, 8)
        cv2.circle(img, (int(cand.u), int(cand.v)), radius, _COLOR_CANDIDATE, 2, cv2.LINE_AA)

    # Blobs that survived the threshold but failed a filter, with the reason:
    # this makes bad area/circularity settings obvious at a glance.
    for rej in result.rejects:
        p = (int(rej.u), int(rej.v))
        radius = max(int(np.sqrt(4.0 * rej.area_px / np.pi) / 2) + 4, 8)
        cv2.circle(img, p, radius, _COLOR_REJECT, 2, cv2.LINE_AA)
        cv2.putText(img, rej.reason, (p[0] + radius + 3, p[1] + 5),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.65, _COLOR_REJECT, 2, cv2.LINE_AA)

    for marker_id, (pu, pv) in result.predicted_uv.items():
        p = (int(pu), int(pv))
        cv2.drawMarker(img, p, _COLOR_PREDICTED, cv2.MARKER_CROSS, 14, 1, cv2.LINE_AA)
        if marker_id not in result.observations:
            cv2.putText(img, f"{marker_id}?", (p[0] + 8, p[1] - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.8, _COLOR_PREDICTED, 2, cv2.LINE_AA)

    for marker_id, obs in result.observations.items():
        p = (int(obs.u), int(obs.v))
        radius = 10
        if obs.candidate is not None:
            radius = max(int(obs.candidate.equiv_diameter_px / 2) + 4, 10)
        cv2.circle(img, p, radius, _COLOR_ASSIGNED, 3, cv2.LINE_AA)
        cv2.putText(img, str(marker_id), (p[0] + radius + 3, p[1] + 6),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, _COLOR_ASSIGNED, 2, cv2.LINE_AA)
        predicted = result.predicted_uv.get(marker_id)
        if predicted is not None:
            cv2.line(img, (int(predicted[0]), int(predicted[1])), p, _COLOR_RESIDUAL, 1, cv2.LINE_AA)

    state = result.state.value
    rms = result.quality.reprojection_rms_px
    header = f"{state}  fps {result.fps:.1f}  markers {result.quality.marker_count}"
    if rms is not None:
        header += f"  rms {rms:.2f}px"
    if not result.locked and result.search_confidence is not None:
        header += f"  search {result.search_confidence:.2f}"
    cv2.rectangle(img, (0, 0), (img.shape[1], 36), (30, 30, 30), -1)
    color = _COLOR_TEXT if result.state != TrackingState.LOST else (60, 60, 230)
    cv2.putText(img, header, (10, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2, cv2.LINE_AA)
    return img


def render_threshold(gray: np.ndarray, cfg: DetectorConfig, scale: float = 0.5) -> np.ndarray:
    """Binary preview reproducing the detector's preprocessing exactly
    (blur -> threshold -> morphology, spec §11), downscaled so the side
    panel stays cheap to encode and transmit."""
    img = gray
    if cfg.blur_ksize and cfg.blur_ksize >= 3:
        k = cfg.blur_ksize | 1
        img = cv2.GaussianBlur(img, (k, k), 0)
    _, binary = cv2.threshold(img, cfg.threshold, 255, cv2.THRESH_BINARY)
    if cfg.morphology_kernel and cfg.morphology_kernel >= 2:
        kernel = cv2.getStructuringElement(
            cv2.MORPH_ELLIPSE, (cfg.morphology_kernel, cfg.morphology_kernel)
        )
        binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel)
    return cv2.resize(binary, dsize=None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)


class MjpegStreamer:
    def __init__(
        self,
        engine: TrackingEngine,
        fps: float = 15.0,
        quality: int = 80,
        render: Callable[[np.ndarray, TrackingResult], np.ndarray] | None = None,
    ):
        self._engine = engine
        self._interval = 1.0 / fps
        self._quality = int(quality)
        self._render = render or render_overlay
        self._cache_lock = threading.Lock()
        self._cached_version = -1
        self._cached_jpeg: bytes | None = None

    def _encode_latest(self) -> bytes | None:
        """Encode the newest frame, reusing the cache when nothing changed."""
        version, gray, result = self._engine.latest_frame()
        with self._cache_lock:
            if version == self._cached_version:
                return self._cached_jpeg
        if gray is None:
            return None
        img = self._render(gray, result)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, self._quality])
        if not ok:
            return None
        jpeg = buf.tobytes()
        with self._cache_lock:
            self._cached_version = version
            self._cached_jpeg = jpeg
        return jpeg

    async def stream(self):
        """Async generator yielding multipart MJPEG parts."""
        loop = asyncio.get_running_loop()
        while True:
            jpeg = await loop.run_in_executor(None, self._encode_latest)
            if jpeg is not None:
                yield (
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(jpeg)).encode()
                    + b"\r\n\r\n"
                    + jpeg
                    + b"\r\n"
                )
            await asyncio.sleep(self._interval)
