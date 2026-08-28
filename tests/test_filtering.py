"""One Euro filter behavior tests."""

import numpy as np

from headtrack.config import FilterConfig, OneEuroParams
from headtrack.models import Pose6DOF
from headtrack.vision.filtering import OneEuroFilter, PoseFilterBank


def test_constant_input_passes_through():
    f = OneEuroFilter(OneEuroParams())
    t = 0.0
    out = 0.0
    for i in range(100):
        t = i / 30.0
        out = f.filter(5.0, t)
    assert abs(out - 5.0) < 1e-6


def test_noise_is_attenuated():
    rng = np.random.default_rng(0)
    f = OneEuroFilter(OneEuroParams(min_cutoff=1.0, beta=0.01))
    raw, filtered = [], []
    for i in range(300):
        t = i / 30.0
        x = 2.0 + rng.normal(0.0, 0.5)
        raw.append(x)
        filtered.append(f.filter(x, t))
    # Ignore convergence transient.
    raw_std = np.std(raw[50:])
    filt_std = np.std(filtered[50:])
    assert filt_std < raw_std * 0.7, f"filtered std {filt_std} vs raw {raw_std}"


def test_step_response_converges_without_overshoot():
    f = OneEuroFilter(OneEuroParams())
    for i in range(30):
        f.filter(0.0, i / 30.0)
    values = [f.filter(1.0, (30 + i) / 30.0) for i in range(60)]
    assert all(v <= 1.0 + 1e-9 for v in values), "overshoot"
    assert values[-1] > 0.95, f"lagging too much: {values[-1]}"
    assert all(b >= a - 1e-12 for a, b in zip(values, values[1:])), "non-monotonic step response"


def test_reset_clears_history():
    f = OneEuroFilter(OneEuroParams())
    f.filter(10.0, 0.0)
    f.filter(10.0, 0.1)
    f.reset()
    assert f.filter(-3.0, 0.2) == -3.0  # first sample after reset passes through


def test_pose_filter_bank_disabled_passthrough():
    bank = PoseFilterBank(FilterConfig(enabled=False))
    raw = Pose6DOF(1.0, 2.0, 3.0, 0.1, 0.2, 0.3)
    assert bank.filter_pose(raw, 0.0) == raw
    assert bank.filter_patient(4.0, 5.0, 0.0) == (4.0, 5.0)


def test_pose_filter_bank_keeps_raw_separate():
    bank = PoseFilterBank(FilterConfig())
    raw = Pose6DOF(1.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    filtered = bank.filter_pose(raw, 0.0)
    # First sample passes through; raw object unmodified either way.
    assert raw.x_mm == 1.0
    assert isinstance(filtered, Pose6DOF)
