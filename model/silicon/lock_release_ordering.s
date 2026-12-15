.text

.macro gap count
    .rept \count
    nop
    .endr
.endm

.macro store kind
    .ifc \kind,word
    st r4, [p0, #0]
    .endif
    .ifc \kind,srs
    vst.srs.d16.s32 bml0, s0, [p0, #0]
    .endif
    .ifc \kind,byte
    st.s8 r4, [p0, #0]
    .endif
    .ifc \kind,half
    st.s16 r4, [p0, #0]
    .endif
    .ifc \kind,conv
    vst.conv.bf16.fp32 bml0, [p0, #0]
    .endif
    .ifc \kind,vst
    vst wl0, [p0, #0]
    .endif
    .ifc \kind,pack
    vst.pack.s8.s16 x0, [p0, #0]
    .endif
.endm

.macro producer kind, d
    movxm p2, #-0x4bf08
    movxm r4, #0x12345678
    mov r5, #1
    movxm r6, #0x13579bdf
    gap 4
    st r6, [p0, #80]
    gap 8
    .ifc \kind,srs
    mov s0, #0
    mov crSat, #0
    mov crRnd, #0
    mov crSRSSign, #0
    gap 8
    vlda.ups.s32.d16 bml0, s0, [p0, #32]
    .endif
    .ifc \kind,conv
    vlda.conv.fp32.bf16 bml0, [p0, #64]
    gap 8
    .endif
    .ifc \kind,vst
    vlda wl0, [p0, #32]
    gap 8
    .endif
    .ifc \kind,pack
    mov r4, #0x23
    vbcst.16 x0, r4
    gap 8
    .endif

    // B starts measuring after this gate. Leave time for its ACQ to block.
    rel #63, r5
    gap 128
producer_timer:
    lda.tm r10, [p2]
    gap 8
producer_begin:
    .if \d == 0
    .ifc \kind,word
    st r4, [p0, #0]; rel #62, r5
    .endif
    .ifc \kind,srs
    vst.srs.d16.s32 bml0, s0, [p0, #0]; rel #62, r5
    .endif
    .ifc \kind,byte
    st.s8 r4, [p0, #0]; rel #62, r5
    .endif
    .ifc \kind,half
    st.s16 r4, [p0, #0]; rel #62, r5
    .endif
    .ifc \kind,conv
    vst.conv.bf16.fp32 bml0, [p0, #0]; rel #62, r5
    .endif
    .ifc \kind,vst
    vst wl0, [p0, #0]; rel #62, r5
    .endif
    .ifc \kind,pack
    vst.pack.s8.s16 x0, [p0, #0]; rel #62, r5
    .endif
    .elseif \d > 0
    store \kind
    gap \d-1
    rel #62, r5
    .else
    // Early release control, with the store deliberately issued later.
    rel #62, r5
    gap -\d-1
    store \kind
    .endif
producer_end:
    gap 20
    st r10, [p0, #64]
    ret lr
    gap 5
.endm

.p2align 4
.globl p15_producer
.type p15_producer,@function
p15_producer:
    PROBE_BODY
.size p15_producer, .-p15_producer

.p2align 4
.globl p15_consumer
.type p15_consumer,@function
p15_consumer:
    // p0: A's memory through the south window. p1: B's output.
    movxm p2, #-0x4bf08
    mov r4, #-1
    // Check the south-window address before acquiring the tested lock.
    lda r8, [p0, #80]
consumer_timer:
    lda.tm r10, [p2]
    nop
consumer_begin:
    acq #14, r4
    gap CONSUMER_GAP
    lda r5, [p0, #0]
    lda.tm r11, [p2]
consumer_end:
    // The second timer can observe a stall even if the first timer ran ahead of it.
    gap 96
consumer_late_timer:
    lda.tm r9, [p2]
    lda r6, [p0, #0]
    lda r7, [p0, #64]
    gap 8
    st r5, [p1, #0]
    st r6, [p1, #4]
    st r10, [p1, #8]
    st r11, [p1, #12]
    st r7, [p1, #16]
    st r8, [p1, #20]
    st r9, [p1, #24]
    ret lr
    gap 5
.size p15_consumer, .-p15_consumer
