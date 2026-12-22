"""Audit literal MMIO bases, PTP capability references and fixed RAM records."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
import re
from struct import Struct

from callgraph_and_table_audit import find_callers_and_ptr_refs
from pc_rel_tracer import (
    INSTRUCTION, POP_PC, PUSH_LR, T32, U16, U32, disassemble_thumb, scan_thumb_pcrel_refs,
)


CAPABILITY_ARRAYS = (0x1c96280, 0x1c962ac, 0x1c96350)
MMIO_RANGE = (0x7c000000, 0x7d000000)
LUT_CONSTANTS = frozenset((17, 33, 64, 80, 100, 125, 256, 729, 1024, 4913))
# Thumb PUSH with LR and Thumb-2 STMDB SP! with LR.
PROLOGUE = re.compile(rb"(?=[\x00-\xff]\xb5|\x2d\xe9[\x00-\xff][\x40-\x5f])")
LITERAL_LDR = re.compile(r"ldr(?:\.[nw])?\s+\w+,\s*\[pc(?:,|\])")
BRANCH = re.compile(
    r"b(eq|ne|c[cs]|m[ip]|v[cs]|hi|ls|g[et]|l[et])?(?:\.[nw])?\s+(0x[\da-f]+)$"
)
COMPARE_BRANCH = re.compile(r"cbn?z\s+\w+,\s+(0x[\da-f]+)$")
REGISTER_BRANCH = re.compile(r"(?:bx\s+\w+|mov(?:\.w)?\s+pc,.*|ldr(?:\.w)?\s+pc,.*)")
POP_LR = re.compile(r"^(?:pop(?:\.w)?\s+|ldmia(?:\.w)?\s+sp!,\s*)\{([^}]*\blr\b[^}]*)\}")
STORE = re.compile(r"strh?(?:\.[nw])?\s+[^,]+,\s*\[")
IMMEDIATE = re.compile(r"#(-?(?:0x[0-9a-f]+|[0-9]+))\b")
ASCII = re.compile(rb"[ -~]+\Z")
TAIL_PREFIX = re.compile(rb"[\xe0-\xe7\xf0-\xf7]")


def _aligned_words(data, base):
    start = (-base) % 4
    view = memoryview(data)
    try:
        stop = start + max(0, (len(view) - start) // 4) * 4
        for index, (value,) in enumerate(U32.iter_unpack(view[start:stop])):
            yield base + start + index * 4, value
    finally:
        view.release()


def _instructions(disassembly):
    rows = {}
    for line in disassembly.splitlines():
        match = INSTRUCTION.fullmatch(line)
        if match:
            operand = (match[4] or "").split("@", 1)[0].strip()
            rows[int(match[1], 16)] = (
                len(match[2].replace(" ", "")) // 2,
                (match[3] + " " + operand).rstrip(),
            )
    return rows


def _local_flow(rows, entry, end):
    """Follow explicit Thumb edges in a bounded slice, stopping at indirect branches."""
    pending, seen, predecessors = [(None, entry)], set(), defaultdict(set)
    while pending:
        previous, pc = pending.pop()
        if not entry <= pc < end or pc not in rows:
            continue
        width, asm = rows[pc]
        if asm.startswith((".", "udf")) or "undefined" in asm:
            continue
        if previous is not None:
            predecessors[pc].add(previous)
        if pc in seen:
            continue
        seen.add(pc)
        branch = BRANCH.fullmatch(asm)
        compare = COMPARE_BRANCH.fullmatch(asm)
        if branch:
            pending.append((pc, int(branch[2], 16)))
            if branch[1] is None:
                continue
        if compare:
            pending.append((pc, int(compare[1], 16)))
        if (REGISTER_BRANCH.fullmatch(asm) or asm.startswith(("tbb", "tbh"))
                or re.match(r"(?:pop|ldm\w*)(?:\.w)?\s+.*\bpc\b", asm)):
            continue
        pending.append((pc, pc + width))
    return seen, predecessors


def _prologue_entries(window):
    return [
        window.base + match.start()
        for match in PROLOGUE.finditer(window.data)
        if (window.base + match.start()) % 2 == 0
    ]


def _returning_path(rows, reached, predecessors, entry, is_leaf):
    push = PUSH_LR.match(rows.get(entry, (0, ""))[1])
    saved = set(push[1].split(", ")) - {"lr"} if push else set()
    pending = []
    for pc in reached:
        asm = rows[pc][1]
        if is_leaf and asm == "bx lr":
            pending.append(pc)
        pop = POP_PC.match(asm) or POP_LR.match(asm)
        if push and pop:
            restored = set(pop[1].split(", ")) - {"lr", "pc"}
            if restored <= saved and saved - restored <= {"r0", "r1", "r2", "r3"}:
                pending.append(pc)
    return _predecessor_paths(pending, predecessors)


def _predecessor_paths(pending, predecessors):
    visited = set()
    while pending:
        pc = pending.pop()
        if pc not in visited:
            visited.add(pc)
            pending.extend(predecessors[pc])
    return visited


def _lookup_context(window, ref, entries, leaf_entries, cache, scratch_dir):
    pc = ref["insn_addr"]
    index = bisect_right(entries, pc) - 1
    if index < 0 or pc - entries[index] >= 0x800:
        return None, {}, set(), "no_local_prologue"
    entry = entries[index]
    if entry not in cache:
        next_entry = entries[index + 1] if index + 1 < len(entries) else window.base + len(window.data)
        end = min(next_entry, entry + 0x800)
        code = disassemble_thumb(window.data, window.base, entry, end, scratch_dir)
        rows = _instructions(code)
        reached, predecessors = _local_flow(rows, entry, end)
        returning = _returning_path(rows, reached, predecessors, entry, entry in leaf_entries)
        cache[entry] = rows, reached, returning
    rows, reached, returning = cache[entry]
    asm = rows.get(pc, (0, ""))[1]
    status = "local_flow" if pc in reached else "outside_local_flow"
    if not LITERAL_LDR.match(asm):
        status = "not_literal_ldr_at_decoded_boundary"
    elif status == "local_flow" and pc not in returning:
        status = "local_flow_without_recovered_return"
    return entry, rows, returning, status


def census_mmio_region(code_windows, start=MMIO_RANGE[0], end=MMIO_RANGE[1], *,
                       literal_windows=(), leaf_entries=(), scratch_dir):
    """Count aligned pools; rank only LDRs on locally recovered Thumb paths.

    Inline data, unreachable blocks, leaf functions, mixed ARM/Thumb code and
    indirect control flow limit entry recovery. Supply independently located
    leaf entries as needed. Keep unverified encodings for review.
    """
    if not 0 <= start < end <= 1 << 32:
        raise ValueError("invalid 32-bit MMIO range")
    code_windows = tuple(code_windows)
    leaf_entries = frozenset(leaf_entries)
    literal_windows = (*code_windows, *literal_windows)
    pools = {
        addr: value for window in literal_windows
        for addr, value in _aligned_words(window.data, window.base) if start <= value < end
    }
    blocks, rejected, verified, candidates = {}, [], [], {}
    for window in code_windows:
        refs = scan_thumb_pcrel_refs(window.data, window.base, ((start, end),),
                                     literal_windows=literal_windows)
        local_leaves = {entry for entry in leaf_entries if
                        window.base <= entry < window.base + len(window.data)}
        entries, cache = sorted(set(_prologue_entries(window)) | local_leaves), {}
        for ref in refs:
            pool = ref.get("pool_addr")
            value = ref["target_addr"]
            if pool is None or pools.get(pool) != value:
                continue
            pc = ref["insn_addr"]
            entry, rows, reached, status = _lookup_context(
                window, ref, entries, local_leaves, cache, scratch_dir)
            row = {**ref, "window": window.name, "function_pc_candidate": entry,
                   "assessment": status}
            if status != "local_flow":
                rejected.append(row)
                continue
            verified.append(row)
            block = value & 0xffff0000
            blocks.setdefault(block, []).append(row)
            bucket = pc & ~0xff
            key = window.name, entry, bucket
            if key not in candidates:
                candidates[key] = _upload_candidate(rows, reached, entry, bucket, literal_windows)
            if candidates[key] is not None:
                candidates[key]["mmio_loads"].append(row)

    ranked = []
    for block, refs in blocks.items():
        ranked.append({
            "block": block,
            "unique_register_offsets": sorted({row["target_addr"] - block for row in refs}),
            "unique_register_offset_count": len({row["target_addr"] for row in refs}),
            "ref_pc_count": len({(row["window"], row["insn_addr"]) for row in refs}),
            "code_window_counts": dict(Counter(row["window"] for row in refs)),
            "code_pc_ranges": {
                name: [min(pcs), max(pcs)] for name in sorted({row["window"] for row in refs})
                for pcs in [[row["insn_addr"] for row in refs if row["window"] == name]]
            },
        })
    return {
        "address_range": [start, end], "aligned_pool_count": len(pools),
        "code_ranges": {window.name: [window.base, window.base + len(window.data)]
                        for window in code_windows},
        "aligned_pools": [{"pool_addr": addr, "value": value} for addr, value in sorted(pools.items())],
        "blocks": sorted(ranked, key=lambda row: (-row["ref_pc_count"], row["block"])),
        "references": verified, "unverified_encodings": rejected,
        "upload_candidates": [
            {"window": name, **row} for (name, _, _), row in candidates.items() if row is not None
        ],
    }


def _upload_candidate(rows, reached, entry, bucket, windows):
    nearby = {pc: rows[pc][1] for pc in sorted(reached) if bucket <= pc < bucket + 0x100}
    stores = [pc for pc, asm in nearby.items() if STORE.match(asm)]
    if not stores:
        return None
    constants = []
    loops = []
    for pc, asm in nearby.items():
        for match in IMMEDIATE.finditer(asm) if "[" not in asm and not asm.startswith("b") else ():
            value = int(match[1], 0)
            if value in LUT_CONSTANTS:
                constants.append({"pc": pc, "value": value, "kind": "immediate"})
        branch = BRANCH.fullmatch(asm) or COMPARE_BRANCH.fullmatch(asm)
        if not branch:
            continue
        destination = int(branch[branch.lastindex], 16)
        if destination not in reached or destination >= pc:
            continue
        loop_flow, predecessors = _local_flow(rows, destination, pc + rows[pc][0])
        if pc in loop_flow:
            loop_path = _predecessor_paths([pc], predecessors)
            loop_stores = [store for store in stores if store in loop_path]
            if loop_stores:
                loops.append({"branch_pc": pc, "target_pc": destination, "store_pcs": loop_stores})
    # Scan each contiguous instruction rather than decoding every halfword of code again.
    for pc, asm in nearby.items():
        if not LITERAL_LDR.match(asm):
            continue
        source = next(window for window in windows if window.base <= pc < window.base + len(window.data))
        offset = pc - source.base
        for ref in scan_thumb_pcrel_refs(source.data[offset:offset + rows[pc][0]], pc,
                                         LUT_CONSTANTS, literal_windows=windows):
            if ref["insn_addr"] == pc and "pool_addr" in ref:
                constants.append({"pc": pc, "value": ref["target_addr"], "kind": ref["kind"],
                                  "pool_addr": ref["pool_addr"]})
    if not constants:
        return None
    return {"function_pc_candidate": entry, "code_window": [bucket, bucket + 0x100],
            "store_pcs": stores, "constants": constants, "back_edges_with_store": loops,
            "mmio_loads": []}


def trace_capability_array_users(data, base_addr, arrays=CAPABILITY_ARRAYS, *,
                                 array_sizes=None, literal_windows=()):
    """Find ADR/LDR and pointer references to each array and preceding 16 bytes.

    Array starts alone are sufficient. Supply observed copy lengths to also
    include interior references without relying on sentinel scanning.
    """
    arrays = tuple(arrays)
    sizes = array_sizes or {}
    targets = [(address - 0x10, address + sizes.get(address, 1)) for address in arrays]
    if any(start < 0 or not start + 0x10 < end <= 1 << 32 for start, end in targets):
        raise ValueError("invalid capability array or header range")
    refs = scan_thumb_pcrel_refs(data, base_addr, targets, literal_windows=literal_windows)
    pointers = defaultdict(list)
    for start, end in targets:
        for address in range(start, end):
            needle = U32.pack(address)
            offset = data.find(needle)
            while offset >= 0:
                if (base_addr + offset) % 4 == 0:
                    pointers[address].append(base_addr + offset)
                offset = data.find(needle, offset + 1)
    return [{
        "array_addr": start + 0x10, "header_start": start, "scan_end_exclusive": end,
        "instruction_refs": [ref for ref in refs if start <= ref["target_addr"] < end],
        "aligned_pointer_refs": [
            {"pointer_addr": pointer, "target_addr": address}
            for address in range(start, end) for pointer in pointers[address]
        ],
    } for start, end in targets]


def dump_fixed_record_table(windows, table_addr, count, stride):
    """Read complete LE32 records and annotate words that address short ASCII C strings."""
    if table_addr % 4 or count < 0 or stride < 4 or stride % 4:
        raise ValueError("unaligned table, invalid count or invalid record size")
    windows = tuple(windows)
    for window in windows:
        offset = table_addr - window.base
        if 0 <= offset <= len(window.data) and count * stride <= len(window.data) - offset:
            break
    else:
        raise ValueError("table extends outside a saved window")
    record = Struct("<" + "I" * (stride // 4))
    rows = []
    for index in range(count):
        addr = table_addr + index * stride
        words = record.unpack_from(window.data, offset + index * stride)
        strings = []
        for field, value in enumerate(words):
            for candidate in windows:
                pos = value - candidate.base
                if not 0 <= pos < len(candidate.data):
                    continue
                nul = candidate.data.find(b"\0", pos, pos + 257)
                if nul > pos:
                    raw = candidate.data[pos:nul]
                    if ASCII.fullmatch(raw):
                        strings.append({"field_offset": field * 4, "addr": value,
                                        "ascii": raw.decode("ascii")})
                break
        rows.append({"index": index, "address": addr, "words": list(words), "strings": strings})
    return {"table_addr": table_addr, "count": count, "stride": stride,
            "window": window.name, "records": rows}


def find_dispatcher_users(data, base_addr, target):
    """Index exact direct calls, unconditional tails and aligned pointers."""
    result = find_callers_and_ptr_refs(data, base_addr, (target,))
    result["direct_calls"] = [
        row for row in result["direct_calls"] if int(row["target"], 16) == target
    ]
    result["pointer_instruction_refs"] = scan_thumb_pcrel_refs(data, base_addr, (target, target | 1))
    tails = []
    for match in TAIL_PREFIX.finditer(data, 1):
        offset = match.start() - 1
        pc = base_addr + offset
        if pc % 2:
            continue
        first, = U16.unpack_from(data, offset)
        if first & 0xf800 == 0xe000:
            delta = ((first & 0x7ff) - (first & 0x400) * 2) * 2
            kind = "b.n"
        elif offset + 4 <= len(data):
            _, second = T32.unpack_from(data, offset)
            if second & 0xd000 != 0x9000:
                continue
            sign = (first >> 10) & 1
            i1 = 1 ^ ((second >> 13) & 1) ^ sign
            i2 = 1 ^ ((second >> 11) & 1) ^ sign
            delta = ((i1 << 23) | (i2 << 22) | ((first & 0x3ff) << 12) | ((second & 0x7ff) << 1))
            delta -= sign << 24
            kind = "b.w"
        else:
            continue
        if (pc + 4 + delta) & 0xffffffff == target:
            tails.append({"pc": hex(pc), "target": hex(target), "kind": kind})
    result["unconditional_branch_encodings"] = tails
    return result
