#!/usr/bin/env bash
# Raspberry Pi 5 installation (spec §28).
#
# - Installs the modern camera stack (Picamera2/libcamera) and OpenCV via apt.
# - Creates a venv with --system-site-packages so the app can use the
#   apt-installed picamera2/opencv.
# - Installs the application in editable mode.
#
# Run from the repository root:  sudo scripts/install_pi.sh

set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo: sudo scripts/install_pi.sh" >&2
  exit 1
fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The user who invoked sudo owns the venv and runtime files.
RUN_USER="${SUDO_USER:-pi}"

echo "==> Installing system packages"
apt-get update
apt-get install -y \
  python3-venv \
  python3-pip \
  python3-picamera2 \
  python3-opencv \
  python3-numpy \
  git

echo "==> Creating virtual environment (system-site-packages for picamera2/opencv)"
cd "$REPO_DIR"
if [[ ! -d .venv ]]; then
  sudo -u "$RUN_USER" python3 -m venv --system-site-packages .venv
fi

echo "==> Installing application"
sudo -u "$RUN_USER" .venv/bin/pip install --upgrade pip
sudo -u "$RUN_USER" .venv/bin/pip install -e .

echo "==> Creating runtime directories"
sudo -u "$RUN_USER" mkdir -p var/calibration var/sessions var/logs

echo
echo "Install complete. Next steps:"
echo "  1. Verify the camera:   .venv/bin/python scripts/camera_diagnostics.py"
echo "  2. Calibrate:           .venv/bin/python scripts/calibrate_camera.py --help"
echo "  3. Run the app:         .venv/bin/headtrack --config config/default.yaml"
echo "  4. Optional service:    see deploy/headtrack.service"
