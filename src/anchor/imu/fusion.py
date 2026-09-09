"""Accelerometer + gyroscope orientation fusion (IMU mode).

A standard complementary filter on SO(3): the gyroscope is integrated for
short-term accuracy and the accelerometer's gravity vector slowly corrects
the roll/pitch drift. Yaw (rotation about gravity) has no absolute reference
without a magnetometer — it is gyro-integrated relative to the baseline and
drifts slowly; RE-ZERO recaptures the baseline.

Axis conventions match the fiducial pipeline (`geometry.euler_from_matrix_deg`,
R = Ry(yaw) @ Rx(pitch) @ Rz(roll)). Euler labels are sensor-frame, not
anatomical: a left-temple mount (pointing away from the scalp) maps nod to
roll and head-turn to pitch. `imu.feedback.x_source`/`y_source` remap those
onto the patient display (+x right, +y up).
"""

from __future__ import annotations

from collections import deque

import numpy as np

from ..config import IMUConfig, IMUFusionConfig
from ..geometry import euler_from_matrix_deg, rotation_angle_deg

GRAVITY_MS2 = 9.80665
# World "up" unit vector. R maps sensor frame -> world frame.
_UP = np.array([0.0, 1.0, 0.0])  # +Y superior to match the headgear frame


def exp_so3(rotvec: np.ndarray) -> np.ndarray:
    """Rodrigues: rotation matrix from a rotation vector (radians)."""
    angle = float(np.linalg.norm(rotvec))
    if angle < 1e-12:
        return np.eye(3)
    axis = rotvec / angle
    k = np.array(
        [
            [0.0, -axis[2], axis[1]],
            [axis[2], 0.0, -axis[0]],
            [-axis[1], axis[0], 0.0],
        ]
    )
    return np.eye(3) + np.sin(angle) * k + (1.0 - np.cos(angle)) * (k @ k)


def log_so3(R: np.ndarray) -> np.ndarray:
    """Rotation vector (radians) from a rotation matrix. Inverse of exp_so3."""
    R = np.asarray(R, dtype=np.float64).reshape(3, 3)
    cos_a = float(np.clip((np.trace(R) - 1.0) * 0.5, -1.0, 1.0))
    angle = float(np.arccos(cos_a))
    if angle < 1e-12:
        return np.zeros(3)
    skew = np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]])
    if angle > np.pi - 1e-6:
        diag = np.clip((np.diag(R) + 1.0) * 0.5, 0.0, 1.0)
        axis = np.sqrt(diag)
        if R[1, 0] < 0:
            axis[1] = -axis[1]
        if R[2, 0] < 0:
            axis[2] = -axis[2]
        n = float(np.linalg.norm(axis))
        return (axis / n) * angle if n > 0 else np.zeros(3)
    return skew * (angle / (2.0 * np.sin(angle)))


def _attitude_from_accel(acc: np.ndarray) -> np.ndarray:
    """Initial sensor->world rotation from one accel sample (yaw = 0).

    The measured specific force at rest points "up" in the sensor frame;
    build any world frame whose +Y aligns with it.
    """
    up_sensor = acc / max(float(np.linalg.norm(acc)), 1e-9)
    # Pick a reference axis not parallel to up to complete the basis.
    ref = np.array([0.0, 0.0, 1.0])
    if abs(float(np.dot(ref, up_sensor))) > 0.9:
        ref = np.array([1.0, 0.0, 0.0])
    x_sensor = np.cross(up_sensor, ref)
    x_sensor /= max(float(np.linalg.norm(x_sensor)), 1e-9)
    z_sensor = np.cross(x_sensor, up_sensor)
    # Rows of R are the world axes expressed in the sensor frame.
    return np.vstack([x_sensor, up_sensor, z_sensor])


# Rolling window length used for the stillness / bias re-estimation gate.
_BIAS_WINDOW_S = 1.0


class OrientationFusion:
    """Complementary filter maintaining a sensor->world rotation matrix."""

    def __init__(self, cfg: IMUFusionConfig):
        self._cfg = cfg
        self._R: np.ndarray | None = None
        self._bias_dps = np.zeros(3)
        # Rolling raw-gyro window for continuous bias re-estimation.
        self._still: deque[tuple[np.ndarray, float]] = deque()
        self._still_time = 0.0

    @property
    def initialized(self) -> bool:
        return self._R is not None

    @property
    def rotation(self) -> np.ndarray | None:
        return None if self._R is None else self._R.copy()

    @property
    def bias_dps(self) -> np.ndarray:
        return self._bias_dps.copy()

    def reset(self) -> None:
        self._R = None
        self._bias_dps = np.zeros(3)
        self._still.clear()
        self._still_time = 0.0

    def set_config(self, cfg: IMUFusionConfig) -> None:
        """Swap fusion knobs without wiping the live attitude / bias."""
        self._cfg = cfg

    def set_bias(self, bias_dps: np.ndarray) -> None:
        self._bias_dps = np.asarray(bias_dps, dtype=np.float64).reshape(3)

    def _track_bias(self, gyro: np.ndarray, dt: float) -> None:
        """Slow bias re-estimation while the sensor is still.

        Residual bias from the one-shot BASELINING capture (and its slow
        temperature drift) integrates into a directional angle walk. Whenever
        a rolling window of raw readings is quiet we pull the bias toward the
        window mean, cancelling that drift. Rotation about gravity remains
        unobservable by the accelerometer, so this is the only defense while
        the head is moving-free.
        """
        if self._cfg.bias_update_s <= 0:
            return
        self._still.append((gyro.copy(), dt))
        self._still_time += dt
        while self._still_time > _BIAS_WINDOW_S and len(self._still) > 1:
            self._still_time -= self._still.popleft()[1]
        if self._still_time < _BIAS_WINDOW_S * 0.9 or len(self._still) < 8:
            return  # window not filled yet
        samples = np.array([g for g, _ in self._still])
        spread = float(np.linalg.norm(samples.std(axis=0)))
        if spread > self._cfg.bias_still_dps:
            return  # moving: never adapt the bias
        target = samples.mean(axis=0)
        if float(np.linalg.norm(target - self._bias_dps)) > self._cfg.bias_max_step_dps:
            return  # looks like a real slow rotation, not bias
        k = dt / (self._cfg.bias_update_s + dt)
        self._bias_dps = self._bias_dps + k * (target - self._bias_dps)

    def update(self, acc_ms2: np.ndarray, gyro_dps: np.ndarray, dt_s: float) -> np.ndarray:
        """Advance the attitude by one sample; returns sensor->world R."""
        acc = np.asarray(acc_ms2, dtype=np.float64).reshape(3)
        gyro = np.asarray(gyro_dps, dtype=np.float64).reshape(3)
        if self._R is None:
            self._R = _attitude_from_accel(acc)
            return self._R.copy()
        dt = max(float(dt_s), 1e-6)

        self._track_bias(gyro, dt)

        # Gyro integration (body rates, right multiplication).
        omega_rad = np.deg2rad(gyro - self._bias_dps)
        self._R = self._R @ exp_so3(omega_rad * dt)

        # Accelerometer gravity correction — only near 1 g so linear
        # acceleration does not tilt the estimate.
        norm = float(np.linalg.norm(acc))
        gate = self._cfg.accel_gate_g * GRAVITY_MS2
        if abs(norm - GRAVITY_MS2) <= gate:
            up_meas = acc / norm
            up_pred = self._R.T @ _UP
            error = np.cross(up_pred, up_meas)  # sensor-frame axis pred -> meas
            tau = max(self._cfg.accel_time_constant_s, 1e-3)
            k = dt / (tau + dt)
            self._R = self._R @ exp_so3(-k * error)

        # Renormalize occasionally-drifting matrix via SVD projection.
        u, _, vt = np.linalg.svd(self._R)
        self._R = u @ vt
        if np.linalg.det(self._R) < 0:  # pragma: no cover - numerical guard
            u[:, -1] *= -1.0
            self._R = u @ vt
        return self._R.copy()


class RollingOrientationWindow:
    """Sliding window of sensor->world rotations for a high-pass baseline.

    The mean rotation over the last ``window_s`` seconds is the reference:
    a held pose decays to zero once it has filled the window, while a
    head shift shorter than the window still appears at full amplitude.
    """

    def __init__(self) -> None:
        self._samples: deque[tuple[float, np.ndarray]] = deque()

    def reset(self) -> None:
        self._samples.clear()

    def add(self, t: float, R: np.ndarray) -> None:
        self._samples.append(
            (float(t), np.asarray(R, dtype=np.float64).reshape(3, 3).copy())
        )

    def mean_rotation(self, window_s: float, now: float | None = None) -> np.ndarray | None:
        if not self._samples:
            return None
        now = self._samples[-1][0] if now is None else float(now)
        cutoff = now - max(float(window_s), 1e-3)
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()
        if not self._samples:
            return None
        r0 = self._samples[0][1]
        acc = np.zeros(3)
        for _, R in self._samples:
            acc += log_so3(r0.T @ R)
        acc /= len(self._samples)
        return r0 @ exp_so3(acc)


class IMUBaselineAccumulator:
    """Collects still samples to estimate the gyro bias and confirm the head
    is holding still (deg/s spread gate), mirroring the fiducial baseline."""

    def __init__(self, cfg: IMUConfig, rate_hz: float):
        self._cfg = cfg
        self._min_samples = max(int(cfg.baseline_s * rate_hz), 2)
        self._max_samples = max(int(cfg.baseline_max_s * rate_hz), self._min_samples)
        self._gyro: list[np.ndarray] = []

    def reset(self) -> None:
        self._gyro.clear()

    def add(self, gyro_dps: np.ndarray) -> None:
        self._gyro.append(np.asarray(gyro_dps, dtype=np.float64).reshape(3))

    @property
    def count(self) -> int:
        return len(self._gyro)

    @property
    def has_enough(self) -> bool:
        return len(self._gyro) >= self._min_samples

    @property
    def exhausted(self) -> bool:
        return len(self._gyro) >= self._max_samples

    def is_stable(self) -> bool:
        if not self.has_enough:
            return False
        recent = np.array(self._gyro[-self._min_samples:])
        spread = float(np.linalg.norm(recent.std(axis=0)))
        return spread <= self._cfg.baseline_stability_dps

    def gyro_bias_dps(self) -> np.ndarray:
        recent = np.array(self._gyro[-self._min_samples:])
        return recent.mean(axis=0)

    def quality(self) -> dict:
        if not self._gyro:
            return {"samples": 0}
        g = np.array(self._gyro)
        return {
            "samples": len(self._gyro),
            "gyro_std_dps": [round(float(v), 4) for v in g.std(axis=0)],
            "gyro_bias_dps": [round(float(v), 4) for v in g.mean(axis=0)],
        }


def relative_angles_deg(r_baseline: np.ndarray, r_current: np.ndarray) -> tuple[float, float, float, float]:
    """Relative (roll, pitch, yaw, total rotation) in degrees vs the baseline,
    expressed in the baseline sensor frame."""
    r_rel = r_baseline.T @ r_current
    e = euler_from_matrix_deg(r_rel)
    return e.roll, e.pitch, e.yaw, rotation_angle_deg(r_rel)
