"""Canonical formatter for map files.

Every map file has exactly one canonical text form, so diffs in pull requests only ever
show real changes: fixed key order, versions in registry order, one line per version,
addresses in upper-case hex. CI runs `sampmap fmt --check`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from . import MAP_DIR
from .mapfile import SECTIONS, load, map_files
from .versions import version_ids

TOP_KEYS = ["name", "kind", "description", "aliases", "sources", "notes", "size", *SECTIONS]
ITEM_KEYS = [
    "name", "description", "aliases", "type", "signature", "overlaps", "notes", "versions"
]  # fmt: skip
ENTRY_KEYS = [
    "status",
    "rva",
    "offset",
    "value",
    "name",
    "type",
    "signature",
    "confidence",
    "method",
    "source",
    "evidence",
    "note",
]
HEX_KEYS = {"rva", "offset"}
_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*$")
_PLAIN_BLOCK = re.compile(r"^[A-Za-z_(][A-Za-z0-9_ .,()'*&/\-]*[A-Za-z0-9_.)*&]$")
_RESERVED = {"true", "false", "yes", "no", "on", "off", "null", "y", "n", "~"}


def _str(s: str, block: bool = False) -> str:
    pat = _PLAIN_BLOCK if block else _PLAIN
    if pat.match(s) and s.lower() not in _RESERVED:
        return s
    return json.dumps(s, ensure_ascii=False)


def _scalar(key: str, v, hex_value: bool = False) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return f"0x{v:X}" if (key in HEX_KEYS or (key == "value" and hex_value)) else str(v)
    return _str(str(v))


def _entry(e: dict, hex_value: bool) -> str:
    keys = [k for k in ENTRY_KEYS if k in e] + sorted(k for k in e if k not in ENTRY_KEYS)
    return "{" + ", ".join(f"{k}: {_scalar(k, e[k], hex_value)}" for k in keys) + "}"


def _per_version(per: dict, versions: list[str], indent: str, hex_value: bool) -> list[str]:
    order = [v for v in versions if v in per] + [v for v in per if v not in versions]
    return [f"{indent}{v}: {_entry(per[v], hex_value)}" for v in order]


def _list(xs: list) -> str:
    return "[" + ", ".join(_str(str(x)) for x in xs) + "]"


def format_doc(doc: dict, versions: list[str], schema_ref: str) -> str:
    out = [f"# yaml-language-server: $schema={schema_ref}"]
    for key in [k for k in TOP_KEYS if k in doc] + sorted(k for k in doc if k not in TOP_KEYS):
        val = doc[key]
        if key == "size":
            out.append("size:")
            out += _per_version(val, versions, "  ", hex_value=True)
        elif key in SECTIONS:
            out.append(f"{key}:")
            for item in val or []:
                first = True
                ikeys = [k for k in ITEM_KEYS if k in item]
                ikeys += sorted(k for k in item if k not in ITEM_KEYS)
                for ik in ikeys:
                    prefix = "- " if first else "  "
                    first = False
                    iv = item[ik]
                    if ik == "versions":
                        out.append(f"{prefix}versions:")
                        out += _per_version(iv, versions, "    ", hex_value=False)
                    elif isinstance(iv, list):
                        out.append(f"{prefix}{ik}: {_list(iv)}")
                    else:
                        out.append(f"{prefix}{ik}: {_str(str(iv), block=True)}")
        elif isinstance(val, list):
            out.append(f"{key}: {_list(val)}")
        else:
            out.append(f"{key}: {_str(str(val), block=True)}")
    return "\n".join(out) + "\n"


def schema_ref_for(path: Path) -> str:
    """Relative link from a map file to the schema, based on its depth under map/ (so it does
    not depend on where the checkout lives)."""
    parts = path.parts
    i = max(idx for idx, p in enumerate(parts) if p == MAP_DIR.name)
    return "../" * (len(parts) - i - 1) + "schema/map-file.schema.json"


def format_file(path: Path, versions: list[str]) -> tuple[str, str]:
    original = path.read_text(encoding="utf-8")
    doc = load(path)
    text = format_doc(doc, versions, schema_ref_for(path))
    if yaml.safe_load(text) != doc:  # the formatter must never change meaning
        raise RuntimeError(f"formatter round-trip mismatch for {path}")
    return original, text


def run(check: bool, root: Path = MAP_DIR) -> list[Path]:
    versions = version_ids()
    changed = []
    for path in map_files(root):
        original, text = format_file(path, versions)
        if original != text:
            changed.append(path)
            if not check:
                path.write_text(text, encoding="utf-8", newline="\n")
    return changed
