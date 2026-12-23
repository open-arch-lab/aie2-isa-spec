#pragma once

#include "agu_mem_ops.hpp"
#include "alu_ops.hpp"

#include <algorithm>
#include <initializer_list>
#include <optional>

namespace aie2 {

enum class ScalarOpcode {
    add, adc, add_nc, sub, sbc, mul, abs, clb, clz, divs,
    bit_and, bit_or, bit_xor, ashl, lshl, eq, ne, ge, geu, lt, ltu,
    eqz, nez, extend_s8, extend_s16, extend_u8, extend_u16,
    sel_eqz, sel_nez, move, move_immediate, move_counter, load32, store32,
};

struct ScalarOperation {
    ScalarOpcode opcode;
    unsigned destination;
    unsigned left = 0, right = 0, predicate = 0;
    uint32_t immediate = 0;
    unsigned move_delay = 0;
};

class ScalarPipeline {
    struct RegisterWrite {
        unsigned index;
        uint32_t value;
    };

    struct MemoryWrite {
        Word20 address;
        uint32_t value;
    };

    struct Writeback {
        uint64_t cycle;
        std::optional<RegisterWrite> primary;
        std::optional<RegisterWrite> secondary;
        std::optional<bool> carry;
        std::optional<MemoryWrite> memory;
    };

    struct DatapathWrite {
        uint64_t cycle;
        std::span<std::byte> destination;
        std::array<std::byte, 128> value;
    };

    State& state_;
    uint64_t cycle_ = 0;
    std::deque<Writeback> pending_;
    std::deque<DatapathWrite> pending_datapath_;

    Writeback evaluate(ScalarOperation operation) const {
        if (operation.opcode == ScalarOpcode::store32) {
            const auto address = step_1d(state_.p.at(operation.left), operation.immediate);
            return {cycle_ + 1, {}, {}, {}, MemoryWrite{address, state_.r.at(operation.right)}};
        }
        if (operation.destination >= state_.r.size()) {
            throw std::out_of_range("AIE2 scalar destination");
        }
        const auto lhs = state_.r.at(operation.left);
        const auto rhs = state_.r.at(operation.right);
        const auto signed_lhs = std::bit_cast<int32_t>(lhs);
        const auto signed_rhs = std::bit_cast<int32_t>(rhs);
        Writeback write{cycle_ + 1, RegisterWrite{operation.destination, 0}, {}, {}, {}};
        auto& value = write.primary->value;
        using enum ScalarOpcode;
        switch (operation.opcode) {
        case add: case adc: case sub: case sbc: case abs: {
            ScalarResult result;
            if (operation.opcode == abs) {
                result = abs_scalar(lhs);
            } else if (operation.opcode == add || operation.opcode == adc) {
                result = aie2::add(lhs, rhs, operation.opcode == adc && state_.status.carry);
            } else {
                result = aie2::sub(lhs, rhs, operation.opcode == sbc && state_.status.carry);
            }
            value = result.value;
            write.carry = result.carry;
            break;
        }
        case add_nc: value = lhs + rhs; break;
        case mul:
            value = aie2::mul(lhs, rhs);
            write.cycle = cycle_ + 2;
            break;
        case clb: value = aie2::clb(lhs); break;
        case clz: value = aie2::clz(lhs); break;
        case divs: {
            const auto result = aie2::divs(lhs, state_.r[31], rhs);
            value = result.remainder;
            if (operation.destination == 31) {
                value |= result.quotient;
            } else {
                write.secondary = RegisterWrite{31, result.quotient};
            }
            break;
        }
        case bit_and: value = lhs & rhs; break;
        case bit_or: value = lhs | rhs; break;
        case bit_xor: value = lhs ^ rhs; break;
        case ashl: value = aie2::ashl(lhs, signed_rhs); break;
        case lshl: value = aie2::lshl(lhs, signed_rhs); break;
        case eq: value = lhs == rhs; break;
        case ne: value = lhs != rhs; break;
        case ge: value = signed_lhs >= signed_rhs; break;
        case geu: value = lhs >= rhs; break;
        case lt: value = signed_lhs < signed_rhs; break;
        case ltu: value = lhs < rhs; break;
        case eqz: value = lhs == 0; break;
        case nez: value = lhs != 0; break;
        case extend_s8: value = extend<8, true>(lhs); break;
        case extend_s16: value = extend<16, true>(lhs); break;
        case extend_u8: value = extend<8, false>(lhs); break;
        case extend_u16: value = extend<16, false>(lhs); break;
        case sel_eqz: value = select(state_.r.at(operation.predicate) == 0, lhs, rhs); break;
        case sel_nez: value = select(state_.r.at(operation.predicate) != 0, lhs, rhs); break;
        case move:
            if (operation.move_delay > 6) {
                throw std::out_of_range("AIE2 delayed move variant");
            }
            value = lhs;
            write.cycle += operation.move_delay;
            break;
        case move_immediate: value = operation.immediate; break;
        case move_counter:
            if (operation.destination < 16 || (operation.destination & 1)) {
                throw std::invalid_argument("AIE2 counter destination must be a GPR pair");
            }
            value = uint32_t(state_.tile_counter);
            write.secondary = RegisterWrite{operation.destination + 1, uint32_t(state_.tile_counter >> 32)};
            break;
        case load32:
            value = load_agu<uint32_t>(state_, step_1d(state_.p.at(operation.left), operation.immediate));
            write.cycle = cycle_ + 7;
            break;
        case store32: break;
        }
        return write;
    }

public:
    explicit ScalarPipeline(State& state) : state_(state) {}
    uint64_t cycle() const { return cycle_; }

    // Read operands first. The caller supplies the result and the writeback latency.
    void schedule_datapath_write(std::span<std::byte> destination, std::span<const std::byte> value,
                                 unsigned latency) {
        if (destination.size() != value.size() || value.size() > 128 || latency == 0) {
            throw std::invalid_argument("invalid AIE2 datapath writeback");
        }
        DatapathWrite write{cycle_ + latency, destination, {}};
        std::ranges::copy(value, write.value.begin());
        pending_datapath_.push_back(write);
    }

    void issue(std::initializer_list<ScalarOperation> packet) {
        if (packet.size() > 6) {
            throw std::invalid_argument("AIE2 packet has at most six operations");
        }
        std::array<Writeback, 6> evaluated{};
        size_t count = 0;
        for (const auto& operation : packet) {
            evaluated[count++] = evaluate(operation);
        }
        pending_.insert(pending_.end(), evaluated.begin(), evaluated.begin() + count);
        ++cycle_;
        ++state_.tile_counter;
        for (auto it = pending_.begin(); it != pending_.end();) {
            if (it->cycle > cycle_) {
                ++it;
                continue;
            }
            if (auto primary = it->primary) {
                state_.r[primary->index] = primary->value;
            }
            if (auto secondary = it->secondary) {
                state_.r[secondary->index] = secondary->value;
            }
            if (it->carry) {
                state_.status.carry = *it->carry;
            }
            if (auto memory = it->memory) {
                store_agu(state_, memory->address, memory->value);
            }
            it = pending_.erase(it);
        }
        for (auto it = pending_datapath_.begin(); it != pending_datapath_.end();) {
            if (it->cycle > cycle_) {
                ++it;
                continue;
            }
            std::copy_n(it->value.begin(), it->destination.size(), it->destination.begin());
            it = pending_datapath_.erase(it);
        }
    }
};

} // namespace aie2
