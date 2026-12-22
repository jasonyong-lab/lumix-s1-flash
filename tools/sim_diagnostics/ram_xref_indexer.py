"""Index C strings, pointer words and strong layout patterns in RAM snapshots."""

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass
import json
from mmap import ACCESS_READ, mmap
from pathlib import Path
import re
import struct
from typing import Union

import binary_layout_audit


KEYWORDS = (*binary_layout_audit.PROFILE_LABELS, "3DLUT", "3D_LUT")
OPCODE = re.compile(rb"[\x01-\x08]\x10")
TABLE_STRIDES = (8, 12, 16)
TABLE_SLOTS = 16
DSB = {"ARM32": (b"\x4f\xf0\x7f\xf5", 4), "Thumb-2": (b"\xbf\xf3\x4f\x8f", 2)}
U32 = struct.Struct("<I")
U32_END = 1 << 32
IDENTITY = (0, None, None)


@dataclass(frozen=True)
class Window:
    name: str
    base: int
    data: Union[bytes, mmap]


def _words(data):
    return [f"0x{word:08x}" for word, in U32.iter_unpack(data[:len(data) // 4 * 4])]


def index_cstrings(windows, ignore_case=False):
    """Group exact keyword occurrences by complete, NUL-terminated UTF-8 string."""
    strings = []
    counts = {}
    flags = re.IGNORECASE if ignore_case else 0
    terms = dict.fromkeys(term.lower() if ignore_case else term for term in KEYWORDS)
    keywords = [re.compile(re.escape(term.encode("ascii")), flags) for term in terms]
    for window in windows:
        data = window.data
        hits = defaultdict(list)
        rejected = []
        raw_hits = 0
        for pattern in keywords:
            for match in pattern.finditer(data):
                offset = match.start()
                raw_hits += 1
                keyword = match.group().decode("ascii")
                lower = max(0, offset - 65)
                delimiter = data.rfind(b"\0", lower, offset)
                if delimiter < 0 and offset > 64:
                    rejected.append({"keyword": keyword, "addr": hex(window.base + offset),
                                     "reason": "no_start_delimiter"})
                    continue
                start = delimiter + 1
                end = data.find(b"\0", match.end())
                if end < 0:
                    rejected.append({"keyword": keyword, "addr": hex(window.base + offset),
                                     "reason": "no_end_delimiter"})
                    continue
                visible = data[start:end].decode("utf-8", errors="surrogateescape")
                if any(not (char.isprintable() or char in "\t\r\n") for char in visible):
                    rejected.append({"keyword": keyword, "addr": hex(window.base + offset),
                                     "reason": "nonprintable"})
                    continue
                hits[start].append((offset, keyword, visible))

        for start, matches in sorted(hits.items()):
            strings.append({
                "window": window.name, "offset": hex(start), "cstr_addr": hex(window.base + start),
                "string": matches[0][2], "starts_at_window_edge": start == 0,
                "matches": [{"keyword": keyword, "addr": hex(window.base + offset)}
                            for offset, keyword, _ in sorted(matches)],
            })
        counts[window.name] = {"cstrings": len(hits), "keyword_hits": raw_hits,
                               "rejected_keyword_hits": len(rejected), "rejected_matches": rejected}
    return strings, counts


def _mappings(va_offsets, va_ranges):
    return list(dict.fromkeys([IDENTITY, *((delta, None, None) for delta in va_offsets), *va_ranges]))


def find_pointer_xrefs(windows, strings, va_offsets=(), va_ranges=()):
    """Return string records with exact aligned 32-bit little-endian word matches."""
    mappings = _mappings(va_offsets, va_ranges)
    targets = defaultdict(list)
    indexed = []
    for string in strings:
        address = int(string["cstr_addr"], 16)
        offsets = {delta for delta, low, high in mappings
                   if low is None or low <= address < high}
        refs = []
        candidates = sorted(address + delta for delta in offsets if 0 <= address + delta < U32_END)
        indexed.append(dict(string, pointer_values=[hex(value) for value in candidates], refs=refs))
        for value in candidates:
            targets[value].append(refs)
    if not targets:
        return indexed

    for window in windows:
        data = window.data
        start = (-window.base) % 4
        end = start + (len(data) - start) // 4 * 4
        with memoryview(data)[start:end] as words:
            for index, (value,) in enumerate(U32.iter_unpack(words)):
                target_refs = targets.get(value)
                if target_refs is None:
                    continue
                offset = start + 4 * index
                left, right = max(start, offset - 32), min(end, offset + 4 + 32)
                record = {
                    "window": window.name, "ref_addr": hex(window.base + offset),
                    "pointer_value": hex(value), "context_addr": hex(window.base + left),
                    "context_u32": _words(data[left:right]),
                }
                for refs in target_refs:
                    refs.append(record)
    return indexed


def _code_ranges(windows, mappings):
    ranges = set()
    for window in windows:
        end = window.base + len(window.data)
        for delta, low, high in mappings:
            start = window.base if low is None else max(window.base, low)
            stop = end if high is None else min(end, high)
            if start < stop and max(0, start + delta) < min(U32_END, stop + delta):
                ranges.add((max(0, start + delta), min(U32_END, stop + delta)))
    return sorted(ranges)


def _protocol_tables(window, ranges):
    data = window.data
    base = window.base
    slots = defaultdict(list)
    for match in OPCODE.finditer(data):
        offset = match.start()
        if (base + offset) % 2:
            continue
        opcode = 0x1000 + data[offset]
        for field in (4, 8):
            if offset + field + 4 > len(data):
                continue
            pointer, = U32.unpack_from(data, offset + field)
            target = pointer & ~1
            if not target or (pointer == target and target % 4):
                continue
            if not any(low <= target < high for low, high in ranges):
                continue
            for stride in TABLE_STRIDES:
                if field + 4 <= stride and offset + stride <= len(data):
                    slots[stride, offset % stride, field].append((offset, opcode, pointer))

    for (stride, phase, field), hits in sorted(slots.items()):
        last_span_start = len(data) - TABLE_SLOTS * stride
        if last_span_start < phase:
            continue
        positions = [offset for offset, _, _ in hits]
        previous_end = 0
        for index, (start, _, _) in enumerate(hits):
            end = bisect_left(positions, start + TABLE_SLOTS * stride, lo=index)
            if end == previous_end:
                continue
            distinct = {opcode for _, opcode, _ in hits[index:end]}
            if len(distinct) < 4:
                continue
            previous_end = end
            span_start = min(start, last_span_start - (last_span_start - phase) % stride)
            yield {
                "window": window.name, "table_addr": hex(base + start), "offset": hex(start),
                "span_start_addr": hex(base + span_start), "stride": stride, "pointer_field": field,
                "hit_count": end - index, "distinct_opcode_count": len(distinct),
                "slots": [{"slot_addr": hex(base + offset), "opcode": hex(opcode),
                           "code_pointer": hex(pointer)} for offset, opcode, pointer in hits[index:end]],
                "preview_u32": _words(data[start:start + 128]),
            }


def filter_high_conf_tables_and_cache(windows, va_offsets=(), va_ranges=()):
    """Return record-layout matches and cache opcodes with a nearby same-ISA DSB."""
    ranges = _code_ranges(windows, _mappings(va_offsets, va_ranges))
    tables = []
    cache = []
    for window in windows:
        tables.extend(_protocol_tables(window, ranges))
        data = window.data
        for hit in binary_layout_audit.audit_cache_sync_ops(data, window.base):
            offset = hit["offset"]
            encoding, alignment = DSB[hit["isa"]]
            left, right = max(0, offset - 64), min(len(data) - 4, offset + 64)
            dsbs = [hex(window.base + pos) for pos in range(left, right + 1)
                    if (window.base + pos) % alignment == 0 and data[pos:pos + 4] == encoding]
            cache.append({
                "window": window.name, "address": hex(hit["address"]), "offset": hex(offset),
                "isa": hit["isa"], "mnemonic": hit["mnemonic"], "rt": hit["rt"],
                "dsb_addrs": dsbs, "high_confidence": bool(dsbs),
            })
    tables.sort(key=lambda row: (-row["distinct_opcode_count"], -row["hit_count"],
                                int(row["table_addr"], 16), row["stride"], row["pointer_field"]))
    return tables, cache


def render_summary(report):
    lines = ["# 稳态 RAM 交叉引用摘要", "", "| 窗口 | 完整 C 字符串 |",
             "|---|---:|"]
    lines.extend(f"| {name} | {counts['cstrings']} |"
                 for name, counts in report["window_counts"].items())
    lines.extend(["", "## LUT、.vlt、ViewAssist、PhotoStyle 字符串与引用", ""])
    focus = ("lut", ".vlt", "viewassist", "photostyle", "photo_style")
    selected = [row for row in report["strings"]
                if any(any(term in match["keyword"].lower() for term in focus)
                       for match in row["matches"])]
    if not selected:
        lines.append("0 项。")
    for row in selected:
        refs = "、".join(f"`{ref['ref_addr']}` ({ref['window']})" for ref in row["refs"])
        if not refs:
            refs = "0 处" if row["pointer_values"] else "缺少 32 位地址映射"
        value = json.dumps(row["string"], ensure_ascii=False).replace("`", "\\u0060")
        lines.append(f"- `{row['cstr_addr']}` ({row['window']}) `{value}` → {refs}")
    tables = report["protocol_tables"]
    lines.extend(["", f"## ISO 15740 协议表候选（{len(tables)} 项）", ""])
    for row in tables:
        lines.append(f"- `{row['table_addr']}` ({row['window']})，步幅 {row['stride']} B，"
                     f"指针 +{row['pointer_field']}，{row['hit_count']} 槽 / "
                     f"{row['distinct_opcode_count']} 种操作码。")
        lines.append("  `" + " ".join(row["preview_u32"]) + "`")
    if not tables:
        lines.append("0 项。")
    cache = report["cache_sync_sites"]
    lines.extend(["", f"## 含 DSB 的缓存维护候选（{len(cache)} 项）", ""])
    for row in cache:
        dsbs = "、".join(f"`{address}`" for address in row["dsb_addrs"])
        lines.append(f"- `{row['address']}` ({row['window']}) {row['isa']} "
                     f"`{row['mnemonic']}`，DSB {dsbs}。")
    if not cache:
        lines.append("0 项。")
    return "\n".join(lines) + "\n"


def _parse_va_range(value):
    try:
        delta, low, high = (int(part, 0) for part in value.split(":"))
        if 0 <= low < high:
            return delta, low, high
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("expected OFFSET:PA_START:PA_END")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--windows", required=True, type=Path)
    parser.add_argument("--out-json", required=True, type=Path)
    parser.add_argument("--summary", required=True, type=Path)
    parser.add_argument("--ignore-case", action="store_true")
    parser.add_argument("--va-offset", action="append", type=lambda value: int(value, 0), default=[])
    parser.add_argument("--va-range", action="append", type=_parse_va_range, default=[],
                        metavar="OFFSET:PA_START:PA_END")
    args = parser.parse_args(argv)
    try:
        manifest = json.loads(args.windows.read_text(encoding="utf-8"))
        if not isinstance(manifest, list) or not manifest:
            raise ValueError("window manifest must be a nonempty array")
        with ExitStack() as files:
            windows = []
            names = set()
            for entry in manifest:
                name, path, size = entry["name"], Path(entry["path"]), entry["size"]
                base = int(entry["base_addr"], 0)
                if not isinstance(name, str) or not name or name in names:
                    raise ValueError(f"empty or duplicate window name: {name!r}")
                if not path.is_absolute() or base < 0 or base % 4:
                    raise ValueError(f"{name}: expected an absolute path and aligned nonnegative base")
                data = files.enter_context(mmap(files.enter_context(path.open("rb")).fileno(),
                                                0, access=ACCESS_READ))
                if len(data) != size:
                    raise ValueError(f"{name}: expected {size} bytes, mapped {len(data)}")
                windows.append(Window(name, base, data))
                names.add(name)
            strings, counts = index_cstrings(windows, args.ignore_case)
            strings = find_pointer_xrefs(windows, strings, args.va_offset, args.va_range)
            tables, cache = filter_high_conf_tables_and_cache(windows, args.va_offset, args.va_range)
        report = {
            "manifest_path": str(args.windows.resolve()),
            "windows": manifest,
            "ignore_case": args.ignore_case,
            "va_offsets": [hex(value) for value in dict.fromkeys([0, *args.va_offset])],
            "va_ranges": [{"offset": hex(delta), "pa_start": hex(low), "pa_end": hex(high)}
                          for delta, low, high in args.va_range],
            "window_counts": counts,
            "strings": strings,
            "protocol_tables": tables,
            "cache_encoding_hits": cache,
            "cache_sync_sites": [row for row in cache if row["high_confidence"]],
        }
        args.out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8")
        args.summary.write_text(render_summary(report), encoding="utf-8")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
