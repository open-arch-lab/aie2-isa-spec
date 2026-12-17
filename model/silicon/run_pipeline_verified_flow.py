#!/usr/bin/env python3
"""Run selected AIE2 pipeline probes through the established observer flow."""
import argparse
import csv
from dataclasses import dataclass
from fnmatch import fnmatchcase
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

from probe_checks import (
    verify_linked_abi,
    ProbeCheckError,
    require_environment,
    require_completion_marker,
    require_zero_fixture,
    self_test as run_probe_check_self_test,
    physical_buffer_bases,
    verify_control_flow,
    verify_memory_accesses,
    verify_mov_immediate_ranges,
    verify_register_aliases,
    verify_sentinel_words,
)

HERE = Path(__file__).resolve().parent
BUILD = Path(tempfile.mkdtemp(prefix="aie2_verified_flow-", dir="/tmp"))
DEVICE = Path("/dev/accel/accel0")
KERNEL = "control_target"
OBSERVER = "control_observer"
WORDS = 64
OUTPUT_BASE_WORD = 8
INITIAL = 0x5EADBEEF
BUFFER_LAYOUT = struct.Struct(f"<{WORDS}I")
LOAD_OLD, LOAD_NEW = 0x11223344, 0x55667788
STORE_OLD = 0x76543210
RMW_BYTE, RMW_WORD = 0x76543278, 0x76AA3210
RMW_HALF_WORD = 0x76545678
P07_LOAD_WORDS = tuple(0x10203040 + index * 0x01010101 for index in range(8))
P07_PACK_WORDS = (0x34343434,) * 8
P07_LOAD_SCALAR = P07_LOAD_WORDS[0]
P07_MOV_RESULT = 0x00000357
P07_SRS_BYTES = tuple(range(0x11, 0x31))
P07_SRS_WORDS = tuple(sum(P07_SRS_BYTES[word * 4 + lane] << (lane * 8)
                          for lane in range(4)) for word in range(8))
P07_SCAN = (
    ("vadd", "p07_vadd {d}", 3, 1, 9, 6, 8),
    ("vmac", "p07_mac {d}, 0", 4, 2, 8, 16, 8),
    ("vmac_f", "p07_mac {d}, 1", 6, 4, 0x41000000, 0x41800000, 8),
    ("mul_add", "p07_mul {d}", 3, 2, 17, 16, 1),
)
P13_SCAN = (
    ("word", 0x12345678, 1),
    ("srs", 0x23452345, 2),
    ("byte", 0x76543278, 6),
    ("half", 0x76545678, 6),
)
P13_SECOND_STORE = {
    "word": "st r6",
    "vst": "vst wl0",
    "srs": "vst.srs.d16.s32 bml0, s0",
    "conv": "vst.conv.bf16.fp32 bml0",
    "byte": "st.s8 r6",
    "half": "st.s16 r6",
    "pack": "vst.pack.s8.s16 x0",
}
P13_ACCUMULATOR_INPUT = {"pair_half_srs": 0x23452345, "pair_half_conv": 0x3F803F80}
P13_FIRST_RESULT_WORD = 15
COMPLETION_MARKER = 0xB10B0001
STATE_INITIALIZERS = (
    ("s0", "mov s0, #0"), ("s1", "mov s1, #0"),
    ("s2", "mov s2, #0"), ("s3", "mov s3, #0"),
    ("crVaddSign", "mov crVaddSign, #0"),
    ("crF2FMask", "mov crF2FMask, #0"),
    ("crF2IMask", "mov crF2IMask, #0"),
    ("crFPMask", "mov crFPMask, #0"),
    ("crMCDEn", "mov crMCDEn, #1"),
    ("crPackSign", "mov crPackSign, #0"),
    ("crRnd", "mov crRnd, #0"),
    ("crSCDEn", "mov crSCDEn, #1"),
    ("crSRSSign", "mov crSRSSign, #0"),
    ("crSat", "mov crSat, #0"),
    ("crUPSSign", "mov crUPSSign, #0"),
    ("crUnpackSign", "mov crUnpackSign, #0"),
    ("lc", "movx lc, #0"),
)


def shared_initial_image(case_name):
    """Return the exact per-case shared-buffer image used by MLIR and sentinels."""
    initial = [INITIAL] * WORDS
    p13_pair = case_name.startswith("p13_pair_")
    p13_half_other = case_name.startswith("p13_half_other_")
    p16_wrs = case_name.startswith("p16_wrs_vunpack_vst_")
    p16_prm = case_name.startswith(("p16_prm_bundle_", "p16_prm_nonshared_bundle_"))
    p16_cm = case_name.startswith("p16_cm_")

    if p13_pair or p13_half_other:
        initial = [STORE_OLD] * WORDS
        variant = case_name.removeprefix("p13_").rsplit("_", 1)[0]
        if variant in P13_ACCUMULATOR_INPUT:
            initial[16:24] = [P13_ACCUMULATOR_INPUT[variant]] * 8
    if p16_wrs:
        initial[16:24] = [0x10203040] * 8
        initial[24:32] = [0x55667788] * 8
    if p16_prm:
        initial[40] = 0x13572468
    if p16_cm:
        initial[16:24] = [0x00001234] * 8
    if case_name.startswith("p07_"):
        initial[16:24] = P07_SRS_WORDS
        initial[32:40] = P07_LOAD_WORDS
        initial[48:56] = [0xC0D00000 + index for index in range(8)]
        initial[56:64] = [0xA0B00000 + index for index in range(8)]
    return tuple(initial)


@dataclass(frozen=True)
class Case:
    probe: str
    variant: str
    distance: int
    body: str
    expected: tuple[tuple[int, ...], ...] = ()
    output_word: int = 3
    conflict_slot: int | None = None
    observe_words: int = 0
    timed: bool = True
    store_pair: tuple[str, str] | None = None
    vector_exemptions: tuple[str, ...] = ()
    register_alias_exemptions: tuple[tuple[str, str], ...] = ()
    preserve_state: tuple[str, ...] = ()
    boardable: bool = True
    pointer_buffers: tuple[tuple[str, str], ...] = ()

    @property
    def name(self):
        return f"{self.probe.replace('-', '').lower()}_{self.variant}_{self.distance}"

    @property
    def packets(self):
        if self.variant == "vadd_vst":
            return self.distance + 1
        return 9 if self.conflict_slot is not None else self.distance + 1

    @property
    def cycles(self):
        bank_stall = self.conflict_slot is not None and self.variant.endswith("_same")
        same_bank_half_boundary = self.variant == "half_other_samebank" and self.distance == 6
        return 9 + self.packets + int(bank_stall or same_bank_half_boundary)

    @property
    def written_words(self):
        # Shared-buffer words produced by the common observer-flow envelope.
        written = {0, 3, 4, 8, 9, 10}
        offset = self.output_word
        for values in self.expected:
            written.update(range(offset, offset + len(values)))
            offset += len(values)
        written.update(range(offset, offset + self.observe_words))
        if self.variant == "pair_byte_samebank":
            # The second test store intentionally targets shared word 5.
            written.add(5)
        return frozenset(written)


def p13_store_pair_cases(variant, first, kind, *, same_bank=False):
    second = P13_SECOND_STORE[kind]
    stores = (f"{first} r4, [p0, #0]", f"{second}, [p4, #0]")
    vector = kind in {"vst", "srs", "conv", "pack"}
    for d in range(12, -1, -1):
        # Both subword stores occupy the lda slot. Keep d=0 as a rejection check.
        rejected = d == 0 and kind in {"byte", "half"}
        setup = ["mov p4, p3", "padda [p4], #20"] if same_bank else []
        test = ["; ".join(stores)] if d == 0 else [stores[0], f"gap {d - 1}", stores[1]]
        body = "\n    ".join([*setup, f"p13_pair_setup {kind}", "test_begin:",
                              *test, "test_end:", f"p13_pair_snapshot {int(vector)}"])
        yield Case("P-13", variant, d, body, output_word=P13_FIRST_RESULT_WORD,
                   observe_words=0 if rejected else (9 if vector else 2),
                   store_pair=stores,
                   pointer_buffers=(("p1", "other_bank"),)
                   if variant != "pair_byte_samebank" else ())


def cases():
    # The known-answer control is deliberately first for --case p07_vadd_1.
    yield Case("P-07", "vadd", 1, "p07_vadd 1", ((6,) * 8,), output_word=16)
    for d in range(10, -1, -1):
        for variant, new in (("byte", 0x76543278), ("half", 0x76545678)):
            expected = ((new if d >= 6 else STORE_OLD, new),)
            if d == 0:
                expected = ()
            yield Case("P-13", variant, d, f"p13 {variant}, {d}", expected,
                       output_word=11)
        yield Case("P-13", "rmw_half", d, f"p13_rmw {d}, 1",
                   ((RMW_HALF_WORD if d < 6 else RMW_WORD,),), output_word=11)
    for d in (5, 6, 7):
        result = P07_LOAD_SCALAR if d == 5 else P07_MOV_RESULT
        yield Case("P-07", "lda_mova", d, f"p07_lda_mova {d}, 0, 0",
                   expected=((result,),), output_word=40)
    for d in (4, 5, 6):
        result = P07_LOAD_WORDS if d == 4 else P07_PACK_WORDS
        yield Case("P-07", "vlda_vpack", d, f"p07_vlda_vpack {d}, 0, 0",
                   expected=(result,), output_word=40)
    for d in (5, 6, 7):
        yield Case("P-07", "lda_mova_rev_alt", d, f"p07_lda_mova {d}, 0, 1",
                   expected=((P07_LOAD_SCALAR,),), output_word=40)
        if d == 6:
            yield Case("P-07", "lda_mova_separate", d, f"p07_lda_mova {d}, 1, 0",
                       output_word=40, observe_words=2, timed=False)
        else:
            yield Case("P-07", "lda_mova_separate", d, f"p07_lda_mova {d}, 1, 0",
                       expected=((P07_LOAD_SCALAR,), (P07_MOV_RESULT,)), output_word=40)
    for d in (4, 5, 6):
        yield Case("P-07", "vlda_vpack_rev_alt", d, f"p07_vlda_vpack {d}, 0, 1",
                   expected=(P07_LOAD_WORDS,), output_word=40)
        if d == 5:
            yield Case("P-07", "vlda_vpack_separate", d, f"p07_vlda_vpack {d}, 1, 0",
                       output_word=40, observe_words=16, timed=False)
        else:
            yield Case("P-07", "vlda_vpack_separate", d, f"p07_vlda_vpack {d}, 1, 0",
                       expected=(P07_LOAD_WORDS, P07_PACK_WORDS), output_word=40)
    for d in (4, 5, 6):
        body = f"p07_vlda_vpack {d}, 1, 0, 0x5a34, 1"
        if d == 5:
            yield Case("P-07", "vlda_vpack_separate_srcmark", d, body,
                       output_word=40, observe_words=16, timed=False)
        else:
            yield Case("P-07", "vlda_vpack_separate_srcmark", d, body,
                       expected=(P07_LOAD_WORDS, P07_PACK_WORDS), output_word=40)
    # The separate-register cases use wl0 and x2. Overlap cases use wl2 and
    # x2, whose low half aliases wl2 while the high half remains observable.
    # Writeback alignments are vlda E7 vs vsrs E4 at d=3, and vsrs E4 vs
    # vpack E2 at d=2.
    for d in (2, 3, 4):
        yield Case("P-07", "vlda_vsrs", d, f"p07_vlda_vsrs {d}",
                   output_word=40, observe_words=24, timed=False)
        yield Case("P-07", "vsrs_vlda_rev", d, f"p07_vsrs_vlda {d}",
                   output_word=40, observe_words=24, timed=False)
        yield Case("P-07", "vlda_vsrs_overlap", d,
                   f"p07_vlda_vsrs_overlap {d}", output_word=40,
                   observe_words=16, timed=False)
    for d in (1, 2, 3):
        yield Case("P-07", "vsrs_vpack", d, f"p07_vsrs_vpack {d}, 0",
                   output_word=40, observe_words=24, timed=False)
        yield Case("P-07", "vpack_vsrs_rev", d, f"p07_vsrs_vpack {d}, 1",
                   output_word=40, observe_words=24, timed=False)
        yield Case("P-07", "vsrs_vpack_overlap", d,
                   f"p07_vsrs_vpack_overlap {d}", output_word=40,
                   observe_words=16, timed=False)
    yield Case("P-07", "vsrs_vpack_x2mark", 2,
               "p07_vsrs_vpack 2, 0, 0x13572468, 1, 0x3434, 0",
               output_word=40, observe_words=24, timed=False)
    yield Case("P-07", "vsrs_vpack_srcmark", 2,
               "p07_vsrs_vpack 2, 0, -0x1a6, 0, 0x5a34, 1",
               output_word=40, observe_words=24, timed=False)
    for d in (0, 1, 2):
        yield Case("P-07", "vadd_vst", d, f"p07_vadd_vst {d}",
                   observe_words=8, output_word=16)
    # P-17 uses the bounded observer flow. The first case explicitly keeps
    # the processor bus disabled. The second enables it after the start DMA.
    initial = INITIAL
    marker = 0x2468ACE0
    yield Case("P-17", "st_tm_bus_off", 0, "p17_st_tm",
               ((initial, initial, initial),), output_word=1, timed=False,
               boardable=False)
    yield Case("P-17", "st_tm_bus_late_enable", 0, "p17_st_tm",
               ((marker, marker, 0xB10B0001),), output_word=1, timed=False)
    for variant, pointer in (("half_other_samebank", "same"),
                             ("half_other_bank", "other")):
        for distance in range(12, -1, -1):
            yield Case("P-13", variant, distance,
                       f"p13_other {distance}, {pointer}",
                       output_word=11, observe_words=2, timed=False)
    yield from p13_store_pair_cases("pair_byte_samebank", "st.s8", "word", same_bank=True)
    yield from p13_store_pair_cases("pair_byte_otherbank", "st.s8", "word")
    for kind in ("vst", "srs", "conv", "byte", "half", "pack"):
        yield from p13_store_pair_cases(f"pair_half_{kind}", "st.s16", kind)

    # P-16 shared read-port conflicts. Distances on each side of the
    # predicted collision are retained as controls with identical operations.
    rv_word_pair = ("st r5, [p0, #0]", "vmac cm0, cm0, x0, x1, r4")
    yield Case("P-16", "rr_word_bundle", 0, "p16_rv 0, 0",
               output_word=11, observe_words=21, store_pair=rv_word_pair)
    yield Case("P-16", "rr_conf_r5_ref", 0, "p16_rv_conf_r5",
               output_word=16, observe_words=16)
    rv_pair = ("st.s8 r5, [p0, #0]", "vmac cm0, cm0, x0, x1, r4")
    for d in range(4, 9):
        yield Case("P-16", "rr_byte", d, f"p16_rv {d}, 1",
                   output_word=11, observe_words=21, store_pair=rv_pair)
    prm_pair = ("st r5, [p0, #0]", "mov r6, p5")
    yield Case("P-16", "prm_bundle", 0, "p16_prm", output_word=11,
               observe_words=3, store_pair=prm_pair)
    prm_control = ("st r5, [p0, #0]", "vadd.32 x2, x0, x1")
    yield Case("P-16", "prm_nonshared_bundle", 0, "p16_prm 0",
               output_word=11, observe_words=45, store_pair=prm_control)
    wrs_pair = ("vunpack.s8.s4 x0, wl0", "vst wl1, [p5, #0x40]")
    for d in range(4, 9):
        yield Case("P-16", "wrs_vunpack_vst", d, f"p16_wrs {d}",
                   output_word=16, observe_words=48, store_pair=wrs_pair)
    yield Case("P-16", "cm_srs_baseline", 0, "p16_cm_srs_baseline",
               output_word=32, observe_words=16)
    cm_pair = ("vaddmac cm1, cm1, cm2, x2, x3, r4",
               "vst.srs.d16.s32 bml0, s0, [p5, #0]")
    for d in range(5):
        yield Case("P-16", "cm_vaddmac_srs", d, f"p16_cm_vaddmac_srs {d}",
                   output_word=32, observe_words=24, store_pair=cm_pair)


def compile_image(directory):
    from aie.dialects.aie import (
        AIEDevice, ObjectFifoPort, buffer, core, device, external_func, object_fifo, tile,
    )
    from aie.dialects.aiex import (
        dma_wait, npu_dma_memcpy_nd, npu_maskwrite32, npu_write32, runtime_sequence,
    )
    from aie.extras.context import mlir_mod_ctx
    import numpy as np

    tensor = np.ndarray[(WORDS,), np.dtype[np.int32]]
    with mlir_mod_ctx() as context:
        @device(AIEDevice.npu1_1col)
        def design():
            shim, target, observer = tile(0, 0), tile(0, 2), tile(0, 3)
            p13_pair = directory.name.startswith("p13_pair_")
            p13_half_other = directory.name.startswith("p13_half_other_")
            p13_other = p13_pair or p13_half_other
            p16_wrs = directory.name.startswith("p16_wrs_vunpack_vst_")
            p16_prm = directory.name.startswith(("p16_prm_bundle_", "p16_prm_nonshared_bundle_"))
            p16_cm = directory.name.startswith("p16_cm_")
            shared_initial = np.asarray(shared_initial_image(directory.name), dtype=np.uint32).view(np.int32)
            if p13_other:
                other_initial = np.full(WORDS, STORE_OLD, dtype=np.int32)
                shared = buffer(target, tensor, name="shared", address=0x8000,
                                initial_value=shared_initial)
                other_bank = buffer(target, tensor, name="other_bank", address=0xC000,
                                    initial_value=other_initial)
            else:
                shared = buffer(target, tensor, name="shared", initial_value=shared_initial)
            start = object_fifo("start", shim, target, 1, tensor)
            output = object_fifo("output", observer, shim, 1, tensor)
            obj = str(directory / "probe.o")
            probe_inputs = [tensor, tensor] if p13_other else [tensor]
            probe = external_func("control_target", inputs=probe_inputs, link_with=obj)
            observe = external_func("control_observer", inputs=[tensor, tensor], link_with=obj)

            @core(target)
            def target_core():
                start.acquire(ObjectFifoPort.Consume, 1)
                if p13_other:
                    probe(shared, other_bank)
                else:
                    probe(shared)
                start.release(ObjectFifoPort.Consume, 1)

            @core(observer)
            def observe_core():
                result = output.acquire(ObjectFifoPort.Produce, 1)
                observe(shared, result)
                output.release(ObjectFifoPort.Produce, 1)

            @runtime_sequence(tensor, tensor)
            def sequence(host_input, host_output):
                late_bus_enable = directory.name == "p17_st_tm_bus_late_enable_0"
                bus_disabled_probe = directory.name == "p17_st_tm_bus_off_0"
                if late_bus_enable or bus_disabled_probe:
                    npu_maskwrite32(column=0, row=2, address=0x32038, value=0, mask=1)
                else:
                    # lda.tm and st.tm require the target tile's processor bus access.
                    npu_maskwrite32(column=0, row=2, address=0x32038, value=1, mask=1)
                npu_dma_memcpy_nd(metadata=output, bd_id=0, mem=host_output,
                                  sizes=[1, 1, 1, WORDS])
                npu_dma_memcpy_nd(metadata=start, bd_id=1, mem=host_input,
                                  sizes=[1, 1, 1, WORDS])
                if late_bus_enable:
                    npu_write32(column=0, row=2, address=0x32038, value=1)
                dma_wait(output)
                npu_maskwrite32(column=0, row=2, address=0x32000, value=2, mask=3)

        design_path = directory / "probe.mlir"
        design_path.write_text(str(context.module))
    status = subprocess.run(
        ["aiecc", "--get-xclbin", "--get-npu-insts", "--xclbin-name=probe.xclbin",
         "--npu-insts-name=insts.bin", "--get-input-with-addresses", design_path],
        cwd=directory, env=os.environ, timeout=120,
    )
    if status.returncode:
        raise RuntimeError(f"aiecc failed with status {status.returncode}")


def dispatch_image(directory, output):
    import numpy as np
    import pyxrt

    insts = (directory / "insts.bin").read_bytes()
    fixture = (directory / "input.bin").read_bytes()
    device = pyxrt.device(0)
    xclbin = pyxrt.xclbin(str(directory / "probe.xclbin"))
    device.register_xclbin(xclbin)
    context = pyxrt.hw_context(device, xclbin.get_uuid())
    kernel = pyxrt.kernel(context, "MLIR_AIE")

    def buffer(index, data, flags):
        bo = pyxrt.bo(device, len(data), flags, kernel.group_id(index))
        np.frombuffer(bo.map(), dtype=np.uint8)[:len(data)] = np.frombuffer(data, dtype=np.uint8)
        bo.sync(pyxrt.xclBOSyncDirection.XCL_BO_SYNC_BO_TO_DEVICE, len(data), 0)
        return bo

    inst_bo = buffer(1, insts, pyxrt.bo.cacheable)
    in_bo = buffer(3, fixture, pyxrt.bo.host_only)
    out_bo = buffer(4, b"\xff" * BUFFER_LAYOUT.size, pyxrt.bo.host_only)
    run = pyxrt.run(kernel)
    for index, arg in enumerate((3, inst_bo, len(insts), in_bo, out_bo)):
        run.set_arg(index, arg)
    run.start()
    state = run.wait(2000)
    print(f"XRT state {state}", flush=True)
    if state != pyxrt.ert_cmd_state.ERT_CMD_STATE_COMPLETED:
        raise RuntimeError(f"XRT dispatch did not complete: {state}")
    out_bo.sync(pyxrt.xclBOSyncDirection.XCL_BO_SYNC_BO_FROM_DEVICE, BUFFER_LAYOUT.size, 0)
    output.write_bytes(memoryview(out_bo.map())[:BUFFER_LAYOUT.size])


def command(args, log, env, timeout=None):
    with log.open("wb") as output:
        return subprocess.run(args, cwd=log.parent, env=env, stdout=output,
                              stderr=subprocess.STDOUT, timeout=timeout).returncode


PACKET = re.compile(r"^\s*[a-f0-9]+: (?:[a-f0-9]{2} )+\s*(.*?)\s*$")


def packets(disassembly):
    region = disassembly.split("<test_begin>:", 1)[1].split("<test_end>:", 1)[0]
    return [match[1] for line in region.splitlines() if (match := PACKET.match(line))]


def verify_store_pair(case, linked):
    region = packets(linked)
    if len(region) != case.packets:
        raise RuntimeError(f"expected {case.packets} test packets, got {region}")
    asm = [[" ".join(op.replace("#0x0", "#0").split()) for op in packet.split(";")]
           for packet in region]
    if case.distance == 0:
        # Objdump orders instructions by encoding slot.
        valid = sorted(asm[0]) == sorted(case.store_pair)
    else:
        valid = (asm[0] == [case.store_pair[0]] and asm[-1] == [case.store_pair[1]]
                 and all(packet == ["nop"] for packet in asm[1:-1]))
    if not valid:
        raise RuntimeError(f"unexpected store pair or gap: {region}")


def build_case(case, directory, template, peano, env):
    directory.mkdir()
    source = directory / "probe.s"
    body = (
        ("    mov p4, p1\n" if case.store_pair else "") +
        "    mov p3, p0\n"
        "    mov p1, p3\n"
        "    padda [p1], #32\n"
        f"    movxm r5, #{STORE_OLD}\n"
        "    st r5, [p0, #16]\n"
        "    padda [p0], #16\n"
        f"    {case.body}\n"
        "    mov p0, p3\n"
    )
    preserve_state = set(case.preserve_state)
    state_init = "".join(f"    {instruction}\n" for register, instruction in STATE_INITIALIZERS
                          if register not in preserve_state)
    prepared_template = template.replace("STATE_INIT", state_init.rstrip())
    generated_source = prepared_template.replace("TARGET_BODY", body)
    verify_mov_immediate_ranges(generated_source, case.body)
    source.write_text(generated_source)
    fixture = [0] * WORDS
    require_zero_fixture(fixture)
    (directory / "input.bin").write_bytes(BUFFER_LAYOUT.pack(*fixture))

    asm_log = directory / "assembler.log"
    status = command([peano / "clang", "--target=aie2", "-c", source,
                      "-o", directory / "probe.o"], asm_log, env)
    if not case.expected and not case.observe_words:
        if status == 1 and "error: incorrect bundle" in asm_log.read_text():
            return
        raise RuntimeError(f"expected an incorrect bundle diagnostic; see {asm_log}")
    if status:
        raise RuntimeError(f"assembly failed; see {asm_log}")

    compile_log = directory / "compile.log"
    if command([sys.executable, __file__, "--compile-image", directory], compile_log, env):
        raise RuntimeError(f"image compilation failed; see {compile_log}")
    project = directory / "probe.mlir.prj"
    tested, = project.glob("elfs_main_core_0_2/*.elf")
    observer, = project.glob("elfs_main_core_0_3/*.elf")
    for binary, name in ((directory / "probe.o", "probe.dis"), (tested, "linked.dis"),
                         (observer, "observer.dis")):
        log = directory / name
        if command([peano / "llvm-objdump", "-dr", binary], log, env, timeout=20):
            raise RuntimeError(f"disassembly failed; see {log}")
        if name != "probe.dis":
            verify_linked_abi(__file__, source, log.read_text())

    physical = (directory / "input_with_addresses.mlir").read_text()
    buffer_bases = physical_buffer_bases(physical)
    shared_base = buffer_bases["shared"]
    pointer_offsets = []
    for register, buffer_name in case.pointer_buffers:
        if buffer_name not in buffer_bases:
            raise RuntimeError(f"physical MLIR has no buffer named {buffer_name}")
        pointer_offsets.append((register, buffer_bases[buffer_name] - shared_base))

    linked = (directory / "linked.dis").read_text()
    verify_memory_accesses(linked, shared_base=shared_base,
                           vector_exemptions=case.vector_exemptions,
                           initial_pointer_offsets=pointer_offsets)
    verify_register_aliases(linked, exemptions=case.register_alias_exemptions)
    verify_control_flow(linked)
    exits = [line for line in physical.splitlines() if "aie.masterset" in line]
    if not exits or any("keep_pkt_header = true" not in line for line in exits):
        raise RuntimeError("missing keep_pkt_header = true on a packet route")
    sequence = physical.split("aie.runtime_sequence", 1)[1].split("aie.shim_dma_allocation", 1)[0]
    wait_op = re.search(r"aiex\.npu\.dma_wait \{symbol = @output__shim_alloc\}", sequence)
    reset = sequence.find("aiex.npu.maskwrite32(%c204800_i32")
    if not wait_op or reset < wait_op.end():
        raise RuntimeError("tested-core reset must follow the observer output DMA wait")
    call = linked.split(f"<{KERNEL}>:", 1)[0]
    target = rf"R_AIE_(?:0|1|3|8)\s+{KERNEL}\b"
    if not re.search(target, call):
        raise RuntimeError("target call is missing")
    if case.store_pair:
        verify_store_pair(case, linked)
    observer_text = (directory / "observer.dis").read_text()
    if f"<{OBSERVER}>:" not in observer_text:
        raise RuntimeError("missing independent readback function")


def check_device(ready_file):
    if not ready_file.is_file():
        raise RuntimeError(f"waiting for NPU handoff file: {ready_file}")
    if not DEVICE.is_char_device():
        raise RuntimeError(f"NPU device unavailable: {DEVICE}")
    status = subprocess.run(["fuser", "-v", str(DEVICE)], capture_output=True,
                            text=True, timeout=5)
    if status.returncode != 1 or status.stdout.strip() or status.stderr.strip():
        raise RuntimeError(f"NPU occupancy check failed: {status.stdout} {status.stderr}")


def run_case(case, directory, repeat, env, ready_file, writer):
    check_device(ready_file)
    output = directory / f"output_{repeat}.bin"
    log = directory / f"run_{repeat}.log"
    try:
        status = command([sys.executable, __file__, "--dispatch-image", directory, output],
                         log, env, timeout=60)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"dispatch exceeded 60 s; see {log}") from exc
    if status:
        raise RuntimeError(f"dispatch failed; see {log}")
    xrt_match = re.search(r"XRT state (.+)", log.read_text())
    xrt_state = xrt_match.group(1) if xrt_match else ""

    words = BUFFER_LAYOUT.unpack(output.read_bytes())
    try:
        require_completion_marker(words, COMPLETION_MARKER)
    except ProbeCheckError:
        writer.writerow((case.probe, case.variant, case.distance, case.conflict_slot, repeat,
                         "completion marker", f"0x{words[3]:08x}", "", "", "",
                         "INCOMPLETE", f"0x{words[3]:08x}", xrt_state))
        raise RuntimeError(
            f"completion marker missing for {case.name}; stop the batch and run "
            "acq_control health check before any further dispatch")
    try:
        verify_sentinel_words(words, initial_image=shared_initial_image(case.name),
                              allowed_words=case.written_words)
    except ProbeCheckError as exc:
        raise RuntimeError(f"{exc}; stop and run acq_control health check before any further dispatch") from exc
    start, end, cycles = words[OUTPUT_BASE_WORD:OUTPUT_BASE_WORD + 3]
    timing_ok = (not case.timed or
                 cycles == case.cycles == ((end - start) & 0xFFFFFFFF))
    if case.store_pair:
        actual = words[case.output_word:case.output_word + case.observe_words]
        timer_consistent = cycles == ((end - start) & 0xFFFFFFFF)
        verdict = "OBSERVE"
        if not timer_consistent:
            verdict = "TIMER_MISMATCH"
        elif case.probe == "P-16" and case.timed and cycles != case.cycles:
            verdict = "TIMER_MISMATCH"
        writer.writerow((case.probe, case.variant, case.distance, "", repeat,
                         "observe only", " ".join(f"0x{value:08x}" for value in actual),
                         start, end, cycles, verdict, f"0x{words[3]:08x}", xrt_state))
        if verdict != "OBSERVE":
            print(f"{case.name} run {repeat}: {verdict}, marker 0x{words[3]:08x}",
                  file=sys.stderr)
        return cycles, (actual,), verdict == "OBSERVE"
    observed = []
    passed = True
    offset = case.output_word
    for index, expected in enumerate(case.expected):
        actual = words[offset:offset + len(expected)]
        observed.append(actual)
        offset += len(expected)
        distance = index + 4 if case.conflict_slot is not None else case.distance
        row_ok = timing_ok and actual == expected
        writer.writerow((case.probe, case.variant, distance, case.conflict_slot, repeat,
                         " ".join(f"0x{value:08x}" for value in expected),
                         " ".join(f"0x{value:08x}" for value in actual), start, end, cycles,
                         "PASS" if row_ok else "FAIL", "", xrt_state))
        if not row_ok:
            print(f"{case.name} run {repeat} at {distance} FAIL: "
                  f"values {actual} vs {expected}, cycles {cycles} vs {case.cycles}",
                  file=sys.stderr)
        passed &= row_ok
    if case.observe_words:
        actual = words[offset:offset + case.observe_words]
        observed.append(actual)
        verdict = "OBSERVE" if timing_ok else "FAIL"
        writer.writerow((case.probe, case.variant, case.distance, case.conflict_slot, repeat,
                         "observe only", " ".join(f"0x{value:08x}" for value in actual),
                         start, end, cycles, verdict,
                         f"0x{words[3]:08x}" if case.probe == "P-16" else "", xrt_state))
        if not timing_ok:
            passed = False
    return cycles, tuple(observed), passed


def summary(probe, results):
    # Use the first dispatch of each case for the headline. All repeats are checked.
    def first_seen(variant, value):
        distances = [case.distance for case, (_, values, _) in results.items()
                     if case.variant == variant and values[0][0] == value]
        return min(distances, default="-")

    def describe(values):
        return "/".join(map(str, sorted(set(values)))) or "-"

    if probe == "P-06":
        first = [next((k for k, sample in enumerate(values, 4)
                       if all(lane == LOAD_NEW for lane in sample)), "-")
                 for _, values, _ in results.values()]
        separate = [cycles for case, (cycles, _, _) in results.items()
                    if case.variant.endswith("_separate")]
        same = [cycles for case, (cycles, _, _) in results.items()
                if case.variant.endswith("_same")]
        return f"first k={describe(map(str, first))}, cycles same/separate={describe(same)}/{describe(separate)}"
    if probe == "P-07":
        distances = "/".join(str(first_seen(variant, new))
                             for variant, _, _, _, _, new, _ in P07_SCAN)
        ports = {case.variant: values[0] for case, (_, values, _) in results.items()
                 if case.distance == 1}
        return (f"first d={distances}, port same={ports.get('port_same', '-')}, "
                f"different={ports.get('port_different', '-')}")
    if all(case.store_pair for case in results):
        return f"{len(results)} store pairs observed"
    distances = "/".join(str(first_seen(variant, new)) for variant, new, _ in P13_SCAN)
    return f"first d={distances}, first full-word RMW d={first_seen('rmw', RMW_WORD)}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compile-only", action="store_true", help="build and check images offline")
    parser.add_argument("--case", default="*", help="select cases by shell glob (e.g. 'p06_*')")
    parser.add_argument("--repeat", type=int, default=3, help="dispatches per case (default: 3)")
    parser.add_argument("--ready-file", type=Path,
                        help="require this handoff file before every dispatch")
    parser.add_argument("--self-test", action="store_true",
                        help="exercise static probe checks with known unsafe patterns")
    parser.add_argument("--self-test-disassembly", type=Path,
                        help="linked.dis for replaying a real unsafe vector-store setup")
    args = parser.parse_args()
    if args.self_test:
        shared_base = None
        if args.self_test_disassembly is not None:
            physical_path = args.self_test_disassembly.with_name("input_with_addresses.mlir")
            if not physical_path.is_file():
                parser.error(f"missing physical MLIR next to {args.self_test_disassembly}")
            bases = physical_buffer_bases(physical_path.read_text())
            shared_base = bases["shared"]
        print(f"probe checks self-test passed ({run_probe_check_self_test(args.self_test_disassembly, shared_base=shared_base)} checks)")
        return 0
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    if not args.compile_only and args.ready_file is None:
        parser.error("pass --ready-file before dispatching to the NPU")
    selected = [case for case in cases() if fnmatchcase(case.name, args.case)]
    if not selected:
        parser.error("no matching cases")
    if not args.compile_only:
        unboardable = [case.name for case in selected if not case.boardable]
        if unboardable:
            parser.error("selected case(s) intentionally do not complete and are compile-only: " +
                         ", ".join(unboardable))
    try:
        require_environment()
    except ProbeCheckError as exc:
        parser.error(str(exc))
    peano = Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin"

    directory = Path(tempfile.mkdtemp(prefix="run-", dir=BUILD))
    env = dict(os.environ, NPU2="0", PYTHONDONTWRITEBYTECODE="1",
               NPU_CACHE_HOME=str(directory / "cache"), TMPDIR=str(directory / "tmp"))
    Path(env["TMPDIR"]).mkdir()
    template = (HERE / "pipeline_verified_flow.s").read_text()
    runnable = [case for case in selected if case.expected or case.observe_words]
    print(f"{directory} ({len(runnable)} runnable, {len(selected) - len(runnable)} bundle checks)",
          flush=True)
    build_failures = []
    for case in selected:
        try:
            build_case(case, directory / case.name, template, peano, env)
        except (OSError, RuntimeError, ValueError, IndexError) as exc:
            print(f"{case.probe} FAIL ({case.name}): {exc}", file=sys.stderr)
            build_failures.append((case.name, str(exc)))
    if build_failures:
        print(f"Offline build/static checks failed for {len(build_failures)} case(s):",
              file=sys.stderr)
        for name, reason in build_failures:
            print(f"  {name}: {reason}", file=sys.stderr)
        return 1
    if args.compile_only:
        print("Offline build and packet checks passed")
        return 0

    results = {}
    failed = set()
    with (directory / "results.csv").open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(("probe", "variant", "distance", "conflict_slot", "run_id", "expected",
                         "observed", "timer_start", "timer_end", "cycles", "verdict",
                         "completion_marker", "xrt_state"))
        for case in selected:
            if not case.expected and not case.observe_words:
                writer.writerow((case.probe, case.variant, case.distance, "", "", "", "",
                                 "", "", "", "assembler rejected", "", ""))
                continue
            try:
                for repeat in range(1, args.repeat + 1):
                    result = run_case(case, directory / case.name, repeat, env,
                                      args.ready_file, writer)
                    results.setdefault(case, result)
                    if not result[2]:
                        failed.add(case.probe)
                        print(f"Stopping after the first invalid readback: {case.name}",
                              file=sys.stderr, flush=True)
                        break
            except (OSError, RuntimeError, struct.error, subprocess.TimeoutExpired) as exc:
                print(f"{case.name} run {repeat}: {exc}", file=sys.stderr)
                failed.update(item.probe for item in runnable[runnable.index(case):])
                break
            if case.probe in failed:
                break
    for probe in dict.fromkeys(case.probe for case in selected):
        probe_results = {case: result for case, result in results.items() if case.probe == probe}
        status = "FAIL" if probe in failed else "PASS"
        detail = summary(probe, probe_results) if probe_results else "bundle checks only"
        if probe in failed and not probe_results:
            detail = "no observations"
        print(f"{probe} {status} {detail}")
    return int(bool(failed))


if __name__ == "__main__":
    if sys.argv[1:2] != ["--self-test"]:
        try:
            require_environment()
        except ProbeCheckError as exc:
            print(str(exc), file=sys.stderr)
            raise SystemExit(2)
    if sys.argv[1:2] == ["--compile-image"]:
        compile_image(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["--dispatch-image"]:
        dispatch_image(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise SystemExit(main())
