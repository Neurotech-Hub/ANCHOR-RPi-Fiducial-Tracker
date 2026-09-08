"""Session log schemas and metadata builders (spec §23)."""

from __future__ import annotations

import hashlib
import platform
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .. import __version__

# Spec §23.2 columns plus raw_effective_motion_mm (spec §16.1 requires both
# raw and filtered combined motion to be logged).
CSV_COLUMNS = [
    "utc_time",
    "monotonic_s",
    "frame_id",
    "tracking_state",
    "marker_count",
    "visible_marker_ids",
    "reprojection_rms_px",
    "confidence",
    "raw_x_mm",
    "raw_y_mm",
    "raw_z_mm",
    "raw_roll_deg",
    "raw_pitch_deg",
    "raw_yaw_deg",
    "filtered_x_mm",
    "filtered_y_mm",
    "filtered_z_mm",
    "filtered_roll_deg",
    "filtered_pitch_deg",
    "filtered_yaw_deg",
    "effective_motion_mm",
    "raw_effective_motion_mm",
    "patient_x_mm",
    "patient_y_mm",
    "exposure_us",
    "analogue_gain",
    "processing_time_ms",
]

# IMU-mode sessions log rotation-only rows (degrees); there is no camera,
# marker, or translation data in this mode.
IMU_CSV_COLUMNS = [
    "utc_time",
    "monotonic_s",
    "sample_id",
    "tracking_state",
    "connected",
    "confidence",
    "raw_roll_deg",
    "raw_pitch_deg",
    "raw_yaw_deg",
    "filtered_roll_deg",
    "filtered_pitch_deg",
    "filtered_yaw_deg",
    "effective_rotation_deg",
    "raw_effective_rotation_deg",
    "angular_velocity_dps",
    "patient_x_deg",
    "patient_y_deg",
    "sample_rate_hz",
]


def git_commit_hash() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5,
            cwd=Path(__file__).resolve().parents[3],
        )
        return out.stdout.strip() if out.returncode == 0 else None
    except Exception:
        return None


def file_checksum(path: str | Path | None) -> str | None:
    if path is None:
        return None
    p = Path(path)
    if not p.exists():
        return None
    return hashlib.sha256(p.read_bytes()).hexdigest()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_session_id() -> str:
    import secrets

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
    return f"{stamp}_{secrets.token_hex(2)}"


def _pi_model() -> str | None:
    try:
        model_path = Path("/proc/device-tree/model")
        if model_path.exists():
            return model_path.read_bytes().decode(errors="ignore").strip("\x00")
    except Exception:
        pass
    return None


def build_metadata(
    session_id: str,
    config_dump: dict,
    camera_status: dict | None,
    calibration_path: str | None,
    headgear_path: str | None,
    headgear_checksum: str | None,
    tracking_mode: str = "fiducial",
    imu_status: dict | None = None,
) -> dict:
    """Session metadata per spec §23.3. No PHI."""
    return {
        "session_id": session_id,
        "start_utc": utc_now_iso(),
        "end_utc": None,
        "software_version": __version__,
        "git_commit": git_commit_hash(),
        "tracking_mode": tracking_mode,
        "platform": {
            "machine": platform.machine(),
            "system": platform.system(),
            "os_version": platform.version(),
            "python": platform.python_version(),
            "pi_model": _pi_model(),
        },
        "camera": camera_status,
        "imu": imu_status,
        "calibration_file": calibration_path,
        "calibration_checksum": file_checksum(calibration_path),
        "headgear_file": headgear_path,
        "headgear_checksum": headgear_checksum,
        "config": config_dump,
        "baseline_quality": None,
        "rows_logged": 0,
        "rows_dropped": 0,
    }
