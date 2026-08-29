"""Named camera/detector environment presets (provider Save/Load).

Presets capture hand-tuned exposure, gain, and detector knobs for a specific
view/distance. A virtual ``default`` preset always restores boot values and
cannot be overwritten or deleted. User presets are YAML files under
``var/environments/``.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from .config import AppConfig

DEFAULT_ENV_ID = "default"
_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


class EnvironmentValues(BaseModel):
    """Hand-tuned values persisted in an environment preset."""

    exposure_us: int = Field(..., ge=10, le=1_000_000)
    analogue_gain: float = Field(..., ge=1.0, le=64.0)
    threshold: int = Field(..., ge=0, le=255)
    min_area_px: float = Field(..., gt=0)
    max_area_px: float = Field(..., gt=0)
    min_circularity: float = Field(..., ge=0.0, le=1.0)


def snapshot_live(config: AppConfig, controls: dict) -> EnvironmentValues:
    """Build values from the current runtime detector + camera controls."""
    exposure = controls.get("exposure_us")
    gain = controls.get("analogue_gain")
    if exposure is None or gain is None:
        raise ValueError("exposure and gain must be set before saving an environment")
    det = config.detector
    return EnvironmentValues(
        exposure_us=int(exposure),
        analogue_gain=float(gain),
        threshold=int(det.threshold),
        min_area_px=float(det.min_area_px),
        max_area_px=float(det.max_area_px),
        min_circularity=float(det.min_circularity),
    )


def boot_values(config: AppConfig, controls: dict) -> EnvironmentValues:
    """Boot/default environment from config + seeded controls."""
    exposure = controls.get("exposure_us")
    if exposure is None:
        exposure = config.camera.exposure_us
    gain = controls.get("analogue_gain")
    if gain is None:
        gain = config.camera.analogue_gain
    if exposure is None:
        exposure = 5000
    if gain is None:
        gain = 4.0
    det = config.detector
    return EnvironmentValues(
        exposure_us=int(exposure),
        analogue_gain=float(gain),
        threshold=int(det.threshold),
        min_area_px=float(det.min_area_px),
        max_area_px=float(det.max_area_px),
        min_circularity=float(det.min_circularity),
    )


def validate_env_id(env_id: str) -> str:
    if not env_id or not _NAME_RE.match(env_id):
        raise ValueError(
            "environment id must be non-empty and match [a-zA-Z0-9_-]+"
        )
    return env_id


class EnvironmentStore:
    """Disk-backed named environments plus a virtual boot ``default``."""

    def __init__(self, directory: Path, boot: EnvironmentValues):
        self._dir = Path(directory)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._boot = boot
        self._lock = threading.Lock()
        self._current = DEFAULT_ENV_ID

    @property
    def current(self) -> str:
        with self._lock:
            return self._current

    def set_current(self, env_id: str) -> None:
        with self._lock:
            self._current = env_id

    def list_environments(self) -> dict:
        items = [
            {"id": DEFAULT_ENV_ID, "label": "Default", "builtin": True},
        ]
        with self._lock:
            paths = sorted(self._dir.glob("*.yaml"))
            current = self._current
        for path in paths:
            env_id = path.stem
            if env_id == DEFAULT_ENV_ID:
                continue
            items.append({"id": env_id, "label": env_id, "builtin": False})
        return {"current": current, "environments": items}

    def get(self, env_id: str) -> EnvironmentValues:
        env_id = validate_env_id(env_id)
        if env_id == DEFAULT_ENV_ID:
            return self._boot.model_copy()
        path = self._path(env_id)
        if not path.exists():
            raise KeyError(f"environment '{env_id}' not found")
        data = yaml.safe_load(path.read_text()) or {}
        return EnvironmentValues(**data)

    def save(self, env_id: str, values: EnvironmentValues) -> EnvironmentValues:
        env_id = validate_env_id(env_id)
        if env_id == DEFAULT_ENV_ID:
            raise PermissionError("cannot overwrite the builtin default environment")
        path = self._path(env_id)
        path.write_text(yaml.safe_dump(values.model_dump(), sort_keys=False))
        with self._lock:
            self._current = env_id
        return values

    def delete(self, env_id: str) -> None:
        env_id = validate_env_id(env_id)
        if env_id == DEFAULT_ENV_ID:
            raise PermissionError("cannot delete the builtin default environment")
        path = self._path(env_id)
        if not path.exists():
            raise KeyError(f"environment '{env_id}' not found")
        path.unlink()
        with self._lock:
            if self._current == env_id:
                self._current = DEFAULT_ENV_ID

    def _path(self, env_id: str) -> Path:
        return self._dir / f"{env_id}.yaml"
