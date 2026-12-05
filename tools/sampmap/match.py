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
from collections import Counter, defaultdict
from pathlib import Path

from . import BINARIES_DIR, MAP_DIR
from .analysis import Binary, align, alloc_sites, candidate_starts, similarity
from .fmt import format_doc, schema_ref_for
from .mapfile import load, map_files
from .verify import Context, _build_context, class_accesses, nested_accesses
from .versions import version_ids

MIN_SIM = 0.75
NEAR, FAR = 0x300, 0x4000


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


class Matcher:
    def __init__(self, src: str, dst: str, root: Path):
        self.src, self.dst = src, dst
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

    def _merge(self, items: list[dict], keep: dict, other: dict) -> None:
        """`other` is the same thing as `keep` under another name: fold it in."""
        for v, e in other["versions"].items():
            cur = keep["versions"].get(v, {"status": "unknown"})
            if "status" in cur and "status" not in e:
                e = dict(e)
                if other["name"] != keep["name"]:
                    e.setdefault("name", other["name"])
                keep["versions"][v] = e
        aliases = keep.setdefault("aliases", [])
        if other["name"] not in aliases:
            aliases.append(other["name"])
        items.remove(other)
        self.stats["merged"][f"{keep['name']} <- {other['name']}"] += 1

    # ---------------------------------------------------------------- functions
    def match_functions(self) -> None:
        anchors = self.pairs()
        for _, d in self.docs:
            items = d.get("functions") or []
            for f in list(items):
                s, t = f["versions"].get(self.src, {}), f["versions"].get(self.dst, {})
                if "rva" not in s or not matchable(t, self.src):
                    continue
                res = self._find_function(s["rva"], self.predict(anchors, s["rva"]))
                if res is None:
                    self.stats["functions"]["no match"] += 1
                    continue
                rva, sim = res
                owner = next(
                    (g for g in items if g is not f
                     and g["versions"].get(self.dst, {}).get("rva") == rva), None,
                )  # fmt: skip
                if owner is not None:
                    if "rva" in owner["versions"].get(self.src, {}):
                        self.stats["functions"]["conflict"] += 1
                        continue
                    self._merge(items, f, owner)
                    continue
                f["versions"][self.dst] = proposal(
                    "rva", rva, self.src, f"{_h(s['rva'])} (similarity {sim:.2f})",
                    "call-pattern", s,
                )  # fmt: skip
                self.stats["functions"]["matched"] += 1

    def _find_function(self, a: int, guess: int) -> tuple[int, float] | None:
        src_fn = self.S.function(a)
        if not src_fn.insns or src_fn.protected_stub:
            return None
        for width in (NEAR, FAR):
            scored = []
            cands = set(candidate_starts(self.T, guess - width, guess + width))
            if self.T.looks_like_function_start(guess)[0]:
                cands.add(guess)
            for c in sorted(cands):
                fn = self.T.function(c)
                if not fn.insns or abs(fn.size - src_fn.size) > max(32, src_fn.size // 2):
                    continue
                scored.append((similarity(src_fn, fn), -abs(c - guess), c))
            scored.sort(reverse=True)
            if not scored or scored[0][0] < MIN_SIM:
                continue
            best = scored[0]
            ties = [x for x in scored if x[0] >= best[0] - 0.02]
            if len(ties) > 1 and abs(best[1]) > 0x40:
                return None  # several equally good candidates far from the prediction
            return best[2], best[0]
        return None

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
                    continue
                (best, n), total = votes.most_common(1)[0], sum(votes.values())
                if n * 3 < total * 2:
                    self.stats["globals"]["ambiguous"] += 1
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
            self.identity[d["name"]] = identity
            for m in list(items):
                s, t = m["versions"].get(self.src, {}), m["versions"].get(self.dst, {})
                if "offset" not in s or not matchable(t, self.src):
                    continue
                o = s["offset"]
                if o in votes:
                    (best, n), total = votes[o].most_common(1)[0], sum(votes[o].values())
                    if n * 3 < total * 2:
                        self.stats["members"]["ambiguous"] += 1
                        continue
                    why = f"{_h(o)}: {n}/{total} aligned access(es) use {_h(best)}"
                elif identity and (self.src_size_equal(d) or "." in d["name"]):
                    best = o
                    why = (
                        f"{_h(o)}: no aligned access, but every aligned access in {d['name']} "
                        "kept its offset and the size is unchanged"
                    )
                else:
                    self.stats["members"]["no match"] += 1
                    continue
                owner = next(
                    (x for x in items if x is not m
                     and x["versions"].get(self.dst, {}).get("offset") == best
                     and "offset" not in x["versions"].get(self.src, {})), None,
                )  # fmt: skip
                if owner is not None:
                    self._merge(items, m, owner)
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
            if not size or not matchable(size.get(self.dst, {}), self.src):
                continue
            ctor = next(
                (f["versions"][self.dst].get("rva") for f in d.get("functions") or []
                 if f["name"] == d["name"]), None,
            )  # fmt: skip
            pushed = [n for _, n in alloc_sites(self.T, ctor)] if ctor else []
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

    def write(self) -> None:
        versions = version_ids()
        for path, doc in self.docs:
            text = format_doc(doc, versions, schema_ref_for(path))
            if path.read_text(encoding="utf-8") != text:
                path.write_text(text, encoding="utf-8", newline="\n")


def match(src: str, dst: str, root: Path = MAP_DIR) -> dict[str, dict[str, int]]:
    ids = version_ids()
    for v in (src, dst):
        if v not in ids:
            raise SystemExit(f"unknown version {v}")
    m = Matcher(src, dst, root)
    m.match_functions()  # functions first: everything else aligns matched function pairs
    m.match_globals()
    m.match_members()
    m.match_sizes()  # nested sizes use the member results
    m.write()
    return {k: dict(v) for k, v in m.stats.items()}
