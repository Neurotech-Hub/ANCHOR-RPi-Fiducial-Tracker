# Test fixtures

Grayscale image sequences used as a simulated camera feed for marker
detection / tracking development (especially on machines without the
Arducam). **Generated files are not committed** — regenerate locally.

## Quick start (dev machines)

```bash
# from repo root, with .venv active
bash tests/fixtures/regenerate.sh
make run-synthetic   # provider UI → Camera → Frame source
```

Requires `numpy`, `opencv-python`, and `pyyaml` (already in the project env).
The script calls [`tools/framegen/generate_frames.py`](../../tools/framegen/generate_frames.py),
which reads real headgear geometry from `config/headgear/headband_v1.yaml`
and nominal OV5647 intrinsics from `config/calibration.example.json`.

Each set is wiped and rewritten so leftover frames cannot drift between
machines. Fixed seeds keep outputs identical across developers.

## Procedure (what the generator does)

1. Load the 5×15 mm CAD marker positions and a pinhole camera model
   (1920×1080, fx=fy=1400, working distance 600 mm unless overridden).
2. Build a seeded smooth 6-DoF trajectory (sum of low-frequency sinusoids).
3. For each frame: project markers, draw bright anti-aliased disks onto a
   cluttered grayscale background, add sensor noise.
4. Write `frame_XXXX.png` plus `manifest.json` (per-frame pose + projected
   UV ground truth + full generation config).
5. Optionally `--verify` (threshold 220 + contours) to confirm the detector
   defaults still see five blobs.

Playback in the provider UI uses forward/reverse ping-pong so loops stay
position-continuous. Select a set under **Camera → Frame source**.

## Standard library (60 frames each)

| Set | Seed | Parameters that differ from baseline |
|-----|------|--------------------------------------|
| `set_v1_smooth` | 42 | Baseline: speed 1, trans 40 mm, rot 8°, bg≤190, noise 3 |
| `set_v1_fast` | 43 | `--speed 3`, `--rot-amp-deg 10` |
| `set_v1_wide` | 44 | `--trans-amp-mm 80`, `--rot-amp-deg 18`, `--speed 1.2` |
| `set_v1_clutter` | 45 | `--bg-max-gray 210`, `--noise-sigma 6` |
| `set_v1_near` | 46 | `--camera-distance-mm 400`, `--trans-amp-mm 30` |
| `set_v1_degraded` | 47 | `--marker-ellipticity 1.1`, `--marker-intensity-jitter 3`, `--noise-sigma 4`, `--bg-max-gray 195` |

Baseline defaults (also documented in `tools/framegen/README.md`):
`--frames 60`, `--trans-amp-mm 40`, `--rot-amp-deg 8`, `--speed 1`,
`--bg-max-gray 190`, `--noise-sigma 3`, ideal circular markers.

## Layout after generation

```
tests/fixtures/
  README.md
  regenerate.sh
  set_v1_smooth/
    frame_0000.png … frame_0059.png
    manifest.json
  set_v1_fast/
  …
```

To add a set: append a `gen_set …` line in `regenerate.sh`, re-run the
script, and document the row in the table above.
