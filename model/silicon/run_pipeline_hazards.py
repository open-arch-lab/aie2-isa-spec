#!/usr/bin/env python3
"""Build and run AIE2 NPU1 pipeline hazard probes."""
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
BUILD = Path("/tmp/aie2_pipeline_probes_build")
DEVICE = Path("/dev/accel/accel0")
KERNEL = "aie2_pipeline_hazards_probe"
OBSERVER = "aie2_pipeline_hazards_observe"
WORDS = 64
BUFFER_LAYOUT = struct.Struct(f"<{WORDS}I")
LOAD_OLD, LOAD_NEW = 0x11223344, 0x55667788
STORE_OLD = 0x76543210
RMW_BYTE, RMW_WORD = 0x76543278, 0x76AA3210
RMW_HALF_WORD = 0x76545678
P07_SCAN = (
    ("vadd", "p07_vadd {d}", 3, 1, 9, 6, 8),
    ("vadd_vst", "p07_vadd_vst {d}", 3, 2, 7, 4, 8),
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

    @property
    def name(self):
        return f"{self.probe.replace('-', '').lower()}_{self.variant}_{self.distance}"

    @property
    def packets(self):
        return 9 if self.conflict_slot is not None else self.distance + 1

    @property
    def cycles(self):
        bank_stall = self.conflict_slot is not None and self.variant.endswith("_same")
        same_bank_half_boundary = self.variant == "half_other_samebank" and self.distance == 6
        return 9 + self.packets + int(bank_stall or same_bank_half_boundary)


def cases():
    for slot in (3, 1):
        for load, lanes in (("lda", 1), ("vlda", 8)):
            for bank, offset in (("separate", 80), ("same", 68)):
                expected = ((LOAD_OLD,) * lanes,) * 3 + ((LOAD_NEW,) * lanes,) * 2
                yield Case("P-06", f"{load}_{bank}", slot,
                           f"p06 {int(lanes == 8)}, {offset}, {slot}", expected,
                           output_word=8 if lanes == 8 else 3, conflict_slot=slot)

    for variant, body, limit, first, old, new, lanes in P07_SCAN:
        for d in range(limit, 0, -1):
            expected = (new if d >= first else old,) * lanes
            yield Case("P-07", variant, d, body.format(d=d), (expected,),
                       output_word=8 if lanes == 8 else 3)
        if variant != "vadd_vst":
            yield Case("P-07", variant, 0, body.format(d=0))
    yield Case("P-07", "vadd_vst", 0, "p07_vadd_vst 0",
               output_word=8, observe_words=8)

    yield Case("P-07", "mul_add_nc", 0, "p07_mul 0, 1", ((17,),))
    for d in (2, 1):
        yield Case("P-07", "port_same", d, f"p07_port {d}, 1", ((12, 11),))
        yield Case("P-07", "port_different", d, f"p07_port {d}, 0",
                   ((6 if d == 2 else 7, 12),))

    for d in (7, 6, 5):
        yield Case("P-07", "lda_mova", d, f"p07_lda_mova {d}",
                   observe_words=1)
    for d in (6, 5, 4):
        yield Case("P-07", "vlda_vpack", d, f"p07_vlda_vpack {d}",
                   output_word=8, observe_words=8)

    for variant, new, first in P13_SCAN:
        for d in range(10, -1, -1):
            expected = ((new if d >= first else STORE_OLD, new),)
            if variant in ("byte", "half") and d == 0:
                expected = ()  # Both instructions need the LDA slot.
            yield Case("P-13", variant, d, f"p13 {variant}, {d}", expected)

    for d in range(10, -1, -1):
        yield Case("P-13", "rmw", d, f"p13_rmw {d}",
                   ((RMW_BYTE if d < 6 else RMW_WORD,),))
        yield Case("P-13", "rmw_half", d, f"p13_rmw {d}, 1",
                   ((RMW_HALF_WORD if d < 6 else RMW_WORD,),))

    for variant, pointer in (("half_other_samebank", "same"),
                             ("half_other_bank", "other")):
        for d in (10, 7, 6, 5, 3, 1):
            yield Case("P-13", variant, d, f"p13_other {d}, {pointer}",
                       ((RMW_HALF_WORD, RMW_WORD),), output_word=3)


def compile_image(directory):
    from aie.dialects.aie import (
        AIEDevice, ObjectFifoPort, buffer, core, device, external_func, object_fifo, tile,
    )
    from aie.dialects.aiex import dma_wait, npu_dma_memcpy_nd, npu_maskwrite32, runtime_sequence
    from aie.extras.context import mlir_mod_ctx
    import numpy as np

    tensor = np.ndarray[(WORDS,), np.dtype[np.int32]]
    fixture = np.frombuffer((directory / "input.bin").read_bytes(), dtype="<i4").copy()
    with mlir_mod_ctx() as context:
        @device(AIEDevice.npu1_1col)
        def design():
            shim, tested, observer = tile(0, 0), tile(0, 2), tile(0, 3)
            scratch = buffer(tested, tensor, name="probe_scratch", address=0x8000,
                             initial_value=fixture)
            result = buffer(tested, tensor, name="probe_result", address=0x0400,
                            initial_value=np.zeros(WORDS, dtype=np.int32))
            start = object_fifo("probe_start", shim, tested, 1, tensor)
            done = object_fifo("probe_done", tested, observer, 1, tensor)
            output = object_fifo("probe_output", observer, shim, 1, tensor)
            obj = str(directory / "probe.o")
            probe = external_func(KERNEL, inputs=[tensor, tensor], link_with=obj)
            observe = external_func(OBSERVER, inputs=[tensor, tensor], link_with=obj)

            @core(tested)
            def test_core():
                start.acquire(ObjectFifoPort.Consume, 1)
                probe(scratch, result)
                done_token = done.acquire(ObjectFifoPort.Produce, 1)
                done.release(ObjectFifoPort.Produce, 1)
                start.release(ObjectFifoPort.Consume, 1)

            @core(observer)
            def observe_core():
                host_output = output.acquire(ObjectFifoPort.Produce, 1)
                done_token = done.acquire(ObjectFifoPort.Consume, 1)
                done.release(ObjectFifoPort.Consume, 1)
                observe(result, host_output)
                output.release(ObjectFifoPort.Produce, 1)

            @runtime_sequence(tensor, tensor)
            def sequence(host_input, host_output):
                # Enable processor-bus access before starting either core.
                for row in (2, 3):
                    npu_maskwrite32(column=0, row=row, address=0x32038, value=1, mask=1)
                npu_dma_memcpy_nd(metadata=output, bd_id=0, mem=host_output,
                                  sizes=[1, 1, 1, WORDS])
                npu_dma_memcpy_nd(metadata=start, bd_id=1, mem=host_input,
                                  sizes=[1, 1, 1, WORDS])
                dma_wait(output)
                for row in (2, 3):
                    npu_maskwrite32(column=0, row=row, address=0x32000, value=2, mask=3)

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


def build_case(case, directory, template, peano, env):
    directory.mkdir()
    source = directory / "probe.s"
    source.write_text(template.replace("PROBE_BODY", case.body))
    fixture = [LOAD_NEW if case.conflict_slot is not None else STORE_OLD] * WORDS
    if case.variant == "srs":
        fixture[16:24] = [0x23452345] * 8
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

    linked = (directory / "linked.dis").read_text()
    obj_packets = packets((directory / "probe.dis").read_text())
    if obj_packets != packets(linked) or len(obj_packets) != case.packets:
        raise RuntimeError("unexpected linked instruction packets")
    if case.conflict_slot is not None:
        slot = case.conflict_slot
        if ";" not in obj_packets[slot] or obj_packets[1:slot] + obj_packets[slot + 1:4] != ["nop"] * 2:
            raise RuntimeError("unexpected placement of the load/store bundle")
    elif obj_packets[1:-1] != ["nop"] * max(0, case.distance - 1) or (
            case.distance == 0 and ";" not in obj_packets[0]):
        raise RuntimeError("unexpected producer/consumer packet spacing")

    physical = (directory / "input_with_addresses.mlir").read_text()
    exits = [line for line in physical.splitlines() if "aie.masterset" in line]
    if not exits or any("keep_pkt_header = true" not in line for line in exits):
        raise RuntimeError("missing keep_pkt_header = true on a packet route")
    sequence = physical.split("aie.runtime_sequence", 1)[1].split("aie.shim_dma_allocation", 1)[0]
    wait_op = re.search(r"aiex\.npu\.dma_wait \{symbol = @probe_output__shim_alloc\}", sequence)
    resets = list(re.finditer(
        r"aiex\.npu\.maskwrite32\(%c204800_i32, %c2_i32, %c3_i32\)"
        r" \{column = 0 : i32, row = ([23]) : i32\}", sequence
    ))
    if not wait_op or len(resets) != 2 or any(wait_op.start() >= reset.start() for reset in resets):
        raise RuntimeError("tested-core reset must follow the observer output DMA wait")
    call = linked.split(f"<{KERNEL}>:", 1)[0]
    target = rf"R_AIE_(?:0|1|3|8)\s+{KERNEL}\b"
    if not re.search(target, call) or not re.search(r"movxm\s+p\d+, #0x78000\b", call) or not re.search(
            r"movxm\s+p\d+, #0x70400\b", call):
        raise RuntimeError("unexpected input/output pointers at the assembly call")
    observer_text = (directory / "observer.dis").read_text()
    if f"<{OBSERVER}>:" not in observer_text:
        raise RuntimeError("missing independent readback function")
    call = observer_text.split(f"<{OBSERVER}>", 1)[0]
    target = rf"R_AIE_(?:0|3)\s+{OBSERVER}\b"
    if not re.search(target, call) or not re.search(r"movxm\s+p\d+, #0x40400\b", call) or not re.search(
            r"movxm\s+p\d+, #0x70400\b", call):
        raise RuntimeError("unexpected observer result/output pointers")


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

    words = BUFFER_LAYOUT.unpack(output.read_bytes())
    start, end, cycles = words[:3]
    timing_ok = cycles == case.cycles == ((end - start) & 0xFFFFFFFF)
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
                         "PASS" if row_ok else "FAIL"))
        if not row_ok:
            print(f"{case.name} run {repeat} at {distance} FAIL: "
                  f"values {actual} vs {expected}, cycles {cycles} vs {case.cycles}",
                  file=sys.stderr)
        passed &= row_ok
    if case.observe_words:
        actual = words[offset:offset + case.observe_words]
        observed.append(actual)
        writer.writerow((case.probe, case.variant, case.distance, case.conflict_slot, repeat,
                         "observe only", " ".join(f"0x{value:08x}" for value in actual),
                         start, end, cycles, "OBSERVE" if timing_ok else "FAIL"))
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
    distances = "/".join(str(first_seen(variant, new)) for variant, new, _ in P13_SCAN)
    return f"first d={distances}, first full-word RMW d={first_seen('rmw', RMW_WORD)}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compile-only", action="store_true", help="build and check images offline")
    parser.add_argument("--case", default="*", help="select cases by shell glob (e.g. 'p06_*')")
    parser.add_argument("--repeat", type=int, default=3, help="dispatches per case (default: 3)")
    parser.add_argument("--ready-file", type=Path,
                        help="require this handoff file before every dispatch")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    if not args.compile_only and args.ready_file is None:
        parser.error("pass --ready-file before dispatching to the NPU")
    selected = [case for case in cases() if fnmatchcase(case.name, args.case)]
    if not selected:
        parser.error("no matching cases")
    if "PEANO_INSTALL_DIR" not in os.environ:
        parser.error("set PEANO_INSTALL_DIR to the llvm-aie installation directory")
    peano = Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin"

    BUILD.mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="run-", dir=BUILD))
    env = dict(os.environ, NPU2="0", PYTHONDONTWRITEBYTECODE="1",
               NPU_CACHE_HOME=str(directory / "cache"), TMPDIR=str(directory / "tmp"))
    Path(env["TMPDIR"]).mkdir()
    template = (HERE / "pipeline_hazards.s").read_text()
    runnable = [case for case in selected if case.expected or case.observe_words]
    print(f"{directory} ({len(runnable)} runnable, {len(selected) - len(runnable)} bundle checks)",
          flush=True)
    for case in selected:
        try:
            build_case(case, directory / case.name, template, peano, env)
        except (OSError, RuntimeError, ValueError, IndexError) as exc:
            print(f"{case.probe} FAIL ({case.name}): {exc}", file=sys.stderr)
            return 1
    if args.compile_only:
        print("Offline build and packet checks passed")
        return 0

    results = {}
    failed = set()
    with (directory / "results.csv").open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(("probe", "variant", "distance", "conflict_slot", "run_id", "expected",
                         "observed", "timer_start", "timer_end", "cycles", "verdict"))
        for case in selected:
            if not case.expected and not case.observe_words:
                writer.writerow((case.probe, case.variant, case.distance, "", "", "", "",
                                 "", "", "", "assembler rejected"))
                continue
            try:
                for repeat in range(1, args.repeat + 1):
                    result = run_case(case, directory / case.name, repeat, env,
                                      args.ready_file, writer)
                    results.setdefault(case, result)
                    if not result[2]:
                        failed.add(case.probe)
            except (OSError, RuntimeError, struct.error, subprocess.TimeoutExpired) as exc:
                print(f"{case.name} run {repeat}: {exc}", file=sys.stderr)
                failed.update(item.probe for item in runnable[runnable.index(case):])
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
    if sys.argv[1:2] == ["--compile-image"]:
        compile_image(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["--dispatch-image"]:
        dispatch_image(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise SystemExit(main())
