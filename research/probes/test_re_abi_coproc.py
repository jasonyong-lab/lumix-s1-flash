"""MC892 registry schema, corrupted inputs and real-image acceptance tests."""

import base64
import binascii
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import re
import struct
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import inspect_container
import s1_abi_probe as probe


DELIVERABLES = (probe.REGISTRY, probe.ROOT / "research/probes/s1_abi_probe.py", probe.ROOT / "research/probes/test_re_abi_coproc.py",
                probe.ROOT / "docs/re-mc892-abi-coproc.md")


def contains_key(data, key, key_document):
    """Compare in memory. Never use unittest byte-diff rendering on secret inputs."""
    hexdigits = key.hex()
    for content in (key, key_document, base64.b64encode(key).rstrip(b"="),
                    base64.urlsafe_b64encode(key).rstrip(b"=")):
        if content in data:
            return True
    folded = data.lower()
    if any(hexdigits.encode(encoding) in folded for encoding in ("ascii", "utf-16-le", "utf-16-be")):
        return True
    pairs = [hexdigits[i:i+2].encode("ascii") for i in range(0, len(hexdigits), 2)]
    pattern = rb"(?:[\s,:-]*(?:0x|\\x)?)".join(pairs)
    return re.search(pattern, folded) is not None


def miniature_cdnn():
    data = bytearray(0x180)
    data[:4] = b"CDNN"
    struct.pack_into("<H", data, 0x10, 1)
    data[0x20:0x2e] = b"__background__"
    data[0x40:0x46] = b"person"
    data[0x104:0x107] = b"XM4"
    struct.pack_into("<I", data, 0x114, 0x80)
    struct.pack_into("<I", data, 0x11c, 2)
    data[0x120:0x122] = b"N\0"
    struct.pack_into("<I", data, 0x122, 1)
    struct.pack_into("<II", data, 0x140, 28, 5)
    data[0x148:0x14d] = b"data\0"
    return data


def project_v2(reg):
    reg = deepcopy(reg)
    reg["schema_version"] = 2
    audit = reg["static_analysis"]
    del audit["program_symbols"]["review"]
    for layout in audit["section_layout"].values():
        del layout["trailing_ff"]
    host = audit["host_evidence"]["postboot3"]
    del host["file_mask_uses"], host["file_mask_routine"]
    return reg


def real_segments():
    """Read just the two v3 inputs directly from the original container descriptors."""
    image, _ = inspect_container.load(probe.firmware_path())
    result = {}
    with image, inspect_container.decoder(inspect_container.read_key(probe.KEY_FILE)) as decode:
        for index in (3, 7):
            raw_name, off, size, _, flag, digest, iv = inspect_container.ENTRY.unpack_from(
                image, inspect_container.TABLE + index*inspect_container.ENTRY.size)
            start = inspect_container.BASE + off
            with image[start:start+size] as payload:
                data = decode(iv, payload) if flag == 3 else bytes(payload)
            if hashlib.sha256(data).digest() != digest:
                raise AssertionError("real segment digest mismatch")
            result[raw_name.rstrip(b"\0").decode("ascii")] = data
    return result


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.reg = probe.read_registry()

    def test_schema_and_inventory(self):
        probe.validate_registry(self.reg)
        names = [p["name"] for p in self.reg["partitions"]]
        self.assertEqual(len(set(names)), 53)
        self.assertEqual(names[19:21], ["osdover", "osddata"])
        self.assertEqual(self.reg["partitions"][4]["size"], 0)
        self.assertEqual(set(self.reg["coprocessors"]), set(names[32:]))
        self.assertEqual(len(self.reg["coprocessors"]), 21)
        self.assertEqual(len(self.reg["anchors"]), 74)
        self.assertEqual(self.reg["mirrors"], [["eep_ow_a", "eep_ow_b"], ["eep_act_a", "eep_act_b"]])

    def test_invalid_evidence_and_missing_references(self):
        for section, field, value in (("task_count", "value", 1), ("rtos_va_low", "evidence", "INFERRED"),
                                      ("manual_menu", "basis", ["unknown.anchor"]), ("manual_menu", "basis", []),
                                      ("manual_menu", "value", 123)):
            with self.subTest(section=section, field=field):
                reg = deepcopy(self.reg)
                reg["runtime"][section][field] = value
                with self.assertRaises(probe.ProbeError):
                    probe.validate_registry(reg)
        self.reg["anchors"][0]["evidence"] = "DISASM_VERIFIED"
        with self.assertRaisesRegex(probe.ProbeError, "evidence"):
            probe.validate_registry(self.reg)

    def test_descriptor_overlap_and_duplicate_name(self):
        for field, value in (("name", "loader1"), ("bin_offset", self.reg["partitions"][0]["bin_offset"]),
                             ("size", -1), ("flag", True), ("sha256", "abc")):
            with self.subTest(field=field):
                reg = deepcopy(self.reg)
                reg["partitions"][1][field] = value
                with self.assertRaises(probe.ProbeError):
                    probe.validate_registry(reg)

    def test_anchor_bounds_and_duplicate_ids(self):
        for value in (-1, True, 1.0, probe.BIN_SIZE):
            with self.subTest(offset=value):
                reg = deepcopy(self.reg)
                reg["anchors"][0]["offset"] = value
                with self.assertRaisesRegex(probe.ProbeError, "interval"):
                    probe.validate_registry(reg)
        self.reg["anchors"].append(self.reg["anchors"][0])
        with self.assertRaisesRegex(probe.ProbeError, "duplicate"):
            probe.validate_registry(self.reg)

    def test_missing_coprocessor_and_impossible_byte_counts(self):
        reg = deepcopy(self.reg)
        del reg["coprocessors"]["hr_c_ddr"]
        with self.assertRaisesRegex(probe.ProbeError, "coverage"):
            probe.validate_registry(reg)
        self.reg["coprocessors"]["ipu_data"]["byte_counts"]["ff"] = 1
        with self.assertRaisesRegex(probe.ProbeError, "byte counts"):
            probe.validate_registry(self.reg)

    def test_duplicate_json_fields(self):
        with self.assertRaisesRegex(probe.ProbeError, "duplicate"):
            json.loads('{"x":1,"x":2}', object_pairs_hook=probe.unique_fields)

    def test_firmware_location_preference_and_fallback(self):
        with patch.object(probe, "FIRMWARE", (probe.ROOT / "firmware/absent.zip", probe.REGISTRY)):
            self.assertEqual(probe.firmware_path(), probe.REGISTRY)
        with patch.object(probe, "FIRMWARE", (DELIVERABLES[1], probe.REGISTRY)):
            self.assertEqual(probe.firmware_path(), DELIVERABLES[1])

    def test_v1_registry_projection_preserves_original_bytes(self):
        reg = deepcopy(self.reg)
        self.assertEqual(reg["schema_version"], 3)
        del reg["static_analysis"]
        reg["schema_version"] = 1
        probe.validate_registry(reg)
        original = (json.dumps(reg, ensure_ascii=False, indent=2) + "\n").encode()
        self.assertEqual(hashlib.sha256(original).hexdigest(),
                         "16cff82585ab4cf9f3887e219dd61aa1aacf53f31893d2ff247f2c9060fbaba8")

    def test_v2_query_and_coverage_schema(self):
        for field, value, msg in (("file_start", -1, "interval"), ("file_end", probe.BIN_SIZE+1, "interval"),
                                  ("link_start", 3, "coordinate"), ("evidence", "INFERRED", "evidence")):
            with self.subTest(field=field):
                reg = deepcopy(self.reg)
                reg["static_analysis"]["program_symbols"]["queries"]["eglQueryAPI"][field] = value
                with self.assertRaisesRegex(probe.ProbeError, msg):
                    probe.validate_registry(reg)
        del self.reg["static_analysis"]["host_evidence"]["postboot4"]
        with self.assertRaisesRegex(probe.ProbeError, "host_evidence"):
            probe.validate_registry(self.reg)

    def test_v2_independent_evidence_levels(self):
        audit = self.reg["static_analysis"]
        self.assertEqual(audit["microcode_prefix"]["isa"], {"evidence": "UNKNOWN", "value": None})
        self.assertEqual(audit["program_symbols"]["eep_name_comparison"]["evidence"], "DISASM_VERIFIED")
        audit["ow_trailers"]["native_rule"] = {"evidence": "INFERRED", "value": "CRC16"}
        with self.assertRaisesRegex(probe.ProbeError, "unsupported native rule"):
            probe.validate_registry(self.reg)

    def test_v2_projection_preserves_original_bytes(self):
        reg = project_v2(self.reg)
        probe.validate_registry(reg)
        original = (json.dumps(reg, ensure_ascii=False, indent=2) + "\n").encode()
        self.assertEqual(hashlib.sha256(original).hexdigest(),
                         "e774c0e09a87960a3e60e51e9aa9607186f6043cb862b7e209a298586c577dfa")

    def test_v3_graphics_name_tag_stride_and_entry_instruction(self):
        table = self.reg["static_analysis"]["program_symbols"]["review"]["graphics_tables"][0]
        row = table["records"][2]
        for field, value in (("thumb_pointer", row["link_va"]), ("name_pointer", row["name_pointer"]+1),
                             ("file_offset", True), ("record_offset", row["record_offset"]+4),
                             ("name", table["records"][0]["name"])):
            with self.subTest(field=field), patch.dict(row, {field: value}), self.assertRaises(probe.ProbeError):
                probe.validate_registry(self.reg)
        row["first_instruction"]["hex"] = "00"
        with self.assertRaisesRegex(probe.ProbeError, "first instruction"):
            probe.validate_registry(self.reg)

    def test_v3_routine_and_literal_bounds(self):
        review = self.reg["static_analysis"]["program_symbols"]["review"]
        routine = review["routines"]["AVIO_ReadLUTFile"]
        region = routine["code_ranges"][1]
        with patch.dict(region, file_start=0), self.assertRaisesRegex(probe.ProbeError, "ordering"):
            probe.validate_registry(self.reg)
        with patch.dict(routine, entry_offset=region["file_start"]+2), self.assertRaisesRegex(probe.ProbeError, "entry"):
            probe.validate_registry(self.reg)
        mask = self.reg["static_analysis"]["host_evidence"]["postboot3"]["file_mask_uses"]["vlt_mask"]
        mask["literal_offset"] += 4
        with self.assertRaisesRegex(probe.ProbeError, "PC-relative"):
            probe.validate_registry(self.reg)

    def test_v3_tail_schema_includes_the_predecessor(self):
        tail = self.reg["static_analysis"]["section_layout"]["program"]["trailing_ff"]
        for field, value in (("file_start", -1), ("file_end", tail["file_end"]+1), ("length", False),
                             ("previous_octet", 255)):
            with self.subTest(field=field), patch.dict(tail, {field: value}), self.assertRaisesRegex(
                    probe.ProbeError, "trailing FF"):
                probe.validate_registry(self.reg)


class ContentTests(unittest.TestCase):
    def test_trailing_ff_maximal_suffix(self):
        cases = [(b"\xff\x10\xff\xff", 2, 2, 16), (b"\xff\xff", 0, 2, None),
                 (b"\xff\x00", 2, 0, 0), (b"\x00\xff\x00\xff", 3, 1, 0)]
        for data, start, length, prev in cases:
            with self.subTest(data=data):
                tail = probe.section_layout(data, review=True)["trailing_ff"]
                self.assertEqual((tail["file_start"], tail["file_end"], tail["length"], tail["previous_octet"]),
                                 (start, len(data), length, prev))
        with self.assertRaisesRegex(probe.ProbeError, "empty"):
            probe.section_layout(b"", review=True)

    def test_vlt_mask_alignment_and_register(self):
        mask = b"\\????????.VLT\0"
        data = bytes.fromhex("00bf01a200000000") + mask
        use = probe.review_resources(data, "postboot3")[0]["vlt_mask"]
        self.assertEqual((use["reference_offset"], use["literal_offset"], use["instruction_hex"]), (2, 8, "01a2"))
        with self.assertRaisesRegex(probe.ProbeError, "specified operand"):
            probe.review_resources(data[:3]+b"\xa1"+data[4:], "postboot3")

    def test_thumb_walk_checks_returns_and_literal_coverage(self):
        code = bytes.fromhex("00b500bd")
        spec = dict(entry_offset=0, code_ranges=[dict(file_start=0, file_end=len(code))])
        body = probe.thumb_routine(code, spec, {"label": dict(reference_offset=2)})
        self.assertEqual((body["reachable_instructions"], body["return_sites"], body["direct_calls"]), (2, 1, []))
        with self.assertRaisesRegex(probe.ProbeError, "outside reachable"):
            probe.thumb_routine(code, spec, {"label": dict(reference_offset=1)})
        with self.assertRaisesRegex(probe.ProbeError, "branch outside"):
            probe.thumb_routine(bytes.fromhex("00b500e0"), spec, {})
        spec["code_ranges"][0]["file_end"] = 6
        with self.assertRaisesRegex(probe.ProbeError, "unvisited"):
            probe.thumb_routine(code+b"\0\0", spec, {})

    def test_ow_affine_positive_control_and_damaged_page(self):
        body = bytes(510)
        synthetic = bytearray()
        for i in range(256):
            crc = binascii.crc_hqx(struct.pack("<H", i) + body, 0xffff)
            synthetic.extend(body + struct.pack("<H", crc))
        for mismatches in (0, 1):
            with self.subTest(mismatches=mismatches):
                if mismatches:
                    synthetic[510] ^= 1
                result = probe.ow_trailers(bytes(synthetic))
                matches = result["models"]["IBM-3740"]["matches"]["index_le16_then_body"]["little"]
                self.assertEqual(matches, {"zero_body": 256-mismatches, "nonzero_body": 0})
                faces = result["binary_index_faces"]
                self.assertEqual(faces["zero_body"], 1792)
                self.assertEqual(faces["zero_body_violations"], 28*mismatches)
        with self.assertRaisesRegex(probe.ProbeError, "256"):
            probe.ow_trailers(bytes(synthetic[:-1]))

    def test_common_microcode_prefix_handles_divergence_and_eof(self):
        common = bytes(range(16)) + b"abcd"
        payloads = {n: common+bytes([i]) for i, n in enumerate(probe.MICROCODE)}
        values = probe.shared_microcode_prefix(payloads)
        self.assertEqual(values["common_bytes"], 20)
        self.assertEqual(values["common_sha256"], hashlib.sha256(common).hexdigest())
        self.assertEqual(values["aligned_header_occurrences"], dict.fromkeys(probe.MICROCODE, 1))
        payloads["ipu_code"] = common[:17]
        values = probe.shared_microcode_prefix(payloads)
        self.assertEqual(values["common_bytes"], 17)
        self.assertIsNone(values["next_octet"]["ipu_code"])

    def test_host_word_classes_require_alignment(self):
        data = struct.pack("<5I", 0x7b000000, 0x7c150001, 0x7c151500, 0x7c16ffff, 0x167c7b00)
        result = probe.host_evidence(data)
        self.assertEqual((result["aligned_words"], result["msb_7b"], result["upper_7c15"], result["upper_7c16"]),
                         (5, 1, 2, 1))
        with self.assertRaisesRegex(probe.ProbeError, "incomplete u32"):
            probe.host_evidence(data[:-1])

    def test_query_disassembly_rejects_non_code(self):
        with self.assertRaisesRegex(probe.ProbeError, "entry decode"):
            probe.query_function(bytes(28), probe.PROGRAM_BASE | 1)
        with self.assertRaisesRegex(probe.ProbeError, "Thumb tag"):
            probe.query_function(bytes(28), probe.PROGRAM_BASE)

    def test_coverage_and_first_fill_mismatch(self):
        a = dict(id="sample", partition="example", offset=1, length=3, octet=255, kind="fill")
        probe.check_anchor(b"\x00\xff\xff\xff", a)
        with self.assertRaisesRegex(probe.ProbeError, r"example\+0x3"):
            probe.check_anchor(b"\x00\xff\xff\x00", a)
        for start, length in ((1, 4), (4, 1), (1, 0)):
            with self.subTest(start=start, length=length), self.assertRaisesRegex(probe.ProbeError, "interval"):
                probe.check_anchor(bytes(4), dict(a, offset=start, length=length))

    def test_thumb_movs_is_decoded(self):
        a = dict(id="usb.thumb_movs", partition="usbcharge", offset=0, kind="thumb_movs",
                 hex="0024", asm="movs r4, #0")
        probe.check_anchor(bytes.fromhex("0024"), a)
        for raw, symbol in (("0024", "movs r3, #0"), ("0000", a["asm"])):
            with self.subTest(raw=raw), self.assertRaisesRegex(probe.ProbeError, "decode"):
                probe.check_anchor(bytes.fromhex(raw), dict(a, hex=raw, asm=symbol))

    def test_calibration_page_trailers(self):
        data = bytes(510) + b"\x10\x20" + bytes(510) + b"\x30\x40"
        pages = probe.calibration_pages(data)
        self.assertEqual(pages["zero_body_pages"], 2)
        self.assertEqual(pages["unique_trailers_on_zero_bodies"], 2)
        self.assertEqual(pages["zero_pages"], 0)
        self.assertEqual(pages["page_trailers_sha256"], hashlib.sha256(bytes.fromhex("10203040")).hexdigest())
        with self.assertRaisesRegex(probe.ProbeError, "incomplete"):
            probe.calibration_pages(data[:-1])

    def test_cdnn_length_prefixed_name_and_padding(self):
        data = miniature_cdnn()
        model = probe.cdnn_model(bytes(data))
        self.assertEqual(model["class_slots"], ["__background__", "person", None, None, None, None, None])
        self.assertEqual(model["layer_name_offsets"], {"data": 0x148})
        data[0x47] = 1
        with self.assertRaisesRegex(probe.ProbeError, "class slot"):
            probe.cdnn_model(bytes(data))

    def test_cdnn_rejects_damaged_counts_and_spans(self):
        for pos, value, message in ((0x10, 2, "foreground count"), (0x114, 0xffffff00, "interval"),
                                    (0x11c, 0x80, "interval"), (0x122, 17, "layer count"),
                                    (0x144, 4, "layer name record"), (0x114, 0x48, "layer count")):
            with self.subTest(pos=pos, value=value):
                data = miniature_cdnn()
                struct.pack_into("<I", data, pos, value)
                with self.assertRaisesRegex(probe.ProbeError, message):
                    probe.cdnn_model(bytes(data))

    def test_short_fdt_or_usb_vectors(self):
        with self.assertRaisesRegex(probe.ProbeError, "DTB"):
            probe.physical_banks(bytes(40))
        with self.assertRaisesRegex(probe.ProbeError, "interval"):
            probe.observe("usbcharge", bytes(79))
        with self.assertRaisesRegex(probe.ProbeError, "initial SP"):
            probe.observe("usbcharge", bytes(80))

    def test_load_header_word_relations(self):
        def header(end):
            return b"LOAD" + struct.pack("<6I", 32, 0, 16, 32, 4, end)

        self.assertEqual(probe.observe("postboot3", header(20)),
                         dict(word0_equals_word3=True, ordered_spans=True, equal_span_lengths=True))
        self.assertFalse(probe.observe("postboot3", header(21))["equal_span_lengths"])
        with self.assertRaisesRegex(probe.ProbeError, "LOAD header"):
            probe.observe("postboot3", header(20)[:-1])

    def test_zip_member_mismatch_precedes_decryption(self):
        archive = io.BytesIO()
        with ZipFile(archive, "w") as z:
            z.writestr("other.bin", b"")
        with self.assertRaisesRegex(probe.ProbeError, "member"):
            probe.verify(probe.read_registry(), archive, probe.KEY_FILE)

    def test_key_scanner_on_synthetic_values(self):
        key = bytes(range(16))
        for form in (key, key.hex().upper().encode(), key.hex(":").encode(),
                     key.hex().encode("utf-16-le"), base64.b64encode(key)):
            self.assertTrue(contains_key(form, key, b"synthetic document"))
        self.assertFalse(contains_key(b"unrelated", key, b"synthetic document"))


class RealMC892Tests(unittest.TestCase):
    def test_real_tables_and_padding_from_original_bytes(self):
        reg = probe.read_registry()["static_analysis"]
        parts = real_segments()
        data = parts["program"]
        for table in reg["program_symbols"]["review"]["graphics_tables"]:
            start = table["file_start"]
            pairs = data[start:start+8*len(table["records"])]
            self.assertEqual(table["records_sha256"], hashlib.sha256(pairs).hexdigest())
            for (name_ptr, tagged), row in zip(struct.iter_unpack("<II", pairs), table["records"], strict=True):
                text = name_ptr-probe.PROGRAM_BASE
                name = data[text:data.index(b"\0", text)].decode("ascii")
                with self.subTest(name=name):
                    self.assertEqual((name, name_ptr, tagged), (row["name"], row["name_pointer"], row["thumb_pointer"]))
                    code = (tagged & ~1)-probe.PROGRAM_BASE
                    first, = struct.unpack_from("<H", data, code)
                    width = 4 if first >> 11 in (29, 30, 31) else 2
                    self.assertEqual(row["first_instruction"]["hex"], data[code:code+width].hex())
        for part, data in parts.items():
            tail = reg["section_layout"][part]["trailing_ff"]
            start, end = tail["file_start"], tail["file_end"]
            self.assertEqual(len(data), end)
            self.assertEqual(data.count(255, start, end), end-start)
            self.assertEqual(data[start-1], tail["previous_octet"])
            self.assertNotEqual(data[start-1], 255)

    def test_real_lut_grid_branches_and_mask_format(self):
        parts = real_segments()
        data = parts["program"]

        def ops(start, end):
            return [(op, args) for _, _, op, args in probe.objdump_rows(data[start:end], start, True)]

        # All three back edges depend on the dimension local filled by the text conversion.
        self.assertEqual(ops(0x43c8a2, 0x43c8be), [
            ("adds", "r5, r5, #1"), ("ldr", "r0, [sp, #28]"), ("cmp", "r5, r0"), ("blt.w", "0x43c6a8"),
            ("adds", "r7, r7, #1"), ("cmp", "r7, r0"), ("blt.w", "0x43c6a4"),
            ("adds", "r6, r6, #1"), ("ldr", "r0, [sp, #28]"), ("cmp", "r6, r0"), ("blt.w", "0x43c6a0")])
        self.assertEqual(ops(0x43c6a8, 0x43c6b6), [
            ("cmp", "r0, #17"), ("bne.n", "0x43c6d8"), ("orr.w", "r0, r5, r7"), ("orrs", "r0, r6"),
            ("lsls", "r0, r0, #31"), ("beq.n", "0x43c6d8")])
        self.assertEqual(ops(0x43c6d4, 0x43c6d8)[-1], ("b.n", "0x43c8a2"))
        self.assertEqual(ops(0x43c8c2, 0x43c8d8)[2::2], [
            ("asrs", "r2, r0, #1"), ("asrs", "r1, r0, #1"), ("asrs", "r0, r0, #1")])
        self.assertEqual(ops(0x43c8d6, 0x43c8d8), [("b.n", "0x43c74c")])
        self.assertEqual(ops(0x43c74c, 0x43c750), [("bl", "0x43c360")])
        self.assertEqual(ops(0x43c898, 0x43c8a2)[::3], [("strh", "r1, [r0, #0]"), ("strh", "r1, [r0, #2]")])

        data = parts["postboot3"]
        path_args = ops(0x1b6fe, 0x1b708)
        self.assertEqual(path_args[:3], [("add", "r2, pc, #512"), ("add", "r1, pc, #524"), ("add", "r0, sp, #12")])
        self.assertTrue(data.startswith(b"\\????????.VLT\0", ((0x1b6fe+4) & ~3)+512))
        self.assertTrue(data.startswith(b"%s\0", ((0x1b700+4) & ~3)+524))
        self.assertEqual(path_args[-1], ops(0x1b6f8, 0x1b6fc)[0])

    def test_real_zip_cli_all_parts(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = probe.main([str(probe.firmware_path()), "--key-file", str(probe.KEY_FILE),
                                 "--registry", str(probe.REGISTRY)])
        self.assertEqual(status, 0, err.getvalue())
        self.assertEqual(json.loads(out.getvalue()), dict(result="PASS", container="MC892", partitions=53,
                         encrypted=46, anchors=74, observation_groups=17, coprocessor_parts=21, eeprom_mirror_pairs=2,
                         static_analysis_groups=5, graphics_records_checked=43, literal_operands_checked=8,
                         thumb_routines_checked=7, trailing_ff_ranges_checked=2))

    def test_real_v2_reader_remains_usable(self):
        result = probe.verify(project_v2(probe.read_registry()), probe.firmware_path(), probe.KEY_FILE)
        self.assertEqual((result["partitions"], result["anchors"], result["static_analysis_groups"]), (53, 74, 5))
        self.assertNotIn("graphics_records_checked", result)

    def test_real_swapped_graphics_targets(self):
        reg = probe.read_registry()
        table = reg["static_analysis"]["program_symbols"]["review"]["graphics_tables"][0]
        by_name = {row["name"]: row for row in table["records"]}
        a, b = by_name["eglInitialize"], by_name["eglSwapBuffers"]
        for field in ("thumb_pointer", "link_va", "file_offset", "first_instruction"):
            a[field], b[field] = b[field], a[field]
        with self.assertRaisesRegex(probe.ProbeError, r"graphics_tables\[0\]\.records\[2\]\.thumb_pointer"):
            probe.verify(reg, probe.firmware_path(), probe.KEY_FILE)

    def test_real_trailing_ff_maximality(self):
        reg = probe.read_registry()
        tail = reg["static_analysis"]["section_layout"]["postboot3"]["trailing_ff"]
        tail["file_start"] += 1
        tail["length"] -= 1
        with self.assertRaisesRegex(probe.ProbeError, r"postboot3\.section_layout\.trailing_ff\.file_start"):
            probe.verify(reg, probe.firmware_path(), probe.KEY_FILE)

    def test_real_lut_size_and_code_digest_mismatch(self):
        reg = probe.read_registry()
        review = reg["static_analysis"]["program_symbols"]["review"]
        formats = review["file_formats"]
        self.assertEqual((formats["size_choices"], formats["size_fields"], formats["rgb_fields"],
                          formats["rgb_upper_clamp"], formats["clamped_channels"], formats["same_scan_helper"]),
                         ([9, 17], 2, 3, 4032, 3, True))
        with patch.dict(formats, size_choices=[9, 16]), self.assertRaisesRegex(probe.ProbeError, "size_choices"):
            probe.verify(reg, probe.firmware_path(), probe.KEY_FILE)
        routine = review["routines"]["AVIO_ReadLUTFile"]
        self.assertEqual(routine["reachable_instructions"], 253)
        routine["code_ranges"][1]["sha256"] = "0"*64
        with self.assertRaisesRegex(probe.ProbeError, r"AVIO_ReadLUTFile\.code_ranges\[1\]\.sha256"):
            probe.verify(reg, probe.firmware_path(), probe.KEY_FILE)

    def test_real_query_digest_mismatch(self):
        reg = probe.read_registry()
        reg["static_analysis"]["program_symbols"]["queries"]["eglGetError"]["sha256"] = "0"*64
        with self.assertRaisesRegex(probe.ProbeError, r"eglGetError\.sha256: value mismatch"):
            probe.verify(reg, probe.firmware_path(), probe.KEY_FILE)

    def test_real_v1_reader_remains_usable(self):
        reg = probe.read_registry()
        reg.pop("static_analysis")
        reg["schema_version"] = 1
        report = probe.verify(reg, probe.firmware_path(), probe.KEY_FILE)
        self.assertEqual((report["result"], report["partitions"], report["anchors"]), ("PASS", 53, 74))
        self.assertNotIn("static_analysis_groups", report)

    def test_existing_container_inspector_agrees(self):
        zip_digest = hashlib.sha256()
        with probe.firmware_path().open("rb") as source:
            for chunk in iter(lambda: source.read(1024*1024), b""):
                zip_digest.update(chunk)
        self.assertEqual(zip_digest.hexdigest(), "a4bb56afe92ce767b5d12b9a03d29482106ff9ee84106811a7d84a6b303d0883")
        baseline = inspect_container.inspect(probe.firmware_path(), inspect_container.read_key(probe.KEY_FILE),
                                             summary_only=True)
        self.assertEqual((baseline["container_id"], baseline["version"]), ("MC892", "2.4.0"))
        self.assertEqual((baseline["verified_entries"], baseline["skipped_entries"]), (53, 0))
        self.assertEqual(baseline["sha256"], probe.BIN_SHA256)

    def test_wrong_key_fails_first_segment(self):
        with patch.object(probe, "read_key", return_value=bytes(range(16))):
            with self.assertRaisesRegex(probe.ProbeError, "loader1: plaintext SHA-256 mismatch"):
                probe.verify(probe.read_registry(), probe.firmware_path(), probe.KEY_FILE)

    def test_real_shifted_resource_anchor(self):
        reg = probe.read_registry()
        anchor = next(a for a in reg["anchors"] if a["id"] == "menu.online")
        anchor["offset"] += 2
        with self.assertRaisesRegex(probe.ProbeError, r"menu.online: text mismatch at osdover\+0x"):
            probe.verify(reg, probe.firmware_path(), probe.KEY_FILE)

    def test_real_incorrect_layer_offset(self):
        reg = probe.read_registry()
        reg["observations"]["hm_d_nw"]["value"]["layer_name_offsets"]["conv1"] += 1
        with self.assertRaisesRegex(probe.ProbeError, r"hm_d_nw\.layer_name_offsets\.conv1: value mismatch"):
            probe.verify(reg, probe.firmware_path(), probe.KEY_FILE)

    def test_real_key_absent_from_all_four_deliverables(self):
        key = inspect_container.read_key(probe.KEY_FILE)
        document = probe.KEY_FILE.read_bytes()
        for path in DELIVERABLES:
            with self.subTest(path=path.name):
                self.assertFalse(contains_key(path.read_bytes(), key, document), "key material present")


if __name__ == "__main__":
    unittest.main()
