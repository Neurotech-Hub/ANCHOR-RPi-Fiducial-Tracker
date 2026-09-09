"""Frame sources.

The tracking engine consumes an abstract :class:`FrameSource`, so the same
codebase runs against:

- ``Picamera2Source`` — real CSI camera on the Raspberry Pi (lazy import of
  picamera2; never imported on development machines),
- ``SyntheticSource`` — renders fiducial projections from a simulated rigid
  motion, enabling full end-to-end development without hardware,
- ``FileSource`` — loops over still-frame fixtures.
"""

from __future__ import annotations

import glob
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

import numpy as np

from ..config import AppConfig
from ..geometry import RigidTransform, matrix_from_euler_deg
from ..models import CameraCalibration, HeadgearModel


@dataclass
class Frame:
    """A single grayscale frame plus capture metadata."""

    gray: np.ndarray  # (H, W) uint8
    monotonic_s: float
    frame_index: int
    exposure_us: float | None = None
    analogue_gain: float | None = None


class FrameSource(ABC):
    """Blocking frame provider. `get_frame()` returns the newest frame."""

    @abstractmethod
    def start(self) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    @abstractmethod
    def get_frame(self) -> Frame:
        """Block until the next frame is available and return it."""

    def set_controls(self, exposure_us: int | None = None, analogue_gain: float | None = None) -> None:
        """Apply manual exposure/gain. No-op for sources without controls."""

    def get_status(self) -> dict:
        return {"type": type(self).__name__}


class Picamera2Source(FrameSource):
    """CSI camera via Picamera2/libcamera (Raspberry Pi only)."""

    def __init__(self, width: int, height: int, fps: float,
                 exposure_us: int | None = None, analogue_gain: float | None = None):
        try:
            from picamera2 import Picamera2  # noqa: PLC0415 — Pi-only dependency
        except ImportError as e:  # pragma: no cover - hardware path
            raise RuntimeError(
                "picamera2 is not available. On Raspberry Pi OS install it with "
                "'sudo apt install python3-picamera2' and use a venv created with "
                "--system-site-packages (see scripts/install_pi.sh). For development "
                "without hardware set camera.source to 'synthetic'."
            ) from e
        self._width = width
        self._height = height
        self._fps = fps
        self._frame_index = 0
        self._picam = Picamera2()
        frame_duration_us = int(1_000_000 / fps)
        controls: dict = {"FrameDurationLimits": (frame_duration_us, frame_duration_us)}
        if exposure_us is not None:
            controls["ExposureTime"] = int(exposure_us)
            controls["AeEnable"] = False
        if analogue_gain is not None:
            controls["AnalogueGain"] = float(analogue_gain)
            controls["AeEnable"] = False
        config = self._picam.create_video_configuration(
            main={"size": (width, height), "format": "YUV420"},
            controls=controls,
        )
        self._picam.configure(config)

    def start(self) -> None:  # pragma: no cover - hardware path
        self._picam.start()

    def stop(self) -> None:  # pragma: no cover - hardware path
        self._picam.stop()
        self._picam.close()

    def get_frame(self) -> Frame:  # pragma: no cover - hardware path
        # YUV420 array layout is (H * 3/2, W); the Y (luminance) plane is the
        # first H rows — exactly the grayscale input the detector wants.
        request = self._picam.capture_request()
        try:
            arr = request.make_array("main")
            metadata = request.get_metadata()
        finally:
            request.release()
        gray = arr[: self._height, : self._width]
        self._frame_index += 1
        return Frame(
            gray=np.ascontiguousarray(gray),
            monotonic_s=time.monotonic(),
            frame_index=self._frame_index,
            exposure_us=metadata.get("ExposureTime"),
            analogue_gain=metadata.get("AnalogueGain"),
        )

    def set_controls(self, exposure_us: int | None = None, analogue_gain: float | None = None) -> None:  # pragma: no cover
        controls: dict = {}
        if exposure_us is not None:
            controls["ExposureTime"] = int(exposure_us)
        if analogue_gain is not None:
            controls["AnalogueGain"] = float(analogue_gain)
        if controls:
            # Manual values imply auto-exposure off (spec §7.3: lock during tracking).
            controls["AeEnable"] = False
            self._picam.set_controls(controls)

    def get_status(self) -> dict:  # pragma: no cover - hardware path
        props = dict(self._picam.camera_properties)
        return {
            "type": "picamera2",
            "camera_model": str(props.get("Model", "unknown")),
            "resolution": [self._width, self._height],
            "target_fps": self._fps,
        }


class _PacedSource(FrameSource):
    """Base for software sources that emit frames at a fixed rate."""

    def __init__(self, fps: float):
        self._fps = fps
        self._period = 1.0 / fps
        self._next_t: float | None = None
        self._frame_index = 0
        # Simulated manual controls so the provider UI workflow can be
        # exercised without hardware.
        self.exposure_us: float | None = 5000.0
        self.analogue_gain: float | None = 4.0

    def start(self) -> None:
        self._next_t = time.monotonic()

    def stop(self) -> None:
        pass

    def set_controls(self, exposure_us: int | None = None, analogue_gain: float | None = None) -> None:
        if exposure_us is not None:
            self.exposure_us = float(exposure_us)
        if analogue_gain is not None:
            self.analogue_gain = float(analogue_gain)

    def _pace(self) -> float:
        assert self._next_t is not None, "source not started"
        now = time.monotonic()
        if now < self._next_t:
            time.sleep(self._next_t - now)
            now = self._next_t
        else:
            # Fell behind: skip ahead rather than accumulating latency.
            self._next_t = now
        self._next_t += self._period
        self._frame_index += 1
        return now


class SyntheticSource(_PacedSource):
    """Renders the headgear fiducials under a slow simulated head motion.

    Amplitudes are configurable so tests can request a perfectly still head.
    """

    def __init__(
        self,
        width: int,
        height: int,
        fps: float,
        calibration: CameraCalibration,
        headgear: HeadgearModel,
        translation_amplitude_mm: float = 2.0,
        rotation_amplitude_deg: float = 1.0,
        period_s: float = 12.0,
        camera_distance_mm: float = 600.0,
        marker_radius_px: float = 9.0,
        noise_sigma: float = 3.0,
    ):
        super().__init__(fps)
        import cv2  # noqa: PLC0415

        self._cv2 = cv2
        self._width = width
        self._height = height
        self._calib = calibration
        self._headgear = headgear
        self._amp_t = translation_amplitude_mm
        self._amp_r = rotation_amplitude_deg
        self._period_s = period_s
        self._marker_radius = marker_radius_px
        self._noise_sigma = noise_sigma
        # Base pose: head facing the camera at the working distance.
        # Rx(180°) maps headgear +Y (superior) to camera -Y (image up) and
        # +Z (anterior) toward the camera.
        self._base = RigidTransform(matrix_from_euler_deg(0.0, 180.0, 0.0), np.array([0.0, 0.0, camera_distance_mm]))
        self._t0 = time.monotonic()
        # Test hooks: render empty frames (occlusion) / shift the whole array
        # in the camera frame (reappear elsewhere) to exercise LOST recovery.
        self.blackout = False
        self.shift_mm = np.zeros(3)

    def current_pose(self, now: float | None = None) -> RigidTransform:
        """T_CH at time `now` — exposed so tests can verify recovery."""
        now = time.monotonic() if now is None else now
        el = now - self._t0
        w = 2.0 * np.pi / self._period_s
        offset = RigidTransform(
            matrix_from_euler_deg(
                self._amp_r * np.sin(w * el * 0.7),
                self._amp_r * np.sin(w * el * 0.9 + 1.0),
                self._amp_r * np.sin(w * el * 1.1 + 2.0),
            ),
            np.array(
                [
                    self._amp_t * np.sin(w * el),
                    self._amp_t * np.sin(w * el * 1.3 + 0.5),
                    self._amp_t * np.sin(w * el * 0.6 + 1.5),
                ]
            ),
        )
        # Offset is a motion of the head expressed in the headgear frame.
        pose = self._base.compose(offset)
        return RigidTransform(pose.R, pose.t + self.shift_mm)

    def get_frame(self) -> Frame:
        cv2 = self._cv2
        now = self._pace()
        if self.blackout:
            img = np.zeros((self._height, self._width), dtype=np.uint8)
            return Frame(
                gray=img,
                monotonic_s=now,
                frame_index=self._frame_index,
                exposure_us=self.exposure_us,
                analogue_gain=self.analogue_gain,
            )
        pose = self.current_pose(now)
        pts_cam = pose.apply(self._headgear.points_mm)
        k = self._calib.camera_matrix
        img = np.zeros((self._height, self._width), dtype=np.uint8)
        if self._noise_sigma > 0:
            noise = np.random.default_rng(self._frame_index).normal(12.0, self._noise_sigma, img.shape)
            img[:] = np.clip(noise, 0, 40).astype(np.uint8)
        for p in pts_cam:
            if p[2] <= 0:
                continue
            u = k[0, 0] * p[0] / p[2] + k[0, 2]
            v = k[1, 1] * p[1] / p[2] + k[1, 2]
            if -50 <= u <= self._width + 50 and -50 <= v <= self._height + 50:
                cv2.circle(img, (int(round(u)), int(round(v))), int(self._marker_radius), 250, -1, lineType=cv2.LINE_AA)
        return Frame(
            gray=img,
            monotonic_s=now,
            frame_index=self._frame_index,
            exposure_us=self.exposure_us,
            analogue_gain=self.analogue_gain,
        )

    def get_status(self) -> dict:
        return {
            "type": "synthetic",
            "camera_model": "synthetic",
            "resolution": [self._width, self._height],
            "target_fps": self._fps,
            "fixture_id": None,
            "source_id": "default",
        }


def _pingpong_index(frame_index_1based: int, n: int) -> int:
    """Map a 1-based frame counter onto 0..n-1..1 (no duplicated endpoints)."""
    if n <= 1:
        return 0
    cycle = 2 * (n - 1)
    pos = (frame_index_1based - 1) % cycle
    if pos < n:
        return pos
    return cycle - pos


class FileSource(_PacedSource):
    """Plays still-frame fixtures at the configured rate.

    ``playback="loop"`` wraps 0..N-1 forever (pose may jump at the seam).
    ``playback="pingpong"`` walks forward then reverse so position is
    continuous at both turnarounds — preferred for fixture soak tests.
    """

    def __init__(
        self,
        pattern: str,
        fps: float,
        width: int,
        height: int,
        *,
        playback: str = "pingpong",
        fixture_id: str | None = None,
    ):
        super().__init__(fps)
        import cv2  # noqa: PLC0415

        if playback not in ("loop", "pingpong"):
            raise ValueError(f"unknown file playback mode '{playback}'")
        self._cv2 = cv2
        self._paths = sorted(glob.glob(pattern))
        if not self._paths:
            raise RuntimeError(f"file source: no images match pattern '{pattern}'")
        self._width = width
        self._height = height
        self._playback = playback
        self._fixture_id = fixture_id
        self._cache: dict[str, np.ndarray] = {}

    def _index_for_frame(self) -> int:
        n = len(self._paths)
        if self._playback == "pingpong":
            return _pingpong_index(self._frame_index, n)
        return (self._frame_index - 1) % n

    def _load(self, path: str) -> np.ndarray:
        if path not in self._cache:
            img = self._cv2.imread(path, self._cv2.IMREAD_GRAYSCALE)
            if img is None:
                raise RuntimeError(f"file source: cannot read '{path}'")
            if img.shape != (self._height, self._width):
                img = self._cv2.resize(img, (self._width, self._height))
            self._cache[path] = img
        return self._cache[path]

    def get_frame(self) -> Frame:
        now = self._pace()
        path = self._paths[self._index_for_frame()]
        return Frame(
            gray=self._load(path).copy(),
            monotonic_s=now,
            frame_index=self._frame_index,
            exposure_us=self.exposure_us,
            analogue_gain=self.analogue_gain,
        )

    def get_status(self) -> dict:
        return {
            "type": "file",
            "resolution": [self._width, self._height],
            "target_fps": self._fps,
            "n_images": len(self._paths),
            "playback": self._playback,
            "fixture_id": self._fixture_id,
            "source_id": self._fixture_id,
        }


def create_frame_source(
    config: AppConfig,
    calibration: CameraCalibration,
    headgear: HeadgearModel,
    *,
    fixture_id: str | None = None,
) -> FrameSource:
    cam = config.camera
    if cam.source == "picamera2":
        return Picamera2Source(cam.width, cam.height, cam.fps, cam.exposure_us, cam.analogue_gain)
    if cam.source == "synthetic":
        return SyntheticSource(cam.width, cam.height, cam.fps, calibration, headgear)
    if cam.source == "file":
        return FileSource(
            cam.file_pattern,
            cam.fps,
            cam.width,
            cam.height,
            playback="pingpong",
            fixture_id=fixture_id,
        )
    raise ValueError(f"unknown camera source '{cam.source}'")
