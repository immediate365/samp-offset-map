import copy

import yaml
from sampmap.build import lifecycle, render_docs
from sampmap.fmt import format_doc
from sampmap.mapfile import load_sources, validate_doc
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
