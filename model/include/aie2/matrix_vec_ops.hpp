#pragma once

#include "state.hpp"

#include <algorithm>
#include <type_traits>
#include <variant>

namespace aie2 {
inline void vmov_accumulator(State& state, unsigned destination, unsigned source) {
    if (destination != source) {
        std::ranges::copy(state.accum.cm(source), state.accum.cm(destination).begin());
    }
}

inline void vclr(State& state, unsigned destination) {
    std::ranges::fill(state.accum.cm(destination), std::byte{});
}

struct MatrixConfig {
    bool zero_accumulator;
    unsigned a_mode, b_mode, variant;
    bool signed_y, signed_x, shift16, sub0, sub1, sub2;
    unsigned sub_mask;
};

constexpr MatrixConfig decode_matrix_config(uint32_t word) {
    return {bool(word & 1), (word >> 1) & 3, (word >> 3) & 3, (word >> 5) & 7,
            bool(word & (1 << 8)), bool(word & (1 << 9)), bool(word & (1 << 10)),
            bool(word & (1 << 11)), bool(word & (1 << 12)), bool(word & (1 << 13)),
            word >> 16};
}

template<class Lane, size_t N>
auto combine_matrix_acc(const std::array<Lane, N>& product, const std::array<Lane, N>& first,
                        const std::array<Lane, N>& second, MatrixConfig config,
                        bool subtract_product = false, bool subtract_second = false,
                        bool subtract_first = false) {
    static_assert(sizeof(Lane) == 4 || sizeof(Lane) == 8);
    using Bits = std::make_unsigned_t<Lane>;
    std::array<Lane, N> result{};
    for (size_t lane = 0; lane < result.size(); ++lane) {
        const Bits lhs = config.zero_accumulator ? 0 :
            Bits(first[lane]) << (config.shift16 ? 16 : 0);
        const Bits rhs = Bits(second[lane]);
        const Bits mul = Bits(product[lane]);
        const Bits sum = (config.sub1 != subtract_first ? Bits{0} - lhs : lhs) +
            (config.sub2 != subtract_second ? Bits{0} - rhs : rhs) +
            (config.sub0 != subtract_product ? Bits{0} - mul : mul);
        result[lane] = std::bit_cast<Lane>(sum);
    }
    return result;
}

struct FloatingTerm {
    uint64_t significand;
    int exponent;
    bool negative;
    bool infinite = false;
    bool nan = false;
};

constexpr FloatingTerm fp32_term(uint32_t bits) {
    const unsigned exponent = (bits >> 23) & 255;
    const unsigned fraction = bits & 0x7fffff;
    const bool negative = bits >> 31;
    return {exponent == 0 ? fraction : (0x800000 | fraction), int(std::max(exponent, 1u)) - 127, negative,
            exponent == 255 && fraction == 0, exponent == 255 && fraction != 0};
}

constexpr FloatingTerm signed_fp32_term(uint32_t bits, bool negate) {
    return fp32_term(bits ^ (uint32_t(negate) << 31));
}

constexpr FloatingTerm bfloat_product(uint16_t left, uint16_t right) {
    const auto a = fp32_term(uint32_t(left) << 16);
    const auto b = fp32_term(uint32_t(right) << 16);
    const bool zero = a.significand == 0 || b.significand == 0;
    const bool special = a.infinite || b.infinite || a.nan || b.nan;
    const bool invalid = a.nan || b.nan || (zero && special);
    const auto significand = ((a.significand >> 16) * (b.significand >> 16)) << 9;
    return {significand, a.exponent + b.exponent, !zero && (a.negative != b.negative),
            a.infinite || b.infinite, invalid};
}

constexpr uint64_t shift_nearest_even(uint64_t bits, unsigned shift) {
    if (shift == 0) {
        return bits;
    }
    if (shift >= 64) {
        return 0;
    }
    const auto integral = bits >> shift;
    const auto half = uint64_t{1} << (shift - 1);
    const auto fraction = bits & ((half << 1) - 1);
    return integral + (fraction > half || (fraction == half && (integral & 1)));
}

constexpr FpResult<uint32_t> aligned_fp32_sum_with_status(std::span<const FloatingTerm> terms) {
    int exponent = -512;
    bool positive_inf = false, negative_inf = false;
    bool nan = false;
    for (const auto& term : terms) {
        nan |= term.nan;
        if (term.infinite && !term.nan) {
            (term.negative ? negative_inf : positive_inf) = true;
        }
        if (term.significand != 0) {
            exponent = std::max(exponent, term.exponent);
        }
    }
    nan |= positive_inf && negative_inf;
    if (!nan && (positive_inf || negative_inf)) {
        return {negative_inf ? 0xff800000u : 0x7f800000u, fp_inf};
    }
    int64_t fixed_sum = 0;
    bool lost_bits = false;
    for (const auto& term : terms) {
        if (term.significand == 0) {
            continue;
        }
        const unsigned shift = exponent - term.exponent;
        lost_bits |= shift >= 64 || (term.significand & ((uint64_t{1} << shift) - 1)) != 0;
        const auto magnitude = int64_t(shift_nearest_even(term.significand, shift));
        fixed_sum += term.negative ? -magnitude : magnitude;
    }
    if (fixed_sum == 0) {
        const uint8_t flags = fp_zero | (lost_bits ? fp_tiny : 0);
        return nan ? FpResult<uint32_t>{0x7f800001u, fp_invalid} : FpResult<uint32_t>{0, flags};
    }
    const bool negative = fixed_sum < 0;
    const uint64_t magnitude = negative ? -fixed_sum : fixed_sum;
    const unsigned top = std::bit_width(magnitude) - 1;
    int normalized_exponent = exponent + int(top) - 23;
    uint64_t significand = top >= 23 ? shift_nearest_even(magnitude, top - 23) : magnitude << (23 - top);
    if (significand >= (1u << 24)) {
        significand >>= 1;
        ++normalized_exponent;
    }
    const uint32_t sign = uint32_t(negative) << 31;
    const auto fraction = uint32_t(significand) & 0x7fffff;
    if (nan) {
        const bool in_range = normalized_exponent >= -126 && normalized_exponent <= 127;
        return {sign | 0x7f800000 | (in_range ? fraction : 0u) | 1, fp_invalid};
    }
    if (normalized_exponent < -126) {
        return {sign, fp_zero | fp_tiny};
    }
    if (normalized_exponent > 127) {
        return {sign | 0x7f800000, fp_inf | fp_huge};
    }
    return {sign | (uint32_t(normalized_exponent + 127) << 23) | fraction, 0};
}

constexpr uint32_t aligned_fp32_sum(std::span<const FloatingTerm> terms) {
    return aligned_fp32_sum_with_status(terms).value;
}

template<size_t K>
auto matrix_bfloat_4xKx4_with_status(const std::array<uint16_t, 4 * K>& left,
                                    const std::array<uint16_t, K * 4>& right,
                                    const std::array<uint32_t, 16>& first = {},
                                    const std::array<uint32_t, 16>& second = {},
                                    MatrixConfig config = {}, bool subtract_product = false,
                                    const std::array<bool, K * 4>* selected = nullptr) {
    static_assert(K == 8 || K == 16);
    FpResult<std::array<uint32_t, 16>> output{};
    for (size_t row = 0; row < 4; ++row) {
        for (size_t column = 0; column < 4; ++column) {
            const size_t lane = row * 4 + column;
            std::array<FloatingTerm, K + 2> terms{};
            for (size_t k = 0; k < K; ++k) {
                if (selected && !(*selected)[k * 4 + column]) {
                    continue;
                }
                terms[k] = bfloat_product(left[row * K + k], right[k * 4 + column]);
                terms[k].negative ^= config.sub0 != subtract_product;
            }
            if (!config.zero_accumulator) {
                terms[K] = signed_fp32_term(first[lane] << (config.shift16 ? 16 : 0), config.sub1);
            }
            terms[K + 1] = signed_fp32_term(second[lane], config.sub2);
            const auto sum = aligned_fp32_sum_with_status(terms);
            output.value[lane] = sum.value;
            output.flags |= sum.flags;
        }
    }
    return output;
}

template<size_t K>
auto matrix_bfloat_4xKx4(const std::array<uint16_t, 4 * K>& left,
                        const std::array<uint16_t, K * 4>& right,
                        const std::array<uint32_t, 16>& first = {},
                        const std::array<uint32_t, 16>& second = {},
                        MatrixConfig config = {}, bool subtract_product = false) {
    return matrix_bfloat_4xKx4_with_status<K>(left, right, first, second, config, subtract_product).value;
}

inline auto matrix_bfloat_4x8x4(const std::array<uint16_t, 32>& left,
                                const std::array<uint16_t, 32>& right,
                                const std::array<uint32_t, 16>& first = {},
                                const std::array<uint32_t, 16>& second = {},
                                MatrixConfig config = {}, bool subtract_product = false) {
    return matrix_bfloat_4xKx4<8>(left, right, first, second, config, subtract_product);
}

inline auto combine_matrix_fp32_with_status(const std::array<uint32_t, 16>& first,
                                            const std::array<uint32_t, 16>& second, MatrixConfig config,
                                            bool subtract_first = false, bool subtract_second = false) {
    FpResult<std::array<uint32_t, 16>> output{};
    for (size_t lane = 0; lane < output.value.size(); ++lane) {
        const std::array terms{
            signed_fp32_term(config.zero_accumulator ? 0u : first[lane] << (config.shift16 ? 16 : 0),
                             config.sub1 != subtract_first),
            signed_fp32_term(second[lane], config.sub2 != subtract_second),
        };
        const auto sum = aligned_fp32_sum_with_status(terms);
        output.value[lane] = sum.value;
        output.flags |= sum.flags;
    }
    return output;
}

inline auto combine_matrix_fp32(const std::array<uint32_t, 16>& first,
                                const std::array<uint32_t, 16>& second, MatrixConfig config,
                                bool subtract_first = false, bool subtract_second = false) {
    return combine_matrix_fp32_with_status(first, second, config, subtract_first, subtract_second).value;
}

inline auto matrix_bfloat_elementwise(const std::array<uint16_t, 32>& left,
                                      const std::array<uint16_t, 32>& right,
                                      MatrixConfig config = {},
                                      const std::array<uint32_t, 16>& first = {},
                                      const std::array<uint32_t, 16>& second = {}) {
    FpResult<std::array<uint32_t, 16>> result{};
    for (size_t lane = 0; lane < result.value.size(); ++lane) {
        auto lower = bfloat_product(left[lane], right[lane]);
        auto upper = bfloat_product(left[lane + 16], right[lane + 16]);
        lower.negative ^= config.sub0;
        upper.negative ^= config.sub0;
        const std::array terms{lower, upper,
            signed_fp32_term(config.zero_accumulator ? 0u : first[lane] << (config.shift16 ? 16 : 0), config.sub1),
            signed_fp32_term(second[lane], config.sub2)};
        const auto sum = aligned_fp32_sum_with_status(terms);
        result.value[lane] = sum.value;
        result.flags |= sum.flags;
    }
    return result;
}

template<class Left, size_t N, size_t Y>
auto matrix_complex_8(const std::array<Left, N>& left,
                      const std::array<int16_t, Y>& right, MatrixConfig config) {
    static_assert(N == 16 || N == 32);
    static_assert(N <= Y);
    std::array<int64_t, 16> output{};
    const auto product_term = [&](int64_t a, int64_t b, unsigned mask_bit) {
        const auto product = a * b;
        const bool subtract = ((config.sub_mask >> mask_bit) & 1u) != config.sub0;
        return subtract ? -product : product;
    };
    const auto widen = []<class T>(T element, bool signed_input) -> int64_t {
        return signed_input ? int64_t(element) : std::make_unsigned_t<T>(element);
    };
    const auto component_product = [&](int64_t a, int64_t b, unsigned mask_bit) {
        if constexpr (sizeof(Left) == 4) {
            return product_term(a & 0xffff, b, mask_bit) +
                product_term(a >> 16, b, mask_bit + 2) * 65536;
        } else {
            return product_term(a, b, mask_bit);
        }
    };
    for (size_t lane = 0; lane < 8; ++lane) {
        for (unsigned term = 0; term < N / 16; ++term) {
            const auto index = 2 * (lane + 8 * term);
            const auto ar = widen(left[index], config.signed_x);
            const auto ai = widen(left[index + 1], config.signed_x);
            const auto br = widen(right[index], config.signed_y);
            const auto bi = widen(right[index + 1], config.signed_y);
            const unsigned bit = 2 * term;
            output[2 * lane] += component_product(ar, br, bit) + component_product(ai, bi, bit + 1);
            output[2 * lane + 1] += component_product(ar, bi, bit + 4) + component_product(ai, br, bit + 5);
        }
    }
    return output;
}

inline auto matrix_complex_i16_8x2(const std::array<int16_t, 32>& left,
                                   const std::array<int16_t, 32>& right, MatrixConfig config) {
    return matrix_complex_8(left, right, config);
}

template<size_t K, size_t N, class Element>
auto unpack_sparse_rhs(const std::array<Element, K * N / 2>& data,
                       const std::array<uint64_t, 2>& mask,
                       std::array<bool, K * N>* present = nullptr) {
    if (present) {
        present->fill(false);
    }
    constexpr size_t column_bits = K * sizeof(Element);
    constexpr size_t columns_per_mask = 64 / column_bits;
    constexpr unsigned element_mask = (1u << sizeof(Element)) - 1;
    static_assert(K % 4 == 0 && column_bits * N == 128);
    static_assert(sizeof(Element) == 1 || sizeof(Element) == 2);
    std::array<Element, K * N> result{};
    for (size_t column = 0; column < N; ++column) {
        const auto column_mask = mask[column / columns_per_mask] >> (column_bits * (column % columns_per_mask));
        for (size_t block = 0; block < K / 4; ++block) {
            unsigned lanes = 0;
            for (size_t lane = 0; lane < 4; ++lane) {
                const auto selected = (column_mask >> ((4 * block + lane) * sizeof(Element))) & element_mask;
                lanes |= unsigned(selected != 0) << lane;
            }
            const auto count = std::popcount(lanes);
            if (count > 2) {
                continue;
            }
            size_t packed_row = 2 * block + (count == 1 && lanes >= 4);
            for (size_t lane = 0; lane < 4; ++lane) {
                if (lanes & (1u << lane)) {
                    const size_t index = (4 * block + lane) * N + column;
                    result[index] = data[packed_row++ * N + column];
                    if (present) {
                        (*present)[index] = true;
                    }
                }
            }
        }
    }
    return result;
}

inline auto unpack_sparse_rhs_16x8(const std::array<int8_t, 64>& data,
                                   const std::array<uint64_t, 2>& mask) {
    return unpack_sparse_rhs<16, 8>(data, mask);
}

inline auto unpack_sparse_rhs_i4_32x8(const std::array<uint8_t, 64>& data,
                                      const std::array<uint64_t, 2>& mask,
                                      bool signed_input = true) {
    const auto bytes = unpack_sparse_rhs<32, 4>(data, mask);
    std::array<int8_t, 256> output{};
    for (size_t lane = 0; lane < output.size(); ++lane) {
        const auto bits = (bytes[lane / 2] >> (4 * (lane % 2))) & 15;
        output[lane] = static_cast<int8_t>(signed_input ? (bits ^ 8) - 8 : bits);
    }
    return output;
}

// Row-major operands and output. Callers select the operand packing and shape.
template<class Acc, class Left, class Right, size_t M, size_t K, size_t N>
auto matrix_multiply(const std::array<Left, M*K>& a, const std::array<Right, K*N>& b,
                     std::array<Acc, M*N> accumulator = {}, bool subtract = false) {
    static_assert(std::is_integral_v<Acc>);
    for (size_t i = 0; i < M; ++i) {
        for (size_t j = 0; j < N; ++j) {
            auto& result = accumulator[i*N+j];
            for (size_t k = 0; k < K; ++k) {
                using U = std::make_unsigned_t<Acc>;
                const U product = U(a[i*K+k]) * U(b[k*N+j]);
                const U prior = U(result);
                result = std::bit_cast<Acc>(U(subtract ? prior - product : prior + product));
            }
        }
    }
    return accumulator;
}

template<class Acc, size_t Outputs, size_t Taps, size_t Channels, class Left, size_t X, class Right, size_t Y>
auto matrix_convolution(const std::array<Left, X>& data, const std::array<Right, Y>& coefficients) {
    static_assert(Outputs % Channels == 0 && Outputs + (Taps - 1) * Channels <= X && Taps * Channels <= Y);
    using U = std::make_unsigned_t<Acc>;
    std::array<Acc, Outputs> output{};
    for (size_t lane = 0; lane < Outputs; ++lane) {
        U sum = 0;
        for (size_t tap = 0; tap < Taps; ++tap) {
            const auto offset = tap * Channels;
            sum += U(data[lane + offset]) * U(coefficients[lane % Channels + offset]);
        }
        output[lane] = std::bit_cast<Acc>(sum);
    }
    return output;
}

template<class Acc, size_t Outputs, size_t Terms, class Left, size_t X, class Right, size_t Y>
auto matrix_elementwise(const std::array<Left, X>& left, const std::array<Right, Y>& right) {
    static_assert(Terms * Outputs <= X && Terms * Outputs <= Y);
    using U = std::make_unsigned_t<Acc>;
    std::array<Acc, Outputs> output{};
    for (size_t lane = 0; lane < Outputs; ++lane) {
        U sum = 0;
        for (size_t term = 0; term < Terms; ++term) {
            const auto index = term * Outputs + lane;
            sum += U(left[index]) * U(right[index]);
        }
        output[lane] = std::bit_cast<Acc>(sum);
    }
    return output;
}

template<class Left, class Right, size_t X, size_t Y>
auto matrix_i16_i8_4x4x4_2ch(const std::array<Left, X>& left, const std::array<Right, Y>& right) {
    static_assert(X >= 32 && Y >= 32);
    std::array<int32_t, 32> output{};
    for (size_t channel = 0; channel < 2; ++channel) {
        std::array<Left, 16> a{};
        std::array<Right, 16> b{};
        for (size_t lane = 0; lane < 16; ++lane) {
            a[lane] = left[2 * lane + channel];
            b[lane] = right[2 * lane + channel];
        }
        const auto product = matrix_multiply<int32_t, Left, Right, 4, 4, 4>(a, b);
        for (size_t lane = 0; lane < 16; ++lane) {
            output[2 * lane + channel] = product[lane];
        }
    }
    return output;
}

using MatrixAcc32 = std::array<int32_t, 32>;
using MatrixAcc64 = std::array<int64_t, 16>;
using MatrixIntProduct = std::variant<MatrixAcc32, MatrixAcc64>;
using SparseMask = std::array<uint64_t, 2>;

constexpr unsigned matrix_mode_code(MatrixConfig config) {
    return (config.variant << 5) | (config.b_mode << 3) | (config.a_mode << 1);
}

namespace detail {
template<class T, size_t N>
auto read_matrix_operands(std::span<const std::byte> source) {
    std::array<T, N> values{};
    for (size_t lane = 0; lane < N; ++lane) {
        values[lane] = read_element<T>(source, lane);
    }
    return values;
}

template<unsigned Bits, size_t N>
auto matrix_integer_lanes(std::span<const std::byte> source, bool signed_input) {
    std::array<int64_t, N> result{};
    for (size_t lane = 0; lane < N; ++lane) {
        uint64_t bits;
        if constexpr (Bits == 4) {
            bits = (read_element<uint8_t>(source, lane / 2) >> (4 * (lane % 2))) & 15;
        } else {
            using Storage = std::conditional_t<Bits == 8, uint8_t,
                std::conditional_t<Bits == 16, uint16_t, uint32_t>>;
            bits = read_element<Storage>(source, lane);
        }
        constexpr uint64_t sign = uint64_t{1} << (Bits - 1);
        result[lane] = int64_t(bits) - (signed_input && (bits & sign) ? int64_t(2 * sign) : 0);
    }
    return result;
}
} // namespace detail

// These bits select the integer layouts used by the AIE2 Peano intrinsics.
// Product results include sub_mask, while sub0 and accumulator controls are applied by combine_matrix_acc.
inline MatrixIntProduct matrix_integer_product(MatrixConfig config, std::span<const std::byte> x,
                                                std::span<const std::byte> y,
                                                const SparseMask* sparse = nullptr) {
    using detail::matrix_integer_lanes;
    using detail::read_matrix_operands;
    const auto x_lanes = [&]<unsigned Bits, size_t N>() {
        return matrix_integer_lanes<Bits, N>(x, config.signed_x);
    };
    const auto y_lanes = [&]<unsigned Bits, size_t N>() {
        return matrix_integer_lanes<Bits, N>(y, config.signed_y);
    };
    const auto dense = [&]<class Acc, unsigned X, unsigned Y, size_t M, size_t K, size_t N>() {
        return matrix_multiply<Acc, int64_t, int64_t, M, K, N>(
            x_lanes.template operator()<X, M * K>(), y_lanes.template operator()<Y, K * N>());
    };
    const auto mask = [&]() -> const SparseMask& {
        if (!sparse) {
            throw std::invalid_argument("AIE2 sparse matrix mode requires a mask");
        }
        return *sparse;
    };
    switch (matrix_mode_code(config)) {
    case 0x00: return dense.template operator()<int32_t, 8, 4, 4, 16, 8>();
    case 0x02: return dense.template operator()<int64_t, 32, 16, 4, 2, 4>();
    case 0x08: return dense.template operator()<int32_t, 8, 8, 4, 8, 8>();
    case 0x10: return dense.template operator()<int32_t, 16, 8, 4, 4, 8>();
    case 0x12: return dense.template operator()<int64_t, 16, 8, 2, 8, 8>();
    case 0x18: return dense.template operator()<int32_t, 16, 16, 4, 2, 8>();
    case 0x1a: return dense.template operator()<int64_t, 16, 16, 2, 4, 8>();
    case 0x20: {
        const auto rhs = unpack_sparse_rhs_i4_32x8(read_matrix_operands<uint8_t, 64>(y), mask(), config.signed_y);
        return matrix_multiply<int32_t, int64_t, int8_t, 4, 32, 8>(
            x_lanes.template operator()<8, 128>(), rhs);
    }
    case 0x22:
        config.sub0 = false;
        return matrix_complex_8(read_matrix_operands<int32_t, 16>(x), read_matrix_operands<int16_t, 16>(y), config);
    case 0x28: return matrix_elementwise<int32_t, 32, 2>(
        x_lanes.template operator()<8, 64>(), y_lanes.template operator()<8, 64>());
    case 0x30: return matrix_i16_i8_4x4x4_2ch(
        x_lanes.template operator()<16, 32>(), y_lanes.template operator()<8, 32>());
    case 0x32: return dense.template operator()<int64_t, 16, 8, 4, 8, 4>();
    case 0x38: return matrix_elementwise<int32_t, 32, 1>(
        x_lanes.template operator()<16, 32>(), y_lanes.template operator()<16, 32>());
    case 0x3a: return dense.template operator()<int64_t, 16, 16, 4, 4, 4>();
    case 0x48: return matrix_convolution<int32_t, 32, 4, 8>(
        x_lanes.template operator()<8, 56>(), y_lanes.template operator()<8, 32>());
    case 0x52: {
        const auto packed = unpack_sparse_rhs_16x8(read_matrix_operands<int8_t, 64>(y), mask());
        const auto rhs = matrix_integer_lanes<8, 128>(std::as_bytes(std::span(packed)), config.signed_y);
        return matrix_multiply<int64_t, int64_t, int64_t, 2, 16, 8>(x_lanes.template operator()<16, 32>(), rhs);
    }
    case 0x5a: return matrix_elementwise<int64_t, 16, 2>(
        x_lanes.template operator()<16, 32>(), y_lanes.template operator()<16, 32>());
    case 0x68: return matrix_convolution<int32_t, 32, 8, 4>(
        x_lanes.template operator()<8, 60>(), y_lanes.template operator()<8, 32>());
    case 0x7a: return matrix_convolution<int64_t, 16, 4, 1>(
        x_lanes.template operator()<16, 19>(), y_lanes.template operator()<16, 4>());
    case 0x88: return matrix_convolution<int32_t, 32, 8, 1>(
        x_lanes.template operator()<8, 39>(), y_lanes.template operator()<8, 8>());
    case 0x9a:
        config.sub0 = false;
        return matrix_complex_8(read_matrix_operands<int16_t, 32>(x), read_matrix_operands<int16_t, 32>(y), config);
    case 0xa8: {
        const auto packed = unpack_sparse_rhs_16x8(read_matrix_operands<int8_t, 64>(y), mask());
        const auto rhs = matrix_integer_lanes<8, 128>(std::as_bytes(std::span(packed)), config.signed_y);
        return matrix_multiply<int32_t, int64_t, int64_t, 4, 16, 8>(x_lanes.template operator()<8, 64>(), rhs);
    }
    case 0xba: {
        const auto packed = unpack_sparse_rhs<8, 8>(read_matrix_operands<int16_t, 32>(y), mask());
        const auto rhs = matrix_integer_lanes<16, 64>(std::as_bytes(std::span(packed)), config.signed_y);
        return matrix_multiply<int64_t, int64_t, int64_t, 2, 8, 8>(x_lanes.template operator()<16, 16>(), rhs);
    }
    default: throw std::invalid_argument("AIE2 integer matrix control word");
    }
}

inline FpResult<std::array<uint32_t, 16>> matrix_float_operation(
        MatrixConfig config, std::span<const std::byte> x, std::span<const std::byte> y,
        const std::array<uint32_t, 16>& first = {}, const std::array<uint32_t, 16>& second = {},
        const SparseMask* sparse = nullptr) {
    using detail::read_matrix_operands;
    const auto rhs = read_matrix_operands<uint16_t, 32>(y);
    switch (matrix_mode_code(config)) {
    case 0x1c: return matrix_bfloat_4xKx4_with_status<8>(read_matrix_operands<uint16_t, 32>(x),
                                                      rhs, first, second, config);
    case 0x3c: return matrix_bfloat_elementwise(read_matrix_operands<uint16_t, 32>(x),
                                               rhs, config, first, second);
    case 0x5c: {
        if (!sparse) {
            throw std::invalid_argument("AIE2 sparse floating matrix mode requires a mask");
        }
        std::array<bool, 64> selected{};
        const auto right = unpack_sparse_rhs<16, 4>(rhs, *sparse, &selected);
        return matrix_bfloat_4xKx4_with_status<16>(read_matrix_operands<uint16_t, 64>(x),
                                                  right, first, second, config, false, &selected);
    }
    default: throw std::invalid_argument("AIE2 floating matrix control word");
    }
}
} // namespace aie2
