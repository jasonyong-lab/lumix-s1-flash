"""MC892 V2.40 integration checks and bounded synthetic parser cases."""

import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import unittest

import s1_assets_fpga_probe as probe
from test_re_abi_coproc import contains_key


ROOT = Path(__file__).resolve().parents[2]
REVIEW_FILES = (
    ROOT / "research/probes/s1_assets_fpga_probe.py",
    ROOT / "research/probes/test_re_assets_fpga.py",
    ROOT / "docs/re-mc892-assets-fpga.md",
)


def modified(data, offset, replacement):
    return data[:offset] + replacement + data[offset + len(replacement) :]


class OfficialFirmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parts, index, identity = probe.read_stock(
            probe.stock.default_firmware(), probe.stock.DEFAULT_KEY_FILE
        )
        cls.report = probe.analyze(cls.parts, index, identity)

    def test_53_descriptors_and_readers(self):
        r = self.report
        self.assertEqual(
            r["target"]["member_sha256"], "1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd"
        )
        self.assertEqual(r["target"]["payload_crc32"], "48830b6a")
        self.assertEqual(r["target"]["plaintext_sha256_verified"], 53)
        parts = r["partitions"]
        self.assertEqual([p["index"] for p in parts], list(range(53)))
        self.assertEqual(sum(p["flag"] == 3 for p in parts), 46)
        self.assertTrue(all(p["host_descriptor_offset"] == 0x2EC + 92 * i for i, p in enumerate(parts)))
        self.assertEqual(parts[4]["p14"], parts[5]["p14"])
        self.assertEqual(sum("sector_consumer" in p for p in parts), 48)
        self.assertEqual(
            [(parts[i]["sector_consumer"]["first"], parts[i]["sector_consumer"]["count"]) for i in (38, 39)],
            [(0x1D500, 0x200), (0x1D700, 0x80)],
        )
        for p in parts[4:]:
            self.assertEqual(p["storage_sector"] * 512, p["p14"] - 0x1240000)
        self.assertEqual(
            [x["destination"] for x in r["host"]["overlays"]],
            [0xF50000, 0x13D0000, 0x13F0000, 0x1BD0000, 0x1BF0000],
        )

    def test_published_index_matches_all_official_descriptors(self):
        doc = REVIEW_FILES[2].read_text(encoding="utf-8")
        table = doc.split("## 全部 53 个官方分区", 1)[1]
        rows = re.findall(
            r"^\| (\d\d) \| `([a-z0-9_]+)` \| ([\d,]+) \| ([0-9a-f]{8}) \| (.+?) \| (.+?) \|$", table, re.M
        )
        published = [
            (int(i), name, int(size.replace(",", "")), int(p14, 16))
            for i, name, size, p14, structure, consumer in rows
        ]
        expected = [(r["index"], r["name"], r["size"], r["p14"]) for r in self.report["partitions"]]
        self.assertEqual(published, expected)

    def test_cli_and_deliverables_contain_no_key_material(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(REVIEW_FILES[0])], cwd=ROOT, capture_output=True, check=False
        )
        key = probe.upd.read_key(probe.stock.DEFAULT_KEY_FILE)
        decimal = json.dumps(list(key), separators=(",", ":")).encode("ascii")
        outputs = [(path.name, path.read_bytes()) for path in REVIEW_FILES]
        outputs.extend((("stdout", proc.stdout), ("stderr", proc.stderr)))
        for label, data in outputs:
            with self.subTest(surface=label):
                # Never use byte diffs or the key itself in assertion messages.
                self.assertFalse(
                    contains_key(data, key, key.hex().encode("ascii")) or decimal in data,
                    "private key material detected",
                )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(len(proc.stderr), 0)
        review = REVIEW_FILES[2].read_text(encoding="utf-8").split("## 交付复核", 1)[1]
        self.assertIn(f"{len(proc.stdout):,} B JSON", review)
        self.assertIn(hashlib.sha256(proc.stdout).hexdigest(), review)
        actual = json.loads(proc.stdout)
        self.assertEqual(actual["coverage"], self.report["coverage"])
        self.assertEqual(actual["partitions"], self.report["partitions"])

    def test_music_tracks_and_beep_table(self):
        r = self.report
        tracks = r["music"]["tracks"]
        self.assertEqual(
            (r["music"]["source_rate_hz"], r["music"]["output_rate_hz"], r["music"]["channels"]),
            (16000, 48000, 1),
        )
        self.assertEqual([t["duration_s"] for t in tracks], [60, 48, 42, 56])
        self.assertEqual([t["start"] for t in tracks], [0, 0x100000, 0x1C0000, 0x280000])
        self.assertEqual([t["length"] for t in tracks], [960000, 768000, 672000, 896000])
        self.assertEqual([b - a for a, b in (t["zero_padding"] for t in tracks)], [88576, 18432, 114432, 21504])
        self.assertEqual(r["host"]["beep_table"], dict(part="program", offset=0xA3FE80, count=27, stride=32))

    def test_fdl_geometry(self):
        r = self.report["osdover"]
        fonts = r["fonts"]
        self.assertEqual([x["glyph_count"] for x in fonts], [699, 13170, 726, 183, 21107, 11267, 6957])
        self.assertEqual([len(x["ranges"]) for x in fonts], [23, 3711, 69, 4, 75, 2, 4135])
        self.assertEqual(
            [[d["count"] for d in x["auxiliary_directories"]] for x in fonts],
            [[0, 0], [432, 6242], [0, 0], [0, 0], [444, 9184], [25, 1795], [454, 0]],
        )
        self.assertEqual([len(x["trailer"]["extension_blocks"]) for x in fonts], [1, 0, 7, 2, 0, 0, 0])
        self.assertEqual([len(x["trailer"]["info_fields"]) for x in fonts], [0, 0, 7, 0, 0, 0, 7])
        self.assertEqual(sum(f["glyph_count"] for f in fonts), 54109)
        self.assertIn([0x4E00, 0x9FA5, 67], fonts[4]["ranges"])
        for f in fonts:
            self.assertEqual(sum(hi - lo + 1 for lo, hi, _ in f["ranges"]), f["glyph_count"])
            a, b = f["offset24_table"]
            self.assertEqual(b - a, 3 * (f["glyph_count"] + 1))
        self.assertEqual(r["ff_tail"], [0x935EE0, 0x980000])

    def test_language_dispatch_and_external_strings(self):
        r = self.report["osdover"]
        self.assertEqual(r["pointer_table"], [0x2F2254, 0x45020C])
        rows = r["languages"]
        self.assertEqual(len(rows), 29)
        self.assertEqual(
            [x["physical_slot"] for x in rows],
            [
                0,
                1,
                2,
                3,
                4,
                5,
                6,
                7,
                8,
                9,
                10,
                11,
                12,
                14,
                13,
                15,
                16,
                18,
                19,
                20,
                21,
                22,
                23,
                17,
                24,
                25,
                26,
                27,
                28,
            ],
        )
        self.assertTrue(
            all(
                (x["local_references"], x["postboot1_references"], len(x["pointers"])) == (3387, 8971, 12358)
                for x in rows
            )
        )
        self.assertEqual(rows[1]["examples"][29], "Slide Show")
        self.assertEqual(rows[6]["examples"][0], "曝光补偿")
        self.assertEqual(
            [(x["language_id"], x["other_pool"]) for x in rows if x["other_pool"]], [(28, [[3437, 0x514F04]])]
        )

    def test_osd_indices_and_resources(self):
        r = self.report["osddata"]
        a, b = (set(q["record_starts"]) for q in r["indices"])
        self.assertEqual((len(a), len(b), len(a | b), a & b), (8335, 651, 8985, {0x185910}))
        self.assertEqual([q["count"] for q in r["indices"]], [9361, 1009])
        self.assertEqual(r["type_counts"], {2: 1778, 3: 1, 4: 4, 6: 3, 7: 619, 9: 90, 10: 510, 11: 5980})
        records = {q["start"]: q for q in r["records"]}
        self.assertEqual(
            records[0x2B5AC]["decoded_sha256"],
            "785283216c96aff9594eb8c89e0d13c545d051be3d676abbdbac48e77e104295",
        )
        self.assertEqual(
            records[0x80C48]["decoded_sha256"],
            "c845f5cf723284fcafc1fc661b06d28469d2734a59e6ed34732c477a2cfadd83",
        )
        self.assertEqual(
            records[0x11BABC]["decoded_sha256"],
            "8dc5930036719c1ad16e173a50c41c7290b44b94af315ef452ecec904ac161bf",
        )
        self.assertEqual(sum(q.get("layers", 0) for q in records.values()), 9140)
        self.assertEqual(
            sum(
                "stop_count" in layer
                for record in records.values()
                for layer in record.get("layer_records", [])
            ),
            852,
        )
        self.assertEqual(r["terminal_header"], [0x9C35C0, 0x9C35CC])
        self.assertEqual(r["ff_tail"], [0x9D35D4, 0x9E0000])

    def test_factory_plane(self):
        r = self.report["koutei_kao"]
        self.assertEqual(
            (r["width"], r["height"], r["stride"], r["plane_offset"], r["type_word"]), (320, 240, 320, 512, 3)
        )
        self.assertEqual(r["plane_sha256"], "b393559d57a19a79411eb384072d0554cd7e04e38e638691a9698a8f94eb7e5a")
        self.assertEqual(r["occupied_levels"], 256)
        self.assertEqual(r["ff_tail"], [0x12E00, 0x1C000])

    def test_fpga_all_frames_and_crcs(self):
        r = self.report["lns_fpga"]
        self.assertEqual((r["device_id"], r["revision_word"], r["sync"]), (0x012B4043, 0x1006, 0x15A))
        self.assertEqual(r["bitstream"], [16, 0x9320])
        self.assertEqual(len(r["frames"]), 623)
        self.assertTrue(all(a[1] == b[0] for a, b in zip(r["frames"], r["frames"][1:])))
        self.assertEqual(r["compressed_frames"], [0x18C, 0x92F3])
        self.assertEqual(
            r["expanded_sha256"], "33051c03bec2a127eaa107b5fb2378961e8042ff4d474a8925e7016dc9a8ac3a"
        )
        self.assertEqual((r["frame_crc16"], r["usercode_crc16"], r["metadata_crc16"]), (0x4981, 0xB1D6, 0xCD6B))
        self.assertEqual(r["usercode"], 0)
        self.assertIsNone(r["feature_row_value"])

    def test_stock_host_download_and_runtime_lens_window(self):
        fpga = self.report["lns_fpga"]
        driver = fpga["host_driver"]
        self.assertEqual((driver["storage_address"], driver["stream_size"], driver["chunk_bytes"]),
                         (0x43A60000, 0x9310, 16))
        self.assertEqual((driver["channel"], driver["controller_table_offset"], driver["controller"],
                          driver["address_byte"]), (1, 0x6AAF0C, 0x7F058100, 0x80))
        self.assertEqual((driver["control_status_offset"], driver["data_offset"]), (4, 12))
        self.assertEqual(fpga["efb_configurations"][0]["selector"], 0x40)
        self.assertEqual((driver["window_base"], driver["gpio"]), (0x70500000, 0x7F086000))
        self.assertEqual(driver["receive"], {"offset": 6, "halfwords": 9})
        self.assertEqual(driver["transmit"], {"offset": 0x18, "halfwords": 8})
        self.assertEqual((driver["version_offset"], driver["buffer_offsets"], driver["buffer_max_halfwords"]),
                         (0x3E, [0x40, 0x80], 32))
        self.assertEqual((driver["lens_test"], driver["contact_protocol"]), ("NOT_RUN", "UNKNOWN"))
        program = self.parts["program"]
        for offset in (0x46C39E, 0x6AAF10, 0x2365D4, 0x1D0800):
            with self.subTest(offset=offset), self.assertRaises(probe.FormatError):
                probe.lens_driver(modified(program, offset, bytes([program[offset] ^ 1])), 0x43A60000, 0x9310)

    def test_retail_lens_directory_address_contains_usbcharge(self):
        row = self.report["lens_directory"]
        part = self.report["partitions"][37]
        self.assertEqual((row["storage_address"], part["storage_address"]), (0x43A80000, 0x43A80000))
        self.assertEqual((row["header_source_offset"], row["bulk_source_offset"]), (0x25752E, 0x257892))
        self.assertEqual(part["source_operand"][:2], ["program", 0x28D804])
        self.assertEqual((row["part"], row["observed_magic"], self.parts["usbcharge"][:10]),
                         ("usbcharge", "USBCHARGE", b"USBCHARGE\0"))
        self.assertEqual(row["sha256"], hashlib.sha256(self.parts["usbcharge"]).hexdigest())
        self.assertFalse(row["directory_present"])
        self.assertIsNone(row["directory"])
        self.assertEqual(row["online_lens_list"], "UNKNOWN")
        with self.assertRaisesRegex(probe.FormatError, "SOF"):
            probe.parse_lens_directory(self.parts["usbcharge"])

    def test_stock_efb_master_i2c1_fields_and_crc_extents(self):
        r = self.report["lns_fpga"]
        record, = r["efb_configurations"]
        self.assertEqual((record["offset"], record["end"], record["selector"], record["length"]),
                         (0x92FD, 0x9306, 0x40, 5))
        self.assertEqual(record["interface"], "EFB master I2C1")
        self.assertEqual(record["registers"], {"CR": 0x80, "CMDR": 4, "BR0": 16, "BR1": 0, "TXDR": 0})
        self.assertEqual((record["i2c_enabled"], record["clock_stretch_disabled"], record["prescale"]), (True, True, 16))
        self.assertEqual((r["frame_crc_spans"], r["usercode_crc_span"], r["metadata_crc_span"]),
                         ([[0x164, 0x180], [0x184, 0x92F3]], [0x92FD, 0x930E], [0x15A, 0x9320]))
        sample = self.parts["lns_fpga"]
        self.assertEqual(probe.crc16(sample[0x92FD:0x9310]), 0)
        self.assertEqual(probe.crc16(sample[0x15A:0x9320]), 0xD6B3)
        self.assertEqual(r["ctrl0_bit30"], "UNKNOWN")

        # Insert a synthetic unknown variant and rebuild the two affected CRCs.
        added = bytes.fromhex("72 80 40 02 aa bb")
        extended = sample[:0x9306]+added+sample[0x9306:0x9320]
        extended = modified(extended, 12, struct.pack("<I", len(extended)-16))
        user_crc = 0x930E+len(added)
        extended = modified(extended, user_crc, probe.crc16(extended[0x92FD:user_crc]).to_bytes(2, "big"))
        diamond = f"{probe.crc16(extended[0x15A:]):016b}"[::-1]
        extended = extended.replace(b"Bitstream CRC: 0xCD6B", f"Bitstream CRC: 0x{int(diamond, 2):04X}".encode(), 1)
        reports = probe.fpga(extended)["efb_configurations"]
        self.assertEqual(reports[0], record)
        self.assertEqual((reports[1]["offset"], reports[1]["end"], reports[1]["interface"]),
                         (0x9306, 0x930C, "UNKNOWN"))

    def test_each_stock_efb_record_octet_bit_flip_is_rejected(self):
        sample = self.parts["lns_fpga"]
        for offset in range(0x92FD, 0x9306):
            with self.subTest(offset=offset), self.assertRaises(probe.FormatError):
                probe.fpga(modified(sample, offset, bytes([sample[offset] ^ 1])))

    def test_every_sleep_byte_and_wake_writer(self):
        r = self.report["dram_sleep"]
        self.assertEqual((r["code_bytes"], r["literal_table_bytes"], r["ff_bytes"]), (3918, 350, 1876))
        self.assertEqual((r["instruction_count"], len(r["functions"])), (1269, 83))
        regions = r["regions"]
        self.assertEqual((regions[0]["start"], regions[-1]["end"]), (0, 6144))
        self.assertTrue(all(a["end"] == b["start"] for a, b in zip(regions, regions[1:])))
        self.assertIn([0xFD8, "b", 0xA48], r["branches"])
        self.assertIn(0x7F081000, [v for _, v in r["pc_literal_reads"].values()])
        flag = self.report["host"]["disassembly"]["loader2"]["flag_store"]["instructions"]
        self.assertIn([0x1920, "strb", "r0, [r1]"], flag)

    def test_nine_persistent_and_stub_partitions(self):
        stubs = self.report["stubs"]
        self.assertEqual(set(stubs), set(probe.STUBS))
        self.assertEqual(stubs["storage"]["size"], 0)
        for name in ("postboot2", "postboot4"):
            self.assertEqual(stubs[name]["ff_bytes"], 131044)
            self.assertEqual(stubs[name]["header"]["paired_span_bytes"], 0)
        for name, fill in (
            ("history", 0),
            ("fileinfo", 255),
            ("ninsho_db", 0),
            ("avchd_info", 0),
            ("wifi_info", 0),
            ("menu_save", 255),
        ):
            self.assertEqual(stubs[name]["fill"], fill)
            self.assertEqual(stubs[name]["ff_bytes" if fill else "zero_bytes"], stubs[name]["size"])
        handles = {h["part"]: h for h in self.report["host"]["object_handles"]}
        self.assertEqual(handles["avchd_info"]["host_capacity"], 0x20000)
        self.assertEqual(handles["avchd_info"]["address"], 0x42700000)
        self.assertEqual(stubs["wifi_info"]["computed_crc32"], 0x8B2A7AE8)
        self.assertFalse(stubs["wifi_info"]["runtime_crc_matches"])

    def test_extracted_menu_xml(self):
        r = self.report["rootfs"]
        self.assertEqual([r[n]["regular_paths_scanned"] for n in ("rootfs1", "rootfs2")], [181, 391])
        self.assertEqual(r["rootfs1"]["menu_xml"]["tags"]["item"], 732)
        self.assertEqual(r["rootfs1"]["menu_xml"]["tags"]["title"], 2889)

    def test_corrupted_real_fpga_fields(self):
        f = self.parts["lns_fpga"]
        for at in (0, 12, 0x15D, 0x18B, 0x92F3, 0x930E, 0x9318, 0x9320):
            with self.subTest(offset=at), self.assertRaises(ValueError):
                probe.fpga(modified(f, at, bytes([f[at] ^ 1])))
        with self.assertRaisesRegex(ValueError, "metadata"):
            probe.fpga(f.replace(b"Part: ", b"Name: ", 1))

    def test_corrupted_real_directories(self):
        f = self.parts["osdover"]
        with self.assertRaisesRegex(ValueError, "pointer range"):
            probe.languages(modified(f, 0x2F2254, b"\x01\x00\x00\x00"), self.parts["postboot1"])
        with self.assertRaisesRegex(ValueError, "table bounds"):
            probe.osddata(self.parts["osddata"], modified(self.parts["postboot1"], 0x26B544, b"\0" * 4))
        first = self.report["osdover"]["fonts"][0]
        with self.assertRaisesRegex(ValueError, "glyph-ID"):
            probe.font(modified(f, first["cmap"] + 26, b"\x01\0"), 0, first["end"])
        with self.assertRaisesRegex(ValueError, "FDL auxiliary directory size"):
            probe.font(modified(f, 0x18, b"\x01"), 0, first["end"])
        with self.assertRaisesRegex(ValueError, "FDL extension"):
            probe.font(modified(f, 0x3A, b"\x55"), 0, first["end"])

    def test_corrupted_location_and_padding(self):
        p = self.parts
        address = self.report["partitions"][18]["storage_address"]
        with self.assertRaisesRegex(ValueError, "fill bytes"):
            probe.music(modified(p["music"], 960000, b"\x80"), p["postboot3"], address, p["program"])
        with self.assertRaisesRegex(ValueError, "interpolation divisor"):
            probe.bgm_rate(modified(p["program"], 0x2A3F2A, b"\x02"))
        with self.assertRaisesRegex(ValueError, "fill bytes"):
            probe.sleep_code(modified(p["dram_sleep"], 0x10AC, b"\0"))
        for name in ("avchd_info", "fileinfo", "postboot2"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "fill bytes"):
                probe.stub_report({**p, name: modified(p[name], 30, b"\x24")}, self.report["host"])


class SyntheticInputs(unittest.TestCase):
    @staticmethod
    def lens_sample():
        header = bytearray(60)
        header[:20] = b"LEICA-LENS-FILE-SOF:"
        struct.pack_into(">H", header, 20, 0x1234)
        struct.pack_into(">H", header, 58, 2)
        fixture = header + bytes.fromhex("1234 02 5678 9a 0000012a 00000009 cbf43926"
                                         "abcd 01 cafe 07 00000151 00000003 352441c2")
        fixture += b"LEICA-LENS-FILE-EOH:"
        fixture += bytes(0x12A - len(fixture)) + b"123456789"
        fixture += bytes(0x151 - len(fixture)) + b"abc"
        return bytes(fixture)

    def test_lens_disk_to_memory_endianness_crc_and_relocation(self):
        data = self.lens_sample()
        report = probe.parse_lens_directory(data, buffer_base=0x10000000)
        self.assertEqual((report["header_bytes"], report["disk_stride"], report["memory_stride"],
                          report["count"], report["trailer_offset"], report["directory_end"]), (60, 18, 36, 2, 96, 116))
        self.assertEqual(report["header_halfwords"], {"0x14": 0x1234, "0x34": 0, "0x38": 0, "0x3a": 2})
        first, second = report["entries"]
        self.assertEqual((first["disk_offset"], second["disk_offset"], first["object_offset"], second["object_offset"]),
                         (60, 78, 76, 112))
        record = bytes.fromhex(first["memory_hex"])
        self.assertEqual(record[:19], bytes.fromhex("00 3412 02 7856 9a 2a010000 09000000 2639f4cb"))
        self.assertEqual(record[19:32], bytes(13))
        self.assertEqual(record[32:], bytes.fromhex("2a010010"))
        self.assertEqual((second["payload_offset"], second["length"], second["crc32"], second["data_pointer"]),
                         (0x151, 3, 0x352441C2, 0x10000151))
        annotated = modified(data, 116, b"CABRIOLET\0" + bytes.fromhex("0001 0001 03 09"))
        records = probe.parse_lens_directory(annotated)["entries"]
        self.assertEqual(bytes.fromhex(records[0]["memory_hex"])[0], 0)
        self.assertEqual(bytes.fromhex(records[1]["memory_hex"]), b"\x01" + bytes.fromhex(
            "cdab 01 feca 07 51010000 03000000 c2412435") + b"CABRIOLET\0\x03\x09\0" + bytes.fromhex("51010000"))

    def test_lens_directory_rejects_truncation_offsets_markers_and_crc(self):
        data = self.lens_sample()
        for end in (0, 19, 59, 60, 77, 95, 96, 115, 0x12A, 0x153):
            with self.subTest(end=end), self.assertRaises(probe.FormatError):
                probe.parse_lens_directory(data[:end])
        for off, value in (
                (0, b"X"), (96, b"X"), (58, b"\x02\0"), (66, bytes.fromhex("2a010000")),
                (66, bytes.fromhex("00000073")), (70, bytes.fromhex("ffffffff")),
                (74, bytes.fromhex("2639f4cb")), (0x12A, b"X"),
                (116, b"CABRIOLET\0" + bytes.fromhex("ffff")),
                (116, b"CABRIOLET\0" + bytes.fromhex("0001 0002 0000"))):
            with self.subTest(offset=off), self.assertRaises(probe.FormatError):
                probe.parse_lens_directory(modified(data, off, value))
        with self.assertRaisesRegex(probe.FormatError, "pointer overflow"):
            probe.parse_lens_directory(data, buffer_base=0xFFFFFF00)

    def test_lens_directory_empty_and_full_memory_slot_capacity(self):
        for count in (0, 256, 257):
            header = b"LEICA-LENS-FILE-SOF:" + bytes(38) + count.to_bytes(2, "big")
            data = header + bytes(count * 18) + b"LEICA-LENS-FILE-EOH:"
            if count == 257:
                with self.assertRaisesRegex(probe.FormatError, "memory slots"):
                    probe.parse_lens_directory(data)
            else:
                result = probe.parse_lens_directory(data)
                self.assertEqual(len(result["entries"]), count)
                self.assertEqual(result["directory_end"], len(data))

    def test_standalone_lens_directory_cli(self):
        with os.fdopen(os.memfd_create("synthetic-lens"), "wb") as stream:
            stream.write(self.lens_sample())
            stream.flush()
            fd = stream.fileno()
            result = subprocess.run([sys.executable, "-B", str(REVIEW_FILES[0]), "--lens-directory",
                                     f"/proc/self/fd/{fd}"], pass_fds=(fd,), capture_output=True, check=True)
        self.assertEqual(result.stderr, b"")
        parsed = json.loads(result.stdout)
        self.assertEqual(parsed, probe.parse_lens_directory(self.lens_sample()))

    def test_efb_records_are_length_delimited(self):
        first = bytes.fromhex("72 10 40 05 80 04 10 00 00")
        second = bytes.fromhex("72 80 ff 02 00 72")
        buffer = b"x"+first+second+b"end"
        a = probe.efb_record(buffer, 1)
        b = probe.efb_record(buffer, a["end"], len(buffer)-3)
        self.assertEqual((a["length"], b["length"], b["end"]), (5, 2, len(buffer)-3))
        self.assertEqual((b["payload"], b["interface"], b["registers"]), ("0072", "UNKNOWN", None))
        unknown = probe.efb_record(bytes.fromhex("72 10 51 05 80 04 10 00 00"), 0)
        flagged = probe.efb_record(bytes.fromhex("72 90 40 05 80 04 10 00 00"), 0)
        self.assertIsNone(unknown["registers"])
        self.assertIsNone(flagged["registers"])
        self.assertEqual(flagged["bit7_variant"], "UNKNOWN")

    def test_efb_record_rejects_every_truncation_and_wrong_opcode(self):
        raw = bytes.fromhex("72 10 40 05 80 04 10 00 00")
        for end in range(len(raw)):
            with self.subTest(end=end), self.assertRaises(probe.FormatError):
                probe.efb_record(raw, 0, end)
        with self.assertRaises(probe.FormatError):
            probe.efb_record(b"\x73"+raw[1:], 0)

    def test_direct_and_indexed_rle(self):
        a, b = b"ABCD", b"WXYZ"
        expected = hashlib.sha256((a + b) * 2).hexdigest()
        self.assertEqual(probe.decode_rle(b"\x02" + a + b + b"\x80\x02", 2, 2), (11, expected))
        self.assertEqual(probe.decode_rle(b"\x02\x00\x01\x80\x02", 2, 2, [a, b]), (5, expected))
        long = b"\xff\x80\x00" + a + b"\x80\xff\x00\x00"
        self.assertEqual(probe.decode_rle(long, 255, 2), (11, hashlib.sha256(a * 510).hexdigest()))

    def test_rle_bounds(self):
        for raw in (b"", b"\x00", b"\x80\x01", b"\x81", b"\x81\x02", b"\x84\0", b"\x7f\x00"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                probe.decode_rle(raw, 1, 1, [b"rgba"])
        with self.assertRaises(ValueError):
            probe.decode_rle(b"\x81\0", 5000, 5000, [b"rgba"])

    def test_offset_rows(self):
        raw = bytes.fromhex("040009000301020300830400")
        self.assertEqual(probe.row_runs(raw, 3, 2), (12, hashlib.sha256(bytes([1, 2, 3, 4, 4, 4])).hexdigest()))
        for at, value in ((0, 5), (2, 8), (4, 4), (8, 1)):
            with self.subTest(at=at), self.assertRaises(ValueError):
                probe.row_runs(modified(raw, at, bytes([value])), 3, 2)

    def test_dyc_and_empty_resources(self):
        img = struct.pack("<4sIIHH4I", b"DYC0", 256, 3, 2, 2, 32, 4, 32, 2) + bytes(range(4)) + b"\xff" * 4
        self.assertEqual(probe.dyc(img)["plane_bytes"], 4)
        for at in (0, 13, 16, 20, 24, 28, 39):
            with self.subTest(at=at), self.assertRaises(ValueError):
                probe.dyc(modified(img, at, bytes([img[at] ^ 1])))
        empty = struct.pack("<3I", 3, 0, 0)
        self.assertEqual(probe.resource(empty, 0, 12)["type"], 3)
        with self.assertRaises(ValueError):
            probe.resource(modified(empty, 4, b"\x01"), 0, 12)

    def test_packed_width_and_vector_bounds(self):
        raw = struct.pack("<2H2I", 2, 9, 2, probe.OSD + 12) + b"\xff\x80" * 2
        self.assertEqual(probe.resource(raw, 0, len(raw))["stride"], 2)
        with self.assertRaises(ValueError):
            probe.resource(raw[:-1], 0, len(raw) - 1)
        fake = struct.pack("<2H3I", 11, 1, 1, 1, probe.OSD + 16) + struct.pack("<I", probe.OSD + 24)
        with self.assertRaisesRegex(ValueError, "layer descriptor"):
            probe.resource(fake, 0, len(fake))

    def test_literal_and_checksum_vectors(self):
        block = struct.pack("<HHI", 0x4800, 0, 0xAABBCCDD)
        self.assertEqual(probe.literal(block, 0), (4, 0xAABBCCDD))
        with self.assertRaises(ValueError):
            probe.literal(block, 2)
        self.assertEqual(probe.crc16(b"123456789"), 0xFEE8)
        with self.assertRaises(ValueError):
            probe.sleep_code(b"\xff" * 6143)


if __name__ == "__main__":
    unittest.main()
