"""Find static Thumb padding candidates in the phase0 steady RAM capture."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
from mmap import ACCESS_READ, mmap
from pathlib import Path
import re
from struct import Struct

from pc_rel_tracer import (
    DIRECT_BRANCH, INSTRUCTION, POP_PC, PUSH_LR, STACK_RETURN,
    disassemble_thumb, scan_thumb_pcrel_refs,
)


ROOT = Path("/tmp/sim_diag")
OUT = ROOT / "phase1_step1"
SITES = (
    ("program", 0x57B1E4, 0x130000, 0xF50000, 0xDB50C4, 0xDF6000),
    ("postboot5", 0x1C66D9A, 0x1BF0000, 0x1CD0000, 0x1C986D4, 0x1CA3DE0),
)
RADIUS = 15 * 1024 * 1024
SLOT_SIZE = 16
CONTEXT_SIZE = 64
TAIL_STRIDE = 4096
PLACEHOLDER = 0x20001001
FILL = {0x0000, 0xFFFF, 0xFF00, 0x00FF, 0xBF00, 0x46C0}
U16, U32, T32 = Struct("<H"), Struct("<I"), Struct("<HH")
TTBR0 = (0x120000, 0x124000, 0x128000)
THUMB_REF = re.compile(rb"[\x48-\x4f\xb1\xb3\xb9\xbb\xd0-\xdd\xe0-\xe9\xed\xf0-\xf9]")


def padding_runs(data, start, end):
    """Return maximal fill runs as (raw start, word-aligned start, end)."""
    run_start = start
    with memoryview(data)[start:end] as section:
        for index, (halfword,) in enumerate(U16.iter_unpack(section)):
            if halfword in FILL:
                continue
            stop = start + 2 * index
            aligned = (run_start + 3) & ~3
            if stop - aligned >= SLOT_SIZE:
                yield run_start, aligned, stop
            run_start = stop + 2
    aligned = (run_start + 3) & ~3
    if end - aligned >= SLOT_SIZE:
        yield run_start, aligned, end


def encode_thumb_bl(site, addr):
    delta = addr - (site + 4)
    if site % 2 or addr % 4 or not -(1 << 24) <= delta < (1 << 24):
        raise ValueError("unaligned site/slot or unreachable Thumb BL")
    sign = (delta >> 24) & 1
    j1 = 1 ^ sign ^ ((delta >> 23) & 1)
    j2 = 1 ^ sign ^ ((delta >> 22) & 1)
    return T32.pack(0xF000 | (sign << 10) | ((delta >> 12) & 0x3FF),
                    0xD000 | (j1 << 13) | (j2 << 11) | ((delta >> 1) & 0x7FF))


def encode_veneer(addr, target=PLACEHOLDER):
    if addr % 4 or not target & 1:
        raise ValueError("expected a word-aligned veneer and a Thumb target")
    return T32.pack(0xF8DF, 0xF000) + U32.pack(target)


def _instructions(data, start, end, scratch):
    rows = []
    for line in disassemble_thumb(data, 0, start, end, scratch).splitlines():
        match = INSTRUCTION.match(line)
        if match:
            addr, code, mnemonic, args = match.groups()
            text = f"{mnemonic} {args or ''}".strip()
            rows.append((int(addr, 16), len(code.split()) * 2, text, line.strip()))
    return rows


def _return(text):
    return (text == "bx lr" or POP_PC.match(text) or STACK_RETURN.match(text)
            or re.match(r"^ldmia(?:\.w)?\s+sp!,\s*\{[^}]*\bpc\b[^}]*\}", text))


def _return_encoding(data, end):
    half, = U16.unpack_from(data, end - 2)
    prev, = U16.unpack_from(data, end - 4)
    return (half == 0x4770 or half & 0xFF00 == 0xBD00
            or (prev == 0xE8BD and half & 0x8000)
            or (prev == 0xF85D and half == 0xFB04))


def inspect_gap(data, run, scratch):
    """Check the contiguous code boundary and render both neighborhood sizes."""
    start, addr, end = run
    before = _instructions(data, addr - 64, start, scratch)
    after = _instructions(data, end, max(end + 16, addr + SLOT_SIZE + 64), scratch)
    left = before[-1] if before and before[-1][0] + before[-1][1] == start else None
    right = after[0] if after and after[0][0] == end else None
    overlap = False
    for pc, _, text, _ in before + after:
        branch = DIRECT_BRANCH.match(text)
        if branch:
            target = int(branch[1], 16)
            overlap |= start <= target < end or target < start < end <= pc

    def neighborhood(first, last):
        lines = [row[3] for row in before + after if first <= row[0] < last]
        if max(first, start) < min(last, end):
            lines.append(f"{max(first, start):x}..{min(last, end):x}: padding "
                         f"({data[max(first, start):min(last, end)].hex(' ')})")
        return sorted(lines, key=lambda line: int(re.match(r"[0-9a-f]+", line)[0], 16))

    confirmed = bool(left and _return(left[2]) and right and PUSH_LR.match(right[2]) and not overlap)
    return {
        "boundary_status": "STATIC_PADDING" if confirmed else "UNRESOLVED",
        "boundary_kind": "thumb_function_gap",
        "preceding_instruction": left[3] if left else None,
        "following_instruction": right[3] if right else None,
        "local_branch_into_or_loop_across_run": overlap,
        "before_32": neighborhood(addr - 32, addr),
        "after_32": neighborhood(addr + SLOT_SIZE, addr + SLOT_SIZE + 32),
        "before_64": neighborhood(addr - 64, addr),
        "after_64": neighborhood(addr + SLOT_SIZE, addr + SLOT_SIZE + 64),
    }


def _tail_context(data, addr, scratch):
    # objdump elides zeroes in large blocks. Disassemble one halfword per side
    # and include the complete raw neighborhood that repeats that halfword.
    context = {}
    for side, start in (("before", addr - CONTEXT_SIZE), ("after", addr + SLOT_SIZE)):
        instruction = _instructions(data, start, start + 2, scratch)
        for size in (32, 64):
            left = addr - size if side == "before" else start
            raw = data[left:left + size]
            context[f"{side}_{size}"] = {
                "range": [hex(left), hex(left + size)],
                "raw_hex": raw.hex(" "),
                "thumb": instruction[0][2] if instruction else "objdump elides fill",
                "repeated_halfwords": size // 2,
            }
    return context


def _signed(value, bits):
    return value - ((value >> (bits - 1)) << bits)


def _thumb_ref(pc, first, second):
    """Static Thumb branch destinations and PC-relative memory operands."""
    pc4 = pc + 4
    pc_word = pc4 & ~3
    if first & 0xF800 == 0x4800:
        return "thumb_literal", pc_word + ((first & 255) << 2)
    if first & 0xF800 == 0xE000:
        return "thumb_branch", pc4 + _signed((first & 0x7FF) << 1, 12)
    if first & 0xF000 == 0xD000 and first & 0x0F00 < 0x0E00:
        return "thumb_branch", pc4 + _signed((first & 255) << 1, 9)
    if first & 0xF500 == 0xB100:
        return "thumb_branch", pc4 + ((first & 0x200) >> 3) + ((first & 0xF8) >> 2)
    if first & 0xFF7F in (0xF81F, 0xF83F, 0xF85F, 0xF91F, 0xF93F):
        imm = second & 0xFFF
        return "thumb_literal", pc_word + (imm if first & 0x80 else -imm)
    if first & 0xFF7F == 0xED1F or first & 0xFF7F == 0xE95F:
        imm = (second & 255) << 2
        return "thumb_literal", pc_word + (imm if first & 0x80 else -imm)
    if first == 0xE8DF and second & 0xFFE0 == 0xF000:
        return "thumb_table_base", pc_word
    if first & 0xF800 == 0xF000:
        kind = second & 0xD000
        sign = (first >> 10) & 1
        j1, j2 = (second >> 13) & 1, (second >> 11) & 1
        low = second & 0x7FF
        if kind == 0x8000 and (first >> 6) & 15 < 14:
            imm = (sign << 20) | (j2 << 19) | (j1 << 18) | ((first & 63) << 12) | (low << 1)
            return "thumb_branch", pc4 + _signed(imm, 21)
        if kind in (0x9000, 0xD000) or (kind == 0xC000 and not low & 1):
            imm = ((sign << 24) | ((1 ^ j1 ^ sign) << 23) | ((1 ^ j2 ^ sign) << 22)
                   | ((first & 0x3FF) << 12) | (low << 1))
            return "thumb_branch", (pc_word if kind == 0xC000 else pc4) + _signed(imm, 25)
    return None


def _arm_ref(pc, word):
    if word & 0x0E000000 == 0x0A000000:
        delta = _signed((word & 0xFFFFFF) << 2, 26)
        if word >> 28 == 15:
            delta += (word >> 23) & 2
        return "arm_branch", pc + 8 + delta
    if word >> 28 == 15:
        return None
    if word & 0x0F3F0000 in (0x051F0000, 0x055F0000):
        imm = word & 0xFFF
        return "arm_literal", pc + 8 + (imm if word & 0x00800000 else -imm)
    op = word & 0x0FFF0000
    if op in (0x024F0000, 0x028F0000):
        rot, imm = ((word >> 8) & 15) * 2, word & 255
        imm = ((imm >> rot) | (imm << (32 - rot))) & 0xFFFFFFFF
        return "arm_adr", pc + 8 + (imm if op == 0x028F0000 else -imm)
    return None


def reference_counts(data, addresses):
    """Conservatively count aligned words and recognized PC-relative encodings."""
    addresses = sorted(set(addresses))
    hits = {addr: {"pointer": set(), "pc_relative": set()} for addr in addresses}
    if not addresses:
        return {}

    def add(kind, source, target):
        index = bisect_right(addresses, target) - 1
        if index >= 0 and target < addresses[index] + SLOT_SIZE:
            hits[addresses[index]][kind].add(source)

    values = {value for addr in addresses for value in range(addr, addr + SLOT_SIZE)}
    for index, (value,) in enumerate(U32.iter_unpack(data)):
        source = index * 4
        if value in values:
            add("pointer", source, value)
        elif value & 0x0E000000 in (0x02000000, 0x04000000, 0x0A000000):
            decoded = _arm_ref(source, value)
            if decoded:
                add("pc_relative", source, decoded[1] & 0xFFFFFFFF)
    for ref in scan_thumb_pcrel_refs(data, 0, [(addr, addr + SLOT_SIZE) for addr in addresses]):
        add("pc_relative", ref["insn_addr"], ref["target_addr"])
    for match in THUMB_REF.finditer(data, 1, len(data) - 2):
        source = match.start() - 1
        if source % 2 == 0:
            decoded = _thumb_ref(source, *T32.unpack_from(data, source))
            if decoded:
                add("pc_relative", source, decoded[1] & 0xFFFFFFFF)
    return {addr: {kind: len(sources) for kind, sources in refs.items()}
            for addr, refs in hits.items()}


def section_attributes(data, addr):
    """Read the documented CPU0–2 short-descriptor tables in the snapshot."""
    rows = []
    for table in TTBR0:
        desc_addr = table + 4 * (addr >> 20)
        word, = U32.unpack_from(data, desc_addr)
        section = (word & 2) != 0 and (word & (1 << 18)) == 0
        identity = section and (word & 0xFFF00000) == (addr & 0xFFF00000)
        ap, xn, pxn = ((word >> 13) & 4) | ((word >> 10) & 3), (word >> 4) & 1, word & 1
        rows.append({
            "ttbr0": hex(table), "descriptor_addr": hex(desc_addr), "word": f"0x{word:08x}",
            "identity_section": identity, "mapping_granule_bytes": (1 << 20) if section else None,
            "ap": ap if section else None, "xn": xn if section else None,
            "pxn": pxn if section else None, "domain": ((word >> 5) & 15) if section else None,
            "descriptor_privileged_writable": ap in (1, 2, 3) if section else None,
            "descriptor_privileged_executable": not (xn or pxn) if section else None,
        })
    return rows


def find_slots(data, name, site, start, end, data_start, data_end, scratch):
    """Find internal code gaps and homogeneous fill at the linked image end."""
    low, high = max(start, site - RADIUS), min(end, site + RADIUS + SLOT_SIZE)
    low, high = (low + 1) & ~1, high & ~1
    rows = []
    stats = Counter()
    for left, right in ((low, min(high, data_start)), (max(low, data_end), high)):
        if right <= left:
            continue
        for run in padding_runs(data, left, right):
            run_start, addr, run_end = run
            stats["fill_runs"] += 1
            tail = (run_start == data_end and run_end == end
                    and data[run_start:run_end].count(b"\0") == run_end - run_start)
            if tail:
                slots = range(addr + CONTEXT_SIZE, run_end - SLOT_SIZE - CONTEXT_SIZE + 1, TAIL_STRIDE)
                context = {"boundary_status": "STATIC_PADDING", "boundary_kind": "linked_segment_tail"}
            elif left + CONTEXT_SIZE <= run_start and run_end + 16 <= right and _return_encoding(data, run_start):
                slots = (addr,)
                context = inspect_gap(data, run, scratch)
            else:
                continue
            for addr in slots:
                if abs(addr - site) > RADIUS or (addr < site + 4 and site < addr + SLOT_SIZE):
                    continue
                stats[context["boundary_status"]] += 1
                rows.append({
                    "address": hex(addr), "delta_bytes": addr - site, "distance_bytes": abs(addr - site),
                    "run_start": hex(run_start), "run_end_exclusive": hex(run_end),
                    "fill_bytes": run_end - addr, "slot_hex": data[addr:addr + SLOT_SIZE].hex(" "),
                    **context,
                })
    rows.sort(key=lambda row: (row["distance_bytes"], -row["fill_bytes"], int(row["address"], 16)))
    return {"segment": name, "site": hex(site), "image_range": [hex(start), hex(end)],
            "excluded_load_source": [hex(data_start), hex(data_end)],
            "stats": dict(stats), "rows": rows}


def _rank(data, report, counts, scratch):
    site = int(report["site"], 16)
    candidates, unresolved = [], []
    rejected_references = 0
    for row in report.pop("rows"):
        addr = int(row["address"], 16)
        row["refs"] = counts[addr]
        if any(row["refs"].values()):
            rejected_references += 1
            continue
        sections = sorted({addr >> 20, (addr + SLOT_SIZE - 1) >> 20})
        row["page_attributes"] = [page for section in sections
                                  for page in section_attributes(data, section << 20)]
        writable_executable = all(p["identity_section"] and p["descriptor_privileged_writable"]
                                  and p["descriptor_privileged_executable"] for p in row["page_attributes"])
        if row["boundary_status"] == "STATIC_PADDING" and writable_executable:
            candidates.append(row)
        else:
            unresolved.append(row)
    report["stats"].update(qualified=len(candidates), unresolved_zero_refs=len(unresolved),
                           rejected_references=rejected_references)
    report["candidates"] = candidates[:5]
    report["unresolved_examples"] = unresolved[:5]
    for row in report["candidates"] + report["unresolved_examples"]:
        if row["boundary_kind"] == "linked_segment_tail":
            row.update(_tail_context(data, int(row["address"], 16), scratch))
    report["preferred"] = None
    if candidates:
        addr = int(candidates[0]["address"], 16)
        bl = encode_thumb_bl(site, addr)
        report["preferred"] = {"address": hex(addr), "bl_hex": bl.hex(" "),
                               "bl_halfwords": [hex(hw) for hw in T32.unpack(bl)],
                               "veneer_hex": encode_veneer(addr).hex(" "),
                               "placeholder": hex(PLACEHOLDER)}


def main():
    window_path = ROOT / "phase0c/ram_windows.json"
    mapping_path = ROOT / "phase0c/mapping-evidence.json"
    windows = json.loads(window_path.read_text())
    mapping = json.loads(mapping_path.read_text())
    expected = {row["name"]: row["sha256"] for row in mapping["snapshot_integrity"]}
    if int(mapping["program_va"], 16) != SITES[0][2]:
        raise ValueError("program base disagrees with phase0c")
    OUT.mkdir(mode=0o700, exist_ok=True)
    checked = []
    with ExitStack() as stack:
        captures = {}
        for window in windows:
            with Path(window["path"]).open("rb") as stream:
                data = stack.enter_context(mmap(stream.fileno(), 0, access=ACCESS_READ))
            sha = hashlib.sha256(data).hexdigest()
            if len(data) != window["size"] or sha != expected[window["name"]]:
                raise ValueError(f"snapshot integrity mismatch: {window['name']}")
            captures[window["name"]] = data
            checked.append(dict(window, sha256=sha))
        rtos = captures["rtos_low"]
        sites = [find_slots(rtos, *site, OUT) for site in SITES]
        counts = reference_counts(rtos, [int(row["address"], 16)
                                         for site in sites for row in site["rows"]])
        for site in sites:
            _rank(rtos, site, counts, OUT)
    report = {
        "status": "STATIC_ONLY", "window_manifest": str(window_path),
        "mapping_evidence": str(mapping_path), "capture_elapsed_s": mapping["steady_elapsed_s"],
        "snapshots_verified": checked, "search_radius_bytes": RADIUS, "slot_bytes": SLOT_SIZE,
        "reference_scope": "Aligned words and recognized raw A32/T32 encodings in rtos_low. "
                           "Register-derived targets, indirect control flow and runtime liveness are UNRESOLVED.",
        "boundary_source": "docs/re-mc892-rtos-abi.md (linked image, LOAD ranges and RTOS TTBR0). "
                           "Internal gaps require a decoded return and next push-LR entry. "
                           "A segment tail must be all zero from the end of its LOAD initializers "
                           "to the linked image boundary. Tail slots are sampled at 4 KiB intervals "
                           "with at least 64 bytes of fill on each side.",
        "attributes": "Read from RAM section words. Active CP15 values are from the documented RTOS "
                      "baseline (DACR=0xffffffff, SCTLR.WXN/UWXN=0), not captured by phase0c.",
        "sites": sites,
    }
    (OUT / "veneer_candidates.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
