"""MC892 suite format, contract, and Cortex-A7 execution regressions."""

import copy
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from sdk.runtime import build_plugin as builder, demo, plugin_suite as suite, qemu_loader as loader
from sdk.tests import test_runtime_arm as arm


class SuiteContractTests(unittest.TestCase):
    def test_package_and_registry_agree_on_all_28_thumb_entries(self):
        registry = suite.read_registry()
        firmware, key = suite.stock.video.default_archive(), suite.stock.video.KEY
        report = suite.verify_firmware(registry, firmware, key)
        self.assertEqual(report["hook_count"], 28)
        self.assertEqual(len(report["components"]), 6)
        self.assertEqual(report["evidence"], "DISASM_VERIFIED")
        self.assertEqual(registry["safety_invariants"]["writes_allowed"], [])
        self.assertFalse(registry["safety_invariants"]["duration_change_authorized_by_registry"])
        drifted = copy.deepcopy(registry)
        hook = drifted["capabilities"]["osd_hud"]["hooks"]["eglSwapBuffers"]
        hook["entry_8b_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "prologue digest mismatch"):
            suite.verify_firmware(drifted, firmware, key)

    def test_registry_byte_drift_and_protected_ram_mutations_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "hooks_v24.json"
            path.write_bytes(suite.stock.REGISTRY.read_bytes() + b" ")
            with patch.object(suite.stock, "REGISTRY", path):
                with self.assertRaisesRegex(ValueError, "pinned registry"):
                    suite.read_registry()
        before = {"thermal.property": b"t", "power_shutdown_edge": b"p", "updater_entry": b"u"}
        for key in before:
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, "plugin changed protected state"):
                    suite.check_unchanged(before, {**before, key: b"!"})

    def test_verify_rejects_plugin_hash_and_thumb_header_drift(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            metadata = suite.build_suite(path)
            images = suite.verified_images(path)
            self.assertEqual(set(images), set(suite.PLUGINS))
            for name, image in images.items():
                self.assertEqual(suite.digest(image), metadata[name]["files"]["mc892p"]["sha256"])
            name = "live_frame_hud"
            plugin = path / f"{name}.mc892p"
            raw = images[name]
            plugin.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, "manifest SHA-256 mismatch"):
                suite.verified_images(path)
            invalid = bytearray(raw)
            invalid[28] &= 0xfe  # entry_offset Thumb bit
            plugin.write_bytes(invalid)
            with self.assertRaisesRegex(ValueError, "bounded Thumb offset"):
                suite.verified_images(path)

    def test_abort_trace_separates_rtos_and_linux(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "exceptions.log"
            path.write_text("Taking exception 5 [IRQ] on CPU 0\n"
                            "Taking exception 4 [Data Abort] on CPU 1\n"
                            "Taking exception 4 [Data Abort] on CPU 3\n"
                            "Taking exception 3 [Prefetch Abort] on CPU 3\n")
            self.assertEqual(suite.abort_counts(path), {
                "data_abort": {"by_cpu": [0, 1, 0, 1], "rtos_cpu0_to_cpu2": 1, "cpu3_linux_or_boot": 1},
                "prefetch_abort": {"by_cpu": [0, 0, 0, 1], "rtos_cpu0_to_cpu2": 0, "cpu3_linux_or_boot": 1},
            })


class SuiteCortexA7Tests(arm.IsolatedCortexA7Tests):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for name in ("live_frame_hud", "live_cap_audit"):
            builder.build(builder.HERE / "plugins" / f"{name}.c", cls.work)

    def test_frame_hud_aspects_luma_badge_and_exact_restore(self):
        task_index = loader.TASK_INDEX + 238 * 4

        def clear_stack_fixture():
            with self.rsp.physical_mode():
                self.write_words(task_index, 0)

        self.addCleanup(clear_stack_fixture)
        with self.rsp.physical_mode():
            self.write_words(loader.TICK, 0x12345678)
            self.write_words(0x028EFC98, 944)
            task = loader.TASKS + 238 * 324
            self.write_words(task, 0x54485244, 0, 0x08301234, 0x08301000, 0x08301fff, 0x1000)
            self.write_words(task + 48 * 4, 239)
            self.write_words(task_index, task)
            self.write_words(0x04795DB8, 0x00abbc01)
            padding = loader.FRAME_ADDRESSES[1] + 4 * loader.WIDTH
            self.write_words(padding, 0xcafecafe)
            self.write_words(loader.FRAME_ADDRESSES[1], 0xffffffff)
            self.write_words(loader.FRAME_ADDRESSES[1] + 32, 0xff00ff00)
        for aspect, bounds in zip(suite.ASPECTS, ((0, 127, 1024, 428), (0, 53, 1024, 576),
                                                 (57, 0, 909, 682)), strict=True):
            with self.subTest(aspect=aspect):
                cpu = suite.SuiteWindow(self.rsp, self.qmp)
                cpu.frame_address = loader.FRAME_ADDRESSES[1]
                cpu.flags = suite.frame_flags(aspect, 180, 0x350)
                raw = loader.run_paused(cpu, self.image("live_frame_hud"), self.work, check_display=False)
                records = {r["type"]: r for r in raw["entry"]["records"]}
                guide = records["frame_guides"]
                self.assertEqual(tuple(guide[k] for k in ("left", "top", "width", "height")), bounds)
                status = records["frame_status"]
                self.assertEqual(tuple(status[k] for k in ("mode", "tick", "battery_adc",
                                                           "stack_saved_sp_free_bytes")),
                                 (944, 0x12345678, 0x350, 0x234))
                luma = records["frame_luma"]
                self.assertEqual(tuple(luma[k] for k in ("samples", "sum", "bright", "zebra_marks")),
                                 (128 * 86, 255 + 182, 2, 1))
                self.assertEqual(records["frame_boundary"]["pre_swap_callback"], 0x00abbc01)
                self.assertEqual(raw["frame"]["restored_sha256"], raw["frame"]["before_sha256"])
                self.assertGreater(raw["frame"]["changed_pixels"], 3000)
                self.assertEqual(raw["entry"]["data_aborts"] + raw["toggle"]["data_aborts"], 0)
                self.assertEqual(len(cpu.raw_reports), 2)
        with self.rsp.physical_mode():
            self.assertEqual(self.rsp.memory(padding, 4), struct.pack("<I", 0xcafecafe))

    def test_zebra_disabled_and_all_bright_patch_bound(self):
        for threshold, expected in ((None, 0), (0, 1408)):
            with self.subTest(threshold=threshold):
                cpu = suite.SuiteWindow(self.rsp, self.qmp)
                cpu.flags = suite.frame_flags("2.39:1", threshold, None)
                report = loader.run_paused(cpu, self.image("live_frame_hud"), self.work, check_display=False)
                luma = report["entry"]["records"][3]
                self.assertEqual(luma["zebra_marks"], expected)
                self.assertEqual(report["entry"]["records"][2]["battery_adc"], 0xffffffff)
                self.assertEqual(report["frame"]["before_sha256"], report["frame"]["restored_sha256"])

    def test_cap_audit_reads_all_four_surfaces_and_guards_untrusted_pointers(self):
        registry = suite.read_registry()
        caps = registry["capabilities"]
        descriptor = caps["lut_view_assist"]["upload"]
        thermal = caps["record_duration"]["thermal_property"]["record_va"]
        fixture = bytes(range(12))
        with self.rsp.physical_mode():
            for row in caps["all_i_400m"]["ui_attribute_rows"]:
                self.write_words(row["ram_va"], *row["fields_le32"])
            self.write_words(0x0015fd58, 47 << 16)
            self.write_words(0x02904684, 51 << 16 | 0x100)
            self.write_words(0x026d934c, 2)
            self.write_words(0x049e25bc, 125)
            self.write_words(0x049e25e0, 1799 * 90_000, 1799, 1800)
            loader.physical_write(self.rsp, thermal, fixture, 0x4000, 0x18000000)
            self.write_words(0x026ce100, 0x166c00, 0xdeadbeef, 0x168400, 0x169000)
            self.write_words(0x166c00, 0x0001beef)
            for bank, count in enumerate(descriptor["bank_counts"]):
                self.write_words(descriptor["descriptor_va"] + bank * 8, count, 0xf0000000 + 4 * bank)
            self.write_words(0x04816160, 0x1234, 0, 0, 0x5678)
            self.write_words(0x02c85510, 0x8765)
        cpu = suite.SuiteWindow(self.rsp, self.qmp)
        ranges = {**suite.audit_regions(registry), **suite.SAFETY_CODE}
        protected = suite.snapshot(cpu, ranges, check_mapping=True)
        result = loader.run_paused(cpu, self.image("live_cap_audit"), self.work)
        suite.check_unchanged(protected, suite.snapshot(cpu, ranges))
        self.assertEqual(result["entry"]["data_aborts"], 0)
        records = result["entry"]["records"]
        self.assertEqual(result["entry"]["overwritten"], 0)
        by_name = {r["type"]: r for r in records}
        self.assertEqual(by_name["audit_video"]["ui_rows_matched"], 18)
        self.assertEqual(by_name["audit_video"]["source_qid"], 47)
        self.assertEqual(by_name["audit_video"]["selected_qid"], 51)
        self.assertEqual(by_name["audit_video_gate"]["clock_selector"], 2)
        self.assertEqual(by_name["audit_duration"]["effective_seconds"], 1799)
        self.assertEqual(by_name["audit_duration"]["budget_units"], 1799 * 90_000)
        self.assertEqual(by_name["audit_duration"]["accumulated_ticks"], 125)
        self.assertEqual(by_name["audit_thermal"]["fnv1a_12"], suite.fnv1a(fixture))
        slots = [r for r in records if r["type"] == "audit_lut_slot"]
        self.assertEqual([r["address_or_header_match"] for r in slots], [2, 0, 1, 1])
        self.assertEqual(by_name["audit_lut"]["parser_thumb_pointer"], 0x56c58f)
        self.assertEqual(by_name["audit_lut"]["descriptor_points"], 729)
        self.assertEqual(by_name["audit_swap"]["egl_surface"], 0x5678)
        self.assertEqual(by_name["audit_scanout"]["egl_thumb_pointer"], 0x38f5e3)


class RetailSuiteTests(unittest.TestCase):
    def test_four_plugins_on_read_only_stock_nand(self):
        with tempfile.TemporaryDirectory(prefix="mc892-retail-suite-") as temp:
            report = suite.run(demo.DEFAULT_QEMU, demo.DEFAULT_NAND, Path(temp),
                               suite.stock.video.default_archive(), suite.stock.video.KEY, "16:9", None)
            self.assertEqual(report["evidence"], "QEMU_VERIFIED")
            self.assertEqual(set(report["plugins"]), set(suite.PLUGINS))
            self.assertEqual(report["firmware_verification"]["hook_count"], 28)
            self.assertEqual(report["exceptions"]["data_abort"]["rtos_cpu0_to_cpu2"], 0)
            self.assertTrue(report["nand"]["unchanged"])
            self.assertTrue(report["safety"]["thermal_record_disjoint_and_unchanged"])
            self.assertTrue(report["safety"]["power_off_input_unchanged"])
            self.assertIn("updater_signature_verification_call", report["safety"]["ranges"])
            frame = report["plugins"]["live_frame_hud"]["frame"]
            self.assertEqual(frame["restored_sha256"], frame["before_sha256"])
            for name in ("before", "after", "restored"):
                png = Path(temp) / "live_frame_hud" / f"{name}.png"
                self.assertTrue(png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
            binary = Path(temp) / "live_cap_audit" / "entry.mrt1"
            self.assertEqual(binary.stat().st_size, 784)
            self.assertEqual(binary.read_bytes()[:4], b"MRT1")
