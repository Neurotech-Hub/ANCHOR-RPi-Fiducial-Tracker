"""Typed data structures shared across the tracking pipeline."""

from __future__ import annotations

import json
import hashlib
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

import numpy as np
import yaml

from .geometry import RigidTransform


class TrackingState(str, Enum):
    IDLE = "IDLE"
    SETUP = "SETUP"
    READY = "READY"
    BASELINING = "BASELINING"
    TRACKING_GOOD = "TRACKING_GOOD"
    TRACKING_DEGRADED = "TRACKING_DEGRADED"
    LOST = "LOST"
    STOPPED = "STOPPED"


@dataclass
class BlobCandidate:
    """A bright blob detected in one frame."""

    u: float
    v: float
    area_px: float
    bbox: tuple[int, int, int, int]  # x, y, w, h
    equiv_diameter_px: float
    mean_intensity: float
    peak_intensity: float
    circularity: float
    aspect_ratio: float

    @property
    def center(self) -> tuple[float, float]:
        return (self.u, self.v)


@dataclass
class RejectedBlob:
    """A contour that passed thresholding but failed a detector filter.
    Surfaced in the provider overlay so tuning problems are visible."""

    u: float
    v: float
    area_px: float
    reason: str


@dataclass
class MarkerObservation:
    """A blob candidate attributed to a known marker ID."""

    marker_id: int
    u: float
    v: float
    candidate: BlobCandidate | None = None
    ambiguous: bool = False


@dataclass
class MarkerTrack:
    """Per-marker temporal bookkeeping across frames."""

    marker_id: int
    last_diameter_px: float | None = None
    last_seen_frame: int | None = None
    last_uv: tuple[float, float] | None = None
    velocity_px: float = 0.0  # smoothed per-frame pixel speed
    predicted_uv: tuple[float, float] | None = None
    visible: bool = False


@dataclass(frozen=True)
class Pose6DOF:
    """Relative pose expressed in the baseline headgear frame."""

    x_mm: float = 0.0
    y_mm: float = 0.0
    z_mm: float = 0.0
    roll_deg: float = 0.0
    pitch_deg: float = 0.0
    yaw_deg: float = 0.0

    def as_dict(self) -> dict[str, float]:
        return {
            "x_mm": round(self.x_mm, 4),
            "y_mm": round(self.y_mm, 4),
            "z_mm": round(self.z_mm, 4),
            "roll_deg": round(self.roll_deg, 4),
            "pitch_deg": round(self.pitch_deg, 4),
            "yaw_deg": round(self.yaw_deg, 4),
        }


@dataclass
class TrackingQuality:
    marker_count: int = 0
    visible_marker_ids: list[int] = field(default_factory=list)
    reprojection_rms_px: float | None = None
    max_marker_error_px: float | None = None
    rejected_marker_id: int | None = None
    confidence: float = 0.0


@dataclass
class FrameTiming:
    capture_monotonic_s: float = 0.0
    detect_ms: float = 0.0
    associate_ms: float = 0.0
    pose_ms: float = 0.0
    total_ms: float = 0.0


@dataclass
class TrackingResult:
    """Complete per-frame output published by the tracking engine."""

    frame_id: int
    timestamp_monotonic_s: float
    utc_time: str
    state: TrackingState
    candidates: list[BlobCandidate] = field(default_factory=list)
    rejects: list[RejectedBlob] = field(default_factory=list)
    observations: dict[int, MarkerObservation] = field(default_factory=dict)
    predicted_uv: dict[int, tuple[float, float]] = field(default_factory=dict)
    quality: TrackingQuality = field(default_factory=TrackingQuality)
    pose_camera: RigidTransform | None = None  # T_CH (headgear -> camera)
    raw_pose: Pose6DOF | None = None
    filtered_pose: Pose6DOF | None = None
    effective_motion_mm: float | None = None
    patient_x_mm: float | None = None
    patient_y_mm: float | None = None
    exposure_us: float | None = None
    analogue_gain: float | None = None
    timing: FrameTiming = field(default_factory=FrameTiming)
    fps: float = 0.0
    session_id: str | None = None
    # Auto-detection (constellation search) status while unlocked
    locked: bool = False
    search_pose: RigidTransform | None = None  # best hypothesis T_CH
    search_confidence: float | None = None
    # Tracking mode ("fiducial" | "imu"). IMU results carry rotation-only
    # output in degrees; translation fields stay unset.
    mode: str = "fiducial"
    effective_rotation_deg: float | None = None
    raw_effective_rotation_deg: float | None = None
    angular_velocity_dps: float | None = None
    patient_x_deg: float | None = None
    patient_y_deg: float | None = None
    imu: dict | None = None  # BLE connection snapshot (IMU mode)


class CalibrationError(RuntimeError):
    pass


@dataclass
class CameraCalibration:
    camera_model: str
    resolution: tuple[int, int]
    camera_matrix: np.ndarray  # (3, 3)
    distortion_coefficients: np.ndarray  # (N,)
    rms_reprojection_error_px: float
    date: str = ""
    notes: str = ""
    source_path: str | None = None

    @staticmethod
    def load(path: str | Path) -> "CameraCalibration":
        path = Path(path)
        with open(path) as f:
            data = json.load(f)
        cam = np.asarray(data["camera_matrix"], dtype=np.float64)
        if cam.shape != (3, 3):
            raise CalibrationError(f"camera_matrix must be 3x3, got {cam.shape}")
        dist = np.asarray(data.get("distortion_coefficients", []), dtype=np.float64).reshape(-1)
        res = tuple(int(v) for v in data["resolution"])
        if len(res) != 2 or res[0] <= 0 or res[1] <= 0:
            raise CalibrationError(f"invalid resolution {res}")
        return CameraCalibration(
            camera_model=data.get("camera_model", "unknown"),
            resolution=res,  # type: ignore[arg-type]
            camera_matrix=cam,
            distortion_coefficients=dist,
            rms_reprojection_error_px=float(data.get("rms_reprojection_error_px", 0.0)),
            date=data.get("date", ""),
            notes=data.get("notes", ""),
            source_path=str(path),
        )

    def save(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            json.dump(
                {
                    "camera_model": self.camera_model,
                    "resolution": list(self.resolution),
                    "camera_matrix": self.camera_matrix.tolist(),
                    "distortion_coefficients": self.distortion_coefficients.tolist(),
                    "rms_reprojection_error_px": self.rms_reprojection_error_px,
                    "date": self.date,
                    "notes": self.notes,
                },
                f,
                indent=2,
            )

    def validate_resolution(self, width: int, height: int) -> None:
        if (width, height) != self.resolution:
            raise CalibrationError(
                f"calibration resolution {self.resolution} does not match "
                f"capture resolution ({width}, {height})"
            )

    @staticmethod
    def synthetic(width: int = 1920, height: int = 1080, focal_px: float = 1400.0) -> "CameraCalibration":
        """Nominal pinhole model for synthetic/simulator use only."""
        cam = np.array(
            [[focal_px, 0.0, width / 2.0], [0.0, focal_px, height / 2.0], [0.0, 0.0, 1.0]]
        )
        return CameraCalibration(
            camera_model="synthetic",
            resolution=(width, height),
            camera_matrix=cam,
            distortion_coefficients=np.zeros(5),
            rms_reprojection_error_px=0.0,
            notes="synthetic nominal calibration — not for quantitative use",
        )


class HeadgearError(RuntimeError):
    pass


@dataclass
class HeadgearModel:
    name: str
    marker_ids: list[int]
    points_mm: np.ndarray  # (N, 3), row i corresponds to marker_ids[i]
    feedback_reference_point: np.ndarray  # (3,)
    motion_envelope_radius_mm: float
    marker_diameter_mm: float = 15.0
    skeleton: list[tuple[int, int]] = field(default_factory=list)
    source_path: str | None = None
    checksum: str | None = None

    def point_for(self, marker_id: int) -> np.ndarray:
        return self.points_mm[self.marker_ids.index(marker_id)]

    def points_for(self, marker_ids: list[int]) -> np.ndarray:
        return np.array([self.point_for(m) for m in marker_ids])

    def skeleton_edges(self) -> list[tuple[int, int]]:
        """Wireframe edges for overlays. Defaults to a star from the marker
        nearest the constellation centroid when the file defines none."""
        if self.skeleton:
            return self.skeleton
        centroid = self.points_mm.mean(axis=0)
        center = self.marker_ids[
            int(np.argmin(np.linalg.norm(self.points_mm - centroid, axis=1)))
        ]
        return [(center, m) for m in self.marker_ids if m != center]

    @staticmethod
    def load(path: str | Path) -> "HeadgearModel":
        path = Path(path)
        raw = path.read_bytes()
        data = yaml.safe_load(raw)
        markers = data.get("markers")
        if not markers or len(markers) < 4:
            raise HeadgearError(f"headgear file {path} must define at least 4 markers")
        ids: list[int] = []
        pts: list[list[float]] = []
        for m in markers:
            ids.append(int(m["id"]))
            pos = m["position"]
            if len(pos) != 3:
                raise HeadgearError(f"marker {m['id']}: position must be [x, y, z]")
            pts.append([float(v) for v in pos])
        if len(set(ids)) != len(ids):
            raise HeadgearError("duplicate marker ids in headgear file")
        skeleton: list[tuple[int, int]] = []
        for edge in data.get("skeleton", []) or []:
            if len(edge) != 2 or edge[0] not in ids or edge[1] not in ids:
                raise HeadgearError(f"skeleton edge {edge} references unknown marker ids")
            skeleton.append((int(edge[0]), int(edge[1])))
        return HeadgearModel(
            name=data.get("name", path.stem),
            marker_ids=ids,
            points_mm=np.asarray(pts, dtype=np.float64),
            marker_diameter_mm=float(data.get("marker_diameter_mm", 15.0)),
            skeleton=skeleton,
            feedback_reference_point=np.asarray(
                data.get("feedback_reference_point", [0.0, 0.0, -50.0]), dtype=np.float64
            ),
            motion_envelope_radius_mm=float(data.get("motion_envelope_radius_mm", 100.0)),
            source_path=str(path),
            checksum=hashlib.sha256(raw).hexdigest(),
        )
