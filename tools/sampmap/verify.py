"""Check map values against a build's samp.dll and record the evidence.

Policy and thresholds are documented in docs/verification.md; keep the two in sync.
Only tool-owned entries are (re)written: `method: reference` or evidence starting with "auto:".
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path

from capstone import CS_OP_MEM, CS_OP_REG
from capstone import x86_const as X

from . import BINARIES_DIR, crossbuild
from .analysis import (
    Binary,
    Function,
    alloc_before,
    alloc_sites,
    different_game_calls,
    element,
    pointer_member_accesses,
    similarity,
    stack_bytes,
    type_size,
)
from .fmt import format_doc, schema_ref_for
from .mapfile import load, map_files
from .mapimport import function_names, sampapi_version_map
from .sampapi import load_classes
from .versions import version_ids

SIM_THRESHOLD = 0.75
LINK_WINDOW = 8  # instructions after `mov reg, [global]` in which a method call counts


def owned(entry: dict) -> bool:
    if "status" in entry:
        return False
    if entry.get("method") == "reference":
        return True
    return str(entry.get("evidence", "")).startswith("auto:")


def matched_prefix(entry: dict) -> str | None:
    """'auto: matched from 0.3.7-R3-1 0x67460 (similarity 1.00)' part of a matched entry."""
    ev = str(entry.get("evidence", ""))
    return ev.split(";")[0] if ev.startswith("auto: matched from ") else None


def matched_origin(entry: dict) -> str | None:
    p = matched_prefix(entry)
    return p.split()[3] if p else None


def independent(entries: dict[str, dict], builds) -> set[str]:
    """The builds whose values the values of `builds` come from: an entry matched from another
    build repeats that build's value, so R5 and an R4 entry matched from it count once."""
    roots = set()
    for v in builds:
        seen = {v}
        while (origin := matched_origin(entries.get(v, {}))) and origin not in seen:
            v = origin
            seen.add(v)
        roots.add(v)
    return roots


def _h(v: int) -> str:
    return f"0x{v:X}"


@dataclass
class Result:
    confidence: str
    method: str
    evidence: str
    note: str | None = None

    def apply(self, entry: dict) -> dict:
        out = {
            k: v
            for k, v in entry.items()
            if k in ("rva", "offset", "value", "name", "type", "signature", "source")
        }
        out["confidence"] = self.confidence
        out["method"] = self.method
        out["evidence"] = "auto: " + self.evidence
        origin = matched_prefix(entry)
        if origin:
            out["evidence"] = f"{origin}; {self.evidence}"
            if self.method == "reference":  # it was found by matching, not copied
                out["method"] = entry.get("method", "call-pattern")
        layout = str(entry.get("note", "")).split("; ")[0]
        notes = [layout] if layout.startswith("bitfield") else []  # part of the layout: keep it
        if self.note:
            notes.append(self.note)
        if notes:
            out["note"] = "; ".join(notes)
        return out


@dataclass
class Context:
    vid: str
    binary: Binary
    # class -> method name -> rva (this build), from the map
    methods: dict[str, dict[str, int]] = field(default_factory=dict)
    sizes: dict[str, int] = field(default_factory=dict)
    # (class, name) -> {version: rva} in other builds (SAMP-API labels and map entries)
    other_builds: dict[tuple[str, str], dict[str, int]] = field(
        default_factory=lambda: defaultdict(dict)
    )
    # (class, name) -> {version: map entry} for every build
    entries: dict[tuple[str, str], dict[str, dict]] = field(
        default_factory=lambda: defaultdict(dict)
    )
    binaries: dict[str, Binary] = field(default_factory=dict)
    known_starts: frozenset[int] = frozenset()
    docs: list = field(default_factory=list)  # (path, doc) pairs of the whole map
    others: dict = field(default_factory=dict)  # per-build contexts of other builds
    memo: dict = field(default_factory=dict)  # crossbuild caches

    def fn(self, rva: int) -> Function:
        return self.binary.function(rva, self.known_starts)

    def binary_for(self, vid: str) -> Binary:
        if vid not in self.binaries:
            self.binaries[vid] = Binary.load(BINARIES_DIR / vid / "samp.dll")
        return self.binaries[vid]


# ------------------------------------------------------------------------------ functions


def parse_signature(sig: str) -> tuple[str, list[str]]:
    """'void __thiscall(CChat* this, int n)' -> ('__thiscall', ['int']) (stack args only)."""
    head, _, rest = sig.partition("(")
    conv = head.split()[-1] if head.split() else "__cdecl"
    args = [a.strip() for a in rest.rsplit(")", 1)[0].split(",") if a.strip()]
    types = []
    for a in args:
        if a.endswith(" this"):
            continue
        parts = a.rsplit(" ", 1)
        t = parts[0] if len(parts) == 2 and not parts[1].endswith("*") else a
        types.append(t.strip())
    return conv, types


def check_function(ctx: Context, cls: str, item: dict, rva: int) -> Result:
    b = ctx.binary
    ok_start, why_start = b.looks_like_function_start(rva)
    if not ok_start:
        return Result(
            "unverified",
            "reference",
            f"start check failed: {why_start}",
            "address does not look like a function start",
        )
    fn = ctx.fn(rva)
    if fn.protected_stub:
        ev = f"start ({why_start}); entry is a jmp into the protector section {fn.protected_stub}"
        return Result("likely", "xref", ev, "body is obfuscated; identity not checked")
    if fn.truncated and not fn.rets:
        return Result(
            "unverified",
            "reference",
            "disassembly did not reach a ret",
            "could not determine function extent",
        )
    entry = item["versions"].get(ctx.vid, {})
    conv, types = parse_signature(entry.get("signature") or item.get("signature", "void __cdecl()"))
    expected = 0 if conv == "__cdecl" else stack_bytes(types)
    facts = [f"start ({why_start})"]
    stack_ok: bool | None
    if not fn.rets:
        stack_ok = None
        facts.append("no ret (noreturn or tail call)")
    elif expected is None:
        stack_ok = None
        facts.append(f"ret {sorted(fn.rets)}; argument sizes unknown")
    else:
        stack_ok = fn.rets == {expected}
        facts.append(
            f"ret {_h(expected)} matches {len(types)} stack arg(s)"
            if stack_ok
            else f"ret {sorted(_h(r) for r in fn.rets)} but signature needs {_h(expected)}"
        )
    this_ok = True
    if conv == "__thiscall":
        size = ctx.sizes.get(cls)
        if fn.this_accesses and not fn.reads_ecx_first:
            this_ok = False
            facts.append("ecx written before read")
        if size is not None:
            beyond = [a for a in fn.this_accesses if not a.indexed and a.disp >= size]
            if beyond:  # casts doubt on the recorded size, not on this function
                facts.append(f"this+{_h(beyond[0].disp)} beyond recorded sizeof {_h(size)}")
    matches, conflicts = [], []
    for other_vid, orva in sorted(ctx.other_builds.get((cls, item["name"]), {}).items()):
        other_fn = ctx.binary_for(other_vid).function(orva)
        sim = similarity(fn, other_fn)
        if different_game_calls(fn, other_fn):
            conflicts.append((other_vid, orva))
        elif sim >= SIM_THRESHOLD:
            matches.append((other_vid, orva, sim))
    # A match only identifies the function if nothing else is as close (look-alikes).
    distinct, ambiguous = [], []
    for m in matches:
        why = crossbuild.distinct_match(ctx, rva, m[0], m[1], cls)
        (ambiguous if why else distinct).append((m, why))
    if distinct:
        facts.append(
            "same code as " + ", ".join(f"{v} {_h(r)} ({sim:.2f})" for (v, r, sim), _ in distinct)
        )
    if ambiguous:
        (v, r, sim), why = ambiguous[0]
        facts.append(
            f"similar to {len(ambiguous)} more build(s) but not distinctly, "
            f"e.g. {v} {_h(r)} ({sim:.2f}): {why}"
        )
    distinct_matches = [m for m, _ in distinct]
    if conflicts:
        facts.append(
            "calls other gta_sa.exe functions than "
            + ", ".join(f"{v} {_h(r)}" for v, r in conflicts)
        )
    evidence = "; ".join(facts)
    if conflicts and len(conflicts) >= len(matches):
        return Result("unverified", "reference", evidence, "not the same function as elsewhere")
    if stack_ok is False or not this_ok:
        return Result("unverified", "reference", evidence, "ABI check failed")
    origin = matched_origin(item["versions"].get(ctx.vid, {}))
    if origin:  # derived by matching: inherits the identity of a verified origin entry
        src = ctx.entries[(cls, item["name"])].get(origin, {})
        ok = [m for m in distinct_matches if m[0] == origin and m[2] >= 0.9]
        if ok and src.get("confidence") == "verified":
            return Result("verified", "call-pattern", evidence)
    entries = ctx.entries[(cls, item["name"])]
    if len(independent(entries, [m[0] for m in distinct_matches])) >= 2:
        return Result("verified", "call-pattern", evidence)
    if matches or (stack_ok and expected):
        note = None if distinct_matches or not matches else "look-alike code; identity not settled"
        return Result("likely", "call-pattern" if matches else "xref", evidence, note)
    return Result("unverified", "reference", evidence, "no independent corroboration")


# -------------------------------------------------------------------------------- globals


def _mem_operand_insn(b: Binary, site: int, target_va: int):
    """Decode the instruction whose memory operand is the absolute address at `site`."""
    for start in range(site - 1, site - 4, -1):
        insn = b.decode_at(start)
        if insn is None or not (start < site and start + insn.size >= site + 4):
            continue
        for op in insn.operands:
            if op.type == CS_OP_MEM and op.mem.base == 0 and op.mem.disp & 0xFFFFFFFF == target_va:
                return insn
    return None


def _linkage(ctx: Context, cls: str, insn) -> str | None:
    """mov reg, [global] ... (mov ecx, reg) ... call <method of cls>."""
    b = ctx.binary
    if insn.id != X.X86_INS_MOV or insn.operands[0].type != CS_OP_REG:
        return None
    holders = {insn.operands[0].reg}
    methods = {v: k for k, v in ctx.methods.get(cls, {}).items()}
    pc = insn.address + insn.size
    for _ in range(LINK_WINDOW):
        nxt = b.decode_at(pc)
        if nxt is None:
            return None
        if nxt.id == X.X86_INS_CALL:
            op = nxt.operands[0]
            if X.X86_REG_ECX in holders and op.type != CS_OP_MEM and op.imm in methods:
                load = f"{insn.mnemonic} {insn.op_str} at {_h(insn.address)}"
                return f"{load} -> ecx -> call {cls}::{methods[op.imm]}"
            return None
        if (
            nxt.id == X.X86_INS_MOV
            and len(nxt.operands) == 2
            and nxt.operands[0].type == CS_OP_REG
            and nxt.operands[1].type == CS_OP_REG
        ):
            if nxt.operands[1].reg in holders:
                holders.add(nxt.operands[0].reg)
            else:
                holders.discard(nxt.operands[0].reg)
        else:
            _, written = nxt.regs_access()
            holders -= set(written)
        if nxt.id in (X.X86_INS_RET, X.X86_INS_JMP):
            return None
        pc += nxt.size
    return None


def check_global(ctx: Context, cls: str, item: dict, rva: int) -> Result:
    b = ctx.binary
    sec = b.section_of(rva)
    if sec not in (".data", ".rdata"):
        return Result(
            "unverified",
            "reference",
            f"address is in {sec or 'no section'}",
            "not in a data section",
        )
    va = b.va(rva)
    insns = [i for s in b.code_refs_to(rva) if (i := _mem_operand_insn(b, s, va))]
    if not insns:
        prot = [s for s in b.abs_refs.get(rva, []) if b.is_protector(s)]
        if prot:
            return Result(
                "likely",
                "xref",
                f"in {sec}; referenced only from protector-obfuscated code "
                f"({len(prot)} site(s), e.g. {_h(prot[0])})",
            )
        return Result(
            "unverified", "reference", f"in {sec}; no instruction uses it", "no code references"
        )
    facts = [f"in {sec}", f"{len(insns)} instruction(s) use it"]
    gtype = item.get("type", "")
    link = None
    if gtype.endswith("*") and gtype[:-1] in ctx.methods:
        target_cls = gtype[:-1]
        links = [lk for i in insns if (lk := _linkage(ctx, target_cls, i))]
        if links:
            link = f"{len(links)} load(s) used as this for {target_cls} methods, e.g. {links[0]}"
    else:
        users = []
        for name, frva in sorted(ctx.methods.get(cls, {}).items(), key=lambda kv: kv[1]):
            if any(t == rva for _, t in ctx.fn(frva).data_refs):
                users.append(f"{cls}::{name}")
        if users:
            link = "used by " + ", ".join(users[:3]) + (" ..." if len(users) > 3 else "")
    agree, disagree, seen = crossbuild.global_agreement(ctx, item, rva)
    verdict = crossbuild.verdict(agree, disagree)
    cross = crossbuild.describe(agree, disagree, seen)
    if link:
        facts.append(link)
    if cross:
        facts.append(cross)
    if verdict == "disagree":
        return Result(
            "unverified", "reference", "; ".join(facts), "other builds' code uses another address"
        )
    if link and verdict == "agree":
        return Result("verified", "xref", "; ".join(facts))
    note = None
    if link and verdict == "none":
        note = "no aligned use in another build; neighbouring globals not ruled out"
    return Result("likely", "xref", "; ".join(facts), note)


# -------------------------------------------------------------------------------- members


def class_accesses(ctx: Context, cls: str) -> list[tuple[str, object]]:
    out = []
    for name, rva in sorted(ctx.methods.get(cls, {}).items(), key=lambda kv: kv[1]):
        for a in ctx.fn(rva).this_accesses:
            out.append((name, a))
    return out


def _nested_size(docs, name: str, vid: str) -> int | None:
    for _, d in docs:
        if d["name"] == name:
            e = (d.get("size") or {}).get(vid, {})
            return e.get("value")
    return None


def nested_accesses(
    ctx: Context, docs, owner: str, nested: str, size: int | None = None
) -> tuple[list, str]:
    """Accesses to a nested struct (e.g. CNetGame.Pools) from the owner's methods, either
    through a pointer member (`Pools* m_pPools`) or embedded by value (`ChatEntry m_entry[100]`).
    Displacements are rebased to the nested struct."""
    short = nested.split(".")[-1]
    owner_doc = next((d for _, d in docs if d["name"] == owner), None)
    size = size or _nested_size(docs, nested, ctx.vid)  # only needed for embedded structs
    if owner_doc is None:
        return [], owner
    ptr_offs, embedded = {}, []
    for m in owner_doc.get("members") or []:
        e = m["versions"].get(ctx.vid, {})
        if "offset" not in e:
            continue
        base, count = element(m.get("type", "").replace(f"{owner}::", ""))
        if base == f"{short}*":
            ptr_offs[e["offset"]] = m["name"]
        elif base == short:
            embedded.append((e["offset"], count or 1, m["name"]))
    out = []
    for name, rva in sorted(ctx.methods.get(owner, {}).items(), key=lambda kv: kv[1]):
        fn = ctx.fn(rva)
        if ptr_offs:
            for off, a in pointer_member_accesses(fn, set(ptr_offs)):
                out.append((f"{name} via {ptr_offs[off]}", a))
        for off, count, mname in embedded if size else ():
            for a in fn.this_accesses:
                if off <= a.disp < off + size * count:
                    rel = (a.disp - off) % size
                    out.append((f"{name} via {mname}", replace(a, disp=rel)))
    return out, owner


def check_member(
    item: dict,
    off: int,
    accesses: list[tuple[str, object]],
    cls: str,
    ctx: Context | None = None,
    struct: str | None = None,
) -> Result:
    """`cls` names where the accesses come from (the owner class, for a nested struct);
    `struct` is the type the member belongs to (`CNetGame.Pools`), default `cls`."""
    t = item.get("type", "")
    etype, count = element(t)
    width = type_size(etype) if count else type_size(t)
    total = type_size(t) or width or 1
    exact = [(n, a) for n, a in accesses if a.disp == off and not a.indexed]
    good = [(n, a) for n, a in exact if width and a.size == width]
    if good:
        n, a = good[0]
        ev = f"{len(good)} access(es) of width {width}, e.g. `{a.text}` in {cls}::{n} at {_h(a.at)}"
        if ctx is None:
            return Result("verified", "struct-access", ev)
        struct = struct or cls
        owner = struct.split(".")[0]
        agree, disagree, seen = crossbuild.member_agreement(ctx, item, off, accesses, owner, struct)
        verdict = crossbuild.verdict(agree, disagree)
        cross = crossbuild.describe(agree, disagree, seen)
        ev = f"{ev}; {cross}" if cross else ev
        if verdict == "agree":
            return Result("verified", "struct-access", ev)
        if verdict == "disagree":
            return Result(
                "unverified", "reference", ev, "other builds' code uses another offset here"
            )
        note = (
            "no aligned access in another build; neighbouring fields not ruled out"
            if verdict == "none"
            else "other builds partly disagree"
        )
        return Result("likely", "struct-access", ev, note)
    inside = [(n, a) for n, a in accesses if off <= a.disp < off + total]
    if exact or inside:
        n, a = (exact or inside)[0]
        return Result(
            "likely",
            "struct-access",
            f"{len(exact or inside)} access(es) at/inside the member, "
            f"e.g. `{a.text}` in {cls}::{n} at {_h(a.at)}",
        )
    return Result("unverified", "reference", "no this-relative access in the mapped methods", None)


# ---------------------------------------------------------------------------------- sizes


def check_size(ctx: Context, cls: str, size: int) -> Result | None:
    beyond = [
        (n, a)
        for n, a in class_accesses(ctx, cls)
        if not a.indexed and a.disp + max(a.size, 1) > size
    ]
    if beyond:
        n, a = max(beyond, key=lambda na: na[1].disp)
        return Result(
            "unverified",
            "reference",
            f"`{a.text}` in {cls}::{n} at {_h(a.at)} reaches past {_h(size)}",
            "recorded size is too small",
        )
    ctor = ctx.methods.get(cls, {}).get(cls)
    if ctor is None:
        return None
    seen = alloc_sites(ctx.binary, ctor)
    if not seen:
        return None
    hits = [s for s, p in seen if p == size]
    if hits:
        return Result(
            "verified",
            "xref",
            f"push {_h(size)}; call <alloc> before {cls}::{cls} call at {_h(hits[0])}",
        )
    site, pushed = seen[0]
    return Result(
        "unverified",
        "reference",
        f"allocation before {cls}::{cls} call at {_h(site)} pushes {_h(pushed)}",
        f"allocation size {_h(pushed)} differs",
    )


def check_nested_size(ctx: Context, docs, nested: str, size: int) -> Result | None:
    owner = nested.split(".")[0]
    short = nested.split(".")[-1]
    odoc = next((d for _, d in docs if d["name"] == owner), None)
    if odoc is None:
        return None
    members = []
    for m in odoc.get("members") or []:
        e = m["versions"].get(ctx.vid, {})
        if "offset" in e:
            members.append((e["offset"], m, e))
    members.sort(key=lambda x: x[0])
    # pointer member: `push size; call new ... mov [this+m_pX], eax`
    for off, m, _ in members:
        base, _count = element(m.get("type", "").replace(f"{owner}::", ""))
        if base != f"{short}*":
            continue
        for name, a in class_accesses(ctx, owner):
            if a.write and a.disp == off and a.size == 4 and not a.indexed:
                pushed = alloc_before(ctx.binary, a.at)
                if pushed is None:
                    continue
                if pushed == size:
                    return Result(
                        "verified",
                        "xref",
                        f"`push {_h(size)}; call <alloc>` before `{a.text}` "
                        f"({m['name']}) in {owner}::{name} at {_h(a.at)}",
                    )
                return Result(
                    "unverified",
                    "reference",
                    f"allocation before storing {m['name']} in {owner}::{name} "
                    f"at {_h(a.at)} is {_h(pushed)}",
                    f"allocation size {_h(pushed)} differs",
                )
    # embedded by value: the members around it must leave exactly size*count bytes
    for i, (off, m, e) in enumerate(members):
        base, count = element(m.get("type", "").replace(f"{owner}::", ""))
        if base != short or i + 1 >= len(members):
            continue
        nxt_off, nxt, ne = members[i + 1]
        known = {"verified", "likely"}
        if (
            nxt_off - off == size * (count or 1)
            and e.get("confidence") in known
            and ne.get("confidence") in known
        ):
            return Result(
                "likely",
                "struct-access",
                f"{owner}::{m['name']} at {_h(off)} and the next member {nxt['name']} "
                f"at {_h(nxt_off)} leave exactly {count or 1} x {_h(size)} bytes",
            )
    return None


# ----------------------------------------------------------------------------------- driver


def _build_context(vid: str, docs: list[tuple[Path, dict]], sampapi_root: Path | None) -> Context:
    ctx = Context(vid, Binary.load(BINARIES_DIR / vid / "samp.dll"))
    ctx.docs = docs
    starts = set()
    for _, doc in docs:
        for f in doc.get("functions") or []:
            e = f["versions"].get(vid, {})
            if "rva" in e:
                ctx.methods.setdefault(doc["name"], {})[f["name"]] = e["rva"]
                starts.add(e["rva"])
        se = (doc.get("size") or {}).get(vid, {})
        if "value" in se:
            ctx.sizes[doc["name"]] = se["value"]
    ctx.known_starts = frozenset(starts)

    ctx.binaries[vid] = ctx.binary
    if sampapi_root:
        vmap = sampapi_version_map()
        classes = [d["name"] for _, d in docs if "." not in d["name"]]
        for api_ver, other_vid in vmap.items():
            if other_vid == vid or not (BINARIES_DIR / other_vid / "samp.dll").exists():
                continue
            for cls, api in load_classes(sampapi_root, api_ver, classes).items():
                names = function_names(api.functions)
                for i, f in enumerate(api.functions):
                    ctx.other_builds[(cls, names[i])][other_vid] = f.rva
    # The map's own entries in other builds (they may correct SAMP-API), except entries that
    # were derived from this build by matching: those would only echo it back.
    for _, doc in docs:
        for f in doc.get("functions") or []:
            key = (doc["name"], f["name"])
            for v, e in f["versions"].items():
                ctx.entries[key][v] = e
                if v == vid or "rva" not in e or matched_origin(e) == vid:
                    continue
                if (BINARIES_DIR / v / "samp.dll").exists():
                    ctx.other_builds[key][v] = e["rva"]
    return ctx


def verify(
    vid: str, sampapi_root: Path | None, root: Path | None = None
) -> dict[str, dict[str, int]]:
    if vid not in version_ids():
        raise SystemExit(f"unknown version {vid}")
    paths = map_files(root) if root else map_files()
    docs = [(p, load(p)) for p in paths]
    ctx = _build_context(vid, docs, sampapi_root)
    stats: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    versions = version_ids()

    def record(kind: str, per: dict, res: Result | None):
        if res is None:
            return
        per[vid] = res.apply(per[vid])
        stats[kind][res.confidence] += 1

    for path, doc in docs:
        cls = doc["name"]
        owner_cls = cls.split(".")[0]
        for f in doc.get("functions") or []:
            e = f["versions"].get(vid, {})
            if owned(e):
                record("functions", f["versions"], check_function(ctx, cls, f, e["rva"]))
        for g in doc.get("globals") or []:
            e = g["versions"].get(vid, {})
            if owned(e):
                record("globals", g["versions"], check_global(ctx, cls, g, e["rva"]))
        if doc.get("members"):
            if "." in cls:  # nested struct: reached through the owner's methods
                acc, via = nested_accesses(ctx, docs, owner_cls, cls)
            else:
                acc, via = class_accesses(ctx, owner_cls), cls
            for m in doc["members"]:
                e = m["versions"].get(vid, {})
                if owned(e):
                    res = check_member(m, e["offset"], acc, via, ctx, cls)
                    record("members", m["versions"], res)
        se = (doc.get("size") or {}).get(vid, {})
        if owned(se):
            if "." in cls:
                record("sizes", doc["size"], check_nested_size(ctx, docs, cls, se["value"]))
            else:
                record("sizes", doc["size"], check_size(ctx, cls, se["value"]))
        text = format_doc(doc, versions, schema_ref_for(path))
        if path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8", newline="\n")
    return {k: dict(v) for k, v in stats.items()}
