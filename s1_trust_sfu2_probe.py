"""Verify the original MC892 V2.40 signature and inspect stock update/card data flows."""

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
from zipfile import BadZipFile, ZipFile

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import inspect_container as upd
import s1_updater_map as stock
import s1_video_tables as video
from s1_abi_probe import objdump_rows


BASE = stock.PROGRAM_BASE
TAG = b"ecdsa-p256\0"
# NIST SP 800-186, P-256. These are public domain parameters.
P256 = {
    "p": 2**256 - 2**224 + 2**192 + 2**96 - 1,
    "b": 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B,
    "Gx": 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
    "Gy": 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5,
    "n": 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551,
}
# DER SubjectPublicKeyInfo prefix for an uncompressed prime256v1 point.
SPKI = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d03010703420004")

# Bounded stock T32 excerpts. The offsets below belong to program, never to the ZIP.
WITNESSES = {
    "profile_argument": (0x28D04E, "704902a8d4f17bfc"),
    "signed_header": (0x4616A2, "402204f1a0010d46"),
    "signed_length_and_sha256": (0x4616CA, "d4f8e80021aac0ebc00101eb00104c2101eb8001284683f074fb"),
    "profile_point_copy": (0x4616E4, "d9f864004022816d29a839f7dcee"),
    "package_signature_arguments": (0x4616F2, "04f1200221a929a86bf0a4fa"),
    "crc32_update_call": (0x45794A, "19466846fff7cdff"),
    "sha256_rotates": (0x4E4E64, "4feab20787ea723787eab25c"),
    "serial_clear_input": (0x5347C2, "402167a866f6eeee"),
    "serial_copy_fields": (0x5347E2, "d04910220df5cf7066f65eeece4920220df5d77066f658ee"),
    "serial_halfwords": (0x5347FE, "008dadf8ce01ca480088adf8d001c9484188adf8d2118188adf8d411c088adf8d6013088adf8d801"),
    "serial_transform": (0x53484A, "4020009098ab024667a901a898f78ff8"),
    "serial_frame": (0x534860, "3088402298a9adf81c020df21e2066f61cee"),
    "serial_transfer": (0x53490C, "4222aaab009787a901972af673fb"),
    "active_transfer": (0x5349B6, "8022b8ab009767a901972af6e0fa"),
    "active_actual_count": (0x5349C6, "b8988028"),
    "active_hash_input": (0x5349DA, "40216a4667a8b0f7f4f9"),
    "serial_aes_setup": (0x4CC904, "006904f5b871c21004f1140005465ef056f9"),
    "independent_block_loop": (0x58A9FE, "b5683a46d6e9003041469847641ba8442f44f6d1"),
    "calibration_buffer_copy": (0x28D352, "4ff4003220980ef1a6e8"),
    "restart_address_readback": (0x2572F8, "0a6802604a6842608a688260c968c160"),
    "cipher_material_copy": (0x4CC8CC, "0069c21004f5b870cef6e8ed"),
    "decoded_halfword_use": (0x534A9A, "949880b2"),
    "controller_header_reference": (0x28D030, "02a8806d00bf019a29464e9000f052fc"),
    "controller_control_word": (0x28D0F4, "4e98006a"),
    "model_identity_copy": (0x460FB6, "0aa104f1200066f086fb"),
    "version_operands": (0x28D92A, "a08bb96980b28142"),
    "calibration_descriptor": (0x28D27C, "1daa314602a8d4f177fb"),
    "usbcharge_service_arguments": (0x28DA0C, "0398c16810300ef055fa"),
    "terminal_request_call": (0x28D5B0, "caf15ff9"),
}


def check(condition, message):
    if not condition:
        raise upd.ContainerError(message)


def anchors(program):
    report = {}
    for name, (off, encoding) in WITNESSES.items():
        raw = bytes.fromhex(encoding)
        check(program[off:off + len(raw)] == raw, f"{name}: instruction bytes differ")
        rows = objdump_rows(raw, BASE + off, True)
        cursor = BASE + off
        listing = []
        for va, size, op, args in rows:
            check(va == cursor and size in (2, 4) and not op.startswith("."),
                  f"{name}: incomplete instruction")
            listing.append({"va": va, "asm": f"{op} {args}".strip()})
            cursor += size
        check(cursor == BASE + off + len(raw), f"{name}: incomplete disassembly")
        report[name] = {"segment": "program", "offset": off, "va": BASE + off, "isa": "T32",
                        "bytes_le": raw.hex(), "instructions": listing}
    return report


def swap_pair(field):
    """Reverse each 32-byte integer independently, preserving its position."""
    check(len(field) == 64, "expected a pair of 32-byte integers")
    return bytes(field[:32])[::-1] + bytes(field[32:])[::-1]


def verify_digest(point, signature, digest):
    """Verify only. Inputs use conventional big-endian x||y, r||s and prehash."""
    check(len(digest) == 32 and len(signature) == 64, "invalid ECDSA input length")
    check(stock.point_on_p256(point, "big"), "invalid P-256 public point")
    integers = bytearray()
    for half in (signature[:32], signature[32:]):
        if not 0 < int.from_bytes(half, "big") < P256["n"]:
            return False
        value = half.lstrip(b"\0")
        if value[0] & 0x80:
            value = b"\0" + value
        integers.extend(bytes((2, len(value))) + value)

    # pkeyutl accepts a precomputed digest. Public verification inputs travel
    # over anonymous pipes. No key material is passed in argv or written to disk.
    with ExitStack() as stack:
        fds = []
        for payload in (SPKI + point, bytes((0x30, len(integers))) + integers):
            rd, wr = os.pipe()
            stack.callback(os.close, rd)
            with os.fdopen(wr, "wb") as stream:
                stream.write(payload)
            fds.append(rd)
        result = subprocess.run(
            ["openssl", "pkeyutl", "-verify", "-pubin", "-keyform", "DER",
             "-inkey", f"/proc/self/fd/{fds[0]}", "-sigfile", f"/proc/self/fd/{fds[1]}",
             "-pkeyopt", "digest:sha256"],
            input=digest, pass_fds=fds, capture_output=True, timeout=10,
            env={**os.environ, "LC_ALL": "C"})
    if result.returncode == 0:
        return True
    if result.returncode == 1 and b"Signature Verification Failure" in result.stdout:
        return False
    raise upd.ContainerError("OpenSSL failed to execute ECDSA verification")


def signed_range(image):
    check(len(image) >= upd.TABLE, "truncated signature directory")
    first, _, count = struct.unpack_from("<III", image, 0x2E0)
    start = upd.BASE + 160
    end = start + 76 + upd.ENTRY.size * count
    check(count and end <= upd.BASE + first <= len(image), "signed directory outside component boundary")
    return start, end


def profiles(program):
    label = program.find(TAG)
    check(label > 0 and program[label - 1] == 0 and program.count(TAG) == 1, "stock algorithm label mismatch")
    pointer = struct.pack("<I", BASE + label)
    records = []
    for match in re.finditer(re.escape(pointer), program):
        slot = match.start()
        if slot % 4:
            continue
        check(slot >= 0x50 and slot + 12 <= len(program), "truncated public profile")
        vendor = stock.word(program, slot - 8) - BASE
        size, va = struct.unpack_from("<II", program, slot + 4)
        offset = va - BASE
        check(0 <= vendor < len(program) and program.startswith(b"panasonic\0", vendor),
              "invalid profile vendor label")
        check(size == 64 and 0 <= offset <= len(program) - size, "invalid public point bounds")
        point = program[offset:offset + size]
        check(stock.point_on_p256(point, "little"), "profile contains invalid public point")
        records.append({"profile_offset": slot - 0x50, "algorithm_pointer_offset": slot,
                        "point_offset": offset, "point_size": size, "point_sha256_le_xy": upd.sha256(point)})
    check(len(records) == 2, "unexpected number of stock public profiles")
    return label, records


def signature_report(image, program):
    lo, hi = signed_range(image)
    field = bytes(image[0x220:0x260])
    signature = swap_pair(field)
    digest = hashlib.sha256(image[lo:hi]).digest()
    label, records = profiles(program)
    selected = stock.thumb_literal(program, 0x28D04E) - BASE
    check(selected in [r["profile_offset"] for r in records], "profile argument is outside the stock pair")
    for record in records:
        pos = record["point_offset"]
        point = swap_pair(program[pos:pos + 64])
        record["verified"] = verify_digest(point, signature, digest[::-1])
        record["selected_at_update_call"] = record["profile_offset"] == selected
    check([r["profile_offset"] for r in records if r["verified"]] == [selected],
          "stock signature and selected public profile disagree")
    selected_offset = next(r["point_offset"] for r in records if r["verified"])
    point = swap_pair(program[selected_offset:selected_offset + 64])
    controls = {"sha256_in_standard_order": verify_digest(point, signature, digest),
                "signature_halves_as_big_endian": verify_digest(point, field, digest[::-1])}
    for name, begin, end in (("omit_first_byte", lo + 1, hi), ("omit_last_byte", lo, hi - 1),
                             ("include_descriptor_padding", lo, upd.BASE + stock.word(image, 0x2E0))):
        controls[name] = verify_digest(point, signature, hashlib.sha256(image[begin:end]).digest()[::-1])
    check(not any(controls.values()), "unexpected positive stock signature control")
    return {"status": "STOCK_SIGNATURE_VERIFIED", "algorithm": "ECDSA-P256",
            "field_range": [0x220, 0x260], "encoding": "r_le32bytes || s_le32bytes",
            "affine_xy": {o: stock.point_on_p256(field, o) for o in ("little", "big")},
            "field_sha256": upd.sha256(field), "message_range": [lo, hi], "message_size": hi - lo,
            "message_sha256": digest.hex(), "digest_to_scalar": "little_endian",
            "algorithm_label_program_offset": label, "profiles": records, "negative_controls": controls,
            "installed_boot_trust_anchor": "UNKNOWN"}


def parameter_hits(name, plain):
    hits = []
    for parameter, value in P256.items():
        for order in ("big", "little"):
            token = value.to_bytes(32, order)
            for match in re.finditer(re.escape(token), plain):
                hits.append({"segment": name, "offset": match.start(), "parameter": parameter, "byteorder": order})
    return hits


def primitive_reads(program):
    reads = {}
    for name, site in (("crc32_ieee_le", 0x4578F4), ("sha256_k_le", 0x4E4E42),
                       ("aes_sbox", 0x52ACAE), ("aes_inverse_sbox", 0x52A940)):
        _, size, digest = stock.PUBLIC_TABLES[name]
        offset = stock.thumb_literal(program, site) - BASE
        check(0 <= offset <= len(program) - size and upd.sha256(program[offset:offset + size]) == digest,
              f"{name}: referenced table differs")
        reads[name] = {"ldr_offset": site, "table_offset": offset, "bytes": size, "table_sha256": digest}
    return reads


def direct_call(listing, pc, isa="bl"):
    op, operand, _ = listing.at(pc)
    check(op == isa and re.fullmatch(r"0x[0-9a-f]+", operand), "unexpected direct call")
    return int(operand, 16) - BASE


def check_ops(listing, label, expected):
    for pc, mnemonic, args in expected:
        check(listing.at(pc)[:2] == (mnemonic, args), f"{label}: operand differs at program +{pc:#x}")


def cipher_material_path(listing):
    # Confirm both callers load a pointer, without resolving the literal pool.
    for pc in (0x534834, 0x534A04):
        op, args, _ = listing.at(pc)
        check(op == "ldr" and args.startswith("r1, [pc, #"), "cipher material argument differs")
    for pc, target in ((0x534830, 0x4CC8E2), (0x534A00, 0x4CC8E2),
                       (0x534838, 0x4CC8C8), (0x534A08, 0x4CC8C8)):
        check(direct_call(listing, pc) == target, "cipher preparation order differs")
    check(direct_call(listing, 0x4CC8D4, "blx") == 0x39B4A8, "material copy target differs")
    check_ops(listing, "cipher context", (
        (0x4CC8E2, "str", "r1, [r0, #16]"), (0x4CC8E4, "movs", "r1, #0"),
        (0x4CC8E6, "strb", "r1, [r0, #404]"), (0x4CC8CA, "mov", "r4, r0"),
        (0x4CC8CC, "ldr", "r0, [r0, #16]"), (0x4CC8CE, "asrs", "r2, r0, #3"),
        (0x4CC8D0, "add", "r0, r4, #368"), (0x4CC8D8, "movs", "r0, #1"),
        (0x4CC8DA, "strb", "r0, [r4, #404]"), (0x4CC8A8, "str", "r1, [r0, #400]"),
        (0x4CC906, "add", "r1, r4, #368"), (0x4CC90A, "asrs", "r2, r0, #3"),
        (0x4CC90C, "add", "r0, r4, #20"), (0x4CC942, "add", "r1, r4, #368"),
        (0x4CC946, "asrs", "r2, r0, #3"), (0x4CC948, "add", "r0, r4, #20")))
    return {"size_bits_offset": 16, "material_source": "PC-relative pointer argument in r1",
            "context_material_range": [368, 384], "copy_bytes": 16, "ready_byte_offset": 404,
            "mode_word_offset": 400, "expanded_context_offset": 20,
            "common_setup": [0x4CC8E2, 0x4CC8C8, 0x4CC8A8],
            "forward_setup": [0x4CC900, 0x52ABC2], "inverse_setup": [0x4CC93C, 0x52AB62],
            "source_material_equality": "UNKNOWN"}


def card_cipher(program, listing):
    # Both card routines select the same mode. Its two table entries process
    # whole blocks with separate forward/inverse callbacks and the same loop.
    for pc, target in ((0x534840, 0x4CC8A8), (0x534A10, 0x4CC8A8),
                       (0x534846, 0x4CC900), (0x4CC912, 0x52ABC2), (0x52ABD4, 0x52AB36),
                       (0x52ABF2, 0x52A9FA), (0x52AA6A, 0x52ACAE),
                       (0x534A16, 0x4CC93C), (0x4CC94E, 0x52AB62), (0x52AB74, 0x52AB36),
                       (0x4CC91E, 0x4CC8F2), (0x4CC95A, 0x4CC8F2), (0x58AA20, 0x58A9D2),
                       (0x534856, 0x4CC978), (0x534A26, 0x4CC98E)):
        check(direct_call(listing, pc) == target, "card cipher call differs")
    for pc, op, args in ((0x53482C, "movs", "r1, #128"), (0x5349FC, "movs", "r1, #128"),
                         (0x53483C, "movs", "r1, #0"), (0x534A0C, "movs", "r1, #0"),
                         (0x4CC8F2, "cbz", "r0, 0x5fc8f8"), (0x4CC8F8, "movs", "r0, #1"),
                         (0x52AB36, "cmp", "r0, #16"), (0x52AB38, "beq", "0x65ab46"),
                         (0x52AB46, "movs", "r0, #10"), (0x52AB4A, "movs", "r0, #4"),
                         (0x534A1A, "movs", "r0, #64"), (0x534A22, "add", "r1, sp, #412")):
        check(listing.at(pc)[:2] == (op, args), "card block-mode parameters differ")
    table = stock.thumb_literal(program, 0x52ACF8) - BASE
    calls = struct.unpack_from("<II", program, table + 24 + 8)
    check(calls == (BASE + 0x58A9D3, BASE + 0x58AA17), "card block callbacks differ")
    return {"algorithm": "AES-128-ECB", "block_bytes": 16, "block_count": 4, "rounds": 10,
            "evidence": "STATIC_CALLS_AND_BLOCK_LOOP", "material_loading": cipher_material_path(listing)}


def local_span(base, size, address, width):
    offset = address - base
    check(width > 0 and 0 <= offset <= size - width, "field outside decrypted stack buffer")
    return [offset, offset + width]


def decoded_record(listing):
    check_ops(listing, "inverse transform", (
        (0x534A1A, "movs", "r0, #64"), (0x534A1C, "str", "r0, [sp, #0]"),
        (0x534A1E, "add", "r3, sp, #540"), (0x534A20, "mov", "r2, r0"),
        (0x534A22, "add", "r1, sp, #412")))
    # Check the data operands only. Source identities, selector values and
    # the destination of a persistent entitlement are outside this record.
    fields = []
    for length, sp_offset, load_size_pc, address_pc, copy_pc, compare_size_pc, compare_pc in (
            (16, 542, 0x534A30, 0x534A34, 0x534A38, 0x534A3E, 0x534A42),
            (32, 558, 0x534A56, 0x534A5A, 0x534A5E, 0x534A64, 0x534A68)):
        check_ops(listing, "plaintext block", (
            (load_size_pc, "movs", f"r2, #{length}"), (load_size_pc + 2, "mov", "r0, sp"),
            (address_pc, "addw", f"r1, sp, #{sp_offset}"), (compare_size_pc, "movs", f"r2, #{length}"),
            (compare_size_pc + 2, "mov", "r0, sp")))
        check(direct_call(listing, copy_pc, "blx") == 0x39B4A8 and direct_call(listing, compare_pc) == 0x4877B4,
              "plaintext block transfer/comparison differs")
        span = local_span(540, 64, sp_offset, length)
        fields.append({"read": span, "used": span, "operation": "copy_then_compare_bytes",
                       "reference": "corresponding_serial_input_source"})
    check_ops(listing, "plaintext scalars", (
        (0x534A7A, "movs", "r2, #2"), (0x534A7C, "ldrh", "r0, [sp, #590]"),
        (0x534A82, "strh", "r0, [sp]"), (0x534A86, "mov", "r0, sp"),
        (0x534A9A, "ldr", "r0, [sp, #592]"), (0x534A9C, "uxth", "r0, r0"),
        (0x534AA0, "cmp", "r0, r1"), (0x534AB0, "movs", "r2, #4"),
        (0x534AB2, "ldr", "r0, [sp, #600]"), (0x534AB4, "mov", "r1, sp"),
        (0x534AB6, "str", "r0, [sp, #4]"), (0x534AB8, "add", "r0, sp, #4"),
        (0x534ACA, "ldr", "r0, [sp, #540]"), (0x534ACC, "uxth", "r0, r0"),
        (0x4877EC, "ldrb", "r3, [r0], #1"), (0x4877F0, "ldrb", "r4, [r1], #1"),
        (0x4877F4, "subs", "r3, r3, r4")))
    check(listing.at(0x534A9E)[0] == "ldrh" and
          all(direct_call(listing, p) == 0x4877B4 for p in (0x534A88, 0x534ABA)), "scalar comparison differs")
    for sp_offset, read, used, op in ((590, 2, 2, "compare_bytes"), (592, 4, 2, "compare_halfword"),
                                      (600, 4, 4, "compare_bytes"), (540, 4, 2, "classify_halfword")):
        fields.append({"read": local_span(540, 64, sp_offset, read), "used": local_span(540, 64, sp_offset, used),
                       "operation": op})
    check_ops(listing, "card import result", ((0x51C3F0, "mov", "r0, sp"), (0x534962, "mov", "r6, r0"),
                                               (0x534984, "str", "r7, [r6, #0]"),
                                               (0x534AD2, "str", "r0, [r6, #0]")))
    check(direct_call(listing, 0x51C3F2) == 0x534956, "card import caller differs")
    return {"plaintext_bytes": 64, "fields": sorted(fields, key=lambda field: field["used"][0]),
            "parser_result": {"destination": "immediate_caller_stack", "relative_write": [0, 4],
                              "direct_store_sites": 2},
            "persistent_eep_commit": "UNKNOWN"}


def normal_update_flow(image, parts):
    program = parts["program"]
    listing = video.ThumbListing(program, 0x28D030, 0x28D040)
    # (enclosing function entry, instruction, transfer, destination), all program-relative.
    # The two entry routes and the terminal request are direct calls. The v2
    # format dispatcher removes its frame and tail-transfers to the parser.
    links = (
        (0x0ECED4, 0x0ECF08, "bl", 0x0ED512), (0x0ED512, 0x0ED57E, "bl", 0x28CF6E),
        (0x0F49A2, 0x0F49E8, "bl", 0x0F7840), (0x0F7840, 0x0F795E, "bl", 0x28CF6E),
        (0x28CF6E, 0x28D028, "bl", 0x461092), (0x28CF6E, 0x28D03C, "bl", 0x28D8E4),
        (0x28D8E4, 0x28D8FC, "bl", 0x460F9C), (0x460F9C, 0x460FBC, "bl", 0x4C76CC),
        (0x28D8E4, 0x28D922, "blx", 0x5A2178), (0x28CF6E, 0x28D052, "bl", 0x46194C),
        (0x28CF6E, 0x28D07A, "bl", 0x461918), (0x461918, 0x461946, "b", 0x461474),
        (0x461474, 0x4616E0, "bl", 0x4E4DCC), (0x461474, 0x4616FA, "bl", 0x4CCC46),
        (0x28CF6E, 0x28D282, "bl", 0x461974), (0x28CF6E, 0x28D3AC, "bl", 0x46DAF4),
        (0x28CF6E, 0x28D402, "bl", 0x28D9BC), (0x28D9BC, 0x28D9D6, "bl", 0x461974),
        (0x28D9BC, 0x28DA00, "bl", 0x28CE8E), (0x28D9BC, 0x28DA12, "bl", 0x29BEC0),
        (0x28CF6E, 0x28D5B0, "bl", 0x457872), (0x457872, 0x457884, "bl", 0x2572AC),
    )
    edges = []
    for entry, site, op, dest in links:
        check(listing.at(entry)[0] in ("stmdb", "push", "ldr"), "unexpected update function entry")
        actual = direct_call(listing, site, op)
        check(actual == dest, f"unexpected update edge at program +{site:#x}")
        edges.append({"from": entry, "site": site, "instruction": op.upper(), "to": actual})

    check_ops(listing, "header provenance", (
        (0x461188, "str", "r5, [r4, #88]"), (0x28D030, "add", "r0, sp, #8"),
        (0x28D032, "ldr", "r0, [r0, #88]"), (0x28D038, "mov", "r1, r5"),
        (0x28D03A, "str", "r0, [sp, #312]"), (0x28D0F4, "ldr", "r0, [sp, #312]"),
        (0x28D0F6, "ldr", "r0, [r0, #32]"), (0x28D8E8, "mov", "r4, r0"),
        (0x28D8EA, "ldrb", "r0, [r0, #32]"), (0x28D8F2, "and", "r8, r0, #15"),
        (0x28D8F6, "mov", "r7, r1"), (0x28D8FA, "mov", "r0, sp"),
        (0x460FB8, "add", "r0, r4, #32"), (0x28D91C, "add", "r1, sp, #32"),
        (0x28D91E, "add", "r0, r4, #12"), (0x28D92A, "ldrh", "r0, [r4, #28]"),
        (0x28D92C, "ldr", "r1, [r7, #24]"), (0x28D92E, "uxth", "r0, r0"),
        (0x28D930, "cmp", "r1, r0")))
    check(listing.at(0x28D932)[0] == "bge", "version comparison category differs")
    check_ops(listing, "caller request fields", (
        (0x0ED54A, "movs", "r0, #2"), (0x0ED54E, "strd", "r4, r0, [sp, #8]"),
        (0x0ED57C, "mov", "r0, sp"), (0x0F792C, "movs", "r4, #3"),
        (0x0F793A, "movs", "r4, #2"), (0x0F7952, "strd", "r4, r6, [sp, #76]"),
        (0x0F795A, "add", "r0, sp, #64")))
    model = bytes(image[12:28]).rstrip(b"\0")
    model_offset = video.thumb_r1_text(program, 0x460FB6, model)
    version, = struct.unpack_from("<H", image, 28)
    format_word, control = stock.word(image, 8), stock.word(image, 32)
    check_ops(listing, "v2 header selection", (
        (0x46192C, "ldr", "r2, [r0, #88]"), (0x46193C, "ldr", "r2, [r2, #8]"),
        (0x46193E, "cmp", "r2, #512"), (0x461944, "pop", "{r4, r5}"),
        (0x4614A2, "ldr", "r0, [r9, #88]"), (0x4614A8, "str", "r0, [sp, #64]"),
        (0x4614AC, "ldr", "r0, [r9, #44]"), (0x4614B0, "str", "r0, [sp, #228]"),
        (0x46169E, "ldr", "r4, [sp, #228]"), (0x4616A0, "ldr", "r0, [sp, #64]"),
        (0x4616A2, "movs", "r2, #64"), (0x4616A4, "add", "r1, r4, #160")))
    check(format_word == 512 and listing.at(0x461942)[0] == "bcc", "stock header format route differs")
    check(direct_call(listing, 0x4616AA) == 0x4877B4 and image[:64] == image[0x2A0:0x2E0],
          "mirrored stock header differs")

    check_ops(listing, "calibration page argument", (
        (0x28D268, "ldr", "r0, [sp, #312]"), (0x28D26C, "ldrb", "r0, [r0, #32]"),
        (0x28D270, "and", "r0, r0, #15"), (0x28D274, "str", "r0, [sp, #0]"),
        (0x28D3A8, "ldr", "r1, [sp, #0]"), (0x28D3AA, "ldr", "r0, [sp, #128]"),
        (0x28D3EC, "adds", "r6, r6, #1"), (0x28D3EE, "cmp", "r6, r7"),
        (0x28D3F0, "blt", "0x3bd268")))
    # calibration() separately verifies the shared A/B name path, guarded shift and copy target.
    page_size = (control & 15) << 7
    check((control & 15) == 4 and page_size <= len(parts["eep_act_a"]), "stock page-copy length differs")
    check_ops(listing, "USB component arguments", (
        (0x28D9D0, "mov", "r2, sp"), (0x28D9D2, "mov", "r1, r4"),
        (0x28DA0C, "ldr", "r0, [sp, #12]"), (0x28DA0E, "ldr", "r1, [r0, #12]"),
        (0x28DA10, "adds", "r0, #16")))
    video.thumb_r1_text(program, 0x28CE9A, b"USBCHARGE")
    payload_size = stock.word(parts["usbcharge"], 12)
    check(parts["usbcharge"].startswith(b"USBCHARGE\0") and payload_size <= len(parts["usbcharge"]) - 16,
          "stock USB component payload exceeds buffer")
    check_ops(listing, "terminal request", (
        (0x457882, "mov", "r0, sp"), (0x2572C0, "str", "r0, [r1, #0]"),
        (0x2572C4, "str", "r0, [r1, #0]"), (0x2572C6, "nop", ""), (0x2572C8, "b", "0x3872c6")))
    check(listing.at(0x2572AC)[1].startswith("r1, [pc, #") and
          stock.thumb_literal(program, 0x2572AC) == 0x7C0151F0, "terminal store base differs")
    return {"coordinate_space": "program-relative", "direct_edges": edges,
            "enclosing_functions": {"profile_selection_and_calibration": 0x28CF6E,
                                    "signed_mirror_reader": 0x461474, "usbcharge_lookup": 0x28D9BC},
            "header": {"model": model.decode("ascii"), "model_literal_offset": model_offset,
                       "model_field": [12, 28], "version_bcd_le": version, "version_field": [28, 30],
                       "version_comparison_peer": "caller_request+24 (word)",
                       "version_comparison": "signed request_word >= zero_extended_header_halfword",
                       "format_word": format_word, "equal_header_ranges": [[0, 64], [0x2A0, 0x2E0]],
                       "control_field": [32, 36], "control_word_le": control, "low_nibble": control & 15},
            "caller_request_mode": {"relative_offset": 12, "observed_values": [2, 3],
                                    "device_channel_bindings": "UNKNOWN"},
            "stock_eep_act": {"work_buffer_copy_range": [0, page_size], "page_source_ownership": "UNKNOWN"},
            "usbcharge": {"component_payload_range": [16, 16 + payload_size], "service_observed": "STATIC_CALL",
                          "device_flash_completion": "NOT_RUN"},
            "terminal_request": {"absolute_address": 0x7C0151F0, "base_store_count": 2,
                                 "followed_by_local_self_loop": True, "physical_reboot": "NOT_RUN"}}


def activation(parts, cap, trust):
    program = parts["program"]
    listing = video.ThumbListing(program, 0x5349D0, 0x5349EE)
    check(direct_call(listing, 0x5349E0) == direct_call(listing, 0x4616E0)
          and direct_call(listing, 0x5349EA) == direct_call(listing, 0x4616FA),
          "card and package hash/verification services differ")
    for pc, reg, stack_offset in ((0x5349BC, "r1", 412), (0x5349DE, "r0", 412), (0x5349E4, "r2", 476)):
        check(listing.at(pc)[:2] == ("add", f"{reg}, sp, #{stack_offset}"), "card buffer argument differs")
    point_pos = stock.thumb_literal(program, 0x5349D0) - BASE
    check(0 <= point_pos <= len(program) - 64, "card public point out of bounds")
    point = program[point_pos:point_pos + 64]
    check(stock.point_on_p256(point, "little") and upd.sha256(point) not in
          {r["point_sha256_le_xy"] for r in trust["profiles"]}, "unexpected card public point")
    halfword = stock.thumb_literal(program, 0x5347FC) - BASE
    check(0 <= halfword <= len(program) - 2, "serial prefix source outside program")
    blocks = []
    for pc, reference_pc, length in ((0x5347E2, 0x534A3C, 16), (0x5347EE, 0x534A62, 32)):
        start = stock.thumb_literal(program, pc) - BASE
        check(0 <= start <= len(program) - length, "serial field source outside program")
        check(stock.thumb_literal(program, reference_pc) - BASE == start, "card record reference fields differ")
        blocks.append(b"MC892" in program[start:start + length])
    return {"card_files": cap["card_io"]["files"], "card_cipher": card_cipher(program, listing), "serial": {
                "wire_fields": [{"range": [0, 2], "role": "loaded_halfword_le"},
                                {"range": [2, 66], "role": "transform_output"}],
                "stock_prefix_source_u16_le": struct.unpack_from("<H", program, halfword)[0],
                "transform_input_bytes": 64, "transform_output_bytes": 64,
                "input_fields": [[0, 2, "initial_zero"], [2, 18, "copy_16"], [18, 50, "copy_32"],
                                 [50, 62, "six_halfwords_le"], [62, 64, "initial_zero"]],
                "literal_MC892_in_two_static_sources": blocks, "device_field_meanings": "UNKNOWN"},
            "active": {"requested_and_compared_count": 128, "hashed_range": [0, 64],
                       "signature_argument_range": [64, 128], "decryption_input_range": [0, 64], "hash": "SHA-256",
                       "decoded_record": decoded_record(listing),
                       "same_ecdsa_service_as_package": True, "public_point_distinct_from_updater": True,
                       "issued_file_verification": "NOT_RUN"},
            "templates_equal": cap["templates_equal"], "templates": cap["update_templates"],
            "live_marker_semantics": "UNKNOWN", "ab_switch_and_persistence": "UNKNOWN"}


def calibration(parts, cap):
    program = parts["program"]
    listing = video.ThumbListing(program, 0x28D2D2, 0x28D31A)
    sites = {"eep_ow_a": 0x28D2D2, "eep_ow_b": 0x28D2DE, "eep_adj": 0x28D2E8, "eep_fix": 0x28D2F2,
             "eep_act_a": 0x28D2FC, "eep_act_b": 0x28D306, "history": 0x28D310, "usbcharge": 0x28D9DC}
    names = {}
    for name, pc in sites.items():
        text = video.thumb_r1_text(program, pc, name.encode())
        check(direct_call(listing, pc + 4, "blx") == cap["card_io"]["partition_comparator_offset"],
              "partition comparison target differs")
        names[name] = {"adr_offset": pc, "text_offset": text, "size": len(parts[name]),
                       "sha256": upd.sha256(parts[name])}
    # Follow the shared name match to the page copy; only the byte count is reported.
    cond = listing.at(0x28D304)
    check(cond == listing.at(0x28D30E) and cond[:2] == ("cbz", "r0, 0x3bd360")
          and listing.at(0x28D360)[:2] == ("b", "0x3bd3a8")
          and direct_call(listing, 0x28D3AC) == 0x46DAF4, "A/B staging paths differ")
    check(listing.at(0x46DAF4)[:2] == ("cmp", "r1, #4")
          and listing.at(0x46DAF6)[:2] == ("bne", "0x59db00")
          and listing.at(0x46DAF8)[:2] == ("lsls", "r2, r1, #7")
          and listing.at(0x46DAFC)[:2] == ("b", "0x4cb4a4")
          and listing.at(0x39B4A4)[:2] == ("bx", "pc"), "A/B page-copy witness differs")
    check(listing.at(0x28D2F0)[:2] == ("cbz", "r0, 0x3bd350")
          and direct_call(listing, 0x28D358, "blx") == 0x39B4A8, "adjustment buffer copy differs")
    check(listing.at(0x28D2DC)[:2] == ("beq", "0x3bd344") and
          listing.at(0x28D2E6)[:2] == ("cbz", "r0, 0x3bd344"), "OW handlers differ")
    check(listing.at(0x28D2FA)[:2] == ("cbz", "r0, 0x3bd35e")
          and listing.at(0x28D35E)[:2] == ("b", "0x3bd362"), "fixed-data path differs")
    for pc, count, call in ((0x28D36A, 16, 0x28D374), (0x28D37A, 6, 0x28D386)):
        check(listing.at(pc)[:2] == ("movs", f"r2, #{count}") and direct_call(listing, call, "blx") == 0x39B4A8,
              "fixed-data copy differs")
    check(direct_call(listing, 0x28D9D6) == 0x461974, "usbcharge descriptor lookup differs")
    for pc in (0x2572AC, 0x2572CA, 0x2572DC, 0x2572F4):
        check(stock.thumb_literal(program, pc) == 0x7C0151F0, "register-block reference differs")
    check(listing.at(0x2572F6)[:2] == ("adds", "r1, r1, #4"), "register readback offset differs")
    usb = stock.usb_header(parts["usbcharge"])
    extent = stock.usb_payload_extent(parts["usbcharge"], usb["field_0x0c"])
    return {"compared_names": names, "ow_shared_handler": True, "ow_templates_equal": parts["eep_ow_a"] == parts["eep_ow_b"],
            "eep_adj_buffer_copy_bytes": 131072, "eep_fix_conditional_copy_lengths": [16, 6],
            "eep_act_shared_conditional_buffer_copy_bytes": 512,
            "usbcharge": {"directory_lookup_call_offset": 0x28D9D6, "payload_length": usb["field_0x0c"],
                          "extent": extent, "flash_time": "UNKNOWN"},
            "register_block": {"address": 0x7C0151F0, "literal_uses_checked": 4,
                               "readback_relative_range": [4, 20], "observed_reset": "NOT_RUN"},
            "device_phase_assignment_A_to_G": "UNKNOWN", "phase_C_device_retention": "UNKNOWN"}


def feature_evidence(parts, menu, cap):
    tables = video.parse_program(parts["program"])
    resources = video.postboot_resources(parts["postboot1"], parts["postboot3"])
    media = video.media_text_evidence(parts["postboot3"], tables)
    all_i = video.all_i_evidence(tables, resources, menu)
    by_id = {row["id"]: row for row in tables["formats"]}
    modes = []
    for qid in (0xCF, 0xD4, 0xD3, 0xD2, 0xD1, 0xD0, 0x8E, 0xC9, 0x92):
        fmt_id, = tables["dispatch"][qid]["format_ids"]
        fmt = by_id[fmt_id]
        profile = tables["encoder_profiles"][fmt["profile_indices"][0]]
        modes.append({"qid": qid, "format_id": fmt_id, "attribute_offset": fmt["offset"],
                      "coded_size_first_clock": [profile["coded_width"], profile["coded_height"]],
                      "sampling": fmt["sampling"], "bits": fmt["bits"]})
    return {"V-Log": media["metadata_texts"]["V-Log"], "view_assist_Vlog_709": resources["wide_label_offsets"]["Vlog_709"],
            "waveform": cap["video_io_diagnostics"]["waveform"], "HDMI_RAW": cap["video_io_diagnostics"]["raw_type"],
            "timecode": media["timecode"], "MOV_examples": modes,
            "400M_ALL_I": {"ui_qids": all_i["ui_qids"], "format_qids": all_i["direct_qids"],
                           "template_count": len(tables["templates"]), "template_hits": all_i["in_templates"],
                           "menu_quality_values_checked": len(menu["quality_values"]), "xml_hits": all_i["xml_values"],
                           "named_encoder_profiles": len(all_i["named_profiles"])},
            "device_feature_states": "NOT_RUN", "live_entitlement_bit_mapping": "OUT_OF_SCOPE"}


def osd_labels(data):
    result = {}
    for text in ("Firmware Version", "Firmware Update", "Export Serial Code", "Import Activation Code"):
        terminated = (text + "\0").encode("utf-16le")
        offsets = [m.start() for m in re.finditer(re.escape(terminated), data)
                   if m.start() % 2 == 0 and (m.start() == 0 or data[m.start() - 2:m.start()] == b"\0\0")]
        check(offsets, "expected complete stock OSD label")
        result[text] = offsets
    return result


def analyze(path=None):
    path = stock.default_firmware() if path is None else Path(path)
    with ZipFile(path) as archive:
        members = archive.infolist()
        check(len(members) == 1 and members[0].filename == "S1___V24.bin" and
              members[0].file_size == stock.MEMBER_SIZE, "expected original S1___V24.zip member")
    image, crc = upd.load(path)
    with image:
        fingerprint = upd.sha256(image)
        check(fingerprint == stock.MEMBER_SHA, "stock member SHA-256 mismatch")
        header = stock.header_report(image)
        directory = stock.descriptor_table(image)
        try:
            secret = upd.read_key(stock.DEFAULT_KEY_FILE)
        except (OSError, ValueError):
            raise upd.ContainerError("container key is unavailable or malformed") from None
        parts, parameters, component_hashes = {}, [], {}
        keep = set(video.SEGMENTS) | set(stock.CALIBRATION) | {"usbcharge", "osdover"}
        encrypted = 0
        with upd.decoder(secret) as decode:
            for name, off, size, _, flag, digest, iv in directory:
                with image[off:off + size] as payload:
                    plain = decode(iv, payload) if flag == 3 else bytes(payload)
                actual = hashlib.sha256(plain).digest()
                check(actual == digest, f"{name}: plaintext digest mismatch")
                component_hashes[name] = actual.hex()
                encrypted += flag == 3
                parameters.extend(parameter_hits(name, plain))
                if name in keep:
                    parts[name] = plain
        del secret
        program = parts["program"]
        trust = signature_report(image, program)
        flow = normal_update_flow(image, parts)
    xml = video.read_with_tool(parts["rootfs1"], ["7z", "x", "-so", "-bd", "-tSquashFS", "{image}", video.MENU_PATH])
    cap = video.capability_evidence(parts, xml)
    return {"model": "MC892", "firmware": "2.40", "source": {"member": members[0].filename,
                "size": stock.MEMBER_SIZE, "sha256": fingerprint, "outer_crc32": f"{crc:08x}",
                "header_word_0x20_le": header["header_word_0x20_le"], "component_sha256": component_hashes,
                "sha256_verified": len(component_hashes), "encrypted": encrypted},
            "address_spaces": {"container_ranges": "UPD member file offsets, half-open",
                               "program_offsets": "decrypted component offsets", "program_link_base": BASE},
            "signature": trust, "public_curve_constants": parameters, "public_primitive_reads": primitive_reads(program),
            "normal_update_flow": flow,
            "instruction_anchors": anchors(program), "calibration_and_update": calibration(parts, cap),
            "osdover_menu_label_offsets": osd_labels(parts["osdover"]),
            "activation": activation(parts, cap, trust), "features": feature_evidence(parts, video.menu_data(xml), cap),
            "coverage": {"complete_update_engine": "UNKNOWN", "menu_to_channel_3_or_4": "UNKNOWN",
                         "device_update_or_activation": "NOT_RUN",
                         "bypass_branches_erase_controls_and_live_license_bits": "OUT_OF_SCOPE",
                         "key_forgery": "OUT_OF_SCOPE"}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", nargs="?", type=Path, help="original S1___V24.zip")
    args = parser.parse_args(argv)
    try:
        report = analyze(args.firmware)
    except (ValueError, OSError, BadZipFile, EOFError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"status": "ERROR", "message": str(error)}), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
