#pragma once

#include "encoding_tables.hpp"

#include <optional>
#include <span>

namespace aie2 {

struct DecodedPacket {
    const PacketEncoding* format;
    std::array<uint64_t, 6> values;
};

constexpr std::optional<DecodedPacket> decode_packet(std::span<const uint8_t> bytes) {
    std::array<uint64_t, 2> word{};
    for (size_t i = 0; i < bytes.size() && i < 16; ++i) {
        word[i / 8] |= uint64_t(bytes[i]) << (8 * (i % 8));
    }
    for (const auto& packet : packet_encodings) {
        if (bytes.size() < packet.bytes || (word[0] & packet.mask[0]) != packet.value[0] ||
            (word[1] & packet.mask[1]) != packet.value[1]) {
            continue;
        }
        DecodedPacket result{&packet, {}};
        for (size_t i = 0; i < packet.slot_count; ++i) {
            const auto [slot, lsb, width] = packet.slots[i];
            const auto shift = lsb % 64;
            auto field = word[lsb / 64] >> shift;
            if (lsb < 64 && shift + width > 64) {
                field |= word[1] << (64 - shift);
            }
            result.values[i] = field & ((uint64_t{1} << width) - 1);
        }
        return result;
    }
    return std::nullopt;
}

// Encodings with overlapping fixed bits may require a register class or an
// operand constraint to choose an opcode.
constexpr bool fits_opcode(const SlotEncoding& opcode, Slot slot, uint64_t bits) {
    return opcode.slot == slot && (bits & opcode.mask) == opcode.value;
}

constexpr std::optional<uint64_t> raw_operand(const SlotEncoding& opcode, uint64_t bits,
                                             std::string_view name) {
    const auto fields = std::span(operand_fields).subspan(opcode.operand_begin, opcode.operand_count);
    std::optional<uint64_t> result;
    for (const auto& field : fields) {
        if (field.name == name) {
            const auto piece = (bits >> field.lsb) & ((uint64_t{1} << field.width) - 1);
            result = result.value_or(0) | (piece << field.operand_lsb);
        }
    }
    return result;
}

} // namespace aie2
