"""Deterministic timebase injection through a replaceable tick-source port.

These tests inject hand-built tick counters into ``flash_trace.calibrate`` so that
freeze, drift, wrap and alternate-frequency behaviour is exercised with no device.
A stable fit only shows the host maths is self-consistent; a failed fit must fall
back to raw ticks and never fabricate a frequency.
"""
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import flash_trace as ft  # noqa: E402
import timebase  # noqa: E402

MASK = 0xFFFFFFFF
DOWN = (20, 1, ft.FULL, ft.FULL, 13)
UP = (33, 1, ft.FULL << 16, 0, 13)
MAIN = (70, 2, 65 | 768, 6000 | 4000 << 16, 12)


class FakeClock:
    """Deterministic host clock: ``now`` returns a fixed value, ``advance`` steps it."""

    def __init__(self, start=0.0):
        self.t = float(start)

    def now(self):
        return self.t

    def advance(self, seconds):
        self.t += float(seconds)

    def __call__(self):
        return self.t


def _trace(events, stop=500):
    fields = [0x54463153, 1, 24, 256, 4, 0, 0, len(events), 0, 2, 3, 0, stop]
    hdr = ft.HEADER_V1.pack(*fields)
    return hdr + b"".join(ft.RECORD.pack(i, *e) for i, e in enumerate(events, 1))


def _calibrate(source):
    clock = FakeClock()
    return ft.calibrate(timebase.sampler(source, clock), pause=clock.advance, now=clock.now)


def test_fixed_rate_calibrates_stable():
    cal = _calibrate(timebase.FixedRate(1000))
    assert cal["stable"] is True
    assert cal["hz_estimate"] == 1000
    assert cal["failures"] == []


def test_alternate_frequency_scales_estimate():
    low = _calibrate(timebase.FixedRate(1000))
    high = _calibrate(timebase.FixedRate(32768))
    assert high["stable"] is True and high["hz_estimate"] == 32768
    assert high["hz_estimate"] / low["hz_estimate"] == 32768 / 1000


def test_stable_fit_keeps_ms_unit():
    cal = _calibrate(timebase.FixedRate(1000))
    report = ft.analyze(_trace([DOWN, UP, MAIN]), calibration=cal)
    assert report["unit"] == "ms" and report["hz"] == 1000
    assert report["full_to_first_cdu"] == 50


def test_frozen_counter_reports_ticks_only():
    cal = _calibrate(timebase.Frozen(7))
    assert cal["stable"] is False and cal["hz_estimate"] is None
    assert "tick_not_advancing" in cal["failures"]
    report = ft.analyze(_trace([DOWN, UP, MAIN]), calibration=cal)
    assert report["unit"] == "ticks" and report["hz"] is None
    assert "timebase_unverified" in report["issues"]
    assert report["full_to_first_cdu"] == 50


def test_drifting_counter_is_unstable_and_falls_back_to_ticks():
    cal = _calibrate(timebase.Drift(1000, -0.15))
    assert cal["stable"] is False and cal["hz_estimate"] is None
    report = ft.analyze(_trace([DOWN, UP, MAIN]), calibration=cal)
    assert report["unit"] == "ticks" and report["hz"] is None
    assert "timebase_unverified" in report["issues"]


def test_wrapping_counter_stays_stable():
    cal = _calibrate(timebase.FixedRate(1000, start=(1 << 32) - 1000))
    assert cal["stable"] is True and cal["hz_estimate"] == 1000


def test_alias_rate_is_rejected():
    cal = _calibrate(timebase.FixedRate(5_000_000_000))
    assert cal["stable"] is False and cal["hz_estimate"] is None
    assert "tick_ambiguous_or_non_monotonic" in cal["failures"]
    report = ft.analyze(_trace([DOWN, UP, MAIN]), calibration=cal)
    assert report["unit"] == "ticks" and report["hz"] is None


def test_sampler_is_deterministic_and_pure():
    clock = FakeClock()
    source = timebase.FixedRate(1000)
    sample = timebase.sampler(source, clock)
    clock.advance(0.25)
    first = sample()
    second = sample()
    assert first == second == 250
    assert sample() == 250
