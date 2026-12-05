# How entries are verified

`sampmap verify --version <id>` checks map values against that build's `samp.dll` and sets
`confidence`, `method` and `evidence` from what it finds. It is deterministic: the same
binary (pinned by SHA-256 in `data/versions.yaml`) and the same map give the same result, so
anyone can re-run it and review the evidence.

The tool only re-checks entries it owns: entries whose `method` is `reference` or whose
`evidence` starts with `auto:`. Hand-written entries (`method: manual`, or evidence without
the `auto:` prefix) are never touched.

What "verified" can and cannot mean: static analysis can prove that an address is a real
function with the right ABI, that a global holds the object it claims to, and that a member
offset is actually used by that class's code. It cannot prove that a *name* is the one the
original developers used. Names come from the community (SAMP-API); the checks below make
sure each name points at the same code in every build that names it.

## Functions (`method: call-pattern` or `xref`)

| Check | Passes when |
|---|---|
| start | The address is in `.text`, decodes, and is called directly, referenced by an absolute pointer (vtable / callback), or 16-byte aligned after padding. |
| extent | Recursive-descent disassembly reaches a `ret` without running off into data. |
| stack | Every `ret N` pops exactly the bytes the signature's stack arguments need (`__thiscall`/`__stdcall`), or `0` for `__cdecl`. |
| this | `__thiscall`: `ecx` is read before it is written (or not used at all), and every `this`-relative access is inside `sizeof(class)`. |
| cross-build | The function's address-independent instruction shape matches the function given **the same name** in other SAMP-API builds (similarity ≥ 0.75). |

- **verified**: start, extent, stack (or no `ret`: a noreturn/tail-calling function) and this
  pass, and the shape matches in at least **two** other builds.
- **likely**: start, extent, stack and this pass, and either one build matches or the stack check
  passed with a non-zero argument count.
- **unverified**: anything else. A `note` says which check failed.

## Globals (`method: xref`)

| Check | Passes when |
|---|---|
| section | The address is inside `.data` / `.rdata`. |
| code refs | Instructions use it as a memory operand (decoded, not just matching bytes). |
| linkage | Pointer-to-class globals: `mov ecx, [global]` (directly or via another register) is followed by a call to a known method of that class, or the result of the class's constructor is stored into it. Other globals: read or written by a known function of the owning class. |

- **verified**: section, code refs and linkage all pass.
- **likely**: section and code refs pass.
- **unverified**: anything else.

## Members (`method: struct-access`)

All `this`-relative memory operands in the class's mapped `__thiscall` methods are collected,
following `this` through register copies. Members of **nested structs** (e.g.
`CNetGame.Pools`) are checked through the owner's methods: through a pointer member
(`mov eax, [this+m_pPools]` then `[eax+disp]`) or, for structs embedded by value (arrays such
as `CChat::m_entry`), by rebasing the access onto the element.

- **verified**: an instruction accesses exactly the member's offset with the member's width
  (element width for arrays), e.g. `mov eax, dword ptr [esi + 0x10e]` for an `int`.
- **likely**: an access lands at the offset with another width, takes its address (`lea`), or
  lands inside the member (array elements / sub-fields).
- **unverified**: no access found in the mapped methods. This does not mean the offset is wrong,
  only that the mapped code never touches it.

## Sizes (`method: xref`)

If any mapped method accesses `this` past the recorded size, the size is marked unverified
with the offending instruction in the evidence. Otherwise `sizeof(class)` is verified when a
call site of the class's constructor is preceded by `push <size>; call <allocator>`, the usual
MSVC `new T(...)` pattern, with `<size>` equal to the recorded size. If a different size is
pushed, the entry is marked unverified and the observed size is noted.

## The 0.3.7-R1 / R2 protector

R1 and R2 ship with a code protector (`.poop0`–`.poop2` sections). The tooling knows about it:

- Some functions' entry points are just `jmp` into `.poop1`; their bodies are obfuscated. Such
  entries are at most **likely** (the entry is a real call target; its identity is not checked).
- Inside normal functions, some instructions were replaced by a 5-byte `call` into a per-site
  stub that returns past the original instruction, leaving 0–4 junk bytes. The disassembler
  skips to the first offset that decodes as plausible code.
- Code that only runs inside the protector (e.g. where some singletons are created in R1) is
  not analysed, so some sizes and members cannot be verified from R1 alone; later builds
  without the protector help (milestone 3).

## Hand-made entries and corrections

When the automatic checks show a source is wrong, the value is corrected by hand: `source:
analysis`, evidence **without** the `auto:` prefix (so the tooling never overwrites it), and a
`note` saying what the source had. Corrections to SAMP-API found so far:

| Item | Build | SAMP-API | Corrected | Why |
|---|---|---|---|---|
| `CDialog::GetTextScreenLength` | 0.3.7-R1 | `0x6B0D0` | `0x6B090` | SAMP-API's address is a loop target inside the function; `0x6B090` has 3 callers and is identical to SAMP-API's R3-1 function. |
| `CPlayerPool::SetPing` | 0.3.7-R1 | `0xB705` | `0xB6F0` | SAMP-API's address is the remote-player branch inside the function (jumped to from `0xB6F9`). |
| `sizeof(CDialog)` | 0.3.7-R1 | `0x85` | `0x29D` (likely) | The constructor clears `this+0x89 .. this+0x28D`; SAMP-API's R1 header lacks the trailing `pad[536]` its R3-1 header has. |
| `CRemotePlayer::Update_PassengerData` signature | all | `(PassengerData*, TICK)` | `(PassengerData*)` | Every build ends with `ret 4`: only one stack argument. |

## Reproducing

```sh
sampmap verify 0.3.7-R1 --sampapi path/to/SAMP-API   # rewrites tool-owned entries in map/
SAMPAPI_DIR=path/to/SAMP-API pytest -q               # includes a determinism check
```

The SAMP-API checkout should be at the revision pinned in `data/sources.yaml`.
