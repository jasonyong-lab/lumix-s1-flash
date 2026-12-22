"""End-to-end tests for mode selection, manual flash, scopes, media and ARM smoke."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from qemu.s1_hle_runner import find_qemu


ROOT = Path(__file__).resolve().parent


class WorkflowTests(unittest.TestCase):
    def cli(self, script, *args, code=0):
        run = subprocess.run([sys.executable, ROOT / script, *args], text=True,
                             capture_output=True, timeout=20)
        self.assertEqual(run.returncode, code, (run.stdout, run.stderr))
        self.assertNotIn("Traceback", run.stderr)
        if code == 0:
            self.assertEqual(run.stderr, "")
        return run.stdout

    def test_modes(self):
        def query(*args, code=0):
            return json.loads(self.cli("shooting_modes.py", *args, code=code))["modes"]
        self.assertFalse(query("--mode", "mov-6k", code=1))
        self.assertFalse(query("--mode", "mov-6k", "--sfu2", "--firmware", "1.7", code=1))
        mode, = query("--mode", "mov-6k", "--sfu2", "--area", "FULL", "--fps", "24")
        self.assertEqual((mode["resolution"], mode["bits"], mode["mbps"]), ("5952×3968", "10", "200"))
        self.assertIn("15", mode["reason"])
        self.assertTrue(mode["sources"])
        mode, = query("--mode", "slow-fhd180", "--fps", "180")
        self.assertEqual(mode["fps"], [{"capture": "180", "output": "30"}])
        self.cli("shooting_modes.py", "--firmware", "1.4", "--system", "PAL", code=1)
        mode, = query("--mode", "mp4-4k-fast", "--firmware", "1.5", "--system", "PAL")
        self.assertEqual(mode["fps"], [{"capture": "50", "output": "50"}])
        self.assertFalse(query("--path", "assist", "--firmware", "2.0", "--sfu2", code=1))
        self.assertEqual(len(query("--path", "assist", "--firmware", "2.1", "--sfu2")), 3)
        mode, = query("--region", "EU", "--firmware", "1.2", "--sfu2", "--mode", "mov-4k8", "--fps", "50")
        self.assertIn("panasonic-europe-service.com", mode["sources"][0])
        self.assertEqual(query("--region", "EU", "--mode", "slow-eu-fhd150")[0]["fps"],
                         [{"capture": "150", "output": "25"}])
        self.assertFalse(query("--mode", "avchd-50p", "--system", "PAL", code=1))

    def test_flash(self):
        def flash(*args):
            return json.loads(self.cli("flash_sim.py", *args))
        ready = flash("--since", "2", "--recycle", "2")
        self.assertEqual((ready["fires"], ready["effective_gn_m"], ready["nominal_distance_m"],
                          ready["flash_exposure_ev"]), (True, 16, 4, 0))
        self.assertEqual(flash("--iso", "400")["flash_exposure_ev"], 2)
        self.assertEqual(flash("--distance", "8")["flash_exposure_ev"], -2)
        for args, reason in [
            (["--shutter", "electronic"], "electronic_shutter"),
            (["--seconds", "1/500"], "above_normal_sync"),
            (["--mode", "P", "--seconds", "1/320"], "above_normal_sync"),
            (["--since", "1.99", "--recycle", "2"], "recycling"),
        ]:
            with self.subTest(args=args):
                result = flash(*args)
                self.assertFalse(result["fires"])
                self.assertIn(reason, result["reasons"])
                self.assertIsNone(result["nominal_distance_m"])
        reduced = flash("--mode", "S", "--shutter", "efc", "--seconds", "1/320")
        self.assertTrue(reduced["fires"] and reduced["reduced_gn_at_320"])
        self.assertIsNone(reduced["effective_gn_m"])
        self.assertEqual(flash("--seconds", "1/320", "--gn-at-320", "24")["nominal_distance_m"], 3)
        self.cli("flash_sim.py", "--seconds", "1/0", code=2)

    def test_wedge(self):
        with TemporaryDirectory() as td:
            path = Path(td) / "steps.png"
            result = json.loads(self.cli("image_analysis.py", "demo", path))
            self.assertEqual((result["usable_centres_ev"], result["span_ev"], result["first_clipped_ev"]),
                             ([-9, -1], 8, 0))
            self.assertEqual(result["patches"][3]["snr"], 2)
            result = json.loads(self.cli("image_analysis.py", "wedge", path, "--patches", "14",
                                         "--first-ev", "-12", "--step-ev", "1", "--black", "64",
                                         "--white", "4095", "--snr", "4"))
            self.assertEqual((result["usable_centres_ev"], result["span_ev"]), ([-8, -1], 7))

    def test_scopes(self):
        with TemporaryDirectory() as td:
            path, out = Path(td) / "rgb.png", Path(td) / "scopes.png"
            image = Image.new("RGB", (4, 2))
            image.putdata([(0, 0, 0), (255, 255, 255), (255, 0, 0), (0, 255, 0)] * 2)
            image.save(path)
            digest = hashlib.sha256(path.read_bytes()).digest()
            data = json.loads(self.cli("image_analysis.py", "scopes", path, "--out", out))
            self.assertEqual((data["rgb_255"], data["rgb_zero"], data["luma_le_12"],
                              data["luma_ge_242"]), ([4, 4, 2], [4, 4, 6], 2, 2))
            roi = json.loads(self.cli("image_analysis.py", "scopes", path, "--out", out,
                                      "--roi", "0", "0", "1", "1"))
            self.assertEqual(roi["rgb_zero"], [1, 1, 1])
            with Image.open(out) as sheet:
                self.assertEqual(sheet.size, (824, 560))
            self.cli("image_analysis.py", "scopes", path, "--out", path, code=1)
            self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), digest)

    def test_media(self):
        with TemporaryDirectory() as td:
            path = Path(td) / "reference.mov"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25",
                            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "1",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-x264-params",
                            "colorprim=bt709:transfer=bt709:colormatrix=bt709", "-c:a", "pcm_s16le",
                            "-timecode", "01:00:00:00", path], check=True, timeout=15)
            actual = json.loads(self.cli("inspect_media.py", path, "--expect-size", "320x180",
                                         "--expect-fps", "25", "--expect-transfer", "bt709",
                                         "--expect-audio", "pcm_s16le", "--expect-timecode", "01:00:00:00"))
            self.assertEqual(actual["mismatches"], [])
            self.assertEqual(actual["audio"][0]["sample_rate"], "48000")
            mismatch = json.loads(self.cli("inspect_media.py", path, "--expect-fps", "24000/1001",
                                           "--expect-codec", "hevc", code=1))
            self.assertEqual({i["field"] for i in mismatch["mismatches"]}, {"codec", "avg_frame_rate"})

    def test_qemu_serial_and_timeout(self):
        try:
            find_qemu()
        except FileNotFoundError:
            self.skipTest("local QEMU absent")
        self.assertEqual(self.cli("qemu/smoke.py"), "S1LAB_ARM_VIRT_OK\n")
        self.assertEqual(self.cli("qemu/smoke.py", "--timeout", "0.000001", code=124), "")


if __name__ == "__main__":
    unittest.main()
