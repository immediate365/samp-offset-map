// SPDX-License-Identifier: MIT
// Tests for sampcompat version detection. Synthetic headers always run; if SAMPCOMPAT_BINARIES
// points at the local binaries/ folder, the real samp.dll headers are checked too.
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <string>
#include <vector>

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

template <typename T>
static void put(std::vector<unsigned char>& b, std::size_t off, T v) {
    std::memcpy(b.data() + off, &v, sizeof(T));
}

static std::vector<unsigned char> fakePe(std::uint32_t ep, std::uint32_t ts, std::uint32_t soi) {
    std::vector<unsigned char> b(0x400, 0);
    const std::uint32_t lfanew = 0x100;
    put<std::uint16_t>(b, 0, 0x5A4D);
    put<std::uint32_t>(b, 0x3C, lfanew);
    put<std::uint32_t>(b, lfanew, 0x00004550);
    put<std::uint32_t>(b, lfanew + 4 + 4, ts);
    put<std::uint16_t>(b, lfanew + 24, 0x10B);
    put<std::uint32_t>(b, lfanew + 24 + 16, ep);
    put<std::uint32_t>(b, lfanew + 24 + 56, soi);
    return b;
}

static void testSynthetic() {
    for (const auto& fp : kVersionFingerprints) {
        auto img = fakePe(fp.entryPointRva, fp.timestamp, fp.sizeOfImage);
        auto r = identifyImage(img.data(), img.size());
        CHECK(r.version == fp.version);
        CHECK(r.match == Match::Exact);
        CHECK(std::string(toString(r.version)) == fp.id);

        auto patched = fakePe(fp.entryPointRva, fp.timestamp + 1, fp.sizeOfImage);
        auto r2 = identifyImage(patched.data(), patched.size());
        CHECK(r2.version == fp.version);
        CHECK(r2.match == Match::EntryPointOnly);
    }
    auto unknown = fakePe(0x12345, 0, 0);
    CHECK(!identifyImage(unknown.data(), unknown.size()));
    CHECK(std::string(toString(Version::Unknown)) == "unknown");

    // Malformed / truncated input must be rejected without reading out of bounds.
    auto good = fakePe(kVersionFingerprints[0].entryPointRva, 0, 0);
    CHECK(!identifyImage(good.data(), 0x40));
    CHECK(!identifyImage(nullptr, 0x1000));
    std::vector<unsigned char> junk(0x400, 0xFF);
    CHECK(!identifyImage(junk.data(), junk.size()));
    auto badLfanew = good;
    put<std::uint32_t>(badLfanew, 0x3C, 0xFFFFFFF0u);
    CHECK(!identifyImage(badLfanew.data(), badLfanew.size()));

    // Entry points must be unique, or detection would be ambiguous.
    for (std::size_t i = 0; i < kVersionCount; ++i)
        for (std::size_t j = i + 1; j < kVersionCount; ++j)
            CHECK(kVersionFingerprints[i].entryPointRva != kVersionFingerprints[j].entryPointRva);
}

static void testRealBinaries(const char* dir) {
    int checked = 0;
    for (const auto& fp : kVersionFingerprints) {
        std::string path = std::string(dir) + "/" + fp.id + "/samp.dll";
        std::ifstream f(path, std::ios::binary);
        if (!f) {
            std::printf("  skip %s (not present)\n", fp.id);
            continue;
        }
        std::vector<unsigned char> head(0x1000);
        f.read(reinterpret_cast<char*>(head.data()), static_cast<std::streamsize>(head.size()));
        auto r = identifyImage(head.data(), static_cast<std::size_t>(f.gcount()));
        CHECK(r.version == fp.version);
        CHECK(r.match == Match::Exact);
        std::printf("  %-12s -> %s\n", fp.id, toString(r.version));
        ++checked;
    }
    std::printf("checked %d real binaries\n", checked);
}

int main() {
    testSynthetic();
    if (const char* dir = std::getenv("SAMPCOMPAT_BINARIES"); dir && *dir) testRealBinaries(dir);
    if (g_failures) {
        std::fprintf(stderr, "%d check(s) failed\n", g_failures);
        return 1;
    }
    std::puts("all version tests passed");
    return 0;
}
