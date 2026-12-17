#!/usr/bin/env python3
"""Build and run bounded-observer probes for AIE2 control-flow behavior."""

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

os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
sys.dont_write_bytecode = True
from run_pipeline_hazards import BUFFER_LAYOUT, DEVICE, WORDS, command


HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "control_flow.s"
INITIAL = 0x5EADBEEF
READY = 0x13579BDF
P03B_LOOP_TARGET_OFFSET = 0x120
FIELDS = (
    "probe", "case", "parameter", "run_id", "status", "observer_ready",
    "counter", "last_lc", "marker1", "marker2", "marker3", "marker4", "terminal", "lc_to_ls_bytes",
    "setup_to_le_bytes", "lc_to_le_bytes", "ls_set_address", "le_set_address",
    "ls_address", "le_address", "ls_mod16",
    "le_mod16", "branch_target_mod16",
    "return_target_mod16", "jump_address", "target_address", "target_offset",
    "trap_address", "return_address", "lc_set_address", "interpretation",
    "reset_after_readback",
)


@dataclass(frozen=True)
class Case:
    name: str
    probe: str
    parameter: int
    lc_value: int = 0
    le_mod16: int = 0
    mode: str = ""
    preset_value: int = 0


def cases():
    result = []
    for style in ("movx", "addnc"):
        for gap_bytes in (0, 16, 32, 64):
            result.append(Case(f"p02_{style}_gap{gap_bytes}", "P-02", gap_bytes))
    result.append(Case("p02_unaligned_ls_movx", "P-02", 18))
    result.extend(Case(f"p02b_lc0_d{distance}", "P-02b", distance, 0)
                  for distance in (16, 32, 48, 64, 80, 112))
    result.extend(Case(f"p02b_lc3_d{distance}", "P-02b", distance, 3)
                  for distance in (16, 32, 48, 64, 80, 112))
    result.extend((Case("p02b_lc3_le12", "P-02b", 124, 3, 12),
                   Case("p02b_lc3_le2", "P-02b", 114, 3, 2),
                   Case("p02b_lc3_le8", "P-02b", 120, 3, 8),
                   Case("p02b_lc3_le0", "P-02b", 112, 3, 0),
                   Case("p02b_lc0_le2", "P-02b", 114, 0, 2)))
    result.extend(Case(f"p03b_fine_d{distance}", "P-03b", distance, 3,
                       mode="fine2") for distance in range(64, 82, 2))
    result.extend(Case(f"p03b_pkt16_d{distance}", "P-03b", distance, 3,
                       mode="fine16") for distance in (48, 64, 80))
    result.extend(Case(f"p03b_v1_pre{preset}_d{distance}", "P-03b", distance, 3,
                       mode="v1", preset_value=preset)
                  for preset in (1, 7) for distance in (32, 48, 64, 80))
    result.extend(Case(f"p03b_v2_d{distance}", "P-03b", distance, 3,
                       mode="v2") for distance in (32, 48, 64, 80))
    result.extend(Case(f"p03b_lc{count}_d112", "P-03b", 112, count,
                       mode="count") for count in (1, 2, 4, 7, 100))
    for distance in range(112, 15, -16):
        result.append(Case(f"p03_distance{distance}", "P-03", distance))
    result.extend((
        Case("p05_j_target", "P-05", 0),
        Case("p05_jl_ret_target", "P-05", 0),
        Case("p05_ls_target", "P-05", 0),
    ))
    result.extend(Case(f"p05b_j_off{offset}", "P-05b", offset, mode="j_direct")
                  for offset in (4, 8, 14))
    result.append(Case("p05b_j_off12_cross", "P-05b", 12,
                       mode="j_direct_cross"))
    result.extend(Case(f"p05b_jl_off{offset}", "P-05b", offset,
                       mode="jl_direct") for offset in (4, 8, 14))
    result.extend(Case(f"p05b_jp_off{offset}", "P-05b", offset,
                       mode="j_indirect") for offset in (0, 2, 8, 14))
    result.extend(Case(f"p05b_jlp_off{offset}", "P-05b", offset,
                       mode="jl_indirect") for offset in (2, 14))
    result.extend(Case(f"p05b_ls_off{offset}", "P-05b", offset, 3,
                       mode="loop") for offset in (2, 4, 8, 14))
    return tuple(result)


CASES = cases()


def target_body(case, *, p02_gap=0, p03_padding=0, branch_padding=0,
                call_padding=0, pre_call_padding=0, ls_padding=0,
                p02b_setup_padding=0, p02b_loop_padding=0,
                p03b_setup_padding=0, p03b_tail_padding=0,
                p05b_pre_padding=0, p05b_block_padding=0,
                p05b_return_padding=0, p05b_loop_padding=0):
    if case.probe == "P-03b":
        body = (
            "    add r6, r6, #1; st r6, [p0, #4]; vbcst.32 x0, r6\n"
            "    mov r7, lc\n"
            "    gap 1\n"
            "    st r7, [p0, #8]\n"
            "    gap 16\n"
        )
        if case.mode in {"fine2", "count"}:
            return (
                "    mov r6, #1\n"
                "    .p2align 4\n"
                "p03b_region_start:\n"
                f"    gap {p03b_setup_padding}\n"
                "p03b_config_start:\n"
                "p03b_ls_set:\n"
                "    movxm ls, #p03b_loop_start\n"
                "p03b_le_set:\n"
                "    movxm le, #p03b_loop_end\n"
                "p03b_lc_set:\n"
                f"    movx lc, #{case.lc_value}\n"
                "p03b_config_end:\n"
                f"    gap {p03b_tail_padding}\n"
                "p03b_loop_start:\n"
                "p03b_loop_end:\n"
                + body
            )
        if case.mode == "fine16":
            packet_count = case.parameter // 16 - 1
            return (
                "    mov r6, #1\n"
                "    .p2align 4\n"
                "p03b_region_start:\n"
                f"    gap {p03b_setup_padding}\n"
                "p03b_config_start:\n"
                "p03b_ls_set:\n"
                "    movxm ls, #p03b_loop_start\n"
                "p03b_le_set:\n"
                "    movxm le, #p03b_loop_end\n"
                "p03b_lc_set:\n"
                f"    movx lc, #{case.lc_value}\n"
                "p03b_config_end:\n"
                "p03b_pad16_start:\n"
                f"    .rept {packet_count}\n"
                "        nopa; nops; nopm; nopv; nopb\n"
                "    .endr\n"
                "p03b_pad16_end:\n"
                f"    gap {p03b_tail_padding}\n"
                "p03b_loop_start:\n"
                "p03b_loop_end:\n"
                + body
            )
        if case.mode == "v1":
            return (
                "    mov r6, #1\n"
                "p03b_ls_set:\n"
                "    movxm ls, #p03b_loop_start\n"
                "p03b_le_set:\n"
                "    movxm le, #p03b_loop_end\n"
                "p03b_lc_preset:\n"
                f"    movx lc, #{case.preset_value}\n"
                "    .p2align 4\n"
                "p03b_region_start:\n"
                f"    gap {p03b_setup_padding}\n"
                "p03b_config_start:\n"
                "p03b_lc_set:\n"
                "    movx lc, #3\n"
                "p03b_config_end:\n"
                f"    gap {p03b_tail_padding}\n"
                "p03b_loop_start:\n"
                "p03b_loop_end:\n"
                + body
            )
        if case.mode == "v2":
            return (
                "    mov r6, #1\n"
                "p03b_lc_set:\n"
                "    movx lc, #3\n"
                "    .p2align 4\n"
                "p03b_region_start:\n"
                f"    gap {p03b_setup_padding}\n"
                "p03b_config_start:\n"
                "p03b_ls_set:\n"
                "    movxm ls, #p03b_loop_start\n"
                "p03b_le_set:\n"
                "    movxm le, #p03b_loop_end\n"
                "p03b_config_end:\n"
                f"    gap {p03b_tail_padding}\n"
                "p03b_loop_start:\n"
                "p03b_loop_end:\n"
                + body
            )
    if case.probe == "P-02b":
        end_alias = case.le_mod16 == 0 and case.name.endswith(tuple(
            f"d{distance}" for distance in (16, 32, 48, 64, 80, 112)))
        loop_end = ("p02b_loop_end:\n" if end_alias else
                    f"    gap {p02b_loop_padding}\np02b_loop_end:\n")
        return (
            "    mov r6, #1\n"
            "    movxm ls, #p02b_loop_start\n"
            "    movxm le, #p02b_loop_end\n"
            "    .p2align 4\n"
            "p02b_lc_set:\n"
            f"    movx lc, #{case.lc_value}\n"
            f"    gap {p02b_setup_padding}\n"
            "    .p2align 4\n"
            "p02b_loop_start:\n"
            f"{loop_end}"
            "    add r6, r6, #1; st r6, [p0, #4]; vbcst.32 x0, r6\n"
            "    mov r7, lc\n"
            "    gap 1\n"
            "    st r7, [p0, #8]\n"
            "    gap 16\n"
        )
    if case.name.startswith("p02_"):
        set_lc = "movx lc, #0" if "movx" in case.name else "add.nc lc, r5, #0"
        init = "mov r5, #0\n    gap 8\n" if "addnc" in case.name else ""
        unaligned_ls = "    nop\n    " if case.name == "p02_unaligned_ls_movx" else ""
        return (
            "    mov r6, #0\n"
            "    movxm ls, #p02_loop_start\n"
            "    movxm le, #p02_loop_end\n"
            f"    {init}    .p2align 4\n"
            f"p02_lc_set:\n    {set_lc}\n"
            f"    gap {p02_gap // 2}\n"
            "    .p2align 4\n"
            f"{unaligned_ls}"
            "p02_loop_start:\n"
            "    gap 55\n"
            "    add r6, r6, #1\n"
            "    gap 1\n"
            "    st r6, [p0, #4]\n"
            "    mov r7, lc\n"
            "    .p2align 4\n"
            "p02_loop_end:\n"
            "    st r7, [p0, #8]\n"
            "    gap 16\n"
        )
    if case.name.startswith("p03_"):
        return (
            "    mov r6, #1\n"
            "    movxm ls, #p03_loop_start\n"
            "    movxm le, #p03_loop_end\n"
            "    .p2align 4\n"
            "p03_lc_set:\n"
            "    movx lc, #3\n"
            "    .p2align 4\n"
            "p03_loop_start:\n"
            f"    gap {p03_padding}\n"
            "    .p2align 4\n"
            "p03_loop_end:\n"
            "    add r6, r6, #1; st r6, [p0, #4]\n"
            "    mov r7, lc\n"
            "    gap 1\n"
            "    st r7, [p0, #8]\n"
            "    gap 16\n"
        )
    if case.name == "p05_j_target":
        return (
            "    mov r6, #0x21\n"
            "    gap 2\n"
            "    gap BRANCH_PRE_PADDING\n"
            "    j #p05_branch_target\n"
            "    gap 5\n"
            "    movxm r7, #0x11110001\n"
            "    gap 8\n"
            "    st r7, [p0, #16]\n"
            "    j #p05_branch_done\n"
            "    gap 5\n"
            "    gap BRANCH_TARGET_PADDING\n"
            "p05_branch_target:\n"
            "    movxm r7, #0x22220002\n"
            "    gap 8\n"
            "    st r7, [p0, #20]\n"
            "p05_branch_done:\n"
        ).replace("BRANCH_PRE_PADDING", str(branch_padding)).replace(
            "BRANCH_TARGET_PADDING", str(call_padding))
    if case.name == "p05_jl_ret_target":
        return (
            "    mov r6, #0x31\n"
            "    gap 2\n"
            "    gap PRE_CALL_PADDING\n"
            "    jl #p05_call_target\n"
            "    gap 5\n"
            "p05_after_call:\n"
            "    movxm r7, #0x33330003\n"
            "    gap 8\n"
            "    st r7, [p0, #24]\n"
            "    j #p05_call_done\n"
            "    gap 5\n"
            "    gap CALL_TARGET_PADDING\n"
            "p05_call_target:\n"
            "    movxm r7, #0x44440004\n"
            "    gap 8\n"
            "    st r7, [p0, #20]\n"
            "    ret lr\n"
            "    gap 5\n"
            "p05_call_done:\n"
        ).replace("PRE_CALL_PADDING", str(pre_call_padding)).replace(
            "CALL_TARGET_PADDING", str(call_padding))
    if case.name == "p05_ls_target":
        return (
            "    mov r6, #0\n"
            "    movxm ls, #p05_loop_start\n"
            "    movxm le, #p05_loop_end\n"
            "p05_lc_set:\n"
            "    movx lc, #3\n"
            f"    gap {ls_padding}\n"
            "p05_loop_start:\n"
            "    gap 54\n"
            "    add r6, r6, #1\n"
            "    gap 1\n"
            "    st r6, [p0, #4]\n"
            "    mov r7, lc\n"
            "    .p2align 4\n"
            "p05_loop_end:\n"
            "    st r7, [p0, #8]\n"
            "    gap 16\n"
        )
    if case.probe == "P-05b":
        if case.mode in {"j_direct", "j_direct_cross", "j_indirect"}:
            indirect = case.mode == "j_indirect"
            target = "p05b_target"
            branch = "j p5" if indirect else f"j #{target}"
            pointer_setup = (
                "p05b_pointer_set:\n"
                "    movxm p5, #p05b_target\n"
                "    gap 16\n" if indirect else ""
            )
            trap = ""
            if case.parameter >= 4:
                trap = (
                    "p05b_trap:\n"
                    "    st r6, [p0, #28]\n"
                    f"    gap {p05b_block_padding}\n"
                )
            else:
                trap = f"    gap {p05b_block_padding}\n"
            return (
                "    mov r6, #0x21\n"
                + pointer_setup
                + f"    gap {p05b_pre_padding}\n"
                + f"p05b_branch:\n    {branch}\n"
                + "p05b_delay_slots_start:\n"
                + "    gap 5\n"
                + "p05b_fallthrough_marker:\n"
                + "    movxm r7, #0x11110001\n"
                + "    gap 8\n"
                + "    st r7, [p0, #16]\n"
                + "p05b_skip_branch:\n"
                + "    j #p05b_done\n"
                + "p05b_skip_delay_slots_start:\n"
                + "    gap 5\n"
                + "p05b_skip_delay_slots_end:\n"
                + "    .p2align 4\n"
                + "p05b_block_start:\n"
                + trap
                + "p05b_target:\n"
                + "    movxm r7, #0x22220002\n"
                + "p05b_target_after_mov:\n"
                + "    gap 8\n"
                + "    st r7, [p0, #20]\n"
                + "p05b_done:\n"
            )
        if case.mode in {"jl_direct", "jl_indirect"}:
            indirect = case.mode == "jl_indirect"
            branch = "jl p5" if indirect else "jl #p05b_target"
            if case.parameter >= 4:
                trap = (
                    "p05b_trap:\n"
                    "    st r6, [p0, #28]\n"
                    f"    gap {p05b_block_padding}\n"
                )
            else:
                trap = f"    gap {p05b_block_padding}\n"
            pointer_setup = (
                "p05b_pointer_set:\n"
                "    movxm p5, #p05b_target\n"
                "    gap 16\n" if indirect else ""
            )
            return (
                "    mov r6, #0x31\n"
                + pointer_setup
                + f"    gap {p05b_pre_padding}\n"
                + f"p05b_branch:\n    {branch}\n"
                + "p05b_delay_slots_start:\n"
                + "    gap 5\n"
                + "p05b_return_point:\n"
                + "    movxm r7, #0x11110001\n"
                + "    gap 8\n"
                + "    st r7, [p0, #16]\n"
                + "    movxm r7, #0x33330003\n"
                + "    gap 8\n"
                + "    st r7, [p0, #24]\n"
                + "p05b_skip_branch:\n"
                + "    j #p05b_done\n"
                + "p05b_skip_delay_slots_start:\n"
                + "    gap 5\n"
                + "p05b_skip_delay_slots_end:\n"
                + "    .p2align 4\n"
                + "p05b_block_start:\n"
                + trap
                + "p05b_target:\n"
                + "    movxm r7, #0x44440004\n"
                + "    gap 8\n"
                + "    st r7, [p0, #20]\n"
                + "    ret lr\n"
                + "p05b_ret_delay_slots_start:\n"
                + "    gap 5\n"
                + "p05b_ret_delay_slots_end:\n"
                + "p05b_done:\n"
            )
        if case.mode == "loop":
            trap = ""
            if case.parameter >= 4:
                trap = (
                    "p05b_trap:\n"
                    "    st r6, [p0, #28]\n"
                    f"    gap {p05b_block_padding}\n"
                )
            else:
                trap = f"    gap {p05b_block_padding}\n"
            return (
                "    mov r6, #1\n"
                "p05b_ls_set:\n"
                "    movxm ls, #p05b_loop_start\n"
                "p05b_le_set:\n"
                "    movxm le, #p05b_loop_end\n"
                "p05b_lc_set:\n"
                "    movx lc, #3\n"
                f"    gap {p05b_loop_padding}\n"
                + "    .p2align 4\n"
                + "p05b_block_start:\n"
                + trap
                + "p05b_loop_start:\n"
                + "    gap 54\n"
                + "    add r6, r6, #1\n"
                + "    gap 1\n"
                + "    st r6, [p0, #4]\n"
                + "    mov r7, lc\n"
                + "    .p2align 4\n"
                + "p05b_loop_end:\n"
                + "    st r7, [p0, #8]\n"
                + "p05b_done:\n"
            )
    raise ValueError(case.name)


def render_source(case, **padding):
    body = target_body(case, **padding)
    template = TEMPLATE.read_text()
    return template.replace("TARGET_BODY", body)


def symbols(nm, binary, directory, env):
    log = directory / "symbols.log"
    if command([nm, "-n", binary], log, env, timeout=20):
        raise RuntimeError(f"symbol inspection failed; see {log}")
    result = {}
    for line in log.read_text().splitlines():
        match = re.match(r"^([0-9a-fA-F]+)\s+\w\s+(\S+)$", line.strip())
        if match:
            result[match[2]] = int(match[1], 16)
    return result


def assemble(directory, source_text, peano, env):
    directory.mkdir(parents=True, exist_ok=True)
    source = directory / "control_flow_probe.s"
    source.write_text(source_text)
    log = directory / "assembler.log"
    if command([peano / "clang", "--target=aie2", "-c", source,
                "-o", directory / "probe.o"], log, env, timeout=20):
        raise RuntimeError(f"assembly failed; see {log}")
    return directory / "probe.o"


def tune_assembly(case, directory, peano, env):
    nm = peano / "llvm-nm"
    padding = {}
    if case.probe == "P-03b":
        assemble(directory, render_source(case), peano, env)
        table = symbols(nm, directory / "probe.o", directory, env)
        selected = "p03b_le_set" if case.mode == "v2" else "p03b_lc_set"
        region_bytes = P03B_LOOP_TARGET_OFFSET - table["p03b_region_start"]
        selected_offset = table[selected] - table["p03b_region_start"]
        config_bytes = table["p03b_config_end"] - table["p03b_config_start"]
        fill_bytes = case.parameter - 16 if case.mode == "fine16" else 0
        before_bytes = region_bytes - selected_offset - case.parameter
        tail_bytes = region_bytes - before_bytes - config_bytes - fill_bytes
        if min(before_bytes, tail_bytes) < 0 or before_bytes % 2 or tail_bytes % 2:
            raise RuntimeError(f"cannot place {case.name} in the fixed P-03b setup region")
        padding.update(p03b_setup_padding=before_bytes // 2,
                       p03b_tail_padding=tail_bytes // 2)
    elif case.name.startswith("p03_"):
        wanted = case.parameter
        base_obj = assemble(directory, render_source(case, p03_padding=0), peano, env)
        base = symbols(nm, base_obj, directory, env)
        initial_delta = base["p03_loop_end"] - base["p03_lc_set"]
        extra = wanted - initial_delta
        if extra < 0 or extra % 2:
            raise RuntimeError(f"cannot encode {wanted}-byte setup distance from a {initial_delta}-byte base")
        padding["p03_padding"] = extra // 2
    elif case.probe == "P-05b":
        offset = case.parameter
        block_padding = (offset - 4) // 2 if offset >= 4 else offset // 2
        padding.update(p05b_block_padding=block_padding)
        if case.mode in {"jl_direct", "jl_indirect"}:
            desired_return_offset = offset if case.mode == "jl_direct" else 8
            match = None
            for pre_padding in range(32):
                obj = assemble(directory, render_source(
                    case, p05b_pre_padding=pre_padding,
                    p05b_block_padding=block_padding), peano, env)
                table = symbols(nm, obj, directory, env)
                if table["p05b_return_point"] % 16 == desired_return_offset:
                    match = pre_padding
                    break
            if match is None:
                raise RuntimeError(
                    f"could not place P-05b return point at {desired_return_offset} mod 16")
            padding["p05b_pre_padding"] = match
        elif case.mode == "loop":
            match = None
            for loop_padding in range(128):
                obj = assemble(directory, render_source(
                    case, p05b_block_padding=block_padding,
                    p05b_loop_padding=loop_padding), peano, env)
                table = symbols(nm, obj, directory, env)
                if table["p05b_loop_end"] - table["p05b_lc_set"] >= 112:
                    match = loop_padding
                    break
            if match is None:
                raise RuntimeError("could not place P-05b loop setup at least 112 bytes from LE")
            padding["p05b_loop_padding"] = match
    elif case.name == "p05_j_target":
        match = None
        for gap_count in range(8):
            obj = assemble(directory, render_source(case, branch_padding=gap_count), peano, env)
            table = symbols(nm, obj, directory, env)
            if table["p05_branch_target"] % 16 == 2:
                match = gap_count
                break
        if match is None:
            raise RuntimeError("could not place the direct branch target at a 2-byte offset")
        padding.update(branch_padding=0, call_padding=match)
    elif case.name == "p05_jl_ret_target":
        match = None
        for pre_call in range(8):
            for target_pad in range(8):
                obj = assemble(directory, render_source(
                    case, pre_call_padding=pre_call, call_padding=target_pad), peano, env)
                table = symbols(nm, obj, directory, env)
                if (table["p05_after_call"] % 16 == 2 and
                        table["p05_call_target"] % 16 == 2):
                    match = (pre_call, target_pad)
                    break
            if match is not None:
                break
        if match is None:
            raise RuntimeError("could not align both call and return targets to 2-byte offsets")
        padding.update(pre_call_padding=match[0], call_padding=match[1])
    elif case.name == "p05_ls_target":
        match = None
        for gap_count in range(8):
            obj = assemble(directory, render_source(case, ls_padding=gap_count), peano, env)
            table = symbols(nm, obj, directory, env)
            if table["p05_loop_start"] % 16 == 2:
                match = gap_count
                break
        if match is None:
            raise RuntimeError("could not place the loop start at a 2-byte offset")
        padding["ls_padding"] = match
    elif case.probe == "P-02b":
        match = None
        for setup_padding in range(80):
            for loop_padding in range(9):
                obj = assemble(directory, render_source(
                    case, p02b_setup_padding=setup_padding,
                    p02b_loop_padding=loop_padding), peano, env)
                table = symbols(nm, obj, directory, env)
                if (table["p02b_loop_start"] % 16 == 0 and
                        table["p02b_loop_end"] - table["p02b_lc_set"] == case.parameter and
                        table["p02b_loop_end"] % 16 == case.le_mod16):
                    match = (setup_padding, loop_padding)
                    break
            if match is not None:
                break
        if match is None:
            raise RuntimeError(f"could not place P-02b loop end for {case.name}")
        padding.update(p02b_setup_padding=match[0], p02b_loop_padding=match[1])
    elif case.name.startswith("p02_"):
        padding["p02_gap"] = case.parameter

    assemble(directory, render_source(case, **padding), peano, env)
    return padding


def verify_case(case, directory, padding, peano, env):
    nm = peano / "llvm-nm"
    table = symbols(nm, directory / "probe.o", directory, env)
    disassembly = directory / "probe.dis"
    if command([peano / "llvm-objdump", "-dr", directory / "probe.o"],
               disassembly, env, timeout=20):
        raise RuntimeError(f"disassembly failed; see {disassembly}")
    text = disassembly.read_text()
    required = ("control_target", "control_observer", "ret", "observer_snapshot")
    if any(term not in text for term in required):
        raise RuntimeError("disassembly is missing a required control-flow or observer symbol")

    if case.probe == "P-03b":
        names = ["p03b_region_start", "p03b_config_start", "p03b_config_end",
                 "p03b_loop_start", "p03b_loop_end"]
        if case.mode in {"fine2", "fine16", "count"}:
            names += ["p03b_lc_set", "p03b_ls_set", "p03b_le_set"]
            delta_start = table["p03b_loop_end"] - table["p03b_lc_set"]
        elif case.mode == "v1":
            names += ["p03b_lc_preset", "p03b_lc_set", "p03b_ls_set", "p03b_le_set"]
            delta_start = table["p03b_loop_end"] - table["p03b_lc_set"]
            preset_delta = table["p03b_loop_end"] - table["p03b_lc_preset"]
            if preset_delta < 112:
                raise RuntimeError(f"V1 preset-to-end distance is only {preset_delta} bytes")
        else:
            names += ["p03b_lc_set", "p03b_ls_set", "p03b_le_set"]
            delta_start = table["p03b_loop_end"] - table["p03b_le_set"]
            lc_delta = table["p03b_loop_end"] - table["p03b_lc_set"]
            if lc_delta < 112:
                raise RuntimeError(f"V2 lc-to-end distance is only {lc_delta} bytes")
        if case.mode == "fine16":
            names += ["p03b_pad16_start", "p03b_pad16_end"]
        if delta_start != case.parameter:
            raise RuntimeError(f"requested {case.parameter}-byte distance, assembled {delta_start}")
        if table["p03b_loop_start"] != table["p03b_loop_end"]:
            raise RuntimeError("P-03b loop start and end must share one packet")
        if table["p03b_loop_start"] % 16 or table["p03b_loop_end"] % 16:
            raise RuntimeError("P-03b LS and LE targets must be 16-byte aligned")
        if table["p03b_loop_end"] != P03B_LOOP_TARGET_OFFSET:
            raise RuntimeError("P-03b target moved from the common fixed address")
        if case.mode == "fine16":
            fill_size = table["p03b_pad16_end"] - table["p03b_pad16_start"]
            if fill_size != case.parameter - 16 or fill_size % 16:
                raise RuntimeError(f"P-03b 16-byte NOP fill has unexpected size {fill_size}")
            padding["nop16_fill_bytes"] = fill_size
        for name in names:
            padding[name] = table[name]
        padding["distance_bytes"] = delta_start
        padding["lc_to_le_bytes"] = table["p03b_loop_end"] - table["p03b_lc_set"]
        padding["le_write_to_target_bytes"] = table["p03b_loop_end"] - table["p03b_le_set"]
        padding["loop_end_mod16"] = table["p03b_loop_end"] % 16
    elif case.probe == "P-02b":
        delta = table["p02b_loop_end"] - table["p02b_lc_set"]
        if delta != case.parameter:
            raise RuntimeError(f"requested {case.parameter}-byte distance, assembled {delta}")
        if table["p02b_loop_start"] % 16 or table["p02b_loop_end"] % 16 != case.le_mod16:
            raise RuntimeError("unexpected P-02b LS/LE target alignment")
        padding["lc_to_le_bytes"] = delta
        padding["ls_address"] = table["p02b_loop_start"]
        padding["le_address"] = table["p02b_loop_end"]
        padding["lc_set_address"] = table["p02b_lc_set"]
        padding["ls_mod16"] = table["p02b_loop_start"] % 16
        padding["le_mod16"] = table["p02b_loop_end"] % 16
    elif case.name.startswith("p02_"):
        delta = table["p02_loop_start"] - table["p02_lc_set"]
        end_delta = table["p02_loop_end"] - table["p02_lc_set"]
        wanted_ls = 2 if case.name == "p02_unaligned_ls_movx" else 0
        if table["p02_loop_start"] % 16 != wanted_ls or table["p02_loop_end"] % 16:
            raise RuntimeError("unexpected P-02 LS/LE target alignment")
        if end_delta < 112:
            raise RuntimeError(f"P-02 control loop setup distance is only {end_delta} bytes")
        padding["lc_to_ls_bytes"] = delta
        padding["setup_to_le_bytes"] = end_delta
        padding["ls_mod16"] = table["p02_loop_start"] % 16
        padding["le_mod16"] = table["p02_loop_end"] % 16
    elif case.name.startswith("p03_"):
        delta = table["p03_loop_end"] - table["p03_lc_set"]
        if delta != case.parameter:
            raise RuntimeError(f"requested {case.parameter}-byte distance, assembled {delta}")
        if table["p03_loop_start"] % 16 or table["p03_loop_end"] % 16:
            raise RuntimeError("P-03 control loop LS/LE targets must be 16-byte aligned")
        padding["setup_to_le_bytes"] = delta
        padding["ls_mod16"] = table["p03_loop_start"] % 16
        padding["le_mod16"] = table["p03_loop_end"] % 16
    elif case.probe == "P-05b":
        target_name = "p05b_loop_start" if case.mode == "loop" else "p05b_target"
        names = ["control_target", "p05b_block_start", target_name]
        target = table[target_name]
        target_offset = target % 16
        if target_offset != case.parameter:
            raise RuntimeError(
                f"P-05b target offset is {target_offset}, requested {case.parameter}")
        if case.mode == "loop":
            names += ["p05b_ls_set", "p05b_le_set", "p05b_lc_set", "p05b_loop_end"]
            if table["p05b_block_start"] % 16:
                raise RuntimeError("P-05b sequential-entry trap block is not 16-byte aligned")
            if table["p05b_loop_end"] % 16:
                raise RuntimeError("P-05b LE target is not 16-byte aligned")
            if table["p05b_loop_end"] - table["p05b_lc_set"] < 112:
                raise RuntimeError("P-05b LC setup-to-LE distance is below 112 bytes")
            padding.update(
                ls_set_address=table["p05b_ls_set"],
                le_set_address=table["p05b_le_set"],
                lc_set_address=table["p05b_lc_set"],
                ls_address=table["p05b_loop_start"],
                le_address=table["p05b_loop_end"],
                lc_to_le_bytes=table["p05b_loop_end"] - table["p05b_lc_set"],
                ls_mod16=table["p05b_loop_start"] % 16,
                le_mod16=table["p05b_loop_end"] % 16,
            )
        elif case.mode in {"jl_direct", "jl_indirect"}:
            names += ["p05b_return_point", "p05b_delay_slots_start",
                      "p05b_ret_delay_slots_start", "p05b_ret_delay_slots_end",
                      "p05b_skip_delay_slots_start", "p05b_skip_delay_slots_end"]
            expected_return = case.parameter if case.mode == "jl_direct" else 8
            if table["p05b_return_point"] % 16 != expected_return:
                raise RuntimeError("P-05b return-point offset changed")
            if table["p05b_return_point"] - table["p05b_delay_slots_start"] != 10:
                raise RuntimeError("P-05b call lacks five 2-byte delay packages")
            if (table["p05b_ret_delay_slots_end"] -
                    table["p05b_ret_delay_slots_start"] != 10):
                raise RuntimeError("P-05b ret lacks five 2-byte delay packages")
            if (table["p05b_skip_delay_slots_end"] -
                    table["p05b_skip_delay_slots_start"] != 10):
                raise RuntimeError("P-05b skip branch lacks five 2-byte delay packages")
            padding.update(return_address=table["p05b_return_point"],
                           return_target_mod16=expected_return)
        else:
            names += ["p05b_fallthrough_marker", "p05b_delay_slots_start",
                      "p05b_skip_delay_slots_start", "p05b_skip_delay_slots_end"]
            if (table["p05b_fallthrough_marker"] -
                    table["p05b_delay_slots_start"] != 10):
                raise RuntimeError("P-05b branch lacks five 2-byte delay packages")
            if (table["p05b_skip_delay_slots_end"] -
                    table["p05b_skip_delay_slots_start"] != 10):
                raise RuntimeError("P-05b skip branch lacks five 2-byte delay packages")
        if case.mode.endswith("indirect"):
            names.append("p05b_pointer_set")
            if table["p05b_branch"] - table["p05b_pointer_set"] < 38:
                raise RuntimeError("P-05b indirect pointer setup is too close to the branch")
        trap_expected = case.parameter >= 4
        has_trap = "p05b_trap" in table
        if trap_expected != has_trap:
            raise RuntimeError("P-05b trap presence does not match the target offset")
        if has_trap:
            names.append("p05b_trap")
            if table["p05b_trap"] != table["p05b_block_start"]:
                raise RuntimeError("P-05b trap is not at the aligned target-block start")
            if target - table["p05b_trap"] != case.parameter:
                raise RuntimeError("P-05b trap-to-target offset changed")
        elif target - table["p05b_block_start"] != case.parameter:
            raise RuntimeError("P-05b target offset changed")
        if case.mode == "j_direct_cross":
            names.append("p05b_target_after_mov")
            if (table["p05b_target_after_mov"] - target != 6 or
                    table["p05b_target_after_mov"] <= table["p05b_block_start"] + 16):
                raise RuntimeError("P-05b target instruction does not cross the 16-byte boundary")
        for name in names:
            padding[name] = table[name]
        padding.update(target_address=target, target_offset=target_offset,
                       trap_address=table.get("p05b_trap", ""),
                       branch_target_mod16=target_offset)
        if case.mode != "loop":
            padding["jump_address"] = table["p05b_branch"]
    elif case.name == "p05_j_target":
        target = table["p05_branch_target"] % 16
        if target != 2:
            raise RuntimeError(f"direct branch target has unexpected offset {target}")
        padding["branch_target_mod16"] = target
    elif case.name == "p05_jl_ret_target":
        branch = table["p05_call_target"] % 16
        ret = table["p05_after_call"] % 16
        if branch != 2 or ret != 2:
            raise RuntimeError(f"call/return targets are not 2 mod 16: {branch}/{ret}")
        padding.update(branch_target_mod16=branch, return_target_mod16=ret)
    elif case.name == "p05_ls_target":
        target = table["p05_loop_start"] % 16
        if target != 2:
            raise RuntimeError(f"loop start has unexpected offset {target}")
        if table["p05_loop_end"] % 16:
            raise RuntimeError("P-05 loop-end target must be 16-byte aligned")
        padding["ls_mod16"] = target
        padding["le_mod16"] = table["p05_loop_end"] % 16
        padding["setup_to_le_bytes"] = table["p05_loop_end"] - table["p05_lc_set"]
    return padding


def emit_design(directory):
    import numpy as np
    from aie.dialects.aie import (
        AIEDevice, ObjectFifoPort, buffer, core, device, external_func,
        object_fifo, tile,
    )
    from aie.dialects.aiex import (
        dma_wait, npu_dma_memcpy_nd, npu_maskwrite32, runtime_sequence,
    )
    from aie.extras.context import mlir_mod_ctx

    tensor = np.ndarray[(WORDS,), np.dtype[np.int32]]
    with mlir_mod_ctx() as context:
        @device(AIEDevice.npu1_1col)
        def design():
            shim, target, observer = tile(0, 0), tile(0, 2), tile(0, 3)
            shared = buffer(target, tensor, name="shared",
                            initial_value=np.full(WORDS, INITIAL, dtype=np.int32))
            start = object_fifo("start", shim, target, 1, tensor)
            output = object_fifo("output", observer, shim, 1, tensor)
            obj = str(directory / "probe.o")
            probe = external_func("control_target", inputs=[tensor], link_with=obj)
            observe = external_func("control_observer", inputs=[tensor, tensor], link_with=obj)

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
                npu_dma_memcpy_nd(metadata=output, bd_id=0, mem=host_output,
                                  sizes=[1, 1, 1, WORDS])
                npu_dma_memcpy_nd(metadata=start, bd_id=1, mem=host_input,
                                  sizes=[1, 1, 1, WORDS])
                dma_wait(output)
                npu_maskwrite32(column=0, row=2, address=0x32000, value=2, mask=3)

        print(context.module)


def compile_design(directory, env):
    design = directory / "probe.mlir"
    if command([sys.executable, __file__, "--emit-design", str(directory)],
               design, env, timeout=30):
        raise RuntimeError(f"MLIR generation failed; see {design}")
    log = directory / "compile.log"
    args = ["aiecc", "--get-xclbin", "--get-npu-insts", "--xclbin-name=probe.xclbin",
            "--npu-insts-name=insts.bin", "--get-input-with-addresses", design]
    if command(args, log, env, timeout=120):
        raise RuntimeError(f"image compilation failed; see {log}")
    physical = (directory / "input_with_addresses.mlir").read_text()
    exits = [line for line in physical.splitlines() if "aie.masterset" in line]
    if not exits or any("keep_pkt_header = true" not in line for line in exits):
        raise RuntimeError("missing keep_pkt_header = true on a packet route")
    peano = Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin"
    linked_symbols = {}
    for row, role in ((2, "target"), (3, "observer")):
        elf, = (directory / "probe.mlir.prj").glob(f"elfs_main_core_0_{row}/*.elf")
        linked = directory / f"linked_{role}.dis"
        if command([peano / "llvm-objdump", "-dr", elf], linked, env, timeout=20):
            raise RuntimeError(f"linked disassembly failed; see {linked}")
        disassembly = linked.read_text()
        verify_linked_abi(__file__, directory / "control_flow_probe.s", disassembly)
        function = "control_target" if role == "target" else "control_observer"
        if not re.search(rf"R_AIE_\d+\s+{function}\b", disassembly):
            raise RuntimeError(f"linked call to {function} is missing in {role} core")
        if role == "target":
            if not re.search(r"movxm\s+p0,\s*#0x74000\b", disassembly):
                raise RuntimeError("target core did not pass the shared pointer in p0")
            linked_symbols = symbols(peano / "llvm-nm", elf, directory, env)
        else:
            if (not re.search(r"movxm\s+p0,\s*#0x44000\b", disassembly) or
                    not re.search(r"movxm\s+p1,\s*#0x70400\b", disassembly)):
                raise RuntimeError("observer core pointer arguments differ from the audited layout")
    return linked_symbols


def build_case(case, work, peano, env):
    directory = work / case.name
    directory.mkdir()
    (directory / "input.bin").write_bytes(BUFFER_LAYOUT.pack(*([0] * WORDS)))
    padding = tune_assembly(case, directory, peano, env)
    verified = verify_case(case, directory, padding, peano, env)
    linked_symbols = compile_design(directory, env)
    if case.probe == "P-03b":
        linked_names = {"p03b_region_start", "p03b_config_start", "p03b_config_end",
                        "p03b_loop_start", "p03b_loop_end", "p03b_lc_set"}
        if case.mode in {"fine2", "fine16", "count"}:
            distance = linked_symbols["p03b_loop_end"] - linked_symbols["p03b_lc_set"]
        elif case.mode == "v1":
            linked_names.add("p03b_lc_preset")
            distance = linked_symbols["p03b_loop_end"] - linked_symbols["p03b_lc_set"]
            if linked_symbols["p03b_loop_end"] - linked_symbols["p03b_lc_preset"] < 112:
                raise RuntimeError("linked V1 preset-to-end distance is below 112 bytes")
        else:
            linked_names.update(("p03b_ls_set", "p03b_le_set"))
            distance = linked_symbols["p03b_loop_end"] - linked_symbols["p03b_le_set"]
            if linked_symbols["p03b_loop_end"] - linked_symbols["p03b_lc_set"] < 112:
                raise RuntimeError("linked V2 lc-to-end distance is below 112 bytes")
        if distance != case.parameter:
            raise RuntimeError("linked P-03b distance or loop-start alignment changed")
        if linked_symbols["p03b_loop_start"] != linked_symbols["p03b_loop_end"]:
            raise RuntimeError("linked P-03b loop start and end do not share one packet")
        if (linked_symbols["p03b_loop_start"] % 16 or
                linked_symbols["p03b_loop_end"] % 16):
            raise RuntimeError("linked P-03b LS or LE target is not 16-byte aligned")
        if (linked_symbols["p03b_loop_end"] !=
                linked_symbols["control_target"] + P03B_LOOP_TARGET_OFFSET):
            raise RuntimeError("linked P-03b target moved from the common fixed address")
        if case.mode == "fine16":
            linked_names.update(("p03b_pad16_start", "p03b_pad16_end"))
            if (linked_symbols["p03b_pad16_end"] - linked_symbols["p03b_pad16_start"]
                    != case.parameter - 16):
                raise RuntimeError("linked 16-byte NOP fill size changed")
        if case.mode in {"fine2", "fine16", "count", "v1"}:
            linked_names.update(("p03b_ls_set", "p03b_le_set"))
        for name in linked_names:
            linked_offset = linked_symbols[name] - linked_symbols["p03b_loop_start"]
            object_offset = verified[name] - verified["p03b_loop_start"]
            if linked_offset != object_offset:
                raise RuntimeError(f"linked P-03b symbol changed: {name}")
    elif case.probe == "P-02b":
        if linked_symbols["p02b_loop_end"] - linked_symbols["p02b_lc_set"] != case.parameter:
            raise RuntimeError("linked P-02b setup-to-end distance changed")
        if (linked_symbols["p02b_loop_start"] % 16 or
                linked_symbols["p02b_loop_end"] % 16 != case.le_mod16):
            raise RuntimeError("linked P-02b target alignment changed")
    elif case.name.startswith("p02_"):
        if linked_symbols["p02_loop_start"] - linked_symbols["p02_lc_set"] != verified["lc_to_ls_bytes"]:
            raise RuntimeError("linked P-02 loop-start distance changed")
        if linked_symbols["p02_loop_end"] - linked_symbols["p02_lc_set"] != verified["setup_to_le_bytes"]:
            raise RuntimeError("linked P-02 setup-to-end distance changed")
        wanted_ls = 2 if case.name == "p02_unaligned_ls_movx" else 0
        if (linked_symbols["p02_loop_start"] % 16 != wanted_ls or
                linked_symbols["p02_loop_end"] % 16):
            raise RuntimeError("linked P-02 LS/LE target alignment changed")
    elif case.name.startswith("p03_"):
        if linked_symbols["p03_loop_end"] - linked_symbols["p03_lc_set"] != case.parameter:
            raise RuntimeError("linked P-03 distance differs from the requested value")
        if linked_symbols["p03_loop_start"] % 16 or linked_symbols["p03_loop_end"] % 16:
            raise RuntimeError("linked P-03 LS/LE targets are not 16-byte aligned")
    elif case.probe == "P-05b":
        target_name = "p05b_loop_start" if case.mode == "loop" else "p05b_target"
        linked_target = linked_symbols[target_name]
        if linked_target % 16 != case.parameter:
            raise RuntimeError("linked P-05b target offset changed")
        linked_names = [name for name in verified if name.startswith("p05b_")]
        for name in linked_names:
            if name not in linked_symbols:
                continue
            linked_offset = linked_symbols[name] - linked_symbols["control_target"]
            object_offset = verified[name] - verified["control_target"]
            if linked_offset != object_offset:
                raise RuntimeError(f"linked P-05b symbol changed: {name}")
            verified[name] = linked_symbols[name]
        if case.mode == "loop":
            if (linked_symbols["p05b_loop_end"] % 16 or
                    linked_symbols["p05b_loop_end"] - linked_symbols["p05b_lc_set"] < 112):
                raise RuntimeError("linked P-05b loop alignment or setup distance changed")
            if linked_symbols["p05b_block_start"] % 16:
                raise RuntimeError("linked P-05b sequential-entry trap block is not aligned")
            verified.update(
                ls_set_address=linked_symbols["p05b_ls_set"],
                le_set_address=linked_symbols["p05b_le_set"],
                lc_set_address=linked_symbols["p05b_lc_set"],
                ls_address=linked_symbols["p05b_loop_start"],
                le_address=linked_symbols["p05b_loop_end"],
                lc_to_le_bytes=linked_symbols["p05b_loop_end"] - linked_symbols["p05b_lc_set"],
            )
        else:
            if case.parameter >= 4:
                if linked_symbols["p05b_trap"] != linked_symbols["p05b_block_start"]:
                    raise RuntimeError("linked P-05b trap moved from its aligned block start")
            if case.mode in {"jl_direct", "jl_indirect"}:
                if linked_symbols["p05b_return_point"] % 16 != verified["return_target_mod16"]:
                    raise RuntimeError("linked P-05b return point offset changed")
                verified["return_address"] = linked_symbols["p05b_return_point"]
        verified.update(
            target_address=linked_target,
            target_offset=linked_target % 16,
            trap_address=linked_symbols.get("p05b_trap", ""),
        )
        if case.mode != "loop":
            verified["jump_address"] = linked_symbols["p05b_branch"]
    elif case.name == "p05_j_target":
        if linked_symbols["p05_branch_target"] % 16 != 2:
            raise RuntimeError("linked direct-branch target is not 2 mod 16")
    elif case.name == "p05_jl_ret_target":
        if (linked_symbols["p05_call_target"] % 16 != 2 or
                linked_symbols["p05_after_call"] % 16 != 2):
            raise RuntimeError("linked call or return target is not 2 mod 16")
    elif case.name == "p05_ls_target":
        if linked_symbols["p05_loop_start"] % 16 != 2:
            raise RuntimeError("linked loop-start target is not 2 mod 16")
        if linked_symbols["p05_loop_end"] % 16:
            raise RuntimeError("linked loop-end target is not 16-byte aligned")
    (directory / "probe_manifest.csv").write_text(
        "key,value\n" + "".join(f"{key},{value}\n" for key, value in verified.items()))
    print(f"{case.name}: built", flush=True)


def check_device(ready_file):
    if ready_file is None:
        raise RuntimeError("pass --ready-file after the NPU handoff")
    if not ready_file.is_file():
        raise RuntimeError(f"NPU handoff file is absent: {ready_file}")
    if not DEVICE.is_char_device():
        raise RuntimeError(f"NPU device unavailable: {DEVICE}")
    status = subprocess.run(["fuser", "-v", str(DEVICE)], capture_output=True,
                            text=True, timeout=5)
    if status.returncode != 1 or status.stdout.strip() or status.stderr.strip():
        raise RuntimeError(f"NPU is occupied or occupancy check failed: {status.stdout} {status.stderr}")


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

    def make_buffer(index, data, flags):
        bo = pyxrt.bo(device, len(data), flags, kernel.group_id(index))
        np.frombuffer(bo.map(), dtype=np.uint8)[:len(data)] = np.frombuffer(data, dtype=np.uint8)
        bo.sync(pyxrt.xclBOSyncDirection.XCL_BO_SYNC_BO_TO_DEVICE, len(data), 0)
        return bo

    inst_bo = make_buffer(1, insts, pyxrt.bo.cacheable)
    input_bo = make_buffer(3, fixture, pyxrt.bo.host_only)
    output_bo = make_buffer(4, b"\xff" * BUFFER_LAYOUT.size, pyxrt.bo.host_only)
    run = pyxrt.run(kernel)
    for index, argument in enumerate((3, inst_bo, len(insts), input_bo, output_bo)):
        run.set_arg(index, argument)
    run.start()
    state = run.wait(2000)
    print(f"XRT state {state}", flush=True)
    if state != pyxrt.ert_cmd_state.ERT_CMD_STATE_COMPLETED:
        raise RuntimeError(f"dispatch did not complete within 2000 ms: {state}")
    output_bo.sync(pyxrt.xclBOSyncDirection.XCL_BO_SYNC_BO_FROM_DEVICE,
                   BUFFER_LAYOUT.size, 0)
    output.write_bytes(memoryview(output_bo.map())[:BUFFER_LAYOUT.size])


def decode(case, words):
    ready = words[0] == READY
    interpretation = ""
    if case.probe == "P-02b":
        if not ready:
            interpretation = "observer timeout before ready marker"
        elif words[3] != 0xB10B0001 and words[1] > 1:
            interpretation = "loop continues without exit; lc not sampled"
        elif words[3] == 0xB10B0001:
            interpretation = f"loop exited; final lc=0x{words[2]:08x}"
        else:
            interpretation = "other progress pattern"
    elif case.probe == "P-03b":
        if not ready:
            interpretation = "observer timeout before ready marker"
        elif words[3] != 0xB10B0001 and words[1] > 1:
            interpretation = "loop continues without exit; lc not sampled"
        elif words[3] == 0xB10B0001:
            interpretation = f"loop exited after {words[1]} iterations; final lc=0x{words[2]:08x}"
        else:
            interpretation = "other progress pattern"
    elif case.probe == "P-02":
        if not ready:
            interpretation = "observer timeout before ready marker"
        elif words[3] != 0xB10B0001 and words[1] > 1 and words[2] >= 0xFFFFFF00:
            interpretation = "repeated loop; sampled lc near 0xffffffff"
        elif words[3] != 0xB10B0001 and words[1] > 1 and words[2] == 0:
            interpretation = "repeated loop; sampled lc remained zero"
        elif words[3] == 0xB10B0001 and words[1] == 1 and words[2] == 0:
            interpretation = "single pass; lc remained zero and execution fell through"
        elif words[3] == 0xB10B0001 and words[1] == 2 and words[2] == 0xFFFFFFFF:
            interpretation = "unaligned ls fell through after two body writes; lc wrapped once"
        elif words[3] == 0xB10B0001 and words[1] == 1:
            interpretation = "single iteration and fallthrough; lc did not wrap in sample"
        else:
            interpretation = "other progress pattern"
    elif case.probe == "P-03":
        if words[3] == 0xB10B0001 and words[1] == 3 and words[2] == 1:
            interpretation = "three loop iterations; lc ended at one"
        elif words[3] == 0xB10B0001 and words[1] == 1 and words[2] == 3:
            interpretation = "single pass; lc remained three and execution fell through"
        elif words[3] == 0xB10B0001 and words[1] == 4 and words[2] == 1:
            interpretation = "four loop body writes; lc ended at one"
        else:
            interpretation = "other loop count or termination pattern"
    elif case.name == "p05_j_target":
        interpretation = ("j target reached" if words[5] == 0x22220002 and
                          words[4] == INITIAL and words[3] == 0xB10B0001
                          else "branch marker mismatch or execution did not reach end")
    elif case.name == "p05_jl_ret_target":
        interpretation = ("jl and ret markers reached" if words[5] == 0x44440004 and
                          words[6] == 0x33330003 and words[3] == 0xB10B0001
                          else "call/return marker mismatch or execution did not reach end")
    elif case.name == "p05_ls_target":
        if words[3] == 0xB10B0001 and words[1] == 2 and words[2] == 2:
            interpretation = "ls=2 mod16 produced two loop body writes; lc remained two"
        elif words[3] == 0xB10B0001 and words[1] == 3 and words[2] == 1:
            interpretation = "three loop iterations; lc ended at one"
        else:
            interpretation = "other loop count or termination pattern"
    elif case.probe == "P-05b":
        if case.mode == "loop":
            if words[3] == 0xB10B0001:
                interpretation = (
                    f"loop count={words[1]}; final lc=0x{words[2]:08x}; "
                    f"trap=0x{words[7]:08x}")
            else:
                interpretation = "observer timeout or loop did not reach terminal marker"
        elif case.mode in {"j_direct", "j_direct_cross", "j_indirect"}:
            interpretation = (
                f"target=0x{words[5]:08x}; fallthrough=0x{words[4]:08x}; "
                f"trap=0x{words[7]:08x}")
        else:
            interpretation = (
                f"target=0x{words[5]:08x}; return=0x{words[6]:08x}; "
                f"return_point=0x{words[4]:08x}; trap=0x{words[7]:08x}")
    measured_loop = (case.probe in {"P-02", "P-02b", "P-03", "P-03b"} or
                     case.name == "p05_ls_target" or
                     (case.probe == "P-05b" and case.mode == "loop"))
    return {
        "observer_ready": int(ready), "counter": words[1] if measured_loop else "",
        "last_lc": f"0x{words[2]:08x}" if measured_loop else "",
        "marker1": f"0x{words[4]:08x}",
        "marker2": f"0x{words[5]:08x}",
        "marker3": f"0x{words[6]:08x}", "marker4": f"0x{words[7]:08x}",
        "terminal": f"0x{words[3]:08x}",
        "interpretation": interpretation,
    }


def run_case(case, root, ready_file, run_id, writer, output_file, env):
    directory = root / case.name
    output = root / f"{case.name}_{run_id}.bin"
    log = output.with_suffix(".log")
    row = dict.fromkeys(FIELDS, "")
    row.update(probe=case.probe, case=case.name, parameter=case.parameter,
               run_id=run_id, status="OK", reset_after_readback=1)
    for line in (directory / "probe_manifest.csv").read_text().splitlines()[1:]:
        key, value = line.split(",", 1)
        if key in FIELDS:
            row[key] = value
    try:
        check_device(ready_file)
        status = command([sys.executable, __file__, "--dispatch-image",
                          directory, output], log, env, timeout=60)
        if status:
            raise RuntimeError(f"XRT dispatch failed, see {log}")
        words = BUFFER_LAYOUT.unpack(output.read_bytes())
        row.update(decode(case, words))
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        row.update(status="ERROR", interpretation=str(exc), reset_after_readback=0)
        writer.writerow(row)
        output_file.flush()
        raise
    writer.writerow(row)
    output_file.flush()
    print(f"{case.name} run {run_id}: {row['interpretation']}; count={row['counter']} lc={row['last_lc']}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--compile-only", action="store_true")
    mode.add_argument("--run-built", type=lambda value: Path(value).resolve())
    parser.add_argument("--case", default="*", help="comma-separated case names or shell globs")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--run-ids", default="1,2,3", help="comma-separated run identifiers")
    parser.add_argument("--ready-file", type=Path,
                        help="handoff marker required before each hardware dispatch")
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args()
    patterns = [pattern for pattern in args.case.split(",") if pattern]
    selected = [case for case in CASES
                if any(fnmatchcase(case.name, pattern) for pattern in patterns)]
    if not selected or args.repeat < 1:
        parser.error("select at least one case and a positive repeat count")
    try:
        run_ids = [int(value) for value in args.run_ids.split(",") if value]
    except ValueError:
        parser.error("--run-ids must be comma-separated integers")
    if len(run_ids) != args.repeat:
        parser.error("--repeat must match the number of --run-ids")
    if "PEANO_INSTALL_DIR" not in os.environ:
        parser.error("set PEANO_INSTALL_DIR before building")

    work = args.run_built or Path(tempfile.mkdtemp(prefix="aie2-control-flow-"))
    (work / "tmp").mkdir(exist_ok=True)
    env = dict(os.environ, NPU2="0", PYTHONDONTWRITEBYTECODE="1",
               NPU_CACHE_HOME=str(work / "cache"), TMPDIR=str(work / "tmp"))
    print(work, flush=True)
    try:
        if args.run_built is None:
            peano = Path(os.environ["PEANO_INSTALL_DIR"]).resolve() / "bin"
            for case in selected:
                build_case(case, work, peano, env)
        else:
            for case in selected:
                directory = work / case.name
                for role in ("target", "observer"):
                    verify_linked_abi(__file__, directory / "control_flow_probe.s",
                                      (directory / f"linked_{role}.dis").read_text())
        if args.compile_only:
            return 0
        csv_path = args.csv.resolve() if args.csv else work / "results.csv"
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        write_header = not csv_path.exists() or csv_path.stat().st_size == 0
        with csv_path.open("a", newline="") as output_file:
            writer = csv.DictWriter(output_file, FIELDS, lineterminator="\n")
            if write_header:
                writer.writeheader()
            for case in selected:
                for run_id in run_ids:
                    ready_file = args.ready_file.resolve() if args.ready_file else None
                    run_case(case, work, ready_file, run_id,
                             writer, output_file, env)
    except (OSError, RuntimeError, ValueError, IndexError, subprocess.TimeoutExpired) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--emit-design"]:
        emit_design(Path(sys.argv[2]).resolve())
    elif sys.argv[1:2] == ["--dispatch-image"]:
        dispatch_image(Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve())
    else:
        raise SystemExit(main())
