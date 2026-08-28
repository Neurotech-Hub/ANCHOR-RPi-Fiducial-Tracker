"""End-to-end engine test against the synthetic camera: the full provider
workflow (setup -> assign -> ready -> baseline -> tracking -> stop) without
hardware, including session log output."""

import csv
import json
import time

import pytest

from headtrack.camera.capture import SyntheticSource
from headtrack.config import AppConfig, ConfigStore
from headtrack.models import CameraCalibration, TrackingState
from headtrack.tracking.engine import TrackingEngine
from headtrack.vision.pose import project_points

from synthetic import make_headgear

W, H, FPS = 1280, 720, 60.0


def wait_for(predicate, timeout_s=10.0, interval_s=0.02):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval_s)
    return False


@pytest.fixture
def engine(tmp_path):
    cfg = AppConfig()
    cfg.camera.source = "synthetic"
    cfg.camera.width, cfg.camera.height, cfg.camera.fps = W, H, FPS
    cfg.logging.directory = str(tmp_path / "sessions")
    cfg.tracking.baseline_frames = 10
    cfg.tracking.baseline_max_frames = 60

    calibration = CameraCalibration.synthetic(W, H, focal_px=1000.0)
    headgear = make_headgear()
    source = SyntheticSource(
        W, H, FPS, calibration, headgear,
        translation_amplitude_mm=0.0, rotation_amplitude_deg=0.0, noise_sigma=0.0,
    )
    eng = TrackingEngine(source, calibration, headgear, ConfigStore(cfg))
    eng.start()
    yield eng
    eng.shutdown()


def test_full_session_workflow(engine, tmp_path):
    source: SyntheticSource = engine.source

    # 1. Detection runs even in IDLE; all five blobs visible.
    assert wait_for(lambda: len(engine.latest()[1].candidates) == 5), "blobs not detected"

    # 2. Enter SETUP and assign four markers using ground-truth projections
    #    (clicks land a few px off; snapping must absorb that).
    engine.prepare()
    truth_pose = source.current_pose()
    projected = project_points(engine.headgear.points_mm, truth_pose, engine.calibration)
    for marker_id, (u, v) in list(zip(engine.headgear.marker_ids, projected))[:4]:
        result = engine.assign_marker(marker_id, float(u) + 5.0, float(v) - 4.0)
        assert result["marker_id"] == marker_id

    # 3. Initial pose solves from the manual assignments -> READY. The
    #    unassigned fifth marker must stay untracked even though it is
    #    visible: the provider has full explicit control over the marker
    #    set (auto-acquisition is future work).
    assert wait_for(lambda: engine.latest()[1].state == TrackingState.READY), (
        f"never reached READY: {engine.latest()[1].state}"
    )
    assert wait_for(lambda: engine.latest()[1].quality.marker_count == 4)
    time.sleep(0.3)
    result = engine.latest()[1]
    assert result.quality.marker_count == 4
    assert 5 not in result.quality.visible_marker_ids, "unassigned marker must not be auto-acquired"

    # 4. Start tracking: baseline then TRACKING_GOOD.
    session_id = engine.start_tracking()
    assert wait_for(lambda: engine.latest()[1].state == TrackingState.TRACKING_GOOD, 15.0), (
        f"never reached TRACKING_GOOD: {engine.latest()[1].state}"
    )

    # 5. Still head: relative pose ~ zero, motion ~ zero, confidence high.
    def has_pose():
        r = engine.latest()[1]
        return r.raw_pose is not None and r.effective_motion_mm is not None

    assert wait_for(has_pose)
    time.sleep(0.3)
    result = engine.latest()[1]
    assert abs(result.raw_pose.x_mm) < 0.05
    assert abs(result.raw_pose.y_mm) < 0.05
    assert abs(result.raw_pose.z_mm) < 0.2  # depth is the least constrained
    assert result.effective_motion_mm < 0.2
    assert result.quality.confidence > 0.8
    assert result.patient_x_mm is not None
    assert result.session_id == session_id
    assert result.fps > FPS * 0.5

    # 6. Re-zero re-baselines within the same session.
    engine.rezero()
    assert wait_for(lambda: engine.latest()[1].state == TrackingState.TRACKING_GOOD, 15.0)

    # 7. Stop: session closed with CSV rows, metadata, and events on disk.
    #    STOPPED is transient — assignments are retained and validation resumes,
    #    so READY re-emerges without an explicit prepare step.
    engine.stop_tracking()
    assert engine.status()["state"] in ("SETUP", "READY")
    assert engine.status()["assignments"], "assignments must survive a stop"
    assert wait_for(lambda: engine.status()["state"] == "READY"), "READY did not re-emerge after stop"

    session_dir = tmp_path / "sessions" / session_id
    assert (session_dir / "metadata.json").exists()
    metadata = json.loads((session_dir / "metadata.json").read_text())
    assert metadata["session_id"] == session_id
    assert metadata["end_utc"] is not None
    assert metadata["headgear_checksum"] is None  # inline synthetic headgear has no file
    assert metadata["baseline_quality"]["samples"] >= 10

    with open(session_dir / "tracking.csv") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) > 10
    tracked = [r for r in rows if r["tracking_state"] == "TRACKING_GOOD"]
    assert tracked, "no TRACKING_GOOD rows logged"
    assert abs(float(tracked[-1]["raw_x_mm"])) < 0.1
    assert tracked[-1]["raw_effective_motion_mm"] != ""

    events = [json.loads(line) for line in (session_dir / "events.jsonl").read_text().splitlines()]
    types = [e["type"] for e in events]
    assert "tracking_started" in types
    assert "baseline_established" in types
    assert "rezero" in types
    assert "session_stopped" in types


def test_reset_returns_to_setup(engine):
    engine.prepare()
    engine.reset()
    assert engine.latest()[1].state in (TrackingState.SETUP, TrackingState.IDLE) or wait_for(
        lambda: engine.status()["state"] == "SETUP"
    )
    assert engine.status()["assignments"] == {}


def test_camera_controls_locked_during_tracking(engine):
    source: SyntheticSource = engine.source
    assert wait_for(lambda: len(engine.latest()[1].candidates) == 5)
    engine.prepare()
    truth_pose = source.current_pose()
    projected = project_points(engine.headgear.points_mm, truth_pose, engine.calibration)
    for marker_id, (u, v) in list(zip(engine.headgear.marker_ids, projected))[:4]:
        engine.assign_marker(marker_id, float(u), float(v))
    assert wait_for(lambda: engine.latest()[1].state == TrackingState.READY)

    engine.set_camera_controls(6000, 4.0)  # allowed before tracking
    engine.start_tracking()
    with pytest.raises(PermissionError):
        engine.set_camera_controls(8000, 2.0)  # locked during tracking
    engine.stop_tracking()
    engine.set_camera_controls(8000, 2.0)  # unlocked after stop
