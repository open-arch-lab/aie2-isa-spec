#!/usr/bin/env python3
"""Measure in-flight load behavior across a lock stall on AIE2 NPU1."""
import argparse
import csv
from fnmatch import fnmatchcase
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from run_pipeline_hazards import BUFFER_LAYOUT, DEVICE, PACKET, WORDS, command, dispatch_image


HERE = Path(__file__).resolve().parent
BUILD = Path("/tmp/aie2_p06_lock_stall_build")
CASES = {
    "p06_lock_lda": (0, (0x55667788, 0x55667788)),
    "p06_lock_vlda": (1, (0x55667788,) * 16),
}
FIELDS = ("case", "run_id", "status", "expected", "observed", "check")


def emit_design(directory):
    from aie.dialects.aie import (
        AIEDevice, ObjectFifoPort, buffer, core, device, external_func,
        lock, object_fifo, tile,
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
            shared = buffer(tested, tensor, name="shared",
                            initial_value=np.full(WORDS, 0x55667788, dtype=np.int32))
            lock(tested, lock_id=14, init=0, sym_name="tested_lock")
            lock(tested, lock_id=15, init=0, sym_name="observer_gate")
            start = object_fifo("p06_start", shim, tested, 1, tensor)
            output = object_fifo("p06_output", observer, shim, 1, tensor)
            obj = str(directory / "probe.o")
            probe = external_func("p06_probe", inputs=[tensor, tensor], link_with=obj)
            observe = external_func("p06_observe", inputs=[tensor, tensor], link_with=obj)

            @core(tested)
            def test_core():
                token = start.acquire(ObjectFifoPort.Consume, 1)
                probe(shared, token)
                start.release(ObjectFifoPort.Consume, 1)

            @core(observer)
            def observe_core():
                result = output.acquire(ObjectFifoPort.Produce, 1)
                observe(shared, result)
                output.release(ObjectFifoPort.Produce, 1)

            @runtime_sequence(tensor, tensor)
            def sequence(host_input, host_output):
                for row in (2, 3):
                    npu_maskwrite32(column=0, row=row, address=0x32038, value=1, mask=1)
                npu_dma_memcpy_nd(metadata=output, bd_id=0, mem=host_output,
                                  sizes=[1, 1, 1, WORDS])
                npu_dma_memcpy_nd(metadata=start, bd_id=1, mem=host_input,
                                  sizes=[1, 1, 1, WORDS])
                dma_wait(output)
                # Reset the tested core after the observer publishes readback.
                npu_maskwrite32(column=0, row=2, address=0x32000, value=2, mask=3)

        print(context.module)


def verify_image(directory, case):
    vector = CASES[case][0]
    for row, symbol in ((2, "p06_probe"), (3, "p06_observe")):
        disassembly = (directory / f"linked_{row}.dis").read_text()
        if f"<{symbol}>:" not in disassembly:
            raise RuntimeError(f"missing linked function {symbol}")
    disassembly = (directory / "linked_2.dis").read_text()
    body = disassembly.split("<test_begin>:", 1)[1].split("<test_end>:", 1)[0]
    packets = [match[1] for line in body.splitlines() if (match := PACKET.match(line))]
    load = (r"vlda\s+wl0,\s*\[p0, #0x?0?\];\s*rel\s+#0x3f,\s*r5"
            if vector else
            r"lda\s+r6,\s*\[p0, #0x?0?\];\s*rel\s+#0x3f,\s*r5")
    consumer = r"vst\s+wl0,\s*\[p0, #0x20\]" if vector else r"mov\s+r8,\s*r6"
    expected = [load, r"acq\s+#0xe,\s*r4"] + ["nop"] * 5 + [consumer]
    if len(packets) != len(expected) or any(
        not re.fullmatch(pattern, packet) for pattern, packet in zip(expected, packets)
    ):
        raise RuntimeError(f"unexpected lock-stall instruction packets: {packets}")

    physical = (directory / "input_with_addresses.mlir").read_text()
    exits = [line for line in physical.splitlines() if "aie.masterset" in line]
    if not exits or any("keep_pkt_header = true" not in line for line in exits):
        raise RuntimeError("missing keep_pkt_header = true on a packet route")


def build_case(case, directory, peano, env):
    directory.mkdir()
    vector, _ = CASES[case]
    source = directory / "probe.s"
    source.write_text(f".set P06_VECTOR, {vector}\n" + (HERE / "p06_lock_stall.s").read_text())
    log = directory / "assembler.log"
    if command([peano / "clang", "--target=aie2", "-c", source,
                "-o", directory / "probe.o"], log, env, timeout=20):
        raise RuntimeError(f"assembly failed; see {log}")
    design = directory / "probe.mlir"
    if command([sys.executable, __file__, "--emit-design", directory], design, env, timeout=30):
        raise RuntimeError(f"MLIR generation failed; see {design}")
    log = directory / "compile.log"
    if command(["aiecc", "--get-xclbin", "--get-npu-insts", "--xclbin-name=probe.xclbin",
                "--npu-insts-name=insts.bin", "--get-input-with-addresses", design],
               log, env, timeout=120):
        raise RuntimeError(f"image compilation failed; see {log}")
    for row in (2, 3):
        elf, = (directory / "probe.mlir.prj").glob(f"elfs_main_core_0_{row}/*.elf")
        log = directory / f"linked_{row}.dis"
        if command([peano / "llvm-objdump", "-dr", elf], log, env, timeout=20):
            raise RuntimeError(f"disassembly failed; see {log}")
    verify_image(directory, case)


def check_device(ready_file):
    if not ready_file.is_file():
        raise RuntimeError(f"waiting for NPU handoff file: {ready_file}")
    if not DEVICE.is_char_device():
        raise RuntimeError(f"NPU device unavailable: {DEVICE}")
    status = subprocess.run(["fuser", "-v", str(DEVICE)], capture_output=True,
                            text=True, timeout=5)
    if status.returncode != 1 or status.stdout.strip() or status.stderr.strip():
        raise RuntimeError(f"NPU occupancy check failed: {status.stdout} {status.stderr}")


def run_case(case, directory, run_id, env, ready_file, writer):
    check_device(ready_file)
    vector, expected = CASES[case]
    input_words = [0x55667788] * WORDS
    (directory / "input.bin").write_bytes(BUFFER_LAYOUT.pack(*input_words))
    output = directory / f"output_{run_id}.bin"
    log = directory / f"run_{run_id}.log"
    if command([sys.executable, __file__, "--dispatch-image", directory, output],
               log, env, timeout=60):
        raise RuntimeError(f"dispatch failed; see {log}")
    words = BUFFER_LAYOUT.unpack(output.read_bytes())
    observed = words[:16] if vector else words[:2]
    passed = tuple(observed) == expected
    row = (case, run_id, "PASS" if passed else "FAIL",
           " ".join(f"0x{value:08x}" for value in expected),
           " ".join(f"0x{value:08x}" for value in observed),
           "" if passed else "the load result or observer source did not match the post-release value")
    writer.writerow(row)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--compile-only", action="store_true")
    parser.add_argument("--case", default="*")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--ready-file", type=Path,
                        help="require this handoff file before every dispatch")
    args = parser.parse_args()
    selected = [case for case in CASES if fnmatchcase(case, args.case)]
    if not selected or args.repeat < 1:
        parser.error("select at least one case and a positive repeat count")
    if not args.compile_only and args.ready_file is None:
        parser.error("pass --ready-file before dispatching to the NPU")
    if not os.environ.get("PEANO_INSTALL_DIR"):
        parser.error("set PEANO_INSTALL_DIR to the llvm-aie installation directory")

    BUILD.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="run-", dir=BUILD))
    (work / "tmp").mkdir()
    env = dict(os.environ, NPU2="0", PYTHONDONTWRITEBYTECODE="1",
               NPU_CACHE_HOME=str(work / "cache"), TMPDIR=str(work / "tmp"))
    peano = Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin"
    print(work, flush=True)
    for case in selected:
        try:
            build_case(case, work / case, peano, env)
        except (OSError, RuntimeError, ValueError, IndexError, subprocess.TimeoutExpired) as exc:
            print(f"{case}: build failed: {exc}", file=sys.stderr)
            return 1
    if args.compile_only:
        print("Offline build and packet checks passed")
        return 0

    data_mismatch = False
    with (work / "results.csv").open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(FIELDS)
        file.flush()
        for case in selected:
            for run_id in range(1, args.repeat + 1):
                try:
                    row = run_case(case, work / case, run_id, env, args.ready_file, writer)
                    file.flush()
                    print(f"{case} #{run_id}: {row[2]} {row[4]}", flush=True)
                    if row[2] != "PASS":
                        data_mismatch = True
                except (OSError, RuntimeError, ValueError, IndexError,
                        subprocess.TimeoutExpired) as exc:
                    writer.writerow((case, run_id, "ERROR", "", "", str(exc)))
                    file.flush()
                    print(f"{case} #{run_id}: ERROR {exc}", file=sys.stderr)
                    return 1
    return int(data_mismatch)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--emit-design"]:
        emit_design(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["--dispatch-image"]:
        dispatch_image(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise SystemExit(main())
