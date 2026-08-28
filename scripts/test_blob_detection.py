#!/usr/bin/env python3
"""Run the blob detector on still images or the configured camera and save
annotated overlays. Useful during Phase 1 threshold/exposure tuning.

Examples:
  .venv/bin/python scripts/test_blob_detection.py --images "tests/fixtures/*.png"
  .venv/bin/python scripts/test_blob_detection.py --live --frames 30   # on the Pi
"""

from __future__ import annotations

import argparse
import glob
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from headtrack.config import load_config  # noqa: E402
from headtrack.vision.detector import detect_blobs  # noqa: E402


def annotate(gray, candidates):
    img = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    for c in candidates:
        r = max(int(c.equiv_diameter_px / 2) + 4, 8)
        cv2.circle(img, (int(c.u), int(c.v)), r, (0, 200, 255), 1, cv2.LINE_AA)
        cv2.putText(
            img,
            f"a={c.area_px:.0f} c={c.circularity:.2f}",
            (int(c.u) + r + 2, int(c.v)),
            cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 200, 255), 1, cv2.LINE_AA,
        )
    return img


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--images", help="glob of grayscale stills")
    parser.add_argument("--live", action="store_true", help="use the configured camera source")
    parser.add_argument("--frames", type=int, default=10, help="frames to process in --live mode")
    parser.add_argument("--out", default="var/blob_debug")
    args = parser.parse_args()

    config = load_config(args.config)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    if args.images:
        for path in sorted(glob.glob(args.images)):
            gray = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
            if gray is None:
                continue
            candidates = detect_blobs(gray, config.detector)
            dest = out / f"annotated_{Path(path).name}"
            cv2.imwrite(str(dest), annotate(gray, candidates))
            print(f"{path}: {len(candidates)} candidates -> {dest}")
    elif args.live:
        from headtrack.camera.capture import create_frame_source  # noqa: PLC0415
        from headtrack.models import CameraCalibration, HeadgearModel  # noqa: PLC0415

        calibration = CameraCalibration.synthetic(config.camera.width, config.camera.height)
        headgear = HeadgearModel.load(config.headgear.path)
        source = create_frame_source(config, calibration, headgear)
        source.start()
        try:
            for i in range(args.frames):
                frame = source.get_frame()
                candidates = detect_blobs(frame.gray, config.detector)
                dest = out / f"live_{i:03d}.png"
                cv2.imwrite(str(dest), annotate(frame.gray, candidates))
                print(f"frame {i}: {len(candidates)} candidates -> {dest}")
        finally:
            source.stop()
    else:
        parser.error("provide --images or --live")
    return 0


if __name__ == "__main__":
    sys.exit(main())
