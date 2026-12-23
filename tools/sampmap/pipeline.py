"""Run data/pipeline.yaml: matching steps, then verification until it reaches a fixed point."""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import yaml

from . import DATA_DIR, MAP_DIR
from .fmt import format_doc, schema_ref_for
from .mapfile import SECTIONS, load, map_files
from .match import match
from .verify import verify
from .versions import version_ids

MAX_ROUNDS = 4


def snapshot(root: Path) -> dict[Path, str]:
    return {p: p.read_text(encoding="utf-8") for p in sorted(root.rglob("*.yaml"))}


def run(sampapi: Path | None, root: Path = MAP_DIR, log=print, jobs: int = 1) -> None:
    """Match steps then verification, repeated until a whole pass changes nothing. Later steps
    add function pairs that earlier steps use as evidence, so one pass is not a fixed point;
    repeating makes the result idempotent (re-running on it changes nothing).

    With `jobs` > 1 a verification round checks that many builds at once (see verify_round)."""
    plan = yaml.safe_load((DATA_DIR / "pipeline.yaml").read_text(encoding="utf-8"))
    for npass in range(1, MAX_ROUNDS + 1):
        start = snapshot(root)
        for step in plan.get("match") or []:
            src, dst = step[0], step[1]
            challenge = "challenge" in step[2:]
            stats = match(src, dst, root, challenge)
            log(f"pass {npass}: match {src} -> {dst}{' (challenge)' if challenge else ''}: "
                + _summary(stats))  # fmt: skip
        _verify_to_fixpoint(plan, sampapi, root, log, npass, jobs)
        if snapshot(root) == start:
            log(f"stable after {npass} pass(es)")
            return
    raise SystemExit(f"the pipeline did not stabilise in {MAX_ROUNDS} passes")


def _verify_to_fixpoint(
    plan: dict, sampapi: Path | None, root: Path, log, npass: int, jobs: int
) -> None:
    for rnd in range(1, MAX_ROUNDS + 1):
        before = snapshot(root)
        for vid, stats in verify_round(plan.get("verify") or [], sampapi, root, jobs):
            log(f"pass {npass}: verify {vid} (round {rnd}): " + _summary(stats))
        if snapshot(root) == before:
            return
    raise SystemExit(f"verification did not stabilise in {MAX_ROUNDS} rounds")


def verify_round(
    vids: list[str], sampapi: Path | None, root: Path, jobs: int = 1
) -> Iterator[tuple[str, dict]]:
    """Verifies every build once. One at a time, each build sees the previous ones' new results.
    With `jobs` > 1 each build is verified in its own copy of the map, so all of them see the map
    as it was before the round; then each build's own entries are merged back. A round that
    changes nothing means the same either way: no build has anything left to change."""
    if jobs <= 1:
        for vid in vids:
            yield vid, verify(vid, sampapi, root)
        return
    with tempfile.TemporaryDirectory(prefix="sampmap-") as tmp:
        # The folder must be called map/: the files link to the schema relative to it.
        copies = {vid: Path(tmp) / vid / MAP_DIR.name for vid in vids}
        for copy in copies.values():
            shutil.copytree(root, copy)
        with ProcessPoolExecutor(jobs) as pool:
            results = list(pool.map(verify, vids, [sampapi] * len(vids), copies.values()))
        merge_builds(root, copies)
    yield from zip(vids, results, strict=True)


def merge_builds(root: Path, copies: dict[str, Path]) -> None:
    """Takes each build's entries from that build's copy of the map; writes the changed files."""
    for path in map_files(root):
        doc = load(path)
        mine = dict(_entries(doc))
        for vid, copy in copies.items():
            for key, versions in _entries(load(copy / path.relative_to(root))):
                if vid in versions:
                    mine[key][vid] = versions[vid]
        text = format_doc(doc, version_ids(), schema_ref_for(path))
        if path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8", newline="\n")


def _entries(doc: dict) -> Iterator[tuple[tuple[str, ...], dict]]:
    for section in SECTIONS:
        for item in doc.get(section) or []:
            yield (section, item["name"]), item["versions"]
    if doc.get("size"):
        yield ("size",), doc["size"]


def _summary(stats: dict) -> str:
    parts = []
    for kind, counts in stats.items():
        if kind == "merged":
            parts.append(f"merged {len(counts)}")
        else:
            parts.append(kind + " " + "/".join(f"{k} {n}" for k, n in sorted(counts.items())))
    return "; ".join(parts) or "no changes"
