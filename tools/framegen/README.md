# Frame generator (`tools/framegen`)

Standalone synthetic grayscale sequence generator for ANCHOR marker
identification and tracking tests. **Does not import `headtrack`** — it only
reads geometry / calibration data files.

## Quick start

```bash
# from repo root, with the project venv active
python tools/framegen/generate_frames.py \
  --out tests/fixtures/set_v1_smooth \
  --frames 60 --seed 42 --verify

# regenerate the full library (6 sets × 60 frames)
bash tests/fixtures/regenerate.sh
```

See [`tests/fixtures/README.md`](../../tests/fixtures/README.md) for the
standard set list and parameters. Generated PNGs / manifests are gitignored.

Frames are numbered so a sorted glob is the stream order.

**Provider UI (preferred on macOS):** with `make run-synthetic`, open the
provider page and use **Camera → Frame source** to pick a fixture set
(or **Default (live synthetic)** for the procedural simulator). Fixture
playback uses forward/reverse ping-pong so the loop stays position-continuous.

Or point the file camera source at a set:

```yaml
camera:
  source: file
  file_pattern: "tests/fixtures/set_v1_smooth/frame_*.png"
  fps: 30
```

Ground truth for each frame (pose + per-marker `u_px`/`v_px`/`radius_px`/
`visible`) lives in `manifest.json`.

## Defaults (match hardware)

| Item | Value | Source |
|------|-------|--------|
| Markers | 5 × 15 mm spheres, CAD positions | `config/headgear/headband_v1.yaml` |
| Resolution | 1920×1080 | OV5647 / `calibration.example.json` |
| Intrinsics | fx=fy=1400, cx=960, cy=540 | nominal example calibration |
| Working distance | 600 mm | matches `tests/synthetic.py` |
| Frames | 60 | CLI / `GenConfig` default |
| Marker intensity | ~252 (survives detector threshold 220) | — |
| Background | clutter capped at `--bg-max-gray` (default 190) | — |

## Trajectory knobs (v1)

| Flag | Default | Effect |
|------|---------|--------|
| `--seed` | 42 | Reproducible trajectory + background |
| `--frames` | 60 | Sequence length |
| `--trans-amp-mm` | 40 | Translation amplitude (clamped to 100 mm envelope) |
| `--rot-amp-deg` | 8 | Roll/pitch/yaw amplitude |
| `--speed` | 1.0 | Frequency scale (raise for fast motion) |
| `--bg-max-gray` | 190 | Push clutter toward the 220 threshold |
| `--noise-sigma` | 3.0 | Per-frame Gaussian sensor noise |

## v2 knobs (wired, mild use in `set_v1_degraded`)

| Flag | Default | Intended use |
|------|---------|----------------|
| `--marker-intensity-jitter` | 0 | Per-marker brightness variation |
| `--marker-ellipticity` | 1.0 | Stretch disks (>1 = elliptical blobs) |
| `--marker-erosion` | 0 | Shrink rendered radius (0..1) |
| `--occlusion-prob` | 0 | Per-marker per-frame dropout |
| `--motion-blur-px` | 0 | Horizontal Gaussian smear |

## Verification

`--verify` runs a standalone threshold-220 + contour pass (mirrors
`config/default.yaml` detector defaults) and checks blob count, circularity
≥ 0.65, and centroids within 0.5 px of the manifest. Exit code 1 on failure.
