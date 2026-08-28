"""Synthetic tracking simulator (spec §30.3).

Generates rigid poses, projects the headgear markers through a nominal
camera model, and can add pixel noise, marker dropout, and outliers — so
association and pose estimation can be developed and regression-tested
without any hardware.
"""

from __future__ import annotations

import random

import numpy as np

from headtrack.geometry import RigidTransform, matrix_from_euler_deg
from headtrack.models import BlobCandidate, CameraCalibration, HeadgearModel
from headtrack.vision.pose import project_points

# Asymmetric, non-coplanar 5-marker constellation (mm) — mirrors the spec's
# example layout but is defined inline so tests do not depend on config files.
DEFAULT_MARKERS = {
    1: [-52.4, 28.1, 8.5],
    2: [-38.2, -31.5, 4.2],
    3: [43.8, -27.3, 10.4],
    4: [2.1, -45.0, 21.0],
    5: [59.4, 15.2, -1.8],
}


def make_headgear(markers: dict[int, list[float]] | None = None) -> HeadgearModel:
    markers = markers or DEFAULT_MARKERS
    ids = sorted(markers.keys())
    return HeadgearModel(
        name="synthetic_headgear",
        marker_ids=ids,
        points_mm=np.array([markers[i] for i in ids], dtype=np.float64),
        feedback_reference_point=np.array([0.0, 0.0, -50.0]),
        motion_envelope_radius_mm=100.0,
    )


def make_calibration(width: int = 1920, height: int = 1080, focal_px: float = 1400.0) -> CameraCalibration:
    return CameraCalibration.synthetic(width, height, focal_px)


class SyntheticScene:
    """Head at a working distance in front of a nominal camera."""

    def __init__(
        self,
        calibration: CameraCalibration | None = None,
        headgear: HeadgearModel | None = None,
        camera_distance_mm: float = 600.0,
        seed: int = 0,
    ):
        self.calibration = calibration or make_calibration()
        self.headgear = headgear or make_headgear()
        # Head facing the camera: Rx(180°) maps +Y_H (superior) to image-up
        # and +Z_H (anterior) toward the camera.
        self.base = RigidTransform(
            matrix_from_euler_deg(0.0, 180.0, 0.0),
            np.array([0.0, 0.0, camera_distance_mm]),
        )
        self.rng = np.random.default_rng(seed)
        self._pyrng = random.Random(seed)

    def pose(
        self,
        x_mm: float = 0.0,
        y_mm: float = 0.0,
        z_mm: float = 0.0,
        roll_deg: float = 0.0,
        pitch_deg: float = 0.0,
        yaw_deg: float = 0.0,
    ) -> RigidTransform:
        """T_CH for a head displaced from baseline by the given offsets
        (expressed in the headgear frame, matching the reporting convention)."""
        offset = RigidTransform(
            matrix_from_euler_deg(roll_deg, pitch_deg, yaw_deg),
            np.array([x_mm, y_mm, z_mm]),
        )
        return self.base.compose(offset)

    def project(
        self,
        transform: RigidTransform,
        noise_px: float = 0.0,
        dropout: set[int] | None = None,
        outlier_marker: int | None = None,
        outlier_shift_px: float = 15.0,
    ) -> dict[int, tuple[float, float]]:
        """marker_id -> (u, v) observations for the given pose."""
        dropout = dropout or set()
        projected = project_points(self.headgear.points_mm, transform, self.calibration)
        observations: dict[int, tuple[float, float]] = {}
        for marker_id, (u, v) in zip(self.headgear.marker_ids, projected):
            if marker_id in dropout:
                continue
            if noise_px > 0:
                u += self.rng.normal(0.0, noise_px)
                v += self.rng.normal(0.0, noise_px)
            if marker_id == outlier_marker:
                angle = self.rng.uniform(0, 2 * np.pi)
                u += outlier_shift_px * np.cos(angle)
                v += outlier_shift_px * np.sin(angle)
            observations[marker_id] = (float(u), float(v))
        return observations

    def candidates(
        self,
        transform: RigidTransform,
        noise_px: float = 0.0,
        dropout: set[int] | None = None,
        extra: list[tuple[float, float]] | None = None,
        diameter_px: float = 18.0,
    ) -> list[BlobCandidate]:
        """Observations wrapped as detector-style BlobCandidates (identity is
        intentionally discarded, as a real detector would)."""
        blobs = [
            _blob(u, v, diameter_px)
            for u, v in self.project(transform, noise_px=noise_px, dropout=dropout).values()
        ]
        for u, v in extra or []:
            blobs.append(_blob(u, v, diameter_px))
        # Shuffle so tests cannot rely on ordering.
        self._pyrng.shuffle(blobs)
        return blobs


def _blob(u: float, v: float, diameter_px: float) -> BlobCandidate:
    area = np.pi * (diameter_px / 2.0) ** 2
    half = diameter_px / 2.0
    return BlobCandidate(
        u=u,
        v=v,
        area_px=float(area),
        bbox=(int(u - half), int(v - half), int(diameter_px), int(diameter_px)),
        equiv_diameter_px=diameter_px,
        mean_intensity=240.0,
        peak_intensity=252.0,
        circularity=0.95,
        aspect_ratio=1.0,
    )
