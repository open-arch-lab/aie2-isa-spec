#!/usr/bin/env python3
"""Measure in-flight load behavior across a lock or empty-stream stall on AIE2 NPU1."""
import argparse
import csv
from datetime import datetime, timezone
from fnmatch import fnmatchcase
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from probe_checks import (
    verify_linked_abi,
    LOCK_DECL_RE,
    ProbeCheckError,
    physical_buffer_bases,
    require_completion_marker,
    require_environment,
    require_zero_fixture,
    self_test as run_probe_check_self_test,
    verify_control_flow,
    verify_all_delay_slots,
    verify_lock_bindings,
    verify_memory_accesses,
    verify_mov_immediate_ranges,
    verify_observer_start,
    verify_p06_stream,
    verify_p06_stage,
    verify_p06_stage_stream,
    verify_p06_straddle,
    verify_p06_tlast,
    verify_register_aliases,
    verify_sentinel_words,
)
from run_pipeline_hazards import BUFFER_LAYOUT, DEVICE, PACKET, WORDS, command
from run_pipeline_verified_flow import STATE_INITIALIZERS


HERE = Path(__file__).resolve().parent
BUILD = Path("/tmp/aie2_p06_lock_stall_build")
CASES = {
    f"p06_{stall}_{load}_{distance}": (vector, stall, distance)
    for stall in ("control", "lock", "ss_control", "ss")
    for load, vector in (("lda", 0), ("vlda", 1))
    for distance in (6, 7)
}
STAGE_CASES = {}
for stall, short in (("lock", "lock"), ("ss", "ss")):
    STAGE_CASES[f"p06_stage_control_{short}_lda_1"] = (0, "stage_control_" + stall, 1, 1)
    for distance in range(0 if stall == "lock" else 1, 9):
        if stall == "lock" and distance == 0:
            STAGE_CASES[f"p06_stage_lock_lda_0"] = (0, "stage_lock", 0, 1)
            continue
        STAGE_CASES[f"p06_stage_{short}_lda_{distance}"] = (0, "stage_" + stall, distance, 1)
    for distance in range(1, 9):
        STAGE_CASES[f"p06_stage_{short}_vlda_{distance}"] = (1, "stage_" + stall, distance, 1)
TLAST_CASES = {"p06_tlast_1": 1, "p06_tlast_0": 0}
CASES.update(STAGE_CASES)
CASES.update({case: (0, "tlast", 1, 0) for case in TLAST_CASES})
STRADDLE_CASES = {}
for stall, j in (("lock", 3), ("ss", 5)):
    for distance in (6, 7):
        STRADDLE_CASES[f"p06_straddle_{stall}_lda_j{j}_d{distance}"] = (
            0, stall, j, distance, False)
    STRADDLE_CASES[f"p06_straddle_{stall}_lda_j{j-1}_d6"] = (
        0, stall, j - 1, 6, False)
    for distance in (6, 7):
        STRADDLE_CASES[f"p06_straddle_control_{stall}_lda_j{j}_d{distance}"] = (
            0, stall, j, distance, True)
    for distance in (6, 7):
        STRADDLE_CASES[f"p06_straddle_{stall}_vlda_j{j}_d{distance}"] = (
            1, stall, j, distance, False)
CASES.update(STRADDLE_CASES)
SS_TAGS = {case: 0x5EC0 + index for index, case in enumerate(
    case for case in CASES if case.startswith("p06_ss_"))}
STREAM_TAGS = dict(SS_TAGS)
STREAM_TAGS.update({case: 0x5F00 + i for i, case in enumerate(STAGE_CASES)
                    if STAGE_CASES[case][1].endswith("ss")})
STREAM_TAGS.update({case: 0x5F40 + i for i, (case, (vector, stall, j, distance, control))
                    in enumerate(STRADDLE_CASES.items()) if stall == "ss"})
SS_STATUS_WORD, SS_PAYLOAD_WORD, SS_STATUS_ENTRY_WORD = 47, 48, 49
OLD, NEW, DEST_OLD = 0x11223344, 0x55667788, 0xA5A55A5A
OLD_LANES = tuple(0x10203040 + index * 0x01010101 for index in range(8))
NEW_LANES = tuple(0x55667788 + index * 0x01010101 for index in range(8))
DEST_LANES = tuple(0xA0B00000 + index for index in range(8))
INITIAL = 0x5EADBEEF
OUTPUT_SENTINEL = 0xDEADBEEF
DIAGNOSTIC_CASE = "p06_control_lda_6"
TIMER_WORDS = slice(41, 44)
MARKER_WORD = 40
BREADCRUMB_WORDS = slice(44, 47)
BREADCRUMBS = (0x5A170001, 0x5A170002, 0x5A170003)
COMPLETION = 0x5A172E0F
FIELDS = ("case", "stall_type", "run_id", "status", "expected", "observed", "source",
          "srSS0_entry", "srSS0_snapshot", "ss_payload", "completion", "breadcrumbs",
          "check", "expected_ok", "classification")
STAGE_FIELDS = ("case", "dispatch_order", "timestamp_utc", "xrt_state", "marker", "timer_start", "timer_end",
                "timer_delta_raw", "consumer_words", "source_words", "srSS0_entry",
                "srSS0_snapshot", "ss_payload", "classification", "expected_ok",
                "sentinel_check", "build_directory")
STRADDLE_FIELDS = ("case", "dispatch_order", "timestamp_utc", "xrt_state", "marker", "j", "d",
                   "timer_start", "timer_end", "timer_delta_raw", "consumer_words",
                   "source_words", "srSS0_entry", "srSS0_snapshot", "ss_payload",
                   "classification", "expected_ok", "sentinel_check", "build_directory")
TLAST_FIELDS = ("case", "dispatch_order", "timestamp_utc", "xrt_state", "marker", "srSS0_entry",
                "blocking_payload", "blocking_status", "empty1_status", "empty2_status",
                "completion", "breadcrumbs", "check", "build_directory")


def case_shape(case):
    if case in STAGE_CASES:
        vector, mode, distance, _ = STAGE_CASES[case]
        stall = "lock" if "lock" in mode else "ss"
        return vector, stall, distance
    if case in TLAST_CASES:
        return 0, "tlast", 1
    if case in STRADDLE_CASES:
        vector, stall, _, distance, _ = STRADDLE_CASES[case]
        return vector, stall, distance
    return CASES[case]


def shared_image(vector):
    image = [INITIAL] * WORDS
    image[8:16] = OLD_LANES if vector else (OLD,) + (INITIAL,) * 7
    image[16:24] = NEW_LANES if vector else (NEW,) + (INITIAL,) * 7
    if vector:
        image[24:32] = DEST_LANES
    return tuple(image)


def _ss_read_succeeded(status):
    return bool(status & 0x2)


def evaluate_stage_readback(*, source_ok, breadcrumbs_ok, value_ok, is_control,
                            cycles, residual):
    checks = []
    if not source_ok:
        checks.append("observer source snapshot is not the expected new SRAM")
    if not breadcrumbs_ok:
        checks.append("missing or unexpected progress breadcrumbs")
    if not value_ok:
        checks.append("consumer value does not match the expected stage result")
    # Controls measured 20 cycles and stalls exceeded 150 cycles. The 60-cycle
    # floor is conservative and remains 100+ cycles below the observed stalls.
    if not is_control and cycles < 60:
        checks.append(f"stall interval {cycles} is below 60-cycle minimum")
    if residual:
        checks.append("nonblocking empty-SS read succeeded")
    if is_control and not value_ok:
        return "FAIL", checks
    return ("ERROR", checks) if checks else ("OBSERVED", checks)


def self_test_stage_readback():
    cases = [
        (True, True, True, True, 20, False, "OBSERVED"),
        (True, True, False, True, 20, False, "FAIL"),
        (False, True, True, False, 140, False, "ERROR"),
        (True, False, True, False, 140, False, "ERROR"),
        (True, True, True, False, 59, False, "ERROR"),
        (True, True, True, False, 60, True, "ERROR"),
    ]
    for source, crumbs, value, control, cycles, residual, expected in cases:
        status, _ = evaluate_stage_readback(source_ok=source, breadcrumbs_ok=crumbs,
                                            value_ok=value, is_control=control,
                                            cycles=cycles, residual=residual)
        if status != expected:
            raise AssertionError(f"stage readback self-test expected {expected}, got {status}")
    return len(cases)


def evaluate_straddle_readback(*, observed, old, new, sentinel, distance, control,
                               source_ok, breadcrumbs_ok, cycles, residual):
    expected = sentinel if distance == 6 else old
    if control:
        value_ok = observed == expected
    elif distance == 6:
        value_ok = observed in (sentinel, old)
    else:
        value_ok = observed == old
    status, checks = evaluate_stage_readback(
        source_ok=source_ok, breadcrumbs_ok=breadcrumbs_ok, value_ok=value_ok,
        is_control=control, cycles=cycles, residual=residual)
    if status == "OBSERVED":
        if control:
            classification = "control sentinel" if observed == sentinel else "control old SRAM"
        elif distance == 6 and observed == sentinel:
            classification = "sentinel: pipeline freeze preserved relative distance"
        elif distance == 6:
            classification = "old SRAM: in-flight load wrote back during stall"
        else:
            classification = "old SRAM: d=7 expectation"
        return status, checks, classification
    return status, checks, "; ".join(checks)


def self_test_straddle_readback():
    old, new, sentinel = 0x11223344, 0x55667788, 0xA5A55A5A
    cases = [
        (sentinel, 6, True, True, True, 20, False, "OBSERVED"),
        (old, 7, True, True, True, 20, False, "OBSERVED"),
        (sentinel, 6, False, True, True, 180, False, "OBSERVED"),
        (old, 6, False, True, True, 180, False, "OBSERVED"),
        (new, 6, False, True, True, 180, False, "ERROR"),
        (new, 7, False, True, True, 180, False, "ERROR"),
        (old, 7, False, True, True, 59, False, "ERROR"),
        (old, 7, False, False, True, 180, False, "ERROR"),
        (old, 7, False, True, False, 180, False, "ERROR"),
        (old, 7, False, True, True, 180, True, "ERROR"),
    ]
    for observed, distance, control, source_ok, crumbs_ok, cycles, residual, expected in cases:
        status, _, _ = evaluate_straddle_readback(
            observed=observed, old=old, new=new, sentinel=sentinel, distance=distance,
            control=control, source_ok=source_ok, breadcrumbs_ok=crumbs_ok,
            cycles=cycles, residual=residual)
        if status != expected:
            raise AssertionError(f"straddle readback expected {expected}, got {status}")
    return len(cases)


def self_test_ss_status_bits():
    expected = {0: False, 1: False, 2: True, 3: True}
    for status, has_data in expected.items():
        if _ss_read_succeeded(status) != has_data:
            raise AssertionError(f"incorrect srSS0 bit1 classification for 0x{status:x}")
    return len(expected)


def self_test_stage_windows():
    checks = 0
    for stall, distances in (("lock", range(9)), ("ss", range(1, 9))):
        for vector in (False, True):
            for control in (False, True):
                for j in distances:
                    if j == 0 and (vector or control):
                        continue
                    wait = "nop" if control else ("acq #0x3e, r4" if stall == "lock"
                                                   else "mov r7, ss")
                    load = "vlda wl0, [p5, #0x20]" if vector else "lda r6, [p5, #32]"
                    store = "vst wl0, [p6, #0x0]" if vector else "st r6, [p6, #0]"
                    if j == 0:
                        packets = [f"{load}; acq #0x3e, r4"]
                    else:
                        packets = [wait] + ["nop"] * (j - 1) + [load]
                    packets += ["nop"] * 7 + [store]
                    text = "00000000 <test_begin>:\n"
                    for index, packet in enumerate(packets):
                        text += f"{index * 2:08x}: 01 00         {packet}\n"
                    text += f"{len(packets) * 2:08x} <test_end>:\n"
                    verify_p06_stage(text, vector=vector, stall=stall,
                                     control=control, j=j)
                    checks += 1
    return checks


def self_test_straddle_windows():
    checks = 0
    for case, (vector, stall, j, d, control) in STRADDLE_CASES.items():
        wait = "nop" if control else ("acq #0x3e, r4" if stall == "lock"
                                       else "mov r7, ss")
        load = "vlda wl0, [p5, #0x20]" if vector else "lda r6, [p5, #32]"
        store = "vst wl0, [p6, #0x0]" if vector else "st r6, [p6, #0]"
        packets = [wait] + ["nop"] * (j - 1) + [load] + ["nop"] * (d - 1) + [store]
        text = "00000000 <test_begin>:\n"
        for index, packet in enumerate(packets):
            text += f"{index * 2:08x}: 01 00         {packet}\n"
        text += f"{len(packets) * 2:08x} <test_end>:\n"
        verify_p06_straddle(text, vector=bool(vector), stall=stall, control=control,
                            j=j, d=d)
        checks += 1
    return checks


def emit_design(directory, case, *, diag_early_start=False):
    from aie.dialects.aie import (
        AIEDevice, LockAction, ObjectFifoPort, buffer, core, device,
        external_func, flow, lock, object_fifo, tile, use_lock, WireBundle,
    )
    from aie.dialects.aiex import (
        dma_wait, npu_dma_memcpy_nd, npu_maskwrite32, runtime_sequence,
    )
    from aie.extras.context import mlir_mod_ctx
    import numpy as np

    tensor = np.ndarray[(WORDS,), np.dtype[np.int32]]
    with mlir_mod_ctx() as context:
        @device(AIEDevice.npu1_1col)
        def design():
            shim, tested, observer = tile(0, 0), tile(0, 2), tile(0, 3)
            vector, stall, _ = case_shape(case)
            initial = np.asarray(shared_image(vector), dtype=np.uint32).view(np.int32)
            shared = buffer(tested, tensor, name="shared", mem_bank=1,
                            initial_value=initial)
            stall_lock = lock(tested, lock_id=14, init=0, sym_name="stall_lock")
            gate_lock = lock(tested, lock_id=15, init=0, sym_name="observer_gate")
            output = object_fifo("p06_output", observer, shim, 1, tensor)
            if not diag_early_start:
                start = object_fifo("start", shim, observer, 1, tensor)
            if (case in SS_TAGS or case in TLAST_CASES or
                    (case in STAGE_CASES and STAGE_CASES[case][1].endswith("ss"))):
                flow(observer, WireBundle.Core, 0, tested, WireBundle.Core, 0)
            if case in STRADDLE_CASES and STRADDLE_CASES[case][1] == "ss":
                flow(observer, WireBundle.Core, 0, tested, WireBundle.Core, 0)
            obj = str(directory / "probe.o")
            probe = external_func("p06_probe", inputs=[tensor], link_with=obj)
            delay = external_func("p06_observer_delay", inputs=[], link_with=obj)
            syncpoint = external_func("p06_observer_syncpoint", inputs=[], link_with=obj)
            mutate = external_func("p06_observer_mutate", inputs=[tensor], link_with=obj)
            observe = external_func("p06_observe", inputs=[tensor, tensor], link_with=obj)

            @core(tested)
            def test_core():
                probe(shared)

            @core(observer)
            def observe_core():
                if not diag_early_start:
                    start.acquire(ObjectFifoPort.Consume, 1)
                result = output.acquire(ObjectFifoPort.Produce, 1)
                use_lock(gate_lock, LockAction.Release, value=1)
                syncpoint()
                delay()
                mutate(shared)
                if stall == "lock":
                    use_lock(stall_lock, LockAction.Release, value=1)
                    syncpoint()
                observe(shared, result)
                output.release(ObjectFifoPort.Produce, 1)
                if not diag_early_start:
                    start.release(ObjectFifoPort.Consume, 1)

            @runtime_sequence(tensor, tensor)
            def sequence(host_input, host_output):
                for row in (2, 3):
                    npu_maskwrite32(column=0, row=row, address=0x32038, value=1, mask=1)
                npu_dma_memcpy_nd(metadata=output, bd_id=0, mem=host_output,
                                  sizes=[1, 1, 1, WORDS])
                if not diag_early_start:
                    npu_dma_memcpy_nd(metadata=start, bd_id=1, mem=host_input,
                                      sizes=[1, 1, 1, WORDS])
                dma_wait(output)
                # Reset the tested core after the observer publishes readback.
                npu_maskwrite32(column=0, row=2, address=0x32000, value=2, mask=3)

        print(context.module)


def lock_id_for_issuer(lock_coordinate, lock_id, issuer_coordinate):
    """Encode a lock relative to its issuing tile using ISA chapter 8."""
    col, row = lock_coordinate
    issuer_col, issuer_row = issuer_coordinate
    offsets = {
        (0, 0): 48,
        (0, -1): 0,
        (-1, 0): 16,
        (0, 1): 32,
    }
    direction = (col - issuer_col, row - issuer_row)
    if direction not in offsets:
        raise RuntimeError(
            f"lock tile {lock_coordinate} is not local or adjacent to issuer {issuer_coordinate}")
    return offsets[direction] + lock_id


def lock_ids_from_physical_mlir(physical_mlir, case):
    coordinates = {}
    for match in LOCK_DECL_RE.finditer(physical_mlir):
        coordinates[match.group("name")] = (
            (int(match.group("column")), int(match.group("row"))),
            int(match.group("lock_id")),
        )
    expected_names = {"observer_gate": 15}
    if case_shape(case)[1] == "lock":
        expected_names["stall_lock"] = 14
    result = {}
    for name, expected_id in expected_names.items():
        if name not in coordinates:
            raise RuntimeError(f"physical MLIR does not declare lock {name}")
        tile_coordinate, lock_id = coordinates[name]
        if tile_coordinate != (0, 2) or lock_id != expected_id:
            raise RuntimeError(
                f"physical lock {name} is {(tile_coordinate, lock_id)}, expected ((0, 2), {expected_id})")
        result[name] = lock_id_for_issuer(tile_coordinate, lock_id, (0, 2))
    return result


def verify_image(directory, case, *, diag_early_start=False):
    vector, stall, distance = case_shape(case)
    for row, symbol in ((2, "p06_probe"), (3, "p06_observe")):
        disassembly = (directory / f"linked_{row}.dis").read_text()
        verify_linked_abi(__file__, directory / "probe.s", disassembly)
        if f"<{symbol}>:" not in disassembly:
            raise RuntimeError(f"missing linked function {symbol}")
    disassembly = (directory / "linked_2.dis").read_text()
    body = disassembly.split("<test_begin>:", 1)[1].split("<test_end>:", 1)[0]
    packets = [match[1] for line in body.splitlines() if (match := PACKET.match(line))]
    load = r"vlda\s+wl0,\s*\[p5, #(?:0x20|32)\]" if vector else r"lda\s+r6,\s*\[p5, #(?:0x20|32)\]"
    physical = (directory / "input_with_addresses.mlir").read_text()
    lock_ids = lock_ids_from_physical_mlir(physical, case)
    if stall == "lock":
        wait = rf"acq\s+#(?:0x)?{lock_ids['stall_lock']:x},\s*r4"
    elif stall == "ss":
        wait = r"mov\s+r7,\s*ss"
    else:
        wait = "nop"
    consumer = r"vst\s+wl0,\s*\[p6, #0x?0?\]" if vector else r"st\s+r6,\s*\[p6, #0x?0?\]"
    if case in STRADDLE_CASES:
        vector_case, stall_case, j, d, control = STRADDLE_CASES[case]
        verify_p06_straddle(disassembly, vector=bool(vector_case), stall=stall_case,
                            control=control, j=j, d=d)
        expected = None
    elif case in STAGE_CASES:
        _, mode, j, _ = STAGE_CASES[case]
        control = mode.startswith("stage_control_")
        stage_stall = "lock" if "lock" in mode else "ss"
        try:
            verify_p06_stage(disassembly, vector=vector, stall=stage_stall,
                             control=control, j=j)
        except ProbeCheckError as exc:
            raise RuntimeError(f"stage static check failed: {exc}") from exc
        expected = None
    elif case in TLAST_CASES:
        expected = ["nop"]
    else:
        expected = [load, wait]
        expected += ["nop"] * (distance - 2) + [consumer]
    if expected is not None and (len(packets) != len(expected) or any(
        not re.fullmatch(pattern, packet, re.I) for pattern, packet in zip(expected, packets)
    )):
        raise RuntimeError(f"unexpected stall-probe instruction packets: {packets}")

    bases = physical_buffer_bases(physical)
    if "shared" not in bases:
        raise RuntimeError("shared buffer base is absent from physical MLIR")
    try:
        verify_memory_accesses(disassembly, shared_base=bases["shared"],
                                start_label="probe_body_begin", end_label="probe_body_end",
                                function_label="p06_probe")
        verify_register_aliases(disassembly, body_start="probe_body_begin",
                                test_start="test_begin", test_end="test_end",
                                function_label="p06_probe")
        verify_control_flow(disassembly)
        verify_all_delay_slots(disassembly)
        observer = (directory / "linked_3.dis").read_text()
        # The observed tile is directly south of the observer.
        observer_base = bases["shared"] - 0x30000
        output_base = bases["p06_output__buf0"]
        verify_memory_accesses(observer, shared_base=observer_base,
                                start_label="p06_mutate_body_begin",
                                end_label="p06_mutate_body_end",
                                function_label="p06_observer_mutate")
        verify_register_aliases(observer, body_start="p06_mutate_body_begin",
                                test_start="p06_mutate_test_begin",
                                test_end="p06_mutate_body_end",
                                function_label="p06_observer_mutate")
        verify_memory_accesses(observer, shared_base=observer_base,
                                start_label="p06_observer_memory_begin",
                                end_label="p06_observer_memory_end",
                                initial_pointer_offsets=(("p1", output_base - observer_base),),
                                function_label="p06_observe")
        verify_all_delay_slots(observer)
        expected_locks = {"observer_gate": 15}
        if stall == "lock":
            expected_locks["stall_lock"] = 14
        verify_lock_bindings(physical, disassembly, observer,
                             expected_locks=expected_locks)
        if not diag_early_start:
            verify_observer_start(physical)
        if case in SS_TAGS:
            verify_p06_stream(physical, disassembly, observer, vector=vector,
                              control=stall == "ss_control", payload=SS_TAGS[case])
        if ((case in STAGE_CASES and STAGE_CASES[case][1].endswith("ss")) or
                (case in STRADDLE_CASES and STRADDLE_CASES[case][1] == "ss")):
            verify_p06_stage_stream(physical, disassembly, observer, vector=vector,
                                    payload=STREAM_TAGS[case])
        if case in TLAST_CASES:
            verify_p06_tlast(physical, disassembly, observer, tlast=bool(TLAST_CASES[case]),
                             payload=0x5F10 + TLAST_CASES[case])
    except ProbeCheckError as exc:
        raise RuntimeError(f"probe static check failed: {exc}") from exc
    for label, length in (("p06_delay", 128), ("p06_read_delay", 256)):
        start = observer.find(f"<{label}_begin>:")
        end = observer.find(f"<{label}_end>:")
        if start < 0 or end <= start:
            raise RuntimeError(f"observer is missing bounded {label} labels")
        delay_packets = [match[1] for line in observer[start:end].splitlines()
                         if (match := PACKET.match(line))]
        if delay_packets != ["nop"] * length:
            raise RuntimeError(
                f"observer {label} has {len(delay_packets)} packets, expected {length} nops")
    exits = [line for line in physical.splitlines() if "aie.masterset" in line]
    if not exits or any("keep_pkt_header = true" not in line for line in exits):
        raise RuntimeError("missing keep_pkt_header = true on a packet route")
    sequence = physical.split("aie.runtime_sequence", 1)[1].split("aie.shim_dma_allocation", 1)[0]
    wait_op = re.search(r"aiex\.npu\.dma_wait \{symbol = @p06_output__shim_alloc\}", sequence)
    reset = re.search(r"aiex\.npu\.maskwrite32\(%c204800_i32, %c2_i32, %c3_i32\)"
                      r" \{column = 0 : i32, row = 2 : i32\}", sequence)
    if not wait_op or not reset or wait_op.start() >= reset.start():
        raise RuntimeError("tested-core reset must follow the observer output DMA wait")

    observer = (directory / "linked_3.dis").read_text()
    def observer_position(fragment, start=0):
        position = observer.find(fragment, start)
        if position < 0:
            raise RuntimeError(f"observer linked program is missing {fragment}")
        return position

    ordered_operations = [observer_position("rel\t#0xf")]
    cursor = ordered_operations[-1]
    for symbol in ("p06_observer_delay", "p06_observer_mutate"):
        cursor = observer_position(symbol)
        ordered_operations.append(cursor)
    if stall == "lock":
        cursor = observer_position("rel\t#0xe")
        ordered_operations.append(cursor)
    ordered_operations.append(observer_position("p06_observe", ordered_operations[-1] + 1))
    if ordered_operations != sorted(ordered_operations):
        raise RuntimeError(
            "linked observer lock release order is wrong; target must start before "
            "the delay/mutation and unlock must precede the bounded snapshot")
    if (f"movxm\tp0, #{bases['shared']:#x}" not in disassembly
            or f"movxm\tp0, #{observer_base:#x}" not in observer
            or not re.search(rf"movxm\s+p\d, #{output_base:#x}\s*\n"
                             r"\s*[\da-f]+:\s+R_AIE_42\s+p06_output__buf0\b", observer)):
        raise RuntimeError("unexpected tested-buffer or observer-output addresses")


def build_case(case, directory, peano, env, *, diag_early_start=False):
    directory.mkdir()
    vector, stall, distance = case_shape(case)
    stage = STAGE_CASES.get(case)
    stage_mode = stage[1] if stage else ""
    straddle = STRADDLE_CASES.get(case)
    straddle_stall = straddle[1] if straddle else ""
    straddle_control = bool(straddle and straddle[4])
    source = directory / "probe.s"
    stall_value = int(stall in ("lock", "ss"))
    state_init = "\n".join(f"    {instruction}" for _, instruction in STATE_INITIALIZERS)
    template = (f".set P06_VECTOR, {vector}\n.set P06_STALL, {stall_value}\n"
        f".set P06_STREAM, {int(case in SS_TAGS or bool(stage and stage_mode.endswith('ss')) or straddle_stall == 'ss')}\n"
                        f".set P06_STAGE, {int(case in STAGE_CASES)}\n"
                        f".set P06_STRADDLE, {int(case in STRADDLE_CASES)}\n"
                        f".set P06_STAGE_LOCK, {int(stage_mode.endswith('lock') or straddle_stall == 'lock')}\n"
                        f".set P06_STAGE_SS, {int(stage_mode.endswith('ss') or straddle_stall == 'ss')}\n"
                        f".set P06_STAGE_CONTROL, {int(stage_mode.startswith('stage_control_') or straddle_control)}\n"
                        f".set P06_J, {stage[2] if stage else straddle[2] if straddle else 1}\n"
                        f".set P06_STAGE_J0, {int(bool(stage and stage[2] == 0))}\n"
                        f".set P06_TLAST, {int(case in TLAST_CASES)}\n"
                        f".set P06_TLAST_VALUE, {TLAST_CASES.get(case, 0)}\n"
                        f".set P06_DISTANCE, {straddle[3] if straddle else distance}\n" +
                        (HERE / "p06_lock_stall.s").read_text().replace(
                            "P06_STATE_INIT", state_init).replace(
                            "P06_PAYLOAD", str(STREAM_TAGS.get(
                                case, 0x5F10 + TLAST_CASES.get(case, 0)))))

    def assemble(gate_lock, stall_lock):
        generated = (template.replace("P06_GATE_LOCK", str(gate_lock))
                     .replace("P06_STALL_LOCK", str(stall_lock)))
        verify_mov_immediate_ranges(generated)
        source.write_text(generated)
        log = directory / "assembler.log"
        if command([peano / "clang", "--target=aie2", "-c", source,
                    "-o", directory / "probe.o"], log, env, timeout=20):
            raise RuntimeError(f"assembly failed; see {log}")
    fixture = [0] * WORDS
    require_zero_fixture(fixture)
    (directory / "input.bin").write_bytes(BUFFER_LAYOUT.pack(*fixture))
    design = directory / "probe.mlir"
    emit_args = [sys.executable, __file__, "--emit-design", directory, case]
    if diag_early_start:
        emit_args.append("--diag-early-start")
    if command(emit_args, design, env, timeout=30):
        raise RuntimeError(f"MLIR generation failed; see {design}")

    # First link obtains the physical MLIR lock resources. Reassemble and link
    # once more with issuer-relative IDs derived from those declarations.
    assemble(15, 14)
    log = directory / "compile.log"
    if command(["aiecc", "--get-xclbin", "--get-npu-insts", "--xclbin-name=probe.xclbin",
                "--npu-insts-name=insts.bin", "--get-input-with-addresses", design],
               log, env, timeout=120):
        raise RuntimeError(f"image compilation failed; see {log}")
    physical = (directory / "input_with_addresses.mlir").read_text()
    lock_ids = lock_ids_from_physical_mlir(physical, case)
    from shutil import rmtree
    rmtree(directory / "probe.mlir.prj", ignore_errors=True)
    for generated in (directory / "probe.xclbin", directory / "insts.bin"):
        generated.unlink(missing_ok=True)
    assemble(lock_ids["observer_gate"], lock_ids.get("stall_lock", 62))
    if command(["aiecc", "--get-xclbin", "--get-npu-insts", "--xclbin-name=probe.xclbin",
                "--npu-insts-name=insts.bin", "--get-input-with-addresses", design],
               log, env, timeout=120):
        raise RuntimeError(f"final image compilation failed; see {log}")
    for row in (2, 3):
        elf, = (directory / "probe.mlir.prj").glob(f"elfs_main_core_0_{row}/*.elf")
        log = directory / f"linked_{row}.dis"
        if command([peano / "llvm-objdump", "-dr", elf], log, env, timeout=20):
            raise RuntimeError(f"disassembly failed; see {log}")
    verify_image(directory, case, diag_early_start=diag_early_start)


def check_device(ready_file):
    if not ready_file.is_file():
        raise RuntimeError(f"waiting for NPU handoff file: {ready_file}")
    if not DEVICE.is_char_device():
        raise RuntimeError(f"NPU device unavailable: {DEVICE}")
    status = subprocess.run(["fuser", "-v", str(DEVICE)], capture_output=True,
                            text=True, timeout=5)
    if status.returncode != 1 or status.stdout.strip() or status.stderr.strip():
        raise RuntimeError(f"NPU occupancy check failed: {status.stdout} {status.stderr}")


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

    def create_buffer(index, data, flags):
        bo = pyxrt.bo(device, len(data), flags, kernel.group_id(index))
        np.frombuffer(bo.map(), dtype=np.uint8)[:len(data)] = np.frombuffer(
            data, dtype=np.uint8)
        bo.sync(pyxrt.xclBOSyncDirection.XCL_BO_SYNC_BO_TO_DEVICE, len(data), 0)
        return bo

    inst_bo = create_buffer(1, insts, pyxrt.bo.cacheable)
    input_bo = create_buffer(3, fixture, pyxrt.bo.host_only)
    sentinel = BUFFER_LAYOUT.pack(*([OUTPUT_SENTINEL] * WORDS))
    output_bo = create_buffer(4, sentinel, pyxrt.bo.host_only)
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


def utc_timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def run_tlast_case(case, directory, run_id, env, ready_file, writer, dispatch_order):
    check_device(ready_file)
    output = directory / f"output_{run_id}.bin"
    log = directory / f"run_{run_id}.log"
    if command([sys.executable, __file__, "--dispatch-image", directory, output],
               log, env, timeout=60):
        raise RuntimeError(f"dispatch failed; see {log}")
    dispatched_at = utc_timestamp()
    words = BUFFER_LAYOUT.unpack(output.read_bytes())
    tlast = TLAST_CASES[case]
    payload_expected = 0x5F10 + tlast
    entry, payload, blocking, empty1, empty2 = words[49:54]
    allowed = {MARKER_WORD, *range(41, 44), *range(44, 47), *range(49, 54)}
    require_completion_marker(words, COMPLETION, word=MARKER_WORD)
    verify_sentinel_words(words, initial_image=shared_image(False), allowed_words=allowed)
    expected_blocking = 2 | tlast
    if payload != payload_expected or blocking != expected_blocking:
        raise RuntimeError(f"blocking SS result mismatch: payload=0x{payload:08x}, "
                           f"status=0x{blocking:08x}, expected tag/status "
                           f"0x{payload_expected:08x}/0x{expected_blocking:08x}")
    if empty1 & 2 or empty2 & 2:
        raise RuntimeError(f"nonblocking empty read succeeded: 0x{empty1:08x}, 0x{empty2:08x}")
    breadcrumbs = words[BREADCRUMB_WORDS]
    if breadcrumbs != BREADCRUMBS:
        raise RuntimeError(f"missing progress breadcrumbs: {breadcrumbs}")
    status = (log.read_text().strip())
    if "ERT_CMD_STATE_COMPLETED" not in status:
        raise RuntimeError(f"XRT dispatch did not complete: {status}")
    writer.writerow((case, dispatch_order, dispatched_at, "ERT_CMD_STATE_COMPLETED",
                     f"0x{words[MARKER_WORD]:08x}",
                     f"0x{entry:08x}", f"0x{payload:08x}", f"0x{blocking:08x}",
                     f"0x{empty1:08x}", f"0x{empty2:08x}",
                     f"start={words[41]};end={words[42]};cycles={words[43]}",
                     " ".join(f"0x{x:08x}" for x in breadcrumbs), "PASS",
                     str(directory)))
    return (case, "PASS", payload, blocking, empty1, empty2)


def run_case(case, directory, run_id, env, ready_file, writer, *, diag_early_start=False,
             dispatch_order=1, csv_mode="legacy"):
    if case in TLAST_CASES:
        return run_tlast_case(case, directory, run_id, env, ready_file, writer,
                              dispatch_order)
    if case == "p06_ss_control_lda_6" and csv_mode == "tlast":
        # The TLAST sequence includes this SS control as a status carryover check.
        tlast_control = True
    else:
        tlast_control = False
    check_device(ready_file)
    vector, stall, distance = case_shape(case)
    output = directory / f"output_{run_id}.bin"
    log = directory / f"run_{run_id}.log"
    if command([sys.executable, __file__, "--dispatch-image", directory, output],
               log, env, timeout=60):
        raise RuntimeError(f"dispatch failed; see {log}")
    dispatched_at = utc_timestamp()
    words = BUFFER_LAYOUT.unpack(output.read_bytes())
    start, end, cycles = words[TIMER_WORDS]
    breadcrumbs = words[BREADCRUMB_WORDS]
    complete = words[MARKER_WORD]
    progress = (f"marker=0x{complete:08x}; "
                f"breadcrumbs={' '.join(f'0x{value:08x}' for value in breadcrumbs)}")
    print(f"{case} #{run_id}: {progress}", flush=True)
    count = 8 if vector else 1
    allowed = {*range(8, 8 + count), *range(32, 32 + count),
               *range(MARKER_WORD, BREADCRUMB_WORDS.stop)}
    stage_ss = case in STAGE_CASES and STAGE_CASES[case][1].endswith("ss")
    straddle_ss = case in STRADDLE_CASES and STRADDLE_CASES[case][1] == "ss"
    ss_case = case in SS_TAGS or stage_ss or straddle_ss
    if ss_case:
        allowed.update((SS_STATUS_WORD, SS_PAYLOAD_WORD, SS_STATUS_ENTRY_WORD))
    try:
        if not diag_early_start:
            require_completion_marker(words, COMPLETION, word=MARKER_WORD)
        verify_sentinel_words(words, initial_image=shared_image(vector),
                              allowed_words=allowed)
    except ProbeCheckError as exc:
        raise RuntimeError(
            f"{exc}; stop the batch and run acq_control health check before another dispatch") from exc
    observed = words[32:32 + count]
    source = words[8:8 + count]
    ss_entry = words[SS_STATUS_ENTRY_WORD] if ss_case else None
    ss_status = words[SS_STATUS_WORD] if ss_case else None
    ss_payload = words[SS_PAYLOAD_WORD] if ss_case else None
    ss_residual = ss_case and _ss_read_succeeded(ss_status)
    expected_ss_payload = SS_TAGS.get(case, STREAM_TAGS.get(case))
    if ss_case and ss_payload != expected_ss_payload:
        raise RuntimeError(
            f"SS payload marker mismatch: got 0x{ss_payload:08x}, "
            f"expected 0x{expected_ss_payload:08x}; stop the batch")
    old_sram = OLD_LANES if vector else (OLD,)
    destination_sentinel = DEST_LANES if vector else (DEST_OLD,)
    expected = destination_sentinel if distance == 6 else old_sram
    is_control = stall in ("control", "ss_control") and not diag_early_start
    is_stage = case in STAGE_CASES
    is_straddle = case in STRADDLE_CASES
    is_stage_row = is_stage or is_straddle or (tlast_control and ss_case)
    if is_straddle:
        _, _, _, distance, is_control = STRADDLE_CASES[case]
    if is_stage:
        stage_mode = STAGE_CASES[case][1]
        is_control = stage_mode.startswith("stage_control_")
        expected = old_sram
        if observed not in (old_sram, NEW_LANES if vector else (NEW,)):
            raise RuntimeError(f"unexpected post-stall load value: {observed}")
    if is_straddle and not is_control:
        allowed_values = ((destination_sentinel, old_sram) if distance == 6 else (old_sram,))
        if observed not in allowed_values:
            raise RuntimeError(f"unexpected straddle consumer value: {observed}")
    expected_ok = observed == expected
    vector_fallback = is_control and vector and distance == 6 and observed == old_sram
    checks = []
    if vector_fallback:
        checks.append("vector consumer sees old SRAM without a stall; d=6 cannot distinguish")
    elif is_control and not expected_ok:
        checks.append("control consumer value does not match the expected d=6/d=7 value")
    if source != (NEW_LANES if vector else (NEW,)):
        checks.append("snapshot does not show the new source value")
    if ss_residual:
        checks.append(f"nonblocking empty-SS read succeeded (srSS0=0x{ss_status:08x})")
    if not diag_early_start and breadcrumbs != BREADCRUMBS:
        checks.append("missing or unexpected progress breadcrumbs")
    if not is_control or vector_fallback:
        status = "OBSERVED"
    else:
        status = "PASS" if expected_ok else "FAIL"
    if ss_residual:
        status = "ERROR"
    classification = ("control expected" if is_control and expected_ok else
                      "control mismatch" if is_control else "observation only")
    if ss_case:
        classification += (f"; srSS0 entry=0x{ss_entry:08x}, "
                           f"empty-read=0x{ss_status:08x}")
        if ss_entry & 1 or ss_status & 1:
            classification += "; srSS0 bit0=1 (TLAST status; unexplained)"
    row = (case, "ss" if case in SS_TAGS else "lock", run_id, status,
           " ".join(f"0x{value:08x}" for value in expected) if is_control else "",
           " ".join(f"0x{value:08x}" for value in observed),
           " ".join(f"0x{value:08x}" for value in source),
           "" if ss_entry is None else f"0x{ss_entry:08x}",
           "" if ss_status is None else f"0x{ss_status:08x}",
           "" if ss_payload is None else f"0x{ss_payload:08x}",
           f"0x{complete:08x};cycles={cycles};start={start};end={end}",
           " ".join(f"0x{value:08x}" for value in breadcrumbs),
           "; ".join(checks), ("yes" if expected_ok else "no") if is_control else "",
           classification)
    if is_stage_row:
        source_ok = source == (NEW_LANES if vector else (NEW,))
        crumbs_ok = breadcrumbs == BREADCRUMBS
        if is_straddle:
            _, _, j, d, _ = STRADDLE_CASES[case]
            result_status, stage_checks, stage_classification = evaluate_straddle_readback(
                observed=observed, old=old_sram, new=NEW_LANES if vector else (NEW,),
                sentinel=destination_sentinel, distance=d, control=is_control,
                source_ok=source_ok, breadcrumbs_ok=crumbs_ok,
                cycles=cycles, residual=ss_residual)
            value_ok = observed == expected if is_control else result_status == "OBSERVED"
        else:
            value_ok = observed == expected if is_control else observed in (
                old_sram, NEW_LANES if vector else (NEW,))
            result_status, stage_checks = evaluate_stage_readback(
                source_ok=source_ok, breadcrumbs_ok=crumbs_ok, value_ok=value_ok,
                is_control=is_control, cycles=cycles, residual=ss_residual)
            stage_classification = ("control old SRAM" if is_control and value_ok else
                                    "control mismatch" if is_control else
                                    "old SRAM: load passed the stall" if observed == old_sram else
                                    "new SRAM: load blocked by the stall")
        checks.extend(stage_checks)
        error = result_status in ("FAIL", "ERROR")
        classification = stage_classification
        if ss_case:
            classification += (f"; srSS0 entry=0x{ss_entry:08x}, empty-read=0x{ss_status:08x}, "
                               f"payload=0x{ss_payload:08x}")
        if csv_mode == "straddle":
            _, _, j, d, _ = STRADDLE_CASES[case]
            writer.writerow((case, dispatch_order, dispatched_at, "ERT_CMD_STATE_COMPLETED",
                             f"0x{complete:08x}", j, d, start, end, cycles,
                             " ".join(f"0x{x:08x}" for x in observed),
                             " ".join(f"0x{x:08x}" for x in source),
                             "" if ss_entry is None else f"0x{ss_entry:08x}",
                             "" if ss_status is None else f"0x{ss_status:08x}",
                             "" if ss_payload is None else f"0x{ss_payload:08x}",
                             classification,
                             "yes" if is_control and value_ok else "no" if is_control else "",
                             "PASS" if not error else "ERROR: " + "; ".join(checks),
                             str(directory)))
        elif csv_mode == "tlast":
            writer.writerow((case, dispatch_order, dispatched_at, "ERT_CMD_STATE_COMPLETED",
                             f"0x{complete:08x}", f"0x{ss_entry:08x}",
                             f"0x{ss_payload:08x}", "",
                             f"0x{ss_status:08x}", "",
                             f"start={start};end={end};cycles={cycles}",
                             " ".join(f"0x{x:08x}" for x in breadcrumbs),
                             "ERROR: " + "; ".join(checks) if error else "PASS",
                             str(directory)))
        else:
            writer.writerow((case, dispatch_order, dispatched_at, "ERT_CMD_STATE_COMPLETED",
                             f"0x{complete:08x}", start, end, cycles,
                             " ".join(f"0x{x:08x}" for x in observed),
                             " ".join(f"0x{x:08x}" for x in source),
                             "" if ss_entry is None else f"0x{ss_entry:08x}",
                             "" if ss_status is None else f"0x{ss_status:08x}",
                             "" if ss_payload is None else f"0x{ss_payload:08x}",
                             classification,
                             "yes" if is_control and value_ok else "no" if is_control else "",
                             "PASS" if not error else "ERROR: " + "; ".join(checks),
                             str(directory)))
        return (case, result_status, observed, source, cycles, classification)
    writer.writerow(row)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--compile-only", action="store_true")
    parser.add_argument("--case", default="*")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--diag-early-start", action="store_true",
                        help=f"skip the host start token for {DIAGNOSTIC_CASE}")
    parser.add_argument("--ready-file", type=Path,
                        help="require this handoff file before every dispatch")
    parser.add_argument("--dispatch-order-start", type=int, default=1)
    parser.add_argument("--csv-output", type=Path,
                        help="append runtime rows to the selected parent CSV")
    parser.add_argument("--csv-kind", choices=("stage", "tlast", "straddle"))
    args = parser.parse_args()
    if args.self_test:
        checks = run_probe_check_self_test()
        status_checks = self_test_ss_status_bits()
        stage_checks = self_test_stage_windows()
        readback_checks = self_test_stage_readback()
        straddle_checks = self_test_straddle_windows()
        straddle_readback_checks = self_test_straddle_readback()
        print(f"probe checks self-test passed ({checks} cases + "
              f"{status_checks} srSS0 bit checks + {stage_checks} stage windows + "
              f"{readback_checks} stage readback cases + {straddle_checks} straddle windows + "
              f"{straddle_readback_checks} straddle readback cases)")
        return 0
    patterns = args.case.split(",")
    selected = []
    for pattern in patterns:
        selected.extend(case for case in CASES
                        if fnmatchcase(case, pattern) and case not in selected)
    if not selected or args.repeat < 1:
        parser.error("select at least one case and a positive repeat count")
    if args.diag_early_start and selected != [DIAGNOSTIC_CASE]:
        parser.error(f"--diag-early-start requires --case {DIAGNOSTIC_CASE}")
    if not args.compile_only and args.ready_file is None:
        parser.error("pass --ready-file before dispatching to the NPU")
    tlast_group = args.csv_kind == "tlast" or (any(case in TLAST_CASES for case in selected)
                   and all(case in TLAST_CASES or case == "p06_ss_control_lda_6"
                           for case in selected))
    straddle_group = args.csv_kind == "straddle" or (
        selected and all(case in STRADDLE_CASES for case in selected))
    if straddle_group:
        output_fields = STRADDLE_FIELDS
    elif selected and tlast_group:
        output_fields = TLAST_FIELDS
    elif args.csv_kind == "stage" or (selected and all(case in STAGE_CASES for case in selected)):
        output_fields = STAGE_FIELDS
    elif any(case in TLAST_CASES or case in STAGE_CASES or case in STRADDLE_CASES
             for case in selected) and not args.compile_only:
        parser.error("run legacy, stage-distance, and TLAST cases in separate invocations")
    else:
        output_fields = FIELDS
    try:
        require_environment()
    except ProbeCheckError as exc:
        parser.error(str(exc))

    BUILD.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="run-", dir=BUILD))
    (work / "tmp").mkdir()
    env = dict(os.environ, NPU2="0", PYTHONDONTWRITEBYTECODE="1",
               NPU_CACHE_HOME=str(work / "cache"), TMPDIR=str(work / "tmp"))
    peano = Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin"
    print(work, flush=True)
    for case in selected:
        try:
            build_case(case, work / case, peano, env, diag_early_start=args.diag_early_start)
        except (OSError, RuntimeError, ValueError, IndexError, subprocess.TimeoutExpired) as exc:
            print(f"{case}: build failed: {exc}", file=sys.stderr)
            return 1
    if args.compile_only:
        print("Offline build and packet checks passed")
        return 0

    results_path = args.csv_output or (work / "results.csv")
    results_path.parent.mkdir(parents=True, exist_ok=True)
    append = bool(args.csv_output and results_path.exists() and results_path.stat().st_size)
    with results_path.open("a" if append else "w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        if not append:
            writer.writerow(output_fields)
        file.flush()
        dispatch_order = args.dispatch_order_start
        for case in selected:
            for run_id in range(1, args.repeat + 1):
                stage_row = (case in STAGE_CASES or case in STRADDLE_CASES or
                             (tlast_group and case == "p06_ss_control_lda_6"))
                try:
                    row = run_case(case, work / case, run_id, env, args.ready_file, writer,
                                   diag_early_start=args.diag_early_start,
                                   dispatch_order=dispatch_order,
                                   csv_mode="straddle" if straddle_group else
                                   "tlast" if tlast_group else
                                   "stage" if case in STAGE_CASES else "legacy")
                    dispatch_order += 1
                    file.flush()
                    state_index = 1 if stage_row or case in TLAST_CASES else 3
                    detail_index = 5 if stage_row else 2 if case in TLAST_CASES else 5
                    print(f"{case} #{run_id}: {row[state_index]} {row[detail_index]}", flush=True)
                    if row[state_index] in ("FAIL", "ERROR"):
                        print("stopping the batch after a readback or residual-status failure",
                              file=sys.stderr)
                        return 1
                except (OSError, RuntimeError, ValueError, IndexError,
                        subprocess.TimeoutExpired) as exc:
                    if stage_row:
                        if straddle_group:
                            _, _, j, d, _ = STRADDLE_CASES[case]
                            writer.writerow((case, dispatch_order, utc_timestamp(), "ERROR", "", j, d,
                                             "", "", "", "", "", "", "", "", "dispatch error",
                                             "", str(exc), str(work / case)))
                        else:
                            writer.writerow((case, dispatch_order, utc_timestamp(), "ERROR", "", "", "", "", "",
                                             "", "", "", "dispatch error", "", str(exc), str(work / case)))
                    elif case in TLAST_CASES:
                        writer.writerow((case, dispatch_order, utc_timestamp(), "ERROR", "", "", "", "", "",
                                         "", "", str(exc), str(work / case)))
                    else:
                        writer.writerow((case, "ss" if case in SS_TAGS else "lock", run_id,
                                         "ERROR", "", "", "", "", "", "", "", "",
                                         str(exc), "", "dispatch error"))
                    file.flush()
                    print(f"{case} #{run_id}: ERROR {exc}", file=sys.stderr)
                    return 1
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] != ["--self-test"]:
        try:
            require_environment()
        except ProbeCheckError as exc:
            print(str(exc), file=sys.stderr)
            raise SystemExit(2)
    if sys.argv[1:2] == ["--emit-design"]:
        emit_design(Path(sys.argv[2]), sys.argv[3],
                    diag_early_start=sys.argv[4:] == ["--diag-early-start"])
    elif sys.argv[1:2] == ["--dispatch-image"]:
        dispatch_image(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise SystemExit(main())
