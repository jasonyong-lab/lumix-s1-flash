"""Host ABI and real-stock coefficient regression tests."""

import base64
from collections import Counter
import copy
import json
import math
from pathlib import Path
import re
import struct
import unittest

import numpy as np

import inspect_container as upd
import s1_cdnn_inspect as s1
import s1_xm4_cdnn_re as cdnn


ROOT = Path(__file__).resolve().parents[2]
FILES = ("research/probes/s1_cdnn_inspect.py", "research/probes/test_re_cdnn_inspect.py", "docs/re-mc892-cdnn-weights-and-host-af.md")


class HostBuffer(unittest.TestCase):
    def test_both_layouts_read_all_rows_and_skip_unused_halfword(self):
        source, host = bytearray(960), bytearray(960)
        for i in range(60):
            halfwords = (0xA500+i, 2*i, 65535-i, 3*i, 4*i)
            bits = struct.unpack("<I", struct.pack("<f", (i-30)/64))[0]
            struct.pack_into("<6HI", source, i*16, halfwords[0], 0xDEAD, *halfwords[1:], bits)
            struct.pack_into("<6HI", host, i*16, *halfwords, 0xBEEF, bits)
        a = s1.decode_host_results(memoryview(source))
        b = s1.decode_host_results(host, layout="host")
        self.assertEqual(a, b)
        self.assertEqual(len(a), 60)
        self.assertEqual(a[0][:6], (0xA500, 0, 65535, 0, 0, -30/64))
        self.assertEqual(a[-1][:6], (0xA53B, 118, 65476, 177, 236, 29/64))
        self.assertEqual(a[-1].score_bits, struct.unpack_from("<I", source, 956)[0])

    def test_bit_patterns_and_size_rejection(self):
        blob = bytearray(960)
        for row, bits in enumerate((0x80000000, 0x7F800000, 0x7FC00001)):
            struct.pack_into("<I", blob, row*16+12, bits)
        a = s1.decode_host_results(blob)
        self.assertEqual((a[0].score_bits, math.copysign(1, a[0].score)), (0x80000000, -1))
        self.assertEqual(a[1].score, math.inf)
        self.assertTrue(math.isnan(a[2].score))
        self.assertEqual(a[2].score_bits, 0x7FC00001)
        for bad in (bytes(0), bytes(944), bytes(959), bytes(961), bytes(976), memoryview(bytes(1920))[::2]):
            with self.subTest(length=len(bad)), self.assertRaisesRegex(ValueError, "exactly 960"):
                s1.decode_host_results(bad)
        with self.assertRaisesRegex(ValueError, "layout"):
            s1.decode_host_results(blob, layout="invalid")


class Stock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parts, cls.identity = cdnn.load_firmware(s1.FIRMWARE if s1.FIRMWARE.is_file() else cdnn.FIRMWARE)
        cls.graphs = {name: cdnn.parse_cdnn(cls.parts[name]) for name in s1.MODELS}
        cls.audit = s1.audit(cls.parts, cls.identity, cls.graphs)

    def test_stock_boundaries_descriptors_and_numeric_statistics(self):
        self.assertEqual(self.audit["verified_segments"], 53)
        self.assertEqual(self.audit["member_sha256"], self.identity["member_sha256"])
        for name, count, start, end, first, weight_bytes, bias_bytes in (
            ("hm_d_nw", 66, 0x88C0, 0x33BF60, 0x38D00, 3118592, 36576),
            ("hm_d_nw_sng", 62, 0x78F0, 0x30C810, 0x37D30, 2932224, 34912),
        ):
            result = self.audit["models"][name]
            data = self.parts[name]
            self.assertEqual(result["parameter_arena"], {"offset": start, "bytes": end-start})
            self.assertEqual(result["format_counts"], {"weight": {"24/8": count}, "bias": {"25/32": count}})
            self.assertEqual(len(result["layers"]), count)
            cursor = first
            for row in result["layers"]:
                for kind, code, width in (("weight", 24, 8), ("bias", 25, 32)):
                    span = row[kind]
                    with self.subTest(name=name, layer=row["name"], kind=kind):
                        self.assertEqual(span["offset"], cursor)
                        cursor += span["bytes"]
                        self.assertLessEqual(cursor, result["proposal"]["block"]["offset"])
                        payload = memoryview(data)[span["offset"]:cursor]
                        self.assertEqual(upd.sha256(payload), span["sha256"])
                        raw = struct.unpack_from("<7I4s", data, span["descriptor_partition_offset"])
                        self.assertEqual(raw, (span["bytes"], *span["packed_dims"], code, width,
                                               bytes.fromhex(span["scale_bits_le_hex"])))
                        if kind == "weight":
                            values = np.frombuffer(payload, dtype="<i2")
                            stats = span["statistics"]["le_i16"]
                            self.assertEqual(span["statistics"]["stored_i8"]["zero_count"], bytes(payload).count(0))
                        else:
                            values = np.frombuffer(payload, dtype="<i4").reshape(-1, 2)
                            np.testing.assert_array_equal(values[:, 0], values[:, 1])
                            stats = span["statistics"]["stored_le_i32"]
                        self.assertEqual((stats["count"], stats["min"], stats["max"]),
                                         (values.size, values.min(), values.max()))
                        self.assertAlmostEqual(stats["mean"], float(values.mean()))
                        self.assertAlmostEqual(stats["std"], float(values.std()))
                        self.assertEqual(stats["zero_fraction"], np.count_nonzero(values == 0) / values.size)
                self.assertEqual(struct.pack("<f", row["weight"]["scale_f32"] * row["input_scale_f32"]).hex(),
                                 row["bias"]["scale_bits_le_hex"])
            self.assertEqual(cursor, result["proposal"]["block"]["offset"])
            self.assertEqual(sum(row["weight"]["bytes"] for row in result["layers"]), weight_bytes)
            self.assertEqual(sum(row["bias"]["bytes"] for row in result["layers"]), bias_bytes)
            self.assertEqual(cursor + self.graphs[name]["foreground_count"]*576, end)

    def test_rejects_coefficient_outside_arena_and_gaps(self):
        name = s1.MODELS[0]
        graph = copy.deepcopy(self.graphs[name])
        span = graph["layers"][1]["parameters"]["weight"]
        span["offset"] += 16
        with self.assertRaisesRegex(ValueError, "boundary or digest"):
            s1.coefficient_audit(self.parts[name], graph)
        span["offset"] = graph["parameter_arena"]["offset"]-16
        with self.assertRaisesRegex(ValueError, "outside parameter arena"):
            s1.coefficient_audit(self.parts[name], graph)

    def test_cross_model_and_shared_regression_fanout(self):
        rows = self.audit["cross_model"]
        self.assertEqual(Counter(row["role"] for row in rows),
                         {"backbone": 59, "person": 1, "person_face": 1, "box_regression": 1})
        self.assertEqual(len({tuple(row["left"]) for row in rows}), 62)
        self.assertEqual(len({tuple(row["right"]) for row in rows}), 62)
        self.assertTrue(all(not row["weight"]["byte_identical"] for row in rows))
        self.assertTrue(all(not row[kind]["scale_equal"] for row in rows for kind in ("weight", "bias")))
        self.assertEqual([row["left"][1] for row in rows if row["bias"]["byte_identical"]], ["upsample"])
        self.assertEqual([row["left"][1] for row in rows if not row["weight"]["outside_combined_half_lsb"]],
                         ["upsample"])
        for row, expected in zip(rows[-3:], ((39684, 356), (38090, 380), (87224, 730)), strict=True):
            self.assertEqual(tuple(row[k]["differing_bytes"] for k in ("weight", "bias")), expected)
        self.assertEqual(sum(r["weight"]["differing_bytes"] for r in rows[:-3]), 2354356)
        self.assertEqual(sum(r["bias"]["differing_bytes"] for r in rows[:-3]), 25486)
        self.assertIn({"role": "backbone", "left": [79, "uconv332"], "right": [79, "uconv312"]},
                      [{key: row[key] for key in ("role", "left", "right")} for row in rows])
        for name, pairs, shared in (("hm_d_nw", 15, 110), ("hm_d_nw_sng", 1, 94)):
            model = self.audit["models"][name]
            self.assertEqual(len(model["classification_pairs"]), pairs)
            self.assertTrue(all(not p[kind]["byte_identical"]
                                for p in model["classification_pairs"] for kind in ("weight", "bias")))
            self.assertEqual({p["box_layer"] for p in model["proposal_inputs"].values()}, {shared})
        self.assertTrue(self.audit["cross_model_proposal_block"]["byte_identical"])

    def test_upsample_has_exact_polyphase_layout_and_half_lsb_bound(self):
        for name in s1.MODELS:
            graph = self.graphs[name]
            result = self.audit["models"][name]["upsample"]
            self.assertEqual((result["zero_bytes"], result["nonzero_bytes"], result["bias_zero_bytes"]),
                             (24576, 8192, 2048))
            self.assertEqual((result["active_tiles"], result["active_lanes"], result["logical_kernels"]),
                             ([0, 128], [0, 1], 256))
            self.assertGreater(result["max_abs_error"], 0)
            self.assertLess(result["max_abs_error"], result["half_lsb"])
            weight = graph["layers"][76]["parameters"]["weight"]
            offset = weight["offset"]
            bad = bytearray(self.parts[name])
            bad[offset+128*128] = 1
            with self.assertRaisesRegex(ValueError, "lane or bias"):
                s1.upsample_audit(bad, graph)
            bad[offset+128*128] = 0
            # An identical bit change at every live lane survives the lane checks and breaks bilinearity.
            for i in range(128):
                for lane in (0, 1):
                    bad[offset+i*128+lane*8] ^= 0x40
            with self.assertRaisesRegex(ValueError, "bilinear half-LSB"):
                s1.upsample_audit(bad, graph)

    def test_proposal_geometry_and_mathematical_bounds(self):
        a, b = (s1.generate_proposal_anchors(self.graphs[name]) for name in s1.MODELS)
        np.testing.assert_array_equal(a, b)
        self.assertEqual(a.shape, (9600, 4))
        self.assertEqual(np.unique(a, axis=0).shape, (9600, 4))
        self.assertEqual(a.min(axis=0).tolist(), [-360, -344, 23.5, 25])
        self.assertEqual(a.max(axis=0).tolist(), [359.5, 230, 743, 599])
        np.testing.assert_array_equal(a[[0, 12, 24, -1]], [
            [-26.5, -10, 41.5, 25], [-64, -64, 79, 79], [-168, -344, 183, 359], [200, -104, 551, 599],
        ])
        grid = a.reshape(16, 24, 25, 4)
        expected = np.array([16, 0, 16, 0])
        self.assertTrue(np.all(np.diff(grid, axis=1) == expected))
        self.assertTrue(np.all(np.diff(grid, axis=0) == expected[[1, 0, 3, 2]]))
        for graph in self.graphs.values():
            blocks = [layer["parameters"]["proposal_parameters"] for layer in graph["layers"]
                      if layer["op"] == "Proposal"]
            self.assertEqual(len(blocks), graph["foreground_count"])
            self.assertTrue(all(x["bytes"] == 576 and
                                x["sha256"] == "7461e7b33db8209a3db89c4727927d4e09bca54e37530885d841bf21bfc5931e"
                                for x in blocks))

    def test_bounded_host_paths_and_semantics(self):
        host = self.audit["host"]
        self.assertEqual((host["rows"], host["row_bytes"], host["result_va"]), (60, 16, 0x29704B4))
        self.assertEqual((host["worker_entry_offset"], host["request_queue_va"]), (0xEDA4E, 0xC740DC))
        self.assertEqual((host["callback_offset"], host["callback_forwarded_rows"]), (0x215A06, 40))
        self.assertEqual([(x["source"], x["host"], x["name"], x["evidence"]) for x in host["fields"]], [
            (0, 0, "field_00", "UNKNOWN"), (4, 2, "x_a", "DISASM_VERIFIED"),
            (6, 4, "y_a", "DISASM_VERIFIED"), (8, 6, "x_b", "DISASM_VERIFIED"),
            (10, 8, "y_b", "DISASM_VERIFIED"), (12, 12, "score", "DISASM_VERIFIED"),
        ])
        mutated = bytearray(self.parts["program"])
        mutated[0xEDB3C] = 59
        with self.assertRaisesRegex(ValueError, r"unexpected ARM protocol operand at \+edb3c"):
            s1.audit_host({"program": mutated})

    def test_topology_is_deterministic_and_preserves_proposal_routes(self):
        for name, nodes, edges in (("hm_d_nw", 99, 128), ("hm_d_nw_sng", 91, 116)):
            graph = self.graphs[name]
            mermaid = s1.export_topology(graph, name, "mermaid")
            dot = s1.export_topology(graph, name, "dot")
            self.assertEqual(mermaid, s1.export_topology(graph, name, "mermaid"))
            self.assertEqual(dot, s1.export_topology(graph, name, "dot"))
            self.assertTrue(mermaid.startswith("flowchart LR\n"))
            self.assertTrue(dot.startswith(f'digraph "{name}" {{\n'))
            self.assertEqual(len(re.findall(r"^  n\d+\[", mermaid, re.M)), nodes)
            self.assertEqual(len(re.findall(r"^  n\d+ \[label=", dot, re.M)), nodes)
            self.assertEqual((mermaid.count("-->"), dot.count(" -> ")), (edges, edges))
            idx = next(l["index"] for l in graph["layers"] if l["name"] == "proposal1")
            self.assertIn(f'  n86 -->|"0:0 via Reshape/Softmax/Reshape"| n{idx}', mermaid)
            box = self.audit["models"][name]["proposal_inputs"]["person"]["box_layer"]
            self.assertIn(f'  n{box} -> n{idx} [label="0:1"];', dot)

    def test_deliverables_and_outputs_do_not_contain_key_or_weight_samples(self):
        key = upd.read_key(cdnn.KEY_FILE)
        markers = (key, key.hex().encode(), key.hex().upper().encode(),
                   base64.b64encode(key), base64.urlsafe_b64encode(key), key.hex(" ").encode())
        artifacts = {name: (ROOT/name).read_bytes() for name in FILES}
        artifacts["audit"] = json.dumps(self.audit, allow_nan=False).encode()
        for name in s1.MODELS:
            graph = self.graphs[name]
            for format in ("mermaid", "dot"):
                artifacts[f"{name} {format}"] = s1.export_topology(graph, name, format).encode()
            first = graph["layers"][1]["parameters"]["weight"]["offset"]
            sample = self.parts[name][first:first+64]
            self.assertFalse(any(marker in payload for marker in (sample, sample.hex().encode(), base64.b64encode(sample))
                                 for payload in artifacts.values()), "raw weight sample found")
        for name, payload in artifacts.items():
            self.assertFalse(any(marker in payload for marker in markers), f"key material in {name}")


if __name__ == "__main__":
    unittest.main()
