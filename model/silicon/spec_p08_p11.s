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
    ret lr
    gap 5
.size spec_probe, .-spec_probe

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
    gap 8
    ret lr
    gap 5
.size spec_observe, .-spec_observe
