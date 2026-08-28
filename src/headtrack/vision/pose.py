"""Projection helpers and PnP pose estimation (spec §14)."""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from ..config import PoseConfig
from ..geometry import RigidTransform
from ..models import CameraCalibration, HeadgearModel


def project_points(
    points_3d: np.ndarray, transform: RigidTransform, calibration: CameraCalibration
) -> np.ndarray:
    """Project (N, 3) headgear-frame points to (N, 2) pixels via T_CH."""
    rvec, _ = cv2.Rodrigues(transform.R)
    projected, _ = cv2.projectPoints(
        np.asarray(points_3d, dtype=np.float64).reshape(-1, 3),
        rvec,
        transform.t.reshape(3, 1),
        calibration.camera_matrix,
        calibration.distortion_coefficients,
    )
    return projected.reshape(-1, 2)


@dataclass
class PoseSolution:
    transform: RigidTransform  # T_CH: headgear -> camera
    used_marker_ids: list[int]
    rms_px: float
    per_marker_error_px: dict[int, float] = field(default_factory=dict)
    rejected_marker_id: int | None = None

    @property
    def max_error_px(self) -> float:
        return max(self.per_marker_error_px.values()) if self.per_marker_error_px else 0.0


def _solve(
    object_pts: np.ndarray,
    image_pts: np.ndarray,
    calibration: CameraCalibration,
    initial: RigidTransform | None,
) -> RigidTransform | None:
    object_pts = np.ascontiguousarray(object_pts, dtype=np.float64).reshape(-1, 1, 3)
    image_pts = np.ascontiguousarray(image_pts, dtype=np.float64).reshape(-1, 1, 2)
    if initial is not None:
        # Levenberg-Marquardt refinement from the previous pose (works for
        # any n >= 4 and exploits small inter-frame motion).
        rvec0, _ = cv2.Rodrigues(initial.R)
        tvec0 = initial.t.reshape(3, 1).copy()
        ok, rvec, tvec = cv2.solvePnP(
            object_pts, image_pts, calibration.camera_matrix,
            calibration.distortion_coefficients,
            rvec=rvec0, tvec=tvec0, useExtrinsicGuess=True,
            flags=cv2.SOLVEPNP_ITERATIVE,
        )
        if not ok:
            return None
    else:
        # Cold start: SQPnP handles n >= 3 (the iterative solver's DLT
        # initialization needs >= 6 points), then LM refinement.
        ok, rvec, tvec = cv2.solvePnP(
            object_pts, image_pts, calibration.camera_matrix,
            calibration.distortion_coefficients,
            flags=cv2.SOLVEPNP_SQPNP,
        )
        if not ok:
            return None
        rvec, tvec = cv2.solvePnPRefineLM(
            object_pts, image_pts, calibration.camera_matrix,
            calibration.distortion_coefficients, rvec, tvec,
        )
    r_mat, _ = cv2.Rodrigues(rvec)
    return RigidTransform(r_mat, tvec.reshape(3))


def _residuals(
    marker_ids: list[int],
    object_pts: np.ndarray,
    image_pts: np.ndarray,
    transform: RigidTransform,
    calibration: CameraCalibration,
) -> tuple[float, dict[int, float]]:
    reprojected = project_points(object_pts, transform, calibration)
    errors = np.linalg.norm(reprojected - image_pts, axis=1)
    rms = float(np.sqrt(np.mean(errors**2)))
    return rms, {m: float(e) for m, e in zip(marker_ids, errors)}


def estimate_pose(
    observations: dict[int, tuple[float, float]],
    headgear: HeadgearModel,
    calibration: CameraCalibration,
    cfg: PoseConfig,
    initial: RigidTransform | None = None,
) -> PoseSolution | None:
    """Solve T_CH from marker_id -> (u, v) correspondences.

    Requires >= 4 correspondences. With 5, attempts single-outlier rejection
    per spec §14.2: when residuals indicate an outlier, each marker is
    dropped in turn (deterministic small-N search) and the best 4-point
    solution replaces the full solution only if it is clearly better.
    """
    marker_ids = sorted(observations.keys())
    if len(marker_ids) < 4:
        return None

    object_pts = headgear.points_for(marker_ids)
    image_pts = np.array([observations[m] for m in marker_ids], dtype=np.float64)

    transform = _solve(object_pts, image_pts, calibration, initial)
    if transform is None:
        return None
    rms, per_marker = _residuals(marker_ids, object_pts, image_pts, transform, calibration)
    solution = PoseSolution(transform, marker_ids, rms, per_marker)

    if len(marker_ids) < 5:
        return solution

    if max(per_marker.values()) <= cfg.outlier_residual_px:
        return solution

    # Leave-one-out: an outlier skews the full solution enough that the
    # largest residual is not always on the corrupted marker, so try
    # dropping each in turn and keep the best 4-point re-solve.
    best: PoseSolution | None = None
    for dropped in marker_ids:
        kept = [m for m in marker_ids if m != dropped]
        sub_obj = headgear.points_for(kept)
        sub_img = np.array([observations[m] for m in kept], dtype=np.float64)
        sub_transform = _solve(sub_obj, sub_img, calibration, initial or transform)
        if sub_transform is None:
            continue
        sub_rms, sub_per = _residuals(kept, sub_obj, sub_img, sub_transform, calibration)
        if best is None or sub_rms < best.rms_px:
            best = PoseSolution(sub_transform, kept, sub_rms, sub_per, rejected_marker_id=dropped)

    if best is not None and best.rms_px <= rms * (1.0 - cfg.outlier_improvement_fraction):
        return best
    return solution
