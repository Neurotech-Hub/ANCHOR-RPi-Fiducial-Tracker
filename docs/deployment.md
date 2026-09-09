# Deployment (Raspberry Pi 5)

## Fresh device

```bash
git clone <repo-url> ANCHOR
cd ANCHOR
sudo scripts/install_pi.sh
```

Safe to re-run: packages, venv, mDNS, systemd, desktop shortcuts, and the
optional MATE/goodtft polkit workaround are applied idempotently.

The install script:

- installs `python3-picamera2` / `python3-opencv` / `avahi-daemon` via apt
- creates `.venv` with `--system-site-packages` (Pi camera stack, spec §28.2)
- installs the app with `pip install -e .`
- sets hostname **`anchor`** so LAN clients can use `http://anchor.local:8000/...`
- installs and enables `anchor.service` (starts the app on boot)
- copies cart/provider/patient kiosk shortcuts to `~/Desktop/` and enables
  login autostart of the cart shell (`deploy/kiosk.sh cart` → `/cart`)
- if a MATE polkit autostart agent is present (common with goodtft images),
  hides it under `~/.config/autostart/` once; only then suggests a reboot

Then:

1. `.venv/bin/python scripts/camera_diagnostics.py` — confirm the camera is
   detected and the configured mode runs at the target FPS.
2. Calibrate: see [calibration.md](calibration.md).
3. On the Pi display, use **ANCHOR Cart** (or wait for login autostart) for
   the `/cart` shell. From another device on the LAN open
   `http://anchor.local:8000/provider` (desktop shortcuts also open provider
   or patient alone in kiosk).

If no CSI camera is found at startup, `anchor.service` stays up in
simulator-only mode (synthetic + fixtures). Check with
`journalctl -u anchor -b` for `no camera detected; starting simulator-only`.

## Local display (cart / kiosk)

```bash
deploy/kiosk.sh cart       # default: shell with Provider | Patient + status
deploy/kiosk.sh provider   # provider only
deploy/kiosk.sh patient    # patient only
# optional on small TFTs:
ANCHOR_KIOSK_SCALE=0.7 deploy/kiosk.sh cart
```

The script waits for `http://127.0.0.1:8000/api/status`, then launches Chromium
`--kiosk`. Login autostart is installed as
`~/.config/autostart/anchor-cart.desktop`.

## systemd service

Managed by `scripts/install_pi.sh`. Manual fallback (adjust paths/user):

```bash
sudo cp deploy/anchor.service /etc/systemd/system/
# edit User/WorkingDirectory/ExecStart if the repo is not /home/pi/ANCHOR
sudo systemctl daemon-reload
sudo systemctl enable --now anchor
journalctl -u anchor -f
```

## Portability notes

- Everything device-specific (calibration, sessions, logs) lives in the
  gitignored `var/` directory; the git-tracked tree is identical across
  devices.
- Headgear geometry (`config/headgear/`) defines measurement scale and is
  git-tracked deliberately.
- The frame-source abstraction (`camera.source` in config) means the same
  codebase runs with `picamera2` on devices and `synthetic` on development
  machines — a future Docker image only needs to wrap `install_pi.sh`'s
  apt + venv steps.
