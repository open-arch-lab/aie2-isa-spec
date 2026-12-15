.text
.p2align 4
.globl aie2_pipeline_hazards_probe
.type aie2_pipeline_hazards_probe,@function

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
.macro p06 vector, store_offset, conflict_slot
    timer_setup
    movxm r4, #0x11223344
    .if \vector
    vbcst.32 x0, r4
    .endif
    timed_begin
test_begin:
    .if \vector
    vlda wl0, [p0, #0]
    .else
    lda r4, [p0, #0]
    .endif
    gap \conflict_slot-1
    lda r13, [p0, #64]; st r4, [p0, #\store_offset]
    gap 3-\conflict_slot
    .if \vector
    vmov x1, x0
    vmov x2, x0
    vmov x3, x0
    vmov x4, x0
    vmov x5, x0
    .else
    mov r5, r4
    mov r6, r4
    mov r7, r4
    mov r8, r4
    mov r9, r4
    .endif
test_end:
    timed_end
    .if \vector
    paddb [p1], #32
    vst wl1, [p1], #32
    vst wl2, [p1], #32
    vst wl3, [p1], #32
    vst wl4, [p1], #32
    vst wl5, [p1], #32
    .else
    st r5, [p1, #12]
    st r6, [p1, #16]
    st r7, [p1, #20]
    st r8, [p1, #24]
    st r9, [p1, #28]
    .endif
.endm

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

.macro p07_mac d, fp
    timer_setup
    .if \fp
    vclr bml0
    mov r4, #0x1c
    movxm r5, #0x3f803f80
    mov crFPMask, #0
    .else
    vclr cm0
    mov r4, #8
    movxm r5, #0x01010101
    .endif
    vbcst.32 x0, r5
    vbcst.32 x1, r5
    timed_begin
test_begin:
    .if \d == 0
    .if \fp
    vmac.f bml0, bml0, x0, x1, r4; vmac.f bml0, bml0, x0, x1, r4
    .else
    vmac cm0, cm0, x0, x1, r4; vmac cm0, cm0, x0, x1, r4
    .endif
    .else
    .if \fp
    vmac.f bml0, bml0, x0, x1, r4
    gap \d-1
    vmac.f bml0, bml0, x0, x1, r4
    .else
    vmac cm0, cm0, x0, x1, r4
    gap \d-1
    vmac cm0, cm0, x0, x1, r4
    .endif
    .endif
test_end:
    timed_end
    vmov x2, bml0
    gap 2
    vst wl2, [p1, #32]
.endm

.macro p07_mul d, cross_slot=0
    timer_setup
    mov r4, #7
    mov r5, #2
    mov r6, #3
    timed_begin
test_begin:
    .if \d == 0
    .if \cross_slot
    mul r4, r5, r6; add.nc r7, r4, #10
    .else
    mul r4, r5, r6; add r7, r4, #10
    .endif
    .else
    mul r4, r5, r6
    gap \d-1
    add r7, r4, #10
    .endif
test_end:
    timed_end
    st r7, [p1, #12]
.endm

.macro p07_port d, same
    timer_setup
    mov r4, #7
    mov r5, #2
    mov r6, #3
    mov r7, #11
    timed_begin
test_begin:
    mul r4, r5, r6
    gap \d-1
    .if \same
    add r4, r5, #10
    .else
    add r7, r5, #10
    .endif
test_end:
    timed_end
    st r4, [p1, #12]
    st r7, [p1, #16]
.endm

.macro p07_lda_mova d
    timer_setup
    movxm r4, #0x11223344
    timed_begin
test_begin:
    lda r4, [p0, #0]
    gap \d-1
    mova r4, #0x246
test_end:
    timed_end
    gap 8
    st r4, [p1, #12]
.endm

.macro p07_vlda_vpack d
    timer_setup
    mov r4, #0x1234
    vbcst.16 x0, r4
    timed_begin
test_begin:
    vlda wl0, [p0, #0]
    gap \d-1
    vpack.d8.d16 wl0, x0
test_end:
    timed_end
    vst wl0, [p1, #32]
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

.macro p13_other d, pointer
    timer_setup
    movxm r4, #0x12345678
    movxm r6, #0x76aa3210
    .ifc \pointer,same
    movxm p3, #0x78004
    .else
    movxm p3, #0x7c000
    .endif
    timed_begin
test_begin:
    st.s16 r4, [p0, #0]
    gap \d-1
    st r6, [p3, #0]
test_end:
    timed_end
    gap 12
    lda r5, [p0, #0]
    lda r7, [p3, #0]
    gap 8
    st r5, [p1, #12]
    st r7, [p1, #16]
.endm

aie2_pipeline_hazards_probe:
    PROBE_BODY
    ret lr
    gap 5
.size aie2_pipeline_hazards_probe, .-aie2_pipeline_hazards_probe

.p2align 4
.globl aie2_pipeline_hazards_observe
.type aie2_pipeline_hazards_observe,@function
aie2_pipeline_hazards_observe:
    // p0 points south at the tested core's output buffer; p1 is host output.
    gap 256
    .rept 8
    vlda wl0, [p0], #32
    gap 7
    vst wl0, [p1], #32
    .endr
    ret lr
    gap 5
.size aie2_pipeline_hazards_observe, .-aie2_pipeline_hazards_observe
