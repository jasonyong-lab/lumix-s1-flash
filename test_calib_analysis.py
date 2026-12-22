"""Exercise the calibration CLI with independent fixtures and generated controls."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image


SCRIPT = Path(__file__).with_name("calib_analysis.py").resolve()


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="test-calib-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def cli(self, *args, code=0, status="OFFLINE_VERIFIED"):
        process = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *map(str, args)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(process.returncode, code, process.stdout + process.stderr)
        self.assertEqual(process.stderr, "")
        result = json.loads(process.stdout)
        self.assertEqual(result["status"], status)
        return result

    def write_sequence(self, indices, times, *, count=4, interval=2.0, exposure=0.5):
        path = self.root / "sequence.json"
        data = dict(count=count, interval_s=interval, exposure_s=exposure,
                    frames=[dict(index=i, timestamp_s=t) for i, t in zip(indices, times)])
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_rolling_manual_wide_dark_line_has_exact_slope_and_readout(self):
        path = self.root / "dark.png"
        pixels = np.full((41, 144), 255, dtype=np.uint8)
        for row in range(pixels.shape[0]):
            start = 20 + 2 * row
            pixels[row, start:start + 13] = 0
        Image.fromarray(pixels).save(path)
        measured = self.cli("rolling-shutter", "analyze", path, "--speed", 40, "--fps", 25)
        self.assertAlmostEqual(measured["slope_px_per_row"], 2.0, places=10)
        self.assertAlmostEqual(measured["estimated_readout_ms"], 80.0, places=10)
        self.assertAlmostEqual(measured["row_time_us"], 2000.0, places=10)
        self.assertEqual(measured["r_squared"], 1.0)
        self.assertAlmostEqual(measured["frames"][0]["center_x_px"], 66.0, places=10)
        self.assertEqual(measured["frames"][0]["rows_used"], 41)

    def test_rolling_demo_round_trips_png_and_mov_with_global_control(self):
        demo = self.cli("rolling-shutter", "--mode", "demo", "--out", self.root, "--fps", "30000/1001",
                        "--speed", -9, "--readout-ms", 23.5, "--count", 5, status="SIMULATED")
        self.assertEqual(set(demo["groups"]), {"rolling", "global"})
        for name, expected in (("rolling", 23.5), ("global", 0.0)):
            outputs = demo["groups"][name]
            self.assertEqual(len(list(Path(outputs["png_dir"]).glob("*.png"))), 5)
            self.assertTrue(Path(outputs["video"]).is_file())
            for media, flags in ((outputs["png_dir"], ("--fps", "30000/1001")), (outputs["video"], ())):
                with self.subTest(group=name, media=media):
                    measured = self.cli("rolling-shutter", "analyze", media, *flags)
                    self.assertEqual(len(measured["frames"]), 5)
                    self.assertAlmostEqual(measured["fps"], 30000 / 1001, delta=1e-5)
                    self.assertAlmostEqual(measured["speed_px_per_frame"], -9, delta=0.002)
                    self.assertAlmostEqual(measured["estimated_readout_ms"], expected, delta=0.004)
                    self.assertAlmostEqual(measured["slope_px_per_row"], outputs["slope_px_per_row"], delta=1e-5)
                    self.assertAlmostEqual(measured["row_time_us"], 1000 * expected / 127, delta=0.04)
                    self.assertGreater(measured["r_squared"], 0.99999)
                    if name == "global":
                        self.assertEqual(measured["slope_px_per_row"], 0.0)
                        self.assertEqual(measured["estimated_readout_ms"], 0.0)
                        self.assertEqual(measured["r_squared"], 1.0)

    def test_rolling_blank_input_is_a_data_error(self):
        path = self.root / "blank.png"
        Image.new("L", (32, 16)).save(path)
        report = self.cli("rolling-shutter", "analyze", path, "--speed", 5, "--fps", 30, code=1)
        self.assertIn("high-contrast line", report["error"])

    def test_rolling_demo_does_not_publish_one_group_if_the_other_is_blocked(self):
        blocked = self.root / "global"
        blocked.mkdir()
        report = self.cli("rolling-shutter", "demo", "--out", self.root, "--format", "png",
                          code=1, status="SIMULATED")
        self.assertIn("output already exists", report["error"])
        self.assertEqual(list(self.root.iterdir()), [blocked])
        blocked.rmdir()
        self.cli("rolling-shutter", "demo", "--out", self.root, "--format", "png", status="SIMULATED")
        self.assertEqual({path.name for path in self.root.iterdir()}, {"rolling", "global"})

    def test_focus_demo_recovers_the_known_peak_with_both_metrics(self):
        demo = self.cli("focus-sweep", "demo", "--out", self.root, "--count", 7, status="SIMULATED")
        self.assertEqual([row["sigma"] for row in demo["frames"]], [4.5, 3, 1.5, 0, 1.5, 3, 4.5])
        self.assertEqual(demo["best_frame"], 3)
        scores = self.cli("focus-sweep", "--mode=analyze", self.root)
        self.assertEqual(scores["roi"], [64, 32, 128, 64])
        self.assertEqual(scores["best_frame"], 3)
        self.assertEqual([row["index"] for row in scores["frames"]], list(range(7)))
        for metric in ("tenengrad", "laplacian_variance"):
            values = [row[metric] for row in scores["frames"]]
            self.assertEqual(values.index(max(values)), 3)
            self.assertTrue(values[0] < values[1] < values[2] < values[3])

    def test_focus_holds_the_same_explicit_roi_and_uses_natural_file_order(self):
        blank = Image.new("L", (32, 24))
        edge = blank.copy()
        edge.paste(255, (20, 0, 32, 24))
        blank.save(self.root / "frame_2.png")
        edge.save(self.root / "frame_10.png")
        scores = self.cli("focus-sweep", "analyze", self.root, "--roi", 16, 2, 10, 8)
        self.assertEqual(scores["roi"], [16, 2, 10, 8])
        self.assertEqual(scores["best_frame"], 1)
        self.assertEqual(scores["frames"][0]["tenengrad"], 0.0)
        self.assertGreater(scores["frames"][1]["tenengrad"], 0.0)
        report = self.cli("focus-sweep", "analyze", self.root, "--roi", 26, 2, 10, 8, code=1)
        self.assertIn("ROI", report["error"])

    def test_desqueeze_converges_for_both_factors_and_outputs_a_comparison(self):
        for factor, size in ((1.5, (416, 312)), (2, (3328, 2496))):
            with self.subTest(factor=factor, size=size):
                chart = self.root / f"chart-{factor}.png"
                comparison = self.root / f"comparison-{factor}.png"
                demo = self.cli("desqueeze", "demo", "--out", chart, "--factor", factor,
                                "--size", f"{size[0]}x{size[1]}", status="SIMULATED")
                self.assertEqual(demo["size"], list(size))
                verify = self.cli("desqueeze", "verify", chart, "--factor", factor, "--out", comparison)
                self.assertAlmostEqual(verify["before"]["aspect_ratio"], 1 / factor, delta=0.01)
                self.assertAlmostEqual(verify["after"]["aspect_ratio"], 1.0, delta=0.01)
                self.assertLess(verify["after"]["relative_error"], verify["before"]["relative_error"])
                self.assertEqual(verify["mismatches"], [])
                self.assertEqual(verify["comparison"], str(comparison))
                with Image.open(comparison) as panel:
                    self.assertEqual(panel.size, (size[0] + round(factor * size[0]), size[1]))

    def test_desqueeze_reports_wrong_factor_and_rejects_invalid_factors(self):
        chart = self.root / "chart.png"
        self.cli("desqueeze", "demo", "--out", chart, "--factor", 2, status="SIMULATED")
        mismatch = self.cli("desqueeze", "verify", chart, "--factor", 1.5, code=1)
        self.assertAlmostEqual(mismatch["after"]["aspect_ratio"], 0.75, delta=0.01)
        self.assertAlmostEqual(mismatch["after"]["relative_error"], 0.25, delta=0.01)
        self.assertEqual([issue["field"] for issue in mismatch["mismatches"]], ["aspect_ratio"])
        for factor in ("0", "-1", "nan", "inf"):
            with self.subTest(factor=factor):
                report = self.cli("desqueeze", "verify", chart, "--factor", factor, code=2)
                self.assertIn("factor", report["error"])

    def test_sequence_demo_is_valid_and_uses_exposure_start_span(self):
        path = self.root / "demo.json"
        result = self.cli("sequence", "demo", "--out", path, "--count", 7, "--interval-s", 0.1,
                          "--exposure-s", 0.04, "--start-s", 1000, status="SIMULATED")
        self.assertEqual(result["actual_count"], 7)
        self.assertEqual(result["mismatches"], [])
        checked = self.cli("sequence", "check", path)
        self.assertTrue(checked["monotonic"])
        self.assertTrue(checked["span_matches"])
        self.assertAlmostEqual(checked["first_timestamp_s"], 1000)
        self.assertAlmostEqual(checked["last_timestamp_s"], 1000.6)
        self.assertAlmostEqual(checked["span_s"], 0.6)
        self.assertEqual(checked["missing_indices"], [])
        self.assertEqual(checked["exposure_conflicts"], [])

    def test_sequence_detects_missing_indices_even_with_correct_endpoints(self):
        path = self.write_sequence([0, 2, 3], [10, 14, 16])
        checked = self.cli("sequence", "check", path, code=1)
        self.assertTrue(checked["span_matches"])
        self.assertEqual(checked["missing_indices"], [1])
        self.assertEqual(checked["timestamp_gap_mismatches"], [])
        self.assertEqual({item["field"] for item in checked["mismatches"]}, {"frame_count", "missing_indices"})

        path = self.write_sequence([1, 2], [12, 14])
        checked = self.cli("sequence", "check", path, code=1)
        self.assertEqual(checked["missing_indices"], [0, 3])
        self.assertFalse(checked["span_matches"])
        self.assertEqual(checked["expected_span_s"], 6)
        self.assertEqual(checked["span_s"], 2)

    def test_sequence_detects_wrong_span_and_both_exposure_conflict_boundaries(self):
        path = self.write_sequence([0, 1, 2, 3], [10, 12, 14, 15.5], exposure=2.0)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["frames"][1]["exposure_s"] = 2.5
        data["frames"][2]["exposure_s"] = 1.99
        path.write_text(json.dumps(data), encoding="utf-8")
        checked = self.cli("sequence", "check", path, code=1)
        self.assertTrue(checked["monotonic"])
        self.assertFalse(checked["span_matches"])
        self.assertEqual(checked["span_s"], 5.5)
        self.assertTrue(checked["default_exposure_conflict"])
        self.assertEqual([(row["index"], row["exposure_s"]) for row in checked["exposure_conflicts"]],
                         [(0, 2.0), (1, 2.5), (3, 2.0)])
        self.assertEqual(checked["timestamp_gap_mismatches"], [
            dict(first_index=2, last_index=3, expected_s=2, actual_s=1.5),
        ])
        self.assertIn("span_s", {item["field"] for item in checked["mismatches"]})

    def test_sequence_detects_unsorted_and_duplicate_frames(self):
        path = self.write_sequence([0, 2, 1, 2, 3], [0, 4, 2, 4, 6])
        checked = self.cli("sequence", "check", path, code=1)
        self.assertFalse(checked["index_monotonic"])
        self.assertFalse(checked["timestamp_monotonic"])
        self.assertEqual(checked["duplicate_indices"], [2])
        self.assertEqual(checked["duplicate_timestamps_s"], [4.0])
        self.assertTrue(checked["span_matches"])

    def test_cli_outputs_json_for_file_and_argument_errors(self):
        absent = self.root / "absent.json"
        self.assertIn("error", self.cli("sequence", "check", absent, code=1))
        absent.write_text("not JSON", encoding="utf-8")
        self.assertIn("error", self.cli("sequence", "check", absent, code=1))
        self.assertIn("error", self.cli("sequence", "check", absent, "--tolerance-s", -1, code=2))
        self.assertIn("error", self.cli("rolling-shutter", "--mode", "invalid", code=2))


if __name__ == "__main__":
    unittest.main()
