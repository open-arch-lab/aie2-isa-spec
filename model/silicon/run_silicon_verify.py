#!/usr/bin/env python3
"""Run AIE2 probes on NPU1 and compare the entire output with the C++ model."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

import aie.iron as iron
from aie.dialects._aie_enum_gen import CoreEventAIE2, WireBundle
from aie.dialects.aiex import npu_maskwrite32
from aie.iron import (
    CascadeFlow, CompileTime, ExternalFunction, Flow, In, Kernel, Lock, ObjectFifo,
    Out, Program, Runtime, Worker,
)
from aie.iron.device import Tile
from aie.utils.trace import TraceConfig, parse_trace
import numpy as np

from probe_checks import verify_linked_abi

HERE = Path(__file__).resolve().parent
INPUT_WORDS = 160
OUTPUT_WORDS = 4240


@iron.jit
def run_probe(a_in: In, b_out: Out, *, pipeline_object: CompileTime[str] = "",
              kernel_symbol: CompileTime[str] = "aie2_pipeline_probe",
              trace_config: CompileTime[TraceConfig | None] = None,
              single_shot: CompileTime[bool] = False):
    input_fifo = ObjectFifo(a_in, name="probe_in")
    output_fifo = ObjectFifo(b_out, name="probe_out")
    if pipeline_object:
        kernel = Kernel(kernel_symbol, pipeline_object, arg_types=[a_in, b_out],
                        stack_size_override=256)
    else:
        kernel = ExternalFunction("aie2_probe", source_file=str(HERE / "probe.cc"), arg_types=[a_in, b_out])

    def core(in_fifo, out_fifo, fn):
        a = in_fifo.acquire(1)
        b = out_fifo.acquire(1)
        fn(a, b)
        in_fifo.release(1)
        out_fifo.release(1)

    def sequence(a, b, in_fifo, out_fifo):
        if not pipeline_object:
            # Core_Processor_Bus_Control enables lda.tm and st.tm.
            npu_maskwrite32(column=0, row=2, address=0x32038, value=1, mask=1)
        in_fifo.fill(a)
        out_fifo.drain(b, wait=True)

    runtime = Runtime(sequence, [a_in, b_out, input_fifo.prod(), output_fifo.cons()])
    worker = Worker(core, [input_fifo.cons(), output_fifo.prod(), kernel], tile=Tile(0, 2),
                    while_true=not single_shot)
    program = Program(iron.get_current_device(), runtime, workers=[worker])
    if trace_config:
        program.enable_trace(trace_config.trace_size, workers=[worker], coretile_events=[
            CoreEventAIE2.INSTR_EVENT_0, CoreEventAIE2.INSTR_EVENT_1, CoreEventAIE2.DISABLED,
            CoreEventAIE2.INSTR_WARNING, CoreEventAIE2.INSTR_ERROR,
        ])
    return program.resolve_program()


@iron.jit
def run_cascade(a_in: In, b_out: Out, *, halves_object: CompileTime[str]):
    input_fifo = ObjectFifo(a_in, name="cascade_in")
    output_fifo = ObjectFifo(b_out, name="cascade_out")
    put = ExternalFunction("aie2_cascade_put", source_file=str(HERE / "cascade.cc"), arg_types=[a_in])
    get = ExternalFunction("aie2_cascade_get", source_file=str(HERE / "cascade.cc"), arg_types=[b_out])
    halves = Kernel("aie2_cascade_halves", halves_object, arg_types=[b_out], stack_size_override=0)
    first = Kernel("aie2_cascade_stream_first", halves_object, arg_types=[a_in], stack_size_override=0)
    pressure_put = Kernel("aie2_cascade_pressure_put", halves_object, arg_types=[a_in], stack_size_override=0)
    pressure_get = Kernel("aie2_cascade_pressure_get", halves_object, arg_types=[b_out], stack_size_override=0)
    receiver_tile = Tile(0, 2)
    lock = Lock(receiver_tile, lock_id=7, init=2)
    second_lock = Lock(receiver_tile, lock_id=8, init=2)

    def source(in_fifo, write_first, fn, check_pressure):
        input_data = in_fifo.acquire(1)
        write_first(input_data)
        fn(input_data)
        check_pressure(input_data)
        in_fifo.release(1)

    def sink(out_fifo, fn, read_halves, gate, alternate, check_pressure):
        gate.acquire_exact(2)
        gate.acquire(1)
        gate.acquire_exact(1)
        gate.release(1)
        gate.acquire_exact(2)
        alternate.acquire_exact(2)
        output = out_fifo.acquire(1)
        fn(output)
        read_halves(output)
        check_pressure(output)
        out_fifo.release(1)

    tx = Worker(source, [input_fifo.cons(), first, put, pressure_put], tile=Tile(0, 3))
    rx = Worker(sink, [output_fifo.prod(), get, halves, lock, second_lock, pressure_get], tile=receiver_tile)
    CascadeFlow(tx, rx)

    def sequence(a, b, in_fifo, out_fifo):
        npu_maskwrite32(column=0, row=2, address=0x32038, value=1, mask=1)
        in_fifo.fill(a)
        out_fifo.drain(b, wait=True)

    runtime = Runtime(sequence, [a_in, b_out, input_fifo.prod(), output_fifo.cons()])
    runtime.add_flow(Flow(Tile(0, 3), receiver_tile, src_port=WireBundle.Core, src_channel=0,
                          dst_port=WireBundle.Core, dst_channel=0))
    runtime.add_flow(Flow(receiver_tile, Tile(0, 3), src_port=WireBundle.Core, src_channel=0,
                          dst_port=WireBundle.Core, dst_channel=0))
    return Program(iron.get_current_device(), runtime, workers=[tx, rx]).resolve_program()


def fixture(case):
    rng = np.random.default_rng(case)
    words = rng.integers(-(2**31), 2**31, size=INPUT_WORDS, dtype=np.int32)
    data = words.view(np.uint8)
    labels = np.arange(128, dtype=np.uint8)
    if case:
        labels = np.asarray((labels.astype(np.uint16) * (2 * case + 1) + 17 * case) & 255, dtype=np.uint8)
    data[:128] = labels
    words[32:48] = [-14, -10, 130000, -134000, -131070, 131070, -2, 2,
                    -6, 6, -3, 3, -1, 1, -8, 8]
    words[48:52] = [words[32], -2**31, -2**31, 0]
    words[96:100] = [case & 1, (case >> 1) & 1, (case >> 2) & 1, (case >> 3) & 1]
    words[100] = case
    words.view(np.uint32)[101] = (0, 64, 0x80000000, 0xffffffc0, 0x10000)[case % 5]
    for first in (112, 128):
        if case < 16:
            floats = rng.integers(-8, 9, 32).astype(np.float32) * 0.5
            encoded = floats.view(np.uint32) >> 16
        else:
            sign = rng.integers(0, 2, 32, dtype=np.uint16) << 15
            exponent = rng.integers(110, 142, 32, dtype=np.uint16) << 7
            significand = rng.integers(0, 128, 32, dtype=np.uint16)
            encoded = sign | exponent | significand
        words[first:first + 16].view(np.uint16)[:] = encoded
    if case >= 32:
        edge_cases = (
            ((0x0001, 0x8001, 0x007f, 0x807f), (0x3f80, 0x4000, 0xbf80, 0x3f00)),
            ((0x0080, 0x8080, 0x00ff, 0x80ff), (0x3f00, 0x3f80, 0x4000, 0xbf00)),
            ((0x7f7f, 0xff7f, 0x7f00, 0xff00), (0x4000, 0x3f00, 0xc000, 0x0000)),
            ((0x7f80, 0xff80, 0x7fc1, 0x7fa1), (0x3f80, 0xbf80, 0x0000, 0x8000)),
            ((0x0000, 0x8000, 0x3f80, 0xbf80), (0x7f80, 0xff80, 0x7fc1, 0xffa1)),
            ((0x7f80, 0xff80, 0x7fc1, 0xffa1), (0x7f80, 0xff80, 0x7fa5, 0x3f80)),
            ((0x7fc1, 0xffc1, 0x7fa1, 0xffa1), (0x7fa2, 0xffa3, 0xff80, 0x7f80)),
            ((0x7f7f, 0x7f80, 0xff7f, 0xff80), (0x4000, 0xc000, 0xbf80, 0x3f80)),
        )
        a, b = edge_cases[case - 32]
        left = words[112:128].view(np.uint16).reshape(4, 8)
        right = words[128:144].view(np.uint16).reshape(8, 4)
        left.fill(0)
        right.fill(0)
        left[:, 0] = a
        right[0, :] = b
        if case == 39:
            left[:, 1] = np.asarray(a, dtype=np.uint16) ^ 0x8000
            right[1, :] = b
    return words


def checked_design(mode, obj, trace_config=None):
    """Compile the exact tensor specialization before the first JIT dispatch."""
    sizes = {"pipeline": (352, 1264), "cascade": (64, 384), "events": (8, 8)}
    inputs, outputs = sizes[mode]
    options = ({"halves_object": str(obj)} if mode == "cascade" else
               {"pipeline_object": str(obj)})
    if mode == "events":
        options.update(kernel_symbol="aie2_event_probe", trace_config=trace_config, single_shot=True)
    design = (run_cascade if mode == "cascade" else run_probe).specialize(
        a_in=np.ndarray[(inputs,), np.dtype[np.int32]],
        b_out=np.ndarray[(outputs,), np.dtype[np.int32]], **options)
    xclbin, _ = design.compile()
    elfs = sorted(xclbin.parent.glob("elfs_main_core_*/*.elf"))
    if len(elfs) != (2 if mode == "cascade" else 1):
        raise RuntimeError(f"missing linked core ELF for {mode} in {xclbin.parent}")
    objdump = Path(os.environ["PEANO_INSTALL_DIR"]) / "bin/llvm-objdump"
    for elf in elfs:
        linked = subprocess.check_output([objdump, "-dr", elf], text=True, timeout=30)
        verify_linked_abi(__file__, HERE / obj.with_suffix(".s").name, linked, case=mode)
    return design


def compile_assembly(mode, directory):
    name = "cascade_halves" if mode == "cascade" else mode
    obj = directory / f"{name}.o"
    clang = Path(os.environ["PEANO_INSTALL_DIR"]) / "bin/clang"
    subprocess.run([clang, "--target=aie2", "-c", HERE / f"{name}.s", "-o", obj], check=True)
    config = (TraceConfig(trace_size=4096, trace_file=str(directory / "events.txt"))
              if mode == "events" else None)
    return checked_design(mode, obj, config), config


def execute(case, mode="core", design=None):
    words = fixture(case)
    if mode == "cascade":
        words = words[32:96].copy()
        words[0] |= case & 1
        output_words = 384
    elif mode == "pipeline":
        first_words = words[:16]
        complex_rhs = words[80:96]
        words = np.zeros(352, dtype=np.int32)
        words[:16] = first_words
        words[0] = -1 if case & 1 else 3
        words[1] = 5
        words[2] = (case >> 1) & 1
        words[3:7] = [
            (0, 1, 2, 3, 4, 9, -1, -2, -3, -2147483648, 2147483647, -123, -1, 987, 5413, 11)[case],
            (1, 1, 1, 5, 3, 4, 3, -3, 0, 1, -1, 25, 3, 67, -321, 11)[case],
            (0, 0, 0, 0, 0, 1, 0, 0, 1, 0, -1, 43, 64, -1, 17, 0)[case],
            (0, 1, 2, 31, 32, 33, -1, -31, -32, -33, 63, 64, 65, -64, -65, 1024)[case],
        ]
        words[7] = (0, 1, 2, -1)[case % 4]
        words[8] = case * 4
        words[9:16] = np.asarray([0x80008180 + i * 0x01020102 + case for i in range(7)],
                                 dtype=np.uint32).view(np.int32)
        words[15] = (0, 1, 16, 17, 20, 30, 31, 32, 33, 47, 48, 63, 64, 65, -1, -2)[case]
        data = words.view(np.uint8)
        offset = 64
        for half, mask in enumerate((0x214803A082094153, 0x9061082410524C89)):
            data[offset:offset + 8] = np.frombuffer(mask.to_bytes(8, "little"), dtype=np.uint8)
            count = mask.bit_count()
            data[offset + 8:offset + 8 + count] = np.arange(count, dtype=np.uint8) + case + 1 + 40 * half
            offset += (8 + count + 3) & ~3
        words[31] = (0, 1, 2, 3, 7, 8, 15, 16, 17, 23, 24, 29, 30, 31, 35, 63)[case]
        words[32:48] = complex_rhs
        words.view(np.uint32)[48] = ((1 << case) << 16) | 0x39a | (((case >> 1) & 1) << 11)
        words[49] = 1 + case % 8
        words[50] = (case % 8) * 4
        sparse_offset = 352 + words[50]
        data[sparse_offset:sparse_offset + 56] = data[64:120]
        float_status_cases = (
            (0x3f80, 0x3f80, 0x3f800000), (0x0000, 0x3f80, 0x00000000),
            (0x0001, 0x0001, 0x00000001), (0x7f7f, 0x7f7f, 0x7f7fffff),
            (0x7f80, 0x3f80, 0x7f800000), (0x7f80, 0x0000, 0x7f800001),
            (0x7fc1, 0x3f80, 0x7fc10000), (0xbfa0, 0x3f80, 0x3f818000),
            (0xff80, 0x3f80, 0xff800000), (0x7fa1, 0x3f80, 0x7fa12345),
            (0x8000, 0xbf80, 0x80000000), (0x0080, 0x3e80, 0x007fffff),
            (0x4f00, 0x0000, 0x4f000000), (0xcf01, 0xbf80, 0xcf010000),
            (0x3f01, 0x3f02, 0x3f01ffff), (0x807f, 0x4000, 0x807fffff),
        )
        words.view(np.uint32)[52:55] = float_status_cases[case]
        words[55] = case + 1
        offset = 224 + words[50]
        for mask in (0xffffffff if case < 8 else 0, 0x21a0d014, 0):
            data[offset:offset + 4] = np.frombuffer(mask.to_bytes(4, "little"), dtype=np.uint8)
            count = mask.bit_count()
            data[offset + 4:offset + 4 + count] = np.arange(count, dtype=np.uint8) + 1 + case
            offset += (4 + count + 3) & ~3
        for block in range(4):
            offset = 444 + 36 * block
            data[offset:offset + 4] = 0xff
            data[offset + 4:offset + 36] = np.arange(32, dtype=np.uint8) + 1 + case + 40 * block
        bf16 = (0x0001, 0x7fc1, 0x7f80, 0x0000, 0x807f, 0x4f00, 0x3f00, 0xcf00)
        fp32 = (0x00000001, 0x7fc10000, 0x7f800000, 0x00000000,
                0x807fffff, 0x7f7fffff, 0x3f800000, 0xffa12345)
        words[160:176].view(np.uint16)[:] = np.repeat([bf16[(case + row) & 7] for row in range(4)], 8)
        words[176:192].view(np.uint32)[:] = np.repeat([fp32[(case + row) & 7] for row in range(4)], 4)
        for block in range(20):
            words[192 + 8 * block:200 + 8 * block:2] = 1
            words[193 + 8 * block:200 + 8 * block:2] = 17 + block
        output_words = 1264
    else:
        output_words = OUTPUT_WORDS
    input_buffer = iron.tensor(words, device="npu")
    output_buffer = iron.tensor(np.full(output_words, -1, dtype=np.int32), device="npu")
    (design or run_probe)(input_buffer, output_buffer)
    return words.tobytes(), np.asarray(output_buffer).copy().tobytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, help="path to aie2_probe_reference")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--mode", choices=("core", "pipeline", "cascade", "all"), default="all")
    parser.add_argument("--capture-shuffle", type=Path,
                        help="write byte selections from three independently labelled input sets")
    parser.add_argument("--capture-events", type=Path, help="verify and record all four EVENT selectors and DONE")
    parser.add_argument("--compile-only", action="store_true",
                        help="build and inspect the assembly images offline")
    args = parser.parse_args()
    if args.compile_only:
        from aie.iron.device import NPU1Col1
        modes = ("pipeline", "cascade", "events") if args.mode == "all" else (args.mode,)
        if args.mode == "core":
            parser.error("core uses only C++, select an assembly mode")
        with iron.set_current_device(NPU1Col1()), tempfile.TemporaryDirectory() as directory:
            for mode in modes:
                compile_assembly(mode, Path(directory))
                print(f"{mode}: linked ABI checks passed")
        return
    if args.model is None and args.capture_shuffle is None and args.capture_events is None:
        parser.error("supply --model, --capture-shuffle, or --capture-events")
    if not Path("/dev/accel/accel0").exists():
        parser.error("/dev/accel/accel0 is unavailable")
    if args.capture_shuffle:
        samples = []
        for case in (0, 1, 2):
            trial, actual = execute(case)
            samples.append(dict(labels=list(trial[:128]),
                                selector_high_bits=int.from_bytes(trial[404:408], "little"),
                                observed=[list(actual[i:i+64]) for i in range(0, 64 * 64, 64)]))
        args.capture_shuffle.write_text(json.dumps(samples) + "\n")
        print("Captured 64 shuffle modes across 3 independent inputs")
    if args.model or args.capture_events:
        results = []
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.bin"
            modes = ("core", "pipeline", "cascade") if args.mode == "all" else (args.mode,)
            if args.capture_events:
                events, config = compile_assembly("events", Path(directory))
                trace_input = iron.tensor(np.zeros(8, dtype=np.int32), device="npu")
                trace_output = iron.tensor(np.full(8, -1, dtype=np.int32), device="npu")
                events(trace_input, trace_output)
                if np.any(np.asarray(trace_output)):
                    raise ValueError("event trace probe did not write the expected output")
                mlir = Path(config.physical_mlir_path).read_text()
                events = parse_trace(config.read_trace(), mlir)
                expected = ["INSTR_WARNING", "INSTR_ERROR"] + ["INSTR_EVENT_0", "INSTR_EVENT_1"] * 48
                event_names = set(expected)
                observed = [event for event in events if event.get("ph") == "B" and
                            event.get("name") in event_names]
                names = [event["name"] for event in observed]
                if names != expected:
                    raise ValueError(f"unexpected instruction event sequence: {len(names)} events")
                if any(b["ts"] - a["ts"] != 9 for a, b in zip(observed, observed[1:])):
                    raise ValueError("event instructions spaced by eight NOPs must be nine cycles apart")
                disabled = [event for event in events if event.get("ph") == "B" and
                            event.get("name") == "DISABLED" and event["ts"] > observed[-1]["ts"]]
                if len(disabled) != 1:
                    raise ValueError(f"expected one core disable after its last event, got {len(disabled)}")
                args.capture_events.write_text(json.dumps(observed + disabled, indent=2) + "\n")
                print(f"Captured {len(observed)} instruction events and one core disable", flush=True)
            for mode in (modes if args.model else ()):
                design = compile_assembly(mode, Path(directory))[0] if mode != "core" else None
                for case in range(40 if mode == "core" else 16):
                    fixture_bytes, actual = execute(case, mode, design)
                    path.write_bytes(fixture_bytes)
                    command = [args.model.resolve(), path]
                    if mode != "core":
                        command.append(mode)
                    expected = subprocess.check_output(command)
                    if len(expected) != len(actual):
                        raise ValueError(f"{mode} case {case}: expected {len(expected)} bytes, got {len(actual)}")
                    mismatches = [i for i, (a, b) in enumerate(zip(expected, actual, strict=True)) if a != b]
                    samples = [dict(word=i, expected=expected[i*4:i*4+4].hex(),
                                    actual=actual[i*4:i*4+4].hex())
                               for i in sorted({offset // 4 for offset in mismatches})[:32]]
                    results.append(dict(mode=mode, case=case, bytes_compared=len(actual),
                                        byte_mismatches=len(mismatches), mismatch_samples=samples))
                    print(f"{mode} case {case}: {len(mismatches)} mismatches across {len(actual)} bytes", flush=True)
        if args.report:
            args.report.write_text(json.dumps(results, indent=2) + "\n")
        if any(r["byte_mismatches"] for r in results):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
