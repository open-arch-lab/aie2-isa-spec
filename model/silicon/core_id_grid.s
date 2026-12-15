        .text

.macro gap count
        .rept   \count
        nop
        .endr
.endm

        .p2align 4
        .global p10b_write_core_id
        .type   p10b_write_core_id, @function

p10b_write_core_id:
        mov     r8, CORE_ID
        gap     12
        st      r8, [p0, #0]
        movxm   r9, #0xC0100002
        gap     8
        st      r9, [p0, #4]
        ret     lr
        gap     5
        .size   p10b_write_core_id, .-p10b_write_core_id
