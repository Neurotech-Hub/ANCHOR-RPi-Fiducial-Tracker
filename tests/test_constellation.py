"""Constellation search tests: global acquisition with no positional prior —
random poses across the frame, distractors, dropout, noise, and the rotation
bound (plan: robust tracking + auto-detection)."""

import numpy as np
import pytest

from headtrack.config import ConstellationConfig, PoseConfig
from headtrack.vision.constellation import anchor_triples, search

from synthetic import SyntheticScene, make_headgear

CCFG = ConstellationConfig()
PCFG = PoseConfig()


def run_search(scene, candidates):
    return search(candidates, scene.headgear, scene.calibration, CCFG, PCFG)


def assert_correct(scene, pose, hyp, min_matched=4, tol_px=4.0):
    """The hypothesis's correspondences must agree with the ground truth
    projection for every matched marker."""
    truth = scene.project(pose)
    assert hyp.matched_count >= min_matched
    for marker_id, cand in hyp.correspondences.items():
        tu, tv = truth[marker_id]
        assert abs(cand.u - tu) < tol_px and abs(cand.v - tv) < tol_px, (
            f"marker {marker_id} matched to a wrong blob "
            f"({cand.u:.1f},{cand.v:.1f}) vs truth ({tu:.1f},{tv:.1f})"
        )


def test_anchor_triples_cover_single_dropout():
    headgear = make_headgear()
    triples = anchor_triples(headgear)
    for missing in headgear.marker_ids:
        assert any(missing not in tri for tri in triples), (
            f"no anchor triple survives dropout of marker {missing}"
        )


def test_acquisition_nominal_pose():
    scene = SyntheticScene(seed=3)
    pose = scene.pose()
    hyps = run_search(scene, scene.candidates(pose, noise_px=0.3))
    assert hyps, "no hypothesis found for a clean nominal scene"
    assert hyps[0].matched_count == 5
    assert hyps[0].confidence >= CCFG.accept_confidence
    assert_correct(scene, pose, hyps[0], min_matched=5)


@pytest.mark.parametrize(
    "offsets",
    [
        dict(x_mm=150.0, y_mm=80.0),
        dict(x_mm=-140.0, y_mm=-70.0, z_mm=120.0),
        dict(x_mm=100.0, z_mm=-150.0, yaw_deg=25.0),
        dict(roll_deg=40.0, pitch_deg=-20.0),
        dict(x_mm=-120.0, y_mm=60.0, roll_deg=-60.0, yaw_deg=15.0),
        dict(pitch_deg=35.0, yaw_deg=-30.0, z_mm=200.0),
    ],
)
def test_acquisition_at_random_poses(offsets):
    """The array must be found anywhere in the frame, under large
    translations and rotations — no positional prior."""
    scene = SyntheticScene(seed=7)
    pose = scene.pose(**offsets)
    hyps = run_search(scene, scene.candidates(pose, noise_px=0.3))
    assert hyps, f"no hypothesis at offsets {offsets}"
    assert hyps[0].confidence >= CCFG.accept_confidence, (
        f"low confidence {hyps[0].confidence} at offsets {offsets}"
    )
    assert_correct(scene, pose, hyps[0])


def test_acquisition_with_distractor_blobs():
    scene = SyntheticScene(seed=11)
    pose = scene.pose(x_mm=60.0, yaw_deg=10.0)
    extra = [(150.0, 150.0), (1700.0, 900.0), (300.0, 800.0)]
    hyps = run_search(scene, scene.candidates(pose, noise_px=0.3, extra=extra))
    assert hyps
    assert_correct(scene, pose, hyps[0], min_matched=5)
    truth = scene.project(pose)
    for marker_id, cand in hyps[0].correspondences.items():
        for eu, ev in extra:
            assert not (abs(cand.u - eu) < 2 and abs(cand.v - ev) < 2), (
                f"marker {marker_id} locked onto a distractor blob"
            )


@pytest.mark.parametrize("missing", [1, 2, 3, 4, 5])
def test_acquisition_with_one_marker_occluded(missing):
    scene = SyntheticScene(seed=13)
    pose = scene.pose(x_mm=-50.0, roll_deg=15.0)
    hyps = run_search(scene, scene.candidates(pose, noise_px=0.3, dropout={missing}))
    assert hyps, f"no hypothesis with marker {missing} occluded"
    best = hyps[0]
    assert best.matched_count == 4
    assert missing not in best.correspondences
    assert_correct(scene, pose, best)


def test_acquisition_with_centroid_jitter():
    """Hot-spot-scale centroid noise must not break acquisition."""
    scene = SyntheticScene(seed=17)
    pose = scene.pose(y_mm=40.0, pitch_deg=-10.0)
    hyps = run_search(scene, scene.candidates(pose, noise_px=1.5))
    assert hyps
    assert hyps[0].confidence >= CCFG.accept_confidence
    assert_correct(scene, pose, hyps[0], tol_px=8.0)


def test_rotation_bound_rejects_flipped_pose():
    """A pose tilted beyond max_rotation_deg from camera-facing must never be
    accepted with confidence (flip/ambiguity rejection)."""
    scene = SyntheticScene(seed=19)
    pose = scene.pose(pitch_deg=150.0)  # 150° from camera-facing, bound is 120°
    hyps = run_search(scene, scene.candidates(pose, noise_px=0.3))
    for h in hyps:
        assert h.confidence < CCFG.accept_confidence, (
            "confident lock on a pose beyond the rotation bound"
        )


def test_wrong_correspondences_never_confident():
    """Across many random scenes, any hypothesis reaching the lock threshold
    must be the geometrically correct one (no confident mislabeling)."""
    rng = np.random.default_rng(23)
    for trial in range(10):
        scene = SyntheticScene(seed=100 + trial)
        pose = scene.pose(
            x_mm=float(rng.uniform(-150, 150)),
            y_mm=float(rng.uniform(-80, 80)),
            z_mm=float(rng.uniform(-100, 200)),
            roll_deg=float(rng.uniform(-45, 45)),
            pitch_deg=float(rng.uniform(-25, 25)),
            yaw_deg=float(rng.uniform(-25, 25)),
        )
        hyps = run_search(scene, scene.candidates(pose, noise_px=0.4))
        truth = scene.project(pose)
        for h in hyps:
            if h.confidence < CCFG.accept_confidence:
                continue
            for marker_id, cand in h.correspondences.items():
                tu, tv = truth[marker_id]
                assert abs(cand.u - tu) < 5.0 and abs(cand.v - tv) < 5.0, (
                    f"trial {trial}: confident hypothesis mislabels marker {marker_id}"
                )


def test_too_few_candidates_returns_empty():
    scene = SyntheticScene()
    pose = scene.pose()
    candidates = scene.candidates(pose, dropout={1, 2, 3})  # only 2 blobs left
    assert run_search(scene, candidates) == []
