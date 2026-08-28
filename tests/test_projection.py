"""Projection tests (spec §30.1): known 3-D points + synthetic pose ->
expected 2-D points, verified against hand-computed pinhole values."""

import numpy as np

from headtrack.geometry import RigidTransform, matrix_from_euler_deg
from headtrack.vision.pose import project_points

from synthetic import SyntheticScene, make_calibration


def test_origin_projects_to_principal_point():
    scene = SyntheticScene()
    calib = scene.calibration
    uv = project_points(np.array([[0.0, 0.0, 0.0]]), scene.base, calib)
    assert np.allclose(uv[0], [calib.camera_matrix[0, 2], calib.camera_matrix[1, 2]], atol=1e-9)


def test_known_offsets_pinhole_math():
    """+X_H point at 600 mm with f=1400 px: u offset = f * 10 / 600."""
    scene = SyntheticScene(camera_distance_mm=600.0)
    calib = scene.calibration
    f = calib.camera_matrix[0, 0]
    cx, cy = calib.camera_matrix[0, 2], calib.camera_matrix[1, 2]

    # Base orientation Rx(180): x_H -> +x_C, y_H -> -y_C, z_H -> -z_C.
    uv = project_points(np.array([[10.0, 0.0, 0.0]]), scene.base, calib)
    assert np.allclose(uv[0], [cx + f * 10.0 / 600.0, cy], atol=1e-6)

    # +Y_H (superior) must project upward in the image (smaller v).
    uv = project_points(np.array([[0.0, 10.0, 0.0]]), scene.base, calib)
    assert np.allclose(uv[0], [cx, cy - f * 10.0 / 600.0], atol=1e-6)

    # +Z_H (anterior, toward camera) shortens the distance: 600 -> 590.
    uv = project_points(np.array([[10.0, 0.0, 10.0]]), scene.base, calib)
    assert np.allclose(uv[0], [cx + f * 10.0 / 590.0, cy], atol=1e-6)


def test_projection_with_distortion_roundtrip():
    """projectPoints must honor distortion coefficients."""
    calib = make_calibration()
    calib.distortion_coefficients = np.array([-0.3, 0.1, 0.0, 0.0, 0.0])
    scene = SyntheticScene(calibration=calib)
    pts = np.array([[50.0, 30.0, 0.0]])
    uv_dist = project_points(pts, scene.base, calib)
    uv_nodist = project_points(pts, scene.base, make_calibration())
    # Barrel distortion pulls off-center points toward the principal point.
    center = np.array([calib.camera_matrix[0, 2], calib.camera_matrix[1, 2]])
    assert np.linalg.norm(uv_dist[0] - center) < np.linalg.norm(uv_nodist[0] - center)


def test_translation_moves_projection_correct_direction():
    scene = SyntheticScene()
    p0 = scene.pose()
    p_right = scene.pose(x_mm=5.0)
    marker = np.array([[0.0, 0.0, 0.0]])
    u0 = project_points(marker, p0, scene.calibration)[0]
    u1 = project_points(marker, p_right, scene.calibration)[0]
    # Patient-right translation -> +x in camera (Rx(180) base).
    assert u1[0] > u0[0]
    assert abs(u1[1] - u0[1]) < 1e-6


def test_euler_matrix_roundtrip():
    from headtrack.geometry import euler_from_matrix_deg

    for roll, pitch, yaw in [(0.5, -1.2, 2.0), (-3.0, 2.5, -1.5), (10.0, -8.0, 6.0)]:
        r_mat = matrix_from_euler_deg(roll, pitch, yaw)
        e = euler_from_matrix_deg(r_mat)
        assert abs(e.roll - roll) < 1e-9
        assert abs(e.pitch - pitch) < 1e-9
        assert abs(e.yaw - yaw) < 1e-9


def test_rigid_transform_compose_inverse():
    a = RigidTransform(matrix_from_euler_deg(3, -2, 5), np.array([1.0, 2.0, 3.0]))
    b = RigidTransform(matrix_from_euler_deg(-1, 4, 2), np.array([-2.0, 0.5, 1.0]))
    p = np.array([10.0, -5.0, 7.0])
    assert np.allclose(a.compose(b).apply(p), a.apply(b.apply(p)), atol=1e-12)
    assert np.allclose(a.inverse().apply(a.apply(p)), p, atol=1e-12)
    rel = b.relative_to(a)  # inv(a) @ b
    assert np.allclose(rel.apply(p), a.inverse().apply(b.apply(p)), atol=1e-12)
