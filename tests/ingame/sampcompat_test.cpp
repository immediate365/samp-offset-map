// SPDX-License-Identifier: MIT
// sampcompat-test.asi: checks the offset map against a running SA-MP client.
//
// Drop it into the GTA San Andreas folder (an ASI loader is needed), start SA-MP and join a
// server. It runs in three stages and writes sampcompat-test-<build>.txt next to gta_sa.exe:
//
//  1. as soon as samp.dll is loaded: every mapped function must be in executable memory and
//     every global in data memory (static checks for the detected build);
//  2. once connected: cross-checks where the map must agree with itself and with GTA (getters
//     against the members they read, one object reached several ways, SA-MP values against
//     GTA's memory), a chat message and a chat command that must show up where the map says,
//     and a sanity pass over every member of every live object;
//  3. whenever you type /sctest: stage 2 again (spawn first, and have other players or vehicles
//     around, for the checks that need them), and the command itself is checked.
//
// Nothing is written to game memory except through SA-MP's own AddMessage and AddCommand.
// Every check runs under SEH, so a wrong address is reported instead of crashing the game.
// See docs/ingame-test.md.
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

#include <cmath>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <vector>

#include <sampcompat/sampcompat.hpp>

namespace off = sampcompat::off;
using sampcompat::Confidence;
using sampcompat::Item;
using sampcompat::Kind;

static const char* const kTestVersion = "1.5";

// ------------------------------------------------------------------------------ results

enum class St { Pass, Fail, Warn, Skip, Info };

static const char* stName(St s) {
    switch (s) {
        case St::Pass:
            return "PASS";
        case St::Fail:
            return "FAIL";
        case St::Warn:
            return "WARN";
        case St::Skip:
            return "SKIP";
        default:
            return "INFO";
    }
}

struct Result {
    St st;
    std::string group, name, detail;
};

static std::vector<Result> g_static;  // stage 1, kept for every report
static std::vector<Result> g_run;     // stage 2, replaced on every run
static std::vector<Result>* g_out = &g_run;
static std::string g_group;

static std::string fmt(const char* f, ...) {
    char buf[1024];
    va_list ap;
    va_start(ap, f);
    std::vsnprintf(buf, sizeof buf, f, ap);
    va_end(ap);
    return buf;
}

static void add(St st, const std::string& name, const std::string& detail = {}) {
    g_out->push_back({st, g_group, name, detail});
}

static void expect(bool ok, const std::string& name, const std::string& detail) {
    add(ok ? St::Pass : St::Fail, name, detail);
}

// ------------------------------------------------------------------------- memory

static bool readable(const void* p, std::size_t n = 4) {
    if (p == nullptr) return false;
    auto a = reinterpret_cast<std::uintptr_t>(p);
    const std::uintptr_t end = a + n;
    while (a < end) {
        MEMORY_BASIC_INFORMATION mbi{};
        if (!::VirtualQuery(reinterpret_cast<void*>(a), &mbi, sizeof mbi)) return false;
        if (mbi.State != MEM_COMMIT || (mbi.Protect & (PAGE_NOACCESS | PAGE_GUARD))) return false;
        a = reinterpret_cast<std::uintptr_t>(mbi.BaseAddress) + mbi.RegionSize;
    }
    return true;
}

static DWORD protectionOf(std::uintptr_t a) {
    MEMORY_BASIC_INFORMATION mbi{};
    if (!::VirtualQuery(reinterpret_cast<void*>(a), &mbi, sizeof mbi)) return 0;
    return mbi.State == MEM_COMMIT ? mbi.Protect : 0;
}

static bool executable(DWORD prot) {
    return (prot & (PAGE_EXECUTE | PAGE_EXECUTE_READ | PAGE_EXECUTE_READWRITE |
                    PAGE_EXECUTE_WRITECOPY)) != 0;
}

/// A NUL-terminated, printable string of at most `max` chars at `s`.
static bool cstring(const char* s, std::size_t max, std::string* out = nullptr) {
    if (!readable(s, 1)) return false;
    for (std::size_t i = 0; i < max; ++i) {
        if (!readable(s + i, 1)) return false;
        const unsigned char c = static_cast<unsigned char>(s[i]);
        if (c == 0) {
            if (out) out->assign(s, i);
            return true;
        }
        if (c < 0x20 && c != '\t') return false;
    }
    return false;
}

// Every check runs under SEH: a wrong address becomes a FAIL, not a crash.
static DWORD sehCall(void (*fn)(void*), void* ctx) {
    __try {
        fn(ctx);
        return 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return GetExceptionCode();
    }
}

template <typename F>
static void guarded(const char* group, F&& f) {
    g_group = group;
    const DWORD code = sehCall([](void* c) { (*static_cast<F*>(c))(); }, &f);
    if (code) add(St::Fail, "crashed", fmt("exception 0x%08lX inside this group", code));
}

// --------------------------------------------------------------------- configuration

// sampcompat-test.ini next to gta_sa.exe (written by tests/ingame/run_ingame.py): automatic
// mode and the values the test server set. Without it the plugin waits for /sctest as before.
static std::map<std::string, std::string> g_cfg;

static std::string gameDir() {
    char exe[MAX_PATH] = {};
    ::GetModuleFileNameA(nullptr, exe, MAX_PATH);
    std::string dir = exe;
    return dir.substr(0, dir.find_last_of("\\/") + 1);
}

static std::string trim(const std::string& s) {
    const auto a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
    return a == std::string::npos ? std::string() : s.substr(a, b - a + 1);
}

// sampcompat-test-<build>.ini first (one per build, for several games at once), then
// sampcompat-test.ini.
static void loadConfig(const char* build) {
    FILE* f = std::fopen((gameDir() + "sampcompat-test-" + build + ".ini").c_str(), "r");
    if (!f) f = std::fopen((gameDir() + "sampcompat-test.ini").c_str(), "r");
    if (!f) return;
    char line[512];
    while (std::fgets(line, sizeof line, f)) {
        const std::string l = line;
        const auto eq = l.find('=');
        if (l.empty() || l[0] == '#' || eq == std::string::npos) continue;
        g_cfg[trim(l.substr(0, eq))] = trim(l.substr(eq + 1));
    }
    std::fclose(f);
}

static const std::string* cfg(const std::string& key) {
    auto it = g_cfg.find(key);
    return it == g_cfg.end() ? nullptr : &it->second;
}

static bool cfgOn(const char* key) {
    const auto* v = cfg(key);
    return v && *v == "1";
}

// -------------------------------------------------------------------------- the map

static sampcompat::Samp g_samp;
// The same build with every mapped value, unverified ones included: used only for INFO lines
// that show unverified values for review, never for PASS or FAIL.
static sampcompat::Samp g_loose;

static const char* confName(Confidence c) {
    switch (c) {
        case Confidence::Verified:
            return "verified";
        case Confidence::Likely:
            return "likely";
        case Confidence::Unverified:
            return "unverified";
        case Confidence::Absent:
            return "absent";
        default:
            return "unknown";
    }
}

/// "CChat::AddMessage (0x64010, verified)": what a check relied on, for the report.
static std::string about(const Item& it) {
    const auto s = sampcompat::slot(it, g_samp.version());
    if (s.confidence < Confidence::Unverified) return fmt("%s (not mapped)", it.id);
    return fmt("%s (0x%X, %s)", it.id, s.value, confName(s.confidence));
}

static bool have(const Item& it) {
    return g_samp.value(it).has_value();
}

template <typename T = void, typename O>
static T* fieldOf(O* obj, const Item& member) {
    if (obj == nullptr) return nullptr;
    const auto o = g_samp.offset(member);
    if (!o) return nullptr;
    return reinterpret_cast<T*>(reinterpret_cast<std::uintptr_t>(obj) + *o);
}

template <typename T>
static bool readField(const void* obj, const Item& member, T* out) {
    auto p = fieldOf<const T>(obj, member);
    if (!p || !readable(p, sizeof(T))) return false;
    *out = *p;
    return true;
}

template <typename R, typename... A>
using Thiscall = R(__thiscall*)(void*, A...);

template <typename R, typename... A>
static Thiscall<R, A...> fn(const Item& it) {
    return g_samp.function<Thiscall<R, A...>>(it);
}

/// Compares a getter's result with the member it should read.
template <typename T>
static void getterVsMember(void* obj, const char* label, T got, const Item& getter,
                           const Item& member) {
    T mem{};
    if (!readField(obj, member, &mem)) {
        add(St::Skip, label, about(member) + " not available");
        return;
    }
    expect(got == mem, label,
           fmt("%s returned 0x%X, %s holds 0x%X", about(getter).c_str(),
               static_cast<unsigned>((std::uintptr_t)got), about(member).c_str(),
               static_cast<unsigned>((std::uintptr_t)mem)));
}

// ---------------------------------------------------------------- stage 1: static

static void staticChecks() {
    g_out = &g_static;
    g_static.clear();
    g_group = "static";
    const auto base = g_samp.base();
    auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
    auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS*>(base + dos->e_lfanew);
    const std::uintptr_t end = base + nt->OptionalHeader.SizeOfImage;

    int n[5] = {}, fnOk = 0, fnBad = 0, glOk = 0, glBad = 0;
    std::string missing;
    for (const Item* it : sampcompat::kItems) {
        const auto s = sampcompat::slot(*it, g_samp.version());
        n[static_cast<int>(s.confidence)]++;
        if (!have(*it)) {
            if (s.confidence != Confidence::Absent && it->kind != Kind::Size)
                missing +=
                    fmt("%s%s (%s)", missing.empty() ? "" : ", ", it->id, confName(s.confidence));
            continue;
        }
        const std::uintptr_t a = base + s.value;
        if (it->kind == Kind::Function) {
            const bool ok = a < end && executable(protectionOf(a));
            (ok ? fnOk : fnBad)++;
            if (!ok) add(St::Fail, it->id, fmt("0x%X is not in executable memory", s.value));
        } else if (it->kind == Kind::Global) {
            const DWORD p = protectionOf(a);
            const bool ok = a < end && p && !executable(p) && readable((void*)a);
            (ok ? glOk : glBad)++;
            if (!ok) add(St::Fail, it->id, fmt("0x%X is not in readable data memory", s.value));
        }
    }
    add(St::Info, "items in this build",
        fmt("%d verified, %d likely, %d unverified, %d unknown, %d absent", n[4], n[3], n[2], n[0],
            n[1]));
    expect(fnBad == 0, "functions in executable memory", fmt("%d ok, %d bad", fnOk, fnBad));
    expect(glBad == 0, "globals in data memory", fmt("%d ok, %d bad", glOk, glBad));
    if (!missing.empty()) add(St::Info, "not usable at the default policy (likely)", missing);
    g_out = &g_run;
}

// ------------------------------------------------------------- stage 2: live objects

struct Live {
    void *chat = nullptr, *input = nullptr, *dialog = nullptr, *game = nullptr;
    void *netGame = nullptr, *pools = nullptr, *settings = nullptr, *playerPool = nullptr;
    void *localPlayer = nullptr, *vehiclePool = nullptr, *remote = nullptr;
    int remoteId = -1;
    // The rest of the pools, and in each the thing the test server created (or the first one).
    void *objectPool = nullptr, *pickupPool = nullptr, *labelPool = nullptr, *zonePool = nullptr;
    void *textDrawPool = nullptr, *menuPool = nullptr, *actorPool = nullptr;
    void *object = nullptr, *textDraw = nullptr, *menu = nullptr, *actor = nullptr;
    void *ped = nullptr, *vehicle = nullptr, *npcInfo = nullptr, *camera = nullptr;
    void* audio = nullptr;
    int actorId = -1, menuId = -1;
};

static const char* fieldPtr(const void* obj, const Item& m);
static int findPlayer(void* pp, const std::string& name);

/// Calls f(slot, object) for every occupied slot of a pool that has a "used" flag array and an
/// array of pointers, until f returns true; returns that object.
template <typename F>
static void* eachInPool(const void* pool, const Item& used, const Item& objects, int slots, F&& f) {
    auto* flags = reinterpret_cast<const BOOL*>(fieldPtr(pool, used));
    auto* ptrs = reinterpret_cast<void* const*>(fieldPtr(pool, objects));
    if (!flags || !ptrs || !readable(flags, slots * 4) || !readable(ptrs, slots * 4))
        return nullptr;
    for (int i = 0; i < slots; ++i)
        if (flags[i] && ptrs[i] && readable(ptrs[i], 4) && f(i, ptrs[i])) return ptrs[i];
    return nullptr;
}

static void findNewClasses(Live& l);

static Live find() {
    Live l;
    l.chat = g_samp.instance<void>(off::CChat::Instance);
    l.input = g_samp.instance<void>(off::CInput::Instance);
    l.dialog = g_samp.instance<void>(off::CDialog::Instance);
    l.game = g_samp.instance<void>(off::CGame::Instance);
    l.netGame = g_samp.instance<void>(off::CNetGame::Instance);
    if (l.netGame) {
        readField(l.netGame, off::CNetGame::m_pPools, &l.pools);
        readField(l.netGame, off::CNetGame::m_pSettings, &l.settings);
    }
    if (l.pools) {
        readField(l.pools, off::CNetGame_Pools::m_pPlayer, &l.playerPool);
        readField(l.pools, off::CNetGame_Pools::m_pVehicle, &l.vehiclePool);
    }
    if (l.playerPool)
        readField(l.playerPool, off::CPlayerPool::m_localInfo_m_pObject, &l.localPlayer);
    findNewClasses(l);
    return l;
}

// GTA San Andreas 1.0 US addresses (the only GTA version SA-MP runs on).
namespace gta {
constexpr std::uintptr_t PlayerPed = 0xB7CD98;   // CWorld::Players[0].m_pPed
constexpr std::uintptr_t Money = 0xB7CE50;       // CWorld::Players[0].m_nMoney
constexpr std::uintptr_t ClockHours = 0xB70153;  // CClock::ms_nGameClockHours
constexpr std::uintptr_t ClockMinutes = 0xB70152;
constexpr std::uintptr_t Gravity = 0x863984;        // float
constexpr std::uintptr_t CurrArea = 0xB72914;       // CGame::currArea (interior)
constexpr std::uintptr_t MenuActive = 0xBA67A4;     // FrontEndMenuManager.m_bMenuActive
constexpr std::uintptr_t PlayerVehicle = 0xBA18FC;  // the vehicle the player is in
constexpr std::uintptr_t D3DDevice = 0xC97C28;      // RwD3D9GetCurrentD3DDevice() result
}  // namespace gta

template <typename T>
static T gtaRead(std::uintptr_t a) {
    return *reinterpret_cast<const T*>(a);
}

static void checkObjects(const Live& l) {
    guarded("singletons", [&] {
        const struct {
            const char* name;
            const Item* it;
            void* p;
        } s[] = {
            {"CChat", &off::CChat::Instance, l.chat},
            {"CInput", &off::CInput::Instance, l.input},
            {"CDialog", &off::CDialog::Instance, l.dialog},
            {"CGame", &off::CGame::Instance, l.game},
            {"CNetGame", &off::CNetGame::Instance, l.netGame},
        };
        for (const auto& x : s) {
            if (!have(*x.it))
                add(St::Skip, x.name, about(*x.it) + " not available");
            else
                expect(readable(x.p, 16), x.name, fmt("%s -> %p", about(*x.it).c_str(), x.p));
        }
    });
}

static void checkNetGame(const Live& l) {
    if (!l.netGame) return;
    guarded("CNetGame", [&] {
        const struct {
            const char* name;
            const Item* getter;
            const Item* member;
        } pools[] = {
            {"GetPlayerPool", &off::CNetGame::GetPlayerPool, &off::CNetGame_Pools::m_pPlayer},
            {"GetVehiclePool", &off::CNetGame::GetVehiclePool, &off::CNetGame_Pools::m_pVehicle},
            {"GetObjectPool", &off::CNetGame::GetObjectPool, &off::CNetGame_Pools::m_pObject},
            {"GetPickupPool", &off::CNetGame::GetPickupPool, &off::CNetGame_Pools::m_pPickup},
            {"GetMenuPool", &off::CNetGame::GetMenuPool, &off::CNetGame_Pools::m_pMenu},
            {"GetActorPool", &off::CNetGame::GetActorPool, &off::CNetGame_Pools::m_pActor},
        };
        for (const auto& p : pools) {
            auto f = fn<void*>(*p.getter);
            if (!f || !l.pools) {
                add(St::Skip, p.name, about(*p.getter) + " or m_pPools not available");
                continue;
            }
            getterVsMember(l.pools, p.name, f(l.netGame), *p.getter, *p.member);
        }
        // Every pool pointer must be a real object (also the ones without a getter).
        const Item* members[] = {
            &off::CNetGame_Pools::m_pPlayer,  &off::CNetGame_Pools::m_pVehicle,
            &off::CNetGame_Pools::m_pObject,  &off::CNetGame_Pools::m_pPickup,
            &off::CNetGame_Pools::m_pMenu,    &off::CNetGame_Pools::m_pActor,
            &off::CNetGame_Pools::m_pLabel,   &off::CNetGame_Pools::m_pGangZone,
            &off::CNetGame_Pools::m_pTextDraw};
        std::string bad;
        void* seen[9] = {};
        int distinct = 0, i = 0;
        for (const Item* m : members) {
            void* p = nullptr;
            if (!readField(l.pools, *m, &p)) continue;
            if (p && !readable(p, 16)) bad += fmt(" %s=%p", m->id, p);
            bool dup = false;
            for (int k = 0; k < i; ++k) dup |= (p && seen[k] == p);
            if (p && !dup) ++distinct;
            seen[i++] = p;
        }
        expect(bad.empty(), "pool pointers are objects", bad.empty() ? "all readable" : bad);
        expect(distinct == i || i == 0, "pool pointers are distinct",
               fmt("%d of %d distinct (two members at one offset would repeat)", distinct, i));

        if (auto f = fn<void*>(off::CNetGame::GetRakClient))
            getterVsMember(l.netGame, "GetRakClient", f(l.netGame), off::CNetGame::GetRakClient,
                           off::CNetGame::m_pRakClient);
        if (auto f = fn<int>(off::CNetGame::GetState))
            getterVsMember(l.netGame, "GetState", f(l.netGame), off::CNetGame::GetState,
                           off::CNetGame::m_nGameState);
        if (auto f = fn<BOOL>(off::CNetGame::LanMode))
            getterVsMember(l.netGame, "LanMode", f(l.netGame), off::CNetGame::LanMode,
                           off::CNetGame::m_bLanMode);

        // m_szHostAddress, m_nPort and m_szHostname are unverified in some builds: shown for
        // review (they should be the server you joined), not counted.
        std::string host, name;
        int port = 0;
        const auto ho = g_loose.offset(off::CNetGame::m_szHostAddress);
        const auto po = g_loose.offset(off::CNetGame::m_nPort);
        const auto no = g_loose.offset(off::CNetGame::m_szHostname);
        const char* base = static_cast<const char*>(l.netGame);
        if (ho) cstring(base + *ho, 257, &host);
        if (po && readable(base + *po, 4)) port = *reinterpret_cast<const int*>(base + *po);
        if (no) cstring(base + *no, 257, &name);
        add(St::Info, "COMPARE: server address and name",
            fmt("%s:%d \"%s\" (%s, %s, %s): should be the server you joined", host.c_str(), port,
                name.c_str(), about(off::CNetGame::m_szHostAddress).c_str(),
                about(off::CNetGame::m_nPort).c_str(), about(off::CNetGame::m_szHostname).c_str()));
    });
}

static void checkSettings(const Live& l) {
    if (!l.settings) return;
    guarded("CNetGame.Settings", [&] {
        float grav = 0;
        if (readField(l.settings, off::CNetGame_Settings::m_fGravity, &grav)) {
            const float g = gtaRead<float>(gta::Gravity);
            expect(std::fabs(grav - g) < 1e-6f, "m_fGravity = GTA gravity",
                   fmt("settings %.6f, GTA %.6f", grav, g));
        }
        float dist = 0;
        if (readField(l.settings, off::CNetGame_Settings::m_fNameTagsDrawDist, &dist))
            expect(dist > 0 && dist < 10000, "m_fNameTagsDrawDist plausible", fmt("%.1f", dist));
        unsigned char h = 0, m = 0;
        if (readField(l.settings, off::CNetGame_Settings::m_nWorldTimeHour, &h) &&
            readField(l.settings, off::CNetGame_Settings::m_nWorldTimeMinute, &m))
            expect(h < 24 && m < 60, "world time plausible", fmt("%02u:%02u", h, m));
    });
}

static void checkPlayers(Live& l) {
    if (!l.playerPool) return;
    void* pp = l.playerPool;
    guarded("CPlayerPool (local)", [&] {
        if (auto f = fn<void*>(off::CPlayerPool::GetLocalPlayer))
            getterVsMember(pp, "GetLocalPlayer", f(pp), off::CPlayerPool::GetLocalPlayer,
                           off::CPlayerPool::m_localInfo_m_pObject);
        if (auto f = fn<int>(off::CPlayerPool::GetLocalPlayerScore))
            getterVsMember(pp, "GetLocalPlayerScore", f(pp), off::CPlayerPool::GetLocalPlayerScore,
                           off::CPlayerPool::m_localInfo_m_nScore);
        if (auto f = fn<int>(off::CPlayerPool::GetLocalPlayerPing))
            getterVsMember(pp, "GetLocalPlayerPing", f(pp), off::CPlayerPool::GetLocalPlayerPing,
                           off::CPlayerPool::m_localInfo_m_nPing);
        unsigned short id = 0xFFFF;
        if (readField(pp, off::CPlayerPool::m_localInfo_m_nId, &id))
            expect(id < 1004, "local player id", fmt("%u (m_localInfo.m_nId)", id));
        if (auto f = fn<const char*>(off::CPlayerPool::GetLocalPlayerName)) {
            const char* name = f(pp);
            std::string s;
            const bool ok = cstring(name, 25, &s) && s.size() >= 3;
            // m_szName is a std::string: the text is inside it (short names) or it holds a
            // pointer to the text.
            auto* str = fieldOf<const unsigned char>(pp, off::CPlayerPool::m_localInfo_m_szName);
            bool inside = false;
            if (str && readable(str, 32)) {
                const auto a = reinterpret_cast<std::uintptr_t>(name);
                const auto b = reinterpret_cast<std::uintptr_t>(str);
                inside = a >= b && a < b + 32;
                for (int k = 0; k + 4 <= 32 && !inside; k += 4)
                    inside = *reinterpret_cast<const std::uintptr_t*>(str + k) == a;
            }
            expect(ok && inside, "GetLocalPlayerName",
                   fmt("\"%s\": must be your nickname; %s m_localInfo.m_szName", s.c_str(),
                       inside ? "stored in" : "NOT found in"));
        }
    });

    guarded("CPlayerPool (remote)", [&] {
        auto isConnected = fn<BOOL, unsigned short>(off::CPlayerPool::IsConnected);
        auto getAt = fn<void*, unsigned short>(off::CPlayerPool::GetAt);
        auto getPlayer = fn<void*, unsigned short>(off::CPlayerPool::GetPlayer);
        auto getName = fn<const char*, unsigned short>(off::CPlayerPool::GetName);
        auto getScore = fn<int, unsigned short>(off::CPlayerPool::GetScore);
        auto getPing = fn<int, unsigned short>(off::CPlayerPool::GetPing);
        auto isNpc = fn<BOOL, unsigned short>(off::CPlayerPool::IsNPC);
        auto* notEmpty = fieldOf<const BOOL>(pp, off::CPlayerPool::m_bNotEmpty);
        auto* objects = fieldOf<void* const>(pp, off::CPlayerPool::m_pObject);
        int connected = 0, mismatchConn = 0, mismatchAt = 0, badId = 0, badName = 0, largest = -1;
        std::string table, firstBad;
        for (unsigned short id = 0; id < 1004; ++id) {
            const BOOL ne = notEmpty ? notEmpty[id] : -1;
            if (isConnected && notEmpty && (isConnected(pp, id) != 0) != (ne != 0)) {
                if (!mismatchConn++) firstBad = fmt("id %u", id);
            }
            if (getAt && objects && getAt(pp, id) != objects[id]) mismatchAt++;
            if (!(notEmpty ? ne : (isConnected && isConnected(pp, id)))) continue;
            ++connected;
            largest = id;
            void* rp = getPlayer ? getPlayer(pp, id) : nullptr;
            unsigned short rid = 0xFFFF;
            if (rp && readField(rp, off::CRemotePlayer::m_nId, &rid) && rid != id) ++badId;
            if (rp && !l.remote) {
                l.remote = rp;
                l.remoteId = id;
            }
            std::string name;
            if (getName && !cstring(getName(pp, id), 25, &name)) ++badName;
            if (connected <= 40)
                table += fmt("\n        %4u  %-24s score %6d  ping %4d  npc %d", id, name.c_str(),
                             getScore ? getScore(pp, id) : -1, getPing ? getPing(pp, id) : -1,
                             isNpc ? isNpc(pp, id) : -1);
        }
        if (isConnected && notEmpty)
            expect(mismatchConn == 0, "IsConnected(id) = m_bNotEmpty[id]",
                   fmt("%d mismatches of 1004%s%s", mismatchConn,
                       firstBad.empty() ? "" : ", first ", firstBad.c_str()));
        if (getAt && objects)
            expect(mismatchAt == 0, "GetAt(id) = m_pObject[id]",
                   fmt("%d mismatches of 1004", mismatchAt));
        if (connected == 0) {
            add(St::Skip, "remote players", "no other players on the server");
            return;
        }
        int largestId = -1;
        if (readField(pp, off::CPlayerPool::m_nLargestId, &largestId))
            expect(largestId >= largest, "m_nLargestId covers every player",
                   fmt("m_nLargestId %d, highest connected id %d", largestId, largest));
        if (getPlayer)
            expect(badId == 0, "CRemotePlayer::m_nId = its slot",
                   fmt("%d of %d remote players disagree", badId, connected));
        if (getName)
            expect(badName == 0, "GetName(id) is a nickname",
                   fmt("%d of %d unreadable", badName, connected));
        add(St::Info, "COMPARE WITH THE TAB SCOREBOARD",
            fmt("score, ping and NPC flag per player (GetScore, GetPing and IsNPC read fields "
                "that move in every build; only this can confirm them):%s",
                table.c_str()));
    });

    if (l.remote) {
        guarded("CRemotePlayer", [&] {
            void* rp = l.remote;
            auto argb = fn<unsigned long>(off::CRemotePlayer::GetColorAsARGB);
            auto rgba = fn<unsigned long>(off::CRemotePlayer::GetColorAsRGBA);
            if (argb && rgba) {
                const unsigned long a = argb(rp), r = rgba(rp);
                expect(a == ((r >> 8) | 0xFF000000u), "GetColorAsARGB = opaque GetColorAsRGBA",
                       fmt("ARGB 0x%08lX, RGBA 0x%08lX", a, r));
            }
            add(St::Info, "checked through player", fmt("id %d", l.remoteId));
        });
    }
}

static void checkLocalPlayer(const Live& l) {
    guarded("CLocalPlayer and peds", [&] {
        void* lp = l.localPlayer;
        if (!lp) {
            add(St::Skip, "local player", "not created yet");
            return;
        }
        void* ped = nullptr;
        readField(lp, off::CLocalPlayer::m_pPed, &ped);
        if (auto f = fn<void*>(off::CLocalPlayer::GetPed))
            getterVsMember(lp, "CLocalPlayer::GetPed", f(lp), off::CLocalPlayer::GetPed,
                           off::CLocalPlayer::m_pPed);
        if (l.game) {
            void* gamePed = nullptr;
            readField(l.game, off::CGame::m_pPlayerPed, &gamePed);
            // GetPlayerPed creates the ped when there is none: only call it when there is one.
            if (auto f = fn<void*>(off::CGame::GetPlayerPed); f && gamePed)
                getterVsMember(l.game, "CGame::GetPlayerPed", f(l.game), off::CGame::GetPlayerPed,
                               off::CGame::m_pPlayerPed);
            if (gamePed && ped)
                expect(gamePed == ped, "same ped via CGame and CLocalPlayer",
                       fmt("CGame::m_pPlayerPed %p, CLocalPlayer::m_pPed %p", gamePed, ped));
        }
        // SA-MP's CPed wraps GTA's ped: the wrapper must hold GTA's own player ped pointer.
        void* gtaPed = gtaRead<void*>(gta::PlayerPed);
        if (ped && gtaPed && readable(ped, 0x200)) {
            bool found = false;
            for (int k = 0; k < 0x200 && !found; k += 4)
                found = *reinterpret_cast<void* const*>(static_cast<char*>(ped) + k) == gtaPed;
            expect(found, "SA-MP ped wraps GTA's player ped",
                   fmt("GTA ped %p %s in the first 0x200 bytes of %p", gtaPed,
                       found ? "found" : "NOT found", ped));
        } else {
            add(St::Skip, "SA-MP ped wraps GTA's player ped", "not spawned yet");
        }
        auto argb = fn<unsigned long>(off::CLocalPlayer::GetColorAsARGB);
        auto rgba = fn<unsigned long>(off::CLocalPlayer::GetColorAsRGBA);
        if (argb && rgba) {
            const unsigned long a = argb(lp), r = rgba(lp);
            expect(a == ((r >> 8) | 0xFF000000u), "GetColorAsARGB = opaque GetColorAsRGBA",
                   fmt("ARGB 0x%08lX, RGBA 0x%08lX", a, r));
        }
        // GetOnfootSendRate / GetIncarSendRate return their global plus the same adjustment
        // (or a fixed 15 in some server modes), so getter - global must be equal for both.
        auto onfoot = fn<int>(off::CLocalPlayer::GetOnfootSendRate);
        auto incar = fn<int>(off::CLocalPlayer::GetIncarSendRate);
        int* gOnfoot = g_samp.global<int>(off::CLocalPlayer::OnfootSendrate);
        int* gIncar = g_samp.global<int>(off::CLocalPlayer::IncarSendrate);
        if (onfoot && incar && gOnfoot && gIncar) {
            const int a = onfoot(lp), b = incar(lp);
            const std::string d =
                fmt("GetOnfootSendRate %d, OnfootSendrate %d; GetIncarSendRate "
                    "%d, IncarSendrate %d",
                    a, *gOnfoot, b, *gIncar);
            if (a == 15 && b == 15)
                add(St::Skip, "send rates", d + " (fixed rate: nothing to compare)");
            else
                expect(a - *gOnfoot == b - *gIncar, "send-rate getters read their globals", d);
            if (*gOnfoot == *gIncar)
                add(St::Info, "send rates are equal",
                    "a swap of OnfootSendrate and IncarSendrate would not show on this server");
        } else {
            add(St::Skip, "send rates", "not available");
        }
    });
}

static void checkGame(const Live& l) {
    if (!l.game) return;
    guarded("CGame vs GTA", [&] {
        void* g = l.game;
        if (auto f = fn<void*>(off::CGame::GetCamera))
            getterVsMember(g, "GetCamera", f(g), off::CGame::GetCamera, off::CGame::m_pCamera);
        if (auto f = fn<void*>(off::CGame::GetAudio))
            getterVsMember(g, "GetAudio", f(g), off::CGame::GetAudio, off::CGame::m_pAudio);
        if (auto f = fn<HWND>(off::CGame::GetWindowHandle)) {
            HWND w = f(g);
            DWORD pid = 0;
            if (::IsWindow(w)) ::GetWindowThreadProcessId(w, &pid);
            expect(pid == ::GetCurrentProcessId(), "GetWindowHandle is the game window",
                   fmt("%p, %s", static_cast<void*>(w),
                       pid ? "a window of this process" : "not a window of this process"));
        }
        if (auto f = fn<int>(off::CGame::GetPlayerMoney)) {
            const int got = f(g), want = gtaRead<int>(gta::Money);
            expect(got == want, "GetPlayerMoney = GTA money", fmt("%d vs %d", got, want));
        }
        if (auto f = fn<void, char*, char*>(off::CGame::GetWorldTime)) {
            char h = -1, m = -1;
            f(g, &h, &m);
            const char gh = gtaRead<char>(gta::ClockHours), gm = gtaRead<char>(gta::ClockMinutes);
            // The clock may tick between the two reads.
            const bool ok = h == gh && (m == gm || (m + 1) % 60 == gm);
            expect(ok, "GetWorldTime = GTA clock", fmt("%02d:%02d vs %02d:%02d", h, m, gh, gm));
        }
        if (auto f = fn<char>(off::CGame::GetCurrentInterior)) {
            const int got = f(g), want = gtaRead<int>(gta::CurrArea);
            add(got == want ? St::Pass : St::Warn, "GetCurrentInterior = GTA interior",
                fmt("%d vs %d", got, want));
        }
        if (auto f = fn<int>(off::CGame::IsMenuVisible)) {
            const int got = f(g) != 0, want = gtaRead<int>(gta::MenuActive) != 0;
            expect(got == want, "IsMenuVisible = GTA menu flag", fmt("%d vs %d", got, want));
        }
        if (auto f = fn<const char*, int>(off::CGame::GetWeaponName)) {
            std::string fist, deagle;
            const bool ok = cstring(f(g, 0), 64, &fist) && cstring(f(g, 24), 64, &deagle);
            expect(ok && !deagle.empty(), "GetWeaponName",
                   fmt("0 -> \"%s\", 24 -> \"%s\" (should be fist and Desert Eagle)", fist.c_str(),
                       deagle.c_str()));
        }
        // GetDevice asks RenderWare for GTA's current device (RwD3D9GetCurrentD3DDevice);
        // the SA-MP classes keep the device they were created with. Those differ when a mod
        // wraps the device after SA-MP starts, so each is compared with its own source.
        if (auto f = fn<void*>(off::CGame::GetDevice)) {
            void* dev = f(g);
            void* rw = gtaRead<void*>(gta::D3DDevice);
            expect(dev == rw, "GetDevice = GTA's current D3D device",
                   fmt("%p vs %p at 0x%X", dev, rw, static_cast<unsigned>(gta::D3DDevice)));
        }
        const struct {
            const char* name;
            void* obj;
            const Item* m;
        } users[] = {
            {"CChat::m_pDevice", l.chat, &off::CChat::m_pDevice},
            {"CInput::m_pDevice", l.input, &off::CInput::m_pDevice},
            {"CDialog::m_pDevice", l.dialog, &off::CDialog::m_pDevice},
        };
        void* first = nullptr;
        std::string seen;
        bool same = true;
        int n = 0;
        for (const auto& u : users) {
            void* d = nullptr;
            if (!u.obj || !readField(u.obj, *u.m, &d)) continue;
            same &= n == 0 || d == first;
            if (n++ == 0) first = d;
            seen += fmt(" %s=%p", u.name, d);
        }
        if (n >= 2) {
            const bool isDevice = readable(first, 4) && readable(*static_cast<void**>(first), 4);
            expect(same && isDevice, "chat, input and dialog share one D3D device", seen);
            void* rw = gtaRead<void*>(gta::D3DDevice);
            if (first != rw)
                add(St::Info, "a mod wraps the D3D device",
                    fmt("SA-MP's classes hold %p, GTA now uses %p (an overlay or graphics mod)",
                        first, rw));
        }
    });
}

static void checkVehicles(const Live& l) {
    if (!l.vehiclePool) return;
    guarded("CVehiclePool", [&] {
        void* vp = l.vehiclePool;
        auto get = fn<void*, unsigned short>(off::CVehiclePool::Get);
        auto exists = fn<BOOL, unsigned short>(off::CVehiclePool::DoesExist);
        auto* notEmpty = fieldOf<const BOOL>(vp, off::CVehiclePool::m_bNotEmpty);
        auto* objects = fieldOf<void* const>(vp, off::CVehiclePool::m_pObject);
        int n = 0, badGet = 0, badExists = 0;
        for (unsigned short id = 0; id < 2000; ++id) {
            // Get returns the vehicle only for occupied slots.
            void* want = notEmpty && !notEmpty[id] ? nullptr : (objects ? objects[id] : nullptr);
            if (get && objects && notEmpty && get(vp, id) != want) ++badGet;
            if (exists && notEmpty && (exists(vp, id) != 0) != (notEmpty[id] != 0)) ++badExists;
            if (notEmpty && notEmpty[id]) ++n;
        }
        if (get && objects)
            expect(badGet == 0, "Get(id) = m_pObject[id] for occupied slots",
                   fmt("%d mismatches of 2000", badGet));
        if (exists && notEmpty)
            expect(badExists == 0, "DoesExist(id) = m_bNotEmpty[id]",
                   fmt("%d mismatches of 2000", badExists));
        if (n == 0)
            add(St::Skip, "vehicles", "no vehicles streamed in: the checks above are weak");
        else
            add(St::Info, "vehicles in the pool", fmt("%d", n));
    });
}

static void checkDialog(const Live& l) {
    if (!l.dialog) return;
    guarded("CDialog", [&] {
        BOOL active = -1;
        if (readField(l.dialog, off::CDialog::m_bIsActive, &active))
            expect(active == 0 || active == 1, "m_bIsActive is a BOOL", fmt("%d", active));
    });
}

// Chat: a message we post must appear in the newest entry, where the map says entries are.
static unsigned g_nonce = 0;
using AddMessageFn = void(__thiscall*)(void*, unsigned long, const char*);

static void checkChat(const Live& l) {
    if (!l.chat) return;
    guarded("CChat", [&] {
        void* c = l.chat;
        if (auto f = fn<int>(off::CChat::GetMode))
            getterVsMember(c, "GetMode", f(c), off::CChat::GetMode, off::CChat::m_nMode);
        auto add_ = g_samp.function<AddMessageFn>(off::CChat::AddMessage);
        auto* entries = fieldOf<char>(c, off::CChat::m_entry);
        const auto size = g_samp.size(off::CChat_ChatEntry::Size);
        const auto text = g_samp.offset(off::CChat_ChatEntry::m_szText);
        if (!add_ || !entries || !size || !text) {
            add(St::Skip, "AddMessage lands in m_entry", "an item is not available");
            return;
        }
        const std::string msg = fmt("sampcompat-test %u: chat check", ++g_nonce);
        add_(c, 0xFF88CCFFu, msg.c_str());
        int at = -1;
        for (int i = 99; i >= 0 && at < 0; --i)
            if (std::strstr(entries + i * *size + *text, msg.c_str())) at = i;
        expect(at >= 0, "AddMessage lands in m_entry",
               at < 0 ? std::string("message not found in any entry: AddMessage, m_entry, "
                                    "ChatEntry::Size or ChatEntry::m_szText is wrong")
                      : fmt("found in entry %d", at));
        if (at >= 0)
            add(at == 99 ? St::Pass : St::Warn, "newest entry is m_entry[99]",
                fmt("entry %d (entries are ChatEntry::Size = 0x%X bytes apart)", at, *size));
    });
}

// -------------------------------------------------------- sanity pass over every member

struct Owner {
    const char* prefix;  // "CChat::" or "CChat.ChatEntry::"
    const void* obj;
    const Item* size;
};

/// Reads one member at `p` and judges whether its value is plausible for its type.
static St judge(const Item& it, const unsigned char* p, std::string* what) {
    const std::string t = it.decl;
    if (!readable(p, 1)) {
        *what = "unreadable";
        return St::Fail;
    }
    // Narrow types are read at their own width.
    if (t == "char" || t == "unsigned char" || t == "NUMBER" || t == "bool") {
        *what = fmt("%s = %u", t.c_str(), p[0]);
        return t == "bool" ? (p[0] <= 1 ? St::Pass : St::Warn) : St::Info;
    }
    if (t == "short" || t == "unsigned short" || t == "ID") {
        const unsigned v = *reinterpret_cast<const unsigned short*>(p);
        *what = fmt("%s = %u%s", t.c_str(), v, v == 0xFFFF ? " (none)" : "");
        return St::Info;
    }
    if (!readable(p, 4)) {
        *what = "unreadable";
        return St::Fail;
    }
    const unsigned v = *reinterpret_cast<const unsigned*>(p);
    if (t.find('[') != std::string::npos) {
        // Padding is no text; of an array of strings the first is read, at its own length.
        const bool padding = std::strstr(it.id, "::pad_") != nullptr;
        if (t.rfind("char[", 0) == 0 && !padding) {
            std::string s;
            const bool ok =
                cstring(reinterpret_cast<const char*>(p),
                        static_cast<std::size_t>(std::atoi(t.c_str() + t.rfind('[') + 1)), &s);
            *what = ok ? fmt("\"%s\"", s.substr(0, 60).c_str()) : "not a terminated string";
            return ok ? St::Pass : St::Warn;
        }
        *what = fmt("array, first dword 0x%08X", v);
        return St::Info;
    }
    if (!t.empty() && t.back() == '*') {
        const void* q = *reinterpret_cast<void* const*>(p);
        const bool ok = q == nullptr || readable(q, 4);
        *what = fmt("%p%s", q, ok ? "" : " points to unreadable memory");
        return ok ? St::Pass : St::Fail;
    }
    if (t == "BOOL") {
        *what = fmt("%u", v);
        return v <= 1 ? St::Pass : St::Warn;
    }
    if (t == "float") {
        const float f = *reinterpret_cast<const float*>(p);
        *what = fmt("%g", f);
        return std::isfinite(f) && std::fabs(f) < 1e7f ? St::Pass : St::Warn;
    }
    if (t == "CVector") {
        const float* f = reinterpret_cast<const float*>(p);
        const bool ok = readable(p, 12) && std::isfinite(f[0]) && std::isfinite(f[1]) &&
                        std::isfinite(f[2]) && std::fabs(f[0]) < 1e6f && std::fabs(f[1]) < 1e6f &&
                        std::fabs(f[2]) < 1e6f;
        *what = fmt("(%.2f, %.2f, %.2f)", f[0], f[1], f[2]);
        return ok ? St::Pass : St::Warn;
    }
    if (t == "TICK") {
        // A GetTickCount() timestamp: zero or within the last week.
        const DWORD now = ::GetTickCount();
        *what = fmt("%u (now %lu)", v, now);
        return v == 0 || (v <= now + 1000 && now - v < 7u * 86400u * 1000u) ? St::Pass : St::Warn;
    }
    *what = fmt("%s = %d (0x%X)", t.c_str(), static_cast<int>(v), v);
    return St::Info;
}

// The classes with one global instance; most of them keep the Direct3D device.
struct Singleton {
    const char* prefix;
    const Item *instance, *size, *device;
};
static const Singleton kSingletons[] = {
    {"CScoreboard::", &off::CScoreboard::Instance, &off::CScoreboard::Size,
     &off::CScoreboard::m_pDevice},
    {"CDeathWindow::", &off::CDeathWindow::Instance, &off::CDeathWindow::Size,
     &off::CDeathWindow::m_pDevice},
    {"CSpawnScreen::", &off::CSpawnScreen::Instance, &off::CSpawnScreen::Size,
     &off::CSpawnScreen::m_pDevice},
    {"CHelpDialog::", &off::CHelpDialog::Instance, &off::CHelpDialog::Size,
     &off::CHelpDialog::m_pDevice},
    {"CPlayerTags::", &off::CPlayerTags::Instance, &off::CPlayerTags::Size,
     &off::CPlayerTags::m_pDevice},
    {"CLabel::", &off::CLabel::Instance, &off::CLabel::Size, &off::CLabel::m_pDevice},
    {"CNetStats::", &off::CNetStats::Instance, &off::CNetStats::Size, &off::CNetStats::m_pDevice},
    {"CFonts::", &off::CFonts::Instance, &off::CFonts::Size, &off::CFonts::m_pDevice},
    {"CConfig::", &off::CConfig::Instance, &off::CConfig::Size, nullptr},
};

static std::vector<Owner> buildOwners(const Live& l) {
    std::vector<Owner> owners = {
        {"CChat::", l.chat, &off::CChat::Size},
        {"CInput::", l.input, &off::CInput::Size},
        {"CDialog::", l.dialog, &off::CDialog::Size},
        {"CGame::", l.game, &off::CGame::Size},
        {"CNetGame::", l.netGame, &off::CNetGame::Size},
        {"CNetGame.Pools::", l.pools, &off::CNetGame_Pools::Size},
        {"CNetGame.Settings::", l.settings, &off::CNetGame_Settings::Size},
        {"CPlayerPool::", l.playerPool, &off::CPlayerPool::Size},
        {"CLocalPlayer::", l.localPlayer, &off::CLocalPlayer::Size},
        {"CVehiclePool::", l.vehiclePool, &off::CVehiclePool::Size},
        {"CRemotePlayer::", l.remote, &off::CRemotePlayer::Size},
    };
    if (auto* e = fieldOf<const char>(l.chat, off::CChat::m_entry))
        if (auto s = g_samp.size(off::CChat_ChatEntry::Size))
            owners.push_back({"CChat.ChatEntry::", e + 99 * *s, &off::CChat_ChatEntry::Size});
    if (auto* t = fieldOf<const char>(l.localPlayer, off::CLocalPlayer::m_cameraTarget))
        owners.push_back({"CLocalPlayer.CameraTarget::", t, &off::CLocalPlayer_CameraTarget::Size});
    if (auto* s = fieldOf<const char>(l.localPlayer, off::CLocalPlayer::m_spawnInfo))
        owners.push_back({"CLocalPlayer.SpawnInfo::", s, &off::CLocalPlayer_SpawnInfo::Size});
    for (const auto& s : kSingletons)
        if (void* p = g_loose.instance<void>(*s.instance)) owners.push_back({s.prefix, p, s.size});
    if (const auto v = g_loose.value(off::Settings::Constructor))
        owners.push_back({"Settings::", reinterpret_cast<const void*>(g_samp.base() + *v),
                          &off::Settings::Size});
    const Owner more[] = {
        {"CObjectPool::", l.objectPool, &off::CObjectPool::Size},
        {"CPickupPool::", l.pickupPool, &off::CPickupPool::Size},
        {"CLabelPool::", l.labelPool, &off::CLabelPool::Size},
        {"CGangZonePool::", l.zonePool, &off::CGangZonePool::Size},
        {"CTextDrawPool::", l.textDrawPool, &off::CTextDrawPool::Size},
        {"CMenuPool::", l.menuPool, &off::CMenuPool::Size},
        {"CActorPool::", l.actorPool, &off::CActorPool::Size},
        {"CObject::", l.object, &off::CObject::Size},
        {"CEntity::", l.object, &off::CEntity::Size},
        {"CTextDraw::", l.textDraw, &off::CTextDraw::Size},
        {"CTextDraw.Data::", fieldPtr(l.textDraw, off::CTextDraw::m_data),
         &off::CTextDraw_Data::Size},
        {"CMenu::", l.menu, &off::CMenu::Size},
        {"CActor::", l.actor, &off::CActor::Size},
        {"CPed::", l.ped, &off::CPed::Size},
        {"CVehicle::", l.vehicle, &off::CVehicle::Size},
        {"CPlayerInfo::", l.npcInfo, &off::CPlayerInfo::Size},
        {"CCamera::", l.camera, &off::CCamera::Size},
        {"CAudio::", l.audio, &off::CAudio::Size},
    };
    for (const Owner& o : more)
        if (o.obj) owners.push_back(o);
    return owners;
}

/// The live object a member id belongs to, e.g. "CGame::m_checkpoint.m_size" -> CGame.
static const Owner* ownerOf(const std::vector<Owner>& owners, const Item& it) {
    const Owner* o = nullptr;
    for (const auto& ow : owners)
        if (std::strncmp(it.id, ow.prefix, std::strlen(ow.prefix)) == 0 &&
            !std::strchr(it.id + std::strlen(ow.prefix), ':'))
            o = &ow;
    return o;
}

static void sanityPass(const Live& l) {
    const std::vector<Owner> owners = buildOwners(l);
    auto ownerOf = [&](const Item& it) { return ::ownerOf(owners, it); };
    // "CGame::m_checkpoint.m_size" is unused while "CGame::m_checkpoint.m_bEnabled" is 0.
    auto groupDisabled = [&](const Item& it, const Owner& o) {
        const char* dot = std::strrchr(it.id, '.');
        if (!dot || dot < std::strstr(it.id, "::")) return false;
        const std::string group(it.id, dot - it.id);
        for (const Item* f : sampcompat::kItems) {
            const std::string id = f->id;
            if (id != group + ".m_bEnabled" && id != group + ".m_bIsActive") continue;
            int on = 1;
            if (const auto off_ = g_samp.offset(*f))
                on = *(static_cast<const unsigned char*>(o.obj) + *off_);
            return on == 0;
        }
        return false;
    };

    guarded("members (sanity)", [&] {
        int pass = 0, warn = 0, fail = 0, skip = 0;
        for (const Item* it : sampcompat::kItems) {
            if (it->kind != Kind::Member) continue;
            const Owner* o = ownerOf(*it);
            const auto offs = g_samp.offset(*it);
            if (!o || !o->obj || !offs) {
                ++skip;
                continue;
            }
            const auto size = g_samp.size(*o->size);
            if (size && *offs >= *size) {
                add(St::Fail, it->id, fmt("offset 0x%X is past sizeof 0x%X", *offs, *size));
                ++fail;
                continue;
            }
            std::string what;
            St st = judge(*it, static_cast<const unsigned char*>(o->obj) + *offs, &what);
            if (st == St::Warn && groupDisabled(*it, *o)) {
                st = St::Info;
                what += " (its group is disabled: the contents are unused)";
            }
            if (st == St::Pass)
                ++pass;
            else if (st == St::Warn)
                ++warn;
            else if (st == St::Fail)
                ++fail;
            add(st, it->id, what);
        }
        g_group = "members (summary)";
        add(fail ? St::Fail : (warn ? St::Warn : St::Pass), "sanity of every member",
            fmt("%d plausible, %d implausible (WARN), %d bad (FAIL), %d not checked (object "
                "not live or member not usable)",
                pass, warn, fail, skip));
    });

    // Members the map has only as unverified: their live values, for review. A name, a
    // timestamp or a pointer that looks right here is evidence for promoting them.
    guarded("unverified members (review)", [&] {
        for (const Item* it : sampcompat::kItems) {
            if (it->kind != Kind::Member || have(*it)) continue;
            const Owner* o = ownerOf(*it);
            const auto offs = g_loose.offset(*it);
            if (!o || !o->obj || !offs) continue;
            std::string what;
            const St st = judge(*it, static_cast<const unsigned char*>(o->obj) + *offs, &what);
            add(St::Info, it->id,
                fmt("%s%s [%s]", st == St::Pass ? "plausible: " : "", what.c_str(),
                    about(*it).c_str()));
        }
    });
}

// ------------------------------------------------------- known values (test server)

/// A checked value of an item: PASS/FAIL when the map offers it at the default policy; for an
/// item the map has only as unverified, INFO when it matches (evidence for promoting it) and
/// WARN when it does not (the library does not use it, so it is not a FAIL of the map).
// Every known-value check of a map item, for the results file that `sampmap ingame promote`
// reads: the item, the value (RVA or offset) the map gave when it was tested, what was read and
// what was expected.
struct Evidence {
    std::string id;
    std::uint32_t value;
    bool ok;
    std::string got, want;
};
static std::vector<Evidence> g_evidence;

static void record(const Item& it, bool ok, const std::string& got, const std::string& want) {
    if (const auto v = g_loose.value(it)) g_evidence.push_back({it.id, *v, ok, got, want});
}

static void verdict(const Item& it, bool ok, const std::string& detail) {
    if (have(it))
        expect(ok, it.id, detail);
    else
        add(ok ? St::Info : St::Warn, it.id,
            detail + (ok ? " [unverified in the map: this confirms it]"
                         : " [unverified in the map: this contradicts it]"));
}

static bool parseList(const std::string& s, std::vector<double>* out) {
    const char* p = s.c_str();
    char* end = nullptr;
    out->clear();
    while (*p) {
        out->push_back(std::strtod(p, &end));
        if (end == p) return false;
        p = end;
        while (*p == ',' || *p == ' ') ++p;
    }
    return !out->empty();
}

static std::string unquote(const std::string& v) {
    return v.size() >= 2 && v.front() == '"' && v.back() == '"' ? v.substr(1, v.size() - 2) : v;
}

/// Compares the value of type `decl` at `p` with the expected text `want`.
static bool compareValue(const std::string& decl, const unsigned char* p, const std::string& want,
                         std::string* got) {
    if (decl.rfind("char[", 0) == 0 || decl == "char*") {
        const char* str = decl == "char*" ? *reinterpret_cast<const char* const*>(p)
                                          : reinterpret_cast<const char*>(p);
        std::string s;
        if (!cstring(str, 4096, &s)) {
            *got = "not a string";
            return false;
        }
        *got = "\"" + s + "\"";
        return s == unquote(want);
    }
    std::vector<double> w;
    if (!parseList(want, &w)) {
        *got = "bad expectation";
        return false;
    }
    if (decl == "float" || decl == "CVector" || decl.rfind("float[", 0) == 0) {
        const float* f = reinterpret_cast<const float*>(p);
        bool ok = true;
        *got = "";
        for (std::size_t i = 0; i < w.size(); ++i) {
            *got += fmt("%s%g", i ? ", " : "", f[i]);
            ok &= std::fabs(f[i] - w[i]) <= 1e-3 * std::fmax(1.0, std::fabs(w[i]));
        }
        return ok;
    }
    std::size_t width = 4;
    if (decl == "bool" || decl == "char" || decl == "unsigned char" || decl == "NUMBER")
        width = 1;
    else if (decl == "ID" || decl == "short" || decl == "unsigned short")
        width = 2;
    bool ok = true;
    *got = "";
    for (std::size_t i = 0; i < w.size(); ++i) {
        const unsigned char* q = p + i * width;
        long long v = width == 1   ? q[0]
                      : width == 2 ? *reinterpret_cast<const unsigned short*>(q)
                                   : *reinterpret_cast<const int*>(q);
        *got += fmt("%s%lld", i ? ", " : "", v);
        const long long want_ = static_cast<long long>(w[i]);
        ok &=
            v == want_ || (width == 4 && static_cast<unsigned>(v) == static_cast<unsigned>(want_));
    }
    return ok;
}

static const Item* itemById(const std::string& id) {
    for (const Item* it : sampcompat::kItems)
        if (id == it->id) return it;
    return nullptr;
}

static int findPlayer(void* pp, const std::string& name) {
    auto getName = fn<const char*, unsigned short>(off::CPlayerPool::GetName);
    auto isConnected = fn<BOOL, unsigned short>(off::CPlayerPool::IsConnected);
    if (!pp || !getName || !isConnected) return -1;
    for (unsigned short id = 0; id < 1004; ++id) {
        std::string n;
        if (isConnected(pp, id) && cstring(getName(pp, id), 25, &n) && n == name) return id;
    }
    return -1;
}

static void checkKnownValues(const Live& l) {
    if (g_cfg.empty()) return;
    const std::vector<Owner> owners = buildOwners(l);
    guarded("known values (test server)", [&] {
        for (const auto& [key, want] : g_cfg) {
            const bool member = key.rfind("member:", 0) == 0, global = key.rfind("global:", 0) == 0;
            if (!member && !global) continue;
            const Item* it = itemById(key.substr(7));
            if (!it) {
                add(St::Fail, key, "no such item in the map (fix run_ingame.py)");
                continue;
            }
            const auto v = g_loose.value(*it);
            if (!v) {
                add(St::Skip, it->id, "not mapped in this build");
                continue;
            }
            const unsigned char* p = nullptr;
            if (global) {
                p = reinterpret_cast<const unsigned char*>(g_samp.base() + *v);
            } else {
                const Owner* o = ownerOf(owners, *it);
                if (!o || !o->obj) {
                    add(St::Skip, it->id, "its object is not live");
                    continue;
                }
                p = static_cast<const unsigned char*>(o->obj) + *v;
            }
            std::string got;
            const bool ok = compareValue(it->decl, p, want, &got);
            record(*it, ok, got, want);
            verdict(*it, ok, fmt("%s, expected %s", got.c_str(), want.c_str()));
        }

        void* pp = l.playerPool;
        // A getter's result against the value the server set: evidence for the getter.
        auto getter = [](const Item& it, bool ok, const std::string& got, const std::string& want) {
            record(it, ok, got, want);
            verdict(it, ok, fmt("%s, expected %s", got.c_str(), want.c_str()));
        };
        auto num = [](const std::string& s) { return std::strtoul(s.c_str(), nullptr, 0); };
        if (const auto* name = cfg("local.name"))
            if (auto f = fn<const char*>(off::CPlayerPool::GetLocalPlayerName)) {
                std::string got;
                cstring(f(pp), 25, &got);
                getter(off::CPlayerPool::GetLocalPlayerName, got == *name, "\"" + got + "\"",
                       "\"" + *name + "\"");
            }
        if (const auto* score = cfg("local.score"))
            if (auto f = fn<int>(off::CPlayerPool::GetLocalPlayerScore))
                getter(off::CPlayerPool::GetLocalPlayerScore,
                       f(pp) == static_cast<int>(num(*score)), fmt("%d", f(pp)), *score);
        if (const auto* rgba = cfg("local.rgba"))
            if (auto f = fn<unsigned long>(off::CLocalPlayer::GetColorAsRGBA); f && l.localPlayer)
                getter(off::CLocalPlayer::GetColorAsRGBA, f(l.localPlayer) == num(*rgba),
                       fmt("0x%08lX", f(l.localPlayer)), *rgba);
        if (const auto* money = cfg("local.money"))
            if (auto f = fn<int>(off::CGame::GetPlayerMoney); f && l.game)
                getter(off::CGame::GetPlayerMoney, f(l.game) == static_cast<int>(num(*money)),
                       fmt("%d", f(l.game)), *money);

        if (const auto* rname = cfg("remote.name")) {
            const int id = findPlayer(pp, *rname);
            if (id < 0) {
                add(St::Fail, "remote player",
                    fmt("\"%s\" is not connected (or GetName / "
                        "IsConnected are wrong)",
                        rname->c_str()));
                return;
            }
            const auto uid = static_cast<unsigned short>(id);
            add(St::Info, "remote player", fmt("\"%s\" has id %d", rname->c_str(), id));
            getter(off::CPlayerPool::GetName, true, "\"" + *rname + "\" found",
                   "\"" + *rname + "\"");
            if (const auto* score = cfg("remote.score"))
                if (auto f = fn<int, unsigned short>(off::CPlayerPool::GetScore))
                    getter(off::CPlayerPool::GetScore, f(pp, uid) == static_cast<int>(num(*score)),
                           fmt("%d", f(pp, uid)), *score);
            if (const auto* npc = cfg("remote.npc"))
                if (auto f = fn<BOOL, unsigned short>(off::CPlayerPool::IsNPC))
                    getter(off::CPlayerPool::IsNPC, (f(pp, uid) != 0) == (*npc == "1"),
                           fmt("%d", f(pp, uid)), *npc);
            // Other test clients (several games at once) are players, not NPCs: IsNPC must be 0
            // for them, so a function that returns 1 regardless cannot pass.
            if (const auto* prefix = cfg("remote.humans"))
                if (auto f = fn<BOOL, unsigned short>(off::CPlayerPool::IsNPC)) {
                    auto getName = fn<const char*, unsigned short>(off::CPlayerPool::GetName);
                    auto isConnected = fn<BOOL, unsigned short>(off::CPlayerPool::IsConnected);
                    for (unsigned short h = 0; getName && isConnected && h < 1004; ++h) {
                        std::string n;
                        if (h == uid || !isConnected(pp, h) || !cstring(getName(pp, h), 25, &n) ||
                            n.rfind(*prefix, 0) != 0)
                            continue;
                        getter(off::CPlayerPool::IsNPC, f(pp, h) == 0,
                               fmt("%d for player \"%s\"", f(pp, h), n.c_str()), "0");
                    }
                }
            if (auto f = fn<int, unsigned short>(off::CPlayerPool::GetPing))
                add(St::Info, "remote.ping",
                    fmt("GetPing(%d) %d (an NPC's ping is the server's "
                        "value for it; shown, not checked)",
                        id, f(pp, uid)));
            auto getPlayer = fn<void*, unsigned short>(off::CPlayerPool::GetPlayer);
            void* rp = getPlayer ? getPlayer(pp, uid) : nullptr;
            if (const auto* rgba = cfg("remote.rgba"))
                if (auto f = fn<unsigned long>(off::CRemotePlayer::GetColorAsRGBA); f && rp)
                    getter(off::CRemotePlayer::GetColorAsRGBA, f(rp) == num(*rgba),
                           fmt("0x%08lX", f(rp)), *rgba);
        }
        if (const auto* vmin = cfg("vehicles.min")) {
            int n = 0;
            if (auto* ne = fieldOf<const BOOL>(l.vehiclePool, off::CVehiclePool::m_bNotEmpty))
                for (int i = 0; i < 2000; ++i) n += ne[i] != 0;
            expect(n >= std::atoi(vmin->c_str()), "vehicles.min",
                   fmt("%d vehicles in the pool, expected at least %s", n, vmin->c_str()));
        }
    });
}

// -------------------------------------------- pools, entities and singletons (1.5)

/// Address of a member, unverified ones included; nullptr without object or offset.
static const char* fieldPtr(const void* obj, const Item& m) {
    const auto o = g_loose.offset(m);
    return obj && o ? static_cast<const char*>(obj) + *o : nullptr;
}

template <typename T>
static bool readLoose(const void* obj, const Item& m, T* out) {
    const char* p = fieldPtr(obj, m);
    if (!p || !readable(p, sizeof(T))) return false;
    std::memcpy(out, p, sizeof(T));
    return true;
}

/// Records and judges a check of an item, like the known values of the test server.
static void confirm(const Item& it, bool ok, const std::string& got, const std::string& want) {
    record(it, ok, got, want);
    verdict(it, ok, fmt("%s, expected %s", got.c_str(), want.c_str()));
}

/// The same for a check that a wrong item could pass too (a flag, a lower bound): it is in the
/// report, but it is no evidence for `sampmap ingame promote`.
static void weak(const Item& it, bool ok, const std::string& got, const std::string& want) {
    verdict(it, ok, fmt("%s, expected %s", got.c_str(), want.c_str()));
}

static int cfgInt(const char* key, int none = -1) {
    const auto* v = cfg(key);
    return v ? std::atoi(v->c_str()) : none;
}

/// Slots of the object pool: the flags end where the pointers start (1000, or 2100 in DL).
static int objectSlots() {
    const auto a = g_loose.offset(off::CObjectPool::m_bNotEmpty);
    const auto b = g_loose.offset(off::CObjectPool::m_pObject);
    return a && b && *b > *a && *b - *a <= 4 * 4096 ? static_cast<int>((*b - *a) / 4) : 0;
}

static bool holdsText(const void* obj, const Item& m, const std::string& want) {
    std::string s;
    return cstring(fieldPtr(obj, m), 801, &s) && s == want;
}

// Offsets in GTA's own entities (gta_sa.exe 1.0): the other side of the comparisons.
namespace gta {
constexpr std::uintptr_t EntityMatrix = 0x14, EntityModel = 0x22;
// CModelInfo::ms_modelInfoPtrs; CBaseModelInfo::m_pColModel; the centre of its bounding sphere.
constexpr std::uintptr_t ModelInfos = 0xA9B0C8, ModelCol = 0x14, ColCentre = 0x18;
constexpr std::uintptr_t PedHealth = 0x540, PedArmour = 0x548, VehicleHealth = 0x4C0;
}  // namespace gta

template <typename T>
static T entityRead(const void* entity, std::uintptr_t offset) {
    return *reinterpret_cast<const T*>(static_cast<const char*>(entity) + offset);
}

static void findNewClasses(Live& l) {
    // Called while the game starts too: nothing here may be required.
    sehCall(
        [](void* c) {
            Live& l = *static_cast<Live*>(c);
            using P = const Item&;
            auto pool = [&](P m, void** out) {
                if (l.pools) readLoose(l.pools, m, out);
            };
            pool(off::CNetGame_Pools::m_pObject, &l.objectPool);
            pool(off::CNetGame_Pools::m_pPickup, &l.pickupPool);
            pool(off::CNetGame_Pools::m_pLabel, &l.labelPool);
            pool(off::CNetGame_Pools::m_pGangZone, &l.zonePool);
            pool(off::CNetGame_Pools::m_pTextDraw, &l.textDrawPool);
            pool(off::CNetGame_Pools::m_pMenu, &l.menuPool);
            pool(off::CNetGame_Pools::m_pActor, &l.actorPool);
            if (l.localPlayer) readLoose(l.localPlayer, off::CLocalPlayer::m_pPed, &l.ped);
            if (l.game) {
                readLoose(l.game, off::CGame::m_pCamera, &l.camera);
                readLoose(l.game, off::CGame::m_pAudio, &l.audio);
            }
            const int model = cfgInt("object.model");
            l.object = eachInPool(
                l.objectPool, off::CObjectPool::m_bNotEmpty, off::CObjectPool::m_pObject,
                objectSlots(), [&](int, void* o) {
                    void* e = nullptr;
                    return readLoose(o, off::CEntity::m_pGameEntity, &e) && readable(e, 0x24) &&
                           (model < 0 || entityRead<short>(e, gta::EntityModel) == model);
                });
            const auto* text = cfg("textdraw.text");
            l.textDraw =
                eachInPool(l.textDrawPool, off::CTextDrawPool::m_bNotEmpty,
                           off::CTextDrawPool::m_pObject, 2304, [&](int, void* o) {
                               return !text || holdsText(o, off::CTextDraw::m_szText, *text);
                           });
            const auto* title = cfg("menu.title");
            l.menu = eachInPool(l.menuPool, off::CMenuPool::m_bNotEmpty, off::CMenuPool::m_pObject,
                                128, [&](int i, void* o) {
                                    l.menuId = i;
                                    return !title || holdsText(o, off::CMenu::m_szTitle, *title);
                                });
            l.actor = eachInPool(l.actorPool, off::CActorPool::m_bNotEmpty,
                                 off::CActorPool::m_pObject, 1000, [&](int i, void*) {
                                     l.actorId = i;
                                     return true;
                                 });
            unsigned short vehicle = 0xFFFF;
            auto* vehicles = reinterpret_cast<void* const*>(
                fieldPtr(l.vehiclePool, off::CVehiclePool::m_pObject));
            if (gtaRead<void*>(gta::PlayerVehicle) && l.localPlayer && vehicles &&
                readLoose(l.localPlayer, off::CLocalPlayer::m_nCurrentVehicle, &vehicle) &&
                vehicle < 2000)
                l.vehicle = vehicles[vehicle];
            auto* infos =
                reinterpret_cast<void* const*>(fieldPtr(l.playerPool, off::CPlayerPool::m_pObject));
            if (const auto* npc = cfg("remote.name"); npc && infos)
                if (const int id = findPlayer(l.playerPool, *npc); id >= 0) l.npcInfo = infos[id];
        },
        &l);
}

/// Get(id) and the pool's arrays must agree for every occupied slot.
static void checkGetter(void* pool, const Item& get, const Item& used, const Item& objects,
                        int slots) {
    auto f = fn<void*, unsigned short>(get);
    if (!f) return;
    int n = 0, bad = 0;
    eachInPool(pool, used, objects, slots, [&](int i, void* o) {
        ++n;
        bad += f(pool, static_cast<unsigned short>(i)) != o;
        return false;
    });
    if (n == 0)
        add(St::Skip, get.id, "the pool is empty");
    else
        confirm(get, bad == 0, fmt("%d of %d slots differ from %s", bad, n, objects.id),
                "0 differences");
}

static void checkPools(const Live& l) {
    if (l.objectPool)
        guarded("CObjectPool", [&] {
            const int slots = objectSlots();
            checkGetter(l.objectPool, off::CObjectPool::Get, off::CObjectPool::m_bNotEmpty,
                        off::CObjectPool::m_pObject, slots);
            int n = 0, largest = -1, max = -1;
            eachInPool(l.objectPool, off::CObjectPool::m_bNotEmpty, off::CObjectPool::m_pObject,
                       slots, [&](int i, void*) {
                           ++n;
                           largest = i;
                           return false;
                       });
            if (auto f = fn<int>(off::CObjectPool::GetCount))
                confirm(off::CObjectPool::GetCount, f(l.objectPool) == n,
                        fmt("%d", f(l.objectPool)), fmt("%d (used slots)", n));
            if (readLoose(l.objectPool, off::CObjectPool::m_nLargestId, &max) && n)
                weak(off::CObjectPool::m_nLargestId, max >= largest && max < slots, fmt("%d", max),
                     fmt("%d or more", largest));
            if (cfg("object.model"))
                confirm(off::CObjectPool::m_pObject, l.object != nullptr,
                        l.object ? "the server's object is in it" : "no object with that model",
                        "the server's object");
            void* e = nullptr;
            if (l.object && readLoose(l.object, off::CEntity::m_pGameEntity, &e) && e)
                if (auto f = fn<void*, void*>(off::CObjectPool::Find))
                    confirm(off::CObjectPool::Find, f(l.objectPool, e) == l.object,
                            fmt("%p", f(l.objectPool, e)), fmt("%p", l.object));
        });

    if (l.pickupPool && cfg("pickup.model"))
        guarded("CPickupPool", [&] {
            // Pickup {int model; int type; CVector position}, 20 bytes.
            auto* objects = fieldPtr(l.pickupPool, off::CPickupPool::m_object);
            auto* ids =
                reinterpret_cast<const int*>(fieldPtr(l.pickupPool, off::CPickupPool::m_nId));
            int count = 0, slot = -1;
            for (int i = 0; objects && i < 4096 && slot < 0; ++i)
                if (entityRead<int>(objects, i * 20) == cfgInt("pickup.model")) slot = i;
            confirm(off::CPickupPool::m_object, slot >= 0, fmt("found in slot %d", slot),
                    "the server's pickup");
            if (slot < 0) return;
            if (readLoose(l.pickupPool, off::CPickupPool::m_nCount, &count))
                weak(off::CPickupPool::m_nCount, count >= 1 && count <= 4096, fmt("%d", count),
                     "1 or more");
            if (auto f = fn<int, int>(off::CPickupPool::GetIndex); f && ids)
                confirm(off::CPickupPool::GetIndex, f(l.pickupPool, ids[slot]) == slot,
                        fmt("id %d -> slot %d", ids[slot], f(l.pickupPool, ids[slot])),
                        fmt("slot %d", slot));
        });

    if (const auto* want = cfg("label.text"); want && l.labelPool)
        guarded("CLabelPool", [&] {
            // TextLabel starts with `char* m_pText` and is 29 bytes.
            auto* objects = fieldPtr(l.labelPool, off::CLabelPool::m_object);
            auto* used =
                reinterpret_cast<const BOOL*>(fieldPtr(l.labelPool, off::CLabelPool::m_bNotEmpty));
            int slot = -1;
            for (int i = 0; objects && used && i < 2048 && slot < 0; ++i) {
                std::string s;
                if (used[i] == 1 && cstring(entityRead<const char*>(objects, i * 29), 2048, &s) &&
                    s == *want)
                    slot = i;
            }
            const std::string got = fmt("found in slot %d", slot);
            confirm(off::CLabelPool::m_object, slot >= 0, got, "the server's label");
            confirm(off::CLabelPool::m_bNotEmpty, slot >= 0, got, "the server's label");
        });

    std::vector<double> rect;
    if (const auto* want = cfg("zone.rect"); want && l.zonePool && parseList(*want, &rect))
        guarded("CGangZonePool", [&] {
            // GangZone starts with its four coordinates (their order is not assumed here).
            void* zone =
                eachInPool(l.zonePool, off::CGangZonePool::m_bNotEmpty,
                           off::CGangZonePool::m_pObject, 1024, [&](int, void* o) {
                               int hits = 0;
                               for (double w : rect)
                                   for (int k = 0; k < 4; ++k)
                                       hits += entityRead<float>(o, k * 4) == static_cast<float>(w);
                               return hits == 4;
                           });
            const std::string got = zone ? "found" : "not found";
            confirm(off::CGangZonePool::m_pObject, zone != nullptr, got, "the server's zone");
            confirm(off::CGangZonePool::m_bNotEmpty, zone != nullptr, got, "the server's zone");
        });

    if (cfg("textdraw.text") && l.textDrawPool)
        guarded("CTextDrawPool", [&] {
            const std::string got = l.textDraw ? "found" : "not found";
            confirm(off::CTextDrawPool::m_pObject, l.textDraw != nullptr, got,
                    "the server's text draw");
            confirm(off::CTextDrawPool::m_bNotEmpty, l.textDraw != nullptr, got,
                    "the server's text draw");
        });

    if (cfg("menu.title") && l.menuPool)
        guarded("CMenuPool", [&] {
            confirm(off::CMenuPool::m_pObject, l.menu != nullptr, l.menu ? "found" : "not found",
                    "the server's menu");
            if (!l.menu) return;
            unsigned char current = 0xFF;
            if (readLoose(l.menuPool, off::CMenuPool::m_nCurrent, &current))
                weak(off::CMenuPool::m_nCurrent, current == l.menuId, fmt("%u", current),
                     fmt("%d (the menu shown)", l.menuId));
            std::string s;
            if (auto f = fn<const char*>(off::CMenu::GetTitle)) {
                cstring(f(l.menu), 32, &s);
                confirm(off::CMenu::GetTitle, s == *cfg("menu.title"), "\"" + s + "\"",
                        "\"" + *cfg("menu.title") + "\"");
            }
            const auto* item = cfg("menu.item");
            if (auto f = fn<const char*, unsigned char, unsigned char>(off::CMenu::GetItem);
                f && item) {
                s.clear();
                cstring(f(l.menu, 0, 0), 32, &s);
                confirm(off::CMenu::GetItem, s == *item, "\"" + s + "\"", "\"" + *item + "\"");
            }
        });

    if (l.actorPool)
        guarded("CActorPool", [&] {
            if (!l.actor) {
                add(cfg("actor.model") ? St::Warn : St::Skip, "actors", "no actor streamed in");
                return;
            }
            checkGetter(l.actorPool, off::CActorPool::Get, off::CActorPool::m_bNotEmpty,
                        off::CActorPool::m_pObject, 1000);
            const auto id = static_cast<unsigned short>(l.actorId);
            if (auto f = fn<BOOL, unsigned short>(off::CActorPool::DoesExist))
                confirm(off::CActorPool::DoesExist, f(l.actorPool, id) && !f(l.actorPool, 999),
                        fmt("actor %u: %d, 999: %d", id, f(l.actorPool, id), f(l.actorPool, 999)),
                        "1 and 0");
            void* game = nullptr;
            readLoose(l.actor, off::CActor::m_pGamePed, &game);
            auto* games = reinterpret_cast<void* const*>(
                fieldPtr(l.actorPool, off::CActorPool::m_pGameObject));
            if (!readable(game, 0x550)) {
                confirm(off::CActor::m_pGamePed, false, fmt("%p", game), "a GTA ped");
                return;
            }
            const int model = entityRead<short>(game, gta::EntityModel);
            if (cfg("actor.model"))
                confirm(off::CActor::m_pGamePed, model == cfgInt("actor.model"),
                        fmt("a ped with model %d", model), "model " + *cfg("actor.model"));
            if (games)
                confirm(off::CActorPool::m_pGameObject, games[id] == game, fmt("%p", games[id]),
                        fmt("%p (CActor::m_pGamePed)", game));
            if (auto f = fn<unsigned short, void*>(off::CActorPool::Find))
                confirm(off::CActorPool::Find, f(l.actorPool, game) == id,
                        fmt("%u", f(l.actorPool, game)), fmt("%u", id));
            const float health = entityRead<float>(game, gta::PedHealth);
            if (auto f = fn<float>(off::CActor::GetHealth))
                confirm(off::CActor::GetHealth, f(l.actor) == health, fmt("%g", f(l.actor)),
                        fmt("%g (GTA's ped)", health));
            if (const auto* want = cfg("actor.health"))
                add(std::fabs(health - std::atof(want->c_str())) < 0.5 ? St::Pass : St::Warn,
                    "actor health from the server", fmt("%g, expected %s", health, want->c_str()));
        });
}

/// What CEntity's functions say about an entity, against GTA's own object.
static void checkEntity(const char* name, void* entity, const void* game) {
    if (!entity || !readable(game, 0x40)) return;
    if (auto f = fn<int>(off::CEntity::GetModelIndex)) {
        const int want = entityRead<short>(game, gta::EntityModel);
        confirm(off::CEntity::GetModelIndex, f(entity) == want, fmt("%s: %d", name, f(entity)),
                fmt("%d (GTA)", want));
    }
    const void* matrix = entityRead<const void*>(game, gta::EntityMatrix);
    if (auto f = fn<void, void*>(off::CEntity::GetMatrix); f && readable(matrix, 0x40)) {
        float m[32] = {};
        f(entity, m);
        const float* p = &m[12];  // right, up, at, position: four floats each
        const auto* g = reinterpret_cast<const float*>(static_cast<const char*>(matrix) + 0x30);
        const bool ok =
            std::fabs(p[0] - g[0]) < 2 && std::fabs(p[1] - g[1]) < 2 && std::fabs(p[2] - g[2]) < 2;
        confirm(off::CEntity::GetMatrix, ok, fmt("%s: (%.1f, %.1f, %.1f)", name, p[0], p[1], p[2]),
                fmt("(%.1f, %.1f, %.1f) (GTA)", g[0], g[1], g[2]));
    }
}

/// CObject::m_position is the centre of the model (not the object's origin), in the world: SA-MP
/// computes it each time it draws the object.
static void checkObjectPosition(void* object, const void* game) {
    if (!readable(game, 0x40)) return;
    const int model = entityRead<short>(game, gta::EntityModel);
    const auto* m = entityRead<const float*>(game, gta::EntityMatrix);
    if (model < 0 || model >= 20000 || !readable(m, 0x40)) return;
    const void* info = gtaRead<void*>(gta::ModelInfos + model * 4);
    const void* col = readable(info, 0x18) ? entityRead<void*>(info, gta::ModelCol) : nullptr;
    float got[3];
    if (!readable(col, 0x24) || !readLoose(object, off::CObject::m_position, &got)) return;
    const float* c = reinterpret_cast<const float*>(static_cast<const char*>(col) + gta::ColCentre);
    float want[3];
    bool ok = true;
    for (int i = 0; i < 3; ++i) {
        want[i] = m[i] * c[0] + m[4 + i] * c[1] + m[8 + i] * c[2] + m[12 + i];
        ok &= std::fabs(got[i] - want[i]) < 0.01f;
    }
    confirm(off::CObject::m_position, ok, fmt("(%.3f, %.3f, %.3f)", got[0], got[1], got[2]),
            fmt("(%.3f, %.3f, %.3f) (centre of GTA's model)", want[0], want[1], want[2]));
}

static void checkPedAndVehicle(const Live& l) {
    void* gtaPed = gtaRead<void*>(gta::PlayerPed);
    void* gtaVehicle = gtaRead<void*>(gta::PlayerVehicle);
    if (l.ped && readable(gtaPed, 0x550))
        guarded("CPed", [&] {
            void* p = nullptr;
            if (readLoose(l.ped, off::CPed::m_pGamePed, &p))
                confirm(off::CPed::m_pGamePed, p == gtaPed, fmt("%p", p),
                        fmt("%p (GTA's player ped)", gtaPed));
            if (readLoose(l.ped, off::CEntity::m_pGameEntity, &p))
                confirm(off::CEntity::m_pGameEntity, p == gtaPed, fmt("%p", p),
                        fmt("%p (GTA's player ped)", gtaPed));
            checkEntity("local ped", l.ped, gtaPed);
            const float health = entityRead<float>(gtaPed, gta::PedHealth);
            const float armour = entityRead<float>(gtaPed, gta::PedArmour);
            if (auto f = fn<float>(off::CPed::GetHealth))
                confirm(off::CPed::GetHealth, f(l.ped) == health, fmt("%g", f(l.ped)),
                        fmt("%g (GTA)", health));
            if (auto f = fn<float>(off::CPed::GetArmour))
                confirm(off::CPed::GetArmour, f(l.ped) == armour, fmt("%g", f(l.ped)),
                        fmt("%g (GTA)", armour));
            if (const auto* want = cfg("local.armour"))
                add(std::fabs(armour - std::atof(want->c_str())) < 0.5 ? St::Pass : St::Warn,
                    "armour from the server", fmt("%g, expected %s", armour, want->c_str()));
            if (auto f = fn<BOOL>(off::CPed::IsInVehicle))
                weak(off::CPed::IsInVehicle, (f(l.ped) != 0) == (gtaVehicle != nullptr),
                     fmt("%d", f(l.ped)), fmt("%d (GTA)", gtaVehicle != nullptr));
            if (auto f = fn<BOOL>(off::CPed::IsDead))
                weak(off::CPed::IsDead, (f(l.ped) != 0) == (health <= 0), fmt("%d", f(l.ped)),
                     fmt("%d (health %g)", health <= 0, health));
        });
    if (l.vehicle && readable(gtaVehicle, 0x5A0))
        guarded("CVehicle", [&] {
            void* p = nullptr;
            if (readLoose(l.vehicle, off::CVehicle::m_pGameVehicle, &p))
                confirm(off::CVehicle::m_pGameVehicle, p == gtaVehicle, fmt("%p", p),
                        fmt("%p (GTA's player vehicle)", gtaVehicle));
            checkEntity("vehicle", l.vehicle, gtaVehicle);
            const float health = entityRead<float>(gtaVehicle, gta::VehicleHealth);
            if (auto f = fn<float>(off::CVehicle::GetHealth))
                confirm(off::CVehicle::GetHealth, f(l.vehicle) == health, fmt("%g", f(l.vehicle)),
                        fmt("%g (GTA)", health));
            if (auto f = fn<BOOL>(off::CVehicle::IsOccupied))
                weak(off::CVehicle::IsOccupied, f(l.vehicle) != 0, fmt("%d", f(l.vehicle)),
                     "1: the player drives it");
        });
    if (l.object)
        guarded("CObject", [&] {
            void* p = nullptr;
            if (readLoose(l.object, off::CEntity::m_pGameEntity, &p)) {
                checkEntity("object", l.object, p);
                checkObjectPosition(l.object, p);
            }
        });
    if (l.npcInfo)
        guarded("CPlayerInfo", [&] {
            void* p = nullptr;
            const int id = findPlayer(l.playerPool, *cfg("remote.name"));
            auto f = fn<void*, unsigned short>(off::CPlayerPool::GetPlayer);
            if (f && id >= 0 && readLoose(l.npcInfo, off::CPlayerInfo::m_pPlayer, &p)) {
                void* want = f(l.playerPool, static_cast<unsigned short>(id));
                confirm(off::CPlayerInfo::m_pPlayer, p == want, fmt("%p", p),
                        fmt("%p (GetPlayer)", want));
            }
        });
}

static void checkSingletons(const Live& l) {
    guarded("singletons (1.5)", [&] {
        void* device = nullptr;  // the device SA-MP's classes were created with
        if (l.chat) readField(l.chat, off::CChat::m_pDevice, &device);
        for (const auto& s : kSingletons) {
            void* obj = g_loose.instance<void>(*s.instance);
            if (!readable(obj, 4)) {
                add(St::Skip, s.instance->id, "not created yet");
                continue;
            }
            void* d = nullptr;
            if (!device || !s.device || !readLoose(obj, *s.device, &d)) continue;
            const std::string got = fmt("%p", d), want = fmt("%p (CChat::m_pDevice)", device);
            confirm(*s.device, d == device, got, want);
            confirm(*s.instance, d == device, "its device is " + got, want);
        }
    });
    guarded("CConfig", [&] {
        void* c = g_loose.instance<void>(off::CConfig::Instance);
        if (!c) return;
        std::string file;
        if (const char* p = fieldPtr(c, off::CConfig::m_szFilename)) {
            const bool ok = cstring(p, 261, &file) && file.find("sa-mp.cfg") != std::string::npos;
            // Only the file name: the folder has the player's Windows user name in it, and results
            // go into the public map.
            file = file.substr(file.find_last_of("\\/") + 1);
            confirm(off::CConfig::m_szFilename, ok, "\"" + file + "\"", "a path to sa-mp.cfg");
            confirm(off::CConfig::Instance, ok, "its file is \"" + file + "\"", "sa-mp.cfg");
        }
        if (auto f = fn<int, const char*>(off::CConfig::GetIndex)) {
            const int a = f(c, "pagesize"), b = f(c, "sctest_no_such_entry");
            confirm(off::CConfig::GetIndex, a >= 0 && a < 512 && b == -1,
                    fmt("pagesize %d, missing entry %d", a, b), "an index and -1");
        }
    });
}

// The vehicle the map says the player is in must be the one GTA has the player in.
static void checkCurrentVehicle(const Live& l) {
    void* gtaVehicle = gtaRead<void*>(gta::PlayerVehicle);
    if (!gtaVehicle || !l.localPlayer || !l.vehiclePool) return;
    guarded("CLocalPlayer vehicle", [&] {
        const auto o = g_loose.offset(off::CLocalPlayer::m_nCurrentVehicle);
        auto* games = fieldOf<void* const>(l.vehiclePool, off::CVehiclePool::m_pGameObject);
        if (!o || !games) {
            add(St::Skip, "current vehicle", "an item is not available");
            return;
        }
        const unsigned short id =
            *reinterpret_cast<const unsigned short*>(static_cast<const char*>(l.localPlayer) + *o);
        const bool ok = id < 2000 && games[id] == gtaVehicle;
        record(
            off::CLocalPlayer::m_nCurrentVehicle, ok,
            fmt("vehicle %u is %s", id, ok ? "GTA's player vehicle" : "not GTA's player vehicle"),
            "the vehicle GTA has the player in");
        verdict(off::CLocalPlayer::m_nCurrentVehicle, ok,
                fmt("id %u -> CVehiclePool::m_pGameObject[id] %p, GTA's player vehicle %p", id,
                    id < 2000 ? games[id] : nullptr, gtaVehicle));
    });
}

// -------------------------------------------------------------------------- report

static std::string g_reportPath;
static volatile LONG g_commandSeen = 0;

static void write(const char* trigger) {
    char exe[MAX_PATH] = {};
    ::GetModuleFileNameA(nullptr, exe, MAX_PATH);
    std::string dir = exe;
    dir = dir.substr(0, dir.find_last_of("\\/") + 1);
    g_reportPath = dir + "sampcompat-test-" + sampcompat::toString(g_samp.version()) + ".txt";

    int count[5] = {};
    std::vector<const Result*> all;
    for (const auto& r : g_static) all.push_back(&r);
    for (const auto& r : g_run) all.push_back(&r);
    for (const auto* r : all) count[static_cast<int>(r->st)]++;

    FILE* f = std::fopen(g_reportPath.c_str(), "w");
    if (!f) return;
    SYSTEMTIME t;
    ::GetLocalTime(&t);
    std::fprintf(f, "sampcompat in-game test %s\n", kTestVersion);
    std::fprintf(f, "build      SA-MP %s (match: %s), samp.dll at 0x%08X\n",
                 sampcompat::toString(g_samp.version()),
                 g_samp.detected().match == sampcompat::Match::Exact ? "exact" : "entry point only",
                 static_cast<unsigned>(g_samp.base()));
    std::fprintf(f, "run        %04u-%02u-%02u %02u:%02u:%02u, %s\n", t.wYear, t.wMonth, t.wDay,
                 t.wHour, t.wMinute, t.wSecond, trigger);
    std::fprintf(f, "/sctest    %s\n",
                 g_commandSeen ? "typed: the command handler ran (CInput::AddCommand works)"
                               : "not typed yet");
    std::fprintf(f, "result     %d PASS, %d FAIL, %d WARN, %d SKIP, %d INFO\n\n", count[0],
                 count[1], count[2], count[3], count[4]);
    std::fprintf(f,
                 "FAIL: the map is wrong or the check could not run. WARN: an implausible value,\n"
                 "worth a look. INFO: values to compare by eye (see COMPARE lines).\n\n");
    for (int pass = 0; pass < 2; ++pass) {
        std::fprintf(f, pass == 0 ? "=== FAIL and WARN ===\n" : "\n=== everything ===\n");
        std::string group;
        for (const auto* r : all) {
            if (pass == 0 && r->st != St::Fail && r->st != St::Warn) continue;
            if (r->group != group) {
                group = r->group;
                std::fprintf(f, "\n[%s]\n", group.c_str());
            }
            std::fprintf(f, "  %s  %s: %s\n", stName(r->st), r->name.c_str(), r->detail.c_str());
        }
    }
    std::fclose(f);

    // Machine-readable evidence for `sampmap ingame promote` (tab-separated).
    const std::string results = g_reportPath.substr(0, g_reportPath.size() - 4) + ".results";
    if (g_evidence.empty()) {
        std::remove(results.c_str());  // none from an earlier run either
        return;
    }
    FILE* r = std::fopen(results.c_str(), "w");
    if (!r) return;
    std::fprintf(r,
                 "# sampcompat in-game results 1: item, value tested, pass/fail, read, expected\n");
    std::fprintf(r, "test\t%s\nbuild\t%s\ndate\t%04u-%02u-%02u\ntrigger\t%s\n", kTestVersion,
                 sampcompat::toString(g_samp.version()), t.wYear, t.wMonth, t.wDay, trigger);
    auto clean = [](std::string s) {
        for (char& c : s)
            if (c == '\t' || c == '\n' || c == '\r') c = ' ';
        return s;
    };
    for (const auto& e : g_evidence)
        std::fprintf(r, "%s\t0x%X\t%s\t%s\t%s\n", e.id.c_str(), static_cast<unsigned>(e.value),
                     e.ok ? "pass" : "fail", clean(e.got).c_str(), clean(e.want).c_str());
    std::fclose(r);
}

static void say(const Live& l, unsigned long color, const std::string& text) {
    auto add_ = g_samp.function<AddMessageFn>(off::CChat::AddMessage);
    if (add_ && l.chat) add_(l.chat, color, text.c_str());
}

static volatile LONG g_busy = 0;

static void runAll(const char* trigger) {
    if (::InterlockedExchange(&g_busy, 1)) return;  // /sctest typed during a run
    g_run.clear();
    g_evidence.clear();
    g_out = &g_run;
    Live l = find();
    checkObjects(l);
    checkNetGame(l);
    checkSettings(l);
    checkPlayers(l);  // also picks a remote player for the checks below
    checkLocalPlayer(l);
    checkGame(l);
    checkVehicles(l);
    checkDialog(l);
    checkChat(l);
    checkCurrentVehicle(l);
    checkPools(l);
    checkPedAndVehicle(l);
    checkSingletons(l);
    checkKnownValues(l);
    if (g_commandSeen) {
        g_group = "CInput";
        add(St::Pass, "/sctest handler ran", "CInput::AddCommand registered a working command");
    }
    sanityPass(l);  // after checkPlayers, which picks a remote player to look at
    write(trigger);

    int fail = 0, warn = 0, pass = 0;
    for (const auto* v : {&g_static, &g_run})
        for (const auto& r : *v) {
            fail += r.st == St::Fail;
            warn += r.st == St::Warn;
            pass += r.st == St::Pass;
        }
    say(l, fail ? 0xFFFF6060u : 0xFF60FF60u,
        fmt("sampcompat-test (%s): %d passed, %d failed, %d warnings.",
            sampcompat::toString(g_samp.version()), pass, fail, warn));
    say(l, 0xFFCCCCCCu, "Report: " + g_reportPath);
    if (!g_commandSeen && !cfgOn("auto"))
        say(l, 0xFFCCCCCCu, "Spawn, find other players and vehicles, then type /sctest.");
    ::InterlockedExchange(&g_busy, 0);
}

// ------------------------------------------------------------------------- commands

using CmdProc = void(__cdecl*)(const char*);
using AddCommandFn = void(__thiscall*)(void*, const char*, CmdProc);
using GetCommandHandlerFn = CmdProc(__thiscall*)(void*, const char*);

static void __cdecl onCommand(const char*) {
    ::InterlockedExchange(&g_commandSeen, 1);
    runAll("/sctest");
}

static void registerCommand(const Live& l) {
    g_out = &g_static;
    guarded("CInput", [&] {
        auto addCommand = g_samp.function<AddCommandFn>(off::CInput::AddCommand);
        if (!addCommand || !l.input) {
            add(St::Skip, "AddCommand", "not available: /sctest is not registered");
            return;
        }
        int before = 0;
        readField(l.input, off::CInput::m_nCommandCount, &before);
        addCommand(l.input, "sctest", onCommand);
        int after = 0;
        if (readField(l.input, off::CInput::m_nCommandCount, &after)) {
            expect(after == before + 1, "AddCommand increments m_nCommandCount",
                   fmt("%d -> %d", before, after));
            auto* names = fieldOf<const char>(l.input, off::CInput::m_szCommandName);
            auto* procs = fieldOf<const CmdProc>(l.input, off::CInput::m_pCommandProc);
            if (names && after > 0)
                expect(std::strcmp(names + (after - 1) * 33, "sctest") == 0,
                       "m_szCommandName[last] = \"sctest\"",
                       fmt("\"%.32s\"", names + (after - 1) * 33));
            if (procs && after > 0)
                expect(procs[after - 1] == onCommand, "m_pCommandProc[last] = our handler",
                       fmt("%p", reinterpret_cast<void*>(procs[after - 1])));
        }
        if (auto get = g_samp.function<GetCommandHandlerFn>(off::CInput::GetCommandHandler))
            expect(get(l.input, "sctest") == onCommand, "GetCommandHandler(\"sctest\")",
                   "must return our handler");
    });
    g_out = &g_run;
}

// --------------------------------------------------------------------------- startup

// Automatic mode: the test server spawns the player, puts them in a vehicle and shows a dialog.
// Wait for all three (or the timeout), so every check sees the state the server set.
static void waitForTestServer(const Live& l) {
    const auto active = g_loose.offset(off::CDialog::m_bIsActive);
    const int seconds = cfg("wait") ? std::atoi(cfg("wait")->c_str()) : 90;
    for (int i = 0; i < seconds * 10; ++i) {
        const bool inVehicle = gtaRead<void*>(gta::PlayerVehicle) != nullptr;
        const bool dialog =
            active && l.dialog &&
            *reinterpret_cast<const BOOL*>(static_cast<const char*>(l.dialog) + *active) != 0;
        if (inVehicle && dialog) break;
        ::Sleep(100);
    }
    ::Sleep(2000);  // let the last packets (score, colour) arrive
}

static DWORD WINAPI worker(LPVOID) {
    // ASI plugins load before samp.dll.
    while (!(g_samp = sampcompat::Samp::detect()).detected().base) ::Sleep(100);
    if (!g_samp) {
        char exe[MAX_PATH] = {};
        ::GetModuleFileNameA(nullptr, exe, MAX_PATH);
        std::string path = exe;
        path = path.substr(0, path.find_last_of("\\/") + 1) + "sampcompat-test-unknown.txt";
        if (FILE* f = std::fopen(path.c_str(), "w")) {
            std::fprintf(f,
                         "samp.dll is loaded but is not a build the map knows exactly "
                         "(or is patched). Nothing was tested.\n");
            std::fclose(f);
        }
        return 0;
    }
    g_loose = sampcompat::Samp(g_samp.detected(), sampcompat::Policy{Confidence::Unverified});
    loadConfig(sampcompat::toString(g_samp.version()));
    staticChecks();
    write("static checks only: waiting for the game to connect");

    // Wait for the game and the connection (up to 15 minutes).
    Live l;
    for (int i = 0; i < 9000; ++i) {
        l = find();
        if (l.chat && l.input && l.playerPool && l.localPlayer) break;
        ::Sleep(100);
    }
    registerCommand(l);
    if (cfgOn("auto")) {
        waitForTestServer(l);
        runAll("automatic, test server");
        // The runner waits for the game to exit; the report is closed by now.
        if (cfgOn("quit")) ::TerminateProcess(::GetCurrentProcess(), 0);
        return 0;
    }
    ::Sleep(3000);  // let the server's join messages and settings arrive
    runAll("automatic, after connecting");
    return 0;
}

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        ::DisableThreadLibraryCalls(module);
        if (HANDLE t = ::CreateThread(nullptr, 0, worker, nullptr, 0, nullptr)) ::CloseHandle(t);
    }
    return TRUE;
}
