"""Exercise DC-S1 mode selection against FFmpeg-generated video clips."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from shooting_modes import query_modes


ROOT = Path(__file__).resolve().parent
MOV_6K = ("--s1-mode", "mov-6k", "--sfu2")


class ModeMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.directory = Path(directory.name)

    def clip(self, name, size, fps, *, pix_fmt="yuv420p", encoder="libx264", transfer=None):
        path = self.directory / name
        if path.exists():
            return path
        command = ["ffmpeg", "-v", "error", "-filter_threads", "1", "-f", "lavfi",
                   "-i", f"color=black:size={size}:rate={fps},format={pix_fmt}",
                   "-frames:v", "3", "-c:v", encoder, "-preset", "ultrafast", "-threads", "2"]
        if encoder == "libx265":
            params = "pools=none:frame-threads=1:log-level=error"
            if transfer:
                params += f":transfer={transfer}"
            command += ["-x265-params", params]
        run = subprocess.run([*command, path], text=True, capture_output=True, timeout=45)
        self.assertEqual(run.returncode, 0, run.stderr)
        return path

    def mov_6k(self, name="exact.mov", *, size="5952x3968", fps="24", transfer="bt709"):
        return self.clip(name, size, fps, pix_fmt="yuv420p10le", encoder="libx265", transfer=transfer)

    def cli(self, script, *args, code=0):
        run = subprocess.run([sys.executable, "-B", ROOT / script, *args], text=True,
                             capture_output=True, timeout=15)
        self.assertEqual(run.returncode, code, (run.stdout, run.stderr))
        self.assertNotIn("Traceback", run.stderr)
        if code == 0:
            self.assertEqual(run.stderr, "")
        return run

    def inspect(self, path, *args, code=0):
        return json.loads(self.cli("inspect_media.py", path, *args, code=code).stdout)

    def test_query_modes_api_and_cli(self):
        selectors = dict(firmware="1.2", sfu2=True, region="EU", mode="mov-4k8", fps="50", area="APS-C")
        run = self.cli("shooting_modes.py", "--firmware", "1.2", "--sfu2", "--region", "EU",
                       "--mode", "mov-4k8", "--fps", "50", "--area", "APS-C")
        result = query_modes(**selectors)
        self.assertEqual(json.loads(run.stdout), result)
        self.assertEqual(result["modes"][0]["fps"], [{"capture": "50", "output": "50"}])
        self.assertEqual(query_modes(mode="mov-6k")["modes"], [])
        with self.assertRaisesRegex(ValueError, "needs firmware 1.5"):
            query_modes(firmware="1.4", system="PAL")
        with self.assertRaisesRegex(ValueError, "invalid region"):
            query_modes(region="unknown")

    def test_mov_6k_exact(self):
        result = self.inspect(self.mov_6k(), *MOV_6K, "--expect-transfer", "bt709")
        self.assertEqual(result["mismatches"], [])
        self.assertEqual(result["expected_mode"], {
            "id": "mov-6k", "path": "card", "capture_fps": "24", "output_fps": "24",
            "area": "FULL", "sampling": "4:2:0", "bits": "10", "mbps": "200",
        })
        video = result["video"][0]
        self.assertEqual((video["codec_name"], video["pix_fmt"], video["avg_frame_rate"]),
                         ("hevc", "yuv420p10le", "24/1"))

    def test_mov_6k_wrong_size(self):
        path = self.mov_6k("wrong-size.mov", size="320x180")
        result = self.inspect(path, *MOV_6K, code=1)
        self.assertEqual(result["mismatches"], [
            {"field": "size", "expected": "5952x3968", "actual": "320x180"},
        ])
        self.assertEqual(self.inspect(path, *MOV_6K, "--expect-size", "320x180")["mismatches"], [])

    def test_mov_6k_missing_or_wrong_transfer(self):
        for transfer in (None, "smpte2084"):
            with self.subTest(transfer=transfer):
                path = self.mov_6k(f"transfer-{transfer}.mov", transfer=transfer)
                result = self.inspect(path, *MOV_6K, "--expect-transfer", "bt709", code=1)
                self.assertEqual(result["video"][0]["color_transfer"], transfer)
                self.assertEqual(result["mismatches"], [
                    {"field": "transfer", "expected": "bt709", "actual": transfer},
                ])
                self.assertEqual(self.inspect(path, *MOV_6K)["mismatches"], [])

    def test_mov_6k_ntsc_differs_from_exact(self):
        ntsc = self.mov_6k("ntsc.mov", fps="24000/1001")
        for path, tb, expected, actual in ((ntsc, "exact", "24", "24000/1001"),
                                           (self.mov_6k(), "ntsc", "24000/1001", "24/1")):
            with self.subTest(tb=tb):
                result = self.inspect(path, *MOV_6K, "--s1-tb", tb, code=1)
                issue, = result["mismatches"]
                self.assertEqual((issue["field"], issue["expected"], issue["actual"]),
                                 ("avg_frame_rate", expected, actual))
                self.assertIn("23.98", issue["hint"])
        result = self.inspect(ntsc, *MOV_6K, "--s1-tb", "ntsc")
        self.assertEqual(result["mismatches"], [])
        self.assertEqual(result["video"][0]["avg_frame_rate"], "24000/1001")
        self.assertEqual(self.inspect(ntsc, *MOV_6K, "--expect-fps", "24000/1001")["mismatches"], [])

    def test_slow_fhd180_checks_playback_rate(self):
        args = ("--s1-mode", "slow-fhd180", "--s1-fps", "180", "--s1-area", "FULL缩窄")
        for rate, tb in (("30", "exact"), ("30000/1001", "ntsc")):
            with self.subTest(tb=tb):
                path = self.clip(f"fhd-{tb}.mp4", "1920x1080", rate)
                result = self.inspect(path, *args, "--s1-tb", tb)
                self.assertEqual(result["mismatches"], [])
                mode = result["expected_mode"]
                self.assertEqual((mode["capture_fps"], mode["output_fps"], mode["area"]),
                                 ("180", "30", "FULL缩窄"))
                self.assertIn("Silent high-speed", mode["note"])
                self.assertEqual(result["audio"], [])
        capture = self.clip("fhd-capture.mp4", "1920x1080", "180")
        self.assertEqual(self.inspect(capture, *args, code=1)["mismatches"], [
            {"field": "avg_frame_rate", "expected": "30", "actual": "180/1"},
        ])

    def test_slow_4k48_requires_fractional_playback_in_both_timebases(self):
        args = ("--s1-mode", "slow-4k48", "--s1-fps", "48")
        path = self.clip("4k-ntsc.mp4", "3840x2160", "24000/1001")
        exact = self.clip("4k-24.mp4", "3840x2160", "24")
        for tb in ("exact", "ntsc"):
            with self.subTest(tb=tb):
                result = self.inspect(path, *args, "--s1-tb", tb)
                self.assertEqual(result["mismatches"], [])
                mode = result["expected_mode"]
                self.assertEqual((mode["capture_fps"], mode["output_fps"]), ("48", "23.98"))
                self.assertIn("Silent high-speed", mode["note"])
                issue, = self.inspect(exact, *args, "--s1-tb", tb, code=1)["mismatches"]
                self.assertEqual((issue["expected"], issue["actual"]), ("24000/1001", "24/1"))

    def test_mp4_4k_sampling_and_bit_depth_are_independent(self):
        args = ("--s1-mode", "mp4-4k", "--s1-fps", "30")
        wrong_sampling = self.clip("4k-422.mp4", "3840x2160", "30", pix_fmt="yuv422p")
        wrong_depth = self.clip("4k-10-bit.mp4", "3840x2160", "30", pix_fmt="yuv420p10le")
        self.assertEqual(self.inspect(wrong_sampling, *args, code=1)["mismatches"], [
            {"field": "pix_fmt", "expected": "4:2:0", "actual": "yuv422p"},
        ])
        self.assertEqual(self.inspect(wrong_depth, *args, code=1)["mismatches"], [
            {"field": "bits_per_raw_sample", "expected": "8", "actual": "10"},
        ])
        result = self.inspect(wrong_depth, *MOV_6K, "--expect-codec", "h264",
                              "--expect-size", "3840x2160", "--expect-fps", "30")
        self.assertEqual(result["mismatches"], [])

    def test_mov_fhd422_accepts_422_10_bit(self):
        path = self.clip("fhd-422.mov", "1920x1080", "30", pix_fmt="yuv422p10le")
        result = self.inspect(path, "--s1-mode", "mov-fhd422", "--sfu2", "--s1-fps", "30")
        self.assertEqual(result["mismatches"], [])
        self.assertEqual(result["video"][0]["bits_per_raw_sample"], "10")

    def test_pal_rates_remain_integer_with_ntsc_timebase_option(self):
        for mode, rate in (("mp4-4k", "25"), ("mp4-4k-fast", "50")):
            with self.subTest(rate=rate):
                path = self.clip(f"4k-{rate}.mp4", "3840x2160", rate)
                result = self.inspect(path, "--s1-mode", mode, "--firmware", "1.5", "--system", "PAL",
                                      "--s1-tb", "ntsc")
                self.assertEqual(result["mismatches"], [])
                self.assertEqual(result["expected_mode"]["output_fps"], rate)

    def test_invalid_mode_conditions_fail_before_probing(self):
        for args, message in (
            (("--s1-fps", "24"), "require --s1-mode"),
            (("--s1-area", "FULL"), "require --s1-mode"),
            (("--s1-tb", "exact"), "require --s1-mode"),
            (("--s1-mode", "mp4-4k"), "multiple capture rates (30, 24)"),
            (("--s1-mode", "mp4-4k", "--s1-fps", "60"), "no documented mode"),
            (("--s1-mode", "mov-6k"), "SFU2"),
            ((*MOV_6K, "--firmware", "1.7"), "no documented mode"),
            (("--s1-mode", "mp4-4k", "--system", "PAL", "--firmware", "1.4"), "needs firmware 1.5"),
            (("--s1-mode", "hdmi-4k422", "--sfu2"), "external path 'hdmi'"),
            (("--s1-mode", "ninja-4k", "--sfu2"), "external path 'ninja'"),
            (("--s1-mode", "assist-4k", "--sfu2"), "external path 'assist'"),
        ):
            with self.subTest(args=args):
                run = self.cli("inspect_media.py", self.directory / "absent.mov", *args, code=2)
                self.assertEqual(run.stdout, "")
                self.assertIn(message, run.stderr)

    def test_external_opt_in_checks_only_mode_size_and_fps(self):
        path = self.clip("recorder.mov", "3840x2160", "60000/1001")
        args = ("--s1-mode", "hdmi-4k422", "--sfu2", "--allow-external-mode")
        result = self.inspect(path, *args, "--s1-tb", "ntsc")
        self.assertEqual(result["mismatches"], [])
        mode = result["expected_mode"]
        self.assertEqual((mode["path"], mode["sampling"], mode["bits"]), ("hdmi", "4:2:2", "10"))
        issue, = self.inspect(path, *args, code=1)["mismatches"]
        self.assertEqual((issue["field"], issue["expected"], issue["actual"]),
                         ("avg_frame_rate", "60", "60000/1001"))

    def test_legacy_json_without_mode(self):
        result = self.inspect(self.mov_6k(), "--expect-codec", "hevc", "--expect-fps", "24")
        self.assertEqual(set(result), {"file", "format", "duration_s", "video", "audio", "timecodes", "mismatches"})
        self.assertEqual(result["mismatches"], [])


if __name__ == "__main__":
    unittest.main()
