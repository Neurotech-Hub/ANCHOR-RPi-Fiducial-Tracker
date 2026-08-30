# ANCHOR — Head Motion Tracker

Research prototype that tracks small head movements using five retroreflective
fiducial spheres on a rigid headband, imaged by an IR CSI camera on a
Raspberry Pi 5. See [docs/head_motion_tracker_v1_spec.md](docs/head_motion_tracker_v1_spec.md)
for the full system specification.

**This is a research prototype. It is not a validated clinical
motion-monitoring device.**

## Overview

- Picamera2/libcamera capture (OV5647 IR camera) → blob detection →
  constellation auto-acquisition → association → PnP pose → filtering →
  motion metrics
- FastAPI web server with a provider interface (`/provider`) and a patient
  feedback interface (`/patient`) — both show the same master app version
- WebSocket pose/state stream (`/ws/tracking`), MJPEG provider + threshold
  previews (`/stream/provider.mjpg`, `/stream/threshold.mjpg`)
- CSV/JSON session logging (no video recording)
- Runs fully on a development machine (no camera) using a synthetic frame
  source (and optional `var/fixtures/` still-frame sets)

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

## Architecture (current)

```
Camera / synthetic / fixtures
        │
        ▼
 TrackingEngine (worker thread)
   detect → constellation search (SETUP/LOST) or associate (locked)
        → PnP + quality gates → state machine → filters / metrics
        │
        ├─ latest TrackingResult (lock-free consumers)
        ├─ SessionLogger (CSV / events / metadata)
        └─ FastAPI
              /provider  /patient  /ws/tracking  /stream/*.mjpg  /api/*
```

- **Frame sources** (`src/headtrack/camera/`): `picamera2`, `synthetic`, or
  `file` / fixture sets. Same engine on Pi and laptop.
- **Vision** (`src/headtrack/vision/`): blob detector (with reject reasons for
  tuning), constellation P3P search for zero-click marker lock, velocity-
  adaptive association, PnP with outlier rejection, One Euro filters, motion
  metrics.
- **Tracking** (`src/headtrack/tracking/`): explicit state machine
  (`SETUP` → `READY` → `BASELINING` → `TRACKING_*` / `LOST`). Global
  constellation re-search on loss; no manual marker assignment.
- **Web** (`src/headtrack/web/` + `web/`): provider console (detector /
  environments / wireframe overlay / charts) and patient canvas feedback.
- **Config**: `config/default.yaml` plus runtime sections via
  `PUT /api/config`. Named environment presets live under
  `var/environments/` (gitignored).

## Versioning

One master app version for the package, provider UI, patient UI, and session
metadata:

- Source of truth: `src/headtrack/__init__.py` → `__version__`
- Packaging reads the same attribute (`pyproject.toml`)
- Exposed as `version` on `GET /api/status`
- Footers render `vX.Y by the Neurotech Hub` (shared `web/shared/common.js`)

Bump `__version__` when releasing; provider and patient stay in lockstep
automatically.

## Repository layout

```
src/headtrack/       application package
  camera/            frame sources, fixtures, controls, diagnostics
  vision/            detector, constellation, association, PnP, filters, metrics
  tracking/          state machine, baseline, tracking engine
  sessionlog/        CSV / metadata / event logging
  web/               FastAPI app, WebSocket, MJPEG stream
web/                 static provider / patient / shared frontends
config/              default config, headgear geometry, calibration example
scripts/             install, calibration, diagnostics, benchmarks
deploy/              systemd unit, kiosk launcher
tests/               unit tests + synthetic simulator
docs/                specification and engineering docs
var/                 (gitignored) calibration, sessions, environments, fixtures, logs
```

## Headgear geometry

Fiducial coordinates and overlay skeleton are in
`config/headgear/headband_v1.yaml` (CAD-measured 15 mm spheres, F1–F5).
Update that file if the physical array changes; relative pose depends on it.

## Deployment notes

- The Pi venv is created with `--system-site-packages` so the app can use
  apt-installed `python3-picamera2` and `python3-opencv` (see
  `scripts/install_pi.sh`). More detail: [docs/deployment.md](docs/deployment.md).
- A systemd unit and Chromium kiosk launcher are in `deploy/` (kiosk uses
  `http://127.0.0.1:8000/...` and does not depend on Wi-Fi).
- All device-specific state lives in `var/`; cloning this repo plus running
  the install script is the entire deployment story for a new device.

### OR / clinic networking (ops, not app code)

Hospital LANs are often restricted. Preferred cart topology:

1. Travel router (e.g. **GL.iNet Opal / GL-SFT1200**) creates a private LAN.
2. Pi on Ethernet to that LAN; app already binds `0.0.0.0:8000`.
3. Provider / patient browsers join the router SSID (prefer 5 GHz).
4. Optional: plug router WAN into hospital/guest only when IT approves that
   one uplink — tracking never requires internet.

No application changes are required for that setup. Reserve a DHCP lease or
static IP for the Pi and bookmark `http://<pi-ip>:8000/provider` (and
`/patient`).

**Future (optional):** mDNS (`headtrack.local`) via Avahi on the Pi — a
deploy/install concern, not an in-app feature. Pi-hosted Wi-Fi AP remains a
spec fallback ([§33.13](docs/head_motion_tracker_v1_spec.md)) if a travel
router is unavailable.

## Notes for future development

- Tighten pose gates in `config/default.yaml` after camera calibration
  (bring-up values are intentionally loose for uncalibrated intrinsics).
- Docker is not required yet; the frame-source abstraction and `var/` split
  are meant to make a Pi image / container packaging straightforward later.
- Low-latency provider video (WebRTC) is a possible upgrade if MJPEG over
  Wi-Fi is too slow; keep the pose WebSocket path unchanged (spec §33.12).
- Remote / research API surface can grow from the existing REST + WebSocket
  contracts without changing the tracking engine.
