"""Provider MJPEG preview with marker overlays (spec §19.1, §20.2).

Rendering/encoding happens outside the tracking thread. A per-frame-id JPEG
cache means N provider clients cost one encode per frame, and stale frames
are simply skipped (freshness over completeness, spec §25.3).
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field

import cv2
import numpy as np

from ..config import DetectorConfig
from ..geometry import RigidTransform
from ..models import CameraCalibration, HeadgearModel, TrackingResult
from ..tracking.engine import TrackingEngine

_COLOR_CANDIDATE = (0, 200, 255)   # amber
_COLOR_ASSIGNED = (80, 220, 80)    # green
_COLOR_PREDICTED = (255, 160, 40)  # blue-ish (BGR)
_COLOR_RESIDUAL = (60, 60, 230)    # red
_COLOR_REJECT = (50, 50, 230)      # red
_COLOR_WIRE_LOCKED = (80, 220, 80)     # green — pose lock held
_COLOR_WIRE_SEARCH = (0, 200, 255)     # amber — best live search hypothesis
_COLOR_STATS = (180, 240, 180)         # lighter green for secondary text

# Label layout (CSS-ish px in image space).
_ID_FONT_SCALE = 1.15
_ID_THICKNESS = 2
_ID_GAP = 14          # clearance past the outline before the digit
_STATS_FONT_SCALE = 0.85
_STATS_THICKNESS = 2
_STATS_LINE = 22

# Shared trail length for provider MJPEG and patient canvas.
TRAIL_DURATION_S = 1.0

# Approximate MATLAB jet stops as BGR (old → new along the trail).
_JET_STOPS_BGR: list[tuple[float, tuple[int, int, int]]] = [
    (0.00, (128, 0, 0)),       # dark blue
    (0.20, (255, 0, 0)),       # blue
    (0.40, (255, 255, 0)),     # cyan
    (0.60, (0, 255, 0)),       # green
    (0.80, (0, 255, 255)),     # yellow
    (1.00, (0, 0, 255)),       # red
]


@dataclass
class OverlayOptions:
    """Live UI draw toggles for provider MJPEG and patient canvas (not session config)."""

    skeleton: bool = True
    numbers: bool = True
    statistics: bool = False
    provider_trail: bool = False
    patient_trail: bool = False
    patient_ring_labels: bool = False
    patient_timeseries: bool = False
    revision: int = 0
    # Per-marker path samples (monotonic_s, u, v) — only used when provider_trail is on.
    _marker_trail: dict[int, deque] = field(default_factory=lambda: defaultdict(deque), repr=False)

    def as_dict(self) -> dict:
        return {
            "provider": {
                "skeleton": self.skeleton,
                "numbers": self.numbers,
                "statistics": self.statistics,
                "trail": self.provider_trail,
            },
            "patient": {
                "trail": self.patient_trail,
                "ring_labels": self.patient_ring_labels,
                "timeseries": self.patient_timeseries,
            },
        }

    def update(
        self,
        *,
        provider: dict | None = None,
        patient: dict | None = None,
    ) -> dict:
        if provider:
            if "skeleton" in provider and provider["skeleton"] is not None:
                self.skeleton = bool(provider["skeleton"])
            if "numbers" in provider and provider["numbers"] is not None:
                self.numbers = bool(provider["numbers"])
            if "statistics" in provider and provider["statistics"] is not None:
                self.statistics = bool(provider["statistics"])
            if "trail" in provider and provider["trail"] is not None:
                want = bool(provider["trail"])
                if not want and self.provider_trail:
                    self._marker_trail.clear()
                self.provider_trail = want
        if patient:
            if "trail" in patient and patient["trail"] is not None:
                self.patient_trail = bool(patient["trail"])
            if "ring_labels" in patient and patient["ring_labels"] is not None:
                self.patient_ring_labels = bool(patient["ring_labels"])
            if "timeseries" in patient and patient["timeseries"] is not None:
                self.patient_timeseries = bool(patient["timeseries"])
        self.revision += 1
        return self.as_dict()

    def record_trails(self, observations: dict, now: float | None = None) -> None:
        """Append current observation centroids; prune samples older than TRAIL_DURATION_S."""
        if not self.provider_trail:
            return
        t = time.monotonic() if now is None else now
        cutoff = t - TRAIL_DURATION_S
        seen = set()
        for marker_id, obs in observations.items():
            seen.add(marker_id)
            q = self._marker_trail[marker_id]
            q.append((t, float(obs.u), float(obs.v)))
            while q and q[0][0] < cutoff:
                q.popleft()
        for marker_id, q in list(self._marker_trail.items()):
            while q and q[0][0] < cutoff:
                q.popleft()
            if marker_id not in seen and not q:
                del self._marker_trail[marker_id]


def _draw_wireframe(
    img: np.ndarray,
    transform: RigidTransform,
    headgear: HeadgearModel,
    calibration: CameraCalibration,
    color: tuple[int, int, int],
    label: str | None = None,
    *,
    draw_ids: bool = False,
    draw_skeleton: bool = True,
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

    if draw_skeleton:
        for a, b in headgear.skeleton_edges():
            cv2.line(img, uv[a], uv[b], color, 2, cv2.LINE_AA)
        for marker_id, p in uv.items():
            cv2.circle(img, p, radius[marker_id], color, 2, cv2.LINE_AA)
    if draw_ids:
        for marker_id, p in uv.items():
            x = p[0] + radius[marker_id] + _ID_GAP
            y = p[1] + 8
            cv2.putText(
                img, str(marker_id), (x, y),
                cv2.FONT_HERSHEY_SIMPLEX, _ID_FONT_SCALE, color, _ID_THICKNESS, cv2.LINE_AA,
            )
    if label and draw_skeleton:
        anchor = min(uv.values(), key=lambda p: p[1])
        cv2.putText(img, label, (anchor[0] - 40, anchor[1] - 24),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2, cv2.LINE_AA)


def _draw_obs_label(
    img: np.ndarray,
    marker_id: int,
    p: tuple[int, int],
    radius: int,
    *,
    numbers: bool,
    statistics: bool,
    area_px: float | None,
    circularity: float | None,
) -> None:
    """ID (and optional area/circ) stacked to the right of the blob outline."""
    x = p[0] + radius + _ID_GAP
    y = p[1] + 8
    if numbers:
        cv2.putText(
            img, str(marker_id), (x, y),
            cv2.FONT_HERSHEY_SIMPLEX, _ID_FONT_SCALE, _COLOR_ASSIGNED,
            _ID_THICKNESS, cv2.LINE_AA,
        )
        y += _STATS_LINE + 4
    if statistics and (area_px is not None or circularity is not None):
        lines = []
        if area_px is not None:
            lines.append(f"a {area_px:.0f}")
        if circularity is not None:
            lines.append(f"c {circularity:.2f}")
        for line in lines:
            cv2.putText(
                img, line, (x, y),
                cv2.FONT_HERSHEY_SIMPLEX, _STATS_FONT_SCALE, _COLOR_STATS,
                _STATS_THICKNESS, cv2.LINE_AA,
            )
            y += _STATS_LINE


def _jet_bgr(t: float) -> tuple[int, int, int]:
    """Map freshness 0..1 (old→new) onto a jet-like BGR color."""
    t = max(0.0, min(1.0, float(t)))
    for i in range(len(_JET_STOPS_BGR) - 1):
        t0, c0 = _JET_STOPS_BGR[i]
        t1, c1 = _JET_STOPS_BGR[i + 1]
        if t <= t1 or i == len(_JET_STOPS_BGR) - 2:
            u = 0.0 if t1 <= t0 else (t - t0) / (t1 - t0)
            u = max(0.0, min(1.0, u))
            return (
                int(c0[0] + (c1[0] - c0[0]) * u),
                int(c0[1] + (c1[1] - c0[1]) * u),
                int(c0[2] + (c1[2] - c0[2]) * u),
            )
    return _JET_STOPS_BGR[-1][1]


def _chaikin_smooth(
    points: list[tuple[float, float]],
    times: list[float],
    iterations: int = 2,
) -> tuple[list[tuple[float, float]], list[float]]:
    """Corner-cutting polyline smoother; interpolates timestamps with positions."""
    pts, ts = list(points), list(times)
    for _ in range(iterations):
        if len(pts) < 2:
            break
        nxt_p: list[tuple[float, float]] = [pts[0]]
        nxt_t: list[float] = [ts[0]]
        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            t0, t1 = ts[i], ts[i + 1]
            nxt_p.append((0.75 * x0 + 0.25 * x1, 0.75 * y0 + 0.25 * y1))
            nxt_t.append(0.75 * t0 + 0.25 * t1)
            nxt_p.append((0.25 * x0 + 0.75 * x1, 0.25 * y0 + 0.75 * y1))
            nxt_t.append(0.25 * t0 + 0.75 * t1)
        nxt_p.append(pts[-1])
        nxt_t.append(ts[-1])
        pts, ts = nxt_p, nxt_t
    return pts, ts


def _draw_marker_trails(img: np.ndarray, opts: OverlayOptions, now: float) -> None:
    """Smoothed, jet-colored polylines for the last TRAIL_DURATION_S."""
    if not opts.provider_trail:
        return
    for samples in opts._marker_trail.values():
        if len(samples) < 2:
            continue
        points = [(u, v) for _, u, v in samples]
        times = [t for t, _, _ in samples]
        points, times = _chaikin_smooth(points, times, iterations=2)
        for i in range(1, len(points)):
            u0, v0 = points[i - 1]
            u1, v1 = points[i]
            age = now - times[i]
            freshness = max(0.0, min(1.0, 1.0 - age / TRAIL_DURATION_S))
            # Dim older segments slightly so the head of the trail reads first.
            strength = 0.35 + 0.65 * freshness
            b, g, r = _jet_bgr(freshness)
            color = (int(b * strength), int(g * strength), int(r * strength))
            cv2.line(
                img,
                (int(round(u0)), int(round(v0))),
                (int(round(u1)), int(round(v1))),
                color,
                2,
                cv2.LINE_AA,
            )


def render_overlay(
    gray: np.ndarray,
    result: TrackingResult,
    headgear: HeadgearModel | None = None,
    calibration: CameraCalibration | None = None,
    options: OverlayOptions | None = None,
) -> np.ndarray:
    opts = options or OverlayOptions()
    img = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    now = time.monotonic()
    opts.record_trails(result.observations, now)
    _draw_marker_trails(img, opts, now)

    # Constellation wireframe: green when the pose lock is held, amber for
    # the best live search hypothesis (watch the auto-detection converge).
    # Marker ID text is drawn only once — on observation blobs when present,
    # otherwise on the search wireframe. Never on a locked wireframe.
    has_obs_labels = bool(result.observations)
    if headgear is not None and calibration is not None and (opts.skeleton or opts.numbers):
        if result.locked and result.pose_camera is not None:
            _draw_wireframe(
                img, result.pose_camera, headgear, calibration, _COLOR_WIRE_LOCKED,
                draw_ids=False,
                draw_skeleton=opts.skeleton,
            )
        elif result.search_pose is not None:
            conf = result.search_confidence
            label = f"auto-detect {conf:.2f}" if conf is not None else "auto-detect"
            _draw_wireframe(
                img, result.search_pose, headgear, calibration,
                _COLOR_WIRE_SEARCH, label=label,
                draw_ids=opts.numbers and not has_obs_labels,
                draw_skeleton=opts.skeleton,
            )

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
        if opts.numbers and marker_id not in result.observations:
            cv2.putText(img, f"{marker_id}?", (p[0] + _ID_GAP, p[1] - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.9, _COLOR_PREDICTED, 2, cv2.LINE_AA)

    for marker_id, obs in result.observations.items():
        p = (int(obs.u), int(obs.v))
        radius = 10
        area_px = circularity = None
        if obs.candidate is not None:
            radius = max(int(obs.candidate.equiv_diameter_px / 2) + 4, 10)
            area_px = float(obs.candidate.area_px)
            circularity = float(obs.candidate.circularity)
        cv2.circle(img, p, radius, _COLOR_ASSIGNED, 3, cv2.LINE_AA)
        if opts.numbers or opts.statistics:
            _draw_obs_label(
                img, marker_id, p, radius,
                numbers=opts.numbers,
                statistics=opts.statistics,
                area_px=area_px,
                circularity=circularity,
            )
        predicted = result.predicted_uv.get(marker_id)
        if predicted is not None:
            cv2.line(img, (int(predicted[0]), int(predicted[1])), p, _COLOR_RESIDUAL, 1, cv2.LINE_AA)

    return img


def render_threshold(gray: np.ndarray, cfg: DetectorConfig, scale: float = 1.0) -> np.ndarray:
    """Binary preview reproducing the detector's preprocessing exactly
    (blur -> threshold -> morphology, spec §11). Full resolution by default
    so the mask stays sharp when swapped into the main provider feed; the
    side panel downscales via CSS object-fit."""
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
    if scale != 1.0:
        return cv2.resize(binary, dsize=None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return binary


class MjpegStreamer:
    def __init__(
        self,
        engine: TrackingEngine,
        fps: float = 15.0,
        quality: int = 80,
        render: Callable[[np.ndarray, TrackingResult], np.ndarray] | None = None,
        overlay: OverlayOptions | None = None,
    ):
        self._engine = engine
        self._interval = 1.0 / fps
        self._quality = int(quality)
        self._render = render or render_overlay
        self._overlay = overlay
        self._cache_lock = threading.Lock()
        self._cached_version = -1
        self._cached_overlay_rev = -1
        self._cached_jpeg: bytes | None = None

    def _encode_latest(self) -> bytes | None:
        """Encode the newest frame, reusing the cache when nothing changed."""
        version, gray, result = self._engine.latest_frame()
        overlay_rev = self._overlay.revision if self._overlay is not None else 0
        # Trails age in wall time — skip the JPEG cache while provider trail is on.
        trail_live = bool(self._overlay and self._overlay.provider_trail)
        with self._cache_lock:
            if (
                not trail_live
                and version == self._cached_version
                and overlay_rev == self._cached_overlay_rev
            ):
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
            self._cached_overlay_rev = overlay_rev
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
