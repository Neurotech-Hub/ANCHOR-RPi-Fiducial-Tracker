"""Unit tests for associated-marker size/area/circularity statistics."""

from headtrack.models import BlobCandidate, MarkerObservation
from headtrack.vision.marker_stats import compute_marker_stats


def _cand(area: float, circ: float, diameter: float | None = None) -> BlobCandidate:
    if diameter is None:
        diameter = (4.0 * area / 3.141592653589793) ** 0.5
    return BlobCandidate(
        u=0.0,
        v=0.0,
        area_px=area,
        bbox=(0, 0, 1, 1),
        equiv_diameter_px=diameter,
        mean_intensity=200.0,
        peak_intensity=255.0,
        circularity=circ,
        aspect_ratio=1.0,
    )


def test_marker_stats_empty():
    stats = compute_marker_stats({})
    assert stats == {
        "n": 0,
        "equiv_diameter_px": {"mean": None, "std": None},
        "area_px": {"mean": None, "std": None},
        "circularity": {"mean": None, "std": None},
    }


def test_marker_stats_single_has_no_std():
    obs = {
        1: MarkerObservation(marker_id=1, u=1, v=2, candidate=_cand(100.0, 0.9, 11.3)),
    }
    stats = compute_marker_stats(obs)
    assert stats["n"] == 1
    assert stats["equiv_diameter_px"] == {"mean": 11.3, "std": None}
    assert stats["area_px"] == {"mean": 100.0, "std": None}
    assert stats["circularity"]["mean"] == 0.9
    assert stats["circularity"]["std"] is None


def test_marker_stats_mean_and_sample_std():
    obs = {
        1: MarkerObservation(marker_id=1, u=0, v=0, candidate=_cand(100.0, 0.80, 10.0)),
        2: MarkerObservation(marker_id=2, u=0, v=0, candidate=_cand(200.0, 0.90, 12.0)),
        3: MarkerObservation(marker_id=3, u=0, v=0, candidate=_cand(300.0, 1.00, 14.0)),
        4: MarkerObservation(marker_id=4, u=0, v=0, candidate=None),  # ignored
    }
    stats = compute_marker_stats(obs)
    assert stats["n"] == 3
    assert stats["equiv_diameter_px"]["mean"] == 12.0
    assert stats["equiv_diameter_px"]["std"] == 2.0
    assert stats["area_px"]["mean"] == 200.0
    assert stats["area_px"]["std"] == 100.0
    assert stats["circularity"]["mean"] == 0.9
    assert stats["circularity"]["std"] == 0.1
