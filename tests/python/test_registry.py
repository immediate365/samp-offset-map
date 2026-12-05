import re

import pytest
from sampmap import BINARIES_DIR
from sampmap.binaries import verify_binaries
from sampmap.versions import load_versions


def test_registry_ids_and_keys_unique():
    vs = load_versions()
    assert len({v.id for v in vs}) == len(vs)
    assert len({v.key for v in vs}) == len(vs)
    for v in vs:
        assert re.fullmatch(r"[A-Z][A-Za-z0-9_]*", v.key), "key must be a valid C++ identifier"
        assert v.raw.get("branch")


def test_entry_points_unique():
    eps = [v.raw["fingerprint"]["entry_point_rva"] for v in load_versions()]
    assert len(set(eps)) == len(eps), "version detection relies on unique entry points"


@pytest.mark.skipif(not BINARIES_DIR.exists(), reason="local binaries/ not present (CI)")
def test_local_binaries_match_registry():
    bad = [(vid, info) for vid, ok, info in verify_binaries() if not ok]
    assert not bad
