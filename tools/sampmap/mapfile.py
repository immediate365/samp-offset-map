"""Loading, validating and formatting offset-map files (map/**/*.yaml)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from . import DATA_DIR, MAP_DIR, SCHEMA_DIR
from .versions import version_ids

SECTIONS = {  # section name -> key holding the per-version value
    "globals": "rva",
    "functions": "rva",
    "members": "offset",
    "values": "value",
}
VERSIONED_KINDS = ("size",)
# The C parser reads the same data about 8 times faster; not every PyYAML build has it.
LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


@dataclass
class Problem:
    file: str
    where: str
    message: str

    def __str__(self) -> str:
        loc = f"{self.file}: {self.where}" if self.where else self.file
        return f"{loc}: {self.message}"


def map_files(root: Path = MAP_DIR) -> list[Path]:
    # Ignoring case, on every system: Windows paths sort that way by themselves, others do not, and
    # the order ends up in offsets.json.
    return sorted(root.rglob("*.yaml"), key=lambda p: [part.lower() for part in p.parts])


def load(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return yaml.load(f, Loader=LOADER) or {}


def schema_validator() -> Draft202012Validator:
    schema = json.loads((SCHEMA_DIR / "map-file.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema)


def load_sources() -> dict:
    with (DATA_DIR / "sources.yaml").open(encoding="utf-8") as f:
        return yaml.safe_load(f)["sources"]


def iter_versioned(doc: dict) -> Iterator[tuple[str, str, dict]]:
    """Yield (location, value-key, per-version mapping) for everything versioned in a file."""
    if "size" in doc:
        yield "size", "value", doc["size"]
    for section, key in SECTIONS.items():
        for i, item in enumerate(doc.get(section) or []):
            yield f"{section}[{i}] {item.get('name', '?')}", key, item.get("versions") or {}


def validate_doc(doc: dict, rel: str, versions: list[str], sources: dict) -> list[Problem]:
    problems = [
        Problem(rel, "/".join(map(str, e.absolute_path)), e.message)
        for e in sorted(schema_validator().iter_errors(doc), key=lambda e: list(e.absolute_path))
    ]
    if problems:
        return problems  # semantic checks assume a schema-valid document

    if Path(rel).stem != doc["name"]:
        problems.append(Problem(rel, "name", f"file must be named {doc['name']}.yaml"))
    for s in doc.get("sources") or []:
        if s not in sources:
            problems.append(Problem(rel, "sources", f"unknown source {s!r}"))

    seen: dict[str, str] = {}  # ids are Type::name, so names are unique across sections
    for section in SECTIONS:
        for item in doc.get(section) or []:
            if item["name"] in seen:
                where = "" if seen[item["name"]] == section else f" (also in {seen[item['name']]})"
                problems.append(Problem(rel, section, f"duplicate name {item['name']!r}{where}"))
            seen[item["name"]] = section

    for where, _key, per in iter_versioned(doc):
        listed = list(per)
        for v in versions:
            if v not in per:
                msg = f"version {v} missing (give a value or status: unknown/absent)"
                problems.append(Problem(rel, where, msg))
        for v in listed:
            if v not in versions:
                msg = f"unknown version {v!r} (not in data/versions.yaml)"
                problems.append(Problem(rel, where, msg))
        if [v for v in listed if v in versions] != [v for v in versions if v in per]:
            problems.append(Problem(rel, where, "versions must be listed in registry order"))
        for v, e in per.items():
            if "status" in e:
                continue
            if e.get("source") and e["source"] not in sources:
                problems.append(Problem(rel, f"{where} {v}", f"unknown source {e['source']!r}"))
            if e["method"] == "reference" and e["confidence"] == "verified":
                problems.append(
                    Problem(
                        rel,
                        f"{where} {v}",
                        "method 'reference' cannot be 'verified'; "
                        "record how it was checked against the binary",
                    )
                )
            if e["method"] == "reference" and not e.get("source"):
                msg = "method 'reference' requires 'source'"
                problems.append(Problem(rel, f"{where} {v}", msg))
            if e["confidence"] == "verified" and not e.get("evidence") and e["method"] != "manual":
                problems.append(Problem(rel, f"{where} {v}", "'verified' entries need 'evidence'"))
    return problems


def validate_all(root: Path = MAP_DIR) -> list[Problem]:
    versions, sources = version_ids(), load_sources()
    problems: list[Problem] = []
    names: dict[str, str] = {}
    owners: dict[tuple[str, str, int], list[tuple[str, str]]] = {}  # (version, section, value)
    for path in map_files(root):
        rel = path.relative_to(root.parent).as_posix()
        try:
            doc = load(path)
        except yaml.YAMLError as e:
            problems.append(Problem(rel, "", f"YAML error: {e}"))
            continue
        problems += validate_doc(doc, rel, versions, sources)
        name = doc.get("name")
        if name in names:
            problems.append(Problem(rel, "name", f"{name!r} already defined in {names[name]}"))
        names[name] = rel
        if not any(pr.file == rel for pr in problems):
            problems += _shared_values(doc, rel, owners)
    for (v, section, value), ids in sorted(owners.items()):
        if section != "members" and len(ids) > 1:
            msg = f"{v}: {', '.join(i for _, i in ids)} all at 0x{value:X}"
            problems.append(Problem(ids[0][0], section, msg))
    return problems


def _shared_values(doc: dict, rel: str, owners: dict) -> list[Problem]:
    """Record function/global addresses (checked across files by the caller) and report two
    members of one type at the same offset in one build: one of them is mislabelled. Members
    that nest (`m_head` / `m_head.m_direction`) and bitfields may share an offset."""
    out = []
    for section, key in SECTIONS.items():
        for item in doc.get(section) or []:
            for v, e in (item.get("versions") or {}).items():
                if key in e and "bitfield" not in str(e.get("note", "")):
                    owners.setdefault((v, section, e[key]), []).append(
                        (rel, f"{doc['name']}::{item['name']}")
                    )
    for (v, section, value), ids in owners.items():
        if section != "members" or len(ids) < 2 or ids[-1][0] != rel:
            continue
        names = [i.split("::", 1)[1] for r, i in ids if r == rel]
        nested = {n for n in names for o in names if o != n and n.startswith(o + ".")}
        flat = [n for n in names if n not in nested]
        unions = {n: set(m.get("overlaps") or []) for m in doc.get("members") or []
                  for n in [m["name"]]}  # fmt: skip
        flat = [n for n in flat if not unions.get(n, set()) & set(flat)]
        if len(flat) > 1:
            out.append(Problem(rel, "members", f"{v}: {', '.join(flat)} all at offset 0x{value:X}"))
    return out
