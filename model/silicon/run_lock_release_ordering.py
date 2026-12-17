#!/usr/bin/env python3
"""Build and run AIE2 NPU1 ACQ-to-load and store-to-REL probes (P-15)."""
import argparse
import csv
from fnmatch import fnmatchcase
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from probe_checks import verify_linked_abi
from typing import NamedTuple

from run_pipeline_hazards import (
    BUFFER_LAYOUT, DEVICE, PACKET, WORDS, command, dispatch_image,
)

HERE = Path(__file__).resolve().parent
OLD = 0x76543210
MARKER = 0x13579BDF
NEW = {
    "word": 0x12345678,
    "srs": 0x23452345,
    "byte": 0x76543278,
    "half": 0x76545678,
    "conv": 0x40003F80,
    "vst": 0x23452345,
    "pack": 0x23232323,
}
STORE = {
    "word": "st",
    "srs": "vst.srs.d16.s32",
    "byte": "st.s8",
    "half": "st.s16",
    "conv": "vst.conv.bf16.fp32",
    "vst": "vst",
    "pack": "vst.pack.s8.s16",
}
HOLD_DISTANCE = 21
ACQ_DISTANCES = range(1, 11)
STORE_DISTANCES = range(1, 13)
DEFAULT_LOAD_DISTANCE = 4
MASK = 0xFFFFFFFF
FIELDS = ("case", "consumer", "store", "distance", "load_distance", "run_id", "status",
          "result", "observed", "late", "early_marker", "a_timer_before", "b_timer_before",
          "b_timer_after", "b_timer_late", "b_elapsed", "b_stall_before_after_timer",
          "b_stall_after_after_timer", "a_rel_to_b_lda_est", "output_words_0_to_7", "check")


class Case(NamedTuple):
    name: str
    consumer: str
    kind: str
    distance: int
    load_distance: int = 0


def emit_design(directory, consumer):
    import numpy as np
    from aie.dialects.aie import (
        AIEDevice, DMAChannelDir, EndOp, LockAction, ObjectFifoPort, buffer,
        core, device, dma_bd, dma_start, external_func, flow, lock, mem,
        object_fifo, shim_dma_allocation, tile, use_lock,
    )
    from aie.dialects.aiex import (
        dma_wait, npu_dma_memcpy_nd, npu_maskwrite32, runtime_sequence,
    )
    from aie.extras.context import mlir_mod_ctx

    tensor = np.ndarray[(WORDS,), np.dtype[np.int32]]
    with mlir_mod_ctx() as context:
        @device(AIEDevice.npu1_1col)
        def design():
            shim, a = tile(0, 0), tile(0, 2)
            ready = lock(a, lock_id=15, init=0, sym_name="reader_gate")
            test = lock(a, lock_id=14, init=0, sym_name="test_lock")
            initial = np.full(WORDS, OLD, dtype=np.int32)
            initial[8:16] = NEW["vst"]
            initial[16:24] = [0x40003F80] * 8
            shared = buffer(a, tensor, name="shared", initial_value=initial)
            start = object_fifo("start", shim, a, 1, tensor)
            obj = str(directory / "probe.o")
            produce = external_func("p15_producer", inputs=[tensor], link_with=obj)

            @core(a)
            def write():
                start.acquire(ObjectFifoPort.Consume, 1)
                produce(shared)
                start.release(ObjectFifoPort.Consume, 1)

            if consumer == "core":
                b = tile(0, 3)
                output = object_fifo("output", b, shim, 1, tensor)
                consume = external_func("p15_consumer", inputs=[tensor, tensor], link_with=obj)

                @core(b)
                def read():
                    use_lock(ready, LockAction.AcquireGreaterEqual, value=1)
                    result = output.acquire(ObjectFifoPort.Produce, 1)
                    consume(shared, result)
                    output.release(ObjectFifoPort.Produce, 1)
            else:
                output = "output"
                flow(a, dest=shim)
                shim_dma_allocation(output, shim, DMAChannelDir.S2MM, 0)

                @mem(a)
                def read(block):
                    dma_start(DMAChannelDir.MM2S, 0, dest=block[1], chain=block[2])
                    with block[1]:
                        use_lock(test, LockAction.AcquireGreaterEqual, value=1)
                        dma_bd(shared)
                        use_lock(ready, LockAction.Release, value=1)
                        EndOp()
                    with block[2]:
                        EndOp()

            @runtime_sequence(tensor, tensor)
            def sequence(host_start, host_output):
                for row in (2, 3) if consumer == "core" else (2,):
                    npu_maskwrite32(column=0, row=row, address=0x32038, value=1, mask=1)
                npu_dma_memcpy_nd(metadata=output, bd_id=0, mem=host_output,
                                  sizes=[1, 1, 1, WORDS])
                npu_dma_memcpy_nd(metadata=start, bd_id=1, mem=host_start,
                                  sizes=[1, 1, 1, WORDS])
                dma_wait(output)
                for row in (2, 3) if consumer == "core" else (2,):
                    npu_maskwrite32(column=0, row=row, address=0x32000, value=2, mask=3)

        print(context.module)


def packets(disassembly, start, end):
    body = disassembly.split(f"<{start}>:", 1)[1].split(f"<{end}>:", 1)[0]
    return [match[1] for line in body.splitlines() if (match := PACKET.match(line))]


def verify_producer(packets, kind, distance):
    store = re.compile(rf"\b{re.escape(STORE[kind])}\s")
    release = re.compile(r"\brel\s+#0x3e,\s*r5\b")
    stores = [index for index, packet in enumerate(packets) if store.search(packet)]
    releases = [index for index, packet in enumerate(packets) if release.search(packet)]
    if (len(stores) != 1 or len(releases) != 1 or releases[0] - stores[0] != distance
            or len(packets) != abs(distance) + 1
            or any(packet != "nop" for packet in packets[1:-1])):
        raise RuntimeError(f"unexpected producer packets: {packets}")


def build_case(directory, template, peano, env, consumer, kind, distance, load_distance):
    directory.mkdir()
    source = directory / "probe.s"
    source.write_text(template.replace("PROBE_BODY", f"producer {kind}, {distance}").replace(
        "CONSUMER_GAP", str(load_distance - 1)))
    (directory / "input.bin").write_bytes(bytes(BUFFER_LAYOUT.size))
    asm_log = directory / "assembler.log"
    status = command([peano / "clang", "--target=aie2", "-c", source,
                      "-o", directory / "probe.o"], asm_log, env, timeout=20)
    if status:
        diagnostic = asm_log.read_text()
        if distance == 0 and "error: incorrect bundle" in diagnostic:
            return "rejected: incorrect bundle"
        raise RuntimeError(f"assembly failed; see {asm_log}")

    design = directory / "probe.mlir"
    if command([sys.executable, __file__, "--emit-design", directory, consumer],
               design, env, timeout=30):
        raise RuntimeError(f"MLIR generation failed; see {design}")
    log = directory / "compile.log"
    if command(["aiecc", "--get-xclbin", "--get-npu-insts", "--xclbin-name=probe.xclbin",
                "--npu-insts-name=insts.bin", "--get-input-with-addresses", design], log, env, timeout=120):
        raise RuntimeError(f"image compilation failed; see {log}")

    project = directory / "probe.mlir.prj"
    disassemblies = {}
    for row in (2, 3) if consumer == "core" else (2,):
        elf, = project.glob(f"elfs_main_core_0_{row}/*.elf")
        log = directory / f"linked_{row}.dis"
        if command([peano / "llvm-objdump", "-dr", elf], log, env, timeout=20):
            raise RuntimeError(f"disassembly failed; see {log}")
        disassemblies[row] = log.read_text()
        verify_linked_abi(__file__, source, disassemblies[row])

    verify_producer(packets(disassemblies[2], "producer_begin", "producer_end"), kind, distance)
    a_before = packets(disassemblies[2], "producer_timer", "producer_begin")
    if not re.fullmatch(r"lda\.tm\s+r10,\s*\[p2\]", a_before[0]) or a_before[1:] != ["nop"] * 8:
        raise RuntimeError(f"unexpected producer timer packets: {a_before}")
    if consumer == "core":
        sequence = packets(disassemblies[3], "consumer_begin", "consumer_end")
        if len(sequence) != load_distance + 2 or sequence[1:-2] != ["nop"] * (
            load_distance - 1
        ) or any(
            not re.match(pattern, packet) for pattern, packet in zip(
                (r"acq\s+#0xe,\s*r4", r"lda\s+r5,\s*\[p0, #0x?0?\]",
                 r"lda\.tm\s+r11,\s*\[p2\]"), sequence[:1] + sequence[-2:]
            )
        ):
            raise RuntimeError(f"unexpected consumer packets: {sequence}")
        before = packets(disassemblies[3], "consumer_timer", "consumer_begin")
        after = packets(disassemblies[3], "consumer_end", "consumer_late_timer")
        if (len(before) != 2 or not re.fullmatch(r"lda\.tm\s+r10,\s*\[p2\]", before[0])
                or before[1] != "nop" or after != ["nop"] * 96):
            raise RuntimeError("unexpected consumer timer spacing")

    physical = (directory / "input_with_addresses.mlir").read_text()
    exits = [line for line in physical.splitlines() if "aie.masterset" in line]
    if any("keep_pkt_header = true" not in line for line in exits):
        raise RuntimeError("missing keep_pkt_header = true on a packet route")
    if consumer == "dma" and not re.search(
        r"aie\.use_lock\(%test_lock, AcquireGreaterEqual[^\n]*\n\s*aie\.dma_bd\(%shared\b",
        physical,
    ):
        raise RuntimeError("MM2S BD is missing its acquire on test_lock or its shared buffer")
    return "compiled"


def check_device(ready_file):
    if not ready_file.is_file():
        raise RuntimeError(f"waiting for NPU handoff file: {ready_file}")
    if not DEVICE.is_char_device():
        raise RuntimeError(f"NPU device unavailable: {DEVICE}")
    status = subprocess.run(["fuser", "-v", str(DEVICE)], capture_output=True,
                            text=True, timeout=5)
    if status.returncode != 1 or status.stdout.strip() or status.stderr.strip():
        raise RuntimeError(f"NPU occupancy check failed: {status.stdout} {status.stderr}")


def run_case(directory, case, load_distance, repeat, env, ready_file):
    check_device(ready_file)
    output = directory / f"output_{repeat}.bin"
    log = directory / f"run_{repeat}.log"
    if command([sys.executable, __file__, "--dispatch-image", directory, output],
               log, env, timeout=60):
        raise RuntimeError(f"dispatch failed; see {log}")
    words = BUFFER_LAYOUT.unpack(output.read_bytes())
    value = {OLD: "OLD", NEW[case.kind]: "NEW"}.get(words[0], "OTHER")
    row = dict(case=case.name, consumer=case.consumer, store=case.kind, distance=case.distance,
               run_id=repeat, result=value, observed=f"0x{words[0]:08x}",
               output_words_0_to_7=" ".join(f"0x{word:08x}" for word in words[:8]))
    errors = []
    marker = words[20]
    if case.consumer == "core":
        late, b_before, b_after, a_before, marker, b_late = words[1:7]
        elapsed = (b_after - b_before) & MASK
        # The unstalled timer separations are k + 3 and 97 packets.
        stall_before = elapsed - (load_distance + 3)
        stall_after = ((b_late - b_after) & MASK) - 97
        row.update(load_distance=load_distance, late=f"0x{late:08x}", a_timer_before=a_before,
                   b_timer_before=b_before, b_timer_after=b_after, b_timer_late=b_late,
                   b_elapsed=elapsed, b_stall_before_after_timer=stall_before,
                   b_stall_after_after_timer=stall_after)
        if (a_before == OLD or min(stall_before, stall_after) < 0
                or not 64 <= stall_before + stall_after < 4096):
            errors.append("invalid core timing or ACQ did not wait")
        if late != NEW[case.kind]:
            errors.append("late read did not see NEW")
        if case.load_distance == 0 and stall_before >= 64 and stall_after == 0:
            # Same-column timer samples, REL issued 9+d packets after A's timer,
            # LDA issued one packet before B's timer and accessing SRAM at E5.
            delta = (b_after - a_before) & MASK
            row["a_rel_to_b_lda_est"] = delta - 11 - case.distance - load_distance
    row["early_marker"] = f"0x{marker:08x}"
    if marker != MARKER:
        errors.append("early address control did not see its marker")
    expected = "OLD" if case.distance < 0 else "NEW"
    if value == "OTHER" or (case.consumer == "dma" and abs(case.distance) == HOLD_DISTANCE
                            and value != expected):
        errors.append("unexpected data or failed DMA control")
    row["check"] = ", ".join(errors)
    row["status"] = "PASS" if not errors and value == expected else "FAIL"
    return row


def stable_distance(outcomes, distances):
    """Return the first distance for which the complete remaining scan passes."""
    minimum = None
    for distance in reversed(distances):
        if not outcomes.get(distance):
            break
        minimum = distance
    return minimum


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compile-only", action="store_true")
    parser.add_argument("--case", default="*", help="case glob, e.g. acq_word_4 or dma_byte_1")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--ready-file", type=Path,
                        help="require this handoff file before every dispatch")
    parser.add_argument("--load-distance", type=int,
                        help="override k for the core store-to-REL scan")
    args = parser.parse_args()
    if args.load_distance is not None and args.load_distance not in ACQ_DISTANCES:
        parser.error("--load-distance must be in 1..10")
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    if not args.compile_only and args.ready_file is None:
        parser.error("pass --ready-file before dispatching to the NPU")
    if not os.environ.get("PEANO_INSTALL_DIR"):
        parser.error("set PEANO_INSTALL_DIR to the llvm-aie installation directory")
    peano = Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin"
    cases = [Case(f"acq_word_{k}", "core", "word", HOLD_DISTANCE, k) for k in ACQ_DISTANCES]
    cases += [Case(f"core_{kind}_{d}", "core", kind, d)
              for kind in STORE for d in STORE_DISTANCES]
    cases += [Case(f"dma_{kind}_{d}", "dma", kind, d)
              for kind in STORE for d in (HOLD_DISTANCE, -HOLD_DISTANCE, *STORE_DISTANCES)]
    cases += [Case(f"{consumer}_{kind}_0", consumer, kind, 0)
              for consumer in ("core", "dma") for kind in STORE]
    cases = [case for case in cases if fnmatchcase(case.name, args.case)]
    if not cases:
        parser.error("no matching cases")

    work = Path(tempfile.mkdtemp(prefix="aie2-p15-", dir="/tmp"))
    (work / "tmp").mkdir()
    env = dict(os.environ, NPU2="0", PYTHONDONTWRITEBYTECODE="1",
               NPU_CACHE_HOME=str(work / "cache"), TMPDIR=str(work / "tmp"))
    template = (HERE / "lock_release_ordering.s").read_text()
    print(f"{work} ({len(cases)} cases)", flush=True)
    acq_outcomes = {}
    store_outcomes = {}
    data_mismatch = False
    with (work / "results.csv").open("w", newline="") as file:
        writer = csv.DictWriter(file, FIELDS, lineterminator="\n")
        writer.writeheader()
        file.flush()
        for case in cases:
            directory = work / case.name
            load_distance = case.load_distance or args.load_distance or DEFAULT_LOAD_DISTANCE
            try:
                if case.consumer == "core" and not case.load_distance and not args.load_distance:
                    if len(acq_outcomes) == len(ACQ_DISTANCES):
                        load_distance = stable_distance(acq_outcomes, ACQ_DISTANCES)
                        if load_distance is None:
                            raise RuntimeError("ACQ scan found no stable k")
                build_result = build_case(directory, template, peano, env, case.consumer,
                                          case.kind, case.distance, load_distance)
                distances = f"d={case.distance}"
                if case.consumer == "core":
                    distances += f" k={load_distance}"
                if args.compile_only:
                    print(f"{case.name} {distances}: {build_result}", flush=True)
                    continue
                if build_result != "compiled":
                    raise RuntimeError(f"unexpected assembler rejection for runnable case: {build_result}")
                results = []
                for repeat in range(1, args.repeat + 1):
                    row = run_case(directory, case, load_distance, repeat, env,
                                   args.ready_file)
                    writer.writerow(row)
                    file.flush()
                    if row["check"]:
                        data_mismatch = True
                    results.append(row)
                passed = all(row["status"] == "PASS" for row in results)
                if case.load_distance:
                    acq_outcomes[case.load_distance] = passed
                else:
                    store_outcomes.setdefault((case.consumer, case.kind), {})[case.distance] = passed
                values = "/".join(row["result"] for row in results)
                print(f"{case.name} {distances}: {'PASS' if passed else 'FAIL'} ({values})", flush=True)
            except (OSError, RuntimeError, ValueError, IndexError, subprocess.TimeoutExpired) as exc:
                print(f"{case.name}: FAIL ({exc})", file=sys.stderr)
                return 1
    if all(k in acq_outcomes for k in ACQ_DISTANCES):
        print(f"Minimum stable k: {stable_distance(acq_outcomes, ACQ_DISTANCES)}")
    for (consumer, kind), outcomes in store_outcomes.items():
        if all(d in outcomes for d in STORE_DISTANCES):
            print(f"{consumer} {STORE[kind]} minimum stable d: {stable_distance(outcomes, STORE_DISTANCES)}")
    return int(data_mismatch)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--emit-design"]:
        emit_design(Path(sys.argv[2]), sys.argv[3])
    elif sys.argv[1:2] == ["--dispatch-image"]:
        dispatch_image(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise SystemExit(main())
