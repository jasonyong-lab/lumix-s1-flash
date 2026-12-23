"""Independent offline flash-timeline analyzer (no camera control path).

Input is a list of JSON run records. Times live on named device clocks; two
clocks are only subtracted when a declared sync anchor connects them. Missing
values stay None (never 0), and unmeasured / disabled / missed are distinct.
Every record declares synthetic true/false; synthetic and real data may never
be combined in one paired report.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

LIGHTS = ("main", "rim", "background")
META_KEYS = ("profile", "camera_build", "single_contact_state", "send_mode",
             "groups", "power", "focal_mm", "af_mode", "shutter", "lut")
FLASH_METRICS = ("full_to_sync", "full_to_main", "sync_to_main", "sync_to_rim", "sync_to_background")
STRICT_SCOPE_KEYS = ("participant_id", "device_id", "batch_id")
STRICT_CONTROL_KEYS = ("camera_build", "lens", "focal_mm", "aperture", "iso",
                       "shutter_speed", "af_mode", "shutter", "drive_mode",
                       "image_format", "card_id", "lut")
SEGMENT_METRICS = ("gap_12", "gap_23")


def _number(value, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{what} must be a finite number")
    return value


def _name(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _clock_of(sig, default_clock):
    return _name(sig.get("clock", default_clock), "clock")


def _parse_anchors(raw):
    edges = {}
    for a in raw or []:
        for key in ("from", "to", "from_t", "to_t"):
            if key not in a:
                raise ValueError(f"clock anchor missing {key}")
        fa, tb = _number(a["from_t"], "anchor.from_t"), _number(a["to_t"], "anchor.to_t")
        src, dst = _name(a["from"], "anchor.from"), _name(a["to"], "anchor.to")
        expected = _convert(fa, src, dst, edges)
        if expected is not None and not math.isclose(expected - fa, tb - fa, abs_tol=1e-9):
            raise ValueError("inconsistent clock anchors")
        edges.setdefault(a["from"], []).append((a["to"], tb - fa))
        edges.setdefault(a["to"], []).append((a["from"], fa - tb))
    return edges


def _convert(t, src, dst, edges):
    if src == dst:
        return t
    if src not in edges:
        return None
    seen, queue = {src}, [(src, t)]
    while queue:
        clock, value = queue.pop(0)
        for nxt, offset in edges.get(clock, ()):
            if nxt == dst:
                return value + offset
            if nxt not in seen:
                seen.add(nxt)
                queue.append((nxt, value + offset))
    return None


def _diff(later, earlier, edges, modulus, issues):
    """Return later - earlier in a common clock, or None with a recorded reason."""
    (lt, lc), (et, ec) = later, earlier
    conv = _convert(lt, lc, ec, edges)
    if conv is None:
        issues.append("different_device_clocks_without_anchor")
        return None
    d = conv - et
    if modulus is not None:
        d %= modulus
        if d >= modulus / 2:
            issues.append("clock_delta_ambiguous_or_non_monotonic")
            return None
    elif d < 0:
        issues.append("negative_clock_delta")
        return None
    return d


def _time_signal(sig, default_clock, label, issues):
    if sig is None:
        return None
    if not isinstance(sig, dict):
        raise ValueError(f"{label} must be an object or null")
    state = sig.get("state")
    if state in ("missing", "unmeasured"):
        return None
    if state in ("disabled", "missed"):
        issues.append(f"time_signal_state_invalid:{label}:{state}")
        return None
    if "t" not in sig:
        raise ValueError(f"{label} has no timestamp")
    return (_number(sig["t"], f"{label}.t"), _clock_of(sig, default_clock))


def _light(entry, default_clock, label, issues):
    """Classify one light into disabled / missed / unmeasured / lit(t, clock)."""
    if entry is None:
        return {"state": "unmeasured"}
    if isinstance(entry, (int, float)) and not isinstance(entry, bool):
        return {"state": "lit", "t": _number(entry, label), "clock": default_clock}
    if not isinstance(entry, dict):
        raise ValueError(f"{label} must be an object or null")
    if "pulses" in entry:
        pulses = entry["pulses"]
        if not isinstance(pulses, list):
            raise ValueError(f"{label}.pulses must be a list")
        kinds = []
        for i, p in enumerate(pulses):
            if not isinstance(p, dict) or "t" not in p:
                raise ValueError(f"{label}.pulses[{i}] needs t")
            _number(p["t"], f"{label}.pulses[{i}].t")
            kinds.append((p.get("kind", "main"), p))
        mains = [p for k, p in kinds if k == "main"]
        pres = [p for k, p in kinds if k == "preflash"]
        if pres and any(p["t"] < m["t"] for m in mains for p in pres):
            issues.append("preflash_before_main_ignored")
        if not mains:
            issues.append(f"preflash_only_without_main:{label}")
            return {"state": "unmeasured"}
        if len(mains) > 1:
            issues.append(f"multiple_main_pulses_ambiguous:{label}")
            return {"state": "unmeasured"}
        m = mains[0]
        t, clk = _number(m["t"], f"{label}.main.t"), _clock_of(m, default_clock)
        return {"state": "lit", "t": t, "clock": clk}
    state = entry.get("state")
    if state in ("disabled", "missed", "unmeasured"):
        return {"state": state}
    if state in (None, "lit"):
        if "t" not in entry:
            if state == "lit":
                raise ValueError(f"{label} state=lit needs t")
            return {"state": "unmeasured"}
        return {"state": "lit", "t": _number(entry["t"], f"{label}.t"),
                "clock": _clock_of(entry, default_clock)}
    raise ValueError(f"{label} has unknown state {state!r}")


def _stats(values):
    if not values:
        return {"n": 0, "median": None, "p95": None, "min": None, "max": None, "range": None}
    ordered = sorted(values)
    mid = len(ordered) // 2
    median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    return {"n": len(ordered), "median": median,
            "p95": ordered[math.ceil(len(ordered) * 0.95) - 1],
            "min": ordered[0], "max": ordered[-1], "range": ordered[-1] - ordered[0]}


def analyze_run(run):
    """Analyze one burst. All deltas use the run's time unit; FPS is Hz."""
    if not isinstance(run, dict):
        raise ValueError("run must be an object")
    if not isinstance(run.get("synthetic"), bool):
        raise ValueError("run must declare synthetic true or false")
    run_id = run.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("run_id is required")
    unit = run.get("time_unit", "ms")
    if unit not in ("ms", "s"):
        raise ValueError("time_unit must be ms or s")
    clock = _name(run.get("clock", "external"), "clock")
    for key in ("pair_id", "arm", "condition_id"):
        if run.get(key) is not None:
            _name(run[key], key)
    if run.get("pair_id") is not None and (
            not run.get("condition_id") or run.get("arm") not in ARM_MODES):
        raise ValueError("pair_id requires condition_id and arm A/B/C/D")
    modulus = run.get("clock_modulus")
    if modulus is not None:
        if isinstance(modulus, bool) or not isinstance(modulus, int) or modulus < 2:
            raise ValueError("clock_modulus must be an integer >= 2")
    anchors = _parse_anchors(run.get("clock_anchors"))
    meta = run.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("meta object is required")
    issues, caveats = [], []
    for key in META_KEYS:
        if key not in meta:
            raise ValueError(f"meta missing required key: {key}")
        if meta[key] is None:
            caveats.append(f"meta_unknown:{key}")
    frames = run.get("frames")
    if not isinstance(frames, list) or not frames:
        raise ValueError("frames must be a non-empty list")
    ids = []
    for f in frames:
        if not isinstance(f, dict) or "frame_id" not in f:
            raise ValueError("each frame needs frame_id")
        fid = f["frame_id"]
        if isinstance(fid, bool) or not isinstance(fid, int) or fid < 1:
            raise ValueError("frame_id must be a positive integer")
        ids.append(fid)
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate frame_id")
    ordered = sorted(frames, key=lambda f: f["frame_id"])
    light_names = list(LIGHTS)
    for f in ordered:
        lights = f.get("lights")
        if not isinstance(lights, dict):
            raise ValueError("each frame needs a lights object")
        for name in lights:
            if name not in light_names:
                light_names.append(name)

    parsed = []
    for f in ordered:
        fid = f["frame_id"]
        fp = _time_signal(f.get("full_press"), clock, f"frame{fid}.full_press", issues)
        ex = _time_signal(f.get("exposure"), clock, f"frame{fid}.exposure", issues)
        sy = _time_signal(f.get("sync"), clock, f"frame{fid}.sync", issues)
        if fp is None and fid == 1:
            issues.append(f"missing_full_press:frame{fid}")
        if ex is None:
            issues.append(f"missing_exposure:frame{fid}")
        lights = {}
        for name in light_names:
            label = f"frame{fid}.{name}"
            lights[name] = _light(f["lights"].get(name), clock, label, issues)
        parsed.append({"frame_id": fid, "full_press": fp, "exposure": ex, "sync": sy, "lights": lights})

    frame_reports = []
    for i, p in enumerate(parsed):
        fid = p["frame_id"]
        lights_out = {}
        sync_to_light = {}
        for name in light_names:
            st = p["lights"][name]
            if st["state"] == "lit":
                lights_out[name] = {"state": "lit", "t": st["t"], "clock": st["clock"]}
                if p["sync"] is None:
                    sync_to_light[name] = None
                    if st["state"] == "lit":
                        issues.append(f"missing_sync:frame{fid}")
                else:
                    sync_to_light[name] = _diff((st["t"], st["clock"]), p["sync"],
                                                anchors, modulus, issues)
            else:
                lights_out[name] = {"state": st["state"]}
                sync_to_light[name] = None
        fte = (_diff(p["exposure"], p["full_press"], anchors, modulus, issues)
               if p["exposure"] is not None and p["full_press"] is not None else None)
        main_lit = p["lights"].get("main", {"state": "unmeasured"})
        ftm = None
        if main_lit["state"] == "lit" and p["full_press"] is not None:
            ftm = _diff((main_lit["t"], main_lit["clock"]), p["full_press"],
                        anchors, modulus, issues)
        gap = None
        if i:
            prev = parsed[i - 1]
            if fid - prev["frame_id"] != 1:
                issues.append(f"missing_frame_between:{prev['frame_id']}-{fid}")
            elif prev["exposure"] is not None and p["exposure"] is not None:
                gap = _diff(p["exposure"], prev["exposure"], anchors, modulus, issues)
                if gap == 0:
                    issues.append("zero_exposure_gap")
                    gap = None
        frame_reports.append({
            "frame_id": fid,
            "full_press": None if p["full_press"] is None else {"t": p["full_press"][0], "clock": p["full_press"][1]},
            "exposure": None if p["exposure"] is None else {"t": p["exposure"][0], "clock": p["exposure"][1]},
            "sync": None if p["sync"] is None else {"t": p["sync"][0], "clock": p["sync"][1]},
            "lights": lights_out,
            "full_to_exposure": fte,
            "full_to_sync": (_diff(p["sync"], p["full_press"], anchors, modulus, issues)
                             if p["sync"] is not None and p["full_press"] is not None else None),
            "full_to_main": ftm,
            "sync_to_light": sync_to_light,
            "exposure_gap_before": gap,
        })

    gaps = [fr["exposure_gap_before"] for fr in frame_reports[1:]
            if fr["exposure_gap_before"] is not None]

    # FPS is defined only for three real exposures with contiguous frame ids.
    exposure_span_s = None
    actual_fps = None
    ids_sorted = [p["frame_id"] for p in parsed]
    contiguous = ids_sorted[0] == 1 and all(b - a == 1 for a, b in zip(ids_sorted, ids_sorted[1:]))
    capture_complete = len(parsed) == 3 and contiguous
    if not capture_complete:
        caveats.append("incomplete_three_frame_capture")
    if len(parsed) != 3:
        caveats.append("not_three_frame_burst_fps_not_defined")
    elif not contiguous:
        caveats.append("non_contiguous_frame_ids_fps_not_defined")
    elif any(p["exposure"] is None for p in parsed):
        caveats.append("missing_exposure_fps_not_defined")
    else:
        span = _diff(parsed[-1]["exposure"], parsed[0]["exposure"], anchors, modulus, issues)
        if len(gaps) != 2 or span is None or not math.isclose(sum(gaps), span, abs_tol=1e-9):
            issues.append("invalid_exposure_sequence")
        else:
            exposure_span_s = span / 1000.0 if unit == "ms" else span
            if exposure_span_s > 0:
                actual_fps = 2.0 / exposure_span_s
            else:
                issues.append("zero_exposure_span")

    light_stats = {}
    for name in light_names:
        counts = {"lit": 0, "missed": 0, "disabled": 0, "unmeasured": 0}
        for fr in frame_reports:
            counts[fr["lights"][name]["state"]] += 1
        denom = counts["lit"] + counts["missed"]
        light_stats[name] = {**counts, "miss_rate": (counts["missed"] / denom) if denom else None}

    # Three-frame completeness: True / False / None (unknown or not a 3-burst).
    complete, reasons = None, []
    if len(parsed) == 3 and contiguous:
        if any(p["exposure"] is None for p in parsed):
            complete = None
            reasons.append("missing_exposure")
        elif actual_fps is None:
            reasons.append("invalid_exposure_sequence")
        elif all(st["disabled"] == 3 for st in light_stats.values()):
            reasons.append("no_enabled_lights")
        else:
            complete = True
            for name in light_names:
                states = [p["lights"][name]["state"] for p in parsed]
                if all(s == "disabled" for s in states):
                    continue
                if "missed" in states:
                    complete = False
                    reasons.append(f"{name}_missed")
                elif not all(s == "lit" for s in states):
                    if complete is not False:
                        complete = None
                    reasons.append(f"{name}_unmeasured_or_disabled")
            if complete is True:
                reasons.append("all_enabled_lights_lit_three_frames")

    jpeg = None
    if "jpeg_callbacks" in run and run["jpeg_callbacks"] is not None:
        cbs = run["jpeg_callbacks"]
        if not isinstance(cbs, list):
            raise ValueError("jpeg_callbacks must be a list")
        by_status = {}
        for i, cb in enumerate(cbs):
            if not isinstance(cb, dict) or "t" not in cb:
                raise ValueError(f"jpeg_callbacks[{i}] needs t")
            _number(cb["t"], f"jpeg_callbacks[{i}].t")
            st = cb.get("status", "unknown")
            by_status[st] = by_status.get(st, 0) + 1
        dup = by_status.get("duplicate", 0)
        unique = len(cbs) - dup - by_status.get("prepass", 0)
        if dup:
            caveats.append("duplicate_jpeg_callback_not_a_frame")
        jpeg = {"total": len(cbs), "by_status": by_status,
                "duplicates": dup, "unique_non_prepass": unique}

    if run.get("arm") == "A" and any(
            st["state"] == "lit" for fr in frame_reports for st in fr["lights"].values()):
        caveats.append("arm_A_should_have_no_flash")

    return {
        "synthetic": run["synthetic"],
        "run_id": run_id,
        "arm": run.get("arm"),
        "pair_id": run.get("pair_id"),
        "condition_id": run.get("condition_id"),
        "unit": unit,
        "meta": meta,
        "issues": sorted(set(issues)),
        "caveats": sorted(set(caveats)),
        "frames": frame_reports,
        "first_full_to_exposure": frame_reports[0]["full_to_exposure"] if ids_sorted[0] == 1 else None,
        "first_full_to_main": frame_reports[0]["full_to_main"] if ids_sorted[0] == 1 else None,
        "exposure_gaps": gaps,
        "exposure_span_s": exposure_span_s,
        "actual_fps": actual_fps,
        "fps_formula": "2/(last_exposure-first_exposure)",
        "lights": light_stats,
        "three_frame_capture_complete": capture_complete,
        "three_frame_complete": complete,
        "three_frame_complete_reasons": sorted(set(reasons)),
        "jpeg_callbacks": jpeg,
    }


def _collect(rep, metric):
    if metric == "exposure_gap":
        if len(rep["frames"]) == 3 and rep["actual_fps"] is None:
            return [None, None]
        return [f["exposure_gap_before"] for f in rep["frames"][1:]]
    if metric in SEGMENT_METRICS:
        frame_id = 2 if metric == "gap_12" else 3
        fr = next((f for f in rep["frames"] if f["frame_id"] == frame_id), None)
        return [None if fr is None else fr["exposure_gap_before"]]
    if metric == "actual_fps":
        return [rep["actual_fps"]]
    if metric == "full_to_exposure":
        return [rep["first_full_to_exposure"]]
    if metric == "full_to_sync":
        first = rep["frames"][0]
        return [first["full_to_sync"] if first["frame_id"] == 1 else None]
    if metric == "full_to_main":
        return [rep["first_full_to_main"]]
    light = metric.split("_", 2)[2]
    return [fr["sync_to_light"].get(light) for fr in rep["frames"]]


def _paired_metric(reports, metric, strict=False):
    values, missing, failed_runs = [], 0, []
    for rep in reports:
        row = _collect(rep, metric)
        bad = [v for v in row if v is None]
        missing += len(bad)
        if bad:
            failed_runs.append(rep["run_id"])
        scale = 1000 if rep["unit"] == "s" and metric != "actual_fps" else 1
        values.extend(v * scale for v in row if v is not None)
    result = {"runs": len(reports), **_stats(values), "missing": missing,
              "failed_runs": sorted(failed_runs)}
    if strict:
        result["failed_reasons"] = {rep["run_id"]: _missing_reasons(rep, metric)
                                    for rep in reports if rep["run_id"] in failed_runs}
    return result


ARM_MODES = {
    "A": ("none", "absent", "off"),
    "B": ("single-m", "single", "one-shoot"),
    "C": ("multi-m", "multi", "one-shoot"),
    "D": ("all-m", "multi", "all-shoot"),
}


def _unknown(value):
    return value in (None, "", "unknown", [], {})


def _mismatch(a, b, strict=False):
    if strict:
        for key in STRICT_SCOPE_KEYS:
            av, bv = a["meta"].get(key), b["meta"].get(key)
            if _unknown(av) or _unknown(bv):
                return "missing_scope:" + key
            if av != bv:
                return "mismatched_scope:" + key
    for rep in (a, b):
        m = rep["meta"]
        if (m["profile"], m["single_contact_state"], m["send_mode"]) != ARM_MODES[rep["arm"]]:
            return "unconfirmed_mode:" + rep["arm"]
        if rep["arm"] == "A" and any(s["lit"] or s["missed"] for s in rep["lights"].values()):
            return "unexpected_flash_baseline"
    if not strict and len(a["frames"]) != len(b["frames"]):
        return "different_burst_lengths"
    controls = list(STRICT_CONTROL_KEYS) if strict else ["camera_build", "focal_mm", "af_mode", "shutter", "lut"]
    if a["arm"] != "A":
        controls.extend(["groups", "power"])
    for key in controls:
        av, bv = a["meta"].get(key), b["meta"].get(key)
        if _unknown(av) or _unknown(bv):
            return ("missing_control:" if strict else "check_control:") + key
        if av != bv:
            return ("mismatched_control:" if strict else "check_control:") + key
    return None


def _burst_value(rep, metric):
    if metric == "exposure_gap" and rep["actual_fps"] is None:
        return None
    values = _collect(rep, metric)
    if not values or None in values:
        return None
    scale = 1000 if rep["unit"] == "s" and metric != "actual_fps" else 1
    return _stats(values)["median"] * scale


def _missing_reasons(rep, metric):
    if _burst_value(rep, metric) is not None:
        return []
    if metric == "actual_fps":
        reasons = [c for c in rep["caveats"] if "fps" in c or c == "incomplete_three_frame_capture"]
        reasons.extend(i for i in rep["issues"]
                       if "fps" in i or "exposure_sequence" in i or "exposure_span" in i)
        return sorted(set(reasons)) or ["actual_fps_unavailable"]
    if metric in SEGMENT_METRICS:
        frame_id = 2 if metric == "gap_12" else 3
        fr = next((f for f in rep["frames"] if f["frame_id"] == frame_id), None)
        if fr is None:
            return [f"missing_frame:{frame_id}"]
        prev = next((f for f in rep["frames"] if f["frame_id"] == frame_id - 1), None)
        reasons = []
        if prev is None:
            reasons.append(f"missing_frame:{frame_id - 1}")
        elif prev["exposure"] is None:
            reasons.append(f"missing_exposure:frame{frame_id - 1}")
        if fr["exposure"] is None:
            reasons.append(f"missing_exposure:frame{frame_id}")
        if not reasons:
            reasons.extend(i for i in rep["issues"] if "clock" in i or "exposure_gap" in i)
        return sorted(set(reasons)) or ["invalid_or_unmeasured_exposure_gap"]
    if metric == "full_to_exposure":
        first = next((f for f in rep["frames"] if f["frame_id"] == 1), None)
        if first is None:
            return ["missing_frame:1"]
        reasons = []
        if first["full_press"] is None:
            reasons.append("missing_full_press:frame1")
        if first["exposure"] is None:
            reasons.append("missing_exposure:frame1")
        if not reasons:
            reasons.extend(i for i in rep["issues"] if "clock" in i)
        return sorted(set(reasons)) or ["full_to_exposure_unavailable"]
    if metric == "exposure_gap":
        return ["complete_three_frame_exposure_required"]
    return ["unmeasured_or_invalid:" + metric]


def _delta_stats(rows, metric, strict):
    result = {**_stats([r[metric] for r in rows if r[metric] is not None]),
              "missing": [r["pair_id"] for r in rows if r[metric] is None]}
    if strict:
        result["missing_reasons"] = {r["pair_id"]: r["unavailable"][metric]
                                     for r in rows if r[metric] is None}
    return result


def _contrast_result(left, right, rows, excluded, strict):
    metrics = ["full_to_exposure", "exposure_gap"]
    if strict:
        metrics.extend(SEGMENT_METRICS)
    if left != "A":
        metrics.extend(FLASH_METRICS)
    result = {"pairs": rows, "excluded": excluded,
              "delta_ms": {k: _delta_stats(rows, k, strict) for k in metrics}}
    if strict:
        result["delta_fps"] = {"actual_fps": _delta_stats(rows, "actual_fps", strict)}
        complete = [r for r in rows if r["complete_three_frame"]]
        result["complete_three_frame_subset"] = {
            "pairs": complete,
            "delta_ms": {k: _delta_stats(complete, k, strict) for k in metrics},
            "delta_fps": {"actual_fps": _delta_stats(complete, "actual_fps", strict)},
        }
    return result


def _contrasts(arms, strict=False):
    pairs = {}
    for arm, reports in arms.items():
        for r in reports:
            if r["pair_id"] is None:
                continue
            block = pairs.setdefault(r["pair_id"], {})
            if arm in block:
                raise ValueError("duplicate arm in pair_id: " + r["pair_id"])
            block[arm] = r
    result = {}
    for left, right in ("AB", "BC", "CD"):
        rows, excluded = [], {}
        for pid, block in sorted(pairs.items()):
            if left not in block and right not in block:
                continue
            if strict:
                missing_scope = [key for arm in (left, right) if arm in block
                                 for key in STRICT_SCOPE_KEYS if _unknown(block[arm]["meta"].get(key))]
                if missing_scope:
                    excluded[pid] = "missing_scope:" + sorted(missing_scope)[0]
                    continue
            if left not in block or right not in block:
                excluded[pid] = "missing_arm"
                continue
            a, b = block[left], block[right]
            why = _mismatch(a, b, strict)
            if why:
                excluded[pid] = why
                continue
            row = {"pair_id": pid, "runs": [a["run_id"], b["run_id"]]}
            metrics = ["full_to_exposure", "exposure_gap"]
            if strict:
                metrics.extend(SEGMENT_METRICS)
            if left != "A":
                metrics.extend(FLASH_METRICS)
            if strict:
                metrics.append("actual_fps")
            unavailable = {}
            for metric in metrics:
                x, y = _burst_value(a, metric), _burst_value(b, metric)
                row[metric] = None if x is None or y is None else y - x
                if strict and row[metric] is None:
                    unavailable[metric] = {left: _missing_reasons(a, metric),
                                           right: _missing_reasons(b, metric)}
            if strict:
                row["complete_three_frame"] = a["actual_fps"] is not None and b["actual_fps"] is not None
                row["capture_complete"] = {left: a["three_frame_capture_complete"],
                                           right: b["three_frame_capture_complete"]}
                row["unavailable"] = unavailable
            rows.append(row)
        result[right + "-" + left] = _contrast_result(left, right, rows, excluded, strict)
    return result


def _freeze(value):
    if isinstance(value, bool) or value is None:
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError("control values must be finite")
        return "number:" + format(float(value), ".17g")
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _strict_pair_key(rep):
    return (rep.get("condition_id") or "default",
            *((key, _freeze(rep["meta"].get(key))) for key in STRICT_SCOPE_KEYS))


def _strict_group_key(rep):
    return _strict_pair_key(rep) + tuple((key, _freeze(rep["meta"].get(key)))
                                         for key in STRICT_CONTROL_KEYS)


def _restrict_contrasts(contrasts, pair_ids):
    result = {}
    for name, contrast in contrasts.items():
        rows = [r for r in contrast["pairs"] if r["pair_id"] in pair_ids]
        excluded = {pid: why for pid, why in contrast["excluded"].items() if pid in pair_ids}
        result[name] = _contrast_result(name[-1], name[0], rows, excluded, True)
    return result


def paired_summary(runs, strict=False):
    """Group by condition and arm, optionally enforcing acquisition identity and controls."""
    if not runs:
        result = {"time_unit": "ms", "synthetic": None, "groups": []}
        if strict:
            result["strict"] = True
        return result
    flags = {r.get("synthetic") for r in runs if isinstance(r, dict)}
    if not flags <= {True, False}:
        raise ValueError("each run must declare synthetic true or false")
    if len({r.get("synthetic") for r in runs}) != 1:
        raise ValueError("refusing to combine synthetic and real runs")
    reports = [analyze_run(r) for r in runs]
    if len({r["run_id"] for r in reports}) != len(reports):
        raise ValueError("duplicate run_id")
    groups = {}
    for rep in reports:
        gid = _strict_group_key(rep) if strict else (rep.get("condition_id") or "default")
        arm = rep.get("arm") or "unspecified"
        groups.setdefault(gid, {}).setdefault(arm, []).append(rep)
    all_contrasts = {gid: _contrasts(arms, strict) for gid, arms in groups.items()}
    out_groups = []
    light_names = list(LIGHTS)
    for gid in sorted(groups):
        arms_out = {}
        for arm in sorted(groups[gid]):
            reps = groups[gid][arm]
            metrics = {}
            exposure_metrics = ["full_to_exposure", "exposure_gap"]
            if strict:
                exposure_metrics.extend(SEGMENT_METRICS)
                exposure_metrics.append("actual_fps")
            for metric in exposure_metrics:
                metrics[metric] = _paired_metric(reps, metric, strict)
            for metric in FLASH_METRICS:
                if arm == "A":
                    metrics[metric] = {"excluded": "arm_A_has_no_flash", "n": 0}
                else:
                    metrics[metric] = _paired_metric(reps, metric, strict)
            counts = {n: {"lit": 0, "missed": 0, "disabled": 0, "unmeasured": 0}
                      for n in light_names}
            for rep in reps:
                for n, st in rep["lights"].items():
                    if n not in counts:
                        counts[n] = {"lit": 0, "missed": 0, "disabled": 0, "unmeasured": 0}
                        light_names.append(n)
                    for k in ("lit", "missed", "disabled", "unmeasured"):
                        counts[n][k] += st[k]
            for n, c in counts.items():
                denom = c["lit"] + c["missed"]
                c["miss_rate"] = (c["missed"] / denom) if denom else None
            complete = [rep["three_frame_complete"] for rep in reps]
            arms_out[arm] = {
                "metrics": metrics,
                "lights": counts,
                "runs": len(reps),
                "three_frame_complete": {
                    "true": complete.count(True), "false": complete.count(False),
                    "unknown": complete.count(None),
                    "rate_all_runs": (complete.count(True) / len(reps)) if reps else None,
                },
                "run_ids": sorted(rep["run_id"] for rep in reps),
            }
            if strict:
                capture = [rep["three_frame_capture_complete"] for rep in reps]
                complete_reps = [rep for rep in reps if rep["actual_fps"] is not None]
                arms_out[arm]["three_frame_capture_complete"] = {
                    "true": capture.count(True), "false": capture.count(False),
                }
                arms_out[arm]["complete_three_frame_subset"] = {
                    "runs": len(complete_reps),
                    "run_ids": sorted(rep["run_id"] for rep in complete_reps),
                    "metrics": {metric: _paired_metric(complete_reps, metric, True)
                                for metric in exposure_metrics},
                }
        base = arms_out.get("A", {}).get("metrics")
        baseline = None
        if base is not None:
            baseline = {"arm": "A", "full_to_exposure": base["full_to_exposure"],
                        "exposure_gap": base["exposure_gap"],
                        "variation_rule": "max-min of valid baseline samples"}
            if strict:
                baseline.update({metric: base[metric] for metric in SEGMENT_METRICS + ("actual_fps",)})

        contrasts = all_contrasts[gid]
        group = {"condition_id": groups[gid][next(iter(groups[gid]))][0]["condition_id"] if strict else gid,
                 "arms": arms_out, "baseline_variation": baseline, "contrasts": contrasts,
                 "unpaired_runs": sorted(r["run_id"] for a in groups[gid].values()
                                         for r in a if r["pair_id"] is None)}
        if strict:
            first = groups[gid][next(iter(groups[gid]))][0]
            group["strict_scope"] = {key: first["meta"].get(key) for key in STRICT_SCOPE_KEYS}
            group["strict_controls"] = {key: first["meta"].get(key)
                                        for key in STRICT_CONTROL_KEYS}
        out_groups.append(group)
    result = {"time_unit": "ms", "synthetic": reports[0]["synthetic"], "groups": out_groups}
    if strict:
        result["strict"] = True
    return result


def trace_effect(runs):
    """Compare external timing with TRACE on minus off within one arm."""
    blocks = {}
    seen = set()
    synthetic = None
    for run in runs:
        rep = analyze_run(run)
        if synthetic is not None and synthetic != rep["synthetic"]:
            raise ValueError("refusing to combine synthetic and real runs")
        synthetic = rep["synthetic"]
        if rep["run_id"] in seen:
            raise ValueError("duplicate run_id")
        seen.add(rep["run_id"])
        enabled = run.get("trace_enabled")
        if not isinstance(enabled, bool) or not rep["pair_id"]:
            raise ValueError("trace_enabled boolean and pair_id required")
        key = (_strict_pair_key(rep), rep["arm"], rep["pair_id"])
        block = blocks.setdefault(key, {})
        if enabled in block:
            raise ValueError("duplicate TRACE state in one pair")
        block[enabled] = rep

    pairs, excluded = [], []
    for block in blocks.values():
        sample = next(iter(block.values()))
        row = dict(pair_id=sample["pair_id"], arm=sample["arm"],
                   condition_id=sample["condition_id"],
                   scope={k: sample["meta"].get(k) for k in STRICT_SCOPE_KEYS},
                   runs={("on" if state else "off"): r["run_id"] for state, r in block.items()})
        why = "missing_trace_state" if len(block) != 2 else _mismatch(block[False], block[True], True)
        if why:
            excluded.append(dict(row, reason=why))
            continue
        off, on = block[False], block[True]
        delta = {}
        for metric in ("full_to_exposure", *SEGMENT_METRICS):
            a, b = _burst_value(off, metric), _burst_value(on, metric)
            delta[metric] = None if a is None or b is None else b - a
        pairs.append(dict(row, on_minus_off_ms=delta, issues_off=off["issues"], issues_on=on["issues"]))
    return dict(synthetic=synthetic, pairs=pairs, excluded=excluded)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("files", type=Path, nargs="+")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--trace-effect", action="store_true", help="strict within-arm TRACE on minus off")
    modes.add_argument("--paired", action="store_true", help="paired A/B/C/D summary")
    p.add_argument("--strict", action="store_true",
                   help="with --paired, isolate acquisition scopes and report independent exposure segments")
    args = p.parse_args(argv)
    if args.strict and not args.paired:
        p.error("--strict requires --paired")
    runs = []
    for f in args.files:
        data = json.loads(f.read_text(encoding="utf-8"))
        runs.extend(data if isinstance(data, list) else [data])
    if args.trace_effect:
        result = trace_effect(runs)
    else:
        result = paired_summary(runs, strict=args.strict) if args.paired else [analyze_run(r) for r in runs]
    print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
