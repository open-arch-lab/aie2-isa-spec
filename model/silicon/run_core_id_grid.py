#!/usr/bin/env python3
"""Build and run P-10b CORE_ID grid and partition-width probes."""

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

HERE = Path(__file__).resolve().parent
DEVICE_NODE = Path("/dev/accel/accel0")
WORDS = 128
FIFO_WORDS = 2
BUFFER = struct.Struct(f"<{WORDS}I")
SENTINEL = 0xDEADBEEF
DONE = 0xC0100002
CORE_PACKET = re.compile(r"^\s*([0-9a-f]+): ((?:[0-9a-f]{2} )+)(.*?)\s*$")
FIELDS = ("case", "device", "column", "row", "run_id", "status", "core_id",
          "completion", "sentinel_words_ok", "words", "check")


@dataclass(frozen=True)
class Case:
    name: str
    device: str
    column: int
    row: int
    category: str


GRID_ORDER = (
    (0, 2), (1, 2), (0, 3), (1, 3),
    (2, 2), (2, 3),
    (0, 4), (1, 4), (2, 4),
    (0, 5), (1, 5), (2, 5),
    (3, 2), (3, 3), (3, 4), (3, 5),
)
GRID_CASES = tuple(Case(f"p10b_grid_c{column}_r{row}", "npu1", column, row, "grid")
                    for column, row in GRID_ORDER)
PARTITION_CASES = tuple(
    Case(f"p10b_partition_{device}_c0_r2", device, 0, 2, "partition")
    for device in ("npu1_1col", "npu1_2col", "npu1_3col", "npu1")
)
CASES = GRID_CASES + PARTITION_CASES


def command(args, log, env, timeout=None):
    with log.open("wb") as output:
        return subprocess.run(args, cwd=log.parent, env=env, stdout=output,
                              stderr=subprocess.STDOUT, timeout=timeout).returncode


def emit_design(directory, case):
    import numpy as np
    from aie.dialects.aie import AIEDevice, ObjectFifoPort, core, device, external_func, object_fifo, tile
    from aie.dialects.aiex import dma_wait, npu_dma_memcpy_nd, runtime_sequence
    from aie.extras.context import mlir_mod_ctx

    tensor = np.ndarray[(WORDS,), np.dtype[np.int32]]
    fifo_tensor = np.ndarray[(FIFO_WORDS,), np.dtype[np.int32]]
    target_device = getattr(AIEDevice, case.device)
    with mlir_mod_ctx() as context:
        @device(target_device)
        def design():
            shim = tile(case.column, 0)
            target = tile(case.column, case.row)
            output = object_fifo("output", target, shim, 1, fifo_tensor)
            writer_fn = external_func("p10b_write_core_id", inputs=[fifo_tensor],
                                      link_with=str(directory / "probe.o"))

            @core(target)
            def writer():
                result = output.acquire(ObjectFifoPort.Produce, 1)
                writer_fn(result)
                output.release(ObjectFifoPort.Produce, 1)

            @runtime_sequence(tensor)
            def sequence(host_output):
                npu_dma_memcpy_nd(metadata=output, bd_id=0, mem=host_output,
                                  sizes=[1, 1, 1, FIFO_WORDS])
                dma_wait(output)

        print(context.module)


def disassembly_packets(text):
    return [(int(match[1], 16), match[2].strip(), match[3].strip())
            for line in text.splitlines() if (match := CORE_PACKET.match(line))]


def verify_case(directory, case):
    elf_candidates = tuple((directory / "probe.mlir.prj").glob(
        f"elfs_main_core_{case.column}_{case.row}/*.elf"))
    if len(elf_candidates) != 1:
        raise RuntimeError(f"expected one linked ELF for {case.column},{case.row}, found {elf_candidates}")

    disassembly_path = directory / "linked.dis"
    if command([Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin" / "llvm-objdump",
                "-dr", elf_candidates[0]], disassembly_path, os.environ, timeout=20):
        raise RuntimeError(f"linked disassembly failed for {case.name}")

    text = disassembly_path.read_text()
    verify_linked_abi(__file__, directory / "probe.s", text)
    packets = [re.sub(r"\s+", " ", packet).strip()
               for _, _, packet in disassembly_packets(text)]
    matches = []
    for index, packet in enumerate(packets):
        if not re.fullmatch(r"mov r8, CORE_ID", packet):
            continue
        sequence = packets[index:index + 1 + 12 + 1 + 1 + 8 + 1 + 1]
        if (len(sequence) == 25 and sequence[1:13] == ["nop"] * 12
                and re.fullmatch(r"st r8, \[p0, #0\]", sequence[13])
                and re.fullmatch(r"movxm r9, #-?0x[0-9a-f]+", sequence[14])
                and sequence[15:23] == ["nop"] * 8
                and re.fullmatch(r"st r9, \[p0, #4\]", sequence[23])
                and sequence[24] == "ret lr"
                and packets[index + len(sequence):index + len(sequence) + 5] == ["nop"] * 5):
            matches.append(index)
    if len(matches) != 1:
        raise RuntimeError(f"CORE_ID pipeline-gap/store/return sequence not found in {case.name}: {packets}")
    if not re.search(r"movxm\s+p0,\s*#0x70400", text):
        raise RuntimeError(f"linked output buffer pointer is not 0x70400 in {case.name}")
    if not re.search(r"R_AIE_44\s+output__buf0", text):
        raise RuntimeError(f"linked output pointer has no output FIFO relocation in {case.name}")

    physical = (directory / "input_with_addresses.mlir").read_text()
    if not re.search(r"aie\.tile\(\s*" + str(case.column) + r"\s*,\s*" +
                     str(case.row) + r"\s*\)", physical):
        raise RuntimeError(f"physical MLIR has no requested tile for {case.name}")
    if not re.search(r"%output__buf0 = aie\.buffer\([^\n]*\) \{address = 1024 : i32[^\n]*\} : memref<2xi32>", physical):
        raise RuntimeError(f"expected a two-word output objectfifo buffer in {case.name}")
    if not re.search(r"aiex\.npu\.dma_memcpy_nd\([^\n]*\]\[1, 1, 1, 2\]", physical):
        raise RuntimeError(f"expected two-word shim transfer in {case.name}")
    if not re.search(r"aie\.dma_bd\(%output__buf0 : memref<2xi32> offset = 0 len = 2\)", physical):
        raise RuntimeError(f"expected two-word target MM2S BD in {case.name}")


def build_case(directory, case, peano, env):
    directory.mkdir()
    source = directory / "probe.s"
    source.write_text((HERE / "core_id_grid.s").read_text())
    if command([peano / "clang", "--target=aie2", "-c", source, "-o", directory / "probe.o"],
               directory / "assembler.log", env, timeout=20):
        raise RuntimeError(f"assembly failed for {case.name}, see {directory / 'assembler.log'}")
    if command([peano / "llvm-objdump", "-dr", directory / "probe.o"],
               directory / "probe.dis", env, timeout=20):
        raise RuntimeError(f"object disassembly failed for {case.name}")
    design = directory / "probe.mlir"
    if command([sys.executable, __file__, "--emit-design", directory, case.name],
               design, env, timeout=30):
        raise RuntimeError(f"MLIR generation failed for {case.name}")
    if command(["aiecc", "--get-xclbin", "--get-npu-insts", "--xclbin-name=probe.xclbin",
                "--npu-insts-name=insts.bin", "--get-input-with-addresses", design],
               directory / "compile.log", env, timeout=120):
        raise RuntimeError(f"image compilation failed for {case.name}, see {directory / 'compile.log'}")
    verify_case(directory, case)


def check_device(ready_file):
    if ready_file is None or not ready_file.is_file():
        raise RuntimeError(f"provide an existing --ready-file before running on hardware")
    if not DEVICE_NODE.is_char_device():
        raise RuntimeError(f"NPU device unavailable: {DEVICE_NODE}")
    status = subprocess.run(["fuser", "-v", str(DEVICE_NODE)], capture_output=True,
                            text=True, timeout=5)
    if status.returncode != 1 or status.stdout.strip() or status.stderr.strip():
        raise RuntimeError(f"NPU occupancy check failed: {status.stdout} {status.stderr}")


def dispatch_image(directory, output_path):
    import numpy as np
    import pyxrt

    device = pyxrt.device(0)
    xclbin = pyxrt.xclbin(str(directory / "probe.xclbin"))
    device.register_xclbin(xclbin)
    context = pyxrt.hw_context(device, xclbin.get_uuid())
    kernel = pyxrt.kernel(context, "MLIR_AIE")

    def make_bo(index, data, flags):
        bo = pyxrt.bo(device, len(data), flags, kernel.group_id(index))
        np.frombuffer(bo.map(), dtype=np.uint8)[:len(data)] = np.frombuffer(data, dtype=np.uint8)
        bo.sync(pyxrt.xclBOSyncDirection.XCL_BO_SYNC_BO_TO_DEVICE, len(data), 0)
        return bo

    inst_data = (directory / "insts.bin").read_bytes()
    initial = BUFFER.pack(*([SENTINEL] * WORDS))
    inst = make_bo(1, inst_data, pyxrt.bo.cacheable)
    output = make_bo(3, initial, pyxrt.bo.host_only)
    run = pyxrt.run(kernel)
    for index, arg in enumerate((3, inst, len(inst_data), output)):
        run.set_arg(index, arg)
    run.start()
    state = run.wait(2000)
    if state != pyxrt.ert_cmd_state.ERT_CMD_STATE_COMPLETED:
        raise RuntimeError(f"XRT dispatch did not complete: {state}")
    output.sync(pyxrt.xclBOSyncDirection.XCL_BO_SYNC_BO_FROM_DEVICE, BUFFER.size, 0)
    output_path.write_bytes(memoryview(output.map())[:BUFFER.size])


def decode(words):
    if len(words) != WORDS:
        raise RuntimeError(f"expected {WORDS} output words, got {len(words)}")
    if words[0] == SENTINEL or words[1] != DONE:
        raise RuntimeError(f"missing CORE_ID or completion marker: {words[:2]}")
    changed = [index for index in range(2, WORDS) if words[index] != SENTINEL]
    if changed:
        raise RuntimeError(f"unexpected output writes outside words 0-1: {changed}")
    return {"core_id": f"0x{words[0]:08x}", "completion": f"0x{words[1]:08x}",
            "sentinel_words_ok": 1, "words": " ".join(f"{value:08x}" for value in words),
            "check": "completed; sentinel words preserved"}


def run_case(directory, case, run_id, ready_file, env):
    check_device(ready_file)
    output = directory / f"output_{run_id}.bin"
    log = directory / f"run_{run_id}.log"
    if command([sys.executable, __file__, "--dispatch-image", directory, output],
               log, env, timeout=60):
        raise RuntimeError(f"dispatch failed for {case.name}, see {log}")
    return decode(BUFFER.unpack(output.read_bytes()))


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--compile-only", action="store_true")
    modes.add_argument("--run-built", type=Path)
    parser.add_argument("--case", default="*")
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--ready-file", type=Path)
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args()

    selected = [case for case in CASES if fnmatchcase(case.name, args.case)]
    if not selected or args.repeat < 1:
        parser.error("select at least one case and a positive repeat count")
    if args.run_built is None and not os.environ.get("PEANO_INSTALL_DIR"):
        parser.error("set PEANO_INSTALL_DIR to the llvm-aie installation directory")

    work = args.run_built or Path(tempfile.mkdtemp(prefix="aie2-core-id-grid-", dir="/tmp"))
    (work / "tmp").mkdir(exist_ok=True)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", TMPDIR=str(work / "tmp"))
    peano = Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin" if args.run_built is None else None
    if args.run_built is None:
        for case in selected:
            build_case(work / case.name, case, peano, env)
            print(f"{case.name}: compiled", flush=True)
    if args.compile_only:
        print(work, flush=True)
        return 0

    csv_path = args.csv or work / "results.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if args.csv and csv_path.exists() else "w"
    with csv_path.open(mode, newline="") as output:
        writer = csv.DictWriter(output, FIELDS, lineterminator="\n")
        if output.tell() == 0:
            writer.writeheader()
        for case in selected:
            for run_id in range(1, args.repeat + 1):
                row = {"case": case.name, "device": case.device, "column": case.column,
                       "row": case.row, "run_id": run_id, "status": "OK"}
                try:
                    row.update(run_case(work / case.name, case, run_id, args.ready_file, env))
                except Exception as exc:
                    row.update(status="ERROR", check=str(exc))
                    writer.writerow(row)
                    output.flush()
                    raise
                writer.writerow(row)
                output.flush()
                print(f"{case.name} #{run_id}: {row['check']}", flush=True)
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--emit-design"]:
        name = sys.argv[3]
        case = next(case for case in CASES if case.name == name)
        emit_design(Path(sys.argv[2]), case)
    elif sys.argv[1:2] == ["--dispatch-image"]:
        dispatch_image(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise SystemExit(main())
