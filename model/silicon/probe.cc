#include <aiev2intrin.h>
#include <stdint.h>

#include "fixture.hpp"

// Keep the 20-bit mask after the backend widens a pointer difference to i32.
__attribute__((noinline)) static unsigned wrap20(uint32_t offset) {
    return offset & 0xfffffu;
}

static unsigned relative_pointer(const void* pointer, uintptr_t base) {
    return wrap20(reinterpret_cast<uintptr_t>(pointer) - base);
}

__attribute__((noinline)) static void probe_float_conversion(const int32_t* input, int32_t* converted) {
    alignas(64) uint32_t fp_bits[16];
    alignas(32) uint16_t bf_bits[16];
    for (unsigned i = 0; i < 16; ++i) {
        fp_bits[i] = fixture::float_convert_bits[i] ^ (uint32_t(input[96]) << 31);
        bf_bits[i] = fixture::fixed_convert_bits[i] ^ (uint32_t(input[97]) << 15);
    }
    const auto fp = __builtin_bit_cast(v16accfloat, *reinterpret_cast<v16int32*>(fp_bits));
    const auto bf = *reinterpret_cast<v16bfloat16*>(bf_bits);
    set_rnd(fixture::rnd[input[100] % 10]);
    *reinterpret_cast<v16bfloat16*>(converted) = to_v16bfloat16(fp);
    set_rnd(rnd_floor);
    *reinterpret_cast<v16int32*>(converted + 16) = __builtin_bit_cast(v16int32, ups_to_v16accfloat(bf));
    *reinterpret_cast<v16int32*>(converted + 32) = bfloat16_to_int(bf, input[98] + 2 * input[99]);
    const auto vb = *reinterpret_cast<const v16int32*>(input + 48);
    *reinterpret_cast<v16int32*>(converted + 48) = broadcast_elem(vb, input[96] + 5);
}

__attribute__((noinline)) static void probe_accumulators(const int32_t* input, int32_t* output) {
    const auto lhs = *reinterpret_cast<const v64int8*>(input + 64);
    const auto rhs = *reinterpret_cast<const v64int8*>(input + 80);
    const auto lhs16 = *reinterpret_cast<const v32int16*>(input + 64);
    const auto first = mul_4x8_8x8(lhs, rhs);
    const auto second = mul_4x4_4x8(lhs16, rhs);
    const unsigned flags = input[100];
    const int zero = flags & 1;
    const int shift16 = (flags >> 1) & 1;
    const int sub_product = (flags >> 2) & 1;
    const int sub_first = (flags >> 3) & 1;
    const int sub_second = (flags >> 4) & 1;
    auto* result = reinterpret_cast<v32int32*>(output);
    result[0] = __builtin_bit_cast(v32int32, negmul_4x8_8x8_conf(lhs, 1, rhs, 1, sub_product));
    result[1] = __builtin_bit_cast(v32int32, negmac_4x8_8x8_conf(lhs, 1, rhs, 1, second, zero, sub_product, sub_first));
    result[2] = __builtin_bit_cast(v32int32, negmsc_4x8_8x8_conf(lhs, 1, rhs, 1, second, zero, sub_product, sub_first));
    result[3] = __builtin_bit_cast(v32int32, add_conf(first, second, zero, shift16, sub_first, sub_second));
    result[4] = __builtin_bit_cast(v32int32, sub_conf(first, second, zero, shift16, sub_first, sub_second));
    result[5] = __builtin_bit_cast(v32int32, negadd_conf(first, second, zero, shift16, sub_first, sub_second));
    result[6] = __builtin_bit_cast(v32int32, neg_conf(first, zero, shift16, sub_first));
    result[7] = __builtin_bit_cast(v32int32, broadcast_zero_to_v32acc32());
    const auto lhs32 = *reinterpret_cast<const v16int32*>(input + 64);
    const auto rhs16 = *reinterpret_cast<const v32int16*>(input + 80);
    *reinterpret_cast<v16int64*>(output + 8 * 32) = __builtin_bit_cast(v16int64, mul_2x4_4x8(lhs32, rhs16));
}

__attribute__((noinline)) static void probe_float_accumulators(const int32_t* input, int32_t* output) {
    const auto lhs = *reinterpret_cast<const v32bfloat16*>(input + 112);
    const auto rhs = *reinterpret_cast<const v32bfloat16*>(input + 128);
    const auto first = mul_4x8_8x4(lhs, rhs);
    const auto second = __builtin_bit_cast(v16accfloat, *reinterpret_cast<const v16int32*>(input + 64));
    const auto flags = input[100];
    const int zero = flags & 1;
    const int sub_product = (flags >> 1) & 1;
    const int sub_first = (flags >> 2) & 1;
    const int sub_second = (flags >> 3) & 1;
    auto* result = reinterpret_cast<v16accfloat*>(output);
    result[0] = negmul_4x8_8x4_conf(lhs, rhs, sub_product);
    result[1] = msc_4x8_8x4_conf(lhs, rhs, first, zero, sub_product, sub_first);
    result[2] = addmac_4x8_8x4_conf(lhs, rhs, first, second, zero, sub_product, sub_first, sub_second);
    result[3] = addmsc_4x8_8x4_conf(lhs, rhs, first, second, zero, sub_product, sub_first, sub_second);
    result[4] = add_conf(first, second, zero, sub_first, sub_second);
    result[5] = sub_conf(first, second, zero, sub_first, sub_second);
    const auto conf = aiev2_compute_control(0, 0, 2, 3, 0, zero, 0, 0, sub_first, sub_second, 0);
    result[6] = __builtin_aiev2_negsub_accfloat(first, second, conf);
    result[7] = neg_conf(first, zero, sub_first);
    result[8] = broadcast_zero_to_v16accfloat();
    result[9] = __builtin_aiev2_negadd_accfloat(first, second, conf);
}

__attribute__((noinline)) static void probe_loads_and_shift(const int32_t* input, int32_t* output) {
    v8int32 addresses{};
    for (unsigned i = 0; i < 8; ++i) {
        addresses[i] = reinterpret_cast<uintptr_t>(input + 4 * i) + ((unsigned(input[100]) + i) & 15);
    }
    auto* gathers = reinterpret_cast<v8int32*>(output + fixture::gather_begin);
    gathers[0] = load_4x16_lo(addresses);
    gathers[1] = load_4x16_hi(addresses);
    gathers[2] = load_4x32_lo(addresses);
    gathers[3] = load_4x32_hi(addresses);
    gathers[4] = load_4x64_lo(addresses);
    gathers[5] = load_4x64_hi(addresses);
    auto* shifts = reinterpret_cast<v16int32*>(output + fixture::align_shift_begin);
    const auto left = *reinterpret_cast<const v16int32*>(input);
    const auto right = *reinterpret_cast<const v16int32*>(input + 16);
    const auto step = input[100] & 15;
    const auto shift = 3u + 7u * (unsigned(input[100]) >> 2);
    shifts[0] = shiftx(left, right, step, shift);
    shifts[1] = shiftx(left, right, step, shift + 64);
}

__attribute__((noinline)) static void probe_conversions64(const int32_t* input, int32_t* output) {
    const unsigned testcase = input[100];
    const auto shift = fixture::conversion64_shifts[testcase / 4];
    const auto sign = testcase & 1;
    set_satmode(fixture::sat[testcase % 3]);
    set_rnd(fixture::rnd[testcase % 10]);
    const auto ints16 = *reinterpret_cast<const v16int16*>(input + 144);
    const auto ints32 = *reinterpret_cast<const v8int32*>(input + 32);
    auto* results = output + fixture::conversion64_begin;
    *reinterpret_cast<v16acc64*>(results) = lups(ints16, shift, sign);
    *reinterpret_cast<v8acc64*>(results + 32) = lups(ints32, shift, sign);
    const auto accumulator = *reinterpret_cast<const v16acc64*>(input + 64);
    *reinterpret_cast<v16int32*>(results + 48) = lsrs(accumulator, shift, sign);
    *reinterpret_cast<v16int16*>(results + 64) = ssrs(accumulator, shift, sign);
    set_satmode(0);
    set_rnd(rnd_floor);
}

__attribute__((noinline)) static void probe_pack_and_compare(const int32_t* input, int32_t* output) {
    const unsigned testcase = input[100];
    const auto sign = testcase & 1;
    set_satmode(fixture::sat[testcase % 3]);
    auto* packed = output + fixture::pack_begin;
    const auto data8 = *reinterpret_cast<const v64int8*>(input + 64);
    const auto data16 = *reinterpret_cast<const v32int16*>(input + 64);
    const auto nibbles = pack(data8, sign);
    const auto bytes = pack(data16, sign);
    *reinterpret_cast<v64int4*>(packed) = nibbles;
    *reinterpret_cast<v32int8*>(packed + 8) = bytes;
    *reinterpret_cast<v64int8*>(packed + 16) = unpack(nibbles, sign);
    *reinterpret_cast<v32int16*>(packed + 32) = unpack(bytes, sign);
    set_satmode(0);

    const auto a = *reinterpret_cast<const v32bfloat16*>(input + 112);
    const auto b = *reinterpret_cast<const v32bfloat16*>(input + 128);
    auto* result = output + fixture::compare_bfloat_begin;
    unsigned maxmask, minmask;
    *reinterpret_cast<v32bfloat16*>(result) = max_lt(a, b, maxmask);
    *reinterpret_cast<v32bfloat16*>(result + 16) = min_ge(a, b, minmask);
    result[32] = lt(a, b);
    result[33] = ge(a, b);
    result[34] = maxmask;
    result[35] = minmask;
}

__attribute__((noinline)) static void probe_tile_register(const int32_t* input, int32_t* output) {
    auto* result = output + fixture::tile_register_begin;
    constexpr auto address = fixture::tile_register_offset;
    const auto saved = read_tm(address);
    write_tm(unsigned(input[100]) | 0xa5a5ffc0u, address);
    __builtin_aiev2_sched_barrier();
    result[0] = read_tm(address);
    write_tm(saved, address);
    __builtin_aiev2_sched_barrier();
    result[1] = read_tm(address);
    result[2] = saved;
}

template<class Compressed>
__attribute__((noinline)) static void probe_sparse_partial(unsigned base_value, int32_t* output) {
    alignas(32) uint32_t stream[32]{};
    unsigned word = 0;
    for (unsigned half = 0; half < 2; ++half) {
        const auto lo = fixture::sparse_partial_mask[2 * half];
        const auto hi = fixture::sparse_partial_mask[2 * half + 1];
        stream[word++] = lo;
        stream[word++] = hi;
        const auto bytes = __builtin_popcount(lo) + __builtin_popcount(hi);
        auto* data = reinterpret_cast<uint8_t*>(stream + word);
        for (unsigned i = 0; i < bytes; ++i) {
            data[i] = base_value + i + 40 * half;
        }
        word += (bytes + 3) / 4;
    }
    auto* compressed = reinterpret_cast<Compressed*>(stream);
    sparse_reset(compressed);
    sparse_fill(compressed);
    sparse_fill(compressed);
    sparse_fill(compressed);
    sparse_fill(compressed);
    const auto decoded = sparse_pop(compressed);
    *reinterpret_cast<v16int32*>(output) = __builtin_bit_cast(v16int32, decoded.data);
    const auto mask = decoded.mask;
    __builtin_memcpy(output + 16, &mask, 16);
}

__attribute__((noinline)) static void probe_sparse_wide(unsigned mode, int32_t* output) {
    alignas(32) uint32_t stream[32]{};
    for (unsigned block = 0; block < 2; ++block) {
        stream[10 * block] = fixture::sparse_wide_masks[(2 * block + mode) & 3];
        stream[10 * block + 1] = fixture::sparse_wide_masks[(2 * block + mode + 1) & 3];
        for (unsigned word = 0; word < 8; ++word) {
            const uint32_t low = fixture::sparse_wide_values[(3 * word + block + mode) & 7];
            const uint32_t high = fixture::sparse_wide_values[(3 * word + 2 * block + mode + 1) & 7];
            stream[10 * block + 2 + word] = low | (high << 16);
        }
    }
    alignas(128) uint16_t left[64];
    alignas(64) int16_t integer_left[32]{};
    for (unsigned lane = 0; lane < 64; ++lane) {
        left[lane] = fixture::sparse_wide_values[(3 * lane + lane / 7 + mode / 4) & 7];
    }
    for (unsigned lane = 0; lane < 16; ++lane) {
        integer_left[lane] = __builtin_bit_cast(int16_t, left[lane]) / 32;
    }
    auto* bf = reinterpret_cast<v64bfloat16_sparse_compress*>(stream);
    sparse_reset(bf);
    sparse_fill(bf);
    sparse_fill(bf);
    sparse_fill(bf);
    sparse_fill(bf);
    const auto bf_rhs = sparse_pop(bf);
    const auto bf_lhs = *reinterpret_cast<const v64bfloat16*>(left);
    *reinterpret_cast<v16int32*>(output + 32) =
        __builtin_bit_cast(v16int32, mul_4x16_16x4(bf_lhs, bf_rhs));
    auto* si = reinterpret_cast<v64int16_sparse_compress*>(stream);
    sparse_reset(si);
    sparse_fill(si);
    sparse_fill(si);
    sparse_fill(si);
    sparse_fill(si);
    const auto si_rhs = sparse_pop(si);
    *reinterpret_cast<v16int32*>(output) = __builtin_bit_cast(v16int32, si_rhs.data);
    const auto mask = si_rhs.mask;
    __builtin_memcpy(output + 16, &mask, 16);
    const auto si_lhs = *reinterpret_cast<const v32int16*>(integer_left);
    *reinterpret_cast<v16int64*>(output + 48) =
        __builtin_bit_cast(v16int64, mul_2x8_8x8(si_lhs, si_rhs));
}

__attribute__((noinline)) static void multiply_with_sparse_mask(
    const int8_t* basis, const int8_t* packed, const uint16_t* mask, int32_t* output) {
    const auto rhs = v128int8_sparse{*reinterpret_cast<const v64int8*>(packed),
                                   *reinterpret_cast<const sparsity_t*>(mask)};
    *reinterpret_cast<v32int32*>(output) = __builtin_bit_cast(v32int32,
        mul_4x16_16x8(*reinterpret_cast<const v64int8*>(basis), rhs));
}

__attribute__((noinline)) static void probe_sparse_mask_route(unsigned mode, int32_t* output) {
    alignas(64) int8_t basis[64]{};
    alignas(64) int8_t packed[64]{};
    alignas(16) uint16_t mask[8]{};
    for (unsigned row = 0; row < 4; ++row) {
        basis[16 * row + row] = 1;
    }
    for (unsigned column = 0; column < 8; ++column) {
        mask[column] = (column + mode) & 15u;
        packed[column] = 11 + column;
        packed[8 + column] = 83 + column;
    }
    multiply_with_sparse_mask(basis, packed, mask, output);
}

__attribute__((noinline)) static void probe_matrix_modes(unsigned index, int32_t* output) {
    alignas(64) int8_t bytes_left[64]{}, bytes_right[64];
    alignas(64) int16_t shorts_left[32]{}, shorts_right[32];
    bytes_left[index] = 1;
    if (index < 32) {
        shorts_left[index] = 1;
    }
    for (unsigned lane = 0; lane < 64; ++lane) {
        bytes_right[lane] = 1 + lane;
    }
    for (unsigned lane = 0; lane < 32; ++lane) {
        shorts_right[lane] = 1 + lane;
    }
    const auto a8 = *reinterpret_cast<const v64int8*>(bytes_left);
    const auto b8 = *reinterpret_cast<const v64int8*>(bytes_right);
    const auto a16 = *reinterpret_cast<const v32int16*>(shorts_left);
    const auto b16 = *reinterpret_cast<const v32int16*>(shorts_right);
    auto* s32 = reinterpret_cast<v32int32*>(output);
    auto* s64 = reinterpret_cast<v16int64*>(output + 32 * 7);
    s32[0] = __builtin_bit_cast(v32int32, mul_conv_32x8(a8, b8));
    s32[1] = __builtin_bit_cast(v32int32, mul_conv_4x4_8ch(a8, b8));
    s32[2] = __builtin_bit_cast(v32int32, mul_conv_8x8_4ch(a8, b8));
    s32[3] = __builtin_bit_cast(v32int32, mul_elem_32_2(a8, b8));
    s32[4] = __builtin_bit_cast(v32int32, mul_4x4_4x4_2ch(a16, b8));
    s32[5] = __builtin_bit_cast(v32int32, mul_4x2_2x8(a16, b16));
    s32[6] = __builtin_bit_cast(v32int32, mul_elem_32(a16, b16));
    s64[0] = __builtin_bit_cast(v16int64, mul_2x8_8x8(a16, b8));
    s64[1] = __builtin_bit_cast(v16int64, mul_4x8_8x4(a16, b8));
    s64[2] = __builtin_bit_cast(v16int64, mul_conv_16x4(a16, b16));
    s64[3] = __builtin_bit_cast(v16int64, mul_elem_16_2(a16, b16));
    s64[4] = __builtin_bit_cast(v16int64, mul_4x4_4x4(a16, b16));
}

__attribute__((noinline)) static void probe_remaining_matrix(const int32_t* input, int32_t* output) {
    const auto mode = unsigned(input[100]);
    alignas(32) uint32_t stream[32]{};
    for (unsigned block = 0; block < 2; ++block) {
        stream[10 * block] = fixture::sparse_mask_low[(mode + block) & 3];
        stream[10 * block + 1] = fixture::sparse_mask_high[(mode + block) & 3];
        for (unsigned i = 0; i < 8; ++i) {
            stream[10 * block + 2 + i] = uint32_t(input[80 + 8 * block + i]);
        }
    }
    auto* packed4 = reinterpret_cast<v256int4_sparse_compress*>(stream);
    sparse_reset(packed4);
    sparse_fill(packed4);
    sparse_fill(packed4);
    sparse_fill(packed4);
    sparse_fill(packed4);
    const auto sparse4 = sparse_pop(packed4);
    const auto lhs8 = *reinterpret_cast<const v128int8*>(input + 64);
    *reinterpret_cast<v32int32*>(output) = __builtin_bit_cast(v32int32, mul_4x32_32x8(lhs8, sparse4));
    auto* packed8 = reinterpret_cast<v128int8_sparse_compress*>(stream);
    sparse_reset(packed8);
    sparse_fill(packed8);
    sparse_fill(packed8);
    sparse_fill(packed8);
    sparse_fill(packed8);
    const auto sparse8 = sparse_pop(packed8);
    const auto lhs16 = *reinterpret_cast<const v32int16*>(input + 64);
    const auto rhs16 = *reinterpret_cast<const v32int16*>(input + 80);
    *reinterpret_cast<v16int64*>(output + 32) =
        __builtin_bit_cast(v16int64, mul_2x16_16x8(lhs16, sparse8));
    const auto lhs32 = *reinterpret_cast<const v16int32*>(input + 48);
    *reinterpret_cast<v16int64*>(output + 64) =
        __builtin_bit_cast(v16int64, mul_4x2_2x4(lhs32, rhs16));
    const auto complex32 = *reinterpret_cast<const v64int8*>(input + 64);
    const auto complex16 = *reinterpret_cast<const v16int32*>(input + 80);
    const bool signed_x = mode < 32 || (mode & 1);
    const bool signed_y = mode < 32 || (mode & 2);
    const unsigned sub_mask = mode < 32 ? 1u << (mode & 15) : (mode & 4 ? 0xfa : 0x0a);
    const auto complex_control = aiev2_compute_control(
        signed_x, signed_y, 1, 0, 1, 0, 0, (mode & 16) != 0, 0, 0, sub_mask);
    *reinterpret_cast<v16int64*>(output + 96) =
        __builtin_bit_cast(v16int64, __builtin_aiev2_I512_I512_ACC1024_acc64_mul_conf(
            complex32, complex16, complex_control));
    const auto lhs_bf = *reinterpret_cast<const v32bfloat16*>(input + 112);
    const auto rhs_bf = *reinterpret_cast<const v32bfloat16*>(input + 128);
    *reinterpret_cast<v16int32*>(output + 128) =
        __builtin_bit_cast(v16int32, mul_elem_16_2(lhs_bf, rhs_bf));
    *reinterpret_cast<v16int32*>(output + 144) = __builtin_bit_cast(v16int32, sparse4.data);
    const auto mask = sparse4.mask;
    __builtin_memcpy(output + 160, &mask, 16);
}

extern "C" void aie2_probe(int32_t* __restrict input, int32_t* __restrict output) {
    for (unsigned i = 0; i < fixture::output_words; ++i) {
        output[i] = 0;
    }
    const v16int32 a = *reinterpret_cast<const v16int32*>(input);
    const v16int32 b = *reinterpret_cast<const v16int32*>(input + 16);
    for (unsigned mode = 0; mode < fixture::shuffle_modes; ++mode) {
        *reinterpret_cast<v16int32*>(output + mode * 16) = shuffle(a, b, mode | unsigned(input[101]));
    }

    const auto source = __builtin_bit_cast(v16acc32, *reinterpret_cast<const v16int32*>(input + 32));
    auto* rounded = reinterpret_cast<v16int16*>(output + fixture::srs_begin);
    for (unsigned mode : fixture::rnd) {
        set_rnd(mode);
        for (unsigned saturation : fixture::sat) {
            set_satmode(saturation);
            *rounded++ = srs_to_v16int16(source, 2);
        }
    }
    set_rnd(rnd_floor);
    set_satmode(0);

    auto* agu = output + fixture::agu_begin;
    const auto base = reinterpret_cast<uintptr_t>(input + 32);
    auto* pointer = reinterpret_cast<char*>(input + 32);
    for (unsigned i = 0; i < 8; ++i) {
        pointer = byte_incr(pointer, -3);
        *agu++ = relative_pointer(pointer, base);
    }
    pointer = reinterpret_cast<char*>(input + 32);
    int count1 = 0;
    for (unsigned i = 0; i < 12; ++i) {
        pointer = add_2d_byte(pointer, 4, 2, count1, 20);
        *agu++ = relative_pointer(pointer, base);
        *agu++ = count1;
    }
    pointer = reinterpret_cast<char*>(input + 32);
    count1 = 0;
    int count2 = 0;
    for (unsigned i = 0; i < 16; ++i) {
        pointer = add_3d_byte(pointer, 4, 1, count1, 20, 2, count2, -108);
        *agu++ = relative_pointer(pointer, base);
        *agu++ = count1;
        *agu++ = count2;
    }

    const uint32_t a0 = input[32], b0 = input[34];
    auto* scalar = output + fixture::scalar_begin;
    scalar[0] = a0 + b0;
    scalar[1] = a0 - b0;
    scalar[2] = a0 * b0;
    scalar[3] = clb(static_cast<int>(a0));
    scalar[4] = __builtin_clz(b0);
    scalar[5] = static_cast<int16_t>(b0);
    scalar[6] = static_cast<int8_t>(b0);
    scalar[7] = a0 == 0 ? b0 : a0;
    uint32_t sum = 0;
    for (unsigned i = 48; i < 64; ++i) {
        sum += static_cast<uint32_t>(input[i]);
    }
    scalar[8] = sum;

    const v16int32 va = *reinterpret_cast<const v16int32*>(input + 32);
    const v16int32 vb = *reinterpret_cast<const v16int32*>(input + 48);
    const unsigned index = input[96] + 5;
    scalar[9] = extract_elem(va, index);
    auto* vector = reinterpret_cast<v16int32*>(output + fixture::vector_begin);
    vector[0] = add(va, vb);
    vector[1] = sub(va, vb);
    vector[2] = max(va, vb);
    vector[3] = min(va, vb);
    vector[4] = sel(va, vb, lt(va, vb));
    vector[5] = broadcast_to_v16int32(input[40]);
    vector[6] = __builtin_bit_cast(v16int32,
        ups_to_v16acc32(*reinterpret_cast<const v16int16*>(input + 144), 5));

    vector[7] = insert(va, index, input[47]);
    const auto pack_source = *reinterpret_cast<const v32int16*>(input + 64);
    const auto unpack_source = *reinterpret_cast<const v32int8*>(input + 80);
    set_satmode(1);
    *reinterpret_cast<v32int8*>(output + fixture::vector_begin + 128) = pack(pack_source);
    set_satmode(0);
    *reinterpret_cast<v32int16*>(output + fixture::vector_begin + 144) = unpack(unpack_source);

    auto* matrix = reinterpret_cast<v32int32*>(output + fixture::matrix_begin);
    const auto lhs = *reinterpret_cast<const v64int8*>(input + 64);
    const auto rhs = *reinterpret_cast<const v64int8*>(input + 80);
    const auto baseline = mul_4x8_8x8(lhs, rhs);
    matrix[0] = __builtin_bit_cast(v32int32, baseline);
    matrix[1] = __builtin_bit_cast(v32int32, mac_4x8_8x8_conf(
        lhs, input[96], rhs, input[97], baseline, input[98], 0, input[99], 0));
    matrix[2] = __builtin_bit_cast(v32int32, msc_4x8_8x8(lhs, rhs, baseline));

    const auto lhs_bf = *reinterpret_cast<const v32bfloat16*>(input + 112);
    const auto rhs_bf = *reinterpret_cast<const v32bfloat16*>(input + 128);
    *reinterpret_cast<v16int32*>(output + fixture::matrix_begin + 96) =
        __builtin_bit_cast(v16int32, mul_4x8_8x4(lhs_bf, rhs_bf));
    const auto lhs16 = *reinterpret_cast<const v32int16*>(input + 64);
    const auto rhs16 = *reinterpret_cast<const v32int16*>(input + 80);
    *reinterpret_cast<v16int64*>(output + fixture::matrix_begin + 112) =
        __builtin_bit_cast(v16int64, mul_2x4_4x8(lhs16, rhs16));
    matrix[5] = __builtin_bit_cast(v32int32,
        mul_4x16_16x8(lhs, *reinterpret_cast<const v128int4*>(input + 80)));

    auto* extended = reinterpret_cast<v16int32*>(output + fixture::vector_extended_begin);
    extended[0] = band(va, vb);
    extended[1] = bor(va, vb);
    extended[2] = bneg(va);
    const unsigned shift = 1 + (input[97] << 3) + (input[98] << 4) + (input[99] << 5);
    extended[3] = shift_bytes(a, b, shift);
    extended[4] = shiftl_elem(va, input[47]);
    extended[5] = shiftr_elem(va, input[47]);
    extended[6] = abs(va);
    alignas(32) uint32_t compressed[32]{};
    for (unsigned block = 0; block < 3; ++block) {
        const unsigned mode = (block + (input[100] >> 2)) & 3u;
        compressed[10 * block] = fixture::sparse_mask_low[mode];
        compressed[10 * block + 1] = fixture::sparse_mask_high[mode];
        for (unsigned word = 0; word < 8; ++word) {
            compressed[10 * block + word + 2] = 0x04030201u +
                0x04040404u * (8 * block + word + input[98] * 2 + input[99] * 4);
        }
    }
    auto* sparse = reinterpret_cast<v128int8_sparse_compress*>(compressed);
    sparse_reset(sparse);
    sparse_fill(sparse);
    sparse_fill(sparse);
    sparse_fill(sparse);
    sparse_fill(sparse);
    const auto sparse_value = sparse_pop(sparse);
    auto* sparse_output = output + fixture::sparse_begin;
    *reinterpret_cast<v16int32*>(sparse_output) = __builtin_bit_cast(v16int32, sparse_value.data);
    const auto sparsity = sparse_value.mask;
    __builtin_memcpy(sparse_output + 16, &sparsity, 16);

    auto* matrix_extra = output + fixture::matrix_extended_begin;
    *reinterpret_cast<v16int32*>(matrix_extra) = __builtin_bit_cast(v16int32,
        mac_4x8_8x4(lhs_bf, rhs_bf, mul_4x8_8x4(lhs_bf, rhs_bf)));
    *reinterpret_cast<v32int32*>(matrix_extra + 16) = __builtin_bit_cast(v32int32,
        mul_4x4_4x8(lhs16, rhs));
    *reinterpret_cast<v32int32*>(matrix_extra + 48) = __builtin_bit_cast(v32int32,
        mul_4x16_16x8(lhs, sparse_value));

    auto* configured = reinterpret_cast<v32int32*>(output + fixture::matrix_config_begin);
    const auto second = mul_4x4_4x8(lhs16, rhs);
    const auto flags = input[100];
    const int zero_acc = flags & 1;
    const int shift16 = (flags >> 1) & 1;
    const int sub_product = (flags >> 2) & 1;
    const int sub_acc1 = (flags >> 3) & 1;
    const int sub_acc2 = (flags >> 4) & 1;
    configured[0] = __builtin_bit_cast(v32int32, mac_4x8_8x8_conf(
        lhs, 1, rhs, 1, baseline, zero_acc, shift16, sub_product, sub_acc1));
    configured[1] = __builtin_bit_cast(v32int32, addmac_4x8_8x8_conf(
        lhs, 1, rhs, 1, baseline, second, zero_acc, shift16, sub_product, sub_acc1, sub_acc2));
    configured[2] = __builtin_bit_cast(v32int32, addmsc_4x8_8x8_conf(
        lhs, 1, rhs, 1, baseline, second, zero_acc, shift16, sub_product, sub_acc1, sub_acc2));
    configured[3] = __builtin_bit_cast(v32int32, submac_4x8_8x8_conf(
        lhs, 1, rhs, 1, baseline, second, zero_acc, sub_product, sub_acc1, sub_acc2));
    configured[4] = __builtin_bit_cast(v32int32, submsc_4x8_8x8_conf(
        lhs, 1, rhs, 1, baseline, second, zero_acc, sub_product, sub_acc1, sub_acc2));

    auto* paired = reinterpret_cast<v16int32*>(output + fixture::vector_compare_begin);
    auto* masks = reinterpret_cast<unsigned*>(paired + 7);
    unsigned cmp;
    paired[0] = addsub(va, vb, static_cast<unsigned>(input[104]));
    paired[1] = neg_gtz(vb, cmp);
    masks[0] = cmp;
    paired[2] = abs_gtz(vb, cmp);
    masks[1] = cmp;
    paired[3] = bneg_ltz(vb, cmp);
    masks[2] = cmp;
    paired[4] = sub_lt(va, vb, cmp);
    masks[3] = cmp;
    paired[5] = sub_ge(va, vb, cmp);
    masks[4] = cmp;
    paired[6] = maxdiff_lt(va, vb, cmp);
    masks[5] = cmp;
    masks[6] = eqz(vb);

    probe_float_conversion(input, output + fixture::float_convert_begin);
    probe_accumulators(input, output + fixture::accumulator_begin);
    auto* partial = output + fixture::sparse_partial_begin;
    probe_sparse_partial<v128int8_sparse_compress>(1 + input[100], partial);
    probe_sparse_partial<v256int4_sparse_compress>(1 + input[100], partial + 32);
    probe_sparse_partial<v64int16_sparse_compress>(1 + input[100], partial + 64);
    probe_float_accumulators(input, output + fixture::matrix_float_begin);
    probe_loads_and_shift(input, output);
    probe_conversions64(input, output);
    probe_pack_and_compare(input, output);
    probe_tile_register(input, output);
    probe_sparse_wide(input[100], output + fixture::sparse_wide_begin);
    probe_sparse_mask_route(input[100], output + fixture::sparse_mask_route_begin);
    probe_matrix_modes(input[100] & 31u, output + fixture::matrix_mode_begin);
    probe_matrix_modes((input[100] & 31u) + 32, output + fixture::matrix_mode_begin + 12 * 32);
    probe_remaining_matrix(input, output + fixture::matrix_remaining_begin);
}
