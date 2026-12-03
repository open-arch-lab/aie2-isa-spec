#include <aiev2intrin.h>
#include <stdint.h>

extern "C" void aie2_cascade_put(const int32_t* input) {
    const auto* vectors = reinterpret_cast<const v16int32*>(input);
    put_mcd(vectors[3], 0);
    for (unsigned i = 0; i < 4; ++i) {
        put_mcd(vectors[i]);
    }
    for (unsigned i = 1; i < 8; ++i) {
        put_ms(input[i], (i & 3) == 3);
    }
    put_ms_packet_header(1, unsigned(input[24]), 5);
    __builtin_aiev2_put_ms_ctrl_packet_header(1, unsigned(input[25]), 4, 2, unsigned(input[26]));
    put_mcd(vectors[1]);
    put_mcd(vectors[2]);
}

extern "C" void aie2_cascade_get(int32_t* output) {
    auto* vectors = reinterpret_cast<v16int32*>(output);
    for (unsigned i = 0; i < 4; ++i) {
        vectors[i] = get_scd_v16int32();
    }
    const unsigned id = 55 + (output[0] & 1u);
    const int condition = output[32] & 1u;
    acquire_greater_equal(id, 1, condition);
    release(id, condition);
    acquire_equal(id, 2);
    release(id, 1, condition);
    acquire_greater_equal(id, 1);
    release(id, 1 - condition);
    acquire_equal(id, 2);
    for (unsigned i = 0; i < 10; ++i) {
        bool last;
        output[64 + 2 * i] = get_ss(last);
        output[65 + 2 * i] = last;
        if (i == 0) {
            output[85] = get_ss();
        }
    }
    bool success;
    get_ss_nb(success);
    output[84] = success;

    constexpr unsigned lock_mask = 1u << 7;
    constexpr unsigned lock_value = 0x1f070;
    constexpr unsigned lock_overflow = 0x1f120;
    constexpr unsigned lock_underflow = 0x1f128;
    release(55, -1);
    __builtin_aiev2_sched_barrier();
    output[152] = read_tm(lock_value) & 63;
    release(55, 62);
    __builtin_aiev2_sched_barrier();
    output[153] = read_tm(lock_value) & 63;
    release(55, 1);
    __builtin_aiev2_sched_barrier();
    output[154] = read_tm(lock_value) & 63;
    output[155] = (read_tm(lock_overflow) & lock_mask) != 0;
    write_tm(0, lock_value);
    __builtin_aiev2_sched_barrier();
    write_tm(lock_mask, lock_overflow);
    __builtin_aiev2_sched_barrier();
    release(55, -1);
    __builtin_aiev2_sched_barrier();
    output[156] = read_tm(lock_value) & 63;
    output[157] = (read_tm(lock_underflow) & lock_mask) != 0;
    write_tm(lock_mask, lock_underflow);
    __builtin_aiev2_sched_barrier();
    write_tm(2, lock_value);
    __builtin_aiev2_sched_barrier();
    output[158] = read_tm(lock_value) & 63;
    output[159] = 0;
}
