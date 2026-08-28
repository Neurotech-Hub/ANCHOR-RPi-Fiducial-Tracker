"""FastAPI application factory."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ..config import ConfigStore
from ..tracking.engine import TrackingEngine
from .routes import create_api_router, create_stream_router
from .video import MjpegStreamer
from .websocket import TrackingBroadcaster

# src/headtrack/web/app.py -> parents[3] is the repo root in the src layout.
WEB_ROOT = Path(__file__).resolve().parents[3] / "web"
if not WEB_ROOT.exists():  # non-editable install: fall back to CWD-relative
    WEB_ROOT = Path.cwd() / "web"


def create_app(engine: TrackingEngine, config_store: ConfigStore) -> FastAPI:
    web_cfg = config_store.config.web
    streamer = MjpegStreamer(engine, fps=web_cfg.mjpeg_fps, quality=web_cfg.mjpeg_quality)
    broadcaster = TrackingBroadcaster(engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine.start()
        await broadcaster.start()
        yield
        await broadcaster.stop()
        engine.shutdown()

    app = FastAPI(title="Head Motion Tracker", lifespan=lifespan)
    app.include_router(create_api_router(engine, config_store))
    app.include_router(create_stream_router(streamer))

    @app.websocket("/ws/tracking")
    async def ws_tracking(websocket: WebSocket):
        await broadcaster.handle_client(websocket)

    @app.get("/")
    def index():
        return FileResponse(WEB_ROOT / "provider" / "index.html")

    @app.get("/provider")
    def provider_page():
        return FileResponse(WEB_ROOT / "provider" / "index.html")

    @app.get("/patient")
    def patient_page():
        return FileResponse(WEB_ROOT / "patient" / "index.html")

    app.mount("/static", StaticFiles(directory=str(WEB_ROOT)), name="static")

    return app
