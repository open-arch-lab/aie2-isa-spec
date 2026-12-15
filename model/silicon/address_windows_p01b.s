.text

// P-01b address-window extension. Shared words 0..13 retain the original
// ready/status/completion protocol. Test payload is written at word 16 onward.
.macro gap count
    .rept \count
        nop
    .endr
.endm

.macro read_tm reg, address, outoff
    movxm p7, #\address
    gap 8
    lda.tm \reg, [p7]
    gap 8
    st \reg, [p0, #\outoff]
.endm

.macro save_result_done
    movxm r13, #0xb10b0001
    gap 8
    st r13, [p0, #28]
    gap 8
.endm

.macro save_end
    read_tm r4, 0xb2004, 32
    read_tm r5, 0xb4200, 36
    read_tm r6, 0xb4204, 40
    read_tm r7, 0xb4208, 44
    read_tm r8, 0xb420c, 48
    movxm r13, #0xb10b0002
    gap 8
    st r13, [p0, #52]
    gap 8
.endm

.macro save_module_word address, outoff
    movxm p2, #\address
    gap 8
    lda r10, [p2, #0]
    gap 8
    st r10, [p0, #\outoff]
    gap 8
.endm

.macro save_module_vector address, outoff, width
    movxm p2, #\address
    gap 8
    mov p3, p0
        .if \outoff == 128
            padda [p3], #120
            padda [p3], #8
        .elseif \outoff == 160
            padda [p3], #120
            padda [p3], #40
        .else
            padda [p3], #\outoff
        .endif
    gap 8
    .if \width == 256
        vlda wl1, [p2, #0]
        gap 8
        vst wl1, [p3, #0]
    .elseif \width == 128
        vlda.128 wl1, [p2]
        gap 8
        vst.128 wl1, [p3, #0]
    .else
        lda q1, [p2, #0]
        gap 8
        st q1, [p3, #0]
    .endif
    gap 8
.endm

.p2align 4
.globl address_probe_p01b
.type address_probe_p01b,@function
address_probe_p01b:
    movxm r13, #0x13579bdf
    mov r14, #1
    gap 8
    st r13, [p0, #0]
    gap 8
    read_tm r4, 0xb2004, 4
    read_tm r5, 0xb4200, 8
    read_tm r6, 0xb4204, 12
    read_tm r7, 0xb4208, 16
    read_tm r8, 0xb420c, 20
    rel #63, r14
    gap 64
address_p01b_begin:
    .if PROBE_KIND == 10
        movxm p1, #TEST_ADDR
        movxm p2, #PARTNER_ADDR
        gap 8
        .if WIDTH_KIND == 8
            lda.u8 r10, [p1, #0]
            gap 8
            st r10, [p0, #64]
            gap 8
            lda.u8 r11, [p2, #0]
        .elseif WIDTH_KIND == 16
            lda.u16 r10, [p1, #0]
            gap 8
            st r10, [p0, #64]
            gap 8
            lda.u16 r11, [p2, #0]
        .else
            lda r10, [p1, #0]
            gap 8
            st r10, [p0, #64]
            gap 8
            lda r11, [p2, #0]
        .endif
        gap 8
        st r11, [p0, #68]
        gap 8
    .elseif PROBE_KIND == 11
        movxm p1, #TEST_ADDR
        movxm p2, #PARTNER_ADDR
        mov p3, p0
        padda [p3], #64
        gap 8
        lda q0, [p1, #0]
        gap 8
        st q0, [p3, #0]
        gap 8
        padda [p3], #16
        gap 8
        lda q1, [p2, #0]
        gap 8
        st q1, [p3, #0]
        gap 8
    .elseif PROBE_KIND == 12
        movxm p1, #TEST_ADDR
        movxm p2, #PARTNER_ADDR
        mov p3, p0
        padda [p3], #64
        gap 8
        vlda.128 wl0, [p1]
        gap 8
        vst.128 wl0, [p3, #0]
        gap 8
        padda [p3], #16
        gap 8
        vlda.128 wl1, [p2]
        gap 8
        vst.128 wl1, [p3, #0]
        gap 8
    .elseif PROBE_KIND == 13
        movxm p1, #TEST_ADDR
        movxm p2, #PARTNER_ADDR
        mov p3, p0
        padda [p3], #64
        gap 8
        vlda wl0, [p1, #0]
        gap 8
        vst wl0, [p3, #0]
        gap 8
        padda [p3], #32
        gap 8
        vlda wl1, [p2, #0]
        gap 8
        vst wl1, [p3, #0]
        gap 8
    .elseif PROBE_KIND == 21
        movxm dj0, #0
        movxm p1, #TEST_ADDR
        movxm p2, #PARTNER_ADDR
        mov p3, p0
        padda [p3], #64
        gap 8
        vldb.128 wl0, [p1, dj0]
        gap 8
        vst.128 wl0, [p3, #0]
        gap 8
        padda [p3], #16
        gap 8
        vldb.128 wl1, [p2, dj0]
        gap 8
        vst.128 wl1, [p3, #0]
        gap 8
    .elseif PROBE_KIND == 22
        movxm p1, #TEST_ADDR
        movxm p2, #PARTNER_ADDR
        mov p3, p0
        padda [p3], #64
        gap 8
        vldb wl0, [p1, #0]
        gap 8
        vst wl0, [p3, #0]
        gap 8
        padda [p3], #32
        gap 8
        vldb wl1, [p2, #0]
        gap 8
        vst wl1, [p3, #0]
        gap 8
    .elseif PROBE_KIND == 23
        mov p4, p0
        padda [p4], #120
        padda [p4], #120
        padda [p4], #16
        gap 8
        vlda wl2, [p4, #0]
        gap 8
        vldb.4x64.lo wl0, wl2
        gap 8
        mov p3, p0
        padda [p3], #64
        gap 8
        vst wl0, [p3, #0]
        gap 8
        padda [p4], #32
        gap 8
        vlda wl2, [p4, #0]
        gap 8
        vldb.4x64.lo wl1, wl2
        gap 8
        padda [p3], #32
        gap 8
        vst wl1, [p3, #0]
        gap 8
    .elseif PROBE_KIND == 14
        movxm p1, #TEST_ADDR
        movxm r11, #WRITE_VALUE
        gap 8
        .if WIDTH_KIND == 8
            st.s8 r11, [p1, #0]
        .elseif WIDTH_KIND == 16
            st.s16 r11, [p1, #0]
        .else
            st r11, [p1, #0]
        .endif
        gap 16
        save_module_word HIGH_SOUTH, 64
        save_module_word HIGH_WEST, 68
        save_module_word HIGH_NORTH, 72
        save_module_word HIGH_LOCAL, 76
    .elseif PROBE_KIND == 15
        mov p4, p0
        padda [p4], #120
        padda [p4], #120
        padda [p4], #16
        gap 8
        lda q0, [p4, #0]
        gap 8
        movxm p1, #TEST_ADDR
        gap 8
        st q0, [p1, #0]
        gap 16
        save_module_vector HIGH_SOUTH, 64, 128
        save_module_vector HIGH_WEST, 80, 128
        save_module_vector HIGH_NORTH, 96, 128
        save_module_vector HIGH_LOCAL, 112, 128
    .elseif PROBE_KIND == 16
        mov p4, p0
        padda [p4], #120
        padda [p4], #120
        padda [p4], #16
        gap 8
        vlda.128 wl0, [p4]
        gap 8
        movxm p1, #TEST_ADDR
        gap 8
        vst.128 wl0, [p1, #0]
        gap 16
        save_module_vector HIGH_SOUTH, 64, 128
        save_module_vector HIGH_WEST, 80, 128
        save_module_vector HIGH_NORTH, 96, 128
        save_module_vector HIGH_LOCAL, 112, 128
    .elseif PROBE_KIND == 17
        mov p4, p0
        padda [p4], #120
        padda [p4], #120
        padda [p4], #16
        gap 8
        vlda wl0, [p4, #0]
        gap 8
        movxm p1, #TEST_ADDR
        gap 8
        vst wl0, [p1, #0]
        gap 16
        save_module_vector HIGH_SOUTH, 64, 256
        save_module_vector HIGH_WEST, 96, 256
        save_module_vector HIGH_NORTH, 128, 256
        save_module_vector HIGH_LOCAL, 160, 256
    .elseif PROBE_KIND == 18
        movxm p1, #TEST_ADDR
        gap 8
        lda r10, [p1, #0]
        gap 8
        st r10, [p0, #64]
        gap 8
    .elseif PROBE_KIND == 19
        movxm p1, #TEST_ADDR
        gap 8
        vlda wl0, [p1, #0]
        gap 8
        mov p3, p0
        padda [p3], #64
        gap 8
        vst wl0, [p3, #0]
        gap 8
    .elseif PROBE_KIND == 20
        movxm p1, #TEST_ADDR
        movxm r11, #WRITE_VALUE
        gap 8
        st r11, [p1, #0]
        gap 8
    .endif
    save_result_done
address_p01b_end:
    save_end
    gap 32
    ret lr
    gap 5
.size address_probe_p01b, .-address_probe_p01b

.p2align 4
.globl address_observe_p01b
.type address_observe_p01b,@function
address_observe_p01b:
    mov p4, p0
    mov p5, p1
    mov r4, #-1
    gap 8
    acq #OBSERVER_LOCK, r4
    gap 512
COPY32
    padda [p0], #120
    padda [p0], #8
    padda [p1], #120
    padda [p1], #8
COPY32
    gap 3000
    mov p0, p4
    mov p1, p5
    padda [p1], #120
    padda [p1], #120
    padda [p1], #16
COPY32
    padda [p0], #120
    padda [p0], #8
    padda [p1], #120
    padda [p1], #8
COPY32
    gap 8
    ret lr
    gap 5
.size address_observe_p01b, .-address_observe_p01b
