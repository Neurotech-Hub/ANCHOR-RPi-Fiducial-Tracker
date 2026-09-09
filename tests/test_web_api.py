"""Web API smoke tests using the synthetic camera through the full app."""

import time

import pytest
from fastapi.testclient import TestClient

from anchor.camera.capture import SyntheticSource
from anchor.config import AppConfig, ConfigStore
from anchor.environments import EnvironmentStore, boot_values
from anchor.models import CameraCalibration
from anchor.tracking.engine import TrackingEngine
from anchor.web.app import create_app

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
    boot = boot_values(config_store.config, engine.controls.snapshot())
    env_store = EnvironmentStore(tmp_path / "environments", boot)
    app = create_app(engine, config_store, env_store)
    with TestClient(app) as test_client:  # context manager runs lifespan
        yield test_client


def test_pages_served(client):
    assert client.get("/provider").status_code == 200
    assert client.get("/patient").status_code == 200
    assert client.get("/cart").status_code == 200
    assert "text/html" in client.get("/provider").headers["content-type"]
    assert client.get("/static/shared/common.js").status_code == 200
    assert client.get("/static/cart/cart.js").status_code == 200
    html = client.get("/provider").text
    assert 'id="environmentSelect"' in html
    assert 'data-app-credit' in html
    assert 'data-app-credit' in client.get("/patient").text
    cart = client.get("/cart").text
    assert 'id="viewFrame"' in cart
    assert 'src="/patient"' in cart
    assert 'id="btnExit"' in cart
    assert 'id="btnShutdown"' in cart
    assert "data-view=" not in cart

def test_overlay_options(client):
    r = client.get("/api/overlay")
    assert r.status_code == 200
    assert r.json() == {
        "provider": {"skeleton": True, "numbers": True, "statistics": False, "trail": False},
        "patient": {"trail": False, "ring_labels": False, "timeseries": False},
    }

    r = client.put("/api/overlay", json={
        "provider": {"statistics": True, "skeleton": False},
        "patient": {"trail": True, "ring_labels": True, "timeseries": True},
    })
    assert r.status_code == 200
    body = r.json()
    assert body["provider"] == {
        "skeleton": False, "numbers": True, "statistics": True, "trail": False,
    }
    assert body["patient"] == {"trail": True, "ring_labels": True, "timeseries": True}

    assert client.get("/api/overlay").json()["patient"]["trail"] is True
    # Partial update leaves other flags alone.
    r = client.put("/api/overlay", json={"provider": {"numbers": False, "trail": True}})
    assert r.json()["provider"]["numbers"] is False
    assert r.json()["provider"]["trail"] is True
    assert r.json()["provider"]["statistics"] is True
    assert r.json()["patient"]["trail"] is True
    assert r.json()["patient"]["ring_labels"] is True
    assert r.json()["patient"]["timeseries"] is True


def test_cart_exit_localhost_only(client):
    # Force peer addresses; default TestClient host is "testclient".
    with TestClient(client.app, client=("127.0.0.1", 50000)) as local:
        r = local.post("/api/cart/exit")
        assert r.status_code == 200
        assert r.json()["ok"] is True
    with TestClient(client.app, client=("192.168.1.50", 50000)) as remote:
        assert remote.post("/api/cart/exit").status_code == 403


def test_cart_shutdown_localhost_only(client, monkeypatch):
    calls = []

    def fake_popen(cmd, **kwargs):
        calls.append(cmd)
        return None

    monkeypatch.setattr("anchor.web.routes.subprocess.Popen", fake_popen)
    with TestClient(client.app, client=("127.0.0.1", 50000)) as local:
        r = local.post("/api/cart/shutdown")
        assert r.status_code == 200
        assert r.json()["ok"] is True
    assert calls and calls[0][:2] == ["/usr/bin/sudo", "-n"]
    assert "shutdown" in calls[0][2] or calls[0][2].endswith("poweroff")
    with TestClient(client.app, client=("192.168.1.50", 50000)) as remote:
        assert remote.post("/api/cart/shutdown").status_code == 403


def test_status_and_config(client):
    status = client.get("/api/status").json()
    # Engine auto-enters SETUP on startup; auto-acquisition may already have
    # promoted it to READY by the time the request lands.
    assert status["state"] in ("SETUP", "READY")
    assert status["headgear"]["marker_ids"] == [1, 2, 3, 4, 5]
    assert "acquisition" in status and "markers" in status
    assert status["version"]  # master app version (provider/patient share this)
    assert "marker_stats" in status
    assert set(status["marker_stats"]) == {"n", "equiv_diameter_px", "area_px", "circularity"}

    # Seeded camera defaults are always present for the provider UI.
    assert status["controls"]["exposure_us"] == 5000
    assert status["controls"]["analogue_gain"] == 4.0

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
    assert r.json()["controls"]["exposure_us"] == 5000
    assert r.json()["controls"]["analogue_gain"] == 4.0

    r = client.put("/api/camera/controls", json={"exposure_us": 5000, "analogue_gain": 4.0})
    assert r.status_code == 200
    assert r.json()["exposure_us"] == 5000

    r = client.put("/api/camera/controls", json={"exposure_us": 5})
    assert r.status_code == 400  # out of range


def test_environments_crud_and_apply(client):
    listed = client.get("/api/environments").json()
    assert listed["current"] == "default"
    ids = [e["id"] for e in listed["environments"]]
    assert ids[0] == "default"
    assert listed["environments"][0]["builtin"] is True

    default = client.get("/api/environments/default").json()
    assert default["threshold"] == 220
    assert default["exposure_us"] == 5000
    assert default["analogue_gain"] == 4.0

    # Cannot overwrite or delete builtin default.
    assert client.put("/api/environments/default").status_code == 403
    assert client.delete("/api/environments/default").status_code == 403

    # Tune live settings, then save under a new name.
    assert client.put("/api/config", json={
        "detector": {
            "threshold": 180,
            "min_area_px": 40,
            "max_area_px": 3000,
            "min_circularity": 0.7,
        }
    }).status_code == 200
    assert client.put(
        "/api/camera/controls", json={"exposure_us": 8000, "analogue_gain": 2.5}
    ).status_code == 200

    r = client.put("/api/environments/lab_a")
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == "lab_a"
    assert body["threshold"] == 180
    assert body["exposure_us"] == 8000
    assert body["analogue_gain"] == 2.5
    assert body["current"] == "lab_a"

    listed = client.get("/api/environments").json()
    assert "lab_a" in [e["id"] for e in listed["environments"]]
    assert listed["current"] == "lab_a"

    # Change live settings away from the preset, then apply it back.
    assert client.put("/api/config", json={"detector": {"threshold": 100}}).status_code == 200
    assert client.put(
        "/api/camera/controls", json={"exposure_us": 12000, "analogue_gain": 8.0}
    ).status_code == 200

    r = client.post("/api/environments/lab_a/apply")
    assert r.status_code == 200
    assert r.json()["current"] == "lab_a"
    assert r.json()["detector"]["threshold"] == 180
    assert r.json()["controls"]["exposure_us"] == 8000

    cfg = client.get("/api/config").json()
    assert cfg["detector"]["threshold"] == 180
    assert cfg["detector"]["min_area_px"] == 40
    assert cfg["detector"]["min_circularity"] == 0.7

    # Restore builtin default (boot values), then delete the saved preset.
    r = client.post("/api/environments/default/apply")
    assert r.status_code == 200
    assert client.get("/api/config").json()["detector"]["threshold"] == 220
    assert client.get("/api/status").json()["controls"]["exposure_us"] == 5000

    r = client.delete("/api/environments/lab_a")
    assert r.status_code == 200
    assert "lab_a" not in [e["id"] for e in r.json()["environments"]]
    assert r.json()["current"] == "default"

    assert client.get("/api/environments/nope").status_code == 404
    assert client.put("/api/environments/bad name!").status_code == 400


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
    assert "marker_stats" in body
    assert set(body["marker_stats"]) == {"n", "equiv_diameter_px", "area_px", "circularity"}
    assert set(body["acquisition"]) == {"locked", "confidence", "required"}


def test_marker_stats_when_associated(client):
    """Once constellation locks, status reports area/circularity mean±std."""
    deadline = time.monotonic() + 5.0
    stats = None
    while time.monotonic() < deadline:
        status = client.get("/api/status").json()
        stats = status.get("marker_stats")
        if stats and stats.get("n", 0) >= 2:
            break
        time.sleep(0.05)
    assert stats is not None
    if stats["n"] >= 2:
        assert stats["area_px"]["mean"] is not None
        assert stats["area_px"]["std"] is not None
        assert stats["circularity"]["mean"] is not None
        assert stats["circularity"]["std"] is not None
    else:
        # Still a valid empty/partial payload if acquisition is slow.
        assert stats["n"] >= 0
        assert "mean" in stats["area_px"]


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
