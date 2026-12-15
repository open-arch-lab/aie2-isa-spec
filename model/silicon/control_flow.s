.text

.macro gap count
    .rept \count
        nop
    .endr
.endm

.p2align 4
.globl control_target
.type control_target,@function
control_target:
    movxm r4, #0x13579bdf
    gap 8
    st r4, [p0, #0]
TARGET_BODY
    movxm r4, #0xb10b0001
    gap 8
    st r4, [p0, #12]
    gap 16
    ret lr
    gap 5
.size control_target, .-control_target

.p2align 4
.globl control_observer
.type control_observer,@function
control_observer:
    // 有界等待就绪标记。测试核未推进时，观察核仍会在有限指令后读回。
    movxm r10, #0x13579bdf
    mov r11, #300
observer_wait:
    lda r8, [p0, #0]
    gap 8
    sub r9, r8, r10
    jz r9, #observer_snapshot
    gap 5
    add r11, r11, #-1
    jnz r11, #observer_wait
    gap 5
observer_snapshot:
    // 在读回前留出固定观察窗口，不等待被测核的退出标记。
    gap 1024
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
    gap 16
    ret lr
    gap 5
.size control_observer, .-control_observer
