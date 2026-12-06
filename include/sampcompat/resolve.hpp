// SPDX-License-Identifier: MIT
// sampcompat - resolving map items (generated/offsets.hpp) for the detected samp.dll build.
//
//   auto samp = sampcompat::Samp::detect();          // once samp.dll is loaded
//   using namespace sampcompat::off;
//   auto* chat = samp.instance<void>(CChat::Instance);           // the global CChat*
//   auto addEntry = samp.function<void(__thiscall*)(void*, int, const char*, const char*,
//                                                   unsigned long, unsigned long)>(
//       CChat::AddEntry);
//   if (chat && addEntry) addEntry(chat, 8, "hello", nullptr, 0xFFFFFFFF, 0);
//
// Everything returns null / empty when the item is not available in the running build: not
// mapped, absent, below the required confidence, or the build was not matched exactly.
#pragma once

#include <cstdint>
#include <optional>
#include <type_traits>

#include "generated/offsets.hpp"
#include "item.hpp"
#include "version.hpp"

namespace sampcompat {

/// What a value must satisfy before it is used.
struct Policy {
    /// Lowest confidence accepted. Likely by default; Verified for the strictest use.
    Confidence minimum = Confidence::Likely;
    /// Accept a samp.dll whose entry point matches a known build but whose timestamp or size
    /// differ (a patched file). Off by default: its addresses may have moved.
    bool allowEntryPointOnly = false;
};

/// The value of `item` in build `v` (an RVA, offset or size), if it exists there with at least
/// `minimum` confidence.
constexpr std::optional<std::uint32_t> value(const Item& item, Version v,
                                             Confidence minimum = Confidence::Likely) noexcept {
    const Slot s = slot(item, v);
    if (s.confidence < Confidence::Unverified || s.confidence < minimum) return std::nullopt;
    return s.value;
}

/// True if `item` can be used in build `v` under `minimum`.
constexpr bool available(const Item& item, Version v,
                         Confidence minimum = Confidence::Likely) noexcept {
    return value(item, v, minimum).has_value();
}

/// A detected samp.dll plus the policy for using the map with it.
class Samp {
public:
    Samp() = default;
    explicit Samp(const DetectResult& detected, Policy policy = {}) noexcept
        : detected_(detected), policy_(policy) {}

#if defined(_WIN32)
    /// Detects the samp.dll loaded in this process (see sampcompat::detect()).
    static Samp detect(Policy policy = {}) noexcept { return Samp(sampcompat::detect(), policy); }
#endif

    /// The build, if it is known and matched well enough for `Policy`; Version::Unknown otherwise.
    Version version() const noexcept {
        if (detected_.match == Match::Exact) return detected_.version;
        if (detected_.match == Match::EntryPointOnly && policy_.allowEntryPointOnly)
            return detected_.version;
        return Version::Unknown;
    }
    explicit operator bool() const noexcept { return version() != Version::Unknown; }

    std::uintptr_t base() const noexcept { return detected_.base; }
    const DetectResult& detected() const noexcept { return detected_; }
    const Policy& policy() const noexcept { return policy_; }

    /// The value of any item in this build, regardless of kind.
    std::optional<std::uint32_t> value(const Item& item) const noexcept {
        return sampcompat::value(item, version(), policy_.minimum);
    }

    /// Absolute address of a function or global; 0 if unavailable (or samp.dll not loaded).
    std::uintptr_t address(const Item& item) const noexcept {
        if (item.kind != Kind::Function && item.kind != Kind::Global) return 0;
        if (detected_.base == 0) return 0;
        const auto v = value(item);
        return v ? detected_.base + *v : 0;
    }

    /// Offset of a member inside its type.
    std::optional<std::uint32_t> offset(const Item& member) const noexcept {
        if (member.kind != Kind::Member) return std::nullopt;
        return value(member);
    }

    /// sizeof the type (`off::T::Size`).
    std::optional<std::uint32_t> size(const Item& sizeItem) const noexcept {
        if (sizeItem.kind != Kind::Size) return std::nullopt;
        return value(sizeItem);
    }

    /// A function, as the pointer type the caller states (e.g. `int(__thiscall*)(void*, int)`).
    /// Check the item's `decl` for the signature. nullptr if unavailable.
    template <typename Fn>
    Fn function(const Item& fn) const noexcept {
        static_assert(std::is_pointer_v<Fn> && std::is_function_v<std::remove_pointer_t<Fn>>,
                      "Fn must be a function pointer type");
        if (fn.kind != Kind::Function) return nullptr;
        const std::uintptr_t a = address(fn);
        return a ? reinterpret_cast<Fn>(a) : nullptr;
    }

    /// Pointer to a global variable. nullptr if unavailable.
    template <typename T>
    T* global(const Item& var) const noexcept {
        if (var.kind != Kind::Global) return nullptr;
        return reinterpret_cast<T*>(address(var));
    }

    /// The object a pointer-typed global points to (e.g. `off::CChat::Instance`). nullptr if the
    /// global is unavailable or not set yet (SA-MP creates most of them after connecting).
    template <typename T>
    T* instance(const Item& pointerGlobal) const noexcept {
        T* const* slot = global<T*>(pointerGlobal);
        return slot ? *slot : nullptr;
    }

    /// Pointer to a member of `object`. nullptr if `object` is null or the member unavailable.
    template <typename T, typename Object>
    auto field(Object* object, const Item& member) const noexcept
        -> std::conditional_t<std::is_const_v<Object>, const T, T>* {
        using Out = std::conditional_t<std::is_const_v<Object>, const T, T>;
        using Byte =
            std::conditional_t<std::is_const_v<Object>, const unsigned char, unsigned char>;
        if (object == nullptr) return nullptr;
        const auto off = offset(member);
        if (!off) return nullptr;
        return reinterpret_cast<Out*>(reinterpret_cast<Byte*>(object) + *off);
    }

private:
    DetectResult detected_{};
    Policy policy_{};
};

}  // namespace sampcompat
