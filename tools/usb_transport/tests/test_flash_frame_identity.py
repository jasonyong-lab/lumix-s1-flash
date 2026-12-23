"""Frame identity chain: one capture ticket per frame, never one per callback.

Every assertion is about synthetic software markers. A measured frame means a
full press and a matching JPEG callback were observed; it is not an exposure or
a shutter-latency claim.
"""

import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import flash_trace as ft
import frame_identity as fi

FULL = 0x800
SIZE = (6000, 4000)
DOWN = dict(kind="key", t=20, down=FULL, up=0)
UP = dict(kind="key", t=33, down=0, up=FULL)


def press(t):
    return dict(kind="key", t=t, down=FULL, up=0)


def release(t):
    return dict(kind="key", t=t, down=0, up=FULL)


def cdu(t, status="baked", site="A", size=SIZE):
    return dict(kind="cdu", t=t, site=site, status=status,
                width=size[0], height=size[1], jpeg=True, lut=False, work=12)


def test_complete_three_link_chain():
    out = fi.trace_frames([DOWN, cdu(70), UP], size=SIZE)
    assert out["frames"] == 1 and out["measured"] == 1 and out["complete"] == 1
    frame = out["frames_detail"][0]
    assert (frame["capture_tick"], frame["jpeg_tick"], frame["release_tick"]) == (20, 70, 33)
    assert frame["latency_ticks"] == 50 and frame["missing"] == []


def test_press_without_callback_stays_unmeasured():
    out = fi.trace_frames([press(20), release(33), press(120), release(140)], size=SIZE)
    assert out["frames"] == 2 and out["measured"] == 0 and out["unmeasured"] == 2
    for frame in out["frames_detail"]:
        assert frame["measured"] is False and frame["latency_ticks"] is None
        assert frame["missing"] == ["no_jpeg"]


def test_callbacks_never_create_frames():
    out = fi.trace_frames([cdu(70), cdu(270)], size=SIZE)
    assert out["frames"] == 0 and out["measured"] == 0
    assert out["unattributed_callbacks"] == 2


def test_duplicate_callback_is_a_retry_not_a_frame():
    duplicate_first = fi.trace_frames([DOWN, cdu(70, status="duplicate"), cdu(80), UP], size=SIZE)
    assert duplicate_first["frames"] == 1 and duplicate_first["measured"] == 1
    frame = duplicate_first["frames_detail"][0]
    assert frame["retries"] == 1 and frame["jpeg_tick"] == 80 and frame["latency_ticks"] == 60
    duplicate_only = fi.trace_frames([DOWN, cdu(70, status="duplicate")], size=SIZE)
    assert duplicate_only["measured"] == 0 and duplicate_only["frames_detail"][0]["retries"] == 1


def test_callback_does_not_migrate_to_the_next_press():
    out = fi.trace_frames([press(20), release(33), cdu(70), press(120), release(140)], size=SIZE)
    assert out["frames"] == 2
    first, second = out["frames_detail"]
    assert first["measured"] is True and first["latency_ticks"] == 50
    assert second["measured"] is False and second["jpeg_tick"] is None


def test_late_callback_after_second_press_has_no_confirmed_owner():
    out = fi.trace_frames([press(20), release(33), press(120), cdu(130), release(140)], size=SIZE)
    second = out["frames_detail"][1]
    assert second["invalid_reasons"] == ["multiple_presses_tail_ambiguous"]
    assert second["jpeg_tick"] == 130 and second["latency_ticks"] is None
    assert out["complete"] == out["measured"] == 0


def test_missing_release_is_reported_but_not_invented():
    out = fi.trace_frames([DOWN, cdu(70)], size=SIZE)
    frame = out["frames_detail"][0]
    assert frame["measured"] is True and frame["release_tick"] is None
    assert frame["missing"] == ["no_release"]


def test_callback_before_first_press_is_unattributed():
    out = fi.trace_frames([cdu(10), DOWN, cdu(70), UP], size=SIZE)
    assert out["unattributed_callbacks"] == 1
    assert out["frames_detail"][0]["latency_ticks"] == 50


def test_extra_callbacks_do_not_invent_frames():
    events = [DOWN, cdu(70), cdu(270), cdu(470), UP]
    out = fi.trace_frames(events, size=SIZE)
    assert out["frames"] == 1 and out["measured"] == 1 and out["complete"] == 0
    frame = out["frames_detail"][0]
    assert frame["extra_ticks"] == [270, 470] and frame["missing"] == ["extra_callbacks"]


@pytest.mark.parametrize("size", [SIZE, None])
def test_unknown_or_mismatched_size_is_not_measured(size):
    out = fi.trace_frames([DOWN, cdu(70, size=(160, 120)), UP], size=size)
    frame = out["frames_detail"][0]
    assert frame["measured"] is False and frame["jpeg_tick"] is None
    assert frame["missing"] == ["no_jpeg"]


def test_non_cdu_events_are_ignored():
    mode = dict(kind="mode", t=25, mode=2, drive=0)
    out = fi.trace_frames([DOWN, mode, cdu(70), UP], size=SIZE)
    assert out["frames"] == 1 and out["frames_detail"][0]["latency_ticks"] == 50


def trace(events, stop=500, version=1):
    fields = [ft.MAGIC, version, 24, 256, 4, 0, 0, len(events), 0, 2, 3, 0, stop]
    fmt = ft.HEADER_BY_VERSION[version]
    header = fmt.pack(*fields) if version == 1 else fmt.pack(*(fields + [0, 0]))
    return header + b"".join(ft.RECORD.pack(i, e[0], e[1], e[2], e[3], e[4])
                             for i, e in enumerate(events, 1))


def test_analyze_exposes_frame_identity_consistent_with_markers():
    events = [(20, 1, FULL, FULL, 13), (33, 1, FULL << 16, 0, 13),
              (70, 2, 65 | 768, 6000 | 4000 << 16, 12)]
    report = ft.analyze(trace(events))
    assert report["full_to_first_cdu"] == 50
    assert report["frame_identity"]["frames"] == report["full_presses"] == 1
    assert report["frame_identity"]["measured"] == 1
    assert report["frames"][0]["latency_ticks"] == 50
    assert report["frames"][0]["measured"] is True
