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
P06_STATE_INIT
    nop
probe_body_begin:
    mov p5, p0
    mov p6, p5
    padda [p6], #128
    mov p7, p5
    padda [p7], #160
    mov r4, #-1
    .if P06_VECTOR
    // Load a lane-distinct register sentinel before the lock stall.
    vlda wl0, [p5, #96]
    gap 12
    .else
    movxm r6, #0xa5a55a5a
    .endif
    // The start gate and test lock are both declared on the tested tile.
    acq #P06_GATE_LOCK, r4
    movxm p2, #-0x4bf08
    lda.tm r10, [p2]
    gap 8
test_begin:
    .if P06_VECTOR
    vlda wl0, [p5, #32]
    .else
    lda r6, [p5, #32]
    .endif
    .if P06_STALL
    acq #P06_STALL_LOCK, r4
    .else
    nop
    .endif
    gap P06_DISTANCE-2
    .if P06_VECTOR
    vst wl0, [p6, #0]
    .else
    st r6, [p6, #0]
    .endif
test_end:
    lda.tm r11, [p2]
    gap 8
    sub r12, r11, r10
    st r10, [p7, #4]
    st r11, [p7, #8]
    st r12, [p7, #12]
    movxm r8, #0x5a172e0f
    st r8, [p7, #0]
probe_body_end:
p06_probe_end:
    gap 16
    ret lr
    gap 5
.size p06_probe, .-p06_probe

.p2align 4
.globl p06_observer_delay
.type p06_observer_delay,@function
p06_observer_delay:
    nop
p06_delay_begin:
    gap 128
p06_delay_end:
    ret lr
    gap 5
.size p06_observer_delay, .-p06_observer_delay

.p2align 4
.globl p06_observer_syncpoint
.type p06_observer_syncpoint,@function
p06_observer_syncpoint:
    nop
    ret lr
    gap 5
.size p06_observer_syncpoint, .-p06_observer_syncpoint

.p2align 4
.globl p06_observer_mutate
.type p06_observer_mutate,@function
p06_observer_mutate:
    // p0 is the tested tile's south-window alias, configured by the linker.
    movxm p0, #0x44000
    nop
    p06_mutate_body_begin:
    nop
    .if P06_VECTOR
    mov p5, p0
    vlda wl1, [p5, #64]
    gap 12
    p06_mutate_test_begin:
    vst wl1, [p5, #32]
    .else
    p06_mutate_test_begin:
    lda r8, [p0, #64]
    gap 8
    st r8, [p0, #32]
    .endif
    gap 8
    p06_mutate_body_end:
    ret lr
    gap 5
.size p06_observer_mutate, .-p06_observer_mutate

.p2align 4
.globl p06_observe
.type p06_observe,@function
p06_observe:
    // The tested core may still be stalled; the observer has a bounded read.
    movxm p0, #0x44000
    movxm p1, #0x70400
    mov p5, p0
    mov p6, p5
    padda [p6], #128
    mov p7, p5
    padda [p7], #160
p06_read_delay_begin:
    gap 256
p06_read_delay_end:
    nop
    p06_observer_memory_begin:
    .if P06_VECTOR
    vlda wl1, [p6, #0]
    gap 8
    vst wl1, [p1, #64]
    vlda wl2, [p5, #32]
    gap 8
    vst wl2, [p1, #96]
    .else
    lda r7, [p6, #0]
    gap 8
    st r7, [p1, #64]
    lda r7, [p0, #32]
    gap 8
    st r7, [p1, #96]
    .endif
    lda r8, [p7, #0]
    gap 8
    st r8, [p1, #12]
    lda r8, [p7, #4]
    gap 8
    st r8, [p1, #0]
    lda r8, [p7, #8]
    gap 8
    st r8, [p1, #4]
    lda r8, [p7, #12]
    gap 8
    st r8, [p1, #8]
    p06_observer_memory_end:
    gap 8
    ret lr
    gap 5
.size p06_observe, .-p06_observe
