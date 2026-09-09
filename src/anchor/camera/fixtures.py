"""Discover on-disk framegen fixture sets under tests/fixtures/."""

from __future__ import annotations

import json
import re
from pathlib import Path

# Fixture directory ids must be simple names (no path traversal).
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

DEFAULT_SOURCE_ID = "default"
DEFAULT_FIXTURES_DIR = Path("tests/fixtures")


def fixtures_root(base: Path | None = None) -> Path:
    return Path(base) if base is not None else DEFAULT_FIXTURES_DIR


def is_safe_fixture_id(fixture_id: str) -> bool:
    return bool(_SAFE_ID.match(fixture_id)) and fixture_id != DEFAULT_SOURCE_ID


def list_fixtures(base: Path | None = None) -> list[dict]:
    """Return metadata for each subdirectory that contains frame_*.png."""
    root = fixtures_root(base)
    if not root.is_dir():
        return []
    out: list[dict] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or not is_safe_fixture_id(child.name):
            continue
        frames = sorted(child.glob("frame_*.png"))
        if not frames:
            continue
        entry: dict = {
            "id": child.name,
            "label": child.name,
            "path": str(child),
            "frame_count": len(frames),
            "pattern": str(child / "frame_*.png"),
        }
        manifest_path = child / "manifest.json"
        if manifest_path.is_file():
            try:
                meta = json.loads(manifest_path.read_text())
            except json.JSONDecodeError:
                meta = {}
            if isinstance(meta, dict):
                desc = meta.get("description")
                if desc:
                    entry["description"] = desc
                if meta.get("frame_count") is not None:
                    entry["frame_count"] = int(meta["frame_count"])
                res = meta.get("resolution")
                if res:
                    entry["resolution"] = res
                if meta.get("seed") is not None:
                    entry["seed"] = meta["seed"]
        out.append(entry)
    return out


def resolve_fixture(fixture_id: str, base: Path | None = None) -> dict:
    """Look up a fixture by id or raise KeyError / ValueError."""
    if not is_safe_fixture_id(fixture_id):
        raise ValueError(f"invalid fixture id '{fixture_id}'")
    for entry in list_fixtures(base):
        if entry["id"] == fixture_id:
            return entry
    raise KeyError(fixture_id)
