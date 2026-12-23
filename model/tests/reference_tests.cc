#include "aie2/agu_mem_ops.hpp"
#include "aie2/alu_ops.hpp"
#include "aie2/encoding_decode.hpp"
#include "aie2/matrix_vec_ops.hpp"
#include "aie2/scalar_pipeline.hpp"
#include "aie2/shuffle_modes.hpp"
#include "aie2/sync_stream_ops.hpp"

#include <functional>
#include <iostream>

namespace {
using namespace aie2;

void require(bool test, const char* message) {
    if (!test) {
        throw std::runtime_error(message);
    }
}

void registers_and_memory() {
    State state;
    write_element(state.vector.wh(5), 0, uint32_t{123});
    require(read_element<uint32_t>(state.vector.x(5), 8) == 123, "wh aliases x upper half");
    require(read_element<uint32_t>(state.vector.y(2), 24) == 123, "x5 aliases y2 upper half");
    write_element(state.vector.wl(4), 0, uint16_t{0xff12});
    require(read_element<uint16_t>(state.vector.y(2), 0) == 0xff12, "wl aliases y lower half");
    write_element(state.vector.qh(2), 0, uint64_t{0xaabbccdd});
    require(read_element<uint64_t>(state.vector.q[2], 1) == 0xaabbccdd &&
            read_element<uint64_t>(state.vector.ql(2), 0) == 0, "qh and ql alias their halves of q");
    write_element(state.accum.am(8, true, true), 1, uint64_t{0x8877665544332211});
    require(read_element<uint32_t>(state.accum.cm(8), 26) == 0x44332211, "am and cm share bytes");
    require(read_element<uint64_t>(state.accum.bm(8, true), 5) == 0x8877665544332211,
            "am and bm share bytes");
    write_element(state.accum.am(0, false, false), 0, 1.5f);
    require(read_element<uint32_t>(state.accum.cm(0), 0) == 0x3fc00000, "fp32 accumulator view");
    store_local(state, 65532, uint32_t{0x11223344});
    require(load_local<uint32_t>(state, 65532) == 0x11223344, "little-endian SRAM round trip");
    require(load_local<uint8_t>(state, 65533) == 0x33, "little-endian SRAM byte ordering");
    require(load_agu<uint16_t>(state, 65535) == 0x1122 &&
            load_agu<uint32_t>(state, 65535) == 0x11223344, "AGU aligns halfword and word addresses");
    store_agu(state, 0x70010, uint32_t{0xcafef00d});
    require(load_agu<uint32_t>(state, 0x00010) == 0xcafef00d &&
            load_agu<uint32_t>(state, 0x7fffc) == 0x11223344, "local module E window 0x70000");
    bool neighbor_rejected = false;
    try {
        (void)load_agu<uint32_t>(state, 0x40000);
    } catch (const std::out_of_range&) {
        neighbor_rejected = true;
    }
    require(neighbor_rejected, "neighbor memory modules are not modeled");
}

void integer_scalar() {
    const auto overflow = add(0xffffffffu, 1);
    require(overflow.value == 0 && overflow.carry, "add carry");
    require(add(0xffffffffu, 2, true).value == 2, "adc carry-in");
    require(sub(1, 2).value == 0xffffffffu && sub(1, 2).carry, "sub borrow");
    require(sub(3, 2, true).value == 0 && !sub(3, 2, true).carry, "subtract with borrow-in");
    require(sub(0xffffffffu, 0xffffffffu, true).carry, "33 位比较保留借位");
    State chain;
    chain.r[1] = 1;
    chain.r[2] = 3;
    chain.status.carry = true;
    ScalarPipeline subtract(chain);
    subtract.issue({{ScalarOpcode::sub, 4, 0, 1}});
    require(chain.status.carry, "低字产生借位");
    subtract.issue({{ScalarOpcode::sbc, 5, 2, 1}});
    require(((uint64_t(chain.r[5]) << 32) | chain.r[4]) == 0x300000000ull - 0x100000001ull &&
            !chain.status.carry, "64 位减法的高字使用低字借位");
    require(abs_scalar(0x80000000u).value == 0x80000000u && abs_scalar(0x80000000u).carry &&
            !abs_scalar(0).carry, "scalar absolute minimum wraps and carry records the sign");
    require(clz(0) == 32 && clb(0) == 32 && clb(0xffffffffu) == 32, "leading zero and sign runs");
    require(extend<8, true>(0x82) == 0xffffff82u && extend<8, false>(0x82) == 130,
            "signed and unsigned scalar extension");
    require(select(false, 5, 7) == 7 && mul(0x80000000u, 2) == 0, "select and wrapping multiply");
    require(lshl(0xffffffffu, -1) == 0x7fffffffu && ashl(0xffffffffu, -1) == 0xffffffffu,
            "logical and arithmetic signed-count shifts");
    require(ashl(3, 33) == 6 && lshl(0x80000000u, -32) == 0x80000000u,
            "shift count magnitude wraps at 32");
    const auto divided = divs(0x7fffffffu, 0xffffffffu, 0xffffffffu);
    require(divided.remainder == 0 && divided.quotient == 0xffffffffu, "division step compares unsigned");
    State alias;
    alias.r[1] = 3;
    alias.r[2] = 5;
    alias.r[31] = 0x80000002u;
    ScalarPipeline step(alias);
    step.issue({{ScalarOpcode::divs, 31, 1, 2}});
    require(alias.r[31] == (2u | 5u), "aliased DIVS writes the OR of remainder and quotient");
    alias.r[31] = 0x80000002u;
    step.issue({{ScalarOpcode::divs, 3, 1, 2}});
    require(alias.r[3] == 2 && alias.r[31] == 5, "distinct DIVS destinations stay separate");
    const auto zero_branch = jnzd(0);
    require(!zero_branch.taken && zero_branch.counter.value == 0xffffffffu && !zero_branch.counter.carry,
            "zero JNZD falls through and decrements with borrow");
    require(jnzd(1).taken && jnzd(1).counter.value == 0 && jnzd(1).counter.carry,
            "one JNZD branches before decrementing to zero");
    State state;
    state.r[4] = 0xffffffffu;
    state.r[5] = 1;
    ScalarPipeline pipeline(state);
    pipeline.issue({{ScalarOpcode::add, 4, 4, 5}, {ScalarOpcode::move, 6, 4}});
    require(state.r[4] == 0 && state.r[6] == 0xffffffffu && state.status.carry,
            "parallel move reads before add writes back");
    store_local(state, 0, uint32_t{100});
    pipeline.issue({{ScalarOpcode::load32, 4}});
    for (unsigned i = 0; i < 5; ++i) {
        pipeline.issue({});
    }
    require(state.r[4] == 0, "load destination still contains the old value after six packets");
    pipeline.issue({{ScalarOpcode::move, 6, 4}});
    require(state.r[6] == 0 && state.r[4] == 100, "load becomes visible to a move starting seven packets later");

    VectorBytes vector_result{};
    vector_result[0] = std::byte{42};
    pipeline.schedule_datapath_write(state.vector.x(0), vector_result, 2);
    pipeline.issue({{ScalarOpcode::store32, 0, 0, 4}});
    require(state.vector.x(0)[0] == std::byte{} && load_agu<uint32_t>(state, 0) == 100,
            "a scalar store retires while the vector writeback is pending");
    pipeline.issue({});
    require(state.vector.wl(0)[0] == std::byte{42}, "the vector writeback reaches aliased registers after two packets");

    state.pc = 16;
    ControlFlow flow(state);
    flow.retire_packet(16, Branch{BranchKind::call, 128});
    for (unsigned delay = 0; delay < 4; ++delay) {
        flow.retire_packet(2);
    }
    require(state.pc.value() == 40, "the fourth delay packet retires at the sequential address");
    flow.retire_packet(8);
    require(state.lr.value() == 48 && state.pc.value() == 128, "the link follows all five delay packets");
    flow.retire_packet(4, Branch{BranchKind::return_to_link});
    for (unsigned delay = 0; delay < 5; ++delay) {
        flow.retire_packet(4);
    }
    require(state.pc.value() == 48, "return uses the saved link after the delay packets");
}

void tile_timer_reads() {
    State state;
    state.tile_counter = 0x12345678ffffffffULL;
    state.tile_registers[0x340f8] = 7;
    state.tile_registers[0x340fc] = 8;
    state.tile_registers[0x31520] = 9;
    require(lda_tm(state, 0xb40f8) == 0xffffffff && lda_tm(state, 0xb40fc) == 0x12345678,
            "tile timer registers reflect the low and high counter words");
    ScalarPipeline pipeline(state);
    pipeline.issue({{ScalarOpcode::move_counter, 16}});
    require(state.r[16] == 0xffffffff && state.r[17] == 0x12345678 &&
            lda_tm(state, 0xb40f8) == 0 && lda_tm(state, 0xb40fc) == 0x12345679,
            "the mapped timer follows the same counter across a carry");
    require(lda_tm(state, 0xb1520) == 9, "ordinary mapped registers keep their own values");
}

void agu_steps() {
    require(step_1d(0, 0xffffffffu).value() == 0xfffff, "negative 20-bit wrap");
    require(step_1d(0xfffff, 1).value() == 0, "positive 20-bit wrap");
    require(Word20(0xffffe).signed_value() == -2, "20-bit sign extension");
    Word20 pointer = 0;
    Dimension inner{0, 1, uint32_t(-8)};
    Dimension outer{0, 1, 2};
    const std::array<uint32_t, 4> trajectory{4, 0xffffc, 0, 2};
    for (auto expected : trajectory) {
        pointer = step_3d(pointer, 4, inner, outer);
        require(pointer.value() == expected, "3D wraps inner and outer counters");
    }
    require(inner.count.value() == 0 && outer.count.value() == 0, "3D counters reset");
    inner = {0, 0, 12};
    require(step_2d(32, 100, inner).value() == 44, "2D limit zero selects wrap increment");
    inner = {5, 3, 12};
    require(step_2d(32, 100, inner).value() == 44 && inner.count.value() == 0,
            "8845HS treats a count above its limit as full");
    inner = {uint32_t(-1), 3, 12};
    require(step_2d(32, 100, inner).value() == 44 && inner.count.value() == 0,
            "the limit comparison is unsigned");

    std::array<std::byte, 16> compressed{};
    write_element(std::span(compressed), 0, uint64_t{0x4153});
    for (uint8_t byte = 1; byte <= 6; ++byte) {
        compressed[7 + byte] = std::byte(byte);
    }
    std::span<const std::byte> input(compressed);
    const auto sparse = sparse_pop(input, SparseElement::i16);
    const std::array<int8_t, 8> sparse_prefix{0, 0, 0, 0, 1, 0, 2, 0};
    require(sparse.overflow && sparse.mask == 0x4153 && input.empty() &&
            std::ranges::equal(std::span(sparse.data).first<8>(), sparse_prefix),
            "sparse 16-bit overflow zeros the group and leaves its data for the next group");
    State state;
    input = compressed;
    const auto peeked = sparse_read(state, input, SparseElement::i16, false);
    require(peeked && peeked->data == sparse.data && input.size() == compressed.size() &&
            state.status.sparse_overflow, "sparse peek reports overflow and preserves position");

    {
        State compressed_state;
        Word20 ptr = 29;
        store_local(compressed_state, 28, 0x33u);
        store_local(compressed_state, 32, 0x625a5958u);
        store_local(compressed_state, 36, 1u);
        store_local(compressed_state, 40, 3u);
        compression_reset(compressed_state, ptr);
        require(ptr.value() == 61 && compressed_state.dp.value() == 29,
                "compressed reset preserves the original pointer offset");
        compression_fill(compressed_state, ptr);
        const auto head = compression_read(compressed_state, ptr, true);
        require(head && (*head)[0] == std::byte{0x58} && compressed_state.dp.value() == 40,
                "compressed reads start on a word boundary but DP rounds after addition");
        const auto tail = compression_read(compressed_state, ptr, true);
        require(tail && (*tail)[0] == std::byte{3} && compressed_state.dp.value() == 48,
                "the compressed cursor advances independently of DP");
        ptr = 29;
        store_local(compressed_state, 28, 1u);
        compression_reset(compressed_state, ptr);
        compression_fill(compressed_state, ptr);
        require(compression_read(compressed_state, ptr, true) && compressed_state.dp.value() == 36,
                "DP adds the unpadded compressed size");
    }
    {
        State sparse_state;
        Word20 ptr = 29;
        store_local(sparse_state, 28, uint64_t{0x33});
        store_local(sparse_state, 36, 0x625a5958u);
        store_local(sparse_state, 40, uint64_t{0x300000001});
        store_local(sparse_state, 48, 0x11u);
        compression_reset(sparse_state, ptr);
        compression_fill(sparse_state, ptr);
        const auto head = sparse_read(sparse_state, ptr, SparseElement::i8, true);
        require(head && head->mask == 0x33 && sparse_state.dp.value() == 44,
                "sparse reads start on a word boundary but DP rounds after addition");
        const auto tail = sparse_read(sparse_state, ptr, SparseElement::i8, true);
        require(tail && tail->mask == 0x300000001 && tail->data[0] == 0x11 &&
                sparse_state.dp.value() == 56, "the sparse cursor advances independently of DP");
    }
    {
        // Each record is followed by a different marker mask at every candidate position.
        struct Length { unsigned count, cursor, dp_aligned, dp_offset_one; };
        const auto pop_once = [](uint64_t mask, unsigned low, std::optional<SparseElement> element) {
            State loaded;
            for (unsigned byte = 0; byte < 128; ++byte) {
                store_local(loaded, byte, uint8_t(1 + byte / 4));
            }
            if (element) {
                store_local(loaded, 0, mask);
            } else {
                store_local(loaded, 0, uint32_t(mask));
            }
            Word20 ptr = low;
            compression_reset(loaded, ptr);
            for (unsigned line = 0; line < 3; ++line) {
                compression_fill(loaded, ptr);
            }
            if (element) {
                sparse_read(loaded, ptr, *element, true);
            } else {
                compression_read(loaded, ptr, true);
            }
            const auto word = std::to_integer<unsigned>(loaded.decompression.front());
            return std::pair{4 * (word - 1), loaded.dp.value()};
        };
        const auto check = [&](const Length& row, unsigned bits, std::optional<SparseElement> element,
                               const char* message) {
            const uint64_t mask = ~uint64_t{0} >> (64 - row.count);
            require(pop_once(mask, 0, element) == std::pair{row.cursor, row.dp_aligned} &&
                    pop_once(mask << (bits - row.count), 1, element) ==
                        std::pair{row.cursor, row.dp_offset_one}, message);
        };
        for (const auto& row : {Length{57, 68, 68, 68}, Length{60, 68, 68, 72}, Length{61, 8, 8, 8},
                                Length{62, 8, 8, 8}, Length{63, 8, 8, 8}, Length{64, 8, 8, 12}}) {
            check(row, 64, SparseElement::i8, "a sparse payload padded to 64 bytes counts as zero");
        }
        for (const auto element : {SparseElement::i4, SparseElement::i16}) {
            check({64, 8, 8, 12}, 64, element, "an all-ones sparse mask advances past the mask only");
        }
        for (const auto& row : {Length{29, 36, 36, 36}, Length{31, 36, 36, 36}, Length{32, 36, 36, 40}}) {
            check(row, 32, std::nullopt, "a full compressed payload does not wrap");
        }
    }

    {
        // The first record has 48 selected bytes. It starts with 8 bytes buffered, so popping it
        // moves the reader 16 bytes past the fetched data.
        State overrun;
        Word20 ptr = 24;
        store_local(overrun, 24, uint64_t{0x7777777777777777});
        store_local(overrun, 80, uint64_t{0x1});
        store_local(overrun, 88, uint8_t{0x5a});
        compression_reset(overrun, ptr);
        sparse_read(overrun, ptr, SparseElement::i8, true);
        for (unsigned line = 0; line < 3; ++line) {
            compression_fill(overrun, ptr);
        }
        const auto next = sparse_read(overrun, ptr, SparseElement::i8, true);
        require(next && next->mask == 1 && next->data[0] == 0x5a && ptr.value() == 216,
                "fetches after an overrun resume at the reader, not at the next line");
    }
    {
        // Reaching these distances takes records with unmodeled masks, so set the state directly.
        // The distances were measured on 8845HS silicon, sparse pops on the public NPU1 captures.
        const auto read_past = [](size_t overrun, std::optional<SparseElement> element, bool pop) {
            State passed;
            Word20 ptr = 0u;
            passed.decompression_overrun = overrun;
            if (element) {
                sparse_read(passed, ptr, *element, pop);
            } else {
                compression_read(passed, ptr, pop);
            }
            return std::pair{bool(passed.status.compression_underflow), ptr.value()};
        };
        for (const bool pop : {false, true}) {
            for (const size_t overrun : {4, 28, 32, 36, 64}) {
                for (const auto element : {SparseElement::i4, SparseElement::i8, SparseElement::i16}) {
                    require(read_past(overrun, element, pop) == std::pair{overrun < 32, 32u},
                            "sparse reads a line or more past the data leave the flag alone");
                }
            }
            for (const size_t overrun : {4, 28, 32, 36, 64, 128, 256, 288, 292, 316, 356}) {
                require(read_past(overrun, std::nullopt, pop) == std::pair{overrun < 32, 32u},
                        "compressed reads a line or more past the data leave the flag alone");
            }
            require(read_past(320, std::nullopt, pop) == std::pair{false, 0u},
                    "a reader one full turn ahead looks like a full buffer");
        }
    }

    Word20 read_pointer = 28;
    store_local(state, 28, 0xffffffffu);
    store_local(state, 64, 0xffffffffu);
    store_local(state, 32, 0x12345678u);
    compression_reset(state, read_pointer);
    compression_fill(state, read_pointer);
    const auto first = compression_read(state, read_pointer, true);
    require(first && read_element<uint32_t>(*first, 0) == 0x12345678 && state.dp.value() == 64 &&
            !state.status.compression_underflow, "a buffered mask and payload decompress normally");
    const auto second = compression_read(state, read_pointer, true);
    require(!second && state.dp.value() == 100 && read_pointer.value() == 156 &&
            state.status.compression_underflow, "a buffered mask advances DP even on payload underflow");
}

void gather_addresses() {
    std::array<std::byte, 96> memory{};
    for (size_t i = 0; i < memory.size(); ++i) {
        memory[i] = std::byte(i);
    }
    const std::array<Word20, 8> addresses{0x7001f, 0x7001f, 0x70010, 0x70010, 63, 63, 32, 32};
    auto check = [&](GatherElement element, bool high, std::array<unsigned, 4> offsets) {
        const auto bytes = vldb_4x(memory, addresses, element, high);
        for (size_t lane = 0; lane < offsets.size(); ++lane) {
            for (size_t i = 0; i < 8; ++i) {
                const auto expected = (offsets[lane] & 15u) + i < 16
                    ? memory[offsets[lane] + i] : std::byte{};
                require(bytes[8 * lane + i] == expected, "gather lane address and zero padding");
            }
        }
    };
    check(GatherElement::bits16, false, {14, 30, 8, 24});
    check(GatherElement::bits32, false, {12, 28, 8, 24});
    check(GatherElement::bits64, false, {8, 24, 8, 24});
    check(GatherElement::bits16, true, {46, 62, 32, 48});
}

void vector_arithmetic() {
    const std::array<int8_t, 3> a{127, -128, -1}, b{1, 1, 2};
    require(vadd(a, b)[0] == -128 && vsub(a, b)[1] == 127, "vector wrapping lane arithmetic");
    const auto mask = compare_mask(a, b, std::less<>{});
    require(mask == 6 && vsel(a, b, mask) == std::array<int8_t, 3>{127, 1, 2}, "vector comparison and select");
    require(vbcst<int8_t, 3>(-8) == std::array<int8_t, 3>{-8, -8, -8}, "broadcast");
    const auto [difference, less] = vmaxdiff_lt(a, b);
    require(difference == std::array<int8_t, 3>{126, 0, 0} && less == 6,
            "maxdiff returns zero on less-than lanes");
    VectorBytes left{}, right{};
    for (unsigned i = 0; i < 64; ++i) {
        left[i] = std::byte(i);
        right[i] = std::byte(i + 64);
    }
    require(vshuffle(left, right, shuffle_modes[22]) == left, "512-bit low shuffle selects left");
    require(vshuffle(left, right, shuffle_modes[23]) == right, "512-bit high shuffle selects right");
    const auto aligned_shift = vshift_align(left, right, 2, 6);
    require(aligned_shift[0] == std::byte{8} && aligned_shift[57] == std::byte{0} &&
            aligned_shift[58] == std::byte{64}, "alignment sets the first offset and the shift sets the split");
    require(bfloat_less(0x8000, 0) && !bfloat_greater_equal(0x8000, 0) &&
            !bfloat_less(0x7fc0, 0) && !bfloat_greater_equal(0x7fc0, 0),
            "BF16 comparisons order signed zero and leave NaNs unordered");
    const auto packed = vpack<4>(std::array<int8_t, 4>{-16, 16, -8, 7}, Saturation::symmetric);
    require(packed == std::array<uint8_t, 2>{0x79, 0x79} &&
            vunpack<4, int8_t>(packed) == std::array<int8_t, 4>{-7, 7, -7, 7}, "symmetric four-bit pack and sign extension");
}

void unsigned_srs_overflow() {
    for (auto sat : {Saturation::none, Saturation::asymmetric, Saturation::symmetric}) {
        for (auto shift : {31u, 32u, 33u, 59u}) {
            for (auto mode : {Rounding::nearest_even, Rounding::ceil}) {
                const auto result = srs_with_status<uint16_t>(-1, shift, mode, sat);
                require(result.value == 0 && result.overflow, "negative source rounds to unsigned zero");
                require(!srs_with_status<int16_t>(-1, shift, mode, sat).overflow, "signed zero");
                require(!srs_with_status<uint16_t>(0, shift, mode, sat).overflow, "unsigned zero");
            }
        }
        require(!srs_with_status<uint8_t>(511, 1, Rounding::floor, sat).overflow, "in range after rounding");
        require(srs_with_status<uint8_t>(511, 1, Rounding::ceil, sat).overflow, "above rounded limit");
    }
}

void dynamic_pack_unpack() {
    State state;
    const std::array<uint8_t, 32> packed{0x0f, 0xff};
    store_agu(state, 0, packed);
    const auto unsigned_nibbles = vunpack_dynamic<4, int8_t>(state, packed);
    const auto unsigned_bytes = vunpack_dynamic<8, int16_t>(state, packed);
    require(unsigned_nibbles[0] == 15 && unsigned_bytes[1] == 255,
            "dynamic VUNPACK zero-extends with crUnpackSign clear");
    require(vldb_unpack_dynamic<4, int8_t>(state, 0) == unsigned_nibbles &&
            vldb_unpack_dynamic<8, int16_t>(state, 0) == unsigned_bytes,
            "dynamic VLDB.UNPACK uses the same zero extension");

    state.control.unpack_sign = true;
    const auto signed_nibbles = vunpack_dynamic<4, int8_t>(state, packed);
    const auto signed_bytes = vunpack_dynamic<8, int16_t>(state, packed);
    require(signed_nibbles[0] == -1 && signed_bytes[1] == -1,
            "dynamic VUNPACK sign-extends the same bytes with crUnpackSign set");
    require(vldb_unpack_dynamic<4, int8_t>(state, 0) == signed_nibbles &&
            vldb_unpack_dynamic<8, int16_t>(state, 0) == signed_bytes,
            "dynamic VLDB.UNPACK uses the same sign extension");

    state.control.saturation = Saturation::asymmetric;
    const std::array<uint8_t, 64> lanes8{0x8f, 0x0f};
    const std::array<uint16_t, 32> lanes16{0xff00, 0x00ff};
    std::array<uint8_t, 32> packed4{0xff}, packed8{0xff, 0xff};
    require(vpack_dynamic<4>(state, lanes8) == packed4 && vpack_dynamic<8>(state, lanes16) == packed8,
            "dynamic VPACK clips to unsigned bounds with crPackSign clear");
    vst_pack_dynamic<4>(state, 32, lanes8);
    vst_pack_dynamic<8>(state, 64, lanes16);
    require(load_agu<std::array<uint8_t, 32>>(state, 32) == packed4 &&
            load_agu<std::array<uint8_t, 32>>(state, 64) == packed8,
            "dynamic VST.PACK stores the same unsigned lanes");

    state.control.pack_sign = true;
    packed4 = {0x78};
    packed8 = {0x80, 0x7f};
    require(vpack_dynamic<4>(state, lanes8) == packed4 && vpack_dynamic<8>(state, lanes16) == packed8,
            "dynamic VPACK interprets the same lane bits as signed before clipping");
    vst_pack_dynamic<4>(state, 32, lanes8);
    vst_pack_dynamic<8>(state, 64, lanes16);
    require(load_agu<std::array<uint8_t, 32>>(state, 32) == packed4 &&
            load_agu<std::array<uint8_t, 32>>(state, 64) == packed8,
            "dynamic VST.PACK stores the same signed lanes");
}

void floor_conversion() {
    auto check = [](uint16_t bits, int shift, int32_t expected, uint8_t flags) {
        const auto result = bfloat_floor_with_status(bits, shift);
        require(bfloat_floor(bits, shift) == expected && result.value == expected, "vfloor result");
        require(result.flags == flags, "vfloor flags");
    };
    constexpr auto high = std::numeric_limits<int32_t>::max();
    constexpr auto low = std::numeric_limits<int32_t>::min();
    check(0x3f80, 31, high, fp_huge);
    check(0x3f80, 32, 0, fp_zero | fp_tiny);
    check(0x4f80, 32, 1, 0);
    check(0x4200, 59, 1, 0);
    check(0x4040, 63, 1, 0);
    check(0xbf80, -1, -1, 0);
    check(0x8000, 0, 0, fp_zero);
    check(0x0001, 0, 0, fp_zero | fp_tiny);
    check(0x8001, 0, -1, 0);
    check(0xffc1, 0, high, fp_invalid);
    check(0x7f80, 0, high, fp_huge);
    check(0xff80, 0, low, fp_huge);
}

void conversions() {
    constexpr std::array modes{
        Rounding::floor, Rounding::ceil, Rounding::towards_zero, Rounding::away_from_zero,
        Rounding::nearest_negative, Rounding::nearest_positive, Rounding::nearest_zero,
        Rounding::nearest_away, Rounding::nearest_even, Rounding::nearest_odd,
    };
    const std::array negative{-4, -3, -3, -4, -4, -3, -3, -4, -4, -3};
    const std::array positive{3, 4, 3, 4, 3, 4, 3, 4, 4, 3};
    for (size_t i = 0; i < modes.size(); ++i) {
        require(rounded_shift(-14, 2, modes[i]) == negative[i], "negative rounding tie");
        require(rounded_shift(14, 2, modes[i]) == positive[i], "positive rounding tie");
    }
    require(srs<int8_t>(-190, 0, Rounding::floor, Saturation::symmetric) == -127,
            "symmetric saturation bounds");
    require(srs<int8_t>(-190, 0, Rounding::floor, Saturation::asymmetric) == -128,
            "asymmetric saturation bounds");
    require(srs<int8_t>(-190, 0, Rounding::floor, Saturation::none) == 66, "no saturation wraps");
    require(ups<int32_t>(int8_t{-2}, 5) == -64 && ups<uint32_t>(uint8_t{254}, 5) == 8128,
            "UPS signed and unsigned lanes");
    State state;
    const std::array<uint16_t, 16> input{0xffff};
    store_agu(state, 0, input);
    state.control.ups_sign = true;
    state.status.ups_overflow = true;
    const auto signed_load = vlda_ups<int32_t, uint16_t, 16>(state, 0, 1);
    state.control.ups_sign = false;
    const auto unsigned_load = vlda_ups<int32_t, uint16_t, 16>(state, 0, 1);
    require(signed_load[0] == -2 && unsigned_load[0] == 131070 && state.status.ups_overflow,
            "VLDA.UPS uses dynamic input signedness and preserves sticky overflow");
    state.control.saturation = Saturation::asymmetric;
    state.control.srs_sign = false;
    vst_srs<uint16_t>(state, 32, signed_load, 0);
    require(load_agu<uint16_t>(state, 32) == 0 && state.status.srs_overflow,
            "VST.SRS clips negative values for unsigned output and records overflow");
    state.control.srs_sign = true;
    vst_srs<uint16_t>(state, 32, signed_load, 0);
    require(load_agu<uint16_t>(state, 32) == 0xfffe && state.status.srs_overflow,
            "signed VST.SRS preserves in-range bits and sticky overflow");
    constexpr std::array<uint32_t, 7> nan_inputs{
        0x7f800001, 0x7f80ffff, 0x7f810000, 0x7fc00000, 0x7fffffff, 0xff800001, 0xffc12345};
    constexpr std::array<uint16_t, 7> nan_outputs{0x7f81, 0x7f81, 0x7f81, 0x7fc0, 0x7fff, 0xff81, 0xffc1};
    for (auto mode : modes) {
        for (size_t i = 0; i < nan_inputs.size(); ++i) {
            const auto lane = fp32_to_bfloat_with_status(nan_inputs[i], mode);
            require(lane.value == nan_outputs[i] && lane.flags == fp_invalid, "NaN 转换保留非零尾数");
        }
        require(fp32_to_bfloat(0x7f800000u, mode) == 0x7f80 &&
                fp32_to_bfloat(0xff800000u, mode) == 0xff80, "无穷保持不变");
    }
    const auto tiny = fp32_to_bfloat_with_status(1, Rounding::nearest_even);
    require(tiny.value == 0 && tiny.flags == (fp_zero | fp_tiny), "an FP32 subnormal can round to BF16 zero");
    const auto huge = fp32_to_bfloat_with_status(0x7f7fffff, Rounding::nearest_even);
    require(huge.value == 0x7f80 && huge.flags == (fp_inf | fp_huge), "BF16 overflow records two status bits");
}

void cancellation_flags() {
    std::array<uint32_t, 16> a{}, b{};
    a.fill(0xbf800000);
    b.fill(0x3f7fffff);
    auto sum = combine_matrix_fp32_with_status(a, b, {});
    require(sum.value[0] == 0 && sum.flags == (fp_zero | fp_tiny),
            "alignment discards a nonzero bit before cancellation");
    b.fill(0x3f800000);
    sum = combine_matrix_fp32_with_status(a, b, {});
    require(sum.value[0] == 0 && sum.flags == fp_zero, "exact cancellation only sets Zero");

    std::array<uint16_t, 32> x{}, y{};
    std::fill_n(x.begin(), 16, 0x3f80);
    y.fill(0x3f80);
    x[16] = 0x3080;
    sum = matrix_bfloat_elementwise(x, y, decode_matrix_config(0x3c), a);
    require(sum.value[0] == 0 && sum.flags == (fp_zero | fp_tiny),
            "a nonzero product rounded to zero contributes Tiny on cancellation");
    x[16] = 0;
    sum = matrix_bfloat_elementwise(x, y, decode_matrix_config(0x3c), a);
    require(sum.value[0] == 0 && sum.flags == fp_zero, "exact product cancellation only sets Zero");
    x[16] = 1;
    sum = matrix_bfloat_elementwise(x, y, decode_matrix_config(0x3c), a);
    require(sum.value[0] == 0 && sum.flags == (fp_zero | fp_tiny),
            "a shift wider than the significand discards nonzero bits");
}

void accumulator_shift() {
    std::array<uint32_t, 16> a{}, b{};
    a.fill(0x40003f80);
    b.fill(0x3f000000);
    const auto cfg = decode_matrix_config(0x41c);
    require(combine_matrix_fp32(a, b, cfg)[0] == 0x3fc00000, "shift acc1 before floating addition");
    require(combine_matrix_fp32(a, b, cfg, false, true)[0] == 0x3f000000,
            "shift only acc1 before floating subtraction");
    require(combine_matrix_fp32(a, {}, cfg, true)[0] == 0xbf800000, "shift acc1 before negation");
    require(combine_matrix_fp32(a, b, decode_matrix_config(0x141c))[0] == 0xbf000000,
            "sub1 reverses the polarity of the shifted value");
    require(combine_matrix_fp32(a, b, decode_matrix_config(0x141d))[0] == b[0],
            "zero_acc suppresses the shifted term even with sub1");
}

void floating_matrix_rules() {
    for (int exponent : {-127, -126, 127, 128}) {
        const std::array terms{FloatingTerm{0xc00000, exponent, true, false, true}};
        const auto sum = aligned_fp32_sum_with_status(terms);
        const auto expected = exponent == -126 || exponent == 127 ? 0xffc00001u : 0xff800001u;
        require(sum.value == expected && sum.flags == fp_invalid, "NaN fraction exponent limits");
    }
    std::array<uint32_t, 16> a{}, b{};
    a[0] = 0xabcd3f80;
    const auto shifted = matrix_bfloat_4x8x4({}, {}, a, {}, decode_matrix_config(1u << 10));
    require(shifted[0] == 0x3f800000, "shift floating accumulator bits before reduction");
    const auto elem = matrix_bfloat_elementwise({}, {}, decode_matrix_config(0x43c), a);
    require(elem.value == shifted, "shift floating accumulator bits in elementwise mode");

    std::array<uint16_t, 64> x{};
    std::array<uint16_t, 32> y{};
    x[0] = 0x7f80;
    const SparseMask mask{1, 0};
    const auto sparse = matrix_float_operation(decode_matrix_config(0x5c), std::as_bytes(std::span(x)),
                                                std::as_bytes(std::span(y)), {}, {}, &mask);
    require(sparse.value[0] == 0x7f800001 && sparse.value[1] == 0, "selected zero and absent term");
    require(sparse.flags == (fp_invalid | fp_zero), "sparse floating flags");

    a[0] = b[0] = 0x7f7fffff;
    a[1] = 0x7fc00001;
    a[2] = 1;
    const auto sum = combine_matrix_fp32_with_status(a, b, {});
    require(sum.value == combine_matrix_fp32(a, b, {}), "floating accumulator values");
    require(sum.flags == (fp_zero | fp_tiny | fp_inf | fp_huge | fp_invalid), "union of lane flags");
    const auto diff = combine_matrix_fp32_with_status(a, b, {}, false, true);
    require(diff.value[0] == 0 && !(diff.flags & fp_huge), "floating accumulator subtraction");
}

void matrix_and_stream() {
    const auto conf = decode_matrix_config(0xa5123f6d);
    require(conf.zero_accumulator && conf.a_mode == 2 && conf.b_mode == 1 && conf.variant == 3,
            "matrix mode field splits");
    require(conf.signed_x && conf.signed_y && conf.shift16 && conf.sub0 && conf.sub1 && conf.sub2
            && conf.sub_mask == 0xa512, "matrix dynamic control fields");
    const std::array<int8_t, 2> left{-2, 4}, right{3, 5};
    const auto product = matrix_multiply<int32_t, int8_t, int8_t, 1, 2, 1>(left, right);
    require(product[0] == 14, "signed matrix multiply");
    require(matrix_multiply<int32_t, int8_t, int8_t, 1, 2, 1>(left, right, product, true)[0] == 0,
            "signed matrix subtract");
    const std::array<uint8_t, 32> packed_left{0xff};
    const std::array<uint8_t, 64> packed_right{1};
    const auto x = std::as_bytes(std::span(packed_left));
    const auto y = std::as_bytes(std::span(packed_right));
    const auto signed_product = matrix_integer_product(decode_matrix_config(0x308), x, y);
    const auto unsigned_product = matrix_integer_product(decode_matrix_config(0x108), x, y);
    require(std::get<MatrixAcc32>(signed_product)[0] == -1 && std::get<MatrixAcc32>(unsigned_product)[0] == 255,
            "packed 4x8x8 matrix dispatch observes the dynamic X signedness bit");
    std::array<int32_t, 32> first{7}, second{11}, multiplied{13};
    const auto combined = combine_matrix_acc(multiplied, first, second, decode_matrix_config(1u << 10),
                                                true, false);
    require(combined[0] == (7 << 16) + 11 - 13, "matrix shift16 scales the first accumulator");
    State state;
    auto& lock = state.locks[2];
    release(lock, 3);
    require(acquire_equal(lock, 3) && acquire_at_least(lock, 2) && lock == 1,
            "lock exact and semaphore acquire");
    require(!acquire_at_least(lock, 2) && lock == 1, "blocked lock does not change count");
    release_lock(state, 2, -2);
    require(lock == 63 && state.lock_underflow == 4, "negative release wraps the lock and records underflow");
    release_lock(state, 2, 1);
    require(lock == 0 && state.lock_overflow == 4, "positive release wraps the lock and records overflow");
    CascadeWord expected{};
    expected[3] = std::byte{42};
    cascade_write(state, expected);
    CascadeWord actual{};
    require(cascade_read(state, actual) && actual == expected && !cascade_read(state, actual),
            "cascade round trip and empty queue");
    require(cascade_write(state, expected) && cascade_write(state, expected) && !cascade_write(state, expected),
            "two outstanding Cascade words cause backpressure");
    require(cascade_read(state, actual) && cascade_read(state, actual), "reading drains the Cascade queue");
    std::ranges::fill(state.accum.cm(0), std::byte{0xff});
    cascade_write(state, expected);
    state.control.scd_enable = false;
    require(cascade_read(state, actual) && actual == CascadeWord{} && state.cascade.size() == 1,
            "a disabled Cascade read supplies zero and preserves pending data");
    state.control.scd_enable = true;
    require(cascade_read_half(state, 0, true) && state.accum.bm(0, true)[3] == std::byte{42} &&
            state.accum.bm(0, false)[3] == std::byte{0}, "half Cascade reads clear the other accumulator half");
    require(!stream_write_nb(state, {5, true}, false) && !state.status.ms0 && state.stream.empty(),
            "a nonblocking write on a backpressured port leaves the queue unchanged");
    require(stream_write_nb(state, {5, true}, true) && state.status.ms0 && state.stream.front().last,
            "a successful nonblocking write records success and TLAST");
    StreamWord word{};
    require(stream_read(state, word) && word.value == 5 && word.last && state.status.ss0 == 3,
            "a successful read consumes a word with TLAST");
    word = {0xdeadbeef, false};
    require(!stream_read(state, word) && word.value == 5 && word.last && state.status.ss0 == 1,
            "an empty read repeats the last word and TLAST without reporting success");
    stream_write(state, {42, false});
    require(stream_read(state, word) && state.status.ss0 == 2, "a new word clears the saved TLAST");
    word = {0, true};
    require(!stream_read(state, word) && word.value == 42 && !word.last && state.status.ss0 == 0,
            "an empty read uses the most recently consumed word");
    require(packet_header(18, 5, 1, 3) == 0x00235012 &&
            control_packet_header(0, 3, 2, 29) == 0x9da00000,
            "stream headers include tile fields and odd parity");
    require(instruction_event(0) == 33 && instruction_event(1) == 34 &&
            instruction_event(2) == 68 && instruction_event(3) == 69, "EVENT selectors map to trace event IDs");
    done(state);
    require(state.core_done, "DONE sets the completion state");
}

void encoding_catalog() {
    require(slot_encodings.size() == 608 && packet_encodings.size() == 78, "complete TableGen counts");
    constexpr std::array<uint8_t, 16> bytes{
        0x10, 0xe0, 0x01, 0x28, 0xcb, 0x42, 0x85, 0x32, 0x08, 0x92, 0x0a, 0xca, 0xd1, 0x00, 0x89, 0x25,
    };
    const auto packet = decode_packet(bytes);
    require(packet && packet->format->slot_count == 6, "decode a full packet using little-endian bytes");
    require(!decode_packet(std::span(bytes).first(15)), "truncated packet reports decode failure");
    const auto& add_encoding = *std::ranges::find_if(slot_encodings, [](const auto& x) {
        return x.name == "ADD";
    });
    const auto alu = packet->values[3];
    require(fits_opcode(add_encoding, packet->format->slots[3].slot, alu), "packet contains an ADD payload");
    require(raw_operand(add_encoding, alu, "mRx") == 3 && raw_operand(add_encoding, alu, "mRx0") == 4 &&
            raw_operand(add_encoding, alu, "mRy") == 5, "extract the ADD register bits");
}
} // namespace

int main() {
    try {
        registers_and_memory();
        integer_scalar();
        tile_timer_reads();
        agu_steps();
        gather_addresses();
        vector_arithmetic();
        unsigned_srs_overflow();
        dynamic_pack_unpack();
        floor_conversion();
        conversions();
        cancellation_flags();
        accumulator_shift();
        floating_matrix_rules();
        matrix_and_stream();
        encoding_catalog();
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
