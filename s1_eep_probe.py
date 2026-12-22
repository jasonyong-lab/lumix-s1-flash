"""Read-only MC892 V2.40 EEPROM audit. All offsets in the JSON are in bytes."""

import argparse
import json
import re
import struct
import sys
from pathlib import Path
from zipfile import BadZipFile

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from inspect_container import sha256
from qemu.s1_hle_runner import load_sample
from s1_abi_probe import EEP, HOST, objdump_rows
from s1_coproc_re import checked_operands, direct_edges
from s1_updater_map import DEFAULT_KEY_FILE, PROGRAM_BASE, default_firmware


PAGE = 512
OW_SIZE = 256 * PAGE
CHECK = 0x489E3A
CHECK_CODE = bytes.fromhex(
    "c54a 0021 10b5 02eb8104 32f82130 6488 30f81330 a342 "
    "01d0 0020 10bd 491c c629 f1d3 0120 10bd"
)
U16 = struct.Struct("<H")
U32 = struct.Struct("<I")
ROW = struct.Struct("<HH")


def read_sample(firmware=None, *, key_file=DEFAULT_KEY_FILE):
    """The shared loader pins the BIN and checks every requested plaintext digest."""
    meta, entries, parts, payload = load_sample(
        Path(firmware) if firmware is not None else default_firmware(),
        Path(key_file), (*HOST, *EEP),
    )
    payload.release()
    return meta, entries, parts


def literal(data, pc):
    """Read a Thumb PC-relative LDR literal, using the aligned architectural PC."""
    insn = U16.unpack_from(data, pc)[0]
    aligned_pc = (pc + 4) & ~3
    if insn & 0xF800 == 0x4800:
        address = aligned_pc + 4 * (insn & 255)
    elif insn in (0xF8DF, 0xF85F):
        offset = U16.unpack_from(data, pc + 2)[0] & 0xFFF
        address = aligned_pc + (offset if insn == 0xF8DF else -offset)
    else:
        raise ValueError(f"expected Thumb literal load at {pc:#x}")
    return U32.unpack_from(data, address)[0]


def marker_table(program):
    """Extract the native comparator's inputs from program alone."""
    if program[CHECK:CHECK + len(CHECK_CODE)] != CHECK_CODE:
        raise ValueError("stock OW comparison instructions differ")
    table = literal(program, CHECK) - PROGRAM_BASE
    count = program[CHECK + 0x1E]  # cmp r1, #imm8 at +0x489e58
    if table < 0 or table + count * ROW.size > len(program):
        raise ValueError("OW comparison table outside program")
    rows = tuple(ROW.iter_unpack(program[table:table + count * ROW.size]))
    previous = -1
    for word_index, _ in rows:
        if word_index <= previous or (word_index & 255) != 255:
            raise ValueError("unexpected OW comparison address")
        previous = word_index
    return table, rows


def native_ow_valid(data, rows):
    """Match the stock short-circuit comparator on a complete OW bank."""
    if len(data) != OW_SIZE:
        raise ValueError("expected a 131072-byte OW bank")
    return all(U16.unpack_from(data, 2 * address)[0] == value for address, value in rows)


def audit_ow(data, reference, rows):
    """Check the native markers and independently compare every byte with program."""
    if len(reference) != OW_SIZE:
        raise ValueError("invalid embedded OW reference size")
    native_ok = native_ow_valid(data, rows)
    markers = {address >> 8: value for address, value in rows}
    pages = []
    for number, start in enumerate(range(0, OW_SIZE, PAGE)):
        page = data[start:start + PAGE]
        stock = reference[start:start + PAGE]
        observed = U16.unpack_from(page, PAGE - 2)[0]
        expected = markers.get(number)
        pages.append({
            "page": number, "tail_le16": observed, "native_expected": expected,
            "native_match": None if expected is None else observed == expected,
            "body_matches_embedded": page[:-2] == stock[:-2],
            "tail_matches_embedded": page[-2:] == stock[-2:],
            "page_matches_embedded": page == stock,
        })
    return {
        "native_bank_valid": native_ok, "native_checked": len(rows),
        "native_matched": sum(p["native_match"] is True for p in pages),
        "native_unchecked": sum(p["native_match"] is None for p in pages),
        "whole_pages_matched": sum(p["page_matches_embedded"] for p in pages),
        "tails_matched": sum(p["tail_matches_embedded"] for p in pages),
        "pages": pages,
    }


def audit_release_ow(data, reference, rows, lut):
    """Classify every release tail using the code table, LUT layout and separate program image."""
    result = audit_ow(data, reference, rows)
    point_pages = {slot["offset"] // PAGE + i for slot in lut["slots"] for i in range(5)}
    for page in result["pages"]:
        number = page["page"]
        end = (number + 1) * PAGE
        if page["native_expected"] is not None:
            origin, value = "native_marker", page["native_expected"]
        elif number in point_pages:
            point = U32.unpack_from(reference, end - 4)[0]
            if point > 0x3FFFF:
                raise ValueError("unexpected LUT point width")
            origin, value = "lut_point_high_half", point >> 16
        else:
            if any(reference[end - PAGE:end]):
                raise ValueError("unclassified nonempty stock page")
            origin, value = "empty_template_page", 0
        page.update(release_field=origin, release_expected=value,
                    release_match=page["tail_le16"] == value)
    result["release_fields_matched"] = sum(page["release_match"] for page in result["pages"])
    return result


def selected_bank(a_valid, b_valid, equal_words):
    """A/B branch shared by the two selectors, before their different error handling."""
    if b_valid and (not a_valid or not equal_words):
        return "B"
    return "A"


def select_act_pages(a, b):
    """Evaluate the stock selector on complete pages without altering the input."""
    if len(a) != PAGE or len(b) != PAGE:
        raise ValueError("ACT selector requires two complete 512-byte pages")
    valid = tuple(U16.unpack_from(page, 0x1FE)[0] == 0x1234 for page in (a, b))
    words = tuple(U16.unpack_from(page, 0x1FC)[0] for page in (a, b))
    return {"selector_word_offset": 0x1FC, "selector_words_a_b": words, "marker_offset": 0x1FE,
            "valid_a_b": valid, "first_two_status_words_a_b": [ROW.unpack_from(page) for page in (a, b)],
            "selected": selected_bank(*valid, words[0] == words[1]),
            "single_valid": sum(valid) == 1, "diagnostic_branch": not any(valid)}


def act_predicates(page):
    if len(page) != PAGE:
        raise ValueError("ACT predicate requires a complete 512-byte page")
    word0, word2 = ROW.unpack_from(page)
    return {"program_word0_eq_1": word0 == 1, "program_word2_eq_1": word2 == 1,
            "program_either_eq_1": word0 == 1 or word2 == 1, "postboot1_word2_ne_0": word2 != 0}


def selection_report(program, parts, rows, areas):
    a, b = (parts[name] for name in EEP[:2])
    a_field = literal(program, 0x489E6E) - areas["eep_ow_a"]["read_buffer"]
    b_field = literal(program, 0x489E8E) - areas["eep_ow_b"]["read_buffer"]
    if a_field != b_field:
        raise ValueError("OW selector word offset mismatch")
    ow_ok = (native_ow_valid(a, rows), native_ow_valid(b, rows))
    ow_words = (U16.unpack_from(a, a_field)[0], U16.unpack_from(b, b_field)[0])
    act_pages = [parts[name][:PAGE] for name in EEP[4:]]
    act = select_act_pages(*act_pages)
    return {
        "state_va": literal(program, 0x489EA0),
        "ow": {"tested_order": ["B", "A"], "selector_word_offset": a_field,
               "selector_words_a_b": ow_words, "valid_a_b": ow_ok,
               "selected": selected_bank(*ow_ok, ow_words[0] == ow_words[1]),
               "return_status": int(not any(ow_ok))},
        "act": {**act, "trailing_ff_bytes_per_bank": [len(parts[n]) - len(parts[n].rstrip(b"\xff")) for n in EEP[4:]]},
    }


def act_consumers(parts, entries):
    program, postboot = parts["program"], parts["postboot1"]
    work_va = literal(program, 0x489D30)
    read_paths = [{"from_medium": literal(program, site), "to_ram": literal(program, site+4), "offset": site, "bytes": PAGE}
                  for site in (0x489F1E, 0x489F26)]
    selector = checked_operands(program, 0x489D36, 0x489D76, [
        (0x489D36, "movw", "r1, #4660"), (0x489D3C, "ldrh.w", "r3, [r7, #1022]"),
        (0x489D40, "ldrh.w", "r0, [r5, #510]"), (0x489D66, "ldrh.w", "r0, [r7, #508]"),
        (0x489D6A, "ldrh.w", "r1, [r7, #1020]"), (0x489D70, "bne.n", "0x489d76")])
    program_reads = []
    for start, field in ((0x380D12, 0), (0x37F3FC, 2)):
        if literal(program, start) != work_va:
            raise ValueError("program ACT predicate reads another base")
        checks = checked_operands(program, start+4, start+8, [
            (start+4, "ldrh", f"r1, [r1, #{field}]"), (start+6, "cmp", "r1, #1")])
        program_reads.append({"entry_offset": start, "field": field, "width": 2, "predicate": "==1", "checks": checks})
    either = checked_operands(program, 0x380D20, 0x380D30, [
        (0x380D24, "bl", "0x380d12"), (0x380D28, "cbnz", "r0, 0x380d30"), (0x380D2A, "bl", "0x37f3fc")])
    postboot_reads = []
    for pool, site, branch, test, register in (
        (0x8221C, 0x8221E, 0x82222, "cbz", "r2"), (0x93416, 0x93422, 0x93424, "cbnz", "r0"),
        (0x934CC, 0x934D8, 0x934DA, "cbz", "r0"), (0xA8010, 0xA801A, 0xA801C, "cbnz", "r0"),
        (0xF23E0, 0xF23F0, 0xF23F2, "cbz", "r0"), (0xF3298, 0xF329A, 0xF329C, "cbz", "r0"),
        (0x1002B0, 0x1002B2, 0x1002B4, "cbnz", "r0"), (0x103240, 0x103242, 0x103244, "cbnz", "r0"),
        (0x10B09E, 0x10B0A0, 0x10B0A2, "cbz", "r0"),
    ):
        rows = {offset: (op, args) for offset, _, op, args in objdump_rows(postboot[pool:branch+2], pool, True)}
        source_register = "r1" if register == "r2" else "r0"
        if (literal(postboot, pool) != work_va or rows[pool][1].split(",")[0] != source_register
                or rows[site] != ("ldrh", f"{register}, [{source_register}, #2]")
                or rows[branch][0] != test or rows[branch][1].split(",")[0] != register):
            raise ValueError(f"unexpected ACT read at postboot1+{site:x}")
        postboot_reads.append({"offset": site, "base_load_offset": pool, "branch_offset": branch,
                               "field": 2, "width": 2, "branch": test, "value_test": "zero/nonzero"})

    targets = (0x37F3FC, 0x380D12, 0x380D20, 0x380D36, 0x380D4A,
               0x489D2C, 0x489DA2, 0x489DF6, 0x489EE4)
    by_target = {offset: [] for offset in targets}
    for name in HOST:
        origin = PROGRAM_BASE + entries[name]["member_offset"] - entries["program"]["member_offset"]
        for site, target, isa, kind in direct_edges(parts[name], origin, {PROGRAM_BASE+v for v in targets}):
            by_target[target-PROGRAM_BASE].append({"component": name, "offset": site-origin,
                                                  "isa": isa, "kind": kind})
    consumer_examples = {}
    for name, examples in (
            ("ui_properties", ((0x2E3E14, 0x380D12), (0x2E3E30, 0x37F3FC))),
            ("mode_tables", tuple((site, 0x380D20) for site in (0x2EB5FC, 0x2EB622, 0x2EC2E2))),
            ("media_state", tuple((site, 0x37F3FC) for site in (0x464D08, 0x465646, 0x468C64, 0x46A5F4)))):
        consumer_examples[name] = []
        for site, target in examples:
            edge = next((edge for edge in by_target[target] if edge["component"] == "program"
                         and edge["offset"] == site and edge["kind"] == "BL"), None)
            if edge is None:
                raise ValueError(f"missing program ACT consumer at +{site:x}")
            consumer_examples[name].append({**edge, "target_offset": target})
    for target, sites in by_target.items():
        by_target[target] = {"edges": sites, "count": len(sites),
                             "offsets_sha256": sha256(b"".join(U32.pack(row["offset"]) for row in sites))}
    return {"read_pages": read_paths, "working_va": work_va, "page_bytes": PAGE,
            "selector": {"offset": 0x489D2C, "checks": selector, "marker": 0x1234,
                         "first_field_offset": 0x1FC, "marker_offset": 0x1FE},
            "program_reads": program_reads, "program_or": {"offset": 0x380D20, "checks": either},
            "postboot1_reads": postboot_reads, "direct_edges_by_program_offset": by_target,
            "stock_predicates": {n: act_predicates(parts[n][:PAGE]) for n in EEP[4:]},
            "program_consumer_examples": consumer_examples,
            "unnamed_page_fields": {"range": [4, 0x1FC], "meaning": "UNKNOWN"}, "hardware": "NOT_RUN"}


def page_layout(data):
    if not data or len(data) % PAGE:
        raise ValueError("expected complete 512-byte pages")
    populated, bodies, counts = [], [], []
    for n, start in enumerate(range(0, len(data), PAGE)):
        page = data[start:start + PAGE]
        count = PAGE - page.count(0)
        counts.append(count)
        if count:
            populated.append(n)
        if any(page[:-2]):
            bodies.append(n)
    return {
        "bytes": len(data), "pages": len(counts), "sha256": sha256(data),
        "first_nonzero": len(data) - len(data.lstrip(b"\0")) if populated else None,
        "last_nonzero": len(data.rstrip(b"\0")) - 1 if populated else None,
        "nonzero_bytes": sum(counts), "nonzero_pages": populated,
        "pages_with_nonzero_first_510": bodies, "nonzero_bytes_per_page": counts,
        "nonzero_byte_ranges": [m.span() for m in re.finditer(rb"[^\x00]+", data)],
    }


def area_transfers(program):
    """Resolve the two TBB dispatches and their PC literals for the six EEPROM IDs."""
    # Literal-load sites for media, read destination and write source in ID order.
    # OW and ACT share the selected working buffer on the write side.
    read_media = (0x489EFE, 0x489F04, 0x489F14, 0x489F1A, 0x489F1E, 0x489F26)
    read_ram = (0x489EFC, 0x489F02, 0x489F12, 0x489F18, 0x489F22, 0x489F2A)
    write_media = (0x489DBA, 0x489DBE, 0x489DCE, 0x489DD4, 0x489DDC, 0x489DE2)
    write_ram = (0x489DC0, 0x489DC0, 0x489DD0, 0x489DD6, 0x489DE4, 0x489DE4)
    areas = {}
    for index, name in enumerate(EEP):
        medium = literal(program, read_media[index])
        if literal(program, write_media[index]) != medium:
            raise ValueError(f"{name}: read and write dispatch address mismatch")
        areas[name] = {
            "id": index, "logical_storage": medium,
            "read_case": 0x489EF4 + 2 * program[0x489EF4 + index],
            "write_case": 0x489DB2 + 2 * program[0x489DB2 + index],
            "read_buffer": literal(program, read_ram[index]),
            "write_buffer": literal(program, write_ram[index]),
            "transfer_bytes": OW_SIZE if index < 4 else PAGE,
        }
    return areas


def update_copy_sizes(program):
    """Read the fixed mode-4 page schedule. Only the three scalar operands are tracked."""
    helper = objdump_rows(program[0x46DBB8:0x46DBD0], 0x46DBB8, True)
    operands = {a: args for a, _, _, args in helper}
    if operands[0x46DBC0] != "r2, 0x46dbc8":
        raise ValueError("unexpected OW copy-length branch")
    sizes = {flag: int(operands[pc].split("#")[1])
             for flag, pc in ((0, 0x46DBC8), (1, 0x46DBC2))}
    copies = {}
    # The first range contains the mode-4-only page calls. The second contains
    # the unconditional calls reached after the intervening scalar-field logic.
    for start, end in ((0x46D85C, 0x46DA22), (0x46DA78, 0x46DAF4)):
        instructions = {a: (width, op, args)
                        for a, width, op, args in objdump_rows(program[start:end], start, True)}
        pc, registers, comparison = start, {}, 0
        for _ in range(2048):
            if pc == end:
                break
            width, op, args = instructions[pc]
            pc += width
            dest, _, arg = args.partition(", ")
            if op == "movs":
                registers[dest] = int(arg[1:])
            elif op == "uxth" and arg == "r4":
                registers[dest] = registers[arg] & 0xFFFF
            elif (op, args) == ("adds", "r4, r4, #1"):
                registers["r4"] += 1
            elif op == "cmp" and dest == "r4":
                comparison = registers[dest] - int(arg[1:])
            elif op in ("b.n", "ble.n"):
                if op == "b.n" or comparison <= 0:
                    pc = int(args, 16)
            elif op in ("bl", "b.w") and args == "0x46dbb8":
                page = registers["r1"]
                if page in copies or not 0 <= page < 256:
                    raise ValueError("invalid mode-4 page schedule")
                copies[page] = sizes[registers["r2"]]
            elif (op, args) != ("mov", "r0, r6") and op != "ldmia.w":
                raise ValueError(f"unexpected page schedule instruction at {pc - width:#x}")
        else:
            raise ValueError("unterminated mode-4 page schedule")
    return copies


def adr_uses(program, target):
    """Find Thumb ADR/ADDW/SUBW PC-relative encodings resolving to a string."""
    uses = []
    for pc in range(max(0, target - 4100) & ~1, min(len(program) - 3, target + 4096), 2):
        first, second = ROW.unpack_from(program, pc)
        base = (pc + 4) & ~3
        if first & 0xF800 == 0xA000:
            address = base + 4 * (first & 255)
            width = 2
        elif first & 0xFBFF in (0xF20F, 0xF2AF) and not second & 0x8000:
            imm = ((first & 0x400) << 1) | ((second >> 4) & 0x700) | (second & 255)
            address = base - imm if first & 0x80 else base + imm
            width = 4
        else:
            continue
        if address == target:
            uses.append((pc, width))
    return uses


def name_calls(program, name):
    pattern = name.encode("ascii") + b"\0"
    if program.count(pattern) != 1:
        raise ValueError(f"{name}: expected a single NUL-terminated label")
    offset = program.index(pattern)
    calls = []
    for pc, width in adr_uses(program, offset):
        code = objdump_rows(program[pc:pc + width + 6], pc, True)
        if (len(code) != 3 or not code[0][3].startswith("r1, ") or code[1][2:4] not in
                (("add", "r0, sp, #116"), ("mov", "r0, sp"))
                or code[2][2:4] != ("blx", "0x5a2178")):
            raise ValueError(f"{name}: unresolved name use at {pc:#x}")
        calls.append({"adr": pc, "blx": code[2][0]})
    return {"label": offset, "uses": calls}


def initialized_offset(program, pointer, size):
    """Map initialized working data back through the first program scatter record."""
    source, destination, length, _ = struct.unpack_from("<4I", program, 0xFC)
    if not destination <= pointer <= destination + length - size:
        raise ValueError("pointer outside initialized data")
    return source - PROGRAM_BASE + pointer - destination


def lut_slots(program, ow):
    table = initialized_offset(program, literal(program, 0x43C908), 20)
    banks = struct.unpack_from("<5I", program, table)
    sizes_address = literal(program, 0x43C91E) - PROGRAM_BASE
    sizes = struct.unpack_from("<8H", program, sizes_address)
    record_size = 4 + sum(sizes) * 4
    slots = []
    ow_base = literal(program, 0x489EFC)
    for bank in banks:
        start = bank - ow_base
        if start < 0 or start + 6 * PAGE > len(ow) or record_size > 6 * PAGE - 2:
            raise ValueError("invalid LUT slot bounds")
        region = ow[start:start + 6 * PAGE]
        slots.append({"offset": start, "header_le32": U32.unpack_from(region)[0],
                      "nonzero_sample_words": sum(x != 0 for x, in
                                                  U32.iter_unpack(region[4:record_size])),
                      "padding_bytes": len(region[record_size:-2]),
                      "padding_zero": not any(region[record_size:-2]),
                      "last_page_marker_le16": U16.unpack_from(region, len(region) - 2)[0]})
    return {"pointer_table_program_offset": table, "groups": sizes,
            "sample_words": sum(sizes), "slots": slots}


def display_tables(program, parts, areas):
    table = literal(program, 0x433A7C)
    controllers = initialized_offset(program, literal(program, 0x14310E), 7 * 4)
    bases = struct.unpack_from("<7I", program, controllers)
    result = {}
    for output, displacement, channel in (("LCD", 0, 6), ("EVF", 1336, 4)):
        start = initialized_offset(program, table + displacement, 4)
        fields = []
        counts = {}
        # The driver follows one pointer per iteration until the first null.
        for pos in range(start, len(program) - 3, 4):
            address = U32.unpack_from(program, pos)[0]
            if address == 0:
                break
            for name in ("eep_ow_a", "eep_adj", "eep_fix"):
                offset = address - areas[name]["read_buffer"]
                if 0 <= offset <= len(parts[name]) - 2 and offset % 2 == 0:
                    fields.append({"partition": name, "offset": offset,
                                   "value_le16": U16.unpack_from(parts[name], offset)[0]})
                    counts[name] = counts.get(name, 0) + 1
                    break
            else:
                raise ValueError(f"{output}: pointer outside calibration areas")
        else:
            raise ValueError(f"{output}: unterminated display table")
        result[output] = {"pointer_table_program_offset": start, "channel": channel,
                          "controller_base": bases[channel], "counts_by_source": counts,
                          "pointer_table_sha256": sha256(program[start:pos + 4]),
                          "halfwords_in_order": fields}
    return result


def fix_preservation_rules(program, fix_base):
    """Follow the five adjacent name branches to their mask, size and media literals."""
    rules = {}
    for label_pc, call_pc in zip(range(0x28D310, 0x28D342, 10), range(0x28D3B8, 0x28D3EC, 12)):
        adr = U16.unpack_from(program, label_pc)[0]
        label = ((label_pc + 4) & ~3) + (adr & 255) * 4
        name = program[label:program.index(b"\0", label)].decode("ascii")
        _, _, op, target = objdump_rows(program[call_pc:call_pc + 4], call_pc, True)[0]
        if adr & 0xFF00 != 0xA100 or op != "bl":
            raise ValueError("unexpected FIX updater dispatch")
        helper = int(target, 16)
        code = {pc: (op, args) for pc, _, op, args in
                objdump_rows(program[helper:helper + 34], helper, True)}
        if (code[helper + 8] != ("ldrb", "r3, [r3, #24]") or
                code[helper + 12][0] not in ("bmi.n", "bne.n") or
                code[helper + 30] != ("b.w", "0x147b8c")):
            raise ValueError("unexpected FIX mask or media read branch")
        rules[name] = {
            "helper_offset": helper, "mask_offset": literal(program, helper) + 24 - fix_base,
            "skip_if_bit_set": 31 - int(code[helper + 10][1].split("#")[1]),
            "required_bytes": int(code[helper + 4][1].split("#")[1]),
            "logical_storage": literal(program, helper + 28),
        }
    return rules


def overlay_observations(parts, entries):
    report = {}
    spans = {"postboot1": ((0xAB124, 0xAB128), (0xAB184, 0xAB188)),
             "postboot3": ((0x24C62E, 0x24C63C), (0x24C852, 0x24C860)),
             "postboot5": ((0x63794, 0x637A4), (0x6385C, 0x63862), (0x638C2, 0x638CC))}
    for name in HOST[1:]:
        data = parts[name]
        if data[:4] != b"LOAD":
            raise ValueError(f"{name}: missing LOAD header")
        # Reachable veneers in postboot1, the service formatter in 3, and its
        # working-buffer selection in 5. Overlays 2 and 4 end at their headers.
        extent = len(data.rstrip(b"\xff"))
        base = PROGRAM_BASE + entries[name]["member_offset"] - entries["program"]["member_offset"]
        report[name] = {
            "bytes": len(data), "non_ff_extent": extent, "link_base": base,
            "eeprom_name_counts": {n: data.count(n.encode() + b"\0") for n in EEP},
            "instructions": [{"offset": pc - base, "op": op, "args": args}
                             for start, end in spans.get(name, ())
                             for pc, _, op, args in objdump_rows(data[start:end], base + start, True)],
        }
    return report


def analyze(firmware=None, *, key_file=DEFAULT_KEY_FILE):
    meta, entries, parts = read_sample(firmware, key_file=key_file)
    program = parts["program"]
    table, rows = marker_table(program)
    areas = area_transfers(program)
    ow_offset = areas["eep_ow_a"]["read_buffer"] - PROGRAM_BASE
    lut = lut_slots(program, program[ow_offset:ow_offset + OW_SIZE])
    layouts = {name: page_layout(parts[name]) for name in EEP}
    banks = {}
    for name in EEP:
        layout = layouts[name]
        layout["member_offset"] = entries[name]["member_offset"]
        layout["descriptor_p14"] = entries[name]["p14"]
        if name in EEP[:4]:
            start = areas[name]["read_buffer"] - PROGRAM_BASE
            reference = program[start:start + OW_SIZE]
            layout["embedded_offset"] = start
            layout["embedded_equal"] = parts[name] == reference
            if not layout["embedded_equal"]:
                raise ValueError(f"{name}: embedded copy mismatch")
            if name in EEP[:2]:
                banks[name] = audit_release_ow(parts[name], reference, rows, lut)
                if not banks[name]["native_bank_valid"]:
                    raise ValueError(f"{name}: stock marker mismatch")
    fixed, adj = parts["eep_fix"], parts["eep_adj"]
    return {
        "source": {"member_sha256": meta["member_sha256"], "outer_crc32": meta["outer_crc32"],
                   "verified_plaintext_segments": len(entries)},
        "native_comparison": {
            "program_offset": CHECK, "instructions": objdump_rows(CHECK_CODE, CHECK, True),
            "table_offset": table, "entries": len(rows),
            "table_sha256": sha256(program[table:table + len(rows) * ROW.size]),
        },
        "ow": banks, "layout": layouts, "transfers": areas,
        "mode4_ow_copy_bytes_by_page": update_copy_sizes(program),
        "selection": selection_report(program, parts, rows, areas),
        "act_consumers": act_consumers(parts, entries),
        "mirrors_equal": {"ow": parts[EEP[0]] == parts[EEP[1]],
                          "act": parts[EEP[4]] == parts[EEP[5]]},
        "name_comparisons": {n: name_calls(program, n) for n in EEP},
        "lut": lut,
        "display_serial": display_tables(program, parts, areas),
        "adj_populated_halfwords": {offset: value for offset, (value,) in
                                    zip(range(0, len(adj), 2), U16.iter_unpack(adj)) if value},
        "fix_lut16": {offset: struct.unpack_from("<16H", fixed, offset)
                      for offset in (0x200, 0x220, 0x240, 0x260)},
        "fix_usbcharge_comparison_mode": U16.unpack_from(fixed, 0x18008)[0],
        "fix_preservation_mask": fixed[0x18018],
        "fix_preservation_rules": fix_preservation_rules(program, areas["eep_fix"]["read_buffer"]),
        "fix_identifiers": {offset: fixed[offset:offset + 16].split(b"\0")[0].decode("ascii")
                            for offset in (0x1C000, 0x1C020, 0x1C040)},
        "overlays": overlay_observations(parts, entries), "hardware": "NOT_RUN",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path, nargs="?", help="stock MC892 V2.40 UPD ZIP")
    args = parser.parse_args()
    try:
        result = analyze(args.firmware)
    except (OSError, BadZipFile, ValueError, EOFError, struct.error) as exc:
        parser.exit(1, f"EEPROM audit failed: {exc}\n")
    print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    main()
