"""MC892 OW marker comparisons, release-page integrity and Cortex-A7 checks."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from qemu import s1_hle_runner as hle
import s1_eep_probe as probe
from s1_updater_map import DEFAULT_KEY_FILE, FIRMWARE_PATHS


class Synthetic(unittest.TestCase):
    def test_act_selector_five_outcomes(self):
        def page(valid, word):
            return bytes(508)+struct.pack("<HH", word, 0x1234 if valid else 0x3412)

        for a, b, equal, bank, single, diagnostic in (
            (True, True, True, "A", False, False), (True, True, False, "B", False, False),
            (True, False, False, "A", True, False), (False, True, False, "B", True, False),
            (False, False, True, "A", False, True),
        ):
            for a_word, b_word in ((0x1234, 0x1234 if equal else 0), (0, 0 if equal else 0x1234)):
                report = probe.select_act_pages(page(a, a_word), page(b, b_word))
                self.assertEqual((report["selected"], report["single_valid"], report["diagnostic_branch"]),
                                 (bank, single, diagnostic))
        with self.assertRaisesRegex(ValueError, "complete"):
            probe.select_act_pages(bytes(511), bytes(512))

    def test_act_consumer_compares_whole_halfword(self):
        for a, b, expected in ((0, 0, (False, False, False, False)),
                               (1, 0, (True, False, True, False)),
                               (0, 1, (False, True, True, True)),
                               (2, 2, (False, False, False, True)),
                               (0x101, 0x100, (False, False, False, True))):
            image = struct.pack("<HH", a, b)+bytes(508)
            self.assertEqual(tuple(probe.act_predicates(image).values()), expected)
        with self.assertRaisesRegex(ValueError, "complete"):
            probe.act_predicates(bytes(4))

    def setUp(self):
        self.rows = ((0x00FF, 0x1357), (0xFFFF, 0x2468))
        image = bytearray(probe.OW_SIZE)
        for index, value in self.rows:
            struct.pack_into("<H", image, 2 * index, value)
        self.original = bytes(image)

    def report_after_bit_flip(self, offset):
        damaged = bytearray(self.original)
        damaged[offset] ^= 1
        return probe.audit_ow(damaged, self.original, self.rows)

    def test_first_and_last_marker_damage(self):
        for offset in (510, probe.OW_SIZE - 1):
            with self.subTest(offset=offset):
                result = self.report_after_bit_flip(offset)
                self.assertFalse(result["native_bank_valid"])
                self.assertEqual(result["native_matched"], 1)
                self.assertEqual(result["whole_pages_matched"], 255)
                self.assertFalse(result["pages"][offset // 512]["native_match"])

    def test_whole_page_check_detects_body_and_unlisted_tail_damage(self):
        for offset in (42, 511 + 512):
            with self.subTest(offset=offset):
                result = self.report_after_bit_flip(offset)
                self.assertEqual(result["whole_pages_matched"], 255)
                page = result["pages"][offset // 512]
                self.assertFalse(page["page_matches_embedded"])
                self.assertEqual(page["body_matches_embedded"], offset % 512 >= 510)
                self.assertEqual(page["tail_matches_embedded"], offset % 512 < 510)
                self.assertEqual(result["native_matched"], 2)
                self.assertIsNone(result["pages"][1]["native_match"])

    def test_short_overlong_and_wrong_reference(self):
        for invalid in (self.original[:-1], self.original + b"\0"):
            with self.assertRaises(ValueError):
                probe.native_ow_valid(invalid, self.rows)
            with self.assertRaises(ValueError):
                probe.audit_ow(self.original, invalid, self.rows)
        with self.assertRaises(ValueError):
            probe.page_layout(self.original[:-1])

    def test_selector_truth_table(self):
        for a, b, equal, selected in (
            (False, False, True, "A"), (True, False, False, "A"),
            (False, True, True, "B"), (True, True, True, "A"), (True, True, False, "B"),
        ):
            with self.subTest(a=a, b=b, equal=equal):
                self.assertEqual(probe.selected_bank(a, b, equal), selected)


@unittest.skipUnless(DEFAULT_KEY_FILE.is_file() and any(p.is_file() for p in FIRMWARE_PATHS),
                     "stock MC892 V2.40 ZIP and local key required")
class RealFirmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, cls.entries, cls.parts = probe.read_sample()
        cls.program = cls.parts["program"]
        cls.table, cls.rows = probe.marker_table(cls.program)
        cls.act = probe.act_consumers(cls.parts, cls.entries)

    def test_original_act_pages_and_selector_anchors(self):
        parts = self.parts
        a, b = [parts[name] for name in ("eep_act_a", "eep_act_b")]
        for raw in (a, b):
            self.assertEqual(raw, bytes(510)+b"\x34\x12"+b"\xff"*1536)
        self.assertEqual(probe.select_act_pages(a[:512], b[:512])["selected"], "A")
        evidence = self.act
        self.assertEqual([(x["from_medium"], x["to_ram"]) for x in evidence["read_pages"]],
                         [(0x40E20000, 0x1D0000), (0x40E40000, 0x1D0200)])
        selector = evidence["selector"]
        self.assertEqual((selector["offset"], selector["first_field_offset"], selector["marker_offset"], selector["marker"]),
                         (0x489D2C, 0x1FC, 0x1FE, 0x1234))
        self.assertEqual(evidence["unnamed_page_fields"], {"range": [4, 0x1FC], "meaning": "UNKNOWN"})

    def test_original_act_program_and_postboot1_read_edges(self):
        result = self.act
        self.assertEqual([(r["entry_offset"], r["checks"][0]["offset"], r["field"]) for r in result["program_reads"]],
                         [(0x380D12, 0x380D16, 0), (0x37F3FC, 0x37F400, 2)])
        self.assertEqual(result["program_or"]["offset"], 0x380D20)
        self.assertEqual([r["offset"] for r in result["postboot1_reads"]],
                         [0x8221E, 0x93422, 0x934D8, 0xA801A, 0xF23F0, 0xF329A, 0x1002B2, 0x103242, 0x10B0A0])
        self.assertTrue(all(r["width"] == 2 and r["field"] == 2 for r in result["postboot1_reads"]))
        edges = result["direct_edges_by_program_offset"]
        self.assertEqual([v["count"] for v in edges.values()], [64, 7, 3, 2, 1, 1, 12, 2, 7])
        self.assertEqual([edges[x]["offsets_sha256"] for x in (0x37F3FC, 0x380D12, 0x380D20)], [
            "f620623146b86c1b32c9895a943a86c2c29332464622e3befab6c3c0c70aa9b9",
            "b0b5e88129ccb45d1bc1bae0e5b312114594e343f7b57afcd5c20695d2c6798e",
            "87a8e45fa37dd2b84881a69a0490909f82de9f6e0f330967a74325bfb77246e2",
        ])

    def test_table_is_independent_of_both_templates(self):
        self.assertEqual(self.table, 0xB08440)
        self.assertEqual(len(self.rows), 198)
        self.assertEqual(probe.sha256(self.program[self.table:self.table + 792]),
                         "b1628d3e264c6fc3cc2703a6f7f72f8ebee0c7c8fff1f696da4b994e49404f81")
        self.assertEqual(self.rows[:3], ((255, 0xA5E3), (511, 0x24F2), (767, 0x7F27)))
        self.assertEqual(self.rows[-1], (65535, 0x7DFF))
        self.assertTrue(all(index % 256 == 255 for index, _ in self.rows))
        self.assertEqual(len({index for index, _ in self.rows}), 198)
        # Instantiate the extraction on an image without either embedded OW template.
        isolated = bytearray(len(self.program))
        check = probe.CHECK
        isolated[check:check + 38] = self.program[check:check + 38]
        isolated[0x48A150:0x48A154] = self.program[0x48A150:0x48A154]
        isolated[self.table:self.table + 792] = self.program[self.table:self.table + 792]
        self.assertEqual(probe.marker_table(isolated), (self.table, self.rows))
        isolated[check + 0x1E] ^= 1
        with self.assertRaisesRegex(ValueError, "instructions"):
            probe.marker_table(isolated)

    def test_both_real_banks_all_256_pages(self):
        self.assertNotEqual(self.entries["eep_ow_a"]["member_offset"],
                            self.entries["eep_ow_b"]["member_offset"])
        expected_unlisted = {*range(120, 146), 149, *range(152, 158), *range(176, 181),
                             *range(182, 187), *range(188, 193), *range(194, 199),
                             *range(200, 205)}
        for name, start in (("eep_ow_a", 0x20000), ("eep_ow_b", 0x40000)):
            data = self.parts[name]
            reference = self.program[start:start + 0x20000]
            lut = probe.lut_slots(self.program, reference)
            report = probe.audit_release_ow(data, reference, self.rows, lut)
            self.assertTrue(report["native_bank_valid"])
            self.assertEqual(report["native_matched"], 198)
            self.assertEqual(report["whole_pages_matched"], 256)
            self.assertEqual(report["tails_matched"], 256)
            self.assertEqual(report["release_fields_matched"], 256)
            origins = [p["release_field"] for p in report["pages"]]
            self.assertEqual(origins.count("native_marker"), 198)
            self.assertEqual(origins.count("lut_point_high_half"), 25)
            self.assertEqual(origins.count("empty_template_page"), 33)
            self.assertEqual({p["page"] for p in report["pages"] if p["native_match"] is None},
                             expected_unlisted)
            for n in range(256):
                with self.subTest(bank=name, page=n):
                    page = data[n * 512:(n + 1) * 512]
                    self.assertEqual(page, self.program[start + n * 512:start + (n + 1) * 512])
                    if n in expected_unlisted:
                        self.assertEqual(int.from_bytes(page[-2:], "little"),
                                         3 if n in (178, 180) else 0)
            faulty = bytearray(data)
            faulty[178 * 512 + 510] ^= 1
            damaged = probe.audit_release_ow(faulty, reference, self.rows, lut)
            self.assertEqual(damaged["release_fields_matched"], 255)
            self.assertFalse(damaged["pages"][178]["release_match"])
            self.assertEqual(damaged["pages"][178]["release_expected"], 3)

    def test_six_areas_and_update_storage_coordinates(self):
        areas = probe.area_transfers(self.program)
        self.assertEqual([areas[n]["read_buffer"] for n in probe.EEP],
                         [0x150000, 0x170000, 0x190000, 0x1B0000, 0x1D0000, 0x1D0200])
        self.assertEqual([areas[n]["write_buffer"] for n in probe.EEP],
                         [0x150000, 0x150000, 0x190000, 0x1B0000, 0x1D0000, 0x1D0000])
        self.assertEqual([areas[n]["logical_storage"] for n in probe.EEP],
                         list(range(0x40DA0000, 0x40E60000, 0x20000)))
        self.assertEqual([areas[n]["transfer_bytes"] for n in probe.EEP], [0x20000] * 4 + [512] * 2)
        for name, off in (("eep_adj", 0x60000), ("eep_fix", 0x80000)):
            self.assertEqual(self.parts[name], self.program[off:off + 0x20000])
        for name in ("eep_act_a", "eep_act_b"):
            self.assertEqual(self.parts[name], bytes(510) + b"\x34\x12" + b"\xff" * 1536)

    def test_lut_records_cross_page_boundaries(self):
        data = self.parts["eep_ow_a"]
        records = probe.lut_slots(self.program, data)
        self.assertEqual(records["groups"], (125, 100, 100, 80, 100, 80, 80, 64))
        self.assertEqual(records["sample_words"], 9 ** 3)
        self.assertEqual([s["offset"] for s in records["slots"]],
                         [n * 512 for n in (176, 182, 188, 194, 200)])
        self.assertEqual([s["nonzero_sample_words"] for s in records["slots"]], [729, 0, 0, 0, 0])
        self.assertEqual([s["header_le32"] for s in records["slots"]], [0x1BEEF, 0, 0, 0, 0])
        for slot in records["slots"]:
            start = slot["offset"]
            words = struct.unpack_from("<729I", data, start + 4)
            self.assertLessEqual(max(words), 0x3FFFF)
            self.assertEqual(data[start + 2920:start + 3070], bytes(150))
        self.assertEqual(struct.unpack_from("<I", data, 178 * 512 + 508)[0], 0x3FECD)
        self.assertEqual(struct.unpack_from("<I", data, 180 * 512 + 508)[0], 0x3F880)

    def test_mode4_update_copy_widths_follow_code(self):
        widths = probe.update_copy_sizes(self.program)
        self.assertEqual(set(widths), {*range(54, 64), *range(120, 252)})
        self.assertEqual(list(widths.values()).count(510), 84)
        self.assertEqual(list(widths.values()).count(512), 58)
        self.assertEqual(sum(widths.values()), 72536)
        checked = {word_index // 256 for word_index, _ in self.rows}
        for pg, width in widths.items():
            self.assertEqual(width, 510 if pg in checked else 512, pg)

    def test_serial_display_tables_join_three_partitions(self):
        tables = probe.display_tables(self.program, self.parts, probe.area_transfers(self.program))
        for output, offset, channel, counts in (
            ("LCD", 0xCA2560, 6, {"eep_fix": 86, "eep_ow_a": 5, "eep_adj": 4}),
            ("EVF", 0xCA2A98, 4, {"eep_fix": 181, "eep_ow_a": 3}),
        ):
            table = tables[output]
            self.assertEqual(table["counts_by_source"], counts)
            self.assertEqual(table["channel"], channel)
            self.assertEqual(table["controller_base"], 0x7F040000 + 0x1000 * channel)
            self.assertEqual(table["pointer_table_program_offset"], offset)
            fields = table["halfwords_in_order"]
            for i, field in enumerate(fields):
                address = struct.unpack_from("<I", self.program, offset + 4 * i)[0]
                expected = struct.unpack_from("<H", self.program, address - probe.PROGRAM_BASE)[0]
                self.assertEqual(field["value_le16"], expected)
            self.assertEqual(struct.unpack_from("<I", self.program, offset + 4 * len(fields))[0], 0)
        self.assertEqual([f["offset"] for f in tables["LCD"]["halfwords_in_order"]
                          if f["partition"] == "eep_adj"], list(range(0x19868, 0x19870, 2)))

    def test_fix_preservation_bits_link_to_named_objects(self):
        fix_base = probe.area_transfers(self.program)["eep_fix"]["read_buffer"]
        rules = probe.fix_preservation_rules(self.program, fix_base)
        expected = (("history", 0, 262144, 0x40E60000), ("fileinfo", 1, 917504, 0x42560000),
                    ("ninsho_db", 2, 655360, 0x42640000), ("wifi_info", 3, 131072, 0x42720000),
                    ("menu_save", 5, 131072, 0x42740000))
        self.assertEqual([(name, r["skip_if_bit_set"], r["required_bytes"], r["logical_storage"])
                          for name, r in rules.items()], list(expected))
        self.assertEqual({r["mask_offset"] for r in rules.values()}, {0x18018})
        self.assertEqual(probe.literal(self.program, 0x28CEA8) + 8 - fix_base, 0x18008)

    def test_cli_layout_and_comparator_call_sites(self):
        cmd = [sys.executable, "-B", str(Path(probe.__file__))]
        result = json.loads(subprocess.run(cmd, check=True, capture_output=True, timeout=30).stdout)
        self.assertEqual(result["source"]["verified_plaintext_segments"], 12)
        self.assertEqual(result["selection"]["ow"]["selected"], "A")
        self.assertEqual(result["selection"]["act"]["selected"], "A")
        self.assertEqual(result["selection"]["act"]["first_two_status_words_a_b"], [[0, 0], [0, 0]])
        labels = result["name_comparisons"]
        self.assertEqual([len(labels[n]["uses"]) for n in probe.EEP], [2, 2, 1, 1, 1, 1])
        self.assertEqual(labels["eep_act_a"]["uses"][0], {"adr": 0x28D2FC, "blx": 0x28D300})
        self.assertEqual(result["fix_usbcharge_comparison_mode"], 0)
        self.assertEqual(result["fix_preservation_mask"], 0)
        self.assertEqual(list(result["fix_identifiers"].values()), ["Panasonic", "DC-S1", "S1___"])
        self.assertEqual(len(result["adj_populated_halfwords"]), 133)
        for name in probe.EEP:
            data = self.parts[name]
            layout = result["layout"][name]
            spans = layout["nonzero_byte_ranges"]
            self.assertEqual(sum(hi - lo for lo, hi in spans), layout["nonzero_bytes"])
            rebuilt = bytearray(len(data))
            for lo, hi in spans:
                self.assertTrue(all(data[lo:hi]))
                rebuilt[lo:hi] = data[lo:hi]
            self.assertEqual(rebuilt, data)
        for name, nz, bodies in (("eep_ow_a", 5578, 33), ("eep_ow_b", 5578, 33),
                                 ("eep_adj", 234, 13), ("eep_fix", 31665, 155)):
            self.assertEqual(result["layout"][name]["nonzero_bytes"], nz)
            self.assertEqual(len(result["layout"][name]["pages_with_nonzero_first_510"]), bodies)
        self.assertEqual(result["overlays"]["postboot2"]["non_ff_extent"], 28)
        self.assertEqual(result["overlays"]["postboot4"]["non_ff_extent"], 28)

    def test_native_instructions_in_qemu(self):
        try:
            qemu = hle.find_qemu()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        if not all(shutil.which(x) for x in ("arm-none-eabi-as", "arm-none-eabi-ld")):
            self.skipTest("ARM binutils required for the guest harness")
        # Only comparison, selection and its RAM-copy helper run. The host
        # result contains return values, choice flags and one selector word.
        prog = self.program
        base = probe.PROGRAM_BASE
        bad = bytearray(self.parts["eep_ow_a"])
        bad[-1] ^= 1
        fragments = [
            (base + lo, prog[lo:hi]) for lo, hi in (
                (0x489D2C, 0x489DA2), (0x489E3A, 0x489EE4),
                (0x39B620, 0x39B6A0),
                (0x48A0F4, 0x48A168), (self.table, self.table + 792))
        ]
        fragments.extend(((0x150000, self.parts["eep_ow_a"]), (0x170000, self.parts["eep_ow_b"]),
                          (0x1D0000, self.parts["eep_act_a"][:512] + self.parts["eep_act_b"][:512]),
                          (0x200000, bad)))
        asm = """
.syntax unified
.cpu cortex-a7
.arm
.global _start
_start:
    ldr sp, =0xe0000
    ldr r8, =0x7000
    ldr r7, =0x5b9e3b
    ldr r0, =0x150000
    blx r7
    str r0, [r8], #4
    ldr r0, =0x170000
    blx r7
    str r0, [r8], #4
    ldr r0, =0x200000
    blx r7
    str r0, [r8], #4
    bl select_ow
    ldr r7, =0x5b9d2d
    blx r7
    ldr r1, =0x26d1804
    ldrb r0, [r1, #2]
    str r0, [r8], #4
    ldr r1, =0x165c16
    ldrh r0, [r1]
    str r0, [r8], #4
    bl select_ow               @ both valid, the preceding A choice inverted its word
    mov r0, #0
    ldr r1, =0x1501fe
    strh r0, [r1]              @ RAM read fault in A, B remains intact
    bl select_ow
    mov r0, #0
    ldr r1, =0x1701fe
    strh r0, [r1]              @ A has been copied back, B now fails
    bl select_ow
    mov r0, #0
    ldr r1, =0x1501fe
    strh r0, [r1]              @ neither input validates
    bl select_ow
    bl select_act              @ A choice above inverted its selector word
    ldr r1, =0x1d01fe
    mov r0, #0
    strh r0, [r1]              @ only B is valid
    bl select_act
    ldr r1, =0x1d03fe
    mov r0, #0
    strh r0, [r1]              @ previous B choice restored A, only A is valid
    bl select_act
    b finished
select_ow:
    push {r4, lr}
    ldr r4, =0x5b9e61
    blx r4
    str r0, [r8], #4
    ldr r1, =0x26d1804
    ldrb r0, [r1]
    str r0, [r8], #4
    pop {r4, pc}
select_act:
    push {r4, lr}
    ldr r4, =0x5b9d2d
    blx r4
    ldr r1, =0x26d1804
    ldrb r0, [r1, #2]
    str r0, [r8], #4
    ldr r0, [r1, #12]
    str r0, [r8], #4
    pop {r4, pc}
finished:
""" + hle.write_result(0x7000, 84)
        with TemporaryDirectory() as work, ExitStack() as stack:
            files, fds = [], []
            for address, blob in fragments:
                stream = stack.enter_context(os.fdopen(os.memfd_create("eep-read"), "w+b"))
                stream.write(blob)
                stream.flush()
                fd = stream.fileno()
                fds.append(fd)
                files.append((f"/proc/self/fd/{fd}", address))
            options = {"cwd": Path(work), "check": True, "pass_fds": tuple(fds),
                       "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL}
            pcs = (0x5B9E3A, 0x5B9E52, 0x5B9E5C, 0x5B9E60, 0x5B9D2C, 0x5B9D8E, 0x4CB624)
            result = hle._guest(qemu, options, asm, 0x8000, "64M", files, pcs, 20)
        self.assertEqual(struct.unpack("<21I", result),
                         (1, 1, 0, 0, 0xAA, 0xAA, 0xFFFF, 0, 0xBB, 0, 0xBB, 0, 0xAA, 1, 0xAA,
                          0xBB, 0, 0xBB, 1, 0xAA, 1))


if __name__ == "__main__":
    unittest.main()
