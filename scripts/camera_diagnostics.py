#!/usr/bin/env python3
"""Camera diagnostics (spec §7.2).

Reports detected camera model, available sensor modes, and measured capture
statistics for the configured mode. Run on the Raspberry Pi:

    .venv/bin/python scripts/camera_diagnostics.py [--config config/default.yaml]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from headtrack.camera.capture import create_frame_source  # noqa: E402
from headtrack.camera.diagnostics import measure_capture, picamera2_hardware_report  # noqa: E402
from headtrack.config import load_config  # noqa: E402
from headtrack.models import CameraCalibration, HeadgearModel  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--frames", type=int, default=60, help="frames to sample for FPS")
    args = parser.parse_args()

    config = load_config(args.config)

    print("=== Hardware report ===")
    print(json.dumps(picamera2_hardware_report(), indent=2, default=str))

    print("\n=== Capture measurement ===")
    print(f"configured mode: {config.camera.width}x{config.camera.height} @ {config.camera.fps} fps "
          f"(source: {config.camera.source})")
    calibration = CameraCalibration.synthetic(config.camera.width, config.camera.height)
    headgear = HeadgearModel.load(config.headgear.path)
    source = create_frame_source(config, calibration, headgear)
    source.start()
    try:
        stats = measure_capture(source, args.frames)
    finally:
        source.stop()
    print(json.dumps(stats, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
