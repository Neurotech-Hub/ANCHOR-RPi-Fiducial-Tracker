"""Camera diagnostics (spec §7.2).

Reports detected camera model, available sensor modes, selected mode, and
measured capture statistics. Used by scripts/camera_diagnostics.py and the
/api/camera/status endpoint.
"""

from __future__ import annotations

import time

from .capture import FrameSource


def picamera2_hardware_report() -> dict:  # pragma: no cover - hardware path
    """Query the camera hardware directly (Raspberry Pi only)."""
    try:
        from picamera2 import Picamera2  # noqa: PLC0415
    except ImportError:
        return {"error": "picamera2 not installed (Raspberry Pi only)"}

    infos = Picamera2.global_camera_info()
    if not infos:
        return {"error": "no cameras detected"}
    report: dict = {"cameras": infos}
    picam = Picamera2()
    try:
        report["camera_properties"] = {k: str(v) for k, v in picam.camera_properties.items()}
        report["sensor_modes"] = [
            {
                "size": list(m.get("size", ())),
                "format": str(m.get("format", "")),
                "fps": m.get("fps"),
                "bit_depth": m.get("bit_depth"),
                "crop_limits": list(m.get("crop_limits", ())),
            }
            for m in picam.sensor_modes
        ]
    finally:
        picam.close()
    return report


def measure_capture(source: FrameSource, n_frames: int = 60) -> dict:
    """Capture n frames from a started source and report measured statistics."""
    t_start = time.monotonic()
    exposures: list[float] = []
    gains: list[float] = []
    intervals: list[float] = []
    prev_t: float | None = None
    for _ in range(n_frames):
        frame = source.get_frame()
        if frame.exposure_us is not None:
            exposures.append(frame.exposure_us)
        if frame.analogue_gain is not None:
            gains.append(frame.analogue_gain)
        if prev_t is not None:
            intervals.append(frame.monotonic_s - prev_t)
        prev_t = frame.monotonic_s
    elapsed = time.monotonic() - t_start
    return {
        "frames": n_frames,
        "elapsed_s": round(elapsed, 3),
        "measured_fps": round((n_frames - 1) / elapsed, 2) if elapsed > 0 else None,
        "mean_frame_interval_ms": round(1000.0 * sum(intervals) / len(intervals), 2) if intervals else None,
        "exposure_us": exposures[-1] if exposures else None,
        "analogue_gain": gains[-1] if gains else None,
    }
