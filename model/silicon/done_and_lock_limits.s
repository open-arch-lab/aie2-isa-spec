.text

.macro gap count
    .rept \count
        nop
    .endr
.endm

.macro lock_snapshot offset0, offset1, offset2
    // The observer owns lock 14. Read the value and sticky status bitmaps.
    lda.tm r5, [p2]
    lda.tm r6, [p3]
    lda.tm r7, [p4]
    gap 8
    st r5, [p1, #\offset0]
    st r6, [p1, #\offset1]
    st r7, [p1, #\offset2]
.endm

.macro data_word source_offset, output_offset
    lda r5, [p0, #\source_offset]
    gap 8
    st r5, [p1, #\output_offset]
.endm

.p2align 4
.globl done_lock_probe
.type done_lock_probe,@function
done_lock_probe:
    // p0 points to this core's local buffer. Lock 63 is the observer gate.
    movxm r13, #0x13579bdf
    mov r14, #1
    gap 8
    st r13, [p0, #0]
    gap 8
    rel #63, r14
    gap 64

    .if PROBE_KIND < 2
        movxm r1, #0x11220001
        movxm r2, #0x11220002
        movxm r3, #0x11220003
        movxm r4, #0x11220004
        movxm r5, #0x11220005
        movxm r6, #0x11220006
        movxm r7, #0x11220007
        movxm r8, #0x11220008
        movxm r9, #0x11220009
        movxm r10, #0x1122000a
        movxm r11, #0x1122000b
        movxm r12, #0x1122000c
        .if P04_MULTIPLY
            mov r10, #3
            mov r11, #5
        .endif
        gap 8
done_lock_begin:
        .if P04_PACKET
            .if PROBE_KIND == 1
                done
            .else
                nop
            .endif
            .rept P04_PACKET-1
                nop
            .endr
            .if P04_MULTIPLY
                mul r9, r10, r11
            .else
                add r9, r10, r11
            .endif
            .rept P04_STORE_PACKET-P04_PACKET-1
                nop
            .endr
            st r9, [p0, #4]
            .rept 4-P04_STORE_PACKET
                nop
            .endr
        .else
            .if PROBE_KIND == 1
                done
            .else
                nop
            .endif
            st r1, [p0, #4]
            st r2, [p0, #8]
            st r3, [p0, #12]
            st r4, [p0, #16]
            st r5, [p0, #20]
            st r6, [p0, #24]
            st r7, [p0, #28]
            st r8, [p0, #32]
            st r9, [p0, #36]
            st r10, [p0, #40]
            st r11, [p0, #44]
            st r12, [p0, #48]
        .endif
done_lock_end:
    .else
        // 0xb40f8 is the local tile's core timer low register via lda.tm.
        movxm p2, #-0x4bf08
        movxm r4, #LOCK_OPERAND_VALUE
        gap 8
done_lock_begin:
        lda.tm r10, [p2]
        gap 8
        st r10, [p0, #52]
        gap 8
        // Lock 46 is lock 14 in the north tile, local to the observer.
        .if PROBE_KIND == 2
            acq #46, r4
        .else
            rel #46, r4
        .endif
        gap 32
        lda.tm r11, [p2]
        gap 8
        st r11, [p0, #56]
        st r13, [p0, #60]
done_lock_end:
    .endif
    gap 32
    ret lr
    gap 5
.size done_lock_probe, .-done_lock_probe

.p2align 4
.globl done_lock_observe
.type done_lock_observe,@function
done_lock_observe:
    // p0 points south to the probe buffer. p1 points to the output FIFO.
    movxm p2, #-0x60f20  // 0x9f0e0: LOCK14_VALUE
    movxm p3, #-0x60ee0  // 0x9f120: LOCKS_OVERFLOW
    movxm p4, #-0x60ed8  // 0x9f128: LOCKS_UNDERFLOW
    mov r4, #-1
    gap 8
    acq #15, r4
    lock_snapshot 0, 4, 8
    gap 256
    lock_snapshot 12, 16, 20
    data_word 0, 24
    data_word 4, 28
    data_word 8, 32
    data_word 12, 36
    data_word 16, 40
    data_word 20, 44
    data_word 24, 48
    data_word 28, 52
    data_word 32, 56
    data_word 36, 60
    data_word 40, 64
    data_word 44, 68
    data_word 48, 72
    data_word 52, 76
    data_word 56, 80
    data_word 60, 84
    .if WAKE_CONTROL
        mov r4, #1
        gap 8
        rel #62, r4
    .endif
    gap 256
    lock_snapshot 88, 92, 96
    padda [p1], #120
    padda [p1], #32
    data_word 0, 0
    data_word 4, 4
    data_word 8, 8
    data_word 12, 12
    data_word 16, 16
    data_word 20, 20
    data_word 24, 24
    data_word 28, 28
    data_word 32, 32
    data_word 36, 36
    data_word 40, 40
    data_word 44, 44
    data_word 48, 48
    data_word 52, 52
    data_word 56, 56
    data_word 60, 60
    gap 8
    ret lr
    gap 5
.size done_lock_observe, .-done_lock_observe
