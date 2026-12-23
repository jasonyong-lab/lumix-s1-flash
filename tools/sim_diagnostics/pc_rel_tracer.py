"""Inspect Thumb PC-relative references and protocol records in saved RAM windows."""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter
from contextlib import ExitStack
import json
from mmap import ACCESS_READ, mmap
from pathlib import Path
import re
from struct import Struct
import subprocess
from tempfile import TemporaryDirectory

from ram_xref_indexer import Window


U16, U32, T32 = Struct("<H"), Struct("<I"), Struct("<HH")
# Match the second byte of each possible first halfword, without consuming
# either byte of the next candidate. Alignment is checked against the RAM base.
PCREL_PREFIX = re.compile(
    rb"[\x48-\x4f\xa0-\xa7]|(?<=[\x0f\xaf])[\xf2\xf6]|(?<=[\x5f\xdf])\xf8"
)
SLOT = Struct("<H2xII")
INSTRUCTION = re.compile(r"^\s*([0-9a-f]+):\s+([0-9a-f]{4}(?: [0-9a-f]{4})?)\s+(\S+)(?:\s+(.*))?$")
PUSH_LR = re.compile(r"^(?:push(?:\.w)?\s+|stmdb(?:\.w)?\s+sp!,\s*)\{([^}]*\blr\b[^}]*)\}")
POP_PC = re.compile(r"^(?:pop(?:\.w)?\s+|ldmia(?:\.w)?\s+sp!,\s*)\{([^}]*\bpc\b[^}]*)\}")
PUSH_ARGS = re.compile(r"^push\s+\{r[0-3](?:, r[0-3])*\}$")
STACK_RETURN = re.compile(r"^ldr(?:\.w)?\s+pc,\s*\[sp\],\s*#\d+")
DIRECT_BRANCH = re.compile(r"^(?:b(?:eq|ne|cs|cc|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)?"
                           r"(?:\.[nw])?\s+|cbn?z\s+\w+,\s*)(?:0x)?([0-9a-f]+)(?=\s|$)")
DIRECT_CALL = re.compile(r"^(blx?(?:\.w)?)\s+(?:0x)?([0-9a-f]+)(?=\s|$)")
NON_ASCII_TEXT = re.compile(rb"[^\x09\x0a\x0d\x20-\x7e]")
KEYWORDS = (
    "PTP", "PictBridge", "OpenSession", "GetDeviceInfo", "VLT", "3DLUT",
    "CLUT", "LUT_3D", "ViewAssist", "PhotoStyle", "AVIO_ViewAssist", "LUT",
)
RTOS_WINDOWS = ("rtos_low", "sram", "loader2_body")


def _read_word(windows, addr):
    for window in windows:
        offset = addr - window.base
        if 0 <= offset <= len(window.data) - U32.size:
            return U32.unpack_from(window.data, offset)[0]
    return None


def _decode_pcrel(data, offset, base_addr, windows):
    """Return kind, resolved target (if readable), and literal-pool address."""
    hw1, = U16.unpack_from(data, offset)
    pc_aligned = (base_addr + offset + 4) & ~3
    op16 = hw1 & 0xf800
    if op16 in (0xa000, 0x4800):
        addr = pc_aligned + ((hw1 & 0xff) << 2)
        if op16 == 0xa000:
            return "adr_t16", addr & 0xffffffff, None
        pool = addr & 0xffffffff
        return "ldr_literal_t16", _read_word(windows, pool), pool

    if offset + T32.size > len(data):
        return None
    hw2, = U16.unpack_from(data, offset + 2)
    op32 = hw1 & 0xfbff
    if op32 in (0xf20f, 0xf2af) and not hw2 & 0x8000:
        imm12 = ((hw1 & 0x400) << 1) | ((hw2 & 0x7000) >> 4) | (hw2 & 0xff)
        if op32 == 0xf20f:
            return "adr_add_t32", (pc_aligned + imm12) & 0xffffffff, None
        return "adr_sub_t32", (pc_aligned - imm12) & 0xffffffff, None
    if hw1 & 0xff7f == 0xf85f:
        imm12 = hw2 & 0xfff
        pool = (pc_aligned + (imm12 if hw1 & 0x80 else -imm12)) & 0xffffffff
        return "ldr_literal_t32", _read_word(windows, pool), pool
    return None


def scan_thumb_pcrel_refs(data, base_addr, targets, *, literal_windows=()):
    """Scan every aligned halfword for candidates.

    Targets are an iterable of addresses or (inclusive start, exclusive end)
    pairs, and can mix the two. Literal pools may also reside in literal_windows.
    """
    points = set()
    ranges = []
    for target in targets:
        if isinstance(target, int):
            points.add(target)
        else:
            start, end = target
            if start >= end:
                raise ValueError("empty or reversed target range")
            ranges.append((start, end))
    if not points and not ranges:
        return []
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    range_starts = [start for start, _ in merged]
    windows = (Window("code", base_addr, data), *literal_windows)
    refs = []
    for match in PCREL_PREFIX.finditer(data, 1):
        offset = match.start() - 1
        pc = base_addr + offset
        if pc % 2:
            continue
        decoded = _decode_pcrel(data, offset, base_addr, windows)
        if decoded is None:
            continue
        kind, addr, pool = decoded
        if addr is None:
            continue
        index = bisect_right(range_starts, addr) - 1
        if addr not in points and (index < 0 or addr >= merged[index][1]):
            continue
        row = {"insn_addr": pc, "kind": kind, "target_addr": addr}
        if pool is not None:
            row["pool_addr"] = pool
        refs.append(row)
    return refs


def dump_protocol_table_sample(data, base_addr, start=0x1158658, end=0x115b1a8,
                               second_start=0x1158b08):
    """Read all raw slots, including sentinel and low opcodes. End is exclusive."""
    if not (base_addr <= start < end <= base_addr + len(data)
            and (end - start) % SLOT.size == 0
            and start <= second_start < end and (second_start - start) % SLOT.size == 0):
        raise ValueError("table range or sample start is outside the aligned slots")
    rows = list(SLOT.iter_unpack(data[start - base_addr:end - base_addr]))
    counts = Counter(opcode >> 12 for opcode, _, _ in rows)
    runs = []
    left = 0
    for index in range(1, len(rows) + 1):
        if index < len(rows) and rows[index][0] == rows[index - 1][0] + 1:
            continue
        runs.append({
            "start_addr": hex(start + left * SLOT.size),
            "end_addr_inclusive": hex(start + (index - 1) * SLOT.size),
            "start_opcode": f"0x{rows[left][0]:04x}",
            "end_opcode": f"0x{rows[index - 1][0]:04x}",
            "length": index - left,
        })
        left = index

    samples = {}
    for address, count in ((start, 40), (second_start, 30)):
        first = (address - start) // SLOT.size
        samples[hex(address)] = [
            {"index": index, "slot_addr": hex(address + index * SLOT.size),
             "opcode_hex": f"0x{opcode:04x}", "handler_ptr_hex": f"0x{handler:08x}",
             "field8_hex": f"0x{field8:08x}"}
            for index, (opcode, handler, field8) in enumerate(rows[first:first + count])
        ]
    histogram = Counter(row["length"] for row in runs)
    return {
        "table_start": hex(start), "table_end_exclusive": hex(end), "stride": SLOT.size,
        "slot_count": len(rows), "opcode_high_nibble": {f"0x{i:X}xxx": counts[i] for i in range(16)},
        "increasing_run_length_counts": dict(sorted(histogram.items())),
        "longest_run_length": max(histogram), "increasing_runs": runs, "samples": samples,
    }


def disassemble_thumb(data, base_addr, start, end, scratch_dir):
    """Disassemble a half-open window with objdump and remove its temporary blob."""
    if not (base_addr <= start < end <= base_addr + len(data) and start % 2 == 0):
        raise ValueError("invalid disassembly bounds")
    with TemporaryDirectory(dir=scratch_dir) as directory:
        blob = Path(directory) / "window.bin"
        blob.write_bytes(data[start - base_addr:end - base_addr])
        result = subprocess.run(
            ["arm-none-eabi-objdump", "-D", "-b", "binary", "-m", "arm", "-M", "force-thumb",
             f"--adjust-vma={start:#x}", str(blob)],
            check=True, capture_output=True, text=True,
        )
    return result.stdout


def _ascii_preview(windows, addr):
    if addr is None:
        return None
    for window in windows:
        offset = addr - window.base
        if 0 <= offset < len(window.data):
            end = window.data.find(b"\0", offset, offset + 257)
            if end > offset and not NON_ASCII_TEXT.search(window.data, offset, end):
                return window.data[offset:end].decode("ascii")
            return None
    return None


def _saved_registers(match, return_register):
    return set(register.strip() for register in match[1].split(",")) - {return_register}


def _function_bounds(instructions, anchor):
    prologues = []
    for index, (pc, asm, _) in enumerate(instructions):
        push = PUSH_LR.match(asm)
        if push:
            entry = pc
            if index and PUSH_ARGS.fullmatch(instructions[index - 1][1]):
                entry = instructions[index - 1][0]
            prologues.append((entry, _saved_registers(push, "lr")))

    entries = [(entry, regs) for entry, regs in prologues if entry <= anchor]
    next_entry = next((entry for entry, _ in prologues if entry > anchor), None)
    returns = []
    for pc, asm, _ in instructions:
        if pc < anchor:
            continue
        if next_entry is not None and pc >= next_entry:
            break
        pop = POP_PC.match(asm)
        if pop:
            returns.append((pc, _saved_registers(pop, "pc")))
        elif STACK_RETURN.match(asm) or asm.split("@", 1)[0].strip() == "bx lr":
            returns.append((pc, None))

    for entry, regs in reversed(entries):
        for pc, restored in returns:
            # The epilogue may discard spilled argument registers with ADD SP.
            if restored is not None and restored <= regs and regs - restored <= {"r0", "r1", "r2", "r3"}:
                return entry, pc, next_entry
    if not entries:
        return None, returns[0][0] if returns else None, next_entry
    return entries[-1][0], next((pc for pc, regs in returns if regs is None), None), next_entry


def _body_end(instructions, entry, exit_addr, next_entry):
    """Include short post-return blocks that jump back to the shared epilogue."""
    by_pc = {pc: asm for pc, asm, _ in instructions}
    body_end = exit_addr
    for pc, asm, _ in instructions:
        if not entry <= pc < exit_addr:
            continue
        branch = DIRECT_BRANCH.match(asm)
        if not branch:
            continue
        target = int(branch[1], 16)
        if target <= exit_addr or (next_entry is not None and target >= next_entry):
            continue
        for tail in (target, target + 2, target + 4):
            back = DIRECT_BRANCH.match(by_pc.get(tail, ""))
            if back and exit_addr - 8 <= int(back[1], 16) <= exit_addr:
                body_end = max(body_end, tail)
                break
    return body_end


def slice_thumb_function(data, base_addr, anchor, scratch_dir, *, literal_windows=(),
                         before=0x400, after=0x600):
    """Return the local function candidate, retaining original objdump lines.

    Match a saved-LR prologue with a restore after the anchor, falling back to
    a stack-load return or BX LR. Report missing boundaries explicitly.
    """
    if anchor % 2 or not base_addr <= anchor < base_addr + len(data):
        raise ValueError("anchor must be a halfword address inside the code window")
    start = (max(base_addr, anchor - before) + 1) & ~1
    end = min(base_addr + len(data), anchor + after)
    disassembly = disassemble_thumb(data, base_addr, start, end, scratch_dir)
    instructions = []
    for line in disassembly.splitlines():
        match = INSTRUCTION.fullmatch(line)
        if match:
            pc = int(match[1], 16)
            asm = (match[3] + " " + (match[4] or "")).strip()
            instructions.append((pc, asm, line))

    entry, exit_addr, next_entry = _function_bounds(instructions, anchor)
    first = entry if entry is not None else anchor
    last = _body_end(instructions, first, exit_addr, next_entry) if exit_addr is not None else None
    anchor_decoded = any(pc == anchor for pc, _, _ in instructions)
    calls, refs, lines = [], [], []
    windows = (Window("code", base_addr, data), *literal_windows)
    for pc, asm, line in instructions:
        if pc < first or (last is not None and pc > last) or (next_entry is not None and pc >= next_entry):
            continue
        lines.append(line)
        call = DIRECT_CALL.match(asm)
        if call:
            calls.append({"insn_addr": hex(pc), "kind": call[1], "target_addr": hex(int(call[2], 16))})
        decoded = _decode_pcrel(data, pc - base_addr, base_addr, windows)
        if decoded:
            kind, addr, pool = decoded
            refs.append({
                "insn_addr": hex(pc), "kind": kind, "target_addr": hex(addr) if addr is not None else None,
                "pool_addr": hex(pool) if pool is not None else None, "ascii": _ascii_preview(windows, addr),
            })
    return {
        "anchor": hex(anchor), "anchor_decoded": anchor_decoded,
        "entry_candidate": hex(entry) if entry is not None else None,
        "exit_candidate": hex(exit_addr) if exit_addr is not None else None,
        "last_instruction": hex(last) if last is not None else None,
        "window_start": hex(start), "window_end_exclusive": hex(end),
        "method": "Linear objdump slice; inline data can decode as instructions.",
        "direct_calls": calls, "pcrel_refs": refs,
        "window_disassembly": disassembly, "slice_disassembly": "\n".join(lines) + "\n",
    }


def _index_keyword_strings(windows):
    patterns = {term: re.compile(re.escape(term.encode("ascii")), re.IGNORECASE) for term in KEYWORDS}
    strings = {}
    for window in windows:
        data = window.data
        for keyword, pattern in patterns.items():
            for match in pattern.finditer(data):
                end = data.find(b"\0", match.end())
                if end < 0 or NON_ASCII_TEXT.search(data, match.end(), end):
                    continue
                nul = data.rfind(b"\0", 0, match.start())
                start = nul + 1
                for separator in NON_ASCII_TEXT.finditer(data, start, match.start()):
                    start = separator.end()
                addr = window.base + start
                if addr not in strings:
                    boundary = "nul" if start == nul + 1 else "printable_suffix"
                    if start == 0:
                        boundary = "window_edge"
                    strings[addr] = {
                        "window": window.name, "cstr_addr": hex(addr),
                        "nul_addr": hex(window.base + end), "start_boundary": boundary,
                        "string": data[start:end].decode("ascii"), "matches": [], "refs": [],
                    }
                strings[addr]["matches"].append({"keyword": keyword,
                                                 "addr": hex(window.base + match.start())})
    return strings


def _string_xrefs(windows):
    strings = _index_keyword_strings(windows)
    starts = sorted(strings)
    ranges = [(addr, int(strings[addr]["nul_addr"], 16)) for addr in starts]
    for window in windows:
        for ref in scan_thumb_pcrel_refs(window.data, window.base, ranges, literal_windows=windows):
            addr = ref["target_addr"]
            start = starts[bisect_right(starts, addr) - 1]
            strings[start]["refs"].append({
                **{key: hex(value) if isinstance(value, int) else value for key, value in ref.items()},
                "code_window": window.name, "target_offset": addr - start,
            })
    counts = {window.name: Counter(strings=0, strings_with_refs=0, refs=0) for window in windows}
    for addr in starts:
        row = strings[addr]
        counts[row["window"]]["strings"] += 1
        counts[row["window"]]["strings_with_refs"] += bool(row["refs"])
        counts[row["window"]]["refs"] += len(row["refs"])
    return {
        "coordinate_space": "snapshot physical addresses, identity-mapped Thumb candidates",
        "method": "NUL-terminated printable ASCII; printable suffix starts are marked. "
                  "Aligned halfword candidates can include data and Thumb-2 second halfwords.",
        "scanned_windows": [window.name for window in windows], "keywords": KEYWORDS,
        "window_counts": counts, "strings": [strings[addr] for addr in starts],
    }


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--windows", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        manifest = json.loads(args.windows.read_text(encoding="utf-8"))
        args.out_dir.mkdir(parents=True, exist_ok=True)
        slices = args.out_dir / "slices"
        slices.mkdir(exist_ok=True)
        with ExitStack() as files:
            windows = {}
            for item in manifest:
                path = Path(item["path"])
                data = files.enter_context(mmap(files.enter_context(path.open("rb")).fileno(),
                                                0, access=ACCESS_READ))
                name, base = item["name"], int(item["base_addr"], 0)
                if len(data) != item["size"] or name in windows:
                    raise ValueError(f"size mismatch or duplicate RAM window: {name}")
                windows[name] = Window(name, base, data)
            rtos = tuple(windows[name] for name in RTOS_WINDOWS)
            window = windows["rtos_low"]
            _write_json(args.out_dir / "table_0x1158658_audit.json",
                        dump_protocol_table_sample(window.data, window.base))
            dispatcher = disassemble_thumb(window.data, window.base, 0xf5fcf8, 0xf5ff00, args.out_dir)
            (args.out_dir / "dispatcher_0xf5fcf8.txt").write_text(dispatcher, encoding="utf-8")
            for anchor in (0x140b6fe, 0x4cb5f4, 0x1c16e70, 0x1c1894e, 0x56c8e4):
                summary = slice_thumb_function(window.data, window.base, anchor, slices,
                                               literal_windows=rtos)
                stem = f"{anchor:#x}"
                (slices / f"{stem}.window.txt").write_text(summary.pop("window_disassembly"),
                                                           encoding="utf-8")
                if anchor in (0x1c16e70, 0x1c1894e) and not summary["exit_candidate"]:
                    _write_json(slices / f"{stem}.window.json", summary)
                    summary = slice_thumb_function(window.data, window.base, anchor, slices,
                                                   literal_windows=rtos, before=0x900, after=0x1400)
                    summary.pop("window_disassembly")
                (slices / f"{stem}.txt").write_text(summary.pop("slice_disassembly"), encoding="utf-8")
                _write_json(slices / f"{stem}.json", summary)
            # HM DDR is a separate overlay in the steady physical memory map.
            xrefs = _string_xrefs((*rtos, windows["hm_ddr"]))
            xrefs["manifest_path"] = str(args.windows.resolve())
            _write_json(args.out_dir / "pcrel_string_xrefs.json", xrefs)
    except (OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
