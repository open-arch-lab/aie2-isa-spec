.macro gap count
    .rept \count
        nop
    .endr
.endm

.macro P06_SAVE_P6
    padda [sp], #32
    gap 8
    st p6, [sp, #-32]
.endm

.macro P06_RESTORE_P6
    lda p6, [sp, #-32]
    gap 8
    padda [sp], #-32
.endm

.if P06_VARIANT >= 2
.p2align 4
.globl p06_ms_ladder_target
.type p06_ms_ladder_target,@function
p06_ms_ladder_target:
    P06_SAVE_P6
P06_STATE_INIT
    mov p5, p0
    mov p6, p0
    padda [p6], #128
    mov p3, p0
    padda [p3], #160
probe_body_begin:
    mov r4, #-1
    mov r0, #0
    mov r1, #1
    mov r3, #1
    movxm r8, #0xc1000000
    movxm r9, #0xf1000000
    movxm r2, #P06_END_MARKER
    mov p2, #-0x4bf08
    acq #0x3f, r4
    gap 8
    .if P06_VARIANT >= 5
    lda.tm r13, [p2]
    gap 8
    st r13, [p3, #84]
    .endif
    mov r10, #0
    .if P06_VARIANT >= 3
    .if P06_VARIANT == 3
    mov ms, r8
    mov r10, #1
    .else
    mov r11, #64
    .p2align 4
.Lladder_fill:
    mov.nb ms, r9
    add r11, r11, #-1
    gap 8
    mov r12, srMS0
    gap 8
    and r5, r12, r3
    jz r5, #.Lladder_fill_next
    gap 5
    add r10, r10, #1
    add r9, r9, #1
.Lladder_fill_next:
    jz r11, #.Lladder_fill_done
    gap 5
    j #.Lladder_fill
    gap 5
.Lladder_fill_done:
    .endif
    .endif
    st r10, [p3, #40]
    .if P06_VARIANT >= 5
    lda.tm r14, [p2]
    gap 8
    sub r15, r14, r13
    st r14, [p3, #88]
    st r15, [p3, #92]
    .endif
    .if P06_VARIANT >= 5
    p06_ladder_test_begin:
    lda r6, [p5, #32]
    nop
    gap 4
    st r6, [p6, #0]
    p06_ladder_test_end:
    .endif
    .if P06_VARIANT >= 6
    gap 8
    mov ms, r2
    .endif
    movxm r15, #P06_TARGET_MARKER
    st r15, [p3, #36]
probe_body_end:
    P06_RESTORE_P6
    ret lr
    gap 5
.size p06_ms_ladder_target, .-p06_ms_ladder_target
.endif

.p2align 4
.globl p06_ms_ladder_preflight
.type p06_ms_ladder_preflight,@function
p06_ms_ladder_preflight:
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
.size p06_ms_ladder_preflight, .-p06_ms_ladder_preflight

.p2align 4
.globl p06_ms_ladder_delay
.type p06_ms_ladder_delay,@function
p06_ms_ladder_delay:
    movxm r12, #8192
.Lladder_delay:
    add r12, r12, #-1
    jnz r12, #.Lladder_delay
    gap 5
    ret lr
    gap 5
.size p06_ms_ladder_delay, .-p06_ms_ladder_delay

.p2align 4
.globl p06_ms_ladder_mutate
.type p06_ms_ladder_mutate,@function
p06_ms_ladder_mutate:
    movxm p0, #0x44000
    nop
    lda r8, [p0, #64]
    gap 8
    st r8, [p0, #32]
    gap 8
    ret lr
    gap 5
.size p06_ms_ladder_mutate, .-p06_ms_ladder_mutate

.p2align 4
.globl p06_ms_ladder_observe
.type p06_ms_ladder_observe,@function
p06_ms_ladder_observe:
    mov p5, p0
    mov r4, #-1
    mov r0, #0
    mov r1, #1
    mov r3, #2
    movxm r10, #0xf1000000
    mov r11, #0
    mov r13, #-1
    mov r14, #-1
    mov r15, #0
    movxm r12, #1024
    movxm r2, #P06_END_MARKER
.p2align 4
.Lladder_drain:
    mov.nb r7, SS
    gap 8
    mov r8, srSS0
    gap 8
    and r8, r8, r3
    jz r8, #.Lladder_drain_next
    gap 5
    add r11, r11, #1
    .if P06_VARIANT >= 6
    eq r9, r7, r2
    jnz r9, #.Lladder_terminator
    gap 5
    .endif
    eq r9, r11, r1
    jnz r9, #.Lladder_first
    gap 5
    j #.Lladder_not_first
    gap 5
.Lladder_first:
    mov r13, r7
.Lladder_not_first:
    mov r14, r7
    .if P06_VARIANT >= 4
    eq r9, r7, r10
    jnz r9, #.Lladder_seq_ok
    gap 5
    add r15, r15, #1
.Lladder_seq_ok:
    add r10, r10, #1
    .endif
.Lladder_drain_next:
    add r12, r12, #-1
    jnz r12, #.Lladder_drain
    gap 5
    j #.Lladder_drain_done
    gap 5
.if P06_VARIANT >= 6
.Lladder_terminator:
    mov r6, #1
    j #.Lladder_drain_done
    gap 5
.endif
.Lladder_drain_done:
    mov p0, p5
    padda [p0], #188
    st r5, [p0, #0]
    padda [p0], #4
    movxm r9, #P06_OBSERVER_MARKER
    st r9, [p0, #0]
    mov p0, p5
    movxm r9, #P06_COMPLETION_MARKER
    st r9, [p0, #0]
    mov p0, p5
    padda [p0], #204
    st r11, [p0, #0]
    st r13, [p0, #4]
    st r14, [p0, #8]
    st r6, [p0, #12]
    st r15, [p0, #16]
    .if P06_VARIANT >= 6
    mov p0, p5
    padda [p0], #240
    st r7, [p0, #0]
    .endif
    mov p0, p5
    padda [p0], #176
    movxm r9, #P06_BREADCRUMB_0
    st r9, [p0, #0]
    movxm r9, #P06_BREADCRUMB_1
    st r9, [p0, #4]
    movxm r9, #P06_BREADCRUMB_2
    st r9, [p0, #8]
    mov p0, p5
    .irp offset, 160, 128, 32, 0, 64, 96, 192, 224
    vlda wl1, [p0, #\offset]
    gap 8
    vst wl1, [p1, #\offset]
    .endr
    gap 8
    ret lr
    gap 5
.size p06_ms_ladder_observe, .-p06_ms_ladder_observe
