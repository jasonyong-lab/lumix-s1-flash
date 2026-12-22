"""Property tests for the pure flash and burst decision models.

These tests exercise invariants rather than single examples: a ready input must
always fire, a blocked input must never fire, simulated flash numbers must be
all-or-nothing, and the burst queue must never invent frames, overflow the
buffer or run past the requested duration. They cover a synthetic model only;
they are not evidence about real camera timing.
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

MODES = ("P", "A", "S", "M")
SHUTTERS = ("mechanical", "efc", "electronic")
SECONDS = (Fraction(1, 500), Fraction(1, 320), Fraction(1, 250),
           Fraction(1, 200), Fraction(1, 60))
SINCE = (0, 1, 2, 5)
GN_AT_320 = (None, 24.0)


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


def numbers_present(result):
    values = (result["effective_gn_m"], result["nominal_distance_m"],
              result["flash_exposure_ev"])
    return (all(v is None for v in values) if values[0] is None
            else all(v is not None for v in values))


class FlashDecisionProperties(unittest.TestCase):
    def test_fires_is_exactly_absence_of_reasons(self):
        for mode in MODES:
            for shutter in SHUTTERS:
                for seconds in SECONDS:
                    for since in SINCE:
                        for gn_at_320 in GN_AT_320:
                            result = flash(mode=mode, shutter=shutter, seconds=seconds,
                                           since=since, gn_at_320=gn_at_320)
                            self.assertEqual(result["fires"], not result["reasons"],
                                             (mode, shutter, seconds, since, gn_at_320))

    def test_electronic_shutter_never_fires(self):
        for mode in MODES:
            for seconds in SECONDS:
                result = flash(mode=mode, shutter="electronic", seconds=seconds)
                self.assertFalse(result["fires"])
                self.assertIn("electronic_shutter", result["reasons"])

    def test_above_normal_sync_never_fires(self):
        for mode, limit in (("M", Fraction(1, 320)), ("S", Fraction(1, 320)),
                            ("A", Fraction(1, 250)), ("P", Fraction(1, 250))):
            result = flash(mode=mode, seconds=limit / 2)
            self.assertFalse(result["fires"])
            self.assertIn("above_normal_sync", result["reasons"])

    def test_recycling_never_fires(self):
        for since in SINCE:
            result = flash(since=since, recycle=2)
            self.assertEqual(result["fires"], since >= 2)
            if since < 2:
                self.assertIn("recycling", result["reasons"])

    def test_ready_inputs_always_fire(self):
        for mode in ("M", "S"):
            result = flash(mode=mode, seconds=Fraction(1, 200), since=3)
            self.assertTrue(result["fires"], mode)
            self.assertEqual(result["reasons"], [])
        for mode in ("P", "A"):
            result = flash(mode=mode, seconds=Fraction(1, 100), since=3)
            self.assertTrue(result["fires"], mode)

    def test_reduced_gn_requires_measured_value(self):
        absent = flash(mode="M", seconds=Fraction(1, 320), gn_at_320=None)
        self.assertTrue(absent["reduced_gn_at_320"])
        self.assertTrue(absent["fires"])
        self.assertIsNone(absent["effective_gn_m"])
        present = flash(mode="M", seconds=Fraction(1, 320), gn_at_320=24.0)
        self.assertTrue(present["reduced_gn_at_320"])
        self.assertAlmostEqual(present["effective_gn_m"], 24.0 * 0.5, places=6)
        self.assertNotEqual(present["effective_gn_m"], absent["effective_gn_m"])

    def test_reduced_only_at_exact_320_on_320_limit_modes(self):
        for mode in MODES:
            for shutter in ("mechanical", "efc", "electronic"):
                for seconds in SECONDS:
                    result = flash(mode=mode, shutter=shutter, seconds=seconds,
                                   gn_at_320=24.0)
                    expected = (mode in ("M", "S") and shutter != "electronic"
                                and seconds == Fraction(1, 320))
                    self.assertEqual(result["reduced_gn_at_320"], expected,
                                     (mode, shutter, seconds))

    def test_numbers_are_all_or_nothing(self):
        for mode in MODES:
            for shutter in SHUTTERS:
                for seconds in SECONDS:
                    for since in SINCE:
                        for gn_at_320 in GN_AT_320:
                            result = flash(mode=mode, shutter=shutter, seconds=seconds,
                                           since=since, gn_at_320=gn_at_320)
                            self.assertTrue(numbers_present(result), result)
                            if result["reasons"]:
                                self.assertIsNone(result["effective_gn_m"])

    def test_blocked_input_never_fabricates_numbers(self):
        for seconds in (Fraction(1, 500), Fraction(1, 320)):
            result = flash(mode="P", seconds=seconds, gn_at_320=24.0)
            self.assertFalse(result["fires"])
            self.assertIsNone(result["flash_exposure_ev"])

    def test_power_and_iso_are_monotonic(self):
        previous_gn = previous_ev = None
        for power in (Fraction(1, 64), Fraction(1, 16), Fraction(1, 4), Fraction(1)):
            result = flash(power=power)
            self.assertTrue(result["fires"])
            if previous_gn is not None:
                self.assertGreater(result["effective_gn_m"], previous_gn)
                self.assertGreater(result["flash_exposure_ev"], previous_ev)
            previous_gn, previous_ev = result["effective_gn_m"], result["flash_exposure_ev"]
        low, high = flash(iso=100), flash(iso=400)
        self.assertGreater(high["effective_gn_m"], low["effective_gn_m"])
        self.assertAlmostEqual(high["flash_exposure_ev"] - low["flash_exposure_ev"], 2, places=3)

    def test_aperture_and_distance_are_monotonic(self):
        reaches = [flash(aperture=value)["nominal_distance_m"] for value in (2.8, 4.0, 5.6, 8.0)]
        self.assertEqual(reaches, sorted(reaches, reverse=True))
        evs = [flash(distance=value)["flash_exposure_ev"] for value in (1.0, 2.0, 4.0, 8.0, 16.0)]
        self.assertEqual(evs, sorted(evs, reverse=True))

    def test_single_deterministic_decision(self):
        first = flash()
        second = flash()
        self.assertEqual(first, second)
        self.assertIsInstance(first["fires"], bool)
        self.assertEqual(set(first) - set(second), set())
        self.assertNotIn("frames", first)
        self.assertNotIn("queue", first)


class BurstQueueProperties(unittest.TestCase):
    def test_never_invents_or_overflows(self):
        for fps in (Fraction(5), Fraction(10), Fraction(20)):
            for write in (Fraction(10), Fraction(50), Fraction(100), Fraction(500)):
                for capacity in (Fraction(50), Fraction(200), Fraction(1000)):
                    for duration in (None, Fraction(1), Fraction(5), Fraction(30)):
                        args = burst(fps=fps, card_write_mbs=write, buffer_mb=capacity,
                                     duration_s=duration)
                        nominal = 50 if duration is None else int(duration * fps // 1)
                        self.assertLessEqual(args["shots"], nominal)
                        self.assertLessEqual(args["full_speed_shots"], args["shots"])
                        self.assertEqual(args["total_write_mb"], args["shots"] * args["frame_mb"])
                        self.assertLessEqual(args["peak_buffer_mb"], capacity)
                        self.assertEqual(args["buffer_filled"], args["peak_buffer_mb"] == capacity)
                        self.assertGreaterEqual(args["pending_buffer_mb"], 0)
                        self.assertGreaterEqual(args["drain_time_s"], 0)
                        self.assertEqual(args["steady_fps"], min(fps, write / args["frame_mb"]))
                        if duration is not None:
                            self.assertEqual(args["duration_s"], duration)
                            self.assertLessEqual(args["shots"] / fps, duration)

    def test_faster_card_never_reduces_shots(self):
        previous = None
        for write in (Fraction(10), Fraction(25), Fraction(50), Fraction(100),
                      Fraction(200), Fraction(1000)):
            result = burst(card_write_mbs=write)
            if previous is not None:
                self.assertGreaterEqual(result["full_speed_shots"], previous[0])
                self.assertGreaterEqual(result["shots"], previous[1])
            previous = (result["full_speed_shots"], result["shots"])

    def test_more_buffer_never_reduces_shots(self):
        previous = None
        for capacity in (Fraction(50), Fraction(100), Fraction(200), Fraction(400),
                         Fraction(1000)):
            result = burst(buffer_mb=capacity, card_write_mbs=Fraction(60))
            if previous is not None:
                self.assertGreaterEqual(result["shots"], previous)
            previous = result["shots"]

    def test_larger_frames_never_add_shots(self):
        previous = None
        for frame in (Fraction(10), Fraction(20), Fraction(50), Fraction(100)):
            result = burst(frame_mb=frame, buffer_mb=Fraction(200),
                           card_write_mbs=Fraction(100))
            if previous is not None:
                self.assertLessEqual(result["shots"], previous)
            previous = result["shots"]

    def test_exact_growth_boundary_is_deterministic(self):
        result = burst(frame_mb=Fraction(100), card_write_mbs=Fraction(100),
                       fps=Fraction(10), buffer_mb=Fraction(100))
        self.assertEqual(result["full_speed_shots"], 1)
        self.assertTrue(result["buffer_filled"])
        self.assertEqual(result["steady_fps"], 1)
        self.assertEqual(result, burst(frame_mb=Fraction(100), card_write_mbs=Fraction(100),
                                       fps=Fraction(10), buffer_mb=Fraction(100)))

    def test_duration_shorter_than_one_frame(self):
        result = burst(fps=Fraction(10), duration_s=Fraction(1, 20))
        self.assertEqual(result["shots"], 0)
        self.assertEqual(result["total_write_mb"], 0)
        self.assertEqual(result["pending_buffer_mb"], 0)


if __name__ == "__main__":
    unittest.main()
