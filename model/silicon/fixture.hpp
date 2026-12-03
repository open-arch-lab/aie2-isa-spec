#pragma once

namespace fixture {
constexpr unsigned input_words = 160;
constexpr unsigned output_words = 4240;
constexpr unsigned pipeline_input_words = 352;
constexpr unsigned pipeline_words = 1264;
constexpr unsigned stream_words = 384;
constexpr unsigned shuffle_modes = 64;
constexpr unsigned srs_begin = shuffle_modes * 16;
constexpr unsigned agu_begin = srs_begin + 10 * 3 * 8;
constexpr unsigned scalar_begin = 1360;
constexpr unsigned vector_begin = 1424;
constexpr unsigned matrix_begin = 1600;
constexpr unsigned vector_extended_begin = 1792;
constexpr unsigned sparse_begin = vector_extended_begin + 7 * 16;
constexpr unsigned matrix_extended_begin = 1936;
constexpr unsigned matrix_config_begin = 2016;
constexpr unsigned vector_compare_begin = 2176;
constexpr unsigned float_convert_begin = 2304;
constexpr unsigned accumulator_begin = 2368;
constexpr unsigned sparse_partial_begin = 2656;
constexpr unsigned matrix_float_begin = 2752;
constexpr unsigned gather_begin = 2912;
constexpr unsigned align_shift_begin = 2960;
constexpr unsigned conversion64_begin = 2992;
constexpr unsigned pack_begin = 3072;
constexpr unsigned compare_bfloat_begin = 3120;
constexpr unsigned tile_register_begin = 3168;
constexpr unsigned tile_register_offset = 0x3158c;
constexpr unsigned sparse_wide_begin = 3184;
constexpr unsigned sparse_mask_route_begin = 3264;
constexpr unsigned matrix_mode_begin = 3296;
constexpr unsigned matrix_remaining_begin = 4064;
constexpr unsigned sparse_wide_masks[] = {0x33333333u, 0xccccccccu, 0x0f0f0f0fu, 0xf0f0f0f0u};
constexpr unsigned short sparse_wide_values[] = {0x3f00, 0xbf40, 0x4000, 0x4080, 0x3f80, 0xbf80, 0x4100, 0x3e80};
constexpr int conversion64_shifts[] = {0, 1, 31, 32, 47, 59, -4, -3, -2, -1};
constexpr unsigned float_convert_bits[] = {
    0x3f808000, 0x3f818000, 0xbf808000, 0xbf818000,
    0x3fd55555, 0xbfd55555, 0x00000001, 0x80000001,
    0x007fffff, 0x807fffff, 0x7f7fffff, 0xff7fffff,
    0x7fa12345, 0xffc14321, 0x7f800000, 0xff800000,
};
constexpr unsigned short fixed_convert_bits[] = {
    0x3fa0, 0xbfa0, 0x3fc0, 0xbfc0, 0x3f00, 0xbf00, 0x0001, 0x8001,
    0x4f00, 0xcf00, 0x4eff, 0xceff, 0x7fa1, 0xffc1, 0x7f80, 0xff80,
};
constexpr unsigned sparse_mask_low[] = {0x55555555u, 0x66666666u, 0x99999999u, 0x33333333u};
constexpr unsigned sparse_mask_high[] = {0xaaaaaaaau, 0xccccccccu, 0x33333333u, 0x99999999u};
constexpr unsigned sparse_partial_mask[] = {0x82094153u, 0x214803a0u, 0x10524c89u, 0x90610824u};
constexpr unsigned rnd[] = {0, 1, 2, 3, 8, 9, 10, 11, 12, 13};
constexpr unsigned sat[] = {0, 1, 3};
}
