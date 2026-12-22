"""Offline ARM/Thumb cross-references for the stock DC-S1 MC892 V2.40."""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
import ast
import base64
import ctypes as C
from ctypes.util import find_library
from dataclasses import dataclass
import hashlib
from itertools import product
import json
from pathlib import Path
import re
import struct
import sys
import zlib

from qemu.s1_hle_runner import load_sample, POSTBOOT_TABLE
from s1_rtos_probe import boot_path, task_configs
import s1_updater_map as stock


ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "registry/mc892_mmio_catalog.json"
MAIN = ("program", "postboot1", "postboot3", "postboot5")
PARTS = MAIN + ("loader1", "loader2", "loader3", "dram_sleep")
BUS, END = 0x70000000, 0x80000000
PAGE = 0x1000
U16, U32 = struct.Struct("<H"), struct.Struct("<I")
OPERATIONS = ("LDR_T16", "LDR_T32", "LDR_A32", "MOVW_MOVT_T32", "MOVW_MOVT_A32",
              "MOV_IMM_T32", "MOV_IMM_A32", "ADR_T16", "ADR_T32", "ADR_A32",
              "READ_T32", "READ_A32", "WRITE_T32", "WRITE_A32", "POINTER_ARRAY",
              "LOAD_POINTER_T32", "LOAD_POINTER_A32", "INDEXED_POINTER_T32", "INDEXED_POINTER_A32")
SPECIFIC, GENERIC, RISK = "MODELED_SPECIFIC", "MODELED_GENERIC_BANK", "UNMODELED_FAULT_RISK"
ASCII = re.compile(rb"[\t\r\n\x20-\x7e]{5,}\x00")
LABEL = re.compile(
    r"[/\\][^ ]+\.(?:c|cpp|h|s)\b|\b[^ /]+\.(?:c|cpp|h):?\b|"
    r"error|fail|assert|fatal|warning|timeout|threadx|(?:u[is]|tx_)TSK\d+|"
    r"\b[a-z]{2,}[A-Z][A-Za-z_0-9]+\b|\b[A-Z]{2,}[A-Z0-9]*_[A-Z_0-9]+\b|%[0-9.*-]*[sduxXp]",
)
LABEL_WORD = re.compile(r"error|fail|assert|fatal|warning|timeout|threadx", re.I)
T16_LDR = re.compile(rb"[\x48-\x4f]")
WIDE_START = re.compile(rb"(?=[\x5f\xdf]\xf8|[\xc0-\xcf][\xf2\xf6]|[\x4f\x5f][\xf0\xf4])")
THUMB_ADR = re.compile(rb"[\xa0-\xa7]|[\x0f]\xf2|[\xaf]\xf2")
ARM_START = re.compile(rb"(?=\x9f[\x05\x15\x25\x35\x45\x55\x65\x75\x85\x95\xa5\xb5\xc5\xd5\xe5]"
                       rb"|\x1f[\x05\x15\x25\x35\x45\x55\x65\x75\x85\x95\xa5\xb5\xc5\xd5\xe5]"
                       rb"|[\x40-\x4f][\x03\x13\x23\x33\x43\x53\x63\x73\x83\x93\xa3\xb3\xc3\xd3\xe3]"
                       rb"|[\xa0\xb0][\x03\x13\x23\x33\x43\x53\x63\x73\x83\x93\xa3\xb3\xc3\xd3\xe3])")
A32_ADR = re.compile(rb"[\x8f\x4f][\x02\x12\x22\x32\x42\x52\x62\x72\x82\x92\xa2\xb2\xc2\xd2\xe2]")
PUSH_T = re.compile(rb"(?=[\x01-\xff]\xb5|\x2d\xe9.[\x40-\x5f])", re.S)
PUSH_A = re.compile(rb"(?=.[\x40-\x5f]\x2d\xe9)", re.S)
INDEXED = re.compile(r"^\w+, \[(\w+), \w+, lsl #2\]$")
MEMORY = re.compile(r"^(\w+(?:, \w+)?), \[(\w+)(?:, #(-?(?:0x[0-9a-f]+|\d+)))?\]$")
TRANSFER = re.compile(r"^(ldr|str)(b|h|sb|sh|d)?(?:eq|ne|hs|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)?$")
CALL = {"bl", "blx"}
STOP_FLOW = CALL | {"b", "bx", "bxj", "tbb", "tbh", "bal"}
BRANCH = STOP_FLOW | {"cbz", "cbnz",
                 "beq", "bne", "bhs", "blo", "bmi", "bpl", "bvs", "bvc", "bhi",
                 "bls", "bge", "blt", "bgt", "ble"}
REG_ALIAS = {"r9": "sb", "r10": "sl", "r11": "fp", "r12": "ip", "r13": "sp",
             "r14": "lr", "r15": "pc"}


@dataclass
class Image:
    name: str
    base: int
    data: bytes
    digest: str
    regions: tuple = ()
    copies: tuple = ()

    def va(self, offset):
        for start, end, address in self.regions:
            if start <= offset < end:
                return address + offset - start
        return self.base + offset

    def addresses(self, offset):
        yield self.va(offset)
        for start, end, destination in self.copies:
            if start <= offset < end:
                yield destination + offset - start


def read_json(path):
    return json.loads(path.read_text())


def load_images(firmware=None):
    meta, entries, parts, payload = load_sample(firmware or stock.default_firmware(),
                                                stock.DEFAULT_KEY_FILE, PARTS)
    payload.release()
    arch = stock.program_architecture(parts["program"], entries["program"]["member_offset"])
    if arch["overlays"] != list(stock.ROW.iter_unpack(
            parts["program"][POSTBOOT_TABLE:POSTBOOT_TABLE + 5 * stock.ROW.size])):
        raise ValueError("LOAD table operand and expected table location differ")
    bases = {"program": stock.PROGRAM_BASE, "dram_sleep": 0x70028000}
    for name in MAIN[1:]:
        row = arch["overlays"][stock.POSTBOOT.index(name)]
        header = stock.load_header(parts[name], row[2])
        stock.verify_postboot_binding(header, len(parts[name]), row, arch)
        bases[name] = row[2]
    relocated = {"loader1": ((0x6AC, 0x840, 0x70029D00),),
                 "loader2": ((0x1800, len(parts["loader2"]), 0x7B100000),)}
    copies = defaultdict(list)
    for row in arch["scatter"]:
        if row["operation"] != "copy":
            continue
        src, dst, size = row["r0"], row["destination"], row["size"]
        for name in MAIN:
            base = bases[name]
            lo, hi = max(src, base), min(src + size, base + len(parts[name]))
            if lo < hi:
                copies[name].append((lo - base, hi - base, dst + lo - src))
    return meta, [Image(name, bases.get(name, 0), parts[name], entries[name]["sha256"],
                        relocated.get(name, ()), tuple(copies[name])) for name in PARTS]


class CsInsn(C.Structure):
    # libcapstone 5 public cs_insn layout, detail off.
    _fields_ = [("id", C.c_uint), ("address", C.c_uint64), ("size", C.c_uint16),
                ("bytes", C.c_uint8 * 24), ("mnemonic", C.c_char * 32),
                ("operands", C.c_char * 160), ("detail", C.c_void_p)]


class Disassembler:
    """Read-only in-process disassembly of small candidate and context windows."""

    def __enter__(self):
        try:
            api = C.CDLL(find_library("capstone") or "libcapstone.so.5")
        except OSError as exc:
            raise ValueError("libcapstone 5 is required for live scanning") from exc
        if api.cs_version(None, None) >> 8 != 5:
            raise ValueError("libcapstone 5 is required for live scanning")
        self.api = api
        self.handles = {}
        api.cs_open.argtypes = (C.c_int, C.c_int, C.POINTER(C.c_size_t))
        api.cs_disasm.argtypes = (C.c_size_t, C.c_char_p, C.c_size_t, C.c_uint64,
                                  C.c_size_t, C.POINTER(C.POINTER(CsInsn)))
        api.cs_disasm.restype = C.c_size_t
        api.cs_free.argtypes = (C.POINTER(CsInsn), C.c_size_t)
        api.cs_close.argtypes = (C.POINTER(C.c_size_t),)
        for thumb in (False, True):
            handle = C.c_size_t()
            if api.cs_open(0, 16 if thumb else 0, C.byref(handle)):
                self.__exit__()
                raise ValueError("could not initialize ARM decoder")
            self.handles[thumb] = handle
        return self

    def __exit__(self, *_):
        for handle in self.handles.values():
            self.api.cs_close(C.byref(handle))

    def rows(self, data, start, end, thumb, count=0):
        code = data[start:end]
        result = C.POINTER(CsInsn)()
        size = self.api.cs_disasm(self.handles[thumb], code, len(code), start, count, C.byref(result))
        try:
            return [(r.address, r.size, r.mnemonic.decode().split(".")[0], r.operands.decode())
                    for r in (result[i] for i in range(size))]
        finally:
            if size:
                self.api.cs_free(result, size)


def int_operand(value):
    return int(value.removeprefix("#"), 0)


def register(number):
    reg = f"r{number}"
    return REG_ALIAS.get(reg, reg)


def pc_literal(data, offset, thumb):
    """Return (kind, pool offset, register) for naturally aligned word LDR."""
    width = 2 if thumb else 4
    if offset < 0 or offset % width or offset + width > len(data):
        return None
    if thumb:
        first, = U16.unpack_from(data, offset)
        pc = (offset + 4) & ~3
        if first & 0xF800 == 0x4800:
            return 0, pc + 4 * (first & 255), first >> 8 & 7
        if first & 0xFF7F == 0xF85F and offset + 4 <= len(data):
            second, = U16.unpack_from(data, offset + 2)
            return 1, pc + (1 if first & 0x80 else -1) * (second & 0xFFF), second >> 12
    else:
        insn, = U32.unpack_from(data, offset)
        if insn >> 28 != 15 and insn & 0x0F7F0000 == 0x051F0000:
            return 2, offset + 8 + (1 if insn & 0x800000 else -1) * (insn & 0xFFF), insn >> 12 & 15
    return None


def wide_move(data, offset, thumb, upper):
    if offset < 0 or offset + 4 > len(data):
        return None
    if thumb:
        first, second = struct.unpack_from("<HH", data, offset)
        if first & 0xFBF0 != (0xF2C0 if upper else 0xF240) or second & 0x8000:
            return None
        return (second >> 8 & 15, (first & 15) << 12 | (first & 0x400) << 1
                | (second & 0x7000) >> 4 | (second & 255), 14)
    insn, = U32.unpack_from(data, offset)
    if insn >> 28 == 15 or insn & 0x0FF00000 != (0x03400000 if upper else 0x03000000):
        return None
    return insn >> 12 & 15, (insn & 0xF0000) >> 4 | (insn & 0xFFF), insn >> 28


def rotate_right(value, rotate):
    return ((value >> rotate) | (value << (32 - rotate))) & 0xFFFFFFFF


def thumb_imm(first, second):
    imm = (first & 0x400) << 1 | (second & 0x7000) >> 4 | (second & 255)
    byte = imm & 255
    if imm < 0x400:
        return (byte, byte * 0x10001, byte * 0x1000100, byte * 0x1010101)[imm >> 8]
    return rotate_right(0x80 | (imm & 127), imm >> 7)


def address_seeds(image, matches, dis, *, adr=False, limit_high=None):
    """Yield (site offset, origin offset, opcode kind, register, target)."""
    data = image.data
    for marker in T16_LDR.finditer(data):
        site = marker.start() - 1
        row = pc_literal(data, site, True)
        if row is not None:
            kind, pool, rd = row
            if (pool % 4 == 0 and 0 <= pool <= len(data) - 4
                    and image.va(pool) - image.va(site) == pool - site):
                value, = U32.unpack_from(data, pool)
                if matches(value):
                    yield site, pool, kind, rd, value
    for thumb, pattern in ((True, WIDE_START), (False, ARM_START)):
        for marker in pattern.finditer(data):
            site = marker.start() - (0 if thumb else 2)
            if site < 0 or site % (2 if thumb else 4) or site + 4 > len(data):
                continue
            row = pc_literal(data, site, thumb)
            if row is not None:
                kind, pool, rd = row
                if (pool % 4 == 0 and 0 <= pool <= len(data) - 4
                        and image.va(pool) - image.va(site) == pool - site):
                    value, = U32.unpack_from(data, pool)
                    if matches(value):
                        yield site, pool, kind, rd, value
                continue
            move = wide_move(data, site, thumb, True)
            if move and move[0] < 13 and (limit_high is None or move[1] in limit_high):
                rd, top, cond = move
                for previous in range(site - 4, max(-1, site - 33), -(2 if thumb else 4)):
                    bottom = wide_move(data, previous, thumb, False)
                    if not bottom or bottom[0] != rd or bottom[2] != cond:
                        continue
                    target = top << 16 | bottom[1]
                    if matches(target) and preserve_pair(dis, data, previous, site, thumb, rd):
                        yield site, previous, 3 if thumb else 4, rd, target
                    # An older MOVW cannot reach MOVT through this write.
                    break
                continue
            if thumb:
                first, second = struct.unpack_from("<HH", data, site)
                if first & 0xFBEF != 0xF04F or second & 0x8000:
                    continue
                target, rd = thumb_imm(first, second), second >> 8 & 15
            else:
                insn, = U32.unpack_from(data, site)
                if insn & 0x0FEF0000 != 0x03A00000:
                    continue
                target, rd = rotate_right(insn & 255, 2 * (insn >> 8 & 15)), insn >> 12 & 15
            if rd < 13 and matches(target):
                yield site, site, 5 if thumb else 6, rd, target
    if adr:
        yield from adr_seeds(image, matches)


def adr_seeds(image, matches):
    data = image.data
    for marker in THUMB_ADR.finditer(data):
        at = marker.start()
        if marker.group()[0] in range(0xA0, 0xA8):
            if len(marker.group()) != 1:
                continue
            site = at - 1
            if site < 0 or site % 2:
                continue
            value = image.va((site + 4) & ~3) + 4 * data[site]
            if matches(value):
                yield site, site, 7, data[at] & 7, value
        elif at % 2 == 0 and at + 4 <= len(data):
            first, second = struct.unpack_from("<HH", data, at)
            if first & 0xFBFF not in (0xF20F, 0xF2AF) or second & 0x8000:
                continue
            imm = (first & 0x400) << 1 | (second & 0x7000) >> 4 | (second & 255)
            value = image.va((at + 4) & ~3) + (imm if not first & 0x80 else -imm)
            if matches(value):
                yield at, at, 8, second >> 8 & 15, value
    for marker in A32_ADR.finditer(data):
        site = marker.start() - 2
        if site >= 0 and site % 4 == 0:
            insn, = U32.unpack_from(data, site)
            imm = rotate_right(insn & 255, 2 * (insn >> 8 & 15))
            value = image.va(site) + 8 + (imm if insn & 0x400000 else -imm)
            if matches(value):
                yield site, site, 9, insn >> 12 & 15, value


def preserve_pair(dis, data, previous, site, thumb, rd):
    rows = dis.rows(data, previous, site + 4, thumb)
    if len(rows) < 2 or rows[-1][0] != site or not rows[-1][2].startswith("movt"):
        return False
    dest = register(rd)
    # Only allow intervening instructions with a known single register result,
    # or plain compares/stores without writeback. Reject calls and control flow.
    no_writes = {"cmp", "cmn", "tst", "teq", "nop"}
    single_dest = {"add", "adds", "sub", "subs", "mov", "movs", "movw", "movt",
                   "and", "orr", "eor", "bic", "lsl", "lsr", "ldr", "ldrb", "ldrh"}
    for _, _, op, args in rows[1:-1]:
        if op in no_writes:
            continue
        if op in single_dest and args.split(",")[0] not in (dest, "pc") and "!" not in args and "], " not in args:
            continue
        if op in {"str", "strh", "strb"} and "!" not in args and "], " not in args:
            continue
        return False
    return True


def is_thumb(kind):
    return kind in {0, 1, 3, 5, 7, 8, 10, 12, 15, 17}


class CodeContext:
    """Look for a candidate on a locally decoded path from an entry or prologue."""

    def __init__(self, image, dis, entries):
        self.image = image
        self.dis = dis
        self.confirmed = ({}, {})
        self.entries = []
        for thumb, pattern in ((False, PUSH_A), (True, PUSH_T)):
            align = 2 if thumb else 4
            prologues = {m.start() for m in pattern.finditer(image.data) if m.start() % align == 0}
            prologues.update(site for site, mode in entries if mode == thumb)
            self.entries.append(sorted(prologues))

    def locate(self, site, thumb):
        cache = self.confirmed[thumb]
        if site in cache:
            return cache[site]
        entries = self.entries[thumb]
        stop = bisect_right(entries, site)
        for entry in reversed(entries[bisect_left(entries, site - 384):stop]):
            if self.image.va(site) - self.image.va(entry) != site - entry:
                continue
            active = [entry]
            seen = set()
            while active:
                start = active.pop()
                if start in seen or not entry <= start <= site:
                    continue
                for pc, _, op, args in self.dis.rows(self.image.data, start, site + 4, thumb):
                    if pc in seen or pc > site:
                        break
                    seen.add(pc)
                    if pc == site:
                        cache[site] = entry
                        return entry
                    target_arg = args.split(", ")[-1]
                    if op in BRANCH - CALL and re.fullmatch(r"#-?(?:0x[0-9a-f]+|\d+)", target_arg):
                        target = int_operand(target_arg)
                        if entry <= target <= site:
                            active.append(target)
                    if (op in {"b", "bx", "bxj", "bal", "tbb", "tbh", "udf", "bkpt"}
                            or (op in {"pop", "ldm"} and re.search(r"\bpc\b", args))
                            or (op in {"ldr", "mov"} and args.split(", ")[0] == "pc")):
                        break
        cache[site] = None
        return None


def check_seed(dis, image, seed):
    site, _, kind, rd, _ = seed
    thumb = is_thumb(kind)
    rows = dis.rows(image.data, site, site + 4, thumb, count=1)
    if not rows:
        return False
    _, size, op, args = rows[0]
    expected = ("ldr", "ldr", "ldr", "movt", "movt", "mov", "mov",
                "adr", ("adr", "addw", "subw"), ("adr", "add", "sub"))[kind]
    expected = (expected,) if isinstance(expected, str) else expected
    return (size == (2 if kind in (0, 7) else 4) and op.startswith(expected)
            and args.split(",", 1)[0] == register(rd)
            and (kind > 2 or "[pc" in args))


def resolved_uses(dis, image, seed, pointers, tables):
    """Trace fixed addresses and indexed LE32 pointer tables inside one block."""
    site, _, kind, rd, value = seed
    thumb = is_thumb(kind)
    width = 2 if kind in (0, 7) else 4
    values = {register(rd): (value, site)}
    for pc, _, op, args in dis.rows(image.data, site + width, site + width + 64, thumb, count=16):
        if not values or op in STOP_FLOW or op.startswith(("it", "pop", "ldm", "stm", "udf")):
            break
        mem = MEMORY.fullmatch(args)
        transfer = TRANSFER.fullmatch(op)
        indexed = INDEXED.fullmatch(args) if op == "ldr" else None
        loaded = None
        if mem and transfer and mem[2] in values:
            base, producer = values[mem[2]]
            address = (base + int_operand(mem[3] or "0")) & 0xFFFFFFFF
            size = {None: 4, "b": 1, "h": 2, "d": 8, "sb": 1, "sh": 2}[transfer[2]]
            if BUS <= address < END and base not in pointers:
                yield pc, producer, (10 if transfer[1] == "ldr" else 12) + (not thumb), size, address
            if op == "ldr" and address in pointers:
                offset, value = pointers[address]
                yield pc, offset, 15 + (not thumb), 1, value
                loaded = value, pc
        elif indexed and indexed[1] in values:
            base, _ = values[indexed[1]]
            for offset, value in tables.get(base, (pointers[base],) if base in pointers else ()):
                yield pc, offset, 17 + (not thumb), 1, value
        args = args.split(", ")
        rd = args[0]
        if transfer and transfer[1] == "str":
            if "!" in args[-1] or "], " in ", ".join(args):
                break
            continue
        if op in BRANCH or op in {"cmp", "cmn", "tst", "teq", "nop", "dmb", "dsb", "isb"}:
            continue
        if rd == "pc" or "!" in args[-1] or "], " in ", ".join(args):
            break
        result = loaded
        if op in {"mov", "movs"} and len(args) == 2:
            result = values.get(args[1])
        elif op in {"add", "adds", "addw", "sub", "subs", "subw"} and args[-1].startswith("#"):
            source = args[-2]
            if source in values:
                base, producer = values[source]
                offset = int_operand(args[-1])
                result = (base + (-offset if op.startswith("sub") else offset)) & 0xFFFFFFFF, producer
        elif not re.fullmatch(r"r\d+|sb|sl|fp|ip|lr|sp", rd):
            break
        values.pop(rd, None)
        if transfer and transfer[2] == "d" and len(args) > 2:
            values.pop(args[1], None)
        if result is not None:
            values[rd] = result


@dataclass(frozen=True)
class Window:
    start: int
    size: int
    name: str
    kind: str

    @property
    def end(self):
        return self.start + self.size


def c_number(expression, constants):
    """Evaluate the arithmetic subset used in the board's register ranges."""
    expression = re.sub(r"UINT(?:32|64)_C\(([^()]+)\)", r"(\1)", expression)
    expression = re.sub(r"\b(0[xX][0-9a-fA-F]+|\d+)[uUlL]+\b", r"\1", expression)

    def evaluate(node):
        if isinstance(node, ast.Constant) and type(node.value) is int:
            return node.value
        if isinstance(node, ast.Name):
            value = constants[node.id]
            return value if type(value) is int else c_number(value, constants)
        if isinstance(node, ast.BinOp):
            left, right = evaluate(node.left), evaluate(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div) and right and left % right == 0:
                return left // right
        raise ValueError(f"unsupported QEMU range expression {expression!r}")

    return evaluate(ast.parse(expression.strip(), mode="eval").body)


def c_body(text, open_brace):
    depth = 1
    for marker in re.compile(r"[{}]").finditer(text, open_brace + 1):
        depth += 1 if marker.group() == "{" else -1
        if not depth:
            return marker.start()
    raise ValueError("unterminated QEMU block")


def c_args(text, open_paren):
    depth = 1
    args = []
    start = open_paren + 1
    for marker in re.compile(r'"(?:[^"\\]|\\.)*"|[(),]').finditer(text, start):
        token = marker.group()
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
            if not depth:
                return args + [text[start:marker.start()].strip()]
        elif token == "," and depth == 1:
            args.append(text[start:marker.start()].strip())
            start = marker.end()
    raise ValueError("unterminated QEMU call")


def qemu_windows(directory=ROOT / "qemu"):
    """Parse the local C registrations, preserving byte ranges and overlap priority."""
    sources = {p.name: re.sub(r"/\*.*?\*/|//[^\n]*", "", p.read_text(), flags=re.S)
               for p in sorted(directory.glob("mc892_*")) if p.suffix in (".h", ".c")}
    constants = {"MiB": 1 << 20}
    for source in sources.values():
        constants.update(re.findall(r"^#define[ \t]+(\w+)[ \t]+([^\n]+)", source, re.M))

    def num(expression, **names):
        return c_number(expression, constants | names)

    windows = []

    def add(start, size, name, kind):
        if BUS <= start < END:
            if not 0 < size <= END - start:
                raise ValueError(f"QEMU range outside bus: {name}")
            windows.append(Window(start, size, name.strip('"'), kind))

    def calls(source, name):
        for match in re.finditer(r"\b" + name + r"\s*\(", source):
            yield match.start(), c_args(source, match.end() - 1)

    def table(source, name):
        match = re.search(r"\b" + re.escape(name) + r"\s*=\s*\{", source)
        if not match:
            raise ValueError(f"QEMU table missing: {name}")
        return source[match.end():c_body(source, match.end() - 1)]

    board = sources["mc892_board.c"]
    for name in ("timer_b", "uart_spi"):
        if name == "timer_b":
            constants[name] = num(re.search(r"\btimer_b\[([^\]]+)\]", board)[1])
        else:
            constants[name] = len(table(board, "uart_spi[]").strip().strip(",").split(","))
    fields = [tuple(map(num, row.split(","))) for row in
              re.findall(r"\{([^{}]+)\}", table(board, "config_fields[]"))]
    constants["config_fields"] = len(fields)
    loops = []
    for match in re.finditer(r"for\s*\(unsigned (\w+) = 0; \1 < (.*?); \1\+\+\)\s*\{", board):
        var, count = match.groups()
        count = re.sub(r"ARRAY_SIZE\((?:s->)?(\w+)\)", r"\1", count)
        loops.append((match.end(), c_body(board, match.end() - 1), var, count))

    def bindings(site):
        active = [(var, num(count)) for lo, hi, var, count in loops if lo <= site < hi]
        for values in product(*(range(count) for _, count in active)):
            env = dict(zip((var for var, _ in active), values))
            base = re.findall(r"hwaddr base\s*=\s*([^;]+);", board[
                max((lo for lo, hi, _, _ in loops if lo <= site < hi and
                     "hwaddr base" in board[lo:site]), default=site):site])
            if base:
                env["base"] = num(base[-1], **env)
            yield env

    for site, args in calls(board, "add_bank"):
        if args[0] != "s":
            continue
        _, name, address, size = args
        for env in bindings(site):
            if "j" in env:
                start, end = fields[env["j"]]
                address_eval = address.replace("config_fields[j].start", str(start))
                size_eval = size.replace("config_fields[j].start", str(start)).replace(
                    "config_fields[j].end", str(end))
            else:
                address_eval, size_eval = address, size
            add(num(address_eval, **env), num(size_eval, **env), name, GENERIC)
    for _, args in calls(board, "add_ram"):
        if args[0] == "s":
            add(num(args[3]), num(args[4]), args[2], "RAM")

    # Named board MMIO regions and GIC aliases. Overlays on an already
    # specific device (SP804 channel B and timer load) keep its classification.
    direct = {}
    for _, args in calls(board, "memory_region_init_io"):
        region, _, _, _, name, size = args
        if region.startswith("&s->"):
            direct[region] = (name if region != "&s->dist[i]" else "mc892.gicd", num(size))
    for site, args in calls(board, "memory_region_add_subregion"):
        _, address, region = args
        if region in direct:
            name, size = direct[region]
            for env in bindings(site):
                add(num(address, **env), size, name, SPECIFIC)

    # SysBus device sizes are the exported QEMU device-region sizes.
    sysbus = {"bus": ("gic-cpu-if", 0x100), "SYS_BUS_DEVICE(dma)": ("pl330", 0x1000),
              "SYS_BUS_DEVICE(uart)": ("pl011", 0x1000)}
    for site, args in calls(board, "sysbus_mmio_map"):
        device, index, address = args
        if device == "bus" and index == "0":
            name, size = "sp804", 0x1000
        else:
            name, size = sysbus[device]
        # The first SP804 half supplies the full span. The second overlays it.
        for env in bindings(site):
            if name != "sp804" or env["half"] == 0:
                add(num(address, **env), size, name, SPECIFIC)
    for site, args in calls(board, "sysbus_create_simple"):
        name, address, _ = args
        size = {'"pl022"': 0x1000, '"exynos4210.i2c"': 0x14}[name]
        for env in bindings(site):
            add(num(address, **env), size, name, SPECIFIC)

    display = sources["mc892_osd_gpu.c"]
    for port in re.findall(r"\{\s*([^{}]+)\}", table(display, "display_ports[]")):
        address, size, name = port.split(",")
        add(num(address), num(size), name.strip(), SPECIFIC)

    sd = sources["mc892_sd_input.c"]
    host = sources["mc892_sd_input.h"]
    sizes = {field: 4 * num(expr) for field, expr in
             re.findall(r"\b(host|dma)\[([^\]]+)\]", host)}
    pads = [num(x) for x in table(sd, "mc892_key_pads[MC892_KEY_PADS]").split(",") if x.strip()]
    for _, args in calls(sd, "input_map"):
        if args[0] != "d":
            continue
        _, _, name, address, size = args
        if address == "mc892_key_pads[i]":
            for pad in pads:
                add(pad, num(size), name, SPECIFIC)
        elif " i " in address:
            count = int(re.search(r"i < (\d+); i\+\+\)\s*\{\s*input_map", sd)[1])
            for i in range(count):
                add(num(address, i=i), num(size), name, SPECIFIC)
        else:
            size = sizes[size[15:-1]] if size.startswith("sizeof(d->core.") else num(size)
            add(num(address), size, name, SPECIFIC)

    apu = sources["mc892_apu0.c"]
    size = re.search(r'memory_region_init_io\(&w->region,.*?,\s*name,\s*([^,;)]+)\)', apu, re.S)[1]
    for _, args in calls(apu, "init_window"):
        if args[0] == "s":
            add(num(args[4]), num(size), args[5], SPECIFIC)

    for module in ("mc892_dwc3", "mc892_wifi_sdio"):
        if not any(args[0] == "OBJECT(s)" for _, args in calls(board, f"{module}_init")):
            continue
        source = sources[f"{module}.c"]
        address, = (args[1] for _, args in calls(source, "memory_region_add_subregion")
                    if args[2] == "&d->mmio")
        (name, size), = (args[4:] for _, args in calls(source, "memory_region_init_io")
                        if args[0] == "&d->mmio")
        add(num(address), num(size), constants[name], SPECIFIC)

    if any(args[0] == "OBJECT(s)" for _, args in calls(board, "mc892_jpeg_cdu_init")):
        jpeg = sources["mc892_jpeg_cdu.c"]
        for port in re.findall(r"\{([^{}]+)\}", table(jpeg, "windows[WINDOW_COUNT]")):
            address, size, name = port.split(",")
            add(num(address), num(size), name.strip(), SPECIFIC)
    return sorted(set(windows), key=lambda w: (w.start, w.size, w.name, w.kind))


def coverage(windows, start, width=1):
    """Classify an exact span, honoring sub-page holes and device overlays."""
    end = start + width
    active = [w for w in windows if w.start < end and w.end > start]
    cuts = {start, end}
    for w in active:
        cuts.update((max(start, w.start), min(end, w.end)))
    rank = {RISK: 0, GENERIC: 1, "RAM": 1, SPECIFIC: 2}
    selected = set()
    bounds = sorted(cuts)
    for lo, hi in zip(bounds, bounds[1:]):
        candidates = [w for w in active if w.start <= lo and hi <= w.end]
        if not candidates:
            return RISK, []
        selected.add(max(candidates, key=lambda w: (rank[w.kind], -w.size)))
    kind = SPECIFIC if all(w.kind == SPECIFIC for w in selected) else GENERIC
    return kind, sorted(w.name for w in selected)


def baseline_labels(hw):
    """Read hardware labels from evidence sources without granting QEMU coverage."""
    labels = defaultdict(set)
    tables = hw["program_tables"]
    for key, prefix in (("uart_bases", "PL011"), ("ssp_bases", "PL022"), ("i2c_bases", "I2C")):
        for index, base in enumerate(tables[key]):
            labels[base].add(f"{prefix}{index}")
    for row in tables["timers"]:
        labels[row["base"]].add(f"timer{row['channel']}")
    for name, node in hw["linux"]["peripherals"].items():
        for base, size in node.get("reg", []):
            if BUS <= base < END and size:
                labels[base].add(name)
    return {base: sorted(names) for base, names in sorted(labels.items())}


LEVELS = ("DISASM_VERIFIED", "DECODED_CANDIDATE", "POINTER_ARRAY_CANDIDATE")
REF_COLUMNS = ("segment", "site_offset", "target_page_offset", "operation",
               "origin_offset", "width", "level", "context_offset", "label_id")


def tasks_from_program(images, abi):
    """Replay the frozen initializer and verify its digest and module census."""
    program = images[0].data
    evidence = abi["kernel"]["tasks"]
    records, _ = task_configs(program, boot_path(program, *evidence["initializer_span"]))
    digest = hashlib.sha256(b"".join(struct.pack("<8I", site, task, *cfg)
                                     for site, task, cfg in records)).hexdigest()
    owners = {task: module for module, row in evidence["by_linked_component"].items()
              for task in row["task_ids"]}
    if digest != evidence["config_digest_le32_site_id_and_six_words"] or set(owners) != {
            task for _, task, _ in records} or len(records) != evidence["distinct_ids"]:
        raise ValueError("task initializer does not match the frozen RTOS ABI census")
    modules = {image.name: image for image in images}
    tasks = []
    for _, task, (_, _, ptr, _, stack, _) in records:
        image = modules[owners[task]]
        entry = (ptr & ~1) - image.base
        if not 0 <= entry < len(image.data) or (not ptr & 1 and entry % 4):
            raise ValueError("task entry outside registered component")
        tasks.append([task, PARTS.index(image.name), entry, "T32" if ptr & 1 else "A32", stack])
    return sorted(tasks)


def string_rows(image):
    for match in ASCII.finditer(image.data):
        yield image.va(match.start()), match.start(), match.group()[:-1]


def short_label(raw):
    return raw[:88].decode("ascii").strip()


def pointer_rows(data):
    """Scan every aligned LE32 value in the bus, including rejected collisions."""
    for marker in re.finditer(rb"[\x70-\x7f]", data):
        site = marker.start() - 3
        if site >= 0 and site % 4 == 0:
            address, = U32.unpack_from(data, site)
            yield site, address


def pointer_tables(aligned):
    """Select compact runs of aligned pointers to one 64 KiB device group."""
    run = []
    for site, addr in aligned:
        if run and (site != run[-1][0] + 4 or addr >> 16 != run[-1][1] >> 16 or addr % 4):
            if len({value for _, value in run}) >= 3:
                yield tuple(run)
            run.clear()
        if addr % 4 == 0:
            run.append((site, addr))
    if len({value for _, value in run}) >= 3:
        yield tuple(run)


def image_entries(images, tasks, hw):
    entries = defaultdict(set)
    for _, segment, entry, mode, _ in tasks:
        entries[images[segment].name].add((entry, mode == "T32"))
    for row in hw["anchors"]:
        if row["component"] in PARTS and row.get("mode") in ("A32", "T32", "Thumb"):
            image = images[PARTS.index(row["component"])]
            address = int(row["address"], 0)
            for lo, hi, base in image.regions:
                if base <= address < base + hi - lo:
                    offset = address - base + lo
                    break
            else:
                offset = address - image.base
            if 0 <= offset < len(image.data):
                entries[image.name].add((offset, row["mode"] != "A32"))
    for segment, mode in (("program", False), ("loader1", False), ("loader2", False),
                          ("loader3", False), ("dram_sleep", True)):
        entries[segment].add((0, mode))
    # Leaf on the recorded R5-F execution path, see re-mc892-osd-sd-input.md.
    entries["program"].add((0x268A5A - stock.PROGRAM_BASE, True))
    return entries


def scan_image(image, dis, entries, graphics):
    """Collect confirmed instruction refs, weaker decodes and conservative data arrays."""
    context = CodeContext(image, dis, entries)
    texts = {}
    ascii_bounds = []
    for addr, offset, raw in string_rows(image):
        if len(raw) >= 12 and re.search(rb"[a-zA-Z]{4}", raw):
            ascii_bounds.append((offset, offset + len(raw)))
        if len(raw) <= 512:
            label = short_label(raw)
            if LABEL_WORD.search(label) or LABEL.search(label) or label in graphics:
                for addr in image.addresses(offset):
                    texts[addr] = (offset, label)
                    # A printable tail of the previous binary word can prefix the actual string.
                    for shift in range(1, min(4, len(raw))):
                        if not raw[shift - 1:shift].isalpha() and raw[shift:shift + 1].isalpha():
                            texts[addr + shift] = (offset + shift, short_label(raw[shift:]))

    ascii_starts = [start for start, _ in ascii_bounds]

    def in_text(offset):
        index = bisect_right(ascii_starts, offset) - 1
        return index >= 0 and offset < ascii_bounds[index][1]

    refs = set()
    text_uses = defaultdict(list)
    aligned = list(pointer_rows(image.data))
    data_words = [(site, address) for site, address in aligned if address % 4 == 0 and not in_text(site)]
    pointers = {va: (site, address) for site, address in data_words for va in image.addresses(site)}
    runs = list(pointer_tables(data_words))
    tables = {va: run for run in runs for va in image.addresses(run[0][0])}
    pointer_bases = set(pointers)
    pointer_bases.update(addr - back for addr in pointers for back in (4, 8))
    wanted = texts.keys() | pointer_bases
    decoded_pools = set()
    for seed in address_seeds(image, lambda v: BUS <= v < END or v in wanted, dis,
                              adr=bool(wanted), limit_high=set(range(0x7000, 0x8000)) |
                              {address >> 16 for address in wanted}):
        site, origin, kind, rd, value = seed
        if in_text(site) or (kind <= 2 and in_text(origin)) or not check_seed(dis, image, seed):
            continue
        thumb = is_thumb(kind)
        start = context.locate(origin if kind in (3, 4) else site, thumb)
        if start is not None and kind <= 2 and start <= origin < site + (2 if kind == 0 else 4):
            # A literal word overlapping a locally decoded span is ambiguous.
            start = None
        if value in texts and start is not None:
            text_uses[site].append(texts[value])
        in_bus = BUS <= value < END and kind < 7
        if rd != 15 and (in_bus or value in pointer_bases):
            accesses = list(resolved_uses(dis, image, seed, pointers, tables))
        else:
            accesses = []
        level = int(start is None)
        for pc, producer, op, width, address in accesses:
            refs.add((pc, address, op, producer, width, level, start))
        if in_bus:
            if level and not accesses and (kind > 2 or value % 4):
                continue
            refs.add((site, value, kind, origin, 1, level, start))
            if kind <= 2 and level == 0:
                decoded_pools.add(origin)

    for run in runs:
        for site, address in run:
            if site not in decoded_pools:
                refs.add((site, address, 14, site, 1, 2, None))
    uses = sorted(text_uses)
    strings = sorted(set(texts.values()))
    string_sites = [site for site, _ in strings]
    rows = []
    best = {}
    for row in sorted(refs, key=lambda r: (r[5], abs(r[3] - r[0]), r[:5], r[6] or 0)):
        best.setdefault((*row[:3], row[4]), row)
    for row in sorted(best.values()):
        site, _, op, _, _, level, start = row
        label = None
        if level != 2:
            i = bisect_left(uses, site - 160)
            j = bisect_right(uses, site + 160)
            options = [(abs(use - site), use, offset, text)
                       for use in uses[i:j] for offset, text in text_uses[use]]
            if options:
                _, use, offset, text = min(options)
                label = offset, use, text
        if label is None and op != 14:
            i = bisect_left(string_sites, site - 96)
            j = bisect_right(string_sites, site + 96)
            if i < j:
                offset, text = min(strings[i:j], key=lambda pair: abs(pair[0] - site))
                label = offset, None, text
        rows.append((*row, label))
    return rows, len(aligned), len(set(texts.values())), text_uses


def build_catalog(firmware=None):
    meta, images = load_images(firmware)
    hw = read_json(ROOT / "registry/mc892_hw_map.json")
    abi = read_json(ROOT / "registry/mc892_rtos_abi.json")
    hints = read_json(ROOT / "registry/mc892_v24.json")
    if hw["member_sha256"] != meta["member_sha256"]:
        raise ValueError("hardware baseline and firmware identity differ")
    tasks = tasks_from_program(images, abi)
    entries = image_entries(images, tasks, hw)
    graphics = hints["static_analysis"]["program_symbols"]["graphics_name_refs"]
    windows = qemu_windows()
    hardware = baseline_labels(hw)
    label_ids = {}
    by_page = defaultdict(list)
    task_debug = defaultdict(list)
    segments = []
    with Disassembler() as dis:
        for segment, image in enumerate(images):
            rows, raw_count, text_count, text_uses = scan_image(image, dis, entries[image.name], graphics)
            use_sites = sorted(text_uses)
            for task, module, entry, _, _ in tasks:
                if module != segment:
                    continue
                for site in use_sites[bisect_left(use_sites, entry):bisect_left(use_sites, entry + 1024)]:
                    for offset, label in sorted(set(text_uses[site])):
                        key = (segment, offset, site, label)
                        task_debug[str(task)].append(label_ids.setdefault(key, len(label_ids)))
            segments.append({"name": image.name, "base": image.base, "bytes": len(image.data),
                             "sha256": image.digest, "relocated_spans": image.regions,
                             "copy_spans": image.copies, "aligned_hits": raw_count, "debug_labels": text_count})
            for site, address, op, origin, width, level, start, label in rows:
                label_id = None
                if label is not None:
                    key = (segment, *label)
                    label_id = label_ids.setdefault(key, len(label_ids))
                page = address & -PAGE
                by_page[page].append([segment, site, address - page, op, origin, width,
                                      level, start, label_id])
    pages = {}
    areas = {}
    confirmed_gaps = []
    packed_refs = []
    for page, refs in sorted(by_page.items()):
        active = [w for w in windows if w.start < page + PAGE + 7 and w.end > page]
        counts = Counter(ref[6] for ref in refs)
        status = [coverage(active, page + ref[2], ref[5])[0] for ref in refs]
        trusted = [kind for kind, row in zip(status, refs) if row[6] == 0]
        effective = [kind for kind, row in zip(status, refs) if row[6] == 0 and 10 <= row[3] <= 13]
        selected = effective or trusted or [kind for kind, row in zip(status, refs) if row[6] == 2] or status
        classification = RISK if RISK in selected else GENERIC if GENERIC in selected else SPECIFIC
        sample_order = sorted(range(len(refs)), key=lambda i: (
            refs[i][6], not 10 <= refs[i][3] <= 13, status[i] != RISK, refs[i][8] is None))
        samples = list(dict.fromkeys(refs[i][0] for i in sample_order))
        sample_ids = [next(i for i in sample_order if refs[i][0] == segment) for segment in samples]
        sample_ids += [i for i in sample_order if i not in sample_ids][:max(0, 3 - len(sample_ids))]
        pages[f"{page:08x}"] = {
            "class": classification, "counts": [counts[i] for i in range(3)],
            "segments": sorted({ref[0] for ref in refs}),
            "effective_segments": sorted({row[0] for row in refs if row[6] == 0 and 10 <= row[3] <= 13}),
            "offsets": sorted({ref[2] for ref in refs}),
            "uncovered_confirmed": trusted.count(RISK),
            "uncovered_effective": effective.count(RISK),
            "coverage_counts": [status.count(kind) for kind in (SPECIFIC, GENERIC, RISK)],
            "samples": [len(packed_refs) + i for i in sample_ids],
            "ref_span": [len(packed_refs), len(packed_refs) + len(refs)],
        }
        packed_refs.extend(refs)
        area = areas.setdefault(f"{page & ~0xFFFF:08x}", {"pages": 0, "counts": [0, 0, 0],
                                                         "segments": [], "uncovered_confirmed": 0,
                                                         "uncovered_effective": 0, "offsets": []})
        area["pages"] += 1
        for i in range(3):
            area["counts"][i] += counts[i]
        area["segments"] = sorted(set(area["segments"]) | set(pages[f"{page:08x}"]["segments"]))
        area["uncovered_confirmed"] += pages[f"{page:08x}"]["uncovered_confirmed"]
        area["uncovered_effective"] += pages[f"{page:08x}"]["uncovered_effective"]
        area["offsets"].extend((page & 0xFFFF) + off for off in pages[f"{page:08x}"]["offsets"])
        if pages[f"{page:08x}"]["uncovered_effective"]:
            confirmed_gaps.append(f"{page:08x}")
    gaps = sorted(confirmed_gaps, key=lambda key: (-pages[key]["uncovered_effective"], key))
    return {"schema": 2, "evidence": "OFFLINE_VERIFIED", "member_sha256": meta["member_sha256"],
            "levels": LEVELS, "ref_columns": REF_COLUMNS, "operations": OPERATIONS,
            "input_sha256": {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                             for path in sorted((*ROOT.glob("qemu/mc892_*.c"), *ROOT.glob("qemu/mc892_*.h"),
                                                 *(ROOT / f"registry/mc892_{name}.json" for name in
                                                   ("hw_map", "rtos_abi", "v24"))))},
            "task_columns": ("id", "segment", "entry_offset", "mode", "stack_bytes"),
            "label_columns": ("segment", "string_offset", "xref_offset", "label"),
            "window_columns": ("start", "size", "name", "kind"),
            "segments": segments, "windows": [[w.start, w.size, w.name, w.kind] for w in windows],
            "hardware_labels": hardware, "labels": list(label_ids), "tasks": tasks, "task_debug": task_debug,
            "ref_encoding": "base64(zlib(utf8(json(rows))))",
            "ref_data": base64.b64encode(zlib.compress(compact(packed_refs).encode(), level=9)).decode("ascii"),
            "areas_64k": areas, "pages_4k": pages, "confirmed_fault_pages": gaps,
            "stats": {"pages": len(pages), "confirmed_pages": sum(p["counts"][0] > 0 for p in pages.values()),
                      "classes": dict(Counter(p["class"] for p in pages.values())),
                      "confirmed_fault_pages": len(gaps),
                      "pages_with_verified_uncovered_reference": sum(
                          p["uncovered_confirmed"] > 0 for p in pages.values()),
                      "counts": [sum(p["counts"][i] for p in pages.values()) for i in range(3)]}}


def write_catalog(path, catalog):
    # Put one page/record on each line so regenerated catalogs are diffable.
    with path.open("w", encoding="utf-8") as out:
        out.write("{\n")
        for index, (key, value) in enumerate(catalog.items()):
            if index:
                out.write(",\n")
            out.write(json.dumps(key) + ":")
            if key == "pages_4k":
                out.write("{\n")
                out.write(",\n".join(json.dumps(k) + ":" + compact(v) for k, v in value.items()))
                out.write("\n}")
            else:
                out.write(compact(value))
        out.write("\n}\n")


def compact(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def catalog_refs(catalog):
    return json.loads(zlib.decompress(base64.b64decode(catalog["ref_data"])))


def page_refs(rows, page):
    start, end = page["ref_span"]
    return rows[start:end]


def site_va(catalog, segment, offset):
    item = catalog["segments"][segment]
    for start, end, base in item["relocated_spans"]:
        if start <= offset < end:
            return base + offset - start
    return item["base"] + offset


def hexaddr(value):
    return f"0x{value:08X}"


def describe_ref(catalog, windows, page, row):
    segment, site, offset, op, origin, width, level, context, label_id = row
    address = page + offset
    classification, devices = coverage(windows, address, width)
    result = {"address": hexaddr(address), "coverage": classification, "devices": devices,
              "segment": catalog["segments"][segment]["name"], "site_va": hexaddr(site_va(catalog, segment, site)),
              "site_offset": hex(site), "operation": catalog["operations"][op], "level": catalog["levels"][level],
              "origin_va": hexaddr(site_va(catalog, segment, origin))}
    if width > 1 or op in (10, 11, 12, 13):
        result["access_width"] = width
    if context is not None:
        result["context_va"] = hexaddr(site_va(catalog, segment, context))
    if label_id is not None:
        text_seg, text_site, xref, label = catalog["labels"][label_id]
        result["nearby_label"] = {"label": label, "string_va": hexaddr(site_va(catalog, text_seg, text_site)),
                                  "xref_va": None if xref is None else hexaddr(site_va(catalog, text_seg, xref))}
    return result


def address_range(token, whole_page=False):
    digits = token.lower().removeprefix("0x").removesuffix("*")
    if not re.fullmatch(r"[0-9a-f]{1,8}", digits):
        raise ValueError("address must contain 1 to 8 hex digits")
    start = int(digits.ljust(8, "0"), 16)
    end = start + (1 << (4 * (8 - len(digits))))
    if whole_page:
        if len(digits) != 8:
            raise ValueError("--page requires an eight-digit address")
        start, end = start & -PAGE, (start & -PAGE) + PAGE
    if start >= END or end <= BUS:
        raise ValueError("address or prefix outside 0x70000000..0x7FFFFFFF")
    return max(start, BUS), min(end, END)


def query_mmio(catalog, start, end):
    windows = [Window(*row) for row in catalog["windows"]]
    pages = []
    rows = catalog_refs(catalog)
    for key, block in catalog["pages_4k"].items():
        page = int(key, 16)
        if page >= end or page + PAGE <= start:
            continue
        refs = [describe_ref(catalog, windows, page, row) for row in page_refs(rows, block)
                if start <= page + row[2] < end]
        if refs:
            pages.append({"page": hexaddr(page), "page_class": block["class"],
                          "hardware_labels": {hexaddr(int(addr)): names for addr, names in
                                              catalog["hardware_labels"].items()
                                              if page <= int(addr) < page + PAGE},
                          "references": refs})
    return {"range": [hexaddr(start), hexaddr(end - 1)], "pages": pages}


def aligned_mmio(firmware, start, end):
    _, images = load_images(firmware)
    return [{"address": hexaddr(value), "segment": image.name, "word_va": hexaddr(image.va(offset)),
             "word_offset": hex(offset), "level": "ALIGNED_WORD_HIT"}
            for image in images for offset, value in pointer_rows(image.data) if start <= value < end]


def unmodeled(catalog, limit=None, confirmed=False):
    windows = [Window(*row) for row in catalog["windows"]]
    pages = catalog["pages_4k"]
    rows = catalog_refs(catalog)
    gaps = sorted((key for key, block in pages.items() if block["class"] == RISK and
                   (not confirmed or block["uncovered_effective"])),
                  key=lambda key: (-pages[key]["uncovered_effective"], -pages[key]["uncovered_confirmed"],
                                   -pages[key]["coverage_counts"][2], key))
    output = []
    for key in gaps[:limit]:
        page, block = int(key, 16), pages[key]
        at_risk = [describe_ref(catalog, windows, page, row) for row in page_refs(rows, block)
                   if coverage(windows, page + row[2], row[5])[0] == RISK]
        output.append({"page": hexaddr(page), "uncovered_confirmed": block["uncovered_confirmed"],
                       "uncovered_effective": block["uncovered_effective"],
                       "counts": block["counts"], "uncovered_references": at_risk})
    return {"total_pages": len(gaps), "confirmed_fault_pages": catalog["stats"]["confirmed_fault_pages"],
            "pages": output}


def task_profiles(catalog, selection, span):
    if selection == "all":
        selected = catalog["tasks"]
    else:
        task_id = int(re.sub(r"^(?:uiTSK|task)", "", selection, flags=re.I), 10)
        selected = [row for row in catalog["tasks"] if row[0] == task_id]
        if not selected:
            raise ValueError("task ID is absent from the frozen initializer")
    windows = [Window(*row) for row in catalog["windows"]]
    by_segment = defaultdict(list)
    rows = catalog_refs(catalog)
    for key, block in catalog["pages_4k"].items():
        for row in page_refs(rows, block):
            if row[6] != 2:
                by_segment[row[0]].append((int(key, 16), row))
    results = []
    for task, segment, entry, mode, stack in selected:
        limit = min(entry + span, catalog["segments"][segment]["bytes"])
        near = [describe_ref(catalog, windows, page, row)
                for page, row in by_segment[segment]
                if entry <= row[1] < limit and mode == ("T32" if is_thumb(row[3]) else "A32")]
        results.append({"task": task, "task_label": f"uiTSK{task:03d}", "segment": catalog["segments"][segment]["name"], "mode": mode,
                        "stack_bytes": stack, "entry_va": hexaddr(site_va(catalog, segment, entry)),
                        "window_bytes": limit - entry,
                        "nearby_labels": sorted({r["nearby_label"]["label"] for r in near if "nearby_label" in r} |
                                                {catalog["labels"][i][3]
                                                 for i in catalog["task_debug"].get(str(task), [])
                                                 if catalog["labels"][i][2] < limit}),
                        "nearby_references": sorted(near, key=lambda r: r["site_va"])})
    return {"relation": "ENTRY_PROXIMITY", "tasks": results}


def query_strings(firmware, pattern, literal=False, ignore_case=False, limit=None):
    regex = re.compile(re.escape(pattern) if literal else pattern, re.I if ignore_case else 0)
    _, images = load_images(firmware)
    targets = []
    for image in images[:len(MAIN)]:
        for address, offset, raw in string_rows(image):
            text = raw.decode("ascii")
            match = regex.search(text)
            if match:
                # Include the start of the string and the actual match VA.
                excerpt = text[max(0, match.start() - 16):][:88].strip()
                targets.append((tuple(image.addresses(offset)), len(raw),
                                {"segment": image.name, "string_va": hexaddr(address),
                                                    "string_offset": hex(offset),
                                                    "match_va": hexaddr(address + match.start()),
                                                    "label": excerpt, "references": []}))
    count = len(targets)
    targets = targets[:limit]
    if not targets:
        return {"matched_strings": count, "strings": []}
    ranges = sorted(((start, size, row) for addresses, size, row in targets for start in addresses),
                    key=lambda item: item[0])
    starts = [start for start, _, _ in ranges]

    def target(value):
        index = bisect_right(starts, value) - 1
        if index >= 0:
            start, size, row = ranges[index]
            if value < start + size:
                return row
        return None

    with Disassembler() as dis:
        tasks = tasks_from_program(images, read_json(ROOT / "registry/mc892_rtos_abi.json"))
        entries = image_entries(images, tasks, read_json(ROOT / "registry/mc892_hw_map.json"))
        for image in images[:len(MAIN)]:
            context = CodeContext(image, dis, entries[image.name])
            known_pools = set()
            for seed in address_seeds(image, target, dis, adr=True,
                                      limit_high={hi for start, size, _ in ranges
                                                  for hi in range(start >> 16, ((start + size) >> 16) + 1)}):
                site, origin, kind, _, value = seed
                if not check_seed(dis, image, seed):
                    continue
                anchor = context.locate(origin if kind in (3, 4) else site, is_thumb(kind))
                if anchor is not None and kind <= 2 and anchor <= origin < site + (2 if kind == 0 else 4):
                    anchor = None
                if kind <= 2 and anchor is not None:
                    known_pools.add(origin)
                target(value)["references"].append({
                    "segment": image.name, "site_va": hexaddr(image.va(site)), "site_offset": hex(site),
                    "target_va": hexaddr(value), "origin_va": hexaddr(image.va(origin)),
                    "operation": OPERATIONS[kind], "level": LEVELS[int(anchor is None)],
                    "context_va": None if anchor is None else hexaddr(image.va(anchor))})
            # Retain aligned pointer words to exact string starts, with their own evidence label.
            word_pattern = re.compile(b"(?=" + b"|".join(map(re.escape, map(U32.pack, starts))) + b")") if len(
                starts) <= 128 else None
            if word_pattern is not None:
                pointers = (m.start() for m in word_pattern.finditer(image.data) if m.start() % 4 == 0)
            else:
                start_set = set(starts)
                pointers = (i * 4 for i, (v,) in enumerate(U32.iter_unpack(image.data[:len(image.data) & ~3]))
                            if v in start_set)
            for offset in pointers:
                if offset in known_pools:
                    continue
                value, = U32.unpack_from(image.data, offset)
                target(value)["references"].append({
                    "segment": image.name, "site_va": hexaddr(image.va(offset)), "site_offset": hex(offset),
                    "target_va": hexaddr(value), "operation": "POINTER_WORD", "level": "ALIGNED_WORD_HIT"})
    return {"matched_strings": count, "strings": [row for _, _, row in targets]}


def positive(value):
    number = int(value, 0)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build-catalog", help="decrypt in memory and scan the eight stock parts")
    build.add_argument("--out", type=Path, default=CATALOG)
    build.add_argument("--firmware", type=Path)
    gap = commands.add_parser("unmodeled", help="rank unmapped observed MMIO pages and show their callers")
    gap.add_argument("--limit", type=positive)
    gap.add_argument("--confirmed", action="store_true", help="limit to pages with resolved unmapped reads/writes")
    mmio = commands.add_parser("query-mmio", help="look up an eight-digit address or a shorter hex prefix")
    mmio.add_argument("address_or_prefix")
    mmio.add_argument("--page", action="store_true", help="expand an exact address to its 4 KiB page")
    mmio.add_argument("--raw", action="store_true", help="also scan every aligned word in memory")
    mmio.add_argument("--firmware", type=Path)
    strings = commands.add_parser("query-str", help="find NUL-terminated ASCII strings and ARM/Thumb xrefs")
    strings.add_argument("pattern")
    strings.add_argument("--literal", action="store_true")
    strings.add_argument("--ignore-case", action="store_true")
    strings.add_argument("--limit", type=positive)
    strings.add_argument("--firmware", type=Path)
    task = commands.add_parser("task-profile", help="report entry-local references by task ID or all")
    task.add_argument("task_id_or_all")
    task.add_argument("--span", type=positive, default=256)
    for command in (gap, mmio, task):
        command.add_argument("--catalog", type=Path, default=CATALOG)

    args = parser.parse_args(argv)
    try:
        if args.command == "build-catalog":
            catalog = build_catalog(args.firmware)
            write_catalog(args.out, catalog)
            result = {"out": str(args.out), "bytes": args.out.stat().st_size, **catalog["stats"]}
        elif args.command == "query-str":
            result = query_strings(args.firmware, args.pattern, args.literal, args.ignore_case, args.limit)
        else:
            catalog = read_json(args.catalog)
            if catalog["schema"] != 2:
                raise ValueError("unsupported MMIO catalog schema")
            if args.command == "unmodeled":
                result = unmodeled(catalog, args.limit, args.confirmed)
            elif args.command == "query-mmio":
                start, end = address_range(args.address_or_prefix, args.page)
                result = query_mmio(catalog, start, end)
                if args.raw:
                    result["aligned_word_hits"] = aligned_mmio(args.firmware, start, end)
            else:
                result = task_profiles(catalog, args.task_id_or_all, args.span)
        print(json.dumps(result, indent=2, ensure_ascii=True))
    except (OSError, ValueError, re.error, KeyError) as exc:
        parser.exit(2, f"s1_re_index: {exc}\n")


if __name__ == "__main__":
    sys.exit(main())
