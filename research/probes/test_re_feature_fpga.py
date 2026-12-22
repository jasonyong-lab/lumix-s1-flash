"""MC892 P6-G offline regression tests against the unmodified V2.40 image."""

import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import inspect_container as upd
import s1_feature_fpga_re as probe


ROOT = Path(__file__).resolve().parents[2]
FW = Path("/home/user/github-project/lumix/s1/lumix-s1/firmware/S1___V24.zip")
DELIVERABLES = ("research/probes/s1_feature_fpga_re.py", "research/probes/test_re_feature_fpga.py", "docs/re-mc892-feature-gates-fpga.md")


class StockEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory(prefix="mc892-p6g-", dir="/tmp") as directory:
            cls.cli = subprocess.run([sys.executable, "-B", str(ROOT / DELIVERABLES[0]), "--firmware", str(FW), "--json"],
                                     cwd=directory, env={**os.environ, "TMPDIR": directory},
                                     stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
            cls.created_files = tuple(Path(directory).iterdir())
        # Do not include subprocess output in failure details before the leak scan.
        if cls.cli.returncode or cls.cli.stderr:
            raise RuntimeError("real image CLI failed or wrote to stderr")
        cls.report = json.loads(cls.cli.stdout)

    def test_stock_component_and_gate_chain(self):
        source = self.report["source"]
        self.assertEqual((source["model"], source["version"], source["verified_components"]), ("MC892", "2.40", 53))
        self.assertEqual(source["member_sha256"], probe.stock.MEMBER_SHA)
        gates = self.report["feature_gates"]
        activation = gates["activation"]
        self.assertEqual(activation["status"], "DISASM_VERIFIED")
        self.assertEqual(activation["working_page"], 0x1D0000)
        self.assertEqual(activation["activation_mirrors"]["valid_a_b"], [True, True])
        self.assertEqual(activation["activation_mirrors"]["marker_offset"], 510)
        self.assertEqual(activation["marker"], 0x1234)
        self.assertEqual(activation["activation_mirrors"]["first_two_status_words_a_b"], [[0, 0], [0, 0]])
        self.assertEqual(activation["ow_mirrors"]["valid_a_b"], [True, True])
        self.assertEqual(len(activation["postboot1_reads"]), 9)
        self.assertEqual([activation["read_edge_counts"][str(site)] for site in (0x37F3FC, 0x380D12, 0x380D20)],
                         [64, 7, 3])
        self.assertIn([0x51C3F2, "bl", "0x534956"], activation["card_to_work_page"]["call_sites"])
        self.assertIn([0x48A024, "bl", "0x489df6"], activation["deferred_commit"]["call_sites"])
        self.assertEqual(activation["deferred_commit"]["successful_media_write"], "NOT_RUN")
        region = gates["region"]
        self.assertEqual(region["addresses"], [0x165C26, 0x165C28])
        self.assertEqual(region["page"], 174)
        self.assertEqual(region["stock_templates"], {"eep_ow_a": [0, 0x102], "eep_ow_b": [0, 0x102]})
        self.assertEqual(region["body_strap"], {"register": 0x7F082018, "bit": 4, "cached_halfword_address": 0x28D9AB4})

    def test_all_i_templates_and_duration(self):
        video = self.report["feature_gates"]["video"]
        all_i = video["all_i"]
        expected = [int(code, 16) for code in "2F 33 35 3B 3E 41 46 49 4C 84 8A 8C 8F 93 96 9B 9E A1".split()]
        self.assertEqual(all_i["direct_qids"], expected)
        self.assertEqual(all_i["ui_qids"], expected)
        self.assertEqual(all_i["in_templates"], [])
        self.assertEqual(all_i["xml_values"], [])
        self.assertEqual(len(all_i["named_profiles"]), 12)
        self.assertEqual(set(video["templates"]), {"ntsc", "pal", "mixed", "other_clock"})
        self.assertEqual(video["template_union"], 57)
        self.assertEqual(video["remote_xml_distinct_qualities"], 56)
        listed = set().union(*(set(row["qids"]) for row in video["template_selection"]["fallback_auxiliary_lists"].values()))
        self.assertFalse(set(expected) & listed)
        self.assertEqual(video["features"]["open_gate_5952x3968"]["format_ids"], [673])
        self.assertEqual(video["features"]["hdmi_raw_request"]["request_field_offset"], 0x28)
        self.assertEqual(video["features"]["hardware"], "NOT_RUN")
        hist = {"600": 4, "900": 19, "1799": 9, "46980": 184}
        self.assertEqual(video["duration"]["mode3_histograms"], dict(clock_zero=hist, clock_nonzero=hist))
        self.assertEqual(video["duration"]["postboot1_context_field"], 0x19D3C)

    def test_fpga_bit_matrix_commands_and_driver(self):
        fpga, lens = self.report["fpga"], self.report["lens"]
        self.assertEqual(fpga["matrix"]["shape"], [623, 1560])
        self.assertEqual(fpga["matrix"]["expanded_bytes"], 124600)
        self.assertEqual(fpga["matrix"]["nonzero_frames"], 606)
        self.assertEqual(fpga["matrix"]["nonzero_bit_columns"], 1195)
        self.assertEqual(fpga["matrix"]["set_bits"], 51932)
        self.assertEqual(fpga["matrix"]["payload_sha256"],
                         "ac92035ceef18edb3f16177f343096787a2754142be37cc4e2df7dd5113f5766")
        self.assertEqual([row["op"] for row in fpga["commands"]],
                         [0x3B, 0xE2, 2, 0x22, 0x46, 0xB8, 0x72, 0xC2, 0x22, 0x5E])
        self.assertEqual({name: row["value"] for name, row in fpga["crc"].items()},
                         {"frame": 0x4981, "usercode": 0xB1D6, "metadata": 0xCD6B})
        self.assertEqual(fpga["ctrl0_bit30"], {"observed": 1, "vendor_meaning": "UNKNOWN"})
        efb = fpga["efb"]
        self.assertEqual((efb["offset"], efb["end"], efb["bit4_observed"]), (0x92FD, 0x9306, 1))
        self.assertEqual(efb["registers"], {"CR": 0x80, "CMDR": 4, "BR0": 16, "BR1": 0, "TXDR": 0})
        self.assertEqual(efb["command_requests"], [])
        self.assertEqual(efb["i2c_master_clock_divisor"], 64)
        fabric = fpga["fabric"]
        self.assertTrue(fabric["i2c_port_enabled"])
        self.assertFalse(fabric["master_spi_port_bit"])
        self.assertFalse(fabric["slave_spi_port_enabled"])
        self.assertEqual(fabric["tile_type_counts"]["PLC"], {"tiles": 540, "nonzero_tiles": 376, "set_bits": 49332})
        self.assertEqual(sum(row["match"] for row in fabric["routing_examples"]), 5)
        self.assertEqual(lens["driver"]["controller"], 0x7F058100)
        self.assertEqual(lens["configuration_bus"]["address_7bit"], 0x40)
        self.assertEqual(lens["configuration_bus"]["cfg_pages_from_declared_size"], 2353)
        self.assertEqual(lens["cfg_flash_commands"]["read_cfg_page"]["bytes"], "73000001")
        self.assertEqual(lens["driver"]["window_base"], 0x70500000)
        self.assertEqual(lens["handlers_program_offsets"]["2"], 0x339374)
        self.assertEqual(lens["runtime_interface"]["short_tx"]["checksum_seed"], 0x69)
        self.assertEqual(lens["runtime_interface"]["capture"], "NOT_RUN")

    def test_positive_and_negative_scheduler_evidence(self):
        census = self.report["scheduler_census"]
        self.assertEqual(census["partitions_scanned"], 53)
        self.assertEqual(census["freertos_scheduler_partitions"], ["usbcharge"])
        rows = {row["name"]: row for row in census["partitions"]}
        self.assertEqual([r["index"] for r in rows.values()], list(range(53)))
        self.assertEqual([name for name, r in rows.items() if r["thumb_psp_pairs_within_128"]], ["usbcharge"])
        self.assertEqual(rows["usbcharge"]["thumb_psp_pairs_within_128"], [[0xF5D2, 0xF606], [0xF5D2, 0xF61A]])
        self.assertEqual([name for name, r in rows.items() if "FreeRTOS V9.0.0" in r["strings"]], ["postboot1"])
        self.assertEqual(rows["program"]["conclusion"], "THREADX_SMP")
        self.assertEqual(rows["zimage"]["expanded_linux"]["linux"], "3.18.18")
        for name, count in (("rootfs1", 181), ("rootfs2", 391)):
            with self.subTest(partition=name):
                self.assertEqual(rows[name]["expanded_filesystem"]["regular_files"], count)
                self.assertFalse(rows[name]["expanded_filesystem"]["candidates_by_file"])
        self.assertEqual(census["license"]["language_tables_with_both"], 29)
        self.assertEqual(census["license"]["notice_postboot1_offset"], 0x260A30)
        mcu = census["usbcharge"]
        self.assertEqual(mcu["coverage"]["input_bytes"], 68983)
        self.assertEqual(mcu["current_tcb_pointer"], 0x20003B18)
        self.assertEqual(mcu["version"], "V9.0.0")
        self.assertEqual(mcu["vector_copy"]["destination"], 0x20000000)
        self.assertEqual(mcu["identified_entries"]["xTaskIncrementTick"], 0x9F2C)
        self.assertEqual(sum(row["mnemonics_matched"] for row in mcu["panasonic_iar_port_matches"].values()), 50)
        self.assertEqual(mcu["idle_task"], {"name_offset": 0x9E70, "entry_offset": 0xA12A,
                                           "stack_words": 64, "tcb_bytes": 84})
        self.assertEqual([row["value"] for row in mcu["vectors"]], [0x08010201, 0x080101C3, 0x08008FDD])

    def test_no_key_representation_or_named_plaintext_output(self):
        key = upd.read_key(probe.stock.DEFAULT_KEY_FILE)
        representations = (key, key.hex().encode("ascii"), key.hex().upper().encode("ascii"), base64.b64encode(key))
        self.assertEqual(self.created_files, ())
        for name, content in [(name, (ROOT / name).read_bytes()) for name in DELIVERABLES] + [
                ("stdout", self.cli.stdout), ("stderr", self.cli.stderr)]:
            self.assertFalse(any(value in content for value in representations),
                             f"protected data detected in {name}")


class MalformedAndSyntheticTests(unittest.TestCase):
    def test_compressed_frame_cases_and_bounds(self):
        # zero, one-hot bit 5, dictionary entry 2, literal 0xA6, byte alignment.
        bits = "0" + "100101" + "101010" + "1110100110"
        packed = int(bits.ljust(24, "0"), 2).to_bytes(3, "big")
        dictionary = b"\x01\x02\x55\x08\x10\x20\x40\x80"
        self.assertEqual(probe.expand_frame(packed, dictionary, 4), b"\0\x20\x55\xa6")
        for bad in (packed[:-1], packed + b"\0", packed[:-1] + bytes([packed[-1] | 1])):
            with self.assertRaises(ValueError):
                probe.expand_frame(bad, dictionary, 4)
        with self.assertRaises(ValueError):
            probe.tile_bits([0] * 6, 0, 1559, 6, 2)

    def test_efb_length_and_unknown_variants(self):
        record = bytes.fromhex("72 10 40 05 80 04 10 00 00")
        for end in range(len(record)):
            with self.assertRaises(ValueError):
                probe.efb_details(record, 0, end)
        for variant in ("72 90 40 05 80 04 10 00 00", "72 10 99 05 80 04 10 00 00"):
            result = probe.efb_details(bytes.fromhex(variant), 0, 9)
            self.assertIsNone(result["registers"])
            self.assertEqual(result["end"], 9)
        self.assertEqual(probe.efb_details(record + record, 9, 18)["end"], 18)

    def test_mutated_fpga_checksums_rejected(self):
        parts, _, _ = probe.load_firmware(FW)
        valid = parts["lns_fpga"]
        for position in (0x92F3, 0x92FD, 0x930E, 0x9314):
            with self.subTest(position=position):
                damaged = bytearray(valid)
                damaged[position] ^= 1
                with self.assertRaises(ValueError):
                    probe.fpga_report(bytes(damaged))

    def test_synthetic_signature_offsets_and_lens_packing(self):
        data = b"\0\0" + bytes.fromhex("ef f3 09 80 00 bf 80 f3 09 88") + b"pxCurrentTCB\0"
        found = probe.signature_scan(data)
        self.assertEqual(found["strings"]["pxCurrentTCB"], {"ascii": [12]})
        self.assertEqual(found["thumb_psp_pairs_within_128"], [[2, 8]])
        self.assertFalse(probe.signature_scan(b"\xFF" * 512)["strings"])
        rx = [0xAA00 + i for i in range(9)]
        self.assertEqual(probe.lens_rx_frame(rx), bytes(byte for low in range(8) for byte in (low, 0xAA)))
        self.assertEqual(probe.lens_checksum(bytes([3] * 9), 0x69), 0x84)
        with self.assertRaises(ValueError):
            probe.lens_rx_frame(rx[:-1])

    def test_cli_bad_input_has_bounded_error(self):
        result = subprocess.run([sys.executable, "-B", str(ROOT / DELIVERABLES[0]), "--firmware",
                                 "/dev/null"], stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"MC892 analysis failed (ContainerError)\n")


if __name__ == "__main__":
    unittest.main()
