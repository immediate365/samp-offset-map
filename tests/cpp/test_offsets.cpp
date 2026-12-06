// SPDX-License-Identifier: MIT
// Tests for the generated offset tables and the resolution API. Table and policy checks always
// run; if SAMPCOMPAT_BINARIES points at the local binaries/ folder (Windows), every verified
// function and global is also checked against the real samp.dll images.
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

#include "sampcompat/sampcompat.hpp"

using namespace sampcompat;

static int g_failures = 0;
#define CHECK(cond)                                                                       \
    do {                                                                                  \
        if (!(cond)) {                                                                    \
            std::fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #cond); \
            ++g_failures;                                                                 \
        }                                                                                 \
    } while (0)

// Values are compile-time constants: these hold at compile time as well.
static_assert(value(off::CChat::AddEntry, Version::R1) == 0x64010u);
static_assert(!value(off::CChat::AddEntry, Version::Unknown));
static_assert(versionIndex(Version::R1) == 0 && versionIndex(Version::Unknown) == -1);

static void testTables() {
    std::size_t functions = 0, members = 0;
    for (const Item* it : kItems) {
        CHECK(std::strstr(it->id, "::") != nullptr);
        for (std::size_t v = 0; v < kVersionCount; ++v) {
            const Slot s = it->slots[v];
            if (s.confidence == Confidence::Unknown || s.confidence == Confidence::Absent)
                CHECK(s.value == 0);
            else if (it->kind == Kind::Function || it->kind == Kind::Global ||
                     it->kind == Kind::Size)
                CHECK(s.value != 0);
        }
        functions += it->kind == Kind::Function;
        members += it->kind == Kind::Member;
    }
    CHECK(functions > 300 && members > 250);

    // Spot checks, including values corrected against SAMP-API (docs/verification.md).
    CHECK(value(off::CChat::AddEntry, Version::R5) == 0x67BE0u);
    CHECK(value(off::CChat::Instance, Version::R3_1) == 0x26E8C8u);
    CHECK(value(off::CPlayerPool::GetLocalPlayerName, Version::R1) == 0xA000u);
    CHECK(value(off::CNetGame::ResetLabelPool, Version::R5) == 0x93F0u);
    CHECK(value(off::CNetGame::ResetActorPool, Version::R5) == 0x9490u);
    CHECK(value(off::CRemotePlayer::Size, Version::DL) == 0x1FDu);
    CHECK(value(off::CChat::m_nMode, Version::DL) == 0x8u);
    CHECK(off::CChat::AddEntry.kind == Kind::Function);
    CHECK(std::string(off::CChat::AddEntry.id) == "CChat::AddEntry");
    CHECK(std::string(off::CChat::Destructor.id) == "CChat::~CChat");
}

static void testPolicy() {
    DetectResult d;
    d.version = Version::R1;
    d.match = Match::Exact;
    d.base = 0x10000000u;

    const Samp samp(d);
    CHECK(samp.version() == Version::R1);
    CHECK(samp.address(off::CChat::AddEntry) == 0x10064010u);
    CHECK(samp.address(off::CChat::m_nMode) == 0);  // a member has no address
    CHECK(samp.offset(off::CChat::m_nMode) == 0x8u);
    CHECK(!samp.offset(off::CChat::AddEntry));  // a function has no offset
    CHECK(samp.function<void (*)()>(off::CChat::Instance) == nullptr);

    // A patched build (entry point only) is refused unless allowed.
    DetectResult patched = d;
    patched.match = Match::EntryPointOnly;
    CHECK(!Samp(patched));
    CHECK(Samp(patched).address(off::CChat::AddEntry) == 0);
    Policy lenient;
    lenient.allowEntryPointOnly = true;
    CHECK(Samp(patched, lenient).address(off::CChat::AddEntry) == 0x10064010u);

    // The minimum confidence filters per item and build.
    const Item* likely = nullptr;
    for (const Item* it : kItems)
        if (slot(*it, Version::R1).confidence == Confidence::Likely) likely = it;
    CHECK(likely != nullptr);
    if (likely) {
        CHECK(samp.value(*likely).has_value());
        Policy strict;
        strict.minimum = Confidence::Verified;
        CHECK(!Samp(d, strict).value(*likely).has_value());
    }
    // Unknown / absent entries are never used, even with the most lenient minimum.
    for (const Item* it : kItems) {
        const Confidence c = slot(*it, Version::R2).confidence;
        if (c == Confidence::Unknown || c == Confidence::Absent)
            CHECK(!value(*it, Version::R2, Confidence::Unknown));
    }

    // field<T>() adds the build's member offset to an object pointer.
    unsigned char object[0x40] = {};
    int* mode = samp.field<int>(object, off::CChat::m_nMode);
    CHECK(mode == reinterpret_cast<int*>(object + 8));
    const unsigned char* cobj = object;
    CHECK(samp.field<int>(cobj, off::CChat::m_nMode) == reinterpret_cast<const int*>(object + 8));
    CHECK(samp.field<int>(static_cast<void*>(nullptr), off::CChat::m_nMode) == nullptr);

    // Not loaded: no base, so no addresses, but offsets still resolve.
    DetectResult notLoaded = d;
    notLoaded.base = 0;
    CHECK(Samp(notLoaded).address(off::CChat::AddEntry) == 0);
    CHECK(Samp(notLoaded).offset(off::CChat::m_nMode) == 0x8u);
}

#if defined(_WIN32)
struct Section {
    std::uint32_t rva, size, characteristics;
};

static int sectionsOf(const unsigned char* image, Section* out, int max) {
    std::uint32_t lfanew = 0;
    std::memcpy(&lfanew, image + 0x3C, 4);
    const unsigned char* fh = image + lfanew + 4;
    std::uint16_t count = 0, optSize = 0;
    std::memcpy(&count, fh + 2, 2);
    std::memcpy(&optSize, fh + 16, 2);
    const unsigned char* sh = fh + 20 + optSize;
    int n = 0;
    for (int i = 0; i < count && n < max; ++i, sh += 40) {
        Section s{};
        std::memcpy(&s.size, sh + 8, 4);
        std::memcpy(&s.rva, sh + 12, 4);
        std::memcpy(&s.characteristics, sh + 36, 4);
        out[n++] = s;
    }
    return n;
}

static const Section* sectionFor(const Section* s, int n, std::uint32_t rva) {
    for (int i = 0; i < n; ++i)
        if (rva >= s[i].rva && rva < s[i].rva + s[i].size) return &s[i];
    return nullptr;
}

static void testRealBinaries(const char* dir) {
    constexpr std::uint32_t kExecute = 0x20000000u;  // IMAGE_SCN_MEM_EXECUTE
    int images = 0;
    for (const auto& fp : kVersionFingerprints) {
        const std::string path = std::string(dir) + "/" + fp.id + "/samp.dll";
        // Mapped as an image resource: laid out like the loaded module, but nothing runs.
        HMODULE h = ::LoadLibraryExA(path.c_str(), nullptr,
                                     LOAD_LIBRARY_AS_IMAGE_RESOURCE | LOAD_LIBRARY_AS_DATAFILE);
        if (h == nullptr) {
            std::printf("  skip %s (not present)\n", fp.id);
            continue;
        }
        const auto base = reinterpret_cast<std::uintptr_t>(h) & ~static_cast<std::uintptr_t>(3);
        const auto* image = reinterpret_cast<const unsigned char*>(base);
        DetectResult d = identifyImage(image, 0x1000);
        d.base = base;
        CHECK(d.version == fp.version && d.match == Match::Exact);

        Section sections[32];
        const int n = sectionsOf(image, sections, 32);
        const Samp samp(d, Policy{Confidence::Verified, false});
        int functions = 0, globals = 0;
        for (const Item* it : kItems) {
            const auto v = samp.value(*it);
            if (!v || (it->kind != Kind::Function && it->kind != Kind::Global)) continue;
            const Section* s = sectionFor(sections, n, *v);
            CHECK(s != nullptr);
            if (s == nullptr) {
                std::fprintf(stderr, "  %s %s: 0x%X outside every section\n", fp.id, it->id, *v);
                continue;
            }
            const bool exec = (s->characteristics & kExecute) != 0;
            if (it->kind == Kind::Function) {
                CHECK(exec);
                CHECK(image[*v] != 0xCC && image[*v] != 0x00);  // not padding
                ++functions;
            } else {
                CHECK(!exec);
                ++globals;
            }
            CHECK(samp.address(*it) == base + *v);
        }
        std::printf("  %-12s %d verified functions, %d globals in place\n", fp.id, functions,
                    globals);
        ::FreeLibrary(h);
        ++images;
    }
    std::printf("checked %d real images\n", images);
}
#endif

int main() {
    testTables();
    testPolicy();
#if defined(_WIN32)
    if (const char* dir = std::getenv("SAMPCOMPAT_BINARIES"); dir && *dir) testRealBinaries(dir);
#endif
    if (g_failures) {
        std::fprintf(stderr, "%d check(s) failed\n", g_failures);
        return 1;
    }
    std::puts("all offset tests passed");
    return 0;
}
