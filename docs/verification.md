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

## Telling look-alikes apart

A value can look right and still be the wrong item: a sibling function with near-identical
code (PageUp / PageDown, small getters), the next global, the neighbouring field. Per-build
checks cannot see the difference, so "verified" also needs **cross-build** evidence that picks
out this item and not its neighbours:

- **Functions**: a match with another build counts only if it is **distinct**: the two
  functions are each other's best match, in both directions, by at least 0.02 (shape + detail
  similarity, 0..2). Competitors are every function mapped in the other build, and in reverse,
  every function mapped in this build plus every function start within `0x400` of the candidate
  and of where the nearest shared anchor predicts it.
- **Globals and members**: each instruction that uses the value is aligned with the same
  function in another build. At least 85% of the aligned instructions must use **that build's
  value for the same item**. If most use something else, the entry is unverified.

Struct offsets move between builds (R1 reorders `CNetGame.Pools`; the player fields that
`CPlayerPool::GetScore`, `GetPing` and `IsNPC` read are shuffled in nearly every build), so equal
numbers there are no evidence. When comparing code across builds, a displacement off a register
is replaced by the member's name in that build's layout, or by `?` when the map does not name it.
Stack offsets and constants (allocation sizes, flags) are compared as they are.

Values in another build that were derived from this build by matching are not used: they would
only echo this build back.

Functions whose code is identical to another function's even after this (pure getters, the
`Packet_*` handlers that differ only in a message) cannot be told apart statically. They are
**likely**, with the note "look-alike code; identity not settled": 71 to 75 per build.

### Checking the checks (`sampmap selftest`)

`sampmap selftest` (needs `./binaries`) plants wrong values in every build, one at a time, and
runs the same checks as `sampmap verify`. The wrong values are the mistakes actually found in
imported data: a look-alike, the next mapped or unmapped function, the dword before or after a
global, another global of the same type, the nearest member of the same width, the slot past a
member, a size ±4. None may come out verified:

| Wrong value planted (all 7 builds) | Tried | Verified |
|---|---|---|
| function: a look-alike | 1379 | 0 |
| function: the next mapped function | 5155 | 0 |
| function: the next unmapped function | 5162 | 0 |
| global: the dword before or after | 527 | 0 |
| global: another global of the same type | 277 | 0 |
| member: the nearest member of the same width | 2701 | 0 |
| member: the slot just past the member | 289 | 0 |
| size: ±4 | 476 | 0 |

On 0.3.7-R1 alone, before these checks, 86 of 92 look-alikes, 42 of 302 next functions, 5 of
5 swapped globals and 143 of 171 neighbouring members came out verified.

It then re-derives each SAMP-API build from each other one with the matcher (`match
--evaluate`, below), and none of the re-derived values may be wrong. Both checks also run as
tests (`tests/python/test_crossbuild.py`), skipped where `./binaries` is missing.
[`data/known-answers.yaml`](../data/known-answers.yaml) lists the values SAMP-API gets wrong
(the corrections table below); a test that needs no binaries, so also runs in CI, checks that
the map still holds the right ones.

## Functions (`method: call-pattern` or `xref`)

| Check | Passes when |
|---|---|
| start | The address is in `.text`, decodes, and is called directly, referenced by an absolute pointer (vtable / callback), or 16-byte aligned after padding. An absolute pointer alone is not enough when the address lies inside another function (jump tables and the protector's data point into code too). |
| extent | Recursive-descent disassembly reaches a `ret` without running off into data. |
| stack | Every `ret N` pops exactly the bytes the signature's stack arguments need (`__thiscall`/`__stdcall`), or `0` for `__cdecl`. |
| this | `__thiscall`: `ecx` is read before it is written (or not used at all), and every `this`-relative access is inside `sizeof(class)`. |
| cross-build | The function's address-independent instruction shape matches the function given **the same name** in other builds (similarity ≥ 0.75), and the match is **distinct** (see above). |
| game calls | The fixed `gta_sa.exe` addresses it calls (`mov edx, 0x5E4280; call edx`) are the same for every `samp.dll` build. A function that shares none of them with its namesakes is another function: unverified, and never accepted as a match. |

The signature checked is the version's own (`versions.<id>.signature`) when one is recorded.

- **verified**: start, extent, stack (or no `ret`: a noreturn/tail-calling function) and this
  pass, and the code distinctly matches in at least **two** other builds that
  do not have the value from one another. An entry **matched**
  from another build (see below) is also verified when its origin entry is verified and the code
  is at least 90% identical to it and distinct.
- **likely**: start, extent, stack and this pass, and either some build matches (distinctly or
  not) or the stack check passed with a non-zero argument count.
- **unverified**: anything else. A `note` says which check failed.

## Globals (`method: xref`)

| Check | Passes when |
|---|---|
| section | The address is inside `.data` / `.rdata`. |
| code refs | Instructions use it as a memory operand (decoded, not just matching bytes). |
| linkage | Pointer-to-class globals: `mov ecx, [global]` (directly or via another register) is followed by a call to a known method of that class, or the result of the class's constructor is stored into it. Other globals: read or written by a known function of the owning class. |

- **verified**: section, code refs and linkage all pass, and the aligned instructions in other
  builds use those builds' values for the same global (see above).
- **likely**: section and code refs pass, and other builds do not contradict it (no aligned use,
  or only partly agreeing).
- **unverified**: anything else, including aligned code in other builds that mostly uses
  another address.

## Members (`method: struct-access`)

All `this`-relative memory operands in the class's mapped `__thiscall` methods are collected,
following `this` through register copies. Members of **nested structs** (e.g.
`CNetGame.Pools`) are checked through the owner's methods: through a pointer member
(`mov eax, [this+m_pPools]` then `[eax+disp]`) or, for structs embedded by value (arrays such
as `CChat::m_entry`), by rebasing the access onto the element.

- **verified**: an instruction accesses exactly the member's offset with the member's width
  (element width for arrays), e.g. `mov eax, dword ptr [esi + 0x10e]` for an `int`, and the
  aligned instructions in other builds access that build's offset for the member (see above).
  If they mostly access another offset, the member is unverified; with no aligned evidence, or
  only partial agreement, it is likely.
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

Builds that SAMP-API does not cover (0.3.7-R2, R3, R4) and items it names only in some builds
are filled in by matching code against a build that has them. Only `status: unknown` entries
and earlier proposals from the same source build are filled. A proposal that the current
evidence no longer supports goes back to `unknown`, so the map never depends on what an older
version of the matcher concluded. Every proposal starts `unverified`, with evidence
`auto: matched from SRC …`, and is then verified like any other entry.

The guiding rule is **better unknown than wrong**. Functions are matched in passes. Strict
passes accept only unambiguous matches, which then serve as anchors (address predictions) and
call-graph evidence for the rest. A lenient pass runs only when a strict pass finds nothing
new. A function is matched by the first of these that applies:

| Rule | Accepts when |
|---|---|
| in place | The nearest matched functions below and above moved by the same amount, and the code at that distance is the same instruction for instruction, offsets included. |
| call graph | Aligned call sites in already matched functions call it (two thirds of them agree), the shapes are similar, and the functions it calls look like the source's callees. |
| layout translation | Small functions whose code changed only because the class layout changed (getters): the source code with its `this` offsets rewritten to the target build's member offsets occurs exactly once between the neighbouring anchors. Runs after members are matched. |
| search | The best candidate within `0x4000` of the predicted address, by instruction shape (similarity ≥ 0.75, ≥ 0.9 in strict passes), whose reverse search lands back on the source function. Functions shorter than 4 instructions are never matched this way. |

Look-alikes, such as several candidates within 0.05 similarity, are separated by their
callees: calls to functions already mapped must go to their mapped addresses, and other callees
must look alike (this is what tells `ResetLabelPool` from `ResetActorPool`). In the lenient pass
they can also be separated by their rank among look-alikes between two anchors. Anything still
tied stays unknown.

If a match lands on an address another item already has, and that item is unknown in the source
build, the two are the same function under two names and are **merged**. The other name is
kept in `aliases` and as that version's `name`.

- **Globals**: the instructions that use the global in matched function pairs are aligned, and
  the address the target build uses there wins by a two-thirds vote.
- **Members**: the same alignment for `this`-relative and nested accesses. At least 85% of the
  aligned accesses must agree, since constructors zero fields in declaration order and so pair
  up different fields when the layout is reordered. A member is never put on an offset that
  another mapped member already holds in that build. If a type's aligned accesses all kept their
  offsets and its size is unchanged, unaccessed members keep their offsets too. For a
  struct embedded in another one, the room its owner leaves for it must not have changed
  (`CLocalPlayer.SpawnInfo` grew by 4 bytes in 0.3.DL).
- **Sizes**: the allocation before the matched constructor's call sites. For nested structs
  whose accesses all kept their offsets, the source size.

### Overruling imported values (`challenge`)

`sampmap match SRC DST --challenge` (or `[SRC, DST, challenge]` in the pipeline) also
re-derives member offsets and sizes that DST took from SAMP-API. It replaces them when the
aligned code **unanimously** disagrees and the source entry is verified or likely. The old
value is kept in a `note`. This is enabled only for 0.3.DL from 0.3.7-R3-1, where SAMP-API's
`CGame`, `CRemotePlayer` and `CDialog` layouts were shown to be wrong (see the corrections
below).

### Measuring the matcher (`--evaluate`)

`sampmap match SRC DST --evaluate` changes nothing. It clears DST in a scratch copy, re-derives
it from SRC, and compares the result with DST's verified values. Run across every pair of
SAMP-API builds, it reports **0 wrong** functions, globals, members and sizes. For example,
R3-1 → R5 gets 300 functions, 15 globals, 188 members and 10 sizes right; the rest are missed,
not guessed. Every disagreement found while building this was traced to the code, and each one
turned out to be an error in SAMP-API; those are in the table below. Run it after changing the
matcher.

## The pipeline (`sampmap pipeline`)

[`data/pipeline.yaml`](../data/pipeline.yaml) lists the matching steps in order, then the
versions to verify. A pass runs every match step, then verification until it settles; passes
repeat until one changes nothing, because later steps add function pairs that earlier steps use
as evidence. Re-running the pipeline on its own output therefore changes nothing, and the
determinism test checks exactly that.

## Validation rules that catch mislabels

`sampmap validate` also rejects:

- two functions or two globals at the same address in one build;
- two members of one type at the same offset in one build, unless one is nested in the other
  (`m_head` / `m_head.m_direction`), they are bitfields, or they are declared union
  alternatives with `overlaps`.

Both rules found errors that the per-entry checks had marked verified.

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

## Confirmed in-game

Some values have no code that static analysis can follow (a string the server sends, read only
by the renderer). The [in-game test](ingame-test.md) checks them against a running game: on a
local test server that sets known values (a server name, a spawn point, a score...), the plugin
reads each item and records, per build, what it read, what was expected and the value the map
gave. Then:

```
sampmap ingame plan 0.3.7-R1 sampcompat-test-0.3.7-R1.results    # what is left, what passed
sampmap ingame promote sampcompat-test-*.results                   # apply what passed
sampmap build
```

`promote` makes an item `verified` with `method: manual` and evidence starting `in-game:`
(what was read and expected). Two limits: an expected value of 0 or 1 only makes an item
`likely`, since a wrong offset often holds one of those by chance; and an item whose map value
changed since the run is skipped. A failing check never changes the map: it is printed, for a
person to look at. The pipeline never rewrites entries whose evidence is not `auto:`.

## Compared with other projects

Lists of addresses kept by other projects, compared with the map on 2026-12-23. Agreement is not
used as evidence for any entry: such lists often go back to the same origin (SAMP-API).

| Project | Builds | Result |
|---|---|---|
| [moonsamp](https://github.com/akacross/moonsamp) | all seven | 196 of 196 addresses and 161 of 161 struct offsets agree. 14 items of the map come from it. |
| [samp-asi-framework](https://github.com/equinnoxy/samp-asi-framework) (`37533a1`) | R1, R3-1, R5, DL | 196 of 196 addresses and player struct offsets agree. |
| [chandling](https://github.com/dotSILENT/chandling) (`6ade726`) | all seven | 28 of 28 values agree. It also lists a second R4, see below. |
| [samp-source](https://github.com/Dryxio/samp-source) (`6dff330`), an R5 decompilation | R5 | 857 of the map's functions are functions there too. Many have no name there; the two names that looked different were checked in the binary and the map's were kept. |

**There are two R4 files.** chandling lists an "R4-2" where `m_pVehicle` is at `0x0` in
`CNetGame.Pools` instead of `0xC`. The map's 0.3.7-R4 is the other one, which the open.mp launcher
ships (hash in [`data/versions.yaml`](../data/versions.yaml)). R4-2 is not mapped: do not use the
0.3.7-R4 values for it.

## Hand-made entries and corrections

When the automatic checks show a source is wrong, the value is corrected by hand (or by a `challenge` step, for layouts): `source:
analysis`, evidence **without** the `auto:` prefix (so the tooling never overwrites it), and a
`note` saying what the source had. Corrections to SAMP-API found so far:

| Item | Build | SAMP-API | Corrected | Why |
|---|---|---|---|---|
| `CDialog::GetTextScreenLength` | 0.3.7-R1 | `0x6B0D0` | `0x6B090` | SAMP-API's address is a loop target inside the function; `0x6B090` has 3 callers and is identical to SAMP-API's R3-1 function. |
| `CPlayerPool::SetPing` | 0.3.7-R1 | `0xB705` | `0xB6F0` | SAMP-API's address is the remote-player branch inside the function (jumped to from `0xB6F9`). |
| `sizeof(CDialog)` | 0.3.7-R1 | `0x85` | `0x29D` (likely) | The constructor clears `this+0x89 .. this+0x28D`; SAMP-API's R1 header lacks the trailing `pad[536]` its R3-1 header has. |
| `CRemotePlayer::Update_PassengerData` signature | R1, R3-1, R5, DL | `(PassengerData*, TICK)` | `(PassengerData*)` | Every build ends with `ret 4`: only one stack argument. |
| `CPlayerPool::IsDisconnected` | R3-1, R5 | `IsDisconnected` at `0x10D0` | `GetAt` | The code returns `m_pObject[nId]` (or NULL), and is identical to R1's `GetAt` at the same address; SAMP-API's R1 `IsDisconnected` is inline code. Merged into `GetAt`, old name kept in `aliases`. |
| `CRemotePlayer::SurfingOnVehicle` (R3-1, R5) | R1 | `Surfing` | same function | Matched by code; merged with the R1 name. |
| `CNetGame::ResetLabelPool` / `ResetActorPool` | R5 | swapped (`0x9490` / `0x93F0`) | `0x93F0` / `0x9490` | `0x93F0` stores into `m_pPools->m_pLabel` (R5 `+0x18`) and allocates `0x10800` bytes like ResetLabelPool in every other build; `0x9490` stores `m_pActor` (`+0x10`) and allocates `0x4E24`. |
| `CNetGame::GetRakClient` | R5 | `0xBBC0` | `0x1A50` | `mov eax, [ecx]; ret` reads `m_pRakClient` (offset 0 in R5) right after `CPlayerPool::GetLocalPlayer`, as in R1/R3-1; `0xBBC0` is another getter (its twin sits at the same place in R3-1). |
| `CNetGame::LastPlayersUpdateRequest` | R3-1, R5, DL | same address as `PickupPoolProcessFlag` | `0x1189F8`, `0x118A18`, `0x156B38` | The instructions aligned with R1's uses of it use these addresses, 8 bytes after `PickupPoolProcessFlag` as in R1. |
| `CPlayerPool::GetLocalPlayerName` | R1 | `0x13CD0` | `0xA000` | `0xA000` reads `m_localInfo.m_szName` (0xA) and is byte-identical to R5's; `0x13CD0` reads a string at `this+0xC` (another class). |
| `CPlayerPool::SetLocalPlayerName` | R5, DL | `0xB8A0`, `0xB580` | `0xB900`, `0xB5E0` | The real function does `add ecx, <m_szName>` before `std::string::assign`; SAMP-API's addresses are the assign helper. |
| `CRemotePlayer::UpdateOnfootSpeedAndPosition` | R1 | `0x11840` | `0x11670` | Identical (1.00) to R3-1/R5 and called once; `0x11840` is the next function. |
| `CLocalPlayer::UpdateWeapons` | DL | `0x5F40` (= `ProcessClassSelection`) | `0x60D0` | Identical (1.00) to R3-1's. |
| `CTextDraw::SetText` | R5 | `0xB36E0` (= the constructor) | `0xB2F60` | Identical (1.00) to R3-1's; `0xB36E0` is identical to R3-1's constructor. |
| `CDeathWindow`, all functions and `Instance` | DL | R5's addresses (the DL source file is a copy of R5's) | derived from R3-1, e.g. `Instance` `0x2ACA18` | Most of R5's addresses are not even function starts in the DL binary, and no instruction there uses R5's `Instance`. |
| `CConfig::~CConfig`, `CPed::RemoveWeaponModel` | R1 | `0x62056`, `0xA817C` | `0x62040`, `0xA8170` | SAMP-API's addresses are inside the functions; the corrected ones are identical (1.00) to R3-1's. |
| `CActorPool::Get`, `CHelpDialog::CHelpDialog` | DL | `0x1615`, `0x6B566` | `0x1610`, `0x6B560` | SAMP-API's addresses are inside the functions. |
| `CHelpDialog::CHelpDialog` | R5 | `0x83D0` | `0x6BB20` | A look-alike constructor elsewhere; `0x6BB20` is directly before `Show`, as in every other build. |
| `CPed::GetBonePosition` | R1 | `0xA8D70` | `0xA8D20` | The function after it, which calls gta_sa.exe `0x5E01C0`; the other builds call `0x5E4280`. |
| `CPed::GetAim` | R5, DL | `0xABBF0`, `0xAB810` | `0xABC20`, `0xAB840` | The function before it. `GetAim` is a jump into AimStuff directly before `SetAim`, as in R1 and R3-1. |
| `KeyStuff::ApplyKeys` / `UpdateKeys` | R1 | swapped | `0xA22A0` / `0xA2260` | `0xA22A0` writes the stored keys into the game, `0xA2260` reads them from it. |
| `CCamera::Detach` / `Restore` | R1 | swapped | `0x991D0` / `0x990E0` | Each is identical (1.00) to the function with that name in R3-1, R5 and DL. |
| `CPed::SetRotation` / `ForceRotation` | R1 | swapped | `0xA6820` / `0xA67D0` | As above. The code does not show which name fits better; the later builds' use is kept. |
| `CPickupPool::Create`, `CPed::RemoveWeaponWhenEnteringVehicle` | R5 | `0x12F20`, `0xAC140` | `0x13270`, `0xAC110` | Identical (1.00) to R1's; SAMP-API's addresses are other code. |
| `CFonts::OnLostDevice` | R5 | `0x70EA0` (= `CSpawnScreen::OnLostDevice`) | `0x6B180` | `0x70EA0` is identical to R3-1's `CSpawnScreen::OnLostDevice`. |
| `CAudio::StopRadio`, `CFont::CFont` | DL | `0xA2260`, `0x6B8D0` | `0xA2080`, `0x6B310` | Identical (1.00) to R3-1's; SAMP-API's addresses are other code. |
| `CConfig::DoesExist`, `CreateEntry` | DL | `0x65D30`, `0x657B0` | `0x657B0`, `0x657D0` | Identical (1.00) to R3-1's; `0x657B0` is `DoesExist`. |
| `CPed::Extinguish`, `EnablePassengerDrivebyMode`, `GetCurrentWeaponAmmo` | DL | `0xAD0F0`, `0xACF90`, `0xAD150` | `0xACD10`, `0xACBB0`, `0xACD70` | Identical (1.00) to R3-1's; `0xAD0F0` is `CPed::OpenParachute`. |
| `CDownloadWindow::FreePool`, `ResetDialogControl` | DL | separate items at the destructor's address | aliases of `~CDownloadWindow` | All three are `0x6A6E0`. |
| `InputHandler::WindowProc` | all | 3 parameters | 4 (`hWnd` first) | `ret 0x10`. |
| `CLocalPlayer::m_head.*` | R1 | `0x1B8`, `0x1C4`, `0x1C8` | `0x1BC`, `0x1C8`, `0x1CC` | SAMP-API's R1 header lacks `m_lastCameraTargetUpdate` (written at `0x1B8` in `ResetData`, aligned with R3-1 `0x127`); its `m_lastHeadUpdate` is `m_head.m_lastLook`. |
| `CGame` checkpoints, cursor, clock, frame limiter | DL | header order | R3-1 offsets | DL's `SetCheckpoint`, `SetRacingCheckpoint`, `SetCursorMode`, `EnableClock` and `SetFrameLimiter` use exactly R3-1's offsets (17 members overruled by `challenge`). |
| `CRemotePlayer` layout, `sizeof` | DL | members from `0x250`, size `0x2BD` | R3-1 offsets, `0x1FD` | DL allocates `0x1FD` bytes; aligned code uses R3-1's offsets (18 members overruled by `challenge`). |
| `sizeof(CDialog)` | DL | `0x85` | `0x29D` | `push 0x29D; call <alloc>` before the constructor (as in R1). |

## Reproducing

```sh
sampmap verify 0.3.7-R1 --sampapi path/to/SAMP-API   # one build: rewrites tool-owned entries
sampmap match 0.3.7-R3-1 0.3.7-R3                    # one matching step
sampmap pipeline --sampapi path/to/SAMP-API --jobs 4 # everything in data/pipeline.yaml
SAMPAPI_DIR=path/to/SAMP-API pytest -q               # includes a determinism check
sampmap selftest                                     # check the checks (see above)
```

The SAMP-API checkout should be at the revision pinned in `data/sources.yaml`.

Corrections that drop a field SAMP-API sets (a wrong per-version name or signature) are listed
in [`data/corrections.yaml`](../data/corrections.yaml) and re-applied after every import.
