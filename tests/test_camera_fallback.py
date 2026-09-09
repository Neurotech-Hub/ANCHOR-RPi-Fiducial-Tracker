"""Startup behaviour when the configured CSI camera is missing."""

from pathlib import Path
from unittest.mock import patch

from anchor.camera.capture import SyntheticSource
from anchor.main import build_engine


def test_picamera_missing_falls_back_to_synthetic(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(
        "\n".join(
            [
                "camera:",
                "  source: picamera2",
                "  width: 640",
                "  height: 480",
                "  fps: 30",
                "headgear:",
                "  path: config/headgear/headband_v1.yaml",
                "calibration:",
                f"  path: {tmp_path / 'missing_calib.json'}",
                "logging:",
                f"  directory: {tmp_path / 'sessions'}",
            ]
        )
    )
    monkeypatch.chdir(Path(__file__).resolve().parents[1])

    with patch(
        "anchor.main._open_picamera2",
        side_effect=RuntimeError('No camera number 0 found'),
    ):
        engine, store = build_engine(cfg)

    assert store.config.camera.source == "synthetic"
    assert isinstance(engine.source, SyntheticSource)
    assert engine.source.get_status()["type"] == "synthetic"
