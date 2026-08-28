"""Baseline accumulation/averaging tests (spec §15)."""

import numpy as np

from headtrack.config import TrackingConfig
from headtrack.geometry import RigidTransform, matrix_from_euler_deg, rotation_angle_deg
from headtrack.tracking.baseline import BaselineAccumulator

CFG = TrackingConfig(baseline_frames=20, baseline_max_frames=90, baseline_stability_mm=1.0)


def make_pose(x=0.0, y=0.0, z=600.0, yaw=0.0):
    return RigidTransform(matrix_from_euler_deg(0.0, 180.0 + 0.0, yaw), np.array([x, y, z]))


def test_stable_baseline_averages_noise():
    rng = np.random.default_rng(1)
    acc = BaselineAccumulator(CFG)
    for _ in range(25):
        acc.add(make_pose(x=rng.normal(0, 0.05), y=rng.normal(0, 0.05), z=600 + rng.normal(0, 0.05)))
    assert acc.has_enough
    assert acc.is_stable()
    baseline = acc.compute()
    assert np.allclose(baseline.t, [0.0, 0.0, 600.0], atol=0.05)


def test_moving_head_is_not_stable():
    acc = BaselineAccumulator(CFG)
    for i in range(30):
        acc.add(make_pose(x=0.5 * i))  # steady drift, 15 mm total
    assert acc.has_enough
    assert not acc.is_stable()


def test_outlier_samples_excluded_from_average():
    acc = BaselineAccumulator(CFG)
    for _ in range(24):
        acc.add(make_pose())
    acc.add(make_pose(x=50.0))  # single wild outlier
    assert acc.is_stable()  # outlier excluded from the inlier set
    baseline = acc.compute()
    assert abs(baseline.t[0]) < 0.01


def test_rotation_averaging():
    acc = BaselineAccumulator(CFG)
    for yaw in np.linspace(-0.2, 0.2, 21):
        acc.add(make_pose(yaw=float(yaw)))
    baseline = acc.compute()
    # Symmetric yaw spread must average back to the central orientation.
    assert rotation_angle_deg(make_pose().R.T @ baseline.R) < 0.02


def test_exhaustion_flag():
    acc = BaselineAccumulator(CFG)
    for i in range(90):
        acc.add(make_pose(x=float(i)))
    assert acc.exhausted
