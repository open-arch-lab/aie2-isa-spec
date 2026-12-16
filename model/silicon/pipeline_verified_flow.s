.text
.macro gap count
    .rept \count
    nop
    .endr
.endm

.macro timer_setup
    movxm p2, #-0x4bf08
.endm

.macro timed_begin
    lda.tm r10, [p2]
    gap 8
.endm

.macro timed_end
    lda.tm r11, [p2]
    gap 8
    sub r12, r11, r10
    st r10, [p1, #0]
    st r11, [p1, #4]
    st r12, [p1, #8]
.endm

// p0: input/scratch, p1: output. Old scalar/lanes=0x11223344,
// new scalar/lanes=0x55667788. Use the same encoded packet size in both arms.
.macro p07_vadd d
    timer_setup
    mov r4, #7
    mov r5, #2
    vbcst.32 x0, r4
    vbcst.32 x1, r5
    timed_begin
test_begin:
    .if \d == 0
    vadd.32 x0, x1, x1; vadd.32 x2, x0, x1
    .else
    vadd.32 x0, x1, x1
    gap \d-1
    vadd.32 x2, x0, x1
    .endif
test_end:
    timed_end
    vst wl2, [p1, #32]
.endm

.macro p07_vadd_vst d
    timer_setup
    mov r4, #7
    mov r5, #2
    vbcst.32 x0, r4
    vbcst.32 x1, r5
    timed_begin
test_begin:
    .if \d == 0
    vadd.32 x0, x1, x1; vst wl0, [p1, #32]
    .else
    vadd.32 x0, x1, x1
    gap \d-1
    vst wl0, [p1, #32]
    .endif
test_end:
    timed_end
.endm

.macro p07_lda_mova d, separate=0, reverse=0
    timer_setup
    mov p5, p3
    padda [p5], #128
    movxm r4, #0xA5A55A5A
    movxm r5, #0x5AA5A55A
    timed_begin
test_begin:
    .if \reverse
    mova r4, #0x357
    gap \d-1
    lda r4, [p5, #0]
    .else
    lda r4, [p5, #0]
    gap \d-1
    .if \separate
    mova r5, #0x357
    .else
    mova r4, #0x357
    .endif
    .endif
test_end:
    timed_end
    gap 8
    st r4, [p5, #32]
    .if \separate
    st r5, [p5, #36]
    .endif
.endm

.macro p07_vlda_vpack d, separate=0, reverse=0, pack_value=0x34, pack_movxm=0
    timer_setup
    mov p5, p3
    padda [p5], #128
    .if \pack_movxm
    movxm r4, #\pack_value
    .else
    mov r4, #\pack_value
    .endif
    vbcst.16 x4, r4
    vlda wl0, [p5, #96]
    gap 8
    .if \separate
    vlda wl1, [p5, #64]
    gap 8
    .endif
    timed_begin
test_begin:
    .if \reverse
    vpack.d8.d16 wl0, x4
    gap \d-1
    .if \separate
    vlda wl1, [p5, #0]
    .else
    vlda wl0, [p5, #0]
    .endif
    .else
    .if \separate
    vlda wl1, [p5, #0]
    .else
    vlda wl0, [p5, #0]
    .endif
    gap \d-1
    vpack.d8.d16 wl0, x4
    .endif
test_end:
    timed_end
    gap 8
    .if \separate
    vst wl1, [p5, #32]
    vst wl0, [p5, #64]
    .else
    vst wl0, [p5, #32]
    .endif
.endm

.macro p07_vlda_vsrs d
    timer_setup
    mov p5, p3
    padda [p5], #128
    mov p6, p3
    padda [p6], #64
    mov r4, #-0x1a6
    vbcst.32 x2, r4
    vlda.ups.s32.d8 cm0, s0, [p6, #0]
    gap 12
    vlda wl0, [p5, #96]
    gap 8
    timed_begin
test_begin:
    vlda wl0, [p5, #0]
    gap \d-1
    vsrs.d16.s32 x2, cm0, s0
test_end:
    timed_end
    gap 8
    vst wl0, [p5, #32]
    vst wl2, [p5, #64]
    vst wh2, [p5, #96]
.endm

.macro p07_vsrs_vpack d, reverse=0, x2_value=-0x1a6, x2_movxm=0, pack_value=0x34, pack_movxm=0
    timer_setup
    mov p5, p3
    padda [p5], #128
    mov p6, p3
    padda [p6], #64
    .if \x2_movxm
    movxm r4, #\x2_value
    .else
    mov r4, #\x2_value
    .endif
    vbcst.32 x2, r4
    .if \pack_movxm
    movxm r4, #\pack_value
    .else
    mov r4, #\pack_value
    .endif
    vbcst.16 x4, r4
    vlda.ups.s32.d8 cm0, s0, [p6, #0]
    gap 12
    vlda wl0, [p5, #96]
    gap 8
    timed_begin
test_begin:
    .if \reverse
    vpack.d8.d16 wl0, x4
    gap \d-1
    vsrs.d16.s32 x2, cm0, s0
    .else
    vsrs.d16.s32 x2, cm0, s0
    gap \d-1
    vpack.d8.d16 wl0, x4
    .endif
test_end:
    timed_end
    gap 8
    vst wl0, [p5, #32]
    vst wl2, [p5, #64]
    vst wh2, [p5, #96]
.endm

.macro p07_vsrs_vlda d
    timer_setup
    mov p5, p3
    padda [p5], #128
    mov p6, p3
    padda [p6], #64
    mov r4, #-0x1a6
    vbcst.32 x2, r4
    vlda.ups.s32.d8 cm0, s0, [p6, #0]
    gap 12
    vlda wl0, [p5, #96]
    gap 8
    timed_begin
test_begin:
    vsrs.d16.s32 x2, cm0, s0
    gap \d-1
    vlda wl0, [p5, #0]
test_end:
    timed_end
    gap 8
    vst wl0, [p5, #32]
    vst wl2, [p5, #64]
    vst wh2, [p5, #96]
.endm

.macro p07_vlda_vsrs_overlap d
    timer_setup
    mov p5, p3
    padda [p5], #128
    mov p6, p3
    padda [p6], #64
    vlda wl2, [p5, #96]
    gap 8
    vlda wh2, [p5, #64]
    gap 8
    vlda.ups.s32.d8 cm0, s0, [p6, #0]
    gap 12
    timed_begin
test_begin:
    vlda wl2, [p5, #0]
    gap \d-1
    vsrs.d16.s32 x2, cm0, s0
test_end:
    timed_end
    gap 8
    vst wl2, [p5, #32]
    vst wh2, [p5, #64]
.endm

.macro p07_vsrs_vpack_overlap d
    timer_setup
    mov p5, p3
    padda [p5], #128
    mov p6, p3
    padda [p6], #64
    vlda wl2, [p5, #96]
    gap 8
    vlda wh2, [p5, #64]
    gap 8
    mov r4, #0x34
    vbcst.16 x4, r4
    vlda.ups.s32.d8 cm0, s0, [p6, #0]
    gap 12
    timed_begin
test_begin:
    vsrs.d16.s32 x2, cm0, s0
    gap \d-1
    vpack.d8.d16 wl2, x4
test_end:
    timed_end
    gap 8
    vst wl2, [p5, #32]
    vst wh2, [p5, #64]
.endm

// P-17: test whether st.tm advances with Core_Processor_Bus disabled.
// The runtime sequence controls the bus and the observer snapshots the
// three SRAM markers after its fixed bounded window.
.macro p17_st_tm
    movxm p2, #-0x4bf08
    movxm r4, #0x13572468
test_begin:
    st.tm r4, [p2]
test_end:
    mov p0, p3
    movxm r5, #0x2468ace0
    st r5, [p0, #4]
    st r5, [p0, #8]
.endm

// P-13: a halfword store followed by a full-word store to another address.
// p0 is restored to the base of the bank-2 shared buffer before measurement.
.macro p13_other d, pointer
    mov p0, p3
    padda [p0], #16
    timer_setup
    movxm r4, #0x12345678
    movxm r6, #0x76aa3210
    .ifc \pointer,same
    movxm p4, #0x78014
    .else
    movxm p4, #0x7c000
    .endif
    timed_begin
test_begin:
    .if \d == 0
    st.s16 r4, [p0, #0]; st r6, [p4, #0]
    .else
    st.s16 r4, [p0, #0]
    gap \d-1
    st r6, [p4, #0]
    .endif
test_end:
    timed_end
    gap 12
    lda r5, [p0, #0]
    lda r7, [p4, #0]
    gap 8
    st r5, [p1, #12]
    st r7, [p1, #16]
.endm

// P-13 store-pair inputs. The target's second argument is the bank-3 buffer.
// Both accumulator sources are in the shared buffer at offset 128.
.macro p13_pair_setup kind
    timer_setup
    movxm r4, #0x12345678
    .ifc \kind,word
    movxm r6, #0x76aa3210
    .endif
    .ifc \kind,byte
    mov r6, #0x5a
    .endif
    .ifc \kind,half
    movxm r6, #0x00009abc
    .endif
    .ifc \kind,vst
    movxm r6, #0x13572468
    vbcst.32 x0, r6
    .endif
    .ifc \kind,srs
    mov s0, #0
    mov crSat, #0
    mov crRnd, #0
    mov crSRSSign, #0
    gap 8
    vlda.ups.s32.d16 bml0, s0, [p3, #64]
    .endif
    .ifc \kind,conv
    mov crRnd, #0
    mov crF2FMask, #0
    gap 8
    vlda.conv.fp32.bf16 bml0, [p3, #64]
    .endif
    .ifc \kind,pack
    mov crSat, #0
    mov r6, #0x35
    vbcst.16 x0, r6
    .endif
    gap 8
    timed_begin
.endm

// Copy the actual destination data after both stores have drained.
.macro p13_pair_snapshot vector
    timed_end
    gap 12
    lda r5, [p0, #0]
    .if \vector
    vlda wl0, [p4, #0]
    .else
    lda r7, [p4, #0]
    .endif
    gap 8
    st r5, [p1, #28]
    .if \vector
    vst wl0, [p1, #32]
    .else
    st r7, [p1, #32]
    .endif
    mov p0, p3
.endm

.macro p13 kind, d
    timer_setup
    movxm r4, #0x12345678
    .ifc \kind,srs
    mov s0, #0
    mov crSat, #0
    mov crRnd, #0
    mov crSRSSign, #0
    gap 8
    vlda.ups.s32.d16 bml0, s0, [p0, #64]
    .endif
    timed_begin
test_begin:
    .if \d == 0
    .ifc \kind,srs
    lda r5, [p0, #0]; vst.srs.d16.s32 bml0, s0, [p0, #0]
    .else
    .ifc \kind,byte
    lda r5, [p0, #0]; st.s8 r4, [p0, #0]
    .else
    .ifc \kind,half
    lda r5, [p0, #0]; st.s16 r4, [p0, #0]
    .else
    lda r5, [p0, #0]; st r4, [p0, #0]
    .endif
    .endif
    .endif
    .else
    .ifc \kind,word
    st r4, [p0, #0]
    .endif
    .ifc \kind,srs
    vst.srs.d16.s32 bml0, s0, [p0, #0]
    .endif
    .ifc \kind,byte
    st.s8 r4, [p0, #0]
    .endif
    .ifc \kind,half
    st.s16 r4, [p0, #0]
    .endif
    gap \d-1
    lda r5, [p0, #0]
    .endif
test_end:
    timed_end
    lda r6, [p0, #0]
    gap 7
    st r5, [p1, #12]
    st r6, [p1, #16]
.endm

.macro p13_rmw d, half=0
    timer_setup
    .if \half
    movxm r4, #0x12345678
    .else
    movxm r4, #0x78
    .endif
    movxm r6, #0x76aa3210
    timed_begin
test_begin:
    .if \d == 0
    .if \half
    st.s16 r4, [p0, #0]; st r6, [p0, #0]
    .else
    st.s8 r4, [p0, #0]; st r6, [p0, #0]
    .endif
    .else
    .if \half
    st.s16 r4, [p0, #0]
    .else
    st.s8 r4, [p0, #0]
    .endif
    gap \d-1
    st r6, [p0, #0]
    .endif
test_end:
    timed_end
    lda r5, [p0, #0]
    gap 7
    st r5, [p1, #12]
.endm

.macro p16_rv d, byte=0
    timer_setup
    mov r4, #8
    mov r5, #7
    mov r6, #1
    vclr cm0
    vbcst.32 x0, r6
    vbcst.32 x1, r6
    mov s0, #0
    mov crSat, #0
    mov crRnd, #0
    mov crSRSSign, #0
    gap 8
    timed_begin
test_begin:
    .if \d == 0
    st r5, [p0, #0]; vmac cm0, cm0, x0, x1, r4
    .else
    .if \byte
    st.s8 r5, [p0, #0]
    .else
    st.s16 r5, [p0, #0]
    .endif
    gap \d-1
    vmac cm0, cm0, x0, x1, r4
    .endif
test_end:
    timed_end
    gap 8
    lda r7, [p0, #0]
    gap 8
    st r7, [p1, #12]
    vsrs.d16.s32 x2, cm0, s0
    gap 8
    vst wl2, [p1, #32]
    vst wh2, [p1, #64]
.endm

.macro p16_rv_conf_r5
    timer_setup
    mov r5, #7
    mov r6, #1
    vclr cm0
    vbcst.32 x0, r6
    vbcst.32 x1, r6
    mov s0, #0
    mov crSat, #0
    mov crRnd, #0
    mov crSRSSign, #0
    gap 8
    timed_begin
test_begin:
    vmac cm0, cm0, x0, x1, r5
test_end:
    timed_end
    gap 8
    vsrs.d16.s32 x2, cm0, s0
    gap 8
    vst wl2, [p1, #32]
    vst wh2, [p1, #64]
.endm

.macro p16_prm shared=1
    timer_setup
    mov r5, #7
    mov p5, p3
    padda [p5], #160
    mov r7, #1
    vbcst.32 x0, r7
    vbcst.32 x1, r7
    timed_begin
test_begin:
    .if \shared
    st r5, [p0, #0]; mov r6, p5
    .else
    st r5, [p0, #0]; vadd.32 x2, x0, x1
    .endif
test_end:
    timed_end
    gap 8
    lda r7, [p0, #0]
    gap 8
    st r7, [p1, #12]
    lda r8, [p5, #0]
    gap 8
    st r8, [p1, #16]
    .if \shared
    st r6, [p1, #20]
    .else
    vst wl2, [p5, #32]
    .endif
.endm

.macro p16_wrs d
    timer_setup
    mov crUnpackSign, #0
    mov p5, p3
    padda [p5], #64
    vlda wl0, [p5, #0]
    vlda wl1, [p5, #32]
    gap 8
    timed_begin
test_begin:
    vunpack.s8.s4 x0, wl0
    gap \d-1
    vst wl1, [p5, #64]
test_end:
    timed_end
    gap 8
    vlda wl2, [p5, #64]
    gap 8
    vst wl0, [p5, #96]
    vst wh0, [p5, #128]
    vst wl2, [p5, #160]
.endm

.macro p16_cm_setup
    timer_setup
    mov r4, #8
    mov r5, #1
    mov r6, #2
    mov s0, #0
    mov crSat, #0
    mov crRnd, #0
    mov crSRSSign, #0
    mov crUPSSign, #0
    vclr bml0
    vclr cm1
    vclr cm2
    gap 8
    vlda.ups.s32.d16 bml0, s0, [p3, #64]
    vbcst.32 x0, r5
    vbcst.32 x1, r5
    vbcst.32 x2, r6
    vbcst.32 x3, r6
    vmac cm1, cm1, x0, x1, r4
    vmac cm2, cm2, x2, x3, r4
    mov p5, p3
    padda [p5], #128
    gap 8
.endm

.macro p16_cm_srs_baseline
    p16_cm_setup
    timed_begin
test_begin:
    vst.srs.d16.s32 bml0, s0, [p5, #0]
test_end:
    timed_end
    gap 8
    vlda wl3, [p5, #0]
    gap 8
    vst wl3, [p5, #32]
.endm

.macro p16_cm_vaddmac_srs d
    p16_cm_setup
    timed_begin
test_begin:
    .if \d == 0
    vaddmac cm1, cm1, cm2, x2, x3, r4; vst.srs.d16.s32 bml0, s0, [p5, #0]
    .else
    vaddmac cm1, cm1, cm2, x2, x3, r4
    gap \d-1
    vst.srs.d16.s32 bml0, s0, [p5, #0]
    .endif
test_end:
    timed_end
    gap 8
    vsrs.d16.s32 x2, cm1, s0
    gap 8
    vst wl2, [p5, #32]
    vsrs.d16.s32 x3, cm2, s0
    gap 8
    vst wl3, [p5, #64]
.endm

.p2align 4
.globl control_target
.type control_target,@function
control_target:
STATE_INIT
    movxm r4, #0x13579bdf
    gap 8
    st r4, [p0, #0]
probe_body_begin:
TARGET_BODY
probe_body_end:
    movxm r4, #0xb10b0001
    gap 8
    st r4, [p0, #12]
    gap 16
    ret lr
    gap 5
.size control_target, .-control_target

.p2align 4
.globl control_observer
.type control_observer,@function
control_observer:
    // 有界等待就绪标记。测试核未推进时，观察核仍会在有限指令后读回。
    movxm r10, #0x13579bdf
    mov r11, #300
observer_wait:
    lda r8, [p0, #0]
    gap 8
    sub r9, r8, r10
    jz r9, #observer_snapshot
    gap 5
    add r11, r11, #-1
    jnz r11, #observer_wait
    gap 5
observer_snapshot:
    // 在读回前留出固定观察窗口，不等待被测核的退出标记。
    gap 1024
    lda r4, [p0, #0]
    gap 8
    st r4, [p1, #0]
    lda r4, [p0, #4]
    gap 8
    st r4, [p1, #4]
    lda r4, [p0, #8]
    gap 8
    st r4, [p1, #8]
    lda r4, [p0, #12]
    gap 8
    st r4, [p1, #12]
    lda r4, [p0, #16]
    gap 8
    st r4, [p1, #16]
    lda r4, [p0, #20]
    gap 8
    st r4, [p1, #20]
    lda r4, [p0, #24]
    gap 8
    st r4, [p1, #24]
    lda r4, [p0, #28]
    gap 8
    st r4, [p1, #28]
    lda r4, [p0, #32]
    gap 8
    st r4, [p1, #32]
    lda r4, [p0, #36]
    gap 8
    st r4, [p1, #36]
    lda r4, [p0, #40]
    gap 8
    st r4, [p1, #40]
    lda r4, [p0, #44]
    gap 8
    st r4, [p1, #44]
    lda r4, [p0, #48]
    gap 8
    st r4, [p1, #48]
    lda r4, [p0, #52]
    gap 8
    st r4, [p1, #52]
    lda r4, [p0, #56]
    gap 8
    st r4, [p1, #56]
    lda r4, [p0, #60]
    gap 8
    st r4, [p1, #60]
    lda r4, [p0, #64]
    gap 8
    st r4, [p1, #64]
    lda r4, [p0, #68]
    gap 8
    st r4, [p1, #68]
    lda r4, [p0, #72]
    gap 8
    st r4, [p1, #72]
    lda r4, [p0, #76]
    gap 8
    st r4, [p1, #76]
    lda r4, [p0, #80]
    gap 8
    st r4, [p1, #80]
    lda r4, [p0, #84]
    gap 8
    st r4, [p1, #84]
    lda r4, [p0, #88]
    gap 8
    st r4, [p1, #88]
    lda r4, [p0, #92]
    gap 8
    st r4, [p1, #92]
    lda r4, [p0, #96]
    gap 8
    st r4, [p1, #96]
    lda r4, [p0, #100]
    gap 8
    st r4, [p1, #100]
    lda r4, [p0, #104]
    gap 8
    st r4, [p1, #104]
    lda r4, [p0, #108]
    gap 8
    st r4, [p1, #108]
    lda r4, [p0, #112]
    gap 8
    st r4, [p1, #112]
    lda r4, [p0, #116]
    gap 8
    st r4, [p1, #116]
    lda r4, [p0, #120]
    gap 8
    st r4, [p1, #120]
    lda r4, [p0, #124]
    gap 8
    st r4, [p1, #124]
    padda [p0], #64
    padda [p0], #64
    padda [p1], #64
    padda [p1], #64
    lda r4, [p0, #0]
    gap 8
    st r4, [p1, #0]
    lda r4, [p0, #4]
    gap 8
    st r4, [p1, #4]
    lda r4, [p0, #8]
    gap 8
    st r4, [p1, #8]
    lda r4, [p0, #12]
    gap 8
    st r4, [p1, #12]
    lda r4, [p0, #16]
    gap 8
    st r4, [p1, #16]
    lda r4, [p0, #20]
    gap 8
    st r4, [p1, #20]
    lda r4, [p0, #24]
    gap 8
    st r4, [p1, #24]
    lda r4, [p0, #28]
    gap 8
    st r4, [p1, #28]
    lda r4, [p0, #32]
    gap 8
    st r4, [p1, #32]
    lda r4, [p0, #36]
    gap 8
    st r4, [p1, #36]
    lda r4, [p0, #40]
    gap 8
    st r4, [p1, #40]
    lda r4, [p0, #44]
    gap 8
    st r4, [p1, #44]
    lda r4, [p0, #48]
    gap 8
    st r4, [p1, #48]
    lda r4, [p0, #52]
    gap 8
    st r4, [p1, #52]
    lda r4, [p0, #56]
    gap 8
    st r4, [p1, #56]
    lda r4, [p0, #60]
    gap 8
    st r4, [p1, #60]
    lda r4, [p0, #64]
    gap 8
    st r4, [p1, #64]
    lda r4, [p0, #68]
    gap 8
    st r4, [p1, #68]
    lda r4, [p0, #72]
    gap 8
    st r4, [p1, #72]
    lda r4, [p0, #76]
    gap 8
    st r4, [p1, #76]
    lda r4, [p0, #80]
    gap 8
    st r4, [p1, #80]
    lda r4, [p0, #84]
    gap 8
    st r4, [p1, #84]
    lda r4, [p0, #88]
    gap 8
    st r4, [p1, #88]
    lda r4, [p0, #92]
    gap 8
    st r4, [p1, #92]
    lda r4, [p0, #96]
    gap 8
    st r4, [p1, #96]
    lda r4, [p0, #100]
    gap 8
    st r4, [p1, #100]
    lda r4, [p0, #104]
    gap 8
    st r4, [p1, #104]
    lda r4, [p0, #108]
    gap 8
    st r4, [p1, #108]
    lda r4, [p0, #112]
    gap 8
    st r4, [p1, #112]
    lda r4, [p0, #116]
    gap 8
    st r4, [p1, #116]
    lda r4, [p0, #120]
    gap 8
    st r4, [p1, #120]
    lda r4, [p0, #124]
    gap 8
    st r4, [p1, #124]
    gap 16
    ret lr
    gap 5
.size control_observer, .-control_observer
