"""Rigid-transform and rotation utilities (pure NumPy, no OpenCV).

Conventions
-----------
- A :class:`RigidTransform` ``T`` maps points from its source frame into its
  destination frame: ``p_dst = R @ p_src + t``.
- The pose estimator produces ``T_CH`` (headgear -> camera). The relative
  pose is ``T_rel = inv(T0) @ T_t``, which expresses the current position of
  head-fixed points in the *baseline headgear frame* (mm, headgear axes:
  +X patient right, +Y superior, +Z anterior).
- Euler decomposition uses ``R = Ry(yaw) @ Rx(pitch) @ Rz(roll)``:
  yaw about +Y (superior), pitch about +X (patient right), roll about +Z
  (anterior). For the small rotations this system measures, the components
  are effectively independent.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class EulerDeg:
    roll: float
    pitch: float
    yaw: float


class RigidTransform:
    """Rigid transform: p_dst = R @ p_src + t."""

    __slots__ = ("R", "t")

    def __init__(self, R: np.ndarray, t: np.ndarray):
        R = np.asarray(R, dtype=np.float64).reshape(3, 3)
        t = np.asarray(t, dtype=np.float64).reshape(3)
        self.R = R
        self.t = t

    @staticmethod
    def identity() -> "RigidTransform":
        return RigidTransform(np.eye(3), np.zeros(3))

    def compose(self, other: "RigidTransform") -> "RigidTransform":
        """Return self ∘ other (apply *other* first, then *self*)."""
        return RigidTransform(self.R @ other.R, self.R @ other.t + self.t)

    def inverse(self) -> "RigidTransform":
        Rt = self.R.T
        return RigidTransform(Rt, -Rt @ self.t)

    def apply(self, points: np.ndarray) -> np.ndarray:
        """Transform an (N, 3) array or a single 3-vector."""
        pts = np.asarray(points, dtype=np.float64)
        single = pts.ndim == 1
        pts = np.atleast_2d(pts)
        out = pts @ self.R.T + self.t
        return out[0] if single else out

    def relative_to(self, baseline: "RigidTransform") -> "RigidTransform":
        """T_rel = inv(baseline) ∘ self."""
        return baseline.inverse().compose(self)

    def matrix(self) -> np.ndarray:
        m = np.eye(4)
        m[:3, :3] = self.R
        m[:3, 3] = self.t
        return m

    def __repr__(self) -> str:  # pragma: no cover
        e = euler_from_matrix_deg(self.R)
        return (
            f"RigidTransform(t=[{self.t[0]:.2f}, {self.t[1]:.2f}, {self.t[2]:.2f}], "
            f"rpy=[{e.roll:.2f}, {e.pitch:.2f}, {e.yaw:.2f}] deg)"
        )


def rot_x(angle_rad: float) -> np.ndarray:
    c, s = np.cos(angle_rad), np.sin(angle_rad)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]], dtype=np.float64)


def rot_y(angle_rad: float) -> np.ndarray:
    c, s = np.cos(angle_rad), np.sin(angle_rad)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], dtype=np.float64)


def rot_z(angle_rad: float) -> np.ndarray:
    c, s = np.cos(angle_rad), np.sin(angle_rad)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], dtype=np.float64)


def matrix_from_euler_deg(roll: float, pitch: float, yaw: float) -> np.ndarray:
    """R = Ry(yaw) @ Rx(pitch) @ Rz(roll), angles in degrees."""
    return rot_y(np.deg2rad(yaw)) @ rot_x(np.deg2rad(pitch)) @ rot_z(np.deg2rad(roll))


def euler_from_matrix_deg(R: np.ndarray) -> EulerDeg:
    """Decompose R = Ry(yaw) @ Rx(pitch) @ Rz(roll). Angles in degrees.

    Valid away from the pitch = ±90° singularity, which is far outside the
    motion range of this system.
    """
    R = np.asarray(R, dtype=np.float64)
    # From the symbolic product: R[1,2] = -sin(pitch)
    pitch = np.arcsin(np.clip(-R[1, 2], -1.0, 1.0))
    yaw = np.arctan2(R[0, 2], R[2, 2])
    roll = np.arctan2(R[1, 0], R[1, 1])
    return EulerDeg(
        roll=float(np.rad2deg(roll)),
        pitch=float(np.rad2deg(pitch)),
        yaw=float(np.rad2deg(yaw)),
    )


def rotation_angle_deg(R: np.ndarray) -> float:
    """Total rotation angle of a rotation matrix (degrees)."""
    tr = np.clip((np.trace(R) - 1.0) / 2.0, -1.0, 1.0)
    return float(np.rad2deg(np.arccos(tr)))


# --- Quaternion utilities (w, x, y, z) ------------------------------------


def quat_from_matrix(R: np.ndarray) -> np.ndarray:
    R = np.asarray(R, dtype=np.float64)
    tr = np.trace(R)
    if tr > 0:
        s = np.sqrt(tr + 1.0) * 2.0
        w = 0.25 * s
        x = (R[2, 1] - R[1, 2]) / s
        y = (R[0, 2] - R[2, 0]) / s
        z = (R[1, 0] - R[0, 1]) / s
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = np.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2.0
        w = (R[2, 1] - R[1, 2]) / s
        x = 0.25 * s
        y = (R[0, 1] + R[1, 0]) / s
        z = (R[0, 2] + R[2, 0]) / s
    elif R[1, 1] > R[2, 2]:
        s = np.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2.0
        w = (R[0, 2] - R[2, 0]) / s
        x = (R[0, 1] + R[1, 0]) / s
        y = 0.25 * s
        z = (R[1, 2] + R[2, 1]) / s
    else:
        s = np.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2.0
        w = (R[1, 0] - R[0, 1]) / s
        x = (R[0, 2] + R[2, 0]) / s
        y = (R[1, 2] + R[2, 1]) / s
        z = 0.25 * s
    q = np.array([w, x, y, z], dtype=np.float64)
    return q / np.linalg.norm(q)


def matrix_from_quat(q: np.ndarray) -> np.ndarray:
    w, x, y, z = np.asarray(q, dtype=np.float64) / np.linalg.norm(q)
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def average_quaternions(quats: np.ndarray) -> np.ndarray:
    """Markley eigenvector quaternion average. Input shape (N, 4)."""
    quats = np.asarray(quats, dtype=np.float64)
    # Resolve double-cover: align all quaternions to the first sample.
    ref = quats[0]
    signs = np.where(quats @ ref < 0, -1.0, 1.0)
    quats = quats * signs[:, None]
    m = quats.T @ quats
    eigvals, eigvecs = np.linalg.eigh(m)
    q = eigvecs[:, np.argmax(eigvals)]
    return q / np.linalg.norm(q)


def average_transforms(transforms: list[RigidTransform]) -> RigidTransform:
    """Average translation (mean) and rotation (quaternion average)."""
    ts = np.array([tf.t for tf in transforms])
    quats = np.array([quat_from_matrix(tf.R) for tf in transforms])
    return RigidTransform(matrix_from_quat(average_quaternions(quats)), ts.mean(axis=0))
