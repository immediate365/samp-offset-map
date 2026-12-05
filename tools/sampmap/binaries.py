"""Copy samp.dll builds out of the open.mp launcher into ./binaries (read-only on the source).

The launcher folder is never written to: files are opened for reading only, and the
source is hashed both before and after copying so an in-flight change would be noticed.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import BINARIES_DIR
from .pe import sha256_file
from .versions import load_versions


def default_launcher_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
    return Path(base) / "mp.open.launcher" / "samp"


def copy_binaries(source: Path, dest: Path = BINARIES_DIR, force: bool = False) -> list[dict]:
    source, dest = source.resolve(), dest.resolve()
    if dest == source or source in dest.parents:
        raise SystemExit(f"refusing to copy into the source tree: {dest}")
    results = []
    for v in load_versions():
        src = source / v.folder / "samp.dll"
        if not src.is_file():
            results.append({"version": v.id, "status": "missing", "source": str(src)})
            continue
        dst = dest / v.id / "samp.dll"
        before = sha256_file(src)
        if dst.exists() and not force:
            existing = sha256_file(dst)
            status = "unchanged" if existing == before else "differs (use --force)"
            results.append({"version": v.id, "status": status, "sha256": before})
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        with src.open("rb") as fin, dst.open("wb") as fout:
            shutil.copyfileobj(fin, fout)
        after_src, copied = sha256_file(src), sha256_file(dst)
        if not (before == after_src == copied):
            dst.unlink()
            raise SystemExit(f"hash mismatch while copying {v.id}; copy discarded")
        results.append(
            {
                "version": v.id,
                "status": "copied",
                "sha256": copied,
                "source": str(src),
                "copied_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        )
    dest.mkdir(parents=True, exist_ok=True)
    manifest = dest / "manifest.json"
    old = json.loads(manifest.read_text()) if manifest.exists() else {}
    for r in results:
        if r["status"] == "copied":
            old[r["version"]] = r
    manifest.write_text(json.dumps(old, indent=2) + "\n")
    return results


def verify_binaries(dest: Path = BINARIES_DIR) -> list[tuple[str, bool, str]]:
    """Check local copies against the sha256 recorded in data/versions.yaml."""
    out = []
    for v in load_versions():
        dll = dest / v.id / "samp.dll"
        expected = v.raw.get("fingerprint", {}).get("sha256")
        if not dll.is_file():
            out.append((v.id, False, "not present"))
        elif expected is None:
            out.append((v.id, False, "no fingerprint recorded"))
        else:
            actual = sha256_file(dll)
            out.append((v.id, actual == expected, actual))
    return out
