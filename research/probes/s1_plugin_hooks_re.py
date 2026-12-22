"""Read-only MC892 V2.40 runtime hook evidence from authenticated component bytes."""

import argparse
import ctypes as C
from ctypes.util import find_library
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
from zipfile import BadZipFile

import inspect_container as upd
from s1_coproc_re import scatter_source, wide_transfer_edges
from s1_mode_apu_re import task_rows
from s1_rootfs_inspector import SquashFS, ptp_extension_evidence, standard_ptp_prefixes
import s1_updater_map as stock
import s1_video_tables as video


BASES = {
    **video.SEGMENT_BASES, "postboot2": 0x13D0000,
    "postboot4": 0x1BD0000, "postboot5": 0x1BF0000,
}
ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "sdk/registry/hooks_v24.json"
PROGRAM = BASES["program"]
POST3 = BASES["postboot3"]
DISASM = "DISASM_VERIFIED"
UNKNOWN = "UNKNOWN"
HARDWARE_UNKNOWN = "HARDWARE_ENTRY_UNKNOWN"
NOT_RUN = "NOT_RUN"

SAFETY = {
    "writes_allowed": [],
    "preserve": ["thermal protection", "battery and external-power protection",
                 "media and encoder acceptance checks", "SFU2 and region state",
                 "updater verification and flash", "calibration and NVM"],
    "duration_change_authorized_by_registry": False,
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_parts(firmware, key_file, names=(*BASES, "rootfs1", "rootfs2")):
    """Reuse the stock UPD reader and keep decrypted components in process memory."""
    image, _ = upd.load(firmware)
    parts = {}
    with image:
        require(upd.sha256(image) == stock.MEMBER_SHA, "expected original MC892 V2.40 member")
        stock.header_report(image)
        entries = stock.descriptor_table(image)
        with upd.decoder(upd.read_key(key_file)) as decode:
            for name, start, size, _, flag, digest, iv in entries:
                if name in names:
                    stored = image[start:start + size]
                    plain = decode(iv, stored) if flag == 3 else bytes(stored)
                    require(sha256(plain).digest() == digest, f"{name}: component digest mismatch")
                    parts[name] = plain
    require(parts.keys() == set(names), "required component missing")
    return parts


class _Instruction(C.Structure):
    # cs_insn public ABI, Capstone 5. Detail mode stays off.
    _fields_ = [
        ("id", C.c_uint), ("address", C.c_uint64), ("size", C.c_uint16),
        ("bytes", C.c_uint8 * 24), ("mnemonic", C.c_char * 32),
        ("op_str", C.c_char * 160), ("detail", C.c_void_p),
    ]


class Thumb:
    """Minimal Capstone 5 binding with no Python wheel or temporary image."""

    def __enter__(self):
        library = find_library("capstone")
        if not library:
            raise ValueError("Capstone 5 shared library is required")
        self.lib = C.CDLL(library)
        major, minor = C.c_int(), C.c_int()
        self.lib.cs_version.argtypes = [C.POINTER(C.c_int), C.POINTER(C.c_int)]
        self.lib.cs_version(C.byref(major), C.byref(minor))
        require(major.value == 5, "Capstone ABI 5 is required")
        self.lib.cs_open.argtypes = [C.c_int, C.c_int, C.POINTER(C.c_size_t)]
        self.lib.cs_close.argtypes = [C.POINTER(C.c_size_t)]
        self.lib.cs_disasm.argtypes = [
            C.c_size_t, C.c_char_p, C.c_size_t, C.c_uint64, C.c_size_t,
            C.POINTER(C.POINTER(_Instruction)),
        ]
        self.lib.cs_disasm.restype = C.c_size_t
        self.lib.cs_free.argtypes = [C.POINTER(_Instruction), C.c_size_t]
        self.lib.cs_free.restype = None
        self.handle = C.c_size_t()
        require(self.lib.cs_open(0, 1 << 4, C.byref(self.handle)) == 0,
                "cannot initialize Thumb decoder")
        return self

    def __exit__(self, *_):
        self.lib.cs_close(C.byref(self.handle))

    def decode(self, data, va, count=0):
        output = C.POINTER(_Instruction)()
        length = self.lib.cs_disasm(self.handle, data, len(data), va, count, C.byref(output))
        try:
            return [(row.address, row.size, row.mnemonic.decode(), row.op_str.decode())
                    for row in output[:length]]
        finally:
            if length:
                self.lib.cs_free(output, length)


class Image:
    def __init__(self, parts, thumb):
        self.parts = parts
        self.thumb = thumb
        self.scatter = stock.program_architecture(parts["program"], 0)["scatter"]

    def locate(self, va, size):
        for name, base in BASES.items():
            off = va - base
            if 0 <= off <= len(self.parts[name]) - size:
                return name, off
        raise ValueError(f"unmapped link VA {va:#x}")

    def read(self, va, size):
        name, off = self.locate(va, size)
        return self.parts[name][off:off + size]

    def word(self, va):
        return struct.unpack("<I", self.read(va, 4))[0]

    def check(self, va, op, operands=None):
        rows = self.thumb.decode(self.read(va, 4), va, count=1)
        require(len(rows) == 1 and rows[0][2] == op
                and (operands is None or rows[0][3] == operands), f"instruction mismatch at {va:#x}")
        _, size, _, args = rows[0]
        return {"va": va, "size": size, "op": op, "operands": args}

    def checks(self, *checks):
        return [self.check(*row) for row in checks]

    def edges(self, *edges):
        return [dict(self.check(site, op, f"#{target:#x}"), target_va=target)
                for site, op, target in edges]

    def literal(self, pc, expected):
        rows = self.thumb.decode(self.read(pc, 4), pc, count=1)
        require(rows and rows[0][2] in ("ldr", "ldr.w"), f"missing literal load at {pc:#x}")
        match = re.fullmatch(r"(\w+), \[pc, #(-?0x[0-9a-f]+|-?\d+)\]", rows[0][3])
        require(match, f"missing PC-relative operand at {pc:#x}")
        pool = ((pc + 4) & ~3) + int(match[2], 0)
        value = self.word(pool)
        require(value == expected, f"literal mismatch at {pc:#x}")
        return {"va": pc, "pool_va": pool, "value": value}

    def hook(self, va, first_op, *ram_vas):
        component, offset = self.locate(va, 8)
        require(not va & 1, "unaligned Thumb entry")
        self.check(va, first_op)
        return {"component": component, "offset": offset, "va": va, "thumb_pointer": va | 1,
                "entry_8b_sha256": sha256(self.read(va, 8)).hexdigest(),
                "ram_vas": list(ram_vas), "evidence": DISASM}

    def ram(self, va, width=4):
        source = scatter_source(self.scatter, va, width)
        require(source, f"scatter RAM required at {va:#x}")
        return dict(va=va, bytes=width, **source)

    def tbb(self, pc, register, cases):
        insn = self.check(pc, "tbb", f"[pc, {register}]")
        base = pc + insn["size"]
        return [base + 2 * byte for byte in self.read(base, cases)]


def incoming_calls(image):
    """Find aligned T32 BL encodings to three targets and confirm the decoded edges."""
    stock_calls = {
        0x13F9972: [0x13F6EA4, 0x13F78A6],
        0x56C58E: [0x3F29F2],
        0x38F5E2: [0xF6B2DC, 0xF72446, 0xF72698],
    }
    found = {va: [] for va in stock_calls}
    for name, base in BASES.items():
        for site, target, _, op in wide_transfer_edges(image.parts[name], base, stock_calls, conditional=False):
            if op == "BL":
                found[target].append(site)
    require(found == stock_calls, "stock direct Thumb caller census changed")
    return {va: image.edges(*((site, "bl", va) for site in sites)) for va, sites in found.items()}


def video_contract(image, parsed, remote_menu):
    p, b1, b3 = (image.parts[name] for name in ("program", "postboot1", "postboot3"))
    all_i = video.all_i_evidence(parsed, video.postboot_resources(b1, b3), remote_menu)
    paths = video.verify_all_i_paths(parsed, all_i, p)["paths"]
    qids = all_i["direct_qids"]
    require(not all_i["xml_values"] and len(remote_menu["quality_values"]) == 56, "remote menu binding")
    clock_va = 0x026D934C
    ui_row_va = 0x026D3464
    ram = image.ram(ui_row_va, 40)
    checked_rows = []
    # The first source word is the start of the stock 40-byte UI attribute rows.
    for row in parsed["ui_attributes"]["rows"]:
        if row["qid"] not in qids:
            continue
        va = PROGRAM + row["offset"]
        values = struct.unpack("<10I", image.read(va, 40))
        require(values[0] == row["qid"] and values[5] == 400, "UI attribute row mismatch")
        row_va = ui_row_va + va - ram["source_va"]
        require(image.ram(row_va, 40)["source_va"] == va, "UI attribute RAM row mismatch")
        checked_rows.append({"qid": values[0], "ram_va": row_va, "source_va": va,
                             "fields_le32": list(values)})
    require(sorted(row["qid"] for row in checked_rows) == qids, "UI attribute RAM coverage")
    templates = {}
    for name, pc in (("ntsc", 0x4E46EE), ("mixed", 0x4E46F8),
                     ("other_clock", 0x4E46FC), ("pal", 0x4E4700)):
        row = parsed["templates"][name]
        templates[name] = {**image.literal(pc, PROGRAM + row["offset"]), "qids": row["qids"]}
    fallback = []
    for pc, va in ((0x4E475E, 0xC409AE), (0x4E4762, 0xC409CA), (0x4E4766, 0xC409BE)):
        row = image.literal(pc, va)
        row["qids"] = video.halfwords(p, va - PROGRAM)
        require(not set(row["qids"]).intersection(qids), "hidden QID present in fallback")
        fallback.append(row)

    menu_targets = image.tbb(0x4E4584, "r0", 9)
    require(menu_targets == [0x4E4592, *([0x4E46C6] * 4), 0x4E45D4, 0x4E4592, 0x4E45E8, 0x4E45F6],
            "menu category jump table mismatch")
    selected_copy = image.literal(0x58EA18, 0x02903A13)["value"] + 0xF - 0xF4 + 0xD58
    return {
        "hooks": {
            "menu_membership_and_filter": image.hook(0x4E4566, "push.w", ui_row_va, clock_va,
                  0x02900380, 0x02900778, 0x02904609, 0x029039F4),
            "fallback_select": image.hook(0x4E471E, "push.w", 0x02904609, 0x02904685, 0x029041D4),
            "second_membership_predicate": image.hook(0x4E47B0, "push.w", ui_row_va, clock_va),
            "source_qid_normalizer": image.hook(0x4AD3EC, "ldr", 0x0015FD5A),
            "mode_predicate": image.hook(0x4AD406, "push", 0x029041D4, 0x02900380, 0x0290431E),
            "qid_to_format": image.hook(0x5D4778, "push.w"),
            "format_to_encoder_selector": image.hook(0x38A76C, "push"),
            "encoder_selector_dispatch": image.hook(0x3AC8B6, "cmp.w"),
        },
        "qids": qids, "format_codec_paths": paths, "ui_attribute_rows": checked_rows,
        "tables": {"stock_const_link_va": templates, "fallback_extra_const_link_va": fallback,
                   "remote_xml": video.MENU_PATH, "remote_quality_count": len(remote_menu["quality_values"]),
                   "menu_tbb_targets": menu_targets, "ui_attribute_ram": ram,
                   "qid_jump_table_va": PROGRAM + video.QUALITY_JUMPS,
                   "format_row_base_va": image.literal(0x38A65E, 0xB75D20)["value"] + 60,
                   "template_ram_copy": None},
        "menu_selector": {"clock_va": clock_va, "clock_eq_1": "mixed", "clock_eq_2": "other_clock",
                          "otherwise_when_variant_byte_eq_1": "pal", "otherwise": "ntsc",
                          "compare_qid_bits": 16, "terminator": 0xFFFF, "max_halfwords": 255},
        "ram_state": {
            "clock_selector": image.ram(clock_va),
            "mode_obj": image.ram(0x028FF950),
            "mode_byte": image.ram(0x02900380, 1),
            "mode_substate": image.ram(0x02900778, 1),
            "menu_variant_byte": image.ram(0x02904609, 1),
            "fallback_force_byte": image.ram(0x02904685, 1),
            "fallback_variant_byte": image.ram(0x029041D4, 1),
            "conditional_flag": image.ram(0x029039F4, 1),
            "source_qid_halfword": {"va": 0x0015FD5A, "bytes": 2, "in_scatter": False,
                                    "firmware_write_site_va": 0x58EF26},
            "selected_qid_copy": image.ram(selected_copy, 2),
        },
        "literals": [image.literal(pc, value) for pc, value in (
            (0x4AD3EC, 0x15FD5A), (0x58EF20, 0x15FD5A), (0x58EA18, 0x02903A13), (0x4C07AE, 0x026D33EC),
            (0x4CB742, clock_va), (0x4E46E6, 0x02904609), (0x4E4724, 0x02904609),
            (0x4E4748, 0x029041D4), (0x4E46CC, 0x02903950), (0x4E460E, 0x028FF950),
            (0x4AD40A, 0x029041D4), (0x4AD42A, 0x0290431E), (0x4AD444, 0x0015F9F1))],
        "instructions": image.checks(
            (0x4AD3F0, "ldrh", "r4, [r0]"), (0x4AD3F8, "cbnz", "r0, #0x4ad402"),
            (0x58EF26, "strh", "r4, [r0]"),
            (0x58EA1A, "adds", "r4, #0xf"), (0x58EA2C, "subs", "r4, #0xf4"),
            (0x58EA82, "addw", "r1, r4, #0xd58"), (0x58EA86, "strh", "r0, [r1]"),
            (0x4E4598, "ldr", "r1, [r4, #4]"), (0x4E45DA, "ldr", "r0, [r4, #0x1c]"),
            (0x4E4602, "ldr", "r0, [r4, #0x18]"), (0x4E4608, "ldr", "r0, [r4, #0x24]"),
            (0x4E46DE, "cmp", "r0, #1"), (0x4E46E2, "cmp", "r0, #2"),
            (0x4E46EA, "cmp", "r0, #1"), (0x4E46F2, "movw", "r2, #0xffff"),
            (0x4E4704, "cmp", "r1, r6"), (0x4E470E, "cmp", "r5, #0xff"),
            (0x4E4712, "ldrh.w", "r1, [r0, r5, lsl #1]"), (0x4E4716, "cmp", "r1, r2"),
            (0x4E472E, "cmp", "r0, #1"), (0x4E4776, "ldrb", "r1, [r7]"),
            (0x4E477E, "orr", "r0, r0, #0x8000"), (0x4AD40E, "ubfx", "r1, r0, #0x1a, #1"),
            (0x4AD44E, "cmp", "r0, #0x96"), (0x4E48E0, "ldrh.w", "r0, [r1, r4, lsl #1]"),
            (0x5D4786, "bic", "r6, r1, #0x8000"), (0x38A666, "adds", "r3, #0x3c"),
            (0x38A686, "cmp", "r2, #0xd8"), (0x38A77A, "ldr", "r0, [r0, #0x30]"),
            (0x38A77E, "ldr", "r0, [r0, #0x2c]")),
        "edges": image.edges(
            (0x58EA7E, "bl", 0x4AD3EC), (0x4AD3F4, "bl", 0x4E4566), (0x4AD3FC, "bl", 0x4E471E),
            (0x4E4574, "bl", 0x4C07AC), (0x4E457C, "bl", 0x4AB0CE),
            (0x4E4614, "bl", 0x4ACFBA), (0x4E4630, "bl", 0x4C1A8E),
            (0x4E4664, "bl", 0x4AD5E6), (0x4E46D2, "bl", 0x4AD5FE),
            (0x4E46DA, "bl", 0x4CB742), (0x4E4782, "bl", 0x4E4566),
            (0x4E4792, "bl", 0x4E4566), (0x41E578, "bl", 0x4E47B0),
            (0x4AD5D8, "bl", 0x4AD406), (0x4AD418, "bl", 0x4BF968),
            (0x4AD422, "bl", 0x4AD150), (0x4AD430, "bl", 0x4E0506),
            (0x38A772, "bl", 0x38A65C)),
        "stock_menu_result_for_18": "ABSENT_FROM_4_STOCK_AND_3_AUXILIARY_TEMPLATES_AND_REMOTE_XML",
        "encoder_backend": video.encoder_backend(p, b3),
        "end_to_end_recordable": NOT_RUN, "encoder_start_acceptance": UNKNOWN,
    }


def duration_contract(image, parsed, calls):
    state = image.literal(0x13F6BF6, 0x049E2538)["value"] + 0x80
    rate_state = image.literal(0x1637A2A, 0x049E27EC)["value"] - 0x40 + 0x58
    body = image.literal(0x278246, 0x028D9A68)["value"] + 0x4C
    setting = image.literal(0x4CB6B6, 0x00165C26)["value"]
    raw_region = image.literal(0x4CB6DA, setting)["value"] + 2
    reason = image.literal(0x13F68E6, 0x50000005)["value"]
    limit = video.duration_evidence(image.parts, parsed)
    require(limit["outer_gate_halfword_addresses"] == [body, setting, raw_region], "limit policy state")
    examples = [row for row in limit["mode3_default_base"] if row["format_id"] in (612, 643, 673, 679)]
    require([row["clock_zero"] for row in examples] == [600, 46980, 900, 1799]
            and all(row["clock_zero"] == row["clock_nonzero"] for row in examples),
            "limit examples mismatch")
    require(image.word(0xC3AE30) == 0xDA36B7 and
            image.read(0xDA36B7, 16) == b"NOTIFY_OVERHEAT\0", "thermal property table mismatch")
    return {
        "hooks": {
            "duration_seconds_calculator": image.hook(0x13F9972, "push.w", rate_state, 0x00158800),
            "recorder_budget_initialization": image.hook(0x13F6BCA, "push.w", state + 0x28,
                                                           state + 0x2C, state + 0x30),
            "gated_duration_query": image.hook(0x13F7888, "push", body, setting, raw_region),
            "seconds_to_budget_units": image.hook(0x13F9B54, "push", rate_state),
            "running_tick_budget_check": image.hook(0x13F67D0, "push", state + 4, state + 0x28),
            "common_recorder_stop": image.hook(0x13F4F02, "push", state - 0x80 + 0x14),
        },
        "incoming_direct_thumb_bl": calls,
        "ram_state": {
            "record_ctx": image.ram(state),
            "accumulated_ticks": image.ram(state + 4),
            "effective_budget_units": image.ram(state + 0x28),
            "paired_effective_seconds": image.ram(state + 0x2C),
            "calculated_limit_seconds": image.ram(state + 0x30),
            "clock_state": image.ram(rate_state),
            "default_override_halfword_va": 0x00158800,
            "boot_hardware_flag": image.ram(body, 2),
            "region_halfwords": {"setting_va": setting, "raw_code_va": raw_region},
        },
        "literals": [image.literal(pc, va) for pc, va in (
            (0x13F6BF6, 0x049E2538), (0x1637A2A, 0x049E27EC), (0x13F99A0, 0x00158800),
            (0x13F67F8, state), (0x13F5D2E, state), (0x13F602A, reason), (0x13F68E6, reason),
            (0x13F9B72, 90000), (0x2247F2, 0x7F082000), (0x278246, 0x028D9A68),
            (0x4CB6B6, setting), (0x4CB6DA, setting))],
        "instructions": image.checks(
            (0x13F6BFA, "adds", "r5, #0x80"), (0x13F6EA8, "str", "r0, [r5, #0x30]"),
            (0x13F6EAE, "cbnz", "r0, #0x13f6ece"), (0x13F6EBA, "ldr", "r2, [r5, #0x30]"),
            (0x13F6EC2, "ldr", "r1, [r5, #0x28]"), (0x13F6EC6, "bhs", "#0x13f6ece"),
            (0x13F6EC8, "str", "r0, [r5, #0x28]"), (0x13F6ECC, "str", "r0, [r5, #0x2c]"),
            (0x13F9B6C, "mla", "r0, r4, r5, r0"), (0x13F99AC, "movw", "r8, #0x384"),
            (0x13F9ABC, "movw", "r5, #0x258"), (0x13F9B12, "mov", "r5, r8"),
            (0x13F9B42, "movw", "r5, #0x707"), (0x13F78B4, "cmp.w", "r4, #0x708"),
            (0x13F78BA, "movw", "r4, #0x707"), (0x13F78BE, "mov", "r0, r4"),
            (0x13F5D66, "str", "r2, [r5, #4]"), (0x13F68D8, "ldr", "r0, [r4, #0x28]"),
            (0x13F68DA, "cmp", "r5, r0"), (0x13F68DC, "bls", "#0x13f68ec"),
            (0x13F601C, "ldr", "r0, [r5, #0x28]"), (0x13F601E, "cmp", "r4, r0"),
            (0x13F6020, "bls", "#0x13f6030"),
            (0x2247F6, "ldrh", "r0, [r0, #0x18]"), (0x2247F8, "ubfx", "r0, r0, #4, #1"),
            (0x2247FC, "strh.w", "r0, [r5, #0x4c]"), (0x278248, "ldrh.w", "r0, [r0, #0x4c]")),
        "edges": image.edges(
            (0x13F7290, "bl", 0x13F6BCA), (0x13F6E90, "bl", 0x16379EC),
            (0x13F6E96, "bl", 0x1637B3A), (0x13F6E9C, "bl", 0x1637B40),
            (0x13F6EBE, "bl", 0x13F9B54), (0x13F6D18, "bl", 0x5568F6),
            (0x13F6D5A, "bl", 0x13F9B54), (0x60D7E2, "b.w", 0x13F083C),
            (0x13F083C, "b.w", 0x13F7888), (0x13F78AC, "bl", 0x5568F6),
            (0x5568F8, "bl", 0x278256), (0x278258, "bl", 0x278246),
            (0x27825E, "bl", 0x4CB6B6), (0x278266, "bl", 0x4CB6E2),
            (0x13F72CC, "bl", 0x13F67D0), (0x13F685C, "bl", 0x13F5D2C),
            (0x13F602C, "bl", 0x13F4F2C), (0x13F68E8, "bl", 0x13F4F2C),
            (0x13F6032, "bl", 0x13F4F02), (0x13F68EE, "bl", 0x13F4F02),
            (0x13F74D8, "bl", 0x13F4F02), (0x13F8022, "bl", 0x13F4F02)),
        "mode3_examples": examples, "mode3_budget_units_per_second": 90000,
        "inner_seconds": {"aux_size": limit["aux_size_seconds"],
                          "aux_size_classes": limit["aux_size_classes"],
                          "large_size": limit["large_size_seconds"],
                          "large_size_classes": limit["large_size_classes"],
                          "high_rate": limit["high_rate_seconds"], "high_rate_classes": limit["high_rate_size_classes"],
                          "clock_paths": limit["clock_paths"]},
        "duration_stop_reason": reason, "stop_handler_other_dispatch_sites": [0x13F74D8, 0x13F8022],
        "outer_gate_region_codes": [0x102, 0x108, 0x109, 0x111, 0x113, 0x128, 0x129],
        "outer_query_stores_budget": False,
        "thermal_property": {"record_va": 0xC3AE30, "name_va": 0xDA36B7,
                             "name": "NOTIFY_OVERHEAT", "stop_priority_verified": NOT_RUN},
        "power_stop_chain": UNKNOWN, "live_safety_isolation": NOT_RUN,
    }


def lut_contract(image, calls):
    slots = image.literal(0x56C686, 0x026CE110)["value"] - 0x14
    slot_rows = []
    for ident in range(1, 5):
        row = image.ram(slots + ident * 4)
        slot_rows.append(dict(row, lut_id=ident, buffer_va=image.word(row["source_va"])))
    require([row["buffer_va"] for row in slot_rows] == [0x166C00, 0x167800, 0x168400, 0x169000],
            "LUT destination pointers mismatch")
    counts_va = image.literal(0x56C91E, 0xB74548)["value"]
    counts = struct.unpack("<8H", image.read(counts_va, 16))
    map_va = image.literal(0x56C36E, 0xB74A44)["value"]
    coordinates = list(struct.iter_unpack("<HH", image.read(map_va, 9**3 * 4)))
    require(len(set(coordinates)) == 729
            and all(bank < len(counts) and index < counts[bank] for bank, index in coordinates)
            and sum(counts) == len(coordinates), "LUT bank map is not bijective")
    desc_va = image.literal(0x56C944, 0x02823424)["value"] + 0x10
    caches_va = image.literal(0x2BECF6, 0x02C6B510)["value"]
    ctx0 = image.literal(0x484676, 0x02C30D7C)["value"]
    mmio = []
    for channel, (regs_pc, ram_pc) in enumerate(((0x48511E, 0x48512A), (0x485256, 0x485262),
                                                 (0x48537E, 0x48538A), (0x4854B4, 0x4854C0))):
        ctl, window = ((0x7C050800, 0x7C051E00), (0x7C052800, 0x7C053E00),
                       (0x7C058800, 0x7C05A600), (0x7C054800, 0x7C055E00))[channel]
        mmio.append({"channel": channel, "context_va": ctx0 + channel * 0x2190,
                     "bank_select_va": ctl + 0x300, "word_window_va": window,
                     "literals": [image.literal(regs_pc, ctl), image.literal(ram_pc, window)],
                     "stores": image.checks((regs_pc + 2, "str", "r1, [r0, #0x24]"),
                                            (ram_pc + 2, "str", "r1, [r0, #0x30]"))})
    command_va = image.tbb(0x29BD0A, "r1", 0x21)[0x14]
    require(command_va == 0x29BE56, "LUT IPC command selector mismatch")
    errors_va = image.literal(0x56C5BE, 0x0015A000)["value"] + 0xA
    return {
        "hooks": {
            "load_lut_request": image.hook(0x3F29A0, "push.w"),
            "AVIO_ReadLUTFile": image.hook(0x56C58E, "push.w", slots + 4, slots + 8,
                                           slots + 12, slots + 16, errors_va),
            "apply_view_assist": image.hook(0x56C3AE, "push.w", 0x0282348C, desc_va),
            "make_bank_descriptor": image.hook(0x56C906, "push", desc_va, slots),
            "gamma_request": image.hook(0x2BEBC0, "push", caches_va),
            "lut_blank_service": image.hook(0x2BEDB8, "push", caches_va),
            "lut_mmio_upload": image.hook(0x48AC90, "push.w", ctx0),
        },
        "incoming_direct_thumb_bl": calls,
        "parser": {"arguments": ["lut_id_1_to_4", "input_vlt_bytes", "byte_count"], "success_r0": 1,
                   "failure_r0": 0, "error_halfword_va": errors_va, "input_grids": [9, 17],
                   "output_grid": 9, "output_points": len(coordinates),
                   "max_rgb_input": 4032, "decimate_17_rule": "skip odd x|y|z, divide even coordinates by two",
                   "header_le16": [0xBEEF, 1], "point_bytes": 4, "buffer_used_bytes": 4 + 4 * len(coordinates),
                   "packed_point": "LE16 B[9:6]:G[11:6]:R[11:6], LE16 B[11:10]; each input rounded by bit 5",
                   "buffer_slots": slot_rows},
        "upload": {"command": 0x14, "command_case_va": command_va, "descriptor_va": desc_va,
                   "descriptor_entry": {"stride_bytes": 8, "count_le16_offset": 0, "data_pointer_offset": 4},
                   "bank_counts": list(counts), "bank_count_table_va": counts_va, "coordinate_map_va": map_va,
                   "queued_descriptor_cache_va": caches_va, "pending_flags_va": 0x026E9AF8,
                   "bank_selector_values": [1 + 2 * bank for bank in range(len(counts))], "max_words_per_bank": 125,
                   "mmio_contexts": mmio, "stock_upload_grid": 9, "hardware_other_grid_support": UNKNOWN},
        "literals": [image.literal(pc, value) for pc, value in (
            (0x56C686, 0x026CE110), (0x56C842, 0x02823424), (0x56C908, slots),
            (0x56C944, 0x02823424), (0x56C91E, counts_va), (0x56C36E, map_va),
            (0x2BECF6, caches_va), (0x2BEDC4, caches_va), (0x2BEDBA, 0x026E9AFC))],
        "instructions": image.checks(
            (0x56C5B4, "cmp", "r0, #4"), (0x56C646, "cmp", "r3, #0x11"), (0x56C64A, "cmp", "r3, #9"),
            (0x56C688, "movw", "r1, #0xbeef"), (0x56C68E, "ldr.w", "r0, [r0, r5, lsl #2]"),
            (0x56C692, "strh", "r1, [r0]"), (0x56C696, "strh", "r1, [r0, #2]"),
            (0x56C6AC, "orr.w", "r0, r5, r7"), (0x56C6B0, "orrs", "r0, r6"),
            (0x56C6B2, "lsls", "r0, r0, #0x1f"), (0x56C720, "movw", "r0, #0xfc0"),
            (0x56C898, "strh", "r1, [r0]"), (0x56C8A0, "strh", "r1, [r0, #2]"),
            (0x56C8C8, "asrs", "r2, r0, #1"), (0x56C8CE, "asrs", "r1, r0, #1"),
            (0x56C8D4, "asrs", "r0, r0, #1"), (0x56C926, "strh.w", "r3, [r1, r0, lsl #3]"),
            (0x56C940, "str", "r4, [r3, #4]"), (0x56C94E, "adds", "r4, r4, #4"),
            (0x56C4EC, "str", "r0, [sp, #0x3c]"), (0x2BEBE4, "movs", "r0, #0x14"),
            (0x2BED04, "ldr", "r1, [r4, #0x30]"), (0x2BED06, "str", "r1, [r2, #4]"),
            (0x48ACAC, "add.w", "r0, r6, r2, lsl #1"), (0x48ACB0, "str.w", "r0, [r1, #0x300]"),
            (0x48ACB6, "cmp", "r0, #0x7d"), (0x48ACCA, "str.w", "r7, [ip, r1, lsl #2]"),
            (0x48ACD4, "adds", "r4, #8"), (0x48ACD8, "cmp", "r2, #8"),
            (0x48ACE0, "str.w", "r0, [r1, #0x300]")),
        "edges": image.edges(
            (0x21BEF2, "bl", 0x3F29A0), (0x3F29DE, "bl", 0x685FEE),
            (0x56C74C, "bl", 0x56C360), (0x56C8D6, "b", 0x56C74C),
            (0x4A497A, "bl", 0x56C8D8), (0x4A49B2, "bl", 0x56C8D8),
            (0x56C902, "b", 0x56C3AE), (0x56C4E2, "bl", 0x56C906),
            (0x56C558, "bl", 0x2BEBC0), (0x2BEBFC, "bl", 0x29BC84),
            (0x29BE5C, "bl", 0x2BED4C), (0x2BED92, "b", 0x2BEC08),
            (0x2B6EBE, "bl", 0x2BEDB8), (0x2BEDC6, "bl", 0x2F63B4),
            (0x2BEDE0, "bl", 0x2F63B4), (0x2F63C8, "bl", 0x48AC90)),
        "card_vlt_to_request_direct_edge": UNKNOWN, "separate_capture_pipeline_lut": UNKNOWN,
    }


def hud_contract(image, calls, tasks):
    callback_base = image.literal(0xF708F8, 0x04795DA4)["value"]
    callback = image.ram(callback_base + 0x14)
    require(image.word(callback["source_va"]) == 0, "frame callback reset value mismatch")
    render_state = image.literal(0xF72690, 0x04816160)["value"]
    refresh_flag = image.literal(0x299BCE, 0x02C6B478)["value"]
    queue = image.literal(0x3CF4D2, 0x02C85510)["value"]
    require(image.tbb(0xF6EE86, "r0", 25)[0x13] == 0xF6F056, "uiTSK239 render event")
    require(image.tbb(0xF6F362, "r2", 12)[1] == 0xF6F372, "uiTSK239 EGL initialization selector")
    return {
        "hooks": {
            "pre_swap_dispatch": image.hook(0xF708F8, "ldr", callback["va"], render_state),
            "eglSwapBuffers": image.hook(0x38F5E2, "push.w", render_state),
            "AVIO_SetWfm": image.hook(0x5D7A62, "push", 0x026CE1B0),
            "dmp_context_base": image.hook(0x3693BC, "ldr"),
            "dmp_build_descriptor": image.hook(0x502734, "push.w"),
            "dmp_dual_submit": image.hook(0x3D2F4E, "push", queue),
            "gfx_refresh": image.hook(0x4884C6, "movw", refresh_flag, refresh_flag - 0xC),
        },
        "incoming_direct_thumb_bl_to_swap": calls,
        "tasks": {str(tid): tasks[tid] for tid in (9, 236, 239, 240)},
        "swap_tasks_on_traced_paths": {"0x00f6b2dc": [240], "0x00f72446": [239], "0x00f72698": [239]},
        "frame_boundary": {
            "ram_callback": callback, "initial_value": 0, "load_site_va": 0xF708FC,
            "install_from_render_table_va": 0xF70B32, "clear_site_va": 0xF70DE2,
            "table_ram_va": image.literal(0xF70B22, 0x04961200)["value"],
            "table_record_bytes": 24, "callback_word_in_record": 0xC,
            "indirect_call_va": 0xF70900, "stock_swap_wrapper_va": 0xF7268C,
            "r0_at_callback": "callee pointer, no explicit frame argument at this call site",
            "callback_return_used": False, "null_callback_result": 8,
            "covers_all_stock_swaps": False, "callback_frame_cadence_and_tearing": NOT_RUN,
        },
        "ram_state": {"render_state": image.ram(render_state, 0x10), "queue": image.ram(queue),
                      "pending_scanout": image.ram(refresh_flag),
                      "frame_counter_or_busy_word": image.ram(refresh_flag - 0xC),
                      "waveform_state": image.ram(0x026CE1B0, 16)},
        "dmp": {"base_va": image.literal(0x3693BC, 0x7C168000)["value"],
                "geometry_doorbell_offset": 0x10D0, "pixel_doorbell_offset": 0x10E0,
                "geometry_desc_offsets": [0, 4], "pixel_desc_offsets": [8, 12]},
        "stock_qemu_reference": {"evidence": "QEMU_VERIFIED", "stock_raster_run": "6032e2da-1f80-43eb-b767-049aa391d87a",
                                 "visible_framebuffer_pa": 0x08CBE800, "stride_bytes": 6400,
                                 "capture_width": 1024, "capture_height": 682,
                                 "plugin_callback_installed": NOT_RUN},
        "literals": [image.literal(pc, value) for pc, value in (
            (0xF708F8, callback_base), (0xF70B14, callback_base), (0xF70B22, 0x04961200),
            (0xF70DDE, callback_base), (0xF72690, render_state),
            (0x3CF4D2, queue), (0x299BCE, refresh_flag), (0x5D7A74, 0x026CE1B0))],
        "instructions": image.checks(
            (0xF708FC, "ldr", "r0, [r0, #0x14]"), (0xF708FE, "cbz", "r0, #0xf7090a"),
            (0xF70900, "blx", "r0"), (0xF7090A, "movs", "r0, #8"),
            (0xF70B24, "add.w", "r0, r0, r2, lsl #3"), (0xF70B30, "ldr", "r2, [r0, #0xc]"),
            (0xF70B32, "str", "r2, [r1, #0x14]"), (0xF70DE2, "str", "r0, [r1, #0x14]"),
            (0xF72694, "ldr", "r1, [r6, #0xc]"), (0xF72696, "ldr", "r0, [r6]"),
            (0x2B6DD8, "mvn", "r1, #0x10"), (0x299BD2, "subs", "r4, #0xc"),
            (0x488500, "movw", "r1, #0x1f68"), (0x488512, "str.w", "r3, [r4, #0x120]"),
            (0x48851C, "str.w", "r3, [r4, #0x124]"), (0x3D2FAE, "movw", "r0, #0x10d0"),
            (0x3D2FE0, "movw", "r0, #0x10e0"), (0x5D7A98, "strd", "r7, r6, [r0, #8]")),
        "edges": image.edges(
            (0xF6F286, "bl", 0xF6ED92), (0xF6F056, "b", 0xF6F1C6),
            (0xF6F1CE, "bl", 0xF6EBA2), (0xF6EBC0, "bl", 0xF708F8), (0xF70902, "bl", 0xF7268C),
            (0xF6F080, "bl", 0xF6F358), (0xF6F094, "bl", 0xF6F358),
            (0xF6F374, "bl", 0xF6E7D0), (0xF6E81A, "bl", 0xF6E6E8),
            (0xF6E6F8, "b", 0xF6E6B4), (0xF6E6C0, "bl", 0xF7221A),
            (0xF618EE, "bl", 0xF6106E), (0xF61080, "beq", 0xF610C2),
            (0xF610C4, "bl", 0xF60598), (0xF606AA, "bl", 0xFAB474), (0xFAB476, "bl", 0xF66E88),
            (0xF66FDA, "bl", 0xF67D90), (0xF6700A, "bl", 0xF67D90),
            (0xF67D9E, "bl", 0xF6B2CE), (0x38F6CC, "bl", 0x3B8648), (0x38F6F4, "bl", 0x3B8660),
            (0x3B8652, "bl", 0x50298E), (0x3B867C, "bl", 0x50299A),
            (0x502994, "bl", 0x50280E), (0x5029B0, "bl", 0x50280E), (0x50282C, "bl", 0x502734),
            (0x50276E, "bl", 0x4D39E8), (0x5027B0, "bl", 0x4D390C),
            (0x502836, "bl", 0x4CFDCC), (0x5027FE, "bl", 0x4CFDCC), (0x4CFDD2, "bl", 0x3CF4C2),
            (0x3CF40A, "bl", 0x3CF7DA), (0x3CF7EE, "bl", 0x3CF71C), (0x3CF77C, "bl", 0x3D2F4E),
            (0x3D2FB2, "bl", 0x3693CA), (0x3D2FE8, "b.w", 0x3693CA),
            (0x2B6DF6, "bl", 0x29981C), (0x299850, "bl", 0x299BCC), (0x299C26, "bl", 0x2F6BAC),
            (0x2F6BBA, "b.w", 0x4884C6), (0x5D7AC2, "b", 0x5D7A24)),
        "all_indirect_swap_task_contexts": UNKNOWN,
    }


def entry_surfaces(image, rootfs1, rootfs2):
    raw = image.parts["postboot5"]
    ptp = ptp_extension_evidence(raw, standard_ptp_prefixes(raw))["operations"]
    require([row["opcode"] for row in ptp] == [0x9102, 0x9103, 0x9104, 0x9801, 0x9802, 0x9803, 0x9805],
            "unexpected PTP extension set")
    ptp_base = BASES["postboot5"]
    services = {}
    for name in ("psm", "ptpip", "usbd"):
        path = f"/usr/pvc/bin/{name}"
        link = rootfs1.entries[path]
        data = rootfs2.read_file(path)
        require(link.kind == "symlink" and link.target == "/mnt/rfs2" + path
                and data[:6] == b"\x7fELF\x01\x01" and data[18:20] == b"\x28\x00",
                "unexpected rootfs service boundary")
        services[name] = {"rootfs1_symlink": link.target, "rootfs2_elf_bytes": len(data),
                          "rootfs2_elf_sha256": sha256(data).hexdigest()}
    mount_script = "/etc/init.d/netstart"
    require(b"mount -t squashfs -n -r /dev/mtdblock1 /mnt/rfs2" in rootfs1.read_file(mount_script),
            "rootfs2 mount binding")
    resources = []
    for path in (r"\PRIVATE\PANA_GRP\PAVC\LUMIX\CACHE.DAT",
                 r"\PRIVATE\PANA_GRP\PAVC\LUMIX\ACTV\SERIAL.LST",
                 r"\PRIVATE\PANA_GRP\PAVC\LUMIX\ACTV\ACTIVE.LST"):
        token = path.encode("ascii") + b"\0"
        pos = image.parts["program"].find(token)
        require(pos >= 0, "missing stock SD path")
        resources.append({"path": path, "program_va": PROGRAM + pos})
    mask = br"\????????.VLT" + b"\0"
    instruction = image.check(POST3 + 0x1B6FE, "adr", "r2, #0x200")
    mask_va = ((instruction["va"] + 4) & ~3) + 0x200
    require(image.read(mask_va, len(mask)) == mask, "VLT filename mask mismatch")
    activation_path = image.check(0x664982, "adr", "r1, #0x23c")
    require(((activation_path["va"] + 4) & ~3) + 0x23C == resources[-1]["program_va"],
            "SD activation path binding")
    return {
        "sd": {"classification": HARDWARE_UNKNOWN, "stock_paths": resources,
               "activation_file_is_signed": True, "vlt_mask": mask[:-1].decode("ascii"), "vlt_mask_va": mask_va,
               "vlt_mask_instruction": instruction,
               "activation_input": {"parser_va": 0x664956, "path_load": activation_path, "requested_bytes": 128,
                                    "read_edge": image.edges((0x6649C0, "bl", 0x48EF84))[0],
                                    "length_gate": image.check(0x6649C8, "cmp", "r0, #0x80")}},
        "ptp": {"classification": HARDWARE_UNKNOWN,
                "operations": [{"opcode": row["opcode"],
                                "case_va": ptp_base + row["case_offset"],
                                "handler_va": ptp_base + row["handler_offset"],
                                "call": image.edges((ptp_base + row["call_offset"], "bl",
                                                     ptp_base + row["handler_offset"]))[0]}
                               for row in ptp],
                "unadvertised_default_opcode": 0x9804, "unadvertised_default_response": 0x2005,
                "default_compare": image.checks((0x1C66D8A, "cmp", "r1, #0xfe"),
                    (0x1C66D8E, "cmp", "r1, #0xff"), (0x1C66D92, "sub.w", "r1, r1, #0x100"),
                    (0x1C66D96, "subs", "r1, #1"), (0x1C66D9A, "movw", "r0, #0x2005"),
                    (0x1C66D9E, "strh", "r0, [r4, #6]"))},
        "linux": {"classification": HARDWARE_UNKNOWN, "services": services,
                  "mount_script": mount_script, "rootfs2_mount": "/mnt/rfs2",
                  "execution_context": "Linux user space on A7 CPU3"},
        "qemu": {"classification": "RAM_PLUGIN_NOT_RUN", "qemu_ram_plugin_ready": [],
                 "readiness_label_after_runtime_validation": "QEMU_RAM_PLUGIN_READY",
                 "stock_qemu_hud_scanout": "QEMU_VERIFIED"},
    }


def analyze_parts(parts):
    """Build the registry from verified component bytes."""
    for name, base in BASES.items():
        if name != "program":
            stock.load_header(parts[name], base)
    parsed = video.parse_program(parts["program"])
    rootfs1, rootfs2 = (SquashFS(parts[name]) for name in ("rootfs1", "rootfs2"))
    menu = video.menu_data(rootfs1.read_file(video.MENU_PATH))
    tasks = {}
    task_config = task_rows(parts["program"])
    for tid, expected in {9: 0x2B6DB1, 236: 0x3CF3F9, 239: 0xF6F287, 240: 0xF617A5}.items():
        site, pointer = task_config[tid]
        require(pointer == expected, f"uiTSK{tid:03d}: task entry mismatch")
        tasks[tid] = {"name": f"uiTSK{tid:03d}", "create_site_va": site, "entry_thumb_pointer": pointer}
    with Thumb() as thumb:
        image = Image(parts, thumb)
        calls = incoming_calls(image)
        return {
            "schema": 1,
            "target": {"model": "MC892", "version_bcd": "0240", "member_sha256": stock.MEMBER_SHA},
            "components": {name: {"link_base": base, "sha256": sha256(parts[name]).hexdigest(),
                                  "size": len(parts[name])} for name, base in BASES.items()},
            "address_basis": "stock link VA; runtime permissions and hardware entry require a live check",
            "direct_call_scope": "aligned immediate T32 BL in program and postboot1 through postboot5",
            "safety_invariants": SAFETY,
            "capabilities": {
                "all_i_400m": video_contract(image, parsed, menu),
                "record_duration": duration_contract(image, parsed, calls[0x13F9972]),
                "lut_view_assist": lut_contract(image, calls[0x56C58E]),
                "osd_hud": hud_contract(image, calls[0x38F5E2], tasks),
            },
            "runtime_entry_surfaces": entry_surfaces(image, rootfs1, rootfs2),
            "hardware": NOT_RUN,
        }


def analyze(firmware=None, key_file=video.KEY):
    return analyze_parts(load_parts(firmware or video.default_archive(), key_file))


def render(registry):
    return json.dumps(registry, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path, nargs="?", default=video.default_archive())
    parser.add_argument("--key-file", type=Path, default=video.KEY)
    args = parser.parse_args(argv)
    try:
        print(render(analyze(args.firmware, args.key_file)), end="")
    except (OSError, ValueError, BadZipFile) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
