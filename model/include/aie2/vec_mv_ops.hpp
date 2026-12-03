#pragma once

#include "state.hpp"

#include <algorithm>
#include <functional>
#include <optional>
#include <type_traits>
#include <utility>

namespace aie2 {
template<class T, size_t N, class Binary>
constexpr auto vector_binary(const std::array<T, N>& a, const std::array<T, N>& b, Binary op) {
    std::array<T, N> output{};
    for (size_t i = 0; i < N; ++i) {
        output[i] = op(a[i], b[i]);
    }
    return output;
}

template<class T, size_t N>
constexpr auto vadd(const std::array<T, N>& a, const std::array<T, N>& b) {
    using U = std::make_unsigned_t<T>;
    return vector_binary(a, b, [](T x, T y) { return std::bit_cast<T>(U(U(x) + U(y))); });
}

template<class T, size_t N>
constexpr auto vsub(const std::array<T, N>& a, const std::array<T, N>& b) {
    using U = std::make_unsigned_t<T>;
    return vector_binary(a, b, [](T x, T y) { return std::bit_cast<T>(U(U(x) - U(y))); });
}

template<class T, size_t N, class Compare>
constexpr uint64_t compare_mask(const std::array<T, N>& a, const std::array<T, N>& b, Compare cmp) {
    static_assert(N <= 64);
    uint64_t result = 0;
    for (size_t i = 0; i < N; ++i) {
        result |= uint64_t(cmp(a[i], b[i])) << i;
    }
    return result;
}

template<class T, size_t N, class Compare>
constexpr uint64_t compare_mask(const State& state, const std::array<T, N>& a,
                                const std::array<T, N>& b, Compare cmp) {
    using Signed = std::make_signed_t<T>;
    using Unsigned = std::make_unsigned_t<T>;
    return compare_mask(a, b, [&](T lhs, T rhs) {
        if (state.control.vadd_sign) {
            return cmp(std::bit_cast<Signed>(lhs), std::bit_cast<Signed>(rhs));
        }
        return cmp(std::bit_cast<Unsigned>(lhs), std::bit_cast<Unsigned>(rhs));
    });
}

template<class T, size_t N>
constexpr auto vsel(const std::array<T, N>& a, const std::array<T, N>& b, uint64_t mask) {
    static_assert(N <= 64);
    std::array<T, N> output{};
    for (size_t i = 0; i < N; ++i) {
        output[i] = ((mask >> i) & 1) ? b[i] : a[i];
    }
    return output;
}

template<class T, size_t N, class Compare = std::less<>>
constexpr auto vmax_lt(const std::array<T, N>& a, const std::array<T, N>& b, Compare cmp = {}) {
    const auto mask = compare_mask(a, b, cmp);
    return std::pair{vsel(a, b, mask), mask};
}

template<class T, size_t N, class Compare = std::greater_equal<>>
constexpr auto vmin_ge(const std::array<T, N>& a, const std::array<T, N>& b, Compare cmp = {}) {
    const auto mask = compare_mask(a, b, cmp);
    return std::pair{vsel(a, b, mask), mask};
}

template<class T, size_t N>
constexpr uint64_t veqz(const std::array<T, N>& input) {
    return compare_mask(input, std::array<T, N>{}, std::equal_to<>{});
}

template<class T, size_t N>
constexpr auto vbcst(T value) {
    std::array<T, N> output{};
    output.fill(value);
    return output;
}

template<class T, size_t N>
constexpr T vextract(const std::array<T, N>& source, unsigned index) {
    static_assert(N > 0);
    return source[index % N];
}

template<class T, size_t N>
constexpr uint32_t vextract_scalar(const State& state, const std::array<T, N>& source, unsigned index,
                                   std::optional<bool> signed_result = std::nullopt) {
    static_assert(sizeof(T) <= 4 && std::is_integral_v<T>);
    const auto lane = vextract(source, index);
    if (signed_result.value_or(state.control.vadd_sign)) {
        return uint32_t(std::bit_cast<std::make_signed_t<T>>(lane));
    }
    return uint32_t(std::bit_cast<std::make_unsigned_t<T>>(lane));
}

template<class T, size_t N>
constexpr auto vinsert(std::array<T, N> source, unsigned index, T value) {
    static_assert(N > 0);
    source[index % N] = value;
    return source;
}

template<class T, size_t N>
constexpr auto vextbcst(const std::array<T, N>& source, unsigned index) {
    return vbcst<T, N>(vextract(source, index));
}

template<class T, size_t N, class Unary>
constexpr auto vector_unary(std::array<T, N> source, Unary op) {
    for (auto& lane : source) {
        lane = op(lane);
    }
    return source;
}

template<class T, size_t N>
constexpr auto vaddsub(const std::array<T, N>& a, const std::array<T, N>& b, uint64_t mask) {
    return vsel(vadd(a, b), vsub(a, b), mask);
}

template<class T, size_t N, class Transform, class Compare>
constexpr auto vector_unary_with_mask(const std::array<T, N>& source, Transform op, Compare cmp) {
    return std::pair{vector_unary(source, op), compare_mask(source, std::array<T, N>{}, cmp)};
}

template<class T, size_t N>
constexpr auto vneg_gtz(const std::array<T, N>& source) {
    using U = std::make_unsigned_t<T>;
    return vector_unary_with_mask(source, [](T x) { return std::bit_cast<T>(U(U(0) - U(x))); },
                                  std::greater<>{});
}

template<class T, size_t N>
constexpr auto vabs_gtz(const std::array<T, N>& source) {
    using U = std::make_unsigned_t<T>;
    return vector_unary_with_mask(source, [](T x) { return x < 0 ? std::bit_cast<T>(U(U(0) - U(x))) : x; },
                                  std::greater<>{});
}

template<class T, size_t N>
constexpr auto vbneg_ltz(const std::array<T, N>& source) {
    return vector_unary_with_mask(source, std::bit_not<T>{}, std::less<>{});
}

template<class T, size_t N, class Compare>
constexpr auto vsub_with_mask(const std::array<T, N>& a, const std::array<T, N>& b, Compare cmp) {
    return std::pair{vsub(a, b), compare_mask(a, b, cmp)};
}

template<class T, size_t N>
constexpr auto vmaxdiff_lt(const std::array<T, N>& a, const std::array<T, N>& b) {
    const auto mask = compare_mask(a, b, std::less<>{});
    return std::pair{vsel(vsub(a, b), std::array<T, N>{}, mask), mask};
}

template<class T, size_t N>
constexpr auto vpush_lo(std::array<T, N> source, T lane) {
    std::move_backward(source.begin(), source.end() - 1, source.end());
    source.front() = lane;
    return source;
}

template<class T, size_t N>
constexpr auto vpush_hi(std::array<T, N> source, T lane) {
    std::move(source.begin() + 1, source.end(), source.begin());
    source.back() = lane;
    return source;
}

template<unsigned Bits, class T, size_t N>
constexpr std::array<uint8_t, N * Bits / 8> vpack(const std::array<T, N>& source,
                                                  Saturation saturation,
                                                  bool signed_input = std::is_signed_v<T>) {
    static_assert(Bits == 4 || Bits == 8);
    static_assert((N * Bits) % 8 == 0 && sizeof(T) * 8 == 2 * Bits);
    using Signed = std::make_signed_t<T>;
    using Unsigned = std::make_unsigned_t<T>;
    constexpr int mask = (1 << Bits) - 1;
    const int high = signed_input ? mask >> 1 : mask;
    const int low = !signed_input ? 0 :
        (saturation == Saturation::symmetric ? -high : -high - 1);
    std::array<uint8_t, N * Bits / 8> result{};
    for (size_t lane = 0; lane < N; ++lane) {
        const int value = signed_input ? int(std::bit_cast<Signed>(source[lane])) :
            int(std::bit_cast<Unsigned>(source[lane]));
        const int packed = saturation == Saturation::none ? value : std::clamp(value, low, high);
        result[lane * Bits / 8] |= uint8_t((packed & mask) << (lane * Bits % 8));
    }
    return result;
}

template<unsigned Bits, class T, size_t N>
constexpr auto vpack_dynamic(const State& state, const std::array<T, N>& source) {
    return vpack<Bits>(source, state.control.saturation, state.control.pack_sign);
}

template<unsigned Bits, class T, size_t N>
constexpr std::array<T, N * 8 / Bits> vunpack(const std::array<uint8_t, N>& source,
                                             bool signed_input = std::is_signed_v<T>) {
    static_assert(Bits == 4 || Bits == 8);
    static_assert(sizeof(T) * 8 == 2 * Bits);
    constexpr int mask = (1 << Bits) - 1;
    constexpr int sign = 1 << (Bits - 1);
    std::array<T, N * 8 / Bits> result{};
    for (size_t lane = 0; lane < result.size(); ++lane) {
        const int bits = (source[lane * Bits / 8] >> (lane * Bits % 8)) & mask;
        result[lane] = static_cast<T>(signed_input ? (bits ^ sign) - sign : bits);
    }
    return result;
}

template<unsigned Bits, class T, size_t N>
constexpr auto vunpack_dynamic(const State& state, const std::array<uint8_t, N>& source) {
    return vunpack<Bits, T>(source, state.control.unpack_sign);
}

constexpr float bfloat_value(uint16_t bits) {
    return std::bit_cast<float>(uint32_t(bits) << 16);
}

constexpr bool bfloat_less(uint16_t lhs, uint16_t rhs) {
    if (((lhs | rhs) & 0x7fff) == 0) {
        return lhs > rhs;
    }
    return bfloat_value(lhs) < bfloat_value(rhs);
}

constexpr bool bfloat_greater_equal(uint16_t lhs, uint16_t rhs) {
    if (((lhs | rhs) & 0x7fff) == 0) {
        return lhs <= rhs;
    }
    return bfloat_value(lhs) >= bfloat_value(rhs);
}

using VectorBytes = std::array<std::byte, 64>;
using ShuffleMap = std::array<uint8_t, 64>;
inline constexpr uint8_t shuffle_zero = 128;

constexpr VectorBytes vshift(const VectorBytes& low, const VectorBytes& high, unsigned amount) {
    VectorBytes out{};
    if (amount < 64) {
        auto end = std::copy(low.begin() + amount, low.end(), out.begin());
        std::copy_n(high.begin(), amount, end);
    } else if (amount < 128) {
        std::copy(high.begin() + (amount - 64), high.end(), out.begin());
    }
    return out;
}

constexpr VectorBytes vshift_align(const VectorBytes& low, const VectorBytes& high,
                                    unsigned prealignment, unsigned amount) {
    prealignment &= 7;
    if (prealignment == 0 || prealignment > 4 || amount >= 64) {
        return vshift(low, high, amount);
    }
    VectorBytes output{};
    const unsigned low_offset = 2u << prealignment;
    for (unsigned byte = 0; byte < output.size(); ++byte) {
        if (byte + amount >= 64) {
            output[byte] = high[byte + amount - 64];
        } else if (byte + low_offset < 64) {
            output[byte] = low[byte + low_offset];
        }
    }
    return output;
}

constexpr VectorBytes vshuffle(const VectorBytes& a, const VectorBytes& b, const ShuffleMap& map) {
    VectorBytes out{};
    for (size_t i = 0; i < out.size(); ++i) {
        auto source = map[i];
        if (source != shuffle_zero) {
            out[i] = source < 64 ? a[source] : b.at(source - 64);
        }
    }
    return out;
}
} // namespace aie2
