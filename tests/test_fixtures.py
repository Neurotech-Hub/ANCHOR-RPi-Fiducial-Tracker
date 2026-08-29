"""Unit tests for fixture discovery and file-source pingpong indexing."""

from pathlib import Path

import pytest

from headtrack.camera.capture import _pingpong_index
from headtrack.camera.fixtures import list_fixtures, resolve_fixture

_HAS_SMOOTH = (Path("tests/fixtures/set_v1_smooth") / "frame_0000.png").is_file()


def test_pingpong_index_no_endpoint_dwell():
    n = 30
    cycle = 2 * (n - 1)
    seq = [_pingpong_index(i, n) for i in range(1, cycle + 1)]
    assert seq[:n] == list(range(n))  # 0..29
    assert seq[n:] == list(range(n - 2, 0, -1))  # 28..1
    # Next cycle starts at 0 (no duplicated endpoint dwell).
    assert _pingpong_index(cycle + 1, n) == 0
    assert _pingpong_index(cycle, n) == 1


@pytest.mark.skipif(not _HAS_SMOOTH, reason="run: bash tests/fixtures/regenerate.sh")
def test_list_fixtures_finds_set_v1_smooth():
    fixtures = list_fixtures(Path("tests/fixtures"))
    ids = [f["id"] for f in fixtures]
    assert "set_v1_smooth" in ids
    entry = resolve_fixture("set_v1_smooth", Path("tests/fixtures"))
    assert entry["frame_count"] == 60
    assert "frame_*.png" in entry["pattern"]
