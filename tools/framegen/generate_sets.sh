#!/usr/bin/env bash
# Compatibility wrapper — canonical script lives next to the fixtures.
exec bash "$(cd "$(dirname "$0")/../.." && pwd)/tests/fixtures/regenerate.sh" "$@"
