// SPDX-License-Identifier: MIT
// chat-hello, BEFORE porting: written for SA-MP 0.3.7-R1 only, with hard-coded addresses.
// On any other client build these addresses point at unrelated code and data, and the game
// crashes. docs/porting-guide.md walks through turning this into chat_hello.cpp.
//
// What it does: once the chat exists, it prints "Hello <name>, score <n>" into it.
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

#include <cstdint>
#include <cstdio>

using AddMessageFn = void(__thiscall*)(void* chat, unsigned long color, const char* text);
using GetPlayerPoolFn = void*(__thiscall*)(void* netGame);
using GetLocalPlayerNameFn = const char*(__thiscall*)(void* playerPool);

static DWORD WINAPI worker(LPVOID) {
    std::uintptr_t base = 0;
    while ((base = reinterpret_cast<std::uintptr_t>(::GetModuleHandleA("samp.dll"))) == 0)
        ::Sleep(100);

    // 0.3.7-R1 addresses (RVAs from the samp.dll base):
    void** chatPtr = reinterpret_cast<void**>(base + 0x21A0E4);     // CChat* (global)
    void** netGamePtr = reinterpret_cast<void**>(base + 0x21A0F8);  // CNetGame* (global)
    auto addMessage = reinterpret_cast<AddMessageFn>(base + 0x645A0);
    auto getPlayerPool = reinterpret_cast<GetPlayerPoolFn>(base + 0x1160);
    auto getLocalPlayerName = reinterpret_cast<GetLocalPlayerNameFn>(base + 0xA000);

    while (*chatPtr == nullptr || *netGamePtr == nullptr) ::Sleep(100);
    void* chat = *chatPtr;
    const int mode = *reinterpret_cast<int*>(static_cast<char*>(chat) + 0x8);  // CChat::m_nMode

    const char* name = "player";
    int score = 0;
    if (void* pool = getPlayerPool(*netGamePtr)) {
        name = getLocalPlayerName(pool);
        score = *reinterpret_cast<int*>(static_cast<char*>(pool) + 0x2A);  // local player's score
    }

    char text[160];
    std::snprintf(text, sizeof text, "Hello %s, score %d (chat mode %d)", name, score, mode);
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
