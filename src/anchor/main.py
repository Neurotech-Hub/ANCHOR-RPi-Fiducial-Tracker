"""Application entrypoint: load config/calibration/headgear, build the
tracking engine and web app, and serve."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .camera.capture import Picamera2Source, create_frame_source
from .config import ConfigStore, load_config
from .environments import EnvironmentStore, boot_values
from .imu.engine import IMUTrackingEngine
from .models import CameraCalibration, HeadgearModel
from .tracking.engine import TrackingEngine
from .web.app import create_app

log = logging.getLogger("anchor")


def load_calibration(config) -> CameraCalibration:
    path = Path(config.calibration.path)
    cam = config.camera
    if path.exists():
        calibration = CameraCalibration.load(path)
        calibration.validate_resolution(cam.width, cam.height)
        log.info(
            "loaded calibration %s (rms %.3f px)", path, calibration.rms_reprojection_error_px
        )
        return calibration
    if cam.source == "synthetic":
        log.info("no calibration file; using synthetic nominal calibration")
        return CameraCalibration.synthetic(cam.width, cam.height)
    # Allow SETUP/preview without calibration, but make it impossible to
    # mistake for a calibrated system (spec §8.4: never silently proceed).
    log.warning(
        "NO CAMERA CALIBRATION at %s — pose output is NOT metric. "
        "Run scripts/calibrate_camera.py before quantitative use.", path,
    )
    calibration = CameraCalibration.synthetic(cam.width, cam.height)
    calibration.camera_model = "UNCALIBRATED"
    calibration.notes = "UNCALIBRATED nominal intrinsics — not metric"
    return calibration


def _open_picamera2(config) -> Picamera2Source:
    cam = config.camera
    return Picamera2Source(
        cam.width, cam.height, cam.fps, cam.exposure_us, cam.analogue_gain
    )


def build_engine(config_path: str | Path | None) -> tuple[TrackingEngine, ConfigStore]:
    config = load_config(config_path)
    config_store = ConfigStore(config)
    headgear = HeadgearModel.load(config.headgear.path)
    log.info("headgear '%s' with markers %s", headgear.name, headgear.marker_ids)

    source = None
    if config.camera.source == "picamera2":
        try:
            source = _open_picamera2(config)
        except Exception as e:
            # Keep the service up without a CSI camera: provider UI stays in
            # simulator mode (live synthetic + fixtures only).
            log.info("no camera detected; starting simulator-only (%s)", e)
            config_store.set_camera_source("synthetic")

    calibration = load_calibration(config_store.config)
    if source is None:
        source = create_frame_source(config_store.config, calibration, headgear)
    engine = TrackingEngine(source, calibration, headgear, config_store)
    return engine, config_store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ANCHOR fiducial tracker")
    parser.add_argument("--config", default="config/default.yaml", help="path to YAML config")
    parser.add_argument("--host", default=None, help="override web.host")
    parser.add_argument("--port", type=int, default=None, help="override web.port")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    try:
        engine, config_store = build_engine(args.config)
    except Exception as e:
        log.error("startup failed: %s", e)
        return 1

    boot = boot_values(config_store.config, engine.controls.snapshot())
    env_store = EnvironmentStore(Path("var/environments"), boot)
    imu_engine = IMUTrackingEngine(config_store)
    app = create_app(engine, config_store, env_store, imu_engine=imu_engine)
    web_cfg = config_store.config.web

    import uvicorn

    uvicorn.run(
        app,
        host=args.host or web_cfg.host,
        port=args.port or web_cfg.port,
        log_level="info",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
