"""Verify the read-only DC-S1 MC892 V2.40 evidence registry against the update ZIP."""

import argparse
import binascii
from collections import Counter
from functools import lru_cache
from itertools import combinations
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from inspect_container import BASE, ENTRY, TABLE, ascii_field, decoder, load, read_key, sha256


ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "registry/mc892_v24.json"
FIRMWARE = (
    ROOT / "firmware/S1___V24.zip",
    Path("/home/user/github-project/lumix/s1/lumix-s1/firmware/S1___V24.zip"),
)
KEY_FILE = Path("/home/user/github-project/lumix/S1/S1-key.txt")
BIN_SHA256 = "1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd"
BIN_SIZE = 90226176
EEP = ("eep_ow_a", "eep_ow_b", "eep_adj", "eep_fix", "eep_act_a", "eep_act_b")
MIRRORS = (("eep_ow_a", "eep_ow_b"), ("eep_act_a", "eep_act_b"))
MODELS = ("hm_d_nw", "hm_d_nw_sng")
POSTBOOT = tuple(f"postboot{i}" for i in range(1, 6))
FAMILIES = {
    "APU0": ("apu0_data_i", "apu0_data_e", "apu0_code_i", "apu0_code_e"),
    "LNS FPGA": ("lns_fpga",),
    "USBCHARGE": ("usbcharge",),
    "IPU": ("ipu_data", "ipu_code"),
    "RC": ("rc_data", "rc_code"),
    "NR": ("nr_data", "nr_code"),
    "HM": ("hm_c_prog", "hm_d_prog", "hm_c_ddr", "hm_d_ddr", *MODELS),
    "HR": ("hr_c_prog", "hr_d_prog", "hr_c_ddr"),
}
MEASURED = {"program", "dtb", "osdover", "usbcharge", *POSTBOOT, *EEP, *MODELS}
API_NAME = re.compile(rb"(?<=\0)((?:egl|vg|vgu)[A-Z][A-Za-z0-9_]{1,78})\0")
LAYER = re.compile(rb"\x1c\0\0\0([\x02-\x40])\0\0\0([A-Za-z][A-Za-z0-9_/.-]{0,62})\0")
PROGRAM_BASE = 0x00130000
HOST = ("program", *POSTBOOT)
MICROCODE = ("ipu_code", "rc_code", "nr_code", "hm_c_prog", "hr_c_prog")
QUERIES = ("eglGetError", "eglQueryAPI")
UI_LABELS = ("uiTSK", "uiALM", "uiCYC", "uiMPL")
PROGRAM_ROUTINES = (*UI_LABELS, "AVIO_ReadLUTFile", "line_scanner")
STATIC_GROUPS = ("program_symbols", "section_layout", "ow_trailers", "host_evidence", "microcode_prefix")
OW_FIRST_TAILS = bytes.fromhex("e3a5f224277f")


class ProbeError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ProbeError(message)


def firmware_path():
    return next((path for path in FIRMWARE if path.is_file()), FIRMWARE[0])


def unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, "duplicate JSON field")
        obj[key] = value
    return obj


def read_registry(path=REGISTRY):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)


def check_fields(obj, names, label):
    require(isinstance(obj, dict) and set(obj) == set(names.split()), f"{label}: fields mismatch")


def uint(value):
    return type(value) is int and value >= 0


def span(offset, length, size, label):
    require(uint(offset) and uint(length) and length > 0 and offset + length <= size,
            f"{label}: invalid byte interval")


def anchor_payload(anchor):
    kind = anchor["kind"]
    if kind == "text":
        require(anchor["encoding"] in ("ascii", "utf-16-le") and type(anchor["text"]) is str,
                "invalid text anchor")
        return anchor["text"].encode(anchor["encoding"])
    if kind == "fill":
        require(uint(anchor["octet"]) and anchor["octet"] <= 255, "invalid fill octet")
        return bytes([anchor["octet"]])
    value = anchor["hex"]
    require(type(value) is str and re.fullmatch(r"(?:[0-9a-f]{2})+", value), "invalid anchor hex")
    return bytes.fromhex(value)


def check_claim(claim, known_ids, label):
    check_fields(claim, "evidence value basis", label)
    level = claim["evidence"]
    require(level in ("INFERRED", "UNKNOWN"), f"{label}: invalid interpretation level")
    require((claim["value"] is None) == (level == "UNKNOWN"), f"{label}: value and level disagree")
    if level == "INFERRED":
        require(type(claim["value"]) is str and claim["value"].strip(), f"{label}: expected textual interpretation")
    refs = claim["basis"]
    require(isinstance(refs, list) and all(isinstance(ref, str) and ref in known_ids for ref in refs),
            f"{label}: invalid evidence reference")
    require(level == "UNKNOWN" or bool(refs), f"{label}: interpretation needs evidence")


def validate_registry(reg):
    version = reg.get("schema_version") if isinstance(reg, dict) else None
    require(type(version) is int and version in (1, 2, 3), "unsupported schema")
    fields = "schema_version scope target partitions anchors observations mirrors coprocessors runtime"
    check_fields(reg, fields + (" static_analysis" if version >= 2 else ""), "registry")
    require(reg["scope"] == "offline_update_image", "invalid registry scope")
    compare(dict(model="DC-S1", container="MC892", version_bcd="0240", member="S1___V24.bin",
                 bin_size=BIN_SIZE, bin_sha256=BIN_SHA256, outer_crc32="48830b6a", evidence="INFERRED"),
            reg["target"], "target")

    parts = reg["partitions"]
    require(isinstance(parts, list) and len(parts) == 53, "expected 53 partitions")
    sizes = {}
    cursor = None
    for index, part in enumerate(parts):
        check_fields(part, "index name bin_offset size flag sha256 evidence", "partition")
        name = part["name"]
        require(type(name) is str and re.fullmatch(r"[a-z][a-z0-9_]{0,11}", name) and name not in sizes,
                "invalid or duplicate partition name")
        require(uint(part["index"]) and part["index"] == index and part["evidence"] == "INFERRED",
                f"{name}: index or level mismatch")
        pos, size, flag = part["bin_offset"], part["size"], part["flag"]
        if cursor is None:
            require(uint(pos) and pos >= TABLE + len(parts) * ENTRY.size, "descriptor table overlap")
            cursor = pos
        require(uint(pos) and uint(size) and pos == cursor and pos + size <= BIN_SIZE,
                f"{name}: partition bounds")
        require(type(flag) is int and flag in (2, 3) and (flag == 2 or size % 16 == 0),
                f"{name}: invalid storage flag or alignment")
        require(type(part["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", part["sha256"]),
                f"{name}: invalid SHA-256")
        sizes[name] = size
        cursor += size
    require(cursor == BIN_SIZE, "partition coverage mismatch")

    anchors = reg["anchors"]
    require(isinstance(anchors, list), "anchors must be a list")
    ids, covered = set(), set()
    extra = {"bytes": "hex", "text": "encoding text", "fill": "length octet", "thumb_movs": "hex asm"}
    for anchor in anchors:
        kind = anchor.get("kind") if isinstance(anchor, dict) else ""
        require(isinstance(kind, str) and kind in extra, "invalid anchor kind")
        check_fields(anchor, "id partition offset kind evidence " + extra[kind], "anchor")
        aid, part = anchor["id"], anchor["partition"]
        require(type(aid) is str and re.fullmatch(r"[a-z][a-z0-9_.]{0,70}", aid) and aid not in ids,
                "invalid or duplicate anchor id")
        require(not aid.startswith(("observation.", "partition.")), "reserved anchor namespace")
        require(type(part) is str and part in sizes, f"{aid}: unknown partition")
        ids.add(aid)
        covered.add(part)
        require(anchor["evidence"] == ("DISASM_VERIFIED" if kind == "thumb_movs" else "INFERRED"),
                f"{aid}: invalid anchor evidence")
        payload = anchor_payload(anchor)
        length = anchor["length"] if kind == "fill" else len(payload)
        span(anchor["offset"], length, sizes[part], aid)
        if kind == "thumb_movs":
            require(part == "usbcharge" and anchor["offset"] % 2 == 0 and len(payload) == 2
                    and type(anchor["asm"]) is str, f"{aid}: invalid Thumb anchor")

    families = {part: family for family, members in FAMILIES.items() for part in members}
    required_parts = set(families) | set(EEP) | {"program", "postboot1", "postboot3", "postboot5",
                                                 "osdover", "dtb"}
    require(required_parts <= covered, "mandatory partition anchor coverage mismatch")
    require(set(list(sizes)[32:]) == set(families), "dedicated payload inventory mismatch")
    require(isinstance(reg["observations"], dict) and set(reg["observations"]) == MEASURED,
            "observation coverage mismatch")
    for part, obs in reg["observations"].items():
        check_fields(obs, "evidence value", part)
        require(obs["evidence"] == "INFERRED" and isinstance(obs["value"], dict), f"{part}: observation level")
    require(reg["mirrors"] == [list(pair) for pair in MIRRORS], "EEPROM mirror coverage mismatch")
    ids.update("partition." + name for name in sizes)
    ids.update("observation." + name for name in MEASURED)
    coprocs = reg["coprocessors"]
    require(isinstance(coprocs, dict) and set(coprocs) == set(families), "coprocessor coverage mismatch")
    for part, family in families.items():
        item = coprocs[part]
        check_fields(item, "family evidence byte_counts payload architecture", part)
        require(item["family"] == family and item["evidence"] == "INFERRED", f"{part}: family mismatch")
        counts = item["byte_counts"]
        check_fields(counts, "zero ff", part + ".byte_counts")
        require(all(uint(v) for v in counts.values()) and sum(counts.values()) <= sizes[part],
                f"{part}: invalid byte counts")
        check_claim(item["payload"], ids, part + ".payload")
        check_claim(item["architecture"], ids, part + ".architecture")
    runtime = reg["runtime"]
    require(isinstance(runtime, dict) and {"task_count", "rtos_va_low", "rtos_va_high", "companion_7b",
            "framebuffer_format", "eeprom_inner_checksum", "lut_application"} <= set(runtime),
            "runtime fields missing")
    for name, claim in runtime.items():
        check_claim(claim, ids, name)
    if version >= 2:
        audit = reg["static_analysis"]
        check_fields(audit, " ".join(STATIC_GROUPS), "static_analysis")
        check_fields(audit["host_evidence"], " ".join(HOST), "host_evidence")
        check_fields(audit["section_layout"], "program postboot3", "section_layout")
        for group in (*audit["host_evidence"].values(), *audit["section_layout"].values(),
                      audit["program_symbols"], audit["ow_trailers"], audit["microcode_prefix"]):
            require(isinstance(group, dict) and group.get("evidence") == "INFERRED", "static observation evidence")
        prefix = audit["microcode_prefix"]
        require(prefix.get("members") == list(MICROCODE) and uint(prefix.get("common_bytes"))
                and 16 <= prefix["common_bytes"] <= min(sizes[n] for n in MICROCODE), "microcode prefix bounds")
        require(audit["ow_trailers"].get("native_rule") == {"evidence": "UNKNOWN", "value": None},
                "OW: unsupported native rule")
        require(audit["ow_trailers"].get("first_three_trailers_hex") == OW_FIRST_TAILS.hex(),
                "OW: host search pattern differs from the page trailers")
        for layout in audit["section_layout"].values():
            require(all(layout.get(key) == {"evidence": "UNKNOWN", "value": None}
                        for key in ("named_data_range", "named_bss_range")), "unsupported named section range")
        symbols = audit["program_symbols"]
        require(isinstance(symbols, dict) and isinstance(symbols.get("queries"), dict),
                "program_symbols: missing queries")
        check_fields(symbols["queries"], " ".join(QUERIES), "graphics queries")
        for name, item in symbols["queries"].items():
            require(isinstance(item, dict) and item.get("evidence") == "DISASM_VERIFIED", f"{name}: evidence")
            start, end = item.get("file_start"), item.get("file_end")
            require(uint(start) and uint(end), f"{name}: query interval")
            span(start, end-start, sizes["program"], name)
            require(item.get("link_start") == PROGRAM_BASE+start and item.get("link_end") == PROGRAM_BASE+end,
                    f"{name}: link/file coordinate mismatch")
            require(re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256", ""))), f"{name}: invalid code digest")
        if version == 3:
            text_offsets = reg["observations"]["program"]["value"].get("graphics_name_offsets")
            require(isinstance(text_offsets, dict), "program: missing graphics name offsets")
            validate_review(audit, sizes, text_offsets)


def validate_graphics(tables, size, text_offsets):
    require(isinstance(tables, list) and len(tables) == 2, "review: graphics table coverage")
    all_names, entries = set(), set()
    last_end = 0
    for table, prefix, count in zip(tables, ("egl", "vg"), (36, 7)):
        check_fields(table, "evidence family file_start record_size records records_sha256", "graphics table")
        require(table["evidence"] == "INFERRED" and table["family"] == prefix and uint(table["record_size"])
                and table["record_size"] == 8 and isinstance(table["records"], list)
                and len(table["records"]) == count, "graphics table: records")
        span(table["file_start"], 8*count, size, "graphics table")
        require(table["file_start"] % 4 == 0 and table["file_start"] >= last_end, "graphics table: layout")
        last_end = table["file_start"] + 8*count
        require(re.fullmatch(r"[0-9a-f]{64}", str(table["records_sha256"])), "graphics table: SHA-256")
        for i, item in enumerate(table["records"]):
            check_fields(item, "evidence name record_offset name_pointer thumb_pointer link_va file_offset first_instruction", "graphics record")
            name, offset = item["name"], item["file_offset"]
            require(isinstance(name, str) and name.startswith(prefix) and name in text_offsets
                    and name not in all_names, "graphics record: name")
            all_names.add(name)
            require(uint(item["name_pointer"]) and text_offsets[name] == [item["name_pointer"]-PROGRAM_BASE],
                    f"{name}: name pointer")
            span(item["name_pointer"]-PROGRAM_BASE, len(name)+1, size, name)
            require(item["evidence"] == "INFERRED" and uint(offset) and offset % 2 == 0 and offset not in entries
                    and uint(item["record_offset"]) and item["record_offset"] == table["file_start"]+8*i
                    and uint(item["link_va"]) and item["link_va"] == PROGRAM_BASE+offset
                    and uint(item["thumb_pointer"]) and item["thumb_pointer"] == item["link_va"]+1,
                    f"{name}: graphics record coordinates")
            entries.add(offset)
            ins = item["first_instruction"]
            check_fields(ins, "evidence hex mnemonic", name)
            require(ins["evidence"] == "DISASM_VERIFIED" and isinstance(ins["hex"], str)
                    and re.fullmatch(r"(?:[0-9a-f]{4}){1,2}", ins["hex"])
                    and isinstance(ins["mnemonic"], str) and bool(ins["mnemonic"]), f"{name}: first instruction")
            span(offset, len(ins["hex"])//2, size, name)
    require(all_names == set(text_offsets) and len(entries) == 43, "graphics table: coverage")


def validate_review(audit, sizes, text_offsets):
    postboot3 = audit["host_evidence"]["postboot3"]
    for part, layout in audit["section_layout"].items():
        tail = layout.get("trailing_ff")
        check_fields(tail, "evidence file_start file_end length previous_octet", part + ".trailing_ff")
        start, end, length = tail["file_start"], tail["file_end"], tail["length"]
        require(tail["evidence"] == "INFERRED" and uint(start) and uint(end) and uint(length)
                and start <= end == sizes[part] == layout["bytes"] and length == end-start
                and layout["ends_in_ff"] is (length > 0), f"{part}: trailing FF interval")
        prior = tail["previous_octet"]
        require((start == 0 and prior is None) or (start > 0 and uint(prior) and prior < 255),
                f"{part}: trailing FF predecessor")
    review = audit["program_symbols"].get("review")
    check_fields(review, "graphics_tables routines literal_uses file_formats", "review")
    validate_graphics(review["graphics_tables"], sizes["program"], text_offsets)
    check_fields(review["routines"], " ".join(PROGRAM_ROUTINES), "program routines")
    for name, routine in review["routines"].items():
        validate_routine(routine, sizes["program"], name)
    validate_routine(postboot3.get("file_mask_routine"), sizes["postboot3"], "vlt_mask")
    check_fields(review["literal_uses"], " ".join((*UI_LABELS, "avio_diagnostic", "dimension_format", "rgb_format")),
                 "program literal uses")
    check_fields(review["file_formats"], "evidence size_fields size_choices rgb_fields rgb_upper_clamp clamped_channels same_scan_helper downstream",
                 "file formats")
    fmt = review["file_formats"]
    require(fmt["evidence"] == "DISASM_VERIFIED" and type(fmt["same_scan_helper"]) is bool
            and all(uint(fmt[key]) for key in ("size_fields", "rgb_fields", "rgb_upper_clamp", "clamped_channels"))
            and isinstance(fmt["size_choices"], list) and len(fmt["size_choices"]) == 2
            and all(uint(v) for v in fmt["size_choices"]), "file formats: evidence or field types")
    check_fields(fmt["downstream"], "line_scanner formatted_scan coordinate_lookup", "LUT call targets")
    for name, item in fmt["downstream"].items():
        check_fields(item, "evidence target_file_offset calls", name)
        span(item["target_file_offset"], 2, sizes["program"], name)
        require(item["evidence"] == "DISASM_VERIFIED" and uint(item["calls"]) and item["calls"] > 0,
                f"{name}: LUT call evidence")
    check_fields(postboot3.get("file_mask_uses"), "vlt_mask", "postboot3 file mask")
    uses = {**review["literal_uses"], **postboot3["file_mask_uses"]}
    for name, use in uses.items():
        check_fields(use, "evidence text thumb16_candidates decoded_register uses_with_register reference_offset literal_offset instruction_hex", "literal operand")
        require(use["evidence"] == "DISASM_VERIFIED" and uint(use["thumb16_candidates"])
                and uint(use["uses_with_register"]) and use["uses_with_register"] == 1
                and use["thumb16_candidates"] >= 1 and type(use["text"]) is str and use["text"].endswith("\0")
                and use["decoded_register"] == ("r2" if name == "vlt_mask" else "r1"), "literal operand: evidence")
        limit = sizes["postboot3" if name == "vlt_mask" else "program"]
        span(use["reference_offset"], 2, limit, "literal reference")
        span(use["literal_offset"], len(use["text"]), limit, "literal text")
        require(use["reference_offset"] % 2 == 0 and re.fullmatch(r"[0-9a-f]{4}", str(use["instruction_hex"])),
                "literal operand: instruction")
        imm, high = bytes.fromhex(use["instruction_hex"])
        require(high == 0xa0 + int(use["decoded_register"][1:]) and
                ((use["reference_offset"]+4) & ~3) + 4*imm == use["literal_offset"],
                "literal operand: PC-relative coordinates")


def validate_routine(routine, size, name):
    check_fields(routine, "evidence entry_offset code_ranges direct_calls reachable_instructions return_sites", name)
    require(routine["evidence"] == "DISASM_VERIFIED" and uint(routine["entry_offset"])
            and all(uint(routine[k]) and routine[k] > 0 for k in ("reachable_instructions", "return_sites")),
            f"{name}: routine evidence")
    regions = routine["code_ranges"]
    require(isinstance(regions, list) and regions, f"{name}: missing code ranges")
    prev_end, entry_in_range = 0, False
    for region in regions:
        check_fields(region, "file_start file_end sha256", name)
        start, end = region["file_start"], region["file_end"]
        require(uint(start) and uint(end) and prev_end <= start and start % 2 == end % 2 == 0,
                f"{name}: code range ordering or alignment")
        span(start, end-start, size, name)
        require(re.fullmatch(r"[0-9a-f]{64}", str(region["sha256"])), f"{name}: code digest")
        prev_end = end
        entry_in_range |= routine["entry_offset"] == start
    require(entry_in_range, f"{name}: entry must begin a code range")
    calls = routine["direct_calls"]
    require(isinstance(calls, list), f"{name}: call groups")
    sites = set()
    for group in calls:
        check_fields(group, "target_file_offset call_offsets", name)
        target, offsets = group["target_file_offset"], group["call_offsets"]
        if target is not None:
            span(target, 2, size, name)
            require(target % 2 == 0, f"{name}: call target alignment")
        require(isinstance(offsets, list) and offsets, f"{name}: call offsets")
        for offset in offsets:
            require(uint(offset) and offset % 2 == 0 and offset not in sites and any(
                r["file_start"] <= offset <= r["file_end"]-4 for r in regions), f"{name}: call site outside code")
            sites.add(offset)


def check_anchor(plain, anchor):
    aid, start, kind = anchor["id"], anchor["offset"], anchor["kind"]
    wanted = anchor_payload(anchor)
    size = anchor["length"] if kind == "fill" else len(wanted)
    span(start, size, len(plain), aid)
    if kind == "fill":
        if plain.count(wanted, start, start + size) == size:
            return
        delta = next(i for i in range(size) if plain[start+i] != wanted[0])
    else:
        actual = plain[start:start+size]
        if actual == wanted:
            if kind == "thumb_movs":
                word = int.from_bytes(actual, "little")
                asm = f"movs r{(word >> 8) & 7}, #{word & 255}"
                require(word >> 11 == 4 and anchor["asm"] == asm, f"{aid}: Thumb MOVS decode mismatch")
            return
        delta = next(i for i in range(size) if actual[i] != wanted[i])
    raise ProbeError(f"{aid}: {kind} mismatch at {anchor['partition']}+0x{start+delta:x}")


def cdnn_model(data):
    require(len(data) >= 0x130 and data.startswith(b"CDNN"), "CDNN: truncated or invalid header")
    graph = 0x100
    size, = struct.unpack_from("<I", data, graph + 0x14)
    span(graph, size, len(data), "CDNN graph")
    require(size >= 0x30, "CDNN: truncated graph header")
    classes = []
    for start in range(0x20, graph, 32):
        slot = data[start:start+32]
        label, nul, rest = slot.partition(b"\0")
        require(nul and not any(rest) and re.fullmatch(rb"[A-Za-z0-9_]*", label), "CDNN: invalid class slot")
        classes.append(label.decode("ascii") or None)
    count, = struct.unpack_from("<H", data, 0x10)
    require(classes[0] == "__background__" and count == sum(v is not None for v in classes[1:]),
            "CDNN: foreground count mismatch")
    name_size, = struct.unpack_from("<I", data, graph + 0x1c)
    span(graph+0x20, name_size+4, graph+size, "CDNN network name and layer count")
    name = data[graph+0x20:graph+0x20+name_size]
    require(re.fullmatch(rb"[A-Za-z0-9_-]+\0", name), "CDNN: invalid network name")
    target = data[graph+4:graph+16]
    require(re.fullmatch(rb"XM4\0+", target), "CDNN: target label mismatch")
    count_pos = graph + 0x20 + name_size
    declared_layers, = struct.unpack_from("<I", data, count_pos)
    layers = {}
    for match in LAYER.finditer(data, count_pos + 4, graph + size):
        label = match[2].decode("ascii")
        require(match[1][0] == len(label)+1 and label not in layers, "CDNN: invalid layer name record")
        layers[label] = match.start(2)
    require(len(layers) == declared_layers and declared_layers > 0, "CDNN: layer count mismatch")
    return dict(network=name[:-1].decode("ascii"), target="XM4", class_slots=classes, foreground_count=count,
                graph_offset=graph, graph_bytes=size, layer_count=declared_layers, layer_name_offsets=layers)


def calibration_pages(data):
    require(data and len(data) % 512 == 0, "EEPROM: incomplete 512-byte page")
    empty_trailers = Counter()
    trailers = bytearray()
    zero_pages = ff_pages = 0
    for pos in range(0, len(data), 512):
        page = data[pos:pos+512]
        tail = page[-2:]
        trailers.extend(tail)
        if not any(page[:-2]):
            empty_trailers[tail] += 1
            zero_pages += tail == b"\0\0"
        ff_pages += page.count(255) == 512
    return dict(page_bytes=512, pages=len(data)//512, nonzero_bytes=len(data)-data.count(0),
                leading_zero_bytes=len(data)-len(data.lstrip(b"\0")),
                trailing_zero_bytes=len(data)-len(data.rstrip(b"\0")),
                zero_pages=zero_pages, ff_pages=ff_pages, zero_body_pages=empty_trailers.total(),
                unique_trailers_on_zero_bodies=len(empty_trailers), page_trailers_sha256=sha256(trailers))


# Model parameters are polynomial, reflected processing, initial register, final XOR and check("123456789").
CRC16_MODELS = {
    "XMODEM":   (0x1021, False, 0,      0,      0x31c3),
    "IBM-3740": (0x1021, False, 0xffff, 0,      0x29b1),
    "ARC":      (0x8005, True,  0,      0,      0xbb3d),
    "MODBUS":   (0x8005, True,  0xffff, 0,      0x4b37),
    "KERMIT":   (0x1021, True,  0,      0,      0x2189),
    "IBM-SDLC": (0x1021, True,  0xffff, 0xffff, 0x906e),
}


@lru_cache(maxsize=2)
def reflected_table(poly):
    reversed_poly = int(f"{poly:016b}"[::-1], 2)
    table = []
    for value in range(256):
        for _ in range(8):
            value = (value >> 1) ^ (reversed_poly if value & 1 else 0)
        table.append(value)
    return table


def candidate_crc(data, model):
    poly, reflected, value, final_xor, _ = CRC16_MODELS[model]
    if reflected:
        table = reflected_table(poly)
        for octet in data:
            value = (value >> 8) ^ table[(value ^ octet) & 255]
    else:
        value = binascii.crc_hqx(data, value)
    return value ^ final_xor


def ow_trailers(data):
    require(len(data) == 256*512, "OW: expected 256 complete pages")
    pages = [data[i:i+512] for i in range(0, len(data), 512)]
    blank = [not any(page[:-2]) for page in pages]
    tags = [int.from_bytes(page[-2:], "little") for page in pages]
    matrix = {}
    for name, (poly, reflect, init, xorout, check) in CRC16_MODELS.items():
        require(candidate_crc(b"123456789", name) == check, f"{name}: CRC test vector mismatch")
        counts = {mode: {order: {"zero_body": 0, "nonzero_body": 0} for order in ("little", "big")}
                  for mode in ("body", "index_le16_then_body", "body_then_index_le16")}
        for i, page in enumerate(pages):
            body, index = page[:-2], struct.pack("<H", i)
            for mode, message in (("body", body), ("index_le16_then_body", index+body),
                                  ("body_then_index_le16", body+index)):
                crc = candidate_crc(message, name)
                for order in ("little", "big"):
                    if crc == int.from_bytes(page[-2:], order):
                        counts[mode][order]["zero_body" if blank[i] else "nonzero_body"] += 1
        matrix[name] = dict(polynomial=poly, reflected=reflect, init=init, xorout=xorout,
                            check_123456789=check, matches=counts)

    # In an affine map f of raw page-index bits, each two-bit face has XOR sum zero.
    faces = dict(zero_body=0, zero_body_violations=0, nonzero_tags=0, nonzero_tag_violations=0)
    for first, second in combinations((1 << j for j in range(8)), 2):
        for i in range(256):
            if i & (first | second):
                continue
            group = (i, i | first, i | second, i | first | second)
            if all(blank[j] for j in group):
                a, b, c, d = (tags[j] for j in group)
                violation = bool(a ^ b ^ c ^ d)
                faces["zero_body"] += 1
                faces["zero_body_violations"] += violation
                if all((a, b, c, d)):
                    faces["nonzero_tags"] += 1
                    faces["nonzero_tag_violations"] += violation
    witness = (0, 1, 4, 5)
    return dict(evidence="INFERRED", pages=len(pages), zero_body_pages=sum(blank), models=matrix,
                first_three_trailers_hex=b"".join(page[-2:] for page in pages[:3]).hex(),
                binary_index_faces=faces, witness_pages=list(witness), witness_tags_le16=[tags[i] for i in witness],
                witness_all_zero_bodies=all(blank[i] for i in witness), witness_all_nonzero_tags=all(tags[i] for i in witness),
                witness_xor_le16=tags[0] ^ tags[1] ^ tags[4] ^ tags[5], native_rule={"evidence": "UNKNOWN", "value": None})


def shared_microcode_prefix(payloads):
    require(set(payloads) == set(MICROCODE) and min(map(len, payloads.values())) >= 16,
            "microcode: incomplete prefix comparison")
    low, high = min(payloads.values()), max(payloads.values())
    end = next((i for i, (a, b) in enumerate(zip(low, high)) if a != b), min(map(len, payloads.values())))
    require(end >= 16, "microcode: first 16 bytes disagree")
    head = low[:16]
    return dict(evidence="INFERRED", members=list(MICROCODE), common_bytes=end, common_sha256=sha256(low[:end]),
                first_16_le32=list(struct.unpack("<4I", head)),
                next_octet={name: buf[end] if end < len(buf) else None for name, buf in payloads.items()},
                aligned_header_occurrences={name: sum(buf.startswith(head, i) for i in range(0, len(buf)-15, 16))
                                            for name, buf in payloads.items()},
                isa={"evidence": "UNKNOWN", "value": None})


def host_evidence(data):
    require(len(data) % 4 == 0, "host evidence: incomplete u32")
    upper = data[3::4]
    low_bytes = Counter(data[4*m.start()+2] for m in re.finditer(rb"\x7c", upper))
    markers = ("USBCHARGE", "usbcharge", "USB micon firm addr mismatch.", "Lens FPGA firm addr mismatch.",
               "LENSFPGA", "CDU_CH", "VclCduJpegControlDec::", "VclCduJpegControlEnc::",
               "VCL_DEVICE_INFO_CDU", "JPU", "LLC_EEPROMWRITE_ERROR", "EEPROM DATA INFORMATION")
    return dict(evidence="INFERRED", aligned_words=len(upper), msb_7b=upper.count(0x7b),
                upper_7c15=low_bytes[0x15], upper_7c16=low_bytes[0x16],
                adjacent_ow_trailers=data.count(OW_FIRST_TAILS),
                adjacent_ow_trailers_swapped=data.count(b"".join(OW_FIRST_TAILS[i:i+2][::-1] for i in (0, 2, 4))),
                ascii_occurrences={s: data.count(s.encode("ascii")) for s in markers})


def section_layout(data, *, review=False):
    require(data, "section layout: empty segment")
    result = dict(evidence="INFERRED", bytes=len(data), starts_with_elf=data.startswith(b"\x7fELF"),
                  starts_with_load=data.startswith(b"LOAD"), ends_in_ff=data[-1] == 255,
                  section_name_counts={s: data.count(s.encode()+b"\0") for s in (".data", ".bss", ".shstrtab")},
                  named_data_range={"evidence": "UNKNOWN", "value": None},
                  named_bss_range={"evidence": "UNKNOWN", "value": None})
    if review:
        start = len(data.rstrip(b"\xff"))
        result["trailing_ff"] = dict(evidence="INFERRED", file_start=start, file_end=len(data),
                                     length=len(data)-start, previous_octet=data[start-1] if start else None)
    return result


def objdump_rows(raw, address, thumb):
    """Feed a bounded excerpt to GNU objdump through an anonymous Linux memory file."""
    require(hasattr(os, "memfd_create"), "static disassembly requires Linux anonymous memory files")
    with os.fdopen(os.memfd_create("mc892-disasm", os.MFD_CLOEXEC), "w+b") as stream:
        stream.write(raw)
        stream.flush()
        fd = stream.fileno()
        cmd = ["/usr/bin/arm-none-eabi-objdump", "-D", "-z", "-EL", "-b", "binary", "-m", "arm",
               f"--adjust-vma={address}"]
        if thumb:
            cmd.extend(("-M", "force-thumb"))
        proc = subprocess.run([*cmd, f"/proc/self/fd/{fd}"], pass_fds=(fd,), capture_output=True,
                              env={**os.environ, "LC_ALL": "C"}, text=True)
    require(proc.returncode == 0, "GNU ARM objdump failed")
    rows = []
    for line in proc.stdout.splitlines():
        fields = line.strip().split("\t")
        if len(fields) >= 3 and re.fullmatch(r"[0-9a-f]+:", fields[0]):
            width = len(fields[1].strip().replace(" ", "")) // 2
            args = fields[3].split("@")[0].strip() if len(fields) >= 4 else ""
            rows.append((int(fields[0][:-1], 16), width, fields[2].strip(), args))
    return rows


def query_function(data, tagged):
    # The two v2 query routines each have a 28-byte reachable extent in this exact BIN.
    start = (tagged & ~1) - PROGRAM_BASE
    span(start, 28, len(data), "EGL query")
    require(tagged & 1, "EGL query: missing Thumb tag")
    origin = PROGRAM_BASE + start
    code = data[start:start+28]
    rows = objdump_rows(code, origin, True)
    instructions = {pc: (width, op, args) for pc, width, op, args in rows}
    require(rows and rows[0][2] == "push", "EGL query: entry decode mismatch")
    seen, calls, returns, todo = set(), [], 0, [origin]
    while todo:
        pc = todo.pop()
        if pc in seen:
            continue
        require(pc in instructions, "EGL query: branch or fallthrough outside decoded body")
        seen.add(pc)
        width, op, args = instructions[pc]
        if op == "pop" and "pc" in args:
            returns += 1
            continue
        if op in ("beq.n", "cbz"):
            todo.append(int(args.split(",")[-1].split()[0], 16))
        elif op == "bl":
            calls.append(int(args.split()[0], 16))
        else:
            require(op in ("push", "movw", "ldr", "str", "mov", "cmp"), "EGL query: unexpected instruction")
        todo.append(pc + width)
    require(returns and len(calls) == 1 and sum(instructions[pc][0] for pc in seen) == len(code),
            "EGL query: incomplete reachable body")
    result = dict(evidence="DISASM_VERIFIED", isa="Thumb", file_start=start, file_end=start+len(code),
                  link_start=origin, link_end=origin+len(code), sha256=sha256(code), reachable_instructions=len(seen),
                  return_sites=returns, direct_calls=len(calls))
    return result, calls[0]


def eep_name_comparison(data, calls):
    require(set(calls) == set(EEP) | {"usbcharge"}, "EEP names: name comparison coverage")
    target = calls[EEP[0]]
    require(all(calls[n] == target for n in EEP), "EEP names: expected one shared comparison")
    start = target - PROGRAM_BASE
    span(start, 156, len(data), "EEP name comparison")
    ops = [(op, args) for _, _, op, args in objdump_rows(data[start:start+156], target, False)]
    pair = [("ldrb", "r2, [r0], #1"), ("ldrb", "r3, [r1], #1")]
    require(any(ops[i:i+2] == pair for i in range(len(ops)-1)) and ("sub", "r0, r2, r3") in ops
            and ("bx", "lr") in ops, "EEP names: byte comparison decode mismatch")
    return dict(evidence="DISASM_VERIFIED", direct_name_calls=len(EEP), distinct_compared_targets=1,
                usbcharge_label_uses_same_comparison=calls["usbcharge"] == target,
                paired_incrementing_byte_reads=True, subtracts_input_bytes=True)


def literal_references(data):
    names = ("uiTSK", "uiALM", "uiCYC", "uiMPL", "AVIO_ReadLUTFile", "parse_path", "open", "read",
             "write", "close", "seek", "mkdir", *EEP, "dram_sleep", "usbcharge", "USBCHARGE")
    census, targets = {}, {}
    for name in names:
        token = name.encode("ascii")
        hits = [m.start() for m in re.finditer(re.escape(token), data)]
        whole = [i for i in hits if (i == 0 or not 32 <= data[i-1] < 127)
                 and data[i+len(token):i+len(token)+1] == b"\0"]
        candidates = [i for i in hits if data.startswith(token+b"(", i)] if name == "AVIO_ReadLUTFile" else whole
        words = 0
        for site in candidates:
            targets[site] = name
            packed = struct.pack("<I", PROGRAM_BASE+site)
            words += sum(m.start() % 4 == 0 for m in re.finditer(re.escape(packed), data))
        census[name] = dict(ascii_occurrences=len(hits), standalone_names=len(whole), tested_literals=len(candidates),
                            aligned_le32_refs=words, thumb_adr16_patterns=0, thumb_adr32_patterns=0)

    # Count literal targets. An encoding in a mixed code/data image is a candidate until independently decoded.
    halfword_high = data[1::2]
    name_calls = {}
    for match in re.finditer(rb"[\xa0-\xa7]", halfword_high):
        i = 2*match.start()
        target = ((i + 4) & ~3) + 4*data[i]
        name = targets.get(target)
        if name:
            census[name]["thumb_adr16_patterns"] += 1
            if name in EEP or name == "usbcharge":
                rows = objdump_rows(data[i:i+12], PROGRAM_BASE+i, True)
                require(len(rows) >= 3 and rows[0][2] in ("add", "adr") and
                        rows[0][3].startswith("r1,") and rows[2][2] == "blx" and
                        re.fullmatch(r"0x[0-9a-f]+", rows[2][3]), "EEP name comparison: unexpected call pattern")
                require(name not in name_calls, "EEP name comparison: ambiguous name reference")
                name_calls[name] = int(rows[2][3], 16)
    for match in re.finditer(rb"[\xf2\xf6]", halfword_high):
        i = 2*match.start()
        if i+4 > len(data):
            continue
        first, second = struct.unpack_from("<HH", data, i)
        form = first & 0xfbff
        if form not in (0xf20f, 0xf2af) or second & 0x8000:
            continue
        imm = ((first >> 10) & 1) << 11 | ((second >> 12) & 7) << 8 | (second & 255)
        target = ((i + 4) & ~3) + (imm if form == 0xf20f else -imm)
        if target in targets:
            census[targets[target]]["thumb_adr32_patterns"] += 1
    return census, eep_name_comparison(data, name_calls)


def graphics_catalog(data, records):
    tables = []
    for row, name, tagged in sorted(records):
        if not tables or row != tables[-1]["records"][-1]["record_offset"] + 8:
            tables.append(dict(evidence="INFERRED", family="egl" if name.startswith("egl") else "vg",
                               file_start=row, record_size=8, records=[]))
        name_ptr, entry_word = struct.unpack_from("<II", data, row)
        va = tagged & ~1
        offset = va - PROGRAM_BASE
        span(offset, 2, len(data), name)
        require(entry_word == tagged and data.startswith(name.encode("ascii")+b"\0", name_ptr-PROGRAM_BASE),
                f"{name}: graphics pointer pair")
        rows = objdump_rows(data[offset:offset+4], va, True)
        require(rows and rows[0][0] == va and rows[0][1] in (2, 4) and not rows[0][2].startswith("."),
                f"{name}: undecoded entry instruction")
        _, width, op, _ = rows[0]
        first = dict(evidence="DISASM_VERIFIED", hex=data[offset:offset+width].hex(), mnemonic=op)
        tables[-1]["records"].append(dict(evidence="INFERRED", name=name, record_offset=row, name_pointer=name_ptr,
                                          thumb_pointer=tagged, link_va=va, file_offset=offset, first_instruction=first))
    for table in tables:
        start = table["file_start"]
        table["records_sha256"] = sha256(data[start:start+8*len(table["records"])])
    return tables


def thumb_routine(data, spec, literals):
    """Decode reachable original instructions inside registered, segment-relative code ranges."""
    entry, regions = spec["entry_offset"], spec["code_ranges"]
    instructions, ranges = {}, []
    for region in regions:
        start, end = region["file_start"], region["file_end"]
        span(start, end-start, len(data), "Thumb routine")
        raw = data[start:end]
        for pc, width, op, args in objdump_rows(raw, start, True):
            require(width in (2, 4) and pc not in instructions and not op.startswith("."), "Thumb routine: decode")
            instructions[pc] = (width, op, args)
        ranges.append(dict(file_start=start, file_end=end, sha256=sha256(raw)))
    require(entry in instructions and instructions[entry][1] in ("push", "stmdb") and "lr}" in instructions[entry][2],
            "Thumb routine: entry prologue")
    calls, seen, pending, returns = {}, set(), [entry], 0
    conditional = {"beq", "bne", "bcs", "bcc", "bmi", "bpl", "bvs", "bvc", "bhi", "bls",
                   "bge", "blt", "bgt", "ble", "cbz", "cbnz"}
    while pending:
        pc = pending.pop()
        if pc in seen:
            continue
        require(pc in instructions, "Thumb routine: branch outside registered instructions")
        seen.add(pc)
        width, op, args = instructions[pc]
        stem = op.split(".")[0]
        if (stem in ("pop", "ldmia") and args.endswith("pc}")) or (op, args) == ("bx", "lr"):
            returns += 1
            continue
        if stem in ("bl", "blx", "b") or stem in conditional:
            operand = args.split(", ")[-1]
            require(re.fullmatch(r"0x[0-9a-f]+", operand), "Thumb routine: expected a direct branch")
            dest = int(operand, 16)
            if stem in ("bl", "blx"):
                calls.setdefault(dest, []).append(pc)
            else:
                pending.append(dest)
                if stem == "b":
                    continue
        else:
            require(stem not in ("bx", "tbb", "tbh") and not args.startswith("pc,") and "pc}" not in args,
                    "Thumb routine: unsupported indirect control flow")
        pending.append(pc+width)
    require(returns and sum(instructions[pc][0] for pc in seen) == sum(
        r["file_end"]-r["file_start"] for r in ranges), "Thumb routine: unvisited bytes")
    for name, use in literals.items():
        require(use["reference_offset"] in seen, f"{name}: literal reference outside reachable code")
    groups = [dict(target_file_offset=dest if dest < len(data) else None, call_offsets=sorted(sites))
              for dest, sites in sorted(calls.items(), key=lambda item: min(item[1]))]
    return dict(evidence="DISASM_VERIFIED", entry_offset=entry, code_ranges=ranges, direct_calls=groups,
                reachable_instructions=len(seen), return_sites=returns)


def formatted_conversion(data, site, rgb):
    """Check the input-format arguments, conversion count and comparisons on converted values."""
    before = 10 if rgb else 6
    start = site-before
    span(start, before+76, len(data), "formatted input")
    rows = objdump_rows(data[start:site+76], start, True)
    by_pc = {pc: i for i, (pc, _, _, _) in enumerate(rows)}
    ops = [op for _, _, op, _ in rows]
    args = [arg for _, _, _, arg in rows]
    ref = by_pc.get(site)
    require(ref is not None and ref >= (5 if rgb else 3) and ref+3 < len(rows),
            "formatted input: incomplete decoded call context")

    def target(arg):
        match = re.fullmatch(r"(0x[0-9a-f]+)(?:\s+.*)?", arg)
        require(match, "formatted input: expected direct destination")
        return int(match[1], 16)

    def local_arg(index, register):
        match = re.fullmatch(register + r", (sp, #\d+)", args[index])
        require(ops[index] == "add" and match, "formatted input: expected local output argument")
        return "[" + match[1] + "]"

    second, first = local_arg(ref-3, "r3"), local_arg(ref-1, "r2")
    call = ref+1
    count = 3 if rgb else 2
    require(ops[call:call+3] == ["bl", "cmp", "beq.n"] and args[call+1] == f"r0, #{count}",
            "formatted input: conversion count check mismatch")
    callee = target(args[call])
    success = by_pc.get(target(args[call+2]))
    require(success is not None and success+(12 if rgb else 4) < len(rows) and ops[success] == "ldr",
            "formatted input: conversion success branch mismatch")
    reg, slot = args[success].split(", ", 1)
    if not rgb:
        require(slot == second and ops[success+1:success+5] == ["cmp", "beq.n", "cmp", "beq.n"]
                and args[success+2] == args[success+4], "LUT dimension: parsed integer or case branches mismatch")
        choices = []
        for j in (success+1, success+3):
            match = re.fullmatch(reg + r", #(\d+)", args[j])
            require(match, "LUT dimension: expected comparison with parsed integer")
            choices.append(int(match[1]))
        return dict(size_fields=count, size_choices=sorted(choices)), callee

    third = local_arg(ref-5, "r0")
    require(ops[ref-4] == "str" and args[ref-4] in ("r0, [sp]", "r0, [sp, #0]"),
            "RGB conversion: missing third output argument")
    limit = re.fullmatch(r"(r\d+), #(\d+)", args[success+1])
    require(ops[success+1] == "movw" and limit, "RGB conversion: expected upper limit")
    bound, value = limit[1], int(limit[2])
    slots = set()
    j = success
    for channel in range(3):
        require(ops[j] == "ldr", "RGB conversion: missing channel read")
        reg, slot = args[j].split(", ", 1)
        slots.add(slot)
        j += 2 if channel == 0 else 1
        require(ops[j:j+3] == ["cmp", "ble.n", "str"] and args[j] == f"{reg}, {bound}"
                and args[j+2] == f"{bound}, {slot}" and target(args[j+1]) == rows[j+2][0]+rows[j+2][1],
                "RGB conversion: comparison or conditional store mismatch")
        j += 3
    require(len(slots) == 3 and slots == {first, second, third}, "RGB conversion: output slots differ from inputs")
    return dict(rgb_fields=count, rgb_upper_clamp=value, clamped_channels=len(slots)), callee


def review_resources(data, part):
    if part == "postboot3":
        literals = {"vlt_mask": "\\????????.VLT\0"}
        wanted = 2
    else:
        require(part == "program", "unsupported resource corpus")
        literals = {name: name+"\0" for name in UI_LABELS}
        literals.update(avio_diagnostic="AVIO_ReadLUTFile(id:%d addr:%x size:%ld)\r\n\0",
                        dimension_format="%15s %d\0", rgb_format="%d %d %d\0")
        wanted = 1
    uses, formats, calls = {}, {"evidence": "DISASM_VERIFIED"}, []
    for label, text in literals.items():
        needle = text.encode("ascii")
        require(data.count(needle) == 1, f"{label}: expected one complete text resource")
        location = data.index(needle)
        candidates = decoded = 0
        ref = None
        for i in range(max(0, location-1024) & ~1, min(location+1, len(data)-1), 2):
            h, = struct.unpack_from("<H", data, i)
            delta = location - ((i+4) & ~3)
            if h & 0xf800 != 0xa000 or (h & 255)*4 != delta:
                continue
            candidates += 1
            if (h >> 8) & 7 != wanted:
                continue
            rows = objdump_rows(data[i:i+2], i, True)
            require(len(rows) == 1 and rows[0][1:3] == (2, "add") and rows[0][3] == f"r{wanted}, pc, #{delta}",
                    f"{label}: PC-relative operand decode mismatch")
            decoded += 1
            ref = i
            if label in ("dimension_format", "rgb_format"):
                contract, callee = formatted_conversion(data, i, label == "rgb_format")
                formats.update(contract)
                calls.append(callee)
        require(decoded == 1, f"{label}: expected one reference with the specified operand")
        uses[label] = dict(evidence="DISASM_VERIFIED", text=text, thumb16_candidates=candidates,
                           decoded_register=f"r{wanted}", uses_with_register=decoded, reference_offset=ref,
                           literal_offset=location, instruction_hex=data[ref:ref+2].hex())
    if part == "program":
        require(len(calls) == 2, "formatted input: missing conversion")
        formats["same_scan_helper"] = calls[0] == calls[1]
    return uses, formats


def lut_callees(data, routines, uses):
    # Identify the line and conversion helpers independently of the stored destination labels.
    body = routines["AVIO_ReadLUTFile"]
    groups = {g["target_file_offset"]: g["call_offsets"] for g in body["direct_calls"]}
    scanner = routines["line_scanner"]
    entry = scanner["entry_offset"]
    require(len(groups) == 3 and entry in groups and len(groups[entry]) == 6, "LUT: line scanner call group")
    instructions = {(op, args) for r in scanner["code_ranges"]
                    for _, _, op, args in objdump_rows(data[r["file_start"]:r["file_end"]], r["file_start"], True)}
    expected = {("ldrb", "r4, [r0, #0]"), ("cmp", "r4, #13"), ("cmp", "r4, #10"),
                ("cmp", "r2, #0"), ("strb", "r5, [r0, #0]"), ("sxth", "r0, r3")}
    require(expected <= instructions, "LUT: CR/LF line scanner instructions")
    scans = sorted(uses[k]["reference_offset"]+2 for k in ("dimension_format", "rgb_format"))
    conversions = [t for t, sites in groups.items() if sites == scans]
    require(len(conversions) == 1 and conversions[0] != entry, "LUT: formatted scan calls")
    remaining = set(groups) - {entry, conversions[0]}
    lookup = remaining.pop()
    require(lookup is not None and len(groups[lookup]) == 1, "LUT: coordinate lookup call")
    return {name: dict(evidence="DISASM_VERIFIED", target_file_offset=t, calls=len(groups[t]))
            for name, t in (("line_scanner", entry), ("formatted_scan", conversions[0]), ("coordinate_lookup", lookup))}


def program_symbols(data, *, routines=None):
    census, comparison = literal_references(data)
    records, ref_counts, queries, calls = [], {}, {}, []
    for match in API_NAME.finditer(data):
        name = match[1].decode("ascii")
        packed = struct.pack("<I", PROGRAM_BASE + match.start(1))
        refs = [m.start() for m in re.finditer(re.escape(packed), data) if m.start() % 4 == 0]
        ref_counts[name] = len(refs)
        require(len(refs) == 1, "graphics name: expected one aligned reference")
        row = refs[0]
        span(row, 8, len(data), "graphics name record")
        tagged, = struct.unpack_from("<I", data, row+4)
        require(tagged & 1 and PROGRAM_BASE <= (tagged & ~1) < PROGRAM_BASE+len(data),
                "graphics name: invalid tagged record")
        records.append((row, name, tagged))
        if name in QUERIES:
            queries[name], callee = query_function(data, tagged)
            calls.append(callee)
    runs, prev = [], None
    for row, _, _ in sorted(records):
        if prev is None or row != prev+8:
            runs.append(0)
        runs[-1] += 1
        prev = row
    require(set(queries) == set(QUERIES), "graphics query evidence missing")
    names = ("tx_thread_create", "_tx_thread_create", "_txe_thread_create", "tx_application_define",
             "_tx_thread_created_count", "_tx_thread_created_ptr", "tx_thread_info_get")
    task_names = re.findall(rb"(?<![A-Za-z0-9_])([A-Za-z][A-Za-z0-9_]{0,35}(?:TSK|Task|Thread))\0", data)
    task_metadata = dict(candidate_suffix_names=dict(Counter(n.decode("ascii") for n in task_names)),
                         constructor_and_list_names={n: {enc: data.count(n.encode(enc)) for enc in ("ascii", "utf-16-le")}
                                                     for n in names}, entry_count={"evidence": "UNKNOWN", "value": None})
    result = dict(evidence="INFERRED", assumed_program_link_base=PROGRAM_BASE, literals=census, graphics_name_refs=ref_counts,
                  consecutive_eight_byte_record_runs=runs, distinct_tagged_values=len({v for _, _, v in records}),
                  queries=queries, query_calls_share_target=len(set(calls)) == 1, eep_name_comparison=comparison,
                  task_metadata=task_metadata)
    if routines is not None:
        uses, formats = review_resources(data, "program")
        bodies = {}
        for name in PROGRAM_ROUTINES:
            subset = {k: v for k, v in uses.items() if k == name or (name == "AVIO_ReadLUTFile" and k not in UI_LABELS)}
            bodies[name] = thumb_routine(data, routines[name], subset)
        formats["downstream"] = lut_callees(data, bodies, uses)
        result["review"] = dict(graphics_tables=graphics_catalog(data, records), routines=bodies, literal_uses=uses,
                                file_formats=formats)
    return result


def physical_banks(data):
    """Decode only the root's cell widths and its memory children in this FDT."""
    require(len(data) >= 40, "DTB: truncated header")
    magic, total, pos, strings, _, _, _, _, string_bytes, struct_bytes = struct.unpack_from(">10I", data)
    end = pos + struct_bytes
    require(magic == 0xd00dfeed and max(end, strings+string_bytes) <= total <= len(data), "DTB: invalid bounds")
    path, root, memory = [], {}, {}
    while pos + 4 <= end:
        token, = struct.unpack_from(">I", data, pos)
        pos += 4
        if token == 1:
            nul = data.find(b"\0", pos, end)
            require(nul >= pos, "DTB: unfinished node name")
            path.append(data[pos:nul])
            pos = (nul + 4) & ~3
        elif token == 2:
            require(path, "DTB: unbalanced node")
            path.pop()
        elif token == 3:
            require(path and pos + 8 <= end, "DTB: truncated property")
            length, off = struct.unpack_from(">2I", data, pos)
            pos += 8
            nul = data.find(b"\0", strings+off, strings+string_bytes)
            require(nul >= strings+off and pos+length <= end, "DTB: invalid property")
            name = data[strings+off:nul]
            if len(path) == 1:
                root[name] = data[pos:pos+length]
            elif len(path) == 2 and path[1].startswith(b"memory@"):
                memory.setdefault(path[1], {})[name] = data[pos:pos+length]
            pos = (pos + length + 3) & ~3
        elif token == 9:
            require(not path, "DTB: unfinished nodes")
            break
        else:
            require(token == 4, "DTB: unexpected token")
    else:
        raise ProbeError("DTB: missing end token")
    require(all(root.get(key) == b"\0\0\0\x02" for key in (b"#address-cells", b"#size-cells")),
            "DTB: unexpected root cell widths")
    banks = {}
    for node, fields in memory.items():
        reg = fields.get(b"reg", b"")
        require(fields.get(b"device_type") == b"memory\0" and len(reg) == 16, "DTB: invalid memory node")
        address, size = struct.unpack(">QQ", reg)
        require(int(node.split(b"@")[1], 16) == address, "DTB: unit address mismatch")
        banks[node.decode("ascii")] = {"physical_address": address, "size": size}
    return {"banks": banks}


def observe(part, data):
    if part in EEP:
        return calibration_pages(data)
    if part in MODELS:
        return cdnn_model(data)
    if part == "dtb":
        return physical_banks(data)
    if part == "usbcharge":
        span(16, 64, len(data), "USB vector table")
        words = struct.unpack_from("<16I", data, 16)
        zeros = [i for i, value in enumerate(words) if value == 0]
        require(words[0] >> 24 == 0x20 and words[0] % 8 == 0 and words[1] >> 24 == 8 and words[1] & 1,
                "USB: invalid initial SP or Thumb reset vector")
        return dict(vector_offset=16, initial_sp=words[0], reset_vector=words[1], zero_slots_first_16=zeros)
    if part == "osdover":
        return {"fdl_font_offsets": [m.start() for m in re.finditer(rb"FDL Font\0", data)]}
    if part in POSTBOOT:
        require(len(data) >= 28 and data.startswith(b"LOAD"), f"{part}: invalid LOAD header")
        w0, _, w2, w3, w4, w5 = struct.unpack_from("<6I", data, 4)
        result = {"word0_equals_word3": w0 == w3, "ordered_spans": w3 >= w2 and w5 >= w4,
                  "equal_span_lengths": w3 - w2 == w5 - w4}
        if part == "postboot1":
            result["utf16le_counts"] = {s: data.count(s.encode("utf-16-le")) for s in
                                        ("Online Manual", "線上手冊", "Vlog_709", "FreeRTOS V9.0.0")}
        return result
    if part == "program":
        offsets = {}
        for m in API_NAME.finditer(data):
            offsets.setdefault(m[1].decode("ascii"), []).append(m.start(1))
        literals = ("uiTSK", "uiALM", "uiCYC", "uiMPL", "FDL Font", "AVIO_ReadLUTFile(id:%d addr:%x size:%ld)",
                    "lut_data_size_str:%15s lut_data_size:%d read_count:%d", "LUT File Read Error (%d)",
                    "r:%d g:%d b:%d tabel_num:%d index:%d", "LUT_3D_SIZE", "LUT_3D_SIZE 17")
        return {"graphics_name_offsets": offsets, "ascii_counts": {s: data.count(s.encode()) for s in literals},
                "aligned_u32le_count": len(data)//4, "aligned_u32le_msb_7b": data[3::4].count(0x7b)}
    raise ProbeError("unregistered observation method")


def compare(wanted, actual, label):
    """Report the first failing field without echoing arbitrary plaintext."""
    require(type(wanted) is type(actual), f"{label}: type mismatch")
    if isinstance(wanted, dict):
        require(wanted.keys() == actual.keys(), f"{label}: field set mismatch")
        for key in wanted:
            compare(wanted[key], actual[key], f"{label}.{key}")
    elif isinstance(wanted, list):
        require(len(wanted) == len(actual), f"{label}: length mismatch")
        for i, (a, b) in enumerate(zip(wanted, actual)):
            compare(a, b, f"{label}[{i}]")
    else:
        require(wanted == actual, f"{label}: value mismatch")


def verify(reg, firmware, key_file):
    validate_registry(reg)
    target = reg["target"]
    with ZipFile(firmware) as archive:
        members = archive.infolist()
        require(len(members) == 1 and members[0].filename == target["member"]
                and members[0].file_size == BIN_SIZE, "ZIP: member name, count or size mismatch")
    image, crc = load(firmware)
    with image:
        require(image[:0x40] == image[0x2a0:0x2e0] and bytes(image[BASE:BASE+10]) == b"panasonic\0",
                "UPD: header or vendor mismatch")
        require(ascii_field(image[12:28], "model") == target["container"]
                and struct.unpack_from("<H", image, 0x1c)[0] == int(target["version_bcd"], 16),
                "UPD: model or BCD version mismatch")
        start, total, count = struct.unpack_from("<3I", image, TABLE-12)
        require(count == len(reg["partitions"]) and BASE+start == reg["partitions"][0]["bin_offset"]
                and BASE+start+total == len(image), "UPD: descriptor bounds mismatch")
        by_part = {}
        for a in reg["anchors"]:
            by_part.setdefault(a["partition"], []).append(a)
        pending = {}
        microcode = {}
        audit = reg.get("static_analysis")
        review = reg["schema_version"] == 3
        mirrors = dict(MIRRORS)
        completed = 0
        with decoder(read_key(key_file)) as decode:
            for part in reg["partitions"]:
                name, i = part["name"], part["index"]
                nb, off, size, _, flag, digest, iv = ENTRY.unpack_from(image, TABLE+i*ENTRY.size)
                for field, actual in (("name", ascii_field(nb, "name")), ("bin_offset", BASE+off),
                                      ("size", size), ("flag", flag), ("sha256", digest.hex())):
                    compare(part[field], actual, f"descriptor[{i}].{field}")
                with image[BASE+off:BASE+off+size] as buf:
                    plain = decode(iv, buf) if flag == 3 else bytes(buf)
                require(sha256(plain) == part["sha256"], f"{name}: plaintext SHA-256 mismatch")
                for a in by_part.get(name, ()):
                    check_anchor(plain, a)
                if name in MEASURED:
                    compare(reg["observations"][name]["value"], observe(name, plain), f"observation.{name}")
                if name in reg["coprocessors"]:
                    compare(reg["coprocessors"][name]["byte_counts"], {"zero": plain.count(0), "ff": plain.count(255)},
                            f"{name}.byte_counts")
                if audit is not None:
                    if name in HOST:
                        host = host_evidence(plain)
                        if review and name == "postboot3":
                            host["file_mask_uses"], _ = review_resources(plain, name)
                            spec = audit["host_evidence"][name]["file_mask_routine"]
                            host["file_mask_routine"] = thumb_routine(plain, spec, host["file_mask_uses"])
                        compare(audit["host_evidence"][name], host, name + ".host_evidence")
                    if name in ("program", "postboot3"):
                        compare(audit["section_layout"][name], section_layout(plain, review=review), name + ".section_layout")
                    if name == "program":
                        specs = audit["program_symbols"]["review"]["routines"] if review else None
                        compare(audit["program_symbols"], program_symbols(plain, routines=specs), "program_symbols")
                    if name in ("eep_ow_a", "eep_ow_b"):
                        compare(audit["ow_trailers"], ow_trailers(plain), name + ".ow_trailers")
                    if name in MICROCODE:
                        microcode[name] = plain
                if name in mirrors:
                    pending[mirrors[name]] = plain
                if name in pending:
                    require(plain == pending.pop(name), f"{name}: EEPROM mirror mismatch")
                    completed += 1
        require(completed == len(MIRRORS) and not pending, "EEPROM: missing mirror comparison")
        if audit is not None:
            compare(audit["microcode_prefix"], shared_microcode_prefix(microcode), "microcode_prefix")
        require(f"{crc:08x}" == target["outer_crc32"], "UPD: baseline CRC32 mismatch")
        require(sha256(image) == target["bin_sha256"], "UPD: whole BIN SHA-256 mismatch")
    result = dict(result="PASS", container=target["container"], partitions=count,
                  encrypted=sum(p["flag"] == 3 for p in reg["partitions"]), anchors=len(reg["anchors"]),
                  observation_groups=len(MEASURED), coprocessor_parts=len(reg["coprocessors"]),
                  eeprom_mirror_pairs=completed)
    if audit is not None:
        result["static_analysis_groups"] = len(audit)
    if review:
        evidence = audit["program_symbols"]["review"]
        result["graphics_records_checked"] = sum(len(table["records"]) for table in evidence["graphics_tables"])
        result["literal_operands_checked"] = len(evidence["literal_uses"]) + len(audit["host_evidence"]["postboot3"]["file_mask_uses"])
        result["thumb_routines_checked"] = len(evidence["routines"]) + 1
        result["trailing_ff_ranges_checked"] = len(audit["section_layout"])
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path, nargs="?", help="S1___V24.zip")
    parser.add_argument("--key-file", type=Path, default=KEY_FILE)
    parser.add_argument("--registry", type=Path, default=REGISTRY)
    args = parser.parse_args(argv)
    try:
        result = verify(read_registry(args.registry), args.firmware or firmware_path(), args.key_file)
    except (ValueError, OSError, BadZipFile, EOFError, RuntimeError, ZlibError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
