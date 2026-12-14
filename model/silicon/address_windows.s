.text

// 内存窗口探针：被测核在本地缓冲区写入结果，相邻观察核分早、晚两次拷贝到输出缓冲区。
// 输出布局（字）：0 就绪标记，1-5 访问前 CORE_STATUS 与 4 个事件状态字，
// 6 结果，7 结果完成标记，8-12 访问后状态，13 结束标记，16-31 附加数据。
// PROBE_KIND: 0 高窗口基线，1 低窗口读，2 低窗口写，3 post-increment 跨界。

.macro gap count
    .rept \count
        nop
    .endr
.endm

.macro read_tm reg, address, outoff
    // lda.tm 的地址为 0x80000 加核心模块寄存器偏移。
    movxm p2, #\address
    gap 8
    lda.tm \reg, [p2]
    gap 8
    st \reg, [p0, #\outoff]
.endm



.macro read_word address, outoff
    movxm p1, #\address
    gap 8
    lda r10, [p1, #0]
    gap 8
    st r10, [p0, #\outoff]
    gap 8
.endm

.p2align 4
.globl address_probe
.type address_probe,@function
address_probe:
    // p0 指向本核的结果缓冲区。本地锁 15 是观察核的启动门。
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
address_begin:
    .if PROBE_KIND == 0

        read_word 0x40000, 64
        read_word 0x41000, 68
        read_word 0x47ffc, 72
        read_word 0x4fffc, 76
        read_word 0x50000, 80
        read_word 0x51000, 84
        read_word 0x57ffc, 88
        read_word 0x5fffc, 92
        read_word 0x60000, 96
        read_word 0x61000, 100
        read_word 0x67ffc, 104
        read_word 0x6fffc, 108
        read_word 0x70000, 112
        read_word 0x71000, 116
        read_word 0x77ffc, 120
        read_word 0x7fffc, 124
    .elseif PROBE_KIND == 1
        movxm p1, #TEST_ADDR
        gap 8
        lda r10, [p1, #0]
        gap 8
        st r10, [p0, #24]
        gap 8
        movxm r11, #0xb10b0001
        gap 8
        st r11, [p0, #28]
        gap 8
    .elseif PROBE_KIND == 2
        movxm p1, #TEST_ADDR
        movxm r11, #WRITE_VALUE
        gap 8
        st r11, [p1, #0]
        gap 16
        read_word TEST_ADDR, 64
        read_word HIGH_SOUTH, 68
        read_word HIGH_WEST, 72
        read_word HIGH_NORTH, 76
        read_word HIGH_LOCAL, 80
        movxm r11, #0xb10b0001
        gap 8
        st r11, [p0, #28]
        gap 8
    .else
        movxm p1, #TEST_ADDR
        gap 8
        lda r10, [p1], #4
        gap 8
        st r10, [p0, #64]
        gap 8
        mov r11, p1
        gap 8
        st r11, [p0, #68]
        gap 8
        .if POST_DEREF
            lda r12, [p1, #0]
            gap 8
            st r12, [p0, #72]
            gap 8
        .endif
        movxm r11, #0xb10b0001
        gap 8
        st r11, [p0, #28]
        gap 8
    .endif
address_end:
    read_tm r4, 0xb2004, 32
    read_tm r5, 0xb4200, 36
    read_tm r6, 0xb4204, 40
    read_tm r7, 0xb4208, 44
    read_tm r8, 0xb420c, 48
    movxm r13, #0xb10b0002
    gap 8
    st r13, [p0, #52]
    gap 32
    ret lr
    gap 5
.size address_probe, .-address_probe

.p2align 4
.globl address_observe
.type address_observe,@function
address_observe:
    // p0 指向南侧的被测核缓冲区，p1 指向输出缓冲区。
    mov r4, #-1
    gap 8
    acq #15, r4
    gap 512

    lda r4, [p0, #0]
    gap 8
    st r4, [p1, #0]
    lda r4, [p0, #4]
    gap 8
    st r4, [p1, #4]
    lda r4, [p0, #8]
    gap 8
    st r4, [p1, #8]
    lda r4, [p0, #12]
    gap 8
    st r4, [p1, #12]
    lda r4, [p0, #16]
    gap 8
    st r4, [p1, #16]
    lda r4, [p0, #20]
    gap 8
    st r4, [p1, #20]
    lda r4, [p0, #24]
    gap 8
    st r4, [p1, #24]
    lda r4, [p0, #28]
    gap 8
    st r4, [p1, #28]
    lda r4, [p0, #32]
    gap 8
    st r4, [p1, #32]
    lda r4, [p0, #36]
    gap 8
    st r4, [p1, #36]
    lda r4, [p0, #40]
    gap 8
    st r4, [p1, #40]
    lda r4, [p0, #44]
    gap 8
    st r4, [p1, #44]
    lda r4, [p0, #48]
    gap 8
    st r4, [p1, #48]
    lda r4, [p0, #52]
    gap 8
    st r4, [p1, #52]
    lda r4, [p0, #56]
    gap 8
    st r4, [p1, #56]
    lda r4, [p0, #60]
    gap 8
    st r4, [p1, #60]
    lda r4, [p0, #64]
    gap 8
    st r4, [p1, #64]
    lda r4, [p0, #68]
    gap 8
    st r4, [p1, #68]
    lda r4, [p0, #72]
    gap 8
    st r4, [p1, #72]
    lda r4, [p0, #76]
    gap 8
    st r4, [p1, #76]
    lda r4, [p0, #80]
    gap 8
    st r4, [p1, #80]
    lda r4, [p0, #84]
    gap 8
    st r4, [p1, #84]
    lda r4, [p0, #88]
    gap 8
    st r4, [p1, #88]
    lda r4, [p0, #92]
    gap 8
    st r4, [p1, #92]
    lda r4, [p0, #96]
    gap 8
    st r4, [p1, #96]
    lda r4, [p0, #100]
    gap 8
    st r4, [p1, #100]
    lda r4, [p0, #104]
    gap 8
    st r4, [p1, #104]
    lda r4, [p0, #108]
    gap 8
    st r4, [p1, #108]
    lda r4, [p0, #112]
    gap 8
    st r4, [p1, #112]
    lda r4, [p0, #116]
    gap 8
    st r4, [p1, #116]
    lda r4, [p0, #120]
    gap 8
    st r4, [p1, #120]
    lda r4, [p0, #124]
    gap 8
    st r4, [p1, #124]
    gap 3000
    padda [p1], #120
    padda [p1], #8
    gap 8
    lda r4, [p0, #0]
    gap 8
    st r4, [p1, #0]
    lda r4, [p0, #4]
    gap 8
    st r4, [p1, #4]
    lda r4, [p0, #8]
    gap 8
    st r4, [p1, #8]
    lda r4, [p0, #12]
    gap 8
    st r4, [p1, #12]
    lda r4, [p0, #16]
    gap 8
    st r4, [p1, #16]
    lda r4, [p0, #20]
    gap 8
    st r4, [p1, #20]
    lda r4, [p0, #24]
    gap 8
    st r4, [p1, #24]
    lda r4, [p0, #28]
    gap 8
    st r4, [p1, #28]
    lda r4, [p0, #32]
    gap 8
    st r4, [p1, #32]
    lda r4, [p0, #36]
    gap 8
    st r4, [p1, #36]
    lda r4, [p0, #40]
    gap 8
    st r4, [p1, #40]
    lda r4, [p0, #44]
    gap 8
    st r4, [p1, #44]
    lda r4, [p0, #48]
    gap 8
    st r4, [p1, #48]
    lda r4, [p0, #52]
    gap 8
    st r4, [p1, #52]
    lda r4, [p0, #56]
    gap 8
    st r4, [p1, #56]
    lda r4, [p0, #60]
    gap 8
    st r4, [p1, #60]
    lda r4, [p0, #64]
    gap 8
    st r4, [p1, #64]
    lda r4, [p0, #68]
    gap 8
    st r4, [p1, #68]
    lda r4, [p0, #72]
    gap 8
    st r4, [p1, #72]
    lda r4, [p0, #76]
    gap 8
    st r4, [p1, #76]
    lda r4, [p0, #80]
    gap 8
    st r4, [p1, #80]
    lda r4, [p0, #84]
    gap 8
    st r4, [p1, #84]
    lda r4, [p0, #88]
    gap 8
    st r4, [p1, #88]
    lda r4, [p0, #92]
    gap 8
    st r4, [p1, #92]
    lda r4, [p0, #96]
    gap 8
    st r4, [p1, #96]
    lda r4, [p0, #100]
    gap 8
    st r4, [p1, #100]
    lda r4, [p0, #104]
    gap 8
    st r4, [p1, #104]
    lda r4, [p0, #108]
    gap 8
    st r4, [p1, #108]
    lda r4, [p0, #112]
    gap 8
    st r4, [p1, #112]
    lda r4, [p0, #116]
    gap 8
    st r4, [p1, #116]
    lda r4, [p0, #120]
    gap 8
    st r4, [p1, #120]
    lda r4, [p0, #124]
    gap 8
    st r4, [p1, #124]
    gap 8
    ret lr
    gap 5
.size address_observe, .-address_observe
