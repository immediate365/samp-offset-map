// SPDX-License-Identifier: MIT
// sampcompat-launch.exe: starts GTA San Andreas with a given samp.dll, like samp.exe and the
// open.mp launcher do: create gta_sa.exe suspended, load samp.dll into it, resume.
// Used by tests/ingame/run_ingame.py to run each SA-MP build in turn without touching the
// game folder's own setup.
//
//   sampcompat-launch <gta folder> <samp.dll> <arguments for gta_sa.exe...>
//
// Prints the process id of gta_sa.exe on success. 32-bit, like the game, so that
// LoadLibraryA has the same address in both processes.
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

#include <cstdio>
#include <string>
#include <vector>

int main(int argc, char** argv) {
    if (argc < 3) {
        std::fprintf(stderr, "usage: sampcompat-launch <gta folder> <samp.dll> [args...]\n");
        return 2;
    }
    const std::string dir = argv[1];
    const std::string dll = argv[2];
    std::string cmd = "\"" + dir + "\\gta_sa.exe\"";
    for (int i = 3; i < argc; ++i) cmd += std::string(" ") + argv[i];
    std::vector<char> cmdline(cmd.begin(), cmd.end());
    cmdline.push_back(0);

    STARTUPINFOA si{};
    si.cb = sizeof si;
    PROCESS_INFORMATION pi{};
    if (!::CreateProcessA((dir + "\\gta_sa.exe").c_str(), cmdline.data(), nullptr, nullptr, FALSE,
                          CREATE_SUSPENDED, nullptr, dir.c_str(), &si, &pi)) {
        std::fprintf(stderr, "cannot start gta_sa.exe (error %lu)\n", ::GetLastError());
        return 1;
    }
    auto fail = [&](const char* what) {
        std::fprintf(stderr, "%s (error %lu)\n", what, ::GetLastError());
        ::TerminateProcess(pi.hProcess, 1);
        ::CloseHandle(pi.hThread);
        ::CloseHandle(pi.hProcess);
        return 1;
    };
    void* remote = ::VirtualAllocEx(pi.hProcess, nullptr, dll.size() + 1, MEM_COMMIT | MEM_RESERVE,
                                    PAGE_READWRITE);
    if (!remote || !::WriteProcessMemory(pi.hProcess, remote, dll.c_str(), dll.size() + 1, nullptr))
        return fail("cannot write the samp.dll path into the game");
    auto loadLibrary = reinterpret_cast<LPTHREAD_START_ROUTINE>(
        ::GetProcAddress(::GetModuleHandleA("kernel32.dll"), "LoadLibraryA"));
    HANDLE t = ::CreateRemoteThread(pi.hProcess, nullptr, 0, loadLibrary, remote, 0, nullptr);
    if (!t) return fail("cannot load samp.dll into the game");
    ::WaitForSingleObject(t, 30000);
    DWORD module = 0;
    ::GetExitCodeThread(t, &module);
    ::CloseHandle(t);
    ::VirtualFreeEx(pi.hProcess, remote, 0, MEM_RELEASE);
    if (module == 0) return fail("samp.dll did not load");
    ::ResumeThread(pi.hThread);
    std::printf("%lu\n", pi.dwProcessId);
    ::CloseHandle(pi.hThread);
    ::CloseHandle(pi.hProcess);
    return 0;
}
