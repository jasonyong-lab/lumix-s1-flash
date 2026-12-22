import json
from pathlib import Path
import subprocess
import sys

import numpy as np
from PIL import Image
import pytest

from tools.lut_codec.lut_compiler import compile_binlut, deserialize_binlut, generate_lut
from tools.lut_codec.pixel_verifier import verify_pixels


@pytest.fixture
def chart():
    pixels = np.full((32, 64, 3), 100, dtype=np.uint8)
    pixels[:, :24] = (210, 36, 52)
    pixels[:, 40:] = (38, 54, 220)
    return pixels


@pytest.fixture
def rois(tmp_path):
    path = tmp_path / "rois.json"
    path.write_text(json.dumps({"red": [4, 4, 16, 24], "blue": [44, 4, 16, 24]}), encoding="utf-8")
    return path


def test_identity_uses_strict_per_roi_mean_threshold(tmp_path, chart, rois):
    base = tmp_path / "baseline.png"
    processed = tmp_path / "processed.png"
    Image.fromarray(chart).save(base)
    adjusted = chart + 1
    adjusted[:, 40:, 1] += 1
    Image.fromarray(adjusted).save(processed)
    receipt = verify_pixels(base, processed, mode="identity", roi_json=rois)
    assert receipt["status"] == "FAIL"
    assert receipt["totals"] == dict(ran=2, passed=1, failed=1, errors=0, skipped=0,
                                     expected_failures=0, unexpected_successes=0)
    red, blue = receipt["suites"][0]["checks"]
    assert red["abs_rgb_mean_delta"] == [1.0, 1.0, 1.0]
    assert blue["abs_rgb_mean_delta"] == [1.0, 2.0, 1.0]
    assert blue["pixel_count"] == 384
    assert verify_pixels(base, processed, mode="identity")["status"] == "PASS"


@pytest.mark.parametrize("named_rois", [True, False])
def test_swap_rb_accepts_two_opposite_channel_flips(tmp_path, chart, rois, named_rois):
    base = tmp_path / "baseline.ppm"
    processed = tmp_path / "processed.bmp"
    Image.fromarray(chart).save(base)
    Image.fromarray(chart[..., ::-1]).save(processed)
    receipt = verify_pixels(base, processed, mode="swap_rb", roi_json=rois if named_rois else None)
    assert receipt["status"] == "PASS"
    assert receipt["totals"]["passed"] == 2
    red, blue = receipt["suites"][0]["checks"]
    assert red["baseline_rgb_mean"] == [210, 36, 52]
    assert red["processed_rgb_mean"] == [52, 36, 210]
    assert blue["baseline_rgb_mean"] == [38, 54, 220]
    assert blue["processed_rgb_mean"] == [220, 54, 38]
    assert blue["abs_rgb_mean_delta_from_swap"] == [0, 0, 0]
    assert red["pixel_count"] == (384 if named_rois else 768)


@pytest.mark.parametrize("change,failed", [("none", 2), ("red_only", 1), ("green_dominant", 2)])
def test_swap_rb_rejects_incomplete_or_ambiguous_flips(tmp_path, chart, rois, change, failed):
    before = tmp_path / "before.png"
    after = tmp_path / "after.png"
    adjusted = chart.copy()
    if change == "red_only":
        adjusted[:, :24] = chart[:, :24, ::-1]
    elif change == "green_dominant":
        adjusted = chart[..., ::-1].copy()
        adjusted[..., 1] = 250
    Image.fromarray(chart).save(before)
    Image.fromarray(adjusted).save(after)
    receipt = verify_pixels(before, after, mode="swap_rb", roi_json=rois)
    assert receipt["status"] == "FAIL"
    assert receipt["totals"]["failed"] == failed


def test_swap_rb_neutral_baseline_fails_with_empty_patch_counts(tmp_path):
    sample = tmp_path / "neutral.png"
    Image.new("RGB", (8, 8), (80, 80, 80)).save(sample)
    receipt = verify_pixels(sample, sample, mode="swap_rb")
    assert receipt["status"] == "FAIL"
    assert receipt["totals"]["failed"] == 2
    assert all(check["pixel_count"] == 0 for check in receipt["suites"][0]["checks"])


@pytest.mark.parametrize("mode", ["identity", "swap_rb"])
def test_compiled_lut_pixels_pass_the_offline_gate(tmp_path, mode):
    pixels = np.array([[[255, 0, 0], [0, 0, 255]]], dtype=np.uint8)
    baseline = tmp_path / "before.png"
    processed = tmp_path / "after.png"
    Image.fromarray(pixels).save(baseline)
    wire = compile_binlut(generate_lut(mode), 33, pixel_fmt=1, axis_order="B-fastest", row_alignment=16)
    _, codes = deserialize_binlut(wire, axis_order="B-fastest", row_alignment=16)
    indices = pixels // 255 * 32
    image_codes = codes[indices[..., 2], indices[..., 1], indices[..., 0]]
    transformed = np.rint(image_codes / 1023 * 255).astype(np.uint8)
    Image.fromarray(transformed).save(processed)
    assert verify_pixels(baseline, processed, mode=mode)["status"] == "PASS"


def test_raw_rgb24_and_size_validation(tmp_path, chart):
    raw = tmp_path / "baseline.raw"
    raw.write_bytes(chart.tobytes())
    image = tmp_path / "processed.tiff"
    Image.fromarray(chart).save(image)
    assert verify_pixels(raw, image, mode="identity", raw_size=(64, 32))["status"] == "PASS"
    for size, expected in [(None, "requires --raw-size"), ((63, 32), "byte length"), ((0, 32), "positive")]:
        receipt = verify_pixels(raw, image, mode="identity", raw_size=size)
        assert receipt["status"] == "ERROR"
        assert expected in receipt["suites"][0]["checks"][0]["error"]


def test_frame_sequence_and_jpeg_receipt(tmp_path, chart, rois):
    base, processed = tmp_path / "base-frames", tmp_path / "processed-frames"
    base.mkdir()
    processed.mkdir()
    for index in (2, 1):
        Image.fromarray(chart).save(base / f"baseline-{index:03}.jpg", quality=100, subsampling=0)
        Image.fromarray(chart[..., ::-1]).save(processed / f"processed-{index:03}.jpg", quality=100, subsampling=0)
    (base / "notes.txt").write_text("ignored", encoding="utf-8")
    receipt = verify_pixels(base, processed, mode="swap_rb", roi_json=rois)
    assert receipt["status"] == "PASS"
    assert receipt["totals"]["passed"] == 4
    checks = receipt["suites"][0]["checks"]
    assert Path(checks[0]["baseline"]).name == "baseline-001.jpg"
    assert Path(checks[2]["processed"]).name == "processed-002.jpg"
    (processed / "processed-002.jpg").unlink()
    bad = verify_pixels(base, processed, mode="swap_rb", roi_json=rois)
    assert bad["status"] == "ERROR"
    assert "baseline=2, processed=1" in bad["suites"][0]["checks"][0]["error"]


@pytest.mark.parametrize("coords,match", [
    ([], "nonempty object"), ({"red": [0, 0, True, 3]}, "integer coordinates"),
    ({"red": [-1, 0, 2, 3]}, "nonnegative origin"), ({"red": [0, 0, 9, 1]}, "outside"),
])
def test_invalid_roi_is_an_error(tmp_path, coords, match):
    image = tmp_path / "sample.png"
    Image.new("RGB", (8, 8)).save(image)
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(coords), encoding="utf-8")
    receipt = verify_pixels(image, image, mode="identity", roi_json=path)
    assert receipt["status"] == "ERROR"
    assert receipt["totals"]["errors"] == 1
    assert match in receipt["suites"][0]["checks"][0]["error"]


@pytest.mark.parametrize("offset,expected,exit_code", [(0, "PASS", 0), (2, "FAIL", 1), (None, "ERROR", 2)])
def test_cli_writes_gate_receipt_and_matching_exit_code(tmp_path, chart, offset, expected, exit_code):
    script = Path(__file__).with_name("pixel_verifier.py")
    baseline = tmp_path / "baseline.png"
    processed = tmp_path / "processed.png"
    report = tmp_path / "gate.json"
    Image.fromarray(chart).save(baseline)
    if offset is not None:
        Image.fromarray(chart + offset).save(processed)
    result = subprocess.run([sys.executable, "-B", str(script), "--baseline", str(baseline),
                             "--processed", str(processed), "--mode", "identity", "--report", str(report)],
                            check=False, capture_output=True, text=True)
    assert result.returncode == exit_code
    receipt = json.loads(report.read_text(encoding="utf-8"))
    assert receipt["status"] == expected
    assert receipt["suite_count"] == 1
    assert receipt["suites"][0]["exit_code"] == exit_code
