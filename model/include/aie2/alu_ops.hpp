#pragma once

#include "state.hpp"

#include <optional>

namespace aie2 {
struct ScalarResult {
    uint32_t value;
    bool carry;
};

constexpr ScalarResult add(uint32_t a, uint32_t b, bool carry = false) {
    const uint64_t sum = uint64_t(a) + uint64_t(b) + carry;
    return {uint32_t(sum), bool(sum >> 32)};
}

constexpr ScalarResult sub(uint32_t a, uint32_t b, bool borrow = false) {
    const uint64_t rhs = uint64_t(b) + borrow;
    return {uint32_t(a - rhs), a < rhs};
}

constexpr uint32_t mul(uint32_t a, uint32_t b) { return a * b; }
constexpr uint32_t abs_bits(uint32_t value) {
    return value & 0x80000000u ? 0u - value : value;
}
constexpr ScalarResult abs_scalar(uint32_t value) {
    return {abs_bits(value), bool(value & 0x80000000u)};
}
constexpr unsigned clz(uint32_t value) { return std::countl_zero(value); }
constexpr unsigned clb(uint32_t value) {
    return clz(value & 0x80000000u ? ~value : value);
}

constexpr uint32_t lshl(uint32_t value, int32_t amount) {
    const auto shift = uint32_t(amount);
    return amount < 0 ? value >> ((0u - shift) & 31u) : value << (shift & 31u);
}

constexpr uint32_t ashl(uint32_t value, int32_t amount) {
    if (amount >= 0) {
        return lshl(value, amount);
    }
    const auto shift = (0u - uint32_t(amount)) & 31u;
    return std::bit_cast<uint32_t>(std::bit_cast<int32_t>(value) >> shift);
}

struct DivisionStep {
    uint32_t remainder, quotient;
};

constexpr DivisionStep divs(uint32_t remainder, uint32_t quotient, uint32_t divisor) {
    const uint32_t shifted = (remainder << 1) | (quotient >> 31);
    const bool subtract = shifted >= divisor;
    return {shifted - (subtract ? divisor : 0), (quotient << 1) | subtract};
}

template<unsigned Bits, bool Signed>
constexpr uint32_t extend(uint32_t value) {
    static_assert(Bits > 0 && Bits < 32);
    constexpr uint32_t sign = 1u << (Bits - 1);
    value &= (sign << 1) - 1;
    if constexpr (Signed) {
        value = (value ^ sign) - sign;
    }
    return value;
}

constexpr uint32_t select(bool condition, uint32_t yes, uint32_t no) {
    return condition ? yes : no;
}

inline constexpr unsigned branch_delay_packets = 5;

constexpr Word20 next_loop_packet(State& state, unsigned packet_bytes) {
    if (state.pc.value() == state.le.value() && state.lc > 1) {
        --state.lc;
        return state.ls;
    }
    return state.pc.value() + packet_bytes;
}

struct DecrementBranch {
    ScalarResult counter;
    bool taken;
};

constexpr DecrementBranch jnzd(uint32_t counter) {
    return {add(counter, 0xffffffffu), counter != 0};
}

enum class BranchKind { jump, call, return_to_link };

struct Branch {
    BranchKind kind;
    Word20 target{};
};

class ControlFlow {
    State& state_;
    std::optional<Branch> pending_;
    unsigned remaining_ = 0;

public:
    explicit ControlFlow(State& state) : state_(state) {}

    void retire_packet(unsigned packet_bytes, std::optional<Branch> branch = std::nullopt) {
        if (branch && pending_) {
            throw std::invalid_argument("AIE2 branch within a pending branch delay");
        }
        if (packet_bytes < 2 || packet_bytes > 16 || packet_bytes % 2 != 0) {
            throw std::out_of_range("AIE2 packet length");
        }
        const Word20 following = state_.pc.value() + packet_bytes;
        if (branch) {
            if (branch->kind == BranchKind::return_to_link) {
                branch->target = state_.lr;
            }
            pending_ = branch;
            remaining_ = branch_delay_packets;
        } else if (pending_ && --remaining_ == 0) {
            if (pending_->kind == BranchKind::call) {
                state_.lr = following;
            }
            state_.pc = pending_->target;
            pending_.reset();
            return;
        }
        state_.pc = pending_ ? following : next_loop_packet(state_, packet_bytes);
    }
};

} // namespace aie2
