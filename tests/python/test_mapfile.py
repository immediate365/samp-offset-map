import copy

import yaml
from sampmap.build import lifecycle, render_docs
from sampmap.fmt import format_doc
from sampmap.mapfile import load_sources, map_files, validate_doc
from sampmap.versions import load_versions

REL = "map/classes/CExample.yaml"


def problems(doc, versions):
    return [str(p) for p in validate_doc(doc, REL, versions, load_sources())]


def test_sample_is_valid(sample_doc, versions):
    assert problems(sample_doc, versions) == []


def test_missing_version_is_reported(sample_doc, versions):
    del sample_doc["functions"][0]["versions"][versions[-1]]
    assert any(f"version {versions[-1]} missing" in p for p in problems(sample_doc, versions))


def test_unknown_version_is_reported(sample_doc, versions):
    sample_doc["functions"][0]["versions"]["0.3.9-R9"] = {"status": "unknown"}
    assert any("unknown version" in p for p in problems(sample_doc, versions))


def test_order_is_enforced(sample_doc, versions):
    per = sample_doc["functions"][0]["versions"]
    sample_doc["functions"][0]["versions"] = dict(reversed(list(per.items())))
    assert any("registry order" in p for p in problems(sample_doc, versions))


def test_reference_cannot_be_verified(sample_doc, versions):
    e = sample_doc["functions"][0]["versions"][versions[0]]
    e["confidence"] = "verified"
    e["evidence"] = "x"
    assert any("cannot be 'verified'" in p for p in problems(sample_doc, versions))


def test_verified_needs_evidence(sample_doc, versions):
    del sample_doc["functions"][0]["versions"][versions[1]]["evidence"]
    assert any("need 'evidence'" in p for p in problems(sample_doc, versions))


def test_schema_rejects_typos(sample_doc, versions):
    sample_doc["functions"][0]["versions"][versions[0]]["confidance"] = "likely"
    assert problems(sample_doc, versions)


def test_entry_cannot_mix_status_and_value(sample_doc, versions):
    sample_doc["functions"][0]["versions"][versions[2]] = {"status": "absent", "rva": 1}
    assert problems(sample_doc, versions)


def test_file_name_must_match(sample_doc, versions):
    sample_doc["name"] = "COther"
    assert any("must be named" in p for p in problems(sample_doc, versions))


def test_duplicate_names(sample_doc, versions):
    sample_doc["functions"].append(copy.deepcopy(sample_doc["functions"][0]))
    assert any("duplicate name" in p for p in problems(sample_doc, versions))


def test_format_round_trip_and_idempotent(sample_doc, versions):
    text = format_doc(sample_doc, versions, "../../schema/map-file.schema.json")
    assert yaml.safe_load(text) == sample_doc
    assert format_doc(yaml.safe_load(text), versions, "../../schema/map-file.schema.json") == text
    assert "rva: 0x64010" in text
    # one line per version keeps PR diffs small
    assert sum(1 for line in text.splitlines() if line.strip().startswith(versions[0] + ":")) == 3


def test_lifecycle_added_and_removed():
    vs = [v for v in load_versions() if v.raw["branch"] == "0.3.7"]
    ids = [v.id for v in vs]
    present = {"rva": 1, "confidence": "likely", "method": "manual"}
    per = {i: {"status": "absent"} for i in ids}
    for i in ids[1:4]:
        per[i] = present
    lc = lifecycle(per, vs)["0.3.7"]
    assert lc == {"added_in": ids[1], "removed_in": ids[4]}


def test_docs_render(sample_doc, versions):
    model = {
        "versions": [v.raw for v in load_versions()],
        "types": {
            "CExample": {
                "kind": "class",
                "description": "d",
                "file": REL,
                "size": sample_doc["size"],
            }
        },
        "items": {
            "CExample::AddEntry": {
                "type_name": "CExample",
                "section": "functions",
                **{k: v for k, v in sample_doc["functions"][0].items()},
            }
        },
    }
    pages = render_docs(model)
    page = pages["CExample.md"]
    assert "| `AddEntry` | `0x64010` ~ |" in page
    assert "(AddEntryRenamed)" in page
    assert "CExample" in pages["README.md"]


def test_names_unique_across_sections(sample_doc, versions):
    clash = copy.deepcopy(sample_doc["members"][0])
    clash["name"] = "AddEntry"  # same as the function: both would be CExample::AddEntry
    sample_doc["members"].append(clash)
    assert any("also in functions" in p for p in problems(sample_doc, versions))


def _members(versions, *specs):
    out = []
    for name, off, extra in specs:
        per = {v: {"status": "unknown"} for v in versions}
        per[versions[0]] = {"offset": off, "confidence": "unverified", "method": "manual"}
        out.append({"name": name, "description": "d", "type": "int", "versions": per} | extra)
    return {"name": "CExample", "members": out}


def test_two_members_at_one_offset_are_reported(versions):
    from sampmap.mapfile import _shared_values

    doc = _members(versions, ("m_a", 4, {}), ("m_b", 4, {}))
    assert _shared_values(doc, "x.yaml", {})
    # nested members and declared unions may share an offset
    doc = _members(versions, ("m_s", 4, {}), ("m_s.m_x", 4, {}))
    assert not _shared_values(doc, "x.yaml", {})
    doc = _members(versions, ("m_a", 4, {"overlaps": ["m_b"]}), ("m_b", 4, {"overlaps": ["m_a"]}))
    assert not _shared_values(doc, "x.yaml", {})


def test_changes_report_lists_confirmed_differences(versions):
    from sampmap.build import render_changes

    a, b = versions[0], versions[1]
    per = {v: {"status": "unknown"} for v in versions}
    per[a] = {"offset": 4, "confidence": "verified"}
    per[b] = {"offset": 8, "confidence": "verified", "name": "m_new"}
    model = {
        "versions": [{"id": v, "branch": "0.3.7"} for v in versions],
        "types": {"CExample": {"kind": "class"}},
        "items": {"CExample::m_x": {"type_name": "CExample", "section": "members",
                                     "name": "m_x", "type": "int", "versions": per}},
    }  # fmt: skip
    text = render_changes(model)
    assert f"## {a} → {b}" in text
    assert "`m_x`: offset `0x4` → `0x8`; named `m_x` → `m_new`" in text


def test_map_files_come_in_the_same_order_on_every_system(tmp_path):
    for name in ("CDialog", "CDXUTListBox", "CDeathWindow", "Commands", "CPed"):
        (tmp_path / f"{name}.yaml").write_text("", encoding="utf-8")
    names = [p.stem for p in map_files(tmp_path)]
    assert names == ["CDeathWindow", "CDialog", "CDXUTListBox", "Commands", "CPed"]
