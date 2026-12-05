"""Write PE fingerprints of the local binaries into data/versions.yaml."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from . import BINARIES_DIR
from .pe import fingerprint
from .versions import load_registry, save_registry


def hexify(fp: dict) -> dict:
    out = dict(fp)
    for k in ("entry_point_rva", "image_base", "size_of_image", "checksum"):
        out[k] = f"0x{out[k]:X}"
    out["sections"] = [
        {
            "name": s["name"],
            "rva": f"0x{s['virtual_address']:X}",
            "virtual_size": f"0x{s['virtual_size']:X}",
            "raw_size": f"0x{s['raw_size']:X}",
            "entropy": s["entropy"],
        }
        for s in fp["sections"]
    ]
    return out


def update_fingerprints(binaries: Path = BINARIES_DIR) -> list[str]:
    reg = load_registry()
    updated = []
    for entry in reg["versions"]:
        dll = binaries / entry["id"] / "samp.dll"
        if not dll.is_file():
            continue
        fp = hexify(asdict(fingerprint(dll)))
        if entry.get("fingerprint") != fp:
            entry["fingerprint"] = fp
            updated.append(entry["id"])
    save_registry(reg)
    return updated
