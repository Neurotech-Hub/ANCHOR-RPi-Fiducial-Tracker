"""FastAPI application factory."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ..config import ConfigStore
from ..environments import EnvironmentStore, boot_values
from ..modes import ModeManager
from ..tracking.engine import TrackingEngine
from .routes import create_api_router, create_stream_router
from .video import MjpegStreamer, OverlayOptions, render_overlay, render_threshold
from .websocket import TrackingBroadcaster

# src/anchor/web/app.py -> parents[3] is the repo root in the src layout.
WEB_ROOT = Path(__file__).resolve().parents[3] / "web"
if not WEB_ROOT.exists():  # non-editable install: fall back to CWD-relative
    WEB_ROOT = Path.cwd() / "web"


def create_app(
    engine: TrackingEngine,
    config_store: ConfigStore,
    env_store: EnvironmentStore | None = None,
    imu_engine=None,
    initial_mode: str | None = None,
) -> FastAPI:
    manager = ModeManager(
        engine,
        imu=imu_engine,
        initial=initial_mode or ("fiducial" if imu_engine is None else config_store.config.mode),
    )
    web_cfg = config_store.config.web
    if env_store is None:
        boot = boot_values(config_store.config, engine.controls.snapshot())
        env_store = EnvironmentStore(Path("var/environments"), boot)
    overlay = OverlayOptions()
    streamer = MjpegStreamer(
        engine,
        fps=web_cfg.mjpeg_fps,
        quality=web_cfg.mjpeg_quality,
        overlay=overlay,
        render=lambda gray, result: render_overlay(
            gray, result, engine.headgear, engine.calibration, overlay
        ),
    )
    # Binary mask stream (full resolution; side panel downscales via CSS).
    # Cheap to encode because the image is nearly bilevel.
    threshold_streamer = MjpegStreamer(
        engine,
        fps=min(10.0, web_cfg.mjpeg_fps),
        quality=70,
        render=lambda gray, result: render_threshold(gray, config_store.config.detector),
    )
    broadcaster = TrackingBroadcaster(manager)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        manager.start()
        await broadcaster.start()
        yield
        await broadcaster.stop()
        manager.shutdown()

    app = FastAPI(title="ANCHOR", lifespan=lifespan)
    app.include_router(create_api_router(manager, config_store, env_store, overlay))
    app.include_router(create_stream_router(streamer, threshold_streamer))

    @app.websocket("/ws/tracking")
    async def ws_tracking(websocket: WebSocket):
        await broadcaster.handle_client(websocket)

    @app.get("/")
    def index():
        return FileResponse(WEB_ROOT / "provider" / "index.html")

    @app.get("/cart")
    def cart_page():
        """Local display shell: patient view + status + exit to desktop."""
        return FileResponse(WEB_ROOT / "cart" / "index.html")

    @app.get("/provider")
    def provider_page():
        return FileResponse(WEB_ROOT / "provider" / "index.html")

    @app.get("/patient")
    def patient_page():
        return FileResponse(WEB_ROOT / "patient" / "index.html")

    app.mount("/static", StaticFiles(directory=str(WEB_ROOT)), name="static")

    return app
