"""Standalone, build and board tests for the MC892 JPEG MMIO windows."""

import ctypes as C
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from PIL import Image

import s1_re_index as index
from .test_osd_sd_input import QemuBoardTestCase, checked, qemu_flags


SOURCE = Path(__file__).resolve().with_name("mc892_jpeg_cdu.c")
BUILD_DIR = Path("/home/user/github-project/lumix/s1/build")
WARNINGS = (
    "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-O2", "-Wshadow=local",
    "-Wmissing-prototypes", "-Wstrict-prototypes", "-Wredundant-decls",
)

CDU = (0x7C064000, 0x7C074000, 0x7C080000, 0x7C090000)
INTIDS = (320, 323, 326, 329)
JPU = 0x7C157000
JPD_CTRL = 0x7C156000
CDU_BUSY, CDU_PENDING = 0x100, 0x200
JPU_BUSY, JPU_DONE, JPU_ERROR = 1, 2, 4
RAM_BASE, RAM_SIZE = 0x08400000, 0x1000
DMA_READ = C.CFUNCTYPE(C.c_bool, C.c_void_p, C.c_uint64, C.c_void_p, C.c_size_t)
DMA_WRITE = DMA_READ
IRQ = C.CFUNCTYPE(None, C.c_void_p, C.c_uint, C.c_bool)


class JPEGCDUTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="mc892-jpeg-host-")
        cls.addClassCleanup(tmp.cleanup)
        work = Path(tmp.name)
        output = work / "mc892_jpeg_cdu.so"
        checked(["gcc", *WARNINGS, "-DMC892_STANDALONE", "-shared", "-fPIC",
                 SOURCE, "-o", output, "-ljpeg"], work)
        library = C.CDLL(str(output))
        ptr, u32, u64 = C.c_void_p, C.c_uint32, C.c_uint64
        cls.api = {}
        for name, result, *args in (
            ("new", ptr, DMA_READ, DMA_WRITE, IRQ, ptr),
            ("free", None, ptr),
            ("reset", None, ptr),
            ("step", None, ptr),
            ("read", C.c_bool, ptr, u64, C.c_uint, C.POINTER(u32)),
            ("write", C.c_bool, ptr, u64, C.c_uint, u32),
        ):
            fn = getattr(library, "mc892_jpeg_cdu_" + name)
            fn.restype, fn.argtypes = result, args
            cls.api[name] = fn

    def setUp(self):
        self.ram = (C.c_uint8 * RAM_SIZE)(*(i % 251 for i in range(RAM_SIZE)))
        self.dma_log = []
        self.irq_log = []
        self.deny_reads = False
        self.dma_callback = DMA_READ(self.dma)
        self.irq_callback = IRQ(self.irq)
        self.dev = self.api["new"](self.dma_callback, DMA_WRITE(), self.irq_callback, None)
        self.assertTrue(self.dev)
        self.addCleanup(self.api["free"], self.dev)

    def dma(self, opaque, addr, buf, size):
        self.dma_log.append(("read" if buf else "probe", addr, size))
        off = addr - RAM_BASE
        if not 0 <= off <= len(self.ram) - size:
            return False
        if buf:
            if self.deny_reads:
                return False
            C.memmove(buf, C.addressof(self.ram) + off, size)
        return True

    def irq(self, opaque, intid, level):
        self.irq_log.append((intid, level))

    def read(self, addr, width=4):
        value = C.c_uint32()
        self.assertTrue(self.api["read"](self.dev, addr, width, C.byref(value)),
                        f"read {addr:#x}, width {width}")
        return value.value

    def write(self, addr, value, width=4):
        self.assertTrue(self.api["write"](self.dev, addr, width, value),
                        f"write {addr:#x}, width {width}")

    def step(self):
        self.api["step"](self.dev)

    def start_cdu(self, channel):
        base = CDU[channel]
        if channel < 2:
            self.write(base, self.read(base) | 8)
            self.assertFalse(self.read(base) & 8)
        else:
            self.write(base + 0x18, self.read(base + 0x18) | 0x100)
            self.assertFalse(self.read(base + 0x18) & 0x100)

    def ack_cdu(self, channel):
        base = CDU[channel]
        if channel < 2:
            self.write(base + 4, self.read(base + 4) | 2)
            self.assertFalse(self.read(base + 4) & 2)
        else:
            self.write(base + 0xC, self.read(base + 0xC) & ~CDU_PENDING)

    def program_stream(self, base=RAM_BASE, size=0x200, cursor=0, end=None):
        # Jpd::setStreamBuffParam writes the physical base, cursor, span, and end.
        for offset, value in ((0x60, base), (0x68, cursor), (0x64, size),
                              (0x70, (base + size) & 0xFFFFFFFF if end is None else end)):
            self.write(JPU + offset, value)

    def test_all_five_windows_registers_reserved_words_and_reset(self):
        registers = [
            (CDU[0], 0x6000), (CDU[1], 0x2000), (CDU[1] + 0x310, 0x12345678),
            (CDU[2] + 0x18, 0x82), (CDU[3] + 0x18, 0x40),
            (CDU[3] + 0x208, 0xABCDEF), (JPU, 1), (JPU + 0x34, 2),
            (JPU + 0x8C, 0x11223344), (JPU + 0x810, 1),
        ]
        for addr, value in registers:
            self.assertEqual(self.read(addr), 0)
            self.write(addr, value)
        for addr, value in registers:
            self.assertEqual(self.read(addr), value)
        for base in (*CDU, JPU):
            with self.subTest(base=hex(base)):
                self.write(base + 0xFFC, 0xFFFFFFFF)
                self.assertEqual(self.read(base + 0xFFC), 0)
        self.assertEqual(self.read(JPU + 0x4C, 2), 0)
        self.assertEqual(self.irq_log, [])
        self.assertEqual(self.dma_log, [])
        self.api["reset"](self.dev)
        for addr, _ in registers:
            self.assertEqual(self.read(addr), 0)

    def test_gap_access_alignment_and_width_rejection(self):
        addresses = {(base + off, width) for base in (*CDU, JPU)
                     for off, width in ((-4, 4), (0x1000, 4), (1, 4), (2, 4),
                                        (0, 0), (0, 1), (0, 2), (0, 3), (0, 8),
                                        (0xFFD, 4), (0xFFE, 4))}
        addresses |= {(0x7C06000C, 4), (0x7C07000C, 4), (JPD_CTRL + 0x54, 4),
                      (0xFFFFFFFFFFFFFFFF, 4), (JPU + 0x4C, 4), (JPU + 0x4E, 2)}
        for addr, width in sorted(addresses):
            with self.subTest(addr=hex(addr), width=width):
                value = C.c_uint32(0xDEADBEEF)
                self.assertFalse(self.api["read"](self.dev, addr, width, C.byref(value)))
                self.assertEqual(value.value, 0xDEADBEEF)
                self.assertFalse(self.api["write"](self.dev, addr, width, 0xFFFFFFFF))
        self.assertFalse(self.api["write"](self.dev, JPU + 0x4C, 2, 1))
        self.assertFalse(self.api["read"](self.dev, JPU, 4, None))
        self.assertEqual(self.read(JPU + 0x4C, 2), 0)
        self.assertEqual(self.irq_log, [])

    def test_cdu_four_independent_level_irqs_and_acknowledgements(self):
        for i, base in enumerate(CDU):
            self.write(base + 0xC, 0x80000000)
            self.start_cdu(i)
            self.assertEqual(self.read(base + 0xC), 0x80000000 | CDU_BUSY)
            self.start_cdu(i)
        self.assertEqual(self.irq_log, [])
        self.step()
        self.step()
        self.assertEqual(self.irq_log, [(intid, True) for intid in INTIDS])
        for i in (3, 0, 2, 1):
            base = CDU[i]
            self.assertEqual(self.read(base + 0xC), 0x80000000 | CDU_PENDING)
            if i >= 2:
                self.write(base + 0xC, self.read(base + 0xC))
                self.assertTrue(self.read(base + 0xC) & CDU_PENDING)
            self.ack_cdu(i)
            self.assertEqual(self.irq_log[-1], (INTIDS[i], False))
            self.ack_cdu(i)
            self.assertEqual(self.read(base + 0xC), 0x80000000)
        self.assertEqual(self.irq_log, [(intid, True) for intid in INTIDS] +
                         [(INTIDS[i], False) for i in (3, 0, 2, 1)])
        self.assertEqual(self.dma_log, [])

    def test_cdu_stop_retrigger_and_reset_drop_busy_and_irq(self):
        for i, base in enumerate(CDU):
            self.write(base + 0x18, 1)
            self.start_cdu(i)
            self.write(base + 0x18, 0)
            self.assertEqual(self.read(base + 0xC), 0)
        self.step()
        self.assertEqual(self.irq_log, [])
        self.start_cdu(0)
        self.step()
        self.start_cdu(0)
        self.assertEqual(self.read(CDU[0] + 0xC), CDU_BUSY | CDU_PENDING)
        self.ack_cdu(0)
        self.step()
        self.start_cdu(1)
        self.api["reset"](self.dev)
        self.step()
        self.assertEqual(self.irq_log, [(320, True), (320, False), (320, True), (320, False)])
        for base in CDU:
            self.assertEqual(self.read(base + 0xC), 0)

    def test_jpu_descriptor_snapshot_bounded_read_and_status_clear(self):
        original = bytes(self.ram)
        base = RAM_BASE + RAM_SIZE - 0x200
        self.program_stream(base, cursor=0x133)
        self.assertEqual([self.read(JPU + off) for off in (0x60, 0x64, 0x68, 0x70)],
                         [base, 0x200, 0x133, RAM_BASE + RAM_SIZE])
        self.write(JPU + 0x800, 1)
        self.assertEqual(self.read(JPU + 0x808), JPU_BUSY)
        self.write(JPU + 0x808, 0)
        self.program_stream(0xFFFFFFFF)
        self.write(JPU + 0x800, 1)
        self.assertEqual(self.read(JPU + 0x808), JPU_BUSY)
        self.assertEqual(self.dma_log, [])
        self.step()
        self.step()
        self.assertEqual(self.read(JPU + 0x808), JPU_DONE)
        self.assertEqual(self.dma_log, [("probe", base, 0x200), ("read", base + 0x133, 0x80)])
        self.assertEqual(bytes(self.ram), original)
        self.assertEqual(self.irq_log, [])
        self.write(JPU + 0x808, 0xFFFFFFFF)
        self.assertEqual(self.read(JPU + 0x808), JPU_DONE)
        self.write(JPU + 0x808, 0)
        self.assertEqual(self.read(JPU + 0x808), 0)
        self.assertEqual(self.read(JPU + 0x4C, 2), 0)

    def test_jpu_rejects_invalid_descriptors_before_probing(self):
        cases = (
            (RAM_BASE, 0, None),
            (RAM_BASE + 1, 0x80, None),
            (RAM_BASE, 0x81, None),
            (RAM_BASE, 0x1000080, None),
            (RAM_BASE, 0x100, RAM_BASE + 0x80),
            (0x1FFFFF80, 0x100, None),
            (0xFFFFFF80, 0x100, None),
        )
        for base, size, end in cases:
            with self.subTest(base=hex(base), size=hex(size), end=end):
                self.program_stream(base, size, end=end)
                self.write(JPU + 0x800, 1)
                self.step()
                self.assertEqual(self.read(JPU + 0x808), JPU_ERROR)
        self.assertEqual(self.dma_log, [])
        self.assertEqual(self.irq_log, [])

    def test_jpu_cursor_limits_sample_and_rejects_empty_remainder(self):
        base = RAM_BASE + RAM_SIZE - 0x80
        self.program_stream(base, size=0x80, cursor=0x7F)
        self.write(JPU + 0x800, 1)
        self.step()
        self.assertEqual(self.read(JPU + 0x808), JPU_DONE)
        self.assertEqual(self.dma_log, [("probe", base, 0x80), ("read", base + 0x7F, 1)])

        self.dma_log.clear()
        for cursor in (0x80, 0x81, 0xFFFFFFFF):
            with self.subTest(cursor=hex(cursor)):
                self.program_stream(base, size=0x80, cursor=cursor)
                self.write(JPU + 0x800, 1)
                self.step()
                self.assertEqual(self.read(JPU + 0x808), JPU_ERROR)
        self.assertEqual(self.dma_log, [])

    def test_jpu_probe_failure_and_dma_read_failure(self):
        boundary = RAM_BASE + RAM_SIZE - 0x80
        self.program_stream(boundary, 0x100)
        self.write(JPU + 0x800, 1)
        self.step()
        self.assertEqual(self.read(JPU + 0x808), JPU_ERROR)
        self.assertEqual(self.dma_log, [("probe", boundary, 0x100)])

        self.dma_log.clear()
        self.deny_reads = True
        self.program_stream(size=0x80)
        self.write(JPU + 0x800, 1)
        self.step()
        self.assertEqual(self.read(JPU + 0x808), JPU_ERROR)
        self.assertEqual(self.dma_log, [("probe", RAM_BASE, 0x80), ("read", RAM_BASE, 0x80)])

    def test_jpu_stop_and_reset_cancel_without_dma(self):
        self.program_stream()
        self.write(JPU + 0x800, 1)
        self.write(JPU + 0x800, 0)
        self.step()
        self.assertEqual(self.read(JPU + 0x808), 0)
        self.write(JPU + 0x800, 1)
        self.api["reset"](self.dev)
        self.step()
        for offset in (0x60, 0x64, 0x68, 0x70, 0x800, 0x808):
            self.assertEqual(self.read(JPU + offset), 0)
        self.assertEqual(self.dma_log, [])


class QemuJPEGCDUTests(unittest.TestCase):
    def test_encode_fixture_requires_qtest_accelerator(self):
        qemu = Path(os.getenv("MC892_BOARD_QEMU", QemuBoardTestCase.default_qemu())).resolve()
        self.encode_receipt = {}
        with tempfile.TemporaryDirectory(prefix="qt-") as tmp:
            for with_socket in (False, True):
                with self.subTest(with_qtest_socket=with_socket):
                    args = [qemu, "-M", "mc892,jpeg-encode-fixture=on", "-accel", "tcg",
                            "-S", "-nodefaults", "-display", "none"]
                    if with_socket:
                        args += ["-qtest", "unix:qt,server=on,wait=off"]
                    result = subprocess.run(args, cwd=tmp, capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn("mc892: jpeg-encode-fixture requires the qtest accelerator", result.stderr)
                    self.encode_receipt["tcg_with_socket" if with_socket else "tcg"] = {
                        "command": [str(arg) for arg in args],
                        "exit_code": result.returncode, "stderr": result.stderr.strip(),
                    }

    def test_8_2_2_object_with_strict_warnings(self):
        root = os.environ.get("MC892_QEMU_BUILD")
        if root is None:
            candidates = [BUILD_DIR / name for name in ("mc892-phase6-final", "mc892-clean-final")]
            root = next((path for path in candidates
                         if (path / "obj/compile_commands.json").is_file()
                         and (path / "source/VERSION").is_file()), candidates[0])
        root = Path(root).resolve()
        flags = qemu_flags(root)
        entries = json.loads((root / "obj/compile_commands.json").read_text())
        board = next(entry for entry in entries if Path(entry["file"]).name == "mc892_board.c")
        # Meson records absolute includes in the original build directory.
        # Rebase its obj/source paths when checking a relocated build.
        original = Path(board["directory"]).parent
        for i, flag in enumerate(flags[:-1]):
            if flag == "-isystem":
                path = Path(flags[i + 1])
                if path.is_relative_to(original):
                    flags[i + 1] = str(root / path.relative_to(original))
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="mc892-jpeg-qemu-") as tmp:
            work = Path(tmp)
            obj = work / "mc892_jpeg_cdu.o"
            checked(["gcc", *WARNINGS, *flags, "-c", SOURCE,
                     "-o", obj], work)
            self.assertEqual(obj.read_bytes()[:4], b"\x7fELF")

    def test_header_windows_are_registered_without_overlap(self):
        definitions = {parts[1]: parts[2] for line in SOURCE.with_suffix(".h").read_text().splitlines()
                       if len(parts := line.split()) == 3 and parts[0] == "#define"}
        existing = index.qemu_windows()
        windows = zip(("CDU0", "CDU1", "CDU2", "CDU3", "JPU", "CTRL"), (*CDU, JPU, JPD_CTRL),
                      ("ch0", "ch1", "ch2", "ch3", "jpu", "jpd-control"),
                      (0x1000, 0x1000, 0x1000, 0x1000, 0x1000, 0x54), strict=True)
        for name, base, bank, span in windows:
            start = index.c_number(f"MC892_JPEG_{name}_BASE", definitions)
            size = index.c_number(f"MC892_JPEG_{name}_SIZE", definitions)
            with self.subTest(region=name):
                self.assertEqual((start, size), (base, span))
                self.assertEqual([win for win in existing if win.start < start + size and start < win.end],
                                 [index.Window(start, size, f"mc892-jpeg-cdu.{bank}", index.SPECIFIC)])


def color_fixture():
    # Two constant MCU regions expose Cb/Cr order and separate signed values.
    width, height = 19, 17
    left = (96, 161, 97)
    right = (172, 96, 149)
    image = Image.new("YCbCr", (width, height))
    image.putdata([left if x < 16 else right for _ in range(height) for x in range(width)])
    jpeg = io.BytesIO()
    image.save(jpeg, "JPEG", quality=100, subsampling=2)
    return jpeg.getvalue()


def stock_layout_prefix():
    # Use standard libjpeg tables and the stock grouping/order of JPEG markers.
    # The reviewed V2.40 software header uses Y sampling factors 2x1.
    jpeg = io.BytesIO()
    Image.new("RGB", (29, 17)).save(jpeg, "JPEG", quality=75, subsampling=1)
    data = jpeg.getvalue()
    segments = {}
    position = 2
    while 0xDA not in segments:
        marker = data[position + 1]
        size = int.from_bytes(data[position + 2:position + 4], "big")
        end = position + 2 + size
        segments.setdefault(marker, bytearray()).extend(data[position + 4:end])
        position = end

    prefix = bytearray(b"\xff\xd8")
    for marker in (0xDB, 0xC4, 0xC0, 0xDA):
        segment = segments[marker]
        prefix.extend(bytes((0xFF, marker)) + (len(segment) + 2).to_bytes(2, "big") + segment)
    return bytes(prefix)


class JPEGCDUBoardCase(QemuBoardTestCase):
    def read_bytes(self, addr, size):
        return bytes.fromhex(self.qt(f"read {addr:#x} {size:#x}").removeprefix("0x"))

    def encode_fixture(self):
        width, height, stride = 32, 24, 128
        stream, luma, chroma = RAM_BASE, RAM_BASE + 0x1000, RAM_BASE + 0x2000
        guard = b"\xa5" * 16
        colors = ((96, 161, 97), (172, 96, 149), (118, 161, 97), (180, 96, 149))
        y_data = b"".join(bytes([colors[i][0]] * 16 + [colors[i + 1][0]] * 16) +
                          b"\xc3" * (stride - width) for i in [0] * 16 + [2] * 8)
        c_row = bytes([colors[0][1] ^ 0x80, colors[0][2] ^ 0x80] * 8 +
                      [colors[1][1] ^ 0x80, colors[1][2] ^ 0x80] * 8)
        c_data = (c_row + b"\x3c" * (stride - width)) * (height // 2)
        planes = ((luma, guard + y_data + guard), (chroma, guard + c_data + guard))
        for addr, data in planes:
            self.load(addr - len(guard), data)
        for offset, value in ((0x34, 2), (0x54, 0), (0x58, 14),
                              (0x78, luma), (0x7C, stride), (0x80, height),
                              (0x84, chroma), (0x88, stride), (0x8C, height),
                              (0x98, height - 1), (0xA4, width), (0xA8, height),
                              (0xAC, 2), (0xB0, 0)):
            self.write(JPU + offset, value)
        for offset, value in ((0, 0x32), (0x1C, 0), (0x20, height),
                              (0x24, 0), (0x28, width)):
            self.write(JPD_CTRL + offset, value)
        return stream, guard, planes, colors

    def encode_result(self):
        words = [self.read(JPD_CTRL + off) for off in (0x50, 0x2C, 0x30, 0x34)]
        raw = int.from_bytes(bytes(words), "big")
        jpu_status = self.read(JPU + 0x808)
        control_status = self.read(JPD_CTRL + 0x3C)
        return {
            "jpu_808": jpu_status,
            "control_3c": control_status,
            "encoding_status_from_stock_predicate": 11 if jpu_status & 2 and control_status & 0x40 else 0,
            "length_words_50_2c_30_34": words,
            "size_before_subtract": raw,
            "size_after_saturating_subtract_14": max(0, raw - 14),
            "output_flag_4c_bit0": self.read(JPU + 0x4C, "w") & 1,
        }

    def encode_submit(self, stream, span, cursor, end=None, limit=None):
        before = self.read(JPU + 0x808)
        for offset, value in ((0x60, stream), (0x68, cursor), (0x64, span),
                              (0x70, stream + span if end is None else end),
                              (0x48, span - cursor if limit is None else limit)):
            self.write(JPU + offset, value)
        self.write(JPU + 0x800, 1)
        self.assertEqual(self.read(JPU + 0x808), before)
        self.write(JPD_CTRL + 4, 1)
        self.assertEqual(self.read(JPU + 0x808), JPU_BUSY)


class QemuJPEGCDUEncodeFixtureTests(JPEGCDUBoardCase):
    machine = "mc892,jpeg-encode-fixture=on"

    def test_jpe_encodes_planes_with_guarded_output_and_stock_length_reader(self):
        stream, guard, planes, colors = self.encode_fixture()
        span, cursor = 0x800, 13
        pristine = b"\xa5" * (span + 2 * len(guard))
        self.load(stream - len(guard), pristine)
        clock = int(self.qt("clock_step 0"))
        self.encode_submit(stream, span, cursor)
        busy = self.encode_result()
        self.assertEqual((busy["control_3c"], busy["size_after_saturating_subtract_14"]), (0, 0))
        # Subsequent writes must not change the submitted DMA descriptor.
        self.write(JPU + 0x78, JPU)
        self.write(JPU + 0x68, span)
        self.write(JPU + 0x48, 1)
        almost = int(self.qt("clock_step 999"))
        self.assertEqual(self.read(JPU + 0x808), JPU_BUSY)
        self.assertEqual(self.read_bytes(stream - len(guard), len(pristine)), pristine)
        finish = int(self.qt("clock_step 1"))
        self.assertEqual((almost - clock, finish - clock), (999, 1000))
        result = self.encode_result()
        self.assertEqual((result["jpu_808"], result["control_3c"], result["output_flag_4c_bit0"]),
                         (JPU_DONE, 0x40, 0))
        size = result["size_after_saturating_subtract_14"]
        self.assertGreater(size, 0)
        self.assertLess(size, span - cursor)
        start = len(guard) + cursor
        region = self.read_bytes(stream - len(guard), len(pristine))
        output = region[start:start + size]
        self.assertEqual(output[:3], b"\xff\xd8\xff")
        self.assertEqual(output[-2:], b"\xff\xd9")
        self.assertEqual(region[:start] + region[start + size:], pristine[:start] + pristine[start + size:])
        self.assertEqual([self.read_bytes(addr - len(guard), len(data)) for addr, data in planes],
                         [data for _, data in planes])
        with Image.open(io.BytesIO(output)) as image:
            image.load()
            self.assertEqual((image.format, image.size), ("JPEG", (32, 24)))
            samples = [image.convert("YCbCr").getpixel(xy) for xy in ((4, 4), (27, 4), (4, 21), (27, 21))]
        for actual, expected in zip(samples, colors, strict=True):
            self.assertTrue(all(abs(a - e) <= 5 for a, e in zip(actual, expected, strict=True)),
                            (actual, expected))
        state = self.qmp("qom-get", path="/machine/mc892-jpeg-cdu", property="state")
        self.assertEqual((state["encoded-bytes"], state["decoded-bytes"], state["sampled-bytes"]),
                         (size, 0, 0))
        self.assertFalse(state["jpu-busy"])
        self.assertFalse(any(channel["irq"] for channel in state["channels"]))
        # Stock ISR confirms the request before software reads the result.
        self.write(JPD_CTRL + 4, 4)
        self.assertEqual(self.encode_result(), result)
        self.write(JPD_CTRL + 0x3C, 0)
        self.write(JPD_CTRL + 4, 4)
        self.write(JPU + 0x808, 0)
        cleared = self.encode_result()
        self.assertEqual((cleared["jpu_808"], cleared["control_3c"]), (0, 0))
        self.assertEqual(cleared["length_words_50_2c_30_34"], result["length_words_50_2c_30_34"])
        self.encode_receipt = {
            "elapsed_ns": [0, almost - clock, finish - clock],
            "jpu_808_at_each_time": [JPU_BUSY, JPU_BUSY, result["jpu_808"]],
            "busy_result": busy, "completion": result, "after_ack": result, "after_clear": cleared,
            "stream": {"base": stream, "span": span, "cursor": cursor,
                       "effective_start": stream + cursor, "jpeg_end_exclusive": stream + cursor + size,
                       "end_exclusive": stream + span, "guard_byte_hex": "a5",
                       "untouched_before_jpeg": start, "untouched_after_jpeg": len(region) - start - size},
            "unchanged_inputs": [{"base": addr, "guarded_bytes": len(data),
                                  "sha256": hashlib.sha256(data).hexdigest()} for addr, data in planes],
            "jpeg": {"size": size, "hex": output.hex(), "sha256": hashlib.sha256(output).hexdigest(),
                     "soi": output[:2].hex(), "eoi": output[-2:].hex(),
                     "width": 32, "height": 24, "decoded_ycbcr_samples": samples},
            "qmp_cdu_irq_asserted": 0,
        }

    def test_jpe_capacity_and_invalid_descriptor_clear_stale_success(self):
        stream, guard, planes, _ = self.encode_fixture()
        span = 0x800
        pristine = b"\xa5" * (span + 2 * len(guard))
        self.load(stream - len(guard), pristine)
        self.encode_submit(stream, span, 0)
        self.qt("clock_step 1000")
        size = self.encode_result()["size_after_saturating_subtract_14"]
        self.assertGreater(size, 0)
        reference = self.read_bytes(stream, size)
        self.write(JPD_CTRL + 4, 4)
        self.load(stream - len(guard), pristine)
        self.encode_submit(stream, span, span - size)
        self.qt("clock_step 1000")
        self.assertEqual(self.encode_result()["size_after_saturating_subtract_14"], size)
        exact = self.read_bytes(stream - len(guard), len(pristine))
        self.assertEqual(exact, pristine[:-len(guard) - size] + reference + guard)
        self.encode_receipt = {"exact_fit": {"capacity": size, "result": self.encode_result(),
                                             "end_guard_hex": exact[-len(guard):].hex()}, "negative": {}}
        for case, base, cursor, end, limit in (
            ("capacity_one_byte_short", stream, span - size + 1, stream + span, None),
            ("limit_one_byte_short", stream, 13, stream + span, size - 1),
            ("limit_exceeds_stream", stream, 13, stream + span, span),
            ("inconsistent_stream_end", stream, 13, stream + span - 128, None),
            ("stream_aliases_input", planes[0][0], 13, planes[0][0] + span, None),
        ):
            with self.subTest(case=case):
                self.write(JPD_CTRL + 4, 4)
                self.load(stream - len(guard), pristine)
                self.encode_submit(base, span, cursor, end, limit)
                busy = self.encode_result()
                self.assertEqual((busy["control_3c"], busy["size_before_subtract"]), (0, 0))
                self.qt("clock_step 1000")
                failure = self.encode_result()
                self.assertEqual((failure["jpu_808"], failure["control_3c"], failure["size_before_subtract"]),
                                 (JPU_DONE | JPU_ERROR, 0x80, 0))
                self.assertEqual(self.read_bytes(stream - len(guard), len(pristine)), pristine)
                self.assertEqual([self.read_bytes(addr - len(guard), len(data)) for addr, data in planes],
                                 [data for _, data in planes])
                state = self.qmp("qom-get", path="/machine/mc892-jpeg-cdu", property="state")
                self.assertEqual(state["encoded-bytes"], 0)
                self.assertFalse(state["jpu-busy"])
                self.write(JPD_CTRL + 0x3C, 0)
                self.write(JPU + 0x808, 0)
                clear = self.encode_result()
                self.assertEqual((clear["jpu_808"], clear["control_3c"]), (0, 0))
                self.encode_receipt["negative"][case] = {
                    "base": base, "span": span, "cursor": cursor, "end": end,
                    "stream_remaining": span - cursor, "programmed_limit": span - cursor if limit is None else limit,
                    "bytes_written": 0, "guarded_bytes_compared": len(pristine),
                    "inputs_unchanged": True, "result": failure, "after_clear": clear,
                }


class QemuJPEGCDUBoardTests(JPEGCDUBoardCase):
    def test_jpe_default_preserves_sos_prefix_output_and_length_words(self):
        stream, guard, planes, _ = self.encode_fixture()
        prefix = stock_layout_prefix()
        self.assertEqual(len(prefix), 589)
        self.assertEqual(prefix[-14:-10], b"\xff\xda\x00\x0c")
        self.assertEqual(prefix[0x231:0x235], b"\x00\x11\x00\x1d")
        prefix_sha = hashlib.sha256(prefix).hexdigest()
        self.assertEqual(prefix_sha, "ccc44595c7b2e58ffbadf1e75f683394de34933b8a96c98e862966efd67300ed")
        start, span = 13, 0x800
        cursor = start + len(prefix)
        pristine = b"\xa5" * (len(guard) + start) + prefix + b"\xa5" * (span - cursor + len(guard))
        trace = {}
        for label, words in (("zero_length_words", [0, 0, 0, 0]), ("seeded_length_words", [1, 2, 3, 4])):
            with self.subTest(length_words=words):
                self.load(stream - len(guard), pristine)
                for offset, word in zip((0x50, 0x2C, 0x30, 0x34), words, strict=True):
                    self.write(JPD_CTRL + offset, word)
                idle = self.encode_result()
                self.assertEqual((idle["jpu_808"], idle["control_3c"], idle["length_words_50_2c_30_34"]),
                                 (0, 0, words))
                self.encode_submit(stream, span, cursor)
                busy = self.encode_result()
                self.assertEqual((busy["jpu_808"], busy["control_3c"], busy["length_words_50_2c_30_34"]),
                                 (1, 0, words))
                self.qt("clock_step 999")
                self.assertEqual(self.encode_result(), busy)
                self.assertEqual(self.read_bytes(stream - len(guard), len(pristine)), pristine)
                self.qt("clock_step 1")
                done = self.encode_result()
                self.assertEqual((done["jpu_808"], done["control_3c"], done["length_words_50_2c_30_34"]),
                                 (3, 0x80, words))
                self.assertEqual(done["encoding_status_from_stock_predicate"], 0)
                current = self.read_bytes(stream - len(guard), len(pristine))
                self.assertEqual(current, pristine)
                self.assertEqual([self.read_bytes(addr - len(guard), len(data)) for addr, data in planes],
                                 [data for _, data in planes])
                state = self.qmp("qom-get", path="/machine/mc892-jpeg-cdu", property="state")
                self.assertNotIn("encoded-bytes", state)
                self.assertEqual((state["decoded-bytes"], state["sampled-bytes"]), (0, 0))
                self.write(JPD_CTRL + 4, 4)
                self.assertEqual(self.encode_result(), done)
                self.write(JPD_CTRL + 0x3C, 0)
                self.write(JPD_CTRL + 4, 4)
                self.write(JPU + 0x808, 0)
                self.assertEqual(self.encode_result(), idle)
                trace[label] = {"idle": idle, "submitted_and_999ns": busy, "1000ns_and_ack": done,
                                "after_clear": idle, "stock_result_output_size": 0,
                                "stream_before_sha256": hashlib.sha256(pristine).hexdigest(),
                                "stream_after_sha256": hashlib.sha256(current).hexdigest(),
                                "changed_bytes": 0, "compared_bytes": len(current),
                                "guarded_input_bytes_unchanged": sum(len(data) for _, data in planes)}
        self.encode_receipt = {"machine": self.machine, "stream_base": stream, "span": span,
                               "header_start": start, "header_bytes": len(prefix), "header_sha256": prefix_sha,
                               "sof_geometry": [29, 17], "sos_bytes": 14, "cursor": cursor,
                               "added_encoding_bytes": 0, "cases": trace}

    def test_jpd_real_jpeg_gate_and_active_plane_geometry(self):
        stream = RAM_BASE
        luma = RAM_BASE + 0x1000
        chroma = RAM_BASE + 0x2000
        width, height, stride = 19, 17, 128
        cursor = 13
        fixture = color_fixture()
        span = (cursor + len(fixture) + 127) & ~127
        guard = b"\xa5" * (stride * 24)
        for addr in (luma, chroma):
            self.load(addr, guard)
        self.load(stream, b"\xde" * cursor + fixture + b"\x00" * (span - cursor - len(fixture)))
        for offset, value in ((0x34, 1), (0x48, span), (0x60, stream), (0x68, cursor), (0x64, span),
                              (0x70, stream + span), (0x78, luma), (0x7c, stride), (0x80, 24),
                              (0x84, chroma), (0x88, stride), (0x8c, 24), (0x98, 23),
                              (0xa4, 32), (0xa8, 25), (0xac, 2), (0xb0, 0), (0xd4, 1)):
            self.write(JPU + offset, value)
        self.write(JPD_CTRL, 0xA)
        self.write(JPD_CTRL + 0x38, 0xE0)
        self.write(JPD_CTRL + 0x40, 1)
        self.write(JPU + 0x800, 1)
        self.qt("clock_step 1000")
        self.assertEqual(self.read(JPU + 0x808), 0)
        self.assertEqual(self.read_bytes(luma, len(guard)), guard)
        self.write(JPD_CTRL + 4, 1)
        self.assertEqual(self.read(JPU + 0x808), JPU_BUSY)
        # Pending work must retain the latched target and stream.
        self.write(JPU + 0x78, 0x7C157000)
        self.write(JPU + 0x68, span)
        self.qt("clock_step 1000")
        self.assertEqual(self.read(JPU + 0x808), 3)
        self.assertEqual(self.read(JPD_CTRL + 0x3C), 0x40)
        state = self.qmp("qom-get", path="/machine/mc892-jpeg-cdu", property="state")
        self.assertEqual((state["decoded-bytes"], state["sampled-bytes"]), (19 * 17 + 20 * 9, 0))
        y_row = bytes([96] * 16 + [172] * 3)
        c_row = bytes([33, 225] * 8 + [224, 21] * 2)
        for addr, pixels, rows in ((luma, y_row, height), (chroma, c_row, (height + 1) // 2)):
            expected = (pixels + guard[len(pixels):stride]) * rows + guard[rows * stride:]
            self.assertEqual(self.read_bytes(addr, len(guard)), expected)
        self.assertEqual(width, len(y_row))
        # The ISR acknowledges the request first; software consumes status later.
        self.write(JPD_CTRL + 4, 4)
        self.assertEqual(self.read(JPD_CTRL + 0x3C), 0x40)
        self.write(JPD_CTRL + 0x3C, 0)
        self.write(JPU + 0x808, 0)
        self.assertEqual((self.read(JPU + 0x808), self.read(JPD_CTRL + 0x3C)), (0, 0))

        for failure in ("truncated", "mmio-plane", "y-block-bound"):
            with self.subTest(failure=failure):
                self.load(luma, guard)
                self.load(chroma, guard)
                self.write(JPU + 0x78, luma)
                self.write(JPU + 0x84, JPU if failure == "mmio-plane" else chroma)
                self.write(JPU + 0x98, 15 if failure == "y-block-bound" else 23)
                self.write(JPU + 0x68, cursor)
                stream_data = fixture[:len(fixture) // 2] if failure == "truncated" else fixture
                self.load(stream + cursor, stream_data + b"\x00" * (span - cursor - len(stream_data)))
                self.write(JPU + 0x800, 1)
                self.write(JPD_CTRL + 4, 1)
                self.qt("clock_step 1000")
                self.assertEqual((self.read(JPU + 0x808), self.read(JPD_CTRL + 0x3c)), (3, 0x80))
                self.assertEqual(self.read_bytes(luma, len(guard)), guard)
                self.assertEqual(self.read_bytes(chroma, len(guard)), guard)
                self.write(JPD_CTRL + 4, 4)

        # A stop before the timer leaves both destinations and result clear.
        self.write(JPU + 0x84, chroma)
        self.write(JPU + 0x98, 23)
        self.write(JPU + 0x800, 1)
        self.write(JPD_CTRL + 4, 1)
        self.write(JPU + 0x800, 0)
        self.qt("clock_step 1000")
        self.assertEqual((self.read(JPU + 0x808), self.read(JPD_CTRL + 0x3c)), (0, 0))
        self.assertEqual(self.read_bytes(luma, len(guard)), guard)
        self.assertEqual(self.read_bytes(chroma, len(guard)), guard)
        self.qmp("system_reset")
        self.assertEqual((self.read(JPU + 0x808), self.read(JPD_CTRL + 0x3c)), (0, 0))

    def test_jpeg_timer_ram_dma_and_gic_routes(self):
        path = "/machine/mc892-jpeg-cdu"
        initial = self.qmp("qom-get", path=path, property="state")
        self.assertEqual([(channel["base"], channel["intid"]) for channel in initial["channels"]],
                         list(zip(CDU, INTIDS)))
        for i, base in enumerate(CDU):
            self.write(base + (0 if i < 2 else 0x18), 8 if i < 2 else 0x100)
            self.assertEqual(self.read(base + 0xC), CDU_BUSY)
        self.load(RAM_BASE, bytes(range(128)))
        for offset, value in ((0x60, RAM_BASE), (0x68, 7), (0x64, 0x80),
                              (0x70, RAM_BASE + 0x80), (0x800, 1)):
            self.write(JPU + offset, value)
        self.assertEqual(self.read(JPU + 0x808), JPU_BUSY)

        self.qt("clock_step 1000")
        state = self.qmp("qom-get", path=path, property="state")
        self.assertEqual((self.read(JPU + 0x808), state["sampled-bytes"]), (JPU_DONE, 121))
        self.assertEqual((state["stream-base"], state["stream-size"], state["stream-aux"],
                          state["stream-end"]), (RAM_BASE, 0x80, 7, RAM_BASE + 0x80))
        self.assertTrue(all(channel["irq"] for channel in state["channels"]))
        pending_reg = 0x70001200 + 4 * (INTIDS[0] // 32)
        mask = sum(1 << (intid % 32) for intid in INTIDS)
        self.assertEqual(self.read(pending_reg) & mask, mask)
        for i, base in enumerate(CDU):
            self.assertEqual(self.read(base + 0xC), CDU_PENDING)
            self.write(base + (4 if i < 2 else 0xC), 2 if i < 2 else 0)
        self.assertEqual(self.read(pending_reg) & mask, 0)

        self.qmp("system_reset")
        self.assertEqual(self.qmp("qom-get", path=path, property="state"), initial)


if __name__ == "__main__":
    unittest.main()
