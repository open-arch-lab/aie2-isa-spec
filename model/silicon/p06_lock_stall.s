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
    // Load a lane-distinct register sentinel before the stall.
    vlda wl0, [p5, #96]
    gap 12
    .else
    movxm r6, #0xa5a55a5a
    .endif
    movxm r13, #0x5a170001
    movxm r14, #0x5a170002
    movxm r15, #0x5a170003
    // The start gate and test lock are both declared on the tested tile.
    acq #P06_GATE_LOCK, r4
    st r13, [p7, #16]
    .if P06_TLAST
    mov r5, srSS0
    gap 8
    st r5, [p7, #36]
    gap 8
    mov r7, SS
    gap 8
    st r7, [p7, #40]
    mov r5, srSS0
    gap 8
    st r5, [p7, #44]
    gap 8
    mov.nb r10, SS
    gap 8
    mov r5, srSS0
    gap 8
    st r5, [p7, #48]
    gap 8
    mov.nb r11, SS
    gap 8
    mov r5, srSS0
    gap 8
    st r5, [p7, #52]
    gap 8
    .elseif P06_STREAM
    // Preserve the incoming status before the empty nonblocking read updates it.
    mov r5, srSS0
    gap 8
    st r5, [p7, #36]
    .else
    // Commit the gate breadcrumb before a potentially stalled timer access.
    gap 8
    .endif
    .if P06_STREAM
    // An empty nonblocking read consumes nothing. Only its E8 status is valid.
    mov.nb r9, SS
    gap 8
    mov r5, srSS0
    gap 8
    st r5, [p7, #28]
    gap 8
    .endif
    movxm p2, #-0x4bf08
    lda.tm r10, [p2]
    gap 7
    st r14, [p7, #20]
test_begin:
    .if P06_STRADDLE
    .if P06_STAGE_CONTROL
    nop
    .elseif P06_STAGE_LOCK
    acq #P06_STALL_LOCK, r4
    .else
    mov r7, SS
    .endif
    .if P06_J > 1
    gap P06_J-1
    .endif
    .if P06_VECTOR
    vlda wl0, [p5, #32]
    .else
    lda r6, [p5, #32]
    .endif
    gap P06_DISTANCE-1
    .if P06_VECTOR
    vst wl0, [p6, #0]
    .else
    st r6, [p6, #0]
    .endif
    .elseif P06_STAGE
    .if P06_STAGE_LOCK && !P06_STAGE_CONTROL
    .if P06_STAGE_J0
    // I48_LDA_ALU: lda r6,[p5,#32] and acq #0x3e,r4 in one legal VLIW packet.
    .byte 0x1d, 0x42, 0xc2, 0x8f, 0x51, 0xa4
    .else
    acq #P06_STALL_LOCK, r4
    .endif
    .elseif P06_STAGE_SS && !P06_STAGE_CONTROL
    mov r7, SS
    .else
    nop
    .endif
    .if P06_J > 1
    gap P06_J-1
    .endif
    .if !P06_STAGE_J0
    .if P06_VECTOR
    vlda wl0, [p5, #32]
    .else
    lda r6, [p5, #32]
    .endif
    .endif
    gap 7
    .if P06_VECTOR
    vst wl0, [p6, #0]
    .else
    st r6, [p6, #0]
    .endif
    .elseif P06_TLAST
    nop
    .else
    .if P06_VECTOR
    vlda wl0, [p5, #32]
    .else
    lda r6, [p5, #32]
    .endif
    .if P06_STALL
    .if P06_STREAM
    mov r7, SS
    .else
    acq #P06_STALL_LOCK, r4
    .endif
    .else
    nop
    .endif
    gap P06_DISTANCE-2
    .if P06_VECTOR
    vst wl0, [p6, #0]
    .else
    st r6, [p6, #0]
    .endif
    .endif
test_end:
    st r15, [p7, #24]
    lda.tm r11, [p2]
    gap 8
    sub r12, r11, r10
    st r10, [p7, #4]
    st r11, [p7, #8]
    st r12, [p7, #12]
    .if P06_STAGE || P06_STRADDLE
    .if P06_STAGE_CONTROL
    .if P06_STAGE_LOCK
    acq #P06_STALL_LOCK, r4
    .else
    mov r7, SS
    .endif
    gap 8
    .endif
    .if P06_STAGE_SS
    st r7, [p7, #32]
    .endif
    .elseif P06_STREAM
    .if !P06_STALL
    // Drain the same payload outside the timed control window.
    mov r7, SS
    gap 8
    .endif
    st r7, [p7, #32]
    .endif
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
    .if P06_TLAST
    p06_mutate_test_begin:
    gap 8
    movxm r9, #P06_PAYLOAD
    .if P06_TLAST_VALUE
    mov.tlast ms, r9
    .else
    mov ms, r9
    .endif
    .else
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
    .if P06_STREAM || P06_STAGE_SS
    movxm r9, #P06_PAYLOAD
    mov ms, r9
    .endif
    .endif
    p06_mutate_body_end:
    ret lr
    gap 5
.size p06_observer_mutate, .-p06_observer_mutate

.p2align 4
.globl p06_observe
.type p06_observe,@function
p06_observe:
    // p0 and p1 are the linked shared and output buffer arguments.
    mov p5, p0
    mov p4, p1
p06_read_delay_begin:
    gap 256
p06_read_delay_end:
    nop
p06_observer_memory_begin:
    // Sample progress and completion together at the start of the snapshot.
    .irp offset, 160, 128, 32, 0, 64, 96, 192, 224
    vlda wl1, [p5, #\offset]
    gap 8
    vst wl1, [p4, #\offset]
    .endr
p06_observer_memory_end:
    gap 8
    ret lr
    gap 5
.size p06_observe, .-p06_observe
