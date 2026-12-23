import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]


def run(*cmd):
    return subprocess.check_output(cmd, cwd=ROOT, text=True)


def test_firmware_round_trip(tmp_path):
    exe = tmp_path / ("replay.exe" if os.name == "nt" else "replay")
    run(os.getenv("CC", "gcc"), "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2",
        "-Isdk/runtime/mnt_lut_v2", "sdk/runtime/mnt_lut_v2/flash_trace.c", "sdk/runtime/mnt_lut_v2/flash_panel.c",
        "examples/flash/replay.c", "-o", exe)
    trace = tmp_path / "synthetic.s1ft"
    run(exe, trace)
    original = trace.read_bytes()
    with pytest.raises(subprocess.CalledProcessError) as error:
        run(exe, trace)
    assert error.value.returncode == 3
    assert trace.read_bytes() == original
    rep = json.loads(run(sys.executable, "tools/usb_transport/flash_trace.py", trace))["runs"][0]
    assert rep["full_to_first_cdu"] == 50 and rep["unit"] == "ticks"
    assert rep["cdu_gaps"] == [200, 210] and rep["actual_fps"] is None


def test_matched_example():
    result = json.loads(run(sys.executable, "tools/usb_transport/flash_timeline.py", "--paired", "examples/flash/abcd.json"))
    assert result["synthetic"] and result["time_unit"] == "ms"
    group = result["groups"][0]
    assert group["contrasts"]["B-A"]["delta_ms"]["full_to_exposure"]["median"] == 10
    assert group["contrasts"]["C-B"]["delta_ms"]["exposure_gap"]["median"] == 60
    assert group["contrasts"]["D-C"]["delta_ms"]["sync_to_main"]["n"] == 0
    assert group["arms"]["D"]["lights"]["main"]["missed"] == 1

def test_strict_matched_example():
    result = json.loads(run(sys.executable, "tools/usb_transport/flash_timeline.py",
                            "--paired", "--strict", "examples/flash/abcd.json"))
    assert result["strict"] is True and len(result["groups"]) == 1
    group = result["groups"][0]
    ab = group["contrasts"]["B-A"]
    assert ab["delta_ms"]["full_to_exposure"]["median"] == 10
    assert ab["delta_ms"]["gap_12"]["median"] == 20
    assert ab["delta_ms"]["gap_23"]["median"] == 20
    assert ab["delta_fps"]["actual_fps"]["median"] == pytest.approx(5 - 2 / 0.36)
    assert ab["complete_three_frame_subset"]["delta_ms"]["gap_12"]["n"] == 1
