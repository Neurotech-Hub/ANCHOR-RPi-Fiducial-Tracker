"""Typed application configuration loaded from YAML."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field


class CameraConfig(BaseModel):
    source: Literal["picamera2", "synthetic", "file"] = "picamera2"
    width: int = 1920
    height: int = 1080
    fps: float = 30.0
    exposure_us: int | None = 5000
    analogue_gain: float | None = 4.0
    file_pattern: str = "tests/fixtures/*.png"


class CalibrationConfig(BaseModel):
    path: str = "var/calibration/camera.json"


class HeadgearConfig(BaseModel):
    path: str = "config/headgear/headband_v1.yaml"


class DetectorConfig(BaseModel):
    threshold: int = Field(220, ge=0, le=255)
    blur_ksize: int = 0
    morphology_kernel: int = 0
    min_area_px: float = 25.0
    max_area_px: float = 2000.0
    min_circularity: float = 0.65
    max_aspect_ratio: float = 1.5
    max_candidates: int = 30


class AssociationConfig(BaseModel):
    # Base gate; the effective per-marker gate grows with recent pixel
    # velocity (handheld motion) up to max_gate_factor * max_distance_px.
    max_distance_px: float = 80.0
    velocity_gain: float = 2.5
    max_gate_factor: float = 4.0
    max_radius_change_fraction: float = 0.5


class PoseConfig(BaseModel):
    max_reprojection_rms_px: float = 2.0
    max_marker_reprojection_px: float = 4.0
    outlier_residual_px: float = 3.0
    outlier_improvement_fraction: float = 0.5
    max_jump_mm: float = 30.0
    max_jump_deg: float = 15.0


class ConstellationConfig(BaseModel):
    """Global correspondence search (auto-detection of markers)."""

    enabled: bool = True
    max_candidates: int = 10          # brightest blobs fed to the search
    min_matched: int = 4              # markers a hypothesis must explain
    match_gate_px: float = 25.0       # projection-to-candidate match radius
    accept_rms_px: float = 5.0        # hypotheses above this RMS are discarded
    accept_confidence: float = 0.8    # lock threshold
    stable_frames: int = 3            # consecutive confident searches to lock
    max_rotation_deg: float = 120.0   # bound from camera-facing orientation
    search_interval_frames: int = 3   # run every Nth frame while unlocked
    min_distance_mm: float = 200.0    # working-distance range for pruning
    max_distance_mm: float = 2000.0


class TrackingConfig(BaseModel):
    min_markers: int = 4
    lost_grace_frames: int = 5
    baseline_frames: int = 20
    baseline_max_frames: int = 90
    baseline_stability_mm: float = 1.0


class OneEuroParams(BaseModel):
    min_cutoff: float = 1.0
    beta: float = 0.05
    d_cutoff: float = 1.0


class FilterConfig(BaseModel):
    enabled: bool = True
    type: Literal["one_euro"] = "one_euro"
    translation: OneEuroParams = OneEuroParams()
    rotation: OneEuroParams = OneEuroParams()
    patient: OneEuroParams = OneEuroParams(min_cutoff=0.8, beta=0.03)


class MotionConfig(BaseModel):
    envelope_radius_mm: float = 100.0


class FeedbackConfig(BaseModel):
    reference_point_mm: list[float] = [0.0, 0.0, -50.0]
    x_axis: list[float] = [1.0, 0.0, 0.0]
    y_axis: list[float] = [0.0, 1.0, 0.0]
    # Preferred px/mm on large screens; patient UI shrinks to fit smaller viewports.
    mm_to_screen_scale: float = 18.0
    invert_x: bool = False
    invert_y: bool = False
    deadband_mm: float = 0.0
    # Guide-circle radius (mm of head motion). The patient display uses a
    # normalized tanh scale: extra gain near the origin, soft compression
    # toward boundary_mm, and boundary_mm of motion lands on the boundary ring.
    max_display_mm: float = 15.0
    # Outer ring: mm of motion that maps to the edge of the display. Defaults
    # to 1.6× max_display_mm when omitted / null in YAML consumers.
    boundary_mm: float | None = 50.0
    # Curvature of the tanh scale; smaller = more center-sensitive (bounded
    # vs. boundary_mm). Defaults to ~0.35× max_display_mm when null.
    response_mm: float | None = 5.0


class WebConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8000
    mjpeg_fps: float = 15.0
    mjpeg_quality: int = 80
    stale_after_ms: int = 500


class LoggingConfig(BaseModel):
    enabled: bool = True
    directory: str = "var/sessions"
    queue_size: int = 2000


class AppConfig(BaseModel):
    camera: CameraConfig = CameraConfig()
    calibration: CalibrationConfig = CalibrationConfig()
    headgear: HeadgearConfig = HeadgearConfig()
    detector: DetectorConfig = DetectorConfig()
    association: AssociationConfig = AssociationConfig()
    pose: PoseConfig = PoseConfig()
    constellation: ConstellationConfig = ConstellationConfig()
    tracking: TrackingConfig = TrackingConfig()
    filter: FilterConfig = FilterConfig()
    motion: MotionConfig = MotionConfig()
    feedback: FeedbackConfig = FeedbackConfig()
    web: WebConfig = WebConfig()
    logging: LoggingConfig = LoggingConfig()

    source_path: str | None = None


def load_config(path: str | Path | None = None) -> AppConfig:
    """Load YAML config; environment variable HEADTRACK_CAMERA_SOURCE may
    override camera.source (used by `make run-synthetic` and tests)."""
    data: dict = {}
    if path is not None:
        with open(path) as f:
            data = yaml.safe_load(f) or {}
    cfg = AppConfig(**data)
    cfg.source_path = str(path) if path else None
    env_source = os.environ.get("HEADTRACK_CAMERA_SOURCE")
    if env_source:
        cfg.camera.source = env_source  # type: ignore[assignment]
    return cfg


class ConfigStore:
    """Thread-safe holder for the live application configuration.

    The tracking thread reads sections per-frame; the web layer applies
    updates from PUT /api/config. Pydantic models are swapped atomically.
    """

    # Sections that may be updated at runtime through the API.
    RUNTIME_SECTIONS = (
        "detector", "association", "pose", "constellation",
        "tracking", "filter", "motion", "feedback",
    )

    def __init__(self, config: AppConfig):
        self._lock = threading.Lock()
        self._config = config

    @property
    def config(self) -> AppConfig:
        with self._lock:
            return self._config

    def update(self, partial: dict) -> AppConfig:
        """Merge a partial dict of runtime sections into the config."""
        with self._lock:
            data = self._config.model_dump(exclude={"source_path"})
            for section, values in partial.items():
                if section not in self.RUNTIME_SECTIONS:
                    raise ValueError(f"section '{section}' is not runtime-updatable")
                if not isinstance(values, dict):
                    raise ValueError(f"section '{section}' must be an object")
                data[section].update(values)
            new_cfg = AppConfig(**data)
            new_cfg.source_path = self._config.source_path
            self._config = new_cfg
            return new_cfg

    def set_camera_source(self, source: str, file_pattern: str | None = None) -> AppConfig:
        """Update camera.source / file_pattern in memory (simulator fixture swap)."""
        with self._lock:
            data = self._config.model_dump(exclude={"source_path"})
            data["camera"]["source"] = source
            if file_pattern is not None:
                data["camera"]["file_pattern"] = file_pattern
            new_cfg = AppConfig(**data)
            new_cfg.source_path = self._config.source_path
            self._config = new_cfg
            return new_cfg
