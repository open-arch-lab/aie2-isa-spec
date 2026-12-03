.text
.p2align 4
.globl aie2_cascade_halves
.type aie2_cascade_halves,@function
aie2_cascade_halves:
    mov r4, #0
    paddb [p0], #352
    .rept 8
    nop
    .endr
    st r4, [p0, #-8]
    st r4, [p0, #-4]
    mov crSCDEn, #0
    .rept 8
    nop
    .endr
    vmov x2, SCD
    .rept 8
    nop
    .endr
    mov crSCDEn, #1
    .rept 8
    nop
    .endr
    .macro store_cascade_half variant
    vmov.\variant cm0, SCD
    .rept 8
    nop
    .endr
    vmov x0, bml0
    vmov x1, bmh0
    .rept 8
    nop
    .endr
    vst wl0, [p0], #32
    vst wh0, [p0], #32
    vst wl1, [p0], #32
    vst wh1, [p0], #32
    .endm
    store_cascade_half hi
    store_cascade_half lo
    vst wl2, [p0, #32]
    vst wh2, [p0, #64]
    ret lr
    .rept 5
    nop
    .endr
.size aie2_cascade_halves, .-aie2_cascade_halves

.p2align 4
.globl aie2_cascade_stream_first
.type aie2_cascade_stream_first,@function
aie2_cascade_stream_first:
    lda r4, [p0, #0]
    .rept 8
    nop
    .endr
    mov.nb ms, r4
    .rept 8
    nop
    .endr
    mov r5, srMS0
    .rept 8
    nop
    .endr
    mov ms, r5
    ret lr
    .rept 5
    nop
    .endr
.size aie2_cascade_stream_first, .-aie2_cascade_stream_first

.p2align 4
.globl aie2_cascade_pressure_put
.type aie2_cascade_pressure_put,@function
aie2_cascade_pressure_put:
    mov r4, SS
    vlda wl0, [p0, #0]
    vldb wh0, [p0, #32]
    vlda wl1, [p0, #64]
    vldb wh1, [p0, #96]
    movxm r6, #0x11223344
    movxm r8, #128
    mov r12, #0
    mov r13, #0
    .rept 8
    nop
    .endr
    mov ms, r6
    .macro issue_with_counter source
    mov r25:r24, cntr
    vmov MCD, \source
    mov r27:r26, cntr
    .rept 4
    nop
    .endr
    sub r7, r26, r24
    ltu r9, r8, r7
    ashl r9, r9, r13
    or r12, r12, r9
    add r13, r13, #1
    .endm
    .rept 4
    issue_with_counter x0
    issue_with_counter x1
    .endr
    mov ms, r12
    mov r4, SS
    mov r12, #0
    mov r13, #32
    movxm r7, #0x21000000
    .rept 8
    nop
    .endr
    .p2align 4
.Lstream_flood:
    mov.nb.tlast ms, r7
    .rept 8
    nop
    .endr
    mov r9, srMS0
    .rept 8
    nop
    .endr
    add r12, r12, r9
    add r7, r7, #1
    add r13, r13, #-1
    jnz r13, #.Lstream_flood
    .rept 5
    nop
    .endr
    mov ms, r6
    mov ms, r12
    ret lr
    .rept 5
    nop
    .endr
.size aie2_cascade_pressure_put, .-aie2_cascade_pressure_put

.p2align 4
.globl aie2_cascade_pressure_get
.type aie2_cascade_pressure_get,@function
aie2_cascade_pressure_get:
    mov r4, #1
    mov ms, r4
    mov r6, SS
    paddb [p0], #704
    .rept 320
    nop
    .endr
    .rept 8
    vmov x0, SCD
    .rept 8
    nop
    .endr
    vst wl0, [p0], #32
    vst wh0, [p0], #32
    .endr
    mov r7, SS
    mov r8, #0
    .rept 8
    nop
    .endr
    st r6, [p0], #4
    st r7, [p0], #4
    .rept 6
    st r8, [p0], #4
    .endr
    mov ms, r4
    .rept 1300
    nop
    .endr
    movxm r10, #0x11223344
    mov r13, #0
    .rept 8
    nop
    .endr
    .p2align 4
.Lstream_drain:
    mov r7, SS
    .rept 8
    nop
    .endr
    eq r9, r7, r10
    jnz r9, #.Lstream_done
    .rept 5
    nop
    .endr
    mov r8, srSS0
    add r13, r13, #2
    .rept 8
    nop
    .endr
    st r7, [p0], #4
    st r8, [p0], #4
    j #.Lstream_drain
    .rept 5
    nop
    .endr
    .p2align 4
.Lstream_done:
    mov r7, SS
    movxm r14, #64
    mov r8, #0
    .rept 8
    nop
    .endr
    sub r14, r14, r13
    jz r14, #.Lstream_count
    .rept 5
    nop
    .endr
    .p2align 4
.Lstream_pad:
    st r8, [p0], #4
    add r14, r14, #-1
    jnz r14, #.Lstream_pad
    .rept 5
    nop
    .endr
.p2align 4
.Lstream_count:
    st r7, [p0], #4
    .rept 7
    st r8, [p0], #4
    .endr
    ret lr
    .rept 5
    nop
    .endr
.size aie2_cascade_pressure_get, .-aie2_cascade_pressure_get
