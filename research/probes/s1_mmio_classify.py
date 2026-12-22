"""Classify uncovered MC892 V2.40 MMIO pages using in-memory S1 disassembly."""
import argparse
import base64
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import struct
import sys

import inspect_container
import s1_re_index as index


ROOT = index.ROOT
ABI = ROOT / "registry/mc892_rtos_abi.json"
OUTPUT = ROOT / "registry/mc892_unmodeled_top15.json"
VERIFIED = "DISASM_VERIFIED"
UNKNOWN = "UNKNOWN"
TRANSFERS = {"READ_T32", "WRITE_T32", "READ_A32", "WRITE_A32"}
IMM = re.compile(r"#-?(?:0x[0-9a-f]+|\d+)")
HEX = index.hexaddr


def ranked_pages(catalog, windows):
    """Rank by verified transfers, filtering on live board window intersection."""
    refs = index.catalog_refs(catalog)
    ranked = []
    for key, record in catalog["pages_4k"].items():
        page = int(key, 16)
        accesses = [row for row in index.page_refs(refs, record)
                    if catalog["levels"][row[6]] == VERIFIED and
                    catalog["operations"][row[3]] in TRANSFERS]
        if accesses:
            overlap = [w for w in windows if w.start < page + index.PAGE and w.end > page]
            ranked.append((page, accesses, overlap))
    return sorted(ranked, key=lambda row: (-len(row[1]), row[0]))


def immediate_target(args):
    operand = args.rsplit(", ", 1)[-1]
    return index.int_operand(operand) if IMM.fullmatch(operand) else None


def returns(op, args):
    return (op in {"bx", "bxj", "tbb", "tbh", "udf", "bkpt"} or
            (op.startswith(("pop", "ldm")) and re.search(r"\bpc\b", args)) or
            (op.startswith(("ldr", "mov")) and args.startswith("pc,")))


def walk_function(dis, image, entry, thumb, *, span=0x1000):
    """Decode reachable local blocks, keeping calls and branch boundaries."""
    found = {}
    active = [entry]
    stop = min(entry + span, len(image.data))
    while active:
        start = active.pop()
        if start in found or not entry <= start < stop:
            continue
        for row in dis.rows(image.data, start, stop, thumb):
            pc, _, op, args = row
            if pc in found:
                break
            found[pc] = row
            if op in index.BRANCH - index.CALL:
                target = immediate_target(args)
                if target is not None:
                    active.append(target)
            if op in {"b", "bal"} or returns(op, args):
                break
    return found


def call_target(image, row, thumb):
    pc, _, op, args = row
    target = immediate_target(args)
    if op not in index.CALL | {"b", "bal"} or target is None:
        return None
    return ((image.va(pc) + target - pc) & 0xFFFFFFFF, thumb != (op == "blx"))


def locate_va(images, address):
    for image in images:
        for start, end, base in image.regions:
            if base <= address < base + end - start:
                return image, start + address - base
        offset = address - image.base
        if 0 <= offset < len(image.data) and image.va(offset) == address:
            return image, offset
    raise ValueError(f"VA outside analyzed images: {HEX(address)}")


class FirmwareEvidence:
    """Resolve curated paths against the current in-memory image and decoder."""

    def __init__(self, dis, images):
        self.dis = dis
        self.images = images
        self.cache = {}

    def decoded(self, va, thumb):
        image, site = locate_va(self.images, va)
        rows = self.dis.rows(image.data, site, site + 4, thumb, count=1)
        if not rows:
            raise ValueError(f"cannot decode anchor at {HEX(va)}")
        return image, rows[0]

    def instruction(self, va, thumb, expected=None):
        image, (site, size, op, args) = self.decoded(va, thumb)
        if expected is not None and (op, args) != expected:
            raise ValueError(f"instruction anchor changed at {HEX(va)}")
        return {"segment": image.name, "va": HEX(va), "segment_offset": HEX(site),
                "isa": "T32" if thumb else "A32", "size_bytes": size,
                "mnemonic": op, "operands": args}

    def body(self, entry, thumb):
        key = entry, thumb
        if key not in self.cache:
            image, start = locate_va(self.images, entry)
            self.cache[key] = {image.va(pc): row for pc, row in
                               walk_function(self.dis, image, start, thumb).items()}
        return self.cache[key]

    def edge(self, entry, site, thumb, target):
        image, _ = locate_va(self.images, entry)
        row = self.body(entry, thumb).get(site)
        if row is None or call_target(image, row, thumb) != target:
            raise ValueError(f"direct edge changed at {HEX(site)}")
        return {"entry_va": HEX(entry), "instruction": self.instruction(site, thumb),
                "target_va": HEX(target[0]), "target_isa": "T32" if target[1] else "A32"}

    def literal(self, va, thumb, expected):
        image, (site, _, op, args) = self.decoded(va, thumb)
        literal = index.pc_literal(image.data, site, thumb)
        if not literal or op != "ldr" or "[pc" not in args:
            raise ValueError(f"literal instruction changed at {HEX(va)}")
        _, pool, _ = literal
        if not 0 <= pool <= len(image.data) - 4 or index.U32.unpack_from(image.data, pool)[0] != expected:
            raise ValueError(f"literal target changed at {HEX(va)}")
        return {"instruction": self.instruction(va, thumb), "pool_va": HEX(image.va(pool)),
                "value": HEX(expected)}

    def pair(self, va, thumb, expected):
        image, (site, _, _, _) = self.decoded(va, thumb)
        low = index.wide_move(image.data, site - 4, thumb, False)
        high = index.wide_move(image.data, site, thumb, True)
        if (not low or not high or low[0] != high[0] or low[2] != high[2] or
                (high[1] << 16 | low[1]) != expected):
            raise ValueError(f"MOVW/MOVT anchor changed at {HEX(va)}")
        return {"instructions": [self.instruction(v, thumb) for v in (va - 4, va)],
                "value": HEX(expected)}

    def string(self, entry, site, target, expected, *, mov_pair=False, basename=False):
        if site not in self.body(entry, False):
            raise ValueError(f"string xref outside anchored body at {HEX(site)}")
        load = self.pair(site, False, target) if mov_pair else self.literal(site, False, target)
        image, offset = locate_va(self.images, target)
        raw = image.data[offset:offset + 240].split(b"\0", 1)
        value = raw[0].rsplit(b"\\", 1)[-1] if basename else raw[0]
        if len(raw) != 2 or value != expected.encode("ascii"):
            raise ValueError(f"firmware string anchor changed at {HEX(target)}")
        return {"entry_va": HEX(entry), "string_segment": image.name, "string_va": HEX(target),
                "string_segment_offset": HEX(offset), "text": expected,
                "text_scope": "source basename" if basename else "complete string",
                "address_load": load}


# Paths were located by reverse direct-branch searches. Every listed edge,
# string load and final access is checked again, including interworking branches.
CDU_START = (
    (0x14FCD54, 0x14FCD74, 0x18499D0, "VCL_ER VclCduJpegControlDec::startCdu()"),
    (0x14FE008, 0x14FE028, 0x1849D60, "VCL_ER VclCduJpegControlEnc::startCdu()"),
)
SEMANTIC_PATHS = {
    0x7C064000: [(0, ((0x14FCDDC, 0x14FC558, False),), 0x14FC58C),
                 (1, ((0x14FE090, 0x14FD700, False),), 0x14FD734)],
    0x7C074000: [(0, ((0x14FCDDC, 0x14FC558, False),), 0x14FC5B8),
                 (1, ((0x14FE090, 0x14FD700, False),), 0x14FD760)],
    0x7C080000: [(0, ((0x14FCDD4, 0x14FC4F8, False), (0x14FC538, 0x37874C, True)), 0x3787CC),
                 (1, ((0x14FE118, 0x14FD620, False), (0x14FD650, 0x379010, True)), 0x3790B8)],
    0x7C090000: [(0, ((0x14FCDD4, 0x14FC4F8, False), (0x14FC538, 0x37874C, True)), 0x378764),
                 (1, ((0x14FE118, 0x14FD620, False), (0x14FD650, 0x379010, True)), 0x379030)],
}
JPD = (0x153731C, 0x1537334, 0x185E7F0, "void Jpd::setStreamBuffParam(const JPD_BUFF_INFO&)")
JPU_ENC = (0x1501BD0, 0x1501BF4, 0x184AF40, "VCL_ER VclJpuControlEnc::prepareJpu(VCL_BANDLIMIT_TYPE)")

TASK_PATHS = {
    0x7C00C000: [(52, ((0x2A41AA, 0x2A409C, True), (0x2A40EA, 0x57376A, True),
                      (0x5737E2, 0x600B70, True)), 0x600C1A)],
    0x7C00E000: [
        (53, ((0x2A44B6, 0x2A438C, True), (0x2A43C6, 0x573E32, True),
              (0x573E6A, 0x604D38, True)), 0x604D54),
        (54, ((0x2A45D0, 0x2A438C, True), (0x2A43C6, 0x573E32, True),
              (0x573E6A, 0x604D38, True)), 0x604D54),
        (55, ((0x2A46CC, 0x573E94, True), (0x573E96, 0x6032E0, True)), 0x6032E8),
        (56, ((0x21CB44, 0x21C5CE, True), (0x21C664, 0x574806, True),
              (0x574830, 0x605BD8, True)), 0x605BF4),
    ],
    0x7C00F000: [(56, ((0x21CB44, 0x21C5CE, True), (0x21C65A, 0x5747EE, True),
                      (0x5747F0, 0x605938, True)), 0x605958)],
    0x7C074000: [(49, ((0x59D4FA, 0x59D290, True), (0x59D38A, 0x59D16C, True),
                      (0x59D1FE, 0x5E0BE2, True), (0x5E0BE4, 0x66EE9A, True)), 0x66EEA2)],
}

# Tail of each page-specific completion callback after the task's indirect call.
CDU_COMPLETION = {
    0x7C064000: (((0x14FE220, 0x14FDA78, False), (0x14FDA88, 0x14FD700, False)), 0x14FD734),
    0x7C074000: (((0x14FE1B8, 0x5E0BE2, True), (0x5E0BE4, 0x66EE9A, True)), 0x66EEA2),
    0x7C080000: (((0x14FE26C, 0x14FDE84, False), (0x14FDF0C, 0x14FD670, False),
                  (0x14FD688, 0x378EEE, True)), 0x378F80),
    0x7C090000: (((0x14FE26C, 0x14FDE84, False), (0x14FDF0C, 0x14FD670, False),
                  (0x14FD688, 0x378EEE, True)), 0x378F06),
}
JPU_COMPLETION = (((0x1501B6C, 0x1501904, False), (0x1501978, 0x1537F5C, False)), 0x1537F6C)


def context_key(row):
    return row[0], row[7], not row[3] % 2


def access_anchor(evidence, page, row):
    segment, site, offset, op, origin, width, _, context, _ = row
    image = evidence.images[segment]
    thumb = not op % 2
    insn = evidence.instruction(image.va(site), thumb)
    transfer = index.TRANSFER.fullmatch(insn["mnemonic"])
    size = {None: 4, "b": 1, "h": 2, "d": 8, "sb": 1, "sh": 2}
    direction = "read" if op in (10, 11) else "write"
    if (not transfer or size[transfer[2]] != width or
            transfer[1] != ("ldr" if direction == "read" else "str")):
        raise ValueError(f"transfer changed at {insn['va']}")
    return {"instruction": insn, "address": HEX(page + offset), "page_offset": HEX(offset),
            "width_bytes": width, "direction": direction, "context_va": HEX(image.va(context)),
            "address_producer": evidence.instruction(image.va(origin), thumb)}


def path(evidence, page, accesses, entry, thumb, edges, site):
    calls = []
    for at, dest, dest_thumb in edges:
        calls.append(evidence.edge(entry, at, thumb, (dest, dest_thumb)))
        entry, thumb = dest, dest_thumb
    image, offset = locate_va(evidence.images, site)
    matches = [r for r in accesses if evidence.images[r[0]].name == image.name and
               r[1] == offset and context_key(r)[2] == thumb]
    if len(matches) != 1 or site not in evidence.body(entry, thumb):
        raise ValueError(f"page {HEX(page)} has no anchored path to {HEX(site)}")
    return {"status": VERIFIED, "calls": calls, "access": access_anchor(evidence, page, matches[0])}


def instruction_checks(evidence, thumb, checks):
    return [evidence.instruction(va, thumb, (op, args)) for va, op, args in checks]


def verify_callback(evidence, tasks, kind):
    if kind == "cdu":
        task, task_entry, event_load, event_object = 149, 0x16CE9E0, 0x16CE9E8, 0xC73FA4
        table_load, table, task_pair, slot_index = 0x16CE9F4, 0x17D1920, 0x16CEA04, 0x16CEA5C
        dispatch, register, setup, callback, named = 0x16CEA7C, 0x14FDAE4, 0x14FDB10, 0x14FE27C, 0x14FE12C
        slot_calls = [(0, 0x14FE0B4), (2, 0x14FE0C0), (9, 0x14FE0D0), (11, 0x14FE0DC)]
        start, signature = 0x14FE008, (0x14FE12C, 0x14FE164, 0x1849D90,
                                       "void VclCduJpegControlEnc::invokeIntrCompEnc()")
        rows, wrapper_call = 31, 0x14FE28C
    else:
        task, task_entry, event_load, event_object = 150, 0x16CE91C, 0x16CE924, 0xC73FA8
        table_load, table, task_pair, slot_index = 0x16CE92C, 0x17D1860, 0x16CE940, 0x16CE998
        dispatch, register, setup, callback, named = 0x16CE9B8, 0x150135C, 0x1501388, 0x1501B7C, 0x1501AD8
        slot_calls = [(27, 0x1501C8C)]
        start, signature = 0x1501BD0, (0x1501AD8, 0x1501AF4, 0x184AED0,
                                       "void VclJpuControlEnc::invokeIntrCompEnc()")
        rows, wrapper_call = 24, 0x1501B8C
    if tasks[task]["entry_va"] != HEX(task_entry) or tasks[task]["isa"] != "A32":
        raise ValueError("callback task identity changed")
    image, offset = locate_va(evidence.images, table)
    table_rows = [(offset + i * 8, mask, slot) for i, (mask, slot) in
                  enumerate(struct.iter_unpack("<II", image.data[offset:offset + rows * 8]))]
    slots = []
    for slot, call in slot_calls:
        [(at, mask, _)] = [row for row in table_rows if row[2] == slot]
        slots.append({"slot": slot, "event_mask": HEX(mask), "table_row_va": HEX(image.va(at)),
                      "slot_operand": evidence.instruction(call - 4, False, ("mov", f"r1, #{hex(slot) if slot >= 10 else slot}")),
                      "registration_call": evidence.edge(start, call, False, (register, False))})
    return {
        "status": VERIFIED, "task": tasks[task], "slots": slots,
        "event_object_load": evidence.literal(event_load, False, event_object),
        "slot_table_load": evidence.literal(table_load, False, table),
        "callback_table_load": evidence.pair(task_pair, False, 0x04F784A4),
        "task_dispatch": instruction_checks(evidence, False, (
            (slot_index, "ldr", "r3, [r3, #4]"),
            (slot_index + 12, "add", "r2, r7, r3, lsl #3"),
            (slot_index + 16, "ldr", "r3, [r2]"),
            (dispatch - 4, "ldr", "r0, [r2, #4]"), (dispatch, "blx", "r3"),
        )),
        "callback_address": evidence.pair(setup, False, callback),
        "callback_descriptor_store": evidence.instruction(setup + 4, False, ("str", "r3, [sp, #8]")),
        "callback_registration_call": evidence.edge(register, setup + 16, False, (0x16CE2A4, False)),
        "callback_table_store_base": evidence.pair(0x16CE2BC, False, 0x04F784A4),
        "callback_table_store": instruction_checks(evidence, False, (
            (0x16CE2AC, "ldr", "r2, [r0]"), (0x16CE2C0, "ldr", "r1, [r0, #4]"),
            (0x16CE2C4, "str", "r1, [r3, r2, lsl #3]"),
            (0x16CE2D4, "str", "r2, [r3, #4]"),
        )),
        "callback_to_named_handler": evidence.edge(callback, wrapper_call, False, (named, False)),
        "handler_signature": evidence.string(*signature),
    }


def jpu_event_producer(evidence):
    """Validate the adjacent JPU register write and producer for task 150's mask."""
    return {
        "gic_intid_status": UNKNOWN,
        "register_base": evidence.pair(0x16CE570, False, 0x7C156000),
        "register_write": instruction_checks(evidence, False, (
            (0x16CE574, "mov", "r2, #4"), (0x16CE578, "str", "r2, [r3, #4]"),
        )),
        "event_object_address": evidence.pair(0x16CE580, False, 0xC73FA8),
        "event_argument": instruction_checks(evidence, False, (
            (0x16CE584, "ldr", "r0, [r3]"), (0x16CE588, "mov", "r1, #1"),
        )),
        "set_event": evidence.edge(0x16CE568, 0x16CE58C, False, (0x363C48, True)),
    }


def cdu_irqs(evidence, callback):
    """Bind GIC handler bodies to both guarded writes to the CDU event object."""
    routes = []
    cases = (
        (320, 0x215CE0, 0x29D978, 0x47A93C, 0x16CE8C4, 0x7C060000, 0x16CE8E8, 8, 0x16CE910, 0),
        (323, 0x215D1C, 0x29D99A, 0x47A924, 0x16CE7E8, 0x7C060000, 0x16CE80C, 0x20, 0x16CE834, 2),
        (326, 0x215D58, 0x29D9B2, 0x47A90C, 0x16CE738, 0x7C070000, 0x16CE75C, 0x1000, 0x16CE784, 9),
        (329, 0x215D94, 0x29D9D4, 0x47A8F4, 0x16CE65C, 0x7C070000, 0x16CE680, 0x4000, 0x16CE6A8, 11),
    )
    for intid, reg, stub, veneer, handler, base, set_site, set_mask, clear_site, slot in cases:
        mask = int(next(row["event_mask"] for row in callback["slots"] if row["slot"] == slot), 16)
        first_branch = evidence.instruction(stub + 6, True)
        second_branch = evidence.instruction(handler + 20, False)
        for insn, mnemonic, dest in ((first_branch, "bpl", stub + 12),
                                      (second_branch, "beq", clear_site - 12)):
            image, offset = locate_va(evidence.images, int(insn["va"], 16))
            if insn["mnemonic"] != mnemonic or image.va(offset) - offset + immediate_target(insn["operands"]) != dest:
                raise ValueError(f"IRQ {intid} selector branch changed")
        events = []
        for site, bits, bit1 in ((set_site, set_mask, 1), (clear_site, mask, 0)):
            events.append({
                "second_read_bit1": bit1, "event_mask": HEX(bits),
                "event_object_address": evidence.pair(site - 8, False, 0xC73FA4),
                "event_handle_load": evidence.instruction(site - 4, False, ("ldr", "r0, [r3]")),
                "argument": evidence.instruction(site, False, ("mov", f"r1, #{hex(bits) if bits >= 10 else bits}")),
                "set_event": evidence.edge(handler, site + 4, False, (0x363C48, True)),
            })
        routes.append({
            "intid": intid, "id_operand": evidence.instruction(reg - 4, True, ("movw", f"r0, #{hex(intid)}")),
            "registered_thumb_handler": evidence.literal(reg - 12, True, stub | 1),
            "registration_arguments": instruction_checks(evidence, True, (
                (reg - 10, "add", "r1, sp, #0x18"), (reg - 8, "strd", "r4, r0, [sp, #0x18]"),
            )),
            "registration_call": evidence.edge(reg - 12, reg, True, (0x4CB444, True)),
            "selector_address": HEX(base + 0xC), "thumb_selector_base": evidence.literal(stub, True, base),
            "thumb_selector": instruction_checks(evidence, True, (
                (stub + 2, "ldr", "r0, [r0, #0xc]"), (stub + 4, "lsls", "r0, r0, #0x1e"),
            )) + [first_branch],
            "first_read_bit1_for_a32_handler": 1,
            "static_path_condition": "the A32 path requires the first selector read to be set; "
                                     "its clear arm requires a change before the second read",
            "thumb_tail": evidence.edge(stub, stub + 8, True, (veneer, True)),
            "interworking_bx": evidence.instruction(veneer, True, ("bx", "pc")),
            "arm_tail": evidence.edge(veneer + 4, veneer + 4, False, (handler, False)),
            "arm_selector_base": evidence.pair(handler + 8, False, base),
            "arm_selector": instruction_checks(evidence, False, (
                (handler + 12, "ldr", "r3, [r3, #0xc]"), (handler + 16, "tst", "r3, #2"),
            )) + [second_branch],
            "event_paths": events, "slot_if_second_read_clear": slot,
        })
    return {
        "status": VERIFIED, "scope": "CDU driver-level IRQ routes; page-to-wire binding and runtime timing UNKNOWN",
        "table_va": "0x02C6CDB8",
        "registration_table": evidence.literal(0x4CB480, True, 0x02C6CDB8),
        "registration_indexed_store": instruction_checks(evidence, True, (
            (0x4CB48A, "ldr", "r2, [r4, #4]"), (0x4CB490, "add", "r1, r1, r5, lsl #3"),
            (0x4CB494, "str", "r2, [r1, #4]"),
        )),
        "iar_to_dispatch": evidence.edge(0x6D2CE0, 0x6D2D1C, False, (0x4CB428, True)),
        "dispatch_table": evidence.literal(0x4CB430, True, 0x02C6CDB8),
        "dispatch_indexed_call": instruction_checks(evidence, True, (
            (0x4CB432, "add", "r0, r1, r0, lsl #3"), (0x4CB436, "ldr", "r0, [r0, #4]"),
            (0x4CB43A, "blx", "r0"),
        )),
        "routes": routes,
    }


PAGE_NOTES = {
    0x7C00E000: ("P2", "Task paths converge on large write sets; +0x830 is read and written.",
                 "Preserve read-modify-write and ordered programming before assigning side effects."),
    0x7C074000: ("P1", "CDU encode/decode control and completion reads; +0x000 is updated under CPU IRQ masking.",
                 "Preserve control state and reproduce a named completion path before driving IRQs."),
    0x7C094000: ("P3", "Six local contexts co-access 0x7C090000; +0x000 dominates, with distinct control accesses.",
                 "Trace the shared callers before assigning the 0x7C090000 CDU semantics to this window."),
    0x7C185000: ("P3", "Read/write traffic at +0x008 and co-access to 0x7C18A000.",
                 "Trace the paired register updates before modeling completion or IRQ behavior."),
    0x7C098000: ("P3", "An anchored context accesses this page and 0x7C0900A0/+0xA8.",
                 "Recover the +0x000 read-modify-write contract before assigning a device."),
    0x7C090000: ("P1", "CDU start/stop paths use +0x018 and share control routines with 0x7C080000.",
                 "Preserve +0x018 bit updates and the selection between the companion control pages."),
    0x7C00F000: ("P2", "ThreadX task 56 also reaches the distinct 0x7C00E000 helpers.",
                 "Capture exact ordered writes and the caller's selection before merging the two pages."),
    0x7C157000: ("P1", "JPEG JPU/JPD encode preparation, decoder stream-buffer writes and encode completion writes.",
                 "Preserve buffer configuration and model the adjacent JPU control-page handshake before hardware completion."),
    0x7C00C000: ("P2", "ThreadX task 52 reaches the +0x4BC write; +0x3C8 has both read and write sites.",
                 "Trace ordered writes and +0x3C8 readback; an unconditional zero would lose state."),
    0x7C078000: ("P3", "Twelve local contexts co-access 0x7C068000; one also touches 0x7C090000.",
                 "Keep the local co-access pair while tracing ownership and reset behavior."),
    0x7C181000: ("P3", "Frequent +0x004 accesses; two local contexts also access 0x7C18C500.",
                 "Trace companion accesses before assuming that all 0x7C18 pages share a device."),
    0x7C194000: ("P3", "Recurring +0x01C updates and co-access to 0x7C193000 and 0x7C195000.",
                 "Check which +0x01C fields are ordinary state and which require device effects."),
    0x7C080000: ("P1", "CDU start and stop paths update +0x018 in a companion window of 0x7C090000.",
                 "Model selector-dependent +0x018 updates with the named CDU paths."),
    0x7C0A2000: ("P2", "A bounded +0x004 status poll saves, clears and restores +0x008.",
                 "A zero-only device can exhaust the poll and select the failure return."),
    0x7C064000: ("P1", "The paired CDU control page uses only +0x000 in the resolved transfers.",
                 "Preserve +0x000 read-modify-write and the driver selector shared with 0x7C074000."),
}


def register_census(accesses):
    counts = defaultdict(Counter)
    for row in accesses:
        counts[row[2], row[5]]["read" if row[3] in (10, 11) else "write"] += 1
    return [{"offset": HEX(offset), "width_bytes": width, "reads": values["read"],
             "writes": values["write"], "accesses": values.total()}
            for (offset, width), values in sorted(counts.items(), key=lambda item: (-item[1].total(), item[0]))]


def task_records(images, abi, registrations):
    config = abi["kernel"]["tasks"]
    program = images[0]
    entries, _ = index.task_configs(program.data, index.boot_path(program.data, *config["initializer_span"]))
    sites = {task: program.va(site) for site, task, _ in entries}
    return {number: {"id": number, "label": f"uiTSK{number:03d}", "registration_site_va": HEX(sites[number]),
                     "entry_va": HEX(images[segment].va(entry)), "segment": images[segment].name,
                     "isa": mode, "stack_bytes": stack}
            for number, segment, entry, mode, stack in registrations}


def group_contexts(ranked):
    groups = defaultdict(lambda: defaultdict(list))
    for page, accesses, _ in ranked:
        for row in accesses:
            groups[context_key(row)][page].append(row)
    return groups


def context_evidence(evidence, page, accesses, groups, linked):
    by_context = defaultdict(list)
    for row in accesses:
        by_context[context_key(row)].append(row)
    preferred = {}
    for anchor in linked:
        insn = anchor["instruction"]
        preferred.setdefault((insn["segment"], anchor["context_va"], insn["isa"]), int(insn["va"], 16))

    def identity(key):
        segment, entry, thumb = key
        image = evidence.images[segment]
        return image.name, HEX(image.va(entry)), "T32" if thumb else "A32"

    def order(key):
        return (identity(key) not in preferred, -len(by_context[key]), key)

    representatives = []
    paired = defaultdict(list)
    for key in sorted(by_context, key=order):
        segment, entry, thumb = key
        image = evidence.images[segment]
        rows = by_context[key]
        _, va, _ = identity(key)
        site = preferred.get(identity(key))
        if len(representatives) < 5:
            primary = min(rows, key=lambda row: (image.va(row[1]) != site, row[3] not in (12, 13), row[1]))
            representatives.append({
                "context_va": va, "isa": "T32" if thumb else "A32", "segment": image.name,
                "context_basis": "P6-I locally decoded context",
                "page_accesses": len(rows), "anchor": access_anchor(evidence, page, primary),
            })
        for other, peers in sorted(groups[key].items()):
            if other != page:
                paired[other].append((rows[0], peers[0]))
    co_access = []
    for other, pairs in sorted(paired.items(), key=lambda item: (-len(item[1]), item[0])):
        left, right = pairs[0]
        co_access.append({"page": HEX(other), "shared_local_contexts": len(pairs),
                          "sample": [access_anchor(evidence, page, left), access_anchor(evidence, other, right)]})
    return representatives, len(by_context), co_access


def window_record(window):
    return {"start": HEX(window.start), "size": window.size, "device": window.name, "kind": window.kind}


def classify_page(evidence, page, accesses, groups, tasks, *, windows=()):
    semantics, labels, task_paths = [], [], []
    if page in SEMANTIC_PATHS:
        subsystem = "JPEG_CDU_CONTROL"
        for number, edges, site in SEMANTIC_PATHS[page]:
            name = CDU_START[number]
            semantics.append(path(evidence, page, accesses, name[0], False, edges, site))
            labels.append(evidence.string(*name))
        labels += [
            evidence.string(0x14FCD54, 0x14FCDA4, 0x1889B24, "VclCduJpegControlDec.cpp", mov_pair=True, basename=True),
            evidence.string(0x14FE008, 0x14FE058, 0x1889B8C, "VclCduJpegControlEnc.cpp", mov_pair=True, basename=True),
        ]
        # The diagnostic format is a separate literal from the self-naming function strings.
        labels.append(evidence.string(0x14FCD54, 0x14FCDC0, 0x1876228, "Err=%u\t%s,%u\r\n", mov_pair=True))
        task_paths.append({"shared_chain": "cdu_task149", "task": tasks[149],
                           "path_from_named_handler": path(evidence, page, accesses, 0x14FE12C, False,
                                                           *CDU_COMPLETION[page])})
        irq = {"status": VERIFIED, "scope": "shared CDU driver; individual page INTID UNKNOWN",
               "shared_chain": "cdu_gic_routes"}
    elif page == 0x7C157000:
        subsystem = "JPEG_JPU_JPD"
        labels = [evidence.string(*JPD), evidence.string(*JPU_ENC),
                  evidence.string(0x1501BD0, 0x1501C24, 0x1889E18, "VclJpuControlEnc.cpp",
                                  mov_pair=True, basename=True)]
        semantics = [path(evidence, page, accesses, JPD[0], False, (), 0x15373AC),
                     path(evidence, page, accesses, JPU_ENC[0], False,
                          ((0x1501C5C, 0x1537ED8, False),), 0x1537F40)]
        task_paths.append({"shared_chain": "jpu_task150", "task": tasks[150],
                           "path_from_named_handler": path(evidence, page, accesses, 0x1501AD8, False,
                                                           *JPU_COMPLETION)})
        irq = {"status": UNKNOWN, "scope": "registered software completion callback; GIC source unresolved"}
    else:
        subsystem = UNKNOWN
        irq = {"status": UNKNOWN}
    for task, edges, site in TASK_PATHS.get(page, ()):
        start = tasks[task]
        task_paths.append({"task": start, "direct_path": path(evidence, page, accesses,
                           int(start["entry_va"], 16), start["isa"] == "T32", edges, site)})

    linked = [item["access"] for item in semantics]
    linked += [(item.get("direct_path") or item["path_from_named_handler"])["access"] for item in task_paths]
    reps, context_count, co_access = context_evidence(evidence, page, accesses, groups, linked)
    census = register_census(accesses)
    priority, pattern, risk = PAGE_NOTES.get(
        page, ("P3", "See the register census and representative contexts.",
               "Trace the first live access and register effects before modeling."))
    result = {
        "page": HEX(page), "area_64k": HEX(page & ~0xFFFF),
        "modeled_windows": [window_record(window) for window in windows],
        "reads": sum(row["reads"] for row in census), "writes": sum(row["writes"] for row in census),
        "accesses": len(accesses), "function_context_count": context_count,
        "segments": sorted({evidence.images[row[0]].name for row in accesses}),
        "subsystem": {"status": VERIFIED if semantics else UNKNOWN, "name": subsystem,
                      "scope": "named driver use" if semantics else "no validated attribution path",
                      "paths": semantics},
        "pattern": pattern, "strings": labels,
        "task_context": {"status": VERIFIED if task_paths else UNKNOWN, "paths": task_paths},
        "irq_context": irq, "registers": census, "representative_contexts": reps, "co_access": co_access,
    }
    if not windows:
        result["qemu"] = {"priority": priority, "mapping_risk_if_executed": "UNMAPPED_ACCESS",
                          "specific_risk": risk}
    if page == 0x7C0A2000:
        result["poll_anchors"] = [
            evidence.pair(0x15DD3FC, False, 0x7C0A2000),
            path(evidence, page, accesses, 0x15DD3F4, False, (), 0x15DD44C)["access"],
            *instruction_checks(evidence, False, (
                (0x15DD400, "ldr", "sl, [r3, #8]"), (0x15DD404, "mov", "r2, #0"),
                (0x15DD408, "str", "r2, [r3, #8]"), (0x15DD450, "tst", "r6, r3"),
                (0x15DD468, "cmp", "r4, #0x19"), (0x15DD470, "mov", "r0, #0"),
                (0x15DD48C, "str", "sl, [r3, #8]"),
            )),
        ]
    return result


def replay_transfers(dis, images, catalog, ranked, registrations):
    hw = index.read_json(ROOT / "registry/mc892_hw_map.json")
    hints = index.read_json(ROOT / "registry/mc892_v24.json")
    entries = index.image_entries(images, registrations, hw)
    graphics = hints["static_analysis"]["program_symbols"]["graphics_name_refs"]
    expected = {image: set() for image in range(len(images))}
    for page, accesses, _ in ranked:
        for segment, site, offset, op, origin, width, _, context, _ in accesses:
            expected[segment].add((site, page + offset, op, origin, width, context))
    for segment, (image, frozen) in enumerate(zip(images, catalog["segments"], strict=True)):
        regions, copies = ([list(span) for span in spans] for spans in (image.regions, image.copies))
        if ((image.name, image.base, len(image.data), image.digest, regions, copies) !=
                (frozen["name"], frozen["base"], frozen["bytes"], frozen["sha256"], frozen["relocated_spans"],
                 frozen["copy_spans"])):
            raise ValueError(f"catalog identity differs for {image.name}")
        decoded, _, _, _ = index.scan_image(image, dis, entries[image.name], graphics)
        live = {(site, addr, op, origin, width, context)
                for site, addr, op, origin, width, level, context, _ in decoded
                if level == 0 and index.OPERATIONS[op] in TRANSFERS}
        if live != expected[segment]:
            raise ValueError(f"verified transfer census differs for {image.name}")
    return sum(map(len, expected.values()))


def excluded_gaps(catalog, ranked, windows):
    exclusions = []
    old_ranks = {int(page, 16): n for n, page in enumerate(catalog["confirmed_fault_pages"], 1)}
    names = {0x7F100000: "P6-B HDMI", 0x7F0E8000: "P6-B panel"}
    for page, accesses, overlap in ranked:
        if not overlap or page not in old_ranks:
            continue
        coverage = Counter(index.coverage(windows, page + row[2], row[5])[0] for row in accesses)
        exclusions.append({
            "page": HEX(page), "p6_i_gap_rank": old_ranks[page], "historic_verified_transfers": len(accesses),
            "status": "EXCLUDED_MODELED_WINDOW",
            "model": names.get(page, ", ".join(sorted({w.name for w in overlap}))),
            "covered_transfers": len(accesses) - coverage[index.RISK], "uncovered_transfers": coverage[index.RISK],
            "windows": [window_record(window) for window in overlap],
        })
    return exclusions


def build(firmware=None):
    catalog, abi = index.read_json(index.CATALOG), index.read_json(ABI)
    meta, images = index.load_images(firmware)  # load_sample uses inspect_container in memory.
    if meta["member_sha256"] != catalog["member_sha256"] or meta != abi["target"]:
        raise ValueError("firmware identity differs from the frozen P6-I catalog or RTOS ABI")
    registrations = index.tasks_from_program(images, abi)
    tasks = task_records(images, abi, registrations)
    windows = index.qemu_windows()
    ranked = ranked_pages(catalog, windows)
    eligible = [(page, accesses) for page, accesses, overlap in ranked if not overlap]
    if len(eligible) < 15:
        raise ValueError("fewer than fifteen unmodeled pages")
    groups = group_contexts(ranked)
    with index.Disassembler() as dis:
        count = replay_transfers(dis, images, catalog, ranked, registrations)
        evidence = FirmwareEvidence(dis, images)
        cdu = verify_callback(evidence, tasks, "cdu")
        shared = {"cdu_task149": cdu, "cdu_gic_routes": cdu_irqs(evidence, cdu),
                  "jpu_task150": {**verify_callback(evidence, tasks, "jpu"),
                                  "event_producer": jpu_event_producer(evidence)}}
        # Retain the named driver and register evidence after the JPEG pages leave the ranking.
        shared["modeled_jpeg_pages"] = [
            classify_page(evidence, page, accesses, groups, tasks, windows=overlap)
            for page, accesses, overlap in ranked
            if overlap and (page in SEMANTIC_PATHS or page == 0x7C157000)
        ]
        top = [{"rank": rank, **classify_page(evidence, page, accesses, groups, tasks)}
               for rank, (page, accesses) in enumerate(eligible[:15], 1)]
    inputs = (index.CATALOG, ABI, ROOT / "research/probes/s1_re_index.py", ROOT / "inspect_container.py",
              ROOT / "research/probes/s1_rtos_probe.py", ROOT / "research/probes/s1_updater_map.py", ROOT / "qemu/s1_hle_runner.py",
              ROOT / "registry/mc892_hw_map.json", ROOT / "registry/mc892_v24.json",
              *ROOT.glob("qemu/mc892_*.c"), *ROOT.glob("qemu/mc892_*.h"))
    areas = defaultdict(list)
    for row in top:
        areas[row["area_64k"]].append(row)
    return {
        "schema": "mc892.unmodeled_top15.v1", "evidence": VERIFIED,
        "inputs": {
            "firmware": meta, "file_sha256": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                             for p in sorted(inputs)},
            "segments": [{key: item[key] for key in ("name", "base", "bytes", "sha256", "relocated_spans", "copy_spans")}
                         for item in catalog["segments"]],
            "scanned_bytes": sum(len(image.data) for image in images), "rtos_task_count": len(tasks),
            "rtos_config_digest": abi["kernel"]["tasks"]["config_digest_le32_site_id_and_six_words"],
        },
        "selection": {
            "page_size_bytes": index.PAGE, "metric": "deduplicated static DISASM_VERIFIED load/store sites",
            "ordering": ["descending transfers", "ascending page address"],
            "exclusion": "any intersection with a current QEMU memory window, including partial/generic windows",
            "p6_i_historic_gap_pages": len(catalog["confirmed_fault_pages"]),
            "pages_with_verified_transfers": len(ranked), "verified_transfers_replayed": count,
            "eligible_unmodeled_pages": len(eligible), "selected_pages": len(top),
            "selected_reads": sum(row["reads"] for row in top), "selected_writes": sum(row["writes"] for row in top),
            "modeled_historic_gaps": excluded_gaps(catalog, ranked, windows),
        },
        "areas_64k": [{"base": area, "pages": [row["page"] for row in rows],
                       "selected_accesses": sum(row["accesses"] for row in rows)}
                      for area, rows in sorted(areas.items())],
        "shared_evidence": shared, "pages": top,
    }


def render(registry):
    result = (json.dumps(registry, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    key = inspect_container.read_key(index.stock.DEFAULT_KEY_FILE)
    forms = (key, key.hex().encode(), key.hex().upper().encode(), base64.b64encode(key),
             base64.urlsafe_b64encode(key), key.hex(" ").encode(), key.hex(" ").upper().encode())
    if any(form in result for form in forms):
        raise ValueError("secret detected in registry output")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firmware", type=Path, help="path to the stock V2.40 ZIP")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--out", type=Path, help="write registry JSON to this path")
    mode.add_argument("--check", action="store_true", help="compare fresh output with the checked-in registry")
    args = parser.parse_args(argv)
    try:
        data = render(build(args.firmware))
        if args.check:
            if data != OUTPUT.read_bytes():
                raise ValueError("fresh registry differs")
        elif args.out:
            args.out.write_bytes(data)
        else:
            sys.stdout.buffer.write(data)
    except (ValueError, OSError, inspect_container.ContainerError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
