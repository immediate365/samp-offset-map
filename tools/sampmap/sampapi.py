"""Import class data from a local checkout of BlastHack's SAMP-API (MIT).

Two kinds of data are extracted for one SAMP-API version folder:

* functions and globals: parsed from ``src/sampapi/<ver>/<Class>.cpp``, where every wrapper
  casts ``GetAddress(0x...)`` to a function pointer or variable pointer;
* member offsets and sizes: SAMP-API only declares structs, so the layouts are computed by
  clang (``-fdump-record-layouts``, MSVC x86 ABI, the headers' own ``pack(1)``). Nothing from
  SAMP-API is compiled into a program or executed: clang only parses the headers.

Imported values are always ``method: reference, confidence: unverified, source: sampapi``;
``sampmap verify`` is what promotes them, using evidence from the binaries.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

# --------------------------------------------------------------------------- functions/globals


@dataclass
class ApiFunction:
    cls: str  # owning class ("" for free functions)
    name: str
    rva: int
    conv: str  # __thiscall / __cdecl / __stdcall
    ret: str
    params: list[tuple[str, str]]  # (type, name), excluding `this`

    @property
    def signature(self) -> str:
        args = [f"{self.cls}* this"] if self.conv == "__thiscall" and self.cls else []
        args += [f"{t} {n}".strip() for t, n in self.params]
        return f"{self.ret} {self.conv}({', '.join(args)})"


@dataclass
class ApiGlobal:
    cls: str
    name: str  # SAMP-API accessor name, e.g. RefChat
    rva: int
    type: str  # type of the object stored at the address


@dataclass
class ApiClass:
    name: str
    functions: list[ApiFunction] = field(default_factory=list)
    globals: list[ApiGlobal] = field(default_factory=list)


_DEF = re.compile(
    r"^(?P<decl>[A-Za-z_][^\n;{}#]*?\(\s*(?P<params>[^()]*)\)\s*(?:const\s*)?)\{(?P<body>.*?)^\}",
    re.M | re.S,
)
_NAME = re.compile(r"(?P<qual>(?:\w+::)*)(?P<name>~?\w+)\s*\($")
_FUNC_CAST = re.compile(
    r"\(\(\s*(?P<ret>[\w\s\*&:]+?)\s*\(\s*(?P<conv>__thiscall|__cdecl|__stdcall)\s*\*\s*\)"
    r"\s*\((?P<args>[^()]*)\)\s*\)\s*GetAddress\(\s*(?P<addr>0x[0-9A-Fa-f]+)\s*\)"
)
_VAR_DEREF = re.compile(
    r"return\s+\*\s*\(\s*(?P<type>[\w\s\*:]+?)\s*\*\s*\)\s*GetAddress\(\s*(?P<addr>0x[0-9A-Fa-f]+)"
)
_VAR_PTR = re.compile(
    r"return\s+\(\s*(?P<type>[\w\s\*:]+?)\s*\*\s*\)\s*GetAddress\(\s*(?P<addr>0x[0-9A-Fa-f]+)"
)


def _norm_type(t: str) -> str:
    t = re.sub(r"\s+", " ", t.strip())
    t = re.sub(r"\s*\*", "*", t)
    t = re.sub(r"\s*&", "&", t)
    return t


def _split_params(params: str) -> list[tuple[str, str]]:
    params = params.strip()
    if not params or params == "void":
        return []
    out = []
    for p in params.split(","):
        p = _norm_type(p.split("=")[0])
        m = re.match(r"^(?P<type>.*?[\w\*&>])\s*(?P<name>\b\w+)$", p)
        if m and m.group("type").strip() not in ("", "const", "unsigned"):
            out.append((_norm_type(m.group("type")), m.group("name")))
        else:
            out.append((p, ""))
    return out


def parse_source(path: Path, file_class: str) -> ApiClass:
    text = path.read_text(encoding="utf-8", errors="replace")
    result = ApiClass(file_class)
    for m in _DEF.finditer(text):
        body = m.group("body")
        if "GetAddress" not in body:
            continue
        head = m.group("decl")[: m.group("decl").index("(") + 1]
        nm = _NAME.search(head.rstrip())
        if not nm:
            continue
        qual = nm.group("qual").rstrip(":").split("::")[-1] if nm.group("qual") else ""
        name = nm.group("name")
        cls = qual or file_class
        if fc := _FUNC_CAST.search(body):
            if "..." in m.group("params"):
                continue
            ret = _norm_type(fc.group("ret"))
            cast_args = [a for a in (_norm_type(x) for x in fc.group("args").split(",")) if a]
            params = _split_params(m.group("params"))
            if fc.group("conv") == "__thiscall" and cast_args:
                cast_args = cast_args[1:]  # drop `this`
            # Prefer the cast's types (they describe the real ABI), the declaration's names.
            if len(cast_args) == len(params):
                params = [(ct, pn) for ct, (_, pn) in zip(cast_args, params, strict=True)]
            if name == cls:
                ret = "void"  # constructor
            result.functions.append(
                ApiFunction(cls, name, int(fc.group("addr"), 16), fc.group("conv"), ret, params)
            )
        elif vd := _VAR_DEREF.search(body):
            result.globals.append(
                ApiGlobal(cls, name, int(vd.group("addr"), 16), _norm_type(vd.group("type")))
            )
        elif vp := _VAR_PTR.search(body):
            result.globals.append(
                ApiGlobal(cls, name, int(vp.group("addr"), 16), _norm_type(vp.group("type")))
            )
    return result


def load_classes(root: Path, api_version: str, classes: list[str]) -> dict[str, ApiClass]:
    src = root / "src" / "sampapi" / api_version
    return {c: parse_source(src / f"{c}.cpp", c) for c in classes if (src / f"{c}.cpp").exists()}


def revision(root: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


# --------------------------------------------------------------------------------- layouts


@dataclass
class Field:
    path: str  # dotted path from the record, e.g. m_localInfo.m_nId
    type: str
    offset: int
    size: int | None  # None if unknown (filled from sibling offsets)
    bits: str | None = None  # "3:1-1" for bitfields


@dataclass
class Record:
    name: str  # qualified name without the sampapi::vXXX:: prefix, e.g. CChat::ChatEntry
    size: int
    fields: list[Field]


_REC_START = re.compile(r"^\s*0 \| (?:class|struct|union) (?P<name>[^\s].*?)\s*$")
_LINE = re.compile(r"^\s*(?P<off>\d+)(?::(?P<bits>\d+-\d+))? \|(?P<indent> +)(?P<rest>.*)$")
_SIZE = re.compile(r"\[sizeof=(?P<size>\d+),")


def find_vcvars() -> Path | None:
    vswhere = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / (
        r"Microsoft Visual Studio\Installer\vswhere.exe"
    )
    if not vswhere.exists():
        return None
    out = subprocess.run(
        [str(vswhere), "-latest", "-products", "*", "-property", "installationPath"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    p = Path(out) / "VC" / "Auxiliary" / "Build" / "vcvarsall.bat"
    return p if p.exists() else None


API_NAMESPACES = {
    "0.3.7-R1": "v037r1",
    "0.3.7-R3-1": "v037r3",
    "0.3.7-R5-1": "v037r5",
    "0.3.DL-1": "v03dl",
}


def api_namespace(api_version: str) -> str:
    return API_NAMESPACES[api_version]


def dump_layouts(include_dir: Path, api_version: str, types: list[str], clang: str) -> str:
    """Run clang on a generated TU that includes the class headers; return the layout dump.
    `types` may contain nested names (CNetGame::Pools); headers come from the top-level part."""
    ns = api_namespace(api_version)
    headers = dict.fromkeys(t.split("::")[0] for t in types)
    tu = "".join(f'#include "sampapi/{api_version}/{c}.h"\n' for c in headers)
    # Full names: some headers also forward-declare a global class of the same name (CPed).
    sizes = ", ".join(f"sizeof(sampapi::{ns}::{t})" for t in types)
    tu += f"namespace {{ int sizes[] = {{{sizes}}}; }}\n"
    vcvars = find_vcvars()
    with tempfile.TemporaryDirectory() as tmp:
        cpp = Path(tmp) / "layouts.cpp"
        cpp.write_text(tu, encoding="utf-8")
        args = [
            clang,
            "--target=i686-pc-windows-msvc",
            "-fms-extensions",
            "-fms-compatibility",
            "-std=c++17",
            "-fsyntax-only",
            "-Xclang",
            "-fdump-record-layouts",
            "-I",
            str(include_dir),
            str(cpp),
        ]
        if vcvars and os.name == "nt":
            bat = Path(tmp) / "run.cmd"
            quoted = " ".join(f'"{a}"' for a in args)
            bat.write_text(f'@call "{vcvars}" x86 >nul 2>&1\r\n@{quoted}\r\n', encoding="utf-8")
            cmd = ["cmd", "/d", "/c", str(bat)]
        else:
            cmd = args
        proc = subprocess.run(cmd, capture_output=True, text=True, cwd=tmp)
        if proc.returncode != 0:
            raise RuntimeError(f"clang failed:\n{proc.stderr[-3000:]}")
        return proc.stdout


def find_clang() -> str | None:
    for c in (
        "clang++",
        r"C:\msys64\ucrt64\bin\clang++.exe",
        r"C:\Program Files\LLVM\bin\clang++.exe",
    ):
        if shutil.which(c) or Path(c).exists():
            return shutil.which(c) or c
    return None


def _clean_type(t: str, prefix: str) -> str:
    t = t.replace(prefix, "").replace("class ", "").replace("struct ", "").replace("union ", "")
    t = t.replace("sampapi::", "")
    t = t.replace("_Bool", "bool").replace("std::basic_string<char>", "std::string")
    t = re.sub(r"\s*\*", "*", t)
    t = re.sub(r"(\w)\[", r"\1[", t)
    return t.strip()


def parse_layouts(dump: str, ns_prefix: str) -> dict[str, Record]:
    """Parse clang's record-layout dump into Records with fields flattened through anonymous
    structs/unions (named nested records are kept as one field and get their own Record)."""
    records: dict[str, Record] = {}
    for block in dump.split("*** Dumping AST Record Layout"):
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        m = _REC_START.match(lines[0])
        if not m or not m.group("name").startswith(ns_prefix):
            continue
        name = m.group("name")[len(ns_prefix) :]
        if "(anonymous" in name or "(unnamed" in name:
            continue
        size_m = _SIZE.search(block)
        if not size_m:
            continue
        fields: list[Field] = []
        stack: list[tuple[int, str, bool]] = []  # (depth, path, expand?)
        for ln in lines[1:]:
            lm = _LINE.match(ln)
            if not lm:
                continue
            depth = (len(lm.group("indent")) - 1) // 2
            rest = lm.group("rest").strip()
            if "(base)" in rest or "vftable pointer" in rest or "vbtable pointer" in rest:
                continue
            while stack and stack[-1][0] >= depth:
                stack.pop()
            if stack and not stack[-1][2]:
                continue  # inside a named nested record or library type: not expanded
            if depth > 1 and not stack:
                continue
            tm = re.match(r"^(?P<type>.*\S)\s+(?P<name>[A-Za-z_]\w*)$", rest)
            if tm:
                ftype, fname = tm.group("type"), tm.group("name")
            else:
                ftype, fname = rest, ""
            anonymous = "(anonymous" in ftype or "(unnamed" in ftype
            parent = stack[-1][1] + "." if stack and stack[-1][1] else ""
            path = parent + fname if fname else parent.rstrip(".")
            if fname:
                fields.append(
                    Field(
                        path=path,
                        type="(anonymous)" if anonymous else _clean_type(ftype, ns_prefix),
                        offset=int(lm.group("off")),
                        size=None,
                        bits=lm.group("bits"),
                    )
                )
            stack.append((depth, path, anonymous))
        records[name] = Record(name, int(size_m.group("size")), fields)
    return records
