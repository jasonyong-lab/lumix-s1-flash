"""Inspect protocol records, string boundaries and ARM references in RAM snapshots."""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import defaultdict, deque
from contextlib import ExitStack
import json
from mmap import ACCESS_READ, mmap
from pathlib import Path
import re
from struct import Struct

from ram_xref_indexer import Window


U16, U32 = Struct("<H"), Struct("<I")
T32 = Struct("<HH")
U32_END = 1 << 32
THUMB_MOV = re.compile(rb"[\x40-\x4f\xc0-\xcf][\xf2\xf6]")
LUT_CONSTANTS = (4913, 35937, 29478, 215622, 17, 33, 4095, 1023)


def _contains(ranges, addr):
    return any(start <= addr < end for start, end in ranges)


def expand_protocol_table(window, anchor, ram_ranges, va_ranges=(), stride=12, pointer_field=4):
    """Expand across single invalid slots. table_end excludes the last valid slot."""
    if stride < 12 or not 2 <= pointer_field <= stride - 4:
        raise ValueError("slot must contain the opcode, pointer and +8 word")
    data = window.data
    ranges = (*ram_ranges, *va_ranges)

    def read_slot(addr):
        offset = addr - window.base
        opcode, = U16.unpack_from(data, offset)
        pointer, = U32.unpack_from(data, offset + pointer_field)
        if 0x1000 <= opcode <= 0xffff and _contains(ranges, pointer & ~1):
            field8, = U32.unpack_from(data, offset + 8)
            return {"slot_addr": hex(addr), "opcode": hex(opcode),
                    "handler_ptr": hex(pointer), "field8_u32": hex(field8)}
        return None

    window_end = window.base + len(data)
    if not window.base <= anchor <= window_end - stride or (entry := read_slot(anchor)) is None:
        raise ValueError(f"invalid protocol anchor {anchor:#x} in {window.name}")
    entries = [entry]
    invalid = []
    for step in (-stride, stride):
        addr = anchor + step
        misses = 0
        while window.base <= addr <= window_end - stride and misses < 2:
            entry = read_slot(addr)
            if entry is None:
                invalid.append(addr)
                misses += 1
            else:
                entries.append(entry)
                misses = 0
            addr += step
    entries.sort(key=lambda entry: int(entry["slot_addr"], 16))
    start = int(entries[0]["slot_addr"], 16)
    end = int(entries[-1]["slot_addr"], 16) + stride
    standard = [entry for entry in entries if entry["opcode"].startswith("0x1")]
    vendor = [entry for entry in entries if entry["opcode"].startswith("0x9")]
    pointers = [int(entry["handler_ptr"], 16) for entry in entries]
    return {
        "window": window.name, "anchor": hex(anchor), "stride": stride,
        "pointer_field": pointer_field, "table_start": hex(start), "table_end": hex(end),
        "table_end_exclusive": True, "entry_count": len(entries),
        "opcode_counts": {"0x1xxx": len(standard), "0x9xxx": len(vendor),
                          "other": len(entries) - len(standard) - len(vendor)},
        "entries": entries, "entries_0x1xxx": standard, "first_30_0x9xxx": vendor[:30],
        "skipped_slots": [hex(addr) for addr in sorted(invalid) if start < addr < end],
        "handler_ptr_min": hex(min(pointers)), "handler_ptr_max": hex(max(pointers)),
    }


def _window_at(windows, addr):
    for window in windows:
        if window.base <= addr < window.base + len(window.data):
            return window
    raise ValueError(f"no physical window for {addr:#x}")


def dump_anchor_neighborhood(windows, anchors, radius=256):
    """Record NUL boundaries, and mark printable suffixes in mixed binary as candidates."""
    results = []
    for addr in anchors:
        window = _window_at(windows, addr)
        data, pos = window.data, addr - window.base
        left, right = max(0, pos - radius), min(len(data), pos + radius + 1)
        before = data.rfind(b"\0", left, pos)
        after = data.find(b"\0", pos, right)
        raw = data[before + 1 if before >= 0 else left:after if after >= 0 else right]
        candidates = []
        if before >= 0 and after > pos:
            candidates.append({"addr": hex(window.base + before + 1), "boundary": "nul",
                               "bytes_hex": raw.hex(" "), "text": raw.decode("utf-8", "backslashreplace")})
        # A literal can follow binary data without a leading NUL. Keep this start distinct.
        if after > pos:
            suffix = re.search(rb"[\x09\x0a\x0d\x20-\x7e]+\Z", raw)
            if suffix and len(suffix[0]) >= after - pos and (before < 0 or suffix.start()):
                candidates.append({"addr": hex(window.base + after - len(suffix[0])),
                                   "boundary": "printable_suffix", "bytes_hex": suffix[0].hex(" "),
                                   "text": suffix[0].decode("ascii")})
        dump = []
        for offset in range(left, right, 16):
            chunk = data[offset:min(right, offset + 16)]
            visible = "".join(chr(byte) if 32 <= byte <= 126 else "." for byte in chunk)
            dump.append(f"{window.base + offset:08x}  {chunk.hex(' '):47}  |{visible}|")
        results.append({
            "anchor": hex(addr), "window": window.name, "dump_start": hex(window.base + left),
            "dump_end_exclusive": hex(window.base + right), "hex_ascii": dump,
            "preceding_nul": hex(window.base + before) if before >= 0 else None,
            "terminating_nul": hex(window.base + after) if after >= 0 else None,
            "context_bytes_hex": raw.hex(" "), "context": raw.decode("utf-8", "backslashreplace"),
            "candidates": candidates, "candidate_cstr_addrs": [row["addr"] for row in candidates],
        })
    return results


def _aligned_words(window, word):
    start = (-window.base) % word.size
    end = start + max(0, len(window.data) - start) // word.size * word.size
    with memoryview(window.data)[start:end] as data:
        for index, (value,) in enumerate(word.iter_unpack(data)):
            yield window.base + start + word.size * index, value


def _thumb_movs(window):
    for match in THUMB_MOV.finditer(window.data):
        addr = window.base + match.start()
        if addr % 2 or match.start() + 4 > len(window.data):
            continue
        hw1, hw2 = T32.unpack_from(window.data, match.start())
        if hw2 & 0x8000:
            continue
        immediate = ((hw1 & 0xf) << 12) | ((hw1 & 0x400) << 1)
        immediate |= ((hw2 & 0x7000) >> 4) | (hw2 & 0xff)
        yield addr, (hw2 >> 8) & 0xf, bool(hw1 & 0x80), immediate


def _arm_movs_and_words(window, match_value, refs):
    for addr, word in _aligned_words(window, U32):
        if match_value(word):
            refs.append({"kind": "word", "ref_addr": hex(addr), "value": hex(word)})
        opcode = word & 0x0ff00000
        if opcode in (0x03000000, 0x03400000):
            yield addr, (word >> 12) & 0xf, opcode == 0x03400000, (
                ((word >> 16) & 0xf) << 12 | (word & 0xfff))


def _pair_movs(movs, kind, match_value):
    recent = defaultdict(deque)
    for addr, reg, top, immediate in movs:
        opposite = recent[reg, not top]
        while opposite and addr - opposite[0][0] > 32:
            opposite.popleft()
        for previous_addr, previous_imm in opposite:
            if addr - previous_addr < 4:
                continue
            movw_addr, movt_addr = (previous_addr, addr) if top else (addr, previous_addr)
            value = (immediate << 16) | previous_imm if top else (previous_imm << 16) | immediate
            if match_value(value):
                yield {"kind": kind, "ref_addr": hex(previous_addr), "movw_addr": hex(movw_addr),
                       "movt_addr": hex(movt_addr), "rd": reg, "value": hex(value)}
        own = recent[reg, top]
        while own and addr - own[0][0] > 32:
            own.popleft()
        own.append((addr, immediate))


def scan_movw_movt_and_range_refs(window, target_ranges):
    """Scan aligned words and instruction candidates against half-open VA ranges."""
    merged = []
    for start, end in sorted(target_ranges):
        if not 0 <= start < end <= U32_END:
            raise ValueError(f"invalid 32-bit address range [{start:#x}, {end:#x})")
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    if not merged:
        return []
    starts, ends = zip(*merged)
    low, high = starts[0], ends[-1]

    def match_value(value):
        return low <= value < high and value < ends[bisect_right(starts, value) - 1]

    refs = []
    arm_refs = list(_pair_movs(_arm_movs_and_words(window, match_value, refs), "arm32_movw_movt",
                              match_value))
    refs.extend(arm_refs)
    refs.extend(_pair_movs(_thumb_movs(window), "thumb2_movw_movt", match_value))
    return sorted(refs, key=lambda row: (int(row["ref_addr"], 16), row["kind"]))


def _thumb_modified_immediates(window):
    """Decode the Thumb-2 data-processing modified-immediate format."""
    for offset in range((-window.base) % 2, len(window.data) - 3, 2):
        hw1, hw2 = T32.unpack_from(window.data, offset)
        op = (hw1 >> 5) & 0xf
        if (hw1 & 0xfa00) != 0xf000 or hw2 & 0x8000 or op not in (0, 1, 2, 3, 4, 8, 10, 11, 13, 14):
            continue
        imm12 = ((hw1 & 0x400) << 1) | ((hw2 & 0x7000) >> 4) | (hw2 & 0xff)
        byte = imm12 & 0xff
        if imm12 < 0x400:
            multiplier = (1, 0x10001, 0x1000100, 0x1010101)[imm12 >> 8]
            if multiplier != 1 and not byte:
                continue
            value = byte * multiplier
        else:
            rotation = imm12 >> 7
            unrotated = 0x80 | (imm12 & 0x7f)
            value = (unrotated >> rotation) | ((unrotated << (32 - rotation)) & 0xffffffff)
        yield window.base + offset, value


def scan_nearby_lut_constants(window, addr, radius=2048):
    """Census aligned literals and Thumb-2 immediate candidates around a reference."""
    if radius < 0 or not window.base <= addr < window.base + len(window.data):
        raise ValueError("expected a nonnegative radius and reference inside the window")
    start = max(window.base, addr - radius)
    end = min(window.base + len(window.data), addr + radius + 1)
    local = Window(window.name, start, window.data[start - window.base:end - window.base])
    movs = list(_thumb_movs(local))
    observations = {
        "u16": _aligned_words(local, U16),
        "u32": _aligned_words(local, U32),
        "thumb2_movw": ((site, value) for site, _, top, value in movs if not top),
        "thumb2_modified_imm": _thumb_modified_immediates(local),
        "thumb2_movw_movt": ((int(row["ref_addr"], 16), int(row["value"], 16)) for row in
                             _pair_movs(movs, "thumb2_movw_movt", set(LUT_CONSTANTS).__contains__)),
    }
    by_value = {value: [] for value in LUT_CONSTANTS}
    for kind, values in observations.items():
        for site, value in values:
            if value in by_value:
                by_value[value].append({"kind": kind, "addr": hex(site)})
    return {"start": hex(start), "end_exclusive": hex(end),
            "counts": {str(value): len(hits) for value, hits in by_value.items()},
            "matches": {str(value): hits for value, hits in by_value.items() if hits}}


def _build_report(windows, anchor, string_anchors, mappings, code_window, code_ranges):
    physical = [(window.base, window.base + len(window.data)) for window in windows]
    virtual = [(start + delta, end + delta) for delta, low, high in mappings
               for base, limit in physical
               for start, end in [(max(base, low), min(limit, high))] if start < end]
    table = expand_protocol_table(_window_at(windows, anchor), anchor, physical, virtual)
    table_start = int(table["table_start"], 16)
    table_targets = {table_start, *(table_start + delta for delta, low, high in mappings
                                    if low <= table_start < high and 0 <= table_start + delta < U32_END)}
    neighborhoods = dump_anchor_neighborhood(windows, string_anchors)
    for neighborhood in neighborhoods:
        ranges = set()
        for item in neighborhood["candidates"]:
            addr = int(item["addr"], 16)
            vas = {addr, *(addr + delta for delta, low, high in mappings if low <= addr < high)}
            item["target_vas"] = [hex(va) for va in sorted(vas) if 0 <= va < U32_END]
            ranges.update((max(0, va - 0x40), min(U32_END, va + 0x10))
                          for va in (int(value, 16) for value in item["target_vas"]))
        neighborhood["target_ranges"] = [[hex(low), hex(high)] for low, high in sorted(ranges)]
        neighborhood["refs"] = []

    window, = [window for window in windows if window.name == code_window]
    scan_ranges = [(code_window, window.base, window.base + len(window.data)), *code_ranges]
    if any(not window.base <= low < high <= window.base + len(window.data)
           for _, low, high in scan_ranges):
        raise ValueError(f"code ranges must be slices of {code_window}")
    string_ranges = [tuple(tuple(int(value, 16) for value in pair) for pair in row["target_ranges"])
                     for row in neighborhoods]
    refs = scan_movw_movt_and_range_refs(window, [(value, value + 1) for value in table_targets] +
                                        [pair for ranges in string_ranges for pair in ranges])
    lut_surveys = {}
    table_refs = []
    for ref in refs:
        addr = int(ref["ref_addr"], 16)
        last = max(int(ref.get(key, ref["ref_addr"]), 16) for key in ("movw_addr", "movt_addr")) + 4
        ref["code_windows"] = [name for name, low, high in scan_ranges if low <= addr and last <= high]
        value = int(ref["value"], 16)
        if value in table_targets:
            table_refs.append(ref)
        for neighborhood, ranges in zip(neighborhoods, string_ranges):
            if _contains(ranges, value):
                neighborhood["refs"].append(ref)
                if ref["ref_addr"] not in lut_surveys:
                    lut_surveys[ref["ref_addr"]] = scan_nearby_lut_constants(window, addr)

    table["refs"] = table_refs
    table["target_vas"] = [hex(va) for va in sorted(table_targets)]
    table["handler_range_checks"] = {
        name: {"start": hex(low), "end_exclusive": hex(high),
               "in_range": sum(low <= (int(entry["handler_ptr"], 16) & ~1) < high
                               for entry in table["entries"])}
        for name, low, high in scan_ranges
    }
    return {"protocol_table": table, "anchor_neighborhoods": neighborhoods,
            "lut_constants_by_ref_addr": lut_surveys}


def _ref_text(ref):
    site = ref["ref_addr"]
    if "rd" in ref:
        site = f"MOVW {ref['movw_addr']} / MOVT {ref['movt_addr']} / r{ref['rd']}"
    return f"`{ref['kind']}` {site} → {ref['value']}（{', '.join(ref['code_windows'])}）"


def render_summary(report):
    table = report["protocol_table"]
    lines = ["# 任务 D · 稳态 RAM 遥测锚点深探", "", "## 协议表", "",
             f"- 范围 `[{table['table_start']}, {table['table_end']})`，{table['entry_count']} 槽。"
             f"分组 `{table['opcode_counts']}`。",
             f"- 原始 handler 指针 `{table['handler_ptr_min']}` 至 `{table['handler_ptr_max']}`。",
             f"- 内部跳过槽 `{table['skipped_slots']}`。"]
    for name, check in table["handler_range_checks"].items():
        lines.append(f"- `{name} [{check['start']}, {check['end_exclusive']})` "
                     f"容纳清除 Thumb 位后的 {check['in_range']}/{table['entry_count']} 个 handler。")
    lines.extend(["", "| 槽地址 | opcode | handler | +8 |", "|---|---|---|---|"])
    for row in sorted(table["entries_0x1xxx"] + table["first_30_0x9xxx"],
                      key=lambda row: int(row["slot_addr"], 16)):
        lines.append(f"| {row['slot_addr']} | {row['opcode']} | {row['handler_ptr']} | {row['field8_u32']} |")
    lines.extend(["", "### 表起点引用候选", ""])
    lines.extend([f"- {_ref_text(ref)}" for ref in table["refs"]] or ["0 处。"])
    lines.extend(["", "## 字符串上下文与引用", "",
                  "目标采用半开区间 `[候选起点 − 0x40, 候选起点 + 0x10)`。"
                  "对齐字与立即数组合均需结合反汇编判断用途。LUT 计数按地址与编码类型累计。"])
    for row in report["anchor_neighborhoods"]:
        lines.extend(["", f"### `{row['anchor']}`", "",
                      f"- 前、后 NUL 位置分别为 `{row['preceding_nul']}`、`{row['terminating_nul']}`。",
                      f"- 边界内字节文本 `{json.dumps(row['context'], ensure_ascii=True)}`。"])
        for item in row["candidates"]:
            lines.append(f"- `{item['addr']}`（{item['boundary']}） "
                         f"`{json.dumps(item['text'], ensure_ascii=True)}`。")
        for ref in row["refs"]:
            counts = report["lut_constants_by_ref_addr"][ref["ref_addr"]]["counts"]
            hits = ", ".join(f"{value}×{count}" for value, count in counts.items() if count)
            lines.append(f"- {_ref_text(ref)}。周边 LUT 特征值 {hits or '0 项'}。")
        if not row["refs"]:
            lines.append("- 引用候选 0 处。")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--windows", required=True, type=Path)
    parser.add_argument("--prior-report", type=Path, help="Phase C VA ranges and rejected keyword anchors")
    parser.add_argument("--protocol-anchor", required=True, type=lambda value: int(value, 0))
    parser.add_argument("--string-anchor", required=True, action="append", type=lambda value: int(value, 0))
    parser.add_argument("--code-window", default="rtos_low")
    parser.add_argument("--code-range", action="append", default=[], metavar="NAME:START:END")
    parser.add_argument("--out-json", required=True, type=Path)
    parser.add_argument("--summary", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        manifest = json.loads(args.windows.read_text(encoding="utf-8"))
        mappings = []
        anchors = args.string_anchor
        if args.prior_report:
            prior = json.loads(args.prior_report.read_text(encoding="utf-8"))
            mappings = [tuple(int(row[key], 0) for key in ("offset", "pa_start", "pa_end"))
                        for row in prior["va_ranges"]]
            anchors += [int(row["addr"], 0)
                        for row in prior["window_counts"][args.code_window]["rejected_matches"]
                        if row["keyword"].casefold() in ("photostyle", "viewassist")]
        code_ranges = [(name, int(low, 0), int(high, 0))
                       for name, low, high in (spec.split(":") for spec in args.code_range)]
        with ExitStack() as stack:
            windows = []
            for row in manifest:
                path = Path(row["path"])
                if not path.is_absolute() or path.stat().st_size != row["size"]:
                    raise ValueError(f"window {row['name']}: expected absolute path and exact size")
                file = stack.enter_context(path.open("rb"))
                data = stack.enter_context(mmap(file.fileno(), 0, access=ACCESS_READ))
                windows.append(Window(row["name"], int(row["base_addr"], 0), data))
            report = _build_report(windows, args.protocol_anchor, dict.fromkeys(anchors),
                                   mappings, args.code_window, code_ranges)
        report.update(manifest_path=str(args.windows.resolve()), windows=manifest,
                      prior_report_path=str(args.prior_report.resolve()) if args.prior_report else None,
                      va_ranges=[{"offset": hex(delta), "pa_start": hex(low), "pa_end": hex(high)}
                                 for delta, low, high in mappings])
        args.out_json.write_text(json.dumps(report, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
        args.summary.write_text(render_summary(report), encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
