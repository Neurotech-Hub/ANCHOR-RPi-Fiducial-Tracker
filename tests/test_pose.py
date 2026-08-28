"""Pose recovery tests (spec §30.1): exact recovery, noise behavior,
all four-marker combinations, and single-outlier rejection."""

import itertools

import numpy as np
import pytest

from headtrack.config import PoseConfig
from headtrack.geometry import rotation_angle_deg
from headtrack.vision.pose import estimate_pose

from synthetic import SyntheticScene

CFG = PoseConfig()


def pose_error(estimated, truth) -> tuple[float, float]:
    dt = float(np.linalg.norm(estimated.t - truth.t))
    dr = rotation_angle_deg(truth.R.T @ estimated.R)
    return dt, dr


def test_exact_recovery_five_markers():
    scene = SyntheticScene()
    truth = scene.pose(x_mm=1.5, y_mm=-0.8, z_mm=2.0, roll_deg=0.5, pitch_deg=-0.3, yaw_deg=0.7)
    obs = scene.project(truth)
    solution = estimate_pose(obs, scene.headgear, scene.calibration, CFG)
    assert solution is not None
    dt, dr = pose_error(solution.transform, truth)
    assert dt < 0.01, f"translation error {dt} mm"
    assert dr < 0.01, f"rotation error {dr} deg"
    assert solution.rms_px < 0.01
    assert solution.rejected_marker_id is None


def test_recovery_with_initial_guess():
    scene = SyntheticScene()
    prev = scene.pose()
    truth = scene.pose(x_mm=0.4, yaw_deg=0.2)
    obs = scene.project(truth)
    solution = estimate_pose(obs, scene.headgear, scene.calibration, CFG, initial=prev)
    assert solution is not None
    dt, dr = pose_error(solution.transform, truth)
    assert dt < 0.01 and dr < 0.01


def test_fewer_than_four_markers_returns_none():
    scene = SyntheticScene()
    obs = scene.project(scene.pose(), dropout={4, 5})
    assert len(obs) == 3
    assert estimate_pose(obs, scene.headgear, scene.calibration, CFG) is None


@pytest.mark.parametrize("dropped", [1, 2, 3, 4, 5])
def test_all_four_marker_combinations(dropped):
    """Any four of five markers must recover the pose (spec §30.1)."""
    scene = SyntheticScene()
    truth = scene.pose(x_mm=1.0, y_mm=0.5, z_mm=-1.0, roll_deg=0.4, pitch_deg=0.6, yaw_deg=-0.5)
    obs = scene.project(truth, dropout={dropped})
    assert len(obs) == 4
    solution = estimate_pose(obs, scene.headgear, scene.calibration, CFG, initial=scene.pose())
    assert solution is not None
    dt, dr = pose_error(solution.transform, truth)
    assert dt < 0.05, f"dropped {dropped}: translation error {dt} mm"
    assert dr < 0.05, f"dropped {dropped}: rotation error {dr} deg"


def test_gaussian_noise_pose_error_bounded():
    """Characterize pose error under pixel noise (spec §30.1 'Noise')."""
    scene = SyntheticScene(seed=42)
    truth = scene.pose()
    errors_t, errors_r = [], []
    for _ in range(50):
        obs = scene.project(truth, noise_px=0.5)
        solution = estimate_pose(obs, scene.headgear, scene.calibration, CFG, initial=truth)
        assert solution is not None
        dt, dr = pose_error(solution.transform, truth)
        errors_t.append(dt)
        errors_r.append(dr)
    # 0.5 px noise at f=1400/600 mm should keep mean error well under 1 mm/deg.
    assert np.mean(errors_t) < 1.0, f"mean translation error {np.mean(errors_t)} mm"
    assert np.mean(errors_r) < 1.0, f"mean rotation error {np.mean(errors_r)} deg"


@pytest.mark.parametrize("outlier_marker", [1, 2, 3, 4, 5])
def test_single_outlier_rejected(outlier_marker):
    """One corrupted observation among five must be identified and dropped."""
    scene = SyntheticScene(seed=7)
    truth = scene.pose(x_mm=0.5, yaw_deg=0.3)
    obs = scene.project(truth, outlier_marker=outlier_marker, outlier_shift_px=25.0)
    solution = estimate_pose(obs, scene.headgear, scene.calibration, CFG, initial=scene.pose())
    assert solution is not None
    assert solution.rejected_marker_id == outlier_marker
    dt, dr = pose_error(solution.transform, truth)
    assert dt < 0.1, f"translation error {dt} mm after outlier rejection"
    assert dr < 0.1


def test_clean_five_marker_solution_keeps_all_markers():
    scene = SyntheticScene()
    obs = scene.project(scene.pose(), noise_px=0.2)
    solution = estimate_pose(obs, scene.headgear, scene.calibration, CFG)
    assert solution is not None
    assert solution.rejected_marker_id is None
    assert sorted(solution.used_marker_ids) == [1, 2, 3, 4, 5]


def test_per_marker_errors_reported():
    scene = SyntheticScene()
    obs = scene.project(scene.pose(), noise_px=0.3)
    solution = estimate_pose(obs, scene.headgear, scene.calibration, CFG)
    assert solution is not None
    assert set(solution.per_marker_error_px.keys()) == set(obs.keys())
    assert all(e >= 0 for e in solution.per_marker_error_px.values())
    assert solution.max_error_px >= solution.rms_px * 0.5


def test_pose_recovery_across_many_poses():
    scene = SyntheticScene(seed=3)
    for x, y, z, roll, pitch, yaw in itertools.product(
        [-2.0, 2.0], [-1.0], [-3.0, 3.0], [-1.0, 1.0], [0.5], [-0.5, 0.5]
    ):
        truth = scene.pose(x, y, z, roll, pitch, yaw)
        obs = scene.project(truth)
        solution = estimate_pose(obs, scene.headgear, scene.calibration, CFG, initial=scene.pose())
        assert solution is not None
        dt, dr = pose_error(solution.transform, truth)
        assert dt < 0.02 and dr < 0.02
