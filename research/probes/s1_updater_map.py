"""Read-only stock DC-S1 MC892 V2.40 verifier. All decrypted data stays in memory."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
from zipfile import BadZipFile, ZipFile
import zlib

from inspect_container import BASE, ENTRY, TABLE, ContainerError, ascii_field, decoder, load, read_key, sha256


ROOT = Path(__file__).resolve().parents[2]
FIRMWARE_PATHS = (
    ROOT / "firmware/S1___V24.zip",
    Path("/home/user/github-project/lumix/s1/lumix-s1/firmware/S1___V24.zip"),
)
DEFAULT_KEY_FILE = Path("/home/user/github-project/lumix/S1/S1-key.txt")
MEMBER_SIZE = 90_226_176
MEMBER_SHA = "1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd"
TABLE_SHA = "375d9e1f6a522a8c24dedeba8c462ed3fa09cceed4a5c487e954aa0c6c98948d"
FIELD_SHA = "0c6b2c5f5352924fe2335fb364717796b6b97adc7a2e406900ae7de539c35bb0"
PROGRAM_BASE = 0x00130000
POSTBOOT = tuple(f"postboot{i}" for i in range(1, 6))
CALIBRATION = ("eep_ow_a", "eep_ow_b", "eep_adj", "eep_fix", "eep_act_a", "eep_act_b", "history")
LOAD = struct.Struct("<4s6I")
L1_BASES = (0x120000, 0x124000, 0x128000, 0x12C000)
SECTION = 1 << 20
MASK32 = (1 << 32) - 1
# LSR, ADD, ADD, STR, ADD, SUBS, BPL in each loader3 section-descriptor loop.
L1_LOOP = bytes.fromhex("231aa0e1 011182e0 047083e0 007081e5 063083e0 015055e2 f8ffff5a")
# Public algorithm constants. The digest covers the entire table in memory order.
PUBLIC_TABLES = {
    "aes_sbox": ("637c777bf26b6fc5", 256, "c2d8e5eed6cbebd8625fc18f81486a7733c04f9b0129ffbe974c68b90308b4f2"),
    "aes_inverse_sbox": ("52096ad53036a538", 256, "93631b0726f6fe6629daa743ee51b49f4477ed07391b68eeea0672a4a90018aa"),
    "sha256_k_le": ("982f8a4291443771", 256, "74ef7306e7452d6859b6463ce496b8df30925f69e1b2969e1f3f34bbc9c6af04"),
    "crc32_ieee_le": ("0000000096300777", 1024, "12f3e0576d447eb37b36d82ba0c1c5481b8f0d12fdc70347ce4a076b229d4c86"),
}

# Half-open program offsets of reviewed code or data in the pinned member.
PROGRAM_REGIONS = {
    "arm_boot": (0x4, 0x78, "4aa5b7c751c6f69c407425766085ad5b5983ff70e99b9175d6a498be48d42520"),
    "exception_save": (0x5A2EE0, 0x5A2EF0, "5fed14c97ad3d9674b63ec7f4e276f031d8a9634784b29c73b1f80adaf9a1e0a"),
    "exception_return": (0x5A2D9C, 0x5A2DAC, "b1fbf6f0f833969575d748a9d500cf2d8b10e245fc6923383366edd767cbb986"),
    "scatter_dispatch": (0x90, 0xBC, "28bffa6dbf0d8d7aa6cdd48e66529591332a1072c10abe44b61b054e11b853ef"),
    "scatter_copy": (0xC4, 0xDE, "cf8c3641f962b35e6bee978b05cc3cf9908f9c1a125b2f609ac7eb22135ab7d3"),
    "scatter_zero": (0xE0, 0xFC, "35c9c9990fd6fca376959800dc4a120df626f42d01eb18e8fdfebc5487f091ec"),
    "load_consumer": (0x1C19BC, 0x1C1A32, "db8163c6700b4c5afde2e28935b9f8819c3e73a145ef03bab1b9fac65b683cdb"),
    "load_address_wrapper": (0x39B898, 0x39B8C2, "b862a3a5afab8d29c11edb2b9b770f03646ebd3646c3a3cea0c615552566392a"),
    "data_window_lookup": (0x25740C, 0x25747A, "7a1249dd7818409af5cdbd6e7531520138d59d5ff8633aa07a07c21306c930e9"),
    "crc32_update": (0x4578EC, 0x457918, "30761b796599e4f803044502114d440a89a3346f44fce0f1ba708c9fea9ec78f"),
    "sha256_compress": (0x4E4DFA, 0x4E4EC4, "4fcef10a0fbc115a5c5233de5f4614bf856a5150448c975d521eb0574ebb53ad"),
    "aes_forward_lookup": (0x52ACAE, 0x52ACC0, "00ab4e545653861868bf65fdf921dc675272b694e761a191e123ff1329bd2281"),
    "aes_inverse_lookup": (0x52A940, 0x52A952, "71f7fb4fa899b7a214d490505d5feae36528727099b0a0db36dcf161e7e811ed"),
    "name_compare": (0x5A2178, 0x5A2214, "dc97f41d984878a1395f24dddcb7320d07cdacc6206c4c1364c97501bba4c7cf"),
    "calibration_names": (0x28D64C, 0x28D694, "f26e0baaf41f00102b4968f093234e6e0b8e459668053d68eba7039dd6b0cbd7"),
}
ROW = struct.Struct("<4I")
CP15_REGISTERS = {(1, 0): "SCTLR", (2, 0): "TTBR0", (2, 1): "TTBR1", (2, 2): "TTBCR",
                  (3, 0): "DACR", (12, 0): "VBAR", (0, 5): "MPIDR"}
# High halfwords of single- or double-register transfers. Lookahead includes overlapping hits.
CP15_HIGH = re.compile(b"(?=[\x00-\x1f][" + re.escape(bytes(range(14, 256, 16)))
                       + b"]|[\x40-\x5f][" + re.escape(bytes(range(12, 256, 16))) + b"])")


def require(condition, message):
    if not condition:
        raise ContainerError(message)


def default_firmware():
    for path in FIRMWARE_PATHS:
        if path.is_file():
            return path
    raise ContainerError("S1___V24.zip missing from both default locations")


def word(data, offset):
    require(0 <= offset <= len(data) - 4, "word outside component")
    return struct.unpack_from("<I", data, offset)[0]


def point_on_p256(field, byteorder):
    """Test only the affine x||y interpretation of these 64 bytes."""
    require(len(field) == 64, "expected 64 bytes")
    p = 2**256 - 2**224 + 2**192 + 2**96 - 1
    b = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
    x = int.from_bytes(field[:32], byteorder)
    y = int.from_bytes(field[32:], byteorder)
    return x < p and y < p and (y * y - x**3 + 3 * x - b) % p == 0


def header_report(image):
    require(len(image) >= TABLE, "truncated MC892 header")
    require(image[:4] == b"UPD\0" and image[:0x40] == image[0x2A0:0x2E0],
            "duplicate UPD header mismatch")
    require(image[12:28] == b"MC892".ljust(16, b"\0")
            and struct.unpack_from("<H", image, 0x1C)[0] == 0x0240, "unexpected model or version")
    require(image[BASE:BASE + 10] == b"panasonic\0", "vendor marker mismatch")
    flags = word(image, 0x20)
    require(flags == 0x00010004, "stock header word mismatch")
    field = bytes(image[0x220:0x260])
    require(sha256(field) == FIELD_SHA, "stock 64-byte field mismatch")
    require(not any(image[0x20A:0x220]) and not any(image[0x260:0x2A0]), "stock field-adjacent padding mismatch")
    return {
        "duplicate_header_bytes": 64, "header_word_0x20_le": flags,
        "field_0x220": {"size": len(field), "sha256": sha256(field), "role": "UNKNOWN",
                        "has_der_sequence_tag": field[0] == 0x30,
                        "zero_padding_ranges": [[0x20A, 0x220], [0x260, 0x2A0]],
                        "p256_affine_xy": {order: point_on_p256(field, order) for order in ("big", "little")}},
    }


def descriptor_table(image):
    require(len(image) >= TABLE, "truncated component directory")
    first, length, count = struct.unpack_from("<3I", image, 0x2E0)
    end = TABLE + count * ENTRY.size
    require((first, count) == (0x1400, 53) and end <= BASE + first
            and BASE + first + length == len(image), "stock component bounds mismatch")
    require(sha256(image[TABLE:end]) == TABLE_SHA, "stock descriptor table mismatch")
    entries = []
    cursor = first
    for raw, offset, size, p14, flag, digest, iv in ENTRY.iter_unpack(image[TABLE:end]):
        name = ascii_field(raw, "component name")
        require(offset == cursor and size <= first + length - cursor, "noncontiguous component area")
        require(flag == 2 or (flag == 3 and size % 16 == 0), "invalid encryption flag or size")
        entries.append((name, BASE + offset, size, p14, flag, digest, iv))
        cursor += size
    require(cursor == first + length, "incomplete component area")
    return entries


def digest_comparison(field, data):
    """Compare with two specific digest encodings without disclosing field bytes."""
    require(len(field) == 64, "expected 64 bytes")
    digest = hashlib.sha256(data).digest()
    return {"sha512": hashlib.sha512(data).digest() == field,
            "sha256_first_half": digest == field[:32], "sha256_second_half": digest == field[32:]}


def arm_pc_literal(data, offset):
    """Resolve the positive, PC-relative A32 LDR pc used by these boot stubs."""
    insn = word(data, offset)
    require(offset % 4 == 0 and insn >> 12 == 0xE59FF, "unexpected boot PC load")
    return word(data, offset + 8 + (insn & 0xFFF))


def init_operand(data, offset, register):
    """Read a loader3 loop's immediate MOV, MOVW or A32 literal LDR."""
    insn = word(data, offset)
    require((insn >> 12) & 15 == register, "unexpected L1 initializer register")
    opcode = insn & 0xFFFF0000
    if opcode == 0xE59F0000:
        return word(data, offset + 8 + (insn & 0xFFF))
    if insn & 0xFFF00000 == 0xE3000000:
        return ((insn >> 4) & 0xF000) | (insn & 0xFFF)
    require(opcode == 0xE3A00000, "unexpected L1 initializer opcode")
    rotation = 2 * ((insn >> 8) & 15)
    value = insn & 255
    return ((value >> rotation) | (value << (32 - rotation))) & MASK32


def boot_l1(data):
    require(data[0xE0:0xEC] == bytes.fromhex("ff0000eb 1208a0e3 f60000eb")
            and data[0x4D0:0x4D8] == bytes.fromhex("0010a0e1 101f02ee")
            and word(data, 0x100) == 0xE3866005 and word(data, 0x10C) == 0xEE016F10,
            "boot TTBR0 or SCTLR sequence mismatch")
    require(word(data, 0x11A4) == 0xE12FFF1E, "unexpected L1 builder terminator")
    tables = {base: {} for base in L1_BASES}
    runs, writes = Counter(), Counter()
    for pos in range(0x4E4, 0x11A4, 48):
        require(data[pos + 20:pos + 48] == L1_LOOP, "unexpected L1 store loop")
        va, counter, step, base, attribute = (
            init_operand(data, pos + 4 * i, reg) for i, reg in enumerate((3, 5, 6, 2, 4))
        )
        first = va >> 20
        require(base in tables and step == SECTION and va % SECTION == 0
                and first + counter < 4096, "invalid boot section span")
        runs[base] += 1
        writes[base] += counter + 1
        for index in range(first, first + counter + 1):
            tables[base][index] = (index * SECTION + attribute) & MASK32
    report = []
    for base, entries in tables.items():
        # Section type 10, supersection bit clear, matching VA and PA section numbers.
        identity = sum((desc & 0x40003) == 2 and desc >> 20 == i for i, desc in entries.items())
        require((runs[base], writes[base], identity) == (17, 4255, 4096), "boot L1 mapping mismatch")
        report.append({"base": base, "runs": runs[base], "writes": writes[base],
                       "distinct_entries": len(entries), "identity_sections": identity})
    return {"section_bytes": SECTION, "tables": report, "scope": "loader3_initialization"}


def table_matches(data, prefix, size, expected):
    prefix = bytes.fromhex(prefix)
    found = 0
    pos = data.find(prefix)
    while pos >= 0:
        found += sha256(data[pos:pos + size]) == expected
        pos = data.find(prefix, pos + 1)
    return found


def scan_cp15(data):
    """Count aligned encoding candidates, including data, predicated A32 and the *2 forms."""
    counts = Counter()
    for match in CP15_HIGH.finditer(data):
        pos = match.start()
        if pos % 2:
            continue
        high = struct.unpack_from("<H", data, pos)[0]
        condition = high >> 12
        # In A32 the high half follows the low half, in T32 it precedes it.
        for mode, low_pos in (("A32", pos - 2), ("T32", pos + 2)):
            if mode == "A32" and pos % 4 != 2:
                continue
            if mode == "T32" and (condition not in (14, 15) or low_pos + 2 > len(data)):
                continue
            low = struct.unpack_from("<H", data, low_pos)[0]
            if (high >> 8) & 15 == 14:
                if low & 0x0F1F != 0x0F10:  # p15, opcode1=0, CRm=0
                    continue
                name = CP15_REGISTERS.get((high & 15, (low >> 5) & 7))
            else:
                if low & 0x0FEF != 0x0F02:  # p15, CRm=2, double-register opcodes 0/1
                    continue
                name = "TTBR1_64" if low & 16 else "TTBR0_64"
            if name:
                family = "extended" if condition == 15 else "ordinary"
                access = "read" if high & 16 else "write"
                counts[f"{mode}.{family}.{name}.{access}"] += 1
    return dict(sorted(counts.items()))


def thumb_literal(data, offset):
    """Resolve a Thumb T1 PC-relative word load. PROGRAM_BASE is word aligned."""
    require(0 <= offset <= len(data) - 2 and offset % 2 == 0, "invalid Thumb instruction offset")
    insn = struct.unpack_from("<H", data, offset)[0]
    require(insn >> 11 == 9, "expected Thumb literal LDR")
    return word(data, ((offset + 4) & ~3) + 4 * (insn & 255))


def program_architecture(data, member_offset):
    regions = {}
    for name, (start, end, expected) in PROGRAM_REGIONS.items():
        digest = sha256(data[start:end])
        require(end <= len(data) and digest == expected, f"{name}: program region mismatch")
        mode = "A32" if name in ("arm_boot", "exception_save", "exception_return", "name_compare") else "T32"
        regions[name] = {"kind": "data" if name == "calibration_names" else mode,
                         "offset": start, "end": end, "va": PROGRAM_BASE + start, "va_end": PROGRAM_BASE + end,
                         "member_offset": member_offset + start, "sha256": digest}
    public_reads = {}
    for name, site in (("crc32_ieee_le", 0x4578F4), ("sha256_k_le", 0x4E4E42),
                       ("aes_sbox", 0x52ACAE), ("aes_inverse_sbox", 0x52A940)):
        location = thumb_literal(data, site) - PROGRAM_BASE
        _, size, digest = PUBLIC_TABLES[name]
        require(0 <= location <= len(data) - size and sha256(data[location:location + size]) == digest,
                "arithmetic routine referenced a different table")
        public_reads[name] = {"instruction_offset": site, "table_bytes": size}
    require(word(data, 0x88) == 0xFA000000, "core 0 ARM-to-Thumb scatter call mismatch")
    # At +0x90 ADR supplies +0xbc. Both little-endian bounds are relative to that literal.
    table_base = 0xBC
    start = table_base + word(data, table_base)
    end = table_base + word(data, table_base + 4)
    require((start, end) == (0xFC, 0x15C), "startup scatter table bounds mismatch")
    scatter = []
    for src, dst, size, handler in ROW.iter_unpack(data[start:end]):
        require(handler in (PROGRAM_BASE + 0xC4, PROGRAM_BASE + 0xE0), "unknown scatter operation")
        scatter.append({"operation": "copy" if handler == PROGRAM_BASE + 0xC4 else "zero",
                        "r0": src, "destination": dst, "size": size})
    overlay = thumb_literal(data, 0x1C19BC) - PROGRAM_BASE
    require(0 <= overlay <= len(data) - 5 * ROW.size and thumb_literal(data, 0x1C19E8) == 0x44414F4C,
            "LOAD descriptor or marker reference mismatch")
    # The wide LDR at VA 0x387410 reads the table address from VA 0x3874ac.
    window = word(data, 0x2574AC) - PROGRAM_BASE
    require(0 <= window <= len(data) - 4 * ROW.size, "data-window table outside program")
    rows = list(ROW.iter_unpack(data[window:window + 4 * ROW.size]))
    overlays = list(ROW.iter_unpack(data[overlay:overlay + 5 * ROW.size]))
    return {"status": "DISASM_VERIFIED", "regions": regions, "arithmetic_table_reads": public_reads,
            "scatter": scatter, "overlays": overlays, "window_rows": rows,
            "cp15_observation": "ENCODING_CANDIDATES", "cp15_encoding_counts": scan_cp15(data)}


def load_destination(address, rows):
    """Evaluate the LOAD consumer's two selected columns from the stock window table."""
    for size, _, source, destination in rows:
        limit = (source + size - 1) & MASK32
        if size and 0xDEAD not in (source, destination) and source <= address <= limit:
            return (destination + address - source) & MASK32
    return address


def verify_postboot_binding(entry, segment_size, descriptor, architecture):
    _, staged_address, header_address, declared_size = descriptor
    require(staged_address == header_address == entry["link_span_start"] and declared_size == segment_size,
            "program/postboot descriptor mismatch")
    w0, w1, w2, _, w4, w5 = entry["words"]
    require(all(v % 4 == 0 for v in (w0, w1, w2, w4, w5)), "unaligned LOAD word range")
    size = w5 - w4
    rows = architecture["window_rows"]
    destination = load_destination(w2, rows)
    matches = sum(row["operation"] == "copy" and (row["r0"], row["destination"], row["size"]) == (w4, w2, size)
                  for row in architecture["scatter"])
    require(matches == int(size > 0), "postboot/scatter copy mismatch")
    return {"status": "DISASM_VERIFIED", "copy_source": [w4, w5],
            "copy_destination": [destination, destination + size],
            "zero_destination": [load_destination(w0, rows), load_destination(w1, rows)],
            "matched_startup_copy_rows": matches}


def program_report(data, member_offset, p14):
    entry = arm_pc_literal(data, 0)
    require(p14 == 0x80000 and entry == 0x6D2CD0
            and word(data, entry - PROGRAM_BASE) == 0xEA000082, "program entry mismatch")
    model = b"DC-S1\0"
    require(data.count(model) == 1, "program model literal mismatch")
    model_word = struct.pack("<I", PROGRAM_BASE + data.index(model))
    references = data.count(model_word)
    require(references == 4, "program model pointer count mismatch")
    public = {name: table_matches(data, *spec) for name, spec in PUBLIC_TABLES.items()}
    require(all(n == 1 for n in public.values()), "public algorithm table mismatch")
    tokens = {n: data.count(n.encode("ascii") + b"\0") for n in CALIBRATION}
    require(all(tokens[n] == (7 if n == "history" else 1) for n in CALIBRATION),
            "calibration name evidence mismatch")
    oids = {"ec_public_key": "06072a8648ce3d0201", "prime256v1": "06082a8648ce3d030107",
            "ecdsa_with_sha256": "06082a8648ce3d040302"}
    return {"member_offset": member_offset, "descriptor_p14": p14, "link_base": PROGRAM_BASE,
            "entry_literal": entry, "dc_s1_pointer_words": references, "public_tables": public,
            "calibration_name_suffix_counts": tokens, "ecdsa_substring_count": data.count(b"ecdsa"),
            "ecdsa_p256_nul_count": data.count(b"ecdsa-p256\0"),
            "uppercase_upd_nul_count": data.count(b"UPD\0"), "architecture": program_architecture(data, member_offset),
            "der_oid_occurrences": {n: data.count(bytes.fromhex(v)) for n, v in oids.items()}}


def load_header(data, link_base):
    require(len(data) >= LOAD.size, "truncated LOAD header")
    magic, w0, w1, w2, w3, w4, w5 = LOAD.unpack_from(data)
    require(magic == b"LOAD", "LOAD marker mismatch")
    require(w0 == w3 and w2 <= w3 <= w1 and w3 - w2 == w5 - w4, "LOAD range mismatch")
    require(link_base + LOAD.size <= w4 <= w5 <= link_base + len(data), "LOAD source outside segment")
    return {"link_span_start": link_base, "words": [w0, w1, w2, w3, w4, w5],
            "paired_span_bytes": w3 - w2}


def usb_header(data):
    require(len(data) >= 0x50 and data[:10] == b"USBCHARGE\0", "usbcharge header mismatch")
    field_a, field_c = struct.unpack_from("<HI", data, 0x0A)
    require((field_a, field_c) == (0x200, 0x10D77), "usbcharge header words mismatch")
    sp, *handlers = struct.unpack_from("<16I", data, 0x10)
    require(sp >> 24 == 0x20 and sp % 8 == 0, "usbcharge initial stack mismatch")
    populated = [i for i, value in enumerate(handlers, 1) if value]
    require(populated == [1, 2, 3, 11, 14, 15]
            and all(v >> 24 == 0x08 and v & 1 for v in handlers if v), "usbcharge vector mismatch")
    return {"marker": "USBCHARGE", "field_0x0a": field_a, "field_0x0c": field_c,
            "vector_offset": 0x10, "initial_sp": sp, "thumb_handler_count": len(populated)}


def usb_payload_extent(data, payload_size):
    end = 0x10 + payload_size
    require(0x50 <= end < len(data) and data[end - 1] != 0xFF
            and data.count(0xFF, end) == len(data) - end, "usbcharge declared payload extent mismatch")
    return {"payload_bytes_after_header": payload_size, "padding_matches": True}


def usb_link_evidence(data, payload_size):
    """Tie the stock Cortex-M vectors to Thumb instructions inside the declared payload."""
    require(0x40 <= payload_size <= len(data) - 0x10, "truncated usbcharge payload")
    payload = data[0x10:0x10 + payload_size]
    # Two PC-relative literal loads, followed by BLX r0 and BX r0 respectively.
    stub = bytes.fromhex("0148 8047 0148 0047")
    require(payload.count(stub) == 1, "usbcharge reset signature missing or ambiguous")
    reset_offset = payload.index(stub)
    reset, nmi, hard_fault = struct.unpack_from("<3I", payload, 4)
    base = (reset & ~1) - reset_offset
    require(reset & 1 and base >= 0 and base % 4 == 0 and reset_offset % 4 == 0, "usbcharge reset layout mismatch")
    targets = [word(payload, reset_offset + delta) for delta in (8, 12)]
    require(len(set(targets)) == 2 and all(v & 1 and base <= (v & ~1) < base + payload_size for v in targets),
            "usbcharge reset literal target outside payload")
    require(nmi != hard_fault, "usbcharge vector anchors unexpectedly coincide")
    for vector in (nmi, hard_fault):
        offset = (vector & ~1) - base
        require(vector & 1 and 0 <= offset <= len(payload) - 2 and payload[offset:offset + 2] == b"\xfe\xe7",
                "usbcharge exception self-loop mismatch")
    return {"status": "DISASM_VERIFIED", "payload_link_base": base, "reset_offset_in_component": reset_offset + 0x10,
            "distinct_reset_callees": len(set(targets)), "verified_exception_self_loops": 2}


def analyze(firmware=None, *, key_file=DEFAULT_KEY_FILE):
    """Verify the pinned V2.40 member and return a JSON-serializable report."""
    path = default_firmware() if firmware is None else Path(firmware)
    with ZipFile(path) as archive:
        members = archive.infolist()
        require(len(members) == 1 and members[0].filename == "S1___V24.bin"
                and members[0].file_size == MEMBER_SIZE, "unexpected stock ZIP member or size")
    image, crc = load(path)
    with image:
        header = header_report(image)
        entries = descriptor_table(image)
        fingerprint = sha256(image)
        require(fingerprint == MEMBER_SHA, "stock member SHA-256 mismatch")
        field = image[0x220:0x260].tobytes()
        ranges = (("first_header", 0, 0x40), ("descriptors", TABLE, TABLE + len(entries) * ENTRY.size),
                  ("after_field", 0x260, len(image)), ("from_mirror", 0x2A0, len(image)),
                  ("component_area", entries[0][1], len(image)))
        header["field_0x220"]["digest_tests"] = {
            label: digest_comparison(field, image[lo:hi]) for label, lo, hi in ranges
        }
        try:
            key = read_key(Path(key_file))
        except (OSError, ValueError):
            raise ContainerError("key file missing, unreadable or malformed") from None
        boot, postboot, calibration, tails, protected_digests, verified = {}, {}, {}, {}, {}, []
        program_start = None
        encrypted = 0
        with decoder(key) as decode:
            for name, start, size, p14, flag, digest, iv in entries:
                with image[start:start + size] as part:
                    plain = decode(iv, part) if flag == 3 else bytes(part)
                require(hashlib.sha256(plain).digest() == digest, f"{name}: plaintext SHA-256 mismatch")
                verified.append(name)
                encrypted += flag == 3
                if name == "loader1":
                    require(arm_pc_literal(plain, 0x168) == 0x70029D00
                            and plain[0x130:0x134] == bytes.fromhex("780000fb")
                            and plain[0x31A:0x31E] == bytes.fromhex("2de9f74f"), "loader1 startup mismatch")
                    boot[name] = {"handoff_literal": 0x70029D00, "arm_to_thumb_call": True}
                elif name == "loader2":
                    target = arm_pc_literal(plain, 0x1B4)
                    require(target == 0x7B100000, "loader2 handoff mismatch")
                    boot[name] = {"handoff_literal": target}
                elif name == "loader3":
                    trampoline = arm_pc_literal(plain, 0x23C)
                    handoff = arm_pc_literal(plain, 0x3E0)
                    require(trampoline == 0x330 and handoff == PROGRAM_BASE + 4 and word(plain, 0x18) == 0xEA00000B
                            and arm_pc_literal(plain, 0x4C) == PROGRAM_BASE, "loader3 handoff mismatch")
                    boot[name] = {"trampoline_literal": trampoline, "program_handoff": handoff, "l1": boot_l1(plain)}
                    boot[name]["irq_vector_slot_target"] = PROGRAM_BASE
                    boot[name]["cp15_encoding_counts"] = scan_cp15(plain)
                elif name == "program":
                    program_start = start
                    program = program_report(plain, start, p14)
                elif name in POSTBOOT:
                    require(program_start is not None, "missing program before postboot")
                    entry = load_header(plain, PROGRAM_BASE + start - program_start)
                    arch = program["architecture"]
                    entry["load_plan"] = verify_postboot_binding(entry, size, arch["overlays"][POSTBOOT.index(name)], arch)
                    entry["cp15_encoding_counts"] = scan_cp15(plain)
                    postboot[name] = entry
                elif name in CALIBRATION:
                    if name == "history":
                        require(plain.count(0) == size, "stock history template mismatch")
                    else:
                        require(size > 0 and plain.count(plain[0]) < size, "stock calibration template mismatch")
                    calibration[name] = {"size": size, "sha256": digest.hex(),
                                         "content": "all_zero" if name == "history" else "mixed"}
                elif name == "usbcharge":
                    usb = usb_header(plain)
                    usb.update(usb_payload_extent(plain, usb["field_0x0c"]))
                    usb["link_evidence"] = usb_link_evidence(plain, usb["field_0x0c"])
                if name in ("program", "postboot3"):
                    require(plain[-16:] == b"\xff" * 16, "stock trailing block mismatch")
                    tails[name] = True
                    protected_digests[name] = digest.hex()
        return {"status": "STOCK_BYTES_VERIFIED", "container_id": "MC892", "bcd_version": "0240",
                "member_sha256": fingerprint, "member_size": len(image), "outer_crc32": f"{crc:08x}",
                "header": header, "descriptor_sha256": TABLE_SHA, "verified_components": verified,
                "verified_count": len(verified), "encrypted_count": encrypted, "plain_count": len(verified) - encrypted,
                "boot": boot, "program": program, "postboot": postboot, "usbcharge": usb,
                "calibration_templates": calibration, "last_16_bytes_all_ff": tails,
                "protected_component_sha256": protected_digests,
                "vendor_signature": "UNKNOWN", "runtime_app_mmu": "UNKNOWN", "on_device_update": "NOT_RUN",
                "device_policy": dict.fromkeys(("erase_bits", "phase_c_preservation", "version_gate",
                                                "usb_menu", "accessory_update", "channel_4_recovery",
                                                "usbcharge_programming_order", "tail_page_permissions"), "UNKNOWN")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", nargs="?", type=Path, help="stock S1___V24.zip")
    parser.add_argument("--key-file", type=Path, default=DEFAULT_KEY_FILE)
    args = parser.parse_args()
    try:
        report = analyze(args.firmware, key_file=args.key_file)
    except ContainerError as exc:
        print(json.dumps({"status": "ERROR", "error": str(exc)}), file=sys.stderr)
        return 1
    except (OSError, EOFError, BadZipFile, zlib.error, RuntimeError):
        print(json.dumps({"status": "ERROR", "error": "archive or decoder unavailable"}), file=sys.stderr)
        return 1
    print(json.dumps(report, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
