#!/usr/bin/env python3
"""Benchmark the vision pipeline (detect -> associate -> pose) on synthetic
frames at tracking resolution. Verifies the 20-30 Hz budget (spec §25) on the
target hardware without needing the physical fiducial apparatus.

  .venv/bin/python scripts/benchmark_tracking.py --frames 300
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from headtrack.camera.capture import SyntheticSource  # noqa: E402
from headtrack.config import load_config  # noqa: E402
from headtrack.models import CameraCalibration, HeadgearModel  # noqa: E402
from headtrack.vision.association import associate  # noqa: E402
from headtrack.vision.detector import detect_blobs  # noqa: E402
from headtrack.vision.pose import estimate_pose, project_points  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--frames", type=int, default=300)
    args = parser.parse_args()

    config = load_config(args.config)
    cam = config.camera
    calibration = CameraCalibration.synthetic(cam.width, cam.height)
    headgear = HeadgearModel.load(config.headgear.path)

    # Uncapped pacing: measure pure processing throughput.
    source = SyntheticSource(cam.width, cam.height, fps=10_000.0, calibration=calibration, headgear=headgear)
    source.start()

    detect_ms, assoc_ms, pose_ms, total_ms = [], [], [], []
    last_pose = None
    tracks: dict = {}

    for _ in range(args.frames):
        frame = source.get_frame()
        t0 = time.perf_counter()
        candidates = detect_blobs(frame.gray, config.detector)
        t1 = time.perf_counter()

        observations = {}
        if last_pose is not None:
            projected = project_points(headgear.points_mm, last_pose, calibration)
            predicted = {m: (float(u), float(v)) for m, (u, v) in zip(headgear.marker_ids, projected)}
            observations = associate(candidates, predicted, tracks, config.association).observations
        else:
            # Bootstrap: cheat with ground truth for benchmark purposes.
            truth = source.current_pose(frame.monotonic_s)
            projected = project_points(headgear.points_mm, truth, calibration)
            for m, (u, v) in zip(headgear.marker_ids, projected):
                for c in candidates:
                    if abs(c.u - u) < 15 and abs(c.v - v) < 15:
                        from headtrack.models import MarkerObservation  # noqa: PLC0415

                        observations[m] = MarkerObservation(m, c.u, c.v, c)
        t2 = time.perf_counter()

        if len(observations) >= 4:
            solution = estimate_pose(
                {m: (o.u, o.v) for m, o in observations.items()},
                headgear, calibration, config.pose, initial=last_pose,
            )
            if solution is not None:
                last_pose = solution.transform
        t3 = time.perf_counter()

        detect_ms.append((t1 - t0) * 1000)
        assoc_ms.append((t2 - t1) * 1000)
        pose_ms.append((t3 - t2) * 1000)
        total_ms.append((t3 - t0) * 1000)

    source.stop()

    def report(name, values):
        print(f"{name:12s} mean {statistics.mean(values):7.2f} ms   "
              f"p95 {sorted(values)[int(len(values) * 0.95)]:7.2f} ms   "
              f"max {max(values):7.2f} ms")

    print(f"\n=== Pipeline benchmark ({args.frames} frames @ {cam.width}x{cam.height}) ===")
    report("detect", detect_ms)
    report("associate", assoc_ms)
    report("pose", pose_ms)
    report("total", total_ms)
    mean_total = statistics.mean(total_ms)
    print(f"\nestimated max processing rate: {1000.0 / mean_total:.1f} Hz "
          f"(target: >= 20 Hz sustained)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
