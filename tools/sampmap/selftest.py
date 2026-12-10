"""Self-tests of the verification logic against the real builds.

`mutations()` plants realistic wrong values in a build, one at a time, and runs the same checks
`sampmap verify` runs. A wrong value that still comes out `verified` is a hole in the checks.
The kinds of wrong value are the mistakes actually found in imported data (docs/verification.md):

* functions: a look-alike (the most similar other mapped function), the next mapped function,
  the next unmapped function start
* globals: the neighbouring dword, another mapped global of the same type
* members: the nearest other member of the same width, the slot just past the member
* sizes: 4 bytes more or less

Nothing is written to the map.
"""

from __future__ import annotations

import copy
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from . import MAP_DIR
from .analysis import candidate_starts, element, similarity, type_size
from .mapfile import load, map_files
from .verify import (
    _build_context,
    check_function,
    check_global,
    check_member,
    check_nested_size,
    check_size,
    class_accesses,
    nested_accesses,
    owned,
)

LOOKALIKE_MIN = 0.75  # similarity at which another function counts as a look-alike


@dataclass
class Mutant:
    kind: str  # e.g. "function/look-alike"
    item: str  # "CChat::AddEntry"
    true: int
    wrong: int
    confidence: str  # what verification said about the wrong value
    evidence: str

    @property
    def survived(self) -> bool:
        return self.confidence == "verified"


def _verified(e: dict) -> bool:
    return owned(e) and e.get("confidence") == "verified"


def _with(item: dict, vid: str, key: str, value: int) -> dict:
    out = copy.deepcopy(item)
    out["versions"][vid] = {**out["versions"][vid], key: value}
    return out


def _function_mutants(ctx, docs, vid):
    b = ctx.binary
    mapped = {}  # rva -> id
    for _, d in docs:
        for f in d.get("functions") or []:
            e = f["versions"].get(vid, {})
            if "rva" in e:
                mapped[e["rva"]] = f"{d['name']}::{f['name']}"
    starts = sorted(mapped)
    fns = {r: ctx.fn(r) for r in starts}
    for _, d in docs:
        for f in d.get("functions") or []:
            e = f["versions"].get(vid, {})
            if not _verified(e):
                continue
            rva, me = e["rva"], fns[e["rva"]]
            wrong: dict[str, int] = {}
            n = len(me.insns)
            best, best_sim = None, LOOKALIKE_MIN
            for r in starts:
                o = fns[r]
                if r == rva or not o.insns or not (0.6 * n <= len(o.insns) <= 1.6 * n):
                    continue
                s = similarity(me, o)
                if s >= best_sim:
                    best, best_sim = r, s
            if best is not None:
                wrong["look-alike"] = best
            later = [r for r in starts if r > rva]
            if later:
                wrong["next mapped"] = later[0]
            end = rva + max(me.size, 1)
            for c in candidate_starts(b, end, end + 0x2000):
                if c not in mapped:
                    ok, _ = b.looks_like_function_start(c)
                    if ok:
                        wrong["next unmapped"] = c
                        break
            for why, w in wrong.items():
                res = check_function(ctx, d["name"], _with(f, vid, "rva", w), w)
                yield Mutant(
                    f"function/{why}",
                    f"{d['name']}::{f['name']}",
                    rva,
                    w,
                    res.confidence,
                    res.evidence,
                )


def _global_mutants(ctx, docs, vid):
    mapped = {}
    for _, d in docs:
        for g in d.get("globals") or []:
            e = g["versions"].get(vid, {})
            if "rva" in e:
                mapped[e["rva"]] = (g.get("type"), f"{d['name']}::{g['name']}")
    for _, d in docs:
        for g in d.get("globals") or []:
            e = g["versions"].get(vid, {})
            if not _verified(e):
                continue
            rva = e["rva"]
            wrong = {}
            for delta in (4, -4):
                if rva + delta not in mapped:
                    wrong[f"dword {'+' if delta > 0 else '-'}4"] = rva + delta
            same = [r for r, (t, _) in mapped.items() if r != rva and t == g.get("type")]
            if same:
                wrong["other global, same type"] = min(same, key=lambda r: abs(r - rva))
            for why, w in wrong.items():
                res = check_global(ctx, d["name"], _with(g, vid, "rva", w), w)
                yield Mutant(
                    f"global/{why}",
                    f"{d['name']}::{g['name']}",
                    rva,
                    w,
                    res.confidence,
                    res.evidence,
                )


def _width(t: str) -> int | None:
    base, count = element(t)
    return type_size(base) if count else type_size(t)


def _member_mutants(ctx, docs, vid):
    for _, d in docs:
        members = d.get("members") or []
        if not members:
            continue
        cls = d["name"]
        owner = cls.split(".")[0]
        if "." in cls:
            acc, via = nested_accesses(ctx, docs, owner, cls)
        else:
            acc, via = class_accesses(ctx, owner), cls
        offs = {}
        for m in members:
            e = m["versions"].get(vid, {})
            if "offset" in e:
                offs.setdefault(e["offset"], []).append(m)
        for m in members:
            e = m["versions"].get(vid, {})
            if not _verified(e):
                continue
            off, w = e["offset"], _width(m.get("type", ""))
            if not w:
                continue
            wrong = {}
            same = [
                o
                for o, ms in offs.items()
                if o != off and any(_width(x.get("type", "")) == w for x in ms)
            ]
            if same:
                wrong["nearest member, same width"] = min(same, key=lambda o: abs(o - off))
            past = off + (type_size(m.get("type", "")) or w)
            if past not in offs:
                wrong["slot after it"] = past
            for why, wv in wrong.items():
                res = check_member(_with(m, vid, "offset", wv), wv, acc, via, ctx, cls)
                yield Mutant(
                    f"member/{why}",
                    f"{cls}::{m['name']}",
                    off,
                    wv,
                    res.confidence,
                    res.evidence,
                )


def _size_mutants(ctx, docs, vid):
    for _, d in docs:
        e = (d.get("size") or {}).get(vid, {})
        if not _verified(e):
            continue
        for delta in (4, -4):
            wv = e["value"] + delta
            if "." in d["name"]:
                res = check_nested_size(ctx, docs, d["name"], wv)
            else:
                res = check_size(ctx, d["name"], wv)
            if res is None:
                continue
            yield Mutant(
                f"size/{delta:+d}",
                f"{d['name']}::sizeof",
                e["value"],
                wv,
                res.confidence,
                res.evidence,
            )


def mutations(vid: str, sampapi_root: Path | None, root: Path = MAP_DIR) -> list[Mutant]:
    docs = [(p, load(p)) for p in map_files(root)]
    ctx = _build_context(vid, docs, sampapi_root)
    out: list[Mutant] = []
    for gen in (_function_mutants, _global_mutants, _member_mutants, _size_mutants):
        out.extend(gen(ctx, docs, vid))
    return out


def summarize(results: dict[str, list[Mutant]]) -> str:
    lines = []
    totals: dict[str, Counter] = defaultdict(Counter)
    for muts in results.values():
        for m in muts:
            totals[m.kind][m.confidence] += 1
    lines.append(f"{'wrong value planted':<42} {'tried':>6} {'verified':>9} {'likely':>7}")
    for kind in sorted(totals):
        c = totals[kind]
        lines.append(f"{kind:<42} {sum(c.values()):>6} {c['verified']:>9} {c['likely']:>7}")
    return "\n".join(lines)


SAMPAPI_BUILDS = ["0.3.7-R1", "0.3.7-R3-1", "0.3.7-R5", "0.3.DL"]  # builds verified from SAMP-API


def run(vids: list[str] | None = None, evaluate_pairs: bool = True) -> int:
    """`sampmap selftest`: the checks that need ./binaries. Plants wrong values in every build
    (none may come out verified), then re-derives each SAMP-API build from each other one with
    the matcher (none may come out wrong). Returns the number of failures."""
    from .match import evaluate
    from .versions import version_ids

    failures = 0
    results = {}
    for vid in vids or version_ids():
        results[vid] = mutations(vid, None)
        bad = [m for m in results[vid] if m.survived]
        failures += len(bad)
        print(f"{vid:<12} {len(results[vid]):>5} wrong values planted, {len(bad)} verified")
        for m in bad:
            print(f"    {m.kind} {m.item}: 0x{m.true:X} -> 0x{m.wrong:X}  [{m.evidence}]")
    print()
    print(summarize(results))
    if evaluate_pairs:
        print()
        for src in SAMPAPI_BUILDS:
            for dst in SAMPAPI_BUILDS:
                if src == dst:
                    continue
                res = evaluate(src, dst)
                wrong = res.get("wrong", {})
                failures += sum(wrong.values())
                right = sum(c["correct"] for k, c in res.items() if k != "wrong")
                print(f"match {src:>10} -> {dst:<10} {right:>4} right, {len(wrong)} wrong")
                for what in wrong:
                    print(f"    {what}")
    print()
    print("selftest:", "OK" if not failures else f"{failures} failure(s)")
    return failures
