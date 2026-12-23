"""Counterexamples that a single wait/budget number is misleading.

The flash and burst models describe three different waits: physical flash
recycle, card-write backpressure and the body capture window. Each test pins a
concrete pair of numbers where reading one metric as "captures per second"
would be wrong. These are counterexamples about synthetic models only; they are
not evidence about real camera timing, shutter lag or burst limits.
"""

import argparse
import importlib.util
from fractions import Fraction
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[3]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


flash_sim = load("flash_sim")
capture_budget = load("capture_budget")


def flash(**kw):
    base = dict(mode="M", shutter="mechanical", seconds=Fraction(1, 200),
                gn=32.0, aperture=4.0, iso=100.0, power=Fraction(1, 4),
                distance=4.0, since=3.0, recycle=2.0, gn_at_320=None)
    base.update(kw)
    return flash_sim.simulate(**base)


def burst(**kw):
    base = dict(fps=Fraction(10), frame_mb=Fraction(50), raw_mb=None, jpeg_mb=None,
                buffer_mb=Fraction(200), buffer_frames=None,
                card_write_mbs=Fraction(100), shots=50, duration_s=None)
    base.update(kw)
    return capture_budget.burst(argparse.Namespace(**base), argparse.ArgumentParser())


class FlashIsNotTheBurstLimit(unittest.TestCase):
    def test_fast_card_burst_shots_exceed_flash_recycle_capacity(self):
        result = burst(card_write_mbs=Fraction(1000), fps=Fraction(10), shots=50)
        self.assertEqual(result["full_speed_shots"], 50)
        self.assertEqual(result["steady_fps"], Fraction(10))
        window_s = Fraction(result["shots"], 10)
        recycle_s = 2
        flash_max_shots = int(window_s // recycle_s) + 1
        self.assertLess(flash_max_shots, result["full_speed_shots"])

    def test_storage_backpressure_slows_burst_while_flash_stays_ready(self):
        result = burst(card_write_mbs=Fraction(20), fps=Fraction(10), shots=50)
        self.assertEqual(result["steady_fps"], Fraction(2, 5))
        self.assertLess(result["steady_fps"], Fraction(10))
        for since_s in (0.1, 0.2, 0.5):
            self.assertTrue(flash(since=since_s, recycle=0.05)["fires"], since_s)

    def test_capture_window_is_not_drain_completion(self):
        result = burst(card_write_mbs=Fraction(20), fps=Fraction(10), duration_s=Fraction(1))
        self.assertEqual(result["duration_s"], Fraction(1))
        self.assertEqual(result["shots"], 4)
        self.assertLess(result["shots"], int(Fraction(1) * 10 // 1))
        self.assertGreater(result["pending_buffer_mb"], 0)
        self.assertGreater(result["drain_time_s"], 0)
        self.assertLess(result["shots"] / 10, Fraction(1))

    def test_buffer_filled_marks_storage_limit_not_flash_limit(self):
        result = burst(card_write_mbs=Fraction(20), fps=Fraction(10),
                       shots=50, buffer_mb=Fraction(200))
        self.assertTrue(result["buffer_filled"])
        self.assertEqual(result["peak_buffer_mb"], result["buffer_capacity_mb"])
        self.assertTrue(flash(since=0.1, recycle=0.05)["fires"])


class FlashBudgetCounterexamples(unittest.TestCase):
    def test_reduced_gn_fires_without_exposure_number(self):
        absent = flash(seconds=Fraction(1, 320), gn_at_320=None)
        self.assertTrue(absent["reduced_gn_at_320"])
        self.assertTrue(absent["fires"])
        self.assertIsNone(absent["flash_exposure_ev"])
        self.assertIsNone(absent["effective_gn_m"])
        present = flash(seconds=Fraction(1, 320), gn_at_320=24.0)
        self.assertEqual(present["fires"], absent["fires"])
        self.assertIsNotNone(present["flash_exposure_ev"])

    def test_fires_does_not_imply_correct_exposure(self):
        over = flash(distance=2.0)
        exact = flash(distance=4.0)
        under = flash(distance=16.0)
        self.assertTrue(over["fires"] and exact["fires"] and under["fires"])
        self.assertGreater(over["flash_exposure_ev"], 0)
        self.assertEqual(exact["flash_exposure_ev"], 0)
        self.assertLess(under["flash_exposure_ev"], 0)
        self.assertEqual(under["nominal_distance_m"], 4.0)

    def test_recycle_boundary_is_sharp(self):
        ready = flash(since=2.0, recycle=2.0)
        blocked = flash(since=1.999, recycle=2.0)
        self.assertTrue(ready["fires"])
        self.assertEqual(ready["reasons"], [])
        self.assertFalse(blocked["fires"])
        self.assertIn("recycling", blocked["reasons"])


class ThreeWaitSourcesStayDistinct(unittest.TestCase):
    def test_storage_flash_and_body_waits_are_not_one_number(self):
        storage = burst(card_write_mbs=Fraction(20), fps=Fraction(10), shots=50)
        storage_fps = storage["steady_fps"]
        body_request_fps = Fraction(10)
        flash_ready_fps = Fraction(1, 2)
        self.assertEqual(storage_fps, Fraction(2, 5))
        self.assertEqual(len({body_request_fps, flash_ready_fps, storage_fps}), 3)
        self.assertEqual(min(body_request_fps, flash_ready_fps, storage_fps), storage_fps)


if __name__ == "__main__":
    unittest.main()
