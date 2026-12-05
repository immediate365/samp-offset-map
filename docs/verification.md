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

The signature checked is the version's own (`versions.<id>.signature`) when one is recorded.
| cross-build | The function's address-independent instruction shape matches the function given **the same name** in other SAMP-API builds (similarity ≥ 0.75). |

- **verified**: start, extent, stack (or no `ret`: a noreturn/tail-calling function) and this
  pass, and the shape matches in at least **two** other builds. An entry **matched** from another
  build (see below) is also verified when its origin entry is verified and the code is at least
  90% identical to it.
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
call site of the class's constructor is preceded by an allocation of exactly that size: `push
<size>; call <allocator>` (MSVC `new T(...)`) or `push <size>; push <count>; call <allocator>`
(`calloc`), where the allocator is a function with many callers and other instructions may sit
in between. If a different size is allocated, the entry is marked unverified and the observed
size is noted.

Nested structs are checked through their owner:

- a **pointer member** (`CNetGame::m_pPools`): verified when the store into that member follows
  an allocation of the recorded size;
- an **embedded** struct or array (`CChat::m_entry`): likely when it and the next member are
  both verified/likely and the gap between them is exactly `count × size`.

## Matching across builds (`sampmap match SRC DST`)

Builds that SAMP-API does not cover (0.3.7-R3) and items it names only in some builds are filled
in by matching code against a build that has them. Only `status: unknown` entries (and earlier
proposals from the same source build) are filled; every proposal starts `unverified` with
evidence `auto: matched from SRC …` and is then verified like any other entry.

- **Functions**: the address is predicted from the nearest already-mapped neighbours (anchors),
  and candidate starts within `0x300` (then `0x4000`) bytes are compared with the source
  function's instruction shape. The best candidate needs a similarity of at least 0.75 and must
  clearly beat the runner-up. If the address already belongs to another item that is unknown in
  the source build, the two items are the same function under two names and are **merged**
  (the other name is kept in `aliases` and as that version's `name`).
- **Globals**: the source build's instructions that use the global are aligned with the matched
  function in the target build; the address they use there wins by vote.
- **Members**: the same alignment, applied to `this`-relative and nested accesses. If a member is
  never accessed but every aligned access in that type kept its offset and the type's size is
  unchanged, the offset is carried over unchanged.
- **Sizes**: the allocation before the matched constructor's call sites; for nested structs whose
  accesses all kept their offsets, the source size.

## The pipeline (`sampmap pipeline`)

[`data/pipeline.yaml`](../data/pipeline.yaml) lists the matching steps in order, then the
versions to verify. Verification runs until the map stops changing (matched entries take their
confidence from their origin, so origins settle first). The determinism test re-runs the whole
pipeline and expects the committed map back.

## The 0.3.7-R1 / R2 protector

R1 and R2 ship with a code protector (`.poop0`–`.poop2` sections). The tooling knows about it:

- Some functions' entry points are just `jmp` into `.poop1`; their bodies are obfuscated. Such
  entries are at most **likely** (the entry is a real call target; its identity is not checked).
- Inside normal functions, some instructions were replaced by a 5-byte `call` into a per-site
  stub that returns past the original instruction, leaving 0–4 junk bytes. The disassembler
  skips to the first offset that decodes as plausible code.
- Code that only runs inside the protector (e.g. where some singletons are created in R1) is
  not analysed, so some sizes and members cannot be verified from R1 alone. The same items are
  verified in R3-1 and R5, which are not protected.

## Hand-made entries and corrections

When the automatic checks show a source is wrong, the value is corrected by hand: `source:
analysis`, evidence **without** the `auto:` prefix (so the tooling never overwrites it), and a
`note` saying what the source had. Corrections to SAMP-API found so far:

| Item | Build | SAMP-API | Corrected | Why |
|---|---|---|---|---|
| `CDialog::GetTextScreenLength` | 0.3.7-R1 | `0x6B0D0` | `0x6B090` | SAMP-API's address is a loop target inside the function; `0x6B090` has 3 callers and is identical to SAMP-API's R3-1 function. |
| `CPlayerPool::SetPing` | 0.3.7-R1 | `0xB705` | `0xB6F0` | SAMP-API's address is the remote-player branch inside the function (jumped to from `0xB6F9`). |
| `sizeof(CDialog)` | 0.3.7-R1 | `0x85` | `0x29D` (likely) | The constructor clears `this+0x89 .. this+0x28D`; SAMP-API's R1 header lacks the trailing `pad[536]` its R3-1 header has. |
| `CRemotePlayer::Update_PassengerData` signature | R1, R3-1, R5 | `(PassengerData*, TICK)` | `(PassengerData*)` | Every build ends with `ret 4`: only one stack argument. |
| `CPlayerPool::IsDisconnected` | R3-1, R5 | `IsDisconnected` at `0x10D0` | `GetAt` | The code returns `m_pObject[nId]` (or NULL), and is identical to R1's `GetAt` at the same address; SAMP-API's R1 `IsDisconnected` is inline code. Merged into `GetAt`, old name kept in `aliases`. |
| `CRemotePlayer::SurfingOnVehicle` (R3-1, R5) | R1 | `Surfing` | same function | Matched by code; merged with the R1 name. |

## Reproducing

```sh
sampmap verify 0.3.7-R1 --sampapi path/to/SAMP-API   # one build: rewrites tool-owned entries
sampmap match 0.3.7-R3-1 0.3.7-R3                    # one matching step
sampmap pipeline --sampapi path/to/SAMP-API          # everything in data/pipeline.yaml
SAMPAPI_DIR=path/to/SAMP-API pytest -q               # includes a determinism check
```

The SAMP-API checkout should be at the revision pinned in `data/sources.yaml`.
