"""Offline scoring of CDU gaps against the S5 59.94 Hz VD hypothesis.

The 16.683 ms grid is not a measurement of the DC-S1. These tests only prove the
host classifier separates exact multiples, in-tolerance snapping and unaligned
gaps without inventing frame timing.
"""
import json

import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import flash_trace as ft  # noqa: E402
import gap_grid as gg  # noqa: E402

DOWN = (20, 1, ft.FULL, ft.FULL, 13)
UP = (33, 1, ft.FULL << 16, 0, 13)
MAIN1 = (70, 2, 65 | 768, 6000 | 4000 << 16, 5)
MAIN2 = (16753, 2, 65 | 768, 6000 | 4000 << 16, 5)
MAIN3 = (33436, 2, 65 | 768, 6000 | 4000 << 16, 5)


def trace(events, stop=50000):
    fields = [0x54463153, 1, 24, 256, 4, 0, 0, len(events), 0, 2, 3, 0, stop]
    return ft.HEADER_V1.pack(*fields) + b"".join(
        ft.RECORD.pack(i, *event) for i, event in enumerate(events, 1))


def test_exact_multiples_are_on_grid():
    gaps = [gg.VD_MS * n for n in (1, 2, 3)]
    result = gg.score(gaps)
    assert result["classification"] == "on_grid"
    assert result["all_aligned"] is True
    assert result["nearest_multiples"] == [1, 2, 3]
    assert result["max_abs_residual_ms"] < 1e-9


def test_in_tolerance_values_are_near_grid():
    result = gg.score([16.5, 34.0, 49.9])
    assert result["classification"] == "near_grid"
    assert result["all_aligned"] is True
    assert result["per_gap"][0]["status"] == "near_grid"
    assert all(entry["aligned"] for entry in result["per_gap"])


def test_unaligned_values_are_off_grid():
    result = gg.score([20.0, 30.0])
    assert result["classification"] == "off_grid"
    assert result["all_aligned"] is False
    assert result["max_abs_residual_ms"] > 3.0


def test_mixed_and_empty_inputs_are_distinct():
    mixed = gg.score([gg.VD_MS, 30.0])
    assert mixed["classification"] == "mixed"
    assert mixed["all_aligned"] is False
    empty = gg.score([])
    assert empty["classification"] == "no_gaps"
    assert empty["all_aligned"] is None
    assert empty["per_gap"] == []


def test_single_gap_is_insufficient_for_a_cadence_claim():
    result = gg.score([gg.VD_MS])
    assert result["n"] == 1
    assert result["classification"] == "insufficient_gaps"
    assert result["per_gap"][0]["status"] == "on_grid"


def test_tolerance_must_be_less_than_half_vd():
    with pytest.raises(ValueError, match="half vd"):
        gg.score([gg.VD_MS], tolerance_ms=gg.VD_MS / 2)


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf")])
def test_invalid_gap_is_rejected(bad):
    with pytest.raises(ValueError):
        gg.score([bad])


def test_analyze_exposes_grid_only_for_ms_trace():
    report = ft.analyze(trace([DOWN, UP, MAIN1, MAIN2, MAIN3]), hz=1_000_000)
    assert report["unit"] == "ms"
    assert report["cdu_gaps"] == pytest.approx([16.683, 16.683])
    assert report["cdu_gap_grid"]["classification"] == "on_grid"
    assert report["cdu_gap_grid"]["hypothesis"] == "s5_59.94hz_vd"
    ticks = ft.analyze(trace([DOWN, UP, MAIN1, MAIN2, MAIN3]))
    assert ticks["unit"] == "ticks"
    assert ticks["cdu_gap_grid"] is None

def test_cli_emits_grid_hypothesis(tmp_path, capsys):
    path = tmp_path / "grid.s1ft"
    path.write_bytes(trace([DOWN, UP, MAIN1, MAIN2, MAIN3]))
    assert ft.main([str(path), "--hz", "1000000"]) == 0
    report = json.loads(capsys.readouterr().out)["runs"][0]
    assert report["cdu_gap_grid"]["classification"] == "on_grid"
    assert report["cdu_gap_grid"]["scope"] == "hypothesis_only_not_s1_measurement"
