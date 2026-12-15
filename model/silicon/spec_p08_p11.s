.text

.macro gap count
    .rept \count
        nop
    .endr
.endm

.macro read_tm reg, address, outoff
    movxm p2, #\address
    gap 8
    lda.tm \reg, [p2]
    gap 8
    st \reg, [p0, #\outoff]
.endm

.p2align 4
.globl spec_probe
.type spec_probe,@function
spec_probe:
    // The observer reads this buffer even when the test instruction stops the core.
    movxm r13, #0x13579bdf
    gap 8
    st r13, [p0, #0]
    read_tm r4, 0xb2004, 4
    read_tm r5, 0xb4200, 8
    read_tm r6, 0xb4204, 12
    read_tm r7, 0xb4208, 16
    read_tm r8, 0xb420c, 20
    .if PROBE_KIND == 12
        // P-08b test operands and pointer are prepared before releasing the observer.
        // p3 points at shared word 32, away from the ready/end words.
        mov r9, lr
        mov r10, p1
        mov r11, p2
        mov r12, p4
        mov r15, p5
        mov r18, p6
        mov r19, p7
        mov p3, p0
        padda [p3], #128
        mov r30, p0
        // p2 remains the dedicated result pointer even when p3 is modified.
        mov p2, p0
        padda [p2], #128
        // During the risky instruction, every pointer register addresses the
        // isolated result region. Restore the shared base after the test body.
        mov p0, p2
        mov p1, p2
        mov p4, p2
        mov p5, p2
        mov p6, p2
        mov p7, p2
        movxm r29, #p08b_safe_after_test
        mov lr, r29
        mov r4, #1
        mov r5, #0x55
        mov r16, #1
        mov r17, #0
        mov m0, r4
        mov s0, #1
        vbcst.32 x0, r5
        vclr bml0
        vclr bml1
        vclr bml2
        vclr bmh2
        .if P08C_VARIANT == 3
            // d0 consists of m/dn/dj/dc for dimensions 0 and 4.
            mov m0, #16
            mov dn0, #1
            mov dj0, #4
            mov dc0, #0
            mov m4, #0
            mov dn4, #0
            mov dj4, #8
            mov dc4, #0
        .elseif P08C_VARIANT == 5
            // Load 16 distinct non-integral bf16 inputs from aligned shared word 48.
            mov s0, #0
            padda [p3], #64
            vlda wl0, [p3, #0]
            gap 8
            padda [p3], #-64
        .elseif P08C_VARIANT == 7
            // Seed bml1 and bml2 with distinct, non-zero fp32 broadcasts.
            movxm r5, #0x3fc00000
            movxm r6, #0x40100000
            vbcst.32 x0, r5
            vbcst.32 x1, r6
            gap 8
            vmov bml1, x0
            vmov bml2, x1
        .elseif P08C_VARIANT == 1 || P08C_VARIANT == 8
            // Scalar sentinels for detecting unintended writes from NOP encodings.
            mov r20, #0x20
            mov r21, #0x21
            mov r22, #0x22
            mov r23, #0x23
            mov r24, #0x24
            mov r25, #0x25
            mov r26, #0x26
            mov r27, #0x27
        .endif
    .endif
    mov r14, #1
    gap 8
    // Wake the adjacent observer before any instruction under test executes.
    rel #63, r14
    gap 64
    gap 16

    .if PROBE_KIND == 10
        // P-10: write values with high bits set, then read the shift registers.
        movxm r4, #0xffffffff
        mov s0, r4
        movxm r4, #0x00000040
        mov s1, r4
        movxm r4, #0x0000003f
        mov s2, r4
        movxm r4, #0xffffffc0
        mov s3, r4
        gap 16
        mov r4, s0
        mov r5, s1
        mov r6, s2
        mov r7, s3
        mov r8, CORE_ID
        gap 12
        st r4, [p0, #32]
        st r5, [p0, #36]
        st r6, [p0, #40]
        st r7, [p0, #44]
        st r8, [p0, #48]
    .elseif PROBE_KIND == 11
        // P-11: compare vclr bm with a non-zero and a zero initial status.
        mov srFPFlags, #INITIAL_FLAGS
        mov crFPMask, #31
        gap 12
        mov r4, srFPFlags
        st r4, [p0, #32]
        vclr bml0
        gap 12
        mov r4, srFPFlags
        st r4, [p0, #36]
    .elseif PROBE_KIND == 15 || PROBE_KIND == 16
        // P-11b: bf16 vector operands reside in shared words 64..79 and 96..111.
        mov p4, p0
        padda [p4], #256
        .if P11B_MODE != 1
            vlda wl1, [p4, #0]
            vlda wh1, [p4, #32]
            vlda wl0, [p4, #128]
            vlda wh0, [p4, #160]
            gap 8
        .endif
        // Initialize all accumulator destinations before setting the flags under test.
        vclr bml0
        .if P11B_MODE == 2
            vclr bml1
        .endif
        gap 12
        mov crFPMask, #P11B_MASK
        mov srFPFlags, #P11B_INITIAL
        gap 12
        mov r4, srFPFlags
        st r4, [p0, #32]
        .if P11B_MODE == 0
            // Dense bf16 multiply: sgn_x=sgn_y=1, other conf fields zero.
            movxm r4, #0x31c
            gap 8
            vmul.f bml0, x1, x0, r4
            gap 12
        .elseif P11B_MODE == 1
            .if P11B_DEST_BMH
                vclr bmh0
            .else
                vclr bml0
            .endif
            gap 12
        .else
            movxm r4, #0x31c
            gap 8
            vmul.f bml0, x1, x0, r4
            .if P11B_DISTANCE > 1
                gap P11B_DISTANCE - 1
            .endif
            vclr bml1
            gap 12
        .endif
        mov r4, srFPFlags
        st r4, [p0, #36]
    .elseif PROBE_KIND == 9
        // P-09: INT8 x INT8 matrix multiply.  CONF_VALUE is supplied per case.
        movxm r4, #CONF_VALUE
        movxm r5, #0x01010101
        vclr cm0
        vbcst.32 x0, r5
        vbcst.32 x1, r5
        mov s0, #0
        mov dj0, #0
        gap 12
        vmul cm0, x0, x1, r4
        gap 8
        mov p1, p0
        gap 8
        padda [p1], #32
        gap 8
        vst.srs.d8.s32 cm0, s0, [p1, dj0]
    .elseif PROBE_KIND == 13 || PROBE_KIND == 14
        // P-09b: all sources and the accumulator are initialized on every run.
        movxm r4, #CONF_VALUE
        mov p2, p0
        padda [p2], #128
        mov p4, p0
        padda [p4], #256
        // x1 contains A and x0 contains B. q0 is the sparse mask for qx0.
        vlda wl1, [p4, #0]
        vlda wh1, [p4, #32]
        vlda wl0, [p4, #128]
        vlda wh0, [p4, #160]
        // y2 is initialized for the sparse-wide source form.
        vlda wl4, [p4, #0]
        vlda wh4, [p4, #32]
        vlda wl5, [p4, #64]
        vlda wh5, [p4, #96]
        vlda wl2, [p4, #192]
        gap 8
        vmov q0, wl2
        .if PROBE_KIND == 14
            vclr bml0
            vclr bmh0
        .else
            vclr cm0
        .endif
        gap 8
        .if P09B_FORM == 1
            .if PROBE_KIND == 14
                vmul.f bml0, x1, qx0, r4
            .else
                vmul cm0, x1, qx0, r4
            .endif
        .elseif P09B_FORM == 2
            .if PROBE_KIND == 14
                vmul.f bml0, y2, qx0, r4
            .else
                vmul cm0, y2, qx0, r4
            .endif
        .else
            .if PROBE_KIND == 14
                vmul.f bml0, x1, x0, r4
            .else
                vmul cm0, x1, x0, r4
            .endif
        .endif
        gap 8
        .if PROBE_KIND == 14
            vmov x2, bml0
            vmov x3, bmh0
            gap 8
            vst wl2, [p2, #0]
            gap 8
            vst wh2, [p2, #32]
            gap 8
            vst wl3, [p2, #64]
            gap 8
            vst wh3, [p2, #96]
        .else
            vst amll0, [p2, #0]
            gap 8
            vst amlh0, [p2, #32]
            gap 8
            vst amhl0, [p2, #64]
            gap 8
            vst amhh0, [p2, #96]
        .endif
    .elseif PROBE_KIND == 8
        .if P08_VARIANT == 0
            // Scalar add control. The toolchain format has no unused SBZ field.
            mov r4, #7
            mov r5, #2
            gap 8
            add r6, r4, r5
            gap 8
            st r6, [p0, #32]
        .elseif P08_VARIANT == 1
            // lda.s8 has fixed-zero [9:8] in the TableGen format.
            mov p1, p0
            gap 8
            lda.s8 r4, [p1, #0]
            gap 8
            st r4, [p0, #32]
        .elseif P08_VARIANT == 2
            // vadd.32 has an unused selector field [17:15] emitted as zero.
            mov r4, #1
            mov r5, #2
            gap 8
            vbcst.32 x0, r4
            vbcst.32 x1, r5
            gap 8
            vadd.32 x2, x0, x1
            gap 8
            vst wl2, [p0, #32]
        .else
            // Scalar store control. Its encoding uses the entire source and AGU fields.
            mov p1, p0
            mov r5, #0x55
            gap 8
            st r5, [p1, #32]
            gap 8
            lda r4, [p1, #32]
            gap 8
            st r4, [p0, #36]
        .endif
    .elseif PROBE_KIND == 12
        .if P08B_VARIANT == 1
            nopx
            gap 8
            st r4, [p2, #0]
        .elseif P08B_VARIANT == 2
            vbcst.64 x0, r17:r16
            gap 8
            vst wl0, [p2, #0]
        .elseif P08B_VARIANT == 3
            padda.3d [p3], d0
            gap 8
            mov r4, p3
            st r4, [p2, #0]
            .if P08C_VARIANT == 3
                mov r4, dc0
                st r4, [p2, #4]
            .endif
        .elseif P08B_VARIANT == 4
            paddb [p3], m0
            gap 8
            mov r4, p3
            st r4, [p2, #0]
        .elseif P08B_VARIANT == 5
            vfloor.s32.bf16 x4, wl0, s0
            gap 8
            vst wl4, [p2, #0]
        .elseif P08B_VARIANT == 6
            padds [p3], m0
            gap 8
            mov r4, p3
            st r4, [p2, #0]
        .elseif P08B_VARIANT == 7
            vadd.f bml0, bml1, bml2, r4
            .if P08C_VARIANT == 7
                gap 8
                vmov x2, bml0
                gap 8
                vst wl2, [p2, #0]
            .else
                gap 8
                vst.srs.d16.s32 bml0, s0, [p2, #0]
            .endif
        .else
            nopxm
            gap 8
            st r4, [p2, #0]
        .endif
    .endif

.if PROBE_KIND == 12
p08b_safe_after_test:
    mov p0, r30
    mov p1, r10
    mov p2, r11
    mov p4, r12
    mov p5, r15
    mov p6, r18
    mov p7, r19
    mov lr, r9
    .if P08C_VARIANT != 0
        mov p2, p0
        padda [p2], #128
        mov r28, lr
        st r28, [p2, #32]
        .if P08C_VARIANT == 1 || P08C_VARIANT == 8
            st r20, [p2, #0]
            st r21, [p2, #4]
            st r22, [p2, #8]
            st r23, [p2, #12]
            st r24, [p2, #16]
            st r25, [p2, #20]
            st r26, [p2, #24]
            st r27, [p2, #28]
        .endif
    .endif
.endif

    gap 24
    read_tm r4, 0xb2004, 64
    read_tm r5, 0xb4200, 68
    read_tm r6, 0xb4204, 72
    read_tm r7, 0xb4208, 76
    read_tm r8, 0xb420c, 80
    movxm r13, #0xb10b0002
    gap 8
    st r13, [p0, #84]
    gap 32
    .if PROBE_KIND == 12
        mov p2, r11
    .endif
    ret lr
    gap 5
.size spec_probe, .-spec_probe

.if PROBE_KIND == 12 && P08C_VARIANT != 0
.p2align 4
.globl spec_probe_returned
.type spec_probe_returned,@function
spec_probe_returned:
    movxm r13, #0xb10b00c0
    gap 8
    mov r14, p0
    padda [p0], #160
    st r13, [p0, #4]
    mov p0, r14
    ret lr
    gap 5
.size spec_probe_returned, .-spec_probe_returned
.endif

.p2align 4
.globl spec_observe
.type spec_observe,@function
spec_observe:
    // The target signals after its safe pre-operation snapshot.  Later test faults
    // cannot block this observer, and the host resets the target after DMA readback.
    mov r4, #-1
    gap 8
    acq #15, r4
    gap 512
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
    .if PROBE_KIND == 13 || PROBE_KIND == 14
        // Copy the raw 1024-bit accumulator snapshot at shared word32..63.
        vlda wl0, [p0, #128]
        gap 8
        vst wl0, [p1, #128]
        vlda wl0, [p0, #160]
        gap 8
        vst wl0, [p1, #160]
        vlda wl0, [p0, #192]
        gap 8
        vst wl0, [p1, #192]
        vlda wl0, [p0, #224]
        gap 8
        vst wl0, [p1, #224]
    .endif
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
    mov p3, p0
    padda [p3], #128
    lda r4, [p3, #0]
    gap 8
    st r4, [p1, #88]
    lda r4, [p3, #4]
    gap 8
    st r4, [p1, #92]
    lda r4, [p3, #8]
    gap 8
    st r4, [p1, #96]
    lda r4, [p3, #12]
    gap 8
    st r4, [p1, #100]
    lda r4, [p3, #16]
    gap 8
    st r4, [p1, #104]
    lda r4, [p3, #20]
    gap 8
    st r4, [p1, #108]
    lda r4, [p3, #24]
    gap 8
    st r4, [p1, #112]
    lda r4, [p3, #28]
    gap 8
    st r4, [p1, #116]
    .if P08C_VARIANT != 0
        lda r4, [p3, #32]
        gap 8
        st r4, [p1, #120]
        lda r4, [p3, #36]
        gap 8
        st r4, [p1, #124]
    .endif
    gap 8
    ret lr
    gap 5
.size spec_observe, .-spec_observe
