"""Live, read-only regression against the original MC892 V2.40 UPD member."""

from hashlib import sha256
import json
import subprocess
import sys
import unittest

import s1_plugin_hooks_re as audit
from s1_verify_repo import invalid_json_constant, unique_object
from sdk.registry.verify import verify


class PluginHooksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parts = audit.load_parts(audit.video.default_archive(), audit.video.KEY)
        cls.registry_bytes = audit.REGISTRY.read_bytes()
        cls.registry = json.loads(cls.registry_bytes, object_pairs_hook=unique_object,
                                  parse_constant=invalid_json_constant)
        cls.generated = audit.analyze_parts(cls.parts)
        cls.capabilities = cls.registry["capabilities"]

    def test_registry_regenerates_byte_for_byte(self):
        self.assertEqual(audit.render(self.generated).encode("utf-8"), self.registry_bytes)
        self.assertEqual(audit.render(audit.analyze_parts(self.parts)).encode("utf-8"),
                         self.registry_bytes)
        self.assertEqual(set(self.capabilities), {"all_i_400m", "record_duration",
                                                  "lut_view_assist", "osd_hud"})

    def test_every_entry_prologue_against_live_firmware(self):
        seen = set()
        for group, capability in self.capabilities.items():
            self.assertTrue(capability["hooks"], group)
            for name, site in capability["hooks"].items():
                with self.subTest(group=group, name=name):
                    component = site["component"]
                    offset = site["va"] - self.registry["components"][component]["link_base"]
                    self.assertNotIn(site["va"], seen)
                    seen.add(site["va"])
                    self.assertEqual(site["offset"], offset)
                    self.assertEqual(site["va"] & 1, 0)
                    self.assertEqual(site["thumb_pointer"], site["va"] + 1)
                    first8 = self.parts[component][offset:offset + 8]
                    self.assertEqual(len(first8), 8)
                    self.assertEqual(sha256(first8).hexdigest(), site["entry_8b_sha256"])
                    self.assertEqual(site["evidence"], audit.DISASM)
        self.assertEqual(len(seen), 28)
        for name, component in self.registry["components"].items():
            self.assertEqual(sha256(self.parts[name]).hexdigest(), component["sha256"])

    def test_400m_formats_and_ram_are_distinct_from_stock_templates(self):
        video = self.capabilities["all_i_400m"]
        qids = {0x2F, 0x33, 0x35, 0x3B, 0x3E, 0x41, 0x46, 0x49, 0x4C,
                0x84, 0x8A, 0x8C, 0x8F, 0x93, 0x96, 0x9B, 0x9E, 0xA1}
        self.assertEqual(set(video["qids"]), qids)
        self.assertEqual({row["qid"] for row in video["format_codec_paths"]}, qids)
        self.assertEqual(len({row["format_id"] for row in video["format_codec_paths"]}), 18)
        self.assertEqual(len({clock["profile_offset"] for row in video["format_codec_paths"]
                              for clock in row["clocks"]}), 12)
        for template in [*video["tables"]["stock_const_link_va"].values(),
                         *video["tables"]["fallback_extra_const_link_va"]]:
            self.assertFalse(qids.intersection(template["qids"]))
        for row in video["ui_attribute_rows"]:
            self.assertNotEqual(row["source_va"], row["ram_va"])
            self.assertEqual(row["fields_le32"][5], 400)
        self.assertEqual(video["ram_state"]["selected_qid_copy"]["va"], 0x02904686)
        self.assertEqual(video["end_to_end_recordable"], audit.NOT_RUN)

    def test_duration_callers_and_safety_evidence(self):
        duration = self.capabilities["record_duration"]
        self.assertEqual([row["va"] for row in duration["incoming_direct_thumb_bl"]], [0x13F6EA4, 0x13F78A6])
        self.assertEqual({row["format_id"]: row["clock_zero"] for row in duration["mode3_examples"]},
                         {612: 600, 643: 46980, 673: 900, 679: 1799})
        self.assertEqual(duration["ram_state"]["calculated_limit_seconds"]["va"], 0x049E25E8)
        self.assertEqual(duration["ram_state"]["effective_budget_units"]["va"], 0x049E25E0)
        self.assertEqual(duration["ram_state"]["accumulated_ticks"]["va"], 0x049E25BC)
        self.assertEqual(duration["duration_stop_reason"], 0x50000005)
        self.assertEqual(duration["mode3_budget_units_per_second"], 90_000)
        safety = self.registry["safety_invariants"]
        self.assertEqual(safety["writes_allowed"], [])
        self.assertFalse(safety["duration_change_authorized_by_registry"])
        self.assertEqual(duration["live_safety_isolation"], audit.NOT_RUN)

    def test_lut_packed_extent_and_mmio_upload(self):
        lut = self.capabilities["lut_view_assist"]
        self.assertEqual([row["va"] for row in lut["incoming_direct_thumb_bl"]], [0x3F29F2])
        parser, upload = lut["parser"], lut["upload"]
        self.assertEqual((parser["input_grids"], parser["output_grid"]), ([9, 17], 9))
        self.assertEqual(parser["buffer_used_bytes"], 2920)
        self.assertEqual([row["buffer_va"] for row in parser["buffer_slots"]],
                         [0x166C00, 0x167800, 0x168400, 0x169000])
        self.assertEqual(sum(upload["bank_counts"]), 729)
        self.assertEqual(max(upload["bank_counts"]), 125)
        self.assertEqual(upload["mmio_contexts"][0]["bank_select_va"], 0x7C050B00)
        self.assertEqual(upload["mmio_contexts"][0]["word_window_va"], 0x7C051E00)
        self.assertEqual(upload["hardware_other_grid_support"], audit.UNKNOWN)

    def test_hud_callback_reachability_and_hardware_boundary(self):
        hud = self.capabilities["osd_hud"]
        self.assertEqual([row["va"] for row in hud["incoming_direct_thumb_bl_to_swap"]],
                         [0xF6B2DC, 0xF72446, 0xF72698])
        boundary = hud["frame_boundary"]
        self.assertEqual(boundary["ram_callback"]["va"], 0x04795DB8)
        self.assertEqual(boundary["indirect_call_va"], 0xF70900)
        self.assertFalse(boundary["covers_all_stock_swaps"])
        self.assertEqual({tid: row["entry_thumb_pointer"] for tid, row in hud["tasks"].items()},
                         {"9": 0x2B6DB1, "236": 0x3CF3F9, "239": 0xF6F287, "240": 0xF617A5})
        self.assertEqual(hud["stock_qemu_reference"]["visible_framebuffer_pa"], 0x08CBE800)
        surfaces = self.registry["runtime_entry_surfaces"]
        self.assertEqual([surfaces[name]["classification"] for name in ("sd", "ptp", "linux")],
                         [audit.HARDWARE_UNKNOWN] * 3)
        self.assertEqual([row["opcode"] for row in surfaces["ptp"]["operations"]],
                         [0x9102, 0x9103, 0x9104, 0x9801, 0x9802, 0x9803, 0x9805])
        self.assertEqual(surfaces["ptp"]["unadvertised_default_response"], 0x2005)
        self.assertEqual(surfaces["qemu"]["qemu_ram_plugin_ready"], [])

    def test_contract_rejects_changed_instruction(self):
        va = 0x2B6DF6
        offset = va - audit.BASES["program"]
        program = self.parts["program"]
        changed = program[:offset] + b"\x00\xbf" + program[offset + 2:]
        with audit.Thumb() as thumb:
            image = audit.Image(dict(self.parts, program=changed), thumb)
            with self.assertRaisesRegex(ValueError, "instruction mismatch at 0x2b6df6"):
                image.edges((va, "bl", 0x29981C))

    def test_existing_sdk_and_repository_verifiers(self):
        self.assertEqual(verify()["graphics"], 43)
        abi_path = audit.ROOT / "sdk/registry/abi_v24.json"
        abi = json.loads(abi_path.read_bytes(), object_pairs_hook=unique_object)
        swap, = [row for row in abi["symbols"] if row["name"] == "eglSwapBuffers"]
        hook = self.capabilities["osd_hud"]["hooks"]["eglSwapBuffers"]
        for field in ("component", "va", "thumb_pointer", "entry_8b_sha256"):
            self.assertEqual(swap[field], hook[field])
        result = subprocess.run([sys.executable, "-B", "research/probes/s1_verify_repo.py", "registries", "--json"],
                                cwd=audit.ROOT, capture_output=True, timeout=60, check=True)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["checks"]["sdk_self_check"]["status"], "PASS")
        self.assertIn({"file": "sdk/registry/hooks_v24.json", "status": "PASS"}, report["files"])


if __name__ == "__main__":
    unittest.main()
