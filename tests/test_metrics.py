"""Motion metric and coordinate-sign tests (spec §30.1)."""

import numpy as np

from headtrack.config import FeedbackConfig, MotionConfig
from headtrack.geometry import RigidTransform, matrix_from_euler_deg
from headtrack.vision.metrics import (
    effective_motion_mm,
    patient_feedback_mm,
    relative_pose_6dof,
)

from synthetic import SyntheticScene

MOTION = MotionConfig(envelope_radius_mm=100.0)
FEEDBACK = FeedbackConfig()


def rel(x=0.0, y=0.0, z=0.0, roll=0.0, pitch=0.0, yaw=0.0) -> RigidTransform:
    return RigidTransform(matrix_from_euler_deg(roll, pitch, yaw), np.array([x, y, z]))


def test_pure_translation_effective_motion():
    """Translation moves every envelope point by exactly the translation."""
    t_rel = rel(x=1.0)
    assert abs(effective_motion_mm(t_rel, MOTION) - 1.0) < 1e-9
    t_rel = rel(x=0.3, y=0.4, z=0.0)
    assert abs(effective_motion_mm(t_rel, MOTION) - 0.5) < 1e-9


def test_pure_rotation_effective_motion():
    """Rotation by theta moves a point at radius R by 2*R*sin(theta/2)."""
    theta = 1.0  # degrees
    expected = 2.0 * 100.0 * np.sin(np.deg2rad(theta) / 2.0)
    for axis in ("roll", "pitch", "yaw"):
        t_rel = rel(**{axis: theta})
        d = effective_motion_mm(t_rel, MOTION)
        assert abs(d - expected) < 1e-6, f"{axis}: {d} vs {expected}"


def test_small_rotation_meets_half_mm_scale():
    """0.29 deg at R=100 mm ~ 0.5 mm — the sensitivity regime of interest."""
    t_rel = rel(yaw=0.2865)
    assert abs(effective_motion_mm(t_rel, MOTION) - 0.5) < 0.01


def test_relative_pose_6dof_signs():
    p = relative_pose_6dof(rel(x=1.5, y=-0.5, z=2.0, roll=0.3, pitch=-0.2, yaw=0.4))
    assert abs(p.x_mm - 1.5) < 1e-9
    assert abs(p.y_mm + 0.5) < 1e-9
    assert abs(p.z_mm - 2.0) < 1e-9
    assert abs(p.roll_deg - 0.3) < 1e-9
    assert abs(p.pitch_deg + 0.2) < 1e-9
    assert abs(p.yaw_deg - 0.4) < 1e-9


def test_patient_feedback_pure_translation():
    x, y = patient_feedback_mm(rel(x=1.0, y=2.0, z=3.0), FEEDBACK)
    assert abs(x - 1.0) < 1e-9  # x_axis = +X_H (patient right)
    assert abs(y - 2.0) < 1e-9  # y_axis = +Y_H (superior)


def test_patient_feedback_rotation_contributes():
    """Yaw rotates the anterior reference point [0,0,-50], producing lateral
    feedback motion (spec §18.1)."""
    x, y = patient_feedback_mm(rel(yaw=1.0), FEEDBACK)
    # Ry(1 deg) applied to (0,0,-50): x' = -50*sin(1 deg) ~ -0.8727
    assert abs(x - (-50.0 * np.sin(np.deg2rad(1.0)))) < 1e-9
    assert abs(y) < 1e-9


def test_patient_feedback_inversion_flags():
    cfg = FeedbackConfig(invert_x=True, invert_y=True)
    x, y = patient_feedback_mm(rel(x=1.0, y=2.0), cfg)
    assert abs(x + 1.0) < 1e-9
    assert abs(y + 2.0) < 1e-9


def test_patient_feedback_deadband():
    cfg = FeedbackConfig(deadband_mm=1.0)
    assert patient_feedback_mm(rel(x=0.5), cfg) == (0.0, 0.0)
    x, y = patient_feedback_mm(rel(x=2.0), cfg)
    assert abs(x - 1.0) < 1e-9  # radial deadband subtracted
    assert abs(y) < 1e-9


def test_end_to_end_sign_convention_patient_right():
    """Full chain: patient moves right 1 mm -> recovered relative pose has
    +x_mm ~ 1.0 regardless of camera orientation (spec §30.1 Coordinate Signs)."""
    from headtrack.config import PoseConfig
    from headtrack.vision.pose import estimate_pose

    scene = SyntheticScene()
    baseline_truth = scene.pose()
    moved_truth = scene.pose(x_mm=1.0)

    sol0 = estimate_pose(scene.project(baseline_truth), scene.headgear, scene.calibration, PoseConfig())
    sol1 = estimate_pose(scene.project(moved_truth), scene.headgear, scene.calibration, PoseConfig())
    assert sol0 is not None and sol1 is not None
    t_rel = sol1.transform.relative_to(sol0.transform)
    p = relative_pose_6dof(t_rel)
    assert abs(p.x_mm - 1.0) < 0.01
    assert abs(p.y_mm) < 0.01 and abs(p.z_mm) < 0.01
    px, py = patient_feedback_mm(t_rel, FEEDBACK)
    assert abs(px - 1.0) < 0.01  # patient-right shows as +x on screen
    assert abs(py) < 0.01


def test_superior_translation_positive_y():
    from headtrack.config import PoseConfig
    from headtrack.vision.pose import estimate_pose

    scene = SyntheticScene()
    sol0 = estimate_pose(scene.project(scene.pose()), scene.headgear, scene.calibration, PoseConfig())
    sol1 = estimate_pose(
        scene.project(scene.pose(y_mm=2.0)), scene.headgear, scene.calibration, PoseConfig()
    )
    t_rel = sol1.transform.relative_to(sol0.transform)
    p = relative_pose_6dof(t_rel)
    assert abs(p.y_mm - 2.0) < 0.01
