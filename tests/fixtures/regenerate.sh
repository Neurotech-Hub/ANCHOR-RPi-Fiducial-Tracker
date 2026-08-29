#!/usr/bin/env bash
# Regenerate the standard fixture image sets into this directory.
# Run from anywhere; prefers the repo .venv if present.
#
#   bash tests/fixtures/regenerate.sh
#
set -euo pipefail

FIX_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$FIX_DIR/../.." && pwd)"
GEN_PY="$ROOT/tools/framegen/generate_frames.py"
FRAMES=60

if [[ -x "$ROOT/.venv/bin/python" ]]; then
  PYTHON="$ROOT/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON=python3
else
  echo "error: need python3 (or $ROOT/.venv)" >&2
  exit 1
fi

if [[ ! -f "$GEN_PY" ]]; then
  echo "error: generator not found at $GEN_PY" >&2
  exit 1
fi

GEN=("$PYTHON" "$GEN_PY")

gen_set() {
  local name="$1"; shift
  local dest="$FIX_DIR/$name"
  rm -rf "$dest"
  echo "==> $name"
  "${GEN[@]}" --out "$dest" --frames "$FRAMES" "$@"
}

cd "$ROOT"

gen_set set_v1_smooth --seed 42 --verify

gen_set set_v1_fast --seed 43 \
  --speed 3.0 --rot-amp-deg 10 --verify

gen_set set_v1_wide --seed 44 \
  --trans-amp-mm 80 --rot-amp-deg 18 --speed 1.2 --verify

gen_set set_v1_clutter --seed 45 \
  --bg-max-gray 210 --noise-sigma 6 --verify

gen_set set_v1_near --seed 46 \
  --camera-distance-mm 400 --trans-amp-mm 30 --verify

gen_set set_v1_degraded --seed 47 \
  --marker-ellipticity 1.1 --marker-intensity-jitter 3 \
  --noise-sigma 4 --bg-max-gray 195 --verify

echo
echo "Done. Sets in $FIX_DIR:"
ls -1 "$FIX_DIR"
