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
from ..models import TrackingResult, TrackingState
from ..tracking.engine import TrackingEngine

_COLOR_CANDIDATE = (0, 200, 255)   # amber
_COLOR_ASSIGNED = (80, 220, 80)    # green
_COLOR_PREDICTED = (255, 160, 40)  # blue-ish (BGR)
_COLOR_RESIDUAL = (60, 60, 230)    # red
_COLOR_REJECT = (50, 50, 230)      # red
_COLOR_TEXT = (240, 240, 240)


def render_overlay(gray: np.ndarray, result: TrackingResult) -> np.ndarray:
    img = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)

    for cand in result.candidates:
        radius = max(int(cand.equiv_diameter_px / 2) + 4, 8)
        cv2.circle(img, (int(cand.u), int(cand.v)), radius, _COLOR_CANDIDATE, 2, cv2.LINE_AA)

    # Blobs that survived the threshold but failed a filter, with the reason:
    # this makes bad area/circularity settings obvious at a glance.
    for rej in result.rejects:
        p = (int(rej.u), int(rej.v))
        radius = max(int(np.sqrt(4.0 * rej.area_px / np.pi) / 2) + 4, 8)
        cv2.circle(img, p, radius, _COLOR_REJECT, 2, cv2.LINE_AA)
        cv2.putText(img, rej.reason, (p[0] + radius + 3, p[1] + 4),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, _COLOR_REJECT, 1, cv2.LINE_AA)

    for marker_id, (pu, pv) in result.predicted_uv.items():
        p = (int(pu), int(pv))
        cv2.drawMarker(img, p, _COLOR_PREDICTED, cv2.MARKER_CROSS, 14, 1, cv2.LINE_AA)
        if marker_id not in result.observations:
            cv2.putText(img, f"{marker_id}?", (p[0] + 8, p[1] - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, _COLOR_PREDICTED, 1, cv2.LINE_AA)

    for marker_id, obs in result.observations.items():
        p = (int(obs.u), int(obs.v))
        radius = 10
        if obs.candidate is not None:
            radius = max(int(obs.candidate.equiv_diameter_px / 2) + 4, 10)
        cv2.circle(img, p, radius, _COLOR_ASSIGNED, 3, cv2.LINE_AA)
        cv2.putText(img, str(marker_id), (p[0] + radius + 2, p[1] + 4),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, _COLOR_ASSIGNED, 2, cv2.LINE_AA)
        predicted = result.predicted_uv.get(marker_id)
        if predicted is not None:
            cv2.line(img, (int(predicted[0]), int(predicted[1])), p, _COLOR_RESIDUAL, 1, cv2.LINE_AA)

    state = result.state.value
    rms = result.quality.reprojection_rms_px
    header = f"{state}  fps {result.fps:.1f}  markers {result.quality.marker_count}"
    if rms is not None:
        header += f"  rms {rms:.2f}px"
    cv2.rectangle(img, (0, 0), (img.shape[1], 28), (30, 30, 30), -1)
    color = _COLOR_TEXT if result.state != TrackingState.LOST else (60, 60, 230)
    cv2.putText(img, header, (10, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 1, cv2.LINE_AA)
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
