#pragma once

#include <array>
#include <bit>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <map>
#include <span>
#include <stdexcept>

namespace aie2 {
constexpr uint32_t address_mask = (1u << 20) - 1;

class Word20 {
    uint32_t value_ = 0;
public:
    constexpr Word20() = default;
    constexpr Word20(uint32_t value) : value_(value & address_mask) {}
    constexpr uint32_t value() const { return value_; }
    constexpr int32_t signed_value() const {
        return std::bit_cast<int32_t>((value_ ^ (1u << 19)) - (1u << 19));
    }
};

enum class Rounding : uint8_t {
    floor = 0, ceil = 1, towards_zero = 2, away_from_zero = 3,
    nearest_negative = 8, nearest_positive = 9, nearest_zero = 10,
    nearest_away = 11, nearest_even = 12, nearest_odd = 13,
};
enum class Saturation : uint8_t { none = 0, asymmetric = 1, symmetric = 3 };
enum FpFlag : uint8_t { fp_zero = 1, fp_inf = 2, fp_invalid = 4, fp_tiny = 8, fp_huge = 16 };

constexpr void update_fp_flags(uint8_t& status, uint8_t mask, uint8_t lane_flags) {
    status |= mask & lane_flags;
}

template<class T>
struct FpResult {
    T value;
    uint8_t flags;
};

struct ControlRegs {
    Rounding rounding = Rounding::floor;
    Saturation saturation = Saturation::none;
    bool vadd_sign = false, pack_sign = false, unpack_sign = false;
    bool srs_sign = false, ups_sign = false;
    bool scd_enable = true, mcd_enable = true;
    uint8_t fp_mask = 0, f2i_mask = 0, f2f_mask = 0;
};

struct StatusRegs {
    bool carry = false, srs_overflow = false, ups_overflow = false;
    bool sparse_overflow = false, compression_underflow = false;
    bool ms0 = false;
    uint8_t ss0 = 0, fp_flags = 0, f2i_flags = 0, f2f_flags = 0;
};

struct StreamWord {
    uint32_t value;
    bool last;
};

class VectorRegFile {
    std::array<std::byte, 12 * 64> data_{};
public:
    std::array<std::array<std::byte, 16>, 4> q{};
    auto ql(size_t index) { return std::span(q.at(index)).first(8); }
    auto qh(size_t index) { return std::span(q.at(index)).last(8); }
    auto x(size_t index) {
        if (index >= 12) {
            throw std::out_of_range("AIE2 x register");
        }
        return std::span(data_).subspan(index * 64, 64);
    }
    auto wl(size_t index) { return x(index).first(32); }
    auto wh(size_t index) { return x(index).last(32); }
    auto y(size_t index) {
        if (index < 2 || index > 5) {
            throw std::out_of_range("AIE2 y register");
        }
        return std::span(data_).subspan(index * 128, 128);
    }
};

class AccumRegFile {
    std::array<std::array<std::byte, 128>, 9> data_{};
public:
    auto cm(size_t index) { return std::span(data_.at(index)); }
    auto bm(size_t index, bool high) { return cm(index).subspan(high * 64, 64); }
    auto am(size_t index, bool bm_high, bool am_high) {
        return bm(index, bm_high).subspan(am_high * 32, 32);
    }
};

struct State {
    std::array<uint32_t, 32> r{};
    std::array<Word20, 8> p{}, m{}, dj{}, dn{}, dc{};
    std::array<uint8_t, 4> s{};
    Word20 sp{}, lr{}, ls{}, le{}, pc{}, fc{}, dp{}, core_id{};
    uint32_t lc = 0, lci = 0;
    uint64_t tile_counter = 0;
    bool core_done = false;
    VectorRegFile vector{};
    AccumRegFile accum{};
    ControlRegs control{};
    StatusRegs status{};
    std::array<std::byte, 64 * 1024> local_sram{};
    std::map<uint32_t, uint32_t> tile_registers{};
    std::array<uint8_t, 64> locks{};
    uint64_t lock_overflow = 0, lock_underflow = 0;
    std::deque<std::byte> decompression{};
    // Bytes the reader has moved past the fetched data. Nonzero only while the buffer is empty.
    size_t decompression_overrun = 0;
    bool decompression_position_known = true;
    std::deque<StreamWord> stream{};
    StreamWord stream_last{};
    std::deque<std::array<std::byte, 64>> cascade{};
};

template<class T>
T read_element(std::span<const std::byte> bytes, size_t lane) {
    if (lane >= bytes.size() / sizeof(T)) {
        throw std::out_of_range("AIE2 element read");
    }
    std::array<std::byte, sizeof(T)> bits{};
    auto source = bytes.subspan(lane * sizeof(T), sizeof(T));
    static_assert(std::endian::native == std::endian::little);
    for (size_t i = 0; i < bits.size(); ++i) {
        bits[i] = source[i];
    }
    return std::bit_cast<T>(bits);
}

template<class T>
void write_element(std::span<std::byte> bytes, size_t lane, T value) {
    if (lane >= bytes.size() / sizeof(T)) {
        throw std::out_of_range("AIE2 element write");
    }
    auto bits = std::bit_cast<std::array<std::byte, sizeof(T)>>(value);
    auto target = bytes.subspan(lane * sizeof(T), sizeof(T));
    static_assert(std::endian::native == std::endian::little);
    for (size_t i = 0; i < bits.size(); ++i) {
        target[i] = bits[i];
    }
}
} // namespace aie2
