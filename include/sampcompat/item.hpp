// SPDX-License-Identifier: MIT
// sampcompat - the types of the generated offset tables (generated/offsets.hpp).
#pragma once

#include <cstdint>

#include "generated/versions.hpp"

namespace sampcompat {

/// How sure the offset map is about one value in one build (see docs/verification.md).
/// Ordered: a higher value means more certain.
enum class Confidence : std::uint8_t {
    Unknown = 0,  ///< Not mapped in this build (yet).
    Absent,       ///< Does not exist in this build.
    Unverified,   ///< A value exists but could not be confirmed against the binary.
    Likely,       ///< Plausible, partly confirmed.
    Verified,     ///< Confirmed against the binary.
};

enum class Kind : std::uint8_t {
    Function,  ///< value = RVA of the function's first instruction
    Global,    ///< value = RVA of the variable
    Member,    ///< value = offset inside the owning type
    Size,      ///< value = sizeof(the owning type)
};

/// One version's value. `value` is meaningful only for Unverified, Likely and Verified.
struct Slot {
    std::uint32_t value;
    Confidence confidence;
};

/// One map entry with its value in every build, indexed by `versionIndex()`.
struct Item {
    const char* id;  ///< "CChat::AddEntry", as in offsets.json and docs/reference
    Kind kind;
    const char* decl;  ///< signature (functions) or type (globals, members); "" for sizes
    Slot slots[kVersionCount];
};

/// Index of a known version in `Item::slots` (registry order), or -1 for Version::Unknown.
constexpr int versionIndex(Version v) noexcept {
    return v == Version::Unknown ? -1 : static_cast<int>(v) - 1;
}

/// The slot of `item` for build `v`, or an Unknown slot for Version::Unknown.
constexpr Slot slot(const Item& item, Version v) noexcept {
    const int i = versionIndex(v);
    return i < 0 ? Slot{0, Confidence::Unknown} : item.slots[i];
}

}  // namespace sampcompat
