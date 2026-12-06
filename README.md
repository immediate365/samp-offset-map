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

> **Status:** milestone 4: core classes mapped and machine-verified for all seven builds
> (see [coverage](#coverage)). Next: address resolution in the C++ library and a porting
> guide. See [Roadmap](#roadmap).

## What's in the repo

| Path | What |
|---|---|
| [`map/`](map) | **The offset map sources**: one YAML file per class/struct. Edit these. |
| [`offsets.json`](offsets.json) | The whole map as one generated JSON file, for tools and other languages. |
| [`docs/reference/`](docs/reference) | Generated browsable tables: every item, every version side by side, and [what changes between builds](docs/reference/changes.md). |
| [`include/sampcompat/`](include/sampcompat) | Header-only C++17 compatibility library. |
| [`data/versions.yaml`](data/versions.yaml) | Registry of supported builds and their fingerprints. |
| [`data/sources.yaml`](data/sources.yaml) | External sources that entries cite (with licence and revision). |
| [`data/pipeline.yaml`](data/pipeline.yaml) | Matching and verification steps that regenerate the map. |
| [`data/corrections.yaml`](data/corrections.yaml) | Known errors in imported data, re-applied after every import. |
| [`schema/`](schema) | JSON Schema for map files (editor autocompletion + CI validation). |
| [`tools/sampmap/`](tools/sampmap) | Python tooling: copy, fingerprint, import, verify, match, validate, format, build. |
| [`docs/map-format.md`](docs/map-format.md) | The map format in detail. |
| [`docs/verification.md`](docs/verification.md) | What "verified" means and how each check works. |

## Using the C++ library

Header-only; add `include/` to your include path (or `add_subdirectory` + link
`sampcompat::sampcompat` in CMake). Mods must be built as **32-bit (Win32)**, like samp.dll.

```cpp
#include <sampcompat/sampcompat.hpp>

void onGameStart() {
    auto samp = sampcompat::detect();  // reads the loaded samp.dll's PE headers
    if (!samp) return;                 // samp.dll not loaded (yet) or unknown build
    std::printf("SA-MP %s at 0x%08X%s\n", sampcompat::toString(samp.version),
                static_cast<unsigned>(samp.base),
                samp.match == sampcompat::Match::Exact ? "" : " (entry point match only)");
}
```

`detect()` matches entry point, PE timestamp and `SizeOfImage`. A build whose entry point
matches but whose other fields differ (e.g. a patched DLL) is reported with
`Match::EntryPointOnly`, so a mod can decide whether to trust it. ASI mods can load before
samp.dll; call `detect()` lazily or retry until it succeeds.

Address resolution (`sampcompat` functions/globals per version) arrives in milestone 5.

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

15 types (CNetGame, CChat, CInput, CDialog, CGame, CPlayerPool, CLocalPlayer, CRemotePlayer,
CVehiclePool and their nested structs) in every build. Verified / likely / unverified; `?` =
not mapped in that build yet. Per-type tables and the full matrix are generated in
[docs/reference](docs/reference/README.md).

| | R1 | R2 | R3 | R3-1 | R4 | R5 | DL |
|---|---|---|---|---|---|---|---|
| Functions (319) | 307 / 6 / 1 | 306 / 4 / 0 | 316 / 3 / 0 | 316 / 3 / 0 | 318 / 0 / 0 | 316 / 3 / 0 | 319 / 0 / 0 |
| Globals (16) | 15 / 1 / 0 | 15 / 0 / 0 | 15 / 0 / 0 | 15 / 0 / 1 | 15 / 0 / 0 | 15 / 0 / 1 | 15 / 0 / 1 |
| Members (296) | 175 / 53 / 57 | 170 / 53 / 29 | 189 / 58 / 38 | 189 / 58 / 38 | 189 / 58 / 37 | 189 / 58 / 38 | 189 / 59 / 39 |
| Sizes (15) | 4 / 5 / 6 | 3 / 4 / 2 | 11 / 4 / 0 | 11 / 4 / 0 | 11 / 4 / 0 | 11 / 4 / 0 | 11 / 4 / 0 |

R2, R3 and R4 are not covered by SAMP-API: they were derived by code matching from the
nearest mapped builds and verified on their own. R1 and R2 ship with a code protector that
hides some code, which explains most of their remaining gaps. Comparing the builds turned up
SAMP-API errors that per-build checks had passed: swapped functions, look-alikes from other
classes, and wrong DL layouts. All of them are corrected and listed in
[docs/verification.md](docs/verification.md).

"Unverified" means not proven yet, not wrong.

## Roadmap

1. ✅ Repository, CI, DLL fingerprints, version detection, map format
2. ✅ Baseline: 0.3.7-R1 core classes (CNetGame, CChat, CInput, CPlayerPool, CLocalPlayer,
   CRemotePlayer, CVehiclePool, CDialog, CGame)
3. ✅ Match R1 against R3 and R5 (plus R3-1; R3 derived by code matching)
4. ✅ Remaining versions: R2, R4, DL (plus cross-build review of SAMP-API data)
5. Address resolution in the C++ library + porting guide with a worked example

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Corrections are very welcome: every entry records
how it was identified, so it can be checked against the binaries.

## Credits

- [SAMP-API](https://github.com/BlastHackNet/SAMP-API) by BlastHack / LUCHARE (MIT): class
  layouts and addresses for 0.3.7-R1, R3-1, R5-1 and 0.3.DL-1 used as a starting point.
  Every value taken from it is cited with `source: sampapi` and verified against the
  binaries before being marked `verified`.

SA-MP is a trademark of its respective owners; this project is not affiliated with SA-MP,
open.mp or Rockstar Games. It contains no SA-MP binaries or code.

## License

[MIT](LICENSE)
