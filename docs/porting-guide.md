# Porting a mod to every SA-MP build

Most SA-MP client mods are written for one build, usually 0.3.7-R1, and have that build's addresses hard-coded. On any other build those numbers point at unrelated code and data, and the game crashes. This guide turns such a mod into one that works on every build the map knows (0.3.7-R1, R2, R3, R3-1, R4, R5 and 0.3.DL), using the `sampcompat` C++ library.

The worked example is [`examples/chat-hello`](../examples/chat-hello). It has the same mod twice:

* [`chat_hello_r1_only.cpp`](../examples/chat-hello/chat_hello_r1_only.cpp) is the original, R1-only mod.
* [`chat_hello.cpp`](../examples/chat-hello/chat_hello.cpp) is the ported mod.

Both build as `.asi` plugins (see [Building](#building-the-example)). The mod waits for the chat, then prints `Hello <name>, score <n>` into it.

## 1. List every number the mod depends on

Search the source for hex constants added to the `samp.dll` base, absolute addresses (`0x1006...`) and offsets added to object pointers. The R1 example uses seven:

| Where | Value | What the code does with it |
|---|---|---|
| global | `0x21A0E4` | reads a `CChat*` |
| global | `0x21A0F8` | reads a `CNetGame*` |
| function | `0x645A0` | calls it with a chat, a colour and a string |
| function | `0x1160` | calls it on the net game, gets a pool |
| function | `0xA000` | calls it on the pool, gets a name |
| member | `+0x8` on the chat | reads an `int` |
| member | `+0x2A` on the pool | reads an `int` |

Also note anything else build-specific: byte patterns the mod patches, hooks it installs, and the sizes of structures it copies. The map covers functions, globals, members and sizes; patterns and patch bytes are outside it.

## 2. Identify each number with `sampmap lookup`

`sampmap lookup <build> <value>` says what the map has at an address, as an RVA (offset from the `samp.dll` base) or an absolute address with the default base `0x10000000`. Add `--type <Type>` to look up a member offset:

```text
$ sampmap lookup 0.3.7-R1 0x645A0
CChat::AddMessage  (function; exact match)
    void __thiscall(CChat* this, D3DCOLOR color, const char* szText)
    C++: sampcompat::off::CChat::AddMessage
    0.3.7-R1    0x645A0  verified
    0.3.7-R2    0x64670  verified
    0.3.7-R3    0x679F0  verified
    ...

$ sampmap lookup 0.3.7-R1 0x2A --type CPlayerPool
CPlayerPool::m_localInfo.m_nScore  (member; exact match)
    int
    C++: sampcompat::off::CPlayerPool::m_localInfo_m_nScore
    0.3.7-R1    0x2A  verified
    0.3.7-R2    0x2F3A  verified
    0.3.7-R3    0x2F18  verified
    0.3.7-R3-1  0x2F18  verified
    0.3.7-R4    0x8  verified
    0.3.7-R5    0x0  verified
    0.3.DL      0x2F3A  verified  (called m_nLocalPlayerScore there)
```

Each result gives the item's name, its signature or type, its C++ name and its value in every build, with the [confidence](verification.md) of each. For the example:

| R1 value | Item | C++ |
|---|---|---|
| `0x21A0E4` | `CChat::Instance` | `off::CChat::Instance` |
| `0x21A0F8` | `CNetGame::Instance` | `off::CNetGame::Instance` |
| `0x645A0` | `CChat::AddMessage` | `off::CChat::AddMessage` |
| `0x1160` | `CNetGame::GetPlayerPool` | `off::CNetGame::GetPlayerPool` |
| `0xA000` | `CPlayerPool::GetLocalPlayerName` | `off::CPlayerPool::GetLocalPlayerName` |
| `+0x8` | `CChat::m_nMode` | `off::CChat::m_nMode` |
| `+0x2A` | `CPlayerPool::m_localInfo.m_nScore` | `off::CPlayerPool::m_localInfo_m_nScore` |

Other results you may see:

* **`no item starts here`**: the address is not the start of a mapped item. It is often a jump or a hook site inside a function: the tool names the nearest function before it and how far in the address is. Find the same spot in the other builds from that function's address (and check the bytes), or [add the item to the map](../CONTRIBUTING.md).
* **`SAMP-API gives ... but that is wrong`**: the mod copied a value from BlastHack's SAMP-API that the map found to be wrong (see the [corrections](verification.md)). The mod has a bug in that build already; the map's value is the right one.
* **`not mapped yet`** for a build: nobody has found the item there. Without it, the mod cannot do that one thing on that build (see step 4).
* **`nothing in the map at that value`**: not covered. Search [docs/reference](reference/README.md), or add it.

Also read the item's entries in [changes.md](reference/changes.md): a function whose signature differs between builds needs a different pointer type per build. The example uses none.

## 3. Replace each number

Include the library and detect the build once `samp.dll` is loaded. `Samp::detect()` reads the PE headers of the loaded `samp.dll` and matches them with the known builds:

```cpp
#include <sampcompat/sampcompat.hpp>
namespace off = sampcompat::off;

sampcompat::Samp samp;
while (!(samp = sampcompat::Samp::detect()).detected().base) ::Sleep(100);  // not loaded yet
if (!samp) return 0;  // loaded, but an unknown or modified build: stay inactive
```

Then each hard-coded number becomes a lookup by name. Every call returns null (or an empty `std::optional`) when the item is not available in the running build:

| Before (R1 only) | After (every build) |
|---|---|
| `*reinterpret_cast<void**>(base + 0x21A0E4)` | `samp.instance<void>(off::CChat::Instance)` |
| `reinterpret_cast<AddMessageFn>(base + 0x645A0)` | `samp.function<AddMessageFn>(off::CChat::AddMessage)` |
| `*reinterpret_cast<int*>((char*)chat + 0x8)` | `*samp.field<int>(chat, off::CChat::m_nMode)` |
| `*reinterpret_cast<int*>((char*)pool + 0x2A)` | `*samp.field<int>(pool, off::CPlayerPool::m_localInfo_m_nScore)` |

The function pointer types stay as they were: `__thiscall` functions take the object as their first argument. (GCC/MinGW applies `__thiscall` to such pointer types but warns that it is meant for member functions; build with `-Wno-attributes`, as the example's CMake does.) The `decl` of each item (and the reference pages) give the signature.

The rest of the API is in [cpp-library.md](cpp-library.md).

## 4. Decide what happens when something is missing

The R1-only mod assumed every address was valid. The ported one checks:

* **Unknown build.** `Samp` refuses builds it did not match exactly, including a `samp.dll` with a known entry point whose timestamp or size differ (a patched or repacked file). Its addresses may have moved. The example logs one line and does nothing. You can accept such files with `Policy::allowEntryPointOnly`, at your users' risk.
* **Missing item.** An item that is not mapped in a build, or mapped with less confidence than the policy's `minimum` (*likely* by default), resolves to null. Decide per item: the example cannot work without `AddMessage` and stops; without the player name or score it prints defaults.
* **Not created yet.** The singletons (`CChat::Instance` and others) are null until SA-MP creates them; `instance()` returns null for both a missing global and a null pointer. The example polls until they exist.

For a mod that must not run anything uncertain, use `Policy{sampcompat::Confidence::Verified}`: items that are only *likely* in a build are then treated as missing there.

## 5. Build and test on every build

Build the mod as 32-bit (`-A Win32` with Visual Studio, or an i686 MinGW). Then test it with each `samp.dll` it supports. A launcher that keeps one game folder per SA-MP build makes this quick.

When a build fails, `sampmap lookup` with that build's own addresses shows what the map has there, and the [reference](reference/README.md) shows each item's evidence and confidence.

## Building the example

The examples are part of the CMake project and are built on 32-bit Windows:

```powershell
cmake -S . -B build -A Win32
cmake --build build --config Release
# build/Release/chat_hello.asi and chat_hello_r1_only.asi
```

Copy `chat_hello.asi` into the game folder; an ASI loader is required. Start the game, connect to a server, and the greeting appears in the chat.

To use `sampcompat` in your own project, add it as a subdirectory (or install it) and link `sampcompat::sampcompat`. It is header-only and needs C++17:

```cmake
add_subdirectory(third_party/samp-offset-map)
target_link_libraries(my_mod PRIVATE sampcompat::sampcompat)
```
