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
    """Match steps then verification, repeated until a whole pass changes nothing. Later steps
    add function pairs that earlier steps use as evidence, so one pass is not a fixed point;
    repeating makes the result idempotent (re-running on it changes nothing)."""
    plan = yaml.safe_load((DATA_DIR / "pipeline.yaml").read_text(encoding="utf-8"))
    for npass in range(1, MAX_ROUNDS + 1):
        start = snapshot(root)
        for step in plan.get("match") or []:
            src, dst = step[0], step[1]
            challenge = "challenge" in step[2:]
            stats = match(src, dst, root, challenge)
            log(f"pass {npass}: match {src} -> {dst}{' (challenge)' if challenge else ''}: "
                + _summary(stats))  # fmt: skip
        _verify_to_fixpoint(plan, sampapi, root, log, npass)
        if snapshot(root) == start:
            log(f"stable after {npass} pass(es)")
            return
    raise SystemExit(f"the pipeline did not stabilise in {MAX_ROUNDS} passes")


def _verify_to_fixpoint(plan: dict, sampapi: Path | None, root: Path, log, npass: int) -> None:
    for rnd in range(1, MAX_ROUNDS + 1):
        before = snapshot(root)
        for vid in plan.get("verify") or []:
            stats = verify(vid, sampapi, root)
            log(f"pass {npass}: verify {vid} (round {rnd}): " + _summary(stats))
        if snapshot(root) == before:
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
