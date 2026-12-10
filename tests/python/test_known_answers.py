"""The map keeps the values that SAMP-API gets wrong corrected (data/known-answers.yaml)."""

import pytest
import yaml
from sampmap import DATA_DIR
from sampmap.mapfile import load, map_files

ANSWERS = yaml.safe_load((DATA_DIR / "known-answers.yaml").read_text(encoding="utf-8"))["answers"]
KEYS = {"functions": "rva", "globals": "rva", "members": "offset", "size": "value"}


@pytest.fixture(scope="module")
def docs():
    return {d["name"]: d for d in (load(p) for p in map_files())}


def _entry(docs, a):
    doc = docs[a["type"]]
    if a["section"] == "size":
        return doc["size"][a["version"]]
    item = next(i for i in doc[a["section"]] if i["name"] == a["item"])
    return item["versions"][a["version"]]


@pytest.mark.parametrize(
    "a", ANSWERS, ids=lambda a: f"{a['type']}::{a.get('item', 'sizeof')}@{a['version']}"
)
def test_known_answer(docs, a):
    e = _entry(docs, a)
    key = KEYS[a["section"]]
    assert e.get(key) == a["value"], f"map has {e.get(key)!r}, expected 0x{a['value']:X}"
    assert e.get("confidence") in ("verified", "likely")
