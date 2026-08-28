#!/usr/bin/env bash
# Launch Chromium in kiosk mode on the local HDMI display (spec §28.4).
#
# Usage:
#   deploy/kiosk.sh provider   # provider console on this display
#   deploy/kiosk.sh patient    # patient feedback on this display

set -euo pipefail

ROLE="${1:-provider}"
URL="http://127.0.0.1:8000/${ROLE}"

if [[ "$ROLE" != "provider" && "$ROLE" != "patient" ]]; then
  echo "usage: $0 [provider|patient]" >&2
  exit 1
fi

BROWSER="$(command -v chromium-browser || command -v chromium)"
if [[ -z "$BROWSER" ]]; then
  echo "chromium not found; install with: sudo apt install chromium-browser" >&2
  exit 1
fi

exec "$BROWSER" \
  --kiosk \
  --noerrdialogs \
  --disable-infobars \
  --disable-session-crashed-bubble \
  --autoplay-policy=no-user-gesture-required \
  --check-for-update-interval=31536000 \
  "$URL"
