#!/usr/bin/env python3
"""Standalone synthetic grayscale frame generator for ANCHOR marker tracking.

Produces seedable image sequences of the real 5-marker headband geometry
moving on a smooth semi-random trajectory over a cluttered background.
Does not import headtrack — only reads the headgear YAML and (optionally)
a calibration JSON for defaults.

Example:
  python tools/framegen/generate_frames.py \\
      --out tests/fixtures/set_v1_smooth --frames 30 --seed 42 --verify
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import yaml

# ---------------------------------------------------------------------------
# Defaults matching repo hardware config
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_HEADGEAR = _REPO_ROOT / "config" / "headgear" / "headband_v1.yaml"
_DEFAULT_CALIB = _REPO_ROOT / "config" / "calibration.example.json"

# Detector defaults from config/default.yaml (used by --verify only)
_VERIFY_THRESHOLD = 220
_VERIFY_MIN_CIRCULARITY = 0.65
_VERIFY_MIN_AREA = 25
_VERIFY_MAX_AREA = 5000
_VERIFY_MAX_ASPECT = 1.5
_VERIFY_CENTROID_TOL_PX = 0.5


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


@dataclass
class GenConfig:
    """Generation knobs. v2 fields default to ideal/inert values."""

    seed: int = 42
    frames: int = 60
    width: int = 1920
    height: int = 1080
    fx: float = 1400.0
    fy: float = 1400.0
    cx: float = 960.0
    cy: float = 540.0
    camera_distance_mm: float = 600.0
    marker_diameter_mm: float = 15.0
    envelope_radius_mm: float = 100.0

    # Trajectory (v1 defaults = gentle drift)
    trans_amp_mm: float = 40.0
    rot_amp_deg: float = 8.0
    speed: float = 1.0
    n_harmonics: int = 3

    # Appearance
    bg_max_gray: float = 190.0
    marker_peak_intensity: float = 252.0
    noise_sigma: float = 3.0

    # v2 knobs — parameterized now, identity/no-op at defaults
    marker_intensity_jitter: float = 0.0
    marker_ellipticity: float = 1.0  # 1.0 = circle; >1 stretches major axis
    marker_erosion: float = 0.0  # 0..1 shrinks rendered radius fractionally
    occlusion_prob: float = 0.0  # per-marker per-frame drop probability
    motion_blur_px: float = 0.0

    headgear_path: str = ""
    calibration_path: str = ""


@dataclass
class MarkerGeom:
    ids: list[int]
    points_mm: np.ndarray  # (N, 3)
    diameter_mm: float
    envelope_radius_mm: float
    name: str = "headband_v1"


# ---------------------------------------------------------------------------
# Geometry / transforms (local copies — no headtrack import)
# ---------------------------------------------------------------------------


def _rot_x(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]], dtype=np.float64)


def _rot_y(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], dtype=np.float64)


def _rot_z(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], dtype=np.float64)


def matrix_from_euler_deg(roll: float, pitch: float, yaw: float) -> np.ndarray:
    """R = Ry(yaw) @ Rx(pitch) @ Rz(roll) — same convention as headtrack.geometry."""
    return (
        _rot_y(math.radians(yaw))
        @ _rot_x(math.radians(pitch))
        @ _rot_z(math.radians(roll))
    )


def load_headgear(path: Path) -> MarkerGeom:
    with path.open() as f:
        data = yaml.safe_load(f)
    markers = sorted(data["markers"], key=lambda m: int(m["id"]))
    ids = [int(m["id"]) for m in markers]
    pts = np.array([m["position"] for m in markers], dtype=np.float64)
    return MarkerGeom(
        ids=ids,
        points_mm=pts,
        diameter_mm=float(data.get("marker_diameter_mm", 15.0)),
        envelope_radius_mm=float(data.get("motion_envelope_radius_mm", 100.0)),
        name=str(data.get("name", path.stem)),
    )


def load_calibration_defaults(path: Path | None, cfg: GenConfig) -> GenConfig:
    """Overlay fx/fy/cx/cy/resolution from a calibration JSON if present."""
    if path is None or not path.is_file():
        return cfg
    with path.open() as f:
        data = json.load(f)
    res = data.get("resolution")
    if res and len(res) == 2:
        cfg.width, cfg.height = int(res[0]), int(res[1])
    K = data.get("camera_matrix")
    if K and len(K) == 3:
        cfg.fx = float(K[0][0])
        cfg.fy = float(K[1][1])
        cfg.cx = float(K[0][2])
        cfg.cy = float(K[1][2])
    return cfg


# ---------------------------------------------------------------------------
# Trajectory
# ---------------------------------------------------------------------------


@dataclass
class HarmonicAxis:
    """Sum of sinusoids: value(t) = sum amp_i * sin(2π freq_i t + phase_i)."""

    amps: np.ndarray
    freqs: np.ndarray
    phases: np.ndarray

    def eval(self, t: float) -> float:
        return float(np.sum(self.amps * np.sin(2.0 * math.pi * self.freqs * t + self.phases)))


@dataclass
class Trajectory:
    """6-DoF smooth semi-random trajectory parameterized by normalized time t in [0,1]."""

    tx: HarmonicAxis
    ty: HarmonicAxis
    tz: HarmonicAxis
    roll: HarmonicAxis
    pitch: HarmonicAxis
    yaw: HarmonicAxis
    envelope_radius_mm: float

    def pose_offsets(self, t: float) -> dict[str, float]:
        x = self.tx.eval(t)
        y = self.ty.eval(t)
        z = self.tz.eval(t)
        # Soft clamp translation to motion envelope (radial in XY, keep Z free within amp)
        r_xy = math.hypot(x, y)
        if r_xy > self.envelope_radius_mm and r_xy > 1e-9:
            scale = self.envelope_radius_mm / r_xy
            x *= scale
            y *= scale
        return {
            "x_mm": x,
            "y_mm": y,
            "z_mm": z,
            "roll_deg": self.roll.eval(t),
            "pitch_deg": self.pitch.eval(t),
            "yaw_deg": self.yaw.eval(t),
        }


def _make_axis(
    rng: np.random.Generator,
    amp: float,
    speed: float,
    n: int,
    freq_base: float = 0.5,
) -> HarmonicAxis:
    """Random harmonic mix. Amplitudes sum (in L1) ≈ amp so peak ≈ amp."""
    weights = rng.uniform(0.3, 1.0, size=n)
    weights = weights / weights.sum() * amp
    # Low frequencies so n_frames spans a fraction of a cycle at speed=1
    freqs = freq_base * speed * (1.0 + rng.uniform(0.0, 1.5, size=n) + np.arange(n) * 0.35)
    phases = rng.uniform(0.0, 2.0 * math.pi, size=n)
    return HarmonicAxis(amps=weights, freqs=freqs, phases=phases)


def build_trajectory(cfg: GenConfig, rng: np.random.Generator) -> Trajectory:
    n = max(2, int(cfg.n_harmonics))
    # Cap translation amp by envelope
    trans_amp = min(cfg.trans_amp_mm, cfg.envelope_radius_mm)
    # Z amp slightly smaller so depth stays near nominal
    z_amp = min(trans_amp * 0.5, 30.0)
    return Trajectory(
        tx=_make_axis(rng, trans_amp, cfg.speed, n),
        ty=_make_axis(rng, trans_amp, cfg.speed, n),
        tz=_make_axis(rng, z_amp, cfg.speed, n),
        roll=_make_axis(rng, cfg.rot_amp_deg, cfg.speed, n, freq_base=0.4),
        pitch=_make_axis(rng, cfg.rot_amp_deg, cfg.speed, n, freq_base=0.4),
        yaw=_make_axis(rng, cfg.rot_amp_deg, cfg.speed, n, freq_base=0.4),
        envelope_radius_mm=cfg.envelope_radius_mm,
    )


def camera_pose(
    cfg: GenConfig,
    x_mm: float,
    y_mm: float,
    z_mm: float,
    roll_deg: float,
    pitch_deg: float,
    yaw_deg: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Return (R, t) mapping headgear points -> camera frame.

    Headband CAD frame: +X image-right, +Y image-up, +Z toward camera.
    OpenCV camera: +X right, +Y down, +Z into scene.
    Base Rx(180°) aligns those conventions (same as tests/synthetic.py).
    """
    R_base = matrix_from_euler_deg(0.0, 180.0, 0.0)
    t_base = np.array([0.0, 0.0, cfg.camera_distance_mm], dtype=np.float64)
    R_off = matrix_from_euler_deg(roll_deg, pitch_deg, yaw_deg)
    t_off = np.array([x_mm, y_mm, z_mm], dtype=np.float64)
    # T_cam = T_base ∘ T_offset  →  R = R_base @ R_off, t = R_base @ t_off + t_base
    R = R_base @ R_off
    t = R_base @ t_off + t_base
    return R, t


def project_markers(
    points_mm: np.ndarray,
    R: np.ndarray,
    t: np.ndarray,
    cfg: GenConfig,
    diameter_mm: float,
) -> list[dict[str, Any]]:
    """Project headgear points; return per-marker dicts with u,v,radius,z,visible."""
    pts_cam = points_mm @ R.T + t  # (N, 3)
    out: list[dict[str, Any]] = []
    for i, p in enumerate(pts_cam):
        z = float(p[2])
        visible = z > 1.0
        if visible:
            u = cfg.fx * (p[0] / z) + cfg.cx
            v = cfg.fy * (p[1] / z) + cfg.cy
            radius_px = (diameter_mm * 0.5) * cfg.fx / z
            # Soft visibility: must land roughly on the sensor
            margin = radius_px + 2.0
            on_sensor = (
                -margin <= u < cfg.width + margin and -margin <= v < cfg.height + margin
            )
            visible = on_sensor
        else:
            u = v = radius_px = float("nan")
        out.append(
            {
                "index": i,
                "u": float(u),
                "v": float(v),
                "radius_px": float(radius_px),
                "z_mm": z,
                "visible": bool(visible),
            }
        )
    return out


# ---------------------------------------------------------------------------
# Background + marker rendering
# ---------------------------------------------------------------------------


def build_static_background(cfg: GenConfig, rng: np.random.Generator) -> np.ndarray:
    """Room-like clutter below the detector threshold. Static across the sequence."""
    h, w = cfg.height, cfg.width
    # Base mid-gray with gentle vignette / illumination gradient
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    gx = (xx / max(w - 1, 1) - 0.5) * 2.0
    gy = (yy / max(h - 1, 1) - 0.5) * 2.0
    gradient = 90.0 + 35.0 * gx + 20.0 * gy - 25.0 * (gx * gx + gy * gy)
    bg = gradient.astype(np.float32)

    # Low-frequency blotches (blurred noise)
    coarse = rng.normal(0.0, 1.0, size=(h // 16 + 1, w // 16 + 1)).astype(np.float32)
    blotch = cv2.resize(coarse, (w, h), interpolation=cv2.INTER_CUBIC)
    blotch = cv2.GaussianBlur(blotch, (0, 0), sigmaX=18.0)
    bg = bg + blotch * 28.0

    # Mid-gray geometric fixtures (edges / reflections), capped by bg_max_gray
    canvas = np.clip(bg, 20.0, cfg.bg_max_gray * 0.85).astype(np.uint8)
    n_shapes = int(rng.integers(4, 9))
    for _ in range(n_shapes):
        gray = int(rng.integers(40, int(min(cfg.bg_max_gray, 190))))
        kind = int(rng.integers(0, 3))
        if kind == 0:
            # Axis-aligned rectangle (fixture panel)
            x0 = int(rng.integers(0, w))
            y0 = int(rng.integers(0, h))
            x1 = int(np.clip(x0 + rng.integers(80, 500), 0, w - 1))
            y1 = int(np.clip(y0 + rng.integers(40, 300), 0, h - 1))
            cv2.rectangle(canvas, (x0, y0), (x1, y1), int(gray), thickness=-1)
        elif kind == 1:
            # Thick line (cable / edge)
            p1 = (int(rng.integers(0, w)), int(rng.integers(0, h)))
            p2 = (int(rng.integers(0, w)), int(rng.integers(0, h)))
            thickness = int(rng.integers(3, 18))
            cv2.line(canvas, p1, p2, int(gray), thickness, lineType=cv2.LINE_AA)
        else:
            # Ellipse blotch
            center = (int(rng.integers(0, w)), int(rng.integers(0, h)))
            axes = (int(rng.integers(30, 200)), int(rng.integers(20, 120)))
            angle = float(rng.uniform(0, 180))
            cv2.ellipse(canvas, center, axes, angle, 0, 360, int(gray), -1, cv2.LINE_AA)

    # Soften shapes into the illumination field
    canvas = cv2.GaussianBlur(canvas, (0, 0), sigmaX=2.5)
    return np.clip(canvas.astype(np.float32), 0.0, cfg.bg_max_gray)


def _draw_marker(
    img: np.ndarray,
    u: float,
    v: float,
    radius_px: float,
    peak: float,
    ellipticity: float,
    erosion: float,
    rng: np.random.Generator,
    intensity_jitter: float,
) -> None:
    """Anti-aliased bright disk with mild radial falloff onto a float32 image."""
    r = max(radius_px * (1.0 - erosion), 1.0)
    peak_i = peak
    if intensity_jitter > 0:
        peak_i = float(np.clip(peak + rng.normal(0.0, intensity_jitter), 200.0, 255.0))

    # Local ROI
    pad = int(math.ceil(r * max(ellipticity, 1.0) + 3))
    x0 = max(int(math.floor(u)) - pad, 0)
    y0 = max(int(math.floor(v)) - pad, 0)
    x1 = min(int(math.ceil(u)) + pad + 1, img.shape[1])
    y1 = min(int(math.ceil(v)) + pad + 1, img.shape[0])
    if x0 >= x1 or y0 >= y1:
        return

    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float64)
    dx = xx - u
    dy = yy - v
    # Ellipticity stretches X; 1.0 = circle (v1)
    rx = r * ellipticity
    ry = r
    dist = np.sqrt((dx / rx) ** 2 + (dy / ry) ** 2)

    # Soft edge: 1 inside, smooth falloff in [0.85, 1.15]
    alpha = np.clip((1.15 - dist) / 0.30, 0.0, 1.0)
    # Radial intensity falloff toward rim (still high enough for thresh 220)
    falloff = 0.92 + 0.08 * np.clip(1.0 - dist, 0.0, 1.0)
    marker = (peak_i * falloff * alpha).astype(np.float32)

    roi = img[y0:y1, x0:x1]
    np.maximum(roi, marker, out=roi)


def render_frame(
    bg_static: np.ndarray,
    projections: list[dict[str, Any]],
    marker_ids: list[int],
    cfg: GenConfig,
    rng: np.random.Generator,
    occlusions: set[int] | None = None,
) -> np.ndarray:
    """Composite markers onto background; return uint8 grayscale."""
    img = bg_static.copy()
    occlusions = occlusions or set()

    for mid, proj in zip(marker_ids, projections):
        if mid in occlusions or not proj["visible"]:
            continue
        if math.isnan(proj["u"]):
            continue
        _draw_marker(
            img,
            proj["u"],
            proj["v"],
            proj["radius_px"],
            cfg.marker_peak_intensity,
            cfg.marker_ellipticity,
            cfg.marker_erosion,
            rng,
            cfg.marker_intensity_jitter,
        )

    # Per-frame sensor noise
    if cfg.noise_sigma > 0:
        noise = rng.normal(0.0, cfg.noise_sigma, size=img.shape).astype(np.float32)
        img = img + noise

    # Optional motion blur (v2; no-op when 0)
    if cfg.motion_blur_px > 0.5:
        k = int(max(3, round(cfg.motion_blur_px) | 1))
        img = cv2.GaussianBlur(img, (k, 1), sigmaX=cfg.motion_blur_px)

    return np.clip(img, 0, 255).astype(np.uint8)


# ---------------------------------------------------------------------------
# Verify
# ---------------------------------------------------------------------------


def _detect_blobs(gray: np.ndarray) -> list[dict[str, float]]:
    """Standalone threshold+contour blob finder mirroring detector defaults."""
    _, binary = cv2.threshold(gray, _VERIFY_THRESHOLD, 255, cv2.THRESH_BINARY)
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    blobs: list[dict[str, float]] = []
    for cnt in contours:
        area = float(cv2.contourArea(cnt))
        if area < _VERIFY_MIN_AREA or area > _VERIFY_MAX_AREA:
            continue
        peri = float(cv2.arcLength(cnt, True))
        if peri < 1e-6:
            continue
        circularity = 4.0 * math.pi * area / (peri * peri)
        if circularity < _VERIFY_MIN_CIRCULARITY:
            continue
        x, y, bw, bh = cv2.boundingRect(cnt)
        aspect = max(bw, bh) / max(min(bw, bh), 1)
        if aspect > _VERIFY_MAX_ASPECT:
            continue
        m = cv2.moments(cnt)
        if m["m00"] == 0:
            continue
        blobs.append(
            {
                "u": float(m["m10"] / m["m00"]),
                "v": float(m["m01"] / m["m00"]),
                "area": area,
                "circularity": circularity,
            }
        )
    return blobs


def verify_frame(
    gray: np.ndarray,
    expected: list[dict[str, Any]],
    marker_ids: list[int],
) -> list[str]:
    """Return list of error strings (empty = pass)."""
    errors: list[str] = []
    visible = [
        (mid, p)
        for mid, p in zip(marker_ids, expected)
        if p.get("visible", False) and p.get("rendered", True)
    ]
    blobs = _detect_blobs(gray)
    if len(blobs) != len(visible):
        errors.append(
            f"expected {len(visible)} blobs, detected {len(blobs)}"
        )
    # Greedy nearest-neighbour match
    used = set()
    for mid, p in visible:
        best_i, best_d = -1, 1e9
        for i, b in enumerate(blobs):
            if i in used:
                continue
            d = math.hypot(b["u"] - p["u"], b["v"] - p["v"])
            if d < best_d:
                best_d = d
                best_i = i
        if best_i < 0 or best_d > _VERIFY_CENTROID_TOL_PX:
            errors.append(
                f"marker {mid}: no blob within {_VERIFY_CENTROID_TOL_PX} px "
                f"(best={best_d:.3f})"
            )
        else:
            used.add(best_i)
            if blobs[best_i]["circularity"] < _VERIFY_MIN_CIRCULARITY:
                errors.append(
                    f"marker {mid}: circularity {blobs[best_i]['circularity']:.3f} "
                    f"< {_VERIFY_MIN_CIRCULARITY}"
                )
    return errors


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------


def generate(cfg: GenConfig, out_dir: Path, verify: bool = False) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    headgear_path = Path(cfg.headgear_path) if cfg.headgear_path else _DEFAULT_HEADGEAR
    geom = load_headgear(headgear_path)
    cfg.marker_diameter_mm = geom.diameter_mm
    cfg.envelope_radius_mm = geom.envelope_radius_mm

    rng = np.random.default_rng(cfg.seed)
    # Split RNGs so trajectory / background / per-frame noise are independent streams
    traj_rng = np.random.default_rng(rng.integers(0, 2**31 - 1))
    bg_rng = np.random.default_rng(rng.integers(0, 2**31 - 1))
    frame_rng = np.random.default_rng(rng.integers(0, 2**31 - 1))

    traj = build_trajectory(cfg, traj_rng)
    bg_static = build_static_background(cfg, bg_rng)

    frames_meta: list[dict[str, Any]] = []
    verify_failures = 0

    for i in range(cfg.frames):
        t = 0.0 if cfg.frames == 1 else i / (cfg.frames - 1)
        offsets = traj.pose_offsets(t)
        R, tvec = camera_pose(cfg, **offsets)
        projections = project_markers(
            geom.points_mm, R, tvec, cfg, geom.diameter_mm
        )

        # v2 occlusion: Bernoulli drop per marker (inert when occlusion_prob=0)
        occluded: set[int] = set()
        for mid in geom.ids:
            if cfg.occlusion_prob > 0 and frame_rng.random() < cfg.occlusion_prob:
                occluded.add(mid)

        gray = render_frame(
            bg_static, projections, geom.ids, cfg, frame_rng, occlusions=occluded
        )

        fname = f"frame_{i:04d}.png"
        fpath = out_dir / fname
        if not cv2.imwrite(str(fpath), gray):
            raise RuntimeError(f"failed to write {fpath}")

        markers_out = []
        for mid, proj in zip(geom.ids, projections):
            rendered = proj["visible"] and mid not in occluded
            markers_out.append(
                {
                    "id": mid,
                    "u_px": None if not rendered else round(proj["u"], 4),
                    "v_px": None if not rendered else round(proj["v"], 4),
                    "radius_px": None if not rendered else round(proj["radius_px"], 4),
                    "z_mm": round(proj["z_mm"], 4),
                    "visible": bool(rendered),
                    "occluded": mid in occluded,
                }
            )
            # Attach for verify
            proj["rendered"] = rendered

        if verify:
            errs = verify_frame(gray, projections, geom.ids)
            if errs:
                verify_failures += 1
                print(f"[verify] frame {i}: " + "; ".join(errs), file=sys.stderr)

        frames_meta.append(
            {
                "index": i,
                "file": fname,
                "t": round(t, 6),
                "pose": {
                    "x_mm": round(offsets["x_mm"], 4),
                    "y_mm": round(offsets["y_mm"], 4),
                    "z_mm": round(offsets["z_mm"], 4),
                    "roll_deg": round(offsets["roll_deg"], 4),
                    "pitch_deg": round(offsets["pitch_deg"], 4),
                    "yaw_deg": round(offsets["yaw_deg"], 4),
                },
                "T_CH": {
                    "R": R.round(8).tolist(),
                    "t_mm": tvec.round(4).tolist(),
                },
                "markers": markers_out,
            }
        )

    manifest = {
        "version": 1,
        "description": "ANCHOR synthetic grayscale marker sequence (ideal markers, smooth trajectory)",
        "seed": cfg.seed,
        "frame_count": cfg.frames,
        "resolution": [cfg.width, cfg.height],
        "camera": {
            "model": "OV5647_nominal",
            "fx": cfg.fx,
            "fy": cfg.fy,
            "cx": cfg.cx,
            "cy": cfg.cy,
            "camera_distance_mm": cfg.camera_distance_mm,
        },
        "headgear": {
            "name": geom.name,
            "path": str(headgear_path),
            "marker_diameter_mm": geom.diameter_mm,
            "envelope_radius_mm": geom.envelope_radius_mm,
            "marker_ids": geom.ids,
            "points_mm": geom.points_mm.tolist(),
        },
        "config": _config_public(cfg),
        "frames": frames_meta,
    }
    if verify:
        manifest["verify"] = {
            "threshold": _VERIFY_THRESHOLD,
            "min_circularity": _VERIFY_MIN_CIRCULARITY,
            "centroid_tol_px": _VERIFY_CENTROID_TOL_PX,
            "failed_frames": verify_failures,
            "passed": verify_failures == 0,
        }

    man_path = out_dir / "manifest.json"
    man_path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Wrote {cfg.frames} frames + manifest → {out_dir}")
    if verify:
        status = "PASS" if verify_failures == 0 else f"FAIL ({verify_failures} frames)"
        print(f"Verify: {status}")
    return manifest


def _config_public(cfg: GenConfig) -> dict[str, Any]:
    d = asdict(cfg)
    # Drop absolute path noise if empty
    return d


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Generate synthetic ANCHOR marker tracking test frames."
    )
    p.add_argument(
        "--out",
        type=Path,
        default=_REPO_ROOT / "tests" / "fixtures" / "set_v1_smooth",
        help="Output directory for frames + manifest.json",
    )
    p.add_argument("--frames", type=int, default=60)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--width", type=int, default=None)
    p.add_argument("--height", type=int, default=None)
    p.add_argument(
        "--headgear",
        type=Path,
        default=_DEFAULT_HEADGEAR,
        help="Headgear YAML (default: config/headgear/headband_v1.yaml)",
    )
    p.add_argument(
        "--calibration",
        type=Path,
        default=_DEFAULT_CALIB,
        help="Optional calibration JSON for fx/fy/cx/cy/resolution",
    )
    p.add_argument("--camera-distance-mm", type=float, default=600.0)
    p.add_argument("--trans-amp-mm", type=float, default=40.0)
    p.add_argument("--rot-amp-deg", type=float, default=8.0)
    p.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="Trajectory frequency scale (higher = faster motion)",
    )
    p.add_argument(
        "--bg-max-gray",
        type=float,
        default=190.0,
        help="Max background gray level (keep below detector threshold 220)",
    )
    p.add_argument("--noise-sigma", type=float, default=3.0)
    # v2 knobs exposed early
    p.add_argument("--marker-intensity-jitter", type=float, default=0.0)
    p.add_argument("--marker-ellipticity", type=float, default=1.0)
    p.add_argument("--marker-erosion", type=float, default=0.0)
    p.add_argument("--occlusion-prob", type=float, default=0.0)
    p.add_argument("--motion-blur-px", type=float, default=0.0)
    p.add_argument(
        "--verify",
        action="store_true",
        help="Run threshold/contour sanity check against detector defaults",
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cfg = GenConfig(
        seed=args.seed,
        frames=args.frames,
        camera_distance_mm=args.camera_distance_mm,
        trans_amp_mm=args.trans_amp_mm,
        rot_amp_deg=args.rot_amp_deg,
        speed=args.speed,
        bg_max_gray=args.bg_max_gray,
        noise_sigma=args.noise_sigma,
        marker_intensity_jitter=args.marker_intensity_jitter,
        marker_ellipticity=args.marker_ellipticity,
        marker_erosion=args.marker_erosion,
        occlusion_prob=args.occlusion_prob,
        motion_blur_px=args.motion_blur_px,
        headgear_path=str(args.headgear),
        calibration_path=str(args.calibration) if args.calibration else "",
    )
    cfg = load_calibration_defaults(
        Path(args.calibration) if args.calibration else None, cfg
    )
    if args.width is not None:
        cfg.width = args.width
    if args.height is not None:
        cfg.height = args.height

    manifest = generate(cfg, args.out, verify=args.verify)
    if args.verify and not manifest.get("verify", {}).get("passed", False):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
