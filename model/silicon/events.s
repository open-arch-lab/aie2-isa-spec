.text
.p2align 4
.globl aie2_event_probe
.type aie2_event_probe,@function
aie2_event_probe:
    mov r4, #0
    .rept 8
    nop
    .endr
    .rept 8
    st r4, [p1], #4
    .endr
    event #2
    .rept 8
    nop
    .endr
    event #3
    .rept 8
    nop
    .endr
    .rept 48
    event #0
    .rept 8
    nop
    .endr
    event #1
    .rept 8
    nop
    .endr
    .endr
    ret lr
    .rept 5
    nop
    .endr
.size aie2_event_probe, .-aie2_event_probe
