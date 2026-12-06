"""Merge SAMP-API data for one build into map files (see sampapi.py for the extraction).

Merging rules (so re-running never destroys review work):

* new types / items are created with every version ``status: unknown`` except the imported one;
* an existing version entry is only replaced if it is ``status: unknown`` or still owned by the
  tooling (``method: reference`` from sampapi, or evidence starting with ``auto:``);
* descriptions, notes and other versions are never modified.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import yaml

from . import DATA_DIR, MAP_DIR
from .fmt import format_doc, schema_ref_for
from .mapfile import load
from .sampapi import (
    ApiClass,
    ApiFunction,
    Record,
    api_namespace,
    dump_layouts,
    load_classes,
    parse_layouts,
)
from .versions import version_ids

CLASS_DIR = MAP_DIR / "classes"


def sampapi_version_map() -> dict[str, str]:
    """SAMP-API version folder -> this project's version id."""
    src = yaml.safe_load((DATA_DIR / "sources.yaml").read_text(encoding="utf-8"))["sources"]
    return src["sampapi"]["version_map"]


def tool_owned(entry: dict) -> bool:
    if entry.get("status") == "unknown":
        return True
    if entry.get("method") == "reference" and entry.get("source") == "sampapi":
        return True
    return str(entry.get("evidence", "")).startswith("auto:")


def ref(value_key: str, value: int) -> dict:
    return {
        value_key: value,
        "confidence": "unverified",
        "method": "reference",
        "source": "sampapi",
    }


def _short(t: str) -> str:
    t = t.replace("const ", "").replace("*", "").replace("&", "").strip()
    return t.split("::")[-1].replace(" ", "_") or "arg"


def function_names(funcs: list[ApiFunction]) -> dict[int, str]:
    """Unique map names; overloads get a suffix from their first parameter type."""
    counts = Counter(f.name for f in funcs)
    names: dict[int, str] = {}
    for i, f in enumerate(funcs):
        if counts[f.name] == 1:
            names[i] = f.name
        else:
            names[i] = f.name if not f.params else f"{f.name}_{_short(f.params[0][0])}"
    return names


def global_name(cls: str, api_name: str, gtype: str) -> str:
    if gtype == f"{cls}*" and api_name.startswith("Ref"):
        return "Instance"
    return api_name[3:] if api_name.startswith("Ref") else api_name


def default_description(kind: str, owner: str, name: str, extra: str = "") -> str:
    base = {
        "function": f"{owner}::{name}.",
        "global": f"Global variable {owner}::{name}.",
        "member": f"Field {name} of {owner}.",
    }[kind]
    return f"{base} {extra}".strip() + " (Imported from SAMP-API; description pending.)"


def _merge_items(doc: dict, section: str, items: list[dict], vid: str, versions: list[str]):
    existing = {it["name"]: it for it in doc.get(section) or []}
    # Names that differ only in case (m_pGameUi / m_pGameUI) and aliases recorded by earlier
    # merges (`sampmap match`) are the same item; the name used in this build is kept as a
    # per-version `name`.
    folded: dict[str, dict] = {}
    alias_count = Counter(
        n.lower() for it in doc.get(section) or [] for n in it.get("aliases") or []
    )
    for it in doc.get(section) or []:
        for n in it.get("aliases") or []:
            if alias_count[n.lower()] == 1:  # overloads share their base name: ambiguous
                folded[n.lower()] = it
    for it in doc.get(section) or []:
        folded[it["name"].lower()] = it
    out = list(doc.get(section) or [])
    for new in items:
        cur = existing.get(new["name"]) or folded.get(new["name"].lower())
        if cur is None:
            per = {v: {"status": "unknown"} for v in versions}
            per[vid] = new["versions"][vid]
            new["versions"] = per
            out.append(new)
            existing[new["name"]] = folded[new["name"].lower()] = new
            continue
        cur.setdefault("versions", {})
        for v in versions:
            cur["versions"].setdefault(v, {"status": "unknown"})
        if tool_owned(cur["versions"][vid]):
            entry = dict(new["versions"][vid])
            if new["name"] != cur["name"]:
                entry["name"] = new["name"]
            for k in ("signature", "type"):  # record per-version differences
                if k in new and k in cur and new[k] != cur[k]:
                    entry[k] = new[k]
            cur["versions"][vid] = entry
        for k in ("signature", "type", "overlaps"):  # fill, never overwrite
            if k in new and k not in cur:
                cur[k] = new[k]
    if out:
        doc[section] = out


def corrections() -> list[dict]:
    path = DATA_DIR / "corrections.yaml"
    if not path.exists():
        return []
    return yaml.safe_load(path.read_text(encoding="utf-8")).get("corrections") or []


def apply_corrections(doc: dict, source: str, rules: list[dict] | None = None) -> None:
    """Drop per-version fields a source is known to get wrong (data/corrections.yaml)."""
    for c in corrections() if rules is None else rules:
        if c["type"] != doc["name"] or c["source"] != source:
            continue
        for it in doc.get(c["section"]) or []:
            if it["name"] == c["item"]:
                for entry in it["versions"].values():
                    for k in c["drop"]:
                        entry.pop(k, None)


def _doc_for(name: str, kind: str, description: str, versions: list[str]) -> tuple[Path, dict]:
    path = CLASS_DIR / f"{name}.yaml"
    if path.exists():
        doc = load(path)
    else:
        doc = {"name": name, "kind": kind, "description": description, "sources": ["sampapi"]}
    doc.setdefault("sources", [])
    if "sampapi" not in doc["sources"]:
        doc["sources"].append("sampapi")
    return path, doc


def _record_items(rec: Record, owner: str, vid: str) -> list[dict]:
    items = []
    for f in rec.fields:
        if f.type == "(anonymous)":
            continue  # its fields are listed with dotted names
        item = {
            "name": f.path,
            "description": default_description("member", owner, f.path),
            "type": f.type,
            "versions": {vid: ref("offset", f.offset)},
        }
        if f.bits:
            item["versions"][vid]["note"] = f"bitfield bits {f.bits}"
        items.append(item)
    # members at the same offset that do not nest are union alternatives
    by_off: dict[int, list[dict]] = {}
    for f, item in zip([f for f in rec.fields if f.type != "(anonymous)"], items, strict=True):
        if not f.bits:
            by_off.setdefault(f.offset, []).append(item)
    for group in by_off.values():
        names = [i["name"] for i in group]
        flat = [n for n in names if not any(n.startswith(o + ".") for o in names if o != n)]
        if len(flat) > 1:
            for i in group:
                if i["name"] in flat:
                    i["overlaps"] = [n for n in flat if n != i["name"]]
    return items


def import_sampapi(
    root: Path, api_version: str, classes: list[str], clang: str | None
) -> list[Path]:
    vmap = sampapi_version_map()
    if api_version not in vmap:
        raise SystemExit(f"{api_version} is not mapped in data/sources.yaml sampapi.version_map")
    vid = vmap[api_version]
    versions = version_ids()
    parsed: dict[str, ApiClass] = load_classes(root, api_version, classes)

    records: dict[str, Record] = {}
    if clang:
        nested = nested_record_names(root, api_version, classes)
        dump = dump_layouts(root / "include", api_version, classes + nested, clang)
        records = parse_layouts(dump, f"sampapi::{api_namespace(api_version)}::")

    written = []
    docs: dict[str, tuple[Path, dict]] = {}
    for cls in classes:
        docs[cls] = _doc_for(cls, "class", f"SA-MP class {cls}. (Description pending.)", versions)
        path, doc = docs[cls]
        api = parsed.get(cls)
        if api:
            names = function_names(api.functions)
            fitems = []
            for i, f in enumerate(api.functions):
                item = {
                    "name": names[i],
                    "description": default_description("function", cls, names[i]),
                    "signature": f.signature,
                    "versions": {vid: ref("rva", f.rva)},
                }
                if names[i] != f.name:
                    item["aliases"] = [f.name]
                fitems.append(item)
            gitems = []
            fnames = set(names.values())
            for g in api.globals:
                gname = global_name(cls, g.name, g.type)
                if gname in fnames:  # ids are Type::name: keep them unique across sections
                    gname += "Var"
                desc = (
                    f"Pointer to the global {cls} instance."
                    if gname == "Instance"
                    else default_description("global", cls, gname)
                )
                gitems.append(
                    {
                        "name": gname,
                        "description": desc,
                        "aliases": [g.name],
                        "type": g.type,
                        "versions": {vid: ref("rva", g.rva)},
                    }
                )
            _merge_items(doc, "globals", gitems, vid, versions)
            _merge_items(doc, "functions", fitems, vid, versions)
        for rname, rec in records.items():
            if rname != cls and not rname.startswith(cls + "::"):
                continue
            if rname == cls:
                target_path, target = path, doc
            else:
                dname = rname.replace("::", ".")
                docs[dname] = _doc_for(
                    dname, "struct", f"{rname}, nested in {cls}. (Description pending.)", versions
                )
                target_path, target = docs[dname]
            target.setdefault("size", {v: {"status": "unknown"} for v in versions})
            for v in versions:
                target["size"].setdefault(v, {"status": "unknown"})
            if tool_owned(target["size"][vid]):
                target["size"][vid] = ref("value", rec.size)
            _merge_items(target, "members", _record_items(rec, rname, vid), vid, versions)

    for path, doc in docs.values():
        apply_corrections(doc, "sampapi")
        path.parent.mkdir(parents=True, exist_ok=True)
        text = format_doc(doc, versions, schema_ref_for(path))
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8", newline="\n")
            written.append(path)
    return written


def nested_record_names(root: Path, api_version: str, classes: list[str]) -> list[str]:
    """Named structs declared directly inside the class bodies, e.g. CNetGame::Pools."""
    import re

    out = []
    for cls in classes:
        h = root / "include" / "sampapi" / api_version / f"{cls}.h"
        if not h.exists():
            continue
        for m in re.finditer(
            r"^ {4}(?:struct|class|union) (?:SAMPAPI_EXPORT )?(?!SAMPAPI_EXPORT)(\w+)\s*\{",
            h.read_text(),
            re.M,
        ):
            out.append(f"{cls}::{m.group(1)}")
    return out
