"""Synthetic-only tests for the independent offline flash-timeline analyzer."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import flash_timeline as tl  # noqa: E402

META = {k: f"meta-{k}" for k in tl.META_KEYS}


def lit(t, clock=None):
    d = {"state": "lit", "t": t}
    if clock:
        d["clock"] = clock
    return d


def st(name):
    return {"state": name}


def sig(t, clock=None):
    d = {"t": t}
    if clock:
        d["clock"] = clock
    return d


def frame(fid, press, exposure, sync, main="disabled", rim="disabled", bg="disabled", **more):
    lights = {"main": main, "rim": rim, "background": bg}
    lights.update(more)
    def norm(v):
        if isinstance(v, str):
            return {"state": v}
        return v
    return {"frame_id": fid, "full_press": press, "exposure": exposure, "sync": sync,
            "lights": {k: norm(v) for k, v in lights.items()}}


def mkrun(rid, arm, frames, **kw):
    run = {"synthetic": True, "run_id": rid, "arm": arm, "condition_id": "cond",
           "time_unit": "ms", "clock": "ext", "meta": dict(META), "frames": frames}
    run.update(kw)
    return run


def test_hand_calculated_burst_and_states():
    frames = [
        frame(1, sig(100), sig(160), sig(162), lit(165), lit(167), st("unmeasured")),
        frame(2, sig(100), sig(390), sig(392), lit(395), st("missed"), st("unmeasured")),
        frame(3, sig(100), sig(620), sig(622), lit(625), lit(627), st("unmeasured")),
    ]
    r = tl.analyze_run(mkrun("r1", "B", frames))
    assert r["synthetic"] is True
    assert [f["full_to_exposure"] for f in r["frames"]] == [60, 290, 520]
    assert [f["full_to_main"] for f in r["frames"]] == [65, 295, 525]
    assert [f["sync_to_light"]["main"] for f in r["frames"]] == [3, 3, 3]
    assert [f["sync_to_light"]["rim"] for f in r["frames"]] == [5, None, 5]
    assert r["first_full_to_exposure"] == 60 and r["first_full_to_main"] == 65
    assert r["exposure_gaps"] == [230, 230]
    assert r["exposure_span_s"] == pytest.approx(0.46)
    assert r["actual_fps"] == pytest.approx(2 / 0.46)
    assert r["lights"]["main"] == {"lit": 3, "missed": 0, "disabled": 0, "unmeasured": 0, "miss_rate": 0.0}
    assert r["lights"]["rim"] == {"lit": 2, "missed": 1, "disabled": 0, "unmeasured": 0, "miss_rate": 1 / 3}
    assert r["lights"]["background"] == {"lit": 0, "missed": 0, "disabled": 0, "unmeasured": 3, "miss_rate": None}
    assert r["three_frame_complete"] is False
    assert "rim_missed" in r["three_frame_complete_reasons"]
    assert r["issues"] == []


def test_first_full_press_latency_uses_first_frame_only():
    # Distinct press times make mapping mistakes obvious.
    frames = [
        frame(1, sig(10), sig(60), sig(62), lit(65), lit(67), lit(69)),
        frame(2, sig(10), sig(290), sig(292), lit(295), lit(297), lit(299)),
        frame(3, sig(10), sig(520), sig(522), lit(525), lit(527), lit(529)),
    ]
    r = tl.analyze_run(mkrun("r2", "B", frames))
    assert r["frames"][0]["full_to_exposure"] == 50
    assert r["frames"][0]["full_to_main"] == 55
    assert r["three_frame_complete"] is True


def test_clock_wrap_and_half_period_rejection():
    # 0xfffffff0 -> 0x00000010 is +32 ticks; modulus makes it well-defined.
    frames = [frame(1, sig(0xFFFFFFF0), sig(0x10), sig(0x12), lit(0x14), st("disabled"), st("disabled"))]
    r = tl.analyze_run(mkrun("wrap", "B", frames, clock_modulus=1 << 32))
    assert r["frames"][0]["full_to_exposure"] == 32
    assert r["frames"][0]["sync_to_light"]["main"] == 2
    assert r["frames"][0]["full_to_main"] == 36
    # A backwards jump >= half period is ambiguous, not a negative delta.
    frames = [frame(1, sig(1000), sig(20), sig(22), lit(24))]
    r = tl.analyze_run(mkrun("badwrap", "B", frames, clock_modulus=1 << 32))
    assert r["frames"][0]["full_to_exposure"] is None
    assert "clock_delta_ambiguous_or_non_monotonic" in r["issues"]


def test_cross_device_clock_requires_anchor():
    base = [frame(1, sig(100, "cam"), sig(65, "light"), sig(162, "cam"), lit(70, "light"))]
    r = tl.analyze_run(mkrun("noanchor", "B", base))
    assert r["frames"][0]["full_to_exposure"] is None
    assert r["frames"][0]["full_to_main"] is None
    assert "different_device_clocks_without_anchor" in r["issues"]
    anchored = [frame(1, sig(100, "cam"), sig(65, "light"), sig(162, "cam"), lit(70, "light"))]
    anchors = [{"from": "cam", "to": "light", "from_t": 100, "to_t": 5}]
    r = tl.analyze_run(mkrun("anchor", "B", anchored, clock_anchors=anchors))
    assert r["frames"][0]["full_to_exposure"] == 60
    assert r["frames"][0]["sync_to_light"]["main"] == 3
    assert r["frames"][0]["full_to_main"] == 65
    assert "different_device_clocks_without_anchor" not in r["issues"]


def test_missing_middle_frame_forbids_continuous_fps_and_gap():
    frames = [
        frame(1, sig(0), sig(40), sig(42), lit(45)),
        frame(3, sig(0), sig(480), sig(482), lit(485)),
    ]
    r = tl.analyze_run(mkrun("gap13", "B", frames))
    assert r["actual_fps"] is None
    assert r["exposure_gaps"] == []
    assert "missing_frame_between:1-3" in r["issues"]
    three_ids = [
        frame(1, sig(0), sig(40), sig(42), lit(45)),
        frame(2, sig(0), sig(240), sig(242), lit(245)),
        frame(4, sig(0), sig(640), sig(642), lit(645)),
    ]
    r = tl.analyze_run(mkrun("gap124", "B", three_ids))
    assert r["actual_fps"] is None
    assert "non_contiguous_frame_ids_fps_not_defined" in r["caveats"]
    assert r["exposure_gaps"] == [200]
    assert "missing_frame_between:2-4" in r["issues"]


def test_missing_full_press_never_becomes_zero():
    frames = [
        frame(1, None, sig(40), sig(42), lit(45)),
        frame(2, None, sig(240), sig(242), lit(245)),
        frame(3, None, sig(440), sig(442), lit(445)),
    ]
    r = tl.analyze_run(mkrun("nopress", "B", frames))
    assert all(f["full_to_exposure"] is None for f in r["frames"])
    assert all(f["full_to_main"] is None for f in r["frames"])
    assert all("missing_full_press:frame" in i for i in r["issues"])
    # Missing exposure breaks FPS instead of counting callbacks.
    frames[1]["exposure"] = None
    r = tl.analyze_run(mkrun("noexp", "B", frames))
    assert r["actual_fps"] is None and "missing_exposure_fps_not_defined" in r["caveats"]


def test_jpeg_duplicate_and_callbacks_never_define_fps():
    frames = [
        frame(1, sig(0), sig(40), sig(42), lit(45)),
        frame(2, sig(0), sig(240), sig(242), lit(245)),
        frame(3, sig(0), sig(440), sig(442), lit(445)),
    ]
    cbs = [{"t": 50, "status": "baked"}, {"t": 52, "status": "duplicate"}, {"t": 250, "status": "baked"}]
    r = tl.analyze_run(mkrun("dup", "B", frames, jpeg_callbacks=cbs))
    assert r["actual_fps"] == pytest.approx(2 / 0.4)
    assert r["jpeg_callbacks"]["duplicates"] == 1
    assert r["jpeg_callbacks"]["unique_non_prepass"] == 2
    assert "duplicate_jpeg_callback_not_a_frame" in r["caveats"]
    two = [frame(1, sig(0), sig(40), sig(42), lit(45)), frame(2, sig(0), sig(240), sig(242), lit(245))]
    r = tl.analyze_run(mkrun("twocb", "B", two, jpeg_callbacks=cbs))
    assert r["actual_fps"] is None
    r = tl.analyze_run(mkrun("prepass", "B", frames, jpeg_callbacks=[{"t": 1, "status": "prepass"}] + cbs))
    assert r["jpeg_callbacks"]["unique_non_prepass"] == 2


def test_preflash_never_used_as_main_flash():
    f = frame(1, sig(0), sig(130), sig(142), {"pulses": [
        {"t": 100, "kind": "preflash"}, {"t": 145, "kind": "main"}]})
    r = tl.analyze_run(mkrun("preflash", "B", [f]))
    assert r["frames"][0]["sync_to_light"]["main"] == 3
    assert r["frames"][0]["full_to_main"] == 145
    assert "preflash_before_main_ignored" in r["issues"]
    f2 = frame(1, sig(0), sig(130), sig(142), {"pulses": [{"t": 100, "kind": "preflash"}]})
    r = tl.analyze_run(mkrun("onlypre", "B", [f2]))
    assert r["frames"][0]["sync_to_light"]["main"] is None
    assert r["frames"][0]["lights"]["main"]["state"] == "unmeasured"
    assert any(x.startswith("preflash_only_without_main") for x in r["issues"])


def test_three_different_causes_stay_separate():
    slow_body = [frame(1, sig(0), sig(120), sig(123), lit(126))]
    slow_wireless = [frame(1, sig(0), sig(10), sig(12), lit(112))]
    r1 = tl.analyze_run(mkrun("body", "B", slow_body))
    r2 = tl.analyze_run(mkrun("wireless", "B", slow_wireless))
    assert r1["frames"][0]["full_to_exposure"] == 120 and r1["frames"][0]["sync_to_light"]["main"] == 3
    assert r2["frames"][0]["full_to_exposure"] == 10 and r2["frames"][0]["sync_to_light"]["main"] == 100
    lut_off = [
        frame(1, sig(0), sig(40), sig(42), lit(45)),
        frame(2, sig(0), sig(90), sig(92), lit(95)),
        frame(3, sig(0), sig(140), sig(142), lit(145)),
    ]
    lut_on = [
        frame(1, sig(0), sig(40), sig(42), lit(45)),
        frame(2, sig(0), sig(90), sig(92), lit(95)),
        frame(3, sig(0), sig(540), sig(542), lit(545)),
    ]
    off = tl.analyze_run(mkrun("off", "B", lut_off, meta={**META, "lut": "off"}))
    on = tl.analyze_run(mkrun("on", "B", lut_on, meta={**META, "lut": "on"}))
    assert off["exposure_gaps"] == [50, 50]
    assert on["exposure_gaps"] == [50, 450]
    assert off["actual_fps"] == pytest.approx(20.0)
    assert on["actual_fps"] == pytest.approx(2 / 0.5)
    # Wireless timings were identical in both LUT runs; only exposure gap moved.
    assert off["frames"][0]["sync_to_light"]["main"] == on["frames"][0]["sync_to_light"]["main"] == 3


def test_disabled_missed_unmeasured_are_distinct():
    frames = [
        frame(1, sig(0), sig(40), sig(42), lit(45), "disabled", st("missed")),
        frame(2, sig(0), sig(240), sig(242), lit(245), "disabled", lit(249)),
        frame(3, sig(0), sig(440), sig(442), lit(445), "disabled", lit(449)),
    ]
    r = tl.analyze_run(mkrun("states", "B", frames))
    assert r["lights"]["rim"] == {"lit": 0, "missed": 0, "disabled": 3, "unmeasured": 0, "miss_rate": None}
    assert r["lights"]["background"] == {"lit": 2, "missed": 1, "disabled": 0, "unmeasured": 0, "miss_rate": 1 / 3}
    assert r["lights"]["main"]["miss_rate"] == 0.0


def test_paired_summary_single_and_three_light_and_failures():
    def burst(rid, arm, exps, press_delta=40, main_delta=None, condition="mf-single", rim=None):
        frames = []
        for i, ex in enumerate(exps if exps is not None else [None, None, None], 1):
            if ex is None:
                frames.append(frame(i, None, None, None, st("disabled"), st("disabled"), st("disabled")))
                continue
            main = lit(ex + main_delta) if main_delta is not None else st("disabled")
            frames.append(frame(i, sig(ex - press_delta), sig(ex), sig(ex + 2),
                                main, st("disabled") if rim is None else rim[i - 1], st("disabled")))
        return mkrun(rid, arm, frames, condition_id=condition)

    runs = [
        burst("a1", "A", [40, 240, 440], press_delta=40),
        burst("a2", "A", [44, 244, 444], press_delta=44),
        burst("a3", "A", [48, 248, 448], press_delta=48),
        burst("a-fail", "A", None),  # failed sample retained
        burst("b1", "B", [41, 241, 441], press_delta=41, main_delta=5),
        burst("b2", "B", [43, 243, 443], press_delta=41, main_delta=5),
        burst("b3", "B", [45, 245, 445], press_delta=41, main_delta=5),
        burst("c1", "C", [60, 330, 600], press_delta=60, main_delta=5),
        burst("d1", "D", [61, 331, 601], press_delta=60, main_delta=5, condition="mf-three",
              rim=[lit(67), lit(337), st("missed")]),
    ]
    summary = tl.paired_summary(runs)
    assert summary["synthetic"] is True
    groups = {g["condition_id"]: g for g in summary["groups"]}
    single = groups["mf-single"]["arms"]
    a = single["A"]["metrics"]
    assert a["full_to_exposure"]["n"] == 3
    assert a["full_to_exposure"]["median"] == 44
    assert a["full_to_exposure"]["p95"] == 48
    assert a["full_to_exposure"]["range"] == 8
    assert a["full_to_exposure"]["missing"] == 1
    assert a["full_to_exposure"]["failed_runs"] == ["a-fail"]
    assert a["full_to_main"]["excluded"] == "arm_A_has_no_flash" and a["full_to_main"]["n"] == 0
    assert single["B"]["metrics"]["full_to_exposure"]["median"] == 41
    assert single["B"]["metrics"]["full_to_main"]["median"] == 46
    assert single["B"]["metrics"]["sync_to_main"]["median"] == 3
    assert single["B"]["metrics"]["exposure_gap"]["median"] == 200
    assert single["B"]["three_frame_complete"]["true"] == 3
    assert groups["mf-single"]["baseline_variation"]["arm"] == "A"
    assert groups["mf-single"]["baseline_variation"]["full_to_exposure"]["range"] == 8
    three = groups["mf-three"]["arms"]["D"]
    assert three["lights"]["rim"]["missed"] == 1
    assert three["lights"]["rim"]["miss_rate"] == pytest.approx(1 / 3)
    assert three["three_frame_complete"]["false"] == 1
    # Synthetic and real records must never be merged.
    real = dict(runs[0], run_id="real", synthetic=False)
    with pytest.raises(ValueError, match="synthetic"):
        tl.paired_summary(runs + [real])
    with pytest.raises(ValueError, match="synthetic"):
        tl.analyze_run({k: v for k, v in runs[0].items() if k != "synthetic"})


def test_meta_contract_and_cli(tmp_path, capsys):
    bad = mkrun("bad", "B", [frame(1, sig(0), sig(10), sig(12), lit(15))])
    del bad["meta"]["shutter"]
    with pytest.raises(ValueError, match="meta missing"):
        tl.analyze_run(bad)
    good = mkrun("ok", "B", [frame(1, sig(0), sig(10), sig(12), lit(15))])
    f = tmp_path / "r.json"
    f.write_text(json.dumps(good), encoding="utf-8")
    assert tl.main([str(f)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out[0]["synthetic"] is True and out[0]["actual_fps"] is None


@pytest.mark.parametrize("middle", [sig(250, "other"), sig(480), sig(50)])
def test_bad_middle_never_produces_fps(middle):
    r = tl.analyze_run(mkrun("bad", "B", [
        frame(i, sig(0), exp, sig(52), lit(55))
        for i, exp in enumerate([sig(50), middle, sig(450)], 1)]))
    assert r["actual_fps"] is None and r["three_frame_complete"] is None


def test_units_and_duplicate_runs():
    ms = mkrun("ms", "A", [frame(i, sig(0), sig(e), None)
                           for i, e in enumerate((50, 250, 450), 1)])
    sec = mkrun("sec", "A", [frame(i, sig(0), sig(e), None)
                             for i, e in enumerate((.05, .25, .45), 1)], time_unit="s")
    assert tl.analyze_run(ms)["three_frame_complete"] is None
    summary = tl.paired_summary([ms, sec])
    assert summary["time_unit"] == "ms"
    metrics = summary["groups"][0]["arms"]["A"]["metrics"]
    assert metrics["full_to_exposure"]["median"] == 50
    assert metrics["exposure_gap"]["median"] == pytest.approx(200)
    with pytest.raises(ValueError, match="duplicate run_id"):
        tl.paired_summary([ms, ms])


def matched(arm, first=50, gap=200, lag=3, scale=1):
    profile, contacts, send = tl.ARM_MODES[arm]
    meta = dict(META, profile=profile, single_contact_state=contacts, send_mode=send)
    frames = []
    for i in range(3):
        e = first + i * gap
        frames.append(frame(i+1, sig(0) if not i else None, sig(e/scale),
                            sig((e+1)/scale) if arm != "A" else None,
                            lit((e+1+lag)/scale) if arm != "A" else "disabled"))
    return mkrun(arm, arm, frames, pair_id="round-1", meta=meta,
                 time_unit="ms" if scale == 1 else "s")


def test_paired_contrasts_weight_bursts_and_preserve_misses():
    runs = [matched("A", 40, 180), matched("B", scale=1000),
            matched("C", 70, 260, 5), matched("D", 74, 260, 8)]
    runs[-1]["frames"][2]["lights"]["main"] = st("missed")
    d = tl.paired_summary(runs)["groups"][0]["contrasts"]
    ab = d["B-A"]["delta_ms"]
    assert set(ab) == {"full_to_exposure", "exposure_gap"}
    assert ab["full_to_exposure"]["median"] == pytest.approx(10)
    assert ab["exposure_gap"]["median"] == pytest.approx(20)
    bc = d["C-B"]["delta_ms"]
    assert bc["exposure_gap"]["n"] == 1
    assert bc["exposure_gap"]["median"] == pytest.approx(60)
    assert bc["full_to_sync"]["median"] == pytest.approx(20)
    assert bc["sync_to_main"]["median"] == pytest.approx(2)
    cd = d["D-C"]["delta_ms"]
    assert cd["sync_to_main"]["missing"] == ["round-1"]
    assert cd["full_to_main"]["median"] == 7
    assert cd["exposure_gap"]["median"] == 0


def test_pairing_never_infers_order_or_unconfirmed_mode():
    b, c = matched("B"), matched("C")
    c["meta"]["power"] = "different"
    def pairs():
        return tl.paired_summary([c, b])["groups"][0]["contrasts"]["C-B"]
    assert pairs()["excluded"] == {"round-1": "check_control:power"}
    c["meta"]["single_contact_state"] = "unknown"
    assert pairs()["excluded"] == {"round-1": "unconfirmed_mode:C"}
    c.pop("pair_id")
    assert pairs()["pairs"] == []
    with pytest.raises(ValueError, match="duplicate arm"):
        tl.paired_summary([b, dict(b, run_id="other")])


def test_contradictory_clock_edges():
    anchors = [dict(from_t=0, to_t=i, **{"from": "a", "to": "b"}) for i in (1, 2)]
    with pytest.raises(ValueError, match="inconsistent clock"):
        tl.analyze_run(dict(matched("A"), clock_anchors=anchors))

def strict_sample():
    runs = json.loads((Path(__file__).resolve().parents[3] / "examples/flash/abcd.json").read_text(encoding="utf-8"))[:2]
    for run, times in zip(runs, ((40, 240, 440), (50, 230, 450))):
        run["meta"].update(participant_id="p01", device_id="body01", batch_id="day01",
                           drive_mode="M", image_format="RAW", card_id="card01",
                           lens="20-60", aperture=5.6, iso=100, shutter_speed="1/160")
        for f, t in zip(run["frames"], times):
            f["exposure"] = {"t": t}
            if run["arm"] == "B":
                f["sync"] = {"t": t + 1}
                f["lights"]["main"] = {"state": "lit", "t": t + 4}
    return runs


def strict_pairs(runs):
    report = tl.paired_summary(runs, strict=True)
    return [pair for g in report["groups"] for pair in g["contrasts"]["B-A"]["pairs"]]


@pytest.mark.parametrize("key,value", [
    ("participant_id", "p02"),
    ("drive_mode", "H"),
    ("image_format", "JPEG"),
])
def test_strict_pairing_rejects_mismatched_scope_and_controls(key, value):
    runs = strict_sample()
    runs[1]["meta"][key] = value
    assert strict_pairs(runs) == []


def test_strict_pairing_outputs_independent_exposure_segments():
    runs = strict_sample()
    assert [tl.analyze_run(run)["actual_fps"] for run in runs] == [5, 5]
    pair = strict_pairs(runs)[0]
    assert pair["full_to_exposure"] == 10
    assert pair["exposure_gap"] == 0
    assert pair["gap_12"] == -20
    assert pair["gap_23"] == 20
    assert pair["actual_fps"] == 0
    runs[1]["meta"]["iso"] = 100.0
    assert len(strict_pairs(runs)) == 1


@pytest.mark.parametrize("index,expected", [
    (2, (10, -20, None)),
    (1, (10, None, None)),
])
def test_strict_pairing_retains_valid_metrics_for_incomplete_bursts(index, expected):
    runs = strict_sample()
    runs[1]["frames"].pop(index)
    pair = strict_pairs(runs)[0]
    assert tuple(pair[k] for k in ("full_to_exposure", "gap_12", "gap_23")) == expected
    assert pair["actual_fps"] is None
    assert pair["complete_three_frame"] is False

def test_strict_pairing_isolates_same_round_for_two_participants():
    first = strict_sample()
    second = json.loads(json.dumps(first))
    for run in second:
        run["run_id"] += "-p02"
        run["meta"]["participant_id"] = "p02"
    report = tl.paired_summary(first + second, strict=True)
    pairs = strict_pairs(first + second)
    assert len(report["groups"]) == 2
    assert len(pairs) == 2
    assert {g["strict_scope"]["participant_id"] for g in report["groups"]} == {"p01", "p02"}
    assert all(len(g["contrasts"]["B-A"]["pairs"]) == 1 for g in report["groups"])


@pytest.mark.parametrize("key", ["device_id", "batch_id"])
def test_strict_pairing_isolates_device_and_batch(key):
    runs = strict_sample()
    runs[1]["meta"][key] = "different"
    report = tl.paired_summary(runs, strict=True)
    assert strict_pairs(runs) == []
    assert len(report["groups"]) == 2
    assert all(g["contrasts"]["B-A"]["excluded"] == {"round-1": "missing_arm"}
               for g in report["groups"])


def test_strict_pairing_reports_missing_and_mismatched_controls():
    runs = strict_sample()
    runs[1]["meta"]["drive_mode"] = "H"
    report = tl.paired_summary(runs, strict=True)
    assert strict_pairs(runs) == []
    assert [g["contrasts"]["B-A"]["excluded"]["round-1"] for g in report["groups"]] == [
        "missing_arm", "missing_arm"]
    valid = strict_sample()
    alternate = json.loads(json.dumps(valid))
    for run in alternate:
        run["run_id"] += "-H"
        run["meta"]["drive_mode"] = "H"
    assert len(strict_pairs(valid + alternate)) == 2
    runs = strict_sample()
    del runs[1]["meta"]["image_format"]
    report = tl.paired_summary(runs, strict=True)
    assert strict_pairs(runs) == []
    assert {g["contrasts"]["B-A"]["excluded"]["round-1"] for g in report["groups"]} == {
        "missing_arm"}


def test_strict_pairing_retains_record_with_missing_scope():
    runs = strict_sample()
    del runs[0]["meta"]["participant_id"]
    report = tl.paired_summary(runs, strict=True)
    assert strict_pairs(runs) == []
    reasons = [g["contrasts"]["B-A"]["excluded"]["round-1"] for g in report["groups"]]
    assert "missing_scope:participant_id" in reasons
    assert "missing_arm" in reasons
    assert sorted(run_id for g in report["groups"] for a in g["arms"].values()
                  for run_id in a["run_ids"]) == ["demo-A", "demo-B"]


def test_strict_pairing_rejects_duplicate_arm_only_within_scope():
    runs = strict_sample()
    duplicate = json.loads(json.dumps(runs[0]))
    duplicate["run_id"] = "duplicate-A"
    with pytest.raises(ValueError, match="duplicate arm"):
        tl.paired_summary(runs + [duplicate], strict=True)
    other_scope = json.loads(json.dumps(runs))
    for run in other_scope:
        run["run_id"] += "-other"
        run["meta"]["batch_id"] = "day02"
    assert len(strict_pairs(runs + other_scope)) == 2


def test_legacy_pairing_remains_opt_in_compatible():
    runs = strict_sample()
    runs[1]["meta"]["participant_id"] = "p02"
    pair = tl.paired_summary(runs)["groups"][0]["contrasts"]["B-A"]["pairs"][0]
    assert pair["full_to_exposure"] == 10
    assert "gap_12" not in pair


@pytest.mark.parametrize("index,missing", [(2, "gap_23"), (1, "gap_12")])
def test_strict_missing_frame_reasons_and_complete_subset(index, missing):
    runs = strict_sample()
    runs[1]["frames"].pop(index)
    report = tl.paired_summary(runs, strict=True)
    group = report["groups"][0]
    contrast = group["contrasts"]["B-A"]
    reasons = contrast["delta_ms"][missing]["missing_reasons"]["round-1"]["B"]
    assert reasons == [f"missing_frame:{index + 1}"]
    assert contrast["complete_three_frame_subset"]["pairs"] == []
    assert group["arms"]["B"]["three_frame_capture_complete"] == {"true": 0, "false": 1}
    assert group["arms"]["B"]["complete_three_frame_subset"]["runs"] == 0


def test_strict_metrics_do_not_depend_on_other_validity():
    runs = strict_sample()
    runs[1]["frames"][0]["full_press"] = None
    pair = strict_pairs(runs)[0]
    assert pair["full_to_exposure"] is None
    assert pair["gap_12"] == -20
    assert pair["gap_23"] == 20
    assert pair["actual_fps"] == 0
    assert pair["unavailable"]["full_to_exposure"]["B"] == ["missing_full_press:frame1"]
    runs = strict_sample()
    runs[0]["frames"][1]["exposure"]["t"] = 40
    pair = strict_pairs(runs)[0]
    assert pair["gap_12"] is None
    assert pair["gap_23"] == -180
    assert pair["exposure_gap"] is None
    assert pair["actual_fps"] is None


def test_segmented_exposure_cross_clock_wrap_and_seconds():
    anchored = mkrun("anchored-gaps", "A", [
        frame(1, sig(0), sig(40, "cam"), None),
        frame(2, None, sig(245, "scope"), None),
        frame(3, None, sig(440, "cam"), None),
    ], clock_anchors=[{"from": "cam", "to": "scope", "from_t": 0, "to_t": 5}])
    rep = tl.analyze_run(anchored)
    assert [f["exposure_gap_before"] for f in rep["frames"]] == [None, 200, 200]
    assert rep["actual_fps"] == 5
    wrapped = mkrun("wrapped-gaps", "A", [
        frame(1, sig(0xFFFFFFF0), sig(0xFFFFFFF0), None),
        frame(2, None, sig(0x10), None),
        frame(3, None, sig(0x30), None),
    ], clock_modulus=1 << 32)
    rep = tl.analyze_run(wrapped)
    assert rep["exposure_gaps"] == [32, 32]
    assert rep["actual_fps"] == pytest.approx(31.25)
    runs = strict_sample()
    runs[1]["time_unit"] = "s"
    for fr in runs[1]["frames"]:
        for key in ("full_press", "exposure", "sync"):
            if fr[key] is not None:
                fr[key]["t"] /= 1000
        for light in fr["lights"].values():
            if "t" in light:
                light["t"] /= 1000
    pair = strict_pairs(runs)[0]
    assert pair["full_to_exposure"] == pytest.approx(10)
    assert pair["gap_12"] == pytest.approx(-20)
    assert pair["gap_23"] == pytest.approx(20)
    assert pair["actual_fps"] == pytest.approx(0)


def trace_sample():
    path = Path(__file__).resolve().parents[3] / "examples/flash/trace-effect.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_trace_effect_cli_and_signed_deltas(capsys):
    path = Path(__file__).resolve().parents[3] / "examples/flash/trace-effect.json"
    assert tl.main(["--trace-effect", str(path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["synthetic"] and not result["excluded"]
    assert result["pairs"][0]["on_minus_off_ms"] == {
        "full_to_exposure": 2, "gap_12": 3, "gap_23": -1}


def test_trace_effect_missing_exposure_keeps_independent_metrics():
    off, on = trace_sample()
    on["frames"][2]["exposure"] = None
    delta = tl.trace_effect([on, off])["pairs"][0]["on_minus_off_ms"]
    assert delta == {"full_to_exposure": 2, "gap_12": 3, "gap_23": None}


@pytest.mark.parametrize("key", ["participant_id", "card_id", "drive_mode", "camera_build"])
def test_trace_effect_no_cross_condition_pair(key):
    off, on = trace_sample()
    on["meta"][key] = "different"
    report = tl.trace_effect([off, on])
    assert not report["pairs"] and report["excluded"]


@pytest.mark.parametrize("key,value", [("trace_enabled", 1), ("trace_enabled", False),
                                       ("synthetic", False), ("pair_id", None)])
def test_trace_effect_rejects_ambiguous_inputs(key, value):
    off, on = trace_sample()
    on[key] = value
    with pytest.raises(ValueError):
        tl.trace_effect([off, on])


def test_trace_effect_never_compares_different_arms():
    off, on = strict_sample()
    off["trace_enabled"], on["trace_enabled"] = False, True
    result = tl.trace_effect([off, on])
    assert not result["pairs"] and len(result["excluded"]) == 2
