.text
.p2align 4
.globl aie2_pipeline_probe
.type aie2_pipeline_probe,@function
aie2_pipeline_probe:
    lda r4, [p0, #0]
    lda r5, [p0, #4]
    lda r27, [p0, #8]
    nop
    nop
    nop
    nop
    nop
    add r4, r4, r5; mov r6, r4
    nop
    nop
    nop
    nop
    nop
    mov r7, srCarry
    adc r8, r4, r5
    sel.eqz r9, r4, r5, r27
    clb r10, r4
    clb r11, r6
    nop
    nop
    nop
    nop
    nop
    st r4, [p1, #0]
    st r6, [p1, #4]
    st r7, [p1, #8]
    st r8, [p1, #12]
    st r9, [p1, #16]
    st r10, [p1, #20]
    st r11, [p1, #24]
    movxm p2, #0
    movxm m0, #20
    movxm dj0, #4
    movxm dn0, #1
    movxm dc0, #0
    nop
    nop
    nop
    nop
    nop
    padda.2d [p2], d0
    nop
    nop
    nop
    nop
    nop
    st p2, [p1, #28]
    st dc0, [p1, #32]
    padda.2d [p2], d0
    nop
    nop
    nop
    nop
    nop
    st p2, [p1, #36]
    st dc0, [p1, #40]
    padda.2d [p2], d0
    nop
    nop
    nop
    nop
    nop
    st p2, [p1, #44]
    st dc0, [p1, #48]
    st dj0, [p1, #52]
    st dn0, [p1, #56]
    st m0, [p1, #60]
    lda r12, [p0, #12]
    lda r13, [p0, #16]
    lda r24, [p0, #20]
    lda r14, [p0, #24]
    nop
    nop
    nop
    nop
    nop
    nop
    nop
    nop
    mov r31, r24
    st r24, [p1, #80]
    st r14, [p1, #84]
    nop
    nop
    nop
    nop
    nop
    nop
    nop
    nop
    st r31, [p1, #88]
    ashl r25, r12, r14
    nop
    nop
    nop
    nop
    st r25, [p1, #72]
    lshl r26, r12, r14
    nop
    nop
    nop
    nop
    st r26, [p1, #76]
    divs r10, r31, r12, r13
    nop
    nop
    nop
    nop
    nop
    st r10, [p1, #64]
    st r31, [p1, #68]

    movxm p2, #0
    movxm m0, #4
    movxm dj0, #20
    movxm dn0, #1
    movxm dc0, #0
    movxm dj4, #-108
    movxm dn4, #2
    movxm dc4, #0
    .rept 8
    nop
    .endr
    paddb [p1], #96
    .rept 8
    padda.3d [p2], d0
    .rept 5
    nop
    .endr
    st p2, [p1], #4
    st dc0, [p1], #4
    st dc4, [p1], #4
    .endr

    jz r27, #.Lbranch_zero
    .rept 5
    nop
    .endr
    movxm r28, #2
    j #.Lbranch_out
    .rept 5
    nop
    .endr
.Lbranch_zero:
    movxm r28, #1
    .rept 5
    nop
    .endr
.Lbranch_out:
    st r28, [p1, #0]
    movxm r15, #17
    movxm r28, #42
    lda r26, [p0, #28]
    movxm p2, #.Ldecrement_done
    .rept 5
    nop
    .endr
    st r15, [p1, #24]
    st r15, [p1, #28]
    jnz r27, #.Ldelay_done
    st r28, [p1, #4]
    st r28, [p1, #8]
    st r28, [p1, #12]
    st r28, [p1, #16]
    st r28, [p1, #20]
    st r28, [p1, #24]
    .p2align 4
.Ldelay_done:
    jnzd r26, r26, p2
    .rept 5
    nop
    .endr
    st r28, [p1, #28]
    .p2align 4
.Ldecrement_done:
    mov r7, srCarry
    .rept 5
    nop
    .endr
    st r26, [p1, #32]
    st r7, [p1, #36]
    mov r29, lr
    st r28, [p1, #40]
    .p2align 4
    jl #.Lcall_target
    .rept 5
    nop
    .endr
.Lcall_link:
    st r28, [p1, #48]
    j #.Lrestore_link
    .rept 5
    nop
    .endr
    .p2align 4
.Lcall_target:
    st r15, [p1, #44]
    ret lr
    .rept 5
    nop
    .endr
    .p2align 4
.Lrestore_link:
    mov lr, r29
    lda r29, [p0, #32]
    movxm r28, #0x44221188
    movxm r15, #0
    .rept 8
    nop
    .endr
    st r15, [p1, #52]
    st r15, [p1, #56]
    st r15, [p1, #60]
    paddb [p1], #64
    .rept 5
    nop
    .endr
    .rept 4
    vbcstshfl.32 x0, r28, r29
    add r29, r29, #1
    .rept 5
    nop
    .endr
    vst wl0, [p1], #32
    vst wh0, [p1], #32
    .rept 5
    nop
    .endr
    .endr

    mov p2, p0
    mov p3, p1
    .rept 6
    nop
    .endr
    padda [p2], #36
    .rept 6
    nop
    .endr
    lda.s8 r4, [p2], #4
    .rept 6
    nop
    .endr
    lda.u8 r5, [p2], #4
    .rept 6
    nop
    .endr
    lda.s16 r6, [p2], #4
    .rept 6
    nop
    .endr
    lda.u16 r7, [p2], #4
    mov p2, p0
    movxm dj2, #4
    movxm dn2, #1
    movxm dc2, #0
    movxm m2, #12
    .rept 6
    nop
    .endr
    st r4, [p1], #4
    st r5, [p1], #4
    st r6, [p1], #4
    st r7, [p1], #4
    padda [p2], #36
    .rept 4
    lda.2d.s16 r4, [p2], d2
    .rept 6
    nop
    .endr
    st r4, [p1], #4
    .endr
    mov p2, p0
    movxm m2, #-12
    movxm dj6, #8
    movxm dn6, #1
    movxm dc6, #0
    movxm dc2, #0
    .rept 6
    nop
    .endr
    padda [p2], #36
    .rept 8
    lda.3d.u16 r4, [p2], d2
    .rept 6
    nop
    .endr
    st r4, [p1], #4
    .endr
    st dc2, [p1], #4
    st dc6, [p1], #4
    movxm r14, #0x8abcde12
    .rept 6
    nop
    .endr
    .rept 14
    st r15, [p1], #4
    .endr
    padda [p3], #80
    .rept 6
    nop
    .endr
    st.s8 r14, [p3], #2
    .rept 6
    nop
    .endr
    st.s16 r14, [p3, #0]
    lda r12, [p0, #12]
    lda r13, [p0, #16]
    .rept 6
    nop
    .endr
    sub r4, r12, r13
    sbc r5, r12, r13
    abs r6, r12
    .rept 5
    nop
    .endr
    mov r7, srCarry
    mov r15, #-512
    mova r9, #-1024
    movx r10, #1023
    movxm r11, #0x80012345
    and r14, r12, r13
    or r25, r12, r13
    xor r26, r12, r13
    eq r27, r12, r13
    ne r28, r12, r13
    ge r29, r12, r13
    geu r30, r12, r13
    lt r31, r12, r13
    ltu r3, r12, r13
    st r4, [p1], #4
    st r5, [p1], #4
    st r6, [p1], #4
    st r7, [p1], #4
    st r15, [p1], #4
    st r9, [p1], #4
    st r10, [p1], #4
    st r11, [p1], #4
    st r14, [p1], #4
    st r25, [p1], #4
    st r26, [p1], #4
    st r27, [p1], #4
    st r28, [p1], #4
    st r29, [p1], #4
    st r30, [p1], #4
    st r31, [p1], #4
    st r3, [p1], #4
    eqz r4, r12
    nez r5, r12
    extend.u8 r6, r12
    extend.u16 r7, r12
    sel.nez r8, r12, r13, r27
    movxm r15, #0
    .rept 6
    nop
    .endr
    st r4, [p1], #4
    st r5, [p1], #4
    st r6, [p1], #4
    st r7, [p1], #4
    st r8, [p1], #4
    .rept 10
    st r15, [p1], #4
    .endr

    lda r14, [p0, #60]
    mov s1, #2
    mov crRnd, #0
    .rept 8
    nop
    .endr
    mov s0, r14
    .macro probe_ups sat
    mov crSat, #\sat
    mov srUPS_of, #0
    mov srSRS_of, #0
    .rept 6
    nop
    .endr
    vlda.ups.s32.s16 bml0, s0, [p0, #0]
    .rept 8
    nop
    .endr
    vmov x0, bml0
    mov r7, srUPS_of
    .rept 8
    nop
    .endr
    vst wl0, [p1], #32
    vst wh0, [p1], #32
    vsrsm.s16.s32 wl1, bml0, s1
    .rept 8
    nop
    .endr
    mov r6, srSRS_of
    vst wl1, [p1], #32
    .rept 6
    nop
    .endr
    st r7, [p1], #4
    st r6, [p1], #4
    .rept 6
    st r15, [p1], #4
    .endr
    .endm
    probe_ups 0
    probe_ups 1
    probe_ups 3
    mov crSat, #1
    .macro probe_ups_sign us, ss
    mov crUPSSign, #\us
    mov crSRSSign, #\ss
    .rept 6
    nop
    .endr
    vlda.ups.s32.d16 bml0, s0, [p0, #0]
    .rept 8
    nop
    .endr
    vmov x0, bml0
    .rept 8
    nop
    .endr
    vst wl0, [p1], #32
    vst wh0, [p1], #32
    vst.srs.d16.s32 bml0, s1, [p1], #32
    .rept 8
    nop
    .endr
    .rept 8
    st r15, [p1], #4
    .endr
    .endm
    probe_ups_sign 0, 0
    probe_ups_sign 0, 1
    probe_ups_sign 1, 0
    probe_ups_sign 1, 1
    mov crUPSSign, #0
    mov crSRSSign, #0
    mov crSat, #0
    .macro probe_load_delay delay
    movxm r4, #0x89abcdef
    .rept 8
    nop
    .endr
    .if \delay == 0
    lda r4, [p0, #0]; mov r5, r4
    .else
    lda r4, [p0, #0]
    .rept \delay - 1
    nop
    .endr
    mov r5, r4
    .endif
    .rept 8
    nop
    .endr
    st r5, [p1], #4
    .endm
    .irp delay,0,1,2,3,4,5,6,7,8
    probe_load_delay \delay
    .endr
    .rept 7
    st r15, [p1], #4
    .endr
    .macro probe_sparse_status element
    mov p2, p0
    mov srSparse_of, #0
    mov srCompr_uf, #0
    .rept 8
    nop
    .endr
    paddb [p2], #64
    .rept 8
    nop
    .endr
    vldb.sparse.reset.\element [p2]
    .rept 8
    nop
    .endr
    .rept 4
    vldb.sparse.fill.\element [p2]
    .rept 8
    nop
    .endr
    .endr
    mov r4, srSparse_of
    mov r5, srCompr_uf
    vldb.sparse.peek.\element qwh0, [p2]
    .rept 8
    nop
    .endr
    mov r6, srSparse_of
    mov r7, srCompr_uf
    vldb.sparse.pop.\element qwh0, [p2]
    .rept 8
    nop
    .endr
    mov r8, srSparse_of
    mov r9, srCompr_uf
    .rept 8
    nop
    .endr
    st r4, [p1], #4
    st r5, [p1], #4
    st r6, [p1], #4
    st r7, [p1], #4
    st r8, [p1], #4
    st r9, [p1], #4
    .rept 2
    st r15, [p1], #4
    .endr
    .endm
    probe_sparse_status 8
    probe_sparse_status 16
    mov p2, p0
    .rept 8
    nop
    .endr
    paddb [p2], #128
    .rept 8
    nop
    .endr
    vlda wl0, [p0, #0]
    vldb wh0, [p0, #32]
    vlda wl1, [p2, #0]
    vldb wh1, [p2, #32]
    lda r4, [p2, #64]
    .rept 8
    nop
    .endr
    vmul cm0, x0, x1, r4
    .rept 8
    nop
    .endr
    vmov x2, bml0
    vmov x3, bmh0
    .rept 8
    nop
    .endr
    vst wl2, [p1], #32
    vst wh2, [p1], #32
    vst wl3, [p1], #32
    vst wh3, [p1], #32
    lda r12, [p0, #0]
    lda r13, [p0, #4]
    .rept 8
    nop
    .endr
    .macro probe_move_delay latency, gap
    movxm r4, #0x89abcdef
    .rept 8
    nop
    .endr
    mov.d\latency r4, r12
    .rept \gap - 1
    nop
    .endr
    mov r5, r4
    .rept 8
    nop
    .endr
    st r5, [p1], #4
    .endm
    .irp latency,1,2,3,4,5,6
    .irp gap,1,2,3,4,5,6,7,8
    probe_move_delay \latency, \gap
    .endr
    .endr
    .macro probe_multiply_delay gap
    movxm r4, #0x89abcdef
    .rept 8
    nop
    .endr
    .if \gap == 0
    mul r4, r12, r13; mov r5, r4
    .else
    mul r4, r12, r13
    .rept \gap - 1
    nop
    .endr
    mov r5, r4
    .endif
    .rept 8
    nop
    .endr
    st r5, [p1], #4
    .endm
    .irp gap,0,1,2,3,4,5,6,7
    probe_multiply_delay \gap
    .endr
    .rept 8
    st r15, [p1], #4
    .endr
    lda r10, [p2, #68]
    .rept 8
    nop
    .endr
    movxm r11, #0
    movxm r14, #0
    movxm ls, #.Lloop_body
    movxm le, #.Lloop_last
    add.nc lc, r10, #0
    .rept 64
    nop
    .endr
    .p2align 4
.Lloop_body:
    add r11, r11, #3
    .rept 14
    nop
    .endr
    .p2align 4
.Lloop_last:
    add r14, r14, #5
    .rept 8
    nop
    .endr
    mov r10, lc
    .rept 8
    nop
    .endr
    st r11, [p1], #4
    st r14, [p1], #4
    st r10, [p1], #4
    .rept 5
    st r15, [p1], #4
    .endr
    mov p2, p0
    mov r12, p0
    mov srCompr_uf, #0
    .rept 8
    nop
    .endr
    paddb [p2], #224
    .rept 8
    nop
    .endr
    lda r10, [p2, #-24]
    .rept 8
    nop
    .endr
    mov m0, r10
    .rept 8
    nop
    .endr
    paddb [p2], m0
    .rept 8
    nop
    .endr
    .macro record_compression record_dp=1
    .rept 8
    nop
    .endr
    mov r4, p2
    mov r5, dp
    mov r6, srCompr_uf
    .rept 8
    nop
    .endr
    sub r4, r4, r12
    sub r5, r5, r12
    .rept 8
    nop
    .endr
    st r4, [p1], #4
    .if \record_dp
    st r5, [p1], #4
    .else
    st r15, [p1], #4
    .endif
    st r6, [p1], #4
    .endm
    vldb.compr.reset [p2]
    record_compression
    vldb.compr.fill [p2]
    record_compression
    vldb.compr.peek wl0, [p2]
    record_compression
    vldb.compr.pop wl1, [p2]
    record_compression
    vldb.compr.pop wl2, [p2]
    record_compression
    st r15, [p1], #4
    vst wl0, [p1], #32
    vst wl1, [p1], #32
    vst wl2, [p1], #32
    vlda wl0, [p0, #0]
    vldb wh0, [p0, #32]
    lda r10, [p0, #12]
    .rept 8
    nop
    .endr
    .irp width,8,16,32,64
    vextbcst.\width x1, x0, r10
    .rept 8
    nop
    .endr
    vst wl1, [p1], #32
    vst wh1, [p1], #32
    .endr
    vmov bml1, x0
    vmov bmh1, x1
    .rept 8
    nop
    .endr
    vmov.d cm2, cm1
    .rept 8
    nop
    .endr
    vmov x2, bml2
    vmov x3, bmh2
    .rept 8
    nop
    .endr
    vst wl2, [p1], #32
    vst wh2, [p1], #32
    vst wl3, [p1], #32
    vst wh3, [p1], #32
    mov r25:r24, cntr
    .rept 11
    nop
    .endr
    mov r27:r26, cntr
    .rept 8
    nop
    .endr
    sub r14, r26, r24
    .rept 8
    nop
    .endr
    st r14, [p1], #4
    .rept 7
    st r15, [p1], #4
    .endr
    mov p2, p0
    .rept 8
    nop
    .endr
    paddb [p2], #192
    .rept 8
    nop
    .endr
    lda r8, [p2, #16]
    lda r9, [p2, #20]
    lda r10, [p2, #24]
    movxm r4, #0x1c
    mov s0, #0
    mov crRnd, #12
    .rept 8
    nop
    .endr
    vbcst.16 x0, r8
    vbcst.16 x1, r9
    vbcst.32 x2, r10
    .rept 8
    nop
    .endr
    vmov bml1, x2
    .macro probe_fp_status mask, initial=0
    mov srFPFlags, #\initial
    mov srF2IFlags, #\initial
    mov srF2FFlags, #\initial
    mov crFPMask, #\mask
    mov crF2IMask, #\mask
    mov crF2FMask, #\mask
    .rept 8
    nop
    .endr
    vmul.f bml0, x0, x1, r4
    vfloor.s32.bf16 x4, wl0, s0
    vconv.bf16.fp32 wl3, bml1
    .rept 8
    nop
    .endr
    mov r5, srFPFlags
    mov r6, srF2IFlags
    mov r7, srF2FFlags
    .rept 8
    nop
    .endr
    st r5, [p1], #4
    st r6, [p1], #4
    st r7, [p1], #4
    .endm
    probe_fp_status 0
    probe_fp_status 31
    probe_fp_status 5, 10
    probe_fp_status 0, 10
    mov crRnd, #0
    mov crFPMask, #0
    mov crF2IMask, #0
    mov crF2FMask, #0
    st r15, [p1], #4
    st r15, [p1], #4
    st r15, [p1], #4
    st r15, [p1], #4
    mov p2, p0
    lda r13, [p0, #8]
    mov srCompr_uf, #0
    .rept 8
    nop
    .endr
    paddb [p2], #444
    .rept 8
    nop
    .endr
    vldb.compr.reset [p2]
    record_compression
    vldb.compr.fill [p2]
    jz r13, #.Lcompression_pop
    .rept 8
    nop
    .endr
    vldb.compr.fill [p2]
    .rept 8
    nop
    .endr
.Lcompression_pop:
    .irp dest,wl0,wh0,wl1,wh1
    vldb.compr.pop \dest, [p2]
    record_compression
    .endr
    st r15, [p1], #4
    vst wl0, [p1], #32
    // Underflow data are unspecified. Retain only the pointer and status outputs.
    jnz r13, #.Lcompression_store
    .rept 5
    nop
    .endr
    vbcst.32 x1, r15
    vmov wh0, wl1
    .rept 8
    nop
    .endr
.Lcompression_store:
    vst wh0, [p1], #32
    vst wl1, [p1], #32
    vst wh1, [p1], #32
    mov p2, p0
    movxm m0, #32
    mov crSat, #3
    mov crRnd, #12
    .rept 8
    nop
    .endr
    vlda.conv.fp32.bf16 bml3, [p0, #0]
    vldb.unpack.s16.s8 x4, [p2], m0
    vlda wl0, [p0, #0]
    vldb wh0, [p0, #32]
    .rept 12
    nop
    .endr
    vmov x3, bml3
    .rept 8
    nop
    .endr
    vst wl3, [p1], #32
    vst wh3, [p1], #32
    vst.conv.bf16.fp32 bml3, [p1], #32
    vst wl4, [p1], #32
    vst wh4, [p1], #32
    vst.pack.s8.s16 x4, [p1], #32
    vst.pack.s8.s16 x0, [p1], #32
    mov crSat, #0
    mov p2, p0
    movxm r8, #0x3f80
    movxm r4, #0x1c
    .rept 8
    nop
    .endr
    paddb [p2], #320
    .rept 8
    nop
    .endr
    paddb [p2], #320
    vbcst.16 x1, r8
    mov crRnd, #12
    .rept 8
    nop
    .endr
    vlda wl0, [p2, #0]
    vldb wh0, [p2, #32]
    paddb [p2], #64
    .rept 8
    nop
    .endr
    vlda wl2, [p2, #0]
    vldb wh2, [p2, #32]
    .rept 8
    nop
    .endr
    vmov bml1, x2
    probe_fp_status 31
    probe_fp_status 21, 2
    mov crFPMask, #0
    mov crF2IMask, #0
    mov crF2FMask, #0
    st r15, [p1], #4
    st r15, [p1], #4
    mov crRnd, #0
    lda r4, [p0, #0]
    lda r5, [p0, #4]
    vlda wl3, [p0, #0]
    vldb wh3, [p0, #32]
    .rept 8
    nop
    .endr
    vmov bml0, x3
    .rept 8
    nop
    .endr
    vldb wl1, [p0, #32]; lda r7, [p0, #4]; st r4, [p1, #0]; add r4, r4, r5; mov r6, r4; vclr cm0
    .rept 8
    nop
    .endr
    st r4, [p1, #4]
    st r6, [p1, #8]
    st r7, [p1, #12]
    .irp offset,16,20,24,28
    st r15, [p1, #\offset]
    .endr
    paddb [p1], #32
    vmov x0, bml0
    .rept 8
    nop
    .endr
    vst wl1, [p1], #32
    vst wl0, [p1], #32
    vst wh0, [p1], #32
    padda [sp], #128
    .rept 8
    nop
    .endr
    st r4, [sp, #-4]
    vst wl1, [sp, #-64]
    vst amll3, [sp, #-96]
    .rept 8
    nop
    .endr
    lda r8, [sp, #-4]
    vlda wl2, [sp, #-64]
    vlda amll4, [sp, #-96]
    padda [sp], #-128
    .rept 8
    nop
    .endr
    vst wl2, [p1], #32
    vst amll4, [p1], #32
    st r8, [p1], #4
    .rept 7
    st r15, [p1], #4
    .endr
    .macro probe_sparse_fifo fills
    mov p2, p0
    mov r12, p0
    mov srCompr_uf, #0
    mov srSparse_of, #0
    .rept 8
    nop
    .endr
    paddb [p2], #224
    .rept 8
    nop
    .endr
    lda r13, [p2, #-24]
    paddb [p2], #128
    .rept 8
    nop
    .endr
    mov m0, r13
    .rept 8
    nop
    .endr
    paddb [p2], m0
    .rept 8
    nop
    .endr
    vldb.sparse.reset.8 [p2]
    record_compression
    .rept \fills
    vldb.sparse.fill.8 [p2]
    .rept 8
    nop
    .endr
    .endr
    record_compression
    vldb.sparse.peek.8 qwh0, [p2]
    record_compression
    mov srCompr_uf, #0
    vldb.sparse.pop.8 qwh1, [p2]
    record_compression
    mov srCompr_uf, #0
    vldb.sparse.pop.8 qwh2, [p2]
    record_compression
    st r15, [p1], #4
    vst wh0, [p1], #32
    vst wh1, [p1], #32
    vst wh2, [p1], #32
    .endm
    probe_sparse_fifo 1
    probe_sparse_fifo 2
    probe_sparse_fifo 3
    probe_sparse_fifo 4
    lda q0, [p0, #0]
    padda [sp], #128
    .rept 8
    nop
    .endr
    st q0, [sp, #-16]
    .rept 8
    nop
    .endr
    lda q1, [sp, #-16]
    lda r13, [p0, #124]
    padda [sp], #-128
    mov p2, p0
    mov p3, p1
    .rept 8
    nop
    .endr
    paddb [p3], #16
    mov m0, r13
    st q1, [p1, #0]
    .rept 8
    nop
    .endr
    vst.128 wl1, [p3, #0]
    paddb [p1], #32
    paddb [p2], m0
    .rept 8
    nop
    .endr
    lda r4, [p2, #0]
    lda.u16 r5, [p2, #0]
    lda.u8 r6, [p2, #0]
    vlda wl2, [p2, #0]
    lda q2, [p2, #0]
    .rept 8
    nop
    .endr
    st r4, [p1], #4
    st r5, [p1], #4
    st r6, [p1], #4
    .rept 5
    st r15, [p1], #4
    .endr
    vst wl2, [p1], #32
    st q2, [p1, #0]
    .irp offset,16,20,24,28
    st r15, [p1, #\offset]
    .endr
    paddb [p1], #32
    vlda wl0, [p0, #0]
    vldb wh0, [p0, #32]
    vlda wl1, [p0, #64]
    vldb wh1, [p0, #96]
    movxm r9, #5
    movxm r10, #0x308
    mov r11, r16
    mov r16, #0
    .rept 8
    nop
    .endr
    .macro probe_vector_delay gap, shuffle
    vmov x2, x0
    .rept 8
    nop
    .endr
    .if \gap == 0
    .if \shuffle
    vst wl2, [p1], #32; vshuffle x2, x0, x1, r9
    .else
    vst wl2, [p1], #32; vadd.32 x2, x0, x1
    .endif
    .else
    .if \shuffle
    vshuffle x2, x0, x1, r9
    .else
    vadd.32 x2, x0, x1
    .endif
    .rept \gap - 1
    nop
    .endr
    vst wl2, [p1], #32
    .endif
    .endm
    .irp gap,0,1,2,3
    probe_vector_delay \gap, 0
    .endr
    .irp gap,0,1,2,3
    probe_vector_delay \gap, 1
    .endr
    .macro probe_matrix_delay gap
    vmov bml0, x0
    .rept 8
    nop
    .endr
    .if \gap == 0
    vmov x3, bml0; vmul cm0, x0, x1, r10
    .else
    vmul cm0, x0, x1, r10
    .rept \gap - 1
    nop
    .endr
    vmov x3, bml0
    .endif
    .rept 8
    nop
    .endr
    vextract.s32 r4, x3, r16
    .rept 8
    nop
    .endr
    st r4, [p1], #4
    .endm
    .irp gap,0,1,2,3,4,5,6,7
    probe_matrix_delay \gap
    .endr
    mov r16, r11
    mov p2, p0
    mov r12, p0
    mov srCompr_uf, #0
    .rept 8
    nop
    .endr
    paddb [p2], #224
    .rept 8
    nop
    .endr
    lda r10, [p2, #-4]
    paddb [p2], #544
    .rept 8
    nop
    .endr
    vldb.compr.reset [p2]
    .rept 8
    nop
    .endr
    .p2align 4
.Lcompression_depth_fill:
    vldb.compr.fill [p2]
    add r10, r10, #-1
    jnz r10, #.Lcompression_depth_fill
    .rept 8
    nop
    .endr
    vldb.compr.peek wl0, [p2]
    record_compression
    .rept 5
    st r15, [p1], #4
    .endr
    vst wl0, [p1], #32
    .irp dest,wl0,wh0,wl1,wh1,wl2,wh2
    vldb.compr.pop \dest, [p2]
    record_compression
    .endr
    .rept 6
    st r15, [p1], #4
    .endr
    vst wl0, [p1], #32
    vst wh0, [p1], #32
    vst wl1, [p1], #32
    vst wh1, [p1], #32
    vst wl2, [p1], #32
    vst wh2, [p1], #32
    mov p2, p0
    mov srCompr_uf, #0
    .rept 8
    nop
    .endr
    paddb [p2], #444
    .rept 8
    nop
    .endr
    vldb.compr.reset [p2]
    record_compression
    mov srCompr_uf, #0
    vldb.compr.pop wl0, [p2]
    record_compression
    mov srCompr_uf, #0
    vldb.compr.pop wl0, [p2]
    record_compression 0
    .rept 7
    st r15, [p1], #4
    .endr
    mov srUPS_of, #1
    mov srSRS_of, #1
    mov s0, #0
    .rept 8
    nop
    .endr
    vlda.ups.s32.s16 bml0, s0, [p0, #0]
    .rept 8
    nop
    .endr
    vsrsm.s16.s32 wl0, bml0, s0
    .rept 8
    nop
    .endr
    mov r4, srUPS_of
    mov r5, srSRS_of
    .rept 8
    nop
    .endr
    st r4, [p1], #4
    st r5, [p1], #4
    .rept 6
    st r15, [p1], #4
    .endr
    mov r11, r16
    mov r14, r17
    lda r16, [p0, #124]
    vlda wl0, [p0, #0]
    vldb wh0, [p0, #32]
    vlda wl1, [p0, #64]
    vldb wh1, [p0, #96]
    .rept 8
    nop
    .endr
    .irp sign,0,1
    mov crVaddSign, #\sign
    .rept 8
    nop
    .endr
    vextract.d8 r4, x0, r16
    vextract.d16 r5, x0, r16
    vextract.s8 r6, x0, r16
    vlt.d16 r17, x0, x1
    .rept 8
    nop
    .endr
    st r4, [p1], #4
    st r5, [p1], #4
    st r6, [p1], #4
    st r17, [p1], #4
    .endr
    mov crVaddSign, #0
    mov r16, r11
    mov r17, r14
    ret lr
    nop
    nop
    nop
    nop
    nop
.size aie2_pipeline_probe, .-aie2_pipeline_probe
