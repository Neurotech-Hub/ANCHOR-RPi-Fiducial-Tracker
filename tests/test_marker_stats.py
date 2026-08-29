"""Unit tests for associated-marker area/circularity statistics."""

from headtrack.models import BlobCandidate, MarkerObservation
from headtrack.vision.marker_stats import compute_marker_stats


def _cand(area: float, circ: float) -> BlobCandidate:
    return BlobCandidate(
        u=0.0,
        v=0.0,
        area_px=area,
        bbox=(0, 0, 1, 1),
        equiv_diameter_px=1.0,
        mean_intensity=200.0,
        peak_intensity=255.0,
        circularity=circ,
        aspect_ratio=1.0,
    )


def test_marker_stats_empty():
    stats = compute_marker_stats({})
    assert stats == {
        "n": 0,
        "area_px": {"mean": None, "std": None},
        "circularity": {"mean": None, "std": None},
    }


def test_marker_stats_single_has_no_std():
    obs = {
        1: MarkerObservation(marker_id=1, u=1, v=2, candidate=_cand(100.0, 0.9)),
    }
    stats = compute_marker_stats(obs)
    assert stats["n"] == 1
    assert stats["area_px"] == {"mean": 100.0, "std": None}
    assert stats["circularity"]["mean"] == 0.9
    assert stats["circularity"]["std"] is None


def test_marker_stats_mean_and_sample_std():
    obs = {
        1: MarkerObservation(marker_id=1, u=0, v=0, candidate=_cand(100.0, 0.80)),
        2: MarkerObservation(marker_id=2, u=0, v=0, candidate=_cand(200.0, 0.90)),
        3: MarkerObservation(marker_id=3, u=0, v=0, candidate=_cand(300.0, 1.00)),
        4: MarkerObservation(marker_id=4, u=0, v=0, candidate=None),  # ignored
    }
    stats = compute_marker_stats(obs)
    assert stats["n"] == 3
    assert stats["area_px"]["mean"] == 200.0
    assert stats["area_px"]["std"] == 100.0
    assert stats["circularity"]["mean"] == 0.9
    assert stats["circularity"]["std"] == 0.1
