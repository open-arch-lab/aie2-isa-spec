#pragma once

#include "state.hpp"
#include "vec_mv_ops.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <optional>
#include <type_traits>

namespace aie2 {

constexpr Word20 step_1d(Word20 pointer, Word20 increment) {
    return pointer.value() + increment.value();
}

struct Dimension {
    Word20 count, limit, jump;
};

constexpr bool advance_dimension(Dimension& dimension) {
    // Legal programs keep count <= limit. Above it 8845HS silicon also wraps (section 5.1.2).
    if (dimension.count.value() >= dimension.limit.value()) {
        dimension.count = 0;
        return true;
    }
    dimension.count = dimension.count.value() + 1;
    return false;
}

constexpr Word20 step_2d(Word20 pointer, Word20 ordinary_increment, Dimension& inner) {
    return step_1d(pointer, advance_dimension(inner) ? inner.jump : ordinary_increment);
}

constexpr Word20 step_3d(Word20 pointer, Word20 ordinary_increment,
                         Dimension& inner, Dimension& outer) {
    if (!advance_dimension(inner)) {
        return step_1d(pointer, ordinary_increment);
    }
    return step_1d(pointer, advance_dimension(outer) ? outer.jump : inner.jump);
}

inline void step_2d(State& state, unsigned pointer, unsigned dimension) {
    Dimension inner{state.dc.at(dimension), state.dn.at(dimension), state.m.at(dimension)};
    state.p.at(pointer) = step_2d(state.p.at(pointer), state.dj.at(dimension), inner);
    state.dc[dimension] = inner.count;
}

inline void step_3d(State& state, unsigned pointer, unsigned dimension) {
    if (dimension >= 4) {
        throw std::out_of_range("AIE2 3D dimension register index");
    }
    const auto upper = dimension + 4;
    Dimension inner{state.dc[dimension], state.dn[dimension], state.dj[upper]};
    Dimension outer{state.dc[upper], state.dn[upper], state.m[dimension]};
    state.p.at(pointer) = step_3d(state.p.at(pointer), state.dj[dimension], inner, outer);
    state.dc[dimension] = inner.count;
    state.dc[upper] = outer.count;
}

// Data-memory windows used by the toolchain (mlir-aie AIETargetModel, Peano linker
// script): the S/W/N/E memory modules start at 0x40000/0x50000/0x60000/0x70000 and
// the core's own (east) module is E. AM020 instead lists an AGU range of
// 0x00000..0x3FFFF; measured on 8845HS silicon, that range aliases the windows above
// (address A accesses A ^ 0x40000) and sets DM_ADDRESS_OUT_OF_RANGE (spec 1.2.1).
// The model holds only the local module: it accepts the E window and, for
// compatibility with existing callers, plain module offsets 0x00000..0x0FFFF. That
// second path is a model convenience, not hardware behavior: on silicon
// 0x00000..0x0FFFF reaches the south module, and the local alias is 0x30000..0x3FFFF.
constexpr uint32_t memory_module_size = 0x10000;
constexpr uint32_t local_memory_base = 0x70000;

constexpr size_t local_memory_offset(Word20 address) {
    const uint32_t value = address.value();
    if (value >= local_memory_base && value < local_memory_base + memory_module_size) {
        return value - local_memory_base;
    }
    if (value < memory_module_size) {
        return value;
    }
    throw std::out_of_range("AIE2 address outside the modeled local data memory");
}

template<class T>
T load_local(const State& state, Word20 address) {
    std::span bytes(state.local_sram);
    size_t offset = local_memory_offset(address);
    if (offset > bytes.size() - sizeof(T)) {
        throw std::out_of_range("load outside modeled tile SRAM");
    }
    return read_element<T>(bytes.subspan(offset, sizeof(T)), 0);
}

template<class T>
void store_local(State& state, Word20 address, T value) {
    std::span bytes(state.local_sram);
    size_t offset = local_memory_offset(address);
    if (offset > bytes.size() - sizeof(T)) {
        throw std::out_of_range("store outside modeled tile SRAM");
    }
    write_element<T>(bytes.subspan(offset, sizeof(T)), 0, value);
}

template<class T>
constexpr Word20 agu_access_address(Word20 address) {
    static_assert(std::has_single_bit(sizeof(T)) && sizeof(T) <= 32);
    return address.value() & ~uint32_t(sizeof(T) - 1);
}

template<class T>
T load_agu(const State& state, Word20 address) {
    return load_local<T>(state, agu_access_address<T>(address));
}

template<class T>
void store_agu(State& state, Word20 address, T value) {
    store_local(state, agu_access_address<T>(address), value);
}

inline void spadd(State& state, int32_t offset) {
    state.sp = step_1d(state.sp, offset);
}

template<class T>
T load_stack(const State& state, int32_t offset) {
    return load_agu<T>(state, step_1d(state.sp, offset));
}

template<class T>
void store_stack(State& state, int32_t offset, T value) {
    store_agu(state, step_1d(state.sp, offset), value);
}

constexpr uint32_t tile_register_offset(Word20 address) {
    constexpr uint32_t tm_base = 0x80000;
    if (address.value() < tm_base || (address.value() & 3) != 0) {
        throw std::out_of_range("AIE2 tile-mapped word address");
    }
    return address.value() - tm_base;
}

inline uint32_t lda_tm(const State& state, Word20 address) {
    const auto offset = tile_register_offset(address);
    if (offset == 0x340f8) {
        return static_cast<uint32_t>(state.tile_counter);
    }
    if (offset == 0x340fc) {
        return static_cast<uint32_t>(state.tile_counter >> 32);
    }
    return state.tile_registers.at(offset);
}

inline void st_tm(State& state, Word20 address, uint32_t value) {
    state.tile_registers.at(tile_register_offset(address)) = value;
}

template<class T>
T load_post_1d(const State& state, Word20& pointer, Word20 increment) {
    const auto value = load_agu<T>(state, pointer);
    pointer = step_1d(pointer, increment);
    return value;
}

template<class T>
T load_post_2d(State& state, unsigned pointer, unsigned dimension) {
    const auto value = load_agu<T>(state, state.p.at(pointer));
    step_2d(state, pointer, dimension);
    return value;
}

template<class T>
T load_post_3d(State& state, unsigned pointer, unsigned dimension) {
    const auto value = load_agu<T>(state, state.p.at(pointer));
    step_3d(state, pointer, dimension);
    return value;
}

template<class T>
void store_post_1d(State& state, Word20& pointer, Word20 increment, T value) {
    store_agu(state, pointer, value);
    pointer = step_1d(pointer, increment);
}

template<class T>
void store_post_2d(State& state, unsigned pointer, unsigned dimension, T value) {
    if (dimension >= state.dc.size()) {
        throw std::out_of_range("AIE2 2D dimension register index");
    }
    store_agu(state, state.p.at(pointer), value);
    step_2d(state, pointer, dimension);
}

template<class T>
void store_post_3d(State& state, unsigned pointer, unsigned dimension, T value) {
    if (dimension >= 4) {
        throw std::out_of_range("AIE2 3D dimension register index");
    }
    store_agu(state, state.p.at(pointer), value);
    step_3d(state, pointer, dimension);
}

enum class GatherElement : unsigned { bits16 = 2, bits32 = 4, bits64 = 8 };

inline std::array<std::byte, 32> vldb_4x(std::span<const std::byte> memory,
                                        const std::array<Word20, 8>& addresses,
                                        GatherElement element, bool high) {
    std::array<std::byte, 32> result{};
    for (unsigned lane = 0; lane < 4; ++lane) {
        const auto address = unsigned(local_memory_offset(addresses[(high ? 4 : 0) + lane]));
        const unsigned aligned = (address & ~31u) + 16 * (lane & 1u);
        const unsigned byte_offset = (address & 31u & ~(2 * unsigned(element) - 1)) >> 1;
        const unsigned count = std::min(8u, 16u - byte_offset);
        if (aligned + byte_offset + count > memory.size()) {
            throw std::out_of_range("AIE2 gather outside modeled tile SRAM");
        }
        std::copy_n(memory.begin() + aligned + byte_offset, count, result.begin() + 8 * lane);
    }
    return result;
}

// Fetched bytes not read yet. Negative once the reader has moved past the fetched data.
inline ptrdiff_t compression_level(const State& state) {
    return ptrdiff_t(state.decompression.size()) - ptrdiff_t(state.decompression_overrun);
}

inline void compression_fill(State& state, Word20& pointer) {
    constexpr size_t block_size = 32;
    // Capacity and refill condition from section 5.5.2, measured on 8845HS silicon:
    // a 32 B block is fetched only while at most 288 B are buffered. A reader one full turn ahead
    // of the fetched data looks like a full buffer. That was measured at -320 B only, and the rest
    // of the range down to -351 B is inferred.
    constexpr ptrdiff_t buffer_capacity = 320;
    const auto room = (buffer_capacity - compression_level(state)) % (2 * buffer_capacity);
    if (room < ptrdiff_t(block_size)) {
        return;
    }
    const auto word_address = local_memory_offset(pointer.value() & ~uint32_t(block_size - 1));
    if (word_address > state.local_sram.size() - block_size) {
        throw std::out_of_range("AIE2 compression fetch exceeds tile SRAM");
    }
    const auto data = std::span(state.local_sram).subspan(word_address, block_size);
    const size_t passed = std::min(state.decompression_overrun, block_size);
    state.decompression_overrun -= passed;
    state.decompression.insert(state.decompression.end(), data.begin() + passed, data.end());
    pointer = step_1d(pointer, block_size);
}

inline void compression_consume(State& state, size_t bytes) {
    auto& fifo = state.decompression;
    const size_t buffered = std::min(bytes, fifo.size());
    fifo.erase(fifo.begin(), fifo.begin() + buffered);
    state.decompression_overrun += bytes - buffered;
}

constexpr Word20 advance_dp(Word20 dp, uint32_t record_bytes) {
    return (dp.value() + record_bytes + 3) & ~uint32_t{3};
}

inline void compression_reset(State& state, Word20& pointer) {
    const auto next = pointer;
    state.decompression.clear();
    state.decompression_overrun = 0;
    compression_fill(state, pointer);
    state.dp = next;
    state.decompression_position_known = true;
    const size_t offset = next.value() & 0x1c;
    state.decompression.erase(state.decompression.begin(), state.decompression.begin() + offset);
}

// At this level and below a read leaves srCompr_uf unchanged, although its data is not valid.
constexpr ptrdiff_t compression_underflow_floor = -32;

inline std::optional<std::array<std::byte, 32>> compression_read(State& state, Word20& pointer,
                                                                  bool pop) {
    auto& fifo = state.decompression;
    const auto buffered = compression_level(state);
    compression_fill(state, pointer);
    if (!state.decompression_position_known) {
        return std::nullopt;
    }
    constexpr ptrdiff_t mask_size = sizeof(uint32_t);
    if (buffered < mask_size) {
        state.status.compression_underflow |= buffered > compression_underflow_floor;
        state.decompression_position_known = !pop;
        return std::nullopt;
    }
    uint32_t mask = 0;
    for (unsigned byte = 0; byte < mask_size; ++byte) {
        mask |= std::to_integer<uint32_t>(fifo[byte]) << (8 * byte);
    }
    const ptrdiff_t consumed = (mask_size + std::popcount(mask) + 3) & ~ptrdiff_t{3};
    const bool underflow = buffered < consumed;
    state.status.compression_underflow |= underflow;
    std::array<std::byte, 32> output{};
    size_t index = mask_size;
    if (!underflow) {
        for (unsigned byte = 0; byte < output.size(); ++byte) {
            if (mask & (uint32_t{1} << byte)) {
                output[byte] = fifo[index++];
            }
        }
    }
    if (pop) {
        compression_consume(state, consumed);
        state.dp = advance_dp(state.dp, mask_size + std::popcount(mask));
    }
    if (underflow) {
        return std::nullopt;
    }
    return output;
}

enum class SparseElement { i4, i8, i16 };

struct SparseBlock {
    uint64_t mask;
    std::array<int8_t, 32> data;
    bool overflow;
};

// Bytes of a sparse record before padding. A payload that pads to 64 bytes counts as zero.
constexpr uint32_t sparse_record_bytes(uint64_t mask) {
    const uint32_t selected = std::popcount(mask);
    return sizeof(mask) + selected - (selected > 60 ? 64 : 0);
}

inline SparseBlock sparse_pop(std::span<const std::byte>& stream, SparseElement element) {
    constexpr size_t mask_size = sizeof(uint64_t);
    if (stream.size() < mask_size) {
        throw std::out_of_range("sparse stream underflow");
    }
    SparseBlock block{read_element<uint64_t>(stream, 0), {}, false};
    const size_t block_size = (sparse_record_bytes(block.mask) + 3) & ~size_t{3};
    if (stream.size() < block_size) {
        throw std::out_of_range("sparse stream underflow");
    }
    const unsigned width = element == SparseElement::i16 ? 2 : 1;
    const unsigned group_bits = 4 * width;
    const unsigned lane_mask = (1u << width) - 1u;
    const unsigned group_mask = (1u << group_bits) - 1u;
    size_t offset = mask_size;
    for (unsigned bit = 0; bit < 64; bit += group_bits) {
        const auto selected = unsigned((block.mask >> bit) & group_mask);
        unsigned lanes = 0;
        for (unsigned input = 0; input < 4; ++input) {
            if ((selected >> (input * width)) & lane_mask) {
                lanes |= 1u << input;
            }
        }
        const auto count = std::popcount(lanes);
        if (count > 2) {
            block.overflow = true;
            continue;
        }
        unsigned output = bit / 2;
        if (count == 1 && lanes >= 4) {
            output += width;
        }
        for (unsigned input = 0; input < 4; ++input) {
            const auto selected_bytes = (selected >> (input * width)) & lane_mask;
            if (selected_bytes == 0) {
                continue;
            }
            for (unsigned byte = 0; byte < width; ++byte) {
                if (selected_bytes & (1u << byte)) {
                    block.data[output + byte] = read_element<int8_t>(stream, offset++);
                }
            }
            output += width;
        }
    }
    stream = stream.subspan(block_size);
    return block;
}

inline SparseBlock sparse_pop_8(std::span<const std::byte>& stream) {
    return sparse_pop(stream, SparseElement::i8);
}

inline std::optional<SparseBlock> sparse_read(State& state, std::span<const std::byte>& stream,
                                               SparseElement element, bool pop) {
    auto remaining = stream;
    try {
        const auto block = sparse_pop(remaining, element);
        state.status.sparse_overflow |= block.overflow;
        if (pop) {
            stream = remaining;
        }
        return block;
    } catch (const std::out_of_range&) {
        state.status.compression_underflow = true;
        return std::nullopt;
    }
}

inline std::optional<SparseBlock> sparse_read(State& state, Word20& pointer,
                                              SparseElement element, bool pop) {
    auto& fifo = state.decompression;
    constexpr size_t mask_size = sizeof(uint64_t);
    constexpr size_t max_block_size = mask_size + 64;
    std::array<std::byte, max_block_size> block{};
    const size_t buffered = std::min(fifo.size(), block.size());
    const bool below_floor = compression_level(state) <= compression_underflow_floor;
    std::copy_n(fifo.begin(), buffered, block.begin());
    compression_fill(state, pointer);
    if (!state.decompression_position_known) {
        return std::nullopt;
    }
    if (below_floor) {
        state.decompression_position_known = !pop;
        return std::nullopt;
    }
    // Both 64- and 68-byte aligned windows can hold this probe's data.
    // On AIE2 a window of 64 bytes still sets the sparse underflow flag.
    state.status.compression_underflow |= buffered <= 64;
    std::span<const std::byte> bytes(block.data(), buffered);
    const auto result = sparse_read(state, bytes, element, pop);
    if (pop && buffered < mask_size) {
        state.decompression_position_known = false;
    }
    if (pop && buffered >= mask_size) {
        const auto mask = read_element<uint64_t>(block, 0);
        const size_t consumed = (sparse_record_bytes(mask) + 3) & ~size_t{3};
        compression_consume(state, consumed);
        state.dp = advance_dp(state.dp, sparse_record_bytes(mask));
    }
    return result;
}

constexpr int64_t rounded_shift(int64_t value, unsigned shift, Rounding mode) {
    if (shift == 0) {
        return value;
    }
    if (shift > 63) {
        throw std::out_of_range("SRS modeled shifts are 0 through 63");
    }
    const auto floor = value >> shift;
    const auto remainder = uint64_t(value) & ((uint64_t{1} << shift) - 1);
    const auto half = uint64_t{1} << (shift - 1);
    if (remainder == 0) {
        return floor;
    }
    bool increment;
    switch (mode) {
    case Rounding::floor: return floor;
    case Rounding::ceil: return floor + 1;
    case Rounding::towards_zero: return floor + (value < 0);
    case Rounding::away_from_zero: return floor + (value > 0);
    case Rounding::nearest_negative: increment = false; break;
    case Rounding::nearest_positive: increment = true; break;
    case Rounding::nearest_zero: increment = value < 0; break;
    case Rounding::nearest_away: increment = value >= 0; break;
    case Rounding::nearest_even: increment = (floor & 1) != 0; break;
    case Rounding::nearest_odd: increment = (floor & 1) == 0; break;
    default: throw std::invalid_argument("reserved AIE2 rounding mode");
    }
    return floor + (remainder > half || (remainder == half && increment));
}

constexpr uint16_t fp32_to_bfloat(uint32_t bits, Rounding rounding) {
    const auto magnitude = bits & 0x7fffffffu;
    if (magnitude >= 0x7f800000u) {
        const auto high = uint16_t(bits >> 16);
        // NaN 截断后必须保留非零尾数，无穷保持原值。
        return magnitude > 0x7f800000u && (high & 0x7f) == 0 ? uint16_t(high | 1) : high;
    }
    const bool negative = (bits >> 31) != 0;
    const auto type_signed_bits = negative ? -int64_t(magnitude) : int64_t(magnitude);
    const auto result = rounded_shift(type_signed_bits, 16, rounding);
    return uint16_t(negative ? (0x8000 | -result) : result);
}

constexpr FpResult<uint16_t> fp32_to_bfloat_with_status(uint32_t bits, Rounding rounding) {
    const uint16_t result = fp32_to_bfloat(bits, rounding);
    const auto input = bits & 0x7fffffffu;
    const auto magnitude = result & 0x7fffu;
    uint8_t flags = 0;
    if (input > 0x7f800000u) {
        flags = fp_invalid;
    } else if (magnitude == 0x7f80) {
        flags = fp_inf | (input < 0x7f800000u ? fp_huge : 0);
    } else if (magnitude == 0) {
        flags = fp_zero | (input != 0 ? fp_tiny : 0);
    }
    return {result, flags};
}

inline auto vlda_conv(const State& state, Word20 address) {
    const auto packed = load_agu<std::array<uint16_t, 16>>(state, address);
    std::array<uint32_t, 16> converted{};
    for (size_t lane = 0; lane < converted.size(); ++lane) {
        converted[lane] = uint32_t(packed[lane]) << 16;
    }
    return converted;
}

inline void vst_conv(State& state, Word20 address, const std::array<uint32_t, 16>& source) {
    std::array<uint16_t, 16> packed{};
    uint8_t flags = 0;
    for (size_t lane = 0; lane < packed.size(); ++lane) {
        const auto value = fp32_to_bfloat_with_status(source[lane], state.control.rounding);
        packed[lane] = value.value;
        flags |= value.flags;
    }
    store_agu(state, address, packed);
    update_fp_flags(state.status.f2f_flags, state.control.f2f_mask, flags);
}

template<unsigned Bits, class T>
auto vldb_unpack(const State& state, Word20 address) {
    return vunpack<Bits, T>(load_agu<std::array<uint8_t, 32>>(state, address));
}

template<unsigned Bits, class T>
auto vldb_unpack_dynamic(const State& state, Word20 address) {
    return vunpack_dynamic<Bits, T>(state, load_agu<std::array<uint8_t, 32>>(state, address));
}

template<unsigned Bits, class T, size_t N>
void vst_pack(State& state, Word20 address, const std::array<T, N>& source) {
    store_agu(state, address, vpack<Bits>(source, state.control.saturation));
}

template<unsigned Bits, class T, size_t N>
void vst_pack_dynamic(State& state, Word20 address, const std::array<T, N>& source) {
    store_agu(state, address, vpack_dynamic<Bits>(state, source));
}

inline int32_t bfloat_floor(uint16_t bits, int shift) {
    shift = ((shift & 63) ^ 32) - 32;
    const double value = std::ldexp(double(std::bit_cast<float>(uint32_t(bits) << 16)), shift);
    constexpr auto low = std::numeric_limits<int32_t>::min();
    constexpr auto high = std::numeric_limits<int32_t>::max();
    if (std::isnan(value) || value >= high) {
        return high;
    }
    if (value <= low) {
        return low;
    }
    return static_cast<int32_t>(std::floor(value));
}

inline FpResult<int32_t> bfloat_floor_with_status(uint16_t bits, int shift) {
    shift = ((shift & 63) ^ 32) - 32;
    const auto value = std::ldexp(double(std::bit_cast<float>(uint32_t(bits) << 16)), shift);
    const auto result = bfloat_floor(bits, shift);
    uint8_t flags = 0;
    if (std::isnan(value)) {
        flags = fp_invalid;
    } else if (value >= 2147483648.0 || value < -2147483648.0) {
        flags = fp_huge;
    } else if (result == 0) {
        flags = fp_zero | ((bits & 0x7fff) != 0 ? fp_tiny : 0);
    }
    return {result, flags};
}

template<class T>
struct ConversionResult {
    T value;
    bool overflow;
};

template<class Output>
constexpr ConversionResult<Output> srs_with_status(int64_t value, unsigned shift, Rounding rounding,
                                                 Saturation saturation) {
    static_assert(std::is_integral_v<Output> && sizeof(Output) <= 4);
    shift &= 63;
    auto low = int64_t(std::numeric_limits<Output>::min());
    const auto high = int64_t(std::numeric_limits<Output>::max());
    if constexpr (std::is_signed_v<Output>) {
        if (saturation == Saturation::symmetric) {
            low = -high;
        }
    }
    if (shift >= 60) {
        const unsigned left = 64 - shift;
        const auto factor = int64_t{1} << left;
        const bool overflow = value < low / factor || value > high / factor;
        if (saturation != Saturation::none && overflow) {
            return {static_cast<Output>(value < 0 ? low : high), true};
        }
        using Unsigned = std::make_unsigned_t<Output>;
        const auto shifted = static_cast<Unsigned>(uint64_t(value) << left);
        return {std::bit_cast<Output>(shifted), overflow};
    }
    auto result = rounded_shift(value, shift, rounding);
    const bool overflow = result < low || result > high || (std::is_unsigned_v<Output> && value < 0);
    if (saturation != Saturation::none) {
        result = std::clamp(result, low, high);
    }
    return {static_cast<Output>(result), overflow};
}

template<class Output>
constexpr Output srs(int64_t value, unsigned shift, Rounding rounding, Saturation saturation) {
    return srs_with_status<Output>(value, shift, rounding, saturation).value;
}

template<class Output, class Input>
constexpr Output ups(Input value, unsigned shift) {
    static_assert(std::is_integral_v<Input> && std::is_integral_v<Output>);
    using Unsigned = std::make_unsigned_t<Output>;
    if (shift >= std::numeric_limits<Unsigned>::digits) {
        throw std::out_of_range("UPS shift outside accumulator width");
    }
    return std::bit_cast<Output>(Unsigned(uint64_t(Unsigned(value)) << shift));
}

template<class Output, class Input>
constexpr ConversionResult<Output> ups_with_status(Input value, unsigned shift,
                                                     Saturation saturation) {
    static_assert(std::is_signed_v<Output> && std::is_integral_v<Input>);
    static_assert(sizeof(Input) < sizeof(Output) && sizeof(Output) <= sizeof(uint64_t));
    using Unsigned = std::make_unsigned_t<Output>;
    constexpr auto width = std::numeric_limits<Unsigned>::digits;
    const bool negative = std::is_signed_v<Input> && value < 0;
    const auto bits = static_cast<Unsigned>(value);
    const auto magnitude = negative ? Unsigned(0) - bits : bits;
    const auto limit = Unsigned(std::numeric_limits<Output>::max()) + Unsigned(negative);
    shift &= 63;
    const bool excess = magnitude > (uint64_t(limit) >> shift);
    if (saturation != Saturation::none && excess) {
        const auto bounded = negative ? Unsigned(0) - limit : limit;
        return {std::bit_cast<Output>(bounded), true};
    }
    const auto shifted = shift < width ? Unsigned(uint64_t(bits) << shift) : Unsigned(0);
    return {std::bit_cast<Output>(shifted), excess};
}

constexpr ConversionResult<int32_t> ups32(int16_t value, unsigned shift, Saturation saturation) {
    return ups_with_status<int32_t>(value, shift, saturation);
}

constexpr ConversionResult<uint32_t> ups32(uint16_t value, unsigned shift, Saturation saturation) {
    const auto result = ups_with_status<int32_t>(value, shift, saturation);
    return {std::bit_cast<uint32_t>(result.value), result.overflow};
}

template<class Acc, class Input, size_t N>
auto vups(State& state, const std::array<Input, N>& data, unsigned shift,
          std::optional<bool> signed_input = std::nullopt) {
    using Signed = std::make_signed_t<Input>;
    using Unsigned = std::make_unsigned_t<Input>;
    const bool sign = signed_input.value_or(state.control.ups_sign);
    std::array<Acc, N> result{};
    for (size_t lane = 0; lane < N; ++lane) {
        const auto converted = sign ? ups_with_status<Acc>(std::bit_cast<Signed>(data[lane]), shift, state.control.saturation)
            : ups_with_status<Acc>(std::bit_cast<Unsigned>(data[lane]), shift, state.control.saturation);
        result[lane] = converted.value;
        state.status.ups_overflow |= converted.overflow;
    }
    return result;
}

template<class Acc, class Input, size_t N>
auto vlda_ups(State& state, Word20 address, unsigned shift,
              std::optional<bool> signed_input = std::nullopt) {
    return vups<Acc>(state, load_agu<std::array<Input, N>>(state, address), shift, signed_input);
}

template<class Output, class Acc, size_t N>
auto vsrs(State& state, const std::array<Acc, N>& data, unsigned shift,
          std::optional<bool> signed_output = std::nullopt) {
    using Signed = std::make_signed_t<Output>;
    using Unsigned = std::make_unsigned_t<Output>;
    static_assert(std::is_signed_v<Acc> && sizeof(Acc) > sizeof(Output));
    const bool sign = signed_output.value_or(state.control.srs_sign);
    const auto round = state.control.rounding;
    const auto sat = state.control.saturation;
    std::array<Unsigned, N> result{};
    for (size_t lane = 0; lane < N; ++lane) {
        if (sign) {
            const auto converted = srs_with_status<Signed>(data[lane], shift, round, sat);
            result[lane] = std::bit_cast<Unsigned>(converted.value);
            state.status.srs_overflow |= converted.overflow;
        } else {
            const auto converted = srs_with_status<Unsigned>(data[lane], shift, round, sat);
            result[lane] = converted.value;
            state.status.srs_overflow |= converted.overflow;
        }
    }
    return result;
}

template<class Output, class Acc, size_t N>
void vst_srs(State& state, Word20 address, const std::array<Acc, N>& data, unsigned shift,
             std::optional<bool> signed_output = std::nullopt) {
    store_agu(state, address, vsrs<Output>(state, data, shift, signed_output));
}

} // namespace aie2
