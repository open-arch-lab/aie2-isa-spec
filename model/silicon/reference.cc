#include "fixture.hpp"

#include "aie2/agu_mem_ops.hpp"
#include "aie2/alu_ops.hpp"
#include "aie2/matrix_vec_ops.hpp"
#include "aie2/scalar_pipeline.hpp"
#include "aie2/shuffle_modes.hpp"
#include "aie2/sync_stream_ops.hpp"

#include <algorithm>
#include <fstream>
#include <functional>
#include <iostream>
#include <numeric>

namespace {
template<class T, size_t N>
auto read_array(std::span<const std::byte> bytes, size_t byte_offset) {
    std::array<T, N> result{};
    for (size_t i = 0; i < N; ++i) {
        result[i] = aie2::read_element<T>(bytes.subspan(byte_offset), i);
    }
    return result;
}

template<class T, size_t N>
void write_array(std::span<std::byte> bytes, size_t byte_offset, const std::array<T, N>& data) {
    for (size_t i = 0; i < N; ++i) {
        aie2::write_element(bytes.subspan(byte_offset), i, data[i]);
    }
}

void reference(std::span<const std::byte> input, std::span<std::byte> output) {
    using namespace aie2;
    const auto a = read_array<std::byte, 64>(input, 0);
    const auto b = read_array<std::byte, 64>(input, 64);
    for (size_t i = 0; i < shuffle_modes.size(); ++i) {
        write_array(output, i * 64, vshuffle(a, b, i | read_element<uint32_t>(input, 101)));
    }

    const auto source = read_array<int32_t, 16>(input, 32 * 4);
    size_t rounded = fixture::srs_begin * 2;
    for (auto mode : fixture::rnd) {
        for (auto saturation : fixture::sat) {
            for (auto lane : source) {
                auto v = srs<int16_t>(lane, 2, Rounding(mode), Saturation(saturation));
                write_element(output, rounded++, v);
            }
        }
    }

    size_t agu = fixture::agu_begin;
    Word20 pointer = 0;
    for (unsigned i = 0; i < 8; ++i) {
        pointer = step_1d(pointer, uint32_t(-3));
        write_element(output, agu++, pointer.value());
    }
    pointer = 0;
    Dimension inner{0, 2, 4};
    for (unsigned i = 0; i < 12; ++i) {
        pointer = step_2d(pointer, 20, inner);
        write_element(output, agu++, pointer.value());
        write_element(output, agu++, inner.count.value());
    }
    pointer = 0;
    inner = {0, 1, uint32_t(-108)};
    Dimension outer{0, 2, 4};
    for (unsigned i = 0; i < 16; ++i) {
        pointer = step_3d(pointer, 20, inner, outer);
        write_element(output, agu++, pointer.value());
        write_element(output, agu++, inner.count.value());
        write_element(output, agu++, outer.count.value());
    }

    const uint32_t a0 = read_element<uint32_t>(input, 32);
    const uint32_t b0 = read_element<uint32_t>(input, 34);
    const auto sum_input = read_array<uint32_t, 16>(input, 48 * 4);
    const std::array<uint32_t, 9> scalar = {
        add(a0, b0).value, sub(a0, b0).value, mul(a0, b0), clb(a0), clz(b0),
        extend<16, true>(b0), extend<8, true>(b0), select(a0 == 0, b0, a0),
        std::accumulate(sum_input.begin(), sum_input.end(), 0u),
    };
    write_array(output, fixture::scalar_begin * 4, scalar);

    const size_t index = read_element<uint32_t>(input, 96) + 5;
    write_element(output, fixture::scalar_begin + 9, source.at(index));

    const auto vb = read_array<int32_t, 16>(input, 48 * 4);
    const auto base = fixture::vector_begin * 4;
    write_array(output, base + 0 * 64, vadd(source, vb));
    write_array(output, base + 1 * 64, vsub(source, vb));
    write_array(output, base + 2 * 64, vmax_lt(source, vb).first);
    write_array(output, base + 3 * 64, vmin_ge(source, vb).first);
    write_array(output, base + 4 * 64, vsel(source, vb, compare_mask(source, vb, std::less<>{})));
    write_array(output, base + 5 * 64, vbcst<int32_t, 16>(source[8]));
    for (size_t i = 0; i < 16; ++i) {
        auto lane = read_element<int16_t>(input.subspan(144 * 4), i);
        write_element(output, fixture::vector_begin + 6 * 16 + i, ups<int32_t>(lane, 5));
    }

    write_array(output, base + 7 * 64, vinsert(source, index, source[15]));
    const auto packing = read_array<int16_t, 32>(input, 64 * 4);
    const auto unpacking = read_array<int8_t, 32>(input, 80 * 4);
    std::array<int8_t, 32> packed{};
    std::array<int16_t, 32> unpacked{};
    for (size_t lane = 0; lane < packed.size(); ++lane) {
        packed[lane] = srs<int8_t>(packing[lane], 0, Rounding::floor, Saturation::asymmetric);
        unpacked[lane] = unpacking[lane];
    }
    write_array(output, base + 8 * 64, packed);
    write_array(output, base + 9 * 64, unpacked);

    const auto matrix_x = input.subspan(64 * 4);
    const auto matrix_y = input.subspan(80 * 4);
    auto write_integer_product = [&](size_t offset, uint32_t control, std::span<const std::byte> x,
                                     std::span<const std::byte> y, const SparseMask* sparse = nullptr) {
        std::visit([&](const auto& lanes) { write_array(output, offset, lanes); },
                   matrix_integer_product(decode_matrix_config(control), x, y, sparse));
    };
    const auto baseline = std::get<MatrixAcc32>(
        matrix_integer_product(decode_matrix_config(0x308), matrix_x, matrix_y));
    bool signed_x = read_element<uint32_t>(input, 96);
    bool signed_y = read_element<uint32_t>(input, 97);
    bool zero = read_element<uint32_t>(input, 98);
    bool subtract = read_element<uint32_t>(input, 99);
    const uint32_t dynamic_control = 8 | (uint32_t(signed_x) << 9) | (uint32_t(signed_y) << 8) |
        (uint32_t(subtract) << 11) | uint32_t(zero);
    const auto matrix_config = decode_matrix_config(dynamic_control);
    const auto dynamic_product = std::get<MatrixAcc32>(matrix_integer_product(matrix_config, matrix_x, matrix_y));
    const auto updated = combine_matrix_acc(dynamic_product, baseline, {}, matrix_config);
    const auto subtracted = combine_matrix_acc(baseline, baseline, {}, {}, true);
    write_array(output, fixture::matrix_begin * 4, baseline);
    write_array(output, (fixture::matrix_begin + 32) * 4, updated);
    write_array(output, (fixture::matrix_begin + 64) * 4, subtracted);

    const auto float_x = input.subspan(112 * 4);
    const auto float_y = input.subspan(128 * 4);
    const auto left_bf = read_array<uint16_t, 32>(float_x, 0);
    const auto right_bf = read_array<uint16_t, 32>(float_y, 0);
    const auto product = matrix_float_operation(decode_matrix_config(0x1c), float_x, float_y).value;
    write_array(output, (fixture::matrix_begin + 96) * 4, product);
    write_integer_product((fixture::matrix_begin + 112) * 4, 0x31a, matrix_x, matrix_y);
    write_integer_product((fixture::matrix_begin + 160) * 4, 0x300, matrix_x, matrix_y);

    const auto extra = fixture::vector_extended_begin * 4;
    write_array(output, extra + 0 * 64, vector_binary(source, vb, std::bit_and<>{}));
    write_array(output, extra + 1 * 64, vector_binary(source, vb, std::bit_or<>{}));
    write_array(output, extra + 2 * 64, vector_unary(source, std::bit_not<>{}));
    const unsigned shift = 1 + (signed_y << 3) + (zero << 4) + (subtract << 5);
    write_array(output, extra + 3 * 64, vshift(a, b, shift));
    write_array(output, extra + 4 * 64, vpush_hi(source, source.back()));
    write_array(output, extra + 5 * 64, vpush_lo(source, source.back()));
    write_array(output, extra + 6 * 64, vector_unary(source, [](int32_t value) {
        return std::bit_cast<int32_t>(abs_bits(std::bit_cast<uint32_t>(value)));
    }));

    std::array<std::byte, 80> compressed{};
    std::span<const std::byte> stream(compressed);
    for (size_t block = 0; block < 2; ++block) {
        auto block_bytes = std::span(compressed).subspan(block * 40, 40);
        const size_t mode = (block + (read_element<uint32_t>(input, 100) >> 2)) & 3u;
        write_element(block_bytes, 0, fixture::sparse_mask_low[mode]);
        write_element(block_bytes, 1, fixture::sparse_mask_high[mode]);
        for (size_t lane = 0; lane < 32; ++lane) {
            write_element(block_bytes, 8 + lane, uint8_t(1 + lane + block * 32 + zero * 8 + subtract * 16));
        }
        const auto decoded = sparse_pop_8(stream);
        write_array(output, fixture::sparse_begin * 4 + block * 32, decoded.data);
        write_element(output.subspan(fixture::sparse_begin * 4 + 64), block, decoded.mask);
    }
    const auto matrix_extra = fixture::matrix_extended_begin * 4;
    write_array(output, matrix_extra, matrix_bfloat_4x8x4(left_bf, right_bf, product));
    const auto second = std::get<MatrixAcc32>(
        matrix_integer_product(decode_matrix_config(0x310), matrix_x, matrix_y));
    write_array(output, matrix_extra + 64, second);
    const auto packed_rhs_bytes = output.subspan(fixture::sparse_begin * 4);
    const auto mask = read_array<uint64_t, 2>(packed_rhs_bytes, 64);
    write_integer_product(matrix_extra + 192, 0x3a8, matrix_x, packed_rhs_bytes, &mask);

    const auto flags = read_element<uint32_t>(input, 100);
    const uint32_t word = 0x308u | (flags & 1u) | ((flags & 30u) << 9);
    const auto config = decode_matrix_config(word);
    const auto no_shift = decode_matrix_config(word & ~(1u << 10));
    const auto config_base = fixture::matrix_config_begin * 4;
    write_array(output, config_base, combine_matrix_acc(baseline, baseline, {}, config));
    write_array(output, config_base + 128, combine_matrix_acc(baseline, baseline, second, config));
    write_array(output, config_base + 256, combine_matrix_acc(baseline, baseline, second, config, true));
    write_array(output, config_base + 384, combine_matrix_acc(baseline, baseline, second, no_shift, false, true));
    write_array(output, config_base + 512, combine_matrix_acc(baseline, baseline, second, no_shift, true, true));

    const auto paired_base = fixture::vector_compare_begin * 4;
    write_array(output, paired_base, vaddsub(source, vb, read_element<uint32_t>(input, 104)));
    const std::array results{vneg_gtz(vb), vabs_gtz(vb), vbneg_ltz(vb),
                             vsub_with_mask(source, vb, std::less<>{}),
                             vsub_with_mask(source, vb, std::greater_equal<>{}), vmaxdiff_lt(source, vb)};
    auto masks = output.subspan(paired_base + 7 * 64);
    for (size_t i = 0; i < results.size(); ++i) {
        const auto& [lanes, mask] = results[i];
        write_array(output, paired_base + (i + 1) * 64, lanes);
        write_element(masks, i, uint32_t(mask));
    }
    write_element(masks, 6, uint32_t(veqz(vb)));

    auto conversion = output.subspan(fixture::float_convert_begin * 4);
    const auto fp_rounding = Rounding(fixture::rnd[flags % 10]);
    for (unsigned i = 0; i < 16; ++i) {
        const uint32_t fp = fixture::float_convert_bits[i] ^ (uint32_t(signed_x) << 31);
        const uint16_t bf = fixture::fixed_convert_bits[i] ^ (uint16_t(signed_y) << 15);
        write_element(conversion, i, fp32_to_bfloat(fp, fp_rounding));
        write_element(conversion, 16 + i, uint32_t(bf) << 16);
        write_element(conversion, 32 + i, bfloat_floor(bf, zero + 2 * subtract));
    }
    write_array(conversion, 48 * 4, vbcst<int32_t, 16>(vb.at(index)));

    const auto accumulator = fixture::accumulator_begin * 4;
    write_array(output, accumulator + 0 * 128, combine_matrix_acc(baseline, {}, {}, config, true));
    write_array(output, accumulator + 1 * 128, combine_matrix_acc(baseline, second, {}, no_shift, true, false, true));
    write_array(output, accumulator + 2 * 128, combine_matrix_acc(baseline, second, {}, no_shift, false, false, true));
    write_array(output, accumulator + 3 * 128, combine_matrix_acc({}, baseline, second, config));
    write_array(output, accumulator + 4 * 128, combine_matrix_acc({}, baseline, second, config, false, true));
    write_array(output, accumulator + 5 * 128, combine_matrix_acc({}, baseline, second, config, false, true, true));
    write_array(output, accumulator + 6 * 128, combine_matrix_acc({}, baseline, {}, config, false, false, true));
    const auto lhs32 = read_array<int32_t, 8>(matrix_x, 0);
    const auto rhs16 = read_array<int16_t, 32>(matrix_y, 0);
    write_array(output, accumulator + 8 * 128, matrix_multiply<int64_t, int32_t, int16_t, 2, 4, 8>(lhs32, rhs16));

    std::array<std::byte, 80> partial{};
    size_t byte_offset = 0;
    for (size_t half = 0; half < 2; ++half) {
        const auto low = fixture::sparse_partial_mask[2 * half];
        const auto high = fixture::sparse_partial_mask[2 * half + 1];
        auto block = std::span(partial).subspan(byte_offset);
        write_element(block, 0, low);
        write_element(block, 1, high);
        const auto bytes = std::popcount(low) + std::popcount(high);
        for (int i = 0; i < bytes; ++i) {
            write_element(block, 8 + i, uint8_t(1 + flags + i + 40 * half));
        }
        byte_offset += (8 + bytes + 3) & ~size_t{3};
    }
    const SparseElement modes[] = {SparseElement::i8, SparseElement::i4, SparseElement::i16};
    for (size_t mode = 0; mode < std::size(modes); ++mode) {
        auto partial_input = std::span<const std::byte>(partial);
        auto result = output.subspan((fixture::sparse_partial_begin + 32 * mode) * 4);
        for (size_t half = 0; half < 2; ++half) {
            const auto block = sparse_pop(partial_input, modes[mode]);
            write_array(result, half * 32, block.data);
            write_element(result.subspan(64), half, block.mask);
        }
    }
    const auto fp_control = decode_matrix_config((flags & 1u) | ((flags & 14u) << 10));
    const auto fp_second = read_array<uint32_t, 16>(input, 64 * 4);
    const auto fp_base = fixture::matrix_float_begin * 4;
    auto negative_product_control = fp_control;
    negative_product_control.sub1 = negative_product_control.sub2 = false;
    write_array(output, fp_base, matrix_bfloat_4x8x4(left_bf, right_bf, {}, {}, negative_product_control, true));
    write_array(output, fp_base + 64, matrix_bfloat_4x8x4(left_bf, right_bf, product, {}, fp_control, true));
    write_array(output, fp_base + 128, matrix_bfloat_4x8x4(left_bf, right_bf, product, fp_second, fp_control));
    write_array(output, fp_base + 192, matrix_bfloat_4x8x4(left_bf, right_bf, product, fp_second, fp_control, true));
    write_array(output, fp_base + 256, combine_matrix_fp32(product, fp_second, fp_control));
    write_array(output, fp_base + 320, combine_matrix_fp32(product, fp_second, fp_control, false, true));
    write_array(output, fp_base + 384, combine_matrix_fp32(product, fp_second, fp_control, true));
    write_array(output, fp_base + 448, combine_matrix_fp32(product, {}, fp_control, true));
    write_array(output, fp_base + 576, combine_matrix_fp32(product, fp_second, fp_control, true, true));

    std::array<Word20, 8> addresses{};
    for (unsigned i = 0; i < addresses.size(); ++i) {
        addresses[i] = 16 * i + ((flags + i) & 15u);
    }
    auto gather = fixture::gather_begin * 4;
    for (auto element : {GatherElement::bits16, GatherElement::bits32, GatherElement::bits64}) {
        for (bool high : {false, true}) {
            write_array(output, gather, vldb_4x(input, addresses, element, high));
            gather += 32;
        }
    }
    const auto amount = 3 + 7 * (flags >> 2);
    write_array(output, fixture::align_shift_begin * 4, vshift_align(a, b, flags & 15, amount));
    write_array(output, fixture::align_shift_begin * 4 + 64, vshift_align(a, b, flags & 15, amount + 64));

    const auto conversion64 = output.subspan(fixture::conversion64_begin * 4);
    const auto shift64 = unsigned(fixture::conversion64_shifts[flags / 4]) & 63;
    const bool signed_conversion = flags & 1;
    const auto saturation = static_cast<Saturation>(fixture::sat[flags % 3]);
    const auto rounding = static_cast<Rounding>(fixture::rnd[flags % 10]);
    for (unsigned lane = 0; lane < 16; ++lane) {
        const auto input16 = read_element<uint16_t>(input.subspan(144 * 4), lane);
        const auto converted16 = signed_conversion ?
            ups_with_status<int64_t>(std::bit_cast<int16_t>(input16), shift64, saturation) :
            ups_with_status<int64_t>(input16, shift64, saturation);
        write_element(conversion64, lane, converted16.value);
        if (lane < 8) {
            const auto input32 = read_element<uint32_t>(input.subspan(32 * 4), lane);
            const auto converted32 = signed_conversion ?
                ups_with_status<int64_t>(std::bit_cast<int32_t>(input32), shift64, saturation) :
                ups_with_status<int64_t>(input32, shift64, saturation);
            write_element(conversion64, lane + 16, converted32.value);
        }
        const auto acc = read_element<int64_t>(input.subspan(64 * 4), lane);
        const auto bits32 = signed_conversion ?
            uint32_t(srs<int32_t>(acc, shift64, rounding, saturation)) :
            srs<uint32_t>(acc, shift64, rounding, saturation);
        const auto bits16 = signed_conversion ?
            uint16_t(srs<int16_t>(acc, shift64, rounding, saturation)) :
            srs<uint16_t>(acc, shift64, rounding, saturation);
        write_element(conversion64.subspan(192), lane, bits32);
        write_element(conversion64.subspan(256), lane, bits16);
    }
    const auto pack_output = output.subspan(fixture::pack_begin * 4);
    const auto pack4 = signed_conversion ? vpack<4>(read_array<int8_t, 64>(input, 64 * 4), saturation) :
        vpack<4>(read_array<uint8_t, 64>(input, 64 * 4), saturation);
    const auto pack8 = signed_conversion ? vpack<8>(read_array<int16_t, 32>(input, 64 * 4), saturation) :
        vpack<8>(read_array<uint16_t, 32>(input, 64 * 4), saturation);
    write_array(pack_output, 0, pack4);
    write_array(pack_output, 32, pack8);
    if (signed_conversion) {
        write_array(pack_output, 64, vunpack<4, int8_t>(pack4));
        write_array(pack_output, 128, vunpack<8, int16_t>(pack8));
    } else {
        write_array(pack_output, 64, vunpack<4, uint8_t>(pack4));
        write_array(pack_output, 128, vunpack<8, uint16_t>(pack8));
    }
    const auto compare_output = output.subspan(fixture::compare_bfloat_begin * 4);
    const auto [maximum, lt_mask] = vmax_lt(left_bf, right_bf, bfloat_less);
    const auto [minimum, ge_mask] = vmin_ge(left_bf, right_bf, bfloat_greater_equal);
    write_array(compare_output, 0, maximum);
    write_array(compare_output, 64, minimum);
    write_array(compare_output, 128, std::array{uint32_t(lt_mask), uint32_t(ge_mask),
                                               uint32_t(lt_mask), uint32_t(ge_mask)});
    State register_state;
    constexpr auto reg = fixture::tile_register_offset;
    constexpr Word20 address = 0x80000 + reg;
    register_state.tile_registers.emplace(reg, 0);
    const auto saved = lda_tm(register_state, address);
    st_tm(register_state, address, flags | 0xa5a5ffc0u);
    write_element(output, fixture::tile_register_begin, lda_tm(register_state, address));
    st_tm(register_state, address, saved);
    write_element(output, fixture::tile_register_begin + 1, lda_tm(register_state, address));
    write_element(output, fixture::tile_register_begin + 2, saved);

    std::array<std::byte, 80> sparse_wide{};
    for (unsigned block = 0; block < 2; ++block) {
        auto stream = std::span(sparse_wide).subspan(block * 40);
        write_element(stream, 0, fixture::sparse_wide_masks[(2 * block + flags) & 3]);
        write_element(stream, 1, fixture::sparse_wide_masks[(2 * block + flags + 1) & 3]);
        for (unsigned word = 0; word < 8; ++word) {
            const uint32_t low = fixture::sparse_wide_values[(3 * word + block + flags) & 7];
            const uint32_t high = fixture::sparse_wide_values[(3 * word + 2 * block + flags + 1) & 7];
            write_element(stream, word + 2, low | (high << 16));
        }
    }
    const auto wide_output = output.subspan(fixture::sparse_wide_begin * 4);
    auto wide_stream = std::span<const std::byte>(sparse_wide);
    for (unsigned block = 0; block < 2; ++block) {
        const auto decoded = sparse_pop(wide_stream, SparseElement::i16);
        write_array(wide_output, block * 32, decoded.data);
        write_element(wide_output.subspan(64), block, decoded.mask);
    }
    std::array<uint16_t, 64> wide_left{};
    for (unsigned lane = 0; lane < 64; ++lane) {
        wide_left[lane] = fixture::sparse_wide_values[(3 * lane + lane / 7 + flags / 4) & 7];
    }
    const auto wide_mask = read_array<uint64_t, 2>(wide_output, 64);
    write_array(wide_output, 128, matrix_float_operation(
        decode_matrix_config(0x5c), std::as_bytes(std::span(wide_left)), wide_output, {}, {}, &wide_mask).value);
    std::array<int16_t, 16> left_i16{};
    for (size_t lane = 0; lane < left_i16.size(); ++lane) {
        left_i16[lane] = std::bit_cast<int16_t>(wide_left[lane]) / 32;
    }
    write_integer_product(fixture::sparse_wide_begin * 4 + 192, 0x3ba,
                          std::as_bytes(std::span(left_i16)), wide_output, &wide_mask);
    std::array<int8_t, 64> sparse_basis{}, sparse_packed{};
    std::array<uint64_t, 2> sparse_masks{};
    for (unsigned lane = 0; lane < 4; ++lane) {
        sparse_basis[16 * lane + lane] = 1;
    }
    for (unsigned column = 0; column < 8; ++column) {
        sparse_masks[column / 4] |= uint64_t((column + flags) & 15u) << (16 * (column % 4));
        sparse_packed[column] = 11 + column;
        sparse_packed[8 + column] = 83 + column;
    }
    write_integer_product(fixture::sparse_mask_route_begin * 4, 0x3a8,
                          std::as_bytes(std::span(sparse_basis)),
                          std::as_bytes(std::span(sparse_packed)), &sparse_masks);
    for (unsigned half = 0; half < 2; ++half) {
        const auto index = (flags & 31u) + 32 * half;
        std::array<int8_t, 64> left8{}, right8{};
        std::array<int16_t, 32> left16{}, right16{};
        left8[index] = 1;
        if (index < left16.size()) {
            left16[index] = 1;
        }
        std::iota(right8.begin(), right8.end(), 1);
        std::iota(right16.begin(), right16.end(), 1);
        const auto x8 = std::as_bytes(std::span(left8));
        const auto y8 = std::as_bytes(std::span(right8));
        const auto x16 = std::as_bytes(std::span(left16));
        const auto y16 = std::as_bytes(std::span(right16));
        const size_t base = fixture::matrix_mode_begin * 4 + half * 12 * 128;
        write_integer_product(base, 0x388, x8, y8);
        write_integer_product(base + 128, 0x348, x8, y8);
        write_integer_product(base + 256, 0x368, x8, y8);
        write_integer_product(base + 384, 0x328, x8, y8);
        write_integer_product(base + 512, 0x330, x16, y8);
        write_integer_product(base + 640, 0x318, x16, y16);
        write_integer_product(base + 768, 0x338, x16, y16);
        write_integer_product(base + 896, 0x312, x16, y8);
        write_integer_product(base + 1024, 0x332, x16, y8);
        write_integer_product(base + 1152, 0x37a, x16, y16);
        write_integer_product(base + 1280, 0x35a, x16, y16);
        write_integer_product(base + 1408, 0x33a, x16, y16);
    }
    constexpr size_t remaining = fixture::matrix_remaining_begin * 4;
    std::array<uint64_t, 2> remaining_masks{};
    for (unsigned block = 0; block < 2; ++block) {
        const auto pattern = (flags + block) & 3;
        remaining_masks[block] = uint64_t(fixture::sparse_mask_high[pattern]) << 32 | fixture::sparse_mask_low[pattern];
    }
    write_integer_product(remaining, 0x320, matrix_x, matrix_y, &remaining_masks);
    write_integer_product(remaining + 128, 0x352, matrix_x, matrix_y, &remaining_masks);
    write_integer_product(remaining + 256, 0x302, input.subspan(48 * 4), matrix_y);
    const bool complex_signed_x = flags < 32 || (flags & 1);
    const bool complex_signed_y = flags < 32 || (flags & 2);
    const unsigned complex_sub_mask = flags < 32 ? 1u << (flags & 15) : (flags & 4 ? 0xfa : 0x0a);
    const uint32_t complex_control = 0x22 | (uint32_t(complex_signed_x) << 9) |
        (uint32_t(complex_signed_y) << 8) | ((flags & 16) << 7) | (complex_sub_mask << 16);
    const auto complex_config = decode_matrix_config(complex_control);
    const auto complex_product = std::get<MatrixAcc64>(matrix_integer_product(complex_config, matrix_x, matrix_y));
    write_array(output, remaining + 384, combine_matrix_acc(complex_product, {}, {}, complex_config));
    write_array(output, remaining + 512, matrix_float_operation(decode_matrix_config(0x3c), float_x, float_y).value);
    write_array(output, remaining + 576, read_array<uint8_t, 64>(input, 80 * 4));
    write_array(output, remaining + 640, remaining_masks);
}
} // namespace

int main(int argc, char** argv) {
    const auto mode = argc == 3 ? std::string_view(argv[2]) : "core";
    const bool cascade = mode == "cascade";
    const bool pipeline = mode == "pipeline";
    if (argc < 2 || argc > 3 || (mode != "core" && !cascade && !pipeline)) {
        std::cerr << "usage: aie2_probe_reference INPUT [cascade|pipeline]\n";
        return 2;
    }
    std::array<std::byte, std::max(fixture::input_words, fixture::pipeline_input_words) * 4> input{};
    std::array<std::byte, fixture::output_words * 4> output{};
    const size_t input_size = cascade ? 256 : (pipeline ? fixture::pipeline_input_words * 4 : fixture::input_words * 4);
    const size_t output_size = cascade ? fixture::stream_words * 4 :
        (pipeline ? fixture::pipeline_words * 4 : output.size());
    std::ifstream file(argv[1], std::ios::binary);
    if (!file.read(reinterpret_cast<char*>(input.data()), input_size)
        || file.peek() != std::char_traits<char>::eof()) {
        std::cerr << "unexpected probe fixture size\n";
        return 2;
    }
    if (cascade) {
        aie2::State state;
        auto& count = state.locks[55];
        count = 2;
        state.locks[56] = 2;
        if (!aie2::acquire_equal(count, 2) || !aie2::acquire_at_least(count, 1)
            || !aie2::acquire_equal(count, 1)) {
            return 3;
        }
        aie2::release(count, 1);
        if (!aie2::acquire_equal(count, 2)) {
            return 3;
        }
        state.control.mcd_enable = false;
        aie2::cascade_write(state, read_array<std::byte, 64>(input, 3 * 64));
        state.control.mcd_enable = true;
        for (size_t i = 0; i < 4; ++i) {
            aie2::CascadeWord word{};
            if (!aie2::cascade_write(state, read_array<std::byte, 64>(input, i * 64)) ||
                !aie2::cascade_read(state, word)) {
                return 3;
            }
            write_array(output, i * 64, word);
        }
        const unsigned id = 55 + (aie2::read_element<uint32_t>(output, 0) & 1u);
        const bool condition = aie2::read_element<uint32_t>(output, 32) & 1u;
        auto& dynamic_lock = state.locks[id];
        if (!aie2::acquire_at_least(dynamic_lock, 1, condition)) {
            return 3;
        }
        aie2::release(dynamic_lock, condition);
        if (!aie2::acquire_equal(dynamic_lock, 2)) {
            return 3;
        }
        aie2::release(dynamic_lock, 1, condition);
        if (!aie2::acquire_at_least(dynamic_lock, 1)) {
            return 3;
        }
        aie2::release(dynamic_lock, 1 - condition);
        if (!aie2::acquire_equal(dynamic_lock, 2)) {
            return 3;
        }
        aie2::stream_write_nb(state, {aie2::read_element<uint32_t>(input, 0), false}, true);
        aie2::stream_write(state, {uint32_t(state.status.ms0), false});
        for (size_t i = 1; i < 8; ++i) {
            aie2::stream_write(state, {aie2::read_element<uint32_t>(input, i), (i & 3) == 3});
        }
        const auto field = [&](size_t index) { return aie2::read_element<uint32_t>(input, index); };
        aie2::stream_write(state, {aie2::packet_header(field(24), 5, 1, 3), true});
        aie2::stream_write(state, {aie2::control_packet_header(field(25), 4, 2, field(26)), true});
        aie2::StreamWord word{};
        for (size_t i = 0; i < 10; ++i) {
            if (!aie2::stream_read(state, word)) {
                return 3;
            }
            aie2::write_element(output, 64 + 2 * i, word.value);
            aie2::write_element(output, 65 + 2 * i, uint32_t(word.last));
            if (i == 0) {
                if (!aie2::stream_read(state, word)) {
                    return 3;
                }
                aie2::write_element(output, 85, word.value);
            }
        }
        aie2::write_element(output, 84, uint32_t(aie2::stream_read(state, word)));
        aie2::cascade_write(state, read_array<std::byte, 64>(input, 64));
        aie2::cascade_write(state, read_array<std::byte, 64>(input, 128));
        state.control.scd_enable = false;
        aie2::CascadeWord disabled{};
        if (!aie2::cascade_read(state, disabled)) {
            return 3;
        }
        write_array(output, 640, disabled);
        state.control.scd_enable = true;
        size_t cascade_offset = 88 * 4;
        for (bool high : {true, false}) {
            if (!aie2::cascade_read_half(state, 0, high)) {
                return 3;
            }
            const auto accumulator = state.accum.cm(0);
            std::ranges::copy(accumulator, output.begin() + cascade_offset);
            cascade_offset += accumulator.size();
        }
        constexpr unsigned test_lock = 55;
        constexpr auto test_mask = uint64_t{1} << test_lock;
        release_lock(state, test_lock, -1);
        aie2::write_element(output, 152, uint32_t(state.locks[test_lock]));
        release_lock(state, test_lock, 62);
        aie2::write_element(output, 153, uint32_t(state.locks[test_lock]));
        release_lock(state, test_lock, 1);
        aie2::write_element(output, 154, uint32_t(state.locks[test_lock]));
        aie2::write_element(output, 155, uint32_t((state.lock_overflow & test_mask) != 0));
        state.locks[test_lock] = 0;
        state.lock_overflow &= ~test_mask;
        release_lock(state, test_lock, -1);
        aie2::write_element(output, 156, uint32_t(state.locks[test_lock]));
        aie2::write_element(output, 157, uint32_t((state.lock_underflow & test_mask) != 0));
        state.lock_underflow &= ~test_mask;
        state.locks[test_lock] = 2;
        aie2::write_element(output, 158, uint32_t(state.locks[test_lock]));
        unsigned outstanding_read = 0;
        auto read_pressure_word = [&] {
            aie2::CascadeWord data{};
            if (!aie2::cascade_read(state, data)) {
                return false;
            }
            write_array(output, 704 + outstanding_read * 64, data);
            ++outstanding_read;
            return true;
        };
        uint32_t long_stall = 0;
        bool receiver_started = false;
        for (unsigned word_index = 0; word_index < 8; ++word_index) {
            const auto value = read_array<std::byte, 64>(input, (word_index & 1) * 64);
            if (!aie2::cascade_write(state, value)) {
                if (!receiver_started) {
                    long_stall |= 1u << word_index;
                }
                receiver_started = true;
                if (!read_pressure_word() || !aie2::cascade_write(state, value)) {
                    return 3;
                }
            }
        }
        while (outstanding_read < 8) {
            if (!read_pressure_word()) {
                return 3;
            }
        }
        aie2::write_element(output, 304, uint32_t{0x11223344});
        aie2::write_element(output, 305, long_stall);
        constexpr size_t observed_route_capacity = 18;
        for (uint32_t value = 0; value < 32; ++value) {
            const bool ready = state.stream.size() < observed_route_capacity;
            aie2::stream_write_nb(state, {0x21000000u + value, true}, ready);
        }
        aie2::write_element(output, 376, uint32_t(state.stream.size()));
        unsigned stream_output = 312;
        while (aie2::stream_read(state, word)) {
            aie2::write_element(output, stream_output++, word.value);
            aie2::write_element(output, stream_output++, uint32_t(state.status.ss0));
        }
    } else if (pipeline) {
        using namespace aie2;
        const auto a = read_element<uint32_t>(input, 0);
        const auto b = read_element<uint32_t>(input, 1);
        const auto condition = read_element<uint32_t>(input, 2);
        State state;
        ScalarPipeline pipe(state);
        state.r[4] = a;
        state.r[5] = b;
        pipe.issue({{ScalarOpcode::add, 4, 4, 5}, {ScalarOpcode::move, 6, 4}});
        const auto sum = state.r[4];
        const auto carry = state.status.carry;
        const std::array<uint32_t, 7> words{
            sum, state.r[6], carry, add(sum, b, carry).value,
            select(condition == 0, sum, b), clb(sum), clb(state.r[6]),
        };
        write_array(output, 0, words);
        state.m[0] = 20;
        state.dj[0] = 4;
        state.dn[0] = 1;
        for (size_t step = 0; step < 3; ++step) {
            step_2d(state, 2, 0);
            write_element(output, 7 + step * 2, state.p[2].value());
            write_element(output, 8 + step * 2, state.dc[0].value());
        }
        write_element(output, 13, state.dj[0].value());
        write_element(output, 14, state.dn[0].value());
        write_element(output, 15, state.m[0].value());
        const auto dividend = read_element<uint32_t>(input, 3);
        const auto divisor = read_element<uint32_t>(input, 4);
        const auto quotient = read_element<uint32_t>(input, 5);
        const auto amount = read_element<int32_t>(input, 6);
        const auto division = divs(dividend, quotient, divisor);
        const std::array<uint32_t, 7> division_and_shift{
            division.remainder, division.quotient, ashl(dividend, amount), lshl(dividend, amount),
            quotient, std::bit_cast<uint32_t>(amount), quotient,
        };
        write_array(output, 64, division_and_shift);

        state.p[2] = 0;
        state.m[0] = 4;
        state.dj[0] = 20;
        state.dj[4] = uint32_t(-108);
        state.dc[0] = 0;
        state.dn[4] = 2;
        for (size_t step = 0; step < 8; ++step) {
            step_3d(state, 2, 0);
            write_element(output, 24 + step * 3, state.p[2].value());
            write_element(output, 25 + step * 3, state.dc[0].value());
            write_element(output, 26 + step * 3, state.dc[4].value());
        }
        write_element(output, 48, select(condition == 0, 1, 2));
        state.pc = 16;
        ControlFlow control_flow(state);
        std::optional<Branch> taken;
        if (condition != 0) {
            taken = Branch{BranchKind::jump, 64};
        }
        control_flow.retire_packet(6, taken);
        write_element(output, 54, uint32_t{17});
        for (size_t delay = 0; delay < 6 && state.pc.value() < 64; ++delay) {
            write_element(output, 49 + delay, uint32_t{42});
            control_flow.retire_packet(4);
        }
        const auto counter = read_element<uint32_t>(input, 7);
        const auto decremented = jnzd(counter);
        write_element(output, 55, select(decremented.taken, 17, 42));
        write_element(output, 56, decremented.counter.value);
        write_element(output, 57, uint32_t(decremented.counter.carry));
        state.pc = 128;
        write_element(output, 58, uint32_t{42});
        control_flow.retire_packet(6, Branch{BranchKind::call, 192});
        for (unsigned delay = 0; delay < 5; ++delay) {
            control_flow.retire_packet(2);
        }
        if (state.pc.value() == 192) {
            write_element(output, 59, uint32_t{17});
            control_flow.retire_packet(4, Branch{BranchKind::return_to_link});
            for (unsigned delay = 0; delay < 5; ++delay) {
                control_flow.retire_packet(2);
            }
        }
        if (state.pc.value() == 144) {
            write_element(output, 60, uint32_t{42});
        }
        const auto first_mode = read_element<uint32_t>(input, 8);
        for (size_t index = 0; index < 4; ++index) {
            write_array(output, 256 + index * 64, vbcstshfl(0x44221188u, first_mode + index));
        }
        std::copy_n(input.begin(), 64, state.local_sram.begin());
        Word20 read_pointer = 36;
        write_element(output, 128, uint32_t(load_post_1d<int8_t>(state, read_pointer, 4)));
        write_element(output, 129, uint32_t(load_post_1d<uint8_t>(state, read_pointer, 4)));
        write_element(output, 130, uint32_t(load_post_1d<int16_t>(state, read_pointer, 4)));
        write_element(output, 131, uint32_t(load_post_1d<uint16_t>(state, read_pointer, 4)));
        state.p[2] = 36;
        state.dj[2] = 4;
        state.dn[2] = 1;
        state.m[2] = 12;
        for (size_t i = 0; i < 4; ++i) {
            write_element(output, 132 + i, uint32_t(load_post_2d<int16_t>(state, 2, 2)));
        }
        state.p[2] = 36;
        state.dc[2] = 0;
        state.dj[6] = 8;
        state.dn[6] = 1;
        state.m[2] = uint32_t(-12);
        for (size_t i = 0; i < 8; ++i) {
            write_element(output, 136 + i, uint32_t(load_post_3d<uint16_t>(state, 2, 2)));
        }
        write_element(output, 144, state.dc[2].value());
        write_element(output, 145, state.dc[6].value());
        Word20 write_pointer = 80;
        store_post_1d<uint8_t>(state, write_pointer, 2, 0x12);
        store_local<uint16_t>(state, write_pointer, 0xde12);
        write_element(output, 148, load_local<uint32_t>(state, 80));
        const auto difference = sub(dividend, divisor);
        const auto absolute = abs_scalar(dividend);
        const auto signed_dividend = std::bit_cast<int32_t>(dividend);
        const auto signed_divisor = std::bit_cast<int32_t>(divisor);
        const std::array<uint32_t, 22> scalar_outputs{
            difference.value, sub(dividend, divisor, difference.carry).value, absolute.value,
            absolute.carry, uint32_t(-512), uint32_t(-1024), 1023, 0x80012345u,
            dividend & divisor, dividend | divisor, dividend ^ divisor,
            dividend == divisor, dividend != divisor, signed_dividend >= signed_divisor,
            dividend >= divisor, signed_dividend < signed_divisor, dividend < divisor,
            dividend == 0, dividend != 0, extend<8, false>(dividend), extend<16, false>(dividend),
            select(dividend == divisor, dividend, divisor),
        };
        write_array(output, 160 * 4, scalar_outputs);
        const auto shift = read_element<uint32_t>(input, 15);
        for (size_t i = 0; i < 3; ++i) {
            state.control.saturation = Saturation(fixture::sat[i]);
            state.status.ups_overflow = state.status.srs_overflow = false;
            auto conversion = std::span(output).subspan((192 + 32 * i) * 4);
            const auto upshifted = vlda_ups<int32_t, uint16_t, 16>(state, 0, shift, true);
            const auto truncated = vsrs<int16_t>(state, upshifted, 2, true);
            write_array(conversion, 0, upshifted);
            write_array(conversion, 64, truncated);
            write_element(conversion, 24, uint32_t(state.status.ups_overflow));
            write_element(conversion, 25, uint32_t(state.status.srs_overflow));
        }
        for (unsigned control = 0; control < 4; ++control) {
            auto conversion = std::span(output).subspan((288 + 32 * control) * 4);
            state.control.saturation = Saturation::asymmetric;
            state.control.ups_sign = (control & 2) != 0;
            state.control.srs_sign = (control & 1) != 0;
            const auto accumulator = vlda_ups<int32_t, uint16_t, 16>(state, 0, shift);
            vst_srs<int16_t>(state, 4096, accumulator, 2);
            write_array(conversion, 0, accumulator);
            write_array(conversion, 64, load_agu<std::array<uint16_t, 16>>(state, 4096));
        }
        for (unsigned delay = 0; delay <= 8; ++delay) {
            state.r[4] = 0x89abcdefu;
            const ScalarOperation load{ScalarOpcode::load32, 4};
            const ScalarOperation capture{ScalarOpcode::move, 5, 4};
            if (delay == 0) {
                pipe.issue({load, capture});
            } else {
                pipe.issue({load});
                for (unsigned gap = 1; gap < delay; ++gap) {
                    pipe.issue({});
                }
                pipe.issue({capture});
            }
            write_element(output, 416 + delay, state.r[5]);
            for (unsigned gap = 0; gap < 8; ++gap) {
                pipe.issue({});
            }
        }
        for (unsigned mode = 0; mode < 2; ++mode) {
            const auto element = mode ? SparseElement::i16 : SparseElement::i8;
            auto stream = std::span<const std::byte>(input).first(input_size).subspan(64);
            state.status.sparse_overflow = state.status.compression_underflow = false;
            size_t index = 432 + 8 * mode;
            for (unsigned action = 0; action < 3; ++action) {
                if (action != 0) {
                    sparse_read(state, stream, element, action == 2);
                }
                write_element(output, index++, uint32_t(state.status.sparse_overflow));
                write_element(output, index++, uint32_t(state.status.compression_underflow));
            }
        }
        const auto complex_config = decode_matrix_config(read_element<uint32_t>(input, 48));
        const auto complex_product = std::get<MatrixAcc64>(matrix_integer_product(
            complex_config, input, std::span(input).subspan(128)));
        write_array(output, 448 * 4, combine_matrix_acc(complex_product, {}, {}, complex_config));
        state.r[12] = read_element<uint32_t>(input, 0);
        state.r[13] = read_element<uint32_t>(input, 1);
        const ScalarOperation read_move{ScalarOpcode::move, 5, 4};
        auto test_delay = [&](ScalarOperation producer, unsigned gap) {
            state.r[4] = 0x89abcdef;
            if (gap == 0) {
                pipe.issue({producer, read_move});
            } else {
                pipe.issue({producer});
                for (unsigned packet = 1; packet < gap; ++packet) {
                    pipe.issue({});
                }
                pipe.issue({read_move});
            }
            for (unsigned packet = 0; packet < 8; ++packet) {
                pipe.issue({});
            }
            return state.r[5];
        };
        size_t delay_offset = 480;
        for (unsigned delay = 1; delay <= 6; ++delay) {
            for (unsigned gap = 1; gap <= 8; ++gap) {
                const ScalarOperation producer{ScalarOpcode::move, 4, 12, 0, 0, 0, delay};
                write_element(output, delay_offset++, test_delay(producer, gap));
            }
        }
        for (unsigned gap = 0; gap < 8; ++gap) {
            const ScalarOperation producer{ScalarOpcode::mul, 4, 12, 13};
            write_element(output, delay_offset++, test_delay(producer, gap));
        }
        state.lc = read_element<uint32_t>(input, 49);
        state.ls = 16;
        state.le = 20;
        state.pc = state.ls;
        uint32_t body_sum = 0, end_sum = 0;
        while (state.pc.value() <= state.le.value()) {
            if (state.pc.value() == state.ls.value()) {
                body_sum += 3;
            } else {
                end_sum += 5;
            }
            control_flow.retire_packet(4);
        }
        write_element(output, 544, body_sum);
        write_element(output, 545, end_sum);
        write_element(output, 546, state.lc);
        std::copy_n(input.begin(), input_size, state.local_sram.begin());
        state.p[2] = 224 + read_element<uint32_t>(input, 50);
        state.status.compression_underflow = false;
        size_t compression_output = 552;
        auto record_compression = [&] {
            write_element(output, compression_output++, state.p[2].value());
            write_element(output, compression_output++, state.decompression_position_known ? state.dp.value() : 0);
            write_element(output, compression_output++, uint32_t(state.status.compression_underflow));
        };
        compression_reset(state, state.p[2]);
        record_compression();
        compression_fill(state, state.p[2]);
        record_compression();
        for (unsigned access = 0; access < 3; ++access) {
            const auto data = compression_read(state, state.p[2], access != 0);
            record_compression();
            if (data) {
                write_array(output, 568 * 4 + access * 32, *data);
            }
        }
        const auto index = read_element<uint32_t>(input, 3);
        const auto source8 = read_array<uint8_t, 64>(input, 0);
        const auto source16 = read_array<uint16_t, 32>(input, 0);
        const auto source32 = read_array<uint32_t, 16>(input, 0);
        const auto source64 = read_array<uint64_t, 8>(input, 0);
        write_array(output, (592 + 0) * 4, vextbcst(source8, index));
        write_array(output, (592 + 16) * 4, vextbcst(source16, index));
        write_array(output, (592 + 32) * 4, vextbcst(source32, index));
        write_array(output, (592 + 48) * 4, vextbcst(source64, index));
        auto accum = state.accum.cm(1);
        std::copy_n(input.begin(), 64, accum.begin());
        write_array(accum, 64, vextbcst(source64, index));
        vmov_accumulator(state, 2, 1);
        std::ranges::copy(state.accum.cm(2), output.begin() + (592 + 64) * 4);
        pipe.issue({{ScalarOpcode::move_counter, 24}});
        for (unsigned wait = 0; wait < 11; ++wait) {
            pipe.issue({});
        }
        pipe.issue({{ScalarOpcode::move_counter, 26}});
        write_element(output, 688, sub(state.r[26], state.r[24]).value);
        const auto fp_input = read_element<uint16_t>(input, 104);
        const auto fp_other = read_element<uint16_t>(input, 106);
        const auto fp32_input = read_element<uint32_t>(input, 54);
        const auto terms = vbcst<FloatingTerm, 8>(bfloat_product(fp_input, fp_other));
        const auto matrix_flags = aligned_fp32_sum_with_status(terms).flags;
        const auto f2i_flags = bfloat_floor_with_status(fp_input, 0).flags;
        const auto f2f_flags = fp32_to_bfloat_with_status(fp32_input, Rounding::nearest_even).flags;
        const unsigned masks[] = {0, 31, 5, 0};
        for (unsigned trial = 0; trial < std::size(masks); ++trial) {
            const size_t base = 696 + 3 * trial;
            const unsigned initial = trial < 2 ? 0 : 10;
            state.status.fp_flags = state.status.f2i_flags = state.status.f2f_flags = initial;
            update_fp_flags(state.status.fp_flags, masks[trial], matrix_flags);
            update_fp_flags(state.status.f2i_flags, masks[trial], f2i_flags);
            update_fp_flags(state.status.f2f_flags, masks[trial], f2f_flags);
            write_element(output, base, uint32_t(state.status.fp_flags));
            write_element(output, base + 1, uint32_t(state.status.f2i_flags));
            write_element(output, base + 2, uint32_t(state.status.f2f_flags));
        }
        compression_output = 712;
        state.p[2] = 444;
        state.status.compression_underflow = false;
        compression_reset(state, state.p[2]);
        record_compression();
        compression_fill(state, state.p[2]);
        if (read_element<uint32_t>(input, 2) != 0) {
            compression_fill(state, state.p[2]);
        }
        for (unsigned access = 0; access < 4; ++access) {
            const auto data = compression_read(state, state.p[2], true);
            record_compression();
            if (data) {
                write_array(output, 728 * 4 + access * 32, *data);
            }
        }
        constexpr unsigned fused_begin = 760;
        const auto converted = vlda_conv(state, 0);
        write_array(output, fused_begin * 4, converted);
        state.control.rounding = Rounding::nearest_even;
        state.control.saturation = Saturation::symmetric;
        vst_conv(state, (fused_begin + 16) * 4, converted);
        const auto unpacked = vldb_unpack<8, int16_t>(state, 0);
        write_array(output, (fused_begin + 24) * 4, unpacked);
        vst_pack<8>(state, (fused_begin + 40) * 4, unpacked);
        vst_pack<8>(state, (fused_begin + 48) * 4, read_array<int16_t, 32>(input, 0));
        std::ranges::copy(std::span(state.local_sram).subspan((fused_begin + 16) * 4, 32),
                          output.begin() + (fused_begin + 16) * 4);
        std::ranges::copy(std::span(state.local_sram).subspan((fused_begin + 40) * 4, 64),
                          output.begin() + (fused_begin + 40) * 4);
        const auto mixed_bf16 = read_array<uint16_t, 32>(input, 640);
        const auto mixed_fp32 = read_array<uint32_t, 16>(input, 704);
        const auto mixed_product = matrix_bfloat_4xKx4_with_status<8>(mixed_bf16, vbcst<uint16_t, 32>(0x3f80));
        for (unsigned trial = 0; trial < 2; ++trial) {
            const uint8_t mask = trial == 0 ? 31 : 21;
            const uint8_t initial = trial == 0 ? 0 : 2;
            state.status.fp_flags = state.status.f2i_flags = state.status.f2f_flags = initial;
            state.control.f2f_mask = mask;
            update_fp_flags(state.status.fp_flags, mask, mixed_product.flags);
            for (unsigned lane = 0; lane < 16; ++lane) {
                update_fp_flags(state.status.f2i_flags, mask, bfloat_floor_with_status(mixed_bf16[lane], 0).flags);
            }
            vst_conv(state, 0, mixed_fp32);
            write_array(output, (816 + 3 * trial) * 4, std::array{
                uint32_t(state.status.fp_flags), uint32_t(state.status.f2i_flags), uint32_t(state.status.f2f_flags)});
        }
        constexpr unsigned packet_begin = 824;
        constexpr unsigned packet_output_address = packet_begin * 4;
        state.r[4] = a;
        state.r[5] = b;
        state.p[0] = 0;
        state.p[1] = packet_output_address;
        store_local(state, 4, b);
        const auto packet_vector = read_array<std::byte, 32>(input, 32);
        std::ranges::copy(std::span(input).first(64), state.accum.bm(0, false).begin());
        pipe.issue({{ScalarOpcode::load32, 7, 0, 0, 0, 4},
                    {ScalarOpcode::store32, 0, 1, 4},
                    {ScalarOpcode::add, 4, 4, 5},
                    {ScalarOpcode::move, 6, 4}});
        std::ranges::copy(packet_vector, state.vector.wl(1).begin());
        vclr(state, 0);
        for (unsigned wait = 0; wait < 8; ++wait) {
            pipe.issue({});
        }
        write_array(output, packet_output_address, std::array{
            load_local<uint32_t>(state, packet_output_address), state.r[4], state.r[6], state.r[7]});
        std::ranges::copy(state.vector.wl(1), output.begin() + (packet_begin + 8) * 4);
        std::ranges::copy(state.accum.bm(0, false), output.begin() + (packet_begin + 16) * 4);
        state.sp = 4096;
        spadd(state, 128);
        store_stack(state, -4, state.r[4]);
        store_stack(state, -64, packet_vector);
        std::array<uint32_t, 8> accumulator_half{};
        std::copy_n(converted.begin(), accumulator_half.size(), accumulator_half.begin());
        store_stack(state, -96, accumulator_half);
        write_array(output, (packet_begin + 32) * 4, load_stack<std::array<std::byte, 32>>(state, -64));
        write_array(output, (packet_begin + 40) * 4, load_stack<std::array<uint32_t, 8>>(state, -96));
        write_element(output, packet_begin + 48, load_stack<uint32_t>(state, -4));
        spadd(state, -128);
        for (unsigned fills = 1; fills <= 4; ++fills) {
            const unsigned sparse_begin = 880 + 40 * (fills - 1);
            compression_output = sparse_begin;
            state.p[2] = 352 + read_element<uint32_t>(input, 50);
            state.status.compression_underflow = state.status.sparse_overflow = false;
            compression_reset(state, state.p[2]);
            record_compression();
            for (unsigned fill = 0; fill < fills; ++fill) {
                compression_fill(state, state.p[2]);
            }
            record_compression();
            for (unsigned access = 0; access < 3; ++access) {
                state.status.compression_underflow = false;
                const auto block = sparse_read(state, state.p[2], SparseElement::i8, access != 0);
                record_compression();
                if (block) {
                    write_array(output, (sparse_begin + 16 + 8 * access) * 4, block->data);
                }
            }
        }
        constexpr unsigned mask_begin = 1040;
        using MaskBytes = std::array<std::byte, 16>;
        spadd(state, 128);
        store_stack(state, -16, read_array<std::byte, 16>(input, 0));
        state.vector.q[1] = load_stack<MaskBytes>(state, -16);
        spadd(state, -128);
        write_array(output, mask_begin * 4, state.vector.q[1]);
        write_array(output, (mask_begin + 4) * 4, read_array<std::byte, 16>(input, 32));
        const Word20 access_address = read_element<uint32_t>(input, 31);
        std::copy_n(input.begin(), 64, state.local_sram.begin());
        write_array(output, (mask_begin + 8) * 4, std::array{
            load_agu<uint32_t>(state, access_address), uint32_t(load_agu<uint16_t>(state, access_address)),
            uint32_t(load_agu<uint8_t>(state, access_address))});
        write_array(output, (mask_begin + 16) * 4, load_agu<std::array<std::byte, 32>>(state, access_address));
        write_array(output, (mask_begin + 24) * 4, load_agu<MaskBytes>(state, access_address));
        constexpr unsigned delay_begin = 1072;
        const auto vector_x = read_array<std::byte, 64>(input, 0);
        const auto vector_y = read_array<std::byte, 64>(input, 64);
        const auto sum_vector = std::bit_cast<VectorBytes>(vadd(std::bit_cast<std::array<uint32_t, 16>>(vector_x),
                                                               std::bit_cast<std::array<uint32_t, 16>>(vector_y)));
        const auto shuffle_vector = vshuffle(vector_x, vector_y, 5);
        size_t delay_offset_bytes = delay_begin * 4;
        for (const auto& result : {sum_vector, shuffle_vector}) {
            for (unsigned gap = 0; gap < 4; ++gap) {
                std::ranges::copy(vector_x, state.vector.x(2).begin());
                pipe.schedule_datapath_write(state.vector.x(2), result, 2);
                for (unsigned packet = 0; packet < gap; ++packet) {
                    pipe.issue({});
                }
                std::ranges::copy(state.vector.wl(2), output.begin() + delay_offset_bytes);
                delay_offset_bytes += 32;
                for (unsigned packet = 0; packet < 2; ++packet) {
                    pipe.issue({});
                }
            }
        }
        const auto matrix_result = std::get<MatrixAcc32>(
            matrix_integer_product(decode_matrix_config(0x308), vector_x, vector_y));
        for (unsigned gap = 0; gap < 8; ++gap) {
            std::ranges::copy(vector_x, state.accum.bm(0, false).begin());
            pipe.schedule_datapath_write(state.accum.cm(0), std::as_bytes(std::span(matrix_result)), 5);
            for (unsigned packet = 0; packet < gap; ++packet) {
                pipe.issue({});
            }
            write_element(output, delay_begin + 64 + gap, read_element<uint32_t>(state.accum.bm(0, false), 0));
            for (unsigned packet = 0; packet < 5; ++packet) {
                pipe.issue({});
            }
        }
        constexpr unsigned depth_begin = 1144;
        compression_output = depth_begin;
        state.p[2] = 768;
        state.status.compression_underflow = false;
        compression_reset(state, state.p[2]);
        const auto fill_count = read_element<uint32_t>(input, 55);
        for (unsigned fill = 0; fill < fill_count; ++fill) {
            compression_fill(state, state.p[2]);
        }
        const auto decoded = compression_read(state, state.p[2], false);
        record_compression();
        if (decoded) {
            write_array(output, (depth_begin + 8) * 4, *decoded);
        }
        compression_output = depth_begin + 16;
        for (unsigned access = 0; access < 6; ++access) {
            const auto result = compression_read(state, state.p[2], true);
            record_compression();
            if (result) {
                write_array(output, (depth_begin + 40 + 8 * access) * 4, *result);
            }
        }
        compression_output = 1232;
        state.p[2] = 444;
        state.status.compression_underflow = false;
        compression_reset(state, state.p[2]);
        record_compression();
        for (unsigned access = 0; access < 2; ++access) {
            state.status.compression_underflow = false;
            compression_read(state, state.p[2], true);
            record_compression();
        }
        state.status.ups_overflow = state.status.srs_overflow = true;
        const auto upshifted = vlda_ups<int32_t, uint16_t, 16>(state, 0, 0, true);
        vsrs<int16_t>(state, upshifted, 0, true);
        write_element(output, 1248, uint32_t(state.status.ups_overflow));
        write_element(output, 1249, uint32_t(state.status.srs_overflow));
        const auto x_bytes = std::bit_cast<std::array<uint8_t, 64>>(vector_x);
        const auto x_words = std::bit_cast<std::array<uint16_t, 32>>(vector_x);
        const auto y_words = std::bit_cast<std::array<uint16_t, 32>>(vector_y);
        for (unsigned sign = 0; sign < 2; ++sign) {
            state.control.vadd_sign = sign != 0;
            write_array(output, (1256 + 4 * sign) * 4, std::array{
                vextract_scalar(state, x_bytes, access_address.value()),
                vextract_scalar(state, x_words, access_address.value()),
                vextract_scalar(state, x_bytes, access_address.value(), true),
                uint32_t(compare_mask(state, x_words, y_words, std::less<>{}))});
        }
    } else {
        reference(input, output);
    }
    std::cout.write(reinterpret_cast<const char*>(output.data()), output_size);
    return !std::cout;
}
