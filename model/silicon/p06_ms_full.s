.macro gap count
    .rept \count
        nop
    .endr
.endm

.macro P06_SAVE_CSR
    padda [sp], #64
    gap 8
    st r16, [sp, #-64]
    st r17, [sp, #-60]
    st r18, [sp, #-56]
    st r19, [sp, #-52]
    st r20, [sp, #-48]
    st r21, [sp, #-44]
    st r22, [sp, #-40]
    st r23, [sp, #-36]
    st p6, [sp, #-32]
    st p7, [sp, #-28]
.endm

.macro P06_RESTORE_CSR
    lda r16, [sp, #-64]
    lda r17, [sp, #-60]
    lda r18, [sp, #-56]
    lda r19, [sp, #-52]
    lda r20, [sp, #-48]
    lda r21, [sp, #-44]
    lda r22, [sp, #-40]
    lda r23, [sp, #-36]
    lda p6, [sp, #-32]
    lda p7, [sp, #-28]
    gap 8
    padda [sp], #-64
.endm

.p2align 4
.globl p06_probe
.type p06_probe,@function
p06_probe:
    P06_SAVE_CSR
P06_STATE_INIT
    mov p5, p0
    mov p6, p0
    padda [p6], #128
    mov p7, p0
    padda [p7], #160
    mov r4, #-1
    mov r8, #0
    mov r0, #0
    mov r1, #0
    mov r3, #1
    mov r17, #0
probe_body_begin:
    movxm r9, #0xf1000000
    .if P06_VECTOR
    vlda wl0, [p5, #96]
    gap 12
    .else
    movxm r6, #0xa5a55a5a
    .endif
    movxm r13, #0x5a170001
    movxm r14, #0x5a170002
    movxm r15, #0x5a170003
    movxm r2, #P06_END_MARKER
    acq #P06_GATE_LOCK, r4
    nop
    st r13, [p7, #16]
    gap 8
    mov r5, srMS0
    gap 8
    st r5, [p7, #36]
    mov p2, #-0x4bf08
    lda.tm r20, [p2]
    gap 8
    st r20, [p7, #84]
    mov r10, #0
    mov r11, #64
    mov r16, #0
.p2align 4
.Lfill:
    mov.nb ms, r9
    add r11, r11, #-1
    gap 8
    mov r12, srMS0
    gap 8
    eq r18, r17, r0
    jz r18, #.Lfirst_status_saved
    gap 5
    st r12, [p7, #64]
    mov r17, #1
.Lfirst_status_saved:
    and r18, r12, r3
    jz r18, #.Lfailed_first
    gap 5
    add r10, r10, #1
    add r9, r9, #1
    jz r11, #.Lfill_done
    gap 5
    j #.Lfill
    gap 5
.p2align 4
.Lfailed_first:
    eq r18, r1, r0
    jz r18, #.Lfirst_failure_saved
    gap 5
    st r12, [p7, #68]
    mov r1, #1
.Lfirst_failure_saved:
    jz r11, #.Lfill_done
    gap 5
    gap 32
    mov.nb ms, r9
    add r11, r11, #-1
    gap 8
    mov r12, srMS0
    gap 8
    and r18, r12, r3
    jz r18, #.Lconfirmed_full
    gap 5
    add r10, r10, #1
    add r9, r9, #1
    jz r11, #.Lfill_done
    gap 5
    j #.Lfill
    gap 5
.p2align 4
.Lfill_done:
    st r10, [p7, #40]
    st r16, [p7, #60]
    j #.Lfill_release
    gap 5
.Lconfirmed_full:
    st r12, [p7, #72]
    mov r16, #1
    st r10, [p7, #40]
    st r16, [p7, #60]
.Lfill_release:
    lda.tm r21, [p2]
    gap 8
    sub r22, r21, r20
    st r21, [p7, #88]
    st r22, [p7, #92]
    movxm r23, #0x5a170004
    st r23, [p7, #32]
    mov p2, #-0x4bf08
    lda.tm r10, [p2]
    gap 8
    .if P06_STALL
    jz r16, #.Ltest_fallback
    gap 5
    .endif
test_begin:
    .if P06_MODE == 0
    .if P06_VECTOR
    vlda wl0, [p5, #32]
    .else
    lda r6, [p5, #32]
    .endif
    .if P06_STALL
    mov ms, r2
    .else
    nop
    .endif
    gap P06_DISTANCE-2
    .else
    .if P06_STALL
    mov ms, r2
    .else
    nop
    .endif
    .if P06_J > 1
    gap P06_J-1
    .endif
    .if P06_VECTOR
    vlda wl0, [p5, #32]
    .else
    lda r6, [p5, #32]
    .endif
    .if P06_MODE == 1
    gap 7
    .else
    gap P06_DISTANCE-1
    .endif
    .endif
    .if P06_VECTOR
    vst wl0, [p6, #0]
    .else
    st r6, [p6, #0]
    .endif
test_end:
    .if P06_STALL
    j #.Ltest_after
    gap 5
.Ltest_fallback:
    .if P06_MODE == 0
    .if P06_VECTOR
    vlda wl0, [p5, #32]
    .else
    lda r6, [p5, #32]
    .endif
    nop
    gap P06_DISTANCE-2
    .else
    nop
    .if P06_J > 1
    gap P06_J-1
    .endif
    .if P06_VECTOR
    vlda wl0, [p5, #32]
    .else
    lda r6, [p5, #32]
    .endif
    .if P06_MODE == 1
    gap 7
    .else
    gap P06_DISTANCE-1
    .endif
    .endif
    .if P06_VECTOR
    vst wl0, [p6, #0]
    .else
    st r6, [p6, #0]
    .endif
.Ltest_after:
    .endif
    st r15, [p7, #24]
    lda.tm r11, [p2]
    gap 8
    sub r12, r11, r10
    st r10, [p7, #4]
    st r11, [p7, #8]
    st r12, [p7, #12]
    .if P06_STALL
    jnz r16, #.Lmarker_done
    gap 5
    mov ms, r2
    gap 8
.Lmarker_done:
    .else
    mov ms, r2
    gap 8
    .endif
    movxm r8, #0x5a172e0f
    st r8, [p7, #0]
probe_body_end:
p06_probe_end:
    P06_RESTORE_CSR
    gap 16
    ret lr
    gap 5
.size p06_probe, .-p06_probe

.p2align 4
.globl p06_observer_syncpoint
.type p06_observer_syncpoint,@function
p06_observer_syncpoint:
    nop
    ret lr
    gap 5
.size p06_observer_syncpoint, .-p06_observer_syncpoint

.p2align 4
.globl p06_observer_preflight
.type p06_observer_preflight,@function
p06_observer_preflight:
    movxm p0, #0x44000
    mov r4, #-1
    mov.nb r9, SS
    gap 8
    mov r5, srSS0
    gap 8
    padda [p0], #188
    st r5, [p0, #0]
    ret lr
    gap 5
.size p06_observer_preflight, .-p06_observer_preflight

.p2align 4
.globl p06_observer_delay
.type p06_observer_delay,@function
p06_observer_delay:
    nop
p06_delay_begin:
    // 8192 iterations of two one-cycle packets exceed the 10,240-cycle bound.
    movxm r12, #8192
.Lp06_delay:
    add r12, r12, #-1
    jnz r12, #.Lp06_delay
    gap 5
p06_delay_end:
    ret lr
    gap 5
.size p06_observer_delay, .-p06_observer_delay

.p2align 4
.globl p06_observer_mutate
.type p06_observer_mutate,@function
p06_observer_mutate:
    movxm p0, #0x44000
    nop
    .if P06_VECTOR
    mov p5, p0
    vlda wl1, [p5, #64]
    gap 12
    vst wl1, [p5, #32]
    .else
    lda r8, [p0, #64]
    gap 8
    st r8, [p0, #32]
    .endif
    gap 8
    ret lr
    gap 5
.size p06_observer_mutate, .-p06_observer_mutate

.p2align 4
.globl p06_observe
.type p06_observe,@function
p06_observe:
    mov p5, p0
    mov r4, #-1
p06_drain_begin:
    movxm r10, #0xf1000000
    mov r11, #0
    mov r0, #0
    mov r1, #1
    mov r15, #0
    mov r13, #-1
    mov r14, #-1
    mov r6, #0
    movxm r12, #1024
    mov r3, #2
    movxm r2, #P06_END_MARKER
.p2align 4
.Ldrain:
    mov.nb r7, SS
    gap 8
    mov r8, srSS0
    gap 8
    and r8, r8, r3
    jz r8, #.Ldrain_next
    gap 5
    add r11, r11, #1
    eq r0, r7, r2
    jnz r0, #.Ldrain_terminator
    gap 5
    eq r0, r11, r1
    jnz r0, #.Lset_first
    gap 5
    j #.Lnot_first
    gap 5
.Lset_first:
    mov r13, r7
.Lnot_first:
    mov r14, r7
    eq r0, r7, r10
    jnz r0, #.Lsequence_ok
    gap 5
    add r15, r15, #1
.Lsequence_ok:
    add r10, r10, #1
    j #.Ldrain_next
    gap 5
.Ldrain_terminator:
    mov r6, #1
    j #.Ldrain_done
    gap 5
.Ldrain_next:
    add r12, r12, #-1
    jnz r12, #.Ldrain
    gap 5
.Ldrain_done:
    mov p0, p5
    padda [p0], #204
    st r11, [p0, #0]
    st r13, [p0, #4]
    st r14, [p0, #8]
    st r6, [p0, #12]
    padda [p0], #32
    st r15, [p0, #0]
    padda [p0], #4
    st r7, [p0, #0]
p06_drain_end:
    .irp offset, 160, 128, 32, 0, 64, 96, 192, 224
    vlda wl1, [p5, #\offset]
    gap 8
    vst wl1, [p1, #\offset]
    .endr
    gap 8
    ret lr
    gap 5
.size p06_observe, .-p06_observe
