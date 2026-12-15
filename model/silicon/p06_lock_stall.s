.text

.macro gap count
    .rept \count
        nop
    .endr
.endm

.p2align 4
.globl p06_probe
.type p06_probe,@function
p06_probe:
    // p0 points at shared memory and p1 is the start token.
    mov r4, #-1
    mov r5, #1
    movxm r6, #0x11223344
    .if P06_VECTOR
    vbcst.32 x0, r6
    .endif
test_begin:
    .if P06_VECTOR
    vlda wl0, [p0, #0]; rel #63, r5
    .else
    lda r6, [p0, #0]; rel #63, r5
    .endif
    acq #14, r4
    gap 5
    .if P06_VECTOR
    vst wl0, [p0, #32]
test_end:
    .else
    mov r8, r6
test_end:
    st r8, [p0, #32]
    .endif
    gap 16
    ret lr
    gap 5
.size p06_probe, .-p06_probe

.p2align 4
.globl p06_observe
.type p06_observe,@function
p06_observe:
    // p0 points south at the tested core's shared buffer. p1 is output.
    mov r4, #1
    acq #15, r4
    gap 128
    movxm r6, #0x55667788
    st r6, [p0, #0]
    st r6, [p0, #4]
    st r6, [p0, #8]
    st r6, [p0, #12]
    st r6, [p0, #16]
    st r6, [p0, #20]
    st r6, [p0, #24]
    st r6, [p0, #28]
    mov r5, #1
    rel #14, r5
    gap 256
    .if P06_VECTOR
    vlda wl1, [p0, #32]
    gap 8
    vlda wl2, [p0, #0]
    gap 8
    vst wl1, [p1, #0]
    vst wl2, [p1, #32]
    .else
    lda r7, [p0, #32]
    lda r8, [p0, #0]
    gap 8
    st r7, [p1, #0]
    st r8, [p1, #4]
    .endif
    gap 8
    ret lr
    gap 5
.size p06_observe, .-p06_observe
