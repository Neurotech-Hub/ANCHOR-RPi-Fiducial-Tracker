"""Blob detector tests on synthetic rendered images."""

import cv2
import numpy as np

from headtrack.config import DetectorConfig
from headtrack.vision.detector import detect_blobs

CFG = DetectorConfig(threshold=200, min_area_px=25, max_area_px=2000, min_circularity=0.65)


def render(circles, size=(480, 640), background=10):
    img = np.full(size, background, dtype=np.uint8)
    for (u, v, r) in circles:
        cv2.circle(img, (u, v), r, 250, -1, lineType=cv2.LINE_AA)
    return img


def test_detects_all_circles_with_accurate_centroids():
    circles = [(100, 100, 8), (300, 120, 10), (500, 300, 9), (150, 350, 8), (400, 400, 11)]
    img = render(circles)
    candidates = detect_blobs(img, CFG)
    assert len(candidates) == 5
    for (u, v, _r) in circles:
        best = min(candidates, key=lambda c: (c.u - u) ** 2 + (c.v - v) ** 2)
        assert abs(best.u - u) < 0.5 and abs(best.v - v) < 0.5


def test_threshold_excludes_dim_blobs():
    img = np.full((480, 640), 10, dtype=np.uint8)
    cv2.circle(img, (100, 100), 9, 250, -1)  # bright
    cv2.circle(img, (300, 300), 9, 120, -1)  # dim (below threshold 200)
    candidates = detect_blobs(img, CFG)
    assert len(candidates) == 1
    assert abs(candidates[0].u - 100) < 1.0


def test_area_filters():
    img = render([(100, 100, 2), (300, 300, 9), (500, 200, 40)])  # tiny, ok, huge
    candidates = detect_blobs(img, CFG)
    assert len(candidates) == 1
    assert abs(candidates[0].u - 300) < 1.0


def test_shape_filter_rejects_elongated():
    img = np.full((480, 640), 10, dtype=np.uint8)
    cv2.circle(img, (100, 100), 9, 250, -1, lineType=cv2.LINE_AA)
    cv2.rectangle(img, (300, 300), (390, 312), 250, -1)  # elongated bar
    candidates = detect_blobs(img, CFG)
    assert len(candidates) == 1
    assert abs(candidates[0].u - 100) < 1.0


def test_candidate_features_populated():
    img = render([(200, 200, 10)])
    (c,) = detect_blobs(img, CFG)
    assert c.area_px > 200
    assert 15 <= c.equiv_diameter_px <= 25
    assert c.peak_intensity >= 245
    assert c.mean_intensity > 150
    assert c.circularity > 0.8
    assert c.aspect_ratio < 1.2
    x, y, w, h = c.bbox
    assert x < 200 < x + w and y < 200 < y + h
