"""Frozen static safety checks used by the P-06 MS probe."""


from __future__ import annotations

import json

import os

import re

from dataclasses import dataclass

from pathlib import Path

class ProbeCheckError(ValueError):
    pass

PACKET_RE = re.compile(r"^\s*([0-9a-f]+): ((?:[0-9a-f]{2} )+)\s*(.*?)\s*$")

# llvm/lib/Target/AIE/aie2/AIE2CallingConv.td defines CSR_AIE2.
AIE2_CALLEE_SAVED = ("lr", *(f"r{index}" for index in range(16, 24)), "p6", "p7")


def _function_regions(disassembly, function_names):
    labels = {}
    for name in function_names:
        match = re.search(rf"^\s*([0-9a-f]+)\s+<{re.escape(name)}>:",
                          disassembly, re.I | re.M)
        if not match:
            raise ProbeCheckError(f"linked disassembly is missing function {name}")
        labels[name] = (int(match.group(1), 16), match.start())
    ordered = sorted((address, start, name) for name, (address, start) in labels.items())
    result = {}
    for index, (_, start, name) in enumerate(ordered):
        end = ordered[index + 1][1] if index + 1 < len(ordered) else len(disassembly)
        region = disassembly[start:end]
        lines = region.splitlines(keepends=True)
        packet_lines = [line_index for line_index, line in enumerate(lines)
                        if PACKET_RE.match(line)]
        ret_packet = next((ordinal for ordinal, line_index in enumerate(packet_lines)
                           if re.search(r"\bret\s+lr\b", PACKET_RE.match(lines[line_index]).group(3), re.I)),
                          None)
        if ret_packet is not None:
            final_packet = min(ret_packet + 5, len(packet_lines) - 1)
            region = "".join(lines[:packet_lines[final_packet] + 1])
        result[name] = region
    return result


def _packet_instructions(region):
    for line in region.splitlines():
        match = PACKET_RE.match(line)
        if match:
            yield from (part.strip() for part in match.group(3).split(";") if part.strip())


def _written_register(instruction):
    match = re.match(r"([a-z][a-z0-9.]*)\s+(r\d+|p\d+|lr)\b", instruction, re.I)
    if match:
        opcode, register = match.groups()
        opcode = opcode.lower()
        if opcode in {"st", "st.s8", "st.s16", "vst", "rel", "acq",
                      "j", "jz", "jnz", "jnzd", "ret"}:
            return None
        return register.lower()
    if re.match(r"jl\b", instruction, re.I):
        return "lr"
    return None


def _stack_slots(instructions, opcode, register):
    pattern = re.compile(
        rf"\b{opcode}\s+{re.escape(register)}\s*,\s*\[sp,\s*#(-?(?:0x[0-9a-f]+|\d+))\]",
        re.I)
    return [(index, int(match.group(1), 0))
            for index, instruction in enumerate(instructions)
            if (match := pattern.search(instruction))]


def verify_stack_frames(disassembly, function_names):
    """Require Peano's upward-growing, balanced stack frame in hand-written functions."""
    adjust_re = re.compile(r"\bpadda\s+\[sp\],\s*#(-?(?:0x[0-9a-f]+|\d+))", re.I)
    slot_re = re.compile(r"\[sp,\s*#(-?(?:0x[0-9a-f]+|\d+))\]", re.I)
    for function, region in _function_regions(disassembly, function_names).items():
        instructions = list(_packet_instructions(region))
        adjustments = []
        for index, instruction in enumerate(instructions):
            match = adjust_re.search(instruction)
            if match:
                adjustments.append((index, int(match.group(1), 0)))
        slots = [(index, int(match.group(1), 0))
                 for index, instruction in enumerate(instructions)
                 if (match := slot_re.search(instruction))]
        if not adjustments:
            if slots:
                raise ProbeCheckError(f"function {function} uses SP slots without a stack frame")
            continue
        frame_size = adjustments[0][1]
        if frame_size <= 0 or frame_size % 32:
            raise ProbeCheckError(
                f"function {function} first SP adjustment must allocate positive 32-byte multiple, "
                f"found {frame_size}")
        if len(adjustments) < 2 or adjustments[-1][1] != -frame_size:
            found = adjustments[-1][1] if adjustments else 0
            raise ProbeCheckError(
                f"function {function} exit SP adjustment must be {-frame_size}, found {found}")
        if any(not (0 < index < adjustments[-1][0]) for index, _ in adjustments[1:-1]):
            raise ProbeCheckError(f"function {function} has an SP adjustment outside its frame body")
        if any(offset < -frame_size or offset >= 0 for _, offset in slots):
            bad = next(offset for _, offset in slots if not (-frame_size <= offset < 0))
            raise ProbeCheckError(
                f"function {function} SP slot offset {bad} is outside {-frame_size}..-1")
        if sum(amount for _, amount in adjustments) != 0:
            raise ProbeCheckError(
                f"function {function} SP adjustments do not sum to zero: "
                f"{[amount for _, amount in adjustments]}")


def verify_callee_saved_registers(disassembly, function_names,
                                  callee_saved=AIE2_CALLEE_SAVED):
    """Require modified AIE2 callee-saved registers to be saved and restored."""
    verify_stack_frames(disassembly, function_names)
    for function, region in _function_regions(disassembly, function_names).items():
        instructions = list(_packet_instructions(region))
        writes = {register: [] for register in callee_saved}
        for index, instruction in enumerate(instructions):
            register = _written_register(instruction)
            if register in writes:
                writes[register].append(index)
        for register, write_positions in writes.items():
            if not write_positions:
                continue
            saves = _stack_slots(instructions, "st", register)
            restores = _stack_slots(instructions, "lda", register)
            valid = any(
                save_pos < write_positions[0] and restore_pos >= write_positions[-1]
                and save_offset == restore_offset
                for save_pos, save_offset in saves
                for restore_pos, restore_offset in restores
            )
            if not valid:
                raise ProbeCheckError(
                    f"function {function} modifies callee-saved register {register} "
                    "without matching entry save and exit restore")


def verify_rel_value_after_calls(disassembly, *, main_name="main", callee_names=()):
    """Ensure lock-release operands stay intact across all calls in observer main."""
    regions = _function_regions(disassembly, (main_name, *callee_names))
    instructions = list(_packet_instructions(regions[main_name]))
    last_call = max((index for index, item in enumerate(instructions)
                     if re.match(r"jl\b", item, re.I)), default=-1)
    for index, instruction in enumerate(instructions):
        match = re.match(r"rel\s+#(?:0x[0-9a-f]+|\d+)\s*,\s*(r\d+)\b", instruction, re.I)
        if match and last_call >= 0:
            register = match.group(1).lower()
            if any(_written_register(item) == register
                   for item in instructions[last_call + 1:index]):
                raise ProbeCheckError(
                    f"main lock release register {register} is overwritten after its last jl")

BUFFER_ADDRESS_RE = re.compile(r"\baddress = (\d+) : i32")

BUFFER_NAME_RE = re.compile(r'\bsym_name = "([^"]+)"')

LOCAL_WINDOW_BASE = 0x70000

ZOL_SETUP_MIN_BYTES = 112

SELF_TEST_DISASSEMBLY = (
    Path(__file__).parent / "tests" /
    "p07_vlda_vpack_rev_alt_4.linked_excerpt.dis")

SELF_TEST_METADATA = (
    Path(__file__).parent / "tests" /
    "p07_vlda_vpack_rev_alt_4.shared.json")

MEMORY_RE = re.compile(
    r"\b(?P<op>(?:vlda|vldb|vst)(?:\.[\w.]+)?)\s+.*?\[(?P<ptr>p\d+),\s*#(?P<offset>-?(?:0x[0-9a-f]+|\d+))\]",
    re.IGNORECASE,
)

SCALAR_MEMORY_RE = re.compile(
    r"\b(?P<op>(?:st|st\.s8|st\.s16|lda|ldb)(?:\.[\w.]+)?)\s+.*?\[(?P<ptr>p\d+),\s*#(?P<offset>-?(?:0x[0-9a-f]+|\d+))\]",
    re.IGNORECASE,
)

POINTER_MOV_RE = re.compile(r"\bmov\s+(p\d+),\s*(p\d+)\b", re.IGNORECASE)

POINTER_ADD_RE = re.compile(r"\bpadda\s+\[(p\d+)\],\s*#(-?(?:0x[0-9a-f]+|\d+))", re.IGNORECASE)

POINTER_IMM_RE = re.compile(r"\bmovxm\s+(p\d+),\s*#(-?(?:0x[0-9a-f]+|\d+))", re.IGNORECASE)

LINK_SAVE_RE = re.compile(r"\bmov\s+(r\d+),\s*lr\b", re.IGNORECASE)

LINK_RESTORE_RE = re.compile(r"\bmov\s+lr,\s*(r\d+)\b", re.IGNORECASE)

CONTROL_RE = re.compile(r"\b(?:j|jl|jnzd|jz|jnz|ret)\b", re.IGNORECASE)

LOOP_WRITE_RE = re.compile(r"\bmovx(?:m)?\s+(ls|le|lc),\s*#(-?(?:0x[0-9a-f]+|\d+))", re.IGNORECASE)

VECTOR_REGISTER_RE = re.compile(
    r"\b(?:qwl|qwh|qx|wl|wh|x|y|q|cm|bml|bmh|amll|amlh|amhl|amhh)\d+\b",
    re.IGNORECASE)

ALIAS_SELF_TEST_DISASSEMBLY = (
    Path(__file__).parent / "tests" / "p07_vlda_vpack_5.linked_excerpt.dis")

P06_LOCK_SELF_TEST_DISASSEMBLY = (
    Path(__file__).parent / "tests" /
    "p06_unbound_observer_lock.linked_excerpt.dis")

P06_LOCK_SELF_TEST_MLIR = (
    Path(__file__).parent / "tests" /
    "p06_unbound_observer_lock.physical_excerpt.mlir")

P06_LOCK_ENCODING_FIXTURE = (
    Path(__file__).parent / "tests" / "p06_lock_binding_encoding.json")

MOV_IMMEDIATE_RE = re.compile(
    r"^\s*mov\s+(?P<register>[a-z][a-z0-9]*)\s*,\s*#(?P<immediate>-?(?:0x[0-9a-f]+|[0-9]+))\b",
    re.IGNORECASE | re.MULTILINE)

MOV_PARAMETER_RE = re.compile(
    r"^\s*mov\s+(?P<register>[a-z][a-z0-9]*)\s*,\s*#\\(?P<parameter>[a-z][a-z0-9]*)\b",
    re.IGNORECASE)

@dataclass(frozen=True)
class Packet:
    address: int
    size: int
    text: str

def require_environment(environment=None):
    environment = os.environ if environment is None else environment
    missing = [name for name in ("MLIR_AIE_INSTALL_DIR", "PEANO_INSTALL_DIR")
               if not environment.get(name)]
    if missing:
        raise ProbeCheckError("required toolchain environment variable(s) are missing: " +
                              ", ".join(missing))

def require_zero_fixture(data):
    if any(data):
        raise ProbeCheckError(
            "fixture contains nonzero data; initialize shared buffer with initial_value instead")

def physical_buffer_bases(physical_mlir):
    """Resolve local buffer bases using the E-window mapping in ISA §1.2.1."""
    addresses = {}
    for line in physical_mlir.splitlines():
        if "aie.buffer(" not in line:
            continue
        address_match = BUFFER_ADDRESS_RE.search(line)
        name_match = BUFFER_NAME_RE.search(line)
        if not address_match or not name_match:
            continue
        name = name_match.group(1)
        offset = int(address_match.group(1))
        physical_address = LOCAL_WINDOW_BASE + offset
        if physical_address % 32:
            raise ProbeCheckError(
                f"buffer {name} base 0x{physical_address:x} is not 32-byte aligned")
        addresses[name] = physical_address
    if "shared" not in addresses:
        raise ProbeCheckError("physical MLIR does not define the shared buffer address")
    return addresses

def parse_packets(disassembly):
    result = []
    for line in disassembly.splitlines():
        match = PACKET_RE.match(line)
        if match:
            encoded = match.group(2).split()
            result.append(Packet(int(match.group(1), 16), len(encoded), match.group(3)))
    return result

def _region_packets(disassembly, start_label="test_begin", end_label="test_end"):
    start = disassembly.find(f"<{start_label}>:")
    end = disassembly.find(f"<{end_label}>:")
    if start < 0 or end < 0 or end <= start:
        raise ProbeCheckError(f"linked disassembly is missing {start_label}/{end_label} bounds")
    region = disassembly[start:end]
    packets = parse_packets(region)
    if not packets:
        raise ProbeCheckError("test region has no linked instruction packets")
    return region, packets

def _integer(value):
    return int(value, 0)

def _pointer_state(disassembly, before_address, *, shared_base, initial_pointer_offsets=(),
                   function_label="control_target"):
    """Track straight-line pointer aliases from the target function entry."""
    entry = disassembly.find(f"<{function_label}>:")
    if entry < 0:
        raise ProbeCheckError(f"linked disassembly is missing {function_label}")
    pointer_offsets = {"p0": 0, "p3": 0}
    pointer_offsets.update(initial_pointer_offsets)
    for packet in parse_packets(disassembly[entry:]):
        if packet.address >= before_address:
            break
        for instruction in packet.text.split(";"):
            instruction = instruction.strip()
            move = POINTER_MOV_RE.search(instruction)
            if move:
                destination, source = move.groups()
                if source not in pointer_offsets:
                    pointer_offsets.pop(destination, None)
                else:
                    pointer_offsets[destination] = pointer_offsets[source]
                continue
            add = POINTER_ADD_RE.search(instruction)
            if add:
                pointer, immediate = add.groups()
                if pointer not in pointer_offsets:
                    pointer_offsets.pop(pointer, None)
                else:
                    pointer_offsets[pointer] += _integer(immediate)
                continue
            absolute = POINTER_IMM_RE.search(instruction)
            if absolute:
                pointer, immediate = absolute.groups()
                address = _integer(immediate)
                pointer_offsets[pointer] = address - shared_base
    return pointer_offsets

def _instructions(packets):
    for packet_index, packet in enumerate(packets):
        for instruction in packet.text.split(";"):
            clean = instruction.strip()
            if clean:
                yield packet_index, packet, clean

def _register_bits(register):
    """Map an ISA §2.3 register view to its underlying physical bits."""
    name = register.lower()
    match = re.fullmatch(r"(wl|wh|x)(\d+)", name)
    if match:
        view, index_text = match.groups()
        index = int(index_text)
        if view == "x":
            first, width = index * 512, 512
        elif view == "wl":
            first, width = index * 512, 256
        else:
            first, width = index * 512 + 256, 256
        return frozenset(("vector", bit) for bit in range(first, first + width))

    match = re.fullmatch(r"y([2-5])", name)
    if match:
        first = (4 + (int(match.group(1)) - 2) * 2) * 512
        return frozenset(("vector", bit) for bit in range(first, first + 1024))

    match = re.fullmatch(r"q(\d+)", name)
    if match:
        first = int(match.group(1)) * 128
        return frozenset(("mask", bit) for bit in range(first, first + 128))

    match = re.fullmatch(r"qx(\d+)", name)
    if match:
        index = int(match.group(1))
        vector = _register_bits(f"x{index}")
        mask = _register_bits(f"q{index}")
        return vector | mask

    match = re.fullmatch(r"q(wl|wh)(\d+)", name)
    if match:
        half, index_text = match.groups()
        index = int(index_text)
        vector = _register_bits(f"{half}{index}")
        mask_start = index * 128 + (64 if half == "wh" else 0)
        mask = frozenset(("mask", bit) for bit in range(mask_start, mask_start + 64))
        return vector | mask

    match = re.fullmatch(r"(cm|bml|bmh|amll|amlh|amhl|amhh)(\d+)", name)
    if match:
        view, index_text = match.groups()
        index = int(index_text)
        offsets = {
            "cm": (0, 1024), "bml": (0, 512), "bmh": (512, 512),
            "amll": (0, 256), "amlh": (256, 256),
            "amhl": (512, 256), "amhh": (768, 256),
        }
        offset, width = offsets[view]
        first = index * 1024 + offset
        return frozenset(("accumulator", bit) for bit in range(first, first + width))
    return frozenset()

def _vector_register_operands(instruction):
    """Return the vector/accumulator destinations and sources we model."""
    match = re.match(r"([\w.]+)\s+(.+)$", instruction)
    if not match:
        return (), ()
    opcode, operands_text = match.groups()
    opcode = opcode.lower()
    operands = [operand.strip() for operand in operands_text.split(",")]
    if not operands:
        return (), ()

    def reg_at(index):
        if index >= len(operands):
            return None
        found = VECTOR_REGISTER_RE.search(operands[index])
        return found.group(0).lower() if found else None

    destination = reg_at(0)
    if opcode.startswith(("vst",)):
        return (), ((destination,) if destination else ())
    if opcode.startswith(("vadd", "vsub", "vmul", "vmac", "vpack", "vsrs")):
        sources = tuple(register for register in (reg_at(i) for i in range(1, len(operands)))
                        if register is not None)
        return ((destination,) if destination else ()), sources
    if opcode.startswith(("vlda", "vldb", "vbcst", "vclr", "vmov", "vfloor")):
        return ((destination,) if destination else ()), ()
    return (), ()

def verify_register_aliases(disassembly, *, exemptions=(),
                            body_start="probe_body_begin", test_start="test_begin",
                            test_end="test_end", function_label="control_target"):
    """Reject test sources whose setup bits were last written by mixed instructions."""
    entry = disassembly.find(f"<{function_label}>:")
    body_label = disassembly.find(f"<{body_start}>:", entry)
    setup_end = disassembly.find(f"<{test_start}>:")
    if body_label < 0 or setup_end < 0 or setup_end <= body_label:
        raise ProbeCheckError(
            f"linked disassembly is missing {body_start}/{test_start} alias-check bounds")
    test_region, test_packets = _region_packets(disassembly, test_start, test_end)
    setup_packets = parse_packets(disassembly[body_label:setup_end])
    exemptions = set(exemptions)
    last_writer = {}
    for packet in setup_packets:
        for instruction in packet.text.split(";"):
            clean = instruction.strip()
            if not clean:
                continue
            destinations, _ = _vector_register_operands(clean)
            for destination in destinations:
                bits = _register_bits(destination)
                if not bits:
                    continue
                for bit in bits:
                    last_writer[bit] = clean

    for _, _, instruction in _instructions(test_packets):
        _, sources = _vector_register_operands(instruction)
        for source in sources:
            if (instruction, source) in exemptions:
                continue
            bits = _register_bits(source)
            if not bits:
                raise ProbeCheckError(f"cannot map vector/accumulator source {source}: {instruction}")
            missing = bits.difference(last_writer)
            if missing:
                raise ProbeCheckError(
                    f"setup does not initialize every physical bit of source {source}: {instruction}")
            writers = set(last_writer[bit] for bit in bits)
            if len(writers) > 1:
                examples = list(dict.fromkeys(writers))[:2]
                raise ProbeCheckError(
                    f"source {source} contains bits last written by multiple setup instructions "
                    f"({examples[0]} / {examples[1]}): {instruction}")

def _accesses(instruction):
    for regex in (MEMORY_RE, SCALAR_MEMORY_RE):
        match = regex.search(instruction)
        if match:
            yield match.group("op").lower(), match.group("ptr").lower(), _integer(match.group("offset"))
            return

def _update_pointer(instruction, pointers, shared_base):
    move = POINTER_MOV_RE.search(instruction)
    if move:
        destination, source = move.groups()
        if source not in pointers:
            pointers.pop(destination, None)
        else:
            pointers[destination] = pointers[source]
        return
    add = POINTER_ADD_RE.search(instruction)
    if add:
        pointer, immediate = add.groups()
        if pointer not in pointers:
            pointers.pop(pointer, None)
        else:
            pointers[pointer] += _integer(immediate)
        return
    absolute = POINTER_IMM_RE.search(instruction)
    if absolute:
        pointer, immediate = absolute.groups()
        pointers[pointer] = _integer(immediate) - shared_base

def verify_memory_accesses(disassembly, *, shared_base, protected_words=(0, 3),
                           vector_exemptions=(), initial_pointer_offsets=(),
                           start_label="probe_body_begin", end_label="probe_body_end",
                           function_label="control_target"):
    """Check all target-body addresses using linked straight-line pointer setup."""
    _, region_packets = _region_packets(disassembly, start_label, end_label)
    pointers = _pointer_state(disassembly, region_packets[0].address,
                              shared_base=shared_base,
                              initial_pointer_offsets=initial_pointer_offsets,
                              function_label=function_label)
    exemptions = set(vector_exemptions)
    for packet_index, packet in enumerate(region_packets):
        packet_instructions = [item.strip() for item in packet.text.split(";") if item.strip()]
        for instruction in packet_instructions:
            for operation, pointer, immediate in _accesses(instruction):
                is_vector = operation.startswith(("vlda", "vldb", "vst"))
                if is_vector and instruction in exemptions:
                    continue
                if pointer not in pointers:
                    raise ProbeCheckError(
                        f"cannot statically track {pointer} at target-body packet {packet_index}; "
                        "declare a case-specific exemption")
                effective_offset = pointers[pointer] + immediate
                reasons = []
                if is_vector:
                    if pointer == "p0":
                        reasons.append("vector access uses p0")
                    if immediate % 32 or effective_offset % 32:
                        reasons.append(
                            f"effective byte offset {effective_offset} is not 32-byte aligned")

                if operation.startswith(("st", "vst")):
                    byte_count = {"st.s8": 1, "st.s16": 2}.get(
                        operation, 32 if is_vector else 4)
                    if is_vector:
                        # §1.2.1 defines alias windows and measured accesses but
                        # does not specify unaligned-vector write footprint. Check
                        # both the exact block and the hardware-rounded block.
                        rounded_start = effective_offset // 32 * 32
                        ranges = ((effective_offset, effective_offset + byte_count - 1),
                                  (rounded_start, rounded_start + byte_count - 1))
                    else:
                        ranges = ((effective_offset, effective_offset + byte_count - 1),)
                    touched = set()
                    for first_byte, last_byte in ranges:
                        touched.update(range(first_byte // 4, last_byte // 4 + 1))
                    protected = touched.intersection(protected_words)
                    if protected:
                        words = ", ".join(str(word) for word in sorted(protected))
                        reasons.append(f"may overwrite protected shared word(s) {words}")
                if reasons:
                    raise ProbeCheckError(f"{'; '.join(reasons)}: {instruction}")
        # VLIW instructions in a packet use the pointer values from before that
        # packet. Apply straight-line pointer updates only for the next packet.
        for instruction in packet_instructions:
            _update_pointer(instruction, pointers, shared_base)

def verify_control_flow(disassembly, *, delay_packets=5):
    """Check delay slots, loop alignment and setup distance in the test body."""
    _, region_packets = _region_packets(disassembly, "test_begin", "test_end")
    instructions = list(_instructions(region_packets))
    packet_text = [packet.text.lower() for packet in region_packets]
    for packet_index, _, instruction in instructions:
        if not CONTROL_RE.search(instruction):
            continue
        if packet_index + delay_packets >= len(region_packets):
            raise ProbeCheckError("test region ends inside a control-transfer delay window")
        delay = packet_text[packet_index + 1:packet_index + delay_packets + 1]
        if any(CONTROL_RE.search(text) for text in delay):
            raise ProbeCheckError("control transfer appears inside another transfer's delay slots")

    if any(re.search(r"\bjl\b", instruction, re.IGNORECASE)
           for _, _, instruction in instructions):
        saved_link_registers = set()
        restored_link_registers = set()
        for _, _, instruction in instructions:
            if re.search(r"\bjl\b", instruction, re.IGNORECASE) and not saved_link_registers:
                raise ProbeCheckError("test body must save lr before its first jl")
            save = LINK_SAVE_RE.search(instruction)
            restore = LINK_RESTORE_RE.search(instruction)
            if save:
                saved_link_registers.add(save.group(1).lower())
            if restore and restore.group(1).lower() in saved_link_registers:
                restored_link_registers.add(restore.group(1).lower())
            if re.search(r"\bret\b", instruction, re.IGNORECASE) and not restored_link_registers:
                raise ProbeCheckError("test body returns without restoring a saved lr")
        if not saved_link_registers or not restored_link_registers:
            raise ProbeCheckError("test body with jl must save and restore lr")

    addresses = {packet.address: packet for packet in parse_packets(disassembly)}
    loop_writes = []
    for packet in parse_packets(disassembly):
        for instruction in packet.text.split(";"):
            match = LOOP_WRITE_RE.search(instruction)
            if match:
                register, immediate = match.groups()
                loop_writes.append((register.lower(), packet.address, _integer(immediate)))
    ls = [item for item in loop_writes if item[0] == "ls"]
    le = [item for item in loop_writes if item[0] == "le"]
    lc = [item for item in loop_writes if item[0] == "lc"]
    if (ls or le) and not all((ls, le, lc)):
        raise ProbeCheckError("loop setup must write ls, le, and lc")
    if ls and le and lc:
        ls_target, le_target = ls[-1][2], le[-1][2]
        if ls_target % 16 or le_target % 16:
            raise ProbeCheckError("ls and le targets must both be 16-byte aligned")
        loop_end = addresses.get(le_target)
        if loop_end is None:
            raise ProbeCheckError("le target does not name a linked packet start")
        for register, setup_address, _ in (ls[-1], le[-1], lc[-1]):
            # §4.4.3's measured 2-byte-NOP thresholds are 70 bytes for lc and
            # 74 bytes for le. Use 112 bytes (seven 16-byte addresses) as a
            # project-selected margin for packet mixes that need more distance.
            # Measure from the setup packet start to the le packet start.
            if loop_end.address - setup_address < ZOL_SETUP_MIN_BYTES:
                raise ProbeCheckError(f"{register} setup is less than 112 bytes from le target")

def verify_all_delay_slots(disassembly, *, delay_packets=5):
    """Check every linked return and branch has complete, transfer-free slots."""
    packets = parse_packets(disassembly)
    for index, packet in enumerate(packets):
        transfers = [instruction.strip() for instruction in packet.text.split(";")
                     if CONTROL_RE.search(instruction)]
        if not transfers:
            continue
        delay = packets[index + 1:index + delay_packets + 1]
        if len(delay) != delay_packets:
            raise ProbeCheckError(
                f"control transfer at 0x{packet.address:x} lacks {delay_packets} delay packets")
        if any(CONTROL_RE.search(item.text) for item in delay):
            raise ProbeCheckError(
                f"control transfer appears inside delay slots after 0x{packet.address:x}")

def verify_sentinel_words(words, *, initial_image, allowed_words):
    allowed = set(allowed_words)
    bad = [(index, value) for index, value in enumerate(words)
           if index not in allowed and value != initial_image[index]]
    if bad:
        index, value = bad[0]
        raise ProbeCheckError(
            f"unreported output word {index} changed to 0x{value:08x} "
            f"(expected shared initializer 0x{initial_image[index]:08x})")

def require_completion_marker(words, marker, *, word=3):
    if words[word] != marker:
        raise ProbeCheckError(f"completion marker missing: observed 0x{words[word]:08x}")


def verify_gate_lock_binding(physical_mlir, target_disassembly, observer_disassembly):
    """Freeze the gate lock binding and issuer-relative encodings for this image."""
    if not re.search(r'aie\.lock\(%tile_0_2,\s*15\) \{init = 0 : i32, sym_name = "observer_gate"', physical_mlir):
        raise ProbeCheckError("observer gate lock 15 is undeclared or initialized incorrectly")
    if not re.search(r'use_lock\(%observer_gate[^\n]*Release', physical_mlir):
        raise ProbeCheckError("observer does not release its MLIR-bound gate lock")
    if not re.search(r'\bacq\s+#0x3f\b', target_disassembly, re.I):
        raise ProbeCheckError("target gate acquire encoding is not #0x3f")
    if not re.search(r'\brel\s+#0xf\b', observer_disassembly, re.I):
        raise ProbeCheckError("observer gate release encoding is not #0xf")
