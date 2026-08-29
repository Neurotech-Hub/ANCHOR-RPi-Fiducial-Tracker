"""Web API smoke tests using the synthetic camera through the full app."""

import pytest
from fastapi.testclient import TestClient

from headtrack.camera.capture import SyntheticSource
from headtrack.config import AppConfig, ConfigStore
from headtrack.models import CameraCalibration
from headtrack.tracking.engine import TrackingEngine
from headtrack.web.app import create_app

from synthetic import make_headgear

W, H = 1280, 720


@pytest.fixture
def client(tmp_path):
    cfg = AppConfig()
    cfg.camera.source = "synthetic"
    cfg.camera.width, cfg.camera.height, cfg.camera.fps = W, H, 60.0
    cfg.logging.directory = str(tmp_path / "sessions")
    config_store = ConfigStore(cfg)

    calibration = CameraCalibration.synthetic(W, H, focal_px=1000.0)
    headgear = make_headgear()
    source = SyntheticSource(W, H, 60.0, calibration, headgear, noise_sigma=0.0)
    engine = TrackingEngine(source, calibration, headgear, config_store)
    app = create_app(engine, config_store)
    with TestClient(app) as test_client:  # context manager runs lifespan
        yield test_client


def test_pages_served(client):
    assert client.get("/provider").status_code == 200
    assert client.get("/patient").status_code == 200
    assert "text/html" in client.get("/provider").headers["content-type"]
    assert client.get("/static/shared/common.js").status_code == 200


def test_status_and_config(client):
    status = client.get("/api/status").json()
    # Engine auto-enters SETUP on startup; auto-acquisition may already have
    # promoted it to READY by the time the request lands.
    assert status["state"] in ("SETUP", "READY")
    assert status["headgear"]["marker_ids"] == [1, 2, 3, 4, 5]
    assert "acquisition" in status and "markers" in status

    config = client.get("/api/config").json()
    assert config["detector"]["threshold"] == 220

    r = client.put("/api/config", json={"detector": {"threshold": 200}})
    assert r.status_code == 200
    assert r.json()["detector"]["threshold"] == 200

    # Non-runtime section rejected.
    r = client.put("/api/config", json={"web": {"port": 9}})
    assert r.status_code == 400
    # Invalid value rejected by validation.
    r = client.put("/api/config", json={"detector": {"threshold": 9999}})
    assert r.status_code == 400


def test_camera_endpoints(client):
    r = client.get("/api/camera/status")
    assert r.status_code == 200
    assert r.json()["camera"]["type"] == "synthetic"

    r = client.put("/api/camera/controls", json={"exposure_us": 5000, "analogue_gain": 4.0})
    assert r.status_code == 200
    assert r.json()["exposure_us"] == 5000

    r = client.put("/api/camera/controls", json={"exposure_us": 5})
    assert r.status_code == 400  # out of range


def test_fixture_list_and_select(client):
    r = client.get("/api/camera/fixtures")
    assert r.status_code == 200
    body = r.json()
    assert body["selectable"] is True
    assert body["current"] == "default"
    ids = [o["id"] for o in body["options"]]
    assert ids[0] == "default"
    if "set_v1_smooth" not in ids:
        pytest.skip("run: bash tests/fixtures/regenerate.sh")

    r = client.post("/api/camera/source", json={"id": "set_v1_smooth"})
    assert r.status_code == 200
    assert r.json()["source_id"] == "set_v1_smooth"
    assert r.json()["camera"]["type"] == "file"
    assert r.json()["camera"]["fixture_id"] == "set_v1_smooth"
    assert r.json()["camera"]["playback"] == "pingpong"
    assert client.get("/api/camera/fixtures").json()["current"] == "set_v1_smooth"

    r = client.post("/api/camera/source", json={"id": "default"})
    assert r.status_code == 200
    assert r.json()["camera"]["type"] == "synthetic"
    assert r.json()["source_id"] == "default"

    assert client.post("/api/camera/source", json={"id": "no_such_set"}).status_code == 404
    assert client.post("/api/camera/source", json={"id": "../etc"}).status_code == 400


def test_tracking_flow_guards(client):
    # Disable auto-acquisition so the engine deterministically stays in SETUP.
    r = client.put("/api/config", json={"constellation": {"enabled": False}})
    assert r.status_code == 200
    client.post("/api/tracking/reset")
    # Cannot start before validation passes (SETUP, no lock).
    assert client.post("/api/tracking/start").status_code == 409
    # Prepare is a harmless no-op now that SETUP is the resting state.
    assert client.post("/api/tracking/prepare").json()["state"] == "SETUP"
    # Re-detect is allowed while not tracking.
    assert client.post("/api/markers/redetect").status_code == 200
    # Stop with no session -> 409.
    assert client.post("/api/tracking/stop").status_code == 409
    # Reset is always allowed.
    assert client.post("/api/tracking/reset").json()["state"] == "SETUP"
    client.put("/api/config", json={"constellation": {"enabled": True}})


def test_markers_endpoint(client):
    r = client.get("/api/markers")
    assert r.status_code == 200
    body = r.json()
    assert body["headgear"]["marker_ids"] == [1, 2, 3, 4, 5]
    assert "candidates" in body
    assert "markers" in body
    assert set(body["acquisition"]) == {"locked", "confidence", "required"}


def test_sessions_listing(client):
    assert client.get("/api/sessions").json() == []
    assert client.get("/api/sessions/nonexistent").status_code == 404
    assert client.get("/api/sessions/..%2Fescape").status_code in (400, 404)


def test_websocket_stream(client):
    with client.websocket_connect("/ws/tracking") as ws:
        packet = ws.receive_json()
        assert packet["schema_version"] == 1
        assert "tracking_state" in packet
        assert "timing_ms" in packet
        # A second packet arrives as frames are processed.
        packet2 = ws.receive_json()
        assert packet2["frame_id"] >= packet["frame_id"]
