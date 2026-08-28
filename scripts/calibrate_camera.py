#!/usr/bin/env python3
"""Camera calibration utility (spec §8).

Two modes:

  capture   Capture calibration stills from the live camera to a directory.
            Perform this in the SAME optical state used for tracking
            (IR/night state, locked lens/focus, tracking resolution).

  solve     Solve intrinsics from a directory of stills using a checkerboard
            (inner-corner count, e.g. 9x6) and write var/calibration/camera.json
            with a per-view quality report.

Examples:

  .venv/bin/python scripts/calibrate_camera.py capture --out var/calibration/images --count 20
  .venv/bin/python scripts/calibrate_camera.py solve --images "var/calibration/images/*.png" \
      --board 9x6 --square-mm 20.0 --out var/calibration/camera.json
"""

from __future__ import annotations

import argparse
import glob
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from headtrack.config import load_config  # noqa: E402
from headtrack.models import CameraCalibration  # noqa: E402


def cmd_capture(args) -> int:
    config = load_config(args.config)
    cam = config.camera
    if cam.source != "picamera2":
        print("capture mode requires camera.source: picamera2 (run on the Pi)", file=sys.stderr)
        return 1
    from headtrack.camera.capture import Picamera2Source  # noqa: PLC0415

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    source = Picamera2Source(cam.width, cam.height, cam.fps, cam.exposure_us, cam.analogue_gain)
    source.start()
    try:
        print(f"Capturing {args.count} frames to {out} — move the board between shots.")
        for i in range(args.count):
            input(f"[{i + 1}/{args.count}] position board, press Enter to capture...")
            frame = source.get_frame()
            path = out / f"calib_{i:03d}.png"
            cv2.imwrite(str(path), frame.gray)
            print(f"  saved {path}")
            time.sleep(0.1)
    finally:
        source.stop()
    return 0


def cmd_solve(args) -> int:
    cols, rows = (int(v) for v in args.board.lower().split("x"))
    pattern = (cols, rows)
    square = float(args.square_mm)

    object_grid = np.zeros((cols * rows, 3), np.float32)
    object_grid[:, :2] = np.mgrid[0:cols, 0:rows].T.reshape(-1, 2) * square

    paths = sorted(glob.glob(args.images))
    if len(paths) < 5:
        print(f"need at least 5 images, found {len(paths)} for '{args.images}'", file=sys.stderr)
        return 1

    object_points, image_points, used_paths = [], [], []
    image_size = None
    coverage_mask = None

    for path in paths:
        img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
        if img is None:
            print(f"  skip (unreadable): {path}")
            continue
        if image_size is None:
            image_size = (img.shape[1], img.shape[0])
            coverage_mask = np.zeros(img.shape[:2], np.uint8)
        elif (img.shape[1], img.shape[0]) != image_size:
            print(f"  skip (resolution mismatch): {path}")
            continue
        found, corners = cv2.findChessboardCorners(img, pattern, None)
        if not found:
            print(f"  skip (no board found): {path}")
            continue
        corners = cv2.cornerSubPix(
            img, corners, (11, 11), (-1, -1),
            (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001),
        )
        object_points.append(object_grid)
        image_points.append(corners)
        used_paths.append(path)
        hull = cv2.convexHull(corners.astype(np.int32))
        cv2.fillConvexPoly(coverage_mask, hull, 255)
        print(f"  accepted: {path}")

    if len(used_paths) < 5:
        print(f"only {len(used_paths)} usable views — capture more/better images", file=sys.stderr)
        return 1

    rms, camera_matrix, dist, rvecs, tvecs = cv2.calibrateCamera(
        object_points, image_points, image_size, None, None
    )

    # Per-view reprojection errors.
    per_view = []
    for i, path in enumerate(used_paths):
        projected, _ = cv2.projectPoints(object_points[i], rvecs[i], tvecs[i], camera_matrix, dist)
        err = float(cv2.norm(image_points[i], projected, cv2.NORM_L2) / np.sqrt(len(projected)))
        per_view.append((path, err))

    coverage = float((coverage_mask > 0).mean()) if coverage_mask is not None else 0.0

    print("\n=== Calibration report ===")
    print(f"views accepted:        {len(used_paths)} / {len(paths)}")
    print(f"resolution:            {image_size[0]}x{image_size[1]}")
    print(f"RMS reprojection:      {rms:.4f} px")
    print(f"image coverage:        {coverage * 100:.1f}%")
    print("per-view error (px):")
    for path, err in per_view:
        flag = "  <-- high" if err > 2.0 * rms else ""
        print(f"  {Path(path).name:30s} {err:.4f}{flag}")

    if rms > args.max_rms:
        print(f"\nREJECTED: RMS {rms:.3f} px exceeds --max-rms {args.max_rms}. "
              "Calibration NOT saved (spec §8.4: poor calibration must not proceed).",
              file=sys.stderr)
        return 2

    calibration = CameraCalibration(
        camera_model=args.camera_model,
        resolution=image_size,  # type: ignore[arg-type]
        camera_matrix=camera_matrix,
        distortion_coefficients=dist.reshape(-1),
        rms_reprojection_error_px=float(rms),
        date=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        notes=args.notes,
    )
    calibration.save(args.out)
    print(f"\nSaved calibration to {args.out}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p_cap = sub.add_parser("capture", help="capture calibration stills from the live camera")
    p_cap.add_argument("--config", default="config/default.yaml")
    p_cap.add_argument("--out", default="var/calibration/images")
    p_cap.add_argument("--count", type=int, default=20)
    p_cap.set_defaults(func=cmd_capture)

    p_sol = sub.add_parser("solve", help="solve intrinsics from checkerboard stills")
    p_sol.add_argument("--images", required=True, help='glob, e.g. "var/calibration/images/*.png"')
    p_sol.add_argument("--board", default="9x6", help="inner corners as COLSxROWS")
    p_sol.add_argument("--square-mm", type=float, required=True, help="checker square size (mm)")
    p_sol.add_argument("--out", default="var/calibration/camera.json")
    p_sol.add_argument("--camera-model", default="OV5647")
    p_sol.add_argument("--notes", default="IR mode, lens locked")
    p_sol.add_argument("--max-rms", type=float, default=1.0, help="reject calibration above this RMS (px)")
    p_sol.set_defaults(func=cmd_solve)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
