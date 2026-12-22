"""Offline DMP verification against stock Thumb code, T4-A1c and synthetic pixels."""

from collections import Counter
from contextlib import ExitStack
from dataclasses import replace
import base64
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

import inspect_container
from qemu.fixtures.dmp_t4a1c import CAPTURE_SHA256, capture_path, frame_bytes
from qemu.s1_hle_runner import load_sample
from s1_abi_probe import objdump_rows
from s1_assets_fpga_probe import literal
import s1_dmp_gpu as dmp
import s1_updater_map as stock


FRAME_SHA = "10defad55f295c01c7febf34ce06057e9be46a8bbb69648b23c9b61587b200c7"
SUBSET_SHA = "754bfa68dbc5c581531f1fbcf8f4e24ad7705a334613acd60c0a9b39aca53786"
OPAQUE = bytes((16, 32, 48, 255))
FILL = bytes((250, 100, 45, 255))


def fixture():
    return dmp.analyze([dmp.demo_batch()])


def cli(*arguments):
    return subprocess.run([sys.executable, "-B", str(dmp.ROOT / "research/probes/s1_dmp_gpu.py"), *map(str, arguments)],
                          capture_output=True, check=False)


class StockAnchors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            firmware = stock.default_firmware()
        except inspect_container.ContainerError as exc:
            raise unittest.SkipTest("official MC892 V2.40 image unavailable") from exc
        if not stock.DEFAULT_KEY_FILE.is_file() or shutil.which("node") is None:
            raise unittest.SkipTest("local in-memory UPD inputs unavailable")
        meta, _, parts, payload = load_sample(firmware, stock.DEFAULT_KEY_FILE, ("program",))
        payload.release()
        if meta["member_sha256"] != stock.MEMBER_SHA:
            raise AssertionError("unexpected stock member")
        cls.program = parts["program"]

    def test_pinned_instruction_windows(self):
        self.assertEqual(dmp.verify_program(self.program), 32)

    @unittest.skipUnless(Path("/usr/bin/arm-none-eabi-objdump").exists(), "GNU ARM objdump unavailable")
    def test_writer_submission_path_and_surface_instructions(self):
        checks = (
            (0x369332, 2, "str", "r1, [r2, r0]"),
            (0x3D2F9C, 2, "lsrs", "r1, r0, #1"),
            (0x3D2FB2, 4, "bl", "0x3693ca"),
            (0x3D2FE8, 4, "b.w", "0x3693ca"),
            (0x3D3000, 2, "lsrs", "r1, r0, #3"),
            (0x3D30BA, 2, "movs", "r0, #28"),
            (0x42CCDC, 4, "bl", "0x42899e"),
            (0x42CDFC, 4, "bl", "0x3dc364"),
            (0x42D290, 4, "orr.w", "r1, r9, r3, lsl #16"),
            (0x42D294, 4, "orr.w", "sl, r1, #1073741824"),
            (0x42D35E, 4, "str.w", "sl, [r2, r3]"),
            (0x42D36C, 2, "str", "r7, [r1, r2]"),
            (0x42D53C, 4, "orr.w", "r0, sl, r5, lsl #16"),
            (0x42E0B2, 4, "bl", "0x3d548e"),
            (0x42E108, 4, "movw", "r2, #420"),
            (0x42E4B8, 4, "mov.w", "r1, #536870912"),
            (0x42E4BE, 4, "orr.w", "r1, r1, r9, lsl #16"),
            (0x42E4E8, 2, "subs", "r5, r5, #2"),
            (0x488512, 4, "str.w", "r3, [r4, #288]"),
            (0x4D10C6, 4, "movw", "r2, #389"),
            (0x4D13D4, 2, "subs", "r4, r2, r5"),
            (0x4D14E0, 4, "bl", "0x4d1024"),
            (0x503A8E, 4, "movw", "r2, #338"),
            (0x504C6E, 4, "add.w", "r2, r4, #268"),
        )
        for va, size, mnemonic, operands in checks:
            with self.subTest(va=hex(va)):
                off = va - stock.PROGRAM_BASE
                got = objdump_rows(self.program[off:off+size], va, True)
                self.assertEqual(got, [(va, size, mnemonic, operands)])
        values = {va: literal(self.program, va - stock.PROGRAM_BASE)[1]
                  for va in (0x3693BC, 0x4D3A16, 0x4D3A24, 0x4D3A32)}
        self.assertEqual(values, {0x3693BC: 0x7C168000, 0x4D3A16: 0x400F0028,
                                  0x4D3A24: 0x12345678, 0x4D3A32: 0x40010031})


class Synthetic(unittest.TestCase):
    def test_word_boundaries_mask_and_opaque_tail(self):
        words = (0x28000000, 0, 0x400F01A4, *dmp.register_write(0x60, 0x11223344),
                 *dmp.register_write(0x60, 0xAABBCCDD, 5), *dmp.register_write(0x60, 0, 0), 0)
        packets = list(dmp.decode_words(words, 0))
        self.assertEqual([p.offset for p in packets], [0, 3, 5, 7, 9])
        self.assertEqual(packets[0].data, (0, 0x400F01A4))
        self.assertEqual(packets[-1].kind, "padding")
        bank = {}
        for packet in packets[1:-1]:
            dmp.apply_write(bank, packet)
        self.assertEqual(bank, {0x60: 0x11BB33DD})
        opaque_tail = (0xE0000000, 0x400F01A4, 0x08CBE800, 0)
        self.assertEqual(list(dmp.decode_words(opaque_tail, 1, strict=False))[0].kind, "unknown")
        self.assertEqual(list(dmp.decode_words(opaque_tail, 1, strict=False))[0].data, opaque_tail[1:])
        for words, lane in (((0x400F01A4,), 1), ((0x33000000, 0), 0), (opaque_tail, 1),
                            ((0, 1), 0), ((0x28000000, 0, 0), 1), ((True,), 0)):
            with self.subTest(words=words, lane=lane), self.assertRaises(dmp.DmpError):
                list(dmp.decode_words(words, lane))

    def test_clear_fill_blit_pixels_and_format_export(self):
        report, jobs = fixture()
        self.assertEqual(report["jobs"], 3)
        rasterizer = dmp.Rasterizer()
        rasterizer.add_surface(dmp.Surface(0x2000, 4, 3, "BGRA8888", stride=20))
        drawn = rasterizer.replay(jobs)
        self.assertEqual([j["pixels_written"] for j in drawn], [12, 4, 4])
        self.assertEqual(rasterizer.surfaces[0x1000].rgba(), (OPAQUE + FILL * 2 + OPAQUE) * 2 + OPAQUE * 4)
        target = rasterizer.surfaces[0x2000]
        expected = (bytes(4) + FILL * 2 + bytes(4)) * 2 + bytes(16)
        self.assertEqual(target.rgba(), expected)
        self.assertEqual(bytes(target.storage[4:8]), bytes((45, 100, 250, 255)))
        self.assertEqual(target.storage[16:20], bytes(4))
        for fmt, packed, rgba in (("ARGB8888", b"\xff\xfa\x64\x2d", FILL),
                                  ("ABGR8888", b"\xff\x2d\x64\xfa", FILL),
                                  ("RGB565", b"\x00\xf8", b"\xff\0\0\xff"),
                                  ("A8", b"\x80", b"\0\0\0\x80")):
            with self.subTest(fmt=fmt):
                self.assertEqual(dmp.Surface(0, 1, 1, fmt, raw=packed).rgba(), rgba)
        image = dmp.png(4, 3, expected)
        self.assertEqual(image[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack_from(">2I", image, 16), (4, 3))
        length, = struct.unpack_from(">I", image, 33)
        self.assertEqual(zlib.decompress(image[41:41+length]),
                         b"".join(b"\0" + expected[i:i+16] for i in range(0, len(expected), 16)))

    def test_clip_blend_and_surface_bounds(self):
        _, jobs = fixture()
        rasterizer = dmp.Rasterizer()
        clear = jobs[0]
        self.assertEqual(rasterizer.draw(clear), 12)
        coords = ((-3, -2), (7, -2), (7, 5), (-3, 5), (-3, -2))
        words = tuple(v for i, xy in enumerate(coords) for v in dmp.path_pair(0x29 if i else 0x28, *xy))
        # Overlapping scissor rectangles cover just two pixels in row y=1.
        pixel = clear.pixel | {0x185: 0x800000FF, 0x1A0: 0x10000, 0x1A5: 1, 0x115: 1,
                               0x100: 2, 0xC0: 2 << 16 | 1, 0xC1: 1 << 16 | 1,
                               0xC2: 2 << 16 | 2, 0xC3: 1 << 16 | 1}
        clipped = replace(jobs[1], pixel=pixel, path=tuple(dmp.decode_words(words, 0)))
        self.assertEqual(rasterizer.draw(clipped), 2)
        raster = rasterizer.surfaces[0x1000]
        blended = bytes((136, 16, 24, 255))
        self.assertEqual(raster.rgba(), OPAQUE * 5 + blended * 2 + OPAQUE * 5)
        with self.assertRaisesRegex(dmp.DmpError, "overlap"):
            rasterizer.add_surface(dmp.Surface(0x1004, 1, 1))
        with self.assertRaisesRegex(dmp.DmpError, "stride"):
            dmp.Surface(0, 4, 3, stride=15)
        with self.assertRaisesRegex(dmp.DmpError, "range"):
            dmp.Surface(0xFFFFFFFC, 2, 1)
        with self.assertRaisesRegex(dmp.DmpError, "outside"):
            raster.rgba((5, 3))
        with self.assertRaisesRegex(dmp.DmpError, "outside"):
            raster.pixel(-1, 0)
        with self.assertRaisesRegex(dmp.UnsupportedJob, "missing sampled"):
            dmp.Rasterizer().draw(jobs[-1])

    def test_float24_and_unpaired_launch(self):
        self.assertEqual([dmp.encode_float24(v) for v in (0, 1, -1, 1.5, 2)],
                         [0, 0x3F0000, 0xBF0000, 0x3F8000, 0x400000])
        self.assertEqual(dmp.float24(0xBF8000), -1.5)
        batch = dmp.Batch(1, (dmp.Stream(0, dmp.register_write(0x7C, 1, 1)), dmp.Stream(1, ())))
        with self.assertRaisesRegex(dmp.DmpError, "unpaired"):
            dmp.analyze([batch])


class T4A1c(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        resources = ExitStack()
        cls.addClassCleanup(resources.close)
        cls.capture = resources.enter_context(capture_path())
        batches, digest, provenance = dmp.read_trace(cls.capture)
        if digest not in CAPTURE_SHA256 or provenance != "OFFLINE_VERIFIED":
            raise AssertionError("unexpected T4-A1c input")
        cls.report, cls.jobs = dmp.analyze(batches, details=True)

    def test_all_words_and_batches(self):
        fields = ("streams", "pairs", "raw_pair_class_4", "register_packets", "aligned_register_headers",
                  "path_packets", "path_payload_words", "padding_words", "unknown_words", "jobs")
        self.assertEqual([self.report[k] for k in fields],
                         [10, 34024, 25659, 4242, 3999, 13918, 45584, 62, 0, 101])
        self.assertEqual(self.report["words"], 2 * 34024)
        pair_counts = [(8224, 1648), (7760, 72), (128, 456), (8312, 424), (6520, 480)]
        by_batch = self.report["batches"]
        self.assertEqual([tuple(s["pairs"] for s in b["streams"]) for b in by_batch], pair_counts)
        self.assertEqual([b["jobs"] for b in by_batch], [61, 8, 3, 13, 16])
        self.assertEqual([len(b["target_writes"]) for b in by_batch], [10, 0, 3, 1, 2])
        self.assertEqual([j.address for j in self.jobs], [dmp.DISPLAY_PA] * 101)
        self.assertEqual({j.dimensions for j in self.jobs}, {(1600, 1200)})
        self.assertTrue(all(b["display_words"]["0x88cbe800"] == 0 for b in by_batch))
        self.assertEqual(by_batch[1]["draws"][0]["previous_sequence"], by_batch[0]["draws"][-1]["sequence"])
        self.assertEqual(by_batch[2]["sampled_image_addresses"], ["0x09ea4800", "0x09ea5600", "0x09ea6400"])
        self.assertEqual({addr for b in by_batch for addr in b["temporary_band_addresses"]},
                         {"0x09c24800", "0x09d64800"})

    def test_zero_capture_and_nonzero_partial_replay(self):
        for name in ("first-auto-capture.rgba", "final-auto-capture.rgba"):
            raw = frame_bytes(self.capture, name)
            self.assertEqual(len(raw), 1024 * 682 * 4)
            self.assertEqual(hashlib.sha256(raw).hexdigest(), FRAME_SHA)
            self.assertFalse(any(raw))
        clears = [j for j in self.jobs if j.operation == "clear_rectangle"]
        self.assertEqual([j.index for j in clears], list(range(49, 55)))
        self.assertEqual(dmp.clear_rectangle(clears[0].path), (0, 518, 1024, 1200))
        self.assertEqual([j.pixel[0x185] for j in clears], [0, 0x80010101] + [0xFFDCDCDC] * 4)
        rasterizer = dmp.Rasterizer()
        results = rasterizer.replay(self.jobs)
        self.assertEqual(sum("pixels_written" in row for row in results), 14)
        self.assertEqual(Counter(row["skipped"] for row in results if "skipped" in row),
                         {"stroke path": 45, "curved or extended path": 23,
                          "paint mode 0": 16, "missing sampled image data": 3})
        frame = rasterizer.surfaces[dmp.DISPLAY_PA].rgba((1024, 682))
        self.assertEqual(sum(bool(p[0]) for p in struct.iter_unpack("<I", frame)), 83160)
        self.assertEqual(hashlib.sha256(frame).hexdigest(), SUBSET_SHA)

    def test_tampered_stream_digest_is_rejected(self):
        document = json.loads(self.capture.read_bytes())
        document["groups"][0]["streams"][1]["raw_pairs_le32"][0][1] ^= 1
        with tempfile.TemporaryDirectory(prefix="mc892-p6a-test-", dir="/tmp") as folder:
            path = Path(folder) / "tampered.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaisesRegex(dmp.DmpError, "stream SHA-256 mismatch"):
                dmp.read_trace(path)


class CommandLine(unittest.TestCase):
    def test_round_trip_and_secret_leak_scan(self):
        outputs = []
        with tempfile.TemporaryDirectory(prefix="mc892-p6a-test-", dir="/tmp") as folder, capture_path() as capture:
            directory = Path(folder)
            fixture_path, raw_path, png_path = (directory / name for name in ("demo.json", "demo.rgba", "demo.png"))
            capture_raw = directory / "capture.rgba"
            capture_png = directory / "capture.png"
            commands = [
                ("demo", "--write-stream", fixture_path, "--png", png_path, "--rgba", raw_path),
                ("decode", fixture_path, "--details"),
                ("replay", fixture_path, "--surface", "0x2000"),
                ("--help",),
                ("decode", capture, "--details"),
                ("replay", capture, "--crop", 1024, 682, "--rgba", capture_raw, "--png", capture_png),
            ]
            if any(p.is_file() for p in stock.FIRMWARE_PATHS) and stock.DEFAULT_KEY_FILE.is_file() and shutil.which("node"):
                commands.append(("verify-firmware",))
            for args in commands:
                result = cli(*args)
                outputs.extend((result.stdout, result.stderr))
                self.assertEqual(result.returncode, 0, f"CLI failed for {args[0]}")
            self.assertEqual(json.loads(outputs[2])["jobs"], 3)
            self.assertEqual(json.loads(outputs[4])["surface"]["rgba_sha256"],
                             hashlib.sha256(raw_path.read_bytes()).hexdigest())
            outputs.extend(path.read_bytes() for path in directory.iterdir())
            tampered = json.loads(fixture_path.read_bytes())
            tampered["batches"][0]["pixel"].append(-1)
            fixture_path.write_text(json.dumps(tampered), encoding="utf-8")
            error = cli("decode", fixture_path)
            self.assertEqual(error.returncode, 1)
            self.assertIn(b"expected a uint32", error.stderr)
            outputs.extend((error.stdout, error.stderr, fixture_path.read_bytes(), raw_path.read_bytes(), png_path.read_bytes()))
        if stock.DEFAULT_KEY_FILE.is_file():
            key = inspect_container.read_key(stock.DEFAULT_KEY_FILE)
            signatures = (key, key.hex().encode(), key.hex().upper().encode(), key.hex(" ").encode(),
                          base64.b64encode(key), base64.urlsafe_b64encode(key))
            files = ("research/probes/s1_dmp_gpu.py", "research/probes/test_re_dmp_gpu.py", "registry/mc892_dmp_isa.json", "docs/re-mc892-dmp-gpu.md")
            for name in files:
                outputs.append((dmp.ROOT / name).read_bytes())
            self.assertFalse(any(token in output for output in outputs for token in signatures) or
                             any(key.hex().encode() in output.lower() for output in outputs),
                             "key signature in deliverables or CLI output")


if __name__ == "__main__":
    unittest.main()
