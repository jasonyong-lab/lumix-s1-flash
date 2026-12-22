#!/usr/bin/env python3
"""Measure the MC892 V2.40 power and OSD contract in memory and emit JSON."""

import argparse
import json
import re
import struct
from pathlib import Path
from zipfile import BadZipFile

import inspect_container as upd
import s1_assets_fpga_probe as assets
import s1_coproc_re as coproc
from s1_re_index import Disassembler, pc_literal, wide_move
import s1_rtos_probe as rtos
import s1_updater_map as stock
from s1_xm4_cdnn_re import HOST_BASES


WARNING = "This battery cannot be used"
SECTIONS = (*HOST_BASES, "osdover", "usbcharge")
COMMANDS = (0x00, 0x0C, 0x14, *range(0x15, 0x24))
PROGRAM = stock.PROGRAM_BASE
PB1 = HOST_BASES["postboot1"]
HOST_TABLE = 0xCAEFF8
MCU_TABLE = 0x103F4
RUNTIME_TABLE = 0x026D9F34
D = "DISASM_VERIFIED"
O = "OFFLINE_VERIFIED"
U = "UNKNOWN"
N = "NOT_RUN"


def load_stock(firmware, key_file):
    """Open the UPD with the repository reader and verify each selected plaintext."""
    image, crc = upd.load(firmware)
    with image:
        digest = upd.sha256(image)
        if digest != stock.MEMBER_SHA:
            raise ValueError("expected the original MC892 V2.40 UPD member")
        stock.header_report(image)
        parts, inventory = {}, {}
        with upd.decoder(upd.read_key(key_file)) as decode:
            for index, (name, start, size, _, flag, expected, iv) in enumerate(
                    stock.descriptor_table(image)):
                if name not in SECTIONS:
                    continue
                with image[start:start + size] as raw:
                    plain = decode(iv, raw) if flag == 3 else bytes(raw)
                if name in parts or upd.sha256(plain) != expected.hex():
                    raise ValueError(f"{name}: duplicate segment or plaintext digest mismatch")
                parts[name] = plain
                inventory[name] = {"index": index, "bin_offset": start, "bytes": size,
                                   "sha256": expected.hex()}
    if set(parts) != set(SECTIONS):
        raise ValueError("missing MC892 power/OSD segment")
    return parts, {"evidence": O, "member_sha256": digest, "outer_crc32": f"{crc:08x}",
                   "verified_segments": len(parts), "segments": inventory}


def find_text(data, table_va_slots, sid, text, *, base=0):
    """Look up whole, NUL-terminated UTF-16LE entries, accepting visual line breaks."""
    matches = []
    for index, pointer in enumerate(table_va_slots):
        offset = pointer - base
        if not 0 <= offset < len(data) or offset % 2:
            continue
        end = data.find(b"\0\0", offset)
        while end != -1 and end % 2:
            end = data.find(b"\0\0", end + 1)
        if end == -1:
            continue
        value = data[offset:end].decode("utf-16le")
        if " ".join(value.split()) == text:
            matches.append({"index": index, "language_id": sid, "pointer": pointer,
                            "text_offset": offset, "text": value})
    return matches


def warning_string(data, postboot):
    lang = next(row for row in assets.languages(data, postboot)["languages"]
                if row["language_inferred"] == "en")
    matches = find_text(data, lang["pointers"], lang["language_id"], WARNING, base=assets.FONT)
    if len(matches) != 1:
        raise ValueError("expected a single English warning entry")
    result = matches[0]
    result.update(evidence=O, section="19_osdover", language="en",
                  slot_offset=lang["table"][0] + 4 * result["index"],
                  table_offset=lang["table"][0], slots=len(lang["pointers"]))
    return result


def instruction(dis, data, base, va, *, thumb=True):
    """Decode one instruction at a trusted anchor and resolve a PC-relative literal."""
    off = va - base
    if not 0 <= off <= len(data) - 2 or off % (2 if thumb else 4):
        raise ValueError(f"invalid instruction address {va:#x}")
    rows = dis.rows(data, off, off + 4, thumb, count=1)
    if not rows:
        raise ValueError(f"undecodable instruction at {va:#x}")
    _, size, op, args = rows[0]
    # The shared decoder receives a component-relative PC. Normalize immediate branches.
    if op in {"b", "bl", "blx", "beq", "bne", "blo", "bhs", "bhi", "bls", "bpl",
              "bmi", "bgt", "bge", "blt", "ble", "cbz", "cbnz"}:
        prefix, sep, immediate = args.rpartition("#")
        if sep and immediate.startswith(("0x", "-0x")):
            args = f"{prefix}#{(int(immediate, 16) + base) & 0xffffffff:#x}"
    record = {"va": va, "offset": off, "size": size, "isa": "Thumb" if thumb else "A32",
              "op": op, "args": args}
    pool = pc_literal(data, off, thumb)
    if pool and 0 <= pool[1] <= len(data) - 4:
        record["literal_va"] = base + pool[1]
        record["literal"] = stock.word(data, pool[1])
    return record


def check_anchors(dis, data, base, checks):
    result = []
    for va, op, expected in checks:
        row = instruction(dis, data, base, va)
        actual = row.get("literal") if isinstance(expected, int) else row["args"]
        if row["op"] != op or actual != expected:
            raise ValueError(f"disassembly anchor changed at {va:#x}: {row['op']} {row['args']}")
        result.append(row)
    return result


def index_candidates(dis, parts, index, pointer):
    """Census of aligned pointer words and MOVW immediates, with false matches retained."""
    result = {}
    for name, base in HOST_BASES.items():
        data = parts[name]
        hits = {"pointer_words": [base + pos for pos in coproc.word_offsets(data, pointer)
                                  if pos % 4 == 0],
                "index_words": [base + pos for pos in coproc.word_offsets(data, index)
                                if pos % 4 == 0],
                "movw": []}
        for thumb, marker, alignment in ((True, rb"[\x40-\x4f][\xf2\xf6]", 2),
                                         (False, rb"[\x30-\x3f][\x03\x13\x23\x33\x43\x53\x63\x73\x83\x93\xa3\xb3\xc3\xd3\xe3]", 4)):
            for match in re.finditer(marker, data):
                pos = match.start() - (0 if thumb else 2)
                if not 0 <= pos <= len(data) - 4 or pos % alignment:
                    continue
                value = wide_move(data, pos, thumb, False)
                if value and value[1] == index:
                    row = instruction(dis, data, base, base + pos, thumb=thumb)
                    hits["movw"].append(row)
        result[name] = hits
    return result


def encode_request(commands, command, payload=None):
    """Build one frame using the matched ARM/STM32 length table."""
    length = commands[command]["tx"]
    payload = bytes(length - 1) if payload is None else bytes(payload)
    if len(payload) != length - 1:
        raise ValueError("wrong request payload length")
    return bytes((command,)) + payload


def parse_request(commands, frame):
    if not frame or frame[0] not in commands or len(frame) != commands[frame[0]]["tx"]:
        raise ValueError("unknown command or incomplete request")
    return frame[0], bytes(frame[1:])


def decode_reply(commands, command, frame):
    """Interpret stock reply fields without assuming a battery state or a physical scale."""
    if frame == b"\xfe\0\0\0":
        return {"opcode": command, "error": True}
    if not frame or frame[0] != command or len(frame) != commands[command]["rx"]:
        raise ValueError("reply opcode or length mismatch")
    payload = bytes(frame[1:])
    result = {"opcode": command, "payload": list(payload)}
    if command == 0:
        raw = list(struct.unpack_from(">4H", payload))
        result.update(samples=raw, scaled=[min(0x3FF, value * gain // 100)
                                          for value, gain in zip(raw, (55, 27, 55, 27))],
                      status=payload[8], selector=payload[8] & 3)
    elif command == 0x0C:
        result["status_words"] = [(hi << 12) + (mid << 8) + lo
                                  for hi, mid, lo in (payload[:3], payload[3:])]
    elif command == 0x14:
        result["status_word"] = int.from_bytes(payload, "big")
    elif command == 0x15:
        result["status_word"] = int.from_bytes(payload, "little")
    elif command == 0x17:
        result["status_byte"] = payload[0]
    elif command == 0x1F:
        result["host_forwards"] = payload[0] != 0xFF
    return result


def spi_frame(register, value=None):
    """Encode the observed three-byte power-controller transfer."""
    if not 0 <= register <= 0xFFFF or register & 1:
        raise ValueError("SPI register command must be an even 16-bit value")
    if value is None:
        return (register | 1).to_bytes(2, "big") + b"\xff"
    return register.to_bytes(2, "big") + bytes((value,))


def spi_reply(frame):
    if len(frame) != 3:
        raise ValueError("expected three SPI transfers")
    return frame[2]


# V2.40 anchors are absolute link VAs for ARM and payload-relative for STM32.
ARM_CHECKS = {
    "dialog": (
        (0x2BD838, "bl", "#0x554762"), (0x2BD86A, "bl", "#0x2bd6c4"),
        (0x2BD6D0, "bl", "#0x2bd320"), (0x2BD334, "ldr", 0x124001),
        (0x2BD388, "movw", "r2, #0x10f"), (0x2BD3AC, "subs", "r1, #0xf1"),
        (0x2BD3B4, "cmp", "r1, #3"), (0x2BD3B8, "b", "#0x2bd4a4"),
        (0x2BD4A4, "bl", "#0x54ceba"), (0x54CED4, "bl", "#0x49063e"),
        (0x54CEDC, "movs", "r0, #0x4f"), (0x54CEDE, "b", "#0x54f9ac"),
        (0x54F9F4, "ldr", 0x02706848), (0x54FA24, "strb", "r1, [r2, r0]"),
        (0x54FA46, "str", "r0, [r4, #0x10]"),
        (0x54FD98, "movs", "r0, #0x4f"), (0x54FD9A, "bl", "#0x54faca"),
        (0x551E08, "bl", "#0x5522e6"), (0x551F0C, "strh", "r5, [r6, #4]"),
        (0x2BD8AC, "bl", "#0x584530"), (0x58456E, "ldr", 0x028EFE80),
        (0x584594, "bl", "#0x551dbe"),
        (0x5845AE, "strh", "r8, [sl, #4]"), (0x5848F6, "bl", "#0x584dce"),
        (0x584E06, "ldr", 0x028EFE80), (0x584E22, "bl", "#0x554640"),
    ),
    "uart_transport": (
        (0x2D5154, "strh", "r1, [r5]"), (0x2D5456, "ldrh", "r6, [r5]"),
        (0x2D5458, "tst", "r6, #0xb00"), (0x2D8904, "movs", "r0, #2"),
        (0x2D8940, "movs", "r0, #0xff"), (0x2E9B52, "strb", "r1, [r6]"),
        (0x2E9C4E, "str", "r5, [r6, #0x74]"), (0x2D8A52, "bl", "#0x5635d0"),
        (0x2D8B38, "blx", "r2"), (0x2EB996, "ldrb", "r0, [r0, #1]"),
    ),
    "uart_status": (
        (0x2E9C60, "cmp", "r2, #0xa"), (0x2E9C9C, "udiv", "r0, r0, r5"),
        (0x2E9CA6, "ldr", 0x026DA524), (0x2E9D0E, "strb", "r0, [r4, #8]"),
        (0x2E9D16, "strb", "r0, [r4, #0xa]"), (0x2E9E62, "lsls", "r2, r2, #0xc"),
        (0x2E9E7C, "str", "r1, [r0, #0xc]"),
        (0x2E9DCA, "str", "r0, [r1, #0x6c]"), (0x2E9D8E, "str", "r1, [r0, #0x68]"),
        (0x2E9D98, "ubfx", "r1, r1, #1, #4"), (0x2EB9B6, "str", "r0, [r1, #0x44]"),
        (0x2E9E8E, "cmp", "r0, #0xff"), (0x2E9E9A, "ldr", 0x124306),
        (0x2EA7DE, "ldr", 0x18014), (0x2EA350, "str", "r1, [r2]"),
    ),
    "ssp3": (
        (0x33F176, "ldr", 0x7F081C0C), (0x33F178, "ldr", 0x10000001),
        (0x33F17C, "bic", "r2, r0, #1"), (0x33F1B0, "orr", "r0, r0, #1"),
        (0x33F1C0, "movs", "r0, #0xff"), (0x33F1D0, "mov", "r0, #0x10000000"),
        (0x33F1DA, "ldrb", "r0, [sp, #6]"), (0x2F4208, "ldrh", "ip, [r6, #0xc]"),
        (0x26E84A, "movw", "r7, #0x420"), (0x26E850, "add", "r0, r7, r4, lsl #1"),
        (0x26E8AC, "lsls", "r0, r0, #0x1e"), (0x2ED304, "bic", "r0, r0, #0x80"),
        (0x2ED11A, "orr", "r0, r0, #8"), (0x33F298, "bl", "#0x33f1a8"),
    ),
    "i2c": (
        (0x384C02, "movs", "r2, #0x60"), (0x384C0E, "bl", "#0x38c56a"),
        (0x38C56E, "ldr", 0x026E9DDC), (0x38C57C, "ldr", "r5, [r5, r7, lsl #2]"),
        (0x38C504, "str", "r0, [r4, #0xc]"), (0x38C516, "str", "r0, [r4, #0xc]"),
        (0x38C594, "lsls", "r0, r0, #0x1b"), (0x38C5B0, "cmp", "r4, #0x8f"),
        (0x29A80E, "ldr", "r0, [r4, #4]"), (0x29A868, "ldr", "r0, [r4, #0xc]"),
    ),
    "adc_gpio": (
        (0x27666E, "ldr", 0x7F030000), (0x27664C, "ldr", 0x7F031000),
        (0x27662A, "ldr", 0x7F032000), (0x2766FE, "str", "r7, [sl]"),
        (0x276710, "str", "r2, [r0]"), (0x276732, "ldr", "r3, [r0]"),
        (0x276738, "ldr", "r3, [r8]"), (0x276768, "ldr", "r2, [r2]"),
        (0x2ED1BE, "bl", "#0x27660c"), (0x2ED322, "bhs", "#0x2ed2ea"),
        (0x2ED346, "bl", "#0x384baa"), (0x2D29DA, "ldr", 0x7F082000),
        (0x2D29E2, "eor", "r3, r3, #1"), (0x2EB206, "ldr", 0x7F080000),
        (0x2D2DEC, "ldr", 0x7F081070), (0x2EB6AA, "ldr", 0x7C30AC9C),
    ),
    "power_state": (
        (0x2247D0, "bl", "#0x2eb158"), (0x2247D4, "bl", "#0x2ed150"),
        (0x2247DA, "bl", "#0x2d3272"), (0x2D32F2, "bl", "#0x2d29fa"),
        (0x2D32F6, "tst", "r0, #0xc00"), (0x2D3302, "cmp", "r6, #5"),
        (0x2D3330, "strh", "r0, [fp, #0xc]"), (0x2D2A32, "bne", "#0x2d2a3a"),
        (0x2D2A46, "cmp", "r0, #0xfe"), (0x2D2A66, "cmp", "r0, #0x3c"),
        (0x2D35D4, "tst", "r0, #0xea"), (0x2D3246, "bl", "#0x2d2c38"),
    ),
    "mode": (
        (0x4BC1DA, "ldr", 0x026D21FC), (0x4BC1DE, "strb", "r0, [r6]"),
        (0x4BD246, "strb", "r2, [r1]"), (0x2BD432, "bl", "#0x4bd240"),
        (0x4BC7C6, "cmp", "r0, #0xd"), (0x4BC7DC, "cmp", "r0, #0xf"),
        (0x4BC7DE, "bne", "#0x4bc7d0"), (0x4BC8C6, "movw", "r0, #0x454"),
    ),
}
POST_CHECKS = (
    (0xF617EE, "bl", "#0x554762"), (0xF61888, "bl", "#0xf61492"),
    (0xF614C2, "bl", "#0xf612aa"), (0xF612C0, "ldr", 0x04973AA0),
    (0xF612C4, "bl", "#0x563946"), (0xF600A4, "bl", "#0xf5fe06"),
    (0xF5FE0E, "ldr", 0x04973AA0), (0xF5FE62, "ldrh", "r1, [r6, #4]"),
    (0xF5FE66, "b", "#0xf5fe22"), (0xF5FE28, "ldr", "r0, [r0, #4]"),
    (0xF5FE7E, "bx", "r0"), (0x1021E18, "ldrh", "r0, [r0, #4]"),
    (0x1021E78, "add", "pc, r3"), (0x102390A, "movw", "r1, #0x142"),
    (0x1023912, "b", "#0x1023124"), (0x10260CA, "bl", "#0x1020dfc"),
    (0x1020EF2, "bl", "#0x100f412"), (0x1032B4A, "ldr", 0x0480CD58),
    (0x1032B54, "ldr", "r0, [r2, r0, lsl #2]"),
)
MCU_CHECKS = (
    (0x634A, "bl", "#0xb518"), (0x63D8, "ldr", 0x08010FF4),
    (0x63DA, "ldr", 0x2000412C), (0x63DC, "ldr", 0x20003DB0),
    (0x643E, "strb", "r0, [r4, #6]"), (0x6456, "blx", "r2"),
    (0x647C, "movs", "r1, #0"), (0x64A2, "strb", "r0, [r4, #6]"),
    (0x6524, "blx", "r6"), (0x6528, "adds", "r1, #8"),
    (0x6570, "bl", "#0x1980"), (0x6606, "bl", "#0x1980"),
    (0x66EC, "strb", "r0, [r4, #8]"), (0x687A, "ldr", 0x0808001E),
    (0x68C6, "ldr", 0x08080022), (0x6900, "ldr", 0x08080152),
    (0x6922, "strb", "r1, [r5, #4]"), (0x6AE4, "ldr", 0x20003DB0),
    (0x6B24, "strb", "r2, [r1]"), (0x6B4A, "bl", "#0x3b36"),
    (0x6B84, "strh", "r1, [r0, #0x24]"), (0x6BA6, "ldr", 0x200041BC),
    (0x6BF6, "adds", "r0, #0xe"), (0x6C1E, "adds", "r0, #0x15"),
    (0x6F84, "bl", "#0xd2be"), (0xD2D2, "adds", "r1, #0x38"),
)


def command_contract(program, payload, mcu_base):
    host_raw = program[HOST_TABLE:HOST_TABLE + 35 * 40]
    mcu_raw = payload[MCU_TABLE:MCU_TABLE + 39 * 12]
    host, mcu = coproc.usb_command_tables(host_raw, mcu_raw, mcu_base, len(payload))
    mcu = {row["command"]: (i, row) for i, row in enumerate(mcu)}
    result = {}
    for slot, row in enumerate(host):
        command = row["command"]
        if command not in COMMANDS:
            continue
        mcu_slot, callee = mcu[command]
        result[command] = {**row, "host_table_va": PROGRAM + HOST_TABLE + slot * 40,
                           "host_template_ram": RUNTIME_TABLE + slot * 40,
                           "mcu_table_offset": MCU_TABLE + mcu_slot * 12,
                           "mcu_handler_offset": (callee["handler"] & ~1) - mcu_base}
    if set(result) != set(COMMANDS):
        raise ValueError("missing power/USBCHARGE command")
    return result


# The first byte of a frame is b0. MCU handler r0 points at b1.
WIRE_FIELDS = {
    0x00: ("00 00 00 00",
           "b1..8: four BE16 samples, MCU ADC selectors 2,0,3,1 in wire order. "
           "Selectors 2 and 3 use 0x075f if their respective readiness tests fail. "
           "b9[1:0] maps MCU selector 0/1/2 to 2/0/1. b9[5:2] comes from "
           "GPIO 0x50000c10 bits 10,8,11,9. b9[6] comes from bit 6 of the halfword read with 0x1aea(0xc).",
           "0x2e9c58: b1..8 scaled by 55/27/55/27 over 100 and clamped to 0x3ff "
           "as u16[026da524+0/2/4/6]. b9&3 -> +8, b9 -> +0xa. "
           "The fourth scaled value crossing 0x200 updates [026d9eac] and the +0x22 hold counter."),
    0x0C: ("0c 00 00 00",
           "Two 3-byte records, zero initialized. Data EEPROM halfword 0x0808001e "
           "bits 0/8 enable each. The low/high byte of the halfword at 0x08080020 "
           "selects the 0x26-byte record from base 0x08080022/0x08080152, respectively. "
           "Each record yields low bytes of +0 and +0x24 with the 0x6ebc-mapped nibbles in between. "
           "The second group's nibble pair also reads the first local record.",
           "0x2e9e1a -> 0x2e9e58: (b1<<12)+(b2<<8)+b3 and (b4<<12)+(b5<<8)+b6 "
           "-> u32[028d9a70/028d9a74]. The shift is 12."),
    0x14: ("14 00 00 00", "b1..4 = u8[20003db0 + 0xf, 0x11, 0x10, 0x12] in that order.",
           "0x2e9daa: BE32 b1..4 -> [026d9ef8]. 0x2ea35c mirrors it to [026d9f30]."),
    0x15: ("15 00 00 00", "Let s = 20003db0. b1 = (s[0]&31)|((s[1]&1)<<5)|((s[2]&3)<<6). "
           "b2 = (s[0]>>5)&1.", "0x2e9d6c: LE16 b1..2 -> [026d9ef4]; if bit0=0, "
           "bits 1..4 all set yields [026d9e98]=1, otherwise 2. "
           "0x2ea350 publishes the cached word to [026d1818]."),
    0x16: ("b1 = mode & 3, with 3 clamped to 2 at 0x2ea8c2.",
           "0x73ec: b1 0/1/2 -> 0/0x62/0xac at [200040f8].", "0x2ea8fe queues the request."),
    0x17: ("17 00 00 00", "Returns [2000016e] when it is 0 through 3, otherwise zero.",
           "0x2eb9a8 checks length 2 and echoed 0x17, then stores b1 at [026d9ed0]."),
    0x18: ("8-byte request from template 0x026da2cc, field semantics UNKNOWN.",
           "Returns success without using the seven input bytes.", "Template and transport verified."),
    0x19: ("b1 = selector 0/1.", "0/1 set u16[20003dd4] to 1/2. Other values return an error.",
           "Uses the common template/transport; caller-specific meaning UNKNOWN."),
    0x1A: ("b1 and b2 are inputs.", "Copies b1/b2 to [2000425c/2000425d] and sets [20004260]=1.",
           "0x2ea1e6/0x2ea1ec set big-endian bytes of a changed halfword and 0x2ea1f6 queues the request."),
    0x1B: ("b1 in 0..2 changes the state at 0x6d78.", "0 raises state to at least 2, "
           "1 forces 1, 2 forces 0; other values keep it. Writes [20003fb4] and posts event 5.",
           "0x2ea14a supplies the input byte from (argument XOR 1)."),
    0x1C: ("b1 is a selector, written by 0x2ea55e.",
           "Calls 0x13b0(b1); failure yields an error frame. Success updates bit 6 of "
           "the halfword accessed by 0x1aea with selector 0xc, clears it for b1=8, sets it otherwise. "
           "For b1=8 also writes 0x0b00 via selector 7.", "0x2ea568 queues the request."),
    0x1D: ("b1/b2 from 0x2ea928/0x2ea92c.", "Each byte below 101 posts an event "
           "using (byte<<8)|0x25 or (byte<<8)|5 to handle [20003abc].", "0x2ea936 queues the request."),
    0x1E: ("b1 from 0x2ea962.", "0/1 select comparison against 1/2; mismatch at the first "
           "data-EEPROM halfword invokes refresh calls. Other b1 values return an error.",
           "0x2ea96c queues the request."),
    0x1F: ("b1=1/2 selects 16 bytes, set via slot+0x11 at 0x2e9f0c.",
           "Copies from 2000013c/2000014c for b1=1/2, respectively. Other values return an error.",
           "0x2e9e80 requires len=17 and b1!=0xff and posts message 0x124306 "
           "to Q274. Q274 dispatches it to 0x54cf84, which handles the 16-byte record."),
    0x20: ("b1..7 = first 7-byte slice.", "Writes slice to 200041bc+0 and b3.bit1 to 20000174.",
           "0x2ea7f8 constructs successive requests from seven-byte slices."),
    0x21: ("b1..7 = second 7-byte slice.", "Writes slice to 200041bc+7.",
           "0x2ea7f8 constructs successive requests from seven-byte slices."),
    0x22: ("b1..7 = third 7-byte slice.", "Writes slice to 200041bc+14. Maps "
           "(b5.bit0,b5.bit2) to [20000175] {00:3,01:2,10:0,11:1}, calls 0xd8c2.",
           "0x2ea7f8 constructs successive requests from seven-byte slices."),
    0x23: ("b1..7 = final slice, first six consumed.", "Copies b1..6 to 200041bc+21 and calls 0xd8c2.",
           "0x2ea7c6 can post Q274 message 0x18014 after a one-byte 0x23 ACK."),
}


def ui_contract(program, post, text, dis):
    dialog_id = 0x4F
    # The dispatch table is sorted by ID, but derive the row from its records.
    rows = [(va, *struct.unpack_from("<III", post, va - PB1))
            for va in range(0x1156BC4, 0x1158658, 12)]
    table_row, _, handler, attr = next(row for row in rows if row[1] == dialog_id)
    jump_base = 0x1021E7C
    jump_va = jump_base + 4 * dialog_id
    case = jump_base + stock.word(post, jump_va - PB1)
    arg = instruction(dis, post, PB1, case + 4)
    if handler != 0x1021DF3 or arg["op"] != "movw" or arg["args"] != f"r1, #{text['index']:#x}":
        raise ValueError("dialog dispatch and language index differ")
    descriptor = 0x7C70B0 + dialog_id * 16
    row = list(struct.unpack_from("<4H2I", program, descriptor - PROGRAM))
    return {
        "evidence": D, "id": dialog_id, "string_index": text["index"],
        "program_registration": {"queue": 274, "task": 292, "message_id": 0x124304,
                                 "dispatch_va": 0x2BD4A4, "publisher_va": 0x54CEBA,
                                 "status_byte_va": 0x02706848 + dialog_id, "request_flags": 3,
                                 "descriptor_va": descriptor, "descriptor_le_fields": row,
                                 "prioritized_by_va": 0x54FD98, "selected_id_address": 0x026C6A94,
                                 "selected_id_write_va": 0x551F0C},
        "postboot1": {"dialog_id_address": 0x04973AA4, "id_width": 2,
                      "dispatcher_va": 0xF5FE06, "outer_table_row_va": table_row,
                      "outer_table_attribute": attr, "handler_thumb_pointer": handler,
                      "relative_switch_slot_va": jump_va, "case_va": case,
                      "layout_va": 0x1020DFC, "language_lookup_va": 0x1032B40,
                      "active_language_byte_va": 0x0480CD58},
        "overlay_transfer": {"publisher_task": 292, "stage_address": 0x028EFE84,
                             "stage_write_va": 0x5845AE, "queue": 255, "message_id": 0x0F0000,
                             "queue_send_va": 0x584E22, "receiver_task": 240,
                             "copy_va": 0xF612C4, "destination": 0x04973AA4},
        "hardware_to_message_124304": U,
        "historical_qemu": {"evidence": "OFFLINE_VERIFIED", "scope": "repository baseline record",
                            "runs": ["P6W2-A", "P6W2-Z"], "frame": "capture-43.png",
                            "mode": 1017},
        "runtime_retest": N,
    }


def task_contract(dis, parts):
    """Reuse the stock initializer walk, then check the create-call encoding in Capstone."""
    program = parts["program"]
    trace = rtos.boot_path(program, rtos.BOOT_START, rtos.BOOT_END)
    records, _ = rtos.task_configs(program, trace)
    roles = {1: "boot rails and ADC sampling", 17: "power event queue consumer",
             24: "power initialization and event queue", 26: "UART callback worker",
             226: "five-group I2C service initialization", 240: "overlay UI acknowledgment",
             292: "Q274 UI message consumer"}
    tasks = []
    for site, task, (_, _, pointer, priority, size, _) in records:
        if task not in roles:
            continue
        row = instruction(dis, program, PROGRAM, PROGRAM + site)
        if row["op"] != "bl" or row["args"] != f"#{PROGRAM + rtos.CRE_TSK:#x}":
            raise ValueError("task creation anchor changed")
        tasks.append({"evidence": D, "id": task, "entry": pointer & ~1,
                      "create_call_va": PROGRAM + site, "priority": priority,
                      "stack_bytes": size, "observed_role": roles[task]})
    if {row["id"] for row in tasks} != roles.keys():
        raise ValueError("missing stock task registration")
    return tasks


def analyze(parts, identity):
    program, post = parts["program"], parts["postboot1"]
    payload, mcu_base = coproc.usb_payload(parts["usbcharge"])
    string = warning_string(parts["osdover"], post)
    command_rows = command_contract(program, payload, mcu_base)
    profile = stock.program_architecture(program, identity["segments"]["program"]["bin_offset"])
    template = next(row for row in profile["scatter"] if row["operation"] == "copy"
                    and row["destination"] <= RUNTIME_TABLE < row["destination"] + row["size"])
    if template["r0"] + RUNTIME_TABLE - template["destination"] != PROGRAM + HOST_TABLE:
        raise ValueError("UART template table scatter binding changed")
    with Disassembler() as dis:
        arm = {group: check_anchors(dis, program, PROGRAM, checks)
               for group, checks in ARM_CHECKS.items()}
        arm["mode"].extend(check_anchors(dis, program, PROGRAM, (
            (0x2ED33E, "ldr", 0x026CE720), (0x2ED340, "str", "r4, [r0]"),
            (0x369E7E, "bl", "#0x2ed34e"), (0x369E92, "b", "#0x530114"),
        )))
        arm["postboot1_dialog"] = check_anchors(dis, post, PB1, POST_CHECKS)
        mcu = check_anchors(dis, payload, 0, MCU_CHECKS)
        for opcode, row in command_rows.items():
            req, reply, arm_path = WIRE_FIELDS[opcode]
            handler = instruction(dis, payload, 0, row["mcu_handler_offset"])
            handler["va"] += mcu_base
            if "literal_va" in handler:
                handler["literal_va"] += mcu_base
            row.update(evidence=D, handler=handler, request_fields=req, mcu_reply_or_effect=reply,
                       arm_use=arm_path)
        dialog = ui_contract(program, post, string, dis)
        xrefs = index_candidates(dis, parts, string["index"], string["pointer"])
        tasks = task_contract(dis, parts)
    for point in mcu:
        point["va"] += mcu_base
        if "literal_va" in point:
            point["literal_va"] += mcu_base

    pl011 = stock.word(program, 0xC9E5C8)
    ssp = stock.word(program, 0xCAC010 + 12)
    i2c = list(struct.unpack_from("<5I", program, 0xCBEEA0))
    adc = list(struct.unpack_from("<28I", program, 0xCABF48))
    if (pl011, ssp, i2c[0], i2c[-1], adc[11]) != (
            0x7F052000, 0x7F043000, 0x7F058000, 0x7F058400, 0x7F030040):
        raise ValueError("stock peripheral tables changed")
    return {
        "schema": "mc892.power_battery.v1", "target": {"model": "MC892", "version": "2.40", "machine": "mc892"},
        "input": identity, "evidence_tags": [D, O, U, N], "string": string, "dialog": dialog,
        "coordinates": {"arm": "link VA; branch operands use link VA",
                        "stm32": "payload offset and link VA; branch operands use payload offset"},
        "host_image_bases": HOST_BASES,
        "xref_candidates": {"evidence": O, "scope": "aligned LE32 pointer/index and MOVW encodings",
                            "candidate_semantics": U, "segments": xrefs,
                            "message_124304_le32": {
                                name: [base + offset for offset in coproc.word_offsets(parts[name], 0x124304)]
                                for name, base in HOST_BASES.items()
                            }},
        "tasks": tasks,
        "uart": {
            "evidence": D, "mmio": pl011, "channel": 2, "mcu_usart2": stock.word(payload, 0x50C8),
            "framing": "8E1", "wire_rate": N, "host_mmio": {"data": 0, "fr": 0x18, "mis": 0x40},
            "host_tx_va": 0x2D5116, "host_rx_va": 0x2D533C,
            "host_template_table_va": PROGRAM + HOST_TABLE, "host_template_ram": RUNTIME_TABLE,
            "mcu_link_base": mcu_base, "mcu_table_offset": MCU_TABLE,
            "mcu_state_va": 0x20003DB0, "mcu_queue_va": 0x2000412C, "mcu_queue_bytes": 40,
            "mcu_ring_stride": 4, "mcu_long_commands": [7, 0x18, 0x20, 0x21, 0x22, 0x23],
            "error_reply": [0xFE, 0, 0, 0], "notify_opcodes": [0x30, 0x31, 0x32],
            "state_machine": [
                "Short commands dispatch at +0x6456; long opcodes set pending byte [20003db6] "
                "and resume after a second four-byte unit at +0x64a0. Ring wraps at 40.",
                "Result zero emits echoed opcode with table reply length. Invalid opcode or nonzero "
                "handler result emits FE 00 00 00. Long writes generally return the one-byte opcode.",
                "ARM 0x2e9b0a handles startup polling with state [026d9f00] 0/1/2, "
                "completion [026d9e8d], and timeout return 3. 0x2ea322 cycles 0x15/0x00/0x14 "
                "at counts 0/1/5 and returns to 1 at count >=10.",
                "MCU notifications 30/31/32 are two bytes and receive a four-byte acknowledgement. "
                "ARM 0x2eb8dc merges payload into [026d9ef4] and handles [026d9e98] substate.",
            ],
            "commands": {f"{key:02X}": value for key, value in command_rows.items()},
            "mcu_adjacent_peripherals": {"i2c1": 0x40005400, "i2c1_address7": [9, 0x18],
                                        "i2c3": 0x40007800, "i2c3_address7": [0x38],
                                        "gpio_input": 0x50000C10, "adc1": 0x40012400,
                                        "board_peer_identity": U},
        },
        "ssp3": {
            "evidence": D, "mmio": ssp, "channel": 3, "controller": "PL022",
            "ctrl1_offset": 4, "data_offset": 8, "status_offset": 12,
            "status_bits": {"tx_empty": 0, "tx_not_full": 1, "rx_not_empty": 2, "busy": 3},
            "chip_select": {"va": 0x7F081C0C, "assert": 0x10000001, "release": 0x10000000},
            "read_frame": "[command_hi, command_lo|1, 0xff], consume rx[2]",
            "write_frame": "[command_hi, command_lo&0xfe, value]",
            "observed_even_commands": [0x41A, 0x41C, *range(0x424, 0x42C, 2),
                                       0x438, 0x44C, 0x45A, 0x488],
            "startup_registers": [0x424, 0x426, 0x428, 0x42A],
            "generic_register_formula": "0x420 + 2 * index; read loop inclusive, write range bounded to 0..15",
            "status_index_0c": {"even_command": 0x438, "test_bit": 1, "clear_bit": 7},
            "other_fields": {"0x424": "read-modify-write sets bit3 on one low-sample branch; "
                                       "power-down checks bits3/4, can clear bits1/7",
                             "0x426": "power-down checks bit7", "0x428": "power-down tests zero",
                             "0x488": "separate read/modify/write with masks 0x21 and 0x20"},
            "stock_reset_values": U,
        },
        "i2c": {
            "evidence": D, "bases": i2c, "runtime_table": 0x026E9DDC,
            "driver_register_offsets": [0, 4, 8, 12, 16],
            "transfer_state_va": 0x026E9DD0,
            "power_down_write": {"site_va": 0x384C0E, "controller": 0, "address_wire": 0x60,
                                 "address7": 0x30, "data": [1, 0x10], "poll_bit": 4,
                                 "terminal_state": 8, "poll_limit": 0x8F},
            "dialog_path_enters_i2c": U, "per_channel_external_slave_inventory": U,
        },
        "adc": {
            "evidence": D, "bases": [0x7F030000, 0x7F031000, 0x7F032000],
            "syscon_for_adc1_adc2": 0x7F0382A0, "battery_channel": 11,
            "result_va": adc[11], "select_mask": 0x800, "select_offset": 12,
            "start_offset": 0, "start_bit": 0, "completion_offset": 0x58, "completion_bit": 0,
            "qemu_historical_sample": 0x350, "qemu_historical_threshold": 0x290,
            "units": "ADC codes; hardware voltage calibration UNKNOWN",
        },
        "gpio_inputs": {
            "evidence": D,
            "signals": [
                {"va": 0x7F082004, "bit": 4, "active_low": True, "cached_u16": 0x028D9D3C},
                {"va": 0x7F08001C, "bit": 4, "active_low": True, "reader": 0x2EB20A},
                {"va": 0x7F081C14, "bit": 4, "reader": 0x26E884},
                {"va": 0x7F081000, "bit": 4, "reader": 0x2EA578},
                {"va": 0x7F081070, "bit": 0, "reader": 0x2D2DEE, "repeated_reads": 4},
                {"va": 0x7C30AC9C, "bit": 18, "reader": 0x2EB6AC},
            ],
            "power_sequence_outputs": {"0x7f08041c": "0x2d37fc/0x2d3834 toggle",
                                       "0x7f087004": "0x2d385a control word update",
                                       "0x7f081070": "0x2d32ac and 0x2eb77c/86/8c pulse writes"},
            "board_signal_names": U,
        },
        "power_state": {
            "evidence": D, "entry_boot": [0x2247D0, 0x2247D4, 0x2247DA],
            "status_entry": 0x2D29FA, "status_base": 0x026CE82C,
            "state_halfwords": {"status_mask": 0x026CE836, "selection": 0x026CE838,
                                "requested_selection": 0x026CE83A, "rail_flags": 0x00159232,
                                "selected_sample": 0x00159200, "local_sample": 0x0015922C},
            "uart_selector_address": 0x026DA52C, "status_bytes_compared": [0x026D9F31, 0x026D9F33],
            "checks": [
                "At 0x2d29fa selected sample >0x200 enters the status-byte checks. "
                "0xfe takes an explicit state branch, 0xff can increment paired counters; "
                "threshold 0x3c upgrades a waiting status. Counters are u16 at [026ce84e/026ce850].",
                "At 0x2d32f6, retry classify if mask & 0xc00 is set. 0x2d3310 tests "
                "UART selector 0/1 and 0x2d3330 writes selected state 1/2. "
                "0x2d35d4 tests (classify() & 0xea) for callers.",
                "0x2ed322 can go directly to SPI handling when sample >= threshold. "
                "Other routes call 0x384baa or reach 0x2ed340 and set [026ce720].",
            ],
            "hardware_class_to_warning_vs_normal_ui": U,
        },
        "mode_1017": {
            "evidence": D, "mode_word": 0x028EFC98, "mode_decimal": 1017,
            "byte": 0x026D21FC, "init": 0x0C, "exact_guard": 0x0F,
            "alternate_guard": {"when_u32_nonzero": 0x026D2328, "value": 0x0D},
            "confirmations": [
                {"mask": 1, "message": 0x0F000001},
                {"mask": 2, "message": 0x03B201, "queue": 274},
            ],
            "power_interaction": {"state": 0x026CE720, "writer": 0x2ED340,
                                  "direct_q115_response_if_nonzero": 0x369E92},
            "commit_mode_decimal": 1108, "dialog_sets_mode_byte": U, "runtime_retest": N,
        },
        "instruction_anchors": {"arm": arm, "stm32": mcu},
    }


def inspect(firmware=None, key_file=stock.DEFAULT_KEY_FILE):
    path = stock.default_firmware() if firmware is None else firmware
    return analyze(*load_stock(path, key_file))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path, nargs="?")
    parser.add_argument("--key-file", type=Path, default=stock.DEFAULT_KEY_FILE)
    parser.add_argument("--json", action="store_true", help="emit the full hardware contract")
    opts = parser.parse_args(argv)
    try:
        result = inspect(opts.firmware, opts.key_file)
    except (OSError, ValueError, BadZipFile, upd.ContainerError) as exc:
        parser.exit(1, f"s1_battery_re: {exc}\n")
    if opts.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(f"MC892 V2.40: dialog {result['dialog']['id']:#04x} -> "
              f"en string {result['string']['index']:#06x}; "
              f"{len(result['uart']['commands'])} matched UART commands")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
