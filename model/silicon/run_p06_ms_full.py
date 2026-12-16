#!/usr/bin/env python3
"""Offline builder and bounded runner for MS backpressure in P-06."""
import argparse
import csv
import os
from pathlib import Path
from fnmatch import fnmatchcase
import json
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

from p06_ms_checks import (
    ProbeCheckError, physical_buffer_bases, require_completion_marker, require_environment,
    require_zero_fixture, verify_all_delay_slots, verify_control_flow,
    verify_gate_lock_binding, verify_memory_accesses, verify_register_aliases,
    verify_sentinel_words, verify_callee_saved_registers, verify_rel_value_after_calls,
    verify_stack_frames,
)
from run_pipeline_hazards import BUFFER_LAYOUT, DEVICE, PACKET, WORDS, command

HERE = Path(__file__).resolve().parent
BUILD = Path("/tmp/aie2_p06_ms_iter2_stack_build")
REFERENCE_BUILD = Path("/tmp/aie2_p06_ms_iter1_build/run-i29azexi")
STATE_INITIALIZERS = (
    ("s0", "mov s0, #0"), ("s1", "mov s1, #0"),
    ("s2", "mov s2, #0"), ("s3", "mov s3, #0"),
    ("crVaddSign", "mov crVaddSign, #0"), ("crF2FMask", "mov crF2FMask, #0"),
    ("crF2IMask", "mov crF2IMask, #0"), ("crFPMask", "mov crFPMask, #0"),
    ("crMCDEn", "mov crMCDEn, #1"), ("crPackSign", "mov crPackSign, #0"),
    ("crRnd", "mov crRnd, #0"), ("crSCDEn", "mov crSCDEn, #1"),
    ("crSRSSign", "mov crSRSSign, #0"), ("crSat", "mov crSat, #0"),
    ("crUPSSign", "mov crUPSSign, #0"), ("crUnpackSign", "mov crUnpackSign, #0"),
    ("lc", "movx lc, #0"),
)
CASES = {f"p06_ms_{load}_{distance}_{stall}": (load == "vlda", distance, stall == "stall")
         for load in ("lda", "vlda") for distance in (6, 7)
         for stall in ("stall", "control")}
CASE_MODES = {name: ("legacy", 0) for name in CASES}
for _load in ("lda", "vlda"):
    for _j in range(1, 9):
        _name = f"p06_ms_scan_{_load}_j{_j}"
        CASES[_name] = (_load == "vlda", 8, True)
        CASE_MODES[_name] = ("scan", _j)
        if _load == "lda" and _j == 1:
            CASES[f"{_name}_control"] = (False, 8, False)
            CASE_MODES[f"{_name}_control"] = ("scan", _j)
for _j in range(1, 9):
    for _load in ("lda", "vlda"):
        for _distance in (6, 7):
            _name = f"p06_ms_cross_{_load}_j{_j}_d{_distance}_stall"
            CASES[_name] = (_load == "vlda", _distance, True)
            CASE_MODES[_name] = ("cross", _j)
            if _load == "lda":
                _control = f"p06_ms_cross_lda_j{_j}_d{_distance}_control"
                CASES[_control] = (False, _distance, False)
                CASE_MODES[_control] = ("cross", _j)
    if _j > 1:
        _verify = f"p06_ms_cross_lda_j{_j-1}_d6_preceding"
        CASES[_verify] = (False, 6, True)
        CASE_MODES[_verify] = ("cross", _j - 1)
INITIAL = 0x5EADBEEF
OUTPUT_SENTINEL = 0xDEADBEEF
COMPLETION = 0x5A172E0F
BREADCRUMBS = (0x5A170001, 0x5A170002, 0x5A170003)
FILL_LIMIT = 64
DRAIN_LIMIT = 1024
LADDER = ("p06_ms_observer_only", "p06_ms_target_done", "p06_ms_single_word",
          "p06_ms_bounded_fill", "p06_ms_control_window", "p06_ms_terminator")
STAGE_IDS = {name: index + 1 for index, name in enumerate(LADDER)}
MEASURE_CASES = tuple(CASES)
END_MARKERS = {name: 0x5EF0 + index for index, name in enumerate(CASES)}
END_MARKERS.update({name: 0x5E00 + stage for name, stage in STAGE_IDS.items()})
WORD_PREFLIGHT, WORD_N, WORD_DRAIN_COUNT = 47, 50, 51
WORD_FIRST, WORD_LAST, WORD_TERMINATOR, WORD_FULL = 52, 53, 54, 55
WORD_MS_FIRST, WORD_MS_FAIL, WORD_MS_FULL, WORD_SEQUENCE_ERRORS = 56, 57, 58, 59
WORD_MARKER, WORD_TIMER_START, WORD_TIMER_END, WORD_TIMER_CYCLES = 40, 41, 42, 43
WORD_BREADCRUMBS = (44, 45, 46)
WORD_FILL_BREADCRUMB, WORD_FILL_START, WORD_FILL_END, WORD_FILL_CYCLES = 48, 61, 62, 63
LADDER_COMPLETION = {name: 0x5A1A0000 + stage for name, stage in STAGE_IDS.items()}
LADDER_OBSERVER = {name: 0x5A180000 + stage for name, stage in STAGE_IDS.items()}
LADDER_TARGET = {name: 0x5A190000 + stage for name, stage in STAGE_IDS.items()}
LADDER_BREADCRUMBS = {
    name: tuple(0x5A1B0000 + STAGE_IDS[name] * 4 + i for i in range(3))
    for name in LADDER
}
FIELDS = ("dispatch_order", "timestamp_utc", "case", "run", "xrt", "status", "preflight", "n", "drain_count",
          "first", "last", "terminator", "full", "srMS0_first", "srMS0_fail",
          "srMS0_full", "sequence_errors", "consumer", "timer_start", "timer_end",
          "cycles", "fill_start", "fill_end", "fill_cycles", "marker", "breadcrumbs",
          "health", "kernel_log", "classification")
MEASUREMENT_TARGET_FUNCTIONS = ("p06_probe",)
MEASUREMENT_OBSERVER_FUNCTIONS = (
    "p06_observer_syncpoint", "p06_observer_preflight", "p06_observer_delay",
    "p06_observer_mutate", "p06_observe")
LADDER_TARGET_FUNCTIONS = ("p06_ms_ladder_target",)
LADDER_OBSERVER_FUNCTIONS = (
    "p06_ms_ladder_preflight", "p06_ms_ladder_delay", "p06_ms_ladder_mutate",
    "p06_ms_ladder_observe")


def emit_design(directory, case):
    from aie.dialects.aie import (AIEDevice, LockAction, ObjectFifoPort, WireBundle,
                                  buffer, core, device, external_func, flow, lock,
                                  object_fifo, tile, use_lock)
    from aie.dialects.aiex import dma_wait, npu_dma_memcpy_nd, npu_maskwrite32, runtime_sequence
    from aie.extras.context import mlir_mod_ctx
    import numpy as np

    tensor = np.ndarray[(WORDS,), np.dtype[np.int32]]
    with mlir_mod_ctx() as context:
        @device(AIEDevice.npu1_1col)
        def design():
            shim, target, observer = tile(0, 0), tile(0, 2), tile(0, 3)
            vector = CASES[case][0]
            image = [INITIAL] * WORDS
            image[8:16] = [0x10203040 + i * 0x01010101 for i in range(8)] if vector else [0x11223344] + [INITIAL] * 7
            image[16:24] = [0x55667788 + i * 0x01010101 for i in range(8)] if vector else [0x55667788] + [INITIAL] * 7
            if vector:
                image[24:32] = [0xA0B00000 + i for i in range(8)]
            shared = buffer(target, tensor, name="shared", mem_bank=1,
                            initial_value=np.asarray(image, dtype=np.uint32).view(np.int32))
            gate = lock(target, lock_id=15, init=0, sym_name="observer_gate")
            output = object_fifo("p06_output", observer, shim, 1, tensor)
            start = object_fifo("start", shim, observer, 1, tensor)
            flow(target, WireBundle.Core, 0, observer, WireBundle.Core, 0)
            obj = str(directory / "probe.o")
            probe = external_func("p06_probe", inputs=[tensor], link_with=obj)
            sync = external_func("p06_observer_syncpoint", inputs=[], link_with=obj)
            preflight = external_func("p06_observer_preflight", inputs=[tensor], link_with=obj)
            mutate = external_func("p06_observer_mutate", inputs=[tensor], link_with=obj)
            delay = external_func("p06_observer_delay", inputs=[], link_with=obj)
            observe = external_func("p06_observe", inputs=[tensor, tensor], link_with=obj)

            @core(target)
            def target_core():
                probe(shared)

            @core(observer)
            def observer_core():
                start.acquire(ObjectFifoPort.Consume, 1)
                result = output.acquire(ObjectFifoPort.Produce, 1)
                preflight(shared)
                use_lock(gate, LockAction.Release, value=1)
                sync()
                delay()
                mutate(shared)
                sync()
                observe(shared, result)
                output.release(ObjectFifoPort.Produce, 1)
                start.release(ObjectFifoPort.Consume, 1)

            @runtime_sequence(tensor, tensor)
            def sequence(host_input, host_output):
                for row in (2, 3):
                    npu_maskwrite32(column=0, row=row, address=0x32038, value=1, mask=1)
                npu_dma_memcpy_nd(metadata=output, bd_id=0, mem=host_output,
                                  sizes=[1, 1, 1, WORDS])
                npu_dma_memcpy_nd(metadata=start, bd_id=1, mem=host_input,
                                  sizes=[1, 1, 1, WORDS])
                dma_wait(output)
        print(context.module)


def emit_ladder_design(directory, stage):
    from aie.dialects.aie import (AIEDevice, LockAction, ObjectFifoPort, WireBundle,
                                  buffer, core, device, external_func, flow, lock,
                                  object_fifo, tile, use_lock)
    from aie.dialects.aiex import dma_wait, npu_dma_memcpy_nd, npu_maskwrite32, runtime_sequence
    from aie.extras.context import mlir_mod_ctx
    import numpy as np

    tensor = np.ndarray[(WORDS,), np.dtype[np.int32]]
    stage_id = STAGE_IDS[stage]
    with mlir_mod_ctx() as context:
        @device(AIEDevice.npu1_1col)
        def design():
            shim, target, observer = tile(0, 0), tile(0, 2), tile(0, 3)
            image = [0] * WORDS
            image[8] = 0x11223344
            image[16] = 0x55667788
            image[32] = 0xA5A55A5A
            shared = buffer(target, tensor, name="shared", mem_bank=1,
                            initial_value=np.asarray(image, dtype=np.uint32).view(np.int32))
            gate = lock(target, lock_id=15, init=0, sym_name="observer_gate")
            output = object_fifo("p06_output", observer, shim, 1, tensor)
            start = object_fifo("start", shim, observer, 1, tensor)
            flow(target, WireBundle.Core, 0, observer, WireBundle.Core, 0)
            obj = str(directory / "probe.o")
            if stage_id >= 2:
                target_fn = external_func("p06_ms_ladder_target", inputs=[tensor], link_with=obj)
                @core(target)
                def target_core():
                    target_fn(shared)
            preflight = external_func("p06_ms_ladder_preflight", inputs=[tensor], link_with=obj)
            delay = external_func("p06_ms_ladder_delay", inputs=[], link_with=obj)
            mutate = external_func("p06_ms_ladder_mutate", inputs=[tensor], link_with=obj)
            observe = external_func("p06_ms_ladder_observe", inputs=[tensor, tensor], link_with=obj)

            @core(observer)
            def observer_core():
                start.acquire(ObjectFifoPort.Consume, 1)
                result = output.acquire(ObjectFifoPort.Produce, 1)
                preflight(shared)
                if stage_id >= 2:
                    use_lock(gate, LockAction.Release, value=1)
                delay()
                mutate(shared)
                observe(shared, result)
                output.release(ObjectFifoPort.Produce, 1)
                start.release(ObjectFifoPort.Consume, 1)

            @runtime_sequence(tensor, tensor)
            def sequence(host_input, host_output):
                for row in (2, 3):
                    npu_maskwrite32(column=0, row=row, address=0x32038, value=1, mask=1)
                npu_dma_memcpy_nd(metadata=output, bd_id=0, mem=host_output,
                                  sizes=[1, 1, 1, WORDS])
                npu_dma_memcpy_nd(metadata=start, bd_id=1, mem=host_input,
                                  sizes=[1, 1, 1, WORDS])
                dma_wait(output)
        print(context.module)


def ladder_source(stage):
    stage_id = STAGE_IDS[stage]
    initializers = "\n".join(f"    {op}" for _, op in STATE_INITIALIZERS)
    src = (HERE / "p06_ms_ladder.s").read_text()
    replacements = {
        "P06_VARIANT": str(stage_id),
        "P06_END_MARKER": str(END_MARKERS[stage]),
        "P06_COMPLETION_MARKER": hex(LADDER_COMPLETION[stage]),
        "P06_OBSERVER_MARKER": hex(LADDER_OBSERVER[stage]),
        "P06_TARGET_MARKER": hex(LADDER_TARGET[stage]),
        "P06_BREADCRUMB_0": hex(LADDER_BREADCRUMBS[stage][0]),
        "P06_BREADCRUMB_1": hex(LADDER_BREADCRUMBS[stage][1]),
        "P06_BREADCRUMB_2": hex(LADDER_BREADCRUMBS[stage][2]),
    }
    src = src.replace("P06_STATE_INIT", initializers)
    for key, value in replacements.items():
        src = src.replace(key, value)
    return src


def verify_ms_nb_encoding(disassembly):
    """Require an encoded nonblocking MS scalar write as decoded by objdump."""
    line = next((line for line in disassembly.splitlines() if "mov.nb" in line.lower()), "")
    if not re.search(r"[0-9a-f]{2} [0-9a-f]{2} [0-9a-f]{2} [0-9a-f]{2}\s+mov\.nb\s+ms, r9", line, re.I):
        raise ValueError("objdump is missing encoded mov.nb ms, r9")


def verify_core_flow(physical):
    """Require the dedicated target Core to observer Core channel and keep FIFO paths."""
    target = physical.partition("aie.switchbox(%tile_0_2) {")[2].partition("}")[0]
    observer = physical.partition("aie.switchbox(%tile_0_3) {")[2].partition("}")[0]
    target_edges = set(re.findall(r"aie\.connect<(\w+) : (\d+), (\w+) : (\d+)>", target))
    observer_edges = set(re.findall(r"aie\.connect<(\w+) : (\d+), (\w+) : (\d+)>", observer))
    outgoing = {(src, channel): (dst, out) for src, channel, dst, out in target_edges}
    incoming = {(src, channel): (dst, out) for src, channel, dst, out in observer_edges}
    core_edge = next(((channel, output) for (src, channel), (dst, output) in outgoing.items()
                      if src == "Core" and dst == "North"), None)
    if core_edge is None or incoming.get(("South", core_edge[1])) != ("Core", "0"):
        raise ValueError("target Core flow does not terminate at observer Core")
    if ("DMA", "0", "South", "0") not in observer_edges or ("South", "3", "DMA", "0") not in observer_edges or ("South", "1", "North", "3") not in target_edges:
        raise ValueError("Core flow overlaps a start/output route")


def verify_no_reset_write(physical):
    for match in re.finditer(r"aiex\.npu\.maskwrite32\(%c(\d+)_i32", physical):
        if int(match.group(1)) == 0x32000:
            raise ValueError("runtime includes forbidden row 2 reset write 0x32000")


def verify_bounded_drain(disassembly):
    body = disassembly.partition("<p06_drain_begin>:")[2].partition("<p06_drain_end>:")[0]
    required = ("mov.nb r7, ss", "mov r8, srss0", "add r12, r12, #-0x1", "jnz r12,")
    normalized = re.sub(r"\s+", " ", body.lower())
    if not all(token in normalized for token in required):
        raise ValueError("observer drain lacks nonblocking read, status check, or 256-read bound")
    if "movxm r12, #0x400" not in normalized:
        raise ValueError("observer drain bound is not 1024 iterations")


def verify_bounded_observer_delay(disassembly):
    body = disassembly.partition("<p06_delay_begin>:")[2].partition("<p06_delay_end>:")[0]
    normalized = re.sub(r"\s+", " ", body.lower())
    if ("movxm r12, #0x2000" not in normalized or "add r12, r12, #-0x1" not in normalized
            or "jnz r12," not in normalized):
        raise ValueError("observer delay does not implement the fixed 8192-iteration bound")


def verify_observer_does_not_wait(physical, target, observer):
    if re.search(r"aie\.lock\(%tile_0_2,\s*13\)|sym_name\s*=\s*\"ms_full\"", physical):
        raise ValueError("observer-wait lock 13 is still declared in the design")
    if re.search(r"use_lock\(%ms_full", physical):
        raise ValueError("observer still waits on the target full lock")
    if re.search(r"\brel\s+#0x3d|\bacq\s+#0xd", target + "\n" + observer, re.I):
        raise ValueError("linked code still uses the target-to-observer lock 13 handshake")


def verify_fill_progress(target):
    for pattern, label in (
        (r"lda\.tm\s+r20,\s*\[p2\]", "fill start timer"),
        (r"lda\.tm\s+r21,\s*\[p2\]", "fill end timer"),
        (r"st\s+r20,\s*\[p7,\s*#(?:0x54|84)\]", "fill start word 61"),
        (r"st\s+r21,\s*\[p7,\s*#(?:0x58|88)\]", "fill end word 62"),
        (r"st\s+r22,\s*\[p7,\s*#(?:0x5c|92)\]", "fill duration word 63"),
        (r"movxm\s+r23,\s*#0x5a170004", "fill completion breadcrumb"),
        (r"st\s+r23,\s*\[p7,\s*#(?:0x20|32)\]", "fill completion breadcrumb store"),
    ):
        if not re.search(pattern, target, re.I):
            raise ValueError(f"missing {label}")


def verify_status_masks(target, observer):
    if not re.search(r"mov\s+r3,\s*#(?:0x1|1)", target, re.I):
        raise ValueError("srMS0 success mask must be bit 0 (1)")
    if not re.search(r"and\s+r\d+,\s*r12,\s*r3", target, re.I):
        raise ValueError("srMS0 value must be checked with the bit 0 mask")
    if not re.search(r"mov\s+r3,\s*#(?:0x2|2)", observer, re.I):
        raise ValueError("srSS0 success mask must be bit 1 (2)")
    if not re.search(r"and\s+r8,\s*r8,\s*r3", observer, re.I):
        raise ValueError("srSS0 value must be checked with the bit 1 mask")


def verify_ms_diagnostics(target, observer):
    for offset in (64, 68, 72):
        if not re.search(rf"st\s+r12,\s*\[p7,\s*#(?:0x{offset:x}|{offset})\]", target, re.I):
            raise ValueError(f"missing raw srMS0 diagnostic at shared word {40 + offset // 4}")
    if not re.search(r"eq\s+r(?:0|8),\s*r7,\s*r10", observer, re.I):
        raise ValueError("observer does not compare each payload sequence number")
    if not re.search(r"add\s+r15,\s*r15,\s*#(?:0x1|1)", observer, re.I):
        raise ValueError("observer does not count sequence mismatches")
    if not re.search(r"eq\s+r(?:0|8),\s*r11,\s*r1", observer, re.I):
        raise ValueError("observer does not gate first-word capture on count one")


def verify_test_window(disassembly, *, vector, distance, stall, mode="legacy", j=0):
    body = disassembly.split("<test_begin>:", 1)[1].split("<test_end>:", 1)[0]
    packets = [m[1] for line in body.splitlines() if (m := PACKET.match(line))]
    load = r"vlda\s+wl0,\s*\[p5,\s*#(?:0x20|32)\]" if vector else r"lda\s+r6,\s*\[p5,\s*#(?:0x20|32)\]"
    consumer = r"vst\s+wl0,\s*\[p6,\s*#(?:0x0|0)\]" if vector else r"st\s+r6,\s*\[p6,\s*#(?:0x0|0)\]"
    ms = r"mov\s+ms,\s*r2" if stall else "nop"
    if mode == "legacy":
        expected = [load, ms] + ["nop"] * (distance - 2) + [consumer]
    else:
        expected = [ms] + ["nop"] * (j - 1) + [load]
        expected += ["nop"] * (7 if mode == "scan" else distance - 1) + [consumer]
    if len(packets) != len(expected) or any(not re.fullmatch(p, actual, re.I)
                                             for p, actual in zip(expected, packets)):
        raise ValueError(f"unexpected test packets {packets}")


def verify_image(directory, case):
    vector, distance, stall = CASES[case]
    mode, j = CASE_MODES[case]
    target = (directory / "linked_2.dis").read_text()
    observer = (directory / "linked_3.dis").read_text()
    physical = (directory / "input_with_addresses.mlir").read_text()
    verify_callee_saved_registers(target, MEASUREMENT_TARGET_FUNCTIONS)
    verify_callee_saved_registers(observer, MEASUREMENT_OBSERVER_FUNCTIONS)
    verify_rel_value_after_calls(observer, callee_names=MEASUREMENT_OBSERVER_FUNCTIONS)
    verify_no_reset_write(physical)
    verify_test_window(target, vector=vector, distance=distance, stall=stall,
                       mode=mode, j=j)
    if not re.search(r"mov\.nb\s+ms,", target, re.I) or not re.search(r"mov\s+r12,\s*srms0", target, re.I):
        raise RuntimeError("fill loop lacks mov.nb ms/srMS0")
    verify_status_masks(target, observer)
    verify_ms_diagnostics(target, observer)
    if re.search(r"st\s+r7,\s*\[p4\].*#4", observer, re.I):
        raise RuntimeError("drain writes payload past the output buffer")
    verify_ms_nb_encoding(target)
    verify_core_flow(physical)
    verify_bounded_drain(observer)
    verify_bounded_observer_delay(observer)
    verify_fill_progress(target)
    verify_observer_does_not_wait(physical, target, observer)
    try:
        bases = physical_buffer_bases(physical)
        verify_memory_accesses(target, shared_base=bases["shared"], start_label="probe_body_begin",
                               end_label="probe_body_end", function_label="p06_probe")
        verify_register_aliases(target, body_start="probe_body_begin", test_start="test_begin",
                                test_end="test_end", function_label="p06_probe")
        verify_control_flow(target)
        verify_all_delay_slots(target)
        verify_all_delay_slots(observer)
        verify_gate_lock_binding(physical, target, observer)
    except (ProbeCheckError, KeyError) as exc:
        raise RuntimeError(f"static check failed: {exc}") from exc


def build_case(case, directory, peano, env, reference_build=None):
    directory.mkdir()
    vector, distance, stall = CASES[case]
    mode, j = CASE_MODES[case]
    initializers = "\n".join(f"    {op}" for _, op in STATE_INITIALIZERS)
    src = (HERE / "p06_ms_full.s").read_text()
    src = (f".set P06_VECTOR, {int(vector)}\n.set P06_DISTANCE, {distance}\n"
           f".set P06_STALL, {int(stall)}\n.set P06_MODE, {('legacy', 'scan', 'cross').index(mode)}\n"
           f".set P06_J, {j}\n.set P06_END_MARKER, {END_MARKERS[case]}\n" +
           src.replace("P06_STATE_INIT", initializers).replace("P06_GATE_LOCK", "63")
              .replace("P06_DISTANCE-2", str(distance - 2)).replace("P06_END_MARKER", str(END_MARKERS[case])))
    asm = directory / "probe.s"
    asm.write_text(src)
    fixture = [0] * WORDS
    require_zero_fixture(fixture)
    (directory / "input.bin").write_bytes(BUFFER_LAYOUT.pack(*fixture))
    design = directory / "probe.mlir"
    if command([sys.executable, __file__, "--emit-design", directory, case], design, env, timeout=30):
        raise RuntimeError(f"MLIR generation failed: {design}")
    if command([peano / "clang", "--target=aie2", "-c", asm, "-o", directory / "probe.o"],
               directory / "assembler.log", env, timeout=20):
        raise RuntimeError(f"assembly failed: {directory / 'assembler.log'}")
    if command(["aiecc", "--get-xclbin", "--get-npu-insts", "--xclbin-name=probe.xclbin",
                "--npu-insts-name=insts.bin", "--get-input-with-addresses", design],
               directory / "compile.log", env, timeout=120):
        raise RuntimeError(f"compile failed: {directory / 'compile.log'}")
    for row in (2, 3):
        elf, = (directory / "probe.mlir.prj").glob(f"elfs_main_core_0_{row}/*.elf")
        if command([peano / "llvm-objdump", "-dr", elf], directory / f"linked_{row}.dis", env, timeout=20):
            raise RuntimeError("objdump failed")
    verify_image(directory, case)
    if reference_build is not None:
        reference = reference_build / case / "linked_2.dis"
        if not reference.is_file():
            raise ValueError(f"reference disassembly is missing: {reference}")
        compare_test_packets((directory / "linked_2.dis").read_text(), reference.read_text())


def verify_ladder_image(directory, stage):
    target_path = directory / "linked_2.dis"
    target = target_path.read_text() if target_path.is_file() else ""
    observer = (directory / "linked_3.dis").read_text()
    physical = (directory / "input_with_addresses.mlir").read_text()
    if STAGE_IDS[stage] >= 2:
        verify_callee_saved_registers(target, LADDER_TARGET_FUNCTIONS)
    verify_callee_saved_registers(observer, LADDER_OBSERVER_FUNCTIONS)
    verify_rel_value_after_calls(observer, callee_names=LADDER_OBSERVER_FUNCTIONS)
    verify_no_reset_write(physical)
    verify_core_flow(physical)
    verify_observer_does_not_wait(physical, target, observer)
    if STAGE_IDS[stage] >= 2:
        try:
            bases = physical_buffer_bases(physical)
            verify_memory_accesses(target, shared_base=bases["shared"],
                                   start_label="probe_body_begin", end_label="probe_body_end",
                                   function_label="p06_ms_ladder_target")
        except (ProbeCheckError, KeyError) as exc:
            raise ValueError(f"ladder linked-address check failed: {exc}") from exc
    if STAGE_IDS[stage] >= 2:
        try:
            verify_gate_lock_binding(physical, target, observer)
        except ProbeCheckError as exc:
            raise ValueError(f"ladder gate-lock binding check failed: {exc}") from exc
    if not re.search(r"mov\.nb\s+r\d+,\s*ss", observer, re.I):
        raise ValueError("ladder observer drain is not nonblocking")
    if not re.search(r"movxm\s+r12,\s*#(?:0x400|1024)", observer, re.I):
        raise ValueError("ladder observer lacks the bounded 1024-read drain")
    if STAGE_IDS[stage] >= 4:
        verify_status_masks(target, observer)
    elif not re.search(r"mov\s+r3,\s*#(?:0x2|2)", observer, re.I) or not re.search(
            r"and\s+r8,\s*r8,\s*r3", observer, re.I):
        raise ValueError("observer srSS0 success mask must be bit 1 (2)")
    for marker in (hex(LADDER_COMPLETION[stage]), hex(LADDER_OBSERVER[stage]),
                   *(hex(value) for value in LADDER_BREADCRUMBS[stage])):
        if marker.lower() not in (target + observer).lower():
            raise ValueError(f"stage {stage} lacks unique completion/breadcrumb constant {marker}")
    if STAGE_IDS[stage] >= 2:
        if hex(LADDER_TARGET[stage]).lower() not in target.lower():
            raise ValueError(f"stage {stage} lacks its target completion marker")
    else:
        if "p06_ms_ladder_target" in physical:
            raise ValueError("stage A unexpectedly includes a target core")
    if STAGE_IDS[stage] == 3 and not re.search(r"mov\s+ms,\s*r8", target, re.I):
        raise ValueError("stage C does not contain the single-word blocking MS write")
    if STAGE_IDS[stage] >= 4 and not re.search(r"mov\.nb\s+ms,\s*r9", target, re.I):
        raise ValueError(f"stage {stage} lacks bounded nonblocking MS fill")
    if STAGE_IDS[stage] >= 4 and not re.search(
            r"movxm\s+r(?:9|10),\s*#(?:-0xf000000|0xf1000000)", target + observer, re.I):
        raise ValueError("ladder sequence payload base is not the expected 0xf1000000")
    if STAGE_IDS[stage] >= 5 and not re.search(r"lda\s+r6,\s*\[p5,\s*#(?:0x20|32)\]", target, re.I):
        raise ValueError(f"stage {stage} lacks the load/nop/store control window")
    if STAGE_IDS[stage] >= 6 and not re.search(r"mov\s+ms,\s*r2", target, re.I):
        raise ValueError("stage G lacks its bounded-by-observer terminator write")
    if STAGE_IDS[stage] >= 5:
        body = target.split("<p06_ladder_test_begin>:", 1)[1].split(
            "<p06_ladder_test_end>:", 1)[0]
        packets = [PACKET.match(line).group(1).strip() for line in body.splitlines()
                   if PACKET.match(line)]
        expected = [r"lda\s+r6,\s*\[p5,\s*#(?:0x20|32)\]", "nop"] + ["nop"] * 4 + [
            r"st\s+r6,\s*\[p6,\s*#(?:0x0|0)\]"]
        if len(packets) != len(expected) or any(
                not re.fullmatch(pattern, packet, re.I)
                for pattern, packet in zip(expected, packets)):
            raise ValueError(f"stage {stage} load/nop/store packet window differs: {packets}")
    if directory.joinpath("linked_2.dis").is_file():
        try:
            verify_all_delay_slots(target)
        except ProbeCheckError as exc:
            raise ValueError(f"target delay-slot check failed: {exc}") from exc
    try:
        verify_all_delay_slots(observer)
    except ProbeCheckError as exc:
        raise ValueError(f"observer delay-slot check failed: {exc}") from exc


def build_ladder_case(stage, directory, peano, env):
    directory.mkdir()
    source = directory / "probe.s"
    source.write_text(ladder_source(stage))
    fixture = [0] * WORDS
    require_zero_fixture(fixture)
    (directory / "input.bin").write_bytes(BUFFER_LAYOUT.pack(*fixture))
    design = directory / "probe.mlir"
    if command([sys.executable, __file__, "--emit-ladder-design", directory, stage], design, env, timeout=30):
        raise RuntimeError(f"ladder MLIR generation failed: {design}")
    if command([peano / "clang", "--target=aie2", "-c", source, "-o", directory / "probe.o"],
               directory / "assembler.log", env, timeout=20):
        raise RuntimeError(f"ladder assembly failed: {directory / 'assembler.log'}")
    if command(["aiecc", "--get-xclbin", "--get-npu-insts", "--xclbin-name=probe.xclbin",
                "--npu-insts-name=insts.bin", "--get-input-with-addresses", design],
               directory / "compile.log", env, timeout=120):
        raise RuntimeError(f"ladder compile failed: {directory / 'compile.log'}")
    rows = (3,) if STAGE_IDS[stage] == 1 else (2, 3)
    for row in rows:
        elf, = (directory / "probe.mlir.prj").glob(f"elfs_main_core_0_{row}/*.elf")
        if command([peano / "llvm-objdump", "-dr", elf], directory / f"linked_{row}.dis", env, timeout=20):
            raise RuntimeError("ladder objdump failed")
    verify_ladder_image(directory, stage)


def compare_test_packets(actual_disassembly, reference_disassembly):
    def packet_lines(text):
        body = text.split("<test_begin>:", 1)[1].split("<test_end>:", 1)[0]
        packet = re.compile(r"^\s*[0-9a-f]+:\s*((?:[0-9a-f]{2}\s+)+)\s*(.*?)\s*$", re.I)
        return [(match.group(1).rstrip(), match.group(2).strip())
                for line in body.splitlines() if (match := packet.match(line))]
    actual = packet_lines(actual_disassembly)
    reference = packet_lines(reference_disassembly)
    if actual != reference:
        raise ValueError(f"measurement window differs packet-by-packet: {actual} != {reference}")


def shared_image(case):
    vector = CASES[case][0]
    image = [INITIAL] * WORDS
    image[8:16] = ([0x10203040 + i * 0x01010101 for i in range(8)]
                   if vector else [0x11223344] + [INITIAL] * 7)
    image[16:24] = ([0x55667788 + i * 0x01010101 for i in range(8)]
                    if vector else [0x55667788] + [INITIAL] * 7)
    if vector:
        image[24:32] = [0xA0B00000 + i for i in range(8)]
    return image


def expected_consumer(case):
    vector, distance, stall = CASES[case]
    if distance == 6:
        return tuple([0xA0B00000 + i for i in range(8)]) if vector else (0xA5A55A5A,)
    return tuple([0x10203040 + i * 0x01010101 for i in range(8)]) if vector else (0x11223344,)


class SnapshotFailure(RuntimeError):
    pass


def validate_ladder_snapshot(words, stage):
    if len(words) != WORDS:
        raise SnapshotFailure(f"snapshot has {len(words)} words, expected {WORDS}")
    if words[WORD_PREFLIGHT] & 2:
        raise SnapshotFailure("observer preflight found SS residue")
    if words[WORD_MARKER] != LADDER_COMPLETION[stage]:
        raise SnapshotFailure("missing stage completion marker")
    if words[48] != LADDER_OBSERVER[stage]:
        raise SnapshotFailure("missing stage observer marker")
    if tuple(words[index] for index in WORD_BREADCRUMBS) != LADDER_BREADCRUMBS[stage]:
        raise SnapshotFailure("missing stage breadcrumb")
    stage_id = STAGE_IDS[stage]
    if stage_id >= 2 and words[49] != LADDER_TARGET[stage]:
        raise SnapshotFailure("missing target completion marker")
    if stage_id == 1 and words[49] != 0:
        raise SnapshotFailure("stage A unexpectedly contains a target marker")
    n, count = words[WORD_N], words[WORD_DRAIN_COUNT]
    expected_n = {1: 0, 2: 0, 3: 1}.get(stage_id)
    if expected_n is not None and n != expected_n:
        raise SnapshotFailure(f"stage N {n} != expected {expected_n}")
    if stage_id <= 3 and count != n:
        raise SnapshotFailure(f"stage drain count {count} != N ({n})")
    if stage_id in (4, 5) and count != n:
        raise SnapshotFailure(f"stage drain count {count} != N ({n})")
    if stage_id >= 4 and words[WORD_SEQUENCE_ERRORS] != 0:
        raise SnapshotFailure("stage sequence errors are nonzero")
    if stage_id == 6:
        if words[WORD_TERMINATOR] != 1 or words[60] != END_MARKERS[stage]:
            raise SnapshotFailure("stage G terminator missing or incorrect")
        if count != n + 1:
            raise SnapshotFailure(f"stage G drain count {count} != N+1 ({n + 1})")
    elif words[WORD_TERMINATOR] != 0:
        raise SnapshotFailure("unexpected stage terminator flag")
    if stage_id >= 5 and words[32] != 0x11223344:
        raise SnapshotFailure(f"stage consumer readback 0x{words[32]:08x} != 0x11223344")
    return {"stage": stage, "n": n, "drain_count": count,
            "first": words[WORD_FIRST], "last": words[WORD_LAST],
            "terminator": words[60] if stage_id == 6 else 0,
            "marker": words[WORD_MARKER]}


def synthetic_ladder_snapshot(stage):
    words = [0] * WORDS
    stage_id = STAGE_IDS[stage]
    n = 2 if stage_id >= 4 else (1 if stage_id == 3 else 0)
    count = n + (1 if stage_id == 6 else 0)
    words[WORD_MARKER] = LADDER_COMPLETION[stage]
    words[44:47] = LADDER_BREADCRUMBS[stage]
    words[WORD_PREFLIGHT] = 0
    words[48] = LADDER_OBSERVER[stage]
    words[49] = LADDER_TARGET[stage] if stage_id >= 2 else 0
    words[WORD_N] = n
    words[WORD_DRAIN_COUNT] = count
    words[WORD_FIRST] = 0xC1000000 if stage_id == 3 else 0xF1000000
    words[WORD_LAST] = words[WORD_FIRST] + max(n - 1, 0)
    words[WORD_TERMINATOR] = int(stage_id == 6)
    words[WORD_SEQUENCE_ERRORS] = 0
    words[60] = END_MARKERS[stage] if stage_id == 6 else 0
    if stage_id >= 5:
        words[32] = 0x11223344
    return words


def validate_snapshot(words, case):
    """Apply the batch stop criteria to a decoded 64-word observer snapshot."""
    if len(words) != WORDS:
        raise SnapshotFailure(f"snapshot has {len(words)} words, expected {WORDS}")
    vector, distance, stall = CASES[case]
    preflight = words[WORD_PREFLIGHT]
    if preflight & 0x2:
        raise SnapshotFailure(f"observer SS preflight found residue: 0x{preflight:08x}")
    if words[WORD_DRAIN_COUNT] != words[WORD_N] + 1:
        raise SnapshotFailure(
            f"observer count {words[WORD_DRAIN_COUNT]} != N+1 ({words[WORD_N] + 1})")
    if words[WORD_SEQUENCE_ERRORS] != 0:
        raise SnapshotFailure(f"sequence mismatch count is {words[WORD_SEQUENCE_ERRORS]}")
    if words[WORD_TERMINATOR] != 1 or words[60] != END_MARKERS[case]:
        raise SnapshotFailure(
            f"end marker flag/value mismatch: {words[WORD_TERMINATOR]}, 0x{words[60]:08x}")
    if words[WORD_FULL] != 1:
        raise SnapshotFailure("fill budget ended without confirming a full MS route")
    if words[WORD_FILL_BREADCRUMB] != 0x5A170004:
        raise SnapshotFailure("missing fill-completion breadcrumb")
    require_completion_marker(words, COMPLETION, word=WORD_MARKER)
    if tuple(words[index] for index in WORD_BREADCRUMBS) != BREADCRUMBS:
        raise SnapshotFailure("missing or invalid progress breadcrumb")
    allowed = {*range(8, 24), *range(32, 32 + (8 if vector else 1)),
               *range(40, 61), *range(61, 64)}
    try:
        verify_sentinel_words(words, initial_image=shared_image(case), allowed_words=allowed)
    except ProbeCheckError as exc:
        raise SnapshotFailure(f"sentinel check failed: {exc}") from exc
    observed = tuple(words[32:40 if vector else 33])
    expected = expected_consumer(case)
    if not stall and observed != expected:
        raise SnapshotFailure(
            f"control consumer mismatch: got {observed}, expected {expected}")
    cycles = words[WORD_TIMER_CYCLES]
    if stall and cycles < 60:
        raise SnapshotFailure(f"stall timer {cycles} is below the 60-cycle minimum")
    return {
        "preflight": preflight, "n": words[WORD_N],
        "drain_count": words[WORD_DRAIN_COUNT], "first": words[WORD_FIRST],
        "last": words[WORD_LAST], "terminator": words[60],
        "full": words[WORD_FULL], "srMS0_first": words[WORD_MS_FIRST],
        "srMS0_fail": words[WORD_MS_FAIL], "srMS0_full": words[WORD_MS_FULL],
        "sequence_errors": words[WORD_SEQUENCE_ERRORS], "consumer": observed,
        "timer_start": words[WORD_TIMER_START], "timer_end": words[WORD_TIMER_END],
        "cycles": cycles, "fill_start": words[WORD_FILL_START],
        "fill_end": words[WORD_FILL_END], "fill_cycles": words[WORD_FILL_CYCLES],
        "marker": words[WORD_MARKER],
        "breadcrumbs": tuple(words[index] for index in WORD_BREADCRUMBS),
    }


def synthetic_snapshot(case):
    words = [OUTPUT_SENTINEL] * WORDS
    words[:] = shared_image(case)
    words[32:40] = [INITIAL] * 8
    words[32] = 0xA5A55A5A
    words[40:48] = [COMPLETION, 10, 110, 100, *BREADCRUMBS, 0]
    words[49] = 0
    words[50] = 2
    words[51:55] = [3, 0xF1000000, 0xF1000001, 1]
    words[55] = 1
    words[56:59] = [1, 0, 0]
    words[59] = 0
    words[60] = END_MARKERS[case]
    words[WORD_FILL_BREADCRUMB] = 0x5A170004
    words[WORD_FILL_START:WORD_FILL_CYCLES + 1] = [20, 200, 180]
    words[8] = 0x55667788
    return words


def _expect_snapshot_stop(words, case, failure, *, control_cycles=None):
    try:
        validate_snapshot(words, case)
    except (SnapshotFailure, ProbeCheckError) as exc:
        if failure not in str(exc):
            raise AssertionError(f"wrong stop reason {exc!r}, expected {failure!r}") from exc
        return
    raise AssertionError(f"snapshot should stop for {failure}")


def snapshot_self_test():
    fixtures = HERE / "tests"
    passing = json.loads((fixtures / "p06_ms_snapshot_pass.json").read_text())
    validate_snapshot(passing["words"], passing["case"])
    stalled = "p06_ms_lda_6_stall"
    good_stall = synthetic_snapshot(stalled)
    good_stall[WORD_TIMER_CYCLES] = 60
    validate_snapshot(good_stall, stalled)

    expected_files = {
        "p06_ms_snapshot_count_mismatch.json": "N+1",
        "p06_ms_snapshot_sequence_mismatch.json": "sequence mismatch",
        "p06_ms_snapshot_wrong_end_marker.json": "end marker",
        "p06_ms_snapshot_not_full.json": "confirming a full",
        "p06_ms_snapshot_missing_marker.json": "completion marker",
    }
    for filename, reason in expected_files.items():
        fixture = json.loads((fixtures / filename).read_text())
        _expect_snapshot_stop(fixture["words"], fixture["case"], reason)
    bad = synthetic_snapshot("p06_ms_lda_7_control")
    bad[32] = 0xA5A55A5A
    _expect_snapshot_stop(bad, "p06_ms_lda_7_control", "control consumer mismatch")
    bad = synthetic_snapshot(stalled)
    bad[WORD_TIMER_CYCLES] = 59
    _expect_snapshot_stop(bad, stalled, "below the 60-cycle minimum")
    return 9


def ladder_snapshot_self_test():
    for stage in LADDER:
        fixture = json.loads((HERE / "tests" / f"{stage}_pass.json").read_text())
        validate_ladder_snapshot(fixture["words"], fixture["stage"])
    fixture = json.loads((HERE / "tests" / "p06_ms_ladder_missing_marker.json").read_text())
    try:
        validate_ladder_snapshot(fixture["words"], fixture["stage"])
    except SnapshotFailure as exc:
        if "completion marker" not in str(exc):
            raise AssertionError(f"wrong ladder fixture failure: {exc}") from exc
    else:
        raise AssertionError("ladder missing-marker fixture was accepted")
    fixture = json.loads((HERE / "tests" / "p06_ms_ladder_bad_consumer.json").read_text())
    try:
        validate_ladder_snapshot(fixture["words"], fixture["stage"])
    except SnapshotFailure as exc:
        if "consumer readback" not in str(exc):
            raise AssertionError(f"wrong ladder consumer fixture failure: {exc}") from exc
    else:
        raise AssertionError("ladder wrong-consumer fixture was accepted")
    return len(LADDER) + 2


def dispatch_ladder_case(directory, stage, run_id, env, ready_file, writer, work, cursor,
                         dispatch_order):
    check_device_ready(ready_file)
    output = directory / f"output_{run_id}.bin"
    log = directory / f"dispatch_{run_id}.log"
    try:
        result = subprocess.run(
            [sys.executable, __file__, "--dispatch-image", str(directory), str(output)],
            capture_output=True, text=True, timeout=60, env=env)
    except subprocess.TimeoutExpired as exc:
        stop_ladder_after_failure(work, env, ready_file, f"{stage}_{run_id}", cursor,
                                  SnapshotFailure("XRT dispatch timed out"))
    if result.returncode:
        stop_ladder_after_failure(work, env, ready_file, f"{stage}_{run_id}", cursor,
                                  SnapshotFailure(f"XRT dispatch failed: {result.stderr[-300:]}"))
    log.write_text(result.stdout + result.stderr)
    time.sleep(2)
    journal_text, journal_path = read_kernel_delta(work, f"{stage}_{run_id}", cursor)
    if kernel_reports_tdr(journal_text):
        raise SnapshotFailure(f"kernel journal reports TDR after {stage}; stop immediately; see {journal_path}")
    words = list(BUFFER_LAYOUT.unpack(output.read_bytes()))
    try:
        decoded = validate_ladder_snapshot(words, stage)
    except (SnapshotFailure, ProbeCheckError, ValueError) as exc:
        stop_ladder_after_failure(work, env, ready_file, f"{stage}_{run_id}", cursor, exc)
    row = {field: "" for field in FIELDS}
    row.update(decoded)
    row.update({"dispatch_order": dispatch_order,
                "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "case": stage, "run": run_id, "xrt": "ERT_CMD_STATE_COMPLETED",
                "status": "PASS", "kernel_log": str(journal_path),
                "classification": "offline ladder stage"})
    writer.writerow([row[field] for field in FIELDS])
    return decoded, journal_cursor()


def stop_ladder_after_failure(work, env, ready_file, label, cursor, cause):
    time.sleep(10)
    try:
        log_text, log_path = read_kernel_delta(work, f"failure_{label}", cursor)
    except Exception as exc:
        raise SnapshotFailure(f"{cause}; kernel journal unreadable, stop without recovery: {exc}") from cause
    if kernel_reports_tdr(log_text):
        raise SnapshotFailure(f"{cause}; TDR in {log_path}, stop without another device command") from cause
    try:
        health, _, _ = run_health_check(work, env, ready_file, f"failure_{label}", cursor)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        raise SnapshotFailure(f"{cause}; acq_control health check failed: {exc}") from cause
    raise SnapshotFailure(f"{cause}; {health}; ladder stopped") from cause


def run_ladder_batch(work, env, ready_file, csv_path):
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    has_rows = csv_path.is_file() and csv_path.stat().st_size > 0
    dispatch_order = 0
    if has_rows:
        with csv_path.open(newline="") as existing_file:
            dispatch_order = max((int(row.get("dispatch_order") or 0)
                                  for row in csv.DictReader(existing_file)), default=0)
    with csv_path.open("a", newline="") as output_file:
        writer = csv.writer(output_file, lineterminator="\n")
        if not has_rows:
            writer.writerow(FIELDS)
        cursor = journal_cursor()
        for stage in LADDER:
            dispatch_order += 1
            try:
                dispatch_ladder_case(work / stage, stage, 1, env, ready_file, writer,
                                     work, cursor, dispatch_order)
                output_file.flush()
            except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
                row = {field: "" for field in FIELDS}
                row.update({"dispatch_order": dispatch_order,
                            "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            "case": stage, "run": 1, "status": "STOP", "xrt": "ERROR",
                            "classification": str(exc),
                            "health": "not run after ladder failure"})
                writer.writerow([row[field] for field in FIELDS])
                output_file.flush()
                print(f"stopping ladder after {stage}: {exc}", file=sys.stderr)
                return 1
    return 0


def journal_cursor():
    result = subprocess.run(["journalctl", "-k", "-n", "0", "--show-cursor", "--no-pager"],
                            capture_output=True, text=True, timeout=10)
    if result.returncode:
        raise SnapshotFailure(f"cannot read kernel journal cursor: {result.stderr.strip()}")
    match = re.search(r"-- cursor: (.+)", result.stdout)
    return match.group(1) if match else ""


def read_kernel_delta(work, label, cursor):
    journal = subprocess.run(["journalctl", "-k", "--no-pager"] +
                             ([f"--after-cursor={cursor}"] if cursor else ["-n", "100"]),
                             capture_output=True, text=True, timeout=10)
    journal_path = work / f"journal_{label}.log"
    journal_path.write_text(journal.stdout + journal.stderr)
    if journal.returncode:
        raise SnapshotFailure(f"cannot read kernel log after {label}; see {journal_path}")
    return journal.stdout, journal_path


def kernel_reports_tdr(log_text):
    return bool(re.search(
        r"aie2_tdr|TDR[^\n]*timeout|device isn't making progress|hwctx[^\n]*restart failed",
        log_text, re.I))


def run_health_check(work, env, ready_file, label, cursor):
    check_device_ready(ready_file)
    journal_text, journal_path = read_kernel_delta(work, label, cursor)
    if kernel_reports_tdr(journal_text):
        raise SnapshotFailure(f"kernel journal reports TDR after {label}; stop before acq_control; see {journal_path}")
    health_cursor = journal_cursor()
    health_script = HERE / "run_done_and_lock_limits.py"
    log = work / f"health_{label}.log"
    try:
        result = subprocess.run(
            [sys.executable, str(health_script), "--case", "acq_control", "--repeat", "1",
             "--ready-file", str(ready_file)],
            capture_output=True, text=True, timeout=120, env=env)
    except subprocess.TimeoutExpired as exc:
        raise SnapshotFailure(f"acq_control health check timed out after {label}") from exc
    log.write_text(result.stdout + result.stderr)
    if result.returncode:
        raise SnapshotFailure(f"acq_control health check failed after {label}; see {log}")
    check_device_ready(ready_file)
    health_journal, health_journal_path = read_kernel_delta(work, f"{label}_health", health_cursor)
    if kernel_reports_tdr(health_journal):
        raise SnapshotFailure(f"kernel journal reports TDR during acq_control after {label}; see {health_journal_path}")
    return "acq_control passed; device idle", f"{journal_path}; {health_journal_path}", journal_cursor()


def stop_after_health(work, env, ready_file, label, cursor, cause):
    time.sleep(10)
    try:
        journal_text, journal_path = read_kernel_delta(work, f"failure_{label}", cursor)
    except Exception as journal_error:
        raise SnapshotFailure(f"{cause}; kernel status is unknown, stop without another dispatch: {journal_error}") from cause
    if kernel_reports_tdr(journal_text):
        raise SnapshotFailure(f"{cause}; TDR present in {journal_path}; stop without running acq_control") from cause
    raise SnapshotFailure(
        f"{cause}; failure snapshot saved at {journal_path}; stop without another device command") from cause


def dispatch_case(directory, case, run_id, env, ready_file, writer, work, cursor,
                  dispatch_order):
    check_device_ready(ready_file)
    output = directory / f"output_{run_id}.bin"
    log = directory / f"dispatch_{run_id}.log"
    try:
        result = subprocess.run(
            [sys.executable, __file__, "--dispatch-image", str(directory), str(output)],
            capture_output=True, text=True, timeout=60, env=env)
    except subprocess.TimeoutExpired as exc:
        stop_after_health(work, env, ready_file, f"{case}_{run_id}", cursor,
                          SnapshotFailure("XRT dispatch timed out"))
    if result.returncode:
        stop_after_health(work, env, ready_file, f"{case}_{run_id}", cursor,
                          SnapshotFailure(f"XRT dispatch failed: {result.stderr[-300:]}"))
    log.write_text(result.stdout + result.stderr)
    time.sleep(2)
    journal_text, journal_path = read_kernel_delta(work, f"{case}_{run_id}", cursor)
    if kernel_reports_tdr(journal_text):
        raise SnapshotFailure(f"kernel journal reports TDR after {case}; stop immediately; see {journal_path}")
    words = list(BUFFER_LAYOUT.unpack(output.read_bytes()))
    try:
        decoded = validate_snapshot(words, case)
    except (SnapshotFailure, ProbeCheckError, ValueError) as exc:
        stop_after_health(work, env, ready_file, f"{case}_{run_id}", cursor, exc)
    health, journal_log, new_cursor = run_health_check(
        work, env, ready_file, f"{case}_{run_id}", cursor)
    row = {field: "" for field in FIELDS}
    row.update(decoded)
    row["dispatch_order"] = dispatch_order
    row["timestamp_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    row["case"] = case
    row["run"] = run_id
    row["xrt"] = "ERT_CMD_STATE_COMPLETED"
    row["status"] = "PASS"
    row["health"] = health
    row["kernel_log"] = journal_log
    row["classification"] = "stall observation" if CASES[case][2] else "control pass"
    writer.writerow([row[field] for field in FIELDS])
    return decoded, new_cursor


def check_device_ready(ready_file):
    """Frozen handoff and idle-device check for this runner."""
    if ready_file is None or not ready_file.is_file():
        raise RuntimeError(f"waiting for NPU handoff file: {ready_file}")
    if not DEVICE.is_char_device():
        raise RuntimeError(f"NPU device unavailable: {DEVICE}")
    status = subprocess.run(["fuser", "-v", str(DEVICE)], capture_output=True,
                            text=True, timeout=5)
    if status.returncode != 1 or status.stdout.strip() or status.stderr.strip():
        raise RuntimeError(f"NPU occupancy check failed: {status.stdout} {status.stderr}")


def dispatch_image(directory, output):
    """Frozen XRT path that launches only this runner's own image dispatcher."""
    import numpy as np
    import pyxrt

    insts = (directory / "insts.bin").read_bytes()
    fixture = (directory / "input.bin").read_bytes()
    device = pyxrt.device(0)
    xclbin = pyxrt.xclbin(str(directory / "probe.xclbin"))
    device.register_xclbin(xclbin)
    context = pyxrt.hw_context(device, xclbin.get_uuid())
    kernel = pyxrt.kernel(context, "MLIR_AIE")

    def create_buffer(index, data, flags):
        bo = pyxrt.bo(device, len(data), flags, kernel.group_id(index))
        np.frombuffer(bo.map(), dtype=np.uint8)[:len(data)] = np.frombuffer(data, dtype=np.uint8)
        bo.sync(pyxrt.xclBOSyncDirection.XCL_BO_SYNC_BO_TO_DEVICE, len(data), 0)
        return bo

    inst_bo = create_buffer(1, insts, pyxrt.bo.cacheable)
    input_bo = create_buffer(3, fixture, pyxrt.bo.host_only)
    output_bo = create_buffer(4, BUFFER_LAYOUT.pack(*([OUTPUT_SENTINEL] * WORDS)),
                              pyxrt.bo.host_only)
    run = pyxrt.run(kernel)
    for index, argument in enumerate((3, inst_bo, len(insts), input_bo, output_bo)):
        run.set_arg(index, argument)
    run.start()
    state = run.wait(2000)
    print(f"XRT state {state}", flush=True)
    if state != pyxrt.ert_cmd_state.ERT_CMD_STATE_COMPLETED:
        raise RuntimeError(f"XRT dispatch did not complete: {state}")
    output_bo.sync(pyxrt.xclBOSyncDirection.XCL_BO_SYNC_BO_FROM_DEVICE,
                   BUFFER_LAYOUT.size, 0)
    output.write_bytes(memoryview(output_bo.map())[:BUFFER_LAYOUT.size])


def run_batch(cases, work, env, ready_file, repeats, csv_path):
    selected = list(dict.fromkeys(cases))
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    has_rows = csv_path.is_file() and csv_path.stat().st_size > 0
    dispatch_order = 0
    if has_rows:
        with csv_path.open(newline="") as existing_file:
            existing_rows = csv.DictReader(existing_file)
            dispatch_order = max((int(row.get("dispatch_order") or 0)
                                  for row in existing_rows), default=0)
    writer_file = csv_path.open("a", newline="")
    writer = csv.writer(writer_file, lineterminator="\n")
    if not has_rows:
        writer.writerow(FIELDS)
    try:
        cursor = journal_cursor()
        for case in selected:
            for run_id in range(1, repeats + 1):
                try:
                    dispatch_order += 1
                    _, cursor = dispatch_case(work / case, case, run_id, env, ready_file,
                                              writer, work, cursor, dispatch_order)
                    writer_file.flush()
                except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
                    row = {field: "" for field in FIELDS}
                    row.update({"case": case, "run": run_id, "status": "STOP",
                                "dispatch_order": dispatch_order,
                                "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                "xrt": "ERROR", "classification": str(exc)})
                    failure_journal = work / f"journal_failure_{case}_{run_id}.log"
                    if failure_journal.is_file():
                        row["kernel_log"] = str(failure_journal)
                    row["health"] = "not run after XRT/TDR/judgment failure"
                    writer.writerow([row[field] for field in FIELDS])
                    writer_file.flush()
                    print(f"stopping batch after {case} #{run_id}: {exc}", file=sys.stderr)
                    return 1
    finally:
        writer_file.close()
    return 0


def self_test():
    fixtures = HERE / "tests"
    source = Path(__file__).read_text()
    for function_name in ("stop_ladder_after_failure", "stop_after_health"):
        body = source.split(f"def {function_name}(", 1)[1].split("\ndef ", 1)[0]
        if not re.search(r"time\.sleep\(10\).*?read_kernel_delta", body, re.S):
            raise AssertionError(f"{function_name} does not wait 10 seconds before reading kernel logs")
    for function_name in ("dispatch_ladder_case", "dispatch_case"):
        body = source.split(f"def {function_name}(", 1)[1].split("\ndef ", 1)[0]
        if not re.search(r"time\.sleep\(2\).*?read_kernel_delta", body, re.S):
            raise AssertionError(f"{function_name} does not wait 2 seconds before reading kernel logs")
    if re.search(r"^\s*(?:from|import)\s+run_p06_lock_stall\b", source, re.M):
        raise AssertionError("MS builder imports the concurrently edited lock-stall runner")
    if re.search(r"^\s*(?:from|import)\s+probe_checks\b", source, re.M):
        raise AssertionError("MS builder imports the concurrently edited probe checker")
    if "--dispatch-image" not in source or "dispatch_image(Path(sys.argv[2]), Path(sys.argv[3]))" not in source:
        raise AssertionError("MS runner dispatch is not local to its own module")
    if not kernel_reports_tdr("aie2_tdr_dead_fw_detect: TDR timeout detected\n"
                              "aie2_tdr_resume_hwctx: hwctx restart failed, ret -22"):
        raise AssertionError("kernel TDR fixture was not classified as a stop condition")
    if kernel_reports_tdr("ordinary kernel log entry"):
        raise AssertionError("ordinary kernel log was misclassified as TDR")
    old_ladder_observer = (fixtures / "p06_ms_old_observer_only_linked.dis").read_text()
    try:
        verify_callee_saved_registers(old_ladder_observer, LADDER_OBSERVER_FUNCTIONS)
    except ProbeCheckError as exc:
        if "p06_ms_ladder_observe" not in str(exc) or "r16" not in str(exc):
            raise AssertionError(f"old ladder observer fixture failed for the wrong reason: {exc}") from exc
    else:
        raise AssertionError("old observer_only ELF passed the callee-saved check")
    old_measurement_observer = (fixtures / "p06_ms_old_lda_6_control_observer_linked.dis").read_text()
    try:
        verify_callee_saved_registers(old_measurement_observer, MEASUREMENT_OBSERVER_FUNCTIONS)
    except ProbeCheckError as exc:
        if "p06_observe" not in str(exc) or "r16" not in str(exc):
            raise AssertionError(f"old measurement observer fixture failed for the wrong reason: {exc}") from exc
    else:
        raise AssertionError("old lda_6_control ELF passed the callee-saved check")
    bad_stack_direction = (fixtures / "p06_ms_wrong_stack_direction.linked_excerpt.dis").read_text()
    try:
        verify_stack_frames(bad_stack_direction, ("p06_probe",))
    except ProbeCheckError as exc:
        if "p06_probe" not in str(exc) or "positive" not in str(exc):
            raise AssertionError(f"wrong stack-direction fixture failure: {exc}") from exc
    else:
        raise AssertionError("wrong-direction i29azexi stack frame was accepted")
    valid_rel = """00000000 <main>:
00000000: 4d 76 3c 08 24 00  mova r16, #0x1
00000006: 15 01 00 20 00 00  jl #0x20
0000000c: 13 02 e1 01 00 00 00 00  nopa; rel #0xf, r16; nopm
00000014: 19 02 41 16  rel #0x32, r16
00000020 <helper>:
00000020: 19 18 00 10  ret lr
"""
    verify_rel_value_after_calls(valid_rel, callee_names=("helper",))
    try:
        bad_rel = (fixtures / "p06_ms_rel_value_clobber.linked_excerpt.dis").read_text()
        verify_rel_value_after_calls(bad_rel, callee_names=("helper",))
    except ProbeCheckError as exc:
        if "register r16" not in str(exc):
            raise AssertionError(f"wrong rel-value fixture failure: {exc}") from exc
    else:
        raise AssertionError("rel-value clobber fixture was accepted")
    verify_no_reset_write("aiex.npu.maskwrite32(%c204856_i32, %c1_i32, %c1_i32)")
    try:
        verify_no_reset_write((fixtures / "p06_ms_runtime_reset.linked_excerpt.mlir").read_text())
    except ValueError:
        pass
    else:
        raise AssertionError("runtime reset fixture was accepted")
    valid_flow = """aie.switchbox(%tile_0_2) { aie.connect<Core : 0, North : 5> aie.connect<South : 1, North : 3> }
aie.switchbox(%tile_0_3) { aie.connect<South : 5, Core : 0> aie.connect<DMA : 0, South : 0> aie.connect<South : 3, DMA : 0> }"""
    verify_core_flow(valid_flow)
    try:
        verify_core_flow((fixtures / "p06_ms_flow_overwrites_output.linked_excerpt.mlir").read_text())
    except ValueError:
        pass
    else:
        raise AssertionError("flow-overlap fixture was accepted")
    valid_nb = "00000100: 19 12 1e 0c\t mov.nb ms, r9"
    verify_ms_nb_encoding(valid_nb)
    try:
        verify_ms_nb_encoding((fixtures / "p06_ms_bad_nonblocking_opcode.linked_excerpt.dis").read_text())
    except ValueError:
        pass
    else:
        raise AssertionError("blocking MS fixture was accepted")
    valid_drain = """<p06_drain_begin>:
movxm r12, #0x400
mov.nb r7, SS
mov r8, srSS0
add r12, r12, #-0x1
jnz r12, #0x200
<p06_drain_end>:"""
    verify_bounded_drain(valid_drain)
    try:
        verify_bounded_drain((fixtures / "p06_ms_unbounded_drain.linked_excerpt.dis").read_text())
    except ValueError:
        pass
    else:
        raise AssertionError("unbounded drain fixture was accepted")
    verify_bounded_observer_delay(
        "<p06_delay_begin>:\nmovxm r12, #0x2000\nadd r12, r12, #-0x1\n"
        "jnz r12, #0x20\n<p06_delay_end>:")
    try:
        verify_bounded_observer_delay(
            (fixtures / "p06_ms_observer_short_delay.linked_excerpt.dis").read_text())
    except ValueError:
        pass
    else:
        raise AssertionError("short observer delay fixture was accepted")
    valid_masks = "mov r3, #1\nand r18, r12, r3\nmov r3, #2\nand r8, r8, r3"
    verify_status_masks(valid_masks, valid_masks)
    try:
        wrong_masks = (fixtures / "p06_ms_wrong_status_mask.linked_excerpt.dis").read_text()
        verify_status_masks(wrong_masks, valid_masks)
    except ValueError:
        pass
    else:
        raise AssertionError("wrong srMS0 mask fixture was accepted")
    verify_ms_diagnostics(
        "st r12, [p7, #64]\nst r12, [p7, #68]\nst r12, [p7, #72]",
        "eq r8, r7, r10\nadd r15, r15, #1\neq r8, r11, r1")
    try:
        verify_ms_diagnostics(
            "st r12, [p7, #64]\nst r12, [p7, #68]\nst r12, [p7, #72]",
            (fixtures / "p06_ms_missing_sequence_check.linked_excerpt.dis").read_text())
    except ValueError:
        pass
    else:
        raise AssertionError("missing sequence-check fixture was accepted")
    verify_fill_progress(
        "lda.tm r20, [p2]\nst r20, [p7, #84]\nlda.tm r21, [p2]\n"
        "st r21, [p7, #88]\nst r22, [p7, #92]\nmovxm r23, #0x5a170004\n"
        "st r23, [p7, #32]")
    try:
        verify_fill_progress(
            (fixtures / "p06_ms_missing_fill_timer.linked_excerpt.dis").read_text())
    except ValueError:
        pass
    else:
        raise AssertionError("missing fill timer fixture was accepted")
    valid_window = """<test_begin>:
00000390: 59 8c 22 05  lda r6, [p5, #32]
00000394: 19 04 1e 08  mov ms, r2
00000398: 01 00         nop
0000039a: 01 00         nop
0000039c: 01 00         nop
0000039e: 01 00         nop
000003a0: 19 8c 02 0e  st r6, [p6, #0]
<test_end>:"""
    verify_test_window(valid_window, vector=False, distance=6, stall=True)
    compare_test_packets(valid_window.replace("<test_begin>:", "<test_begin>:", 1), valid_window)
    try:
        verify_test_window((fixtures / "p06_ms_wrong_test_distance.linked_excerpt.dis").read_text(),
                           vector=False, distance=6, stall=True)
    except ValueError:
        pass
    else:
        raise AssertionError("wrong-distance window fixture was accepted")
    valid_scan = "<test_begin>:\n00000390: 19 04 1e 08  mov ms, r2\n00000394: 01 00 nop\n00000396: 59 8c 22 05 lda r6, [p5, #32]\n"
    valid_scan += "".join(f"000003{0x98 + index * 2:02x}: 01 00 nop\n" for index in range(7))
    valid_scan += "000003a6: 19 8c 02 0e st r6, [p6, #0]\n<test_end>:"
    verify_test_window(valid_scan, vector=False, distance=8, stall=True, mode="scan", j=2)
    try:
        verify_test_window((fixtures / "p06_ms_wrong_scan_distance.linked_excerpt.dis").read_text(),
                           vector=False, distance=8, stall=True, mode="scan", j=2)
    except ValueError:
        pass
    else:
        raise AssertionError("wrong scan-distance fixture was accepted")
    valid_cross = "<test_begin>:\n00000390: 19 04 1e 08 mov ms, r2\n"
    valid_cross += "".join(f"000003{0x94 + index * 2:02x}: 01 00 nop\n" for index in range(2))
    valid_cross += "00000398: 59 8c 22 05 lda r6, [p5, #32]\n"
    valid_cross += "".join(f"000003{0x9c + index * 2:02x}: 01 00 nop\n" for index in range(5))
    valid_cross += "000003a6: 19 8c 02 0e st r6, [p6, #0]\n<test_end>:"
    verify_test_window(valid_cross, vector=False, distance=6, stall=True, mode="cross", j=3)
    try:
        verify_test_window((fixtures / "p06_ms_wrong_cross_distance.linked_excerpt.dis").read_text(),
                           vector=False, distance=6, stall=True, mode="cross", j=3)
    except ValueError:
        pass
    else:
        raise AssertionError("wrong cross-window (j,d) fixture was accepted")
    verify_observer_does_not_wait('aie.lock(%tile_0_2, 15) {sym_name = "observer_gate"}',
                                 "", "")
    try:
        verify_observer_does_not_wait(
            (fixtures / "p06_ms_observer_waits_on_target.physical_excerpt.mlir").read_text(),
            "rel\t#0x3d", "acq\t#0xd")
    except ValueError:
        pass
    else:
        raise AssertionError("observer target-wait fixture was accepted")
    snapshot_self_test()
    ladder_snapshot_self_test()
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--compile-only", action="store_true")
    modes.add_argument("--run", action="store_true", help="dispatch after compilation")
    modes.add_argument("--run-ladder", action="store_true",
                       help="dispatch A, B, C, E, F, G in order and stop at first failure")
    p.add_argument("--case", default="*")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--ready-file", type=Path)
    p.add_argument("--csv", type=Path)
    p.add_argument("--reference-build", type=Path,
                   default=REFERENCE_BUILD if REFERENCE_BUILD.is_dir() else None)
    p.add_argument("--self-test", action="store_true")
    args = p.parse_args()
    if args.self_test:
        self_test()
        print("P-06 MS checks self-test passed")
        return 0
    try: require_environment()
    except ProbeCheckError as exc: p.error(str(exc))
    cases = [name for name in CASES if fnmatchcase(name, args.case)]
    stages = list(LADDER) if args.run_ladder or args.compile_only else []
    if not cases and not stages: p.error("no cases selected")
    if args.repeat < 1: p.error("--repeat must be positive")
    if (args.run or args.run_ladder) and args.ready_file is None: p.error("run modes require --ready-file")
    BUILD.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="run-", dir=BUILD))
    (work / "tmp").mkdir()
    env = dict(os.environ, NPU2="0", PYTHONDONTWRITEBYTECODE="1",
               NPU_CACHE_HOME=str(work / "cache"), TMPDIR=str(work / "tmp"))
    peano = Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin"
    print(work, flush=True)
    compile_cases = list(cases) if not args.run_ladder else []
    compile_stages = stages
    for case in compile_cases:
        try: build_case(case, work / case, peano, env, args.reference_build)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            print(f"{case}: {exc}", file=sys.stderr)
            return 1
    for stage in compile_stages:
        try: build_ladder_case(stage, work / stage, peano, env)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            print(f"{stage}: {exc}", file=sys.stderr)
            return 1
    if args.run_ladder:
        return run_ladder_batch(work, env, args.ready_file,
                                args.csv or work / "results.csv")
    if args.run:
        return run_batch(cases, work, env, args.ready_file, args.repeat, args.csv or work / "results.csv")
    print(f"Offline compile passed for {len(compile_cases)} measurement and {len(compile_stages)} ladder cases")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--emit-design"]:
        emit_design(Path(sys.argv[2]), sys.argv[3])
    elif sys.argv[1:2] == ["--emit-ladder-design"]:
        emit_ladder_design(Path(sys.argv[2]), sys.argv[3])
    elif sys.argv[1:2] == ["--dispatch-image"]:
        dispatch_image(Path(sys.argv[2]), Path(sys.argv[3]))
    elif sys.argv[1:2] == ["--self-test"]:
        raise SystemExit(main())
    else:
        require_environment()
        raise SystemExit(main())
