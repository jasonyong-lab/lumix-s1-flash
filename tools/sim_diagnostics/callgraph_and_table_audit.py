"""Audit Thumb call sites, PTP capabilities and color anchors in saved RAM."""

from __future__ import annotations

from bisect import bisect_right
import re
from struct import Struct

from pc_rel_tracer import INSTRUCTION, scan_thumb_pcrel_refs


U16, U32, T32 = Struct("<H"), Struct("<I"), Struct("<HH")
CALL_PREFIX = re.compile(rb"[\xf0-\xf7]")
LITERAL_LOAD = re.compile(
    r"ldr(?:\.[nw])?\s+(\w+),\s*\[pc(?:,\s*#(-?(?:0x[0-9a-f]+|\d+)))?\]"
)
COLOR_KEYWORDS = (
    "ColorMatrix", "ColMat", "COL_MAT", "ColorLut", "3D_LUT", "LUT3D",
    "Gamma", "YCC", "PictStyle", "PICT_STYLE", "PhotoStyle", "Monochrome",
    "VIVID", "Cinelike", "VLog", "V-Log",
)
COLOR_PATTERN = re.compile(b"|".join(re.escape(term.encode()) for term in COLOR_KEYWORDS), re.I)
NON_TEXT = re.compile(rb"[^\x09\x0a\x0d\x20-\x7e]")


def _decode_call(pc, hw1, hw2):
    if hw1 & 0xf800 != 0xf000 or hw2 & 0xc000 != 0xc000:
        return None
    bl = bool(hw2 & 0x1000)
    if not bl and hw2 & 1:  # BLX immediate reserves H=0.
        return None
    sign = (hw1 >> 10) & 1
    i1 = 1 ^ ((hw2 >> 13) & 1) ^ sign
    i2 = 1 ^ ((hw2 >> 11) & 1) ^ sign
    delta = (i1 << 23) | (i2 << 22) | ((hw1 & 0x3ff) << 12) | ((hw2 & 0x7ff) << 1)
    delta -= sign << 24
    origin = pc + 4 if bl else (pc + 4) & ~3
    return ("bl" if bl else "blx"), (origin + delta) & 0xffffffff


def find_callers_and_ptr_refs(data, base_addr, target_addrs):
    """Find aligned call candidates and exact pointers, with eight words per side."""
    targets = sorted({addr & ~1 for addr in target_addrs})
    nearby = {}
    for target in targets:
        for delta in (-2, 0, 2):
            nearby.setdefault((target + delta) & 0xffffffff, []).append(target)
    calls, pointers = [], []
    if targets:
        for match in CALL_PREFIX.finditer(data, 1, len(data) - 2):
            offset = match.start() - 1
            pc = base_addr + offset
            if pc % 2:
                continue
            hw1, hw2 = T32.unpack_from(data, offset)
            decoded = _decode_call(pc, hw1, hw2)
            if decoded and decoded[1] in nearby:
                kind, dest = decoded
                calls.append({"pc": hex(pc), "offset": hex(offset), "kind": kind,
                              "target": hex(dest), "halfwords": [hex(hw1), hex(hw2)],
                              "matched_entries": [hex(addr) for addr in nearby[dest]]})

    for target in targets:
        for ptr in (target, target | 1):
            needle = U32.pack(ptr)
            offset = data.find(needle)
            while offset >= 0:
                addr = base_addr + offset
                if addr % 4 == 0:
                    before = range(max((-base_addr) % 4, offset - 32), offset, 4)
                    after = range(offset + 4, min(offset + 36, len(data) - 3), 4)
                    pointers.append({
                        "address": hex(addr), "offset": hex(offset), "value": hex(ptr),
                        "target": hex(target),
                        "before": [hex(U32.unpack_from(data, pos)[0]) for pos in before],
                        "after": [hex(U32.unpack_from(data, pos)[0]) for pos in after],
                    })
                offset = data.find(needle, offset + 1)
    pointers.sort(key=lambda row: int(row["address"], 16))
    return {"window_base": hex(base_addr), "window_size": len(data),
            "direct_calls": calls, "pointer_refs": pointers}


def dump_u16_capability_array(data, base_addr, start_addr):
    """Read up to 256 LE16 values and record the observed stop condition."""
    start = start_addr - base_addr
    if start_addr % 2 or not 0 <= start <= len(data) - 2:
        raise ValueError("capability array starts outside aligned readable data")
    values = []
    terminator = None
    available = (len(data) - start) // 2
    for index in range(min(256, available)):
        offset = start + index * 2
        word, = U16.unpack_from(data, offset)
        if word in (0, 0xffff):
            terminator = {"address": hex(base_addr + offset), "value": f"0x{word:04x}"}
            break
        values.append(word)
    groups = {}
    for nibble in (1, 9):
        codes = [f"0x{word:04x}" for word in values if word >> 12 == nibble]
        groups[f"0x{nibble}xxx"] = {"count": len(codes), "opcodes": codes}
    return {"address": hex(start_addr), "count": len(values),
            "opcodes": [f"0x{word:04x}" for word in values], **groups,
            "other_count": len(values) - sum(group["count"] for group in groups.values()),
            "terminator": terminator,
            "stop_reason": "sentinel" if terminator else "limit" if available >= 256 else "window_end"}


def _literal_loads(disassembly, windows):
    for line in disassembly.splitlines():
        instruction = INSTRUCTION.fullmatch(line)
        if not instruction:
            continue
        asm = f"{instruction[3]} {instruction[4] or ''}".split("@", 1)[0].strip()
        match = LITERAL_LOAD.fullmatch(asm)
        if not match:
            continue
        pc = int(instruction[1], 16)
        displacement = int(match[2], 0) if match[2] else 0
        pool = (((pc + 4) & ~3) + displacement) & 0xffffffff
        value = None
        for window in windows:
            offset = pool - window.base
            if 0 <= offset <= len(window.data) - 4:
                value, = U32.unpack_from(window.data, offset)
                break
        yield {"pc": hex(pc), "register": match[1], "pool": hex(pool),
               "value": hex(value) if value is not None else None}


def _color_strings(windows):
    strings = {}
    excluded = set()
    canonical = {term.lower(): term for term in COLOR_KEYWORDS}
    for window in windows:
        data = window.data
        for match in COLOR_PATTERN.finditer(data):
            end = data.find(b"\0", match.end())
            if end < 0 or NON_TEXT.search(data, match.end(), end):
                continue
            nul = data.rfind(b"\0", 0, match.start())
            start = nul + 1
            for separator in NON_TEXT.finditer(data, start, match.start()):
                start = separator.end()
            addr = window.base + start
            if addr in excluded:
                continue
            if addr not in strings:
                value = data[start:end].decode("ascii")
                if re.search(r"resolution|hdmi", value, re.I):
                    excluded.add(addr)
                    continue
                strings[addr] = {"address": hex(addr), "end": hex(window.base + end),
                                 "window": window.name, "text": value, "matches": [], "refs": []}
            strings[addr]["matches"].append({
                "keyword": canonical[match[0].decode("ascii").lower()],
                "address": hex(window.base + match.start()),
            })
    return strings, len(excluded)


def extract_mmio_and_color_anchors(disassembly, windows, *, color_windows=()):
    """Read PC-relative literal values and scan the selected RTOS windows for strings."""
    windows = tuple(windows)
    color_windows = tuple(color_windows)
    loads = list(_literal_loads(disassembly, windows))
    mmio = {int(row["value"], 16) for row in loads
            if row["value"] is not None and int(row["value"], 16) >= 0x40000000}
    strings, excluded = _color_strings(color_windows)
    starts = sorted(strings)
    ranges = [(addr, int(strings[addr]["end"], 16)) for addr in starts]
    for window in color_windows:
        for ref in scan_thumb_pcrel_refs(window.data, window.base, ranges, literal_windows=windows):
            addr = ref["target_addr"]
            record = strings[starts[bisect_right(starts, addr) - 1]]
            record["refs"].append({"window": window.name,
                                   **{key: value if key == "kind" else hex(value)
                                      for key, value in ref.items()}})
    return {"literal_loads": loads, "mmio_candidates": [hex(addr) for addr in sorted(mmio)],
            "excluded_display_strings": excluded, "strings": [strings[addr] for addr in starts]}
