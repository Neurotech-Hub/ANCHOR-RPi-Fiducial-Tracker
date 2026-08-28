"""Motion metrics (spec §17) and patient feedback mapping (spec §18).

All metrics operate on the relative transform T_rel = inv(T0) @ T_t, which
expresses current positions of head-fixed points in the baseline headgear
frame (mm).
"""

from __future__ import annotations

import numpy as np

from ..config import FeedbackConfig, MotionConfig
from ..geometry import RigidTransform, euler_from_matrix_deg
from ..models import Pose6DOF


def relative_pose_6dof(t_rel: RigidTransform) -> Pose6DOF:
    """Decompose T_rel into translation (mm) and roll/pitch/yaw (deg) in the
    baseline headgear frame (+X patient right, +Y superior, +Z anterior)."""
    euler = euler_from_matrix_deg(t_rel.R)
    return Pose6DOF(
        x_mm=float(t_rel.t[0]),
        y_mm=float(t_rel.t[1]),
        z_mm=float(t_rel.t[2]),
        roll_deg=euler.roll,
        pitch_deg=euler.pitch,
        yaw_deg=euler.yaw,
    )


def envelope_points(radius_mm: float) -> np.ndarray:
    """Six axis-aligned reference points on the virtual head envelope."""
    r = float(radius_mm)
    return np.array(
        [
            [r, 0, 0], [-r, 0, 0],
            [0, r, 0], [0, -r, 0],
            [0, 0, r], [0, 0, -r],
        ],
        dtype=np.float64,
    )


def effective_motion_mm(t_rel: RigidTransform, cfg: MotionConfig) -> float:
    """Effective maximum displacement: the largest movement of any envelope
    reference point under T_rel (converts rotation + translation into one
    physically interpretable millimeter value)."""
    pts = envelope_points(cfg.envelope_radius_mm)
    displaced = t_rel.apply(pts)
    return float(np.linalg.norm(displaced - pts, axis=1).max())


def patient_feedback_mm(t_rel: RigidTransform, cfg: FeedbackConfig) -> tuple[float, float]:
    """Displacement of the feedback reference point, projected onto the
    configured patient-screen axes (mm). Deadband applied radially."""
    p = np.asarray(cfg.reference_point_mm, dtype=np.float64)
    disp = t_rel.apply(p) - p
    x_axis = np.asarray(cfg.x_axis, dtype=np.float64)
    y_axis = np.asarray(cfg.y_axis, dtype=np.float64)
    x = float(disp @ x_axis / np.linalg.norm(x_axis))
    y = float(disp @ y_axis / np.linalg.norm(y_axis))
    if cfg.invert_x:
        x = -x
    if cfg.invert_y:
        y = -y
    if cfg.deadband_mm > 0.0:
        r = (x * x + y * y) ** 0.5
        if r <= cfg.deadband_mm:
            return (0.0, 0.0)
        scale = (r - cfg.deadband_mm) / r
        x, y = x * scale, y * scale
    return (x, y)
