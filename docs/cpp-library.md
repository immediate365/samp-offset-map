# The `sampcompat` C++ library

A header-only C++17 library for 32-bit Windows mods: it detects which `samp.dll` build is loaded and resolves the map's items for it. Include `<sampcompat/sampcompat.hpp>` and link `sampcompat::sampcompat` (CMake). [The porting guide](porting-guide.md) shows it in use.

## Headers

| Header | Contents |
|---|---|
| `version.hpp` | `detect()`, `identifyImage()`, `Version`, `Match`, `DetectResult` |
| `item.hpp` | `Item`, `Slot`, `Kind`, `Confidence` |
| `resolve.hpp` | `Samp`, `Policy`, `value()`, `available()` |
| `generated/versions.hpp` | build fingerprints, generated from `data/versions.yaml` |
| `generated/offsets.hpp` | every map item, generated from `map/` |

The generated headers are written by `sampmap build` and must not be edited by hand. CI checks that they match the map.

## Items

Every function, global and member in the map is a `constexpr Item` in namespace `sampcompat::off::<Type>`, named after the map entry:

| Map entry | C++ |
|---|---|
| `CChat::AddEntry` | `off::CChat::AddEntry` |
| `CLocalPlayer::m_head.m_direction` | `off::CLocalPlayer::m_head_m_direction` (dots become `_`) |
| `CChat::CChat`, `CChat::~CChat` | `off::CChat::Constructor`, `off::CChat::Destructor` |
| sizeof(CChat) | `off::CChat::Size` |
| nested type `A.B` | namespace `off::A_B` |

An item holds its map id, its kind, its declaration (the signature or type, from the map) and one `Slot` per build: the value and its `Confidence`. `sampcompat::kItems` lists all of them.

The confidence levels are ordered: `Unknown` (not mapped), `Absent` (does not exist in that build), then `Unverified`, `Likely` and `Verified`, as defined in [verification.md](verification.md).

## Resolving

```cpp
auto samp = sampcompat::Samp::detect();       // or Samp(detectResult, policy)
if (!samp) { /* samp.dll not loaded, unknown, or patched */ }

auto fn    = samp.function<AddMessageFn>(off::CChat::AddMessage);  // nullptr if unavailable
auto chat  = samp.instance<CChat>(off::CChat::Instance);           // *global, nullptr if unset
auto tick  = samp.global<unsigned long>(off::CNetGame::LastPlayersUpdateRequest);  // &global
auto mode  = samp.field<int>(chat, off::CChat::m_nMode);           // chat + offset, or nullptr
auto addr  = samp.address(off::CChat::AddEntry);                   // absolute address, or 0
auto ofs   = samp.offset(off::CChat::m_nMode);                     // std::optional<uint32_t>
auto size  = samp.size(off::CChat::Size);                          // std::optional<uint32_t>
```

`field()` keeps the constness of the object pointer. The free function `sampcompat::value(item, version, minimum)` works without a loaded module and in `constexpr` contexts, for example to check at compile time that a value has not changed:

```cpp
static_assert(sampcompat::value(off::CChat::AddEntry, sampcompat::Version::R1) == 0x64010u);
```

## Policy

A `Samp` applies a `Policy` to every lookup:

| Field | Default | Meaning |
|---|---|---|
| `minimum` | `Confidence::Likely` | lowest confidence used; lower values resolve as unavailable |
| `allowEntryPointOnly` | `false` | also accept a `samp.dll` whose entry point matches a build but whose timestamp or size differ |

`Unknown` and `Absent` entries are never used, whatever the policy.

## Tests

`tests/cpp/test_offsets.cpp` checks the tables and the policy rules on any platform. On Windows, with the binaries in `./binaries`, it also maps each real `samp.dll` (as a data image, without running it) and checks that every verified function is in an executable section and every verified global in a data section.
