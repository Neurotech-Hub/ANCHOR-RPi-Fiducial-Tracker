"""Bright-blob detector (spec §11).

grayscale -> optional blur -> threshold -> optional morphology ->
contours -> area/shape filters -> centroid + per-candidate features.
"""

from __future__ import annotations

import cv2
import numpy as np

from ..config import DetectorConfig
from ..models import BlobCandidate, RejectedBlob

# Cap collected rejects so a pathological scene cannot flood the overlay.
_MAX_REJECTS = 25


def detect_blobs(
    gray: np.ndarray,
    cfg: DetectorConfig,
    rejects: list[RejectedBlob] | None = None,
) -> list[BlobCandidate]:
    img = gray
    if cfg.blur_ksize and cfg.blur_ksize >= 3:
        k = cfg.blur_ksize | 1  # ensure odd
        img = cv2.GaussianBlur(img, (k, k), 0)

    _, binary = cv2.threshold(img, cfg.threshold, 255, cv2.THRESH_BINARY)

    if cfg.morphology_kernel and cfg.morphology_kernel >= 2:
        kernel = cv2.getStructuringElement(
            cv2.MORPH_ELLIPSE, (cfg.morphology_kernel, cfg.morphology_kernel)
        )
        binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel)

    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    def _reject(contour, area: float, reason: str) -> None:
        if rejects is None or len(rejects) >= _MAX_REJECTS:
            return
        x, y, w, h = cv2.boundingRect(contour)
        rejects.append(RejectedBlob(u=x + w / 2.0, v=y + h / 2.0, area_px=float(area), reason=reason))

    candidates: list[BlobCandidate] = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < cfg.min_area_px:
            # Sub-pixel specks are noise, not tuning information; only
            # near-misses are worth flagging in the overlay.
            if area >= 0.5 * cfg.min_area_px:
                _reject(contour, area, f"area {area:.0f} < min {cfg.min_area_px:.0f}")
            continue
        if area > cfg.max_area_px:
            _reject(contour, area, f"area {area:.0f} > max {cfg.max_area_px:.0f}")
            continue

        perimeter = cv2.arcLength(contour, True)
        if perimeter <= 0:
            continue
        circularity = float(4.0 * np.pi * area / (perimeter * perimeter))
        if circularity < cfg.min_circularity:
            _reject(contour, area, f"circ {circularity:.2f} < {cfg.min_circularity:.2f}")
            continue

        x, y, w, h = cv2.boundingRect(contour)
        aspect = max(w, h) / max(min(w, h), 1)
        if aspect > cfg.max_aspect_ratio:
            _reject(contour, area, f"aspect {aspect:.1f} > {cfg.max_aspect_ratio:.1f}")
            continue

        m = cv2.moments(contour)
        if m["m00"] <= 0:
            continue
        cu = m["m10"] / m["m00"]
        cv_ = m["m01"] / m["m00"]

        roi = gray[y : y + h, x : x + w]
        mask = np.zeros((h, w), dtype=np.uint8)
        cv2.drawContours(mask, [contour - [x, y]], -1, 255, -1)
        pixels = roi[mask > 0]
        mean_intensity = float(pixels.mean()) if pixels.size else 0.0
        peak_intensity = float(pixels.max()) if pixels.size else 0.0

        candidates.append(
            BlobCandidate(
                u=float(cu),
                v=float(cv_),
                area_px=float(area),
                bbox=(int(x), int(y), int(w), int(h)),
                equiv_diameter_px=float(np.sqrt(4.0 * area / np.pi)),
                mean_intensity=mean_intensity,
                peak_intensity=peak_intensity,
                circularity=circularity,
                aspect_ratio=float(aspect),
            )
        )

    # Brightest-first, capped so a pathological scene cannot flood association.
    candidates.sort(key=lambda c: (c.mean_intensity, c.area_px), reverse=True)
    return candidates[: cfg.max_candidates]
