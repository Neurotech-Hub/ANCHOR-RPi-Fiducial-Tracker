#!/usr/bin/env bash
# Launch Chromium in kiosk mode on the local display (patient cart shell).
#
# Usage:
#   deploy/kiosk.sh         # /cart (patient + status + exit)
#   deploy/kiosk.sh cart

set -euo pipefail

ROLE="${1:-cart}"
case "$ROLE" in
  cart) URL="http://127.0.0.1:8000/cart" ;;
  *)
    echo "usage: $0 [cart]" >&2
    exit 1
    ;;
esac

BROWSER="$(command -v chromium-browser || command -v chromium || true)"
if [[ -z "$BROWSER" ]]; then
  echo "chromium not found; install with: sudo apt install chromium-browser" >&2
  exit 1
fi

# Wait for the local app (systemd may still be starting after login).
for _ in $(seq 1 60); do
  if curl -sf "http://127.0.0.1:8000/api/status" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

PROFILE="${XDG_CACHE_HOME:-$HOME/.cache}/anchor-kiosk-${ROLE}"
mkdir -p "$PROFILE"

SCALE_ARGS=()
if [[ -n "${ANCHOR_KIOSK_SCALE:-}" ]]; then
  SCALE_ARGS=(--force-device-scale-factor="$ANCHOR_KIOSK_SCALE")
fi

exec "$BROWSER" \
  --kiosk \
  --noerrdialogs \
  --disable-infobars \
  --disable-session-crashed-bubble \
  --password-store=basic \
  --autoplay-policy=no-user-gesture-required \
  --check-for-update-interval=31536000 \
  --user-data-dir="$PROFILE" \
  "${SCALE_ARGS[@]}" \
  "$URL"
