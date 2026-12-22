"""Exercise the public command lines with temporary, deterministic files."""

import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parent / 'research' / 'probes'))
from s1_verify_repo import S1_HOME


ROOT = Path(__file__).resolve().parent
LUT_RELATIVE_PATH = Path(".cache/dc-s1/VariCam_VLTs.zip")
LUT_LIBRARY = ROOT.parent / LUT_RELATIVE_PATH
if not LUT_LIBRARY.is_file():
    LUT_LIBRARY = S1_HOME / LUT_RELATIVE_PATH
ABC_SHA256 = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


class OfflineTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def run_cli(self, script, path, code, *args):
        run = subprocess.run(
            [sys.executable, ROOT / script, path, *args], capture_output=True, text=True,
        )
        self.assertEqual(run.returncode, code, (run.stdout, run.stderr))
        if code:
            self.assertTrue(run.stderr)
            self.assertNotIn("Traceback", run.stderr)
        else:
            self.assertEqual(run.stderr, "")
        return run

    def make_zip(self):
        path = self.folder / "probe.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr(ZipInfo("inner/"), b"")
            archive.writestr(ZipInfo("inner/PROBE.BIN"), b"abc")
            archive.writestr(ZipInfo("empty.txt"), b"")
        return path

    def test_zip(self):
        path = self.make_zip()
        run = self.run_cli("inspect_firmware.py", path, 0)
        self.assertEqual(json.loads(run.stdout), {
            "filename": path.name, "size_bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "entries": [
                {"name": "inner/PROBE.BIN", "size_bytes": 3, "sha256": ABC_SHA256},
                {"name": "empty.txt", "size_bytes": 0, "sha256": hashlib.sha256(b"").hexdigest()},
            ],
        })

    def test_plain_bin(self):
        path = self.folder / "probe.BIN"
        path.write_bytes(b"abc")
        run = self.run_cli("inspect_firmware.py", path, 0)
        self.assertEqual(json.loads(run.stdout), {
            "filename": path.name, "size_bytes": 3, "sha256": ABC_SHA256,
        })

    def test_truncated_zip(self):
        path = self.make_zip()
        path.write_bytes(path.read_bytes()[:-22])  # Remove the end-of-directory record.
        self.assertEqual(self.run_cli("inspect_firmware.py", path, 1).stdout, "")

    def test_damaged_member(self):
        path = self.make_zip()
        raw = path.read_bytes()
        self.assertEqual(raw.count(b"abc"), 1)
        path.write_bytes(raw.replace(b"abc", b"abd"))  # Directory stays readable.
        run = self.run_cli("inspect_firmware.py", path, 1)
        self.assertIn("CRC", run.stderr)
        self.assertIn("inner/PROBE.BIN", run.stderr)
        self.assertEqual(run.stdout, "")

    def test_missing_file(self):
        run = self.run_cli("inspect_firmware.py", self.folder / "missing.bin", 1)
        self.assertEqual(run.stdout, "")

    def test_unsupported_input(self):
        path = self.folder / "probe.txt"
        path.write_bytes(b"abc")
        self.assertEqual(self.run_cli("inspect_firmware.py", path, 2).stdout, "")

    def write_vlt(self, name="IDENTITY.vlt"):
        levels = [*range(0, 4096, 256), 4095]
        rows = [f"{r} {g} {b}" for b in levels for g in levels for r in levels]
        header = ['# panasonic vlt file version 1.0', '# source vlt file ""', 'LUT_3D_SIZE 17', '']
        path = self.folder / name
        path.write_bytes(("\r\n".join(header + rows) + "\r\n").encode("ascii"))
        return path

    def test_vlt_identity(self):
        path = self.write_vlt()
        report = json.loads(self.run_cli("inspect_vlt.py", path, 0).stdout)
        self.assertEqual(report, {
            "filename": path.name, "s1_filename_ok": True, "grid_size": 17,
            "rgb_rows": 4913, "min_value": 0, "max_value": 4095,
        })

    def test_vlt_import_filename(self):
        for name in ("TOOLONG09.vlt", "A_B.vlt"):
            with self.subTest(name=name):
                path = self.write_vlt(name)
                report = json.loads(self.run_cli("inspect_vlt.py", path, 1).stdout)
                self.assertFalse(report["s1_filename_ok"])
                self.assertEqual(report["rgb_rows"], 4913)
                desktop = self.run_cli("inspect_vlt.py", path, 0, "--probe", "0", "0", "0")
                self.assertEqual(json.loads(desktop.stdout)["output_rgb"], [0, 0, 0])

    def test_vlt_batch(self):
        empty = json.loads(self.run_cli("inspect_vlt.py", self.folder, 1).stdout)
        self.assertEqual(empty["total"], 0)
        self.write_vlt()
        clean = json.loads(self.run_cli("inspect_vlt.py", self.folder, 0).stdout)
        self.assertEqual(clean["passed"], 1)
        (self.folder / "BAD.vlt").write_text("broken")
        self.write_vlt("TOO LONG.vlt")
        mixed = json.loads(self.run_cli("inspect_vlt.py", self.folder, 1).stdout)
        self.assertEqual((mixed["passed"], mixed["total"]), (1, 3))
        self.assertEqual(sum("error" in row for row in mixed["files"]), 1)

    def test_vlt_trilinear_and_chart(self):
        path = self.write_vlt()
        chart = self.folder / "comparison.ppm"
        run = self.run_cli("inspect_vlt.py", path, 0, "--probe", "4001", "1234", "17", "--chart", chart)
        self.assertEqual(json.loads(run.stdout)["output_rgb"], [4001, 1234, 17])
        header, raster = chart.read_bytes().split(b"255\n", 1)
        self.assertEqual(header, b"P6\n400 80\n")
        self.assertEqual(len(raster), 400 * 80 * 3)
        self.assertEqual(raster[:len(raster) // 2], raster[len(raster) // 2:])
        self.run_cli("inspect_vlt.py", path, 2, "--probe", "4096", "0", "0")

    def test_vlt_invalid_content(self):
        path = self.write_vlt()
        raw = path.read_bytes()
        for label, old, new in (
            ("version", b"version 1.0", b"version 2.0"),
            ("source", b'# source vlt file ""', b'# no source'),
            ("grid", b"SIZE 17", b"SIZE 33"),
            ("blank header line", b"17\r\n\r\n", b"17\r\n"),
            ("channel count", b"0 0 0", b"0 0"),
            ("tab", b"0 0 0", b"0\t0 0"),
            ("range", b"0 0 0", b"4096 0 0"),
            ("encoding", b"0 0 0", b"\xff 0 0"),
            ("missing row", b"4095 4095 4095\r\n", b""),
            ("extra row", b"4095 4095 4095\r\n", b"4095 4095 4095\r\n1 1 1\r\n"),
        ):
            with self.subTest(label=label):
                self.assertIn(old, raw)
                path.write_bytes(raw.replace(old, new, 1))
                self.assertEqual(self.run_cli("inspect_vlt.py", path, 1).stdout, "")

    @unittest.skipUnless(LUT_LIBRARY.is_file(), "Panasonic VariCam sample ZIP is not cached")
    def test_panasonic_vlt_library(self):
        with ZipFile(LUT_LIBRARY) as archive:
            names = [n for n in archive.namelist() if n.startswith("VLTs E-L/") and n.endswith(".vlt")]
            self.assertEqual(len(names), 35)
            for name in names:
                with self.subTest(sample=name):
                    original = self.folder / Path(name).name
                    original.write_bytes(archive.read(name))
                    report = json.loads(self.run_cli("inspect_vlt.py", original, 1).stdout)
                    self.assertFalse(report["s1_filename_ok"])
                    self.assertEqual(report["rgb_rows"], 4913)
                    short = self.folder / "SAMPLE.vlt"
                    original.rename(short)
                    report = json.loads(self.run_cli("inspect_vlt.py", short, 0).stdout)
                    self.assertTrue(report["s1_filename_ok"])
                    short.unlink()

    @unittest.skipUnless(LUT_LIBRARY.is_file(), "Panasonic VariCam sample ZIP is not cached")
    def test_official_cube_in_ffmpeg(self):
        with ZipFile(LUT_LIBRARY) as archive:
            raw = archive.read("VLTs E-L/Nicest 709 E-L.vlt")
        vlt, cube = self.folder / "NICE709.vlt", self.folder / "preview.cube"
        vlt.write_bytes(raw)
        self.run_cli("inspect_vlt.py", vlt, 0, "--cube", cube)
        # Corner references come directly from source rows in the Panasonic file.
        rows = raw.splitlines()[4:]
        corners = [(0, 0, 0), (16, 0, 0), (0, 16, 0), (0, 0, 16), (16, 16, 16)]
        probes = [tuple(v // 16 * 65535 for v in pt) for pt in corners]
        expected = []
        for r, g, b in corners:
            expected.append([round(int(v) * 65535 / 4095) for v in rows[r + 17*g + 289*b].split()])
        probes.append((12345, 32768, 50123))
        expected.append([4097, 28826, 55696])  # Reference interpolation on the original VLT lattice.
        run = subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pixel_format", "rgb48le",
                              "-video_size", "6x1", "-i", "pipe:0", "-vf", "lut3d=file=preview.cube:interp=trilinear",
                              "-frames:v", "1", "-pix_fmt", "rgb48le", "-f", "rawvideo", "pipe:1"],
                             input=b"".join(struct.pack("<3H", *rgb) for rgb in probes),
                             cwd=self.folder, capture_output=True, check=True, timeout=10)
        actual = list(struct.iter_unpack("<3H", run.stdout))
        self.assertEqual(len(actual), 6)
        for i, (result, reference) in enumerate(zip(actual, expected, strict=True)):
            self.assertLessEqual(max(abs(a - b) for a, b in zip(result, reference)), 1 if i < 5 else 8)


if __name__ == "__main__":
    unittest.main()
