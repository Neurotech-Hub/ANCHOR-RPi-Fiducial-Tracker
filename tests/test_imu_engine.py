"""IMU tracking engine end-to-end with a fake BLE client (no bluetooth)."""

import csv
import time

import pytest

from headtrack.config import AppConfig, ConfigStore
from headtrack.imu.engine import IMUTrackingEngine

from fake_imu import FakeIMUClient, make_batch


def make_engine(tmp_path, **imu_overrides):
    cfg = AppConfig()
    cfg.logging.directory = str(tmp_path / "sessions")
    cfg.imu.baseline_s = 0.1
    cfg.imu.baseline_max_s = 2.0
    cfg.imu.stale_after_ms = 200
    cfg.imu.lost_after_ms = 600
    for key, value in imu_overrides.items():
        setattr(cfg.imu, key, value)
    store = ConfigStore(cfg)
    client = FakeIMUClient()
    engine = IMUTrackingEngine(store, client=client)
    return engine, client, store


def pump(client, duration_s, gyro=(0.0, 0.0, 0.0), interval_s=0.04, n=4):
    """Feed still-or-rotating batches for a wall-clock duration."""
    end = time.monotonic() + duration_s
    while time.monotonic() < end:
        client.push(make_batch(n=n, gyro=gyro))
        time.sleep(interval_s)


def wait_state(engine, state, timeout_s=3.0):
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if engine.status()["state"] == state:
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def running(tmp_path):
    engine, client, store = make_engine(tmp_path)
    engine.start()
    client.connected = True
    yield engine, client, store
    engine.shutdown()


def test_setup_to_ready_and_back(running):
    engine, client, _ = running
    assert engine.status()["state"] == "SETUP"
    pump(client, 0.3)
    assert wait_state(engine, "READY")
    # Stream stops -> falls back to SETUP after lost_after_ms.
    assert wait_state(engine, "SETUP", timeout_s=2.0)


def test_start_requires_ready(running):
    engine, _, _ = running
    with pytest.raises(PermissionError):
        engine.start_tracking()


def test_full_session_flow(running, tmp_path):
    engine, client, store = running
    pump(client, 0.3)
    assert wait_state(engine, "READY")

    session_id = engine.start_tracking()
    assert engine.status()["state"] == "BASELINING"
    pump(client, 0.5)
    assert wait_state(engine, "TRACKING_GOOD")
    assert engine.status()["baseline_established"]

    # Rotate about +Y (yaw) at 90 deg/s for ~0.5 s -> ~45 deg of yaw.
    pump(client, 0.5, gyro=(0.0, 90.0, 0.0))
    _, result = engine.latest()
    assert result.mode == "imu"
    assert result.filtered_pose is not None
    assert result.filtered_pose.yaw_deg > 15.0  # rotation clearly registered
    assert result.effective_rotation_deg is not None
    assert result.effective_rotation_deg > 15.0
    assert result.patient_x_deg is not None  # x_source defaults to pitch (turn)
    assert result.angular_velocity_dps is not None

    # Data stops: DEGRADED after stale_after_ms, LOST after lost_after_ms.
    assert wait_state(engine, "TRACKING_DEGRADED", timeout_s=1.0)
    assert wait_state(engine, "LOST", timeout_s=2.0)

    # Samples resume: reacquired without a new baseline.
    pump(client, 0.3)
    assert wait_state(engine, "TRACKING_GOOD")

    engine.stop_tracking()
    assert engine.status()["state"] == "SETUP"

    # Session CSV written with the IMU schema.
    csv_path = tmp_path / "sessions" / session_id / "tracking.csv"
    assert csv_path.exists()
    with open(csv_path) as f:
        rows = list(csv.DictReader(f))
    assert rows, "expected logged rows"
    assert "filtered_yaw_deg" in rows[0]
    assert "patient_x_deg" in rows[0]
    metadata = (tmp_path / "sessions" / session_id / "metadata.json").read_text()
    assert '"tracking_mode": "imu"' in metadata


def test_rezero_recaptures_baseline(running):
    engine, client, _ = running
    pump(client, 0.3)
    assert wait_state(engine, "READY")
    engine.start_tracking()
    pump(client, 0.5)
    assert wait_state(engine, "TRACKING_GOOD")
    engine.rezero()
    assert engine.status()["state"] == "BASELINING"
    pump(client, 0.5)
    assert wait_state(engine, "TRACKING_GOOD")
    _, result = engine.latest()
    assert abs(result.filtered_pose.yaw_deg) < 2.0  # re-zeroed
    engine.reset()
    assert engine.status()["state"] == "SETUP"


def test_pose_published_when_ready(running):
    """Provider plots should have pose as soon as the IMU is streaming."""
    engine, client, _ = running
    pump(client, 0.3)
    assert wait_state(engine, "READY")
    _, result = engine.latest()
    assert result.filtered_pose is not None
    assert result.effective_rotation_deg is not None
    assert result.angular_velocity_dps is not None


def test_rolling_baseline_forgets_held_offset(running):
    engine, client, store = running
    store.update({"imu": {"rolling_baseline": True, "rolling_baseline_s": 0.8}})
    engine.config_changed(["imu"])
    pump(client, 0.3)
    assert wait_state(engine, "READY")
    pump(client, 0.5, gyro=(0.0, 30.0, 0.0))
    _, mid = engine.latest()
    assert abs(mid.filtered_pose.yaw_deg) > 5.0
    pump(client, 1.5)
    _, after = engine.latest()
    assert abs(after.filtered_pose.yaw_deg) < 2.5


def test_config_changed_updates_rate(running):
    engine, client, store = running
    store.update({"imu": {"sample_rate_hz": 104}})
    engine.config_changed(["imu"])
    assert client.rate_hz == 104


def test_connect_disconnect_facade(running):
    engine, client, _ = running
    engine.connect_device("AA:BB", "Movesense 1")
    assert client.connect_calls == [("AA:BB", "Movesense 1")]
    status = engine.disconnect_device()
    assert status["connected"] is False
