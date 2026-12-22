"""Synthetic instruction, board-registration and stock-image checks for P6-I."""
import base64
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

import inspect_container
import s1_re_index as index


def thumb_move(base, reg, imm):
    first = base | (imm >> 12) | ((imm >> 11 & 1) << 10)
    second = ((imm >> 8 & 7) << 12) | reg << 8 | (imm & 255)
    return struct.pack("<HH", first, second)


def arm_move(base, reg, imm):
    return struct.pack("<I", base | ((imm & 0xF000) << 4) | reg << 12 | (imm & 0xFFF))


class DecodeTests(unittest.TestCase):
    def seeds(self, data, target):
        image = index.Image("fixture", 0x130000, data, "")
        with index.Disassembler() as dis:
            return [seed for seed in index.address_seeds(image, lambda address: address == target, dis)
                    if index.check_seed(dis, image, seed)]

    def test_thumb_literal_and_dereference(self):
        target = 0x7C168000
        data = bytes.fromhex("10b5 0148 8068 10bd") + struct.pack("<I", target)
        seeds = self.seeds(data, target)
        self.assertIn((2, 8, 0, 0, target), seeds)
        image = index.Image("fixture", 0, data, "")
        with index.Disassembler() as dis:
            self.assertEqual(index.CodeContext(image, dis, ()).locate(2, True), 0)
            self.assertEqual(list(index.resolved_uses(dis, image, seeds[0], {}, {})),
                             [(4, 2, 10, 4, target + 8)])

    def test_thumb2_literal_both_directions(self):
        target = 0x7F100008
        word = struct.pack("<I", target)
        self.assertIn((2, 8, 1, 4, target),
                      self.seeds(bytes.fromhex("10b5 dff80440 10bd") + word, target))
        self.assertIn((4, 0, 1, 2, target),
                      self.seeds(word + bytes.fromhex("5ff80820"), target))
        self.assertEqual(self.seeds(bytes.fromhex("5ff80820"), target), [])
        self.assertEqual(self.seeds(bytes.fromhex("dff80340") + word + bytes(4), target), [])

    def test_a32_literal_both_directions(self):
        target = 0x7C200000
        word = struct.pack("<I", target)
        self.assertIn((0, 12, 2, 0, target),
                      self.seeds(struct.pack("<3I", 0xE59F0004, 0xE12FFF1E, 0) + word, target))
        self.assertIn((4, 0, 2, 1, target),
                      self.seeds(word + struct.pack("<I", 0xE51F100C), target))

    def test_thumb2_movw_movt_short_window(self):
        low, high, reg = 0x8AB3, 0x7F18, 4
        movw = thumb_move(0xF240, reg, low)
        movt = thumb_move(0xF2C0, reg, high)
        target = high << 16 | low
        self.assertIn((6, 0, 3, reg, target), self.seeds(movw + b"\x00\xbf" + movt, target))
        self.assertEqual(self.seeds(movw + b"\x00\x24" + movt, target), [])
        self.assertEqual(self.seeds(movw + b"\x00\xe0" + movt, target), [])
        self.assertEqual(self.seeds(movw + b"\x00\xbf" * 15 + movt, target), [])
        self.assertEqual(self.seeds(movw + thumb_move(0xF2C0, 5, high), target), [])

    def test_a32_movw_movt_short_window(self):
        low, high, reg = 0x6004, 0x7C14, 5
        movw = arm_move(0xE3000000, reg, low)
        movt = arm_move(0xE3400000, reg, high)
        target = high << 16 | low
        nop = struct.pack("<I", 0xE320F000)
        self.assertIn((8, 0, 4, reg, target), self.seeds(movw + nop + movt, target))
        self.assertEqual(self.seeds(movw + struct.pack("<I", 0xE3A05000) + movt, target), [])
        self.assertEqual(self.seeds(movw + arm_move(0x13400000, reg, high), target), [])

    def test_arrays_keep_only_coherent_aligned_words(self):
        words = (0x7F050000, 0x7F051000, 0x7F052000, 0x7F051001,
                 0x72000000, 0x72000000, 0x72000000)
        hits = list(index.pointer_rows(struct.pack("<7I", *words)))
        self.assertEqual(len(hits), len(words))
        self.assertEqual(list(index.pointer_tables(hits)), [tuple(hits[:3])])


class QemuTests(unittest.TestCase):
    def test_exact_ranges_and_partial_pages(self):
        windows = index.qemu_windows()
        for address, width, status, device in (
            (0x7C168000, 4, index.SPECIFIC, "mc892.dmp"),
            (0x7C16A0F0, 4, index.SPECIFIC, "mc892.dmp"),
            (0x7C16A0F4, 4, index.RISK, None),
            (0x7C050C00, 4, index.GENERIC, "mc892.pipeline-config"),
            (0x7C200000, 4, index.SPECIFIC, "mc892-dwc3"),
            (0x7C26FFFC, 4, index.SPECIFIC, "mc892-dwc3"),
            (0x7C270000, 4, index.RISK, None),
            (0x7C300000, 4, index.SPECIFIC, "mc892.sd"),
            (0x7C300800, 4, index.SPECIFIC, "mc892.sdma"),
            (0x7C300C00, 4, index.RISK, None),
            (0x7F052000, 4, index.SPECIFIC, "pl011"),
            (0x7F058410, 4, index.SPECIFIC, "exynos4210.i2c"),
            (0x7F058412, 4, index.RISK, None),
            (0x7F081000, 4, index.SPECIFIC, "mc892.key-pad"),
            (0x7F081004, 4, index.GENERIC, "mc892.gpio"),
            (0x7F02C020, 4, index.SPECIFIC, "sp804"),
            (0x7001A000, 4, index.SPECIFIC, "gic-cpu-if"),
            (0x7001A100, 4, index.RISK, None),
            (0x7B000400, 4, index.SPECIFIC, "mc892.apu0-data"),
            (0x7B100000, 4, index.GENERIC, "mc892.loader2-body"),
            (0x7F0E0204, 4, index.GENERIC, "mc892.table-pair"),
            (0x7F0E020C, 4, index.RISK, None),
            (0x7F100008, 4, index.SPECIFIC, "mc892.hdmi-link-status"),
            (0x7F10000C, 4, index.RISK, None),
            (0x7F100310, 4, index.GENERIC, "mc892.hdmi-control"),
            (0x7F100330, 4, index.GENERIC, "mc892.hdmi-timing"),
            (0x7F100334, 4, index.GENERIC, "mc892.hdmi-timing"),
            (0x7F0E8000, 4, index.GENERIC, "mc892.panel-registers"),
            (0x7F0E81F8, 4, index.RISK, None),
            (0x7C00011C, 4, index.SPECIFIC, "mc892.lcd-sync-status"),
        ):
            with self.subTest(address=index.hexaddr(address), width=width):
                self.assertEqual(index.coverage(windows, address, width),
                                 (status, [device] if device else []))
        dwc3 = next(window for window in windows if window.name == "mc892-dwc3")
        self.assertEqual([window for window in windows
                          if window.start < dwc3.end and dwc3.start < window.end], [dwc3])

    def test_integrated_jpeg_and_wifi_windows(self):
        windows = index.qemu_windows()
        for address, device in (
            (0x7C064000, "mc892-jpeg-cdu.ch0"),
            (0x7C074000, "mc892-jpeg-cdu.ch1"),
            (0x7C080000, "mc892-jpeg-cdu.ch2"),
            (0x7C090000, "mc892-jpeg-cdu.ch3"),
            (0x7C157000, "mc892-jpeg-cdu.jpu"),
            (0x7C304000, "mc892-wifi-sdio"),
        ):
            with self.subTest(address=index.hexaddr(address)):
                self.assertEqual(
                    [w for w in windows if w.start < address + 0x1000 and address < w.end],
                    [index.Window(address, 0x1000, device, index.SPECIFIC)],
                )

    def test_jpd_control_window_covers_status_and_leaves_encode_tables_unmapped(self):
        windows = index.qemu_windows()
        for addr, width in ((0x7C156004, 4), (0x7C15603C, 4), (0x7C156050, 4)):
            self.assertEqual(index.coverage(windows, addr, width),
                             (index.SPECIFIC, ["mc892-jpeg-cdu.jpd-control"]))
        self.assertEqual(index.coverage(windows, 0x7C156400, 4), (index.RISK, []))

    def test_window_parameters_come_from_source(self):
        with tempfile.TemporaryDirectory(prefix="mc892-p6i-", dir="/tmp") as directory:
            path = Path(directory)
            for source in (index.ROOT / "qemu").glob("mc892_*"):
                if source.suffix in (".c", ".h"):
                    shutil.copyfile(source, path / source.name)
            header = path / "mc892_osd_gpu.h"
            header.write_text(header.read_text().replace("0x20f4u", "0x20f8u"))
            dwc3 = path / "mc892_dwc3.h"
            dwc3.write_text(dwc3.read_text().replace('"mc892-dwc3"', '"dwc3-test"')
                            .replace("0x7c200000", "0x7c210000").replace("0x70000", "0x30000"))
            jpeg = path / "mc892_jpeg_cdu.h"
            jpeg.write_text(jpeg.read_text().replace("0x7c064000", "0x7c065000")
                            .replace("0x1000", "0x800", 1))
            wifi = path / "mc892_wifi_sdio.h"
            wifi.write_text(wifi.read_text().replace("0x7c304000", "0x7c305000")
                            .replace("0x1000u", "0x800u"))
            board = path / "mc892_board.c"
            board.write_text(board.read_text().replace(
                '"mc892.bus-control", 0x7f010000, 0x1000',
                '"mc892.bus-control", 0x7f110000, 0x80'))
            windows = index.qemu_windows(path)
            self.assertEqual(index.coverage(windows, 0x7C16A0F4, 4), (index.SPECIFIC, ["mc892.dmp"]))
            self.assertEqual(index.coverage(windows, 0x7C200000, 4), (index.RISK, []))
            self.assertEqual(index.coverage(windows, 0x7C210000, 4), (index.SPECIFIC, ["dwc3-test"]))
            self.assertEqual(index.coverage(windows, 0x7C23FFFC, 4), (index.SPECIFIC, ["dwc3-test"]))
            self.assertEqual(index.coverage(windows, 0x7C240000, 4), (index.RISK, []))
            self.assertEqual(index.coverage(windows, 0x7F11007C, 4), (index.GENERIC, ["mc892.bus-control"]))
            self.assertEqual(index.coverage(windows, 0x7F110080, 4), (index.RISK, []))
            self.assertIn(index.Window(0x7C065000, 0x800, "mc892-jpeg-cdu.ch0", index.SPECIFIC), windows)
            self.assertIn(index.Window(0x7C305000, 0x800, "mc892-wifi-sdio", index.SPECIFIC), windows)

            board.write_text(board.read_text()
                             .replace("mc892_jpeg_cdu_init(OBJECT(s), sysmem, gic, s->jpeg_encode_fixture);", "")
                             .replace("mc892_wifi_sdio_init(OBJECT(s), sysmem, gic);", ""))
            self.assertFalse(any(w.name.startswith("mc892-jpeg-cdu") or w.name == "mc892-wifi-sdio"
                                 for w in index.qemu_windows(path)))


class StockTests(unittest.TestCase):
    ANCHORS = (
        (0x7F100008, 0x268A5C, "READ_T32", index.SPECIFIC),
        (0x7C168000, 0x3693BC, "LDR_T16", index.SPECIFIC),
        (0x7C050C00, 0x485116, "LDR_T16", index.GENERIC),
        (0x7F052000, 0x2D5126, "INDEXED_POINTER_T32", index.SPECIFIC),
        (0x7B000400, 0x4C4754, "READ_T32", index.SPECIFIC),
        (0x7C300000, 0x29C05A, "INDEXED_POINTER_T32", index.SPECIFIC),
        (0x7C200000, 0x2F42D6, "LDR_T16", index.SPECIFIC),
    )

    @classmethod
    def setUpClass(cls):
        cls.outputs = []
        cls.catalog = index.read_json(index.CATALOG)
        cls.rows = index.catalog_refs(cls.catalog)

    def cli(self, *args, expected_code=0):
        done = subprocess.run([sys.executable, "-B", str(index.ROOT / "research/probes/s1_re_index.py"), *map(str, args)],
                              cwd=index.ROOT, capture_output=True, timeout=45)
        self.outputs.append((done.stdout, done.stderr))
        # Do not echo captured private-in-memory data on failure.
        self.assertEqual(done.returncode, expected_code)
        return json.loads(done.stdout) if expected_code == 0 else None

    def test_real_firmware_cli_and_no_key_leak(self):
        with tempfile.TemporaryDirectory(prefix="mc892-p6i-", dir="/tmp") as directory:
            output = Path(directory) / "rebuilt.json"
            self.cli("build-catalog", "--out", output)
            self.assertTrue(output.read_bytes() == index.CATALOG.read_bytes(), "fresh catalog differs")
            self.assertLess(output.stat().st_size, 500_000)

        for address, site, operation, status in self.ANCHORS:
            with self.subTest(address=index.hexaddr(address)):
                extra = ("--raw",) if address == 0x7F100008 else ()
                result = self.cli("query-mmio", index.hexaddr(address), *extra)
                refs = [ref for page in result["pages"] for ref in page["references"]]
                self.assertTrue(any(ref["address"] == index.hexaddr(address) and
                                    ref["site_va"] == index.hexaddr(site) and
                                    ref["operation"] == operation and ref["level"] == "DISASM_VERIFIED" and
                                    ref["coverage"] == status for ref in refs))
                if extra:
                    self.assertTrue(result["aligned_word_hits"])
        gaps = self.cli("unmodeled")
        high = self.cli("unmodeled", "--confirmed")
        self.assertEqual(gaps["total_pages"], len(gaps["pages"]))
        self.assertEqual(high["total_pages"], self.catalog["stats"]["confirmed_fault_pages"])
        self.assertTrue(any(page["page"] == "0x7F100000" for page in high["pages"]))
        self.assertEqual(len(self.cli("task-profile", "all")["tasks"]), 294)
        first = self.cli("task-profile", "uiTSK001")["tasks"][0]
        self.assertEqual((first["entry_va"], first["stack_bytes"]), ("0x0022464A", 18_944))
        strings = self.cli("query-str", "Sddr_UHS2GetGeneric", "--literal", "--limit", 3)
        self.assertTrue(any(ref["site_va"] == "0x002AADF6"
                            for string in strings["strings"] for ref in string["references"]))
        self.cli("query-mmio", "0x60000000", expected_code=2)

        # Inspect only in memory, including the decoded JSON rows and every captured stderr.
        key = inspect_container.read_key(index.stock.DEFAULT_KEY_FILE)
        variants = (key, key.hex().encode("ascii"), key.hex().upper().encode("ascii"),
                    base64.b64encode(key), base64.urlsafe_b64encode(key))
        deliverables = ("research/probes/s1_re_index.py", "research/probes/test_re_index.py", "registry/mc892_mmio_catalog.json",
                        "docs/re-mc892-mmio-xref-catalog.md")
        data = [(index.ROOT / name).read_bytes() for name in deliverables]
        data += [index.compact(self.rows).encode("ascii")]
        data += [stream for pair in self.outputs for stream in pair]
        self.assertFalse(any(variant in blob for blob in data for variant in variants), "key leakage detected")

    def test_catalog_spans_and_totals(self):
        pages = self.catalog["pages_4k"]
        self.assertEqual(self.catalog["stats"]["pages"], len(pages))
        self.assertEqual(self.catalog["stats"]["counts"],
                         [sum(page["counts"][i] for page in pages.values()) for i in range(3)])
        self.assertEqual(sum(sum(page["counts"]) for page in pages.values()), len(self.rows))
        self.assertEqual(sum(x["bytes"] for x in self.catalog["segments"][:4]), 28_704_768)
        for key, page in pages.items():
            rows = index.page_refs(self.rows, page)
            start, end = page["ref_span"]
            self.assertTrue(all(start <= sample < end for sample in page["samples"]))
            self.assertEqual(page["offsets"], sorted({row[2] for row in rows}))
            area = self.catalog["areas_64k"][key[:4] + "0000"]
            self.assertTrue(all((int(key, 16) & 0xFFFF) + off in area["offsets"] for off in page["offsets"]))


if __name__ == "__main__":
    unittest.main()
