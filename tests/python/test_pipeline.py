"""Merging the builds verified at the same time (`sampmap pipeline --jobs`)."""

import shutil

from sampmap import MAP_DIR
from sampmap.fmt import format_doc, schema_ref_for
from sampmap.mapfile import load
from sampmap.pipeline import merge_builds, snapshot
from sampmap.versions import version_ids

R1, DL = "0.3.7-R1", "0.3.DL"


def _set(path, vid, evidence):
    doc = load(path)
    doc["functions"][0]["versions"][vid]["evidence"] = evidence
    path.write_text(
        format_doc(doc, version_ids(), schema_ref_for(path)), encoding="utf-8", newline="\n"
    )


def test_merge_takes_each_build_from_its_own_copy(tmp_path):
    root = tmp_path / "map"
    shutil.copytree(MAP_DIR, root)
    copies = {v: tmp_path / v / "map" for v in (R1, DL)}
    for c in copies.values():
        shutil.copytree(root, c)
    before = snapshot(root)
    merge_builds(root, copies)
    assert snapshot(root) == before  # nothing changed in the copies

    name = "classes/CChat.yaml"
    _set(copies[R1] / name, R1, "new R1")
    _set(copies[DL] / name, DL, "new DL")
    _set(copies[DL] / name, R1, "R1 as the DL copy has it: ignored")
    merge_builds(root, copies)
    after = snapshot(root)
    assert [p.name for p in after if after[p] != before[p]] == ["CChat.yaml"]
    versions = load(root / name)["functions"][0]["versions"]
    assert versions[R1]["evidence"] == "new R1"
    assert versions[DL]["evidence"] == "new DL"
