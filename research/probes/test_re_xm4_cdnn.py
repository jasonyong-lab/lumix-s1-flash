"""Round-trip evidence and malformed-input controls for the P6-E analysis."""

import base64
import json
from pathlib import Path
import struct
import subprocess
import sys
import unittest

import s1_xm4_cdnn_re as re_fw


ROOT = Path(__file__).resolve().parents[2]
DELIVERABLES = ("research/probes/s1_xm4_cdnn_re.py", "research/probes/test_re_xm4_cdnn.py", "docs/re-mc892-xm4-cdnn-ipu.md",
                "registry/mc892_cdnn_graph.json")


def synthetic_graph():
    """Independent four-node model with one Proposal consuming two distinct producers."""
    image = bytearray(0x100)
    image[:4] = b"CDNN"
    image[0x20:0x2E] = b"__background__"
    image[0x40:0x47] = b"subject"
    struct.pack_into("<H", image, 0x10, 1)
    image.extend(struct.pack("<I12sIIII", 3, b"XM4", 1, 0, 0, 5))
    image.extend(b"Tiny\0")
    image.extend(struct.pack("<I", 4))
    image.extend(bytes(24))
    image.extend(struct.pack("<6I", 2, 3, 0, 3, 1, 1))
    image.extend(struct.pack("<7I", 4, 0, 0, 0, 1, 2, 3))
    image.extend(bytes(9) + struct.pack("<I", 6))

    def body(size, edges, quant):
        payload = bytearray(size)
        payload[6] = len(edges)
        for index, pair in enumerate(edges):
            struct.pack_into("<ii", payload, 7+8*index, *pair)
        payload[quant:quant+2] = b"\x01\x10"
        struct.pack_into("<f", payload, quant+2, 0.5)
        return payload

    inp = body(208, [(-1, -1)], 20)
    struct.pack_into("<II", inp, 73, 14, 2)
    inp[81] = 4
    struct.pack_into("<I", inp, 82, 8)
    struct.pack_into("<I", inp, 109, 128)
    struct.pack_into("<I", inp, 163, 64)
    struct.pack_into("<I", inp, 204, 1)
    convs, parameter_bytes = [], 256+64
    for cout, packed, producer, next_type in ((50, 52, 0, 1), (100, 100, 0, 24)):
        layer = body(387, [(producer, 0)], 20)
        struct.pack_into("<I2B9I", layer, 72, cout, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0)
        layer[124] = 1
        weights, biases = 8*packed, 8*packed
        struct.pack_into("<7If", layer, 130, weights, packed, 4, 1, 1, 24, 8, 0.25)
        struct.pack_into("<7If", layer, 198, biases, cout, 1, 1, 2, 25, 32, 0.25)
        layer[268:320] = b"\x01\x01"+layer[22:72]
        struct.pack_into("<I", layer, 383, next_type)
        convs.append(layer)
        parameter_bytes += weights+biases
    end = body(132, [(1, 0), (2, 0), (-1, -1)], 40)
    end[31] = 2
    struct.pack_into("<7IfII", end, 92, 16, 16, 16, 5, 5, 20, 4, 0.25, 4, 4)
    offsets = {}
    for name, data in zip((b"data", b"rpn_cls_score1", b"rpn_bbox_pred", b"proposal1"),
                          (inp, *convs, end), strict=True):
        image.extend(struct.pack("<II", 28, len(name)+1))
        image.extend(name+b"\0")
        offsets[name.decode()] = len(image)
        image.extend(data)
    parameter_start = (len(image)+15) & ~15
    image.extend(bytes(parameter_start-len(image)))
    coefficients = bytearray(parameter_bytes+576)
    struct.pack_into("<5f", coefficients, parameter_bytes, 0.5, 0.75, 1, 1.5, 2)
    struct.pack_into("<5f", coefficients, parameter_bytes+32, 1, 2, 3, 4, 5)
    struct.pack_into("<II", image, 0x114, parameter_start-16-0x100, len(coefficients))
    image.extend(coefficients)
    image.extend(b"\xff"*32)
    return image, offsets, parameter_start


class Synthetic(unittest.TestCase):
    def test_small_graph_indices_shapes_and_parameter_cursor(self):
        image, _, start = synthetic_graph()
        graph = re_fw.parse_cdnn(image)
        self.assertEqual(graph["layer_count"], 4)
        self.assertEqual(graph["edges"], [[0, 0, 1, 0], [0, 0, 2, 0], [1, 0, 3, 0], [2, 0, 3, 1]])
        self.assertEqual(graph["graph_outputs"], [[3, 0], [3, 1]])
        self.assertEqual(graph["layers"][0]["outputs_nchw"], [[1, 4, 2, 14]])
        self.assertEqual(graph["layers"][1]["outputs_nchw"], [[1, 50, 2, 14]])
        self.assertEqual(graph["layers"][1]["parameters"]["weight"]["offset"], start+320)
        self.assertEqual(graph["layers"][3]["params"]["anchor_count"], 700)
        self.assertEqual(graph["layers"][3]["outputs_nchw"], [None, None])

    def test_graph_rejects_invalid_layers_edges_shapes_and_arena(self):
        initial, offsets, _ = synthetic_graph()
        conv = offsets["rpn_cls_score1"]
        cases = (
            (0x100, 4, "graph version"),
            (0x118, 0xFFFFFFFF, "parameter arena"),
            (0x118, struct.unpack_from("<I", initial, 0x118)[0]-16, "parameter span"),
            (offsets["data"]+204, 24, "type or body length"),
            (conv+7, 2, "producer port"),
            (conv+11, 1, "producer port"),
            (conv+78, 0, "spatial geometry"),
            (conv+134, 49, "coefficient geometry"),
            (conv+22, 0x7FC00000, "replicas disagree"),
            (len(initial)-4, 0, "stock fill"),
        )
        for offset, value, message in cases:
            with self.subTest(offset=offset):
                corrupt = initial.copy()
                struct.pack_into("<I", corrupt, offset, value)
                with self.assertRaisesRegex(ValueError, message):
                    re_fw.parse_cdnn(corrupt)
        with self.assertRaises(ValueError):
            re_fw.parse_cdnn(initial[:500])

    def test_relative_forms_cross_16_byte_fetch_block(self):
        logical = [0]*16
        logical[7:10] = [0xD2BF, 0xF800, 0x3BFF]
        raw = struct.pack("<16H", *logical[:8][::-1], *logical[8:][::-1])
        halves = re_fw.coproc.decode_shared_microcode(raw)
        relative = re_fw.relative_candidate(halves, 14)
        self.assertEqual(relative["displacement_bytes"], -32)
        self.assertEqual(relative["suffix_extended_target_candidate"], -18)
        self.assertEqual(relative["site_relative_target"], -18)
        with self.assertRaisesRegex(ValueError, "offset"):
            re_fw.relative_candidate(halves, 15)
        with self.assertRaisesRegex(ValueError, "family"):
            re_fw.relative_candidate(halves, 12)
        with self.assertRaisesRegex(ValueError, "geometry"):
            re_fw.coproc.decode_shared_microcode(raw[:-2])

    def test_copy_targets_and_absolute_call_negative_controls(self):
        logical = [0]*48
        logical[:6] = [0xA802, 0x0C82, 0xE83A, 0xE042, 0x3E02, 0x3CC0]
        for at, pair in ((0x0C, (0xE81B, 0x0222)), (0x16, (0x9280, 0x0681)),
                         (0x2C, (0x92BF, 0xF800)), (0x30, (0xE81B, 0x0224)),
                         (0x3A, (0x9280, 0x0681)), (0x50, (0x92BF, 0xF800))):
            logical[at//2:at//2+2] = pair
        self.assertEqual(re_fw.copy_loop_pc(logical, 0)["matches_by_bias"], {0: 4, 2: 0, 4: 0, 6: 0, 8: 0})
        logical[0x2E//2] = 0xF900
        self.assertEqual(re_fw.copy_loop_pc(logical, 0)["matches_by_bias"][0], 3)
        logical[0x30//2] ^= 1
        with self.assertRaisesRegex(ValueError, "copy targets"):
            re_fw.copy_loop_pc(logical, 0)
        self.assertEqual(re_fw.absolute_call_target([0xF8FF, 0x084E, 0x9360, 0x0800], 0), 0x84270020)
        with self.assertRaisesRegex(ValueError, "call family"):
            re_fw.absolute_call_target([0xF8FF, 0x084E, 0x92A0, 0x0800], 0)

    def test_host_scan_preserves_address_alignment_and_split_forms(self):
        base = 0x130000
        target = 0x7B180000
        blob = bytearray(40)
        struct.pack_into("<HHHH", blob, 0, 0xF240, 0x0100, 0xF6C7, 0x3118)
        struct.pack_into("<II", blob, 8, 0xE3002000, 0xE3472B18)
        struct.pack_into("<I", blob, 17, target)
        struct.pack_into("<H", blob, 24, 0x4801)
        struct.pack_into("<I", blob, 32, target)
        scan = re_fw.host_reference_scan(blob, base, {target}, set())
        self.assertEqual(scan["word_offsets"][target], [17, 32])
        self.assertEqual([(r["mode"], r["site"]) for r in scan["split_immediate_pairs"]], [("T32", 0), ("A32", 8)])
        self.assertIn({"site": 24, "pool": 32, "mode": "T16", "value": target}, scan["literal_uses"])
        blob[15] ^= 0x10
        self.assertEqual(len(re_fw.movw_movt(blob, {target})[0]), 1)


class Stock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parts, cls.identity = re_fw.load_firmware()
        cls.graph = re_fw.cdnn_graphs(cls.parts, cls.identity)
        cls.xm4 = re_fw.xm4_audit(cls.parts)
        cls.host = re_fw.host_audit(cls.parts, cls.identity)

    def test_all_partition_digests_and_model_locations(self):
        inv = self.identity["segments"]
        self.assertEqual(self.identity["outer_crc32"], "48830b6a")
        self.assertEqual(self.identity["verified_segments"], 53)
        self.assertEqual(set(self.parts), set(inv))
        self.assertEqual(sum(row["encrypted"] for row in inv.values()), 46)
        for name, row in inv.items():
            self.assertIsInstance(self.parts[name], bytes)
            self.assertEqual(re_fw.upd.sha256(self.parts[name]), row["sha256"])
        self.assertEqual((inv["hm_d_ddr"]["index"], inv["hm_d_nw"]["index"], inv["hm_d_nw_sng"]["index"]), (47, 48, 49))
        self.assertEqual(self.graph["source_partition_scan"], 53)
        for name, probes in self.graph["parameter_signatures"].items():
            for label in ("graph_header", "first_weight", "largest_weight", "last_weight"):
                self.assertEqual(probes[label]["partitions_with_hits"], {name: 1})
            self.assertEqual(probes["proposal_parameters"]["partitions_with_hits"], {"hm_d_nw": 6, "hm_d_nw_sng": 2})

    def test_both_complete_layer_port_graphs(self):
        for name, n, e, props, start, end in (
            ("hm_d_nw", 117, 146, 6, 0x88C0, 0x33BF60),
            ("hm_d_nw_sng", 97, 122, 2, 0x78F0, 0x30C810),
        ):
            with self.subTest(model=name):
                graph = self.graph["models"][name]
                layers = graph["layers"]
                self.assertEqual((len(layers), len(graph["edges"]), graph["foreground_count"]), (n, e, props))
                self.assertEqual([v for g in graph["execution_groups"] for v in g["layers"]], list(range(n)))
                self.assertEqual(graph["graph_outputs"], [[idx, port] for idx in range(n-props, n) for port in (0, 1)])
                self.assertEqual(layers[0]["outputs_nchw"], [[1, 1, 256, 384]])
                self.assertEqual(layers[75]["outputs_nchw"], [[1, 256, 8, 12]])
                self.assertEqual(layers[76]["outputs_nchw"], [[1, 256, 16, 24]])
                self.assertEqual(layers[78]["outputs_nchw"], [[1, 544, 16, 24]])
                self.assertEqual(layers[85]["outputs_nchw"], [[1, 448, 16, 24]])
                self.assertEqual(layers[87]["outputs_nchw"], [[1, 2, 400, 24]])
                self.assertEqual(layers[-props-1]["outputs_nchw"], [[1, 100, 16, 24]])
                for a, pa, b, pb in graph["edges"]:
                    self.assertLess(a, b)
                    self.assertEqual(layers[a]["outputs_nchw"][pa], layers[b]["inputs_nchw"][pb])
                cursor = start
                for layer in layers:
                    data = self.parts[name]
                    self.assertEqual(re_fw.words(data, layer["type_offset"], 1), (layer["type_id"],))
                    for coeff in layer.get("parameters", {}).values():
                        self.assertEqual(coeff["offset"], cursor)
                        cursor += coeff["bytes"]
                        self.assertEqual(re_fw.upd.sha256(data[coeff["offset"]:cursor]), coeff["sha256"])
                upsample = layers[76]["parameters"]
                weights, bias = upsample["weight"], upsample["bias"]
                self.assertEqual((weights["bytes"], bias["bytes"]), (32768, 2048))
                self.assertEqual(data.count(0, weights["offset"], bias["offset"]), 24576)
                self.assertEqual(data.count(0, bias["offset"], bias["offset"]+bias["bytes"]), 2048)
                self.assertEqual(cursor, end)
                self.assertEqual(layers[-1]["params"]["anchor_count"], 9600)
                self.assertEqual(layers[-1]["params"]["post_nms_top_n"], 30)

    def test_xm4_short_control_origins_and_ddr_link(self):
        x = self.xm4
        self.assertEqual(x["rc_nr_signatures"]["logical"]["cross_phase_windows"], 329)
        self.assertEqual(sum(row["cross_block_changed_low"] for row in x["branch_495_scans"].values()), 37)
        self.assertEqual(x["xm4_virtual_methods"]["layout_scores"][7], [19, 19])
        self.assertEqual(x["entry_and_stop_controls"]["entry_counts_by_phase"][4], {0: 397, 2: 127})
        self.assertEqual(x["entry_and_stop_controls"]["six_byte_methods_ending_3c10"], 52)
        self.assertEqual(x["entry_and_stop_controls"]["perfect_single_bit_separators"], [])
        self.assertEqual(x["copy_data_evidence"]["matched_with_nonzero_data"], 5)
        trials = [row for rows in x["short_relative_field_tests"].values() for row in rows]
        self.assertEqual(len(trials), 10)
        self.assertTrue(all(row["matches_by_bias"] == {0: 4, 2: 0, 4: 0, 6: 0, 8: 0} for row in trials))
        self.assertEqual(x["hm_program_to_ddr"]["target_va"], 0x84270020)
        self.assertEqual(x["hm_vector"]["extended_target"], "UNKNOWN")
        self.assertEqual(x["hm_vector"]["unextended_counterfactuals"]["site_relative_target"], -8)
        self.assertEqual(x["ddr_call_field"]["sites"], 4637)
        self.assertEqual(x["overlapping_opcode_families"]["top"][0x1E6]["fixed_low21_mask"], 0x100000)

    def test_host_verified_sources_windows_and_bounded_negative(self):
        h = self.host
        scans = h["host_scan_coverage"]
        self.assertEqual(tuple(scans), re_fw.HOSTS)
        self.assertEqual(sum(s["bytes"] for s in scans.values()), 28966912)
        self.assertEqual(sum(s["candidate_starts"]["bytewise_le32"] for s in scans.values()), 28966894)
        for name in ("postboot2", "postboot4"):
            self.assertEqual(scans[name]["non_ff_extent"], 28)
            self.assertEqual(scans[name]["load_header"]["paired_span_bytes"], 0)
        for scan in scans.values():
            self.assertEqual(scan["word_offsets"][0x43AA0000], [])
            self.assertEqual(scan["word_offsets"][0x43AE0000], [])
            self.assertFalse(any(r["value"] in (0x43AA0000, 0x43AE0000, 0x7B180000)
                                 for r in scan["split_immediate_pairs"]))
            self.assertEqual(scan["ipu_table_forms"]["source_alias"]["row_matches"], [0, 0])
        self.assertEqual(sum(len(s["word_offsets"][0x7B180000]) for s in scans.values()), 3)
        self.assertTrue(all(off % 4 for s in scans.values() for off in s["word_offsets"][0x7B180000]))
        self.assertEqual(h["ipu"]["dedicated_runtime_entry"], "UNKNOWN")
        self.assertEqual(h["ipu"]["media_sectors"], [0x1D500, 0x1D700])
        for family in ("me", "avc", "hevc", "hm_w"):
            self.assertEqual(h["partition_search"][family], [])
        bindings = h["verified_load_paths"]["observed_bindings"]
        self.assertEqual(len(bindings), 16)
        for name, row in bindings.items():
            self.assertEqual(row["source_alias"]-self.identity["segments"][name]["p14"], 0x3EDC0000)
        self.assertEqual(h["verified_load_paths"]["model_loads"]["hm_d_nw"]["foreground_count"], 6)
        self.assertEqual(h["verified_load_paths"]["storage_reader"]["request_va"], 0x0291D144)
        self.assertEqual(h["verified_load_paths"]["storage_reader"]["nand_controller_base"], 0x70021000)
        self.assertEqual(h["shared_submission"]["mmio_base"], 0x7C01F000)
        self.assertEqual(h["other_window_7c15"]["register_setup"]["bit0_submit"], [0x7C156004, 1])
        self.assertEqual(h["other_window_7c15"]["completion_tests"], [[0x7C157808, 2], [0x7C15603C, 64]])
        self.assertEqual([p["elements"] for p in h["other_window_7c15"]["table_transfer"]["descriptors"]],
                         [16, 12, 16, 162]*2)
        self.assertEqual([row["register"] for row in h["other_window_7c16"]["verified_cases"]], [0x7C1600C0, 0x7C160120])

    def test_fixture_mutations_at_real_type_and_quant_offsets(self):
        source = self.parts["hm_d_nw"]
        lane = self.graph["models"]["hm_d_nw"]["layers"][1]
        for offset, replacement, error in (
            (lane["record_offset"]-4, 29, "type or body length"),
            (lane["body_offset"]+7, 1, "producer port"),
            (lane["body_offset"]+269, 4, "replicas disagree"),
        ):
            with self.subTest(offset=offset), self.assertRaisesRegex(ValueError, error):
                mutable = bytearray(source)
                mutable[offset] = replacement
                re_fw.parse_cdnn(mutable)

    def test_registry_cli_and_all_outputs_are_metadata_only(self):
        cli = subprocess.run([sys.executable, "-B", str(ROOT / "research/probes/s1_xm4_cdnn_re.py"), "--section", "cdnn", "--compact"],
                             capture_output=True, timeout=30)
        self.assertEqual(cli.returncode, 0)
        self.assertFalse(cli.stderr)
        registry = (ROOT / DELIVERABLES[-1]).read_bytes()
        self.assertTrue(cli.stdout == registry, "registry differs from stock CLI")
        result = {"firmware": self.identity, "cdnn": self.graph, "xm4": self.xm4, "host": self.host}
        outputs = {"CLI stdout": cli.stdout, "CLI stderr": cli.stderr, "JSON": json.dumps(result).encode(),
                   "summary": re_fw.summarize(result).encode(),
                   **{name: (ROOT / name).read_bytes() for name in DELIVERABLES}}
        secret = re_fw.upd.read_key(re_fw.KEY_FILE)
        markers = (secret, secret.hex().encode(), secret.hex().upper().encode(),
                   base64.b64encode(secret), base64.urlsafe_b64encode(secret), secret.hex(" ").encode())
        for name, data in outputs.items():
            self.assertFalse(any(marker in data for marker in markers), f"key material in {name}")
        for section, data in self.parts.items():
            for start in (0, len(data)//2, max(0, len(data)-256)):
                excerpt = data[start:start+256]
                if len(excerpt) != 256 or len(set(excerpt)) < 16:
                    continue
                forms = (excerpt, excerpt.hex().encode(), base64.b64encode(excerpt))
                for name, output in outputs.items():
                    self.assertFalse(any(form in output for form in forms), f"payload sample from {section} in {name}")


if __name__ == "__main__":
    unittest.main()
