# Deployment (Raspberry Pi 5)

## Fresh device

```bash
git clone <repo-url> ANCHOR
cd ANCHOR
sudo scripts/install_pi.sh
```

The install script installs `python3-picamera2` / `python3-opencv` via apt
and creates `.venv` with `--system-site-packages` so the app uses the
Raspberry Pi OS camera stack (spec §28.2). All application Python
dependencies install with `pip install -e .`.

Then:

1. `.venv/bin/python scripts/camera_diagnostics.py` — confirm the camera is
   detected and the configured mode runs at the target FPS.
2. Calibrate: see [calibration.md](calibration.md).
3. Run: `.venv/bin/headtrack --config config/default.yaml` and open
   `http://<pi-address>:8000/provider`.

## systemd service

```bash
sudo cp deploy/headtrack.service /etc/systemd/system/
# edit User/WorkingDirectory/ExecStart paths if the repo is not /home/pi/ANCHOR
sudo systemctl daemon-reload
sudo systemctl enable --now headtrack
journalctl -u headtrack -f
```

## Kiosk mode (local HDMI)

```bash
deploy/kiosk.sh provider    # or: deploy/kiosk.sh patient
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
