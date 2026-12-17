#!/usr/bin/env python3
"""Measure how AIE2 core data addresses 0x00000-0x7FFFF map to memory modules on NPU1."""

import argparse
import csv
from dataclasses import dataclass
from fnmatch import fnmatchcase
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from probe_checks import verify_linked_abi

from run_pipeline_hazards import BUFFER_LAYOUT, DEVICE, PACKET, WORDS, command, dispatch_image


HERE = Path(__file__).resolve().parent
INITIAL_WORD = 0x12345678
READY = 0x13579BDF
RESULT_DONE = 0xB10B0001
END_MARK = 0xB10B0002
DIRECTIONS = ("south", "west", "north", "local")
WINDOW_BASE = (0x40000, 0x50000, 0x60000, 0x70000)
# 在四个 memory module 内预写签名的偏移。偏移 0 的区域在北侧和本地属于栈，不预写。
SIGNATURE_OFFSETS = (0x0000, 0x1000, 0x2000, 0x7FFC, 0xFFFC)
BASELINE_OFFSETS = (0x0000, 0x1000, 0x7FFC, 0xFFFC)
SCRATCH_OFFSET = 0x2000
TARGET_COLUMN, TARGET_ROW = 1, 3
PHYSICAL = ((1, 2), (0, 3), (1, 4), (1, 3))
EVENT_NAMES = {
    55: "PM_REG_ACCESS_FAILURE", 56: "STREAM_PKT_PARITY_ERROR", 57: "CONTROL_PKT_ERROR",
    58: "AXI_MM_SLAVE_ERROR", 59: "INSTR_DECOMPRSN_ERROR", 60: "DM_ADDRESS_OUT_OF_RANGE",
    61: "PM_ECC_ERROR_SCRUB_CORRECTED", 62: "PM_ECC_ERROR_SCRUB_2BIT", 63: "PM_ECC_ERROR_1BIT",
    64: "PM_ECC_ERROR_2BIT", 65: "PM_ADDRESS_OUT_OF_RANGE", 66: "DM_ACCESS_TO_UNAVAILABLE",
    67: "LOCK_ACCESS_TO_UNAVAILABLE", 68: "INSTR_WARNING", 69: "INSTR_ERROR",
    70: "DECOMPRESSION_UNDERFLOW", 71: "STREAM_SWITCH_PORT_PARITY_ERROR", 72: "PROCESSOR_BUS_ERROR",
}
STATUS_BITS = {
    21: "processor_bus_stall", 20: "done", 19: "error_halt", 18: "ecc_scrubbing_stall",
    17: "ecc_error_stall", 16: "debug_halt", 15: "cascade_mcd", 14: "cascade_scd",
    12: "stream_ms0", 10: "stream_ss0", 9: "lock_E", 8: "lock_N", 7: "lock_W", 6: "lock_S",
    5: "mem_E", 4: "mem_N", 3: "mem_W", 2: "mem_S", 1: "reset", 0: "enable",
}
FIELDS = ("case", "kind", "test_addr", "partner_addr", "run_id", "status", "ready", "early_done",
          "late_done", "result", "result_label", "status_pre", "status_post", "stall_bits_post",
          "events_pre", "events_post", "error_events", "extra_words", "extra_labels", "check")


def signature(direction, offset):
    return ((0xA0 + direction) << 24) | (0x5A << 16) | offset


SIGNATURES = {signature(d, o): f"{DIRECTIONS[d]}@0x{o:04x}"
              for d in range(4) for o in SIGNATURE_OFFSETS}


def label(word):
    if word == INITIAL_WORD:
        return "untouched"
    if word == 0:
        return "zero"
    if word == 0xFFFFFFFF:
        return "ones"
    return SIGNATURES.get(word, f"other:{word:08x}")


@dataclass(frozen=True)
class Case:
    name: str
    kind: int  # 0 高窗口基线，1 低窗口读，2 低窗口写，3 post-increment 跨界
    address: int = 0
    deref: bool = False

    @property
    def partner(self):
        return self.address ^ 0x40000


def build_cases():
    cases = [Case("high_base", 0)]
    low = [(w << 16) + offset for offset in (0x1000, 0x0000, 0x7FFC, 0xFFFC) for w in range(4)]
    cases += [Case(f"low_{address:05x}", 1, address) for address in low]
    cases += [Case(f"write_w{w}", 2, (w << 16) + SCRATCH_OFFSET) for w in range(4)]
    cases += [Case("postinc_low", 3, 0x3FFFC, True), Case("postinc_high", 3, 0x7FFFC, False)]
    return tuple(cases)


CASES = build_cases()


def render_source(template, case):
    offset = case.address & 0xFFFF
    text = template
    for token, value in (("TEST_ADDR", case.address), ("WRITE_VALUE", 0xC0DE0000 | (case.address >> 16)),
                         *((f"HIGH_{name.upper()}", base + offset)
                           for name, base in zip(DIRECTIONS, WINDOW_BASE))):
        text = text.replace(token, f"0x{value:x}")
    return f".set PROBE_KIND, {case.kind}\n.set POST_DEREF, {int(case.deref)}\n" + text


def emit_design(directory, case):
    import numpy as np
    from aie.dialects.aie import (
        AIEDevice, ObjectFifoPort, buffer, core, device, external_func,
        lock, object_fifo, tile,
    )
    from aie.dialects.aiex import dma_wait, npu_dma_memcpy_nd, npu_maskwrite32, npu_write32, runtime_sequence
    from aie.extras.context import mlir_mod_ctx

    tensor = np.ndarray[(WORDS,), np.dtype[np.int32]]
    with mlir_mod_ctx() as context:
        @device(AIEDevice.npu1_2col)
        def design():
            shim = tile(TARGET_COLUMN, 0)
            target = tile(TARGET_COLUMN, TARGET_ROW)
            observer = tile(TARGET_COLUMN, TARGET_ROW + 1)
            shared = buffer(target, tensor, name="shared",
                   initial_value=np.full(WORDS, INITIAL_WORD, dtype=np.int32))
            lock(target, lock_id=15, init=0, sym_name="observer_gate")
            start = object_fifo("start", shim, target, 1, tensor)
            output = object_fifo("output", observer, shim, 1, tensor)
            obj = str(directory / "probe.o")
            probe = external_func("address_probe", inputs=[tensor], link_with=obj)
            observe = external_func("address_observe", inputs=[tensor, tensor], link_with=obj)

            @core(target)
            def target_core():
                start.acquire(ObjectFifoPort.Consume, 1)
                probe(shared)
                start.release(ObjectFifoPort.Consume, 1)

            @core(observer)
            def observer_core():
                result = output.acquire(ObjectFifoPort.Produce, 1)
                observe(shared, result)
                output.release(ObjectFifoPort.Produce, 1)

            @runtime_sequence(tensor, tensor)
            def sequence(host_input, host_output):
                for row in (TARGET_ROW, TARGET_ROW + 1):
                    npu_maskwrite32(column=TARGET_COLUMN, row=row, address=0x32038, value=1, mask=1)
                for direction, (column, row) in enumerate(PHYSICAL):
                    for offset in SIGNATURE_OFFSETS:
                        if offset == 0 and direction >= 2:
                            continue
                        npu_write32(column=column, row=row, address=offset,
                                    value=signature(direction, offset))
                npu_dma_memcpy_nd(metadata=output, bd_id=0, mem=host_output, sizes=[1, 1, 1, WORDS])
                npu_dma_memcpy_nd(metadata=start, bd_id=1, mem=host_input, sizes=[1, 1, 1, WORDS])
                dma_wait(output)
                # 观察核已发布早、晚两次读数，随后无条件复位被测核。
                npu_maskwrite32(column=TARGET_COLUMN, row=TARGET_ROW, address=0x32000, value=2, mask=3)

        print(context.module)


def verify_image(directory, case):
    for row in (TARGET_ROW, TARGET_ROW + 1):
        verify_linked_abi(__file__, directory / "probe.s", (directory / f"linked_{row}.dis").read_text())
    target = (directory / "linked_3.dis").read_text()
    region = target.split("<address_begin>:", 1)[1].split("<address_end>:", 1)[0]
    packets = [match[1] for line in region.splitlines() if (match := PACKET.match(line))]
    packets = [packet for packet in packets if packet != "nop"]
    loads = [packet for packet in packets if re.match(r"lda\s", packet)]
    movs = [packet for packet in packets if packet.startswith("movxm")]
    if case.kind == 0:
        if len(loads) != 16:
            raise RuntimeError(f"expected 16 baseline loads, found {loads}")
        wanted = [base + offset for base in WINDOW_BASE for offset in BASELINE_OFFSETS]
        got = [int(re.search(r"#(0x[0-9a-f]+)", packet)[1], 16) for packet in movs if "p1" in packet]
        if got != wanted:
            raise RuntimeError(f"unexpected baseline addresses: {[hex(a) for a in got]}")
    else:
        first = next(packet for packet in movs if "p1" in packet)
        if int(re.search(r"#(0x[0-9a-f]+)", first)[1], 16) != case.address:
            raise RuntimeError(f"unexpected test address in {case.name}: {first}")
        if case.kind == 1 and len(loads) != 1:
            raise RuntimeError(f"expected a single test load, found {loads}")
        if case.kind == 2 and not any(re.match(r"st\s+r11,\s*\[p1", p) for p in packets):
            raise RuntimeError("write test store missing")
        if case.kind == 3 and not any("[p1], #4" in packet for packet in loads):
            raise RuntimeError("post-increment load missing")
    physical = (directory / "input_with_addresses.mlir").read_text()
    exits = [line for line in physical.splitlines() if "aie.masterset" in line]
    if any("keep_pkt_header = true" not in line for line in exits):
        raise RuntimeError("missing keep_pkt_header = true on a packet route")


def build_case(directory, case, template, peano, env):
    directory.mkdir()
    (directory / "probe.s").write_text(render_source(template, case))
    (directory / "input.bin").write_bytes(bytes(BUFFER_LAYOUT.size))
    log = directory / "assembler.log"
    if command([peano / "clang", "--target=aie2", "-c", directory / "probe.s", "-o", directory / "probe.o"],
               log, env, timeout=20):
        raise RuntimeError(f"assembly failed, see {log}")
    design = directory / "probe.mlir"
    if command([sys.executable, __file__, "--emit-design", directory, case.name], design, env, timeout=30):
        raise RuntimeError(f"MLIR generation failed, see {design}")
    log = directory / "compile.log"
    if command(["aiecc", "--get-xclbin", "--get-npu-insts", "--xclbin-name=probe.xclbin",
                "--npu-insts-name=insts.bin", "--get-input-with-addresses", design], log, env, timeout=120):
        raise RuntimeError(f"image compilation failed, see {log}")
    for row in (TARGET_ROW, TARGET_ROW + 1):
        elf, = (directory / "probe.mlir.prj").glob(f"elfs_main_core_{TARGET_COLUMN}_{row}/*.elf")
        log = directory / f"linked_{row}.dis"
        if command([peano / "llvm-objdump", "-dr", elf], log, env, timeout=20):
            raise RuntimeError(f"disassembly failed, see {log}")
    verify_image(directory, case)


def check_device(ready_file):
    if ready_file is not None and not ready_file.is_file():
        raise RuntimeError(f"waiting for NPU handoff file: {ready_file}")
    if not DEVICE.is_char_device():
        raise RuntimeError(f"NPU device unavailable: {DEVICE}")
    status = subprocess.run(["fuser", "-v", str(DEVICE)], capture_output=True, text=True, timeout=5)
    if status.returncode != 1 or status.stdout.strip() or status.stderr.strip():
        raise RuntimeError(f"NPU occupancy check failed: {status.stdout} {status.stderr}")


def events(words):
    """Event numbers 32-127 map onto status words 1-3 of the four event-status registers."""
    return [number for index, word in enumerate(words) for bit in range(32)
            if word >> bit & 1 for number in [index * 32 + bit]]


def decode(case, row, words):
    early, late = words[:32], words[32:]
    row["ready"] = int(late[0] == READY)
    row["early_done"] = int(early[13] == END_MARK)
    row["late_done"] = int(late[13] == END_MARK)
    if early[0] != READY or late[0] != READY:
        raise ValueError("missing pre-operation marker")
    if late[1] == INITIAL_WORD:
        raise ValueError("pre-operation status was not captured")
    row["status_pre"] = f"{late[1]:08x}"
    row["events_pre"] = " ".join(f"{word:08x}" for word in late[2:6])
    row["result"] = f"{late[6]:08x}"
    row["result_label"] = label(late[6]) if case.kind else ""
    if row["late_done"]:
        row["status_post"] = f"{late[8]:08x}"
        row["events_post"] = " ".join(f"{word:08x}" for word in late[9:13])
        bits = [name for bit, name in STATUS_BITS.items() if late[8] >> bit & 1]
        row["stall_bits_post"] = "|".join(bits)
        row["error_events"] = " ".join(
            EVENT_NAMES[number] for number in events(late[9:13]) if number in EVENT_NAMES)
    else:
        row["status_post"] = row["events_post"] = row["stall_bits_post"] = row["error_events"] = ""
    expected_done = int(late[7] == RESULT_DONE)
    extra = late[16:32]
    if case.kind == 0:
        row["extra_words"] = " ".join(f"{word:08x}" for word in extra)
        row["extra_labels"] = " ".join(label(word) for word in extra)
        wanted = [SIGNATURES[signature(d, o)] if signature(d, o) in SIGNATURES else ""
                  for d in range(4) for o in BASELINE_OFFSETS]
        got = [label(word) for word in extra]
        mismatches = [f"{DIRECTIONS[i // 4]}@0x{BASELINE_OFFSETS[i % 4]:04x}={got[i]}"
                      for i in range(16)
                      if got[i] != wanted[i] and not (BASELINE_OFFSETS[i % 4] == 0 and i // 4 >= 2)]
        row["check"] = "baseline matches table" if not mismatches else "mismatch: " + "; ".join(mismatches)
    elif case.kind == 1:
        row["extra_words"] = row["extra_labels"] = ""
        row["check"] = "load completed" if expected_done else "load did not complete"
    elif case.kind == 2:
        extra = late[16:21]
        row["extra_words"] = " ".join(f"{word:08x}" for word in extra)
        row["extra_labels"] = " ".join(label(word) for word in extra)
        value = 0xC0DE0000 | (case.address >> 16)
        changed = [DIRECTIONS[i] for i, word in enumerate(extra[1:]) if word == value]
        row["check"] = (f"readback {label(extra[0]) if extra[0] != value else 'written value'}; "
                        f"modules holding written value: {','.join(changed) or 'none'}")
        row["result"] = f"{extra[0]:08x}"
        row["result_label"] = "written value" if extra[0] == value else label(extra[0])
    else:
        row["extra_words"] = " ".join(f"{word:08x}" for word in late[16:19])
        row["extra_labels"] = f"load={label(late[16])} pointer_after=0x{late[17]:05x} " \
                              f"deref={label(late[18]) if case.deref else 'not read'}"
        row["check"] = "load completed" if row["late_done"] else "did not complete"
        row["result"] = f"{late[16]:08x}"
        row["result_label"] = label(late[16])
    if case.kind and not expected_done:
        row["check"] += "; result marker missing"


def run_case(images, output, case, repeat, env, ready_file, writer, csv_file):
    file = output / f"{case.name}_{repeat}.bin"
    log = file.with_suffix(".log")
    row = dict.fromkeys(FIELDS, "")
    row.update(case=case.name, kind=case.kind, test_addr=f"0x{case.address:05x}" if case.kind else "",
               partner_addr=f"0x{case.partner:05x}" if case.kind else "", run_id=repeat, status="OK")
    try:
        check_device(ready_file)
        if command([sys.executable, __file__, "--dispatch-image", images, file], log, env, timeout=60):
            raise RuntimeError(f"XRT dispatch failed, see {log}")
        decode(case, row, BUFFER_LAYOUT.unpack(file.read_bytes()))
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        row.update(status="ERROR", check=str(exc))
        raise
    finally:
        writer.writerow(row)
        csv_file.flush()
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--compile-only", action="store_true")
    mode.add_argument("--run-built", type=lambda value: Path(value).resolve())
    parser.add_argument("--case", default="*", help="case glob")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--ready-file", type=lambda value: Path(value).resolve(),
                        help="check this handoff file before every dispatch")
    parser.add_argument("--csv", type=Path, help="write the result table to this path")
    args = parser.parse_args()
    cases = [case for case in CASES if fnmatchcase(case.name, args.case)]
    if not cases or args.repeat < 1:
        parser.error("select at least one case and a positive repeat count")
    if args.run_built is None and not os.environ.get("PEANO_INSTALL_DIR"):
        parser.error("set PEANO_INSTALL_DIR to the llvm-aie installation directory")

    work = Path(tempfile.mkdtemp(prefix="aie2-address-windows-", dir="/tmp"))
    (work / "tmp").mkdir()
    env = dict(os.environ, NPU2="0", PYTHONDONTWRITEBYTECODE="1",
               NPU_CACHE_HOME=str(work / "cache"), TMPDIR=str(work / "tmp"))
    print(work, flush=True)
    try:
        if args.run_built is None:
            peano = Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin"
            template = (HERE / "address_windows.s").read_text()
            for case in cases:
                build_case(work / case.name, case, template, peano, env)
                print(f"{case.name}: compiled", flush=True)
        if args.compile_only:
            return 0
        with (args.csv or work / "results.csv").open("w", newline="") as csv_file:
            writer = csv.DictWriter(csv_file, FIELDS, lineterminator="\n")
            writer.writeheader()
            for case in cases:
                directory = (args.run_built or work) / case.name
                verify_image(directory, case)
                for repeat in range(1, args.repeat + 1):
                    row = run_case(directory, work, case, repeat, env, args.ready_file, writer, csv_file)
                    print(f"{case.name} #{repeat}: result {row['result']} {row['result_label']} "
                          f"| {row['check']} | errors {row['error_events'] or '-'}", flush=True)
    except (OSError, RuntimeError, ValueError, IndexError, subprocess.TimeoutExpired) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--emit-design"]:
        emit_design(Path(sys.argv[2]), next(case for case in CASES if case.name == sys.argv[3]))
    elif sys.argv[1:2] == ["--dispatch-image"]:
        dispatch_image(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise SystemExit(main())
