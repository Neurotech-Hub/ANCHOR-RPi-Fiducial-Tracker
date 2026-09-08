"""Mode manager + /api/mode and /api/imu endpoints (fiducial <-> IMU)."""

import time

import pytest
from fastapi.testclient import TestClient

from headtrack.camera.capture import SyntheticSource
from headtrack.config import AppConfig, ConfigStore
from headtrack.environments import EnvironmentStore, boot_values
from headtrack.imu.engine import IMUTrackingEngine
from headtrack.models import CameraCalibration
from headtrack.modes import ModeManager
from headtrack.tracking.engine import TrackingEngine
from headtrack.web.app import create_app
from headtrack.web.websocket import build_packet

from fake_imu import FakeIMUClient, make_batch
from synthetic import make_headgear

W, H = 1280, 720


def build_engines(tmp_path):
    cfg = AppConfig()
    cfg.camera.source = "synthetic"
    cfg.camera.width, cfg.camera.height, cfg.camera.fps = W, H, 60.0
    cfg.logging.directory = str(tmp_path / "sessions")
    cfg.imu.baseline_s = 0.1
    cfg.imu.stale_after_ms = 200
    cfg.imu.lost_after_ms = 600
    config_store = ConfigStore(cfg)

    calibration = CameraCalibration.synthetic(W, H, focal_px=1000.0)
    headgear = make_headgear()
    source = SyntheticSource(W, H, 60.0, calibration, headgear, noise_sigma=0.0)
    fiducial = TrackingEngine(source, calibration, headgear, config_store)
    fake = FakeIMUClient()
    imu = IMUTrackingEngine(config_store, client=fake)
    return fiducial, imu, fake, config_store


@pytest.fixture
def client(tmp_path):
    fiducial, imu, fake, config_store = build_engines(tmp_path)
    boot = boot_values(config_store.config, fiducial.controls.snapshot())
    env_store = EnvironmentStore(tmp_path / "environments", boot)
    app = create_app(fiducial, config_store, env_store, imu_engine=imu)
    with TestClient(app) as test_client:
        test_client.fake_imu = fake
        yield test_client


def test_mode_manager_switch(tmp_path):
    fiducial, imu, fake, _ = build_engines(tmp_path)
    manager = ModeManager(fiducial, imu=imu)
    assert manager.mode == "fiducial"
    assert manager.available_modes == ["fiducial", "imu"]
    manager.start()
    try:
        # Versions from latest() must be unique across a switch (epoch bump).
        v_before, _ = manager.latest()
        status = manager.switch("imu")
        assert manager.mode == "imu"
        assert status["mode"] == "imu"
        v_after, result = manager.latest()
        assert v_after != v_before
        assert result.mode == "imu"
        with pytest.raises(KeyError):
            manager.switch("nope")
        manager.switch("fiducial")
        assert manager.mode == "fiducial"
    finally:
        manager.shutdown()


def test_mode_endpoints(client):
    r = client.get("/api/mode")
    assert r.status_code == 200
    assert r.json() == {"mode": "fiducial", "available": ["fiducial", "imu"]}
    assert client.get("/api/status").json()["mode"] == "fiducial"

    r = client.put("/api/mode", json={"mode": "imu"})
    assert r.status_code == 200
    assert r.json()["mode"] == "imu"
    status = client.get("/api/status").json()
    assert status["mode"] == "imu"
    assert status["state"] == "SETUP"
    assert "imu" in status

    # Unknown mode rejected; current mode unchanged.
    assert client.put("/api/mode", json={"mode": "sonar"}).status_code == 400
    assert client.get("/api/mode").json()["mode"] == "imu"

    r = client.put("/api/mode", json={"mode": "fiducial"})
    assert r.status_code == 200
    assert client.get("/api/status").json()["mode"] == "fiducial"


def test_imu_endpoints(client):
    fake = client.fake_imu
    fake.scan_results = [{"name": "Movesense 174630000192", "address": "AA:BB", "rssi": -60}]
    client.put("/api/mode", json={"mode": "imu"})

    r = client.get("/api/imu/scan")
    assert r.status_code == 200
    assert r.json()["devices"][0]["address"] == "AA:BB"

    r = client.post("/api/imu/connect", json={"address": "AA:BB", "name": "Movesense 174630000192"})
    assert r.status_code == 200
    assert fake.connect_calls == [("AA:BB", "Movesense 174630000192")]
    assert client.get("/api/imu/status").json()["connected"] is True

    assert client.post("/api/imu/disconnect").status_code == 200
    assert client.get("/api/imu/status").json()["connected"] is False


def test_imu_config_runtime_update(client):
    # imu is a runtime section; nested feedback updates merge, not replace.
    r = client.put("/api/config", json={"imu": {"feedback": {"boundary_deg": 30.0}}})
    assert r.status_code == 200
    imu_cfg = r.json()["imu"]
    assert imu_cfg["feedback"]["boundary_deg"] == 30.0
    assert imu_cfg["feedback"]["x_source"] == "pitch"  # sibling keys survive
    assert imu_cfg["sample_rate_hz"] == 52

    r = client.put("/api/config", json={"imu": {"sample_rate_hz": 104}})
    assert r.status_code == 200
    assert r.json()["imu"]["sample_rate_hz"] == 104
    assert r.json()["imu"]["feedback"]["boundary_deg"] == 30.0


def test_imu_tracking_over_api(client):
    """Full IMU session driven through the HTTP surface."""
    fake = client.fake_imu
    client.put("/api/mode", json={"mode": "imu"})
    fake.connected = True

    def pump(duration_s, gyro=(0.0, 0.0, 0.0)):
        end = time.monotonic() + duration_s
        while time.monotonic() < end:
            fake.push(make_batch(gyro=gyro))
            time.sleep(0.04)

    def wait_state(state, timeout_s=3.0):
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            if client.get("/api/status").json()["state"] == state:
                return True
            time.sleep(0.02)
        return False

    pump(0.3)
    assert wait_state("READY")
    r = client.post("/api/tracking/start")
    assert r.status_code == 200
    pump(0.5)
    assert wait_state("TRACKING_GOOD")
    assert client.post("/api/tracking/stop").status_code == 200
    assert wait_state("SETUP")


def test_imu_packet_shape(tmp_path):
    """WebSocket packet for IMU results: degrees, null translations."""
    fiducial, imu, fake, _ = build_engines(tmp_path)
    imu.start()
    fake.connected = True
    try:
        end = time.monotonic() + 3.0
        while time.monotonic() < end:
            fake.push(make_batch())
            time.sleep(0.04)
            if imu.status()["state"] == "READY":
                break
        assert imu.status()["state"] == "READY"
        imu.start_tracking()
        end = time.monotonic() + 3.0
        while time.monotonic() < end:
            fake.push(make_batch())
            time.sleep(0.04)
            if imu.status()["state"] == "TRACKING_GOOD":
                break
        _, result = imu.latest()
        packet = build_packet(result)
        assert packet["tracking_mode"] == "imu"
        assert packet["filtered_pose"]["x_mm"] is None
        assert packet["filtered_pose"]["roll_deg"] is not None
        assert packet["effective_motion_mm"] is None
        assert packet["effective_rotation_deg"] is not None
        assert "x_deg" in (packet["patient_feedback"] or {})
        assert packet["imu"]["connected"] is True
    finally:
        imu.shutdown()

    # Fiducial packets keep the original shape plus tracking_mode.
    _, result = fiducial.latest()
    packet = build_packet(result)
    assert packet["tracking_mode"] == "fiducial"
