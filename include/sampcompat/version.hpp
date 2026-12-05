// SPDX-License-Identifier: MIT
// sampcompat - SA-MP version detection.
//
// Identifies which samp.dll build is loaded by reading its PE headers and comparing them with
// the fingerprints in data/versions.yaml (compiled into generated/versions.hpp).
#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>

#include "generated/versions.hpp"

#if defined(_WIN32)
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

namespace sampcompat {

/// How confidently a module was identified.
enum class Match : std::uint8_t {
    None = 0,        ///< Not a known samp.dll (or not a valid PE image).
    EntryPointOnly,  ///< Entry point matches a known build but timestamp/size differ.
    Exact,           ///< Entry point, timestamp and SizeOfImage all match.
};

struct DetectResult {
    Version version = Version::Unknown;
    Match match = Match::None;
    std::uintptr_t base = 0;                   ///< Module base address (0 if not loaded).
    const VersionFingerprint* info = nullptr;  ///< Registry entry, or nullptr.

    explicit operator bool() const noexcept { return version != Version::Unknown; }
};

/// PE header fields used for identification.
struct PeHeaderInfo {
    std::uint32_t entryPointRva = 0;
    std::uint32_t timestamp = 0;
    std::uint32_t sizeOfImage = 0;
};

namespace detail {
template <typename T>
inline bool read(const unsigned char* p, std::size_t size, std::size_t off, T& out) noexcept {
    if (off > size || size - off < sizeof(T)) return false;
    std::memcpy(&out, p + off, sizeof(T));
    return true;
}
}  // namespace detail

/// Parses the headers of a 32-bit PE image (mapped module or raw file bytes; the header layout
/// is the same for both). `size` bounds every read. Returns false if it is not a PE32 image.
inline bool readPeHeaders(const void* image, std::size_t size, PeHeaderInfo& out) noexcept {
    const auto* p = static_cast<const unsigned char*>(image);
    if (p == nullptr) return false;
    std::uint16_t mz = 0;
    std::uint32_t lfanew = 0, sig = 0;
    if (!detail::read(p, size, 0, mz) || mz != 0x5A4D) return false;  // "MZ"
    if (!detail::read(p, size, 0x3C, lfanew)) return false;
    if (!detail::read(p, size, lfanew, sig) || sig != 0x00004550) return false;  // "PE\0\0"
    const std::size_t fileHeader = static_cast<std::size_t>(lfanew) + 4;
    const std::size_t optHeader = fileHeader + 20;
    std::uint16_t magic = 0;
    if (!detail::read(p, size, optHeader, magic) || magic != 0x10B) return false;  // PE32
    return detail::read(p, size, fileHeader + 4, out.timestamp) &&
           detail::read(p, size, optHeader + 16, out.entryPointRva) &&
           detail::read(p, size, optHeader + 56, out.sizeOfImage);
}

/// Matches header fields against the known builds.
inline DetectResult identify(const PeHeaderInfo& h) noexcept {
    DetectResult r;
    for (const auto& fp : kVersionFingerprints) {
        if (fp.entryPointRva != h.entryPointRva) continue;
        r.version = fp.version;
        r.info = &fp;
        r.match = (fp.timestamp == h.timestamp && fp.sizeOfImage == h.sizeOfImage)
                      ? Match::Exact
                      : Match::EntryPointOnly;
        if (r.match == Match::Exact) break;
    }
    return r;
}

/// Identifies a PE image given its bytes (e.g. the first 4 KiB of a samp.dll file).
inline DetectResult identifyImage(const void* image, std::size_t size) noexcept {
    PeHeaderInfo h;
    if (!readPeHeaders(image, size, h)) return {};
    return identify(h);
}

/// Canonical id ("0.3.7-R3-1"), or "unknown".
inline const char* toString(Version v) noexcept {
    for (const auto& fp : kVersionFingerprints)
        if (fp.version == v) return fp.id;
    return "unknown";
}

#if defined(_WIN32)
/// Identifies the samp.dll loaded in the current process. Returns Version::Unknown if samp.dll
/// is not loaded (yet) - ASI mods may load before samp.dll, so call this lazily or retry.
inline DetectResult detect() noexcept {
    HMODULE mod = ::GetModuleHandleA("samp.dll");
    if (mod == nullptr) return {};
    // PE headers occupy the first page of a mapped module.
    DetectResult r = identifyImage(reinterpret_cast<const void*>(mod), 0x1000);
    r.base = reinterpret_cast<std::uintptr_t>(mod);
    return r;
}
#endif

}  // namespace sampcompat
