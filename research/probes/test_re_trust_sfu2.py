"""Unit fixtures and a full CLI run against the stock MC892 archive."""

import base64
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import inspect_container as upd
import s1_trust_sfu2_probe as probe
import s1_updater_map as stock


# Public verification values from RFC 6979 A.2.5, P-256/SHA-256, "sample".
POINT = bytes.fromhex("60FED4BA255A9D31C961EB74C6356D68C049B8923B61FA6CE669622E60F29FB6"
                      "7903FE1008B8BC99A41AE9E95628BC64F2F1B20C2D7E9F5177A3C294D4462299")
SIGNATURE = bytes.fromhex("EFD48B2AACB6A8FD1140DD9CD45E81D69D2C877B56AAF991C34D0EA84EAF3716"
                          "F7CB1C942D657C41D436C7A1B6E29F65F3E900DBB9AFF4064DC4AB2F843ACDA8")
DIGEST = hashlib.sha256(b"sample").digest()


def profile_fixture():
    data = bytearray(0x300)
    data[0x10:0x10 + len(probe.TAG)] = probe.TAG
    data[0x20:0x2A] = b"panasonic\0"
    generator = b"".join(probe.P256[k].to_bytes(32, "big") for k in ("Gx", "Gy"))
    for slot, pos, point in ((0x140, 0x80, POINT), (0x1C0, 0x200, generator)):
        struct.pack_into("<5I", data, slot - 8, probe.BASE + 0x20, 0, probe.BASE + 0x10, 64, probe.BASE + pos)
        data[pos:pos + 64] = probe.swap_pair(point)
    return data


class Synthetic(unittest.TestCase):
    def test_public_known_answer_and_different_digest(self):
        self.assertTrue(probe.verify_digest(POINT, SIGNATURE, DIGEST))
        self.assertFalse(probe.verify_digest(POINT, SIGNATURE, DIGEST[::-1]))
        self.assertFalse(probe.verify_digest(POINT, probe.swap_pair(SIGNATURE), DIGEST))
        self.assertTrue(stock.point_on_p256(POINT, "big"))
        self.assertFalse(stock.point_on_p256(SIGNATURE, "big"))

    def test_pair_reverses_each_integer_without_swapping(self):
        field = bytes(range(64))
        self.assertEqual(probe.swap_pair(field), bytes(range(31, -1, -1)) + bytes(range(63, 31, -1)))
        self.assertEqual(probe.swap_pair(probe.swap_pair(field)), field)
        with self.assertRaises(upd.ContainerError):
            probe.swap_pair(field[1:])

    def test_public_input_boundaries(self):
        for size in (0, 31, 33):
            with self.subTest(size=size), self.assertRaises(upd.ContainerError):
                probe.verify_digest(POINT, SIGNATURE, bytes(size))
        for value in (0, probe.P256["n"], 2**256 - 1):
            bad = value.to_bytes(32, "big")
            for sig in (bad + SIGNATURE[32:], SIGNATURE[:32] + bad):
                self.assertFalse(probe.verify_digest(POINT, sig, DIGEST))
        with self.assertRaises(upd.ContainerError):
            probe.verify_digest(bytes(64), SIGNATURE, DIGEST)

    def test_provider_error_is_distinct_from_signature_mismatch(self):
        failure = subprocess.CompletedProcess([], 1, b"", b"provider unavailable")
        with patch.object(probe.subprocess, "run", return_value=failure):
            with self.assertRaisesRegex(upd.ContainerError, "OpenSSL"):
                probe.verify_digest(POINT, SIGNATURE, DIGEST)

    def test_signed_directory_excludes_alignment_and_honors_count(self):
        image = bytearray(0x600)
        struct.pack_into("<III", image, 0x2E0, 0x300, 0, 2)
        self.assertEqual(probe.signed_range(image), (0x2A0, 0x2EC + 2 * 92))
        for first, count in ((0x300, 0), (0xED, 3), (0x800, 1), (0x300, 0xFFFFFFFF)):
            struct.pack_into("<III", image, 0x2E0, first, 0, count)
            with self.subTest(first=first, count=count), self.assertRaises(upd.ContainerError):
                probe.signed_range(image)
        with self.assertRaises(upd.ContainerError):
            probe.signed_range(image[:0x2EB])

    def test_profile_pointers_and_invalid_records(self):
        label, records = probe.profiles(profile_fixture())
        self.assertEqual(label, 0x10)
        self.assertEqual([r["point_offset"] for r in records], [0x80, 0x200])
        for offset, value in ((0x144, 65), (0x148, probe.BASE - 1), (0x148, probe.BASE + 0x2E0),
                              (0x138, probe.BASE + 0x40)):
            with self.subTest(offset=offset, value=value):
                data = profile_fixture()
                struct.pack_into("<I", data, offset, value)
                with self.assertRaises(upd.ContainerError):
                    probe.profiles(data)
        for offset in (0x0F, 0x80):
            data = profile_fixture()
            data[offset] ^= 1
            with self.assertRaises(upd.ContainerError):
                probe.profiles(data)

    def test_constants_require_all_32_bytes(self):
        gx = probe.P256["Gx"].to_bytes(32, "big")
        data = gx[:20] + b"!" + gx + b"!" + gx[::-1]
        self.assertEqual(probe.parameter_hits("fixture", data),
                         [{"segment": "fixture", "offset": 21, "parameter": "Gx", "byteorder": "big"},
                          {"segment": "fixture", "offset": 54, "parameter": "Gx", "byteorder": "little"}])

    def test_instruction_witness_reads_actual_input(self):
        with patch.dict(probe.WITNESSES, {"fixture": (2, "0120")}, clear=True):
            witness = probe.anchors(b"\0\0\x01\x20")["fixture"]
            self.assertEqual(witness["instructions"], [{"va": probe.BASE + 2, "asm": "movs r0, #1"}])
            with self.assertRaisesRegex(upd.ContainerError, "instruction bytes differ"):
                probe.anchors(b"\0\0\x02\x20")

    def test_wrong_archive_fails_before_secret_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fixture.zip"
            with ZipFile(path, "w") as archive:
                archive.writestr("unrelated.txt", "test fixture")
            with patch.object(upd, "read_key") as read_key:
                with self.assertRaisesRegex(upd.ContainerError, "expected original"):
                    probe.analyze(path)
                read_key.assert_not_called()

    def test_frame_span_tracks_access_width_and_rejects_overrun(self):
        self.assertEqual(probe.local_span(540, 64, 592, 4), [52, 56])
        self.assertEqual(probe.local_span(540, 64, 592, 2), [52, 54])
        self.assertEqual(probe.local_span(540, 64, 600, 4), [60, 64])
        for address, width in ((539, 1), (604, 1), (602, 4), (540, 0)):
            with self.subTest(address=address, width=width), self.assertRaises(upd.ContainerError):
                probe.local_span(540, 64, address, width)

    def test_direct_call_and_tail_transfer_are_distinct(self):
        # T32 BL to offset 4 followed by a 16-bit B to that same offset.
        listing = probe.video.ThumbListing(bytes.fromhex("00f000f8fee7"), 0, 6)
        self.assertEqual(probe.direct_call(listing, 0), 4)
        self.assertEqual(probe.direct_call(listing, 4, "b"), 4)
        with self.assertRaises(upd.ContainerError):
            probe.direct_call(listing, 4, "bl")


REAL_AVAILABLE = any(path.is_file() for path in stock.FIRMWARE_PATHS) and stock.DEFAULT_KEY_FILE.is_file()


@unittest.skipUnless(REAL_AVAILABLE, "original MC892 archive and external container key required")
class RealMC892(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        proc = subprocess.run([sys.executable, "-B", str(Path(probe.__file__).resolve())],
                              capture_output=True, text=True, timeout=120)
        if proc.returncode or proc.stderr:
            raise AssertionError(f"stock CLI status {proc.returncode}, stderr length {len(proc.stderr)}")
        cls.cli_output = proc.stdout.encode("utf-8")
        cls.report = json.loads(proc.stdout)

    def test_member_identity_and_transitive_component_hashes(self):
        source = self.report["source"]
        self.assertEqual((source["member"], source["size"], source["sha256"]),
                         ("S1___V24.bin", 90_226_176, stock.MEMBER_SHA))
        self.assertEqual((source["outer_crc32"], source["header_word_0x20_le"]), ("48830b6a", 0x00010004))
        self.assertEqual((len(source["component_sha256"]), source["sha256_verified"], source["encrypted"]), (53, 53, 46))
        self.assertEqual(source["component_sha256"]["storage"], hashlib.sha256(b"").hexdigest())

    def test_signature_encoding_range_profile_and_negative_controls(self):
        sig = self.report["signature"]
        self.assertEqual(sig["status"], "STOCK_SIGNATURE_VERIFIED")
        self.assertEqual((sig["field_range"], sig["field_sha256"]), ([0x220, 0x260], stock.FIELD_SHA))
        self.assertEqual((sig["message_range"], sig["message_size"]), ([0x2A0, 0x15F8], 4952))
        self.assertEqual(sig["message_sha256"], "fd02bddf733a39a174c403bc15d63acfd2e443cfc47df845b27ddf3638f11592")
        self.assertEqual(sig["digest_to_scalar"], "little_endian")
        self.assertEqual(sig["affine_xy"], {"big": False, "little": False})
        self.assertEqual(sig["algorithm_label_program_offset"], 0xC73884)
        self.assertEqual([(r["profile_offset"], r["point_offset"], r["verified"], r["selected_at_update_call"])
                          for r in sig["profiles"]],
                         [(0xB4E4FC, 0xB4E4BA, True, True), (0xB4E598, 0xB4E558, False, False)])
        self.assertEqual(len(sig["negative_controls"]), 5)
        self.assertFalse(any(sig["negative_controls"].values()))
        self.assertEqual(sig["installed_boot_trust_anchor"], "UNKNOWN")

    def test_public_parameters_and_instructions(self):
        params = {(row["segment"], row["parameter"], row["byteorder"]): row["offset"]
                  for row in self.report["public_curve_constants"]}
        self.assertEqual(params[("program", "p", "little")], 0xB08340)
        self.assertEqual(params[("program", "n", "little")], 0xB08400)
        self.assertEqual(params[("rootfs2", "b", "big")], 0x411248)
        self.assertEqual(set(self.report["public_primitive_reads"]), set(stock.PUBLIC_TABLES))
        anchors = self.report["instruction_anchors"]
        self.assertEqual(set(anchors), set(probe.WITNESSES))
        self.assertIn("movs r1, #76", [i["asm"] for i in anchors["signed_length_and_sha256"]["instructions"]])
        self.assertEqual(anchors["signed_header"]["offset"], 0x4616A2)

    def test_card_envelopes_distinct_public_point_and_templates(self):
        act = self.report["activation"]
        self.assertEqual([(f["requested_bytes"], f["direction"]) for f in
                          (act["card_files"]["SERIAL.LST"], act["card_files"]["ACTIVE.LST"])],
                         [(66, "write_to_card"), (128, "read_from_card")])
        serial, active = act["serial"], act["active"]
        self.assertEqual(serial["stock_prefix_source_u16_le"], 0x0143)
        self.assertEqual([f["range"] for f in serial["wire_fields"]], [[0, 2], [2, 66]])
        self.assertEqual([f[:2] for f in serial["input_fields"]], [[0, 2], [2, 18], [18, 50], [50, 62], [62, 64]])
        self.assertEqual(serial["literal_MC892_in_two_static_sources"], [False, False])
        self.assertEqual(act["card_cipher"]["algorithm"], "AES-128-ECB")
        self.assertEqual((active["hashed_range"], active["decryption_input_range"], active["signature_argument_range"]),
                         ([0, 64], [0, 64], [64, 128]))
        self.assertTrue(active["same_ecdsa_service_as_package"] and active["public_point_distinct_from_updater"])
        self.assertEqual(active["issued_file_verification"], "NOT_RUN")
        self.assertTrue(act["templates_equal"])
        for template in act["templates"].values():
            self.assertEqual((template["size"], template["halfword_le_at_0x1fe"]), (2048, 0x1234))
            self.assertTrue(template["first_510_all_zero"] and template["remainder_all_ff"])

    def test_calibration_transfer_scope_and_usb_extent(self):
        stage = self.report["calibration_and_update"]
        self.assertEqual(self.report["osdover_menu_label_offsets"],
                         {"Firmware Version": [0x516F92], "Firmware Update": [0x5162B8, 0x540FBC],
                          "Export Serial Code": [0x53015C], "Import Activation Code": [0x530182]})
        self.assertEqual(set(stage["compared_names"]), set(stock.CALIBRATION) | {"usbcharge"})
        self.assertEqual(stage["compared_names"]["eep_ow_a"]["text_offset"], 0x28D64C)
        self.assertEqual((stage["eep_adj_buffer_copy_bytes"], stage["eep_act_shared_conditional_buffer_copy_bytes"]),
                         (131072, 512))
        self.assertEqual(stage["usbcharge"]["payload_length"], 68983)
        self.assertTrue(stage["usbcharge"]["extent"]["padding_matches"])
        self.assertEqual(stage["register_block"]["literal_uses_checked"], 4)
        self.assertEqual(stage["register_block"]["readback_relative_range"], [4, 20])
        self.assertEqual(stage["eep_fix_conditional_copy_lengths"], [16, 6])
        self.assertEqual(stage["phase_C_device_retention"], "UNKNOWN")

    def test_material_loading_and_decrypted_record(self):
        act = self.report["activation"]
        material = act["card_cipher"]["material_loading"]
        # Pin the entire interface record. Never include an unexpected value in a failure message.
        expected = {"common_setup": [0x4CC8E2, 0x4CC8C8, 0x4CC8A8], "context_material_range": [368, 384],
                    "size_bits_offset": 16, "copy_bytes": 16, "expanded_context_offset": 20,
                    "ready_byte_offset": 404, "mode_word_offset": 400,
                    "forward_setup": [0x4CC900, 0x52ABC2], "inverse_setup": [0x4CC93C, 0x52AB62],
                    "source_material_equality": "UNKNOWN", "material_source": "PC-relative pointer argument in r1"}
        if material != expected:
            self.fail("unexpected data in cipher material interface record")
        record = act["active"]["decoded_record"]
        self.assertEqual([(f["read"], f["used"]) for f in record["fields"]],
                         [([0, 4], [0, 2]), ([2, 18], [2, 18]), ([18, 50], [18, 50]),
                          ([50, 52], [50, 52]), ([52, 56], [52, 54]), ([60, 64], [60, 64])])
        self.assertEqual([f["reference"] for f in record["fields"] if "reference" in f],
                         ["corresponding_serial_input_source"] * 2)
        self.assertEqual(record["parser_result"], {"destination": "immediate_caller_stack", "relative_write": [0, 4],
                                                   "direct_store_sites": 2})
        self.assertEqual(record["persistent_eep_commit"], "UNKNOWN")

    def test_controller_header_and_v2_tail_dispatch(self):
        flow = self.report["normal_update_flow"]
        header = flow["header"]
        self.assertEqual((header["model"], header["model_literal_offset"], header["model_field"]),
                         ("MC892", 0x460FE0, [12, 28]))
        self.assertEqual((header["version_bcd_le"], header["version_field"], header["format_word"]),
                         (0x0240, [28, 30], 0x200))
        self.assertEqual(header["version_comparison"], "signed request_word >= zero_extended_header_halfword")
        self.assertEqual(header["equal_header_ranges"], [[0, 64], [0x2A0, 0x2E0]])
        self.assertEqual((header["control_field"], header["control_word_le"], header["low_nibble"]),
                         ([32, 36], 0x00010004, 4))
        self.assertEqual(flow["caller_request_mode"], {"relative_offset": 12, "observed_values": [2, 3],
                                                       "device_channel_bindings": "UNKNOWN"})
        edges = {e["site"]: (e["from"], e["instruction"], e["to"]) for e in flow["direct_edges"]}
        self.assertEqual(len(edges), 22)
        self.assertEqual(edges[0xED57E], (0xED512, "BL", 0x28CF6E))
        self.assertEqual(edges[0xF795E], (0xF7840, "BL", 0x28CF6E))
        self.assertEqual(edges[0x28D07A], (0x28CF6E, "BL", 0x461918))
        self.assertEqual(edges[0x461946], (0x461918, "B", 0x461474))
        self.assertEqual(edges[0x4616FA], (0x461474, "BL", 0x4CCC46))
        self.assertEqual(edges[0x28D3AC], (0x28CF6E, "BL", 0x46DAF4))

    def test_work_page_usb_payload_and_terminal_request(self):
        flow = self.report["normal_update_flow"]
        self.assertEqual(flow["stock_eep_act"]["work_buffer_copy_range"], [0, 0x200])
        self.assertEqual(flow["usbcharge"]["component_payload_range"], [0x10, 0x10 + 68983])
        edges = {(e["from"], e["site"], e["to"]) for e in flow["direct_edges"]}
        self.assertIn((0x28CF6E, 0x28D402, 0x28D9BC), edges)
        self.assertIn((0x28D9BC, 0x28DA12, 0x29BEC0), edges)
        self.assertIn((0x28CF6E, 0x28D5B0, 0x457872), edges)
        self.assertIn((0x457872, 0x457884, 0x2572AC), edges)
        self.assertEqual(flow["terminal_request"],
                         {"absolute_address": 0x7C0151F0, "base_store_count": 2,
                          "followed_by_local_self_loop": True, "physical_reboot": "NOT_RUN"})

    def test_video_evidence_and_denominators(self):
        features = self.report["features"]
        qids = features["400M_ALL_I"]
        self.assertEqual(qids["ui_qids"], qids["format_qids"])
        self.assertEqual((len(set(qids["ui_qids"])), qids["template_count"], qids["menu_quality_values_checked"]),
                         (18, 4, 56))
        self.assertEqual((qids["template_hits"], qids["xml_hits"], qids["named_encoder_profiles"]), ([], [], 12))
        modes = {r["qid"]: r for r in features["MOV_examples"]}
        self.assertEqual(modes[0xCF]["coded_size_first_clock"], [5952, 3968])
        self.assertEqual((modes[0x8E]["sampling"], modes[0x8E]["bits"]), ("4:2:2", 10))
        self.assertEqual(features["device_feature_states"], "NOT_RUN")

    def test_private_container_material_absent_from_output_and_deliverables(self):
        secret = upd.read_key(stock.DEFAULT_KEY_FILE)
        root = Path(probe.__file__).resolve().parent
        artifacts = [self.cli_output] + [(root / name).read_bytes() for name in
                     ("research/probes/s1_trust_sfu2_probe.py", "research/probes/test_re_trust_sfu2.py", "docs/re-mc892-trust-sfu2.md")]
        encodings = (secret, base64.b64encode(secret), base64.urlsafe_b64encode(secret))
        for artifact in artifacts:
            if any(value in artifact for value in encodings) or secret.hex().encode() in artifact.lower():
                self.fail("protected material present in a deliverable or output")


if __name__ == "__main__":
    unittest.main()
