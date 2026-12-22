#pragma once

#include "state.hpp"

#include <algorithm>

namespace aie2 {
inline void done(State& state) {
    state.core_done = true;
}

constexpr uint8_t instruction_event(unsigned selector) {
    return std::array<uint8_t, 4>{33, 34, 68, 69}.at(selector);
}

inline bool acquire_equal(uint8_t counter, uint8_t expected) {
    return counter == expected;
}

inline bool acquire_at_least(uint8_t& counter, uint8_t amount, bool condition = true) {
    if (!condition) {
        return true;
    }
    if (counter < amount) {
        return false;
    }
    counter -= amount;
    return true;
}

inline void release(uint8_t& counter, int8_t delta, bool condition = true) {
    if (!condition) {
        return;
    }
    counter = uint8_t(counter + delta) & 63;
}

inline void release_lock(State& state, unsigned selector, int8_t delta, bool condition = true) {
    if (!condition) {
        return;
    }
    auto& counter = state.locks.at(selector);
    const int result = counter + delta;
    state.lock_overflow |= uint64_t(result > 63) << selector;
    state.lock_underflow |= uint64_t(result < 0) << selector;
    release(counter, delta);
}

inline void stream_write(State& state, StreamWord word) {
    state.stream.push_back(word);
}

inline bool stream_write_nb(State& state, StreamWord word, bool ready) {
    state.status.ms0 = ready;
    if (ready) {
        stream_write(state, word);
    }
    return ready;
}

inline bool stream_read(State& state, StreamWord& word) {
    if (state.stream.empty()) {
        word = state.stream_last;
        state.status.ss0 = word.last;
        return false;
    }
    word = state.stream.front();
    state.stream.pop_front();
    state.stream_last = word;
    state.status.ss0 = 2 | word.last;
    return true;
}

constexpr uint32_t odd_parity_header(uint32_t fields) {
    return fields | (uint32_t((std::popcount(fields) & 1) == 0) << 31);
}

constexpr uint32_t packet_header(uint32_t destination, uint32_t type,
                                 uint32_t source_column, uint32_t source_row) {
    return odd_parity_header((destination & 31) | ((type & 7) << 12) |
                             ((source_row & 31) << 16) | ((source_column & 127) << 21));
}

constexpr uint32_t control_packet_header(uint32_t address, uint32_t words, uint32_t operation,
                                         uint32_t response) {
    return odd_parity_header((address & 0xfffff) | (((words - 1) & 3) << 20) |
                             ((operation & 3) << 22) | ((response & 31) << 24));
}

using CascadeWord = std::array<std::byte, 64>;
inline constexpr unsigned cascade_capacity = 2;

inline bool cascade_write(State& state, const CascadeWord& word) {
    if (!state.control.mcd_enable) {
        return true;
    }
    if (state.cascade.size() == cascade_capacity) {
        return false;
    }
    state.cascade.push_back(word);
    return true;
}

inline bool cascade_read(State& state, CascadeWord& word) {
    if (!state.control.scd_enable) {
        word.fill(std::byte{0});
        return true;
    }
    if (state.cascade.empty()) {
        return false;
    }
    word = state.cascade.front();
    state.cascade.pop_front();
    return true;
}

inline bool cascade_read_half(State& state, unsigned destination, bool high) {
    auto both = state.accum.cm(destination);
    CascadeWord word{};
    if (!cascade_read(state, word)) {
        return false;
    }
    std::ranges::fill(both, std::byte{0});
    std::ranges::copy(word, both.begin() + (high ? word.size() : 0));
    return true;
}
} // namespace aie2
