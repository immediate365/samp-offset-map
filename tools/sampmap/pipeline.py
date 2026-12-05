"""Run data/pipeline.yaml: matching steps, then verification until it reaches a fixed point."""

from __future__ import annotations

from pathlib import Path

import yaml

from . import DATA_DIR, MAP_DIR
from .match import match
from .verify import verify

MAX_ROUNDS = 4


def snapshot(root: Path) -> dict[Path, str]:
    return {p: p.read_text(encoding="utf-8") for p in sorted(root.rglob("*.yaml"))}


def run(sampapi: Path | None, root: Path = MAP_DIR, log=print) -> None:
    plan = yaml.safe_load((DATA_DIR / "pipeline.yaml").read_text(encoding="utf-8"))
    for src, dst in plan.get("match") or []:
        stats = match(src, dst, root)
        log(f"match {src} -> {dst}: " + _summary(stats))
    for rnd in range(1, MAX_ROUNDS + 1):
        before = snapshot(root)
        for vid in plan.get("verify") or []:
            stats = verify(vid, sampapi, root)
            log(f"verify {vid} (round {rnd}): " + _summary(stats))
        if snapshot(root) == before:
            log(f"stable after {rnd} round(s)")
            return
    raise SystemExit(f"verification did not stabilise in {MAX_ROUNDS} rounds")


def _summary(stats: dict) -> str:
    parts = []
    for kind, counts in stats.items():
        if kind == "merged":
            parts.append(f"merged {len(counts)}")
        else:
            parts.append(kind + " " + "/".join(f"{k} {n}" for k, n in sorted(counts.items())))
    return "; ".join(parts) or "no changes"
