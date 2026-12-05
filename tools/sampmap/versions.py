"""The version registry (data/versions.yaml).

Every SA-MP build the project knows about is listed there, in canonical order.
Adding a new SA-MP version means adding one entry to that file; nothing else in
the map format needs to change.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from . import VERSIONS_FILE


@dataclass(frozen=True)
class Version:
    id: str  # canonical id used as the key everywhere in the map, e.g. "0.3.7-R1"
    key: str  # short identifier for code / C++ enums, e.g. "R1"
    folder: str  # subfolder name in the launcher's samp\ directory
    raw: dict  # the full registry entry


def load_registry(path: Path = VERSIONS_FILE) -> dict:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


HEADER = """# Registry of every SA-MP client build covered by the offset map, in canonical order.
# Map files must list every version here (or mark it unknown/absent) for every entry.
# To add a new SA-MP version: append an entry (id, key, folder), copy its samp.dll with
# `sampmap copy`, then run `sampmap fingerprint`. The `fingerprint` block is generated.
# `branch` groups builds of one release line (0.3.7, 0.3.DL); "added in"/"removed in" are
# computed within a branch, in registry order. `community_names` records what other projects
# call the same build (confirmed by address matching, see data/sources.yaml).
"""


def save_registry(reg: dict, path: Path = VERSIONS_FILE) -> None:
    text = HEADER + yaml.safe_dump(reg, sort_keys=False, allow_unicode=True, width=100)
    path.write_text(text, encoding="utf-8", newline="\n")


def load_versions(path: Path = VERSIONS_FILE) -> list[Version]:
    reg = load_registry(path)
    return [
        Version(id=v["id"], key=v["key"], folder=v.get("folder", v["id"]), raw=v)
        for v in reg["versions"]
    ]


def version_ids(path: Path = VERSIONS_FILE) -> list[str]:
    return [v.id for v in load_versions(path)]
