"""Static analysis of a samp.dll build with pefile + capstone.

Everything here produces *evidence*: facts about the binary that can be re-checked by anyone
with the same build (SHA-256 in data/versions.yaml). Nothing is executed.

Main facilities:

* :class:`Binary` - sections, relocations (absolute references), direct-call index.
* :meth:`Binary.function` - recursive-descent disassembly of one function, giving its
  instructions, `ret` stack sizes, calls, absolute data references and `this`-relative memory
  accesses (for __thiscall methods).
* :func:`shape` / :func:`similarity` - an address-independent token sequence of a function, so
  the same function can be recognised in another build.
"""

from __future__ import annotations

import bisect
import struct
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import cache, cached_property, lru_cache, wraps
from pathlib import Path
from typing import NamedTuple

import pefile
from capstone import CS_ARCH_X86, CS_MODE_32, CS_OP_IMM, CS_OP_MEM, CS_OP_REG, Cs
from capstone import x86_const as X

PADDING = {0xCC, 0x90}
# Instructions that essentially never occur in compiler output; seeing them means misalignment.
RARE = {
    "in",
    "out",
    "ins",
    "outs",
    "insb",
    "insd",
    "outsb",
    "outsd",
    "aaa",
    "aas",
    "aad",
    "aam",
    "daa",
    "das",
    "hlt",
    "arpl",
    "into",
    "bound",
    "les",
    "lds",
    "sahf",
    "lahf",
    "salc",
    "xlatb",
    "cli",
    "sti",
    "cmc",
    "wait",
    "retf",
    "iretd",
    "int1",
    "icebp",
    "lock",
    "pushal",
    "popal",
    "enter",
    "loop",
    "loopne",
    "loope",
    "jecxz",
    "fwait",
    "std",
}
MAX_FUNC = 0x8000  # bytes; larger extents are treated as analysis failure


class Mem(NamedTuple):
    base: int
    index: int
    scale: int
    disp: int


class Operand(NamedTuple):
    """Only the field for its `type` is set: reg, imm or mem."""

    type: int
    size: int
    access: int
    reg: int | None
    imm: int | None
    mem: Mem | None


class Insn:
    """The parts of a capstone instruction the tools use, with the same names. A capstone object
    takes about 5 KB, and a matching run keeps several hundred thousand instructions."""

    __slots__ = ("address", "size", "id", "mnemonic", "op_str", "operands", "groups", "_regs")
    _shared: dict = {}  # equal operands and register lists are one object
    _names: dict[int, str] = {}

    def __init__(self, src):
        def share(value):
            return self._shared.setdefault(value, value)

        self.address, self.size, self.id = src.address, src.size, src.id
        self.mnemonic, self.op_str = sys.intern(src.mnemonic), sys.intern(src.op_str)
        ops = []
        for o in src.operands:
            m = o.mem if o.type == CS_OP_MEM else None
            op = Operand(
                o.type,
                o.size,
                o.access,
                o.reg if o.type == CS_OP_REG else None,
                o.imm if o.type == CS_OP_IMM else None,
                Mem(m.base, m.index, m.scale, m.disp) if m is not None else None,
            )
            ops.append(share(op))
            for r in (op.reg, *(op.mem[:2] if op.mem else ())):
                if r and r not in self._names:
                    self._names[r] = src.reg_name(r)
        self.operands = share(tuple(ops))
        self.groups = share(tuple(src.groups))
        read, written = src.regs_access()
        self._regs = share((tuple(read), tuple(written)))

    def regs_access(self) -> tuple[tuple[int, ...], tuple[int, ...]]:
        """(registers read, registers written)"""
        return self._regs

    def group(self, gid: int) -> bool:
        return gid in self.groups

    def reg_name(self, reg: int) -> str:
        return self._names[reg]


@dataclass
class Access:
    disp: int
    size: int  # operand size in bytes (0 for lea)
    write: bool
    at: int  # rva of the instruction
    text: str
    indexed: bool = False  # [this + reg*scale + disp]: an array element access


@dataclass
class Function:
    rva: int
    insns: list  # Insn (or capstone instructions), sorted by address
    rets: set[int] = field(default_factory=set)  # stack bytes popped by `ret N`
    calls: list[tuple[int, int]] = field(default_factory=list)  # (site rva, target rva)
    tail_jumps: list[tuple[int, int]] = field(default_factory=list)
    data_refs: list[tuple[int, int]] = field(default_factory=list)  # (site rva, target rva)
    this_accesses: list[Access] = field(default_factory=list)
    reads_ecx_first: bool = False  # ecx used before being written (thiscall-like)
    truncated: bool = False
    protected_stub: str | None = None  # section a `jmp` stub leads into (R1/R2 protector)
    # Results of shape(), detail() and similarity(): each function is compared many times, and
    # its instructions never change once it is disassembled.
    memo: dict = field(default_factory=dict, repr=False, compare=False)

    @property
    def size(self) -> int:
        if not self.insns:
            return 0
        last = self.insns[-1]
        return last.address + last.size - self.rva


@lru_cache(maxsize=64)
def _sorted_starts(starts: frozenset[int]) -> list[int]:
    return sorted(starts)


class Binary:
    _cache: dict[Path, Binary] = {}

    @classmethod
    def load(cls, path: Path) -> Binary:
        """Shared instance per file, so disassembly caches survive across steps."""
        key = Path(path).resolve()
        if key not in cls._cache:
            cls._cache[key] = cls(key)
        return cls._cache[key]

    def __init__(self, path: Path):
        self.path = path
        self.data = path.read_bytes()
        pe = pefile.PE(data=self.data, fast_load=True)
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_BASERELOC"]]
        )
        self.image_base = pe.OPTIONAL_HEADER.ImageBase
        self.sections = [
            (
                s.Name.rstrip(b"\0").decode(),
                s.VirtualAddress,
                max(s.Misc_VirtualSize, s.SizeOfRawData),
                s.PointerToRawData,
                s.SizeOfRawData,
                s.Characteristics,
            )
            for s in pe.sections
        ]
        self.reloc_sites: set[int] = set()
        for block in getattr(pe, "DIRECTORY_ENTRY_BASERELOC", []):
            for e in block.entries:
                if e.type == 3:  # IMAGE_REL_BASED_HIGHLOW
                    self.reloc_sites.add(e.rva)
        pe.close()
        name, va, vsize, raw, rawsize, _ = next(s for s in self.sections if s[0] == ".text")
        self.text_start, self.text_end = va, va + vsize
        self.cs = Cs(CS_ARCH_X86, CS_MODE_32)
        self.cs.detail = True

    # ----------------------------------------------------------------------- addressing
    def section_of(self, rva: int) -> str | None:
        for name, va, vsize, *_ in self.sections:
            if va <= rva < va + vsize:
                return name
        return None

    def is_protector(self, rva: int) -> bool:
        """Sections added by the code protector used on 0.3.7-R1/R2 (.poop0-2)."""
        return (self.section_of(rva) or "").startswith(".poop")

    def is_code(self, rva: int) -> bool:
        return self.text_start <= rva < self.text_end

    def is_data(self, rva: int) -> bool:
        return self.section_of(rva) in (".data", ".rdata")

    def offset(self, rva: int) -> int | None:
        for _name, va, _vsize, raw, rawsize, _ in self.sections:
            if va <= rva < va + rawsize:
                return raw + rva - va
        return None

    def read(self, rva: int, n: int) -> bytes:
        off = self.offset(rva)
        return b"" if off is None else self.data[off : off + n]

    def u32(self, rva: int) -> int | None:
        b = self.read(rva, 4)
        return struct.unpack("<I", b)[0] if len(b) == 4 else None

    def va(self, rva: int) -> int:
        return self.image_base + rva

    def rva_of(self, va: int) -> int:
        return va - self.image_base

    # -------------------------------------------------------------------- reference indexes
    @cached_property
    def abs_refs(self) -> dict[int, list[int]]:
        """target rva -> relocated sites holding its absolute address."""
        out: dict[int, list[int]] = defaultdict(list)
        for site in self.reloc_sites:
            v = self.u32(site)
            if v is not None:
                out[self.rva_of(v)].append(site)
        for v in out.values():
            v.sort()
        return out

    @cached_property
    def call_index(self) -> dict[int, list[int]]:
        """target rva -> rvas of `call rel32` (E8) instructions in .text that reach it.

        Byte scanning can produce false positives inside other instructions; callers that need
        certainty re-decode the site (see :meth:`decoded_call_sites`).
        """
        out: dict[int, list[int]] = defaultdict(list)
        start = self.offset(self.text_start)
        end = start + (self.text_end - self.text_start)
        blob = self.data
        i = blob.find(b"\xe8", start, end - 5)
        while i != -1:
            rel = struct.unpack_from("<i", blob, i + 1)[0]
            site = self.text_start + (i - start)
            tgt = site + 5 + rel
            if self.text_start <= tgt < self.text_end:
                out[tgt].append(site)
            i = blob.find(b"\xe8", i + 1, end - 5)
        return out

    def decode_at(self, rva: int) -> Insn | None:
        code = self.read(rva, 16)
        for insn in self.cs.disasm(code, rva, 1):
            return Insn(insn)
        return None

    def decoded_call_sites(self, target: int) -> list[int]:
        sites = []
        for s in self.call_index.get(target, []):
            insn = self.decode_at(s)
            if insn is not None and insn.id == X.X86_INS_CALL and insn.size == 5:
                sites.append(s)
        return sites

    def code_refs_to(self, target: int) -> list[int]:
        """Relocated references to `target` located in .text (i.e. instructions using it)."""
        return [s for s in self.abs_refs.get(target, []) if self.is_code(s)]

    def instruction_containing(self, site: int, back: int = 12):
        """Decode the instruction that contains byte `site` (a reloc inside an operand)."""
        for start in range(site - 1, site - back, -1):
            insn = self.decode_at(start)
            if (
                insn is not None
                and start < site < start + insn.size
                and start + insn.size >= site + 4
            ):
                return insn
        return None

    def looks_like_function_start(self, rva: int) -> tuple[bool, str]:
        if not self.is_code(rva):
            return False, f"0x{rva:X} is not in .text"
        insn = self.decode_at(rva)
        if insn is None:
            return False, "does not decode"
        prev = self.read(rva - 3, 3)
        after_pad = len(prev) == 3 and prev[2] in PADDING | {0x00}
        after_ret = len(prev) == 3 and (prev[2] == 0xC3 or prev[0] == 0xC2)
        aligned_after_pad = rva % 16 == 0 and (after_pad or after_ret)
        callers = self.decoded_call_sites(rva)
        refs = self.abs_refs.get(rva, [])
        branched = self.branch_sources(rva)
        reasons = []
        if callers:
            reasons.append(f"{len(callers)} direct call(s)")
        if refs:
            reasons.append(f"{len(refs)} absolute reference(s)")
        if aligned_after_pad:
            reasons.append("16-byte aligned after padding")
        elif after_ret and not branched:
            reasons.append("directly follows a ret")
        if self.has_prologue(rva) and (after_pad or after_ret):
            reasons.append("standard prologue")
        if branched and not (callers or refs):
            return False, f"branched to from 0x{branched[0]:X} (inside a function)"
        if refs and not callers and not aligned_after_pad:
            # Something points here, but jump tables and the protector's data do that too.
            outer = self.enclosing_function(rva)
            if outer is not None:
                return False, f"inside the function at 0x{outer:X}"
        ok = bool(reasons)
        return ok, ", ".join(reasons) if reasons else "no callers, references or alignment"

    def enclosing_function(self, rva: int, window: int = 0x1000) -> int | None:
        """The nearest 16-byte aligned function start before `rva` whose code runs through it."""
        for start in range((rva - 1) & ~15, max(self.text_start, rva - window), -16):
            before = self.read(start - 1, 1)
            if before and before[0] in PADDING:
                inside = any(i.address == rva for i in self.function(start).insns)
                return start if inside else None
        return None

    @cache  # noqa: B019
    def protector_skip(self, rva: int) -> int:
        def bad(k: int) -> int:
            n = 0
            for insn in self.cs.disasm(self.read(rva + k, 24), rva + k, 4):
                n += insn.mnemonic in RARE
            return n + (4 - sum(1 for _ in self.cs.disasm(self.read(rva + k, 24), rva + k, 4)))

        return min(range(5), key=lambda k: (bad(k), k))

    def has_prologue(self, rva: int) -> bool:
        code = self.read(rva, 3)
        return code[:3] == b"\x55\x8b\xec" or code[:2] in (b"\x6a\xff", b"\x83\xec", b"\x81\xec")

    def branch_sources(self, target: int, window: int = 0x400) -> list[int]:
        """Decoded jumps (short/near, conditional or not) to `target` from just before it."""
        out = []
        lo = max(self.text_start, target - window)
        blob = self.read(lo, target - lo)
        for i in range(len(blob)):
            op = blob[i]
            if (0x70 <= op <= 0x7F or op == 0xEB) and i + 2 <= len(blob):
                rel = int.from_bytes(blob[i + 1 : i + 2], "little", signed=True)
                if lo + i + 2 + rel == target:
                    out.append(lo + i)
            elif op == 0x0F and i + 6 <= len(blob) and 0x80 <= blob[i + 1] <= 0x8F:
                rel = int.from_bytes(blob[i + 2 : i + 6], "little", signed=True)
                if lo + i + 6 + rel == target:
                    out.append(lo + i)
            elif op == 0xE9 and i + 5 <= len(blob):
                rel = int.from_bytes(blob[i + 1 : i + 5], "little", signed=True)
                if lo + i + 5 + rel == target:
                    out.append(lo + i)
        # keep only sources that really decode as that jump
        good = []
        for s in out:
            insn = self.decode_at(s)
            if insn is not None and insn.group(X.X86_GRP_JUMP) and insn.operands:
                op = insn.operands[0]
                if op.type == CS_OP_IMM and op.imm == target:
                    good.append(s)
        return good

    # ---------------------------------------------------------------------- disassembly
    def function(self, rva: int, stop_at: frozenset[int] = frozenset()) -> Function:
        """Recursive-descent disassembly. Jumps to addresses in `stop_at` (other known
        function starts) are treated as tail calls, not as part of this function."""
        starts = _sorted_starts(stop_at)
        i = bisect.bisect_right(starts, rva)
        limit = min([rva + MAX_FUNC, *starts[i : i + 1]])
        # Only the next start and whether `rva` is one itself matter, so the result (and what
        # is remembered with it) is shared between callers that know different functions.
        return self._function(rva, limit, i > 0 and starts[i - 1] == rva)

    @lru_cache(maxsize=65536)  # noqa: B019 - Binary objects live for the whole run
    def _function(self, rva: int, limit: int, is_start: bool) -> Function:
        insns: dict[int, object] = {}
        todo = [rva]
        fn = Function(rva=rva, insns=[])
        while todo:
            pc = todo.pop()
            while pc not in insns:
                if not (rva <= pc < limit) or not self.is_code(pc):
                    fn.truncated = True
                    break
                insn = self.decode_at(pc)
                if insn is None:
                    fn.truncated = True
                    break
                insns[pc] = insn
                nxt = pc + insn.size
                gid = insn.id
                if gid == X.X86_INS_RET:
                    ops = insn.operands
                    fn.rets.add(ops[0].imm if ops else 0)
                    break
                if gid == X.X86_INS_INT3:
                    break
                if gid == X.X86_INS_CALL:
                    op = insn.operands[0]
                    if op.type == CS_OP_IMM:
                        fn.calls.append((pc, op.imm))
                        if self.is_protector(op.imm):
                            # The protector replaced an instruction with a 5-byte call to a
                            # per-site stub; the stub returns past the original instruction,
                            # leaving 0-4 junk bytes. Resume where the code decodes sensibly.
                            nxt += self.protector_skip(nxt)
                    pc = nxt
                    continue
                if gid == X.X86_INS_JMP:
                    op = insn.operands[0]
                    if op.type == CS_OP_IMM:
                        tgt = op.imm
                        if pc == rva and self.is_protector(tgt):
                            fn.protected_stub = self.section_of(tgt)
                        if (is_start and tgt == rva) or not (rva <= tgt < limit):
                            fn.tail_jumps.append((pc, tgt))
                        else:
                            todo.append(tgt)
                    break  # indirect jmp (switch table / tail call) ends the block
                if insn.group(X.X86_GRP_JUMP):  # conditional
                    op = insn.operands[0]
                    if op.type == CS_OP_IMM and rva <= op.imm < limit:
                        todo.append(op.imm)
                pc = nxt
        fn.insns = [insns[a] for a in sorted(insns)]
        self._collect(fn)
        return fn

    def _collect(self, fn: Function) -> None:
        this_regs = {X.X86_REG_ECX}
        ecx_written = False
        first_ecx_decided = False
        for insn in fn.insns:
            regs_read, regs_written = insn.regs_access()
            if not first_ecx_decided:
                if X.X86_REG_ECX in regs_read or X.X86_REG_CX in regs_read:
                    fn.reads_ecx_first = not ecx_written
                    first_ecx_decided = True
                elif X.X86_REG_ECX in regs_written:
                    ecx_written = True
                    first_ecx_decided = True
            # absolute data references (operands relocated by the loader)
            for site in range(insn.address + 1, insn.address + insn.size - 3):
                if site in self.reloc_sites:
                    v = self.u32(site)
                    if v is not None:
                        fn.data_refs.append((insn.address, self.rva_of(v)))
            # this-relative accesses
            for op in insn.operands:
                if op.type == CS_OP_MEM and op.mem.base in this_regs:
                    if insn.id == X.X86_INS_LEA:
                        size, write = 0, False
                    else:
                        size = op.size
                        write = bool(op.access & 2)  # CS_AC_WRITE
                    fn.this_accesses.append(
                        Access(
                            op.mem.disp,
                            size,
                            write,
                            insn.address,
                            f"{insn.mnemonic} {insn.op_str}",
                            op.mem.index != 0,
                        )
                    )
            # propagate `this` through register moves; any other write kills it
            if (
                insn.id == X.X86_INS_MOV
                and len(insn.operands) == 2
                and insn.operands[0].type == CS_OP_REG
                and insn.operands[1].type == CS_OP_REG
            ):
                dst, src = insn.operands[0].reg, insn.operands[1].reg
                if src in this_regs:
                    this_regs.add(dst)
                else:
                    this_regs.discard(dst)
                continue
            if insn.id == X.X86_INS_CALL:
                this_regs -= {X.X86_REG_EAX, X.X86_REG_ECX, X.X86_REG_EDX}
                continue
            for r in regs_written:
                this_regs.discard(r)


def pointer_member_accesses(fn: Function, member_offsets: set[int]) -> list[tuple[int, Access]]:
    """Accesses through pointers loaded from `this` members: `mov r, [this+off]` then `[r+d]`.
    Returns (member offset, access with disp relative to the pointed-to object)."""
    this_regs = {X.X86_REG_ECX}
    ptrs: dict[int, int] = {}
    out = []
    for insn in fn.insns:
        ops = insn.operands
        for op in ops:
            if op.type == CS_OP_MEM and op.mem.base in ptrs:
                size = 0 if insn.id == X.X86_INS_LEA else op.size
                out.append(
                    (
                        ptrs[op.mem.base],
                        Access(
                            op.mem.disp,
                            size,
                            bool(op.access & 2),
                            insn.address,
                            f"{insn.mnemonic} {insn.op_str}",
                            op.mem.index != 0,
                        ),
                    )
                )
        _, written = insn.regs_access()
        if (
            insn.id == X.X86_INS_MOV
            and len(ops) == 2
            and ops[0].type == CS_OP_REG
            and ops[1].type == CS_OP_MEM
            and ops[1].mem.base in this_regs
            and not ops[1].mem.index
            and ops[1].mem.disp in member_offsets
        ):
            dst = ops[0].reg
            this_regs.discard(dst)
            ptrs[dst] = ops[1].mem.disp
            continue
        if (
            insn.id == X.X86_INS_MOV
            and len(ops) == 2
            and ops[0].type == CS_OP_REG
            and ops[1].type == CS_OP_REG
        ):
            dst, src = ops[0].reg, ops[1].reg
            ptrs.pop(dst, None)
            this_regs.discard(dst)
            if src in this_regs:
                this_regs.add(dst)
            elif src in ptrs:
                ptrs[dst] = ptrs[src]
            continue
        if insn.id == X.X86_INS_CALL:
            for r in (X.X86_REG_EAX, X.X86_REG_ECX, X.X86_REG_EDX):
                ptrs.pop(r, None)
                this_regs.discard(r)
            continue
        for r in written:
            ptrs.pop(r, None)
            this_regs.discard(r)
    return out


# --------------------------------------------------------------------- similarity / shapes


def _memoised(compute):
    """Compute a function's token list once. Callers must not modify the list."""
    key = compute.__name__

    @wraps(compute)
    def wrapper(fn: Function) -> list[str]:
        if key not in fn.memo:
            fn.memo[key] = compute(fn)
        return fn.memo[key]

    return wrapper


@_memoised
def shape(fn: Function) -> list[str]:
    """Address-independent token sequence: mnemonic + operand kinds. Register names are kept
    (stable within one compiler), displacements and immediates are bucketed so moved struct
    offsets and addresses do not break the match."""
    toks = []
    for insn in fn.insns:
        if insn.id == X.X86_INS_CALL and insn.operands:
            op = insn.operands[0]
            if op.type == CS_OP_IMM or (op.type == CS_OP_MEM and not op.mem.base):
                toks.append("call X")  # direct, import or protector-stub call
                continue
        parts = [insn.mnemonic]
        for op in insn.operands:
            if op.type == CS_OP_REG:
                parts.append(insn.reg_name(op.reg))
            elif op.type == CS_OP_IMM:
                v = op.imm & 0xFFFFFFFF
                parts.append(f"i{v}" if v < 0x100 else "I")
            elif op.type == CS_OP_MEM:
                base = insn.reg_name(op.mem.base) if op.mem.base else "-"
                idx = insn.reg_name(op.mem.index) if op.mem.index else "-"
                parts.append(f"[{base}+{idx}*{op.mem.scale}]{op.size}")
        toks.append(" ".join(parts))
    return toks


@_memoised
def detail(fn: Function) -> list[str]:
    """Like `shape`, but keeps struct displacements and small immediates exactly (addresses
    still become `A`). Separates look-alike functions such as `mov eax, [ecx+X]; ret` getters."""
    toks = []
    for insn in fn.insns:
        if insn.id == X.X86_INS_CALL:
            toks.append("call X")
            continue
        if X.X86_GRP_JUMP in insn.groups and insn.operands[0].type == CS_OP_IMM:
            toks.append(f"{insn.mnemonic} A")  # branch target: an address
            continue
        parts = [insn.mnemonic]
        for op in insn.operands:
            if op.type == CS_OP_REG:
                parts.append(insn.reg_name(op.reg))
            elif op.type == CS_OP_IMM:
                v = op.imm & 0xFFFFFFFF
                parts.append(f"i{v:x}" if v < 0x10000 else "A")
            elif op.type == CS_OP_MEM:
                base = insn.reg_name(op.mem.base) if op.mem.base else "-"
                idx = insn.reg_name(op.mem.index) if op.mem.index else "-"
                disp = op.mem.disp & 0xFFFFFFFF
                d = f"{disp:x}" if op.mem.base and disp < 0x10000 or disp >= 0xFFFF0000 else "A"
                parts.append(f"[{base}+{idx}*{op.mem.scale}+{d}]{op.size}")
        toks.append(" ".join(parts))
    return toks


def _ratio(tokens, a: Function, b: Function) -> float:
    key = (tokens.__name__, id(b))
    if key not in a.memo:
        ta, tb = tokens(a), tokens(b)
        value = SequenceMatcher(None, ta, tb, autojunk=False).ratio() if ta and tb else 0.0
        a.memo[key] = (value, b)  # holding `b` keeps its id from being reused
    return a.memo[key][0]


def detail_similarity(a: Function, b: Function) -> float:
    return _ratio(detail, a, b)


def similarity(a: Function, b: Function) -> float:
    return _ratio(shape, a, b)


# --------------------------------------------------------------------- type sizes / ABI

SCALAR_SIZES = {
    "char": 1,
    "signed char": 1,
    "unsigned char": 1,
    "bool": 1,
    "NUMBER": 1,
    "BYTE": 1,
    "short": 2,
    "unsigned short": 2,
    "ID": 2,
    "WORD": 2,
    "wchar_t": 2,
    "int": 4,
    "unsigned int": 4,
    "long": 4,
    "unsigned long": 4,
    "BOOL": 4,
    "float": 4,
    "D3DCOLOR": 4,
    "TICK": 4,
    "GTAREF": 4,
    "DWORD": 4,
    "CMDPROC": 4,
    "double": 8,
    "__int64": 8,
    "long long": 8,
    "unsigned long long": 8,
}
BYVALUE_SIZES = {"CVector": 12, "CRect": 16, "CPoint": 8, "CMatrix": 64, "PlayerID": 6}


def type_size(t: str) -> int | None:
    t = t.replace("const ", "").strip()
    if t.endswith("*") or t.endswith("&"):
        return 4
    if "[" in t:
        base, _, rest = t.partition("[")
        n = rest.rstrip("]")
        el = type_size(base)
        return el * int(n) if (el and n.isdigit()) else None
    return SCALAR_SIZES.get(t) or BYVALUE_SIZES.get(t)


def element(t: str) -> tuple[str, int | None]:
    """Element type and count for arrays (`T[N]` -> (T, N)); (t, None) otherwise."""
    if "[" in t:
        base, _, rest = t.partition("[")
        n = rest.split("]")[0]
        return base.strip(), int(n) if n.isdigit() else None
    return t, None


def stack_bytes(param_types: list[str]) -> int | None:
    total = 0
    for t in param_types:
        s = type_size(t)
        if s is None:
            return None
        total += (s + 3) & ~3
    return total


def align(a: Function, b: Function) -> dict[int, int]:
    """Map instruction addresses of `a` to those of `b` where the two shapes match exactly
    (difflib 'equal' blocks). Used to carry operands (offsets, globals) across builds."""
    sa, sb = shape(a), shape(b)
    out: dict[int, int] = {}
    sm = SequenceMatcher(None, sa, sb, autojunk=False)
    for tag, i1, i2, j1, _j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                out[a.insns[i1 + k].address] = b.insns[j1 + k].address
    return out


GAME_CODE = range(0x401000, 0x857000)  # .text of gta_sa.exe 1.0, which never moves


def game_calls(fn: Function) -> frozenset[int]:
    """Fixed gta_sa.exe addresses `fn` calls (`mov edx, 0x5E4280; ...; call edx`)."""
    if "game calls" not in fn.memo:
        held: dict[int, int] = {}
        out = set()
        for i in fn.insns:
            ops = i.operands
            if i.id == X.X86_INS_CALL and ops and ops[0].type == CS_OP_REG:
                if ops[0].reg in held:
                    out.add(held[ops[0].reg])
            elif i.id == X.X86_INS_MOV and ops[0].type == CS_OP_REG:
                held.pop(ops[0].reg, None)
                if ops[1].type == CS_OP_IMM and ops[1].imm in GAME_CODE:
                    held[ops[0].reg] = ops[1].imm
        fn.memo["game calls"] = frozenset(out)
    return fn.memo["game calls"]


def different_game_calls(a: Function, b: Function) -> bool:
    """Both call into the game, but to entirely different functions: the game's addresses are
    the same for every samp.dll build, so `a` and `b` are not the same function."""
    x, y = game_calls(a), game_calls(b)
    return bool(x and y and not x & y)


def candidate_starts(b: Binary, lo: int, hi: int) -> list[int]:
    """Plausible function starts in [lo, hi): call/pointer targets and padded alignments."""
    out = set()
    for t in b.call_index:
        if lo <= t < hi:
            out.add(t)
    for t, sites in b.abs_refs.items():
        if lo <= t < hi and b.is_code(t) and sites:
            out.add(t)
    start = max(lo, b.text_start) & ~0xF
    for a in range(start, min(hi, b.text_end), 0x10):
        prev = b.read(a - 3, 3)
        if len(prev) == 3 and (prev[2] in PADDING | {0xC3} or prev[0] == 0xC2):
            out.add(a)  # aligned after padding, `ret` or `ret N`
    return sorted(out)


def alloc_before(b: Binary, site: int, window: int = 0xA0) -> int | None:
    """Size passed to the allocator (MSVC `operator new`) shortly before `site`.

    Decodes the code leading up to `site`, then walks back over `call X` instructions; the
    first X with many callers (an allocator, not a one-off helper) whose arguments are
    `push imm` below 1 MiB gives the size: `new(size)` or `calloc(count, size)`. Other
    instructions may sit between the pushes and the call.
    """
    insns = None
    for start in range(max(b.text_start, site - window), site):
        seq = list(b.cs.disasm(b.read(start, site - start), start))
        if seq and seq[-1].address + seq[-1].size == site:
            insns = seq
            break
    if not insns:
        return None
    for i in range(len(insns) - 1, -1, -1):
        call = insns[i]
        if call.id != X.X86_INS_CALL or call.operands[0].type != CS_OP_IMM:
            continue
        if len(b.call_index.get(call.operands[0].imm, [])) < 50:
            continue
        args: list[int] = []  # immediate arguments, first argument first
        for j in range(i - 1, max(-1, i - 8), -1):
            prev = insns[j]
            if prev.id == X.X86_INS_CALL or len(args) == 2:
                break
            if prev.id == X.X86_INS_PUSH:
                op = prev.operands[0]
                if op.type != CS_OP_IMM or not 0 < op.imm < 0x100000:
                    break
                args.append(op.imm)
        if len(args) == 1:
            return args[0]  # operator new(size)
        if len(args) == 2:
            return args[0] * args[1]  # calloc(count, size)
    return None


def alloc_sites(b: Binary, ctor: int) -> list[tuple[int, int]]:
    """(call site, size) for calls of `ctor` that follow an allocation (`new T(...)`)."""
    out = []
    for site in b.decoded_call_sites(ctor):
        size = alloc_before(b, site)
        if size is not None:
            out.append((site, size))
    return out
