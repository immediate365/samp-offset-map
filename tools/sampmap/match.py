"""Carry map entries from one build to another by code matching (`sampmap match SRC DST`).

Only entries that are `status: unknown` in DST (or were produced by an earlier run of this
same match) are filled. Every proposal is written as `confidence: unverified` with evidence
`auto: matched from SRC ...`; `sampmap verify DST` then decides the confidence.

* functions: address-independent code shape, searched around the address predicted from the
  nearest already-known function pair (builds shift code in blocks);
* globals: matched function pairs are aligned instruction by instruction; the global used by
  the aligned instruction in DST is the match;
* members: same alignment, for `this`-relative (and nested-struct) accesses of the class's
  matched methods; the offset accessed by the aligned instruction is the match;
* sizes: `push size; call alloc` before the matched constructor.

If a match lands on an item that already exists in DST under another name (SAMP-API names
fields differently per build), the two items are merged and the DST name is kept as a
per-version `name`.
"""

from __future__ import annotations

import bisect
import re
from collections import Counter, defaultdict
from pathlib import Path

from . import BINARIES_DIR, MAP_DIR
from .analysis import (
    Binary,
    align,
    alloc_sites,
    candidate_starts,
    detail,
    different_game_calls,
    element,
    similarity,
)
from .fmt import format_doc, schema_ref_for
from .mapfile import load, map_files
from .verify import Context, _build_context, class_accesses, nested_accesses
from .versions import version_ids

MIN_SIM = 0.75
NEAR, FAR = 0x300, 0x4000
TIE = 0.05  # shape similarities this close are look-alikes
MEMBER_AGREEMENT = 0.85  # share of aligned accesses that must agree on a member offset
STRICT_SIM = 0.9
MIN_INSNS = 4  # shorter functions only match through the call graph
CALL_MIN_SIM = 0.6  # enough when the call graph points at the candidate


def _h(v: int) -> str:
    return f"0x{v:X}"


def matchable(entry: dict, src: str) -> bool:
    if entry.get("status") == "unknown":
        return True
    return str(entry.get("evidence", "")).startswith(f"auto: matched from {src} ")


def proposal(key: str, value: int, src: str, why: str, method: str, src_entry: dict) -> dict:
    out = {key: value}
    for k in ("name", "type", "signature"):  # per-version differences carry over
        if k in src_entry:
            out[k] = src_entry[k]
    out |= {
        "confidence": "unverified",
        "method": method,
        "source": "analysis",
        "evidence": f"auto: matched from {src} {why}",
    }
    return out


def _nested_or_union(a: dict, b: dict) -> bool:
    x, y = a["name"], b["name"]
    if x.startswith(y + ".") or y.startswith(x + "."):
        return True
    return y in (a.get("overlaps") or []) or x in (b.get("overlaps") or [])


def embedded_room(docs, nested: str, src: str, dst: str) -> tuple[int, int] | None:
    """Bytes the owner leaves for a struct it embeds by value (`CLocalPlayer.SpawnInfo` in
    CLocalPlayer::m_spawnInfo), up to the same next member in both builds. None if the struct
    is not embedded or a build does not know those members."""
    owner, _, short = nested.rpartition(".")
    odoc = next((d for _, d in docs if d["name"] == owner), None)
    if odoc is None:
        return None
    at = [
        (m["versions"][src]["offset"], m["versions"][dst]["offset"], m)
        for m in odoc.get("members") or []
        if "offset" in m["versions"].get(src, {}) and "offset" in m["versions"].get(dst, {})
    ]
    at.sort(key=lambda x: x[:2])
    for i, (s, t, m) in enumerate(at):
        if element(m.get("type", "").replace(f"{owner}::", ""))[0] != short:
            continue
        after = next(((s2, t2) for s2, t2, _ in at[i + 1 :] if s2 > s and t2 > t), None)
        return (after[0] - s, after[1] - t) if after else None
    return None


def challengeable(entry: dict) -> bool:
    """An imported reference value that code matching may overrule (see `Matcher.challenge`)."""
    if entry.get("source") != "sampapi":
        return False
    return entry.get("method") == "reference" or str(entry.get("evidence", "")).startswith("auto:")


class Matcher:
    def __init__(self, src: str, dst: str, root: Path, challenge: bool = False):
        self.src, self.dst = src, dst
        # challenge: also re-derive member offsets and sizes that DST took from SAMP-API, and
        # replace them when the code clearly disagrees (only for builds whose imported layouts
        # are known to be unreliable; listed in data/pipeline.yaml).
        self.challenge = challenge
        self.use_layout = False  # set for the second function pass (after members)
        self.root = root
        self._rev: Matcher | None = None  # dst -> src, for reciprocal checks
        self.paths = map_files(root)
        self.docs = [(p, load(p)) for p in self.paths]
        self.S = Binary.load(BINARIES_DIR / src / "samp.dll")
        self.T = Binary.load(BINARIES_DIR / dst / "samp.dll")
        self.stats: dict[str, Counter] = defaultdict(Counter)
        self._aligned: dict[tuple[int, int], dict[int, int]] = {}
        self.identity: dict[str, bool] = {}  # type -> every aligned access kept its offset

    # ------------------------------------------------------------------ helpers
    def pairs(self) -> list[tuple[int, int]]:
        out = []
        for _, d in self.docs:
            for f in d.get("functions") or []:
                s, t = f["versions"].get(self.src, {}), f["versions"].get(self.dst, {})
                if "rva" in s and "rva" in t:
                    out.append((s["rva"], t["rva"]))
        return sorted(out)

    def aligned(self, s: int, t: int) -> dict[int, int]:
        if (s, t) not in self._aligned:
            self._aligned[(s, t)] = align(self.S.function(s), self.T.function(t))
        return self._aligned[(s, t)]

    def predict(self, anchors: list[tuple[int, int]], a: int) -> int:
        if not anchors:
            return a
        i = bisect.bisect_left(anchors, (a, -1))
        near = [anchors[j] for j in (i - 1, i) if 0 <= j < len(anchors)]
        s, t = min(near, key=lambda st: abs(st[0] - a))
        return a + (t - s)

    def _unsupported(self, item: dict, key: str = "versions") -> None:
        """An earlier proposal of ours that the current evidence no longer supports goes back to
        unknown, so the map never depends on what an older matcher once concluded."""
        per = item if key is None else item[key]
        if str(per.get(self.dst, {}).get("evidence", "")).startswith(
            f"auto: matched from {self.src} "
        ):
            per[self.dst] = {"status": "unknown"}

    def _merge(self, items: list[dict], keep: dict, other: dict) -> None:
        """`other` is the same thing as `keep` under another name: fold it in."""
        for v, e in other["versions"].items():
            cur = keep["versions"].get(v, {"status": "unknown"})
            if "status" in cur and "status" not in e:
                e = dict(e)
                if other["name"] != keep["name"]:
                    e.setdefault("name", other["name"])
                for k in ("type", "signature"):  # keep what the other name said, per version
                    if k in other and other[k] != keep.get(k):
                        e.setdefault(k, other[k])
                keep["versions"][v] = e
        aliases = keep.setdefault("aliases", [])
        if other["name"] not in aliases:
            aliases.append(other["name"])
        items.remove(other)
        self.stats["merged"][f"{keep['name']} <- {other['name']}"] += 1

    # ---------------------------------------------------------------- functions
    def match_functions(self) -> None:
        """Match in rounds: strict passes accept only unambiguous matches, which become anchors
        (better address predictions) and call-graph evidence for the rest; a lenient pass runs
        only when a strict pass finds nothing new."""
        known: dict[int, int] = {}  # src rva -> dst rva, from entries not being re-derived
        taken: dict[int, dict] = {}  # dst rva -> item that has it
        pending = []
        owner_of: dict[int, str] = {}
        for _, d in self.docs:
            items = d.get("functions") or []
            for f in items:
                owner_of[id(f)] = d["name"]
                s, t = f["versions"].get(self.src, {}), f["versions"].get(self.dst, {})
                if "rva" in s and matchable(t, self.src):
                    pending.append((items, f))  # our own earlier proposals are re-derived too
                elif "rva" in t:
                    taken[t["rva"]] = f
                    if "rva" in s:
                        known[s["rva"]] = t["rva"]
        strict = True
        while pending:
            anchors = sorted(known.items())
            prop = self._propagate(known)
            progress = False
            for items, f in list(pending):
                if f not in items:  # merged away
                    pending.remove((items, f))
                    continue
                s = f["versions"][self.src]
                res = (
                    self._in_place(s["rva"], anchors)
                    or self._via_calls(s["rva"], prop, strict)
                    or self._translated(s["rva"], owner_of[id(f)], anchors)
                )
                if res is None:
                    res = self._find_function(
                        s["rva"], self.predict(anchors, s["rva"]), known, strict
                    )
                    if res is not None and not self._reciprocal(s["rva"], res[0], known, strict):
                        continue
                if res is None:
                    continue
                rva, sim, why = res
                if different_game_calls(self.S.function(s["rva"]), self.T.function(rva)):
                    continue
                owner = taken.get(rva)
                if owner is not None:
                    if "rva" in owner["versions"].get(self.src, {}) or owner not in items:
                        if not strict:
                            self.stats["functions"]["conflict"] += 1
                            pending.remove((items, f))
                        continue
                    self._merge(items, f, owner)
                else:
                    f["versions"][self.dst] = proposal(
                        "rva", rva, self.src, f"{_h(s['rva'])} ({why})", "call-pattern", s
                    )
                    self.stats["functions"]["matched"] += 1
                taken[rva] = f
                known[s["rva"]] = rva
                pending.remove((items, f))
                progress = True
            if progress:
                strict = True
            elif strict:
                strict = False
            else:
                break
        for _, f in pending:
            self._unsupported(f)
            self.stats["functions"]["no match"] += 1

    def _layout(self, cls: str) -> tuple[dict[int, int], dict[int, int]]:
        """(this-offset map, offset map for structs reached through member pointers) from
        SRC to DST for `cls`, using members known in both builds. Offsets that would map
        ambiguously are left out."""

        def collect(names):
            out: dict[int, set[int]] = defaultdict(set)
            for _, d in self.docs:
                if d["name"] in names:
                    for m in d.get("members") or []:
                        s, t = m["versions"].get(self.src, {}), m["versions"].get(self.dst, {})
                        if "offset" in s and "offset" in t:
                            out[s["offset"]].add(t["offset"])
            return {k: next(iter(v)) for k, v in out.items() if len(v) == 1}

        nested = {d["name"] for _, d in self.docs if d["name"].startswith(cls + ".")}
        return collect({cls}), collect(nested)

    def _translated(self, a: int, cls: str, anchors: list[tuple[int, int]]):
        """Small functions whose code only changed because the class layout changed (getters
        such as `mov eax, [ecx+X]; ret`): rewrite the source code's `this` offsets (and offsets
        through a member pointer) to DST's layout and look for exactly that code between the
        matched neighbours. Used after members are matched; the result must be unique."""
        if not self.use_layout:
            return None
        i = bisect.bisect_left(anchors, (a, -1))
        if i == 0 or i >= len(anchors) or anchors[i][0] == a:
            return None
        (_, t1), (_, t2) = anchors[i - 1], anchors[i]
        if not t1 < t2 or t2 - t1 > FAR:
            return None
        src_fn = self.S.function(a)
        if not src_fn.insns or src_fn.protected_stub or len(src_fn.insns) > 12:
            return None
        this_map, inner_map = self._layout(cls)
        want = []
        changed = False
        for tok in detail(src_fn):
            m = re.match(r"(.*)\[(\w+)\+-\*1\+([0-9a-f]+)\](\d+)(.*)", tok)
            if m and m.group(2) != "esp" and m.group(2) != "-":
                off = int(m.group(3), 16)
                table = this_map if m.group(2) == "ecx" else inner_map
                if off not in table:
                    return None  # an offset we cannot translate
                if table[off] != off:
                    changed = True
                tok = f"{m.group(1)}[{m.group(2)}+-*1+{table[off]:x}]{m.group(4)}{m.group(5)}"
            want.append(tok)
        if not changed:
            return None  # same code: the other rules decide
        hits = [
            c for c in candidate_starts(self.T, t1 + 1, t2) if detail(self.T.function(c)) == want
        ]
        if len(hits) != 1:
            return None
        return hits[0], 1.0, "same code once the class layout is translated to this build"

    def _in_place(self, a: int, anchors: list[tuple[int, int]]):
        """The matched functions just below and above `a` moved by the same amount, and the
        code at `a` + that amount is byte-for-byte the same instructions (offsets included)."""
        i = bisect.bisect_left(anchors, (a, -1))
        if i == 0 or i >= len(anchors) or anchors[i][0] == a:
            return None
        (s1, t1), (s2, t2) = anchors[i - 1], anchors[i]
        if t1 - s1 != t2 - s2:
            return None
        c = a + (t1 - s1)
        src_fn, fn = self.S.function(a), self.T.function(c)
        if not src_fn.insns or src_fn.protected_stub or not fn.insns:
            return None
        if detail(src_fn) != detail(fn):
            return None
        return c, 1.0, "identical code at the same place between matched neighbours"

    def _reciprocal(self, a: int, c: int, known: dict[int, int], strict: bool) -> bool:
        """Search back from target candidate `c` to the source build: it must land on `a`
        (a look-alike that is closer in the other direction means the pairing is wrong). In the
        lenient pass an inconclusive reverse search is accepted."""
        if self._rev is None:
            self._rev = Matcher(self.dst, self.src, self.root)
        inv = {t: s for s, t in known.items()}
        back = self._rev._find_function(c, self._rev.predict(sorted(inv.items()), c), inv, False)
        if back is None:
            return not strict
        return back[0] == a

    def _propagate(self, known: dict[int, int]) -> dict[int, Counter]:
        """src function -> Counter of dst functions called at the aligned call sites of matched
        function pairs: if A matches A', a call in A lines up with a call in A'."""
        prop: dict[int, Counter] = defaultdict(Counter)
        for fs, ft in known.items():
            sf = self.S.function(fs)
            if not sf.calls:
                continue
            aln = self.aligned(fs, ft)
            tcalls = dict(self.T.function(ft).calls)
            for site, tgt in sf.calls:
                there = tcalls.get(aln.get(site, -1))
                if there is not None:
                    prop[tgt][there] += 1
        return prop

    def _via_calls(self, a: int, prop: dict[int, Counter], strict: bool):
        votes = prop.get(a)
        if not votes:
            return None
        (best, n), total = votes.most_common(1)[0], sum(votes.values())
        if n * 3 < total * 2:
            return None
        src_fn, fn = self.S.function(a), self.T.function(best)
        if not src_fn.insns or not fn.insns or src_fn.protected_stub:
            return None
        sim = similarity(src_fn, fn)
        if sim < (MIN_SIM if strict else CALL_MIN_SIM):
            return None
        deep = self._callee_shapes(src_fn, best)
        if deep is not None and deep < MIN_SIM:
            return None  # same caller position, but it calls different things
        return best, sim, f"similarity {sim:.2f}; called at {n}/{total} aligned call site(s)"

    def _find_function(self, a: int, guess: int, known: dict[int, int], strict: bool = False):
        """Best candidate for source function `a` near `guess` in the target build.

        Candidates within FAR of the prediction are ranked by shape similarity. Look-alikes
        (within TIE of the best) are separated by their callees: calls to functions already
        mapped must go to their mapped addresses, and the other callees must look alike
        (`_callee_shapes`). If that leaves a tie, the lenient pass tries `_rank_in_gap`;
        otherwise the function stays unknown. Tiny functions are never matched by shape alone.
        """
        src_fn = self.S.function(a)
        if not src_fn.insns or src_fn.protected_stub or len(src_fn.insns) < MIN_INSNS:
            return None
        cands = set(candidate_starts(self.T, guess - FAR, guess + FAR))
        if self.T.looks_like_function_start(guess)[0]:
            cands.add(guess)
        scored = []
        for c in sorted(cands):
            fn = self.T.function(c)
            if not fn.insns or abs(fn.size - src_fn.size) > max(32, src_fn.size // 2):
                continue
            if different_game_calls(src_fn, fn):
                continue
            scored.append((similarity(src_fn, fn), c))
        scored.sort(reverse=True)
        if not scored or scored[0][0] < (STRICT_SIM if strict else MIN_SIM):
            return None
        top = [x for x in scored if x[0] >= scored[0][0] - TIE]
        if len(top) == 1:
            return top[0][1], top[0][0], f"similarity {top[0][0]:.2f}"
        ranked = sorted(
            ((self._callees(src_fn, c, known), self._callee_shapes(src_fn, c) or 0.0, sim, c)
             for sim, c in top),
            reverse=True,
        )  # fmt: skip
        best, second = ranked[0], ranked[1]
        if best[0] < 0:
            return None  # calls something other than what its callees map to
        if best[0] > second[0] or (
            best[0] == second[0] and best[1] >= MIN_SIM and best[1] - second[1] >= 0.1
        ):
            return best[3], best[2], f"similarity {best[2]:.2f}; callees separate look-alikes"
        if strict:
            return None
        hit = self._rank_in_gap(a, src_fn, {c for _, c in top}, known)
        if hit is None:
            return None  # look-alikes that nothing separates: better unknown than wrong
        sim = next(x for x, c in top if c == hit)
        return hit, sim, f"similarity {sim:.2f}; same rank among look-alikes between anchors"

    def _callee_shapes(self, src_fn, c: int) -> float | None:
        """Mean shape similarity of the functions called at aligned call sites (None if the
        source function makes no direct calls that line up)."""
        aln = self.aligned(src_fn.rva, c)
        tcalls = dict(self.T.function(c).calls)
        sims = []
        for site, tgt in src_fn.calls:
            there = tcalls.get(aln.get(site, -1))
            if there is None:
                continue
            fs, ft = self.S.function(tgt), self.T.function(there)
            if fs.insns and ft.insns and not fs.protected_stub:
                sims.append(similarity(fs, ft))
        return sum(sims) / len(sims) if sims else None

    def _rank_in_gap(self, a: int, src_fn, cands: set[int], known: dict[int, int]) -> int | None:
        """Functions keep their order within a build. Between the nearest matched functions
        below and above `a`, take the look-alikes of `a` in both builds; if there are as many
        on each side, `a` maps to the target look-alike with the same rank."""
        anchors = sorted(known.items())
        i = bisect.bisect_left(anchors, (a, -1))
        if i == 0 or i >= len(anchors) or anchors[i][0] == a:
            return None
        (s1, t1), (s2, t2) = anchors[i - 1], anchors[i]
        if not t1 < t2:
            return None
        thr = max(MIN_SIM, min(similarity(src_fn, self.T.function(c)) for c in cands) - TIE)
        src_group = [
            c for c in candidate_starts(self.S, s1 + 1, s2)
            if c == a or similarity(src_fn, self.S.function(c)) >= thr
        ]  # fmt: skip
        dst_group = [
            c for c in candidate_starts(self.T, t1 + 1, t2)
            if similarity(src_fn, self.T.function(c)) >= thr
        ]  # fmt: skip
        if a not in src_group or len(src_group) != len(dst_group):
            return None
        hit = dst_group[src_group.index(a)]
        return hit if hit in cands else None

    def _callees(self, src_fn, c: int, known: dict[int, int]) -> int:
        """+1 per source callee whose mapped address the candidate calls, -1 per one it does not."""
        cand = {t for _, t in self.T.function(c).calls}
        score = 0
        for _, t in src_fn.calls:
            if t in known:
                score += 1 if known[t] in cand else -1
        return score

    # ------------------------------------------------------------------ globals
    def match_globals(self) -> None:
        pairs = self.pairs()
        for _, d in self.docs:
            for g in d.get("globals") or []:
                s, t = g["versions"].get(self.src, {}), g["versions"].get(self.dst, {})
                if "rva" not in s or not matchable(t, self.src):
                    continue
                votes: Counter = Counter()
                for fs, ft in pairs:
                    sf = self.S.function(fs)
                    sites = [at for at, tgt in sf.data_refs if tgt == s["rva"]]
                    if not sites:
                        continue
                    aln = self.aligned(fs, ft)
                    tf_refs = defaultdict(list)
                    for at, tgt in self.T.function(ft).data_refs:
                        tf_refs[at].append(tgt)
                    for at in sites:
                        for tgt in tf_refs.get(aln.get(at, -1), []):
                            votes[tgt] += 1
                if not votes:
                    self.stats["globals"]["no match"] += 1
                    self._unsupported(g)
                    continue
                (best, n), total = votes.most_common(1)[0], sum(votes.values())
                if n * 3 < total * 2:
                    self.stats["globals"]["ambiguous"] += 1
                    self._unsupported(g)
                    continue
                g["versions"][self.dst] = proposal(
                    "rva", best, self.src,
                    f"{_h(s['rva'])}: {n}/{total} aligned instruction(s) use {_h(best)}", "xref", s,
                )  # fmt: skip
                self.stats["globals"]["matched"] += 1

    # ------------------------------------------------------------------ members
    def _access_votes(self, cs: Context, ct: Context, d: dict) -> dict[int, Counter]:
        name = d["name"]
        owner = name.split(".")[0]
        if "." in name:
            src_size = (d.get("size") or {}).get(self.src, {}).get("value")
            sa, _ = nested_accesses(cs, self.docs, owner, name)
            ta, _ = nested_accesses(ct, self.docs, owner, name, src_size)
        else:
            sa, ta = class_accesses(cs, owner), class_accesses(ct, owner)
        t_at = defaultdict(list)
        for label, a in ta:
            t_at[(label.split(" via ")[0], a.at)].append(a)
        votes: dict[int, Counter] = defaultdict(Counter)
        for label, a in sa:
            mname = label.split(" via ")[0]
            fs, ft = cs.methods.get(owner, {}).get(mname), ct.methods.get(owner, {}).get(mname)
            if fs is None or ft is None:
                continue
            tat = self.aligned(fs, ft).get(a.at)
            for b in t_at.get((mname, tat), []):
                if b.indexed == a.indexed and b.size == a.size:
                    votes[a.disp][b.disp] += 1
        return votes

    def match_members(self) -> None:
        cs = _build_context(self.src, self.docs, None)
        ct = _build_context(self.dst, self.docs, None)
        for _, d in self.docs:
            items = d.get("members") or []
            if not items:
                continue
            votes = self._access_votes(cs, ct, d)
            identity = bool(votes) and all(
                c.most_common(1)[0][0] == o for o, c in votes.items()
            )  # every aligned access kept its offset
            room = embedded_room(self.docs, d["name"], self.src, self.dst)
            if room and room[0] != room[1]:
                identity = False  # the struct grew or shrank: fields may have moved
            self.identity[d["name"]] = identity
            for m in list(items):
                s, t = m["versions"].get(self.src, {}), m["versions"].get(self.dst, {})
                if "offset" not in s:
                    continue
                challenging = not matchable(t, self.src)
                if challenging and not (
                    self.challenge and challengeable(t) and "offset" in t
                    and s.get("confidence") in ("verified", "likely")
                ):  # fmt: skip
                    continue
                o = s["offset"]
                if challenging:
                    c = votes.get(o)
                    if not c or len(c) != 1:
                        continue  # only unanimous code evidence overrules an imported value
                    best = next(iter(c))
                    if best == t["offset"]:
                        continue
                    m["versions"][self.dst] = proposal(
                        "offset", best, self.src,
                        f"{_h(o)}: {c[best]}/{c[best]} aligned access(es) use {_h(best)}",
                        "struct-access", s,
                    )  # fmt: skip
                    m["versions"][self.dst]["note"] = (
                        f"SAMP-API has {_h(t['offset'])}; the code matched from {self.src} "
                        f"uses {_h(best)}"
                    )
                    self.stats["members"]["challenged"] += 1
                    continue
                if o in votes:
                    (best, n), total = votes[o].most_common(1)[0], sum(votes[o].values())
                    if n < MEMBER_AGREEMENT * total:
                        self.stats["members"]["ambiguous"] += 1
                        self._unsupported(m)
                        continue
                    why = f"{_h(o)}: {n}/{total} aligned access(es) use {_h(best)}"
                elif identity and (self.src_size_equal(d) or "." in d["name"]):
                    best = o
                    why = (
                        f"{_h(o)}: no aligned access, but every aligned access in {d['name']} "
                        "kept its offset and the size is "
                        + ("unchanged" if room or self.src_size_equal(d) else "not confirmed")
                    )
                else:
                    self.stats["members"]["no match"] += 1
                    self._unsupported(m)
                    continue
                holders = [
                    x for x in items if x is not m
                    and x["versions"].get(self.dst, {}).get("offset") == best
                    and not _nested_or_union(x, m)
                ]  # fmt: skip
                owner = next(
                    (x for x in holders if "offset" not in x["versions"].get(self.src, {})), None
                )
                if owner is not None:
                    self._merge(items, m, owner)
                    continue
                if holders:  # another member already has this offset in DST
                    self.stats["members"]["conflict"] += 1
                    self._unsupported(m)
                    continue
                m["versions"][self.dst] = proposal(
                    "offset", best, self.src, why, "struct-access", s
                )
                self.stats["members"]["matched"] += 1

    def src_size_equal(self, d: dict) -> bool:
        size = d.get("size") or {}
        s, t = size.get(self.src, {}), size.get(self.dst, {})
        return "value" in s and "value" in t and s["value"] == t["value"]

    # -------------------------------------------------------------------- sizes
    def match_sizes(self) -> None:
        for _, d in self.docs:
            size = d.get("size")
            if not size:
                continue
            cur = size.get(self.dst, {})
            challenging = not matchable(cur, self.src)
            if challenging and not (self.challenge and challengeable(cur) and "value" in cur):
                continue
            ctor = next(
                (f["versions"][self.dst].get("rva") for f in d.get("functions") or []
                 if f["name"] == d["name"]), None,
            )  # fmt: skip
            pushed = [n for _, n in alloc_sites(self.T, ctor)] if ctor else []
            if challenging:
                if pushed and len(set(pushed)) == 1 and pushed[0] != cur["value"]:
                    size[self.dst] = proposal(
                        "value", pushed[0], self.src,
                        f"(size): `push {_h(pushed[0])}; call <alloc>` before the constructor "
                        f"({len(pushed)} site(s))", "xref", {},
                    )  # fmt: skip
                    size[self.dst]["note"] = (
                        f"SAMP-API has {_h(cur['value'])}; the allocation is {_h(pushed[0])}"
                    )
                    self.stats["sizes"]["challenged"] += 1
                continue
            if not pushed and "." in d["name"] and self.identity.get(d["name"]):
                src_size = size.get(self.src, {})
                if "value" in src_size:
                    size[self.dst] = proposal(
                        "value", src_size["value"], self.src,
                        "(size): every aligned access to this nested struct kept its offset",
                        "struct-access", {},
                    )  # fmt: skip
                    self.stats["sizes"]["matched"] += 1
                    continue
            if pushed:
                value, n = Counter(pushed).most_common(1)[0]
                size[self.dst] = proposal(
                    "value", value, self.src,
                    f"(size): `push {_h(value)}; call <alloc>` before the constructor "
                    f"({n} site(s))", "xref", {},
                )  # fmt: skip
                self.stats["sizes"]["matched"] += 1
            else:
                self.stats["sizes"]["no match"] += 1
                self._unsupported(size, None)

    def write(self) -> None:
        versions = version_ids()
        for path, doc in self.docs:
            text = format_doc(doc, versions, schema_ref_for(path))
            if path.read_text(encoding="utf-8") != text:
                path.write_text(text, encoding="utf-8", newline="\n")


def match(
    src: str, dst: str, root: Path = MAP_DIR, challenge: bool = False
) -> dict[str, dict[str, int]]:
    ids = version_ids()
    for v in (src, dst):
        if v not in ids:
            raise SystemExit(f"unknown version {v}")
    m = Matcher(src, dst, root, challenge)
    m.match_functions()  # functions first: everything else aligns matched function pairs
    m.match_globals()
    m.match_members()
    m.use_layout = True  # second pass: getters whose code changed with the layout
    m.match_functions()
    m.match_members()
    m.match_sizes()  # nested sizes use the member results
    m.write()
    return {k: dict(v) for k, v in m.stats.items()}


def evaluate(src: str, dst: str, root: Path = MAP_DIR) -> dict[str, Counter]:
    """Measure the matcher against what is already known: clear `dst` in a scratch copy of the
    map, match `src` -> `dst`, and compare the proposals with the verified `dst` values."""
    import shutil
    import tempfile

    keys = {"functions": "rva", "globals": "rva", "members": "offset"}
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / root.name
        shutil.copytree(root, copy)
        for p in map_files(copy):
            d = load(p)
            for section in keys:
                for it in d.get(section) or []:
                    it["versions"][dst] = {"status": "unknown"}
            if "size" in d:
                d["size"][dst] = {"status": "unknown"}
            p.write_text(format_doc(d, version_ids(), schema_ref_for(p)), encoding="utf-8")
        match(src, dst, copy)
        out: dict[str, Counter] = defaultdict(Counter)
        for p in map_files(root):
            truth, got = load(p), load(copy / p.relative_to(root))
            for section, key in list(keys.items()) + [("sizes", "value")]:
                if section == "sizes":
                    pairs = [(truth.get("size"), got.get("size"))] if "size" in truth else []
                else:
                    by_name = {i["name"]: i["versions"] for i in got.get(section) or []}
                    pairs = [(i["versions"], by_name.get(i["name"], {}))
                             for i in truth.get(section) or []]  # fmt: skip
                for tv, gv in pairs:
                    t, g = tv.get(dst, {}), (gv or {}).get(dst, {})
                    if t.get("confidence") != "verified":
                        continue
                    if key not in g:
                        out[section]["missed"] += 1
                    elif g[key] == t[key]:
                        out[section]["correct"] += 1
                    else:
                        out[section]["wrong"] += 1
                        why = g.get("evidence", "")[len("auto: matched from ") :]
                        out["wrong"][f"{truth['name']} {section}: {_h(g[key])}, verified "
                                     f"{_h(t[key])} [{why}]"] += 1  # fmt: skip
        return out
