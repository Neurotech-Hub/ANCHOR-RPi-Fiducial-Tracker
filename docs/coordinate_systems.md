# Coordinate Systems

This document records the concrete frame conventions implemented in the code
(spec §5). Tests in `tests/test_metrics.py` and `tests/test_projection.py`
pin these conventions; change them only deliberately and update both.

## Headgear frame `H`

Defined by the headgear geometry file (`config/headgear/*.yaml`), units mm:

- `+X_H`: patient's right
- `+Y_H`: superior (toward top of head)
- `+Z_H`: anterior (outward from face/headband)

## Camera frame `C`

OpenCV convention: `+X` right, `+Y` down, `+Z` out of the camera into the
scene. The pose estimator (`headtrack.vision.pose.estimate_pose`) returns
`T_CH`, mapping headgear coordinates into the camera frame:
`p_C = R @ p_H + t`.

## Baseline frame `H0` and relative pose

At baseline completion, `T0 = T_CH(t_baseline)` (averaged). The relative
transform is:

```
T_rel(t) = inv(T0) @ T_CH(t)
```

`T_rel` expresses where head-fixed points are *now*, written in the baseline
headgear frame. Reported translations `dx, dy, dz` are therefore in headgear
axes (patient-right / superior / anterior), independent of camera placement.

## Euler angles

`R_rel = Ry(yaw) @ Rx(pitch) @ Rz(roll)` (see `headtrack.geometry`):

- `roll`: about `+Z_H` (anterior axis)
- `pitch`: about `+X_H` (patient-right axis)
- `yaw`: about `+Y_H` (superior axis)

For the sub-degree motions this system measures, components are effectively
independent and the decomposition is far from its singularity.

## Patient display frame `P`

Configured in `feedback` (config): `x_axis`/`y_axis` are unit vectors in the
headgear frame that map the feedback-point displacement onto screen
horizontal/vertical, with optional sign inversion. On screen, positive
`y` (superior) moves the dot up. The camera image axes are never used for
patient feedback (the cart may be reoriented between sessions).
