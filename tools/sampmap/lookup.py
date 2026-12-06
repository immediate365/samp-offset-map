"""`sampmap lookup`: what is at a hard-coded samp.dll address or member offset?

The first step of porting a mod (docs/porting-guide.md): turn the numbers it uses into map
items, which then give the value in every build. Works from the map files only (no binaries).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from . import MAP_DIR
from .mapfile import load, map_files
from .versions import load_versions, version_ids


@dataclass
class Hit:
    kind: str  # "exact", "inside", "correction"
    type_name: str
    item: dict
    section: str
    text: str


def _image_base(version: str) -> int:
    for v in load_versions():
        if v.id == version:
            return int(str(v.raw["fingerprint"]["image_base"]), 0)
    raise SystemExit(f"unknown version {version!r} (see data/versions.yaml)")


def lookup(
    version: str, value: int, type_name: str | None = None, root: Path = MAP_DIR
) -> list[Hit]:
    if version not in version_ids():
        raise SystemExit(f"unknown version {version!r} (see data/versions.yaml)")
    docs = [load(p) for p in map_files(root)]
    hits: list[Hit] = []
    if type_name is not None:
        return _members(docs, version, value, type_name)

    base = _image_base(version)
    rva = value - base if value >= base else value
    before: tuple[int, dict, dict] | None = None
    for d in docs:
        for section in ("functions", "globals"):
            for it in d.get(section) or []:
                e = it["versions"].get(version, {})
                note = str(e.get("note", ""))
                if re.search(rf"SAMP-API has 0x{rva:X}\b", note):
                    text = (
                        f"SAMP-API gives 0x{rva:X} for this, but that is wrong in {version}: "
                        f"the map has 0x{e['rva']:X} ({e['evidence']})"
                    )
                    hits.append(Hit("correction", d["name"], it, section, text))
                if "rva" not in e:
                    continue
                if e["rva"] == rva:
                    hits.append(Hit("exact", d["name"], it, section, "exact match"))
                elif section == "functions" and e["rva"] < rva:
                    if before is None or e["rva"] > before[0]:
                        before = (e["rva"], d, it)
    if not any(h.kind == "exact" for h in hits) and before is not None:
        start, d, it = before
        text = (
            f"no item starts here; the nearest mapped function before it starts "
            f"0x{rva - start:X} bytes earlier (the address may be inside it, or in an "
            "unmapped function after it)"
        )
        hits.append(Hit("inside", d["name"], it, "functions", text))
    return hits


def _members(docs, version: str, offset: int, type_name: str) -> list[Hit]:
    doc = next((d for d in docs if d["name"] == type_name), None)
    if doc is None:
        raise SystemExit(f"unknown type {type_name!r}")
    hits, best = [], None
    for it in doc.get("members") or []:
        e = it["versions"].get(version, {})
        if "offset" not in e:
            continue
        if e["offset"] == offset:
            hits.append(Hit("exact", type_name, it, "members", "exact match"))
        elif e["offset"] < offset and (best is None or e["offset"] > best[0]):
            best = (e["offset"], it)
    if not hits and best is not None:
        text = (
            f"no member starts here; it is 0x{offset - best[0]:X} bytes into the nearest "
            "member before it (an array element or a field of a struct?)"
        )
        hits.append(Hit("inside", type_name, best[1], "members", text))
    return hits


def describe(hit: Hit, versions: list[str]) -> str:
    it = hit.item
    key = "offset" if hit.section == "members" else "rva"
    lines = [f"{hit.type_name}::{it['name']}  ({hit.section[:-1]}; {hit.text})"]
    decl = it.get("signature") or it.get("type")
    if decl:
        lines.append(f"    {decl}")
    cpp_ns = hit.type_name.replace(".", "_")
    lines.append(f"    C++: sampcompat::off::{cpp_ns}::{_cpp_name(it['name'], hit.type_name)}")
    for v in versions:
        e = it["versions"].get(v, {"status": "unknown"})
        if "status" in e:
            cell = "not mapped yet" if e["status"] == "unknown" else "does not exist"
        else:
            cell = f"0x{e[key]:X}  {e['confidence']}"
            if "name" in e:
                cell += f"  (called {e['name']} there)"
        lines.append(f"    {v:<11} {cell}")
    return "\n".join(lines)


def _cpp_name(name: str, owner: str) -> str:
    from .build import cpp_ident

    return cpp_ident(name, owner)
