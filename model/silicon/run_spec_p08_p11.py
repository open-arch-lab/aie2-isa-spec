#!/usr/bin/env python3
"""Build and run the P-08--P-11 AIE2 silicon probes."""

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
DEVICE = Path("/dev/accel/accel0")
WORDS = 128
BUFFER = struct.Struct(f"<{WORDS}I")
READY = 0x13579BDF
END = 0xB10B0002
RETURNED = 0xB10B00C0
TARGET_COLUMN = 0
TARGET_ROW = 2
OBSERVER_ROW = 3
PACKET = re.compile(r"^\s*([0-9a-f]+): ((?:[0-9a-f]{2} )+)(.*?)\s*$")
FIELDS = ("case", "phase", "run_id", "status", "core_status_pre", "events_pre", "core_status_post",
          "events_post", "result_words", "test_words32_39", "test_words32_63", "test_words40_41",
          "end_marker", "return_marker", "p11b_flags_pre", "p11b_flags_post", "check")


@dataclass(frozen=True)
class Case:
    name: str
    kind: int
    conf: int = 0
    initial_flags: int = 0
    p08_variant: int = 0
    p08b_variant: int = 0
    p08b_bit: int = -1
    p08c: bool = False
    column: int = TARGET_COLUMN
    row: int = TARGET_ROW
    p09b_mode: tuple = ()
    p09b_form: int = 0
    p09b_conf_bit: int = -1
    p09b_fp: bool = False
    p11b_mode: int = -1
    p11b_condition: str = ""
    p11b_mask: int = 0
    p11b_initial: int = 0
    p11b_distance: int = 0
    p11b_dest: str = "bml0"


CASES = (
    Case("p08_scalar_baseline", 8, p08_variant=0),
    Case("p08_store_baseline", 8, p08_variant=3),
    Case("p08_load_baseline", 8, p08_variant=1),
    Case("p08_load_sbz", 8, p08_variant=1),
    Case("p08_vector_baseline", 8, p08_variant=2),
    Case("p08_vector_sbz", 8, p08_variant=2),
    Case("p08b_alu_nopx_baseline", 12, p08b_variant=1),
    Case("p08b_alu_nopx_sbz_b19", 12, p08b_variant=1, p08b_bit=26),
    Case("p08b_mv_vbcst64_baseline", 12, p08b_variant=2),
    Case("p08b_mv_vbcst64_sbz_b11", 12, p08b_variant=2, p08b_bit=16),
    Case("p08b_mv_vbcst64_sbz_b10", 12, p08b_variant=2, p08b_bit=15),
    Case("p08b_lda_padda3d_baseline", 12, p08b_variant=3),
    Case("p08b_lda_padda3d_sbz_b8", 12, p08b_variant=3, p08b_bit=14),
    Case("p08b_lda_padda3d_sbz_b4", 12, p08b_variant=3, p08b_bit=10),
    Case("p08b_ldb_paddb_baseline", 12, p08b_variant=4),
    Case("p08b_ldb_paddb_sbz_b4", 12, p08b_variant=4, p08b_bit=15),
    Case("p08b_ldb_paddb_sbz_b3", 12, p08b_variant=4, p08b_bit=14),
    Case("p08b_st_vfloor_baseline", 12, p08b_variant=5),
    Case("p08b_st_vfloor_sbz_b2", 12, p08b_variant=5, p08b_bit=8),
    Case("p08b_st_padds_baseline", 12, p08b_variant=6),
    Case("p08b_st_padds_sbz_b8", 12, p08b_variant=6, p08b_bit=14),
    Case("p08b_st_padds_sbz_b4", 12, p08b_variant=6, p08b_bit=10),
    Case("p08b_vec_vaddf_baseline", 12, p08b_variant=7),
    Case("p08b_vec_vaddf_sbz_b13", 12, p08b_variant=7, p08b_bit=19),
    Case("p08b_lng_nopxm_baseline", 12, p08b_variant=8),
    Case("p08b_lng_nopxm_sbz_b41", 12, p08b_variant=8, p08b_bit=47),
    Case("p08b_lda_padda3d_baseline_c", 12, p08b_variant=3, p08c=True),
    Case("p08b_lda_padda3d_sbz_b8_c", 12, p08b_variant=3, p08b_bit=14, p08c=True),
    Case("p08b_lda_padda3d_sbz_b4_c", 12, p08b_variant=3, p08b_bit=10, p08c=True),
    Case("p08b_st_vfloor_baseline_c", 12, p08b_variant=5, p08c=True),
    Case("p08b_st_vfloor_sbz_b2_c", 12, p08b_variant=5, p08b_bit=8, p08c=True),
    Case("p08b_vec_vaddf_baseline_c", 12, p08b_variant=7, p08c=True),
    Case("p08b_vec_vaddf_sbz_b13_c", 12, p08b_variant=7, p08b_bit=19, p08c=True),
    Case("p08b_alu_nopx_baseline_c", 12, p08b_variant=1, p08c=True),
    Case("p08b_alu_nopx_sbz_b19_c", 12, p08b_variant=1, p08b_bit=26, p08c=True),
    Case("p08b_lng_nopxm_baseline_c", 12, p08b_variant=8, p08c=True),
    Case("p08b_lng_nopxm_sbz_b41_c", 12, p08b_variant=8, p08b_bit=47, p08c=True),
    Case("p09_conf_baseline", 9, conf=8),
    Case("p09_conf_reserved", 9, conf=8 | (1 << 15)),
    Case("p09_conf_submask_hi", 9, conf=8 | (1 << 24)),
    Case("p09_conf_unlisted_amode", 9, conf=8 | (3 << 1)),
    Case("p09_conf_unlisted_variant", 9, conf=8 | (7 << 5)),
    Case("p10_c0_r2", 10, column=0, row=2),
    Case("p10_c1_r2", 10, column=1, row=2),
    Case("p10_c0_r3", 10, column=0, row=3),
    Case("p10_c1_r3", 10, column=1, row=3),
    Case("p11_zero", 11, initial_flags=0),
    Case("p11_nonzero", 11, initial_flags=0x1f),
)


def p09b_case(name, amode, bmode, variant, conf_bit=-1, fp=False, form=0):
    conf = (1 << 8) | (1 << 9) | (amode << 1) | (bmode << 3) | (variant << 5)
    if conf_bit >= 0:
        conf |= 1 << conf_bit
    return Case(name, 14 if fp else 13, conf=conf, p09b_mode=(amode, bmode, variant),
                p09b_form=form, p09b_conf_bit=conf_bit, p09b_fp=fp)


P09B_MODES = tuple(
    p09b_case(f"p09b_mode_a{amode}_b{bmode}_v{variant}", amode, bmode, variant)
    for amode in range(4)
    for bmode in range(4)
    for variant in range(8)
)
P09B_FLOAT_MODES = tuple(
    p09b_case(f"p09b_float_a2_b{bmode}_v{variant}", 2, bmode, variant, fp=True)
    for bmode in range(4)
    for variant in range(8)
)
P09B_SPARSE = (
    p09b_case("p09b_sparse_int_a0_b0_v1", 0, 0, 1, form=1),
    p09b_case("p09b_sparse_int_a0_b1_v5", 0, 1, 5, form=1),
    p09b_case("p09b_sparse_int_a1_b2_v2", 1, 2, 2, form=1),
    p09b_case("p09b_sparse_int_a1_b3_v5", 1, 3, 5, form=1),
    p09b_case("p09b_sparse_float_a2_b3_v2", 2, 3, 2, fp=True, form=2),
)
P09B_RESERVED = tuple(
    p09b_case(f"p09b_conf_b{bit}", 0, 1, 0, conf_bit=bit)
    for bit in (14, 15, 24, 25, 26, 27, 28, 29, 30, 31)
)


def p11b_case(name, mode, condition="", mask=0, initial=0, distance=0, dest="bml0"):
    return Case(name, 15 if mode in (0, 1) else 16, p11b_mode=mode,
                p11b_condition=condition, p11b_mask=mask, p11b_initial=initial,
                p11b_distance=distance, p11b_dest=dest)


P11B_FAULTS = tuple(
    p11b_case(f"p11b_{condition}_mask{mask:02x}", 0, condition, mask)
    for condition, masks in (("invalid", (0x1f, 0, 0x04, 0x01)),
                             ("overflow", (0x1f, 0, 0x02, 0x10, 0x04)),
                             ("tiny", (0x1f, 0, 0x01, 0x08)))
    for mask in masks
) + (p11b_case("p11b_normal_mask1f", 0, "normal", 0x1f),
     p11b_case("p11b_subnormal_input_mask1f", 0, "subnormal_input", 0x1f),
     p11b_case("p11b_exact_zero_mask1f", 0, "exact_zero", 0x1f))
P11B_CLEAR = tuple(
    p11b_case(f"p11b_vclr_bml0_mask{mask:02x}_init{initial:02x}",
              1, mask=mask, initial=initial)
    for mask in (0, 1, 2, 4, 8, 16, 31)
    for initial in (0, 0x1f, 0x0a)
) + (p11b_case("p11b_vclr_bmh0_mask1f_init00", 1, mask=31, initial=0, dest="bmh0"),)
P11B_OVERLAP = tuple(
    p11b_case(f"p11b_overlap_invalid_d{distance}", 2, "invalid", 31, distance=distance)
    for distance in range(1, 9)
)
P11B_CASES = P11B_FAULTS + P11B_CLEAR + P11B_OVERLAP
ALL_CASES = CASES + P09B_MODES + P09B_FLOAT_MODES + P09B_SPARSE + P09B_RESERVED + P11B_CASES


def p09b_input_words():
    patterns = (
        bytes((37 * index + 11) & 0xff for index in range(128)),
        bytes((53 * index + 7) & 0xff for index in range(64)),
        bytes((71 * index + 19) & 0xff for index in range(16)),
    )
    return [int.from_bytes(pattern[offset:offset + 4], "little")
            for pattern in patterns
            for offset in range(0, len(pattern), 4)]


def command(args, log, env, timeout=None):
    with log.open("wb") as output:
        return subprocess.run(args, cwd=log.parent, env=env, stdout=output,
                              stderr=subprocess.STDOUT, timeout=timeout).returncode


def emit_design(directory, case):
    import numpy as np
    from aie.dialects.aie import AIEDevice, ObjectFifoPort, buffer, core, device, external_func, lock, object_fifo, tile
    from aie.dialects.aiex import dma_wait, npu_dma_memcpy_nd, npu_maskwrite32, runtime_sequence
    from aie.extras.context import mlir_mod_ctx

    tensor = np.ndarray[(WORDS,), np.dtype[np.int32]]
    with mlir_mod_ctx() as context:
        @device(AIEDevice.npu1_2col)
        def design():
            shim = tile(case.column, 0)
            target = tile(case.column, case.row)
            observer = tile(case.column, case.row + 1)
            shared_initial = np.zeros(WORDS, dtype=np.int32)
            if case.p08c and case.p08b_variant == 5:
                shared_initial[48:56] = np.array(
                    [0xBFC04020, 0xC0304050, 0xC0604090, 0xC0883FA0,
                     0xC0B040D8, 0xC0D040B0, 0xC0F040E8, 0xC1044108], dtype=np.uint32
                ).view(np.int32)
            if case.kind in (13, 14):
                shared_initial[64:116] = np.array(p09b_input_words(), dtype=np.uint32).view(np.int32)
            if case.kind in (15, 16):
                operand = {"invalid": (0x7f80, 0x0000),
                           "overflow": (0x7f7f, 0x7f7f),
                           "tiny": (0x0080, 0x0080),
                           "subnormal_input": (0x0001, 0x0001),
                           "exact_zero": (0x0000, 0x3f80),
                           "normal": (0x3f80, 0x3f80)}.get(case.p11b_condition, (0x3f80, 0x3f80))
                word_x1 = (operand[0] << 16) | operand[0]
                word_x0 = (operand[1] << 16) | operand[1]
                shared_initial[64:80] = np.full(16, word_x1, dtype=np.uint32).view(np.int32)
                shared_initial[96:112] = np.full(16, word_x0, dtype=np.uint32).view(np.int32)
            shared = buffer(target, tensor, name="shared", initial_value=shared_initial)
            lock(target, lock_id=15, init=0, sym_name="observer_gate")
            start = object_fifo("start", shim, target, 1, tensor)
            output = object_fifo("output", observer, shim, 1, tensor)
            obj = str(directory / "probe.o")
            probe = external_func("spec_probe", inputs=[tensor], link_with=obj)
            observe = external_func("spec_observe", inputs=[tensor, tensor], link_with=obj)
            if case.p08c:
                mark_returned = external_func("spec_probe_returned", inputs=[tensor], link_with=obj)

            @core(target)
            def target_core():
                start.acquire(ObjectFifoPort.Consume, 1)
                probe(shared)
                if case.p08c:
                    mark_returned(shared)
                start.release(ObjectFifoPort.Consume, 1)

            @core(observer)
            def observer_core():
                result = output.acquire(ObjectFifoPort.Produce, 1)
                observe(shared, result)
                output.release(ObjectFifoPort.Produce, 1)

            @runtime_sequence(tensor, tensor)
            def sequence(host_input, host_output):
                for row in (case.row, case.row + 1):
                    npu_maskwrite32(column=case.column, row=row, address=0x32038, value=1, mask=1)
                npu_dma_memcpy_nd(metadata=output, bd_id=0, mem=host_output, sizes=[1, 1, 1, WORDS])
                npu_dma_memcpy_nd(metadata=start, bd_id=1, mem=host_input, sizes=[1, 1, 1, WORDS])
                dma_wait(output)
                # Reset the test core after the observer has read the result buffer.
                npu_maskwrite32(column=case.column, row=case.row, address=0x32000, value=2, mask=3)

        print(context.module)


def packets(disassembly):
    return [(int(m[1], 16), bytes.fromhex(m[2]), " ".join(m[3].split()))
            for line in disassembly.splitlines() if (m := PACKET.match(line))]


def patch_object(directory, case, peano):
    if case.kind == 12 and case.p08b_bit >= 0:
        dis = (directory / "probe.dis").read_text()
        wanted = {
            1: "nopx",
            2: "vbcst.64 x0, r17:r16",
            3: "padda.3d [p3], d0",
            4: "paddb [p3], m0",
            5: "vfloor.s32.bf16 x4, wl0, s0",
            6: "padds [p3], m0",
            7: "vadd.f bml0, bml1, bml2, r4",
            8: "nopxm",
        }[case.p08b_variant]
        matches = [(address, raw) for address, raw, text in packets(dis)
                   if text == wanted]
        if not matches:
            raise RuntimeError(f"cannot locate standalone {wanted} in object disassembly")
        # The assembler may put a same-text NOP packet in function alignment
        # padding after the probe. The first match is the probe's test body.
        address, raw = matches[0]
        if case.p08b_bit >= len(raw) * 8:
            raise RuntimeError(f"packet bit {case.p08b_bit} is outside {wanted}")
        object_path = directory / "probe.o"
        data = bytearray(object_path.read_bytes())
        if data[:6] != b"\x7fELF\x01\x01":
            raise RuntimeError("expected a little-endian ELF32 object")
        section_offset = struct.unpack_from("<I", data, 32)[0]
        section_entry_size, section_count, names_index = struct.unpack_from("<HHH", data, 46)
        sections = [struct.unpack_from("<IIIIIIIIII", data, section_offset + index * section_entry_size)
                    for index in range(section_count)]
        names_section = sections[names_index]
        names = data[names_section[4]:names_section[4] + names_section[5]]
        text_section = next(section for section in sections
                            if names[section[0]:].split(b"\0", 1)[0] == b".text")
        file_offset = text_section[4] + address
        value = int.from_bytes(data[file_offset:file_offset + len(raw)], "little")
        if value & (1 << case.p08b_bit):
            raise RuntimeError(f"target bit already set for {wanted}")
        data[file_offset:file_offset + len(raw)] = (value | (1 << case.p08b_bit)).to_bytes(len(raw), "little")
        object_path.write_bytes(data)
        command([peano / "llvm-objdump", "-dr", object_path], directory / "probe_patched.dis", os.environ,
                timeout=20)
        return address, len(raw)
    if not case.name.endswith("_sbz"):
        return
    dis = (directory / "probe.dis").read_text()
    wanted = {1: "lda.s8 r4, [p1, #0x0]", 2: "vadd.32 x2, x0, x1"}[case.p08_variant]
    matches = [(address, raw) for address, raw, text in packets(dis) if text == wanted]
    if len(matches) != 1 or len(matches[0][1]) != 4:
        raise RuntimeError(f"cannot locate standalone {wanted} in object disassembly")
    address, raw = matches[0]
    # The single-slot 32-bit packet prefix and suffix place lda/mv fields at
    # packet offsets slot_bit + 6 and slot_bit + 5, respectively.
    bits = {1: 14, 2: 20}[case.p08_variant]
    object_path = directory / "probe.o"
    data = bytearray(object_path.read_bytes())
    if data[:6] != b"\x7fELF\x01\x01":
        raise RuntimeError("expected a little-endian ELF32 object")
    section_offset = struct.unpack_from("<I", data, 32)[0]
    section_entry_size, section_count, names_index = struct.unpack_from("<HHH", data, 46)
    sections = [struct.unpack_from("<IIIIIIIIII", data, section_offset + index * section_entry_size)
                for index in range(section_count)]
    names_section = sections[names_index]
    names = data[names_section[4]:names_section[4] + names_section[5]]
    text_section = next(section for section in sections
                        if names[section[0]:].split(b"\0", 1)[0] == b".text")
    file_offset = text_section[4] + address
    value = int.from_bytes(data[file_offset:file_offset + 4], "little")
    if value & (1 << bits):
        raise RuntimeError(f"target bit already set for {wanted}")
    data[file_offset:file_offset + 4] = (value | (1 << bits)).to_bytes(4, "little")
    object_path.write_bytes(data)
    # Some invalid encodings make this LLVM objdump's instruction printer assert.
    # Keep its partial disassembly as evidence and let the linker test the image.
    command([peano / "llvm-objdump", "-dr", object_path], directory / "probe_patched.dis", os.environ,
            timeout=20)
    return address, len(raw)


def disassemble_around_reserved_packet(elf, log, patch, peano, env):
    # llvm-objdump can abort on deliberate invalid packets. Keep the crash
    # log, then decode both sides of just that packet in the linked image.
    offset, size = patch
    symbols = subprocess.check_output([peano / "llvm-nm", elf], env=env, text=True, timeout=20)
    entry = re.search(r"^([0-9a-f]+) T spec_probe$", symbols, re.M)
    if entry is None:
        raise RuntimeError("missing spec_probe symbol")
    start = int(entry[1], 16) + offset
    log.rename(log.with_suffix(".partial"))
    parts = []
    for option in (f"--stop-address={start}", f"--start-address={start + size}"):
        parts.append(subprocess.check_output([peano / "llvm-objdump", "-dr", option, elf],
                                             env=env, text=True, timeout=20))
    # --start-address repeats the containing function label. Keep its true entry.
    parts[1] = parts[1].split("<spec_probe>:", 1)[-1]
    log.write_text(f"\nReserved test packet at {start:#x} ({size} bytes) omitted\n".join(parts))


def build_case(directory, case, peano, env):
    directory.mkdir()
    template = (HERE / "spec_p08_p11.s").read_text()
    prefix = (f".set PROBE_KIND, {case.kind}\n"
              f".set P08_VARIANT, {case.p08_variant}\n"
              f".set P08B_VARIANT, {case.p08b_variant}\n"
              f".set P08C_VARIANT, {case.p08b_variant if case.p08c else 0}\n"
              f".set P09B_FORM, {case.p09b_form}\n")
    prefix += (f".set P11B_MODE, {case.p11b_mode}\n"
               f".set P11B_DISTANCE, {case.p11b_distance}\n"
               f".set P11B_DEST_BMH, {1 if case.p11b_dest == 'bmh0' else 0}\n")
    source = directory / "probe.s"
    source.write_text(prefix + template.replace("CONF_VALUE", str(case.conf))
                      .replace("INITIAL_FLAGS", str(case.initial_flags))
                      .replace("#P11B_MASK", f"#{case.p11b_mask}")
                      .replace("#P11B_INITIAL", f"#{case.p11b_initial}"))
    (directory / "input.bin").write_bytes(BUFFER.pack(*([0] * WORDS)))
    if command([peano / "clang", "--target=aie2", "-c", source, "-o", directory / "probe.o"],
               directory / "assembler.log", env, timeout=20):
        raise RuntimeError(f"assembly failed for {case.name}")
    if command([peano / "llvm-objdump", "-dr", directory / "probe.o"], directory / "probe.dis", env, timeout=20):
        raise RuntimeError("object disassembly failed")
    patch = patch_object(directory, case, peano)
    design = directory / "probe.mlir"
    if command([sys.executable, __file__, "--emit-design", directory, case.name], design, env, timeout=30):
        raise RuntimeError("MLIR generation failed")
    if command(["aiecc", "--get-xclbin", "--get-npu-insts", "--xclbin-name=probe.xclbin",
                "--npu-insts-name=insts.bin", "--get-input-with-addresses", design],
               directory / "compile.log", env, timeout=120):
        raise RuntimeError("image compilation failed")
    for row in (case.row, case.row + 1):
        elf, = (directory / "probe.mlir.prj").glob(f"elfs_main_core_{case.column}_{row}/*.elf")
        status = command([peano / "llvm-objdump", "-dr", elf], directory / f"linked_{row}.dis", env,
                         timeout=20)
        log = directory / f"linked_{row}.dis"
        if status:
            if not patch:
                raise RuntimeError("linked disassembly failed")
            disassemble_around_reserved_packet(elf, log, patch, peano, env)
        verify_linked_abi(__file__, source, log.read_text())
    physical = (directory / "input_with_addresses.mlir").read_text()
    exits = [line for line in physical.splitlines() if "aie.masterset" in line]
    if not exits or any("keep_pkt_header = true" not in line for line in exits):
        raise RuntimeError("missing keep_pkt_header = true")


def check_device():
    if not DEVICE.is_char_device():
        raise RuntimeError(f"NPU device unavailable: {DEVICE}")
    status = subprocess.run(["fuser", "-v", str(DEVICE)], capture_output=True, text=True, timeout=5)
    if status.returncode != 1 or status.stdout.strip() or status.stderr.strip():
        raise RuntimeError(f"NPU occupancy check failed: {status.stdout} {status.stderr}")


def dispatch_image(directory, output):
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

    inst = make_bo(1, (directory / "insts.bin").read_bytes(), pyxrt.bo.cacheable)
    inp = make_bo(3, (directory / "input.bin").read_bytes(), pyxrt.bo.host_only)
    out = make_bo(4, b"\xff" * BUFFER.size, pyxrt.bo.host_only)
    run = pyxrt.run(kernel)
    for index, arg in enumerate((3, inst, len((directory / "insts.bin").read_bytes()), inp, out)):
        run.set_arg(index, arg)
    run.start()
    state = run.wait(2000)
    print(f"XRT state {state}", flush=True)
    if state != pyxrt.ert_cmd_state.ERT_CMD_STATE_COMPLETED:
        raise RuntimeError(f"XRT dispatch did not complete: {state}")
    out.sync(pyxrt.xclBOSyncDirection.XCL_BO_SYNC_BO_FROM_DEVICE, BUFFER.size, 0)
    output.write_bytes(memoryview(out.map())[:BUFFER.size])


def decode(case, words):
    if words[0] != READY:
        raise RuntimeError("observer did not read the target buffer")
    marker = words[21]
    if case.kind in (15, 16) and marker != END:
        raise RuntimeError("P-11b target completion marker is missing")
    check = "post snapshot present" if marker == END else "target did not reach post snapshot"
    return_marker = words[31] if case.p08c else 0
    if case.p08c and return_marker != RETURNED:
        check = "returned marker missing" if marker == END else "target did not reach post snapshot"
    elif case.p08c:
        check = "probe returned"
    return {"core_status_pre": f"{words[1]:08x}",
            "events_pre": " ".join(f"{word:08x}" for word in words[2:6]),
            "core_status_post": f"{words[16]:08x}" if marker == END else "",
            "events_post": " ".join(f"{word:08x}" for word in words[17:21]) if marker == END else "",
            "result_words": " ".join(f"{word:08x}" for word in words[8:16]),
            "test_words32_39": " ".join(f"{word:08x}" for word in words[22:30]) if case.kind == 12 else "",
            "test_words32_63": " ".join(f"{word:08x}" for word in words[32:64]) if case.kind in (13, 14) else "",
            "test_words40_41": " ".join(f"{word:08x}" for word in words[30:32]) if case.p08c else "",
            "end_marker": f"{marker:08x}",
            "return_marker": f"{return_marker:08x}" if case.p08c else "",
            "p11b_flags_pre": f"0x{words[8]:08x}" if case.kind in (15, 16) else "",
            "p11b_flags_post": f"0x{words[9]:08x}" if case.kind in (15, 16) else "",
            "check": check}


def run_case(directory, case, repeat, env):
    check_device()
    output = directory / f"output_{repeat}.bin"
    log = directory / f"run_{repeat}.log"
    if command([sys.executable, __file__, "--dispatch-image", directory, output], log, env, timeout=60):
        raise RuntimeError(f"dispatch failed for {case.name}, see {log}")
    return decode(case, BUFFER.unpack(output.read_bytes()))


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--compile-only", action="store_true")
    mode.add_argument("--run-built", type=Path)
    parser.add_argument("--case", default="*")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--phase", choices=("trial", "measurement"), default="measurement")
    args = parser.parse_args()
    selected = [case for case in ALL_CASES if fnmatchcase(case.name, args.case)]
    if not selected or args.repeat < 1:
        parser.error("select cases and a positive repeat count")
    if args.run_built is None and not os.environ.get("PEANO_INSTALL_DIR"):
        parser.error("source env.sh first")
    work = args.run_built or Path(tempfile.mkdtemp(prefix="aie2-spec-p08-p11-", dir="/tmp"))
    (work / "tmp").mkdir(exist_ok=True)
    env = dict(os.environ, NPU2="0", PYTHONDONTWRITEBYTECODE="1",
               NPU_CACHE_HOME=str(work / "cache"), TMPDIR=str(work / "tmp"))
    peano = Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin" if args.run_built is None else None
    if args.run_built is None:
        for case in selected:
            build_case(work / case.name, case, peano, env)
            print(f"{case.name}: compiled", flush=True)
    else:
        for case in selected:
            directory = work / case.name
            for row in (case.row, case.row + 1):
                verify_linked_abi(__file__, directory / "probe.s", (directory / f"linked_{row}.dis").read_text())
    if args.compile_only:
        return 0
    csv_path = args.csv or work / "results.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    file_mode = "a" if args.csv and csv_path.exists() else "w"
    with csv_path.open(file_mode, newline="") as output:
        writer = csv.DictWriter(output, FIELDS, lineterminator="\n")
        if output.tell() == 0:
            writer.writeheader()
        for case in selected:
            directory = work / case.name
            for repeat in range(1, args.repeat + 1):
                row = {"case": case.name, "phase": args.phase, "run_id": repeat, "status": "OK"}
                try:
                    row.update(run_case(directory, case, repeat, env))
                except Exception as exc:
                    row.update(status="ERROR", check=str(exc))
                    writer.writerow(row)
                    output.flush()
                    raise
                writer.writerow(row)
                output.flush()
                print(f"{case.name} #{repeat}: {row['check']}", flush=True)
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--emit-design"]:
        name = sys.argv[3]
        case = next(case for case in ALL_CASES if case.name == name)
        emit_design(Path(sys.argv[2]), case)
    elif sys.argv[1:2] == ["--dispatch-image"]:
        dispatch_image(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise SystemExit(main())
