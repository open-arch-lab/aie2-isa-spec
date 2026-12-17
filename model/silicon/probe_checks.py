"""Static safety checks shared by bounded-observer probe runners."""

from __future__ import annotations

from functools import lru_cache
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
    # Do not stop at an inner ret. In mixed C++/assembly images, linked
    # call targets also delimit compiled functions surrounding the asm.
    labels = {m[1]: m.start() for m in re.finditer(r"^[ \t]*[0-9a-f]+ <([^>]+)>:", disassembly, re.M)}
    boundaries = set(function_names) | {"_main_init", "main"}
    # A generated main may also invoke a C++ kernel beside the assembly.
    if "main" in labels:
        main_end = min((labels[n] for n in boundaries if n in labels and
                        labels[n] > labels["main"]), default=len(disassembly))
        main_body = disassembly[labels["main"]:main_end]
        calls = re.findall(r"\bjl\s+#[^\n]*\n\s*[0-9a-f]+:\s+R_AIE_\d+\s+([\w.$]+)", main_body)
        boundaries.update(name for name in calls if not name.startswith("."))
    starts = sorted(labels[n] for n in boundaries if n in labels)
    result = {}
    for name in function_names:
        if name not in labels:
            raise ProbeCheckError(f"linked disassembly is missing function {name}")
        start = labels[name]
        end = next((pos for pos in starts if pos > start), len(disassembly))
        result[name] = disassembly[start:end]
    return result


def _packet_instructions(region):
    for line in region.splitlines():
        match = PACKET_RE.match(line)
        if match:
            yield from (part.strip() for part in match.group(3).split(";") if part.strip())


def _written_registers(instruction):
    """Include implicit LR and post-increment pointer writes."""
    opcode, _, operands = " ".join(instruction.lower().split()).partition(" ")
    if opcode == "jl":
        yield "lr"
        return
    if opcode.startswith(("padda", "paddb", "padds", "lda", "ldb", "st", "vld", "vst")):
        update = re.search(r"\[(p\d+)\],", operands)
        if update:
            yield update[1]
    if opcode.split(".")[0] in {"st", "vst", "rel", "acq", "j", "jz", "jnz", "ret"}:
        return
    dest = operands.partition(",")[0]
    if re.fullmatch(r"(?:r\d+|p\d+|lr)(?::r\d+)?", dest):
        yield from dest.split(":")


def _stack_slots(instructions, opcode, register):
    pattern = re.compile(
        rf"\b{opcode}\s+{re.escape(register)}\s*,\s*\[sp,\s*#(-?(?:0x[0-9a-f]+|\d+))\]",
        re.I)
    return [(index, int(match.group(1), 0))
            for index, instruction in enumerate(instructions)
            if (match := pattern.search(instruction))]


def verify_stack_frames(disassembly, function_names, *, baseline=None, context=()):
    """Peano grows SP upwards. Each save must be inside an active frame."""
    adjust = re.compile(r"padd[ab]\s+\[sp\],\s*#(-?(?:0x[0-9a-f]+|\d+))", re.I)
    slot = re.compile(r"\[sp,\s*#(-?(?:0x[0-9a-f]+|\d+))\]", re.I)
    for function, region in _function_regions(disassembly, function_names).items():
        frame = 0
        unframed = []
        for instruction in _packet_instructions(region):
            if match := adjust.fullmatch(instruction):
                amount = int(match[1], 0)
                if frame:
                    if amount != -frame:
                        raise ProbeCheckError(f"{function} exit SP adjustment must be {-frame}, found {amount}")
                    frame = 0
                elif amount <= 0 or amount % 32:
                    raise ProbeCheckError(f"{function} SP allocation must be a positive multiple of 32, found {amount}")
                else:
                    frame = amount
            elif match := slot.search(instruction):
                offset = int(match[1], 0)
                if not frame:
                    unframed.append(" ".join(instruction.split()))
                elif not -frame <= offset < 0:
                    raise ProbeCheckError(f"{function} SP slot offset {offset} outside {-frame}..-1")
            elif re.search(r"\[sp\b|^\w+\s+sp,", instruction, re.I):
                raise ProbeCheckError(f"{function} unsupported SP operation: {instruction}")
        if frame:
            raise ProbeCheckError(f"{function} unbalanced SP adjustments, missing {-frame}")
        if unframed and (baseline or {}).get((*context, function, "sp")) != tuple(unframed):
            raise ProbeCheckError(f"{function} SP access outside a frame: {unframed}")


def _csr_violations(disassembly, function_names, callee_saved):
    """Require modified AIE2 callee-saved registers to be saved and restored."""
    for function, region in _function_regions(disassembly, function_names).items():
        instructions = list(_packet_instructions(region))
        writes = {register: [] for register in callee_saved}
        for index, instruction in enumerate(instructions):
            for register in _written_registers(instruction):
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
                # Absolute call destinations differ across tiles.
                writes_to_reg = (" ".join(instructions[i].split()) for i in write_positions)
                yield function, register, tuple(re.sub(r"^jl #0x[0-9a-f]+$", "jl #target", ins)
                                                for ins in writes_to_reg)


_ABI_REPAIR = "改用 r0–r15/p0–p5，或入口 padda [sp], #N 保存、出口恢复"


def verify_callee_saved_registers(disassembly, function_names, callee_saved=AIE2_CALLEE_SAVED,
                                  *, baseline=None, context=()):
    verify_stack_frames(disassembly, function_names, baseline=baseline, context=context)
    errors = []
    for function, register, writes in _csr_violations(disassembly, function_names, callee_saved):
        if baseline and baseline.get((*context, function, register)) == writes:
            continue
        errors.append(f"function {function} modifies callee-saved register {register} "
                      "without matching entry save and exit restore")
    if errors:
        raise ProbeCheckError("\n".join(errors))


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
            if any(register in _written_registers(item)
                   for item in instructions[last_call + 1:index]):
                raise ProbeCheckError(
                    f"main lock release register {register} is overwritten after its last jl")


def assembly_functions(assembly, disassembly):
    """Match typed or exported symbols against this ELF (.if can omit functions)."""
    declared = re.findall(
        r"^\s*\.(?:type\s+([\w.$]+)\s*,\s*[@%]function|glob(?:l|al)\s+([\w.$]+))",
        assembly, re.M)
    linked = set(re.findall(r"^\s*[0-9a-f]+ <([^>]+)>:", disassembly, re.M))
    names = tuple(dict.fromkeys(a or b for a, b in declared if (a or b) in linked))
    if not names:
        raise ProbeCheckError("no hand-written function found in linked disassembly")
    return names


@lru_cache(maxsize=1)
def _abi_baseline():
    entries = json.loads((Path(__file__).parent / "tests" / "abi_baseline.json").read_text())
    baseline = {}
    for entry in entries:
        for case in entry["cases"]:
            for reg, writes in entry["writes"].items():
                key = (entry["runner"], case, entry["function"], reg)
                if key in baseline or not entry["reason"].strip():
                    raise ProbeCheckError(f"invalid ABI baseline entry {key}")
                baseline[key] = tuple(writes)
    return baseline


def verify_linked_abi(runner, source, disassembly, *, case=None):
    """Check all hand-written functions, including copies linked on other tiles."""
    runner = Path(runner).stem
    source = Path(source)
    case = case or source.parent.name
    names = assembly_functions(source.read_text(), disassembly)
    baseline = _abi_baseline()
    try:
        verify_callee_saved_registers(disassembly, names, baseline=baseline, context=(runner, case))
        verify_rel_value_after_calls(disassembly, callee_names=names)
    except ProbeCheckError as exc:
        raise ProbeCheckError(f"{runner}/{case}: {exc}. {_ABI_REPAIR}") from exc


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


def _macro_condition(expression, parameters):
    def replace_parameter(match):
        value = parameters.get(match.group(1))
        if value is None:
            return match.group(0)
        try:
            return str(int(value, 0))
        except ValueError:
            return match.group(0)

    expression = re.sub(r"\\([a-z][a-z0-9]*)", replace_parameter,
                        expression, flags=re.IGNORECASE).strip()
    comparison = re.fullmatch(
        r"(-?(?:0x[0-9a-f]+|[0-9]+))\s*(==|!=|<=|>=|<|>)\s*"
        r"(-?(?:0x[0-9a-f]+|[0-9]+))", expression, re.IGNORECASE)
    if comparison:
        left, operator, right = comparison.groups()
        left, right = int(left, 0), int(right, 0)
        return {
            "==": left == right, "!=": left != right, "<=": left <= right,
            ">=": left >= right, "<": left < right, ">": left > right,
        }[operator]
    try:
        return bool(int(expression, 0))
    except ValueError:
        return None


def _macro_mov_parameters(assembly):
    macros = {}
    active_macro = None
    for line in assembly.splitlines():
        definition = re.match(r"^\s*\.macro\s+(\w+)(?:\s+(.*))?$", line,
                              re.IGNORECASE)
        if definition:
            name, parameter_text = definition.groups()
            parameters = []
            for item in (parameter_text or "").split(","):
                item = item.strip()
                if not item:
                    continue
                parameter, separator, default = item.partition("=")
                parameters.append((parameter.strip().lower(),
                                   default.strip() if separator else None))
            active_macro = (name.lower(), parameters, [])
            continue
        if active_macro is not None and re.match(r"^\s*\.endm\b", line,
                                                re.IGNORECASE):
            name, parameters, body = active_macro
            macros[name] = (parameters, body)
            active_macro = None
            continue
        if active_macro is not None:
            active_macro[2].append(line)
    return macros


def _verify_macro_mov_ranges(assembly, invocations):
    macros = _macro_mov_parameters(assembly)
    for line in invocations.splitlines():
        call = re.match(r"^\s*(\w+)\s+(.+?)\s*$", line)
        if not call or call.group(1).lower() not in macros:
            continue
        name, argument_text = call.groups()
        formal, body = macros[name.lower()]
        values = {parameter: default for parameter, default in formal}
        for (parameter, _), argument in zip(formal, argument_text.split(",")):
            values[parameter] = argument.strip()

        conditions = []
        for body_line in body:
            directive = re.match(r"^\s*\.if\s+(.+)$", body_line, re.IGNORECASE)
            if directive:
                conditions.append((_macro_condition(directive.group(1), values), False))
                continue
            if re.match(r"^\s*\.else\b", body_line, re.IGNORECASE):
                if conditions:
                    condition, in_else = conditions[-1]
                    conditions[-1] = (condition, not in_else)
                continue
            if re.match(r"^\s*\.endif\b", body_line, re.IGNORECASE):
                if conditions:
                    conditions.pop()
                continue
            active = all((not condition if in_else else condition)
                         for condition, in_else in conditions if condition is not None)
            match = MOV_PARAMETER_RE.match(body_line)
            if not match or not active:
                continue
            parameter = match.group("parameter").lower()
            value = values.get(parameter)
            if value is None:
                continue
            try:
                immediate = int(value, 0)
            except ValueError:
                continue
            if not -512 <= immediate <= 511:
                raise ProbeCheckError(
                    f"probe.s macro {name}: mov {match.group('register')}, #{value} "
                    "is outside simm10 [-512, 511]; use movxm for the intended constant")


def verify_mov_immediate_ranges(assembly, macro_invocations=""):
    """Check literal and macro-substituted MOV immediates against ISA §3 simm10."""
    for match in MOV_IMMEDIATE_RE.finditer(assembly):
        immediate = int(match.group("immediate"), 0)
        if not -512 <= immediate <= 511:
            line = assembly.count("\n", 0, match.start()) + 1
            register = match.group("register")
            raise ProbeCheckError(
                f"probe.s:{line}: mov {register}, #{match.group('immediate')} is outside "
                "simm10 [-512, 511]; use movxm for the intended constant")
    _verify_macro_mov_ranges(assembly, macro_invocations)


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


LOCK_DECL_RE = re.compile(
    r"%(?P<symbol>[\w.$-]+)\s*=\s*aie\.lock\(%tile_(?P<column>\d+)_(?P<row>\d+),\s*"
    r"(?P<lock_id>\d+)\)\s*\{init\s*=\s*(?P<initial>\d+)\s*: i32,\s*"
    r"sym_name\s*=\s*\"(?P<name>[^\"]+)\""
)
USE_LOCK_RE = re.compile(r"aie\.use_lock\(%(?P<symbol>[\w.$-]+),\s*(?P<action>\w+)")
LOCK_INSTRUCTION_RE = re.compile(
    r"\b(?P<operation>acq|rel)(?:\.cond)?\s+#(?:0x)?(?P<lock_id>[0-9a-f]+)\b",
    re.IGNORECASE,
)


def verify_observer_start(physical_mlir):
    """Require the observer to consume the host start token before releasing the gate."""
    observer_core = physical_mlir.partition("aie.core(%tile_0_3)")[2].partition("aie.end")[0]
    start_acquire = observer_core.find("aie.use_lock(%start__cons__conslock0, AcquireGreaterEqual,")
    gate_release = observer_core.find("aie.use_lock(%observer_gate, Release,")
    if not 0 <= start_acquire < gate_release:
        raise ProbeCheckError("observer must acquire start before releasing observer_gate")

    start_release = observer_core.find("aie.use_lock(%start__cons__prodlock0, Release,")
    snapshot = observer_core.find("func.call @p06_observe(")
    if not gate_release < snapshot < start_release:
        raise ProbeCheckError("observer must release start after its snapshot")

    sequence = physical_mlir.partition("aie.runtime_sequence")[2].partition(
        "aie.shim_dma_allocation")[0]
    start_dma = re.search(r"aiex\.npu\.dma_memcpy_nd\([^\n]*metadata = @start__shim_alloc\b",
                          sequence)
    bus_rows = set(re.findall(
        r"aiex\.npu\.maskwrite32\(%c204856_i32, %c1_i32, %c1_i32\)"
        r" \{column = 0 : i32, row = ([23]) : i32\}", sequence[:start_dma.start()]
        if start_dma else ""))
    if bus_rows != {"2", "3"}:
        raise ProbeCheckError("both processor buses must be enabled before the start DMA")


def verify_p06_stream_route(physical_mlir):
    """Trace the three independent circuits at the two compute tiles."""
    def routes(row):
        body = physical_mlir.partition(f"aie.switchbox(%tile_0_{row}) {{")[2].partition("}")[0]
        edges = re.findall(r"aie\.connect<(\w+) : (\d+), (\w+) : (\d+)>", body)
        sources = {(a, i): (b, j) for a, i, b, j in edges}
        if len(edges) != 3 or len(sources) != 3 or len(set(sources.values())) != 3:
            raise ProbeCheckError(f"missing or conflicting circuits on tile (0,{row})")
        return sources

    observer, target = routes(3), routes(2)
    for port, dest in (("Core", "Core"), ("DMA", "South")):
        direction, channel = observer.get((port, "0"), (None, None))
        endpoint = target.get(("North", channel))
        if (direction != "South" or not endpoint or endpoint[0] != dest
                or (port == "Core" and endpoint[1] != "0")):
            raise ProbeCheckError(f"broken observer {port} circuit to target {dest}")
    if not any(a == "South" and b == "North" and observer.get(("South", j)) == ("DMA", "0")
               for (a, _), (b, j) in target.items()):
        raise ProbeCheckError("missing independent start circuit to observer DMA")


def _stream_packets(disassembly):
    return [" ".join(packet.text.lower().split()) for packet in parse_packets(disassembly)]


def _single_packet(packets, text):
    if packets.count(text) != 1:
        raise ProbeCheckError(f"expected exactly one packet '{text}'")
    return packets.index(text)


def _verify_p06_sender(observer, vector, payload):
    # Both ELFs contain the complete assembly object. Exclude the unused target.
    body = observer.partition("<p06_mutate_body_begin>:")[2].partition("<p06_mutate_body_end>:")[0]
    packets = _stream_packets(body)
    store = _single_packet(packets, "vst wl1, [p5, #0x20]" if vector else
                           "st r8, [p0, #32]")
    send = _single_packet(packets, "mov ms, r9")
    if send <= store:
        raise ProbeCheckError("observer must send after the source rewrite")
    if packets[store + 1:send] != ["nop"] * 8 + [f"movxm r9, #{payload:#x}"]:
        raise ProbeCheckError("expected eight drain packets and the case tag before MS")


def verify_p06_stream(physical_mlir, target, observer, *, vector, control, payload):
    verify_p06_stream_route(physical_mlir)
    _verify_p06_sender(observer, vector, payload)
    # Count operations on the executed side of each ELF, including the wrappers.
    for dis, symbol, expected in (
        (target, "p06_probe", ["mov.nb r9, ss", "mov r7, ss"]),
        (observer, "p06_observer_mutate", ["mov ms, r9"]),
    ):
        main, _, functions = dis.partition("<p06_probe>:")
        if len(re.findall(rf"R_AIE_\d+\s+{symbol}\b", main)) != 1:
            raise ProbeCheckError(f"expected one call to {symbol}")
        probe, _, helpers = functions.partition("<p06_observer_delay>:")
        executed = main + (probe if symbol == "p06_probe" else helpers)
        ops = [op for op in _stream_packets(executed) if re.search(r"\b(ss|ms)\b", op)]
        if ops != expected:
            raise ProbeCheckError(f"unexpected stream operations for {symbol}: {ops}")

    packets = _stream_packets(target.partition("<p06_probe>:")[2].partition("<probe_body_end>:")[0])
    gate = _single_packet(packets, "acq #0x3f, r4")
    entry_reads = [i for i, packet in enumerate(packets) if packet == "mov r5, srss0"]
    if len(entry_reads) != 2:
        raise ProbeCheckError("expected entry and post-read srSS0 snapshots")
    entry_status, status = entry_reads
    entry_save = _single_packet(packets, "st r5, [p7, #36]")
    empty = _single_packet(packets, "mov.nb r9, ss")
    save = _single_packet(packets, "st r5, [p7, #28]")
    start = _single_packet(packets, "lda.tm r10, [p2]")
    stop = _single_packet(packets, "st r12, [p7, #12]")
    read = _single_packet(packets, "mov r7, ss")
    tag = _single_packet(packets, "st r7, [p7, #32]")
    done = _single_packet(packets, "st r8, [p7, #0]")
    if not (entry_status + 8 <= entry_save < empty and gate + 5 <= empty
            and empty + 8 <= status and status + 8 <= save < start):
        raise ProbeCheckError("unsafe gate, nonblocking SS or srSS0 spacing")
    if not (start < stop < tag < done and read + 7 <= tag and
            (stop < read if control else start < read < stop)):
        raise ProbeCheckError("SS read or payload store outside its intended window")

    snapshot = observer.partition("<p06_observer_memory_begin>:")[2].partition(
        "<p06_observer_memory_end>:")[0]
    if not re.search(r"\bvlda\s+wl1,\s*\[p5,\s*#(?:0xc0|192)\]", snapshot,
                     re.IGNORECASE):
        raise ProbeCheckError("observer snapshot does not cover shared words 48–55")


def verify_p06_tlast(physical_mlir, target, observer, *, tlast, payload):
    verify_p06_stream_route(physical_mlir)
    target_main, _, target_functions = target.partition("<p06_probe>:")
    if len(re.findall(r"R_AIE_\d+\s+p06_probe\b", target_main)) != 1:
        raise ProbeCheckError("expected one call to p06_probe")
    target_body = target_functions.partition("<probe_body_end>:")[0]
    target_packets = _stream_packets(target_body)
    target_stream = [op for op in target_packets if re.search(r"\b(ss|ms)\b", op)]
    if target_stream != ["mov r7, ss", "mov.nb r10, ss", "mov.nb r11, ss"]:
        raise ProbeCheckError(f"TLAST probe must read exactly one blocking and two empty words: {target_stream}")
    if target_packets.count("mov r5, srss0") != 4:
        raise ProbeCheckError("TLAST probe needs entry plus three srSS0 snapshots")
    required = ("st r5, [p7, #36]", "st r7, [p7, #40]", "st r5, [p7, #44]",
                "st r5, [p7, #48]", "st r5, [p7, #52]")
    positions = [_single_packet(target_packets, packet) for packet in required]
    reads = [target_packets.index("mov r7, ss"), target_packets.index("mov.nb r10, ss"),
             target_packets.index("mov.nb r11, ss")]
    status_reads = [i for i, packet in enumerate(target_packets) if packet == "mov r5, srss0"]
    if not (status_reads[0] + 8 <= positions[0] < reads[0]
            and reads[0] + 8 <= positions[1] < status_reads[1]
            and status_reads[1] + 8 <= positions[2] < reads[1]
            and reads[1] + 8 <= status_reads[2] < positions[3]
            and positions[3] + 8 <= reads[2] < status_reads[3]
            and status_reads[3] + 8 <= positions[4]):
        raise ProbeCheckError("TLAST status stores are out of order")

    observer_main, _, observer_functions = observer.partition("<p06_probe>:")
    if len(re.findall(r"R_AIE_\d+\s+p06_observer_mutate\b", observer_main)) != 1:
        raise ProbeCheckError("expected one call to p06_observer_mutate")
    sender_body = observer_functions.partition("<p06_observer_delay>:")[2].partition(
        "<p06_observe>:")[0]
    sender_packets = _stream_packets(sender_body)
    ms_ops = [op for op in sender_packets if re.search(r"\bms\b", op)]
    expected_ms = "mov.tlast ms, r9" if tlast else "mov ms, r9"
    if ms_ops != [expected_ms]:
        raise ProbeCheckError(f"expected one {expected_ms} packet, found {ms_ops}")
    if _single_packet(sender_packets, f"movxm r9, #{payload:#x}") >= _single_packet(sender_packets, expected_ms):
        raise ProbeCheckError("TLAST payload setup must precede the single stream send")


def verify_p06_stage(target, *, vector, stall, control, j):
    packets = _stream_packets(target.partition("<test_begin>:")[2].partition("<test_end>:")[0])
    load = "vlda wl0, [p5, #0x20]" if vector else "lda r6, [p5, #32]"
    store = "vst wl0, [p6, #0x0]" if vector else "st r6, [p6, #0]"
    wait = "nop" if control else ("acq #0x3e, r4" if stall == "lock" else "mov r7, ss")
    if j == 0 and stall == "lock" and not control and not vector:
        expected = [f"{load}; acq #0x3e, r4"] + ["nop"] * 7 + [store]
    else:
        expected = [wait] + ["nop"] * (j - 1) + [load] + ["nop"] * 7 + [store]
    if packets != expected:
        raise ProbeCheckError(f"unexpected stop-to-load sequence: {packets}")
    if stall == "lock" and not control and 1 <= j <= 3:
        # Deliberately permits only this target load to violate LockDelays' normal spacing.
        # The probe measures whether the locked core issues a younger load before the stall.
        if packets[j] != load:
            raise ProbeCheckError("the sole LockDelays exception must be the post-acq load")
    if j < (0 if stall == "lock" and not control and not vector else 1) or j > 8:
        raise ProbeCheckError("post-stall load distance is outside the supported range")


def verify_p06_straddle(target, *, vector, stall, control, j, d):
    packets = _stream_packets(target.partition("<test_begin>:")[2].partition("<test_end>:")[0])
    load = "vlda wl0, [p5, #0x20]" if vector else "lda r6, [p5, #32]"
    store = "vst wl0, [p6, #0x0]" if vector else "st r6, [p6, #0]"
    wait = "nop" if control else ("acq #0x3e, r4" if stall == "lock" else "mov r7, ss")
    expected = [wait] + ["nop"] * (j - 1) + [load] + ["nop"] * (d - 1) + [store]
    if packets != expected:
        raise ProbeCheckError(f"unexpected (j,d) straddle window: {packets}")
    # For SS, mov r7,SS writes at t/E7 while lda r6 writes at (t+j)/E7.
    # Since j>=1, their scalar-A writeback cycles differ. The consumer reads r6
    # at (t+j+d), and the distinct r7 destination cannot alias that value.
    if j < 1 or j > 8 or d < 1 or d > 12:
        raise ProbeCheckError("straddle j or d is outside supported range")


def verify_p06_stage_stream(physical_mlir, target, observer, *, vector, payload):
    verify_p06_stream_route(physical_mlir)
    _verify_p06_sender(observer, vector, payload)
    main, _, functions = target.partition("<p06_probe>:")
    if len(re.findall(r"R_AIE_\d+\s+p06_probe\b", main)) != 1:
        raise ProbeCheckError("expected one call to p06_probe")
    body = functions.partition("<probe_body_end>:")[0]
    packets = _stream_packets(body)
    stream_ops = [op for op in packets if re.search(r"\b(ss|ms)\b", op)]
    if stream_ops != ["mov.nb r9, ss", "mov r7, ss"]:
        raise ProbeCheckError(f"stage SS probe must empty-check then read one payload: {stream_ops}")
    status_reads = [index for index, packet in enumerate(packets)
                    if packet == "mov r5, srss0"]
    empty_read = packets.index("mov.nb r9, ss")
    payload_read = packets.index("mov r7, ss")
    entry_store = _single_packet(packets, "st r5, [p7, #36]")
    status_store = _single_packet(packets, "st r5, [p7, #28]")
    if (len(status_reads) != 2 or not status_reads[0] + 8 <= entry_store < empty_read
            or not empty_read + 8 <= status_reads[1]
            or not status_reads[1] + 8 <= status_store
            or status_store >= payload_read):
        raise ProbeCheckError("stage SS entry/empty status snapshots are absent or out of order")


def verify_lock_bindings(physical_mlir, target_disassembly, observer_disassembly, *,
                         target_coordinate=(0, 2), observer_coordinate=(0, 3),
                         expected_locks=None):
    """Check each lock opcode using the issuer-to-lock-tile direction encoding."""
    expected_locks = expected_locks or {"observer_gate": 15, "stall_lock": 14}
    declarations = {}
    for match in LOCK_DECL_RE.finditer(physical_mlir):
        name = match.group("name")
        declarations[name] = {
            "symbol": match.group("symbol"),
            "coordinate": (int(match.group("column")), int(match.group("row"))),
            "id": int(match.group("lock_id")),
            "initial": int(match.group("initial")),
        }

    def encoding(lock_coordinate, lock_id, issuer_coordinate):
        column_delta = lock_coordinate[0] - issuer_coordinate[0]
        row_delta = lock_coordinate[1] - issuer_coordinate[1]
        bases = {(0, 0): 48, (0, -1): 0, (-1, 0): 16, (0, 1): 32}
        direction = (column_delta, row_delta)
        if direction not in bases:
            raise ProbeCheckError(
                f"lock tile {lock_coordinate} is not local or adjacent to issuer "
                f"{issuer_coordinate}")
        return bases[direction] + lock_id

    target_resources = {}
    for name, logical_id in expected_locks.items():
        declaration = declarations.get(name)
        if declaration is None:
            raise ProbeCheckError(f"target tile lock declaration {name} is missing")
        if declaration["coordinate"] != target_coordinate or declaration["id"] != logical_id:
            raise ProbeCheckError(
                f"target lock {name} declaration is {declaration['coordinate']} id "
                f"{declaration['id']}, expected {target_coordinate} id {logical_id}")
        if declaration["initial"] != 0:
            raise ProbeCheckError(
                f"target lock {name} initial value is {declaration['initial']}, expected zero")
        target_resources[name] = declaration

    uses = {(match.group("symbol"), match.group("action"))
            for match in USE_LOCK_RE.finditer(physical_mlir)}
    for name, declaration in target_resources.items():
        if (declaration["symbol"], "Release") not in uses:
            raise ProbeCheckError(
                f"observer must bind target lock {name} through MLIR use_lock Release")

    observer_core = physical_mlir.split(f"aie.core(%tile_{observer_coordinate[0]}_"
                                         f"{observer_coordinate[1]})", 1)
    if len(observer_core) != 2:
        raise ProbeCheckError("physical MLIR is missing the observer core")
    observer_core = observer_core[1].split("aie.end loc(", 1)[0]
    order = [observer_core.find(
        f"aie.use_lock(%{target_resources['observer_gate']['symbol']}, Release"),
        observer_core.find("func.call @p06_observer_delay"),
        observer_core.find("func.call @p06_observer_mutate")]
    if "stall_lock" in target_resources:
        order.append(observer_core.find(
            f"aie.use_lock(%{target_resources['stall_lock']['symbol']}, Release"))
    order.append(observer_core.find("func.call @p06_observe("))
    if any(position < 0 for position in order) or order != sorted(order):
        raise ProbeCheckError(
            "observer must release the target gate, delay, mutate source, release the "
            "target stall lock when used, then take its bounded snapshot")

    def linked_ops(disassembly, start_label, end_label):
        start = disassembly.find(f"<{start_label}>:")
        end = disassembly.find(f"<{end_label}>:")
        if start < 0 or end < 0 or end <= start:
            raise ProbeCheckError(
                f"linked disassembly is missing lock-check bounds {start_label}/{end_label}")
        return [int(match.group("lock_id"), 16)
                for match in LOCK_INSTRUCTION_RE.finditer(disassembly[start:end])]

    target_expected = {
        encoding(item["coordinate"], item["id"], target_coordinate)
        for item in target_resources.values()
    }
    target_actual = linked_ops(target_disassembly, "p06_probe", "probe_body_end")
    if set(target_actual) != target_expected:
        actual = sorted(set(target_actual))
        expected = sorted(target_expected)
        raise ProbeCheckError(
            f"target lock opcode IDs {actual}, expected {expected} for issuer "
            f"{target_coordinate}; own-tile locks use 48+id")

    target_neighbor_expected = {
        encoding(item["coordinate"], item["id"], observer_coordinate)
        for item in target_resources.values()
    }
    observer_local_expected = {
        encoding(item["coordinate"], item["id"], observer_coordinate)
        for item in declarations.values()
        if item["coordinate"] == observer_coordinate
    }
    observer_expected = target_neighbor_expected | observer_local_expected
    observer_main_start = observer_disassembly.find("<main>:")
    observer_target_start = observer_disassembly.find("<p06_probe>:")
    observer_helper_start = observer_disassembly.find("<p06_observer_delay>:")
    if min(observer_main_start, observer_target_start, observer_helper_start) < 0:
        raise ProbeCheckError(
            "observer linked disassembly is missing main, target, or observer bounds")
    observer_relevant = (observer_disassembly[observer_main_start:observer_target_start] +
                         observer_disassembly[observer_helper_start:])
    observer_actual = [int(match.group("lock_id"), 16)
                       for match in LOCK_INSTRUCTION_RE.finditer(observer_relevant)]
    if not set(observer_actual).issubset(observer_expected):
        actual = sorted(set(observer_actual))
        raise ProbeCheckError(
            f"observer lock opcode IDs {actual} include IDs not valid for issuer "
            f"{observer_coordinate}; target-neighbor expected "
            f"{sorted(target_neighbor_expected)}, local FIFO expected "
            f"{sorted(observer_local_expected)}")
    if not target_neighbor_expected.issubset(set(observer_actual)):
        raise ProbeCheckError(
            f"observer must release every target lock using IDs "
            f"{sorted(target_neighbor_expected)} from issuer {observer_coordinate}")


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


def abi_self_test():
    """Replay the same linked-ELF gate as a real build, without a device."""
    root = Path(__file__).parent
    tests = root / "tests"
    bad = (
        ("p06_ms_old_observer_only_linked.dis", "p06_ms_ladder.s", "p06_ms_ladder_observe", "r16"),
        ("p06_ms_old_lda_6_control_observer_linked.dis", "p06_ms_full.s", "p06_observe", "r16"),
        ("p06_ms_wrong_stack_direction.linked_excerpt.dis", "p06_ms_full.s", "p06_probe", "positive"),
    )
    for fixture, source, function, reason in bad:
        try:
            verify_linked_abi("run_p06_ms_full", root / source, (tests / fixture).read_text())
        except ProbeCheckError as exc:
            if not any(function in line and reason in line for line in str(exc).splitlines()):
                raise AssertionError(f"unexpected rejection for {fixture}: {exc}") from exc
        else:
            raise AssertionError(f"accepted {fixture}")
    # Identical legacy writes are allowed only for the exact runner/case.
    key = ("test_runner", "known")
    legacy = {(*key, "example", "r16"): ("mov r16, #0",)}
    code = "00000000 <example>:\n 0: 99 06 00 1c  mov r16, #0\n"
    verify_callee_saved_registers(code, ("example",), baseline=legacy, context=key)
    for context, text in ((("test_runner", "new"), code),
                          (key, code + " 4: 99 06 00 1c  mov r16, #0\n")):
        try:
            verify_callee_saved_registers(text, ("example",), baseline=legacy, context=context)
        except ProbeCheckError:
            continue
        raise AssertionError("ABI baseline masked a new violation")
    return len(bad) + 2


def self_test(real_disassembly_path=None, *, shared_base=None):
    """Replay synthetic hazards and one failure from a checked-in linked excerpt."""
    from probe_journal import self_test as journal_self_test
    checks = abi_self_test() + journal_self_test()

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
    # Replay the literal out-of-range MOV used by the original P-07 setup.
    expect_error("historical out-of-range MOV immediate", lambda: verify_mov_immediate_ranges(
        "mov r4, #0x5a5a\n"))
    expect_error("out-of-range MOV macro argument", lambda: verify_mov_immediate_ranges(
        ".macro mov_probe value=0\n    mov r4, #\\value\n.endm\n",
        "mov_probe 0x5a5a"))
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
    expect_error("linked return with incomplete delay slots", lambda: verify_all_delay_slots(
        "00000000: 00 00 00 00 ret lr\n00000004: 00 00 00 00 nop\n"))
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
    expect_error("synthetic vector alias partial overwrite", lambda: verify_register_aliases(
        "00000000 <control_target>:\n00000000 <probe_body_begin>:\n"
        "00000000: 00 00 00 00 vbcst.16 x0, r4\n"
        "00000004: 00 00 00 00 vlda wl0, [p5, #0]\n"
        "00000008 <test_begin>:\n"
        "00000008: 00 00 00 00 vpack.d8.d16 wl1, x0\n"
        "0000000c <test_end>:\n00000010 <probe_body_end>:\n"))

    def replay_unbound_observer_lock():
        try:
            verify_lock_bindings(
                P06_LOCK_SELF_TEST_MLIR.read_text(), "",
                P06_LOCK_SELF_TEST_DISASSEMBLY.read_text(),
                expected_locks={"observer_gate": 15, "tested_lock": 14})
        except ProbeCheckError as exc:
            if "use_lock Release" not in str(exc):
                raise AssertionError(
                    f"historical lock replay produced an unexpected error: {exc}") from exc
            raise
        raise AssertionError("historical unbound observer lock was not rejected")

    expect_error("unbound observer lock use is rejected normatively", replay_unbound_observer_lock)

    lock_fixture = json.loads(P06_LOCK_ENCODING_FIXTURE.read_text())

    def replay_bad_target_lock_encoding():
        try:
            verify_lock_bindings(
                lock_fixture["physical_mlir"],
                lock_fixture["bad_target_disassembly"],
                lock_fixture["observer_disassembly"],
                expected_locks={"observer_gate": 15, "stall_lock": 14})
        except ProbeCheckError as exc:
            diagnostic = str(exc)
            if "expected [62, 63]" not in diagnostic:
                raise AssertionError(
                    f"old target-lock replay omitted expected #0x3e/#0x3f: {exc}") from exc
            raise
        raise AssertionError("historical target lock IDs #0xf/#0xe were not rejected")

    expect_error("historical target lock IDs use south-neighbor encoding",
                 replay_bad_target_lock_encoding)
    verify_lock_bindings(
        lock_fixture["physical_mlir"],
        lock_fixture["good_target_disassembly"],
        lock_fixture["observer_disassembly"],
        expected_locks={"observer_gate": 15, "stall_lock": 14})
    checks += 1

    # The observer from the failed probe released the gate without a host token.
    early_start = Path(__file__).parent / "tests" / "p06_early_start.physical_excerpt.mlir"
    expect_error("observer releases gate before acquiring start",
                 lambda: verify_observer_start(early_start.read_text()))

    early_ms = Path(__file__).parent / "tests" / "p06_early_ms.linked_excerpt.dis"
    try:
        _verify_p06_sender(early_ms.read_text(), False, 0x5EC4)
    except ProbeCheckError as exc:
        if "send after the source rewrite" not in str(exc):
            raise AssertionError(f"unexpected early MS diagnostic: {exc}") from exc
        checks += 1
    else:
        raise AssertionError("linked MS before the source rewrite was accepted")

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

    alias_disassembly = ALIAS_SELF_TEST_DISASSEMBLY.read_text()
    try:
        verify_register_aliases(alias_disassembly)
    except ProbeCheckError as exc:
        diagnostic = str(exc)
        required = ("source x0", "multiple setup instructions", "vbcst.16", "vlda")
        if not all(item in diagnostic for item in required):
            raise AssertionError(
                f"real linked.dis did not report the vector alias hazard: {diagnostic}") from exc
        checks += 1
    else:
        raise AssertionError("real linked.dis did not reject the unsafe vector alias source")
    return checks

