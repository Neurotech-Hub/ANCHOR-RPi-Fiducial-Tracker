"""End-to-end engine tests against the synthetic camera: the full provider
workflow (auto-acquisition -> ready -> baseline -> tracking -> stop) without
hardware, including LOST recovery anywhere in the frame and session logs."""

import csv
import json
import time

import numpy as np
import pytest

from headtrack.camera.capture import SyntheticSource
from headtrack.config import AppConfig, ConfigStore
from headtrack.models import CameraCalibration, TrackingState
from headtrack.tracking.engine import TrackingEngine
from headtrack.vision.pose import project_points

from synthetic import make_headgear

W, H, FPS = 1280, 720, 60.0

TRACKING = (TrackingState.TRACKING_GOOD, TrackingState.TRACKING_DEGRADED)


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

    # 1. Detection runs immediately; all five blobs visible.
    assert wait_for(lambda: len(engine.latest()[1].candidates) == 5), "blobs not detected"

    # 2. Zero-click acquisition: the constellation search locks the
    #    correspondences automatically and READY emerges on its own.
    assert wait_for(lambda: engine.status()["state"] == "READY"), (
        f"auto-acquisition never reached READY: {engine.status()['state']}"
    )
    assert engine.status()["acquisition"]["locked"]
    assert wait_for(lambda: engine.latest()[1].quality.marker_count == 5)

    # 3. The lock must be geometrically correct: every observation sits on
    #    the ground-truth projection of its marker.
    truth = {
        m: (float(u), float(v))
        for m, (u, v) in zip(
            engine.headgear.marker_ids,
            project_points(engine.headgear.points_mm, source.current_pose(), engine.calibration),
        )
    }
    result = engine.latest()[1]
    for marker_id, obs in result.observations.items():
        tu, tv = truth[marker_id]
        assert abs(obs.u - tu) < 3.0 and abs(obs.v - tv) < 3.0, (
            f"marker {marker_id} locked onto the wrong blob"
        )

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
    #    STOPPED is transient — the constellation lock is retained and
    #    validation resumes, so READY re-emerges without any provider action.
    engine.stop_tracking()
    assert engine.status()["state"] in ("SETUP", "READY")
    assert engine.status()["acquisition"]["locked"], "lock must survive a stop"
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


def test_lost_then_reacquires_elsewhere(engine):
    """Occlude the array, move it to a different frame position, and let it
    reappear: the global constellation re-search must reacquire it there."""
    source: SyntheticSource = engine.source
    assert wait_for(lambda: engine.status()["state"] == "READY")
    engine.start_tracking()
    assert wait_for(lambda: engine.latest()[1].state == TrackingState.TRACKING_GOOD, 15.0)

    source.blackout = True
    assert wait_for(lambda: engine.latest()[1].state == TrackingState.LOST, 5.0), (
        "occlusion never produced LOST"
    )
    assert not engine.status()["acquisition"]["locked"], "LOST must drop the lock"

    # Reappear ~150 px away (90 mm lateral + 50 mm vertical at 600 mm).
    source.shift_mm = np.array([90.0, 50.0, 0.0])
    source.blackout = False
    assert wait_for(lambda: engine.latest()[1].state in TRACKING, 10.0), (
        f"never reacquired after moving: {engine.latest()[1].state}"
    )
    engine.stop_tracking()


def test_verified_jump_accepted_as_real_motion(engine):
    """A per-frame jump beyond max_jump_mm that verifies cleanly (all markers
    matched, good RMS) is accepted as real fast motion, not discarded."""
    source: SyntheticSource = engine.source
    assert wait_for(lambda: engine.status()["state"] == "READY")
    engine.start_tracking()
    assert wait_for(lambda: engine.latest()[1].state == TrackingState.TRACKING_GOOD, 15.0)

    # 40 mm toward the camera in a single frame (max_jump_mm is 30).
    source.shift_mm = np.array([0.0, 0.0, -40.0])

    def jump_measured():
        r = engine.latest()[1]
        return (
            r.state in TRACKING
            and r.raw_pose is not None
            and abs(abs(r.raw_pose.z_mm) - 40.0) < 3.0
        )

    assert wait_for(jump_measured, 5.0), (
        f"jump not accepted: state={engine.latest()[1].state} "
        f"raw={engine.latest()[1].raw_pose}"
    )
    assert engine.latest()[1].state != TrackingState.LOST
    engine.stop_tracking()


def test_tracks_through_continuous_motion(engine):
    """Handheld-scale continuous motion stays tracked (velocity-adaptive
    gates) — the tracker must not fall to LOST."""
    source: SyntheticSource = engine.source
    assert wait_for(lambda: engine.status()["state"] == "READY")
    engine.start_tracking()
    assert wait_for(lambda: engine.latest()[1].state == TrackingState.TRACKING_GOOD, 15.0)

    # Switch on continuous motion (baseline was taken while still).
    source._amp_t = 10.0
    source._amp_r = 3.0

    saw_motion = False
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        r = engine.latest()[1]
        assert r.state != TrackingState.LOST, "continuous motion must not cause LOST"
        if r.effective_motion_mm is not None and r.effective_motion_mm > 3.0:
            saw_motion = True
        time.sleep(0.02)
    assert saw_motion, "motion never reflected in the metrics"
    assert engine.latest()[1].state in TRACKING
    engine.stop_tracking()


def test_reset_returns_to_setup(engine):
    assert wait_for(lambda: engine.status()["state"] == "READY")
    engine.reset()
    # Reset drops the lock; the search then relocks automatically.
    assert engine.status()["state"] in ("SETUP", "READY")
    assert wait_for(lambda: engine.status()["state"] == "READY"), "did not relock after reset"


def test_redetect_drops_lock_and_relocks(engine):
    assert wait_for(lambda: engine.status()["state"] == "READY")
    engine.redetect()
    assert engine.status()["state"] in ("SETUP", "READY")
    assert wait_for(lambda: engine.status()["state"] == "READY"), "did not relock after redetect"


def test_camera_controls_locked_during_tracking(engine):
    assert wait_for(lambda: engine.status()["state"] == "READY")

    engine.set_camera_controls(6000, 4.0)  # allowed before tracking
    engine.start_tracking()
    with pytest.raises(PermissionError):
        engine.set_camera_controls(8000, 2.0)  # locked during tracking
    engine.stop_tracking()
    engine.set_camera_controls(8000, 2.0)  # unlocked after stop
