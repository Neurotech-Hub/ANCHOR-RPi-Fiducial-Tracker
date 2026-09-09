"""HTTP API routes (spec §22). Measurement logic lives in the engine/service
classes; handlers only translate between HTTP and engine calls."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..camera.diagnostics import measure_capture
from ..camera.fixtures import DEFAULT_SOURCE_ID, list_fixtures
from ..config import ConfigStore
from ..environments import (
    EnvironmentStore,
    EnvironmentValues,
    snapshot_live,
    validate_env_id,
)
from ..modes import ModeManager
from ..vision.marker_stats import compute_marker_stats
from .video import OverlayOptions


class CameraControlsRequest(BaseModel):
    exposure_us: int | None = None
    analogue_gain: float | None = None


class ModeRequest(BaseModel):
    mode: str


class IMUConnectRequest(BaseModel):
    address: str
    name: str | None = None


class CameraSourceRequest(BaseModel):
    """Select the live synthetic feed (`default`) or a fixtures/<id> set."""

    id: str = DEFAULT_SOURCE_ID


class OverlayProviderRequest(BaseModel):
    skeleton: bool | None = None
    numbers: bool | None = None
    statistics: bool | None = None
    trail: bool | None = None


class OverlayPatientRequest(BaseModel):
    trail: bool | None = None
    ring_labels: bool | None = None
    timeseries: bool | None = None


class OverlayRequest(BaseModel):
    provider: OverlayProviderRequest | None = None
    patient: OverlayPatientRequest | None = None


def _require_cart_local(request: Request) -> None:
    """Cart power/exit controls are only for the Pi's own display."""
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "cart controls are only allowed from the local display")


def create_api_router(
    manager: ModeManager,
    config_store: ConfigStore,
    env_store: EnvironmentStore | None = None,
    overlay: OverlayOptions | None = None,
) -> APIRouter:
    router = APIRouter()
    # Camera / marker / environment endpoints always target the fiducial
    # engine; session endpoints target whichever engine is active.
    engine = manager.fiducial
    if overlay is None:
        overlay = OverlayOptions()
    if env_store is None:
        # Tests / callers that omit the store still get a usable default dir.
        from ..environments import boot_values

        boot = boot_values(config_store.config, engine.controls.snapshot())
        env_store = EnvironmentStore(Path("var/environments"), boot)

    # -- status / config -----------------------------------------------------

    @router.get("/api/status")
    def get_status() -> dict:
        return manager.status()

    @router.post("/api/cart/exit")
    def cart_exit(request: Request) -> dict:
        """Stop the local kiosk Chromium so the Pi desktop is usable again.

        Restricted to loopback — LAN clients must not be able to kill the display.
        """
        _require_cart_local(request)
        # Match deploy/kiosk.sh --user-data-dir=.../anchor-kiosk-cart
        subprocess.Popen(
            ["pkill", "-f", "anchor-kiosk-cart"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return {"ok": True}

    @router.post("/api/cart/shutdown")
    def cart_shutdown(request: Request) -> dict:
        """Power off the Pi (local cart display only).

        Requires passwordless sudo for /sbin/shutdown (see scripts/install_pi.sh).
        """
        _require_cart_local(request)
        cmd = None
        for shutdown_bin in ("/sbin/shutdown", "/usr/sbin/shutdown"):
            if Path(shutdown_bin).is_file():
                cmd = ["/usr/bin/sudo", "-n", shutdown_bin, "-h", "now"]
                break
        if cmd is None:
            for poweroff_bin in ("/sbin/poweroff", "/usr/sbin/poweroff"):
                if Path(poweroff_bin).is_file():
                    cmd = ["/usr/bin/sudo", "-n", poweroff_bin]
                    break
        if cmd is None:
            raise HTTPException(500, "shutdown binary not found")
        try:
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as e:
            raise HTTPException(500, f"failed to start shutdown: {e}") from e
        return {"ok": True}

    @router.get("/api/config")
    def get_config() -> dict:
        return config_store.config.model_dump(exclude={"source_path"})

    @router.put("/api/config")
    async def put_config(request: Request) -> dict:
        try:
            partial = await request.json()
        except json.JSONDecodeError as e:
            raise HTTPException(400, f"malformed JSON: {e}") from e
        if not isinstance(partial, dict):
            raise HTTPException(400, "config update must be a JSON object")
        try:
            cfg = config_store.update(partial)
        except (ValueError, TypeError) as e:
            raise HTTPException(400, str(e)) from e
        manager.config_changed(list(partial.keys()))
        return cfg.model_dump(exclude={"source_path"})

    @router.get("/api/overlay")
    def get_overlay() -> dict:
        return overlay.as_dict()

    @router.put("/api/overlay")
    def put_overlay(body: OverlayRequest) -> dict:
        return overlay.update(
            provider=None if body.provider is None else body.provider.model_dump(exclude_none=True),
            patient=None if body.patient is None else body.patient.model_dump(exclude_none=True),
        )

    # -- environments ---------------------------------------------------------

    def _apply_environment(values: EnvironmentValues) -> dict:
        cfg = config_store.update(
            {
                "detector": {
                    "threshold": values.threshold,
                    "min_area_px": values.min_area_px,
                    "max_area_px": values.max_area_px,
                    "min_circularity": values.min_circularity,
                }
            }
        )
        manager.config_changed(["detector"])
        controls = engine.set_camera_controls(values.exposure_us, values.analogue_gain)
        return {
            "detector": cfg.detector.model_dump(),
            "controls": controls,
        }

    @router.get("/api/environments")
    def list_environments() -> dict:
        return env_store.list_environments()

    @router.get("/api/environments/{env_id}")
    def get_environment(env_id: str) -> dict:
        try:
            validate_env_id(env_id)
            values = env_store.get(env_id)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        return {"id": env_id, **values.model_dump()}

    @router.put("/api/environments/{env_id}")
    def save_environment(env_id: str) -> dict:
        """Snapshot current hand-tuned detector + camera controls to disk."""
        try:
            validate_env_id(env_id)
            values = snapshot_live(config_store.config, engine.controls.snapshot())
            saved = env_store.save(env_id, values)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except PermissionError as e:
            raise HTTPException(403, str(e)) from e
        return {"id": env_id, **saved.model_dump(), "current": env_store.current}

    @router.post("/api/environments/{env_id}/apply")
    def apply_environment(env_id: str) -> dict:
        try:
            validate_env_id(env_id)
            values = env_store.get(env_id)
            applied = _apply_environment(values)
            env_store.set_current(env_id)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        except PermissionError as e:
            raise HTTPException(409, str(e)) from e
        return {"id": env_id, "current": env_store.current, **applied}

    @router.delete("/api/environments/{env_id}")
    def delete_environment(env_id: str) -> dict:
        try:
            validate_env_id(env_id)
            env_store.delete(env_id)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except PermissionError as e:
            raise HTTPException(403, str(e)) from e
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        return env_store.list_environments()

    # -- camera ---------------------------------------------------------------

    @router.get("/api/camera/status")
    def camera_status() -> dict:
        return {"camera": engine.source.get_status(), "controls": engine.controls.snapshot()}

    @router.put("/api/camera/controls")
    def camera_controls(body: CameraControlsRequest) -> dict:
        try:
            return engine.set_camera_controls(body.exposure_us, body.analogue_gain)
        except PermissionError as e:
            raise HTTPException(409, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @router.get("/api/camera/fixtures")
    def camera_fixtures() -> dict:
        """List selectable simulator feeds: default synthetic + on-disk sets."""
        cam = engine.source.get_status()
        selectable = cam.get("type") in ("synthetic", "file")
        options = [
            {
                "id": DEFAULT_SOURCE_ID,
                "label": "Default (live synthetic)",
                "description": "Procedural sinusoidal marker motion (current simulator behavior)",
            }
        ]
        options.extend(list_fixtures())
        return {
            "current": engine.current_source_id(),
            "selectable": selectable,
            "options": options,
        }

    @router.post("/api/camera/source")
    def camera_source(body: CameraSourceRequest) -> dict:
        try:
            return engine.set_frame_source(body.id)
        except PermissionError as e:
            raise HTTPException(409, str(e)) from e
        except KeyError as e:
            raise HTTPException(404, e.args[0] if e.args else "unknown fixture") from e
        except (ValueError, RuntimeError) as e:
            raise HTTPException(400, str(e)) from e

    # -- markers ----------------------------------------------------------------

    @router.get("/api/markers")
    def get_markers() -> dict:
        status = engine.status()
        _, result = engine.latest()
        return {
            "headgear": status["headgear"],
            "markers": status["markers"],
            "acquisition": status["acquisition"],
            "marker_stats": compute_marker_stats(result.observations),
            "candidates": [
                {
                    "u": round(c.u, 2),
                    "v": round(c.v, 2),
                    "area_px": c.area_px,
                    "equiv_diameter_px": round(c.equiv_diameter_px, 2),
                    "circularity": round(c.circularity, 3),
                }
                for c in result.candidates
            ],
            "observations": {
                str(m): {"u": round(o.u, 2), "v": round(o.v, 2)} for m, o in result.observations.items()
            },
        }

    @router.post("/api/markers/redetect")
    def redetect_markers() -> dict:
        """Drop the current constellation lock and re-run the global search."""
        try:
            engine.redetect()
        except PermissionError as e:
            raise HTTPException(409, str(e)) from e
        return {"ok": True, "state": engine.status()["state"]}

    # -- tracking mode ----------------------------------------------------------

    @router.get("/api/mode")
    def get_mode() -> dict:
        return {"mode": manager.mode, "available": manager.available_modes}

    @router.put("/api/mode")
    def put_mode(body: ModeRequest) -> dict:
        try:
            status = manager.switch(body.mode)
        except KeyError as e:
            raise HTTPException(400, e.args[0] if e.args else "unknown mode") from e
        return {"mode": manager.mode, "available": manager.available_modes,
                "state": status["state"]}

    # -- IMU device (BLE) -------------------------------------------------------

    def _imu_engine():
        imu = manager.imu
        if imu is None:
            raise HTTPException(503, "IMU mode is not available")
        return imu

    @router.get("/api/imu/scan")
    def imu_scan(timeout_s: float | None = None) -> dict:
        imu = _imu_engine()
        try:
            devices = imu.scan(timeout_s)
        except RuntimeError as e:
            raise HTTPException(409, str(e)) from e
        except Exception as e:  # BLE stack errors surface as 502
            raise HTTPException(502, f"scan failed: {e}") from e
        return {"devices": devices}

    @router.post("/api/imu/connect")
    def imu_connect(body: IMUConnectRequest) -> dict:
        imu = _imu_engine()
        try:
            return imu.connect_device(body.address, body.name)
        except RuntimeError as e:
            raise HTTPException(409, str(e)) from e

    @router.post("/api/imu/disconnect")
    def imu_disconnect() -> dict:
        return _imu_engine().disconnect_device()

    @router.get("/api/imu/status")
    def imu_status() -> dict:
        """BLE device status (connection, rate, sample freshness)."""
        return _imu_engine().status()["imu"]

    # -- tracking session -----------------------------------------------------

    @router.post("/api/tracking/prepare")
    def tracking_prepare() -> dict:
        manager.active.prepare()
        return {"state": manager.status()["state"]}

    @router.post("/api/tracking/start")
    def tracking_start() -> dict:
        try:
            session_id = manager.active.start_tracking()
        except PermissionError as e:
            raise HTTPException(409, str(e)) from e
        return {"session_id": session_id, "state": manager.status()["state"]}

    @router.post("/api/tracking/stop")
    def tracking_stop() -> dict:
        try:
            manager.active.stop_tracking()
        except PermissionError as e:
            raise HTTPException(409, str(e)) from e
        return {"state": manager.status()["state"]}

    @router.post("/api/tracking/rezero")
    def tracking_rezero() -> dict:
        try:
            manager.active.rezero()
        except PermissionError as e:
            raise HTTPException(409, str(e)) from e
        return {"state": manager.status()["state"]}

    @router.post("/api/tracking/reset")
    def tracking_reset() -> dict:
        manager.active.reset()
        return {"state": manager.status()["state"]}

    # -- sessions ---------------------------------------------------------------

    def _sessions_dir() -> Path:
        return Path(config_store.config.logging.directory)

    @router.get("/api/sessions")
    def list_sessions() -> list[dict]:
        base = _sessions_dir()
        if not base.exists():
            return []
        sessions = []
        for d in sorted(base.iterdir(), reverse=True):
            meta_path = d / "metadata.json"
            if meta_path.exists():
                try:
                    meta = json.loads(meta_path.read_text())
                except json.JSONDecodeError:
                    continue
                sessions.append(
                    {
                        "session_id": meta.get("session_id", d.name),
                        "start_utc": meta.get("start_utc"),
                        "end_utc": meta.get("end_utc"),
                        "rows_logged": meta.get("rows_logged"),
                    }
                )
        return sessions

    @router.get("/api/sessions/{session_id}")
    def get_session(session_id: str) -> dict:
        # Session ids are generated internally; reject any path-like input.
        if "/" in session_id or "\\" in session_id or ".." in session_id:
            raise HTTPException(400, "invalid session id")
        meta_path = _sessions_dir() / session_id / "metadata.json"
        if not meta_path.exists():
            raise HTTPException(404, "session not found")
        return json.loads(meta_path.read_text())

    # -- diagnostics ---------------------------------------------------------

    @router.get("/api/camera/measure")
    def camera_measure(frames: int = 30) -> dict:
        """Measure actual capture rate (steals frames from the engine briefly;
        intended for SETUP, not active tracking)."""
        if engine.status()["state"] in ("BASELINING", "TRACKING_GOOD", "TRACKING_DEGRADED"):
            raise HTTPException(409, "not available during active tracking")
        return measure_capture(engine.source, min(max(frames, 5), 120))

    return router


def create_stream_router(streamer, threshold_streamer=None) -> APIRouter:
    router = APIRouter()

    @router.get("/stream/provider.mjpg")
    async def provider_stream():
        return StreamingResponse(
            streamer.stream(), media_type="multipart/x-mixed-replace; boundary=frame"
        )

    if threshold_streamer is not None:

        @router.get("/stream/threshold.mjpg")
        async def threshold_stream():
            return StreamingResponse(
                threshold_streamer.stream(),
                media_type="multipart/x-mixed-replace; boundary=frame",
            )

    return router
