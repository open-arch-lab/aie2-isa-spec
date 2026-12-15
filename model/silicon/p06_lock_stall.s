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
    // p0 points at the tested core's shared buffer.
    mov r4, #-1
    movxm r6, #0x11223344
    .if P06_VECTOR
    vbcst.32 x0, r6
    vlda wl0, [p0, #96]
    gap 8
    .endif
    acq #15, r4
test_begin:
    .if P06_VECTOR
    vlda wl0, [p0, #0]
    .else
    lda r6, [p0, #0]
    .endif
    .if P06_STALL == 1
    acq #14, r4
    .else
    nop
    .endif
    gap P06_DISTANCE-2
    .if P06_VECTOR
    vst wl0, [p0, #32]
    .else
    st r6, [p0, #32]
    .endif
test_end:
    movxm r8, #0x5a172e0f
    st r8, [p0, #12]
    gap 16
    ret lr
    gap 5
.size p06_probe, .-p06_probe

.p2align 4
.globl p06_observe
.type p06_observe,@function
p06_observe:
    // p0 points south at the tested core's shared buffer; p1 is host output.
    mov r5, #1
observer_start:
    rel #15, r5
    gap 128
observer_wake:
    .if P06_STALL == 1
    rel #14, r5
    .else
    nop
    .endif
    gap 256
observer_read:
    .if P06_VECTOR
    vlda wl1, [p0, #32]
    gap 8
    vlda wl2, [p0, #0]
    gap 8
    vst wl1, [p1, #0]
    vst wl2, [p1, #32]
    lda r8, [p0, #12]
    gap 8
    st r8, [p1, #64]
    .else
    lda r7, [p0, #32]
    lda r8, [p0, #0]
    lda r10, [p0, #12]
    gap 8
    st r7, [p1, #0]
    st r8, [p1, #4]
    st r10, [p1, #8]
    .endif
    gap 8
    ret lr
    gap 5
.size p06_observe, .-p06_observe
