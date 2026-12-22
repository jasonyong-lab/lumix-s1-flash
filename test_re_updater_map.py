"""Synthetic parser checks and a conditional stock DC-S1 integration suite."""

import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import unittest
from unittest import mock

import s1_updater_map as m


class Synthetic(unittest.TestCase):
    def test_default_path_precedence(self):
        first, fallback = mock.Mock(), mock.Mock()
        with mock.patch.object(m, "FIRMWARE_PATHS", (first, fallback)):
            first.is_file.return_value = fallback.is_file.return_value = True
            self.assertIs(m.default_firmware(), first)
            fallback.is_file.assert_not_called()
            first.is_file.return_value = False
            self.assertIs(m.default_firmware(), fallback)
            fallback.is_file.return_value = False
            with self.assertRaisesRegex(m.ContainerError, "both default"):
                m.default_firmware()

    def test_duplicate_header_flags_and_field_are_independent(self):
        raw = bytearray(m.TABLE)
        raw[:4] = b"UPD\0"
        raw[12:17] = b"MC892"
        struct.pack_into("<H", raw, 0x1C, 0x0240)
        raw[0x200:0x20A] = b"panasonic\0"
        with self.assertRaisesRegex(m.ContainerError, "duplicate"):
            m.header_report(raw)
        raw[0x2A0:0x2E0] = raw[:64]
        with self.assertRaisesRegex(m.ContainerError, "header word"):
            m.header_report(raw)
        struct.pack_into("<I", raw, 0x20, 0x10004)
        raw[0x2A0:0x2E0] = raw[:64]
        with self.assertRaisesRegex(m.ContainerError, "64-byte field"):
            m.header_report(raw)
        with self.assertRaisesRegex(m.ContainerError, "truncated"):
            m.header_report(raw[:0x260])

    def test_table_count_size_and_fingerprint(self):
        raw = bytearray(0x1600)
        struct.pack_into("<3I", raw, 0x2E0, 0x1400, 0, 52)
        with self.assertRaisesRegex(m.ContainerError, "bounds"):
            m.descriptor_table(raw)
        struct.pack_into("<I", raw, 0x2E8, 53)
        with self.assertRaisesRegex(m.ContainerError, "descriptor table"):
            m.descriptor_table(raw)
        with self.assertRaisesRegex(m.ContainerError, "truncated"):
            m.descriptor_table(b"")

    def test_p256_point_interpretation(self):
        # Public base point of P-256, independent of any firmware.
        x = bytes.fromhex("6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296")
        y = bytes.fromhex("4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5")
        self.assertTrue(m.point_on_p256(x + y, "big"))
        self.assertTrue(m.point_on_p256(x[::-1] + y[::-1], "little"))
        self.assertFalse(m.point_on_p256(bytes(64), "big"))
        with self.assertRaises(m.ContainerError):
            m.point_on_p256(bytes(63), "big")

    def test_known_digest_encodings(self):
        msg = b"offline synthetic message"
        digest = hashlib.sha256(msg).digest()
        for field, label in ((hashlib.sha512(msg).digest(), "sha512"),
                             (digest + bytes(32), "sha256_first_half"),
                             (bytes(32) + digest, "sha256_second_half")):
            with self.subTest(label=label):
                self.assertEqual([k for k, v in m.digest_comparison(field, msg).items() if v], [label])

    def test_a32_pc_bias_opcode_and_bounds(self):
        # LDR pc,[pc,#4] reads the literal 12 bytes after the instruction.
        data = struct.pack("<4I", 0xE59FF004, 0, 1, 0x1234)
        self.assertEqual(m.arm_pc_literal(data, 0), 0x1234)
        for raw, offset in ((data[:12], 0), (data, 1), (data, -4), (bytes(16), 0)):
            with self.subTest(length=len(raw), offset=offset), self.assertRaises(m.ContainerError):
                m.arm_pc_literal(raw, offset)

    def test_l1_immediate_rotation_movw_and_literal(self):
        data = struct.pack("<6I", 0xE3A03007, 0xE3A03601, 0xE30A3BCD, 0xE59F3000, 0, 77)
        self.assertEqual([m.init_operand(data, i, 3) for i in (0, 4, 8, 12)], [7, 1 << 20, 0xABCD, 77])
        with self.assertRaisesRegex(m.ContainerError, "register"):
            m.init_operand(data, 0, 4)
        with self.assertRaisesRegex(m.ContainerError, "opcode"):
            m.init_operand(bytes(4), 0, 0)
        with self.assertRaises(m.ContainerError):
            m.boot_l1(bytes(128))

    def test_entire_public_table_required(self):
        table = b"abcd1234"
        data = b"abcd0000" + table + table + b"abcd"
        self.assertEqual(m.table_matches(data, b"abcd".hex(), len(table), m.sha256(table)), 2)

    def test_cp15_alignment_modes_and_long_registers(self):
        # Independent encodings from GNU as for ARMv7-A.
        for encoded, key in (("102f0cee", "A32.ordinary.VBAR.write"), ("0cee102f", "T32.ordinary.VBAR.write"),
                             ("b03f10ee", "A32.ordinary.MPIDR.read"), ("10eeb03f", "T32.ordinary.MPIDR.read"),
                             ("020f41ec", "A32.ordinary.TTBR0_64.write"), ("41ec020f", "T32.ordinary.TTBR0_64.write"),
                             ("124f56ec", "A32.ordinary.TTBR1_64.read"), ("56ec124f", "T32.ordinary.TTBR1_64.read"),
                             ("0cfe102f", "T32.extended.VBAR.write")):
            op = bytes.fromhex(encoded)
            with self.subTest(key=key):
                self.assertEqual(m.scan_cp15(op), {key: 1})
                self.assertEqual(m.scan_cp15(b"\0" + op), {})
                self.assertEqual(m.scan_cp15(op[:-1]), {})
        self.assertEqual(m.scan_cp15(b"\0\0" + bytes.fromhex("0cee102f")), {"T32.ordinary.VBAR.write": 1})
        self.assertEqual(m.scan_cp15(b"\0\0" + bytes.fromhex("102f0cee")), {})

    def test_thumb_literal_pc_alignment(self):
        # LDR r3,[pc,#4] at +2 reads the word at (6 & ~3) + 4.
        data = bytes.fromhex("0000014b0000000078563412")
        self.assertEqual(m.thumb_literal(data, 2), 0x12345678)
        for raw, pos in ((data[:-1], 2), (data, 1), (data, -2), (data, 0)):
            with self.subTest(pos=pos), self.assertRaises(m.ContainerError):
                m.thumb_literal(raw, pos)

    def test_load_window_lookup_and_fallback(self):
        rows = [(0, 0, 10, 20), (40, 0, 0xDEAD, 0x100), (40, 0, 0x100, 0xDEAD),
                (0x10, 0, 0x100, 0x200), (0x10, 0, 0x100, 0x300)]
        self.assertEqual([m.load_destination(v, rows) for v in (0xFF, 0x100, 0x10F, 0x110, 0xDEAD)],
                         [0xFF, 0x200, 0x20F, 0x110, 0xDEAD])

    def test_overlay_binding_rejects_reversed_or_duplicate_scatter_rows(self):
        entry = {"link_span_start": 0x1000, "words": [0x204, 0x20C, 0x200, 0x204, 0x1020, 0x1024]}
        desc = (0, 0x1000, 0x1000, 80)
        row = {"operation": "copy", "r0": 0x1020, "destination": 0x200, "size": 4}
        arch = {"window_rows": [(32, 0, 0x200, 0x300)], "scatter": [row]}
        plan = m.verify_postboot_binding(entry, 80, desc, arch)
        self.assertEqual((plan["copy_source"], plan["copy_destination"], plan["zero_destination"]),
                         ([0x1020, 0x1024], [0x300, 0x304], [0x304, 0x30C]))
        for bad in ([dict(row, r0=0x200, destination=0x1020)], [row, row], []):
            with self.assertRaisesRegex(m.ContainerError, "scatter"):
                m.verify_postboot_binding(entry, 80, desc, dict(arch, scatter=bad))
        with self.assertRaisesRegex(m.ContainerError, "descriptor"):
            m.verify_postboot_binding(entry, 81, desc, arch)

    def test_usb_extent_uses_data_after_the_header(self):
        data = bytes(0x50) + b"\xff" * 3
        self.assertTrue(m.usb_payload_extent(data, 0x40)["padding_matches"])
        for bad, size in ((data, 0x3F), (data, 0x41), (data[:-1] + bytes(1), 0x40), (data, 100)):
            with self.subTest(size=size), self.assertRaises(m.ContainerError):
                m.usb_payload_extent(bad, size)

    def test_usb_reset_link_needs_two_independent_exception_vectors(self):
        base = 0x08001000
        payload = bytearray(0xC0)
        struct.pack_into("<3I", payload, 4, base + 0x41, base + 0x81, base + 0x83)
        payload[0x40:0x48] = bytes.fromhex("0148804701480047")
        struct.pack_into("<2I", payload, 0x48, base + 0x61, base + 0x71)
        payload[0x80:0x84] = bytes.fromhex("fee7fee7")
        header = bytes(16)
        self.assertEqual(m.usb_link_evidence(header + payload, len(payload))["payload_link_base"], base)
        for i in (4, 0x42, 0x48, 0x80, 0x82):
            bad = payload.copy()
            bad[i] ^= 1
            with self.subTest(offset=i), self.assertRaises(m.ContainerError):
                m.usb_link_evidence(header + bad, len(payload))

    def test_load_header_nonempty_and_empty_spans(self):
        base = 0x1000
        data = m.LOAD.pack(b"LOAD", 0x2040, 0x2050, 0x2000, 0x2040, base + 28, base + 28 + 64) + bytes(64)
        self.assertEqual(m.load_header(data, base)["paired_span_bytes"], 64)
        empty = m.LOAD.pack(b"LOAD", 1, 1, 1, 1, base + 28, base + 28)
        self.assertEqual(m.load_header(empty, base)["paired_span_bytes"], 0)
        for bad in (b"NOPE" + data[4:], data[:24], data[:-1],
                    m.LOAD.pack(b"LOAD", 1, 0, 1, 1, base + 28, base + 28),
                    m.LOAD.pack(b"LOAD", 1, 1, 1, 1, base, base),
                    m.LOAD.pack(b"LOAD", 1, 1, 1, 1, base + 28, base + 29) + bytes(1)):
            with self.subTest(length=len(bad)), self.assertRaises(m.ContainerError):
                m.load_header(bad, base)

    def test_usb_header_and_vector_classes(self):
        data = bytearray(0x50)
        data[:10] = b"USBCHARGE\0"
        struct.pack_into("<HII", data, 0x0A, 0x200, 0x10D77, 0x20000100)
        for i in (1, 2, 3, 11, 14, 15):
            struct.pack_into("<I", data, 0x10 + 4 * i, 0x08001001)
        self.assertEqual(m.usb_header(data)["thumb_handler_count"], 6)
        for offset in (0, 0x0A, 0x0C, 0x10, 0x14, 0x20):
            bad = data.copy()
            bad[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises(m.ContainerError):
                m.usb_header(bad)
        with self.assertRaises(m.ContainerError):
            m.usb_header(data[:-1])

    def test_explicit_missing_zip_does_not_fall_back(self):
        with mock.patch.object(m, "default_firmware", side_effect=AssertionError("unexpected fallback")):
            with self.assertRaises(FileNotFoundError):
                m.analyze(m.ROOT / "missing-fixture-directory" / "absent.zip")


REAL_AVAILABLE = any(p.is_file() for p in m.FIRMWARE_PATHS) and m.DEFAULT_KEY_FILE.is_file()


@unittest.skipUnless(REAL_AVAILABLE, "stock DC-S1 archive and external key file required")
class RealMC892(unittest.TestCase):
    def test_static_application_architecture_from_real_segments(self):
        r = m.analyze()
        arch = r["program"]["architecture"]
        self.assertEqual(arch["status"], "DISASM_VERIFIED")
        self.assertEqual(len(arch["regions"]), 15)
        self.assertEqual(set(arch["arithmetic_table_reads"]), set(m.PUBLIC_TABLES))
        self.assertEqual([row["operation"] for row in arch["scatter"]], ["copy"] * 4 + ["zero"] * 2)
        self.assertEqual(r["boot"]["loader3"]["irq_vector_slot_target"], 0x130000)
        self.assertEqual(r["boot"]["loader3"]["cp15_encoding_counts"]["A32.ordinary.TTBR0.write"], 1)
        self.assertEqual(arch["cp15_encoding_counts"], {
            "A32.ordinary.MPIDR.read": 19, "T32.ordinary.MPIDR.read": 11,
            "A32.ordinary.TTBR0_64.write": 1, "A32.ordinary.TTBR1_64.read": 1,
            "A32.ordinary.TTBR1_64.write": 1, "T32.extended.TTBR0.write": 2,
            "T32.extended.TTBR0_64.read": 1, "T32.extended.TTBR0_64.write": 1,
        })
        plans = [r["postboot"][name]["load_plan"] for name in m.POSTBOOT]
        self.assertEqual([p["matched_startup_copy_rows"] for p in plans], [1, 0, 1, 0, 1])
        self.assertEqual(plans[0]["copy_source"], [0x12919E4, 0x1317B70])
        self.assertEqual(plans[0]["copy_destination"], [0x04790000, 0x0481618C])
        self.assertEqual(plans[0]["zero_destination"], [0x0481618C, 0x0499658C])
        self.assertEqual(r["usbcharge"]["payload_bytes_after_header"], 68983)
        self.assertTrue(r["usbcharge"]["padding_matches"])
        self.assertEqual(r["usbcharge"]["link_evidence"]["payload_link_base"], 0x08000C00)
        self.assertEqual(r["usbcharge"]["link_evidence"]["verified_exception_self_loops"], 2)
        self.assertEqual(r["program"]["ecdsa_p256_nul_count"], 1)
        self.assertFalse(r["header"]["field_0x220"]["has_der_sequence_tag"])
        self.assertEqual(r["header"]["field_0x220"]["zero_padding_ranges"], [[0x20A, 0x220], [0x260, 0x2A0]])
        self.assertEqual(set(r["program"]["der_oid_occurrences"].values()), {0})

    def test_real_cli_all_components_and_boot_evidence(self):
        cmd = [sys.executable, "-B", str(Path(m.__file__)), "--key-file", str(m.DEFAULT_KEY_FILE)]
        proc = subprocess.run(cmd, capture_output=True, timeout=60)
        # A failed privacy assertion must never display its input.
        key = m.read_key(m.DEFAULT_KEY_FILE)
        output = proc.stdout + proc.stderr
        if key in output or key.hex().encode() in output.lower():
            self.fail("private material in CLI output")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(len(proc.stderr), 0)
        r = json.loads(proc.stdout)
        self.assertEqual((r["status"], r["outer_crc32"]), ("STOCK_BYTES_VERIFIED", "48830b6a"))
        self.assertEqual((r["member_sha256"], r["descriptor_sha256"]), (m.MEMBER_SHA, m.TABLE_SHA))
        self.assertEqual((r["verified_count"], r["encrypted_count"], r["plain_count"]), (53, 46, 7))
        self.assertEqual(len(set(r["verified_components"])), 53)
        self.assertEqual(r["header"]["header_word_0x20_le"], 0x00010004)
        field = r["header"]["field_0x220"]
        self.assertEqual((field["size"], field["sha256"], field["role"]), (64, m.FIELD_SHA, "UNKNOWN"))
        self.assertEqual(field["p256_affine_xy"], {"big": False, "little": False})
        self.assertEqual(len(field["digest_tests"]), 5)
        self.assertFalse(any(any(v.values()) for v in field["digest_tests"].values()))
        boot = r["boot"]
        self.assertTrue(boot["loader1"]["arm_to_thumb_call"])
        self.assertEqual(boot["loader3"]["program_handoff"], 0x130004)
        self.assertEqual([row["identity_sections"] for row in boot["loader3"]["l1"]["tables"]], [4096] * 4)
        program = r["program"]
        self.assertEqual((program["member_offset"], program["descriptor_p14"], program["link_base"]),
                         (0x17E00, 0x80000, 0x130000))
        self.assertEqual(list(program["public_tables"].values()), [1] * 4)
        self.assertEqual((program["ecdsa_substring_count"], program["uppercase_upd_nul_count"]), (1, 0))
        self.assertEqual([r["postboot"][s]["paired_span_bytes"] for s in m.POSTBOOT],
                         [0x8618C, 0, 0x321680, 0, 0xB70C])
        self.assertEqual((r["usbcharge"]["vector_offset"], r["usbcharge"]["thumb_handler_count"]), (16, 6))
        self.assertEqual(r["last_16_bytes_all_ff"], {"program": True, "postboot3": True})
        templates = r["calibration_templates"]
        self.assertEqual(set(templates), set(m.CALIBRATION))
        self.assertEqual(templates["history"]["content"], "all_zero")
        for prefix in ("eep_ow", "eep_act"):
            self.assertEqual(templates[prefix + "_a"]["sha256"], templates[prefix + "_b"]["sha256"])
        self.assertEqual((r["vendor_signature"], r["runtime_app_mmu"], r["on_device_update"]),
                         ("UNKNOWN", "UNKNOWN", "NOT_RUN"))

    def test_explicit_unreadable_key_has_json_error(self):
        # A regular file as the parent guarantees ENOTDIR without a fixture on disk.
        missing = Path(m.__file__) / "absent.key"
        proc = subprocess.run([sys.executable, "-B", str(Path(m.__file__)), str(m.default_firmware()),
                               "--key-file", str(missing)], capture_output=True, timeout=60)
        self.assertEqual((proc.returncode, len(proc.stdout)), (1, 0))
        self.assertEqual(json.loads(proc.stderr), {"status": "ERROR", "error": "key file missing, unreadable or malformed"})

    def test_wrong_key_fails_plaintext_integrity(self):
        with mock.patch.object(m, "read_key", return_value=bytes(16)):
            with self.assertRaisesRegex(m.ContainerError, "plaintext SHA-256 mismatch"):
                m.analyze(m.default_firmware())

    def test_member_pin_covers_reserved_header_bytes(self):
        path = m.default_firmware()
        image, crc = m.load(path)
        with image:
            image[0x100] ^= 1  # Memory-only reserved byte outside the payload and duplicated prefix.
            with mock.patch.object(m, "load", return_value=(image, crc)), mock.patch.object(m, "read_key") as read:
                with self.assertRaisesRegex(m.ContainerError, "stock member SHA-256 mismatch"):
                    m.analyze(path)
                read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
