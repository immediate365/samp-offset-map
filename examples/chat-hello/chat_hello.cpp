// SPDX-License-Identifier: MIT
// chat-hello, AFTER porting: the same mod, for every SA-MP build the offset map knows
// (0.3.7-R1, R2, R3, R3-1, R4, R5 and 0.3.DL). Every address comes from sampcompat.
// docs/porting-guide.md explains each change; compare with chat_hello_r1_only.cpp.
//
// What it does: once the chat exists, it prints "Hello <name>, score <n>" into it.
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

#include <cstdio>
#include <sampcompat/sampcompat.hpp>

namespace off = sampcompat::off;

// Signatures from the map (`decl` of each item, or docs/reference/<Type>.md). They are the
// same in every build; docs/reference/changes.md lists any that differ.
using AddMessageFn = void(__thiscall*)(void* chat, unsigned long color, const char* text);
using GetPlayerPoolFn = void*(__thiscall*)(void* netGame);
using GetLocalPlayerNameFn = const char*(__thiscall*)(void* playerPool);

static DWORD WINAPI worker(LPVOID) {
    // ASI plugins load before samp.dll: wait until it is there, then identify the build.
    sampcompat::Samp samp;
    while (!(samp = sampcompat::Samp::detect()).detected().base) ::Sleep(100);
    if (!samp) {
        // Loaded, but not a build the map knows exactly (or a patched file): do nothing
        // rather than call into unknown code.
        ::OutputDebugStringA("chat-hello: unsupported samp.dll build, staying inactive\n");
        return 0;
    }

    auto addMessage = samp.function<AddMessageFn>(off::CChat::AddMessage);
    auto getPlayerPool = samp.function<GetPlayerPoolFn>(off::CNetGame::GetPlayerPool);
    auto getLocalPlayerName =
        samp.function<GetLocalPlayerNameFn>(off::CPlayerPool::GetLocalPlayerName);
    if (addMessage == nullptr) return 0;  // the one thing this mod cannot do without

    // The singletons are created after samp.dll loads, when the game starts.
    void* chat = nullptr;
    void* netGame = nullptr;
    while ((chat = samp.instance<void>(off::CChat::Instance)) == nullptr ||
           (netGame = samp.instance<void>(off::CNetGame::Instance)) == nullptr)
        ::Sleep(100);

    const int* mode = samp.field<int>(chat, off::CChat::m_nMode);  // offset per build

    const char* name = "player";
    const int* score = nullptr;
    if (getPlayerPool && getLocalPlayerName) {
        if (void* pool = getPlayerPool(netGame)) {
            name = getLocalPlayerName(pool);
            // 0x2A in R1, 0x2F3A in R2 and DL, 0x2F18 in R3/R3-1, 0x8 in R4, 0x0 in R5.
            score = samp.field<int>(pool, off::CPlayerPool::m_localInfo_m_nScore);
        }
    }

    char text[160];
    std::snprintf(text, sizeof text, "Hello %s, score %d (chat mode %d, SA-MP %s)", name,
                  score ? *score : 0, mode ? *mode : -1, sampcompat::toString(samp.version()));
    addMessage(chat, 0xFF88CCFFu, text);
    return 0;
}

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        ::DisableThreadLibraryCalls(module);
        if (HANDLE t = ::CreateThread(nullptr, 0, worker, nullptr, 0, nullptr)) ::CloseHandle(t);
    }
    return TRUE;
}
