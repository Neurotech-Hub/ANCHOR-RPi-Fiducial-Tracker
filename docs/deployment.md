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
- copies an **ANCHOR** desktop shortcut and login autostart that launch
  `deploy/kiosk.sh cart` (patient shell with status + exit)
- allows passwordless `shutdown`/`poweroff` for the cart power button
  (localhost `POST /api/cart/shutdown` only)
- points Chromium at `--password-store=basic` and hides gnome-keyring
  autostart entries so autologin carts are not blocked by a keyring prompt
- if a MATE polkit autostart agent is present (common with goodtft images),
  hides it under `~/.config/autostart/` once; only then suggests a reboot

Then:

1. `.venv/bin/python scripts/camera_diagnostics.py` — confirm the camera is
   detected and the configured mode runs at the target FPS.
2. Calibrate: see [calibration.md](calibration.md).
3. On the Pi display, use the **ANCHOR** icon (or wait for login autostart).
   From another device open `http://anchor.local:8000/provider`.

If no CSI camera is found at startup, `anchor.service` stays up in
simulator-only mode (synthetic + fixtures). Check with
`journalctl -u anchor -b` for `no camera detected; starting simulator-only`.

## Local display (cart / kiosk)

```bash
deploy/kiosk.sh cart       # patient view + status + exit (×)
# optional on small TFTs:
ANCHOR_KIOSK_SCALE=0.7 deploy/kiosk.sh cart
```

The script waits for `http://127.0.0.1:8000/api/status`, then launches Chromium
`--kiosk`. The cart bar **×** calls `POST /api/cart/exit` (localhost only) to
stop Chromium so the desktop is usable again; relaunch with the ANCHOR icon.
Login autostart: `~/.config/autostart/anchor.desktop`.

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
