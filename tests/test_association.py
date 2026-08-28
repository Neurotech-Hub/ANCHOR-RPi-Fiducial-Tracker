"""Association tests (spec §30.1): identity stability under slow motion,
gating, reacquisition, and merged-blob ambiguity."""

from headtrack.config import AssociationConfig
from headtrack.models import MarkerTrack
from headtrack.vision.association import associate, snap_to_candidate
from headtrack.vision.pose import project_points

from synthetic import SyntheticScene

CFG = AssociationConfig()


def predicted_for(scene, transform):
    projected = project_points(scene.headgear.points_mm, transform, scene.calibration)
    return {m: (float(u), float(v)) for m, (u, v) in zip(scene.headgear.marker_ids, projected)}


def empty_tracks(scene):
    return {m: MarkerTrack(marker_id=m) for m in scene.headgear.marker_ids}


def test_identities_stable_under_slow_motion():
    """Move the head slowly; identities must never swap (spec §30.1)."""
    scene = SyntheticScene(seed=1)
    tracks = empty_tracks(scene)
    prev_pose = scene.pose()
    for step in range(1, 60):
        true_pose = scene.pose(x_mm=0.05 * step, yaw_deg=0.02 * step)
        candidates = scene.candidates(true_pose, noise_px=0.3)
        result = associate(candidates, predicted_for(scene, prev_pose), tracks, CFG)
        assert len(result.observations) == 5
        # Verify identity correctness against ground truth projections.
        truth = scene.project(true_pose)
        for marker_id, obs in result.observations.items():
            tu, tv = truth[marker_id]
            assert abs(obs.u - tu) < 2.0 and abs(obs.v - tv) < 2.0, (
                f"step {step}: marker {marker_id} associated to wrong blob"
            )
        prev_pose = true_pose


def test_gating_rejects_distant_candidates():
    scene = SyntheticScene()
    pose = scene.pose()
    predicted = predicted_for(scene, pose)
    # Single candidate far from every prediction.
    candidates = scene.candidates(pose, dropout={1, 2, 3, 4, 5}, extra=[(100.0, 100.0)])
    result = associate(candidates, predicted, empty_tracks(scene), CFG)
    assert len(result.observations) == 0


def test_occluded_marker_not_assigned_then_reacquired():
    scene = SyntheticScene()
    pose = scene.pose()
    predicted = predicted_for(scene, pose)
    tracks = empty_tracks(scene)

    # Marker 5 occluded.
    result = associate(scene.candidates(pose, dropout={5}), predicted, tracks, CFG)
    assert set(result.observations.keys()) == {1, 2, 3, 4}

    # Marker 5 returns near its predicted position -> automatically rejoins.
    result = associate(scene.candidates(pose), predicted, tracks, CFG)
    assert set(result.observations.keys()) == {1, 2, 3, 4, 5}


def test_merged_blob_marks_ambiguous():
    """Two predictions gating a single blob must not invent two centroids
    (spec §13.5): the contested observation is dropped, both marked ambiguous."""
    scene = SyntheticScene()
    pose = scene.pose()
    predicted = predicted_for(scene, pose)
    # Simulate markers 1 and 2 merging: remove both blobs, add one blob
    # between the two predictions (within gate of both).
    p1, p2 = predicted[1], predicted[2]
    mid = ((p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0)
    # Only meaningful if the midpoint actually gates both markers; the default
    # constellation at 600 mm separates markers by >gate, so tighten distance.
    cfg = AssociationConfig(max_distance_px=90.0)
    candidates = scene.candidates(pose, dropout={1, 2}, extra=[mid])
    result = associate(candidates, predicted, empty_tracks(scene), cfg)
    assert 1 in result.ambiguous_ids and 2 in result.ambiguous_ids
    assert 1 not in result.observations and 2 not in result.observations
    # Remaining markers unaffected.
    assert set(result.observations.keys()) == {3, 4, 5}


def test_size_gate_rejects_radius_change():
    scene = SyntheticScene()
    pose = scene.pose()
    predicted = predicted_for(scene, pose)
    tracks = empty_tracks(scene)
    tracks[1].last_diameter_px = 18.0
    # Candidate at marker 1's location but with wildly different size.
    candidates = scene.candidates(pose, dropout={1}, extra=[predicted[1]], diameter_px=18.0)
    # Replace the extra blob's diameter: rebuild with a huge diameter at pos 1.
    big = scene.candidates(pose, dropout={1, 2, 3, 4, 5}, extra=[predicted[1]], diameter_px=60.0)
    candidates = [c for c in candidates if abs(c.u - predicted[1][0]) > 1.0] + big
    result = associate(candidates, predicted, tracks, CFG)
    assert 1 not in result.observations


def test_snap_to_candidate():
    scene = SyntheticScene()
    pose = scene.pose()
    candidates = scene.candidates(pose)
    truth = scene.project(pose)
    u, v = truth[3]
    cand = snap_to_candidate(u + 10.0, v - 8.0, candidates, max_distance_px=60.0)
    assert cand is not None
    assert abs(cand.u - u) < 1.0 and abs(cand.v - v) < 1.0
    # A click far from every blob snaps to nothing.
    assert snap_to_candidate(10.0, 10.0, candidates, max_distance_px=60.0) is None
