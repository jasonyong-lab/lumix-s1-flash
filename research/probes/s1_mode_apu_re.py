"""Read-only MC892 V2.40 mode-gate and APU0 dispatch evidence."""

import argparse
from collections import Counter
from functools import lru_cache
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
from zipfile import BadZipFile

from qemu.s1_hle_runner import load_sample
from s1_coproc_re import APU0Emulator, APU0Fault, APU0Word, APU0_ISA, direct_edges
from s1_re_index import Disassembler, Image, address_seeds, check_seed, int_operand, is_thumb, pc_literal, register
from s1_rtos_probe import BOOT_END, BOOT_START, boot_path, task_configs
from s1_updater_map import DEFAULT_KEY_FILE, default_firmware, program_architecture


DISASM = "DISASM_VERIFIED"
OFFLINE = "OFFLINE_VERIFIED"
UNKNOWN = "UNKNOWN"
NOT_RUN = "NOT_RUN"
BASE = 0x130000
MODE = 0x028EFC98
GATE = 0x026D21FC
TASK_PHASE = 0x026D1C18
APU_BASE = 0x7B000000
APU_WORDS = (0x0210, 0x0218, 0x4865)
HOST_FLAG = 0x7B005BAC
RING = 0x7B005BB8
PROD = 0x7B005DB8
CONS = 0x7B005FC4
HOSTS = ("program", *(f"postboot{i}" for i in range(1, 6)))
SECTIONS = ("mode", "tasks", "apu", "dispatch")
CALLS = {"bl", "blx"}
CONDITIONAL = {"cbz", "cbnz", *(f"b{x}" for x in (
    "eq", "ne", "hs", "lo", "cs", "cc", "mi", "pl", "vs", "vc", "hi", "ls", "ge", "lt", "gt", "le"))}
BRANCHES = {"b", *CALLS, *CONDITIONAL}
REG = re.compile(r"r(?:[0-9]|1[012])|sb|sl|fp|ip|sp|lr|pc")
STORE = re.compile(r"str(b|h|d)?(?:eq|ne|hs|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)?")
MEM = re.compile(r"\[(\w+)(?:, (#-?(?:0x[\da-f]+|\d+)))?\]")
CALLER_CLOBBERED = {"r0", "r1", "r2", "r3", "ip", "lr"}


class AuditError(ValueError):
    """An expected stock instruction or data binding did not match."""


def expect(condition, description):
    if not condition:
        raise AuditError(description)


def arm_address(word):
    """Convert an APU0 data word address to an ARM byte address."""
    return APU_BASE + 2 * word


def mode_gate_ready(word):
    return word & 0xFF == 0x0F


def apply_mode_write(word, offset, op, value):
    """Apply a measured one-byte store or OR update to the guard word."""
    if not 0 <= offset < 4 or op not in {"store", "or"} or not 0 <= value <= 0xFF:
        raise ValueError("invalid mode byte update")
    shift = 8 * offset
    if op == "store":
        word &= ~(0xFF << shift)
    return word | (value << shift)


class ArmAudit:
    def __init__(self, disassembler, images):
        self.dis = disassembler
        self.images = images
        self.row = lru_cache(maxsize=65536)(self._row)

    def _row(self, name, site, thumb=True):
        image = self.images[name]
        off = site - image.base
        if not 0 <= off < len(image.data):
            return None
        rows = self.dis.rows(image.data, off, off + 4, thumb, count=1)
        if rows:
            _, width, op, args = rows[0]
            return width, op, args
        return None

    def branch_target(self, name, op, args):
        last = args.rsplit(", ", 1)[-1]
        if op in BRANCHES and last.startswith("#"):
            return (self.images[name].base + int_operand(last)) & 0xFFFFFFFF
        return None

    def insn(self, site, op, operands, name="program", *, thumb=True):
        row = self.row(name, site, thumb)
        expect(row and row[1:] == (op, operands), f"ARM instruction {site:08X}")
        return row[0]

    def edge(self, site, target, op="bl", name="program", *, thumb=True):
        row = self.row(name, site, thumb)
        expect(row and row[1] == op and self.branch_target(name, *row[1:]) == target,
               f"ARM {op} edge {site:08X} -> {target:08X}")

    def literal(self, site, value, name="program"):
        image = self.images[name]
        row = self.row(name, site)
        off = site - image.base
        literal = pc_literal(image.data, off, True)
        expect(row and row[1] == "ldr" and literal, f"ARM literal load at {site:08X}")
        _, pool, _ = literal
        expect(0 <= pool <= len(image.data) - 4 and struct.unpack_from("<I", image.data, pool)[0] == value,
               f"ARM literal value at {site:08X}")
        return pool + image.base

    def scalar(self, address, fmt="<I", name="program"):
        image = self.images[name]
        return struct.unpack_from(fmt, image.data, address - image.base)[0]

    def xrefs(self, targets):
        return {name: direct_edges(image.data, image.base, targets) for name, image in self.images.items()}


def stores_from_seed(arm, image, seed, targets, pointer_slots, nearby):
    """Follow one constant base along bounded direct ARM edges and register copies."""
    off, _, kind, rd, value = seed
    thumb = is_thumb(kind)
    name, origin = image.name, image.base + off
    width = arm.row(name, origin, thumb)[0]
    pending, seen = [(origin + width, register(rd), value, 0)], set()
    while pending:
        state = pending.pop()
        if state in seen:
            continue
        seen.add(state)
        site, reg, addr, it_left = state
        if not origin - 0x100 <= site < origin + 0x780:
            continue
        row = arm.row(name, site, thumb)
        if not row:
            continue
        width, op, args = row
        after = site + width
        old = (after, reg, addr, max(0, it_left - 1))
        if op.startswith("it"):
            pending.append((after, reg, addr, len(op) - 1))
            continue
        if op in BRANCHES:
            target = arm.branch_target(name, op, args)
            if op in CALLS:
                if reg not in CALLER_CLOBBERED:
                    pending.append(old)
                continue
            if target is not None:
                pending.append((target, reg, addr, 0))
            if op != "b" or it_left:
                pending.append(old)
            continue
        if op in {"bx", "bxj", "tbb", "tbh", "udf", "bkpt"} or re.match(r"pc,", args):
            continue
        if op.startswith(("pop", "ldm")) and re.search(r"\bpc\b", args):
            continue
        store = STORE.fullmatch(op)
        mem = MEM.search(args) if store or op == "ldr" else None
        writeback = "!" in args or "], " in args
        address = None
        if mem and mem[1] == reg:
            address = (addr + int_operand(mem[2] or "0")) & 0xFFFFFFFF
        if store and address is not None:
            size = {None: 4, "b": 1, "h": 2, "d": 8}[store[1]]
            if any(address < end and address + size > start for start, end in targets):
                yield site, address, size
        if op in {"stm", "stmia", "stmdb"} and args.split(", ", 1)[0].rstrip("!") == reg:
            size = 4 * len(REG.findall(args.partition("{")[2]))
            address = addr - size if op == "stmdb" else addr
            if any(address < end and address + size > start for start, end in targets):
                yield site, address, size
        if store or op.startswith(("cmp", "tst", "teq", "cmn", "stm")) or op in {"nop", "dmb", "dsb", "isb"}:
            if not writeback or not re.search(rf"\b{reg}\b", args):
                pending.append(old)
            continue
        operands = args.split(", ")
        dst = operands[0]
        result = None
        if op == "ldr" and address is not None and not writeback:
            result = pointer_slots.get(address)
        if op in {"mov", "movs"} and operands[1:] == [reg]:
            result = addr
        if op in {"add", "adds", "addw", "sub", "subs", "subw"} and operands[-1].startswith("#"):
            if operands[-2] == reg:
                delta = int_operand(operands[-1])
                result = (addr - delta if op.startswith("sub") else addr + delta) & 0xFFFFFFFF
        if result is not None and result != addr and not nearby(result):
            result = None
        if result is not None and REG.fullmatch(dst):
            pending.append((after, dst, result, old[-1]))
        clobbered = (dst == reg or (op.startswith("ldrd") and reg in operands[:2])
                     or (op.startswith(("ldm", "pop")) and re.search(rf"\b{reg}\b", args))
                     or (writeback and re.search(rf"\b{reg}\b", args)))
        if not clobbered or it_left:
            pending.append(old)


def store_census(arm, targets, pointer_slots=None):
    """Census literal, wide-immediate and nearby fixed-base store candidates."""
    pointer_slots = pointer_slots or {}
    ranges = [*targets, *((address, address + 4) for address in pointer_slots)]

    def nearby(value):
        return any(start - 0x1000 <= value < end + 0x1000 for start, end in ranges)

    limit = {address >> 16 for start, end in ranges for address in (start - 0x1000, start, end + 0xFFF)}
    result = {}
    for name, image in arm.images.items():
        found = set()
        count = 0
        for seed in address_seeds(image, nearby, arm.dis, limit_high=limit):
            if check_seed(arm.dis, image, seed):
                count += 1
                found.update(stores_from_seed(arm, image, seed, targets, pointer_slots, nearby))
        result[name] = {"address_seed_count": count, "stores": sorted(found)}
    return result


MODE_WRITES = (
    (0x4BC1DE, 0, "store", 0x0C, "下阶段准备"),
    (0x4BC356, 1, "store", 0x0C, "前阶段准备"),
    (0x4BC6FA, 1, "store", 0xFF, "前阶段 AVIO 等待完成"),
    (0x4BC8B6, 0, "store", 0xFF, "后阶段模式提交"),
    (0x4BCBD4, 2, "store", 1, "4BCB92 状态为零且各准备调用成功"),
    (0x4BCBE8, 2, "store", 2, "4BCB9E 准备失败或条件不满足"),
    (0x4BCC00, 2, "store", 2, "byte[2]==1 且 646896 返回零"),
    (0x4BCD7C, 2, "store", 0, "4BCD22 入参状态为零时清字段"),
    (0x4BCD7E, 3, "store", 0, "4BCD22 入参状态为零时清字段"),
    (0x4BD23C, 1, "or", None, "前阶段按调用实参置位"),
    (0x4BD246, 0, "or", None, "后阶段按调用实参置位"),
)

MODE_EXITS = (
    (0x4BC7E6, 0x3FF, "[02918048].bit8 = 1"),
    (0x4BC806, 0x416, "需要执行 4BC7FA，4F0622 非零且 [026D2244] 为零"),
    (0x4BC84C, 0x425, "[026D2218] 非零且 3C626A 返回零"),
    (0x4BC864, 0x42C, "497CB2 输出为零，重试准备后 497D80 仍非零"),
    (0x4BC89C, 0x436, "[026D2220] 非零、[026D221C] 为零，497E64 返回 1"),
    (0x4BC8C6, 0x454, "提交，写入完成字节、清过渡状态、切换新模式字段"),
)


def mode_report(arm, scatter, census, xrefs, configs):
    pool = arm.literal(0x4BC492, GATE)
    for site, op, args in (
        (0x4BC48A, "ldr", "r0, [r0]"), (0x4BC48E, "movw", "sb, #0x3f9"),
        (0x4BC7DA, "ldrb", "r0, [r5]"), (0x4BC7DC, "cmp", "r0, #0xf"),
        (0x4BC7D0, "str", "sb, [r4]"), (0x4BC7E0, "ldrh", "r0, [r6, #8]"),
        (0x4BC7E2, "lsls", "r0, r0, #0x17"), (0x4BC7C6, "cmp", "r0, #0xd"),
        (0x4BC1DC, "movs", "r0, #0xc"), (0x4BC1DE, "strb", "r0, [r6]"),
        (0x4BC498, "mov", "sl, #0xff"), (0x4BC6FA, "strb", "sl, [r5, #1]"),
        (0x4BC8B6, "strb", "sl, [r5]"), (0x4BC8BC, "str", "r0, [r5, #0x2c]"),
        (0x4BC8CA, "str", "r0, [r4]"), (0x4BC8CC, "movs", "r0, #1"),
        (0x4BD238, "ldrb", "r2, [r1, #1]"), (0x4BD23A, "orrs", "r2, r0"),
        (0x4BD23C, "strb", "r2, [r1, #1]"), (0x4BD242, "ldrb", "r2, [r1]"),
        (0x4BD244, "orrs", "r2, r0"), (0x4BD246, "strb", "r2, [r1]"),
        (0x4BBD06, "str", "r0, [r5, #8]"), (0x4BBD0A, "str", "r0, [r5, #0x18]"),
        (0x4BBD0E, "str", "r0, [r5, #0x20]"), (0x2BD82E, "movw", "r4, #0x112"),
        (0x2BD328, "ldr", "r1, [r0, #8]"), (0x2BD376, "cmp", "r0, #0xf7"),
        (0x2BD430, "movs", "r0, #2"), (0x4906BE, "movs", "r0, #1"),
        (0x5841E0, "ldrb", "r0, [r6, #4]"), (0x5841E2, "cmp", "r0, #2"),
        (0x5840FE, "movs", "r1, #2"), (0x584102, "strb", "r1, [r0, #4]"),
        (0x584DE6, "movs", "r0, #2"), (0x584DE8, "strb", "r0, [r4, #4]"),
        (0x584DF2, "mov", "r5, #0xf0000"), (0x584E1A, "movw", "r2, #0x124"),
        (0x584E18, "movs", "r0, #0xff"), (0x584E1E, "movw", "r1, #0x112"),
        (0x5546A6, "strd", "sb, r8, [r1]"), (0x5546B2, "ldr", "r0, [sp, #4]"),
        (0x2BD6FE, "cmp", "r0, #0xf0"), (0x5842E4, "cmp", "r0, #0xf0000"),
        (0x4BC16E, "movs", "r0, #0x73"), (0x4BC178, "movw", "r1, #0x112"),
        (0x5B19B8, "movs", "r0, #0x73"), (0x5B18DC, "cmp", "r2, #0x124"),
        (0x5B154E, "subs", "r2, #8"), (0x5B15C8, "cmp", "r1, #0xdf"),
        (0x369E84, "subs", "r3, r3, #1"), (0x53015C, "movw", "r2, #0x112"),
        (0x53014E, "strd", "r0, r7, [r4, #4]"),
        (0x5841E6, "strb", "r5, [r6, #4]"), (0x4BC5BC, "str", "r0, [r4]"),
        (0x4BC75E, "ldr", "r0, [r5, #0xc]"),
        (0x4BC354, "movs", "r0, #0xc"), (0x4BC356, "strb", "r0, [r4, #1]"),
        (0x4BCBB8, "movs", "r7, #1"), (0x4BCBD4, "strb", "r7, [r5, #2]"),
        (0x4BCB94, "movs", "r6, #2"), (0x4BCBE8, "strb", "r6, [r5, #2]"),
        (0x4BCC00, "strb", "r6, [r5, #2]"), (0x4BCD7A, "movs", "r0, #0"),
        (0x4BCD7C, "strb", "r0, [r5, #2]"), (0x4BCD7E, "strb", "r0, [r5, #3]"),
    ):
        arm.insn(site, op, args)
    for site, value in ((0x4BD1CE, MODE), (0x4BD170, MODE), (0x4BC1DA, GATE), (0x4BD236, GATE),
                        (0x4BD240, GATE), (0x4BC48C, 0x02918040), (0x584198, 0x026D22A8),
                        (0x4905BC, 0x0F0F004C), (0x4BC156, 0x3B201), (0x2BD340, 0x18011),
                        (0x4BC352, GATE), (0x4BCB84, GATE), (0x4BCD2A, GATE),
                        (0x5840FC, 0x026D22A8), (0x584DE0, 0x026D22A8), (0x5B154A, 0x3B12A),
                        (0x369E82, 0x3B202), (0x33B858, 0x3B201), (0x2ED34E, 0x026CE720)):
        arm.literal(site, value)
    for site, target, op in (
        (0x4BC500, 0x4BC5E0, "beq"), (0x4BC5E0, 0x4BC7DA, "b"), (0x4BC7DE, 0x4BC7D0, "bne"),
        (0x4BC75A, 0x4BC1D6, "bl"), (0x4BC78C, 0x4BC074, "bl"), (0x4BC17C, 0x554640, "bl"),
        (0x4BD174, 0x4BC484, "bl"), (0x4BD1D0, 0x4BC484, "bl"),
        (0x4BC8BE, 0x4BBCF2, "bl"), (0x4BC8C2, 0x490596, "bl"), (0x4BC7C2, 0x4BC7DA, "cbz"),
        (0x2BD838, 0x554762, "bl"), (0x2BD86A, 0x2BD6C4, "bl"), (0x2BD6D0, 0x2BD320, "bl"),
        (0x2BD378, 0x2BD430, "beq"), (0x2BD432, 0x4BD240, "bl"),
        (0x2BD762, 0x5842D6, "bl"), (0x584366, 0x584196, "b"), (0x5841F0, 0x4905BA, "bl"),
        (0x4905C2, 0x49BE76, "b"), (0x49BE80, 0x49BDF4, "bl"), (0x49BE5E, 0x49BD4C, "b"),
        (0x49BDF0, 0x4906BE, "b"), (0x4906C0, 0x4BD240, "b"),
        (0x5848F6, 0x584DCE, "bl"), (0x584950, 0x5840EC, "bl"), (0x584E22, 0x554640, "bl"),
        (0x2BD700, 0x2BD760, "beq"), (0x5842E8, 0x584360, "beq"),
        (0x5B19BC, 0x554762, "bl"), (0x5B19C8, 0x5B1B3C, "bl"), (0x5B1B74, 0x5B18C2, "b"),
        (0x5B18EC, 0x5B1548, "bl"), (0x5B15CC, 0x5B167A, "b"), (0x5B167A, 0x369E7A, "bl"),
        (0x369E7E, 0x2ED34E, "bl"), (0x369E92, 0x530114, "b"), (0x369EB6, 0x530114, "bl"),
        (0x369EA8, 0x34D5F4, "bl"), (0x34D640, 0x33B850, "bl"), (0x34D680, 0x33B850, "bl"),
        (0x33B85C, 0x530114, "bl"), (0x530166, 0x3BC31C, "bl"), (0x53016C, 0x3D4970, "bl"),
    ):
        arm.edge(site, target, op)
    for site, op, args in (
        (0xF617EA, "movs", "r0, #0xff"), (0xF61876, "cmp", "r0, #0x124"),
        (0xF614A2, "mov", "fp, #0xf0000"), (0xF614AA, "cmp", "r0, fp"),
        (0xF616C4, "str", "fp, [sp]"), (0xF616CA, "movw", "r0, #0x112"),
        (0xF616CE, "movs", "r2, #0xf0"),
    ):
        arm.insn(site, op, args, "postboot1")
    for site, target, op in ((0xF617EE, 0x554762, "bl"), (0xF61888, 0xF61492, "bl"),
                             (0xF614AC, 0xF614C0, "beq"), (0xF615A6, 0xF616C2, "b"),
                             (0xF616D4, 0x554640, "bl")):
        arm.edge(site, target, op, "postboot1")
    expect(configs[240][1] == 0xF617A5 and configs[59][1] == 0x5B1977 and configs[292][1] == 0x2BD81D,
           "three queue worker task descriptors")
    exits = []
    for site, state, condition in MODE_EXITS:
        arm.insn(site, "movw", f"r0, #{state:#x}")
        if state != 0x454:
            arm.edge(site + 4, 0x4BC5BC, "b")
        exits.append({"pc": site, "state": state, "condition": condition, "status": DISASM})
    copy = next(row for row in scatter if row["destination"] <= GATE and
                GATE + 4 <= row["destination"] + row["size"])
    copied_from = copy["r0"] + GATE - copy["destination"]
    initial = arm.scalar(copied_from)
    expect(initial == 0, "initial mode gate word")
    expected = {(site, GATE + offset, 1) for site, offset, _, _, _ in MODE_WRITES}
    expect(expected <= set(census["program"]["stores"]), "mode byte writer census coverage")
    other = {name: [row for row in report["stores"] if row not in expected or name != "program"]
             for name, report in census.items()}
    return {
        "status": DISASM, "state_address": MODE, "guard_address": GATE, "guard_literal": pool,
        "entry_pc": 0x4BC7DA, "accepted_pc": 0x4BC7E0, "mode": 1017, "required_low_byte": 15,
        "initial_copy": {"source": copied_from, "destination": GATE, "size": 4, "value": initial,
                         "routine": 0x1300C4, "status": DISASM},
        "byte_writers": [{"pc": pc, "offset": off, "operation": op, "value": value, "context": context,
                          "status": DISASM} for pc, off, op, value, context in MODE_WRITES],
        "bits": [
            {"bit": 0, "mask": 1, "writer": 0x4BD246, "source": "UI 状态提交路由 0x0F000001",
             "path": [0x584E22, 0xF617EE, 0xF61888, 0xF61492, 0xF616D4, 0x2BD762, 0x584196, 0x5841F0,
                      0x4905BA, 0x49BE76, 0x49BDF4, 0x49BD4C, 0x4906BE, 0x4BD240],
             "conditions": ["uiTSK240 将 Q255 类型 0x124、消息 0x0F0000 确认到 Q274，类型改为 0xF0",
                            "[026D22AC] == 2"], "status": DISASM},
            {"bit": 1, "mask": 2, "writer": 0x4BD246, "source": "uiTSK059 确认 0x03B201，uiTSK292 置位",
             "path": [0x4BC78C, 0x4BC17C, 0x5B19BC, 0x5B19C8, 0x5B18EC, 0x5B167A, 0x369E7A,
                      0x530114, 0x2BD838, 0x2BD86A, 0x2BD6D0, 0x2BD432, 0x4BD240],
             "conditions": ["4BC074 投递 Q115 的分支要求 [026D2328] == 0",
                            "[026CE720] 非零时 369E92 直接应答，零值时还检查参数及 [026D1E64]"],
             "status": DISASM},
            *({"bit": bit, "mask": 1 << bit, "writer": 0x4BC1DE,
               "source": "模式状态机初始化完成字节为 0x0C", "path": [0x4BC75A, 0x4BC1D6],
               "conditions": ["4BC754 的 4BD582 返回非零"], "status": DISASM} for bit in (2, 3)),
        ],
        "other_entry": {"pc": 0x4BC7C4, "requires": 0x0D, "selector_address": 0x026D2328,
                        "selector_nonzero_enters_state": 0x3F4, "status": DISASM},
        "ack_byte": {"address": GATE + 1, "or_callers": [s for s, t, _, _ in xrefs["program"] if t == 0x4BD236],
                     "used_by_mode": 944, "status": DISASM},
        "bit0_ui_latch": {"address": 0x026D22AC, "set_two_pcs": [0x584102, 0x584DE8],
                          "clear_pc": 0x5841E6, "request_pc": 0x584E22, "request_queue": 255,
                          "request_type": 0x124, "ack_pc": 0xF616D4, "ack_type": 0xF0, "ack_queue": 274,
                          "message": 0x0F0000, "handler_task": 240, "status": DISASM},
        "bit1_audio_ack": {"request_queue": 115, "request_pc": 0x4BC17C, "handler_task": 59,
                           "message": 0x3B201, "ack_queue": 274, "ack_type": 0x3B,
                           "ack_publisher": 0x530114, "ack_arms": [0x369E92, 0x369EB6, 0x33B85C], "status": DISASM},
        "exit_states": exits,
        "commit": {"state": 0x454, "calls": [0x4BBCF2, 0x490596], "message": 0x0F000015,
                   "state_fields_copied": [[12, 8], [28, 24], [36, 32]], "status": DISASM},
        "census": census, "additional_candidates": {k: v for k, v in other.items() if v},
        "unresolved": {"status": UNKNOWN, "items": ["动态指针、未建模寻址式、DMA 写入和镜头/卡/按键到 bit0 的完整事件归属"]},
        "runtime": NOT_RUN,
    }


TASK_CALLERS = {
    0x3F5892: (0x3F5818, "r1==1；r2==1 时先走 3F583E 的配置支路", 5),
    0x3F59A8: (0x3F594C, "3F5988 的 r4==0，564F44 返回零", 8),
    0x3F5A3C: (0x3F59D2, "3F5A1C 的 r5==0，564F44 返回值异于 1", 8),
    0x3F6790: (0x3F66CA, "3F6780 的 r6==1", 6),
    0x564FF6: (0x564F78, "685C78 的 r1 异于 8，准备描述符后调用", 1),
    0x565074: (0x565004, "685C78 的 r1 等于 8，复制附加 12 字节描述符后调用", 1),
    0x56512C: (0x5650F2, "旧阶段 == 3 且 [028E793C] 非零，清阶段和排队标志后重放参数", None),
    0x5FAE50: (0x5FADF6, "专用模式入口，第三参数取 4BED86", 0),
    0x5FAF0E: (0x5FAEC0, "专用模式入口，第三参数取 4BED86", 0),
    0x60BD40: (0x60BCDE, "专用模式入口，第五参数取 [02904C0A]", 2),
    0x60BDFA: (0x60BDAE, "专用模式入口，第五参数取 [02904C0A]", 3),
}

TASK_ROUTES = {
    0x3F76CA: "跳表传入的参数，r1 来源 UNKNOWN",
    0x3F7E1C: "r0/r1/r2=0/1/1",
    0x3F81F4: "564F44 异于 1，r0/r1/r2=0/1/0",
    0x3F8228: "564F44 等于 1，r1=0，走 56509A",
    0x3F82CC: "564F44 异于 1，r0/r1/r2=0/1/0",
    0x3F82D4: "r1=0，走 56509A",
    0x3F88F6: "r0/r1/r2=0/1/0",
    0x3F922C: "r0/r1/r2=1/1/1",
    0x3F9890: "[026C7750] == 1，清该字后传 r0/r1/r2=0/1/1",
    0x3FA224: "r0/r1/r2=0/0/0",
    0x3FA488: "r0/r1/r2=0/0/0",
    0x3FA7D4: "r0/r1/r2=0/0/0",
}


def task_rows(program):
    records, _ = task_configs(program, list(boot_path(program, BOOT_START, BOOT_END)))
    return {tid: (BASE + site, cfg[2]) for site, tid, cfg in records}


def xref_report(arm, xrefs, targets):
    return [
        {"segment": name, "pc": site, "target": target, "isa": isa, "kind": kind,
         "status": UNKNOWN if isa == "A32" else DISASM}
        for name, rows in xrefs.items() for site, target, isa, kind in rows
        if target in targets and (isa == "A32" or (arm.row(name, site) and
            arm.branch_target(name, *arm.row(name, site)[1:]) == target))
    ]


def tasks_report(arm, xrefs, configs):
    for site, value in (
        (0x564CA0, 0x026D1BFC), (0x564C90, 0x028E7938), (0x564CC8, 0x02918040),
        (0x564CEA, 0x564B9D), (0x5650F4, 0x026D1BFC), (0x565112, 0x028E7938),
        (0x564E70, 0xFFEDBBE1), (0x564E74, 0x026D1BFC), (0x2BD71E, 0xFFEDBBE1),
        (0x3F9606, 0x026C7728), (0x3F9624, 0x0F02000F), (0x3F84D8, 0x026C7778),
    ):
        arm.literal(site, value)
    for site, op, operands in (
        (0x564C72, "movs", "r0, #2"), (0x564C74, "mov", "r1, #-1"),
        (0x564CAE, "ldr", "r0, [r8, #0x1c]"), (0x564CCC, "str", "sb, [r8, #0x1c]"),
        (0x564CD2, "orr", "r1, r1, #4"), (0x564CD6, "str", "r1, [r0, #4]"),
        (0x564CF6, "strb", "sb, [r5, #4]"), (0x564CFA, "strb", "r7, [r5, #5]"),
        (0x3F581C, "mov", "r5, r1"), (0x3F586C, "cmp", "r5, #1"),
        (0x3F588E, "ldrh", "r1, [r4, #4]"), (0x685CB8, "cmp", "r8, #8"),
        (0x565100, "ldr", "r0, [r2, #0x1c]"), (0x56510E, "cmp", "r0, #3"),
        (0x565116, "str", "r1, [r2, #0x1c]"), (0x565118, "ldrb", "r2, [r0, #4]"),
        (0x56511E, "strb", "r1, [r0, #4]"), (0x564ED2, "str", "r0, [r7, #0x1c]"),
        (0x564EB8, "str", "r0, [r7, #0x1c]"), (0x564D28, "str", "r1, [r2, #0x1c]"),
        (0x564E82, "tbb", "[pc, r0]"), (0x564BAE, "tbb", "[pc, r0]"),
        (0x2BD720, "ldr", "r0, [r4, #8]"), (0x2BD724, "cmp", "r1, #0xc"),
        (0x3F965A, "cmp", "r1, #0x49"), (0x3F9880, "ldr", "r0, [r6, #0x28]"),
        (0x3F84DA, "movs", "r0, #1"), (0x3F84DE, "subs", "r1, #0x50"),
        (0x3F84E0, "str", "r0, [r1, #0x28]"), (0x3F9226, "movs", "r2, #1"),
    ):
        arm.insn(site, op, operands)
    for site, target, op in (
        (0x564C78, 0x293CAC, "b"), (0x564C8C, 0x564C72, "bl"), (0x564CB2, 0x564CC2, "cbz"),
        (0x564CC4, 0x4A43CC, "bl"), (0x564CDC, 0xF681D0, "bl"), (0x564CE6, 0xF68124, "bl"),
        (0x564CF0, 0xF67EBE, "bl"), (0x3F586E, 0x3F5886, "beq"), (0x3F5876, 0x56509A, "bl"),
        (0x685CC4, 0x685CEC, "beq"), (0x5D13F0, 0x685C78, "bl"),
        (0x685CE2, 0x564F78, "bl"), (0x685D0E, 0x565004, "bl"),
        (0x564FE6, 0xF684CA, "bl"), (0x565064, 0xF684CA, "bl"),
        (0x564ED4, 0x5650F2, "bl"), (0x56511C, 0x565130, "beq"),
        (0x2BD72A, 0x564E6A, "bl"), (0x564BEA, 0x554640, "bl"), (0x564EC4, 0x564D00, "bl"),
        (0x3F965E, 0x3F9880, "b"), (0x3F9884, 0x3F9894, "bne"),
    ):
        arm.edge(site, target, op)
    expect(0x564E86 + 2 * arm.scalar(0x564E87, "<B") == 0x564ED0, "replay Q274 jump table")
    expect(0x564BB2 + 2 * arm.scalar(0x564BB3, "<B") == 0x564BF6, "task callback jump table")
    arm.insn(0x564BF8, "subs", "r0, #0xa")
    arm.literal(0x564BF6, 0x12442A)
    arm.insn(0xF67F16, "str", "r8, [r4, #0x48]", "postboot1")
    arm.insn(0xF67F3C, "strb", "r1, [r0, #9]", "postboot1")
    arm.edge(0xF67F46, 0xF67EAA, name="postboot1")
    arm.edge(0xF67EB0, 0x5A7A1C, "b", "postboot1")
    arm.literal(0xF67EAC, 0xC74274, "postboot1")
    expect(arm.scalar(0xC74274) == 251, "activated worker request queue")
    expect(arm.scalar(0x7CA318) == 0x3F95F9, "mode message handler pointer")
    activated = []
    for i, expected_entry in enumerate((0xF689E3, 0xF68841, 0xF6F287)):
        site = 0xF67EFE + 8 * i
        parameter = 0xC73BE8 + 4 * i
        arm.literal(site - 4, parameter, "postboot1")
        arm.insn(site - 2, "ldr", "r0, [r0]", "postboot1")
        arm.edge(site, 0x54F34A, name="postboot1")
        tid = arm.scalar(parameter)
        config_site, entry = configs[tid]
        expect(tid == 237 + i and entry == expected_entry, f"uiTSK{237+i} config")
        activated.append({"task_id": tid, "pc": site, "entry": entry & ~1, "descriptor": parameter,
                          "config_pc": config_site, "status": DISASM})
    refs = xref_report(arm, xrefs, {0x564C7C, 0xF67EBE, 0x3F5818, 0x564F78, 0x565004, 0x5650F2,
                                    0x685C78, 0x5D1378, *(owner for owner, _, _ in TASK_CALLERS.values())})
    expect({row["pc"] for row in refs if row["target"] == 0x564C7C} == set(TASK_CALLERS), "task caller census")
    expect({row["pc"] for row in refs if row["target"] == 0x3F5818} == set(TASK_ROUTES), "UI caller census")
    callers = []
    kind_sites = {0x3F59A8: 0x3F59A2, 0x3F5A3C: 0x3F5A36, 0x3F6790: 0x3F678A,
                  0x5FAE50: 0x5FAE4A, 0x5FAF0E: 0x5FAF08}
    for site, (owner, guard, kind) in TASK_CALLERS.items():
        arm.edge(site, 0x564C7C)
        if kind is not None:
            arm.insn(kind_sites.get(site, site - 2), "movs", f"r0, #{kind}")
        callers.append({"pc": site, "routine": owner, "call_kind_r0": kind, "guard": guard, "status": DISASM})
    expect(configs[292][1] == 0x2BD81D, "Q274 consumer task config")
    return {
        "status": DISASM, "entry": 0x564C7C, "phase_address": TASK_PHASE, "activation_branch": 0x564CC2,
        "phase": {"0": "启动并写 1", "1": "保存参数", "2": "保存参数", "3": "保存参数并置排队标志"},
        "side_effects": {"busy_address": 0x02918044, "start_busy_mask": 4, "stop_busy_mask": 8,
                         "request": 0x028E7938, "callback": 0x564B9C, "activation": 0xF67EBE},
        "callers": callers,
        "kind5_upstream": [{"pc": site, "argument_condition": desc} for site, desc in TASK_ROUTES.items()],
        "kind5_message": {"id": 0x0F020058, "path": [0x3F95F8, 0x3F9624, 0x3F965E, 0x3F9890, 0x3F5892],
                          "handler_pointer": 0x7CA318, "pending_word": 0x026C7750, "required_value": 1,
                          "pending_writer": 0x3F84E0, "pending_reset_writers": [0x3F6824, 0x3F9888],
                          "physical_producer": UNKNOWN, "status": DISASM},
        "kind1_path": {"chain": [0x5D1378, 0x5D13F0, 0x685C78],
                       "arms": [[0x685CE2, 0x564F78, 0x564FF6], [0x685D0E, 0x565004, 0x565074]]},
        "replay": {"queue": 274, "consumer_task": 292, "message": 0x124420,
                   "path": [0x564B9C, 0x564BF6, 0x564BEA, 0x2BD838, 0x2BD86A, 0x2BD72A,
                            0x564ED0, 0x564ED4, 0x5650F2, 0x56512C],
                   "start_ack_message": 0x12441F, "callback_case": 1, "pending_byte": 0x028E793C,
                   "status": DISASM},
        "task_activations": activated, "direct_edges": refs,
        "unresolved": {"status": UNKNOWN, "items": ["固件上游间接分派与物理输入的逐条归属"]},
        "runtime": NOT_RUN,
    }


# Each row lists the literal command ID from r0 and the ARM sources of r1..r3.
STARTUP_COMMANDS = (
    (0x2EE69E, 0x008F, ("u16[00159222]", "u16(3CBAD6())", 0)),
    (0x2EE6AA, 0x002D, (0, 0, 0)),
    (0x2EE6BC, 0x00B4, (0x744, "u16[001B6A04]", 0)),
    (0x2EE6CE, 0x00B5, (0xA50, "u16[001B6A06]", 0)),
    (0x2EE6E0, 0x0081, ("u16[00194E40]", "u16[00194E42]", "u16[00194E44]")),
    (0x2EE6F2, 0x0082, ("u16[00194E46]", "u16[00194E48]", "u16[00194E4A]")),
    (0x2EE6FE, 0x0088, ("u8[00194E1E]", 0, 0)),
    (0x2EE710, 0x0085, ("u16[00194E6C]", "u16[00194E6E]", "u16[00194E70]")),
    (0x2EE71C, 0x0086, ("u16[00194E72]", "u16[00194E74]", "u16[00194E76]")),
    (0x2EE72E, 0x0087, ("u16[00194E78]", "u16[00194E78]", "u16[00194E7A]")),
    (0x2EE73E, 0x00F1, ("u16[001B69FC]", "u16[001B69FC]", "u16[001B69FC]")),
    (0x2EE74A, 0x0036, (0, 0, 0)),
    (0x2EE75E, 0x00AB, ("u16[001B69EC]", "u16[001B69EE]", "u16[001B69F0]")),
    (0x2EE792, 0x00A2, (1, 0, 0)),
    (0x2EE79E, 0x0022, (0, 0, 0)),
    (0x2EE7AE, 0x00B2, ("u16[001B6830]", "u16[001B6832]", 0)),
    (0x2EE7C2, 0x00B3, ("u16[001B6834]", "u16[001B6836]", "u16[001B6838]")),
)


def startup_commands(arm):
    rows = arm.dis.rows(arm.images["program"].data, 0x2EE672 - BASE, 0x2EE7C6 - BASE, True)
    calls = []
    command = None
    for offset, _, op, args in rows:
        if op in CALLS and arm.branch_target("program", op, args) == 0x4C4E38:
            calls.append((offset + BASE, command))
        if op == "movs" and args.startswith("r0, #"):
            command = int_operand(args.split(", ")[1])
    expect(calls == [(site, cmd) for site, cmd, _ in STARTUP_COMMANDS], "ordered startup publishers and IDs")
    guards = {0x008F: "u16[001B69E2].bit12 == 0",
              0x00A2: "u8[001B69E0].bit7 == 0 且 3816D4() 的 bit0 等于 1",
              0x0022: "同 0x00A2"}
    return [{"ordinal": i, "pc": site, "id": cmd, "arguments": args,
             "guard": guards.get(cmd, "进入启动发布路径"), "status": DISASM}
            for i, (site, cmd, args) in enumerate(STARTUP_COMMANDS, 1)]


def audio_object(arm):
    """Resolve the three host object fields consumed by the deferred callback."""
    gpio_pool = 0x7F081C10
    arm.literal(0x4C478A, gpio_pool)
    arm.insn(0x4C478C, "subs", "r2, #0xc")
    arm.insn(0x4C478E, "str", "r2, [r0, #0x20]")
    arm.literal(0x4C4784, 0x00BFC110)
    arm.insn(0x4C4790, "ldr", "r1, [r1, #8]")
    arm.insn(0x4C4792, "str", "r1, [r0, #0x24]")
    arm.literal(0x4C479A, 0x7F085004)
    arm.insn(0x4C479C, "str", "r1, [r0, #0x2c]")
    ssp_base = arm.scalar(0x00BFC118)
    expect(ssp_base == 0x7F042000, "SSP2 audio object base")
    return [{"offset": offset, "arm_pc": host, "apu_pc": apu, "word": word, "address": address,
             "status": DISASM} for offset, host, apu, word, address in (
        (0x20, 0x4C478E, 0x4003, 0x0292, gpio_pool - 0xC),
        (0x24, 0x4C4792, 0x4009, 0x0290, ssp_base),
        (0x2C, 0x4C479C, 0x4015, 0x028C, 0x7F085004),
    )]


def apu_arm_report(arm, xrefs, configs, census):
    for site, target, op in (
        (0x5B19A0, 0x300ACC, "bl"), (0x300B02, 0x2EE4EA, "bl"), (0x2EE50A, 0x2ED34E, "bl"),
        (0x2EE546, 0x2EE586, "beq"), (0x2EE640, 0x4C46E6, "bl"), (0x2EE67E, 0x2EE6A2, "bmi"),
        (0x2EE688, 0x3CBAD6, "bl"), (0x2EE780, 0x2EE7A2, "bmi"), (0x2EE782, 0x3816D4, "bl"),
        (0x2EE788, 0x2EE7DE, "beq"), (0x2EE7D0, 0x4C4C1C, "bl"), (0x4C4C1C, 0x299DE4, "b"),
        (0x299EC6, 0x4C67C2, "bl"), (0x299F94, 0x4C67C2, "bl"), (0x29A0F0, 0x4C67C2, "bl"),
        (0x29DB14, 0x299F84, "b"), (0x299F90, 0x299FD2, "cbz"), (0x299FD6, 0x29A0AC, "b"),
    ):
        arm.edge(site, target, op)
    for site, value in ((0x4C4752, 0x7B000400), (0x4C475A, 0x026CE9D0), (0x4C4E3E, 0x026CEA34),
                        (0x4C4E4A, 0x026CEA38), (0x4C67C2, 0x026CE9D0), (0x299DFC, 0x7F042000),
                        (0x299F84, 0x7F085004), (0x2EE678, 0x001B69E2), (0x2EE680, 0x00159000),
                        (0x2EE7A2, 0x001B6832)):
        arm.literal(site, value)
    for site, op, operands in (
        (0x4C472E, "mov", "r4, #0x7b000000"), (0x4C47AC, "adds", "r1, #8"),
        (0x4C4736, "mov", "r1, #0x10000"), (0x4C4742, "stm", "r3!, {r1, r2, r4}"),
        (0x4C47AE, "str", "r0, [r1]"), (0x4C47D8, "ldr", "r0, [r0, #0x58]"),
        (0x4C47DA, "add", "r0, r4, r0, lsl #1"), (0x4C47DE, "str", "r0, [r6, #0x64]"),
        (0x4C4838, "movw", "r1, #0x4918"), (0x4C483E, "str", "r1, [r6, #0x58]"),
        (0x4C4850, "movw", "r1, #0x50e0"), (0x4C4856, "str", "r1, [r6, #0x68]"),
        (0x4C4E40, "movw", "ip, #0x54ec"), (0x4C4E58, "adds", "r0, r6, #1"),
        (0x4C4E5C, "cmp", "r0, r7, lsl #26"), (0x4C4E66, "and", "r1, r6, #0x3f"),
        (0x4C4E6E, "strh", "r4, [r0, r1, lsl #3]"), (0x4C4E7A, "strh", "r5, [r0, #2]"),
        (0x4C4E84, "strh", "r2, [r0, #4]"), (0x4C4E8E, "strh", "r3, [r0, #6]"),
        (0x4C4EA0, "adds", "r0, r0, #1"), (0x4C4EA2, "str", "r0, [ip, #0x200]"),
        (0x4C67C4, "ldr", "r1, [r1, #0x58]"), (0x4C67C6, "str", "r0, [r1, #0x7bc]"),
        (0x299EC4, "movs", "r0, #1"), (0x299F92, "movs", "r0, #0"), (0x29A0EE, "movs", "r0, #1"),
        (0x299F8C, "ubfx", "r0, r0, #2, #1"), (0x299F76, "movs", "r0, #0x12"),
        (0x2EE67C, "lsls", "r0, r0, #0x13"), (0x2EE77E, "lsls", "r0, r0, #0x18"),
    ):
        arm.insn(site, op, operands)
    expect(configs[59][1] == 0x5B1977, "APU boot task config")
    data_table = arm_address(0x056C)
    expect(data_table + 0x50E0 == RING and RING + 0x200 == PROD and data_table + 0x54EC == CONS
           and data_table + 0x4918 + 0x7BC == HOST_FLAG, "ARM/APU object-layout binding")
    expect((0x4C67C6, HOST_FLAG, 4) in census["program"]["stores"], "APU0 host flag object's store census")
    edges = xref_report(arm, xrefs, {0x4C4E38, 0x4C67C2})
    hist = Counter(row["kind"] for row in edges if row["target"] == 0x4C4E38)
    return {
        "status": DISASM, "boot_task": 59, "boot_entry": configs[59][1] & ~1,
        "startup_chain": [0x5B19A0, 0x300B02, 0x2EE4EA, 0x2EE640, 0x4C46E6],
        "commands": startup_commands(arm), "publish_entry": 0x4C4E38,
        "direct_publish_edges": dict(sorted(hist.items())),
        "ring": {"base": RING, "slot_bytes": 8, "slots": 64, "capacity": 63, "prod": PROD, "cons": CONS,
                 "fields": ["id", "arg0", "arg1", "arg2"], "format": "4xLE16", "counter_format": "LE32",
                 "arm_stores": [0x4C4E6E, 0x4C4E7A, 0x4C4E84, 0x4C4E8E, 0x4C4EA2],
                 "zero_id_publishes": False, "ring_full_returns": 0},
        "host_flag": {"address": HOST_FLAG, "pc": 0x4C67C6, "bytes": 4,
                     "startup_chain": [0x2EE7D0, 0x4C4C1C, 0x299DE4, 0x299EC6, 0x4C67C2],
                     "irq_chain": [0x29DAEE, 0x29DB14, 0x299F84], "logical_arm_irq": 18,
                     "arm_config_mmio": 0x7F042000, "branch_bit": 2, "branch_register": 0x7F085008,
                     "irq_write_zero": 0x299F94, "irq_write_one": 0x29A0F0},
        "audio_object_fields": audio_object(arm),
        "mailboxes": [
            {"word": word, "address": arm_address(word), "bytes": size, "arm_writer": UNKNOWN,
             "apu_writers": pcs, "status": DISASM}
            for word, size, pcs in ((0x0210, 4, [0x405F, 0x3EDA, 0x424F]),
                                    (0x0218, 4, [0x053F, 0x3EC8]), (0x4865, 2, [0x3EF6]))
        ],
        "arm_store_census": census,
        "boot_data_load": {"arm_base": APU_BASE, "bytes": 0x10000, "descriptor_pc": 0x4C4742,
                           "call_pc": 0x4C474E, "status": DISASM},
        "history": {"source": "docs/re-mc892-apu-startup.md", "duration_s": 45, "prod": 17, "cons": 0,
                    "idle_pc": 0x3EB3, "flag_write_value": 1, "consumer_counts": {"3196": 0, "41F3": 0, "4807": 0}},
        "unresolved": {"status": UNKNOWN, "items": ["长程指针/硬件主设备对邮箱的写入",
                        "ARM SSP2 IRQ 与 APU0 槽 3 的物理关联，及零售自然首个事件的时序"]},
        "runtime": NOT_RUN,
    }


def apu_insn(cpu, pc, operation, *, operand=None, selector=None):
    try:
        ins = cpu.decode(pc)
    except APU0Fault as exc:
        raise AuditError(f"APU0 decode at {pc:04X}") from exc
    expect(ins.operation == operation, f"APU0 {operation} at {pc:04X}")
    if operand is not None:
        encoded = ins.words[-1]
        if len(ins.words) == 4:
            encoded |= ins.words[2] << 16
        expect(encoded == operand, f"APU0 operand at {pc:04X}")
    if selector is not None:
        expect(ins.words[1] == selector, f"APU0 selector at {pc:04X}")
    return ins


def apu_edge(cpu, pc, target, operation="branch", selector=None):
    ins = apu_insn(cpu, pc, operation, selector=selector)
    high, low = ins.words[-2:]
    delta = (high << 16) | low
    if delta & 0x80000000:
        delta -= 1 << 32
    expect(ins.words[1] & 0x20 and pc + len(ins.words) + delta == target,
           f"APU0 relative {operation} {pc:04X} -> {target:04X}")
    return {"pc": pc, "target": target, "operation": operation, "delay_slots": ins.words[1] >> 14,
            "status": DISASM}


def apu_boot(parts, timer_read=None, object_fields=()):
    cpu = APU0Emulator(parts["apu0_code_i"], parts["apu0_data_i"], timer_read=timer_read)
    pointer = 0x7B00A000
    for field in object_fields:
        cpu.arm_write(pointer - APU_BASE + field["offset"], 4, field["address"])
    handshake = cpu.probe_handshake(pointer)
    expect(handshake["status"] == "second_reply_written" and handshake["object_58"] == 0x056C,
           "APU0 handshake and table base")
    for _ in range(32):
        if cpu.pc == 0x3EB3:
            return cpu
        expect(cpu.step() is None, f"APU0 boot at {cpu.pc:04X}")
    raise AuditError("APU0 did not reach main loop")


def wake_fixture(parts, host_flag):
    """Enter the original callback with a synthetic SRAM pointer and a fixed timer."""
    clocks = []

    def timer_read(address):
        clocks.append(address)
        return 0x1234

    cpu = apu_boot(parts, timer_read)
    cpu.arm_write(HOST_FLAG - APU_BASE, 4, host_flag)
    scratch = 0x6000
    cpu.arm_write(2 * 0x028C, 4, 2 * scratch)
    cpu.state.pc, cpu.state.lr = 0x0527, APU0Word(0x3EB3)
    first = len(cpu.accesses)
    for _ in range(20):
        if cpu.pc == 0x3EB3 or cpu.step() is not None:
            break
    expect(cpu.pc == 0x3EB3, "APU0 synthetic callback return")
    stores = [{"pc": access.instruction.pc, "value": access.value.value}
              for access in cpu.accesses[first:] if access.kind == "W" and access.address == 0x0218]
    callback_value = cpu.arm_read(2 * 0x0218, 4)
    expect(callback_value == int(bool(host_flag)) and len(stores) == callback_value
           and cpu.arm_read(2 * scratch, 4) == 0x3000, "APU0 callback predicate and SRAM store")
    for _ in range(50):
        if cpu.step() is not None or cpu.pc == 0x3EB3:
            break
    expect(cpu.pc == (0x4213 if host_flag else 0x3EB3) and cpu.arm_read(2 * 0x0218, 4) == 0,
           "APU0 loop wake boundary")
    expect(cpu.arm_read(2 * 0x0210, 4) == 0, "APU0 offline fixture 0210 state")
    return {"host_flag": host_flag, "callback_writes_0218": stores, "after_callback": callback_value,
            "after_main": cpu.arm_read(2 * 0x0218, 4), "pc": cpu.pc, "timer_reads": clocks,
            "mailbox_02a0": cpu.arm_read(2 * 0x02A0, 4), "status": OFFLINE}


def real_pointer_fixture(parts, object_fields):
    """Test the callback's MMIO address using the ARM-derived object fields."""
    cpu = apu_boot(parts, object_fields=object_fields)
    for field in object_fields:
        expect(cpu.arm_read(2 * field["word"], 4) == field["address"],
               f'APU0 copied object field to M[{field["word"]:04X}]')
    cpu.arm_write(HOST_FLAG - APU_BASE, 4, 1)
    cpu.state.pc, cpu.state.lr = 0x0527, APU0Word(0x3EB3)
    for _ in range(20):
        if cpu.step() is not None:
            break
    expect(cpu.pc == 0x0531 and cpu.halt and cpu.halt["reason"] == "DATA_OOB"
           and cpu.halt["detail"] == {"byte_offset": 0x7F085004, "size": 4},
           "APU0 callback's first output access")
    value = cpu.state.get(1).require("callback output source")
    expect(value == 0x3000 and cpu.arm_read(2 * 0x0218, 4) == 0, "APU0 callback output source")
    return {"pc": cpu.pc, "address": 0x7F085004, "bytes": 4, "value": value,
            "stop": cpu.halt["reason"], "status": OFFLINE}


def flag_only_fixture(parts):
    cpu = apu_boot(parts)
    for index, (_, command, _) in enumerate(STARTUP_COMMANDS):
        cpu.arm_write(ring_slot(index) - APU_BASE, 2, command)
    count = len(STARTUP_COMMANDS)
    cpu.arm_write(PROD - APU_BASE, 4, count)
    cpu.arm_write(HOST_FLAG - APU_BASE, 4, 1)
    retired = len(cpu.trace)
    for _ in range(32):
        expect(cpu.step() is None, f"APU0 flag-only poll at {cpu.pc:04X}")
        if cpu.pc == 0x3EB3:
            break
    poll_retired = len(cpu.trace) - retired
    cons = cpu.arm_read(CONS - APU_BASE, 4)
    pending = [cpu.arm_read(2 * word, 4) for word in (0x0218, 0x0210, 0x02A0)]
    expect(cpu.pc == 0x3EB3 and poll_retired == 12 and cons == 0 and pending == [0, 0, 0],
           "APU0 flag without a vector stays idle")
    return {"pc": cpu.pc, "retired": poll_retired, "prod": count, "cons": cons, "status": OFFLINE}


def wake_report(parts, object_fields):
    cpu = apu_boot(parts)
    for site, op, operand, selector in (
        (0x3EB3, "direct_load", 0x020A, 0xD306), (0x3EB7, "long_frame", 0x03DE, 0x7180),
        (0x3EBB, "direct_store", 0x02A0, 0xD900), (0x3EBF, "direct_load", 0x0218, 0xD300),
        (0x3EC4, "direct_load", 0x3F810012, 0xD105), (0x3EC8, "direct_store", 0x0218, 0xD904),
        (0x3ED0, "direct_load", 0x0210, 0xD303), (0x3ED4, "test_immediate", 0x8163, None),
        (0x3EDA, "direct_store", 0x0210, 0xDB04), (0x3EE2, "direct_load", 0x4865, 0xC300),
        (0x3EF6, "direct_store", 0x4865, 0xCB10), (0x405F, "direct_store", 0x0210, 0xDB03),
        (0x0527, "direct_load", 0x028C, 0xD300), (0x052D, "shift_scalar", 0x3FE0, None),
        (0x052F, "literal16", 0x3000, None), (0x0532, "direct_load", 0x020A, 0xD306),
        (0x0539, "long_frame", 0x03DE, 0x7180), (0x053D, "predicated_literal8", 0x0040, None),
        (0x0309, "direct_load", 0x484A, 0xD300), (0x41F3, "direct_load", 0x0290, 0xD300),
        (0x4222, "direct_load", 0x0292, 0xD300), (0x4243, "direct_load", 0x0292, 0xD300),
        (0x4226, "unsigned_literal", 0x10000001, None), (0x4247, "unsigned_literal", 0x10000000, None),
        (0x053F, "direct_store", 0x0218, 0xD900), (0x41FC, "direct_store", 0x02A0, 0xDB00),
        (0x424E, "literal8", None, None), (0x424F, "direct_store", 0x0210, 0xDB00),
    ):
        apu_insn(cpu, site, op, operand=operand, selector=selector)
    for field in object_fields:
        apu_insn(cpu, field["apu_pc"], "direct_store", operand=field["word"])
    for site in (0x0531, 0x422C, 0x424D):
        expect(apu_insn(cpu, site, "store_indirect").words[0] == 0x1020, f"APU0 MMIO write at {site:04X}")
    expect(cpu.fetch(0x424E) == 0x4301, "APU0 producer immediate R0=1")
    expect(cpu.arm_read(2 * 0x484A, 4) == 0x0527, "APU0 callback slot 3 registration")
    obj = cpu.arm_read(2 * 0x020A, 4)
    expect(arm_address(obj + 0x03DE) == HOST_FLAG, "APU0 host flag binding")
    edges = [apu_edge(cpu, pc, target, op, selector) for pc, target, op, selector in (
        (0x3ECC, 0x41F3, "call", 0x3160), (0x3ED6, 0x3EB3, "branch", 0x1020),
        (0x3EDE, 0x3196, "call", 0x3360), (0x3EE7, 0x3EF2, "branch", 0x5020),
        (0x3EED, 0x4807, "call", 0x3360), (0x3F01, 0x3EB3, "branch", 0x1320),
    )]
    vector_target = apu_insn(cpu, 0x000E, "jump", operand=0x0295).words[1]
    vector_indirect = [pc for pc in range(vector_target, 0x0362) if cpu.fetch(pc) == 0x6E80]
    expect(len(vector_indirect) == 1, "APU0 slot 3 candidate indirect instruction")
    return {
        "main_pc": 0x3EB3, "edges": edges,
        "mailbox_conditions": [
            {"memory_word": 0x0218, "condition": "nonzero", "entry": 0x41F3, "status": DISASM},
            {"memory_word": 0x0210, "condition": "equals 1", "entry": 0x3196, "status": DISASM},
            {"memory_word": 0x4865, "condition": "nonzero after 3196", "entry": 0x4807, "status": DISASM},
        ],
        "slot3": {"vector": 0x000E, "wrapper": vector_target, "candidate_indirect_pc": vector_indirect[0],
                  "load_pc": 0x0309, "table_word": 0x484A, "callback": 0x0527, "irq_source": UNKNOWN},
        "callback": {"object_word": obj, "flag_displacement_words": 0x03DE, "flag_arm_address": HOST_FLAG,
                     "request_write": 0x053F, "required_flag": "nonzero", "pointer_word": 0x028C,
                     "output_pc": 0x0531, "output_address": 0x7F085004, "output_value": 0x3000,
                     "status": DISASM},
        "deferred": {"timer_arm_address": 0x7F020024, "write_busy": 0x41FC, "first_unknown": 0x4213,
                     "ssp_pointer_word": 0x0290, "gpio_pointer_word": 0x0292,
                     "gpio_address": 0x7F081C04,
                     "gpio_writes": [{"pc": 0x422C, "value": 0x10000001}, {"pc": 0x424D, "value": 0x10000000}],
                     "completion_write": 0x424F, "status": DISASM},
        "reset_word_0210": cpu.arm_read(2 * 0x0210, 4),
        "initial_image_words": {f"{word:04X}": struct.unpack_from("<H", parts["apu0_data_i"], 2*word)[0]
                                for word in APU_WORDS},
        "fixtures": [wake_fixture(parts, 0), wake_fixture(parts, 1)],
        "real_pointer_fixture": real_pointer_fixture(parts, object_fields),
        "flag_only_fixture": flag_only_fixture(parts),
    }


RING_RECORD = struct.Struct("<4H")


def ring_slot(counter):
    return RING + RING_RECORD.size * (counter & 0x3F)


def ring_full(producer, consumer):
    return (producer + 1) & 0x3F == consumer & 0x3F


def dispatch_fixture(parts, command, *, consumer=0, cached=False):
    """Exercise stock ring decode into its first unimplemented instruction."""
    cpu = apu_boot(parts)
    args = (0x012A, 0x9843, 0x1357)
    # The entering condition and LR are fixture inputs. All executed instructions are stock.
    cpu.state.pc, cpu.state.lr = 0x2EC8, APU0Word(0x3EE2)
    cpu.state.put(12, APU0Word(1))
    pos = 2 * 0x0562 if cached else ring_slot(consumer) - APU_BASE
    for i, value in enumerate((command, *args)):
        cpu.arm_write(pos + 2 * i, 2, value)
    if cached:
        cpu.arm_write(2 * 0x0276, 4, 1)
    cpu.arm_write(CONS - APU_BASE, 4, consumer)
    cpu.arm_write(PROD - APU_BASE, 4, (consumer + 1) & 0xFFFFFFFF)
    first = len(cpu.accesses)
    frame = None
    for _ in range(160):
        if cpu.pc == 0x2ED5:
            frame = cpu.state.get(7).require("dispatch frame base")
        fault = cpu.step()
        if fault is not None:
            break
    target, endpoint = (0x2F1F, 0x2F23) if command == 0x00B1 else (0x2F39, 0x2F44)
    readers = {0x130F, 0x1316, 0x131E, 0x1322}
    reads = [access.value.require("fixture command record", 0xFFFF) for access in cpu.accesses[first:]
             if access.kind == "R" and access.instruction.pc in readers]
    cons = cpu.arm_read(CONS - APU_BASE, 4)
    expected_cons = consumer if cached else (consumer + 1) & 0xFFFFFFFF
    expected_reads = [] if cached else [command, *args]
    expect(reads == expected_reads and cons == expected_cons, f"APU0 ring consumer layout, command {command:04X}")
    frame_offsets = (-1, -4, -3, -2)
    expect(frame is not None and [cpu.arm_read(2 * (frame + off), 2) for off in frame_offsets] == [command, *args],
           f"APU0 command frame layout, command {command:04X}")
    expect(cpu.pc == endpoint and cpu.halt and any(ins.pc == target for ins in cpu.trace),
           f"APU0 dispatch boundary, command {command:04X}")
    return {"id": command, "source_address": pos + APU_BASE, "cons_after": cons, "entry": target,
            "first_unknown": cpu.pc, "status": OFFLINE}


def instruction_gaps(cpu, start, end):
    """Inventory missing forms in one body using the known widths and prefix families."""
    pc, missing, covered = start, [], 0
    while pc < end:
        head = cpu.fetch(pc)
        try:
            ins = cpu.decode(pc)
        except APU0Fault:
            forms = APU0_ISA.get(head)
            width = (forms[0].width if forms else 4 if head >> 12 == 0xD else
                     3 if head >= 0xE000 else 2 if head >= 0xA000 else 1)
            source = "registered" if forms else "prefix candidate"
        else:
            width, source = len(ins.words), "registered"
            if ins.operation != "opaque":
                covered += 1
                pc += width
                continue
        missing.append({"pc": pc, "head": f"{head:04X}",
                        "selector": f"{cpu.fetch(pc+1):04X}" if width > 1 else None,
                        "width": width, "width_evidence": source, "status": UNKNOWN})
        pc += width
    return {"span": [start, end], "end_aligned": pc == end, "covered_rows": covered, "unknown_forms": missing}


def dispatch_report(parts):
    cpu = apu_boot(parts)
    compare = apu_insn(cpu, 0x2F19, "test_command", operand=0x00B1).words[-1]
    edges = [apu_edge(cpu, pc, target, op, selector) for pc, target, op, selector in (
        (0x3599, 0x2EC8, "call", 0xF360), (0x2EDA, 0x2F00, "branch", 0x9020),
        (0x2EE6, 0x2F00, "branch", 0x1321), (0x2EFC, 0x2F15, "branch", 0x1320),
        (0x2F02, 0x12ED, "call", 0xF360), (0x2F0D, 0x2F17, "branch", 0x5020),
        (0x2F1B, 0x2F39, "branch", 0x1322), (0x2F57, 0x2FE1, "branch", 0x1020),
        (0x2F5F, 0x2FA2, "branch", 0x9020), (0x308B, 0x3D71, "call", 0x3360),
    )]
    for site, op, operand in (
        (0x12ED, "direct_load", 0x482E), (0x12F9, "direct_load", 0x2FE2), (0x12FD, "long_frame", 0x100),
        (0x1300, "mask_consumer", 0x0FC2), (0x130F, "load_half", 0x8000), (0x1316, "frame", 0x4020),
        (0x131A, "direct_store", 0x2FE2), (0x131E, "frame", 0x4040), (0x1322, "frame", 0x4060),
        (0x132A, "direct_store", 0x0094), (0x132E, "direct_store", 0x0092),
        (0x2ED5, "direct_load", 0x0276), (0x2EE0, "direct_load", 0x0562), (0x2EEC, "direct_load", 0x0563),
        (0x2EF2, "direct_load", 0x0564), (0x2EF8, "direct_load", 0x0565),
        (0x2F1F, "direct_load", 0x1E66), (0x2F29, "direct_store", 0x1E58),
        (0x2F2D, "direct_load", 0x1E67), (0x2F35, "direct_store", 0x1E5A),
        (0x2F39, "direct_load", 0x020A), (0x2F3E, "direct_load", 0x3A1A), (0x2F42, "frame", 0x6308),
        (0x3078, "direct_store", 0x0562),
    ):
        apu_insn(cpu, site, op, operand=operand)
    bases = [0x2F6B, 0x2FA6, 0x2FED, 0x3012]
    for site in bases:
        apu_insn(cpu, site, "unsigned_literal", operand=0x059A)
    ring = cpu.arm_read(2 * 0x482E, 4)
    expect((arm_address(ring), arm_address(ring + 0x100), arm_address(0x2FE2)) == (RING, PROD, CONS),
           "APU0 ring address binding")
    ids = [command for _, command, _ in STARTUP_COMMANDS]
    unknown = instruction_gaps(cpu, 0x2EC8, 0x30A9)
    expect(unknown["end_aligned"], "APU0 dispatch width census alignment")
    return {
        "status": DISASM, "entry": 0x3196, "call_edges": edges,
        "consumer": {"entry": 0x12ED, "base_pointer_word": 0x482E, "base_word": ring,
                     "producer_displacement_words": 0x100, "consumer_word": 0x2FE2,
                     "args_read_pcs": [0x130F, 0x1316, 0x131E, 0x1322], "advance_pc": 0x131A},
        "cached_command": {"enable_word": 0x0276, "command_words": [0x0562, 0x0563, 0x0564, 0x0565],
                           "requires_nonzero_id": True, "next_pc": 0x2F15},
        "frame_layout": {"base_register": "R7", "unit": "word", "id": -1, "arg0": -4, "arg1": -3,
                         "arg2": -2, "status": OFFLINE},
        "first_dispatch": [
            {"condition": "equals", "id": compare, "compare_pc": 0x2F19, "target": 0x2F1F,
             "reads": [0x1E66, 0x1E67], "stores": [0x1E58, 0x1E5A], "linear_successor": 0x2F39,
             "first_unknown": 0x2F23, "status": DISASM},
            {"condition": "differs", "id": compare, "compare_pc": 0x2F19, "target": 0x2F39,
             "reads": [0x020A, 0x3A1A], "first_unknown": 0x2F44, "status": DISASM},
        ],
        "bank": {"word_base": 0x059A, "arm_base": arm_address(0x059A), "load_literal_pcs": bases,
                 "initial_first_le32": cpu.arm_read(2 * 0x059A, 4), "id_to_record_mapping": UNKNOWN},
        "startup_dispatch": [{"id": cmd, "target": 0x2F39, "handler": UNKNOWN} for cmd in ids],
        "fixtures": [dispatch_fixture(parts, cmd) for cmd in (*ids, compare)],
        "cached_fixtures": [dispatch_fixture(parts, cmd, cached=True) for cmd in (0x008F, compare)],
        "wrap_fixture": dispatch_fixture(parts, 0x002D, consumer=63),
        "instruction_census": unknown,
        "upstream_gaps": [{"pc": 0x319E, "form": "C140/0000", "status": UNKNOWN},
                          {"pc": 0x4213, "form": "C74E/0044", "status": UNKNOWN},
                          {"pc": 0x3EEB, "form": "C098/2103", "status": UNKNOWN},
                          {"pc": 0x3EFA, "form": "D7E7/E305", "status": UNKNOWN}],
        "runtime": NOT_RUN,
    }


def analyze(firmware=None, key_file=DEFAULT_KEY_FILE, section="all"):
    """Return evidence from the pinned stock archive using in-memory components."""
    expect(section in ("all", *SECTIONS), "invalid section")
    selected = SECTIONS if section == "all" else (section,)
    identity, entries, parts, payload = load_sample(firmware or default_firmware(), key_file,
                                                    (*HOSTS, "apu0_code_i", "apu0_data_i"))
    payload.release()
    integrity = {"model": identity["model"], "bcd": identity["bcd"], "sha256": identity["member_sha256"],
                 "segments_verified": list(entries), "status": OFFLINE}
    result = {"firmware": integrity, "sections": {}}
    sections = result["sections"]
    if any(name in selected for name in ("mode", "tasks", "apu")):
        arch = program_architecture(parts["program"], entries["program"]["member_offset"])
        bases = [BASE, *(desc[2] for desc in arch["overlays"])]
        images = {name: Image(name, base, parts[name], entries[name]["sha256"])
                  for name, base in zip(HOSTS, bases, strict=True)}
        with Disassembler() as dis:
            arm = ArmAudit(dis, images)
            targets = {0x4BD236, 0x4C4E38, 0x4C67C2, 0x564C7C, 0xF67EBE, 0x3F5818, 0x564F78, 0x565004,
                       0x5650F2, 0x685C78, 0x5D1378, *(owner for owner, _, _ in TASK_CALLERS.values())}
            refs = arm.xrefs(targets)
            configs = task_rows(parts["program"])
            if "mode" in selected:
                census = store_census(arm, [(GATE, GATE + 4)])
                sections["mode"] = mode_report(arm, arch["scatter"], census, refs, configs)
            if "tasks" in selected:
                sections["tasks"] = tasks_report(arm, refs, configs)
            if "apu" in selected:
                mailbox_ranges = [(arm_address(word), arm_address(word) + size)
                                  for word, size in zip(APU_WORDS, (4, 4, 2), strict=True)]
                objects = {0x026CEA28: arm_address(0x056C) + 0x4918, 0x026CEA34: arm_address(0x056C),
                           0x026CEA38: RING}
                census = store_census(arm, [*mailbox_ranges, (HOST_FLAG, HOST_FLAG + 4)], objects)
                sections["apu"] = apu_arm_report(arm, refs, configs, census)
                sections["apu"]["apu_wake"] = wake_report(parts, sections["apu"]["audio_object_fields"])
    if "dispatch" in selected:
        sections["dispatch"] = dispatch_report(parts)
    return result


def print_report(report):
    identity = report["firmware"]
    print(f'{identity["model"]} {identity["bcd"]}，{len(identity["segments_verified"])} 段 {identity["status"]}')
    for name, section in report["sections"].items():
        print(f'[{name}] {section["status"]}')
        if name == "mode":
            for row in section["bits"]:
                print(f'  bit{row["bit"]}  mask={row["mask"]:02X}  PC={row["writer"]:08X}  {row["source"]}')
            print(f'  1017 通过低字节 0x0F，完成状态 {section["commit"]["state"]} / 0x454')
        elif name == "tasks":
            for row in section["task_activations"]:
                print(f'  uiTSK{row["task_id"]}  PC={row["pc"]:08X}  入口={row["entry"]:08X}')
            print(f'  直接启动调用点 {len(section["callers"])} 个，阶段地址 0x026D1C18')
        elif name == "apu":
            commands = " ".join(f'{row["id"]:04X}' for row in section["commands"])
            print(f'  uiTSK059 启动命令序列 {commands}')
            print('  槽 3 回调检查 7B005BAC，非零时走 0218 → 41F3 → 0210 → 3196')
        else:
            print('  ID 00B1 先到 2F1F，其余 ID 到 2F39')
            print(f'  原厂微码隔离执行 {len(section["fixtures"])} 例，深层 ID 映射 {UNKNOWN}')
        print(f'  本轮零售 QEMU/实机 {section["runtime"]}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firmware", type=Path, help="stock MC892 V2.40 ZIP or BIN")
    parser.add_argument("--key-file", type=Path, default=DEFAULT_KEY_FILE, help="existing local key file")
    parser.add_argument("--json", action="store_true", help="emit structured evidence")
    parser.add_argument("--section", choices=("all", *SECTIONS), default="all")
    args = parser.parse_args(argv)
    try:
        report = analyze(args.firmware, args.key_file, args.section)
    except AuditError as exc:
        parser.exit(1, f"固件分析失败，{exc}\n")
    except (OSError, ValueError, BadZipFile, struct.error, subprocess.SubprocessError):
        parser.exit(1, "固件读取、摘要校验或反汇编失败。请检查本地输入及反汇编依赖。\n")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_report(report)


if __name__ == "__main__":
    main()
