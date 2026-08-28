# Camera Calibration Workflow

Metric pose estimation requires intrinsics calibrated in the exact optical
state used for tracking (spec §8):

- same camera + M12 lens, focus locked
- same sensor mode/resolution as `camera.width/height` in config
- same IR-cut state (calibrate under IR illumination / night state)
- approximately the working distance used in sessions

## Procedure

1. Print or obtain a rigid checkerboard with known square size. Measure the
   squares — the printed size defines metric scale.
2. On the Pi, capture stills (move the board across the full field of view,
   corners included, with tilted orientations and a modest distance range):

```bash
.venv/bin/python scripts/calibrate_camera.py capture --out var/calibration/images --count 20
```

3. Solve intrinsics (board given as inner-corner counts, e.g. a 10x7-square
   board has 9x6 inner corners):

```bash
.venv/bin/python scripts/calibrate_camera.py solve \
    --images "var/calibration/images/*.png" \
    --board 9x6 --square-mm 20.0 \
    --out var/calibration/camera.json
```

The solver prints RMS reprojection error, per-view errors, and image
coverage, and refuses to save a calibration whose RMS exceeds `--max-rms`
(default 1.0 px). Recapture rather than force-saving a poor calibration.

4. Restart the app. Startup validates that the calibration resolution matches
   the configured capture resolution and refuses mismatches.

Recalibrate whenever the lens, focus, sensor mode, or mechanical camera
configuration changes. `var/calibration/` is gitignored because calibration
is device-specific; the session metadata records the calibration file
checksum for reproducibility.
