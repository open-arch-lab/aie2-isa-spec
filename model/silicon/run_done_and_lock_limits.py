#!/usr/bin/env python3
"""Measure post-DONE stores and boundary lock operands on AIE2 NPU1."""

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

from probe_checks import verify_linked_abi
from probe_journal import after_dispatch, journal_cursor
from run_pipeline_hazards import BUFFER_LAYOUT, DEVICE, PACKET, WORDS, command, dispatch_image


HERE = Path(__file__).resolve().parent
INITIAL_WORD = 0x76543210
READY = 0x13579BDF
MARKERS = tuple(0x11220000 + index for index in range(1, 13))
LOCK_BIT = 1 << 14
FIELDS = ("case", "instruction", "operand", "configured_lock", "observer_release", "run_id",
          "status", "initial_lock", "early_lock", "final_lock", "initial_overflow",
          "early_overflow", "final_overflow", "initial_underflow", "early_underflow",
          "final_underflow", "early_progress", "late_progress", "elapsed_cycles",
          "done_store_packets", "early_words", "late_words", "check")


@dataclass(frozen=True)
class Case:
    name: str
    instruction: str
    operand: int = 0
    initial: int = 5
    wake: bool = False
    writeback_packet: int = 0
    store_packet: int = 0
    writeback_instruction: str = "add"

    @property
    def kind(self):
        return ("nop", "done", "acq", "rel").index(self.instruction)


CASES = (
    Case("acq_control", "acq", -1),
    Case("rel_control", "rel", 1),
    Case("acq_wake_control", "acq", -1, 0, wake=True),
    Case("acq_minus63", "acq", -63, 63),
    Case("rel_plus63", "rel", 63),
    Case("done_nop_control", "nop"),
    Case("done", "done"),
    *(Case(f"done_alu_i{packet}", "done", writeback_packet=packet)
      for packet in range(1, 4)),
    *(Case(f"done_alu_i{packet}_nop", "nop", writeback_packet=packet)
      for packet in range(1, 4)),
    Case("done_alu_mul_i1_j3", "done", writeback_packet=1, store_packet=3,
         writeback_instruction="mul"),
    Case("done_alu_mul_i1_j3_nop", "nop", writeback_packet=1, store_packet=3,
         writeback_instruction="mul"),
    Case("acq_minus64_at63", "acq", -64, 63),
    Case("acq_minus64_at0", "acq", -64, 0),
    Case("rel_plus64", "rel", 64),
    Case("rel_plus65", "rel", 65),
    Case("rel_plus127", "rel", 127),
)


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
        @device(AIEDevice.npu1_1col)
        def design():
            shim, probe_tile, observer_tile = tile(0, 0), tile(0, 2), tile(0, 3)
            shared = buffer(probe_tile, tensor, name="shared",
                            initial_value=np.full(WORDS, INITIAL_WORD, dtype=np.int32))
            lock(probe_tile, lock_id=15, init=0, sym_name="observer_gate")
            lock(observer_tile, lock_id=14, init=case.initial, sym_name="test_lock")
            start = object_fifo("start", shim, probe_tile, 1, tensor)
            output = object_fifo("output", observer_tile, shim, 1, tensor)
            obj = str(directory / "probe.o")
            probe = external_func("done_lock_probe", inputs=[tensor], link_with=obj)
            observe = external_func("done_lock_observe", inputs=[tensor, tensor], link_with=obj)

            @core(probe_tile)
            def producer():
                start.acquire(ObjectFifoPort.Consume, 1)
                probe(shared)
                start.release(ObjectFifoPort.Consume, 1)

            @core(observer_tile)
            def observer():
                result = output.acquire(ObjectFifoPort.Produce, 1)
                observe(shared, result)
                output.release(ObjectFifoPort.Produce, 1)

            @runtime_sequence(tensor, tensor)
            def sequence(host_input, host_output):
                for address in (0x1F120, 0x1F128):
                    npu_write32(column=0, row=3, address=address, value=0xFFFF)
                npu_write32(column=0, row=2, address=0x1F0F0, value=0)
                npu_write32(column=0, row=3, address=0x1F0E0, value=case.initial)
                for row in (2, 3):
                    npu_maskwrite32(column=0, row=row, address=0x32038, value=1, mask=1)
                npu_dma_memcpy_nd(metadata=output, bd_id=0, mem=host_output,
                                  sizes=[1, 1, 1, WORDS])
                npu_dma_memcpy_nd(metadata=start, bd_id=1, mem=host_input,
                                  sizes=[1, 1, 1, WORDS])
                dma_wait(output)
                if case.kind >= 2:
                    # The observer publishes both samples before resetting the test core.
                    npu_maskwrite32(column=0, row=2, address=0x32000, value=2, mask=3)

        print(context.module)


def verify_image(directory, case):
    for filename in ("linked_2.dis", "linked_3.dis"):
        verify_linked_abi(__file__, directory / "probe.s", (directory / filename).read_text())
    disassembly = (directory / "linked_2.dis").read_text()
    test = disassembly.split("<done_lock_begin>:", 1)[1].split("<done_lock_end>:", 1)[0]
    packets = [match[1] for line in test.splitlines() if (match := PACKET.match(line))]
    if case.kind < 2:
        if case.writeback_packet:
            after_done = []
            store_packet = case.store_packet or case.writeback_packet + 1
            operation = (r"add\s+r9,\s*r10,\s*r11" if case.writeback_instruction == "add"
                         else r"mul\s+r9,\s*r10,\s*r11")
            for packet in range(1, 5):
                if packet == case.writeback_packet:
                    after_done.append(operation)
                elif packet == store_packet:
                    after_done.append(r"st\s+r9,\s*\[p0, #4\]")
                else:
                    after_done.append("nop")
            expected = [case.instruction] + after_done
        else:
            expected = [case.instruction] + [
                fr"st\s+r{index},\s*\[p0, #{4 * index}\]" for index in range(1, 13)
            ]
    else:
        operation = fr"{case.instruction}\s+#0x2e,\s*r4"
        expected = ([r"lda\.tm\s+r10,\s*\[p2\]"] + ["nop"] * 8
                    + [r"st\s+r10,\s*\[p0, #52\]"] + ["nop"] * 8 + [operation]
                    + ["nop"] * 32 + [r"lda\.tm\s+r11,\s*\[p2\]"] + ["nop"] * 8
                    + [r"st\s+r11,\s*\[p0, #56\]", r"st\s+r13,\s*\[p0, #60\]"])
        setup = disassembly.split("<done_lock_probe>:", 1)[1].split("<done_lock_begin>:", 1)[0]
        operands = re.findall(r"\bmovxm\s+r4,\s*#(-?0x[0-9a-f]+|-?\d+)", setup)
        encoded = int(operands[0], 0) if operands else None
        if encoded is not None and encoded >= 1 << 31:
            encoded -= 1 << 32
        if len(operands) != 1 or encoded != case.operand:
            raise RuntimeError(f"unexpected operand load for {case.name}: {operands}")
    if len(packets) != len(expected) or any(
        not re.fullmatch(pattern, packet) for pattern, packet in zip(expected, packets)
    ):
        raise RuntimeError(f"unexpected linked packets for {case.name}: {packets}")

    physical = (directory / "input_with_addresses.mlir").read_text()
    exits = [line for line in physical.splitlines() if "aie.masterset" in line]
    if any("keep_pkt_header = true" not in line for line in exits):
        raise RuntimeError("missing keep_pkt_header = true on a packet route")
    if "aie.flow" not in physical and not exits:
        raise RuntimeError("missing DMA routes in physical MLIR")


def build_case(directory, case, template, peano, env):
    directory.mkdir()
    source = directory / "probe.s"
    source.write_text(f".set PROBE_KIND, {case.kind}\n.set WAKE_CONTROL, {int(case.wake)}\n"
                      f".set P04_PACKET, {case.writeback_packet}\n"
                      f".set P04_STORE_PACKET, {case.store_packet or case.writeback_packet + 1}\n"
                      f".set P04_MULTIPLY, {int(case.writeback_instruction == 'mul')}\n"
                      + template.replace("LOCK_OPERAND_VALUE", str(case.operand)))
    (directory / "input.bin").write_bytes(bytes(BUFFER_LAYOUT.size))
    log = directory / "assembler.log"
    if command([peano / "clang", "--target=aie2", "-c", source, "-o", directory / "probe.o"],
               log, env, timeout=20):
        raise RuntimeError(f"assembly failed, see {log}")
    design = directory / "probe.mlir"
    if command([sys.executable, __file__, "--emit-design", directory, case.name], design, env, timeout=30):
        raise RuntimeError(f"MLIR generation failed, see {design}")
    log = directory / "compile.log"
    if command(["aiecc", "--get-xclbin", "--get-npu-insts", "--xclbin-name=probe.xclbin",
                "--npu-insts-name=insts.bin", "--get-input-with-addresses", design], log, env, timeout=120):
        raise RuntimeError(f"image compilation failed, see {log}")
    for row in (2, 3):
        elf, = (directory / "probe.mlir.prj").glob(f"elfs_main_core_0_{row}/*.elf")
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


def decode(case, row, words):
    early, late = words[6:22], words[38:54]
    for phase, offset in (("initial", 0), ("early", 3), ("final", 22)):
        value, overflow, underflow = words[offset:offset + 3]
        row.update({f"{phase}_lock": value, f"{phase}_overflow": int(bool(overflow & LOCK_BIT)),
                    f"{phase}_underflow": int(bool(underflow & LOCK_BIT))})
        if value > 63 or max(overflow, underflow) > 0xFFFF:
            raise ValueError(f"invalid {phase} lock registers: {words[offset:offset + 3]}")
    row["early_words"] = " ".join(f"{word:08x}" for word in early)
    row["late_words"] = " ".join(f"{word:08x}" for word in late)
    if early[0] != READY or late[0] != READY:
        raise ValueError("missing pre-operation marker")
    if (row["initial_lock"], row["initial_overflow"], row["initial_underflow"]) != (case.initial, 0, 0):
        raise ValueError("unexpected initial lock or sticky status")

    if case.kind < 2:
        if early != late:
            raise ValueError("post-DONE snapshots differ")
        if case.writeback_packet:
            expected = 15 if case.writeback_instruction == "mul" else 0x22440015
            actual = late[1]
            if case.instruction == "nop":
                if actual != expected:
                    raise ValueError(f"NOP control lost register result: 0x{actual:08x}")
                row["status"] = "NOP_CONTROL_NEW"
            elif actual == expected:
                row["status"] = "WRITEBACK_KEPT"
            elif actual == 0x11220009:
                row["status"] = "WRITEBACK_CANCELLED"
            elif actual == INITIAL_WORD:
                row["status"] = "STORE_CANCELLED"
            else:
                raise ValueError(f"unexpected post-DONE register value: 0x{actual:08x}")
            row["done_store_packets"] = (
                f"{case.writeback_instruction} packet {case.writeback_packet}; store packet "
                f"{case.store_packet or case.writeback_packet + 1}; word1=0x{actual:08x}"
            )
            return
        stores = [index for index, (actual, marker) in enumerate(zip(late[1:13], MARKERS), 1)
                  if actual == marker]
        if any(actual not in (INITIAL_WORD, marker) for actual, marker in zip(late[1:13], MARKERS)):
            raise ValueError("unexpected post-DONE marker")
        row["done_store_packets"] = " ".join(map(str, stores))
        if case.instruction == "nop" and len(stores) != len(MARKERS):
            raise ValueError("NOP control lost stores")
        if case.instruction == "done" and len(stores) == len(MARKERS):
            raise ValueError("every post-DONE store was visible, extend the probe window")
        return

    if any(sample[13] == INITIAL_WORD or sample[15] not in (INITIAL_WORD, READY)
           for sample in (early, late)):
        raise ValueError("invalid lock timer or progress marker")
    row["early_progress"] = int(early[15] == READY)
    row["late_progress"] = int(late[15] == READY)
    if row["late_progress"]:
        row["elapsed_cycles"] = (late[14] - late[13]) & 0xFFFFFFFF
    controls = {"acq_control": (4, 4, 1, 1), "rel_control": (6, 6, 1, 1),
                "acq_wake_control": (0, 0, 0, 1), "acq_minus63": (0, 0, 1, 1),
                "rel_plus63": (4, 4, 1, 1)}
    if case.name in controls and controls[case.name] != tuple(
        row[field] for field in ("early_lock", "final_lock", "early_progress", "late_progress")
    ):
        raise ValueError("lock control failed")
    if case.wake and row["elapsed_cycles"] < 100:
        raise ValueError("wake control did not record the forced wait")


def run_case(images, output, case, repeat, env, ready_file, writer, csv_file):
    file = output / f"{case.name}_{repeat}.bin"
    log = file.with_suffix(".log")
    row = dict(case=case.name, instruction=case.instruction, configured_lock=case.initial,
               operand=case.operand if case.kind >= 2 else "", observer_release=int(case.wake),
               run_id=repeat, status="OK")
    try:
        check_device(ready_file)
        cursor = journal_cursor()
        try:
            if command([sys.executable, __file__, "--dispatch-image", images, file], log, env, timeout=60):
                raise RuntimeError(f"XRT dispatch failed, see {log}")
            decode(case, row, BUFFER_LAYOUT.unpack(file.read_bytes()))
        except (OSError, RuntimeError, ValueError, struct.error, subprocess.TimeoutExpired):
            after_dispatch(output, file.stem, cursor, failed=True)
            raise
        after_dispatch(output, file.stem, cursor, failed=False)
    except (OSError, RuntimeError, ValueError, struct.error, subprocess.TimeoutExpired) as exc:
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
    args = parser.parse_args()
    cases = [case for case in CASES if fnmatchcase(case.name, args.case)]
    if not cases or args.repeat < 1:
        parser.error("select at least one case and a positive repeat count")
    if args.run_built is None and not os.environ.get("PEANO_INSTALL_DIR"):
        parser.error("set PEANO_INSTALL_DIR to the llvm-aie installation directory")

    work = Path(tempfile.mkdtemp(prefix="aie2-done-lock-", dir="/tmp"))
    (work / "tmp").mkdir()
    env = dict(os.environ, NPU2="0", PYTHONDONTWRITEBYTECODE="1",
               NPU_CACHE_HOME=str(work / "cache"), TMPDIR=str(work / "tmp"))
    print(work, flush=True)
    try:
        if args.run_built is None:
            peano = Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin"
            template = (HERE / "done_and_lock_limits.s").read_text()
            for case in cases:
                build_case(work / case.name, case, template, peano, env)
                print(f"{case.name}: compiled", flush=True)
        if args.compile_only:
            return 0
        with (work / "results.csv").open("w", newline="") as csv_file:
            writer = csv.DictWriter(csv_file, FIELDS, lineterminator="\n")
            writer.writeheader()
            for case in cases:
                directory = (args.run_built or work) / case.name
                verify_image(directory, case)
                for repeat in range(1, args.repeat + 1):
                    row = run_case(directory, work, case, repeat, env, args.ready_file, writer, csv_file)
                    print(f"{case.name} #{repeat}: lock {row['initial_lock']}→{row['final_lock']}, "
                          f"cycles {row.get('elapsed_cycles', '-')}, "
                          f"stores {row.get('done_store_packets', '-')!r}", flush=True)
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
