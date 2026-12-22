"""Regression checks for the stock MC892 V2.40 MMIO classification."""
import base64
from collections import Counter
import json
import subprocess
import sys
import unittest
from unittest.mock import patch

import inspect_container
import s1_mmio_classify as classify
import s1_re_index as index


EXPECTED = (
    (0x7C00E000, 106, 0x604D54, 0x7C00E830),
    (0x7C094000, 63, 0x4FD102, 0x7C094000),
    (0x7C185000, 61, 0x333D9C, 0x7C185004),
    (0x7C098000, 57, 0x4FD714, 0x7C098000),
    (0x7C00F000, 51, 0x605958, 0x7C00F2C8),
    (0x7C00C000, 46, 0x600C1A, 0x7C00C4BC),
    (0x7C078000, 46, 0x517018, 0x7C078000),
    (0x7C181000, 46, 0x32F314, 0x7C181008),
    (0x7C194000, 39, 0x32814E, 0x7C19401C),
    (0x7C0A2000, 33, 0x15DD44C, 0x7C0A2004),
    (0x7C18C000, 29, 0x32DDC4, 0x7C18C500),
    (0x7C070000, 28, 0x59CD3C, 0x7C070000),
    (0x7C18A000, 27, 0x336644, 0x7C18A000),
    (0x7C068000, 24, 0x4FCB3A, 0x7C068000),
    (0x7C0A4000, 24, 0x166CE54, 0x7C0A4034),
)
MODELED_JPEG = (
    (0x7C074000, 81, 0x14FC5B8, 0x7C074000),
    (0x7C090000, 54, 0x379030, 0x7C090018),
    (0x7C157000, 49, 0x15373AC, 0x7C157060),
    (0x7C080000, 36, 0x3790B8, 0x7C080018),
    (0x7C064000, 32, 0x14FC58C, 0x7C064000),
)


class StockClassificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = classify.OUTPUT.read_bytes()
        cls.registry = json.loads(cls.raw)
        cls.catalog = index.read_json(index.CATALOG)
        cls.refs = index.catalog_refs(cls.catalog)
        cls.windows = index.qemu_windows()
        _, cls.images = index.load_images()

    def test_registry_shape_and_register_totals(self):
        registry = self.registry
        self.assertEqual(registry["schema"], "mc892.unmodeled_top15.v1")
        self.assertEqual(
            (len(registry["inputs"]["segments"]), registry["inputs"]["scanned_bytes"],
             registry["inputs"]["rtos_task_count"]), (8, 28_803_072, 294))
        self.assertEqual((registry["selection"]["selected_reads"], registry["selection"]["selected_writes"]),
                         (257, 423))
        areas = Counter()
        widths = Counter()
        for rank, (page, expected) in enumerate(zip(registry["pages"], EXPECTED, strict=True), 1):
            address, total, _, _ = expected
            with self.subTest(page=page["page"]):
                self.assertEqual((page["rank"], int(page["page"], 16), page["accesses"]), (rank, address, total))
                self.assertEqual(int(page["area_64k"], 16), address & ~0xFFFF)
                self.assertEqual(page["modeled_windows"], [])
                self.assertIn(page["qemu"]["priority"], {"P1", "P2", "P3"})
                self.assertEqual(page["qemu"]["mapping_risk_if_executed"], "UNMAPPED_ACCESS")
                reps = page["representative_contexts"]
                self.assertEqual(len({(r["segment"], r["context_va"], r["isa"]) for r in reps}), len(reps))
                self.assertEqual(len(reps), min(5, page["function_context_count"]))
                census = page["registers"]
                for reg in census:
                    self.assertTrue(0 <= int(reg["offset"], 16) <= index.PAGE - reg["width_bytes"])
                    widths[reg["width_bytes"]] += reg["accesses"]
                self.assertEqual(sum(r["reads"] for r in census), page["reads"])
                self.assertEqual(sum(r["writes"] for r in census), page["writes"])
                self.assertEqual(sum(r["accesses"] for r in census), total)
                self.assertTrue(all(r["accesses"] == r["reads"] + r["writes"] for r in census))
                self.assertEqual([r["accesses"] for r in census], sorted((r["accesses"] for r in census), reverse=True))
                areas[page["area_64k"]] += total
        self.assertEqual(dict(areas), {a["base"]: a["selected_accesses"] for a in registry["areas_64k"]})
        self.assertEqual(dict(widths), {2: 1, 4: 679})

    def test_current_board_exclusions_and_hotness(self):
        pages = self.registry["pages"]
        ranked = []
        for key, source in self.catalog["pages_4k"].items():
            base = int(key, 16)
            if any(w.start < base + 4096 and base < w.end for w in self.windows):
                continue
            count = sum(r[6] == 0 and r[3] in (10, 11, 12, 13) for r in index.page_refs(self.refs, source))
            if count:
                ranked.append((-count, base))
        self.assertEqual(len(ranked), 54)
        self.assertEqual(self.registry["selection"]["eligible_unmodeled_pages"], len(ranked))
        self.assertEqual(sorted(ranked)[:15], [(-p["accesses"], int(p["page"], 16)) for p in pages])
        exclusions = {x["page"]: x for x in self.registry["selection"]["modeled_historic_gaps"]}
        self.assertEqual(set(exclusions), {"0x7F100000", "0x7C00A000"})
        for address, reason, covered, uncovered in (("0x7F100000", "P6-B HDMI", 1, 26),
                                                     ("0x7C00A000", "mc892.halfword-config", 18, 8)):
            excluded = exclusions[address]
            self.assertEqual((excluded["model"], excluded["covered_transfers"], excluded["uncovered_transfers"]),
                             (reason, covered, uncovered))
            self.assertTrue(excluded["windows"])
            self.assertNotIn(address, {p["page"] for p in pages})
        self.assertEqual(self.catalog["pages_4k"]["7f0e8000"]["uncovered_effective"], 0)
        self.assertEqual(self.catalog["pages_4k"]["7c200000"]["uncovered_effective"], 0)
        self.assertEqual(self.catalog["pages_4k"]["7c156000"]["coverage_counts"], [29, 0, 10])

    def test_jpeg_register_and_attribution_evidence_survives_ranking(self):
        current = {page["page"] for page in self.registry["pages"]}
        modeled = self.registry["shared_evidence"]["modeled_jpeg_pages"]
        self.assertEqual(sum(page["accesses"] for page in modeled), 252)
        for page, (address, accesses, _, _) in zip(modeled, MODELED_JPEG, strict=True):
            with self.subTest(page=page["page"]):
                self.assertEqual(page["page"], index.hexaddr(address))
                self.assertEqual(page["accesses"], accesses)
                self.assertNotIn(page["page"], current)
                self.assertEqual(page["subsystem"]["status"], classify.VERIFIED)
                self.assertTrue(page["registers"])
                [window] = page["modeled_windows"]
                self.assertEqual((window["start"], window["size"], window["kind"]),
                                 (page["page"], 0x1000, index.SPECIFIC))
                self.assertEqual(self.catalog["pages_4k"][f"{address:08x}"]["uncovered_effective"], 0)

    def test_partial_mapping_of_a_top_page_backfills(self):
        new_window = index.Window(0x7C00E100, 4, "test.partial", index.GENERIC)
        with patch.object(index, "qemu_windows", return_value=[*self.windows, new_window]):
            rebuilt = classify.build()
        self.assertEqual(len(rebuilt["pages"]), 15)
        self.assertEqual(rebuilt["pages"][0]["page"], "0x7C094000")
        self.assertEqual(rebuilt["pages"][-1]["page"], "0x7C193000")
        gap = next(p for p in rebuilt["selection"]["modeled_historic_gaps"] if p["page"] == "0x7C00E000")
        self.assertEqual(gap["status"], "EXCLUDED_MODELED_WINDOW")
        self.assertEqual(gap["covered_transfers"], 0)

    def test_instruction_and_string_anchors_on_stock_bytes(self):
        with index.Disassembler() as dis:
            pages = self.registry["pages"] + self.registry["shared_evidence"]["modeled_jpeg_pages"]
            for page, (address, _, va, target) in zip(pages, EXPECTED + MODELED_JPEG, strict=True):
                rows = index.page_refs(self.refs, self.catalog["pages_4k"][f"{address:08x}"])
                known = {(index.site_va(self.catalog, row[0], row[1]), address + row[2])
                         for row in rows if row[6] == 0 and row[3] in (10, 11, 12, 13)}
                self.assertIn((va, target), known)
                primary = [rep["anchor"] for rep in page["representative_contexts"]]
                primary.extend(link["access"] for link in page["subsystem"]["paths"])
                for evidence in primary:
                    insn = evidence["instruction"]
                    site = int(insn["va"], 16)
                    self.assertIn((site, int(evidence["address"], 16)), known)
                    image, offset = classify.locate_va(self.images, site)
                    thumb = insn["isa"] == "T32"
                    [row] = dis.rows(image.data, offset, offset + 4, thumb, count=1)
                    self.assertEqual((image.name, row), (insn["segment"], (
                        int(insn["segment_offset"], 16), insn["size_bytes"], insn["mnemonic"], insn["operands"])))
                for label in page["strings"]:
                    image, offset = classify.locate_va(self.images, int(label["string_va"], 16))
                    raw = image.data[offset:offset + 240].split(b"\x00", 1)[0]
                    if label["text_scope"] == "source basename":
                        raw = raw.rsplit(b"\\", 1)[-1]
                    self.assertTrue(raw == label["text"].encode("ascii"), "firmware string mismatch")
                if page["subsystem"]["status"] == classify.VERIFIED:
                    self.assertTrue(page["strings"] and page["subsystem"]["paths"])
                else:
                    self.assertEqual(page["subsystem"]["name"], classify.UNKNOWN)

    def test_irq_task_and_access_scope(self):
        by_page = {p["page"]: p for p in self.registry["pages"]}
        shared = self.registry["shared_evidence"]
        modeled = {p["page"]: p for p in shared["modeled_jpeg_pages"]}
        self.assertEqual([r["intid"] for r in shared["cdu_gic_routes"]["routes"]], [320, 323, 326, 329])
        self.assertEqual(shared["cdu_task149"]["task"]["entry_va"], "0x016CE9E0")
        self.assertEqual(shared["jpu_task150"]["task"]["entry_va"], "0x016CE91C")
        self.assertEqual(shared["jpu_task150"]["event_producer"]["gic_intid_status"], classify.UNKNOWN)
        for route, expected_slot in zip(shared["cdu_gic_routes"]["routes"], (0, 2, 9, 11), strict=True):
            self.assertEqual(route["first_read_bit1_for_a32_handler"], 1)
            self.assertEqual(route["slot_if_second_read_clear"], expected_slot)
            self.assertEqual([arm["second_read_bit1"] for arm in route["event_paths"]], [1, 0])
        self.assertTrue(all(p["subsystem"]["status"] == classify.UNKNOWN for p in by_page.values()))
        self.assertEqual({p["page"] for p in modeled.values() if p["subsystem"]["status"] == classify.VERIFIED},
                         {"0x7C064000", "0x7C074000", "0x7C080000", "0x7C090000", "0x7C157000"})
        self.assertEqual({p["task"]["id"] for p in by_page["0x7C00E000"]["task_context"]["paths"]},
                         {53, 54, 55, 56})
        self.assertEqual(modeled["0x7C157000"]["irq_context"]["status"], classify.UNKNOWN)
        self.assertTrue(any(a["va"] == "0x015DD468" and a["operands"] == "r4, #0x19"
                            for a in by_page["0x7C0A2000"]["poll_anchors"] if "va" in a))

    def test_cli_rebuild_and_zero_key_leak(self):
        cmd = [sys.executable, "-B", str(classify.ROOT / "research/probes/s1_mmio_classify.py")]
        done = subprocess.run(cmd, cwd=classify.ROOT, capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0, "classifier CLI failed")
        self.assertTrue(done.stdout == self.raw, "live registry differs")
        self.assertFalse(done.stderr, "unexpected CLI diagnostics")
        key = inspect_container.read_key(index.stock.DEFAULT_KEY_FILE)
        formats = [key, base64.b64encode(key), base64.urlsafe_b64encode(key)]
        for separator in ("", " ", ":", "-"):
            forms = key.hex(separator) if separator else key.hex()
            formats.extend((forms.encode(), forms.upper().encode()))
        formats.append("".join(f"\\x{byte:02x}" for byte in key).encode())
        artifacts = ("research/probes/s1_mmio_classify.py", "research/probes/test_re_mmio_classify.py", "registry/mc892_unmodeled_top15.json",
                     "docs/re-mc892-mmio-top15-semantics.md")
        blobs = [done.stdout, done.stderr, json.dumps(self.registry, ensure_ascii=False).encode("utf-8"),
                 *((classify.ROOT / name).read_bytes() for name in artifacts)]
        self.assertFalse(any(form in blob for form in formats for blob in blobs), "key leakage detected")


if __name__ == "__main__":
    unittest.main()
