"""MC892 RTOS checks for synthetic inputs, pinned firmware and saved runtime evidence."""

from contextlib import redirect_stderr
from collections import Counter
from fractions import Fraction
import hashlib
import io
import json
from pathlib import Path
import re
import struct
import unittest
from unittest.mock import patch

from inspect_container import ContainerError
import s1_rtos_probe as probe


class SyntheticChecks(unittest.TestCase):
    rows = [
        (0x100, 0, 0x1000, 0xDEAD), (0x80, 0x100, 0xDEAD, 0x2000),
        (0x10, 0xDEAD, 0x5000, 0x6000), (0, 0xDEAD, 0xDEAD, 0xDEAD),
    ]

    def test_domain_edges_require_callee_state_and_exclude_known_sites(self):
        # ARM BL stays ARM. ARM BLX and Thumb B.n can reach a Thumb entry.
        data = struct.pack("<2I", 0xEB000000, 0xFAFFFFFF) + bytes.fromhex("fee7")
        bases = {"program": 0x1000}
        graph = probe.address_domain_edges({"program": data}, bases, {0x1008})
        self.assertEqual(graph, {"program": [(0x1004, 0x1008, "A32", "BLX"),
                                             (0x1008, 0x1008, "T16", "B.n")]})
        expected = struct.pack("<IIBBIIBB", 0x1004, 0x1008, 0, 3, 0x1008, 0x1008, 1, 0)
        self.assertEqual(probe.domain_edge_digest(graph), hashlib.sha256(expected).hexdigest())
        self.assertEqual(probe.address_domain_edges({"program": data}, bases, {0x1008}, (0x1008,)),
                         {"program": graph["program"][:1]})

    def test_key_adc_boundaries_previous_direction_and_preserved_byte(self):
        rows = [[0, 148, 188, 224, 264, 300], [0, 168, 204, 244, 280, 320],
                [528, 568, 604, 644, 680, 1023], [512, 548, 588, 624, 664, 1023]]
        for sample, previous, expected in (
            (300, 300, (0x800000, 99)), (300, 299, (0x800000, 4)),
            (301, 300, (0, 0)), (527, 528, (0, 0)), (528, 528, (0x1000000, 4)),
            (550, 551, (0x1000000, 1)), (550, 550, (0x1000000, 4)),
            (1022, 1023, (0x1000000, 5)), (1023, 1023, (0x1000000, 99)),
        ):
            with self.subTest(sample=sample, previous=previous):
                self.assertEqual(probe.key_sample(rows, sample, previous, 99, [4, 1, 3, 2, 5]), expected)
        with self.assertRaises(ContainerError):
            probe.key_sample(rows, 1024, 0, 0, [4, 1, 3, 2, 5])

    def test_key_thresholds_use_fix_words_and_reject_partial_input(self):
        data = bytearray(0x32)
        struct.pack_into("<9H", data, 0x20, 506, 67, 30, 13, 0, 0, 908, 67, 30)
        first = probe.key_thresholds(data, 0)
        struct.pack_into("<H", data, 0x26, 14)
        second = probe.key_thresholds(data, 0)
        self.assertEqual(second[0][1], first[0][1]+1)
        self.assertEqual(second[2][-1], 1023)
        with self.assertRaises(ContainerError):
            probe.key_thresholds(data[:-1], 0)

    def test_table_domains_alignment_and_boundaries(self):
        for args, expected in (
                ((0, 1, 2), (0x1000, 0)), ((0x40, 1, 2), (0x1040, 0)),
                ((0xFF, 1, 2), (0x10FF, 2)), ((0x10FF, 2, 1), (0xFF, 2)),
                ((0x100, 1, 2), (0x100, 3)), ((0x100, 1, 3), (0x2000, 0)),
                ((0x5010, 2, 3), (0x5010, 3)), ((0x5001, 2, 3), (0x6001, 2))):
            with self.subTest(args=args):
                self.assertEqual(probe.window_lookup(self.rows, *args), expected)

    def test_table_sentinel_is_a_column_value(self):
        rows = [(0x20000, 0, 0x40000, 0xDEAD), *self.rows[1:]]
        self.assertEqual(probe.window_lookup(rows, 0xDEAD, 1, 2), (0x4DEAD, 2))
        self.assertEqual(probe.window_lookup(rows, 0xDEAD, 1, 3), (0xDEAD, 3))
        for table, address, column in ((rows[:3], 1, 1), (rows, -1, 1), (rows, 1, 4)):
            with self.subTest(table=table, address=address, column=column), self.assertRaises(ContainerError):
                probe.window_lookup(table, address, column, 2)

    def test_initialized_data_respects_copy_extent(self):
        rom = bytes(range(32))
        row = {"operation": "copy", "destination": 0x8000, "size": 8, "r0": probe.BASE + 12}
        self.assertEqual(probe.initial_word(rom, row, 0x8004), 0x13121110)
        for r, addr in ((row, 0x7FFC), (row, 0x8005), ({**row, "operation": "zero"}, 0x8000),
                        ({**row, "r0": probe.BASE+31}, 0x8000)):
            with self.subTest(row=r, address=addr), self.assertRaises(ContainerError):
                probe.initial_word(rom, r, addr)

    def test_adr_and_exact_text(self):
        b = bytes.fromhex("00 00 01 a3") + b"....ABC\0"
        self.assertEqual(probe.text_operand(b, 2, b"ABC"), 8)
        for pos, expected in ((1, b"ABC"), (0, b"ABC"), (2, b"AB"), (12, b"ABC")):
            with self.subTest(pos=pos, expected=expected), self.assertRaises(ContainerError):
                probe.text_operand(b, pos, expected)

    def test_thumb_bl_signed_alignment(self):
        pair = bytes.fromhex("00 f0 00 f8 ff f7 fe ff")
        self.assertEqual(probe.thumb_bl_sites(pair, 4), [0, 4])
        self.assertEqual(probe.thumb_bl_sites(pair[:-1], 4), [0])
        self.assertEqual(probe.thumb_bl_sites(b"\0"+pair, 5), [])
        self.assertEqual(probe.thumb_bl_sites(bytes.fromhex("00 f0 00 e8"), 4), [])

    def test_initializer_checks_failure_edge_and_terminator(self):
        code = bytes.fromhex("00 b1 fe e7 00 bd")
        self.assertEqual(list(probe.boot_path(code, 0, len(code))),
                         [(0, "cbz", "r0, 0x4"), (4, "pop", "{pc}")])
        for bad in (bytes.fromhex("00 b1 00 bf 00 bd"), bytes.fromhex("00 b1 fe e7 00 bf"),
                    bytes.fromhex("00 bd 00 bd"), bytes.fromhex("00 d0 fe e7 00 bd")):
            with self.subTest(bad=bad), self.assertRaises(ContainerError):
                list(probe.boot_path(bad, 0, len(bad)))

    def test_task_configuration_dataflow(self):
        trace = [(0, "sub", "sp, #148"), (2, "mov", "r1, sp"), (4, "mov", "r4, sp")]
        values = [2, 0, 0x1021, 17, 0x600, 0x8000]
        for i, value in enumerate(values):
            trace += [(6+4*i, "movw", f"r5, #{value}"), (8+4*i, "stmia", "r4!, {r5}")]
        trace += [(30, "movs", "r0, #12"), (32, "bl", hex(probe.CRE_TSK))]
        records, calls = probe.task_configs(b"", trace)
        self.assertEqual(records, [(32, 12, values)])
        self.assertEqual(calls, {probe.CRE_TSK: 1})
        with self.assertRaises(ContainerError):
            probe.task_configs(b"", trace[:4] + trace[-2:])
        with self.assertRaises(ContainerError):
            probe.task_configs(b"", trace[:-1] + [(32, "bl", "0x100"), (34, "bl", hex(probe.CRE_TSK))])
        with self.assertRaises(ContainerError):
            probe.task_configs(b"", [(0, "bl", "0x100"), (4, "mov", "r4, r0")])

    def test_stack_distribution_handles_repeated_sizes_and_two_middle_values(self):
        def rec(tid, size):
            return (0, tid, [0, 0, 1, 1, size, 0])
        records = [rec(4, 9), rec(2, 3), rec(3, 8), rec(1, 3)]
        s = probe.configured_stacks(records)
        self.assertEqual(s["middle_pair_bytes"], [3, 8])
        self.assertEqual(s["median_bytes"], 5.5)
        self.assertEqual((s["minimum_bytes"], s["maximum_bytes"], s["sum_configured_bytes"]), (3, 9, 23))
        self.assertEqual(s["by_size"][0], {"bytes": 3, "count": 2, "task_ids": [1, 2]})
        for invalid in ([], records + [rec(4, 3)], [rec(1, 0)]):
            with self.assertRaises(ContainerError):
                probe.configured_stacks(invalid)

    def test_task_body_follows_branches_and_rejects_unknown_edges(self):
        raw = bytes.fromhex("00 e0 70 47 00 bd")
        self.assertEqual(set(probe.thumb_task_body(raw, 0, len(raw))), {0, 4})
        for invalid in (bytes.fromhex("00 47"), bytes.fromhex("00 bf"), bytes.fromhex("01 e0 00 bd")):
            with self.assertRaises(ContainerError):
                probe.thumb_task_body(invalid, 0, len(invalid))

    def test_homogeneous_runs_boundaries_and_digests(self):
        raw = b"\0"*15 + b"!" + b"\0"*16 + b"\xff"*256 + b"!" + b"\xff"*4096 + b"\0"
        ref = {"00": ([(0, 15), (16, 32), (4385, 4386)], [2, 1, 0, 0]),
               "FF": ([(32, 288), (289, 4385)], [0, 0, 1, 1])}
        base = 0x400
        actual = probe.homogeneous_bytes(raw, base)
        self.assertEqual(actual["link_interval"], [base, base+len(raw)])
        for key, (expected, bins) in ref.items():
            found = actual["runs"][key]
            encoded = b"".join(struct.pack("<QQ", a+base, b+base) for a, b in expected)
            self.assertEqual(found["boundary_sha256"], hashlib.sha256(encoded).hexdigest())
            self.assertEqual((found["counts_by_length"], found["run_count"]), (bins, len(expected)))
        self.assertEqual(probe.data_field_fill(raw, 30, 35, base),
                         {"00": [[base+30, base+32]], "FF": [[base+32, base+35]]})
        self.assertEqual(probe.homogeneous_bytes(b"", 0)["runs"]["00"]["run_count"], 0)
        self.assertEqual(probe.homogeneous_bytes(b"\0", 0xFFFFFFFF)["link_interval"][1], 1 << 32)
        with self.assertRaises(ContainerError):
            probe.homogeneous_bytes(b"\0\0", 0xFFFFFFFF)

    def test_c7_encodings_masks_forms_and_alignment(self):
        for mode, form, src, group, pc in (
                ("A32", "MCR", "15 1f 07 ee", [5, 0, 1], 0),
                ("A32", "MCR", "5a 0f 07 1e", [10, 2, 1], 0),
                ("T32", "MCR", "07 ee 15 1f", [5, 0, 1], 0),
                ("T32", "MCR2", "07 fe 5e ff", [14, 2, 1], 1)):
            with self.subTest(src=src):
                raw = bytes.fromhex(src)
                result = probe.cache_c7_census(raw)[mode][form]
                self.assertEqual((result["by_crm_opc2"], result["rt_15"]), ([group], pc))
                self.assertTrue(probe.objdump_rows(raw, 0, mode == "T32")[0][2].startswith("mcr"))
                self.assertEqual(probe.cache_c7_census(b"!"+raw)[mode][form]["candidates"], 0)
        for src in ("15 1f 17 ee", "15 1f 27 ee", "05 1f 07 ee", "15 1e 07 ee", "07 ee 15"):
            self.assertFalse(any(f["candidates"] for m in probe.cache_c7_census(bytes.fromhex(src)).values()
                                 for f in m.values()))

    def test_review_verifies_operands_and_bytes(self):
        data = bytes.fromhex("01 20 70 47")
        witness = probe.review(data, 0, 4, [(0, "movs", "r0, #1"), (2, "bx", "lr")])
        self.assertEqual(witness["sha256"], hashlib.sha256(data).hexdigest())
        for bad in (bytes.fromhex("02 20 70 47"), data[:3]):
            with self.subTest(bad=bad), self.assertRaises(ContainerError):
                probe.review(bad, 0, 4, [(0, "movs", "r0, #1")])

    def test_license_detection_retains_context(self):
        heading = "FreeRTOS V9.0.0"
        data = b"x" + ("XLR\0" + heading + " - Copyright (C) 2016 Real Time Engineers Ltd. www.FreeRTOS.org").encode("utf-16-le")
        data += heading.encode() + b"\0vTaskDelay\0"
        report = probe.freertos_context(data)
        item, = report["utf16_version_occurrences"]
        self.assertFalse(item["even_offset"])
        self.assertTrue(all(item[k] for k in ("copyright_in_same_heading", "publisher_in_passage",
                                             "license_url_in_passage", "preceding_xlr_label")))
        self.assertEqual((report["ascii_version_count"], report["kernel_name_counts"]["vTaskDelay"]["ascii"]), (1, 1))
        isolated, = probe.freertos_context(heading.encode("utf-16-le"))["utf16_version_occurrences"]
        self.assertFalse(isolated["copyright_in_same_heading"] or isolated["preceding_xlr_label"])
        self.assertEqual(report["scheduler_execution"], "UNKNOWN")

    def test_sound_rows_detect_bad_sizes_and_ids(self):
        base = 0x3000
        def fixture(ident=1, address=base+68, length=4):
            return (probe.SOUND_ROW.pack(0, base+64, 0, 0, 0, 4, 0, 0) +
                    probe.SOUND_ROW.pack(ident, address, 0, 0, 0, length, 0, 0) + bytes(8))
        self.assertEqual(probe.sound_table(fixture(), 0, 2, base)["lengths"], [4, 4])
        for data, count in ((fixture(2), 2), (fixture(length=0), 2), (fixture(address=base+69), 2),
                            (fixture()[:40], 2), (fixture(), 0)):
            with self.subTest(count=count), self.assertRaises(ContainerError):
                probe.sound_table(data, 0, count, base)

    def test_cross_component_call_uses_link_origin(self):
        parts = {"program": bytes(64), "module": bytes.fromhex("00 f0 00 f8")}
        modules = {"module": {"link_interval": [probe.BASE+16, probe.BASE+20]}}
        call = probe.linked_call(parts, modules, "module", 0, True, 20)
        self.assertEqual(call["target_component_offset"], 20)
        with self.assertRaises(ContainerError):
            probe.linked_call(parts, modules, "module", 0, True, 4)

    def test_registry_drift_exits_with_failure(self):
        with patch.object(probe, "analyze", return_value={"schema":"different"}), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as exited:
                probe.main(["--verify"])
        self.assertEqual(exited.exception.code, 1)

    def test_other_member_rejected_before_key_access(self):
        with patch("qemu.s1_hle_runner.upd.load", return_value=(memoryview(bytes(768)), 0)), \
                patch("qemu.s1_hle_runner.upd.read_key") as read_key:
            with self.assertRaisesRegex(ValueError, "unexpected UPD member SHA-256"):
                probe.load_stock(None, None)
            read_key.assert_not_called()


class RuntimeSnapshotChecks(unittest.TestCase):
    phases = ("cpu3_handoff", "post_handoff_final")
    sha256_pattern = r"\A[0-9a-f]{64}\Z"

    @classmethod
    def setUpClass(cls):
        registry = Path(__file__).resolve().parents[2] / "registry"
        cls.raw = (registry / "mc892_runtime_snapshot.json").read_text(encoding="ascii")
        cls.data = json.loads(cls.raw)
        cls.static = json.loads((registry / "mc892_rtos_abi.json").read_text(encoding="utf-8"))

    def test_receipt_provenance_and_no_key_material(self):
        self.assertEqual(set(self.data), {"schema", "provenance", "loader3_reference",
                                          "threadx_interpretation", "snapshots", "cross_run"})
        self.assertEqual(self.data["schema"], "mc892-runtime-snapshot-v1")
        self.assertEqual(set(self.data["snapshots"]), set(self.phases))
        self.assertEqual(set(self.data["cross_run"]), set(self.phases))
        p = self.data["provenance"]
        self.assertEqual((p["main_baseline"], p["measurement_commit"]), ("53dd1cf", "e80600c"))
        self.assertEqual((p["machine"], p["accelerator"], p["vcpus"]), ("mc892", "tcg", 4))
        self.assertEqual(p["qemu_version"], "QEMU emulator version 8.2.2")
        self.assertEqual(p["boot_input"], "retail_nand_zero_shim")
        self.assertEqual(p["status"], "QEMU_VERIFIED")
        self.assertIs(p["hardware_verified"], False)
        self.assertEqual(p["hardware_status"], "NOT_RUN")
        self.assertEqual(p["nand_sha256"], "3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414")
        self.assertTrue(p["source_directory"].endswith("/e2e-logs/mc892-t3a-s1s4-run"))
        self.assertEqual((p["primary_run"], p["comparison_run"]), ("retail-direct", "retail-path-audit"))
        self.assertEqual(set(p["runs"]), {p["primary_run"], p["comparison_run"]})
        for name, pid, duration, run_id in (
            ("retail-direct", 836709, 17.309, "1ee48746-a97d-4391-94e3-6dc58f06605e"),
            ("retail-path-audit", 838247, 21.401, "80ad9112-7e21-4665-82bc-85d3c009761d"),
        ):
            with self.subTest(run=name):
                run = p["runs"][name]
                self.assertEqual((run["pid"], run["duration_seconds"], run["run_id"]), (pid, duration, run_id))
                self.assertEqual(run["status"], "QEMU_VERIFIED")
                self.assertEqual(run["nand_sha256_after"], p["nand_sha256"])
                files = {"runtime_state.json", "summary.json"}
                if name == "retail-direct":
                    files.add("events.jsonl")
                self.assertEqual(set(run["source_sha256"]), files)
                for digest in run["source_sha256"].values():
                    self.assertRegex(digest, self.sha256_pattern)
                self.assertEqual(set(run["stages"]), {"S1", "S2", "S3", "S4"})
                for stage, expected_count in zip(("S1", "S2", "S3", "S4"), (2, 4, 3, 3)):
                    record = run["stages"][stage]
                    self.assertEqual(record["status"], "QEMU_VERIFIED")
                    self.assertEqual(len(record["evidence"]), expected_count)
                    self.assertTrue(all(value is True for value in record["evidence"].values()))

        # Accept digest-sized hex fields, never AES-128 literals, opaque Base64 or raw command data.
        self.assertFalse(bool(re.search(r"(?i)(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])", self.raw)))
        self.assertFalse(bool(re.search(r'"[A-Za-z0-9+/_-]{22}=="', self.raw)))
        self.assertFalse(bool(re.search(r'(?i)S1-key\.txt|"(?:argv|env|key|key_file|secret|private_key)"', self.raw)))

    def test_mmu_short_identity_and_linux_lpae_roots(self):
        baseline = self.data["loader3_reference"]
        self.assertEqual(baseline["identity_section_attributes"],
                         self.static["address_domains"]["loader_l1_attribute_ranges"])
        static_mmu = self.static["memory"]["loader3"]
        bases = [row["base"] for row in static_mmu["tables"]]
        self.assertEqual(baseline["l1_bases_pa"], bases)
        self.assertEqual(baseline["section_bytes"], static_mmu["section_bytes"])
        section_bytes = baseline["section_bytes"]
        words = [va | attrs for lo, hi, attrs in baseline["identity_section_attributes"]
                 for va in range(lo, hi, section_bytes)]
        self.assertEqual(len(words), 4096)
        short_digest = hashlib.sha256(struct.pack("<4096I", *words)).hexdigest()

        for phase in self.phases:
            snap, audit = self.data["snapshots"][phase], self.data["cross_run"][phase]
            self.assertEqual([row["cpu"] for row in snap["mmu"]], list(range(4)))
            self.assertEqual(len(snap["cpu_pcs"]), 4)
            self.assertEqual(len(audit["cpu_pcs"]), 4)
            overrides = audit["mmu_overrides_by_cpu"]
            self.assertEqual(set(overrides), set() if phase == self.phases[0] else {"3"})
            self.assertEqual(audit["comparisons"]["mmu_exact_core_count"], 4 - len(overrides))
            for cpu in snap["mmu"] + list(overrides.values()):
                with self.subTest(phase=phase, cpu=cpu["cpu"]):
                    ident, cp15, table = cpu["cpu"], cpu["cp15"], cpu["ttbr0_table"]
                    self.assertEqual(cpu["bank"], "S")
                    self.assertEqual(cpu["role"], "Linux" if ident == 3 else "RTOS")
                    self.assertEqual(cpu["loader3_l1_pa"], bases[ident])
                    self.assertEqual(set(cp15), {"SCTLR", "TTBR0", "TTBR1", "TTBCR", "DACR"})
                    for name, record in cp15.items():
                        self.assertEqual(record["status"], "read")
                        self.assertGreaterEqual(record["regnum"], 0)
                        width = 16 if name.startswith("TTBR") else 8
                        self.assertRegex(record["value"], rf"\A0x[0-9a-f]{{{width}}}\Z")
                    regs = {name: int(record["value"], 16) for name, record in cp15.items()}
                    self.assertIs(cpu["mmu_enabled"], bool(regs["SCTLR"] & 1))
                    self.assertEqual(cpu["mmu_enabled"], ident < 3 or phase == self.phases[1])
                    self.assertEqual(table["status"], "read")
                    self.assertIs(table["ttbr0_walk_disabled"], False)
                    self.assertEqual(table["ttbcr_n_or_t0sz"], regs["TTBCR"] & 7)
                    self.assertEqual((table["level"], table["ttbcr_n_or_t0sz"]), (1, 0))
                    size = table["entries"] * table["entry_bytes"]
                    self.assertEqual(table["base_pa"], (regs["TTBR0"] & ((1 << 40) - 1)) & -size)
                    if ident < 3 or phase == self.phases[0]:
                        self.assertEqual((regs["TTBCR"], regs["TTBR1"], regs["DACR"]), (0, 0, 0xffffffff))
                        self.assertEqual((table["format"], table["entries"], table["entry_bytes"]), ("short", 4096, 4))
                        self.assertEqual(table["base_pa"], bases[ident])
                        self.assertEqual((table["changed_entries"], table["different_ranges"], table["sha256"]),
                                         (0, [], short_digest))
                        continue

                    self.assertEqual((table["format"], table["entries"], table["entry_bytes"]), ("lpae", 4, 8))
                    self.assertEqual((regs["TTBCR"], regs["DACR"]), (0xb5023500, 0xfffffffd))
                    self.assertEqual(table["loader3_diff"], "unavailable_different_descriptor_format")
                    self.assertEqual(table["leaf_permissions"], "NOT_SAMPLED")
                    self.assertNotIn("changed_entries", table)
                    ttbr1 = cpu["ttbr1_selection"]
                    t1sz = (regs["TTBCR"] >> 16) & 7
                    self.assertEqual(ttbr1["t1sz"], t1sz)
                    self.assertEqual((ttbr1["va_start"], ttbr1["va_end"]), ((1 << 32) - (1 << (32 - t1sz)), 1 << 32))
                    self.assertIs(ttbr1["walk_disabled"], bool(regs["TTBCR"] & (1 << 23)))
                    self.assertEqual(ttbr1["base_pa_from_register"], regs["TTBR1"] & 0xfffffff000)
                    self.assertEqual(ttbr1["table_contents"], "NOT_SAMPLED")
                    desc = [int(row["word"], 16) for row in table["descriptors"]]
                    self.assertEqual(len(desc), table["entries"])
                    self.assertEqual(table["sha256"], hashlib.sha256(struct.pack("<4Q", *desc)).hexdigest())
                    for row, word in zip(table["descriptors"], desc):
                        self.assertEqual(word & 3, 3)
                        self.assertEqual(row["next_table_pa"], word & 0xfffffff000)
                        for key, shift, mask in (("pxn_table", 59, 1), ("xn_table", 60, 1),
                                                 ("ap_table", 61, 3), ("ns_table", 63, 1)):
                            self.assertEqual(row[key], (word >> shift) & mask)
                    self.assertEqual(table["descriptors"][-1]["next_table_pa"], ttbr1["base_pa_from_register"])

        final = self.data["snapshots"][self.phases[1]]["mmu"][3]["ttbr0_table"]
        audit_final = self.data["cross_run"][self.phases[1]]["mmu_overrides_by_cpu"]["3"]["ttbr0_table"]
        self.assertEqual((final["base_pa"], audit_final["base_pa"]), (0x837c15c0, 0x837eb340))

    def check_threadx(self, summary, rows, stack_sizes, top_n):
        self.assertEqual([row["id"] for row in rows], list(range(1, 295)))
        blocks = self.static["kernel"]["control_blocks"]
        for row in rows:
            ident = row["id"]
            with self.subTest(task=ident):
                addr = blocks["record_array_link_va"] + (ident - 1) * blocks["vendor_stride"]
                self.assertEqual((row["record_id"], row["address"], row["index_pointer"], row["name"]),
                                 (ident, addr, addr, f"uiTSK{ident:03d}"))
                self.assertIs(row["live"], True)
                self.assertIs(row["thread_signature"], True)
                self.assertEqual(row["stack_status"], "fill_prefix_observed")
                size, used = row["stack_bytes"], row["fill_high_water_bytes"]
                self.assertEqual(size, stack_sizes[ident])
                self.assertTrue(0 <= used < size)
                self.assertEqual(row["remaining_bytes"], size - used)
                top = row["stack_top_inclusive"] + 1
                self.assertEqual(top - row["stack_bottom"], size)
                self.assertEqual(row["saved_sp_used_bytes"], top - row["saved_sp"])
                self.assertTrue(0 <= row["saved_sp_used_bytes"] <= used)
                if row["live_sp"] is None:
                    self.assertIsNone(row["live_sp_used_bytes"])
                else:
                    self.assertIsNotNone(row["running_cpu"])
                    self.assertEqual(row["live_sp_used_bytes"], top - row["live_sp"])
                    self.assertTrue(0 <= row["live_sp_used_bytes"] <= used)
                vendor = {2: "active" if row["running_cpu"] is not None else "ready",
                          4: "waiting", 16: "dormant"}
                self.assertEqual(row["state_class"], vendor[row["state"]])

        self.assertEqual((summary["status"], summary["slots"], summary["live"]), ("read", 294, 294))
        self.assertEqual(summary["state_counts"], Counter(str(row["state"]) for row in rows))
        self.assertEqual(summary["wait_reason_counts"], Counter(str(row["wait_reason"]) for row in rows))
        waiting = Counter(str(row["wait_reason"]) for row in rows if row["state"] == 4)
        self.assertEqual(summary["waiting_reason_counts"], waiting)
        self.assertEqual(set(summary["state_class_counts"]), {"active", "ready", "waiting", "dormant"})
        self.assertEqual(Counter(summary["state_class_counts"]), Counter(row["state_class"] for row in rows))
        self.assertEqual(summary["active_vendor_non_dormant"], sum(row["state"] != 16 for row in rows))
        self.assertEqual(summary["threadx_ready"], sum(row["threadx_state"] == 0 for row in rows))
        cores = sorted(row["running_cpu"] for row in rows if row["running_cpu"] is not None)
        self.assertEqual(cores, [0, 1, 2])
        self.assertEqual(summary["current_on_core"], len(cores))
        waterline = summary["stack_waterline"]
        remaining = sorted(rows, key=lambda r: (r["remaining_bytes"], r["id"]))
        utilization = sorted(rows, key=lambda r: (-Fraction(r["fill_high_water_bytes"], r["stack_bytes"]), r["id"]))
        self.assertEqual(waterline["measured_tasks"], len(rows))
        self.assertEqual(waterline["minimum_remaining_bytes"], remaining[0]["remaining_bytes"])
        self.assertEqual(waterline["lowest_remaining_task_ids"], [r["id"] for r in remaining[:top_n]])
        self.assertEqual(waterline["highest_utilization_task_ids"], [r["id"] for r in utilization[:top_n]])

    def test_threadx_matrix_waterlines_and_cross_run_deltas(self):
        groups = self.static["kernel"]["tasks"]["static_stack_sizes"]["by_size"]
        stack_sizes = {ident: group["bytes"] for group in groups for ident in group["task_ids"]}
        self.assertEqual(len(stack_sizes), sum(group["count"] for group in groups))
        self.assertEqual(set(stack_sizes), set(range(1, 295)))
        spec = self.data["threadx_interpretation"]
        self.assertEqual(spec["key_task_ids"],
                         [1, 15, 59, 67, 102, 103, 126, 129, 130, 226, *range(237, 242), *range(288, 293)])
        self.assertEqual((spec["stack_fill_byte"], spec["top_n"]), (0xef, 10))
        for phase, floor, comparisons in zip(self.phases, (656, 608), ((287, 293, 289), (290, 294, 290))):
            with self.subTest(phase=phase):
                primary = self.data["snapshots"][phase]["threadx"]
                audit = self.data["cross_run"][phase]
                rows, overrides = primary["tasks"], audit["threadx_overrides_by_id"]
                self.assertLessEqual(overrides.keys(), {f'{row["id"]:03d}' for row in rows})
                audited_rows = []
                for row in rows:
                    delta = overrides.get(f'{row["id"]:03d}', {})
                    self.assertLessEqual(delta.keys(), {"running_cpu", "live_sp", "live_sp_used_bytes", "state",
                                                        "state_class", "threadx_state", "wait_reason",
                                                        "fill_high_water_bytes", "remaining_bytes"})
                    self.assertTrue(all(row[key] != val for key, val in delta.items()))
                    audited_rows.append(row | delta)
                for summary, tasks in ((primary, rows), (audit["threadx_summary"], audited_rows)):
                    self.check_threadx(summary, tasks, stack_sizes, spec["top_n"])
                    self.assertEqual(summary["stack_waterline"]["minimum_remaining_bytes"], floor)
                    self.assertEqual(summary["stack_waterline"]["highest_utilization_task_ids"][0], 67)
                for field, expected, comparison in zip(
                    (None, "state", "fill_high_water_bytes"), comparisons,
                    ("tcb_exact_row_count", "tcb_vendor_state_match_count", "tcb_stack_fill_match_count"),
                ):
                    matches = sum((left == right if field is None else left[field] == right[field])
                                  for left, right in zip(rows, audited_rows))
                    self.assertEqual(audit["comparisons"][comparison], matches)
                    self.assertEqual(matches, expected)

    def test_postboot_load_intervals_and_event_timeline(self):
        static_modules = self.static["memory"]["modules"]
        postboot = tuple(f"postboot{number}" for number in range(1, 6))
        for index, phase in enumerate(self.phases):
            with self.subTest(phase=phase):
                snap, audit = self.data["snapshots"][phase], self.data["cross_run"][phase]
                flags = snap["event_flags"]
                self.assertEqual(set(flags), {"99", "100"})
                for event, bitmap in zip(("99", "100"), ((7, 63), (0x7fffffff, 0x7fffffff))[index]):
                    flag = flags[event]
                    self.assertEqual(flag["status"], "read")
                    self.assertEqual(flag["slot_address"], 0x02a62dd0 + (int(event) - 99) * 4)
                    self.assertEqual(flag["bitmap_address"], flag["object_pointer"] + 8)
                    self.assertEqual(flag["bitmap"], bitmap)
                self.assertIs(audit["comparisons"]["event_flags_match"], True)
                loads, overrides = snap["postboot"], audit["postboot_overrides_by_module"]
                self.assertEqual(set(loads), set(postboot))
                self.assertEqual(set(overrides), {"postboot1"})
                self.assertEqual(audit["comparisons"]["load_exact_module_count"], 5 - len(overrides))
                for module, size in zip(postboot, (549260, 0, 3282560, 0, 46860)):
                    row = loads[module]
                    static_load = static_modules[module]
                    lo, hi = static_load["link_interval"]
                    self.assertEqual(row["header_va"], lo)
                    if index == 0 and module in postboot[2:]:
                        self.assertEqual(set(row), {"header_va", "status"})
                        self.assertEqual(row["status"], "no_valid_load_header")
                        continue
                    zlo, zero_end, start, end, source_lo, source_hi = static_load["header_words"]
                    self.assertEqual(row["copy_destination"], [start, end])
                    self.assertEqual(row["zero_range"], [zlo, zero_end])
                    self.assertEqual(row["copy_source"], [source_lo, source_hi])
                    self.assertEqual(end, zlo)
                    src_lo, src_hi = row["copy_source"]
                    self.assertTrue(lo + 28 <= src_lo <= src_hi <= hi)
                    self.assertEqual(row["copy_bytes"], size)
                    self.assertEqual(src_hi - src_lo, end - start)
                    self.assertEqual(end - start, size)
                    if not size:
                        self.assertEqual(row["status"], "empty_load_stub")
                        self.assertEqual(end, zero_end)
                        self.assertNotIn("destination_sha256", row)
                        continue
                    self.assertEqual(row["status"], "copy_not_matched")
                    self.assertIs(row["zero_range_all_zero"], False)
                    self.assertRegex(row["source_sha256"], self.sha256_pattern)
                    self.assertRegex(row["destination_sha256"], self.sha256_pattern)
                    self.assertNotEqual(row["source_sha256"], row["destination_sha256"])
                delta = overrides["postboot1"]
                self.assertEqual(set(delta), {"destination_sha256"})
                self.assertRegex(delta["destination_sha256"], self.sha256_pattern)
                self.assertNotIn(delta["destination_sha256"],
                                 (loads["postboot1"]["source_sha256"], loads["postboot1"]["destination_sha256"]))

        provenance = self.data["provenance"]["runs"]
        direct = provenance["retail-direct"]["event_log"]
        for field in ("plugin", "debugger_memory_writes", "guest_code_injected"):
            self.assertIs(direct[field], False)
        self.assertEqual(direct["tcg_thread_mode"], "single")
        rows = direct["landmarks"]
        self.assertEqual([row["line"] for row in rows], [11, 12, 13, 17, 31])
        self.assertEqual(direct["records"], rows[-1]["line"])
        self.assertEqual([row["phase"] for row in rows],
                         ["cpu3_loader3_branch", "linux_start", "linux_root", "icc_ready", "root2_mount_return"])
        self.assertEqual(int(rows[0]["pc_after"], 16), 0x80000000)
        self.assertEqual(rows[-1]["return_value"], 0)
        for run, phase_data in (("retail-direct", self.data["snapshots"]), ("retail-path-audit", self.data["cross_run"])):
            handoff, final = (phase_data[phase]["elapsed_seconds"] for phase in self.phases)
            self.assertTrue(0 < handoff < final < provenance[run]["duration_seconds"])
        event_times = [row["elapsed_seconds"] for row in rows]
        event_times.insert(1, self.data["snapshots"][self.phases[0]]["elapsed_seconds"])
        event_times.append(self.data["snapshots"][self.phases[1]]["elapsed_seconds"])
        self.assertEqual(event_times, sorted(set(event_times)))


class RealFirmwareChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = probe.stock.default_firmware()
        sample = probe.load_stock(cls.path, probe.stock.DEFAULT_KEY_FILE)
        cls.parts = sample[2]
        with patch.object(probe, "load_stock", return_value=sample):
            cls.data = probe.analyze(cls.path)

    def test_stock_address_domain_static_expansion(self):
        d = self.data["address_domains"]
        self.assertEqual(d["table_offset"], 0xBE8358)
        self.assertEqual(d["table_sha256"], "c3fa58c50b89d365eca35f60f7c6cab3a2d09df2fd16dd5fc300f8cd7261d58b")
        self.assertEqual((len(d["core_wrapper_edges"]), len(d["expansion_target_vas"]), d["edge_count"]),
                         (27, 41, 1235))
        self.assertEqual([row[0] for row in d["core_wrapper_edges"] if row[1] == d["core"]],
                         [0x387478, 0x387480, 0x387488, 0x387490, 0x387498, 0x3874A0])
        self.assertEqual(list(d["edge_counts_by_component"].values()), [443, 128, 0, 422, 0, 242])
        self.assertEqual(d["edge_sha256"], "79d8b88a4a8303da44f7b6d74244abbfe3280d90c9323d20fb2f9d572cabdcae")
        self.assertFalse(any(d["absolute_pointer_candidates_by_component"].values()))

    def test_stock_address_views_and_independent_consumers(self):
        d = self.data["address_domains"]
        self.assertEqual(d["views"]["1"]["vendor_physical_bus_name"], "UNKNOWN")
        self.assertEqual(d["loader_l1_attribute_ranges"][:2],
                         [[0, 0x16100000, 0x15C06], [0x16100000, 0x70000000, 0x11C02]])
        consumers = d["consumers"]
        self.assertEqual([(r["register"], r["request_word_offset"], r["prefix"])
                          for r in consumers["pl330"]["commands"]],
                         [("SAR", 8, [0xBC, 0]), ("DAR", 12, [0xBC, 2])])
        self.assertEqual(len(consumers["load"]["modules"]), 5)
        for module in consumers["load"]["modules"]:
            self.assertEqual(module["results"], [{"address": arg, "status": 3} for arg in module["arguments"]])
        self.assertEqual([(r["address"], r["domain_1_projection"], r["lookup_status"])
                          for r in consumers["linux_rtos_shared"]],
                         [(0x80001000, 0x1000, 0), (0x80002000, 0x2000, 0)])

    def test_stock_key_state_thresholds_pads_and_messages(self):
        keys = self.data["key_channels"]
        self.assertEqual((keys["state_va"], keys["state_initial_program_offset"], keys["initial_previous_sample"]),
                         (0x026D725C, 0xCAC320, 0x200))
        self.assertEqual(keys["thresholds"]["rows"], [[0, 148, 188, 224, 264, 300], [0, 168, 204, 244, 280, 320],
                                                    [528, 568, 604, 644, 680, 1023], [512, 548, 588, 624, 664, 1023]])
        self.assertEqual(keys["thresholds"]["sha256_le16"], "c7aede4426343d5dfe232367c0186abb3919dc502ab1dc975ab6516552fe0111")
        self.assertEqual(len(keys["pads"]["rows"]), 232)
        self.assertEqual(keys["pads"]["rows"][139], [0x169, 0x7F081C2C])
        self.assertEqual(keys["ui_task"]["table_sha256"], "c2d330ff7ec3c8d43907c8844a270c9d662111521260a55f523bb1f8e4a18c4e")
        self.assertEqual(len(keys["ui_task"]["target_vas"]), 19)
        ch3, ch4 = keys["channel_3"], keys["channel_4"]
        self.assertEqual((ch3["message"], ch3["receiver_va"], ch4["message"], ch4["receiver_va"]),
                         (0x18003, 0x224E24, 0x18004, 0x224E2C))
        self.assertEqual([(r["code"], r["target_va"]) for r in ch3["routes"]],
                         [(1, 0x532960), (0x76, 0x247E36), (0xA9, 0x5326F8), (0xAA, 0x532702),
                          (0xAB, 0x532910), (0xAF, 0x2E5304), (0xE4, 0x366084), (0xEF, 0x532970)])
        self.assertEqual([r["code"] for r in ch3["routes"] if r["passes_pointer"]], [0xAF, 0xE4])
        self.assertEqual(ch4["mask_rows"], [[0, 0x10], [1, 4], [2, 8], [3, 1], [4, 2], [0xA, 0x20], [0xD, 0x40],
                                            [0x71, 0x200], [0x72, 0x100], [0x73, 0x400], [0x74, 0x800],
                                            [0x2C, 0x40], [0x44, 0x1000], [0x46, 0x2000], [0x45, 0x4000],
                                            [0x49, 0x8000], [0x48, 0x10000], [0x4B, 0x20000], [0x4C, 0x40000]])

    def test_pinned_real_input_and_complete_registry(self):
        self.assertEqual(self.data, json.loads(probe.REGISTRY.read_text(encoding="utf-8")))
        target = self.data["target"]
        self.assertEqual((target["model"], target["bcd"], target["component_count"]), ("MC892", "0240", 53))
        self.assertEqual(target["member_sha256"], "1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd")
        self.assertEqual(set(self.parts), set(probe.PARTS))
        for name, data in self.parts.items():
            entry = self.data["verified_components"][name]
            self.assertEqual((len(data), hashlib.sha256(data).hexdigest()), (entry["size"], entry["sha256"]))

    def test_every_disassembly_range_belongs_to_named_component(self):
        queue = [self.data]
        counts = Counter()
        while queue:
            node = queue.pop()
            if isinstance(node, dict):
                if "instructions" in node:
                    name = node["component"]
                    lo, hi = node["span"]
                    self.assertTrue(0 <= lo < hi <= len(self.parts[name]))
                    self.assertEqual(hashlib.sha256(self.parts[name][lo:hi]).hexdigest(), node["sha256"])
                    self.assertTrue(all(lo <= i["offset"] < hi for i in node["instructions"]))
                    counts[name] += 1
                else:
                    queue.extend(node.values())
            elif isinstance(node, list):
                queue.extend(node)
        self.assertEqual(counts, {"program": 66, "postboot1": 11, "postboot3": 4, "loader3": 1})

    def test_raw_scatter_and_five_load_headers(self):
        mem = self.data["memory"]
        scatter = [struct.unpack_from("<4I", self.parts["program"], 0xFC+16*i) for i in range(6)]
        self.assertEqual(scatter[0], (0xDB50C4, 0x26B0000, 0x40F3C, 0x1300C4))
        self.assertEqual(scatter[-1], (0xDF6000, 0x26F0F3C, 0x78EDC8, 0x1300E0))
        active = [0, 1, 0, 1, 0, 1]
        for i in range(1, 6):
            name = f"postboot{i}"
            magic, lo, hi, dst, dst_end, src, src_end = struct.unpack_from("<4s6I", self.parts[name])
            mod = mem["modules"][name]
            self.assertEqual(magic, b"LOAD")
            self.assertEqual(mod["zero_destination"], [lo, hi])
            self.assertEqual(mod["copy_destination"], [dst, dst_end])
            self.assertEqual(mod["copy_source"], [src, src_end])
            self.assertEqual(src_end-src, dst_end-dst)
            self.assertEqual(mod["matched_startup_copy_rows"], active[i])

    def test_loader_table_and_software_domains(self):
        mem = self.data["memory"]
        self.assertEqual([item["identity_sections"] for item in mem["loader3"]["tables"]], [4096]*4)
        self.assertEqual(mem["window_table_program_offset"], 0xBE8358)
        self.assertEqual(struct.unpack_from("<I", self.parts["program"], 0x2574AC)[0], 0xD18358)
        self.assertEqual([(r["output"], r["return_code"]) for r in mem["software_lookup_examples"]],
                         [(0x80130000, 0), (0x130000, 0), (0x40000000, 0), (0x130000, 3)])
        self.assertEqual(mem["runtime_ttbr"], "UNKNOWN")
        self.assertEqual(mem["cp15_encoding_counts"]["loader3"]["A32.ordinary.TTBR0.write"], 1)

    def test_task_counts_names_and_entry_coverage(self):
        kernel = self.data["kernel"]
        self.assertIn("G5.6.1.5.1", kernel["version_ascii"])
        self.assertEqual(len(kernel["symbol_spellings"]), 7)
        self.assertTrue(all(value == 0 for counts in kernel["symbol_spellings"].values() for value in counts.values()))
        tasks = kernel["tasks"]
        self.assertEqual((tasks["capacity"], tasks["distinct_ids"], tasks["direct_create_sites"],
                          tasks["distinct_entries"], tasks["thumb_entries"]), (297, 294, 294, 245, 196))
        self.assertEqual(tasks["capacity_slots_absent_from_initializer"], [295, 296, 297])
        self.assertEqual(tasks["success_edges_establishing_zero"], 1701)
        groups = tasks["by_linked_component"]
        self.assertEqual(sorted(i for group in groups.values() for i in group["task_ids"]), list(range(1, 295)))
        self.assertEqual([groups[n]["decoded_entry_starts"] for n in ("program", *probe.stock.POSTBOOT)],
                         [140, 7, 0, 54, 0, 44])
        self.assertEqual(tasks["config_digest_le32_site_id_and_six_words"],
                         "0fd8608f86c4a52d893136c5c023ee8bc1f8d4c030b68d0f42f67da8efb09b5d")

    def test_real_stack_population_and_id1_configuration(self):
        tasks = self.data["kernel"]["tasks"]
        s = tasks["static_stack_sizes"]
        groups = s["by_size"]
        self.assertEqual((len(groups), s["configured_tasks"], s["sum_configured_bytes"]), (38, 294, 4310784))
        sizes = {tid: group["bytes"] for group in groups for tid in group["task_ids"]}
        self.assertEqual(sorted(sizes), list(range(1, 295)))
        self.assertEqual(sum(sizes.values()), s["sum_configured_bytes"])
        self.assertEqual(sum(g["count"] for g in groups), len(sizes))
        self.assertTrue(all(len(g["task_ids"]) == g["count"] for g in groups))
        ordered = sorted(sizes.values())
        self.assertEqual((s["minimum_bytes"], s["median_bytes"], s["maximum_bytes"]), (1024, 8192, 131072))
        self.assertEqual(ordered[146:148], [8192, 8192])
        task = tasks["task_1"]
        image = self.parts["program"]
        entry, = struct.unpack_from("<I", image, ((0xE0146+4) & ~3)+1012)
        self.assertEqual(entry, (probe.BASE+0xF464A) | 1)
        self.assertEqual((task["entry_offset"], task["entry_link_va"], task["isa"]), (0xF464A, entry-1, "T32"))
        immediate, = probe.objdump_rows(image[0xE0158:0xE015C], 0xE0158, True)
        self.assertEqual(immediate[2:], ("movw", "r0, #18944"))
        self.assertEqual((sizes[1], task["configured_stack_bytes"]), (18944, 18944))
        self.assertEqual((task["reachable_instructions"], task["direct_call_sites"], task["distinct_direct_callees"]),
                         (213, 86, 79))
        self.assertEqual(task["key_value_service_mode_or_channel_dispatch"], "UNKNOWN")

    def test_real_image_run_boundaries_independent_transition_scan(self):
        summaries = self.data["memory"]["homogeneous_image_bytes"]
        for name, base in (("loader3", 0), ("program", probe.BASE)):
            raw = self.parts[name]
            for value in (0, 255):
                with self.subTest(component=name, value=value):
                    token = bytes([value])
                    starts = re.finditer(b"(?<!"+token+b")"+token, raw)
                    ends = re.finditer(token+b"(?!"+token+b")", raw)
                    digest = hashlib.sha256()
                    n = 0
                    for start, end in zip(starts, ends, strict=True):
                        digest.update(struct.pack("<QQ", base+start.start(), base+end.end()))
                        n += 1
                    got = summaries[name]["runs"][f"{value:02X}"]
                    self.assertEqual((got["run_count"], got["byte_count"]), (n, raw.count(token)))
                    self.assertEqual(sum(got["counts_by_length"]), n)
                    self.assertEqual(got["boundary_sha256"], digest.hexdigest())
        init = self.data["memory"]["loader3_initial_data"]
        self.assertEqual(init["copy_source"], [0x98B0, 0x98F8])
        self.assertEqual(init["copy_destination"], [0xD000, 0xD048])
        self.assertEqual(init["zero_destination"], [0xD048, 0xE148])
        fields = summaries["occupied_data_field_runs"]
        for name, owner, base, lo, hi in (
                ("loader3_copy_source", "loader3", 0, 0x98B0, 0x98F8),
                ("program_scatter", "program", probe.BASE, 0xFC, 0x15C),
                ("program_window_table", "program", probe.BASE, 0xBE8358, 0xBE8398)):
            segment = self.parts[owner]
            for byte in (0, 255):
                ranges = fields[name][f"{byte:02X}"]
                self.assertTrue(all(base+lo <= left < right <= base+hi for left, right in ranges))
                self.assertTrue(all(a[1] < b[0] for a, b in zip(ranges, ranges[1:])))
                positions = [pos-base for left, right in ranges for pos in range(left, right)]
                self.assertEqual(positions, [i for i in range(lo, hi) if segment[i] == byte])

    def test_real_c7_census_against_aligned_word_mask(self):
        report = self.data["memory"]["cache_c7_encoding_census"]
        for name in ("loader3", "program"):
            raw = memoryview(self.parts[name])
            for mode in ("A32", "T32"):
                forms = {"MCR": Counter(), "MCR2": Counter()}
                pc_counts = Counter()
                for shift in ((0,) if mode == "A32" else (0, 2)):
                    span = raw[shift:shift+((len(raw)-shift)//4)*4]
                    for word, in struct.iter_unpack("<I", span):
                        if mode == "T32":
                            word = ((word & 65535) << 16) | (word >> 16)
                            if word >> 28 < 14:
                                continue
                        if word & 0x0FFF0F10 != 0x0E070F10:
                            continue
                        form = "MCR2" if word >> 28 == 15 else "MCR"
                        forms[form][word & 15, (word >> 5) & 7] += 1
                        pc_counts[form] += int((word >> 12) & 15 == 15)
                for form, counts in forms.items():
                    got = report[name][mode][form]
                    self.assertEqual(got["by_crm_opc2"], [[crm, opc, v] for (crm, opc), v in sorted(counts.items())])
                    self.assertEqual((got["candidates"], got["rt_15"]), (counts.total(), pc_counts[form]))

    def test_object_layout_and_kernel_word_ids(self):
        kernel = self.data["kernel"]
        self.assertEqual(kernel["initializer_id_literals"], {"thread":0x54485244, "timer":0x4154494D, "queue":0x51554555})
        cb = kernel["control_blocks"]
        self.assertEqual((cb["kernel_prefix_size"], cb["vendor_stride"], cb["application_entry_at"]), (192, 324, 216))
        self.assertEqual(cb["created_next_prev_at"], [140, 144])
        self.assertEqual(kernel["clock_word_link_va"], 0x26E9E58)
        self.assertEqual(kernel["tasks"]["other_named_constructors"], {"uiALM":41, "uiCYC":10, "uiMPL":18, "uiMPF":93})

    def test_media_contracts_raw_data_and_transfers(self):
        abi = self.data["media_abi"]
        code = abi["instruction_evidence"]
        self.assertEqual(abi["fs_dispatch"]["read"], 0x545820)
        self.assertEqual(abi["fs_dispatch"]["write"], 0x561ABC)
        self.assertIn("0x544cf4", code["read_io_to_caller"]["instructions"][-1]["instruction"])
        self.assertIn("0x39a8e0", code["write_caller_to_io"]["instructions"][-1]["instruction"])
        self.assertIn("str r2, [r3, #-4043]", [r["instruction"] for r in code["jpu_register_store"]["instructions"]])
        sound = abi["sound"]
        self.assertEqual((sound["table_offset"], sound["count"], sound["ids"]), (0xA3FE80, 27, [0, 26]))
        self.assertEqual(self.parts["program"][0x19A9FE], 27)
        self.assertEqual(abi["font"]["embedded_header"], 0x16617C)
        self.assertTrue(self.parts["postboot1"].startswith(b"FDL Font\0", 0x16617C))
        self.assertEqual(abi["font"]["text_submit"], 0x2F34E)
        self.assertIn("ldrh.w r1, [r0, r5, lsl #1]", [r["instruction"] for r in code["font_glyph_iteration"]["instructions"]])

    def test_language_index_matches_plaintext_independently(self):
        raw = self.parts["osdover"]
        report = self.data["resources_and_modules"]["osd"]["osdover"]["languages"]
        self.assertEqual((report["language_count"], report["ids_per_language"], report["entries"]), (29, 12358, 358382))
        self.assertEqual(report["osdover_pointers"] + report["postboot1_pointers"], 358382)
        self.assertEqual(report["outside_text_copy_entries"], [{"language":28, "id":3437, "resource_offset":0x514F04}])
        table = 0x2F2254 + 12358*4
        for ident, expected in ((16, "Image Stabilizer"), (2127, "Online Manual"), (2392, "Read LUT File")):
            address, = struct.unpack_from("<I", raw, table+ident*4)
            offset = address-0x0F000000
            self.assertEqual(raw[offset:offset+2*(len(expected)+1)].decode("utf-16-le"), expected+"\0")

    def test_freertos_and_cross_component_observations(self):
        result = self.data["postboot1_freertos"]
        notice, = result["utf16_version_occurrences"]
        self.assertEqual(notice["offset"], 0x260A30)
        self.assertTrue(notice["preceding_xlr_label"] and notice["copyright_in_same_heading"] and notice["license_url_in_passage"])
        self.assertEqual(result["kernel_call_chain"], "UNKNOWN")
        resources = self.data["resources_and_modules"]
        binding = resources["osd"]["osdover"]["languages"]["xlr_license"]
        self.assertEqual((binding["heading_id"], binding["version_copyright_id"], binding["language_tables_with_both"]),
                         (5762, 5763, 29))
        self.assertEqual([x["aligned_complete_literal_forms"] for x in resources["interworking_encoding_census"].values()],
                         [0, 3, 1])
        self.assertEqual({(x["from"], x["kind"]) for x in resources["ordinary_calls"]}, {("postboot1", "bl"), ("postboot3", "bl")})
        self.assertEqual(self.data["runtime_evidence"]["hardware_trace"], "NOT_RUN")


if __name__ == "__main__":
    unittest.main()
