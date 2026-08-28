# ANCHOR — Head Motion Tracker

Research prototype that tracks small head movements using five retroreflective
fiducial spheres on a rigid headband, imaged by an IR CSI camera on a
Raspberry Pi 5. See [docs/head_motion_tracker_v1_spec.md](docs/head_motion_tracker_v1_spec.md)
for the full system specification.

**This is a research prototype. It is not a validated clinical
motion-monitoring device.**

## Overview

- Picamera2/libcamera capture (OV5647 IR camera) → blob detection →
  marker association → PnP pose estimation → filtering → motion metrics
- FastAPI web server with a provider interface (`/provider`) and a patient
  feedback interface (`/patient`)
- WebSocket pose/state stream (`/ws/tracking`), MJPEG provider preview
  (`/stream/provider.mjpg`)
- CSV/JSON session logging (no video recording)
- Runs fully on a development machine (no camera) using a synthetic frame
  source

## Quick start (development machine, no hardware)

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
make test            # run unit tests
make run-synthetic   # full app against the synthetic camera
```

Then open <http://127.0.0.1:8000/provider> and <http://127.0.0.1:8000/patient>.

## Quick start (Raspberry Pi 5)

```bash
sudo scripts/install_pi.sh       # apt packages + venv + app install
.venv/bin/python scripts/camera_diagnostics.py   # verify camera modes
.venv/bin/headtrack --config config/default.yaml
```

Camera calibration (required for metric tracking):

```bash
.venv/bin/python scripts/calibrate_camera.py --help
```

Calibration output is stored in `var/calibration/camera.json` (gitignored,
device-specific). A schema example lives at
[config/calibration.example.json](config/calibration.example.json).

## Repository layout

```
src/headtrack/       application package
  camera/            frame sources (Picamera2 / synthetic / file), controls, diagnostics
  vision/            blob detector, association, PnP pose, filtering, metrics
  tracking/          state machine, baseline, tracking engine
  sessionlog/        CSV / metadata / event logging
  web/               FastAPI app, WebSocket, MJPEG stream
web/                 static provider/patient frontends
config/              default config, headgear geometry, calibration example
scripts/             install, calibration, diagnostics, benchmarks
deploy/              systemd unit, kiosk launcher
tests/               unit tests + synthetic simulator
docs/                specification and engineering docs
var/                 (gitignored) calibration, sessions, logs
```

## Headgear geometry

Fiducial coordinates are defined in `config/headgear/headband_v1.yaml`.
**The current file contains placeholder coordinates from the spec** and must
be replaced with measured CAD coordinates before quantitative use.

## Deployment notes

- The Pi venv is created with `--system-site-packages` so the app can use
  apt-installed `python3-picamera2` and `python3-opencv` (see
  `scripts/install_pi.sh`).
- A systemd unit and Chromium kiosk launcher are in `deploy/`.
- All device-specific state lives in `var/`; cloning this repo plus running
  the install script is the entire deployment story for a new device.
