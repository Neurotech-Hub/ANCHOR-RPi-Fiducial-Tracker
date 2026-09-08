"""Orientation fusion: gyro integration, gravity correction, baseline."""

import numpy as np

from headtrack.config import IMUConfig, IMUFusionConfig
from headtrack.geometry import rot_x, rot_y
from headtrack.imu.fusion import (
    GRAVITY_MS2,
    IMUBaselineAccumulator,
    OrientationFusion,
    RollingOrientationWindow,
    exp_so3,
    log_so3,
    relative_angles_deg,
)

STILL_ACC = np.array([0.0, GRAVITY_MS2, 0.0])  # sensor aligned with world
ZERO_GYRO = np.zeros(3)


def test_exp_so3_basic():
    np.testing.assert_allclose(exp_so3(np.zeros(3)), np.eye(3), atol=1e-12)
    # 90 deg about x matches the analytic rotation matrix.
    R = exp_so3(np.array([np.pi / 2, 0.0, 0.0]))
    np.testing.assert_allclose(R, rot_x(np.pi / 2), atol=1e-12)


def test_gyro_yaw_integration():
    fusion = OrientationFusion(IMUFusionConfig())
    dt = 1.0 / 52.0
    fusion.update(STILL_ACC, ZERO_GYRO, dt)  # initialize
    r0 = fusion.rotation
    # Rotate about +Y (parallel to gravity: accel stays valid) at 90 deg/s.
    for _ in range(52):  # 1 second
        fusion.update(STILL_ACC, np.array([0.0, 90.0, 0.0]), dt)
    roll, pitch, yaw, total = relative_angles_deg(r0, fusion.rotation)
    assert abs(yaw - 90.0) < 2.0
    assert abs(roll) < 1.0 and abs(pitch) < 1.0
    assert abs(total - 90.0) < 2.0


def test_gravity_correction_converges():
    """A wrong initial attitude is pulled to the accel-implied one."""
    cfg = IMUFusionConfig(accel_time_constant_s=0.5)
    fusion = OrientationFusion(cfg)
    dt = 1.0 / 52.0
    fusion.update(STILL_ACC, ZERO_GYRO, dt)
    # Sensor actually pitched 20 deg about x: gravity reads rotated.
    acc_tilted = rot_x(np.deg2rad(20.0)).T @ STILL_ACC
    r_ref = fusion.rotation
    for _ in range(52 * 5):  # 5 s of still, tilted samples
        fusion.update(acc_tilted, ZERO_GYRO, dt)
    _, pitch, _, _ = relative_angles_deg(r_ref, fusion.rotation)
    # Estimate converged to ~20 deg of pitch change (sign depends on frame;
    # magnitude is what matters for convergence).
    assert abs(abs(pitch) - 20.0) < 2.0


def test_gravity_correction_gated_during_linear_acceleration():
    fusion = OrientationFusion(IMUFusionConfig())
    dt = 1.0 / 52.0
    fusion.update(STILL_ACC, ZERO_GYRO, dt)
    r0 = fusion.rotation
    # |acc| far from 1 g: correction must not fire; attitude stays put.
    shaking = STILL_ACC * 1.8
    for _ in range(52):
        fusion.update(shaking, ZERO_GYRO, dt)
    _, _, _, total = relative_angles_deg(r0, fusion.rotation)
    assert total < 0.5


def test_gyro_bias_subtracted():
    fusion = OrientationFusion(IMUFusionConfig())
    dt = 1.0 / 52.0
    fusion.update(STILL_ACC, ZERO_GYRO, dt)
    fusion.set_bias(np.array([0.0, 5.0, 0.0]))
    r0 = fusion.rotation
    # A constant 5 deg/s "reading" equal to the bias integrates to nothing.
    for _ in range(52 * 2):
        fusion.update(STILL_ACC, np.array([0.0, 5.0, 0.0]), dt)
    _, _, yaw, _ = relative_angles_deg(r0, fusion.rotation)
    assert abs(yaw) < 0.5


def test_still_bias_reestimation_cancels_drift():
    """Residual bias (missed by the one-shot baseline) stops accumulating.

    The drift axis is +Y (parallel to gravity) so the accelerometer cannot
    correct it — only the stillness-based bias tracker can.
    """
    dt = 1.0 / 52.0
    residual = np.array([0.0, 0.8, 0.0])  # deg/s, below bias_max_step_dps
    duration_s = 60

    def run(cfg: IMUFusionConfig) -> float:
        fusion = OrientationFusion(cfg)
        fusion.update(STILL_ACC, residual, dt)
        r0 = fusion.rotation
        for _ in range(52 * duration_s):
            fusion.update(STILL_ACC, residual, dt)
        _, _, yaw, _ = relative_angles_deg(r0, fusion.rotation)
        return abs(yaw)

    open_loop = run(IMUFusionConfig(bias_update_s=0.0))
    corrected = run(IMUFusionConfig(bias_update_s=5.0))
    # Open loop walks ~0.8 * 60 = 48 deg; the tracker absorbs the bias and
    # the walk stops after a few time constants.
    assert open_loop > 40.0
    assert corrected < 5.0


def test_still_bias_ignores_real_slow_rotation():
    """A quiet-but-large mean (real rotation) must not be absorbed as bias."""
    fusion = OrientationFusion(IMUFusionConfig(bias_update_s=5.0))
    dt = 1.0 / 52.0
    fusion.update(STILL_ACC, ZERO_GYRO, dt)
    # Constant 10 deg/s about +Y: zero spread but far beyond bias_max_step_dps.
    for _ in range(52 * 3):
        fusion.update(STILL_ACC, np.array([0.0, 10.0, 0.0]), dt)
    np.testing.assert_allclose(fusion.bias_dps, np.zeros(3), atol=1e-9)


def test_log_so3_roundtrip():
    rng = np.random.default_rng(1)
    for _ in range(8):
        vec = rng.normal(0, 0.4, 3)
        R = exp_so3(vec)
        np.testing.assert_allclose(log_so3(R), vec, atol=1e-9)


def test_rolling_window_held_pose_decays():
    """A constant offset older than the window is removed; a short pulse remains."""
    win = RollingOrientationWindow()
    dt = 1.0 / 52.0
    r0 = np.eye(3)
    held = rot_x(np.deg2rad(20.0))
    t = 0.0
    for _ in range(52):  # 1 s at identity
        win.add(t, r0)
        t += dt
    for _ in range(52 * 3):  # 3 s held at 20 deg
        win.add(t, held)
        t += dt
    mean = win.mean_rotation(1.0)
    _, pitch, _, total = relative_angles_deg(mean, held)
    assert abs(abs(pitch) - 0.0) < 0.5
    assert total < 0.5

    # Short pulse: 0.3 s at 20 deg after resetting to identity.
    win.reset()
    t = 0.0
    for _ in range(52):
        win.add(t, r0)
        t += dt
    for _ in range(16):  # ~0.3 s
        win.add(t, held)
        t += dt
    mean = win.mean_rotation(1.0)
    _, pitch, _, _ = relative_angles_deg(mean, held)
    assert abs(pitch) > 10.0


def test_baseline_accumulator():
    cfg = IMUConfig(baseline_s=0.5, baseline_max_s=2.0, baseline_stability_dps=3.0)
    acc = IMUBaselineAccumulator(cfg, rate_hz=52.0)
    rng = np.random.default_rng(0)
    bias = np.array([1.0, -2.0, 0.5])
    for _ in range(30):
        acc.add(bias + rng.normal(0, 0.2, 3))
    assert acc.has_enough
    assert acc.is_stable()
    np.testing.assert_allclose(acc.gyro_bias_dps(), bias, atol=0.2)
    q = acc.quality()
    assert q["samples"] == 30

    # A moving head (large gyro spread) is not stable.
    moving = IMUBaselineAccumulator(cfg, rate_hz=52.0)
    for i in range(30):
        moving.add(np.array([0.0, 40.0 * np.sin(i), 0.0]))
    assert moving.has_enough
    assert not moving.is_stable()


def test_relative_angles_identity():
    R = rot_y(np.deg2rad(30.0))
    roll, pitch, yaw, total = relative_angles_deg(R, R)
    assert abs(roll) < 1e-9 and abs(pitch) < 1e-9 and abs(yaw) < 1e-9
    assert total < 1e-6
