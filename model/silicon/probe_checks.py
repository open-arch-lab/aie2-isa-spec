"""Static safety checks shared by bounded-observer probe runners."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path


class ProbeCheckError(ValueError):
    pass


PACKET_RE = re.compile(r"^\s*([0-9a-f]+): ((?:[0-9a-f]{2} )+)\s*(.*?)\s*$")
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


def _pointer_state(disassembly, before_address, *, shared_base, initial_pointer_offsets=()):
    """Track straight-line pointer aliases from the target function entry."""
    entry = disassembly.find("<control_target>:")
    if entry < 0:
        raise ProbeCheckError("linked disassembly is missing control_target")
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
                           start_label="probe_body_begin", end_label="probe_body_end"):
    """Check all target-body addresses using linked straight-line pointer setup."""
    _, region_packets = _region_packets(disassembly, start_label, end_label)
    pointers = _pointer_state(disassembly, region_packets[0].address,
                              shared_base=shared_base,
                              initial_pointer_offsets=initial_pointer_offsets)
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


def verify_sentinel_words(words, *, initial_image, allowed_words):
    allowed = set(allowed_words)
    bad = [(index, value) for index, value in enumerate(words)
           if index not in allowed and value != initial_image[index]]
    if bad:
        index, value = bad[0]
        raise ProbeCheckError(
            f"unreported output word {index} changed to 0x{value:08x} "
            f"(expected shared initializer 0x{initial_image[index]:08x})")


def require_completion_marker(words, marker):
    if words[3] != marker:
        raise ProbeCheckError(f"completion marker missing: observed 0x{words[3]:08x}")


def self_test(real_disassembly_path=None, *, shared_base=None):
    """Replay synthetic hazards and one failure from a checked-in linked excerpt."""
    checks = 0

    def expect_error(label, function):
        nonlocal checks
        try:
            function()
        except ProbeCheckError:
            checks += 1
        else:
            raise AssertionError(f"self-test did not reject historical pattern: {label}")

    expect_error("missing compiler environment", lambda: require_environment({}))
    expect_error("missing Peano environment", lambda: require_environment(
        {"MLIR_AIE_INSTALL_DIR": "/toolchain/mlir-aie"}))
    expect_error("misaligned MLIR buffer", lambda: physical_buffer_bases(
        '%shared = aie.buffer(%tile) {address = 16385 : i32, sym_name = "shared"}'))
    expect_error("nonzero objectfifo fixture", lambda: require_zero_fixture(bytes([0, 1])))
    expect_error("vector access through p0", lambda: verify_memory_accesses(
        "00000000 <control_target>:\n00000000 <probe_body_begin>:\n"
        "00000000: 00 00 00 00 vlda wl0, [p0, #0]\n"
        "00000004 <probe_body_end>:\n", shared_base=0x70000))
    expect_error("vector misalignment", lambda: verify_memory_accesses(
        "00000000 <control_target>:\n"
        "00000000: 00 00 00 00 mov p5, p3\n"
        "00000004: 00 00 00 00 padda [p5], #16\n"
        "00000008 <probe_body_begin>:\n"
        "00000008: 00 00 00 00 vst wl0, [p5, #0]\n"
        "0000000c <probe_body_end>:\n", shared_base=0x70000))
    expect_error("protected handshake store", lambda: verify_memory_accesses(
        "00000000 <control_target>:\n00000000 <probe_body_begin>:\n"
        "00000000: 00 00 00 00 st r4, [p3, #0]\n"
        "00000004 <probe_body_end>:\n", shared_base=0x70000))
    expect_error("nested delay transfer", lambda: verify_control_flow(
        "00000000 <test_begin>:\n00000000: 00 00 00 00 j #0x20\n"
        "00000004: 00 00 00 00 nop\n00000008: 00 00 00 00 ret lr\n"
        "0000000c: 00 00 00 00 nop\n00000010: 00 00 00 00 nop\n"
        "00000014: 00 00 00 00 nop\n00000018: 00 00 00 00 nop\n"
        "0000001c <test_end>:\n"))
    expect_error("incomplete delay slots", lambda: verify_control_flow(
        "00000000 <test_begin>:\n00000000: 00 00 00 00 j #0x20\n"
        "00000004: 00 00 00 00 nop\n00000008 <test_end>:\n"))
    expect_error("unaligned le setup", lambda: verify_control_flow(
        "00000000 <control_target>:\n"
        "00000000: 00 00 00 00 movxm ls, #0x10\n"
        "00000004: 00 00 00 00 movxm le, #0x24\n"
        "00000008 <test_begin>:\n00000008: 00 00 00 00 nop\n"
        "0000000c <test_end>:\n00000010: 00 00 00 00 nop\n"
        "00000024: 00 00 00 00 nop\n"))
    expect_error("unaligned ls setup", lambda: verify_control_flow(
        "00000000 <control_target>:\n"
        "00000000: 00 00 00 00 movxm ls, #0x12\n"
        "00000004: 00 00 00 00 movxm le, #0x20\n"
        "00000008 <test_begin>:\n00000008: 00 00 00 00 nop\n"
        "0000000c <test_end>:\n00000010: 00 00 00 00 nop\n"
        "00000020: 00 00 00 00 nop\n"))
    expect_error("loop setup too close to le", lambda: verify_control_flow(
        "00000000 <control_target>:\n"
        "00000000: 00 00 00 00 movxm ls, #0x20\n"
        "00000004: 00 00 00 00 movxm le, #0x20\n"
        "00000008: 00 00 00 00 movx lc, #3\n"
        "0000000c <test_begin>:\n0000000c: 00 00 00 00 nop\n"
        "00000010 <test_end>:\n00000014: 00 00 00 00 nop\n"
        "00000020: 00 00 00 00 nop\n"))
    expect_error("loop setup missing lc", lambda: verify_control_flow(
        "00000000 <control_target>:\n"
        "00000000: 00 00 00 00 movxm ls, #0x80\n"
        "00000004: 00 00 00 00 movxm le, #0x80\n"
        "00000008 <test_begin>:\n00000008: 00 00 00 00 nop\n"
        "0000000c <test_end>:\n00000080: 00 00 00 00 nop\n"))
    expect_error("jl without lr preservation", lambda: verify_control_flow(
        "00000000 <test_begin>:\n00000000: 00 00 00 00 jl #0x20\n"
        "00000004: 00 00 00 00 nop\n00000008: 00 00 00 00 nop\n"
        "0000000c: 00 00 00 00 nop\n00000010: 00 00 00 00 nop\n"
        "00000014: 00 00 00 00 nop\n00000018 <test_end>:\n"))
    expect_error("jl before lr save", lambda: verify_control_flow(
        "00000000 <test_begin>:\n00000000: 00 00 00 00 jl #0x20\n"
        "00000004: 00 00 00 00 mov r9, lr\n00000008: 00 00 00 00 nop\n"
        "0000000c: 00 00 00 00 nop\n00000010: 00 00 00 00 nop\n"
        "00000014: 00 00 00 00 nop\n00000018: 00 00 00 00 ret lr\n"
        "0000001c: 00 00 00 00 nop\n00000020: 00 00 00 00 nop\n"
        "00000024: 00 00 00 00 nop\n00000028: 00 00 00 00 nop\n"
        "0000002c: 00 00 00 00 nop\n00000030: 00 00 00 00 nop\n"
        "00000034: 00 00 00 00 nop\n00000038: 00 00 00 00 nop\n"
        "0000003c <test_end>:\n"))
    expect_error("ret without restoring lr", lambda: verify_control_flow(
        "00000000 <test_begin>:\n00000000: 00 00 00 00 mov r9, lr\n"
        "00000004: 00 00 00 00 jl #0x30\n00000008: 00 00 00 00 nop\n"
        "0000000c: 00 00 00 00 nop\n00000010: 00 00 00 00 nop\n"
        "00000014: 00 00 00 00 nop\n00000018: 00 00 00 00 nop\n"
        "0000001c: 00 00 00 00 ret lr\n00000020: 00 00 00 00 nop\n"
        "00000024: 00 00 00 00 nop\n00000028: 00 00 00 00 nop\n"
        "0000002c: 00 00 00 00 nop\n00000030: 00 00 00 00 nop\n"
        "00000034: 00 00 00 00 nop\n00000038: 00 00 00 00 nop\n"
        "0000003c <test_end>:\n"))
    expect_error("unreported changed output", lambda: verify_sentinel_words(
        [0xDEADBEEF, 0x12345678], initial_image=[0xDEADBEEF, 0xDEADBEEF],
        allowed_words=()))
    expect_error("missing completion marker", lambda: require_completion_marker(
        [0, 0, 0, 0], 0xB10B0001))

    if real_disassembly_path is None:
        real_disassembly_path = SELF_TEST_DISASSEMBLY
        if shared_base is None:
            metadata = json.loads(SELF_TEST_METADATA.read_text())
            shared_base = int(metadata["shared_base"], 0)
    if shared_base is None:
        raise ProbeCheckError("self-test disassembly requires its shared-buffer base")
    real_disassembly = Path(real_disassembly_path).read_text()
    try:
        verify_memory_accesses(real_disassembly, shared_base=shared_base)
    except ProbeCheckError as exc:
        diagnostic = str(exc)
        required = ("vector access uses p0", "not 32-byte aligned",
                    "protected shared word(s) 0", "vst")
        if not all(item in diagnostic for item in required):
            raise AssertionError(
                f"real linked.dis did not report all expected hazards: {diagnostic}") from exc
        checks += 1
    else:
        raise AssertionError("real linked.dis did not reject the unsafe setup vector store")
    return checks

