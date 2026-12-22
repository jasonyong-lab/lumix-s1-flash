"""Synthetic parser checks and a complete read-only run on the locally supplied MC892 image."""

from collections import Counter
import hashlib
import json
import struct
import subprocess
import sys
import unittest

import inspect_container
import s1_video_tables as video
from test_re_abi_coproc import contains_key


class SyntheticTables(unittest.TestCase):
    @staticmethod
    def duration(mode, *, rate_code=1, container=0, size=12, aux=0, clock=0, base=0, rate=None):
        row = {"container_code": container, "rate_codes": [rate_code, 0], "size_class": size, "aux_codes": [0, aux]}
        return video.recording_duration(row, mode, clock_state=clock, base_halfword=base, parameter_rate=rate)

    def test_duration_base_rate_and_scale_priorities(self):
        # M=3 keeps the halfword, M=7 scales it, M=9 obtains R from its optional block.
        self.assertEqual(self.duration(3)["seconds"], 46980)
        self.assertEqual(self.duration(3, base=1234, container=2)["seconds"], 1234)
        for f, clock, factor in ((0, 0, 8), (5, 0, 8), (1, 0, 10), (2, 0, 10), (2, 3, 8)):
            result = self.duration(7, rate_code=f, clock=clock, container=4, base=500)
            self.assertEqual((result["rate"], result["seconds"]), (24, 500 * factor))
        for mode, f, clock, rate, expected_rate, scale in (
                (1, 5, 0, None, 24, 23976), (0, 5, 0, None, 24, 24000), (0, 0, 1, None, 24, 23976),
                (0, 1, 0, None, 30, 29970), (0, 2, 0, None, 60, 59940), (0, 1, 1, None, 25, 25000),
                (0, 2, 1, None, 50, 50000), (9, 0, 0, None, 60, 23976), (9, 2, 1, 37, 37, 50000)):
            result = self.duration(mode, rate_code=f, clock=clock, rate=rate, base=1234)
            self.assertEqual((result["rate"], result["milli_fps"], result["seconds"]),
                             (expected_rate, scale, 1234 * scale // (1000 * expected_rate)))
        for container in (2, 4):
            self.assertEqual(self.duration(0, container=container, base=1600)["budget"], 900)
        for kwargs in ({"base": 65536}, {"base": -1}, {"rate": 0}, {"rate": -1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.duration(9, **kwargs)

    def test_duration_candidate_minima_and_threshold_edges(self):
        for aux, sizes, cap in ((1, range(3, 7), 600), (2, range(7, 12), 900), (0, range(7), 900)):
            for size in sizes:
                for base in (cap-1, cap, cap+1):
                    r = self.duration(3, container=7, size=size, aux=aux, base=base)
                    self.assertEqual((r["size_cap"], r["seconds"]), (cap, min(base, cap)))
        for f, g, threshold in ((0, 1, 48), (5, 0, 48), (1, 0, 60), (2, 1, 50)):
            for size in (7, 11):
                for rate in (threshold-1, threshold, threshold+1):
                    r = self.duration(9, container=8, size=size, rate_code=f, clock=g, rate=rate)
                    self.assertEqual((r["threshold"], r["size_cap"]), (threshold, 1799 if rate >= threshold else None))
                self.assertLess(self.duration(9, container=8, size=size, rate_code=f, clock=g,
                                              rate=threshold, base=300)["seconds"], 1799)
        for c, s, aux in ((0, 4, 1), (0, 8, 0), (1, 2, 1), (1, 12, 0), (1, 12, 1)):
            self.assertIsNone(self.duration(3, container=c, size=s, aux=aux)["size_cap"])

    def test_outer_duration_gate_normalization_and_1800_boundary(self):
        for code in range(0x132):
            expected = code in (0x15, 0x102, 0x108, 0x109, 0x111, 0x113, 0x128, 0x129)
            self.assertEqual(video.gated_duration(2000, body_halfword=1, setting_halfword=1, raw_code=code),
                             1799 if expected else 2000)
        for seconds in (599, 900, 1798, 1799, 1800, 1801):
            self.assertEqual(video.gated_duration(seconds, body_halfword=0, setting_halfword=3, raw_code=0),
                             min(seconds, 1799))
            self.assertEqual(video.gated_duration(seconds, body_halfword=1, setting_halfword=2, raw_code=0x109),
                             seconds)

    def test_template_pairs_and_terminator(self):
        data = struct.pack("<6H", 99, 0, 0x8000, 7, 0x8007, 0xffff)
        self.assertEqual(video.halfwords(data, 2, paired=True), [0, 7])
        self.assertEqual(video.halfwords(data, 8), [0x8007])
        for bad in (data[2:-2], data[2:7], struct.pack("<3H", 1, 0x8002, 0xffff)):
            with self.assertRaises(ValueError):
                video.halfwords(bad, 0, paired=True)
        with self.assertRaises(ValueError):
            video.halfwords(data, 1)

    def test_relative_jumps_use_table_base_and_allow_aliases(self):
        data = b"HEAD" + struct.pack("<3I", 14, 12, 14) + bytes(8)
        self.assertEqual(video.jump_offsets(data, 4, 3, len(data)), [18, 16, 18])
        for value in (0, 13, 20, 100):
            with self.assertRaises(ValueError):
                video.jump_offsets(struct.pack("<I", value) + bytes(12), 0, 1, 16)
        with self.assertRaises(ValueError):
            video.jump_offsets(data, 4, -1, len(data))

    def test_encoder_keeps_coded_size_and_distinct_bitrates(self):
        words = [0] * 29
        words[4:11] = [0, 3, 21_000_000, 0, 1920, 1088, 6]
        words[18:20] = [20_000_000, 1001]
        row = video.encoder_record(b"test" + video.ENCODER.pack(*words), 4)
        self.assertEqual((row["coded_height"], row["cadence"]), (1088, "30000/1001"))
        self.assertEqual((row["rate_field_bps"], row["rate_parameter_bps"]), (21_000_000, 20_000_000))

    def test_menu_references_both_sections_and_resolves_english(self):
        item = '<item id="a" title_id="t" cmd_type="videoquality" cmd_value="mode"/>'
        sample = ('<camrply><menuset model="S1"><record_qmenu>' + item +
                  '</record_qmenu><record_menu>' + item +
                  '<item id="still" cmd_type="quality" cmd_value="raw"/></record_menu></menuset>'
                  '<language code="en"><title id="t">MOV 5952x3968 24p 200Mbps 10bit LPCM</title>'
                  '</language></camrply>').encode()
        menu = video.menu_data(sample)
        self.assertEqual(len(menu["quality_values"]), 1)
        node = menu["quality_values"][0]
        self.assertEqual([x["section"] for x in node["nodes"]], ["record_qmenu", "record_menu"])
        self.assertEqual(video.menu_signature(node), ("MOV", 5952, 3968, 24, 200, 10))
        self.assertFalse(menu["feature_nodes"])
        with self.assertRaises(ValueError):
            video.menu_data(sample.replace(b'model="S1"', b'model="S5"'))

    def test_named_profiles_need_complete_terminated_strings(self):
        name = b"3840x2160_FMT50_H264_422_Intra_400M_29p"
        post3 = b"prefix" + name + b"\0" + name + b"\0" + name
        res = video.postboot_resources("4128x2176,60p\0HDMI RAW\0".encode("utf-16le"), post3)
        self.assertEqual([row["name"].encode() for row in res["encoder_names"]], [name])
        self.assertEqual(res["geometry_labels"][0]["fps"], "60")
        self.assertEqual(len(res["wide_label_offsets"]["HDMI RAW"]), 1)

    def test_changed_anchor_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "arm_vector"):
            video.audit_anchors({"program": b"\0" * 4})

    def test_thumb_text_aligns_pc_and_checks_the_complete_name(self):
        image = bytes(2) + struct.pack("<H", 0xa102) + bytes(8) + b"SDCARD\0"
        self.assertEqual(video.thumb_r1_text(image, 2, b"SDCARD"), 12)
        for pc, text in ((1, b"SDCARD"), (4, b"SDCARD"), (2, b"SD"), (22, b"SDCARD")):
            with self.assertRaises(ValueError):
                video.thumb_r1_text(image, pc, text)
        with self.assertRaises(ValueError):
            video.thumb_r1_text(image[:-1], 2, b"SDCARD")

    def test_a32_text_pair_checks_register_predicate_and_linked_address(self):
        # MOVW r2,#0xc014 followed by MOVT r2,#0x0188. The C string starts at byte 20.
        image = struct.pack("<II", 0xe30c2014, 0xe3402188) + bytes(12) + b"V-Log\0"
        base = 0x0188c000
        self.assertEqual(video.arm_text_pair(image, 0, base, b"V-Log", 2, 14), 20)
        for args in ((0, base, b"V-Log", 1, 14), (0, base, b"V-Log", 2, 0),
                     (0, base + 32, b"V-Log", 2, 14), (2, base, b"V-Log", 2, 14),
                     (0, base, b"V", 2, 14)):
            with self.assertRaises(ValueError):
                video.arm_text_pair(image, *args)
        for high in (0x03402188, 0xe3401188, 0xe3002188):
            with self.assertRaises(ValueError):
                video.arm_text_pair(image[:4] + struct.pack("<I", high) + image[8:], 0, base, b"V-Log", 2, 14)


@unittest.skipUnless(video.default_archive().is_file() and video.KEY.is_file(), "local S1 image and key required")
class RealMC892(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proc = subprocess.run([sys.executable, "-B", str(video.ROOT / "research/probes/s1_video_tables.py"),
                                   str(video.default_archive()), "--key-file", str(video.KEY)],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        if cls.proc.returncode:
            raise AssertionError(f"MC892 CLI failed, exit {cls.proc.returncode}")
        cls.report = json.loads(cls.proc.stdout)
        cls.program = cls.report["program"]

    def test_source_identity_and_segments(self):
        self.assertFalse(self.proc.stderr)
        self.assertEqual(self.report["upd_sha256"], "1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd")
        self.assertEqual(list(self.report["segments"]), list(video.SEGMENTS))
        self.assertEqual([s["size"] for s in self.report["segments"].values()],
                         [14811136, 4718592, 8257536, 2048, 2048, 4194304])

    def test_rom_ram_qid_attributes_and_dispatch(self):
        ui = self.program["ui_attributes"]
        rows = {r["qid"]: r for r in ui["rows"]}
        cases = self.program["dispatch"]
        self.assertEqual((ui["rom_offset"], ui["terminator_offset"], ui["stride"]), (0xca8528, 0xcaa710, 40))
        self.assertEqual(len(ui["rows"]), len(rows))
        holes = {25, 119, 120, 121, 122}
        self.assertEqual(set(rows), set(range(222)) - holes)
        self.assertEqual([r["qid"] for r in cases], list(range(222)))
        self.assertTrue(all(cases[i]["case_offset"] == video.QUALITY_END for i in holes))
        self.assertEqual((rows[0xcf]["mbps"], rows[0xdb]["clock_code"]), (200, 2))
        self.assertEqual(cases[0xcf]["format_ids"], [673])
        self.assertEqual(cases[0x01]["format_ids"], [16, 34])
        self.assertEqual(cases[0x82]["secondary_selector_inputs"], [368])
        self.assertTrue(cases[0x82]["needs_secondary_selector"])
        self.assertEqual(cases[0x82]["possible_format_ids"], [368, 717])
        self.assertEqual(cases[0x81]["possible_format_ids"], list(range(403, 410)))
        self.assertEqual(cases[0xc1]["possible_format_ids"], list(range(612, 616)))
        self.assertTrue(all(c["possible_format_ids"] for c in cases))

    def test_separate_template_sets(self):
        tables = self.program["templates"]
        self.assertEqual([len(tables[k]["qids"]) for k in ("ntsc", "pal", "mixed", "other_clock")], [29, 18, 47, 9])
        all_ids = set().union(*(v["qids"] for v in tables.values()))
        self.assertEqual(len(all_ids), 57)
        self.assertEqual(set(tables["ntsc"]["qids"]) - set(tables["mixed"]["qids"]), {0x24})
        self.assertEqual(set(tables["mixed"]["qids"]) - set(tables["ntsc"]["qids"]) - set(tables["pal"]["qids"]), {0x27})
        self.assertEqual([len(v["qids"]) for v in self.program["unpaired_subsets"].values()], [7, 12, 5])

    def test_two_clock_selectors_and_encoder_geometry(self):
        modes = {r["id"]: r for r in self.program["formats"]}
        profiles = self.program["encoder_profiles"]
        self.assertEqual((len(modes), len(profiles)), (216, 284))
        self.assertEqual(len({s for r in modes.values() for s in r["encoder_selectors"]}), 228)
        def geometry(fmt):
            return [(profiles[i]["coded_width"], profiles[i]["coded_height"], profiles[i]["cadence"])
                    for i in modes[fmt]["profile_indices"]]
        self.assertEqual(geometry(673), [(5952, 3968, "24000/1001")] * 2)
        self.assertEqual(geometry(676), [(5888, 3312, "30000/1001"), (5888, 3312, "25")])
        self.assertEqual(geometry(690), [(3840, 2160, "60000/1001"), (3840, 2160, "50")])
        self.assertEqual((modes[693]["sampling"], modes[693]["bits"]), ("4:2:2", 10))
        self.assertEqual((modes[109]["bps"], profiles[modes[109]["profile_indices"][0]]["rate_parameter_bps"]),
                         (21_000_000, 20_000_000))

    def test_all_i_names_join_real_profiles_and_omit_templates(self):
        info = self.report["all_i_400m"]
        self.assertEqual(info["direct_qids"], info["ui_qids"])
        self.assertEqual(info["possible_qids"], info["ui_qids"])
        self.assertEqual(len(info["ui_qids"]), 18)
        self.assertEqual(len(info["attribute_ids"]), 18)
        self.assertFalse(info["in_templates"])
        self.assertFalse(info["xml_values"])
        names = info["named_profiles"]
        self.assertEqual(len(names), 12)
        self.assertEqual({(r["width"], r["rate_label"]) for r in names},
                         {(width, rate) for width in (3328, 3840, 4096) for rate in (23, 24, 25, 29)})
        self.assertTrue(all(len(r["matching_profile_indices"]) == 1 for r in names))
        named_indices = {r["matching_profile_indices"][0] for r in names}
        self.assertEqual(len(named_indices), 12)
        self.assertEqual(named_indices, {i for f in self.program["formats"] if f["id"] in info["attribute_ids"]
                                        for i in f["profile_indices"]})

    def test_all_18_dispatches_both_clocks_and_ven_backend(self):
        info = self.report["all_i_400m"]
        paths = {r["qid"]: r for r in info["paths"]}
        self.assertEqual(len(paths), 18)
        for q1, q2, f1, f2, selectors, offsets in (
                (0x2F, 0x84, 634, 684, (8249, 8250), (0x67DE30, 0x67DEA4)),
                (0x33, 0x8A, 638, 688, (8228, 8228), (0x67DCD4, 0x67DCD4)),
                (0x35, 0x8C, 639, 689, (8197, 8197), (0x67CEC8, 0x67CEC8)),
                (0x3B, 0x8F, 643, 694, (8199, 8203), (0x67CFB0, 0x67D180)),
                (0x3E, 0x93, 645, 696, (8201, 8201), (0x67D098, 0x67D098)),
                (0x41, 0x96, 647, 698, (8205, 8205), (0x67D268, 0x67D268)),
                (0x46, 0x9B, 650, 702, (8207, 8211), (0x67D350, 0x67D520)),
                (0x49, 0x9E, 652, 704, (8209, 8209), (0x67D438, 0x67D438)),
                (0x4C, 0xA1, 654, 706, (8213, 8213), (0x67D608, 0x67D608))):
            for qid, fmt in ((q1, f1), (q2, f2)):
                self.assertEqual(paths[qid]["format_id"], fmt)
                self.assertEqual(tuple(c["selector"] for c in paths[qid]["clocks"]), selectors)
                self.assertEqual(tuple(c["profile_offset"] for c in paths[qid]["clocks"]), offsets)
        calls = info["constant_menu_calls"]
        self.assertEqual((len(calls), calls[0]["call_offset"], calls[-1]["call_offset"]), (66, 0x2E7466, 0x2E7B60))
        self.assertTrue(paths.keys().isdisjoint(c["qid"] for c in calls))
        backend = info["backend"]
        for name, pc, length in (("VEN", 0x11DA04, 268), ("GAIA", 0x11DB28, 144)):
            self.assertEqual(backend["requests"][name], {"call_offset": pc, "command": 0x03000101,
                                                        "length": length, "vtable_slot": 0x38})
        self.assertEqual(backend["channel_registers"], [0x7C068000, 0x7C078000])
        self.assertEqual(backend["control_bases"], [0x7C060000, 0x7C070000])
        self.assertEqual(backend["control_offsets"], [0xA0, 0xA8])
        self.assertEqual(backend["jpeg"], {"register": 0x7C157034, "value": 2})
        self.assertEqual((info["recordability"], backend["per_qid_bitrate_register"]), ("NOT_RUN", "UNKNOWN"))

    def test_closed_form_against_stock_format_rows(self):
        duration = self.report["duration"]
        self.assertEqual(duration["outer_gate_halfword_addresses"], [0x028D9AB4, 0x00165C26, 0x00165C28])
        rows = {r["format_id"]: r for r in duration["mode3_default_base"]}
        self.assertEqual(len(rows), 216)
        for clk in ("clock_zero", "clock_nonzero"):
            self.assertEqual(Counter(r[clk] for r in rows.values()), {600: 4, 900: 19, 1799: 9, 46980: 184})
            for want, ids in ((600, (612, 613, 614, 615)), (900, (673, 675, 676, 677)), (1799, (679, 690))):
                self.assertTrue(all(rows[fmt][clk] == want for fmt in ids))
        modeled = duration["outer_gate_example"]
        self.assertEqual(modeled["assumed_halfwords"], {"body_halfword": 1, "setting_halfword": 1, "raw_code": 0x15})
        self.assertEqual([(f["format_id"], f["inner_seconds"], f["outer_seconds"]) for f in modeled["formats"]],
                         [(612, 600, 600), (643, 46980, 1799), (673, 900, 900), (679, 1799, 1799)])

    def test_menu_feature_evidence_and_eep_templates(self):
        menu = self.report["menu"]
        self.assertEqual(menu["sha256"], "2fbc360cc60662c9accbe6fc4d50534dbd710df272f5f72e9e1f8566b006c6cd")
        self.assertEqual(len(menu["quality_values"]), 56)
        self.assertEqual(sum(len(n["nodes"]) for n in menu["quality_values"]), 112)
        self.assertEqual(len(menu["feature_nodes"]), 3)
        self.assertTrue(all("vlog" in n["id"] for n in menu["feature_nodes"]))
        cap = self.report["capability_evidence"]
        self.assertTrue(cap["templates_equal"])
        directory = r"\PRIVATE\PANA_GRP\PAVC\LUMIX\ACTV"
        self.assertEqual(sorted(cap["card_file_paths"]), [directory + r"\ACTIVE.LST", directory + r"\SERIAL.LST"])
        self.assertEqual(cap["standalone_partition_names_in_program"], {"eep_act_a": 1, "eep_act_b": 1})
        for t in cap["update_templates"].values():
            self.assertEqual((t["size"], t["zero_bytes"], t["ff_bytes"], t["distinct_byte_values"]),
                             (2048, 510, 1536, 4))
        for stem in ("ACTIVE", "SERIAL"):
            self.assertEqual(cap["exact_literal_counts"][stem + ".LST"]["program"]["ascii"], 1)
            self.assertEqual(cap["exact_literal_counts"][stem + ".LIST"]["program"]["ascii"], 0)
        self.assertTrue(all(not count for r in cap["exact_literal_counts"]["DMW-SFU2"].values() for count in r.values()))
        self.assertEqual(cap["video_io_diagnostics"]["raw_type"]["label_offset"], 0x176a30)

    def test_duration_and_architecture_witnesses(self):
        duration = self.report["duration"]
        self.assertEqual(duration["aux_size_seconds"], 600)
        self.assertEqual(duration["aux_size_classes"], [3, 4, 5, 6])
        self.assertEqual(duration["aux_size_format_ids"], [612, 613, 614, 615])
        self.assertEqual(duration["aux_size_possible_qids"], [0xc1])
        self.assertFalse(self.program["dispatch"][0xc1]["templates"])
        self.assertEqual(duration["large_size_template_qids"], list(range(0xcf, 0xd5)))
        self.assertEqual(duration["large_size_format_ids"], [673, 675, 676, 677])
        self.assertEqual(duration["high_rate_mov_10bit_template_qids"], [0xd5, 0xd8, 0xd9, 0xdc, 0xdd])
        self.assertEqual(duration["high_rate_template_qids"],
                         [0x36, 0x37, 0x85, 0x8d, 0xc8, 0xd5, 0xd6, 0xd8, 0xd9, 0xda, 0xdc, 0xdd])
        self.assertEqual((duration["large_size_seconds"], duration["high_rate_seconds"]), (900, 1799))
        self.assertEqual(duration["rate_thresholds"], [48, 50, 60])
        self.assertEqual(duration["clock_paths"],
                         {"zero": {"rate_threshold": 60, "milli_fps_constants": [29970, 59940]},
                          "nonzero": {"rate_threshold": 50, "milli_fps_constants": [25000, 50000]}})
        self.assertEqual(duration["region_mapping"], "UNKNOWN")
        anchors = {a["name"]: a for a in self.report["anchors"]}
        self.assertEqual(len(anchors), len(video.ANCHORS))
        self.assertEqual(set(a["isa"] for a in anchors.values()), {"ARM", "Thumb-2"})
        self.assertIn("ldrh.w", anchors["template_halfword_read"]["instructions"][0])
        self.assertIn("#1799", " ".join(anchors["duration_rate_and_min"]["instructions"]))
        self.assertEqual(anchors["duration_900"]["bytes_le"], "40f28438")

    def test_raw_dimensions_in_indexed_program_table_and_hdmi_fields(self):
        grid = self.program["raster_geometry"]
        self.assertEqual((grid["offset"], grid["end_offset"], grid["columns"]), (0xbad4d0, 0xbad690, 7))
        self.assertEqual(len(grid["entries"]), 56)
        for i, entry in enumerate(grid["entries"]):
            self.assertEqual((entry["group"], entry["column"]), divmod(i, 7))
            self.assertEqual(entry["offset"], grid["offset"] + 8 * i)
        families = {r["id"]: r for r in self.report["comparison"]["families"]}
        for name, shape, cells, rate_count in (
                ("59k", (5888, 3312), {(6, 2)}, 3),
                ("4k", (4128, 2176), {(5, 4)}, 5),
                ("35k", (3536, 2656), {(2, 0), (2, 4), (2, 5), (2, 6), (5, 0), (5, 5), (5, 6)}, 4)):
            for recorder in ("ninja", "assist"):
                row = families[f"{recorder}-{name}"]
                self.assertEqual({(cell["group"], cell["column"]) for cell in row["program_rasters"]}, cells)
                self.assertTrue(all((cell["width"], cell["height"]) == shape for cell in row["program_rasters"]))
                self.assertEqual(len(row["postboot1_labels"]), rate_count)
                self.assertFalse(row["wire_format_verified"])
        diag = self.report["capability_evidence"]["video_io_diagnostics"]
        self.assertEqual((diag["hdmi_output"]["request_field_offset"], diag["raw_type"]["request_field_offset"]),
                         (0x24, 0x28))
        self.assertEqual(diag["hdmi_output"]["label_offset"], 0x176a08)

    def test_hdmi_raw_matrix_join_to_bounded_display_labels(self):
        grid = self.program["raster_geometry"]
        self.assertEqual((grid["rows"], grid["columns"]), (8, 7))
        pairs = b"".join(struct.pack("<II", c["width"], c["height"]) for c in grid["entries"])
        self.assertEqual(hashlib.sha256(pairs).hexdigest(), "7d04254c4b054255e589cde9d169808c8b202d53d0cea7bee54fba2e1e5df82c")
        expected = (
            ((5888, 3312), [[6, 2]], 0x26AED8, [30, 24, 25]),
            ((4128, 2176), [[5, 4]], 0x26AF64, [60, 30, 24, 50, 25]),
            ((3536, 2656), [[2, 0], [2, 4], [2, 5], [2, 6], [5, 0], [5, 5], [5, 6]], 0x26B07C, [30, 24, 50, 25]),
        )
        for row, (shape, cells, start, rates) in zip(grid["raw_modes"], expected, strict=True):
            self.assertEqual((row["width"], row["height"]), shape)
            self.assertEqual(row["cells"], cells)
            self.assertEqual(row["rate_labels"], [{"offset": start + 28*i, "nominal_fps": fps}
                                                  for i, fps in enumerate(rates)])
            for group, column in cells:
                self.assertEqual(grid["entries"][7*group+column]["offset"], 0xBAD4D0 + 8*(7*group+column))

    def test_truncated_raster_matrix_and_incomplete_utf16_label(self):
        parts = video.read_segments(video.default_archive(), video.KEY)
        with self.assertRaisesRegex(ValueError, "geometry table bounds"):
            video.raster_geometry(memoryview(parts["program"])[:0xBAD68F])
        grid = self.program["raster_geometry"]
        with self.assertRaisesRegex(ValueError, "label block boundary"):
            video.hdmi_raw_modes(grid, parts["postboot1"][:0x26B124])
        # Damage one terminator in a copy of the display resource.
        labels = bytearray(parts["postboot1"])
        labels[0x26AED8 + 26] = 32
        with self.assertRaisesRegex(ValueError, "malformed HDMI geometry label"):
            video.hdmi_raw_modes(grid, labels)

    def test_card_export_import_and_named_partitions(self):
        cap = self.report["capability_evidence"]
        io = cap["card_io"]
        self.assertEqual(io["status"], "DISASM_VERIFIED")
        files = io["files"]
        self.assertEqual(sorted(x["path"] for x in files.values()), sorted(cap["card_file_paths"]))
        serial, active = files["SERIAL.LST"], files["ACTIVE.LST"]
        self.assertEqual((serial["direction"], serial["requested_bytes"], serial["compared_transfer_count"],
                          serial["service_command"]), ("write_to_card", 66, 66, 12))
        self.assertEqual((active["direction"], active["requested_bytes"], active["service_command"]),
                         ("read_from_card", 128, 10))
        self.assertEqual((active["buffer_copy_offset"], serial["buffer_copy_offset"]), (0x147af0, 0x147a10))
        self.assertEqual([serial["text_offset"], active["text_offset"]], [0x534af4, 0x534bc0])
        self.assertEqual([d["path"] for d in io["directory_steps"]],
                         [r"\PRIVATE", r"\PRIVATE\PANA_GRP", "\\PRIVATE\\PANA_GRP\\PAVC\\",
                          r"\PRIVATE\PANA_GRP\PAVC\LUMIX", r"\PRIVATE\PANA_GRP\PAVC\LUMIX\ACTV"])
        self.assertTrue(io["partition_match_target_shared"])
        self.assertEqual({k: v["text_offset"] for k, v in io["partition_names"].items()},
                         {"eep_act_a": 0x28d674, "eep_act_b": 0x28d680})
        for template in cap["update_templates"].values():
            self.assertEqual(template["status"], "BINARY_VERIFIED")
            self.assertEqual(template["halfword_le_at_0x1fe"], 0x1234)
            self.assertTrue(template["first_510_all_zero"] and template["remainder_all_ff"])
        for k in ("verification_algorithm", "live_template_marker_use", "partition_write_order",
                  "per_feature_entitlement", "activation_state"):
            self.assertEqual(cap[k], "UNKNOWN")

    def test_arm_media_strings_cross_segments_and_waveform_forwarding(self):
        refs = self.report["media_text_references"]
        self.assertEqual((refs["status"], refs["isa"]), ("DISASM_VERIFIED", "ARM"))
        og = refs["open_gate"]
        self.assertEqual((og["qid"], og["format_id"], og["selector"], og["text_offset"]), (0xcf, 673, 4179, 0x48a350))
        names = self.report["postboot_resources"]["encoder_names"]
        self.assertIn((og["text_offset"], og["profile_name"]), [(r["offset"], r["name"]) for r in names])
        self.assertEqual({s: (e["text_offset"], e["bytes_including_nul"]) for s, e in refs["metadata_texts"].items()},
                         {"V-Log": (0x49c514, 6), "V-Gamut": (0x49c588, 8)})
        self.assertEqual(refs["shared_text_writer_offset"], 0x1a0d5c)
        self.assertEqual(refs["timecode"]["method_name_offset"], 0x40d1b0)
        anchors = {a["name"]: a for a in self.report["anchors"]}
        self.assertTrue(all(a["status"] == "DISASM_VERIFIED" for a in anchors.values()))
        self.assertIn("movweq", " ".join(anchors["open_gate_profile_name"]["instructions"]))
        self.assertIn("bxeq", anchors["open_gate_profile_name"]["instructions"][-1])
        self.assertEqual(anchors["partition_string_compare"]["isa"], "ARM")
        self.assertIn("0x5d7a24", anchors["waveform_forward"]["instructions"][-1])

    def test_family_crosswalk_and_evidence_boundaries(self):
        compare = self.report["comparison"]
        rows = {r["id"]: r for r in compare["families"]}
        self.assertEqual(len(rows), 35)
        self.assertEqual(compare["status_counts"], {"MENU_AND_FORMAT": 21, "RATE_VALUE_ONLY": 7,
                                                    "CATALOG_ONLY": 1, "RASTER_TABLE_AND_LABEL": 6})
        self.assertEqual(sum(len(r.get("by_rate", [])) for r in rows.values()), 44)
        self.assertEqual(len(compare["xml_values_outside_catalog"]), 12)
        self.assertEqual([r["qids"] for r in rows["mov-59k"]["by_rate"]], [[0xd4], [0xd3], [0xd2]])
        self.assertEqual(rows["avchd-50p"]["by_rate"][0]["qids"], [0])
        self.assertEqual(len(rows["ninja-4k"]["postboot1_labels"]), 5)
        self.assertEqual(rows["ninja-4k"]["postboot1_labels"], rows["assist-4k"]["postboot1_labels"])
        self.assertEqual([r["contains_capture_rate"] for r in rows["slow-eu-4k50"]["clock_checks"]], [True, False])

    def test_secret_scan_of_output_and_three_deliverables(self):
        key = inspect_container.read_key(video.KEY)
        streams = [self.proc.stdout, self.proc.stderr]
        for name in ("research/probes/s1_video_tables.py", "research/probes/test_re_video_tables.py", "docs/re-mc892-video-sfu2.md"):
            streams.append((video.ROOT / name).read_bytes())
        field = key.hex().encode("ascii")
        decimal = json.dumps(list(key), separators=(",", ":")).encode("ascii")
        hits = sum(contains_key(b, key, field) or decimal in b
                   or field[:8] in b.lower() or field[-8:] in b.lower() for b in streams)
        self.assertEqual(hits, 0, "secret representation detected")


if __name__ == "__main__":
    unittest.main()
