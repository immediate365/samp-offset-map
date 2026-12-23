"""Cross-build checks that tell an item apart from its neighbours and look-alikes.

Per-build checks ("this looks like a function with the right ABI", "something of this width is
accessed at this offset") pass for a wrong value as easily as for the right one when the wrong
value is a look-alike: a sibling function, the next global, the neighbouring field. The checks
here ask the competing question:

* functions: is the candidate the *best* match for the item's code in the other build, in both
  directions, ahead of every other mapped function and every function near it?
* globals and members: does the *same instruction*, in the same function of another build, use
  the item's value in that build?

Values in another build that were derived from this build by matching are not used: they would
only echo this build back. See docs/verification.md ("Telling look-alikes apart").
"""

from __future__ import annotations

import bisect
import re
from collections import Counter
from difflib import SequenceMatcher

from . import BINARIES_DIR
from .analysis import (
    Function,
    align,
    candidate_starts,
    detail,
    element,
    pointer_member_accesses,
    shape,
    similarity,
    type_size,
)

MARGIN = 0.02  # a competitor scoring within this of the candidate makes the match ambiguous
NEAR = 0x400  # reverse search window around the candidate and around its predicted address
AGREEMENT = 0.85  # share of aligned instructions that must agree (members, globals)

_MEM = re.compile(r"\[(\w+|-)\+([\w-]+)\*(\d)\+([0-9a-f]+|A)\](\d+)")
FRAME_REGS = {"esp", "ebp"}  # stack slots: their offsets are kept as they are


def _layout(ctx, cls: str) -> tuple[list, dict[int, tuple[str, list]]]:
    """A build's layout of `cls`, as (offset, size, name) lists sorted by offset: the class's
    own members, and per pointer member the members of the struct it points to."""
    key = ("layout", ctx.vid, cls)
    if key in ctx.memo:
        return ctx.memo[key]
    types = {d["name"]: d for _, d in ctx.docs}

    def members(name: str) -> list:
        out = []
        for m in (types.get(name) or {}).get("members") or []:
            e = m["versions"].get(ctx.vid, {})
            if "offset" in e:
                out.append((e["offset"], type_size(m.get("type", "")) or 1, m["name"]))
        return sorted(out)

    own = members(cls)
    ptrs = {}
    for m in (types.get(cls) or {}).get("members") or []:
        e = m["versions"].get(ctx.vid, {})
        base, _ = element(m.get("type", "").replace(f"{cls}::", ""))
        nested = f"{cls}.{base[:-1]}"
        if "offset" in e and base.endswith("*") and nested in types:
            ptrs[e["offset"]] = (base[:-1], members(nested))
    ctx.memo[key] = (own, ptrs)
    return own, ptrs


def _name(table: list, disp: int) -> str | None:
    i = bisect.bisect_right(table, (disp, 1 << 32, "")) - 1
    if i < 0:
        return None
    off, size, name = table[i]
    if off == disp:
        return name
    return f"{name}+{disp - off:x}" if disp < off + size else None


def _renames(ctx, fn: Function, cls: str) -> dict[int, str]:
    """Instruction rva -> member name, for the accesses of `fn` to `cls` and its nested
    structs in this build's layout."""
    own, ptrs = _layout(ctx, cls)
    out = {}
    for a in fn.this_accesses:
        n = _name(own, a.disp)
        if n:
            out[a.at] = n
    if ptrs:
        for off, a in pointer_member_accesses(fn, set(ptrs)):
            short, table = ptrs[off]
            n = _name(table, a.disp)
            if n:
                out[a.at] = f"{short}.{n}"
    return out


def layout_detail(ctx, fn: Function, cls: str | None) -> list[str]:
    """`detail` for comparing code across builds. Struct offsets move between builds (R1's
    CNetGame.Pools is reordered; CPlayerPool's player entries are shuffled in every build), so
    equal numbers there are no evidence: a displacement off a register is replaced by the
    member's name when `cls`'s layout in this build names it, and by `?` otherwise. Stack
    offsets and immediates (allocation sizes, constants) are kept."""
    ren = _renames(ctx, fn, cls) if cls else {}
    # detail() gives one token per instruction
    return [mask(tok, ren.get(i.address)) for i, tok in zip(fn.insns, detail(fn), strict=True)]


def mask(tok: str, name: str | None) -> str:
    """One `detail` token with its struct displacement replaced by `name`, or `?`."""

    def sub(m):
        base, idx, scale, disp, size = m.groups()
        if base in FRAME_REGS or (base == "-" and idx == "-") or disp == "A":
            return m.group(0)
        return f"[{base}+{idx}*{scale}+{name or '?'}]{size}"

    return _MEM.sub(sub, tok)


def _layout_tokens(ctx, fn: Function, cls: str | None) -> list[str]:
    # Kept per context: the tokens name members, so they are only valid for its layouts.
    key = ("tokens", id(fn), ctx.vid, cls)
    hit = ctx.memo.get(key)
    if hit is None:
        hit = ctx.memo[key] = (fn, layout_detail(ctx, fn, cls))
    return hit[1]


def _shape_bound(a: Function, b: Function) -> float:
    """Upper bound of the shape similarity: SequenceMatcher.quick_ratio with kept counts."""
    ca, cb = (
        f.memo.get("shape counts") or f.memo.setdefault("shape counts", Counter(shape(f)))
        for f in (a, b)
    )
    if len(cb) < len(ca):
        ca, cb = cb, ca
    common = sum(min(n, cb[tok]) for tok, n in ca.items() if tok in cb)
    return 2.0 * common / (len(a.insns) + len(b.insns))


def score(ca, a: Function, cb, b: Function, cls: str | None, floor: float = 0.0) -> float:
    """Shape similarity + layout-aware detail similarity (0..2) of `a` (in context `ca`) and
    `b` (in `cb`), both read with `cls`'s layout. Returns 0 early when it cannot reach `floor`,
    cheapest checks first, which keeps the many-competitor searches cheap."""
    na, nb = len(a.insns), len(b.insns)
    if not na or not nb:
        return 0.0
    if 2 * min(na, nb) / (na + nb) + 1 < floor:
        return 0.0
    if _shape_bound(a, b) + 1 < floor:
        return 0.0
    s = similarity(a, b)
    if s + 1 < floor:
        return 0.0
    da, db = _layout_tokens(ca, a, cls), _layout_tokens(cb, b, cls)
    return s + SequenceMatcher(None, da, db, autojunk=False).ratio()


def other_context(ctx, vid: str):
    """A per-build context for another build (map values only, no SAMP-API)."""
    from .verify import _build_context

    if vid not in ctx.others:
        ctx.others[vid] = _build_context(vid, ctx.docs, None)
    return ctx.others[vid]


def has_binary(vid: str) -> bool:
    return (BINARIES_DIR / vid / "samp.dll").exists()


def _mapped(ctx, vid: str) -> dict[int, str]:
    """rva -> "Class::name" of every mapped function in a build."""
    key = ("mapped", vid)
    if key not in ctx.memo:
        out = {}
        for _, d in ctx.docs:
            for f in d.get("functions") or []:
                e = f["versions"].get(vid, {})
                if "rva" in e:
                    out[e["rva"]] = f"{d['name']}::{f['name']}"
        ctx.memo[key] = out
    return ctx.memo[key]


def _predict(ctx, other: str, orva: int) -> int | None:
    """Where `orva` of build `other` should be in this build, from the nearest function
    mapped in both."""
    key = ("anchors", other)
    if key not in ctx.memo:
        here, there = _mapped(ctx, ctx.vid), _mapped(ctx, other)
        names = {n: r for r, n in here.items()}
        ctx.memo[key] = sorted((r, names[n]) for r, n in there.items() if n in names)
    anchors = ctx.memo[key]
    if not anchors:
        return None
    # Not from `orva` itself: a wrong value would then confirm its own place.
    i = bisect.bisect_left(anchors, (orva, -1))
    near = [a for a in anchors[max(i - 1, 0) : i + 2] if a[0] != orva]
    if not near:
        return None
    o, h = min(near, key=lambda a: abs(a[0] - orva))
    return orva + (h - o)


def distinct_match(ctx, x: int, other: str, orva: int, cls: str | None = None) -> str | None:
    """None if function `x` (this build) and `orva` (build `other`) are each other's best
    match; otherwise a description of the competitor that is as close. Member offsets are
    compared by name in `cls`'s layout of each build."""
    fx = ctx.fn(x)
    oc = other_context(ctx, other)
    fo = oc.fn(orva)
    base = score(ctx, fx, oc, fo, cls)
    floor = base - MARGIN
    for r, name in _mapped(ctx, other).items():
        if r != orva and score(ctx, fx, oc, oc.fn(r), cls, floor) >= floor:
            return f"as close to {other} {name} (0x{r:X})"
    pool = set(_mapped(ctx, ctx.vid))
    b = ctx.binary
    pool.update(candidate_starts(b, x - NEAR, x + NEAR))
    p = _predict(ctx, other, orva)
    if p is not None:
        pool.update(candidate_starts(b, p - NEAR, p + NEAR))
    pool.discard(x)
    names = _mapped(ctx, ctx.vid)
    for r in sorted(pool):
        if not b.is_code(r):
            continue
        if score(oc, fo, ctx, ctx.fn(r), cls, floor) >= floor:
            what = names.get(r, "an unmapped function")
            return f"{other} code is as close to {what} at 0x{r:X}"
    return None


def _aligned(ctx, here: int, oc, there: int) -> dict[int, int]:
    key = ("align", here, oc.vid, there)
    if key not in ctx.memo:
        ctx.memo[key] = align(ctx.fn(here), oc.fn(there))
    return ctx.memo[key]


def _origin_is(entry: dict, vid: str) -> bool:
    from .verify import matched_origin

    return matched_origin(entry) == vid


def _others(ctx, item: dict, key: str):
    for o, e in item["versions"].items():
        if o == ctx.vid or key not in e or _origin_is(e, ctx.vid) or not has_binary(o):
            continue
        yield o, e


def member_agreement(ctx, item: dict, off: int, acc, owner: str, cls: str):
    """Per other build: (agreeing, disagreeing) aligned accesses, and the offsets the
    disagreeing ones use."""
    from .verify import class_accesses, nested_accesses

    sites = [(label, a) for label, a in acc if a.disp == off and not a.indexed]
    agree: Counter = Counter()
    disagree: Counter = Counter()
    seen: Counter = Counter()
    if not sites:
        return agree, disagree, seen
    for o, e in _others(ctx, item, "offset"):
        oc = other_context(ctx, o)
        key = ("acc", o, cls)
        if key not in ctx.memo:
            if "." in cls:
                acc_o, _ = nested_accesses(oc, ctx.docs, owner, cls)
            else:
                acc_o = class_accesses(oc, owner)
            ctx.memo[key] = {(lb, a.at): a for lb, a in acc_o if not a.indexed}
        index = ctx.memo[key]
        for label, a in sites:
            method = label.split(" via ")[0]
            r_here = ctx.methods.get(owner, {}).get(method)
            r_o = oc.methods.get(owner, {}).get(method)
            if r_here is None or r_o is None:
                continue
            s_o = _aligned(ctx, r_here, oc, r_o).get(a.at)
            a_o = index.get((label, s_o)) if s_o is not None else None
            if a_o is None:
                continue
            if a_o.disp == e["offset"]:
                agree[o] += 1
            else:
                disagree[o] += 1
                seen[(o, a_o.disp)] += 1
    return agree, disagree, seen


def global_agreement(ctx, item: dict, rva: int):
    """Like member_agreement, for the instructions of mapped functions that use a global."""
    key = ("users", ctx.vid)
    if key not in ctx.memo:
        users: dict[int, list] = {}
        for cls, methods in ctx.methods.items():
            for name, r in methods.items():
                for at, t in ctx.fn(r).data_refs:
                    users.setdefault(t, []).append((cls, name, r, at))
        ctx.memo[key] = users
    sites = ctx.memo[key].get(rva, [])
    agree: Counter = Counter()
    disagree: Counter = Counter()
    seen: Counter = Counter()
    for o, e in _others(ctx, item, "rva"):
        oc = other_context(ctx, o)
        for cls, name, r, at in sites:
            r_o = oc.methods.get(cls, {}).get(name)
            if r_o is None:
                continue
            s_o = _aligned(ctx, r, oc, r_o).get(at)
            if s_o is None:
                continue
            targets = {t for a, t in oc.fn(r_o).data_refs if a == s_o}
            if not targets:
                continue
            if e["rva"] in targets:
                agree[o] += 1
            else:
                disagree[o] += 1
                for t in targets:
                    seen[(o, t)] += 1
    return agree, disagree, seen


def verdict(agree: Counter, disagree: Counter) -> str:
    """'agree', 'disagree' or 'none' (no aligned evidence)."""
    a, d = sum(agree.values()), sum(disagree.values())
    if a + d == 0:
        return "none"
    if a >= AGREEMENT * (a + d):
        return "agree"
    if d > a:
        return "disagree"
    return "mixed"


def describe(agree: Counter, disagree: Counter, seen: Counter) -> str:
    parts = []
    if agree:
        parts.append(
            "same instruction uses it in "
            + ", ".join(f"{o} ({n})" for o, n in sorted(agree.items()))
        )
    if disagree:
        top = ", ".join(f"{o} 0x{v:X}" for (o, v), _ in seen.most_common(3))
        parts.append(f"{sum(disagree.values())} aligned instruction(s) use something else ({top})")
    return "; ".join(parts)
