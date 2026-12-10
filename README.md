# ANCHOR — Head Motion Tracker

Research prototype that tracks small head movements using five retroreflective
fiducial spheres on a rigid headband, imaged by an IR CSI camera on a
Raspberry Pi 5.

**This is a research prototype. It is not a validated clinical
motion-monitoring device.**

**Utilities (GitHub Pages):**
[https://neurotech-hub.github.io/ANCHOR-RPi-Fiducial-Tracker/utilities/](https://neurotech-hub.github.io/ANCHOR-RPi-Fiducial-Tracker/utilities/)
— browser tools for the IR ring (geometry / sweet-spot model, session CSV
viewer). Source lives under [`docs/utilities/`](docs/utilities/).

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
- Alternative **IMU mode**: Movesense HR2 accelerometer + gyro over BLE
  (provider Fiducial | IMU tabs), rotation-only tracking in degrees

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
sudo scripts/install_pi.sh       # apt + venv + mDNS + boot service + desktop icons
.venv/bin/python scripts/camera_diagnostics.py   # verify camera modes
# App starts via systemd (anchor); or run manually:
.venv/bin/anchor --config config/default.yaml
```

After install: `http://anchor.local:8000/provider` (LAN). On the Pi TFT, login
autostart (or the **ANCHOR** desktop icon) opens the patient cart shell
(`/cart`: status bar + exit). Re-running the installer is safe (idempotent).
If no CSI camera is detected, the app still starts in **simulator-only** mode
(live synthetic + fixtures on the provider page).

On a small panel, optional Chromium scale: `ANCHOR_KIOSK_SCALE=0.7 deploy/kiosk.sh cart`.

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

- **Frame sources** (`src/anchor/camera/`): `picamera2`, `synthetic`, or
  `file` / fixture sets. Same engine on Pi and laptop.
- **Vision** (`src/anchor/vision/`): blob detector (with reject reasons for
  tuning), constellation P3P search for zero-click marker lock, velocity-
  adaptive association, PnP with outlier rejection, One Euro filters, motion
  metrics.
- **Tracking** (`src/anchor/tracking/`): explicit state machine
  (`SETUP` → `READY` → `BASELINING` → `TRACKING_*` / `LOST`). Global
  constellation re-search on loss; no manual marker assignment.
- **Web** (`src/anchor/web/` + `web/`): provider console (detector /
  environments / wireframe overlay / charts) and patient canvas feedback.
- **Config**: `config/default.yaml` plus runtime sections via
  `PUT /api/config`. Named environment presets live under
  `var/environments/` (gitignored).

## Versioning

One master app version for the package, provider UI, patient UI, and session
metadata:

- Source of truth: `src/anchor/__init__.py` → `__version__`
- Packaging reads the same attribute (`pyproject.toml`)
- Exposed as `version` on `GET /api/status`
- Footers render `vX.Y Neurotech Hub` (shared `web/shared/common.js`)

Bump `__version__` when releasing; provider and patient stay in lockstep
automatically.

## Repository layout

```
src/anchor/       application package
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
docs/                GitHub Pages site; docs/utilities/ is the browser tools hub
var/                 (gitignored) calibration, sessions, environments, fixtures, logs
```

## Utilities (GitHub Pages)

Live hub:
[https://neurotech-hub.github.io/ANCHOR-RPi-Fiducial-Tracker/utilities/](https://neurotech-hub.github.io/ANCHOR-RPi-Fiducial-Tracker/utilities/)

| Tool | What it does |
| --- | --- |
| [Ring geometry model](https://neurotech-hub.github.io/ANCHOR-RPi-Fiducial-Tracker/utilities/ring-model/) | Physical model of the six-LED IR ring + head-worn photodiode: beam views, amplitude and resolution vs distance, LED part comparison (VSMY2853G / TSHG6200), sweet-spot search |
| [IR session](https://neurotech-hub.github.io/ANCHOR-RPi-Fiducial-Tracker/utilities/ir-session/) | Skeleton for opening a detector CSV (`millis,F1..F6`) in the browser |

Source: [`docs/utilities/`](docs/utilities/). Site root (`docs/index.html`) redirects to `/utilities/`.

Local preview (ES modules need a server, not `file://`):

```bash
python3 -m http.server 8000 --directory docs
# http://127.0.0.1:8000/utilities/
```

Publish: GitHub **Settings → Pages** → Source: Deploy from a branch → Branch
`main` / folder `/docs`.

## IMU mode (Movesense HR2)

An alternative tracking mode using a Movesense sensor's accelerometer + gyro
streamed over BLE — no camera, no fiducials. Select it with the
**Fiducial | IMU** tabs in the provider header (or `PUT /api/mode`);
switching stops any active session and swaps the pipeline at runtime.

- **Requirements:** Movesense sensor with stock firmware ≥ 2.3 (built-in
  [GATT SensorData Protocol](https://www.movesense.com/docs/esw/gatt_sensordata_protocol/)).
  BLE via `bleak` works on macOS (CoreBluetooth) and Raspberry Pi (BlueZ).
- **Pipeline:** subscribe `/Meas/IMU6/<rate>` → complementary-filter fusion
  (gyro integration + gravity correction) → relative roll/pitch/yaw vs a
  baseline captured while the head is still (also estimates gyro bias) →
  One Euro filtering → degree-based patient feedback and charts.
- **Output is rotation-only, in degrees.** There is no translation and no
  metric position — double-integrated accelerometer position drifts within
  seconds and is not attempted.
- **Yaw drift:** without a magnetometer, yaw (rotation about gravity) is
  gyro-integrated relative to the baseline and drifts slowly. RE-ZERO
  recaptures the baseline; an optional `imu.fusion.yaw_decay_s` leak can pull
  yaw back toward zero (disabled by default — it also decays real yaw).
- **Config:** `imu:` section in `config/default.yaml` (device, sample rate,
  baseline gates, fusion constants, and degree-based `imu.feedback` display
  scaling used by the patient page in IMU mode).
- Sessions log an IMU CSV schema (`sample_id`, raw/filtered angles, effective
  rotation, angular velocity, patient x/y in degrees) and record
  `tracking_mode: imu` in `metadata.json`.

Default patient mapping assumes a **left-temple** mount (sensor on the
left, pointing away from the scalp): pitch = head turn (screen X), roll =
nod (screen Y). A forehead mount would instead use `x_source: yaw` and
`y_source: pitch`. `imu.feedback.invert_x` / `invert_y` flip a mapped axis.

## Headgear geometry

Fiducial coordinates and overlay skeleton are in
`config/headgear/headband_v1.yaml` (CAD-measured 15 mm spheres, F1–F5).
Update that file if the physical array changes; relative pose depends on it.

## Deployment notes

- The Pi venv is created with `--system-site-packages` so the app can use
  apt-installed `python3-picamera2` and `python3-opencv` (see
  `scripts/install_pi.sh`).
- `scripts/install_pi.sh` also enables `anchor.service` on boot, sets
  mDNS hostname `anchor` (`http://anchor.local:8000/...`), and installs the
  **ANCHOR** desktop + login-autostart kiosk (`deploy/kiosk.sh` → `/cart`).
- All device-specific state lives in `var/`; cloning this repo plus running
  the install script is the entire deployment story for a new device.

### OR / clinic networking (ops, not app code)

Hospital LANs are often restricted. Preferred cart topology:

1. Travel router (e.g. **GL.iNet Opal / GL-SFT1200**) creates a private LAN.
2. Pi on Ethernet to that LAN; app already binds `0.0.0.0:8000`.
3. Provider / patient browsers join the router SSID (prefer 5 GHz).
4. Optional: plug router WAN into hospital/guest only when IT approves that
   one uplink — tracking never requires internet.

No application changes are required for that setup. Prefer
`http://anchor.local:8000/provider` (and `/patient`) after install; if mDNS
is blocked on the upstream network, reserve a DHCP lease or static IP and
bookmark `http://<pi-ip>:8000/...`. Pi-hosted Wi-Fi AP remains a possible
fallback if a travel router is unavailable.

## Notes for future development

- Tighten pose gates in `config/default.yaml` after camera calibration
  (bring-up values are intentionally loose for uncalibrated intrinsics).
- Docker is not required yet; the frame-source abstraction and `var/` split
  are meant to make a Pi image / container packaging straightforward later.
- Low-latency provider video (WebRTC) is a possible upgrade if MJPEG over
  Wi-Fi is too slow; keep the pose WebSocket path unchanged (spec §33.12).
- Remote / research API surface can grow from the existing REST + WebSocket
  contracts without changing the tracking engine.
