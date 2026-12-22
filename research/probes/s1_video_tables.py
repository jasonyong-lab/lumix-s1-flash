"""Read MC892 V2.40 recording metadata from the original UPD. Linux, Node, 7z and ARM binutils."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import struct
import subprocess
from xml.etree import ElementTree as ET
from zipfile import BadZipFile

import inspect_container as upd
import shooting_modes


ROOT = Path(__file__).resolve().parents[2]
ARCHIVES = (ROOT / "firmware/S1___V24.zip",
            Path("/home/user/github-project/lumix/s1/lumix-s1/firmware/S1___V24.zip"))
KEY = Path("/home/user/github-project/lumix/S1/S1-key.txt")
IMAGE_SHA = "1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd"
SEGMENTS = ("program", "postboot1", "postboot3", "eep_act_a", "eep_act_b", "rootfs1")
BASE = 0x130000
SEGMENT_BASES = {"program": BASE, "postboot1": 0xF50000, "postboot3": 0x13F0000}
QUALITY_JUMPS = 0x4A47CC
QUALITY_COUNT = 222
QUALITY_END = 0x4A4B46
ATTRIBUTE = struct.Struct("<13I4sI")
ENCODER = struct.Struct("<29I")
UI_ATTRIBUTE = struct.Struct("<10I")
ENCODERS_START, ENCODERS_END = 0x675F50, 0x67E000
MENU_PATH = "etc/menuxml/MC892_allmenu.xml"
TEMPLATE_POOL = {"ntsc": 0x3B4A0C, "mixed": 0x3B4A10, "other_clock": 0x3B4A14,
                 "pal": 0x3B4A18}
CADENCES = {2: "60000/1001", 3: "50", 4: "48", 5: "48000/1001",
            6: "30000/1001", 7: "25", 8: "24", 9: "24000/1001"}
NOMINAL = {"60000/1001": 60, "50": 50, "48000/1001": 48, "48": 48,
           "30000/1001": 30, "25": 25, "24": 24, "24000/1001": 24}


def default_archive():
    return next((path for path in ARCHIVES if path.is_file()), ARCHIVES[0])


def read_segments(path, key_file):
    data, _ = upd.load(path)
    if (upd.sha256(data) != IMAGE_SHA or bytes(data[12:28]).rstrip(b"\0") != b"MC892"
            or struct.unpack_from("<H", data, 0x1C)[0] != 0x0240):
        raise ValueError("expected the original MC892 V2.40 UPD member")
    count, = struct.unpack_from("<I", data, 0x2E8)
    parts = {}
    with upd.decoder(upd.read_key(key_file)) as decode:
        for i in range(count):
            name, off, size, _, flags, digest, iv = upd.ENTRY.unpack_from(data, upd.TABLE + i * upd.ENTRY.size)
            name = upd.ascii_field(name, "segment name")
            if name not in SEGMENTS:
                continue
            start = upd.BASE + off
            part = data[start:start + size]
            plain = decode(iv, part) if flags == 3 else bytes(part)
            if upd.sha256(plain) != digest.hex():
                raise ValueError(f"{name}: plaintext digest mismatch")
            parts[name] = plain
    if set(parts) != set(SEGMENTS):
        raise ValueError("missing MC892 segment")
    return parts


def read_with_tool(data, args):
    """Supply an unlinked, seekable RAM descriptor and capture both output streams."""
    fd = os.memfd_create("mc892-read", os.MFD_CLOEXEC)
    with os.fdopen(fd, "w+b") as stream:
        stream.write(data)
        stream.flush()
        stream.seek(0)
        cmd = [arg.replace("{image}", f"/proc/self/fd/{fd}") for arg in args]
        result = subprocess.run(cmd, pass_fds=(fd,), stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=30, env={**os.environ, "LC_ALL": "C"})
    if result.returncode:
        raise ValueError(f"{args[0]} failed with status {result.returncode}")
    return result.stdout


def u32(data, off):
    if not 0 <= off <= len(data) - 4:
        raise ValueError("word outside segment")
    return struct.unpack_from("<I", data, off)[0]


def thumb_literal(data, pc):
    if pc & 1 or not 0 <= pc <= len(data) - 2:
        raise ValueError("invalid Thumb literal load offset")
    word, = struct.unpack_from("<H", data, pc)
    if word & 0xF800 != 0x4800:
        raise ValueError("expected 16-bit Thumb literal load")
    return u32(data, ((pc + 4) & ~3) + 4 * (word & 255))


def halfwords(data, off, paired=False):
    """Read a bounded FFFF-terminated list. Variant bit 15 is part of each paired entry."""
    result = []
    if off < 0 or off % 2:
        raise ValueError("unaligned list")
    for _ in range(255):
        if off + 2 > len(data):
            break
        value, = struct.unpack_from("<H", data, off)
        off += 2
        if value == 0xFFFF:
            return result
        if paired:
            if (value & 0x8000 or off + 2 > len(data)
                    or struct.unpack_from("<H", data, off)[0] != (value | 0x8000)):
                raise ValueError("invalid QID pair")
            off += 2
        result.append(value)
    raise ValueError("unterminated list")


def jump_offsets(data, table, count, end):
    if count < 0 or not (0 <= table <= table + 4 * count <= end <= len(data)):
        raise ValueError("invalid jump table bounds")
    targets = [table + u32(data, table + 4 * i) for i in range(count)]
    if any(target % 2 or not table + 4 * count <= target < end for target in targets):
        raise ValueError("invalid relative case offset")
    return targets


_INSN = re.compile(r"^\s*([0-9a-f]+):\s+([0-9a-f]{4}(?: [0-9a-f]{4})?)\s+([a-z][\w.]*)\s*([^@\n]*)")


def disassembly(data, offset, size, base=BASE, thumb=True):
    args = ["arm-none-eabi-objdump", "-D", "-z", "-b", "binary", "-m", "arm"]
    if thumb:
        args += ["-M", "force-thumb"]
    args += [f"--adjust-vma={base + offset}", "{image}"]
    return read_with_tool(data[offset:offset + size], args).decode("ascii")


class ThumbListing:
    """Index the two immutable media lookup routines, including targets adjoining inline data."""
    def __init__(self, program, start, end):
        self.program = program
        self.instructions = {}
        self.extend(start, end - start)

    def extend(self, offset, size):
        for line in disassembly(self.program, offset, size).splitlines():
            m = _INSN.match(line)
            if m:
                key = int(m[1], 16) - BASE
                self.instructions[key] = (m[3].split(".")[0], m[4].strip(), 2 * len(m[2].split()))

    def at(self, offset):
        if offset not in self.instructions:
            self.extend(offset, 8)
        if offset not in self.instructions:
            raise ValueError(f"invalid Thumb case at +{offset:#x}")
        return self.instructions[offset]


def reg_or_literal(regs, operand):
    return int(operand[1:], 0) if operand.startswith("#") else regs[operand]


def encoder_lookup(program, code, listing):
    """Statically follow one selector through the store-free ROM pointer switch. No camera code runs."""
    regs = {"r0": code}
    pc = 0x27C8B6
    comparison = (0, 0)
    for _ in range(80):
        if not 0x27C300 <= pc < 0x27D550:
            raise ValueError("encoder lookup left its code range")
        op, args, size = listing.at(pc)
        fields = args.split(", ")
        dest = fields[0]
        next_pc = pc + size
        if op == "bx" and args == "lr":
            addr = regs["r0"] - BASE
            if not ENCODERS_START <= addr < ENCODERS_END or (addr - ENCODERS_START) % ENCODER.size:
                raise ValueError(f"selector {code} returned an invalid profile")
            return addr
        if op == "cmp":
            comparison = regs[dest], reg_or_literal(regs, fields[1]) & 0xffffffff
        elif op in {"b", "beq", "bne", "bcs", "bcc", "bgt"}:
            x, y = comparison
            signed_gt = (x ^ 0x80000000) > (y ^ 0x80000000)
            taken = {"b": True, "beq": x == y, "bne": x != y, "bcs": x >= y,
                     "bcc": x < y, "bgt": signed_gt}
            if taken[op]:
                next_pc = int(args, 16) - BASE
        elif op == "tbb":
            index = regs[fields[1].rstrip("]")]
            next_pc = pc + 4 + 2 * program[pc + 4 + index]
        elif op in {"mov", "movs", "movw", "mvn"}:
            value = reg_or_literal(regs, fields[1])
            regs[dest] = value ^ (0xffffffff if op == "mvn" else 0)
        elif op == "ldr":
            src = fields[1].lstrip("[")
            origin = (BASE + pc + 4) & ~3 if src == "pc" else regs[src]
            regs[dest] = u32(program, origin - BASE + int(fields[2][1:-1], 0))
        elif op == "add" and dest == "pc":
            next_pc = pc + 4 + regs[fields[1]]
        elif op in {"add", "adds", "sub", "subs", "subw", "lsls"}:
            left = regs[fields[-2]]
            right = BASE + pc + 4 if fields[-1] == "pc" else reg_or_literal(regs, fields[-1])
            if op == "lsls":
                value = left << right
            elif op.startswith("sub"):
                value = left - right
            else:
                value = left + right
            regs[dest] = value & 0xffffffff
        elif op != "nop":
            raise ValueError(f"unexpected media selector instruction at +{pc:#x}")
        pc = next_pc
    raise ValueError("encoder lookup exceeded its bounded path")


def quality_literals(target, listing, preloaded):
    """Collect literal returns on the direct case paths. External callees are labelled separately."""
    pending = [(target, preloaded.copy())]
    seen, found, context_seeds = set(), set(), set()
    unresolved = False
    while pending:
        pc, regs = pending.pop()
        state = (pc, tuple(sorted(regs.items())))
        if state in seen:
            continue
        seen.add(state)
        if pc == QUALITY_END and regs.get("r0") is not None:
            found.add(regs["r0"])
            continue
        if pc == 0x4A4E76 and regs.get("r3") is not None:
            # This shared tail passes r3 to a secondary selector. Its ordinary caller flag may vary.
            context_seeds.add(regs["r3"])
            unresolved = True
            continue
        if len(seen) > 150 or not QUALITY_JUMPS + QUALITY_COUNT * 4 <= pc < 0x4A502A:
            unresolved = True
            continue
        op, args, size = listing.at(pc)
        next_pc = pc + size
        if op in {"mov", "movw", "movs"}:
            dest, src = args.split(", ")
            regs[dest] = int(src[1:], 0) if src.startswith("#") else regs.get(src)
        elif op == "b":
            next_pc = int(args, 16) - BASE
        elif op in {"beq", "bne", "bcs", "bcc", "bhi", "bls", "bgt", "blt", "bge", "ble", "cbz", "cbnz"}:
            pending.append((int(args.split(", ")[-1], 16) - BASE, regs.copy()))
        elif op != "cmp":
            unresolved = True
            continue
        pending.append((next_pc, regs))
    return {"format_ids": sorted(found), "secondary_selector_inputs": sorted(context_seeds),
            "needs_secondary_selector": unresolved}


def flag_selected_format(listing, seed, flag):
    """Secondary format lookup at program +4a463c. Its only external predicate is flag == 1."""
    pc, regs = 0x4A463C, {"r0": flag, "r3": seed}
    x = y = 0
    for _ in range(40):
        if not 0x4A463C <= pc < 0x4A46EA:
            break
        op, args, size = listing.at(pc)
        fields = args.split(", ")
        dest = fields[0]
        if op == "bx" and args == "lr":
            return regs["r0"]
        if op == "cmp":
            x, y = regs[dest], reg_or_literal(regs, fields[1])
        elif op in {"mov", "movw"}:
            regs[dest] = reg_or_literal(regs, fields[1])
        elif op in {"subw", "sub", "subs"}:
            left, right = regs[fields[-2]], reg_or_literal(regs, fields[-1])
            regs[dest] = (left - right) & 0xffffffff
            if op == "subs":
                x, y = left, right
        elif op in {"beq", "bne", "bgt"}:
            if {"beq": x == y, "bne": x != y, "bgt": (x ^ 0x80000000) > (y ^ 0x80000000)}[op]:
                pc = int(args, 16) - BASE
                continue
        else:
            break
        pc += size
    raise ValueError("unexpected secondary format path")


def secondary_formats(program, listing, case):
    """Read possible returns from the remaining state- or argument-dependent cases."""
    if case["secondary_selector_inputs"]:
        return sorted({flag_selected_format(listing, seed, flag) for seed in case["secondary_selector_inputs"]
                       for flag in (0, 1)})
    target = case["case_offset"]
    if target == 0x4A4B6C:
        # This caller passes 26, selecting r0 from seven LDRD pairs in the tail.
        base = u32(program, 0x4A5B3C) - BASE
        return sorted({u32(program, base + i * 8) for i in range(1, 8)})
    if target == 0x4A4DC0:
        base = u32(program, 0x4A47B0) - BASE
        if case["qid"] == 129:
            base -= program[0x4A4702]  # SUBS r0,#28
        return sorted(struct.unpack_from("<7I", program, base))
    # Each of these three arms returns r4. The external state chooses among literal assignments.
    blocks = {0x4A4D7A: (0x4A4722, 0x4A4778), 0x4A4D3C: (0x4A4D3C, 0x4A4D7A),
              0x4A4F8E: (0x4A4F8E, 0x4A4FCE)}
    if target not in blocks:
        raise ValueError("unexpected context-dependent QID case")
    start, end = blocks[target]
    listing.extend(start, end - start)
    return sorted({int(args[5:]) for pc, (op, args, _) in listing.instructions.items()
                   if start <= pc < end and op in {"movs", "movw"} and args.startswith("r4, #")})


def encoder_record(data, offset):
    words = ENCODER.unpack_from(data, offset)
    return {"offset": offset, "family_code": words[4], "codec": {0: "H.264", 1: "HEVC", 2: "H.264"}[words[4]],
            "rate_field_bps": words[6],
            "second_rate_bps": words[7], "coded_width": words[8], "coded_height": words[9],
            "cadence_code": words[10], "cadence": CADENCES.get(words[10]),
            "rate_parameter_bps": words[18], "timebase_field": words[19]}


def ui_attributes(program):
    """Invert the boot scatter-copy descriptor for the RAM table used by the Thumb getter."""
    source, dest, length, copier = struct.unpack_from("<4I", program, 0xFC)
    table_va = u32(program, 0x390B38) + program[0x3907B8]
    if not dest <= table_va < dest + length or copier != BASE + 0xC4:
        raise ValueError("QID table is outside the initialized data copy")
    offset = source - BASE + table_va - dest
    rows, seen = [], set()
    for address in range(offset, source - BASE + length - UI_ATTRIBUTE.size + 1, UI_ATTRIBUTE.size):
        qid, kind, geometry, clock, scan, mbps, coding, audio, chroma, depth = UI_ATTRIBUTE.unpack_from(program, address)
        if qid == 0x80DE:
            return {"copy_descriptor_offset": 0xFC, "rom_offset": offset, "linked_ram_address": table_va,
                    "terminator_offset": address, "stride": UI_ATTRIBUTE.size, "rows": rows}
        if qid >= QUALITY_COUNT or qid in seen:
            raise ValueError("invalid or duplicate UI attribute ID")
        seen.add(qid)
        rows.append({"qid": qid, "offset": address, "container_code": kind, "size_code": geometry,
                     "clock_code": clock, "scan_code": scan, "mbps": mbps, "coding_code": coding,
                     "audio_code": audio, "chroma_code": chroma, "depth_code": depth})
    raise ValueError("missing UI attribute terminator")


def rate_list_choices(program):
    # TBB at +3b0556 selects an LDR r4,[pc,#imm]. Clock code 2 also has a shortened list.
    def literal_list(pc):
        insn, = struct.unpack_from("<H", program, pc)
        if insn & 0xff00 != 0x4c00:
            raise ValueError("unexpected rate-list pointer load")
        pointer_at = ((pc + 4) & ~3) + (insn & 255) * 4
        return u32(program, pointer_at) - BASE

    base = 0x3B055A
    choices = []
    for clock in range(7):
        target = base + 2 * program[base + clock]
        offsets = [literal_list(target)]
        if clock == 2:
            offsets.append(literal_list(target + 4))
        choices.append({"clock_code": clock, "table_offsets": offsets})
    return choices


def raster_geometry(program):
    """Read the indexed width/height matrix used by the Thumb geometry routines."""
    start = u32(program, 0x219894) - BASE
    end = u32(program, 0x219888) - BASE
    pair = struct.Struct("<II")
    # RSB multiplies the group by seven. Both indices are then scaled by eight.
    columns = 7
    if not (start == 0xBAD4D0 and end <= len(program) and end - start == 8 * columns * pair.size
            and u32(program, 0x219D70) == u32(program, 0x21A1EC) == BASE + start):
        raise ValueError("MC892 geometry table bounds or reader pointers disagree")
    entries = []
    for i, (width, height) in enumerate(pair.iter_unpack(program[start:end])):
        group, column = divmod(i, columns)
        entries.append({"group": group, "column": column, "offset": start + i * pair.size,
                        "width": width, "height": height})
    return {"offset": start, "end_offset": end, "rows": 8, "columns": columns, "entries": entries}


def hdmi_raw_modes(grid, post1):
    """Join the numerical matrix to the nominal rates in the bounded B1 UTF-16 table."""
    start, end = 0x26AED8, 0x26B124
    if post1[end:end + 18] != "HDMI RAW\0".encode("utf-16le"):
        raise ValueError("HDMI RAW label block boundary")
    shapes = ((5888, 3312), (4128, 2176), (3536, 2656))
    labels = {shape: [] for shape in shapes}
    for off in range(start, end, 28):
        label = post1[off:off + 28].decode("utf-16le")
        hit = re.fullmatch(r"(\d{4})x(\d{4}),(\d{2})p\x00", label)
        if not hit:
            raise ValueError("malformed HDMI geometry label")
        shape = int(hit[1]), int(hit[2])
        if shape in labels:
            labels[shape].append({"offset": off, "nominal_fps": int(hit[3])})
    modes = []
    for shape, rates in labels.items():
        cells = [[c["group"], c["column"]] for c in grid["entries"] if (c["width"], c["height"]) == shape]
        if not cells or not rates or len({r["nominal_fps"] for r in rates}) != len(rates):
            raise ValueError("RAW raster or rate labels disagree")
        modes.append({"width": shape[0], "height": shape[1], "cells": cells, "rate_labels": rates})
    return modes


def parse_program(program):
    templates = {}
    for name, literal in TEMPLATE_POOL.items():
        offset = u32(program, literal) - BASE
        templates[name] = {"offset": offset, "qids": halfwords(program, offset, paired=True)}

    # These lists use individual halfwords, without the bit-15 variant.
    subsets = {}
    for name, literal in (("first", 0x3B4A20), ("mixed", 0x3B4A24), ("second", 0x3B4A28)):
        offset = u32(program, literal) - BASE
        subsets[name] = {"offset": offset, "qids": halfwords(program, offset)}

    quality = ThumbListing(program, 0x4A4778, 0x4A502A)
    preloaded = {"r0": 4}
    for offset in range(0x4A478E, 0x4A47AA, 4):
        op, args, _ = quality.at(offset)
        if op != "movw":
            raise ValueError("quality dispatch prologue mismatch")
        name, value = args.split(", ")
        preloaded[name] = int(value[1:], 0)
    cases = []
    for qid, case in enumerate(jump_offsets(program, QUALITY_JUMPS, QUALITY_COUNT, 0x4A502A)):
        result = quality_literals(case, quality, preloaded)
        entry = {"qid": qid, "case_offset": case, **result,
                 "templates": [name for name, table in templates.items() if qid in table["qids"]]}
        secondary = secondary_formats(program, quality, entry) if result["needs_secondary_selector"] else []
        entry["possible_format_ids"] = sorted(set(result["format_ids"]) | set(secondary))
        cases.append(entry)

    table = u32(program, 0x25AA54) - BASE + ATTRIBUTE.size
    num = program[0x25A686]  # cmp r2,#216 in the bounded search
    formats = []
    for index in range(num):
        offset = table + index * ATTRIBUTE.size
        w = ATTRIBUTE.unpack_from(program, offset)
        sampling, bits = {(0, 0): ("4:2:0", 8), (1, 2): ("4:2:2", 10),
                          (2, 1): ("4:2:0", 10)}[w[4:6]]
        formats.append({"id": w[0], "offset": offset, "container_code": w[1],
                        "rate_codes": list(w[2:4]), "component_codes": list(w[4:6]),
                        "sampling": sampling, "bits": bits, "bps": w[6], "coding_code": w[7],
                        "size_class": w[8], "aux_codes": list(w[9:11]),
                        "encoder_selectors": list(w[11:13]),
                        "tag": w[13].rstrip(b"\0").decode("ascii"), "last_word": w[14]})
    all_profiles = [encoder_record(program, addr)
                    for addr in range(ENCODERS_START, ENCODERS_END, ENCODER.size)]
    selectors = sorted({key for row in formats for key in row["encoder_selectors"]})
    switch = ThumbListing(program, 0x27C340, 0x27D550)
    profile_index = {key: (encoder_lookup(program, key, switch) - ENCODERS_START) // ENCODER.size
                     for key in selectors}
    for row in formats:
        row["profile_indices"] = [profile_index[key] for key in row["encoder_selectors"]]
        row["codecs"] = sorted({all_profiles[i]["codec"] for i in row["profile_indices"]})
    rate_lists = []
    offset = 0xB10752
    for _ in range(6):
        values = halfwords(program, offset)
        rate_lists.append({"offset": offset, "values": values})
        offset += 2 * (len(values) + 1)
    return {"templates": templates, "unpaired_subsets": subsets, "ui_attributes": ui_attributes(program),
            "dispatch": cases, "formats": formats,
            "encoder_profiles": all_profiles, "rate_lists": rate_lists, "rate_choices": rate_list_choices(program),
            "raster_geometry": raster_geometry(program)}


def menu_data(xml):
    root = ET.fromstring(xml)
    menuset = root.find("menuset")
    if menuset is None or menuset.get("model") != "S1":
        raise ValueError("unexpected menu model")
    english = {e.get("id"): e.text for e in root.findall('.//language[@code="en"]/title')}
    qualities, features, keys = {}, [], set()
    for section in menuset:
        for item in section.iter("item"):
            keys.update(item.attrib)
            value = item.get("cmd_value")
            if item.get("cmd_type") == "videoquality" and value:
                node = qualities.setdefault(value, {"value": value, "nodes": []})
                title = english.get(item.get("title_id"))
                node["nodes"].append({"section": section.tag, "id": item.get("id"),
                                      "title_id": item.get("title_id"), "title": title})
                if section.tag == "record_menu" or "title" not in node:
                    node["title"] = title
            if re.search(r"v[_-]?log|hdmi.?raw|waveform|view.?assist|dual.?native|time.?code|sfu2|activat",
                         " ".join(item.attrib.values()), re.I):
                features.append({"section": section.tag, **item.attrib})
    return {"path": MENU_PATH, "sha256": upd.sha256(xml), "metadata": dict(menuset.attrib),
            "quality_values": list(qualities.values()), "feature_nodes": features,
            "item_attribute_names": sorted(keys)}


def postboot_resources(post1, post3):
    geometry = []
    for match in re.finditer(rb"(?:[ -~]\x00){4,}", post1):
        label = match[0].decode("utf-16le")
        hit = re.fullmatch(r"(\d{3,4})x(\d{3,4}),(\d+(?:\.\d+)?)p(?:,(4[02][02])/(\d+)bit)?", label)
        if hit:
            geometry.append({"offset": match.start(), "text": label, "width": int(hit[1]), "height": int(hit[2]),
                             "fps": hit[3], "sampling_label": hit[4], "bits": int(hit[5]) if hit[5] else None})
    labels = {}
    for label in ("HDMI RAW", "400Mbps,ALL-INTRA", "422/10bit/ALL-I", "Vlog_709"):
        locations = [m.start() for m in re.finditer(re.escape(label.encode("utf-16le") + b"\0\0"), post1)]
        labels[label] = locations
    # Require a whole, terminated name. Lens millimetres and still-photo RAW strings are excluded.
    profile_re = rb"(\d{3,4})x(\d{3,4})_(?:FMT\d+_)?(H264|HEVC)_(420|422)_(Intra|IPPP)_(\d+)M_(\d+)p(?:_[A-Za-z0-9_]+)?"
    names = []
    for m in re.finditer(rb"[ -~]{6,}", post3):
        hit = re.fullmatch(profile_re, m[0])
        if hit and post3[m.end():m.end()+1] == b"\0":
            names.append({"offset": m.start(), "name": m[0].decode(), "width": int(hit[1]),
                          "height": int(hit[2]), "codec": hit[3].decode(), "sampling_label": hit[4].decode(),
                          "structure": hit[5].decode(), "mbps": int(hit[6]), "rate_label": int(hit[7])})
    return {"status": "BINARY_VERIFIED", "geometry_labels": geometry, "wide_label_offsets": labels, "encoder_names": names,
            "postboot3_text_offsets": {s: post3.find(s.encode() + b"\0") for s in
                                       ("V-Log", "bool StcVSyncController::isRecTimeCode()")}}


# Short read-only instruction witnesses. Offsets are relative to their named segment.
ANCHORS = (
    ("arm_vector", "program", 0, "70f09fe5", "ARM"),
    ("boot_data_copy", "program", 0xC4, "103a24bf78c878c1fad8"),
    ("ui_attribute_lookup", "program", 0x3907BC, "994203d0283001689142f9d17047"),
    ("rate_list_dispatch", "program", 0x3B0552, "072814d2dfe800f0"),
    ("rate_list_read", "program", 0x3B0598, "34f815008842f3d1"),
    ("template_halfword_read", "program", 0x3B4712, "30f815109142f4d1"),
    ("qid_range", "program", 0x4A4786, "21f40046de2e"),
    ("qid_relative_dispatch", "program", 0x4A47C2, "b3007b445b689f44"),
    ("format_lookup_stride", "program", 0x25A668, "c2eb021453f82440844206d1"),
    ("format_lookup_bound", "program", 0x25A686, "d82aeed3"),
    ("profile_stride", "program", 0x27CCE4, "f648743004e4"),
    ("raster_group_and_column", "program", 0x219722, "c1ebc1025b4901ebc20252f83010"),
    ("raster_last_group", "program", 0x219C10, "d4e96201"),
    ("raster_4128_2176", "program", 0x219B46, "41f22001296040f6800152e0"),
    ("raster_height_store", "program", 0x219BF8, "6960"),
    ("video_io_hdmi_output", "program", 0x17678A, "636a0820d8f824209da1"),
    ("video_io_raw_type", "program", 0x1767BA, "9da1a36a826a"),
    ("video_io_raw_request", "program", 0x176798, "e068032806d1a06a20b106206060002060616062"),
    ("video_io_waveform", "program", 0x4A7AAE, "67a12a460096"),
    ("waveform_forward", "program", 0x4A7AB8, "324639462846bde8f840afe7"),
    ("serial_card_path", "program", 0x5347DA, "c6a177a892f775ff"),
    ("active_card_path", "program", 0x534982, "8fa1376097a892f7a0fe"),
    ("card_path_string_copy", "program", 0x4C76F8, "11f8013b002b02f8013b05d0"),
    ("serial_card_transfer", "program", 0x53490C, "4222aaab009787a901972af673fb"),
    ("serial_transfer_count", "program", 0x53491E, "aa98422800d0"),
    ("active_card_transfer", "program", 0x5349B6, "8022b8ab009767a901972af6e0fa"),
    ("card_read_command", "program", 0x35EFD8, "0a200a90"),
    ("card_write_command", "program", 0x35F04E, "0c200a90"),
    ("file_backend_to_request_buffer", "program", 0x147AF0, "11f8013b7f1c401c06f8013b"),
    ("request_buffer_to_file_backend", "program", 0x147A10, "16f8012b491c00f8012b"),
    ("partition_name_dispatch", "program", 0x28D2FC, "dda11da814f33aef60b3dea11da814f336ef38b3"),
    ("partition_string_compare", "program", 0x5A21E4, "0120d0e40130d1e4010052e303005221", "ARM"),
    ("open_gate_profile_name", "postboot3", 0x17A820, "533001e3030050e150030a03870140031eff2f01", "ARM"),
    ("vlog_text_argument", "postboot3", 0x1A1308, "14250ce3882140e30630a0e390feffeb", "ARM"),
    ("vgamut_text_argument", "postboot3", 0x1A13A8, "88250ce3882140e30830a0e368feffeb", "ARM"),
    ("metadata_text_copy", "postboot3", 0x1A0D78, "0600a0e10210a0e10320a0e1fd8f00eb", "ARM"),
    ("timecode_method_name", "postboot3", 0x27D254, "b0210de37f2140e3923400e3c0bdfeeb", "ARM"),
    ("separate_postboot1_values", "postboot1", 0x28262, "40f2843101e040f208710180"),
    ("size_class_read", "program", 0x25A74A, "0098006a"),
    ("large_size_classes", "program", 0x25A8AA, "022804d018b1012801d0"),
    ("duration_entry", "postboot3", 0x9972, "2de9f0439fb0"),
    ("duration_900", "postboot3", 0x99AC, "40f28438"),
    ("duration_600", "postboot3", 0x9ABC, "40f2582541e0"),
    ("duration_aux_field", "program", 0x25A766, "0098806a"),
    ("duration_large_size_call", "postboot3", 0x9AEC, "8cf65ad178b9"),
    ("duration_900_candidate", "postboot3", 0x9B12, "454617e0"),
    ("duration_clock_read", "postboot3", 0x247A2A, "b0484038806d7047"),
    ("duration_clock_branch", "postboot3", 0x9A26, "3ef200f878b33226"),
    ("duration_50_threshold", "postboot3", 0x9A2C, "3226"),
    ("duration_48_threshold", "postboot3", 0x9A88, "3026"),
    ("duration_60_threshold", "postboot3", 0x9A8E, "3c26"),
    ("duration_rate_and_min", "postboot3", 0x9B3E, "b74201d340f20775ac4200d92c46"),
    ("duration_return_r0", "postboot3", 0x9B4C, "1fb02046bde8f083"),
    ("second_1799_clamp", "postboot3", 0x78B4, "b4f5e16f01d340f20774204670bd"),
    ("menu_qid_reader", "program", 0x3B4570, "c0f30e00dcf71af9"),
    ("clock_profile_selector", "program", 0x25A776, "00980cb1006b18bdc06a"),
    ("overlay_profile_selector", "postboot3", 0x2020, "45f203fd0146404609f0d0f8"),
    ("profile_lookup_for_copy", "program", 0x2396A2, "686843f007f90400"),
    ("profile_copy_116", "program", 0x2396B4, "7422064661f1b4ef"),
    ("h264_init", "postboot3", 0x2B7EC4, "d6c5ffeb", "ARM"),
    ("ven_request", "postboot3", 0x11D9EC, "432fa0e300208de538c093e5012100e3002340e308308de23cff2fe1", "ARM"),
    ("gaia_request", "postboot3", 0x11DB10, "9020a0e300208de538c093e5012100e3002340e3453f8de23cff2fe1", "ARM"),
    ("ven_length_check", "postboot3", 0x32EABC, "433f53e20130a013000055e301308303000053e37c01001a", "ARM"),
    ("ven_backend_factory", "postboot3", 0x34B104, "08a8feeb440084e5", "ARM"),
    ("ven_channel_call", "postboot3", 0x2F9930, "4f4db8fa", "ARM"),
    ("channel_field_13_14", "program", 0x3CCE84, "1a6822f4c04242ea41321a60"),
    ("channel_bit_7", "program", 0x3CCEC4, "196841f080011960"),
    ("channel_a0", "program", 0x3CCED6, "c2f8a030"),
    ("channel_a8", "program", 0x3CCEE0, "c2f8a800"),
    ("jpeg_block", "postboot3", 0x147994, "ff3f07e3153c47e30220a0e3cb2f03e5", "ARM"),
    ("avio_change_vfmt", "program", 0x1766F4, "2de9f34fb3b00446"),
    ("duration_parameter_rate", "postboot3", 0x97A4, "182010bd09b1486810bd3c2010bd"),
    ("duration_base", "postboot3", 0x99A0, "8e484bf28474008800b10446"),
    ("duration_scale_divide", "postboot3", 0x99F2, "444340f2e83045434846b4fbf5f48cf6e6d110b1444500d94446"),
    ("duration_outer_call", "postboot3", 0x78A6, "02f064f804465ff523d0012804d1"),
    ("duration_gate_call", "program", 0x4268F8, "21f5adfc012800d0002010bd"),
    ("duration_gate_halfword", "program", 0x148246, "7e48b0f84c0008b10020704701207047"),
    ("duration_gate_inputs", "program", 0x148256, "10b5fff7f5fff0b953f22afa012818d153f23cfa40f211129042"),
    ("duration_gate_codes", "program", 0x148270, "a0f2111112d009dcb0f5817f0ed0b0f5847f0bd011f1080006d107e0022905d0172903d0182901d0"),
    ("duration_normalize_15", "program", 0x39B6D0, "152801d140f209107047"),
    ("duration_normalize_11d", "program", 0x39B6E4, "fff7f9ffa0f580711d3901d140f2001000bd"),
)


def audit_anchors(parts):
    results = []
    for name, segment, off, expected, *isa_override in ANCHORS:
        raw = bytes.fromhex(expected)
        if parts[segment][off:off + len(raw)] != raw:
            raise ValueError(f"{name}: instruction witness mismatch")
        base = SEGMENT_BASES[segment]
        isa = isa_override[0] if isa_override else "Thumb-2"
        asm = disassembly(parts[segment], off, len(raw), base, thumb=isa == "Thumb-2")
        encoding = r"[0-9a-f]{8}" if isa == "ARM" else r"[0-9a-f]{4}(?: [0-9a-f]{4})?"
        insn = re.compile(r"^\s*([0-9a-f]+):\s+(" + encoding + r")\s+[a-z][\w.]*\b")
        lines, decoded = [], bytearray()
        for line in asm.splitlines():
            match = insn.match(line)
            if match:
                if int(match[1], 16) != base + off + len(decoded):
                    raise ValueError(f"{name}: discontinuous instruction listing")
                for word in match[2].split():
                    decoded.extend(bytes.fromhex(word)[::-1])
                lines.append(line.strip())
        if decoded != raw:
            raise ValueError(f"{name}: incomplete instruction listing")
        results.append({"name": name, "segment": segment, "offset": off, "static_va": base + off,
                        "status": "DISASM_VERIFIED", "isa": isa, "bytes_le": expected,
                        "instructions": lines})
    return results


def menu_signature(node):
    m = re.fullmatch(r"(MP4|MOV|AVCHD)(?: HEVC| Progressive)? (\d+)x(\d+) (\d+)[pi] (\d+)Mbps"
                     r"(?: (\d+)bit(?: LPCM| AAC))?", node["title"] or "")
    return (m[1], int(m[2]), int(m[3]), int(m[4]), int(m[5]), int(m[6] or 8)) if m else None


def card_signatures(program):
    """Join only direct format IDs to ROM profiles. Keep the two clock selectors distinct."""
    formats = {row["id"]: row for row in program["formats"]}
    cases = program["dispatch"]
    ui = {r["qid"]: r for r in program["ui_attributes"]["rows"]}
    by_signature = {}
    for case in cases:
        groups = set(case["templates"])
        if not groups.intersection({"ntsc", "pal", "mixed"}):
            continue
        for format_id in case["format_ids"]:
            fmt = formats.get(format_id)
            if fmt is None:
                continue
            container = {0: "AVCHD", 1: "MP4", 3: "MP4", 5: "MOV", 7: "MP4", 8: "MOV"}.get(fmt["container_code"])
            for i in set(fmt["profile_indices"]):
                p = program["encoder_profiles"][i]
                fps = NOMINAL.get(p["cadence"])
                if not fps:
                    continue
                properties = ui[case["qid"]]
                base_rate = {0: 24, 1: 24, 2: 25, 3: 30, 4: 48, 5: 50, 6: 60}.get(properties["clock_code"])
                # AVCHD shares its UI QID across clocks. The getter can turn codes 6/3 into 5/2.
                shared = container == "AVCHD" and (base_rate, fps) in {(60, 50), (30, 25)}
                if fps != base_rate and not shared:
                    continue
                # FHD coded height includes eight padding lines. XML supplies the displayed size.
                h = 1080 if (p["coded_width"], p["coded_height"]) == (1920, 1088) else p["coded_height"]
                codec = {0: "AVC", 1: "HEVC", 2: "AVC"}.get(p["family_code"])
                mbps = properties["mbps"]
                if mbps * 1_000_000 in (p["rate_field_bps"], p["rate_parameter_bps"]):
                    signature = (container, p["coded_width"], h, fps, mbps, fmt["bits"], fmt["sampling"], codec)
                    by_signature.setdefault(signature, set()).add(case["qid"])
    return by_signature


def crosswalk(program, menu, resources):
    cards = card_signatures(program)
    xml_values = [(node["value"], menu_signature(node)) for node in menu["quality_values"]]
    matched_values, matched_qids = set(), set()
    rows = []
    ui = {r["qid"]: r for r in program["ui_attributes"]["rows"]}
    lists = {r["offset"]: r["values"] for r in program["rate_lists"]}
    choices = {r["clock_code"]: r["table_offsets"] for r in program["rate_choices"]}
    for public in shooting_modes.modes():
        w, h = map(int, public["resolution"].split("×"))
        rates = [int(r) for r in public["capture_fps"].split("/")]
        path = public["path"]
        row = {"id": public["id"], "path": path, "catalog_sfu2": public["sfu2"],
               "requested_fps": rates}
        if path in ("ninja", "assist", "hdmi"):
            labels = [label for label in resources["geometry_labels"]
                      if (label["width"], label["height"]) == (w, h) and label["fps"] in set(map(str, rates))]
            if path == "hdmi":
                labels = [label for label in labels if label["sampling_label"] == "422" and label["bits"] == 10]
            else:
                labels = [label for label in labels if label["bits"] is None]
            coords = [cell for cell in program["raster_geometry"]["entries"]
                      if (cell["width"], cell["height"]) == (w, h)]
            status = "CATALOG_ONLY"
            if labels:
                all_rates = {label["fps"] for label in labels} == set(map(str, rates))
                status = "RASTER_TABLE_AND_LABEL" if coords and all_rates else "GEOMETRY_LABEL_ONLY"
            row.update(status=status, postboot1_labels=labels, program_rasters=coords,
                       wire_format_verified=False, recorder_verified=False)
        elif public["file_fps"] != "同采集":
            hits = [t["offset"] for t in program["rate_lists"] if any(r in t["values"] for r in rates)]
            output = 24 if public["file_fps"] == "23.98" else int(public["file_fps"])
            sig = ("MP4", w, h, output, int(public["mbps"]), int(public["bits"]), public["sampling"], "AVC")
            candidates = sorted(cards.get(sig, ()))
            branches = [{"qid": qid, "table_offset": a, "contains_capture_rate": all(r in lists[a] for r in rates)}
                        for qid in candidates for a in choices.get(ui[qid]["clock_code"], [])]
            row.update(status="RATE_VALUE_ONLY" if hits else "CATALOG_ONLY", numeric_list_offsets=hits,
                       documented_output_fps=public["file_fps"], ordinary_output_qids=candidates,
                       clock_checks=branches)
        else:
            container, codec = public["codec"].split()
            evidence = []
            for rate in rates:
                sig = (container, w, h, rate, int(public["mbps"]), int(public["bits"]))
                values = sorted(value for value, observed in xml_values if observed == sig)
                qids = sorted(cards.get((*sig, public["sampling"], codec), ()))
                matched_values.update(values)
                matched_qids.update(qids)
                evidence.append({"fps": rate, "menu_values": values, "qids": qids})
            status = ("MENU_AND_FORMAT" if all(e["qids"] and e["menu_values"] for e in evidence)
                      else "PARTIAL_CARD_MATCH")
            row.update(status=status, by_rate=evidence)
        rows.append(row)
    template_ids = {qid for tab in program["templates"].values() for qid in tab["qids"]}
    return {"families": rows, "status_counts": dict(Counter(r["status"] for r in rows)),
            "xml_values_outside_catalog": sorted({v for v, _ in xml_values} - matched_values),
            "template_qids_without_regular_card_match": sorted(template_ids - matched_qids)}


def thumb_r1_text(data, pc, expected):
    """Resolve a Thumb ADR r1 using the aligned PC. Verify the entire terminated string."""
    if pc < 0 or pc & 1 or pc + 2 > len(data):
        raise ValueError("invalid Thumb ADR offset")
    word, = struct.unpack_from("<H", data, pc)
    dest = ((pc + 4) & ~3) + (word & 255) * 4
    if word >> 8 != 0xa1 or not data.startswith(expected + b"\0", dest):
        raise ValueError("Thumb ADR string mismatch")
    return dest


def arm_imm16(word):
    return ((word >> 4) & 0xf000) | (word & 0xfff)


def arm_text_pair(data, pc, base, expected, register, condition):
    """A32 MOVW/MOVT assemble the linked address in the same conditional register."""
    if pc < 0 or pc & 3 or pc + 8 > len(data):
        raise ValueError("invalid A32 pair offset")
    low, high = struct.unpack_from("<II", data, pc)
    common = (condition << 28) | (register << 12)
    if (low & 0xfff0f000) != (common | 0x03000000) or (high & 0xfff0f000) != (common | 0x03400000):
        raise ValueError("A32 MOVW/MOVT register, condition or opcode mismatch")
    offset = (arm_imm16(low) | (arm_imm16(high) << 16)) - base
    if not 0 <= offset < len(data) or not data.startswith(expected + b"\0", offset):
        raise ValueError("A32 pair string mismatch")
    return offset


def card_io_evidence(program):
    """Follow ordinary card operations and the upgrade partition-name dispatcher."""
    listing = ThumbListing(program, 0x534884, 0x53492E)
    listing.extend(0x534982, 0x42)
    listing.extend(0x28D2FC, 20)

    def branch(pc, instruction):
        op, args, _ = listing.at(pc)
        if op != instruction or (op == "cbz" and not args.startswith("r0, ")):
            raise ValueError("unexpected card I/O or partition-name branch")
        return int(args.rsplit(", ", 1)[-1], 16) - BASE

    def immediate(pc, register, instruction="movs"):
        op, args, _ = listing.at(pc)
        dest, src = args.split(", ")
        if op != instruction or dest != register or not src.startswith("#"):
            raise ValueError("unexpected card I/O immediate")
        return int(src[1:], 0)

    components = ("PRIVATE", "PANA_GRP", "PAVC", "LUMIX", "ACTV")
    directory = "\\" + "\\".join(components)
    directories, directory_calls = [], set()
    for i, pc in enumerate((0x534888, 0x53489E, 0x5348B0, 0x5348C2, 0x5348D4)):
        path = "\\" + "\\".join(components[:i + 1])
        if components[i] == "PAVC":
            path += "\\"
        directories.append({"path": path, "adr_offset": pc, "text_offset": thumb_r1_text(program, pc, path.encode())})
        directory_calls.add(branch(pc + 2, "bl"))

    copies = [branch(pc, "bl") for pc in (0x5347DE, 0x534988)]
    opens = [branch(pc, "bl") for pc in (0x534902, 0x5349AC)]
    if len(directory_calls) != 1 or copies[0] != copies[1] or opens[0] != opens[1]:
        raise ValueError("stock directory, path copy or file open calls disagree")
    files = {}
    for name, adr, size_pc, transfer_pc, command_delta in (
            ("SERIAL.LST", 0x5347DA, 0x53490C, 0x534916, 0x4E),
            ("ACTIVE.LST", 0x534982, 0x5349B6, 0x5349C0, 0x54)):
        path = directory + "\\" + name
        api = branch(transfer_pc, "bl")
        command = immediate(api + command_delta, "r0")
        backend = branch(api + 0x28, "bl")
        # Follow the direct file backend to the byte loop. The caller's buffer is r6
        # at the loop, used as the store destination on read and as the load source on write.
        if command == 10:
            position_io = branch(backend + 0x4A, "bl")
            transfer = branch(position_io + 0x5C, "bl")
            byte_loop = branch(transfer + 0x6C, "bl") + 0x70
            direction = "read_from_card"
            witness = (byte_loop + 8, "strb", "r3, [r6], #1")
        elif command == 12:
            position_io = branch(backend + 0x58, "bl")
            byte_loop = branch(position_io + 0x58, "bl") + 0xA8
            direction = "write_to_card"
            witness = (byte_loop, "ldrb", "r2, [r6], #1")
        else:
            raise ValueError("unexpected card transfer command")
        if listing.at(witness[0])[:2] != witness[1:]:
            raise ValueError("file transfer direction witness mismatch")
        files[name] = {"path": path, "adr_offset": adr, "text_offset": thumb_r1_text(program, adr, path.encode()),
                       "requested_bytes": immediate(size_pc, "r2"), "transfer_api_offset": api,
                       "service_command": command, "direction": direction, "buffer_copy_offset": byte_loop}
    files["SERIAL.LST"]["compared_transfer_count"] = immediate(0x534920, "r0", "cmp")

    partitions, comparators, matches = {}, set(), set()
    for name, pc in (("eep_act_a", 0x28D2FC), ("eep_act_b", 0x28D306)):
        partitions[name] = {"adr_offset": pc, "text_offset": thumb_r1_text(program, pc, name.encode())}
        comparators.add(branch(pc + 4, "blx"))
        matches.add(branch(pc + 8, "cbz"))
    if len(comparators) != 1 or len(matches) != 1:
        raise ValueError("partition-name comparisons do not converge")
    return {"status": "DISASM_VERIFIED", "files": files, "directory_steps": directories,
            "directory_service_offset": directory_calls.pop(), "path_copy_offset": copies[0],
            "open_service_offset": opens[0], "partition_names": partitions,
            "partition_comparator_offset": comparators.pop(), "partition_match_target_shared": True}


def media_text_evidence(post3, program):
    base = SEGMENT_BASES["postboot3"]
    profile = b"5952x3968_HEVC_420_IPPP_200M_23p_2CORE"
    profile_offset = arm_text_pair(post3, 0x17A828, base, profile, register=0, condition=0)
    selector = arm_imm16(u32(post3, 0x17A820))
    format_id, = program["dispatch"][0xCF]["format_ids"]
    fmt = next(f for f in program["formats"] if f["id"] == format_id)
    if fmt["encoder_selectors"] != [selector, selector]:
        raise ValueError("Open Gate name selector differs from encoder table")

    text_args, sinks = {}, set()
    for label, pc in (("V-Log", 0x1A1308), ("V-Gamut", 0x1A13A8)):
        offset = arm_text_pair(post3, pc, base, label.encode(), register=2, condition=14)
        length, call = struct.unpack_from("<II", post3, pc + 8)
        if length != (0xe3a03000 | (len(label) + 1)) or call >> 24 != 0xeb:
            raise ValueError("unexpected A32 text length or call")
        # A32 BL adds the sign-extended imm24 * 4 to its instruction address + 8.
        displacement = ((call & 0xffffff) ^ 0x800000) - 0x800000
        sinks.add(pc + 12 + 8 + displacement * 4)
        text_args[label] = {"mov_pair_offset": pc, "text_offset": offset, "bytes_including_nul": length & 255}
    if len(sinks) != 1:
        raise ValueError("V-Log and V-Gamut text do not share a writer")
    method = b"bool StcVSyncController::isRecTimeCode()"
    return {"status": "DISASM_VERIFIED", "segment": "postboot3", "isa": "ARM",
            "open_gate": {"qid": 0xCF, "format_id": format_id, "selector": selector, "mov_pair_offset": 0x17A828,
                          "text_offset": profile_offset, "profile_name": profile.decode()},
            "metadata_texts": text_args, "shared_text_writer_offset": sinks.pop(),
            "timecode": {"mov_pair_offset": 0x27D254,
                         "method_name_offset": arm_text_pair(post3, 0x27D254, base, method, register=2, condition=14)}}


def capability_evidence(parts, xml):
    segments = {}
    for name in ("eep_act_a", "eep_act_b"):
        data = parts[name]
        if len(data) != 2048:
            raise ValueError("unexpected update activation partition size")
        halfword, = struct.unpack_from("<H", data, 0x1fe)
        segments[name] = {"status": "BINARY_VERIFIED", "size": len(data), "zero_bytes": data.count(0),
                          "ff_bytes": data.count(255), "distinct_byte_values": len(set(data)),
                          "first_510_all_zero": not any(data[:0x1fe]), "halfword_le_at_0x1fe": halfword,
                          "remainder_all_ff": data[0x200:] == b"\xff" * (len(data) - 0x200)}
    literals = {}
    sources = {"program": parts["program"], "postboot1": parts["postboot1"], "postboot3": parts["postboot3"],
               "eep_act_a": parts["eep_act_a"], "eep_act_b": parts["eep_act_b"], "menu_xml": xml}
    for term in ("DMW-SFU2", "ACTIVE.LIST", "SERIAL.LIST", "ACTIVE.LST", "SERIAL.LST", "29:59"):
        literals[term] = {name: {encoding: data.count(term.encode(encoding)) for encoding in ("ascii", "utf-16le")}
                          for name, data in sources.items()}
    program = parts["program"]
    card_paths = [m[0][:-1].decode("ascii") for m in re.finditer(
        rb"(?<![ -~])\\PRIVATE\\PANA_GRP\\PAVC\\LUMIX\\ACTV\\(?:SERIAL|ACTIVE)\.LST\0", program)]
    partition_names = {name: program.count(b"\0" + name.encode("ascii") + b"\0") for name in segments}
    diagnostics = {}
    for name, pc, phrase in (("hdmi_output", 0x176792, b"AVIO_ChangeVFmt(HDMI_output:%d->%d)"),
                             ("raw_type", 0x1767BA, b"AVIO_ChangeVFmt(RawType:%d->%d)"),
                             ("waveform", 0x4A7AAE, b"AVIO_SetWfm(type:%d,hPos:%d,vPos:%d)")):
        label = thumb_r1_text(program, pc, phrase + b"\r\n")
        diagnostics[name] = {"status": "DISASM_VERIFIED", "instruction_offset": pc,
                             "label_offset": label, "label": phrase.decode()}
    for name, pc in (("hdmi_output", 0x17678A), ("raw_type", 0x1767BC)):
        load, = struct.unpack_from("<H", program, pc)
        if load & 0xF83F != 0x6823:  # LDR r3,[r4,#imm5*4] in the new format structure
            raise ValueError("video format field access mismatch")
        diagnostics[name]["request_field_offset"] = ((load >> 6) & 31) * 4
    return {"update_templates": segments, "templates_equal": parts["eep_act_a"] == parts["eep_act_b"],
            "card_file_paths": card_paths, "standalone_partition_names_in_program": partition_names,
            "video_io_diagnostics": diagnostics, "card_io": card_io_evidence(program),
            "verification_algorithm": "UNKNOWN", "live_template_marker_use": "UNKNOWN",
            "partition_write_order": "UNKNOWN", "per_feature_entitlement": "UNKNOWN",
            "exact_literal_counts": literals, "activation_state": "UNKNOWN", "body_test": "NOT_RUN"}


def all_i_evidence(program, resources, menu):
    attribute_ids = {f["id"] for f in program["formats"] if f["bps"] == 400_000_000 and f["coding_code"] == 1}
    direct = [c for c in program["dispatch"] if set(c["format_ids"]) & attribute_ids]
    possible = [c for c in program["dispatch"] if set(c["possible_format_ids"]) & attribute_ids]
    matches = []
    # The encoder labels truncate fractional rates to 23/29, but spell integer 24/25 literally.
    labels = {"24000/1001": 23, "30000/1001": 29, "24": 24, "25": 25}
    for name in resources["encoder_names"]:
        if name["mbps"] != 400 or name["structure"] != "Intra":
            continue
        profiles = [i for i, p in enumerate(program["encoder_profiles"])
                    if (p["coded_width"], p["coded_height"], labels.get(p["cadence"])) ==
                    (name["width"], name["height"], name["rate_label"])
                    and p["family_code"] == 2 and p["rate_field_bps"] == 400_000_000]
        matches.append({**name, "matching_profile_indices": profiles})
    return {"attribute_ids": sorted(attribute_ids), "direct_qids": [c["qid"] for c in direct],
            "possible_qids": [c["qid"] for c in possible],
            "ui_qids": sorted(r["qid"] for r in program["ui_attributes"]["rows"] if r["mbps"] == 400),
            "in_templates": [c["qid"] for c in possible if c["templates"]], "named_profiles": matches,
            "xml_values": [n["value"] for n in menu["quality_values"] if "400mbps" in n["value"]]}


def verify_all_i_paths(program, info, raw_program):
    """Resolve both clock selectors for every 400M UI row and join them to named physical profiles."""
    qids = info["ui_qids"]
    if (len(qids) != 18 or qids != info["direct_qids"] or qids != info["possible_qids"]
            or len(info["attribute_ids"]) != 18 or info["in_templates"]):
        raise ValueError("400M ALL-I UI, dispatch or template mismatch")
    named = {}
    for name in info["named_profiles"]:
        indices = name["matching_profile_indices"]
        if (len(indices) != 1 or indices[0] in named or name["codec"] != "H264"
                or name["sampling_label"] != "422"):
            raise ValueError("ambiguous 400M encoder name")
        named[indices[0]] = name["offset"]
    formats = {row["id"]: row for row in program["formats"]}
    paths, selected = [], set()
    for qid in qids:
        case = program["dispatch"][qid]
        if len(case["possible_format_ids"]) != 1 or case["needs_secondary_selector"]:
            raise ValueError("400M QID has no unique direct format")
        fmt = formats[case["possible_format_ids"][0]]
        if (fmt["bps"], fmt["coding_code"], fmt["sampling"], fmt["bits"]) != (400_000_000, 1, "4:2:2", 10):
            raise ValueError("400M format attributes disagree")
        clocks = []
        for selector, index in zip(fmt["encoder_selectors"], fmt["profile_indices"], strict=True):
            profile = program["encoder_profiles"][index]
            if index not in named or profile["family_code"] != 2 or profile["rate_field_bps"] != fmt["bps"]:
                raise ValueError("400M selector disagrees with physical profile")
            selected.add(index)
            clocks.append({"selector": selector, "profile_offset": profile["offset"], "name_offset": named[index]})
        paths.append({"qid": qid, "case_offset": case["case_offset"], "format_id": fmt["id"],
                      "format_offset": fmt["offset"], "clocks": clocks})
    if (len(selected) != 12 or selected != named.keys()
            or {p["format_id"] for p in paths} != set(info["attribute_ids"])):
        raise ValueError("400M dispatch coverage mismatch")

    listing = ThumbListing(raw_program, 0x2E7464, 0x2E7B64)
    calls = []
    for pc, (op, args, _) in listing.instructions.items():
        if (op, args) == ("bl", hex(BASE + 0x3B4566)):
            load, arg, _ = listing.at(pc - 2)
            if load != "movs" or not arg.startswith("r0, #"):
                raise ValueError("expected a constant menu QID")
            calls.append({"call_offset": pc, "qid": int(arg[5:])})
    if len(calls) != 66 or any(c["qid"] in qids for c in calls):
        raise ValueError("400M menu call-site coverage mismatch")
    return {"paths": paths, "constant_menu_calls": calls, "recordability": "NOT_RUN"}


def encoder_backend(program, post3):
    """Decode A32 rotated length immediates, MOVW/MOVT request IDs and Thumb register literals."""
    requests = {}
    for name, call in (("VEN", 0x11DA04), ("GAIA", 0x11DB28)):
        length, _, slot, low, high, _, branch = struct.unpack_from("<7I", post3, call - 24)
        if (length & 0xFFFFF000 != 0xE3A02000 or slot != 0xE593C038 or branch != 0xE12FFF3C
                or low & 0xFFF0F000 != 0xE3002000 or high & 0xFFF0F000 != 0xE3402000):
            raise ValueError("unexpected VEN plugin call operands")
        imm, rotate = length & 255, ((length >> 8) & 15) * 2
        size = ((imm >> rotate) | (imm << (32 - rotate))) & 0xFFFFFFFF
        requests[name] = {"call_offset": call, "command": arm_imm16(low) | (arm_imm16(high) << 16),
                          "length": size, "vtable_slot": slot & 0xFFF}
    channels = [thumb_literal(program, pc) for pc in (0x3CCE7A, 0x3CCE7C)]
    controls = [thumb_literal(program, pc) for pc in (0x3CCECC, 0x3CCED0)]
    if (channels != [0x7C068000, 0x7C078000] or controls != [0x7C060000, 0x7C070000]
            or [r["length"] for r in requests.values()] != [268, 144]
            or any(r["command"] != 0x03000101 for r in requests.values())):
        raise ValueError("MC892 encoder backend mismatch")
    low, high, value, store = struct.unpack_from("<4I", post3, 0x147994)
    jpeg_register = (arm_imm16(low) | (arm_imm16(high) << 16)) - (store & 0xFFF)
    return {"requests": requests, "channel_registers": channels, "control_bases": controls,
            "control_offsets": [0xA0, 0xA8], "per_qid_bitrate_register": "UNKNOWN",
            "jpeg": {"register": jpeg_register, "value": value & 255}}


def recording_duration(fmt, mode, *, clock_state, base_halfword=0, parameter_rate=None):
    """B3+9972 for one decoded 60-byte format row. None models a null mode-9 parameter block."""
    if not 0 <= base_halfword <= 0xFFFF or (parameter_rate is not None and not 0 <= parameter_rate <= 0xFFFFFFFF):
        raise ValueError("duration input outside its firmware field")
    container, rate_code = fmt["container_code"], fmt["rate_codes"][0]
    size, aux = fmt["size_class"], fmt["aux_codes"][1]
    base = base_halfword or 46980
    film = rate_code in (0, 5)
    normal, fast = (25, 50) if clock_state else (30, 60)
    clock_rate = fast if rate_code == 2 else normal
    rate = 24 if film or mode == 7 else clock_rate
    if mode == 9:
        rate = 60 if parameter_rate is None else parameter_rate
    threshold = 48 if film else fast

    budget, milli_fps = base, None
    if mode == 7:
        budget *= 8 if film or clock_state else 10
    elif mode != 3:
        if mode == 1 or rate_code == 0:
            milli_fps = 23976
        elif rate_code == 5:
            milli_fps = 24000
        else:
            milli_fps = clock_rate * (1000 if clock_state else 999)
        divisor = (1000 * rate) & 0xFFFFFFFF  # Thumb MULS precedes UDIV.
        if not divisor:
            raise ValueError("zero divisor in duration rate calculation")
        budget = base * milli_fps // divisor
        if container in (2, 4):
            budget = min(budget, 900)

    cap = None
    if container:
        if aux and 3 <= size <= 6:
            cap = 600
        elif (aux and 7 <= size <= 11) or (not aux and 0 <= size <= 6):
            cap = 900
        elif not aux and 7 <= size <= 11 and rate >= threshold:
            cap = 1799
    return {"rate": rate, "threshold": threshold, "milli_fps": milli_fps, "budget": budget,
            "size_cap": cap, "seconds": budget if cap is None else min(budget, cap)}


def gated_duration(seconds, *, body_halfword, setting_halfword, raw_code):
    """B3+78AC invokes the P+148256 predicate, which reads these three state halfwords."""
    halfwords = (body_halfword, setting_halfword, raw_code)
    if not 0 <= seconds <= 0xFFFFFFFF or any(not 0 <= n <= 0xFFFF for n in halfwords):
        raise ValueError("duration gate input outside its firmware field")
    code = {0x15: 0x109, 0x11D: 0x100}.get(raw_code, raw_code)
    enabled = body_halfword == 0 or (setting_halfword == 1 and code in
                                      (0x102, 0x108, 0x109, 0x111, 0x113, 0x128, 0x129))
    return min(seconds, 1799) if enabled else seconds


def duration_evidence(parts, program):
    def movw_immediate(off):
        first, second = struct.unpack_from("<HH", parts["postboot3"], off)
        if first & 0xfbf0 != 0xf240 or second & 0x8000:
            raise ValueError("expected duration MOVW")
        return (first & 15) << 12 | (first & 0x400) << 1 | (second & 0x7000) >> 4 | (second & 255)

    # At +25a8aa the comparisons are with 2, zero (CBZ), and 1. The field is +0x20.
    classes = sorted([parts["program"][0x25A8AA], 0, parts["program"][0x25A8B0]])
    large = {f["id"] for f in program["formats"] if f["size_class"] in classes and f["aux_codes"][1] == 0}
    short_classes = sorted(parts["program"][pc] for pc in (0x25A898, 0x25A862, 0x25A874, 0x25A886))
    short = {f["id"] for f in program["formats"] if f["size_class"] in short_classes
             and f["container_code"] != 0 and f["aux_codes"][1] != 0}
    high_classes = sorted(parts["program"][a] for a in (0x25A850, 0x25A808, 0x25A81A, 0x25A82C, 0x25A83E))
    high = {f["id"] for f in program["formats"] if f["size_class"] in high_classes
            and f["container_code"] != 0 and f["aux_codes"][1] == 0}
    mov10 = {f["id"] for f in program["formats"] if f["id"] in high and f["bits"] == 10 and f["container_code"] == 8}
    fast_qids = {r["qid"] for r in program["ui_attributes"]["rows"] if r["clock_code"] in (5, 6)}
    fast_templates = [c for c in program["dispatch"] if c["templates"] and c["qid"] in fast_qids]
    pr, b3 = parts["program"], parts["postboot3"]
    gate_inputs = [thumb_literal(pr, 0x148246) + 0x4C, thumb_literal(pr, 0x39B6B6),
                   thumb_literal(pr, 0x39B6DA) + 2]
    if (gate_inputs != [0x028D9AB4, 0x00165C26, 0x00165C28] or thumb_literal(b3, 0x99A0) != 0x00158800
            or thumb_literal(b3, 0x247A2A) - 64 + 88 != 0x049E2804):
        raise ValueError("duration state literals disagree")
    stock_limits = [{"format_id": f["id"], "clock_zero": recording_duration(f, 3, clock_state=0)["seconds"],
                     "clock_nonzero": recording_duration(f, 3, clock_state=1)["seconds"]} for f in program["formats"]]
    example_state = {"body_halfword": 1, "setting_halfword": 1, "raw_code": 0x15}
    outer_example = [{"format_id": r["format_id"], "inner_seconds": r["clock_zero"],
                      "outer_seconds": gated_duration(r["clock_zero"], **example_state)}
                     for r in stock_limits if r["format_id"] in (612, 643, 673, 679)]
    return {"segment": "postboot3", "entry_offset": 0x9972, "return_register": "r0",
            "mode3_default_base": stock_limits, "outer_gate_halfword_addresses": gate_inputs,
            "outer_gate_example": {"assumed_halfwords": example_state, "mode": 3, "clock_state": 0,
                                   "base_halfword": 0, "formats": outer_example},
            "aux_size_seconds": movw_immediate(0x9ABC), "aux_size_classes": short_classes,
            "aux_size_format_ids": sorted(short),
            "aux_size_possible_qids": [c["qid"] for c in program["dispatch"] if short.intersection(c["possible_format_ids"])],
            "large_size_classes": classes, "large_size_seconds": movw_immediate(0x99AC),
            "large_size_format_ids": sorted(large),
            "large_size_template_qids": [c["qid"] for c in program["dispatch"]
                                         if c["templates"] and large.intersection(c["format_ids"])],
            "high_rate_seconds": movw_immediate(0x9B42),
            "high_rate_size_classes": high_classes,
            "high_rate_template_qids": [c["qid"] for c in fast_templates if high.intersection(c["format_ids"])],
            "high_rate_mov_10bit_template_qids": [c["qid"] for c in fast_templates if mov10.intersection(c["format_ids"])],
            "rate_thresholds": [parts["postboot3"][a] for a in (0x9A88, 0x9A2C, 0x9A8E)],
            "clock_paths": {
                "zero": {"rate_threshold": parts["postboot3"][0x9A8E],
                         "milli_fps_constants": [movw_immediate(0x9A76), movw_immediate(0x9A7C)]},
                "nonzero": {"rate_threshold": parts["postboot3"][0x9A2C],
                            "milli_fps_constants": [movw_immediate(0x99EE), movw_immediate(0x9A82)]}},
            "region_mapping": "UNKNOWN", "body_stop_event": "NOT_RUN"}


def analyze(path, key_file):
    parts = read_segments(path, key_file)
    anchors = audit_anchors(parts)
    xml = read_with_tool(parts["rootfs1"], ["7z", "x", "-so", "-bd", "-tSquashFS", "{image}", MENU_PATH])
    menu = menu_data(xml)
    program = parse_program(parts["program"])
    grid = program["raster_geometry"]
    grid["raw_modes"] = hdmi_raw_modes(grid, parts["postboot1"])
    resources = postboot_resources(parts["postboot1"], parts["postboot3"])
    comparison = crosswalk(program, menu, resources)
    all_i = all_i_evidence(program, resources, menu)
    all_i.update(verify_all_i_paths(program, all_i, parts["program"]))
    all_i["backend"] = encoder_backend(parts["program"], parts["postboot3"])
    return {"model": "MC892", "version": "2.40", "upd_sha256": IMAGE_SHA,
            "segments": {n: {"size": len(b), "sha256": upd.sha256(b)} for n, b in parts.items()},
            "program": program, "menu": menu, "postboot_resources": resources, "anchors": anchors,
            "media_text_references": media_text_evidence(parts["postboot3"], program),
            "capability_evidence": capability_evidence(parts, xml), "comparison": comparison,
            "all_i_400m": all_i,
            "duration": duration_evidence(parts, program)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path, nargs="?", default=default_archive())
    parser.add_argument("--key-file", type=Path, default=KEY)
    args = parser.parse_args()
    try:
        result = analyze(args.firmware, args.key_file)
    except (OSError, ValueError, BadZipFile, ET.ParseError, subprocess.TimeoutExpired, EOFError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
