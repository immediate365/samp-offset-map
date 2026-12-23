# samp-offset-map

A single, public, cross-version reference of **SA-MP client (samp.dll) addresses, struct
layouts and functions**, plus a small C++ library that lets one ASI mod run on every client
version.

| Version | Branch | Build date (PE timestamp) | Entry point | Also known as |
|---|---|---|---|---|
| 0.3.7-R1   | 0.3.7  | 2015-05-01 | `0x31DF13` | SAMP-API 0.3.7-R1 |
| 0.3.7-R2   | 0.3.7  | 2017-09-21 | `0x3195DD` | |
| 0.3.7-R3   | 0.3.7  | 2018-12-06 | `0xCC490`  | |
| 0.3.7-R3-1 | 0.3.7  | 2018-12-08 | `0xCC4D0`  | SAMP-API 0.3.7-R3-1 |
| 0.3.7-R4   | 0.3.7  | 2019-11-21 | `0xCBCB0`  | |
| 0.3.7-R5   | 0.3.7  | 2022-11-14 | `0xCBC90`  | SAMP-API 0.3.7-R5-1 |
| 0.3.DL     | 0.3.DL | 2018-01-25 | `0xFDB60`  | SAMP-API 0.3.DL-1 |

Full fingerprints (SHA-256, size, sections) are in [`data/versions.yaml`](data/versions.yaml).
These are the builds shipped by the open.mp launcher.

> **Status:** 1.0: nearly all of SAMP-API mapped for all seven builds, most of it
> machine-verified (see [coverage](#coverage)), resolvable by name from C++, with a
> [porting guide](docs/porting-guide.md). "Verified" now also rules out look-alikes and
> neighbouring fields, and the checks themselves are tested: none of about 16,000 deliberately
> planted wrong values passes ([how](docs/verification.md#telling-look-alikes-apart)). See
> [Roadmap](#roadmap).

> [!NOTE]
> Verification is static analysis of the binaries. It proves that a value is the item the
> community name points to in every build, not that the program behaves as the name suggests.
> An [in-game test](docs/ingame-test.md) (2026-12-23, no failures on any of the seven builds)
> confirms about 100 items per build in the running client. Please report anything wrong.

## What's in the repo

| Path | What |
|---|---|
| [`map/`](map) | **The offset map sources**: one YAML file per class/struct. Edit these. |
| [`offsets.json`](offsets.json) | The whole map as one generated JSON file, for tools and other languages. |
| [`docs/reference/`](docs/reference) | Generated browsable tables: every item, every version side by side, and [what changes between builds](docs/reference/changes.md). |
| [`include/sampcompat/`](include/sampcompat) | Header-only C++17 compatibility library ([docs](docs/cpp-library.md)). |
| [`examples/`](examples) | Example mods; `chat-hello` is the [porting guide](docs/porting-guide.md)'s worked example. |
| [`data/versions.yaml`](data/versions.yaml) | Registry of supported builds and their fingerprints. |
| [`data/sources.yaml`](data/sources.yaml) | External sources that entries cite (with licence and revision). |
| [`data/pipeline.yaml`](data/pipeline.yaml) | Matching and verification steps that regenerate the map. |
| [`data/corrections.yaml`](data/corrections.yaml) | Known errors in imported data, re-applied after every import. |
| [`schema/`](schema) | JSON Schema for map files (editor autocompletion + CI validation). |
| [`tools/sampmap/`](tools/sampmap) | Python tooling: copy, fingerprint, import, verify, match, validate, format, build. |
| [`docs/map-format.md`](docs/map-format.md) | The map format in detail. |
| [`docs/verification.md`](docs/verification.md) | What "verified" means and how each check works. |
| [`docs/porting-guide.md`](docs/porting-guide.md) | Porting a single-build mod to every build, step by step. |
| [`docs/maintenance.md`](docs/maintenance.md) | Keeping the project working: what to run after a change. |
| [`docs/ingame-test.md`](docs/ingame-test.md) | The in-game test plugin: checking the map against a running client. |

## Using the C++ library

Header-only; add `include/` to your include path (or `add_subdirectory` + link
`sampcompat::sampcompat` in CMake). Mods must be built as **32-bit (Win32)**, like samp.dll.

```cpp
#include <sampcompat/sampcompat.hpp>
namespace off = sampcompat::off;
using AddMessageFn = void(__thiscall*)(void* chat, unsigned long color, const char* text);

void greet() {
    auto samp = sampcompat::Samp::detect();  // identifies the loaded samp.dll build
    if (!samp) return;                       // not loaded (yet), unknown or patched build
    auto addMessage = samp.function<AddMessageFn>(off::CChat::AddMessage);
    void* chat = samp.instance<void>(off::CChat::Instance);
    if (addMessage && chat) addMessage(chat, 0xFFFFFFFF, "works on every build");
}
```

Every function, global, member and size in the map is a named item
(`off::CChat::AddMessage`, `off::CPlayerPool::m_localInfo_m_nScore`, ...) with its value in
each build. Lookups return null when the item is not available in the running build: not
mapped there, below the required confidence (*likely* by default), or the `samp.dll` is not
an exact match for a known build (e.g. a patched file). See
[docs/cpp-library.md](docs/cpp-library.md) for the API and
[docs/porting-guide.md](docs/porting-guide.md) for porting an existing mod; `sampmap lookup
<build> <address>` names the item behind a hard-coded address.

## Working on the map

Requirements: Python 3.10+, and the SA-MP builds from the open.mp launcher.

```sh
python -m venv .venv && .venv/Scripts/activate      # Windows; use bin/activate elsewhere
pip install -e ".[dev]"

sampmap copy          # copy samp.dll builds from %LOCALAPPDATA%\mp.open.launcher\samp
                      # into ./binaries (read-only on the launcher; hashes verified)
sampmap verify-binaries   # check ./binaries against data/versions.yaml
sampmap validate      # schema + rules: every entry lists every version
sampmap fmt           # rewrite map files in canonical form
sampmap build         # regenerate offsets.json, docs/reference, C++ tables
sampmap lookup 0.3.7-R1 0x645A0   # what is at this address? (value in every build)

# import community data and verify it against a build (see docs/verification.md)
sampmap import-sampapi --sampapi path/to/SAMP-API --api-version 0.3.7-R1 CChat CNetGame ...
sampmap verify 0.3.7-R1 --sampapi path/to/SAMP-API

# fill builds/items the source lacks by code matching, then re-verify everything
sampmap match 0.3.7-R3-1 0.3.7-R3
sampmap match 0.3.7-R3-1 0.3.7-R5 --evaluate         # measure the matcher, change nothing
sampmap pipeline --sampapi path/to/SAMP-API          # runs data/pipeline.yaml
```

Importing the member layouts needs `clang++` and the MSVC build tools (clang computes the
MSVC x86 layouts from SAMP-API's headers; nothing is compiled into a program).

`binaries/` is git-ignored. **Never commit samp.dll or any other original binary.**

Building and testing the C++ library:

```sh
cmake -S . -B build -A Win32 && cmake --build build --config Release
ctest --test-dir build -C Release      # also checks the real DLLs if ./binaries exists
```

## Map format at a glance

```yaml
name: CChat
kind: class
description: In-game chat window.
functions:
- name: AddEntry
  description: Appends a line to the chat.
  signature: void __thiscall(CChat* this, int nType, const char* szText, const char* szPrefix)
  versions:
    0.3.7-R1: {rva: 0x64010, confidence: verified, method: signature, source: analysis, evidence: "..."}
    0.3.7-R2: {status: unknown}
    0.3.DL: {status: absent, note: replaced by ...}
```

Every entry lists **every version** in [`data/versions.yaml`](data/versions.yaml): a value, or
`status: unknown` (not mapped yet) or `status: absent` (doesn't exist in that build). Every
value says how it was found (`method`), how sure we are (`confidence`) and, if it came from
elsewhere, its `source`. Renames, signature changes and added/removed items are covered in
[docs/map-format.md](docs/map-format.md).

## Coverage

67 types and their nested structs, 1,738 items in all: nearly everything SAMP-API covers
(CNetGame and its pools, chat, dialogs, menus, the scoreboard, players, peds, vehicles, objects,
pickups, text draws, labels, cameras, audio, RPC handlers and more); the DXUT and Direct3D
globals (GUI); and the most used functions of RakNet (BitStream, StringCompressor, RakClient,
RakPeer), DXUT list and edit boxes, animations and player colours. CCustomModels and
CDownloadWindow exist only in 0.3.DL. Verified / likely / unverified; `?` =
not mapped in that build yet. Per-type tables and the full matrix are generated in
[docs/reference](docs/reference/README.md).

| | R1 | R2 | R3 | R3-1 | R4 | R5 | DL |
|---|---|---|---|---|---|---|---|
| Functions (884) | 731 / 114 / 4 | 732 / 111 / 1 | 751 / 105 / 0 | 750 / 106 / 1 | 750 / 108 / 0 | 746 / 112 / 0 | 750 / 122 / 11 |
| Globals (95) | 71 / 11 / 11 | 70 / 3 / 11 | 70 / 3 / 11 | 72 / 6 / 12 | 70 / 3 / 11 | 72 / 6 / 12 | 72 / 8 / 12 |
| Members (695) | 415 / 105 / 127 | 401 / 105 / 55 | 428 / 108 / 71 | 431 / 109 / 109 | 428 / 107 / 72 | 431 / 108 / 111 | 431 / 137 / 116 |
| Sizes (64) | 18 / 10 / 33 | 18 / 9 / 5 | 40 / 9 / 3 | 40 / 9 / 13 | 40 / 9 / 3 | 40 / 9 / 13 | 42 / 9 / 13 |

R2, R3 and R4 are not covered by SAMP-API: they were derived by code matching from the
nearest mapped builds and verified on their own. R1 and R2 ship with a code protector that
hides some code, which explains most of their remaining gaps. Comparing the builds turned up
SAMP-API errors that per-build checks had passed: swapped functions, look-alikes from other
classes, and wrong DL layouts. All of them are corrected and listed in
[docs/verification.md](docs/verification.md).

"Unverified" means not proven yet, not wrong. Most *likely* functions are code identical to
another function's (getters, packet handlers), which no static check can tell apart. The
others are mostly functions whose name comes from a single build: the code is the same in every
build, but nothing else confirms the name.

## Roadmap

1. ✅ Repository, CI, DLL fingerprints, version detection, map format
2. ✅ Baseline: 0.3.7-R1 core classes (CNetGame, CChat, CInput, CPlayerPool, CLocalPlayer,
   CRemotePlayer, CVehiclePool, CDialog, CGame)
3. ✅ Match R1 against R3 and R5 (plus R3-1; R3 derived by code matching)
4. ✅ Remaining versions: R2, R4, DL (plus cross-build review of SAMP-API data)
5. ✅ Address resolution in the C++ library + porting guide with a worked example
6. ✅ Verification hardening: cross-build checks that reject look-alikes and neighbouring
   fields, `sampmap selftest` (mutation testing + matcher regression), known answers in CI
7. ✅ [In-game test](docs/ingame-test.md): `sampcompat-test.asi` checks the map against a running
   client (run on all seven builds, no failures)

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Corrections are very welcome: every entry records
how it was identified, so it can be checked against the binaries.

## Credits

- [SAMP-API](https://github.com/BlastHackNet/SAMP-API) by BlastHack / LUCHARE (MIT): class
  layouts and addresses for 0.3.7-R1, R3-1, R5-1 and 0.3.DL-1 used as a starting point.
  Every value taken from it is cited with `source: sampapi` and verified against the
  binaries before being marked `verified`.
- [moonsamp](https://github.com/akacross/moonsamp) by akacross (GPL-3.0): addresses of 14 items
  SAMP-API lacks (RakNet, DXUT controls, animations, player colours), each in one build, and one
  member offset. No code is used. Its addresses for the other builds agree with the ones derived
  here.

SA-MP is a trademark of its respective owners; this project is not affiliated with SA-MP,
open.mp or Rockstar Games. It contains no SA-MP binaries or code.

## License

[MIT](LICENSE)
