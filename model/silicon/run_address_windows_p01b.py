#!/usr/bin/env python3
"""Build and run vector, multiword, and edge probes for P-01."""

import argparse
import csv
from dataclasses import dataclass
from fnmatch import fnmatchcase
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

from probe_checks import verify_linked_abi

from run_pipeline_hazards import DEVICE, command


HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "address_windows_p01b.s"
WORDS = 128
LAYOUT = struct.Struct(f"<{WORDS}I")
INITIAL = 0x12345678
READY = 0x13579BDF
RESULT_DONE = 0xB10B0001
END_MARK = 0xB10B0002
DIRS = ("south", "west", "north", "local")
WINDOWS = (0x40000, 0x50000, 0x60000, 0x70000)
PHYSICAL = ((1, 2), (0, 3), (1, 4), (1, 3))
TARGET = (1, 3)
OBSERVER = (1, 4)
DATA_OFFSET = 0x1000
BOUNDARY_OFFSET = 0xFFE0
SOURCE_WORDS = tuple(0xCAFE1000 + i * 0x010203 for i in range(8))
FIELDS = ("case", "phase", "operation", "test_addr", "partner_addr", "run_id", "status",
          "complete", "result_words", "status_pre", "events_pre", "status_post", "events_post",
          "check", "build_dir")


@dataclass(frozen=True)
class Case:
    name: str
    phase: str
    operation: str
    kind: int
    width: int
    address: int
    target: tuple[int, int] = TARGET
    observer: tuple[int, int] = OBSERVER
    observer_lock: int = 15
    edge: str = ""

    @property
    def partner(self):
        return self.address ^ 0x40000

    @property
    def offset(self):
        return self.address & 0xFFFF


def make_cases():
    result = []
    load_families = (
        ("a_s8", 10, 8), ("a_s16", 10, 16), ("a_s32", 10, 32),
        ("a_q128", 11, 128), ("a_v128", 12, 128), ("a_v256", 13, 256),
        ("b_v128", 21, 128), ("b_v256", 22, 256),
        ("b_gather_4x64", 23, 256),
    )
    store_families = (
        ("st_s8", 14, 8), ("st_s16", 14, 16), ("st_s32", 14, 32),
        ("st_q128", 15, 128), ("st_v128", 16, 128), ("st_v256", 17, 256),
    )
    for name, kind, width in load_families:
        for block in range(4):
            address = (block << 16) | DATA_OFFSET
            result.append(Case(f"p01b_load_{name}_b{block}", "interior", name, kind, width, address))
    for name, kind, width in store_families:
        for block in range(4):
            address = (block << 16) | DATA_OFFSET
            result.append(Case(f"p01b_store_{name}_b{block}", "interior", name, kind, width, address))
    for name, kind in (("a_v256", 13), ("b_v256", 22)):
        result.append(Case(f"p01b_tail_{name}", "interior", name, kind, 256,
                           0x30000 | BOUNDARY_OFFSET))

    edge_specs = (
        ("north", (1, 5), (1, 4), 47, 0x60000, 0x20000, "absent"),
        ("south", (1, 2), (1, 3), 15, 0x40000, 0x00000, "memtile"),
        ("west", (0, 3), (1, 3), 31, 0x50000, 0x10000, "outside"),
    )
    for edge, target, observer, lock_id, high, low, _ in edge_specs:
        result.append(Case(f"p01b_edge_{edge}_high_s32", "edge", "edge_high_s32", 18, 32,
                           high | DATA_OFFSET, target, observer, lock_id, edge))
        result.append(Case(f"p01b_edge_{edge}_low_s32", "edge", "edge_low_s32", 18, 32,
                           low | DATA_OFFSET, target, observer, lock_id, edge))
        result.append(Case(f"p01b_edge_{edge}_high_v256", "edge", "edge_high_v256", 19, 256,
                           high | DATA_OFFSET, target, observer, lock_id, edge))
        if edge == "north":
            result.append(Case("p01b_edge_north_high_s32_write", "edge", "edge_high_s32_write",
                               20, 32, high | DATA_OFFSET, target, observer, lock_id, edge))
    return tuple(result)


CASES = make_cases()


def signature(direction, word_index):
    return (0xA0000000 | ((direction + 1) << 20) | ((word_index + 1) << 8)
            | ((0xD0 + direction * 16 + word_index) & 0xFF))


def render_source(case):
    text = TEMPLATE.read_text()
    substitutions = {
        "PROBE_KIND": case.kind,
        "WIDTH_KIND": case.width,
        "OBSERVER_LOCK": case.observer_lock,
        "TEST_ADDR": case.address,
        "PARTNER_ADDR": case.partner,
        "WRITE_VALUE": 0xC0DE0000 | ((case.address >> 16) & 0xFFFF),
    }
    for direction, base in zip(DIRS, WINDOWS):
        substitutions[f"HIGH_{direction.upper()}"] = base + case.offset
    for token, value in substitutions.items():
        text = text.replace(token, f"0x{value:x}")
    copy_chunk = "\n".join(
        f"    lda r4, [p0, #{offset}]\n    gap 8\n    st r4, [p1, #{offset}]"
        for offset in range(0, 128, 4)
    )
    text = text.replace("COPY32", copy_chunk)
    return text


def source_words(case):
    values = [INITIAL] * WORDS
    values[64:72] = SOURCE_WORDS
    if case.operation == "b_gather_4x64":
        for index in range(4):
            values[64 + index * 2] = case.address + index * 16
            values[65 + index * 2] = 0
            values[72 + index * 2] = case.partner + index * 16
            values[73 + index * 2] = 0
    return values


def signed_words(values):
    return [value if value < 0x80000000 else value - 0x100000000 for value in values]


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
            shim = tile(case.target[0], 0)
            target = tile(*case.target)
            observer = tile(*case.observer)
            initial = np.asarray(signed_words(source_words(case)), dtype=np.int32)
            shared = buffer(target, tensor, name="shared", initial_value=initial)
            lock(target, lock_id=15, init=0, sym_name="observer_gate")
            start = object_fifo("start", shim, target, 1, tensor)
            output = object_fifo("output", observer, shim, 1, tensor)
            obj = str(directory / "probe.o")
            probe = external_func("address_probe_p01b", inputs=[tensor], link_with=obj)
            observe = external_func("address_observe_p01b", inputs=[tensor, tensor], link_with=obj)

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
                for column, row in (case.target, case.observer):
                    npu_maskwrite32(column=column, row=row, address=0x32038, value=1, mask=1)
                if case.phase == "interior":
                    for direction, (column, row) in enumerate(PHYSICAL):
                        for word_index in range(16):
                            npu_write32(column=column, row=row, address=DATA_OFFSET + word_index * 4,
                                        value=signed_words([signature(direction, word_index)])[0])
                    if case.operation in {"a_v256", "b_v256"} and case.address == (0x30000 | BOUNDARY_OFFSET):
                        for word_index in range(8):
                            npu_write32(column=case.target[0], row=case.target[1],
                                        address=BOUNDARY_OFFSET + word_index * 4,
                                        value=signed_words([signature(3, word_index + 8)])[0])
                elif case.edge == "south":
                    for word_index in range(8):
                        npu_write32(column=case.target[0], row=1, address=DATA_OFFSET + word_index * 4,
                                    value=signed_words([signature(0, word_index)])[0])
                npu_dma_memcpy_nd(metadata=output, bd_id=0, mem=host_output, sizes=[1, 1, 1, WORDS])
                npu_dma_memcpy_nd(metadata=start, bd_id=1, mem=host_input, sizes=[1, 1, 1, WORDS])
                dma_wait(output)
                npu_maskwrite32(column=case.target[0], row=case.target[1],
                                address=0x32000, value=2, mask=3)

        print(context.module)


def verify_image(directory, case):
    for col, row in (case.target, case.observer):
        linked = directory / f"linked_{col}_{row}.dis"
        verify_linked_abi(__file__, directory / "probe.s", linked.read_text())
    pe = directory / f"linked_{case.target[0]}_{case.target[1]}.dis"
    observer_dis = directory / f"linked_{case.observer[0]}_{case.observer[1]}.dis"
    target_text = pe.read_text()
    observer_text = observer_dis.read_text()
    if "address_probe_p01b" not in target_text or "address_observe_p01b" not in observer_text:
        raise RuntimeError(f"probe symbols missing from {case.name}")
    if case.operation == "b_gather_4x64":
        if "vldb.4x64.lo" not in target_text:
            raise RuntimeError(f"64-bit gather is missing from linked target {case.name}")
    elif f"#0x{case.address:x}" not in target_text:
        raise RuntimeError(f"test address {case.address:#x} missing from linked target {case.name}")
    if case.width == 256 and case.address % 32:
        raise RuntimeError(f"256-bit address is not 32-byte aligned: {case.address:#x}")
    if case.width == 128 and case.address % 16:
        raise RuntimeError(f"128-bit address is not 16-byte aligned: {case.address:#x}")
    lock_imm = f"acq\t#0x{case.observer_lock:x}"
    if lock_imm not in observer_text:
        raise RuntimeError(f"observer lock {case.observer_lock} missing in {case.name}")
    target_direction = ("north" if case.target[1] == case.observer[1] + 1 else
                        "south" if case.target[1] == case.observer[1] - 1 else
                        "west" if case.target[0] == case.observer[0] - 1 else "east")
    direction_base = {"south": 0x40000, "west": 0x50000, "north": 0x60000,
                      "east": 0x70000}[target_direction]
    expected_shared = direction_base + 0x4000
    if f"#0x{expected_shared:x}" not in observer_text:
        raise RuntimeError(f"observer shared-window pointer {expected_shared:#x} missing in {case.name}")
    physical = (directory / "input_with_addresses.mlir").read_text()
    if physical.count("[1, 1, 1, 128]") != 2:
        raise RuntimeError(f"shim DMA transfers are not both 128 words in {case.name}")
    if physical.count("aie.dma_bd(") != 2 or physical.count("len = 128") != 2:
        raise RuntimeError(f"start/output BD lengths do not both match 128 words in {case.name}")
    if f"aie.buffer(%tile_{case.target[0]}_{case.target[1]}) {{address = 16384" not in physical:
        raise RuntimeError(f"shared buffer location changed in {case.name}")
    if any("aie.masterset" in line and "keep_pkt_header = true" not in line
           for line in physical.splitlines()):
        raise RuntimeError("missing keep_pkt_header = true on an output packet route")


def build_case(directory, case, peano, env):
    directory.mkdir()
    (directory / "probe.s").write_text(render_source(case))
    (directory / "input.bin").write_bytes(bytes(LAYOUT.size))
    log = directory / "assembler.log"
    if command([peano / "clang", "--target=aie2", "-c", directory / "probe.s", "-o", directory / "probe.o"],
               log, env, timeout=20):
        raise RuntimeError(f"assembly failed for {case.name}, see {log}")
    design = directory / "probe.mlir"
    if command([sys.executable, __file__, "--emit-design", directory, case.name], design, env, timeout=30):
        raise RuntimeError(f"MLIR generation failed for {case.name}, see {design}")
    log = directory / "compile.log"
    if command(["aiecc", "--get-xclbin", "--get-npu-insts", "--xclbin-name=probe.xclbin",
                "--npu-insts-name=insts.bin", "--get-input-with-addresses", design],
               log, env, timeout=120):
        raise RuntimeError(f"image compilation failed for {case.name}, see {log}")
    for column, row in (case.target, case.observer):
        elf, = (directory / "probe.mlir.prj").glob(f"elfs_main_core_{column}_{row}/*.elf")
        log = directory / f"linked_{column}_{row}.dis"
        if command([peano / "llvm-objdump", "-dr", elf], log, env, timeout=20):
            raise RuntimeError(f"disassembly failed for {case.name}, see {log}")
    verify_image(directory, case)


def check_device(ready_file):
    if ready_file is not None and not ready_file.is_file():
        raise RuntimeError(f"waiting for NPU handoff file: {ready_file}")
    if not DEVICE.is_char_device():
        raise RuntimeError(f"NPU device unavailable: {DEVICE}")
    status = subprocess.run(["fuser", "-v", str(DEVICE)], capture_output=True, text=True, timeout=5)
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

    def buffer(index, data, flags):
        bo = pyxrt.bo(device, len(data), flags, kernel.group_id(index))
        np.frombuffer(bo.map(), dtype=np.uint8)[:len(data)] = np.frombuffer(data, dtype=np.uint8)
        bo.sync(pyxrt.xclBOSyncDirection.XCL_BO_SYNC_BO_TO_DEVICE, len(data), 0)
        return bo

    inst_bo = buffer(1, insts, pyxrt.bo.cacheable)
    in_bo = buffer(3, fixture, pyxrt.bo.host_only)
    out_bo = buffer(4, b"\xff" * LAYOUT.size, pyxrt.bo.host_only)
    run = pyxrt.run(kernel)
    for index, arg in enumerate((3, inst_bo, len(insts), in_bo, out_bo)):
        run.set_arg(index, arg)
    run.start()
    state = run.wait(2000)
    print(f"XRT state {state}", flush=True)
    if state != pyxrt.ert_cmd_state.ERT_CMD_STATE_COMPLETED:
        raise RuntimeError(f"XRT dispatch did not complete: {state}")
    out_bo.sync(pyxrt.xclBOSyncDirection.XCL_BO_SYNC_BO_FROM_DEVICE, LAYOUT.size, 0)
    output.write_bytes(memoryview(out_bo.map())[:LAYOUT.size])


def decode(case, words):
    early, late = words[:64], words[64:]
    if early[0] != READY or late[0] != READY:
        raise RuntimeError("missing ready marker")
    completed = late[7] == RESULT_DONE and late[13] == END_MARK
    values = late[16:48]
    return {
        "complete": int(completed),
        "result_words": " ".join(f"{value:08x}" for value in values),
        "status_pre": f"{late[1]:08x}",
        "events_pre": " ".join(f"{value:08x}" for value in late[2:6]),
        "status_post": f"{late[8]:08x}" if completed else "",
        "events_post": " ".join(f"{value:08x}" for value in late[9:13]) if completed else "",
        "check": "complete" if completed else "INCOMPLETE: completion or end marker absent",
    }


def run_case(directory, case, repeat, env, ready_file, writer, csv_file, output_dir):
    result_file = output_dir / f"{case.name}_{repeat}.bin"
    row = dict.fromkeys(FIELDS, "")
    row.update(case=case.name, phase=case.phase, operation=case.operation,
               test_addr=f"0x{case.address:05x}", partner_addr=f"0x{case.partner:05x}",
               run_id=repeat, status="OK", build_dir=str(directory))
    try:
        check_device(ready_file)
        log = result_file.with_suffix(".log")
        if command([sys.executable, __file__, "--dispatch-image", directory, result_file],
                   log, env, timeout=60):
            raise RuntimeError(f"XRT dispatch failed, see {log}")
        words = LAYOUT.unpack(result_file.read_bytes())
        row.update(decode(case, words))
        if not row["complete"]:
            row["status"] = "INCOMPLETE"
            raise RuntimeError("completion marker missing; result is marked INCOMPLETE")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        row.update(status="ERROR" if row["status"] != "INCOMPLETE" else "INCOMPLETE", check=str(exc))
        raise
    finally:
        writer.writerow(row)
        csv_file.flush()
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--compile-only", action="store_true")
    modes.add_argument("--run-built", type=lambda value: Path(value).resolve())
    parser.add_argument("--case", default="*")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--ready-file", type=lambda value: Path(value).resolve())
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args()
    cases = [case for case in CASES if fnmatchcase(case.name, args.case)]
    if not cases or args.repeat < 1:
        parser.error("select at least one case and a positive repeat count")
    if args.run_built is None and not os.environ.get("PEANO_INSTALL_DIR"):
        parser.error("activate the configured Peano environment before compiling")

    work = Path(tempfile.mkdtemp(prefix="aie2-address-windows-p01b-", dir="/tmp"))
    (work / "tmp").mkdir()
    env = dict(os.environ, NPU2="0", PYTHONDONTWRITEBYTECODE="1",
               NPU_CACHE_HOME=str(work / "cache"), TMPDIR=str(work / "tmp"))
    print(work, flush=True)
    try:
        if args.run_built is None:
            peano = Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin"
            for case in cases:
                build_case(work / case.name, case, peano, env)
                print(f"{case.name}: compiled", flush=True)
        if args.compile_only:
            return 0
        with (args.csv or work / "results.csv").open("w", newline="") as csv_file:
            writer = csv.DictWriter(csv_file, FIELDS, lineterminator="\n")
            writer.writeheader()
            for case in cases:
                directory = args.run_built / case.name if args.run_built else work / case.name
                verify_image(directory, case)
                for repeat in range(1, args.repeat + 1):
                    row = run_case(directory, case, repeat, env, args.ready_file, writer, csv_file, work)
                    print(f"{case.name} #{repeat}: {row['check']} {row['result_words']}", flush=True)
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
