"""MC892 flash timing: frozen RAM snapshots, offline decoding and A/B comparison.

Input and CDU callbacks are software markers, never physical flash timestamps.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import struct
import time
from pathlib import Path

try:
    from . import flash_manifest as fm
    from . import frame_identity
    from . import gap_grid
except ImportError:  # direct script / tests add tools/ to sys.path
    import flash_manifest as fm
    import frame_identity
    import gap_grid

HEADER_V1 = struct.Struct("<13I")
HEADER_V2 = struct.Struct("<15I")
HEADER = HEADER_V1
RECORD = struct.Struct("<6I")
CAP = 256
RPC = 0x19
MASK = 0xffffffff
MAGIC = 0x54463153
PROFILES = ("none", "single-m", "multi-m", "all-m", "ttl", "hss")
FIELDS = ("magic version stride capacity session active writers count overflow "
          "profile sources start_tick stop_tick").split()
FIELDS_V2 = FIELDS + ["dropped_capacity", "dropped_stop"]
HEADER_BY_VERSION = {1: HEADER_V1, 2: HEADER_V2}
STATUS = ("baked", "off", "packed", "geometry", "address", "duplicate", "prepass")
HALF, FULL = 0x200, 0x800
MIN_MEASURABLE_AREA = 4_000_000


def header_size(data):
    if len(data) < 8:
        raise ValueError("truncated trace header")
    magic, version = struct.unpack_from("<2I", data)
    if magic != MAGIC or version not in HEADER_BY_VERSION:
        raise ValueError("missing S1FT v1/v2 or incompatible firmware")
    return HEADER_BY_VERSION[version].size


def header(data):
    size = header_size(data)
    fmt = HEADER_BY_VERSION[struct.unpack_from("<I", data, 4)[0]]
    if len(data) < size:
        raise ValueError("truncated trace header")
    words = fmt.unpack_from(data)
    if words[0] != MAGIC or words[2] != RECORD.size or words[3] != CAP:
        raise ValueError("missing S1FT v1/v2 or incompatible firmware")
    h = dict(zip(FIELDS_V2 if words[1] == 2 else FIELDS, words))
    if h["session"] and not 1 <= h["profile"] <= len(PROFILES):
        raise ValueError("invalid profile")
    if h["version"] == 2 and h["dropped_capacity"] != max(h["count"] - CAP, 0):
        raise ValueError("inconsistent capacity drop count")
    return h


def delta(a, b):
    d = (b - a) & MASK
    if d >= 1 << 31:
        raise ValueError("non-monotonic or ambiguous clock")
    return d


def decode(data):
    h = header(data)
    if not h["session"] or h["active"] or h["writers"]:
        raise ValueError("need a stopped and drained session")
    count = min(h["count"], CAP)
    hsize = header_size(data)
    if len(data) != hsize + RECORD.size * count or bool(h["overflow"]) != (h["count"] > CAP):
        raise ValueError("inconsistent trace length or overflow")
    if h["sources"] & 3 != 3:
        raise ValueError("missing hooks")
    events = []
    elapsed = delta(h["start_tick"], h["stop_tick"])
    for i, (seq, tick, kind, a, b, c) in enumerate(RECORD.iter_unpack(data[hsize:]), 1):
        t = delta(h["start_tick"], tick)
        if seq != i or t > elapsed:
            raise ValueError("missing event or timestamp outside trace")
        e = dict(seq=seq, t=t)
        if kind == 1:
            e.update(kind="key", down=a & 65535, up=a >> 16, held=b & 65535,
                     repeat=b >> 16, mode=c & 255, drive=c >> 8)
        elif kind == 2 and (a & 255) in b"ABC" and (a >> 16) < len(STATUS):
            e.update(kind="cdu", site=chr(a & 255), jpeg=bool(a & 256), lut=bool(a & 512),
                     status=STATUS[a >> 16], width=b & 65535, height=b >> 16, work=c)
            if c >= 1 << 31:
                raise ValueError("bad CDU duration")
        elif kind == 3:
            e.update(kind="mode", mode=c & 255, drive=c >> 8)
        else:
            e.update(kind="unknown", tag=kind, a=a, b=b, c=c)
        events.append(e)
    # Multiple tasks can reserve a ticket and then be pre-empted before reading time.
    return h, sorted(events, key=lambda e: e["t"])


def stats(values):
    if not values:
        return {"n": 0, "median": None, "p95": None}
    return dict(n=len(values), median=statistics.median(values),
                p95=sorted(values)[math.ceil(len(values)*0.95)-1])


def _safe_delta(a, b):
    d = (b - a) & MASK
    return None if d >= 1 << 31 else d


def analyze(data, hz=None, size=None, calibration=None, expected_build_id=None,
            min_area=MIN_MEASURABLE_AREA, allow_unknown=False,
            vd_ms=gap_grid.VD_MS, grid_tolerance_ms=gap_grid.GRID_TOLERANCE_MS):
    """Analyze one stopped trace.

    A float `hz` is an already-calibrated conversion. Passing a `calibration`
    dict additionally refuses a build-identity mismatch and falls back to raw
    ticks when the calibration is unstable.
    """
    if isinstance(min_area, bool) or not isinstance(min_area, int) or min_area < 1:
        raise ValueError("min_area must be a positive integer")
    clock_issue = None
    if calibration is not None:
        if hz is not None:
            raise ValueError("use either hz or calibration, not both")
        if expected_build_id is not None and calibration.get("build_id") != expected_build_id:
            raise ValueError("mixed timebase/build identity")
        if not calibration.get("stable") or calibration.get("hz_estimate") is None:
            clock_issue = "timebase_unverified"
            hz = None
        else:
            hz = calibration["hz_estimate"]
    if hz is not None and (not math.isfinite(hz) or hz <= 0):
        raise ValueError("clock frequency must be positive and finite")
    h, events = decode(data)
    scale = 1000 / hz if hz else 1
    issues, caveats = [], []
    if h["overflow"]:
        issues.append("overflow")
    if clock_issue:
        issues.append(clock_issue)
    unknown = [e for e in events if e["kind"] == "unknown"]
    if unknown:
        issues.append("unknown_event_tags")
    mode_changes = []
    for event in (e for e in events if e["kind"] == "mode"):
        state = (event["mode"], event["drive"])
        if mode_changes and (mode_changes[-1]["mode"], mode_changes[-1]["drive"]) == state:
            continue
        mode_changes.append(event)
    if len(mode_changes) > 1:
        issues.append("mode_or_drive_changed")
    dropped_capacity = h.get("dropped_capacity", 0)
    dropped_stop = h.get("dropped_stop", 0)
    if dropped_stop:
        issues.append("events_dropped_during_stop")
    if h["start_tick"] == h["stop_tick"]:
        issues.append("flat_clock")
    keys = [e for e in events if e["kind"] == "key"]
    cdu = [e for e in events if e["kind"] == "cdu"]
    candidates = [e for e in cdu if e["status"] in ("off", "baked", "duplicate")
                  and 160 <= e["width"] <= 8192 and 120 <= e["height"] <= 6144]
    observed_sizes = sorted({(e["width"], e["height"]) for e in candidates})
    small_callbacks = sum(e["width"] * e["height"] < min_area for e in candidates)
    size_source = "arg" if size is not None else None
    if size is None and candidates:
        big = max(candidates, key=lambda e: e["width"]*e["height"])
        if big["width"] * big["height"] >= min_area:
            size = (big["width"], big["height"])
            size_source = "inferred_max_callback"
            caveats += ["size_inferred_from_largest_callback"]
        else:
            size_source = "none_below_measurement_area"
            issues.append("callbacks_below_measurement_area")
    elif size is None:
        size_source = "none_no_callbacks"
    if len(observed_sizes) > 1:
        caveats.append("multiple_callback_sizes")
    hits = [e for e in candidates if (e["width"], e["height"]) == size]
    # A duplicate callback is a retry/reuse of the same buffer, never a new frame.
    timed = [e for e in hits if e["status"] != "duplicate"]
    if not hits and not (candidates and size is None):
        issues.append("no_matching_cdu")
    elif not timed:
        issues.append("no_usable_cdu_callbacks")
    if any(e["status"] == "off" for e in hits):
        issues.append("prepass_unknown_when_baking_off")
    if any(e["status"] == "duplicate" for e in hits):
        issues.append("possible_retries_or_buffer_reuse")
    if len({(e["mode"], e["drive"]) for e in keys}) > 1:
        issues.append("mode_or_drive_changed")
    if len({(e["jpeg"], e["lut"]) for e in timed}) > 1:
        issues.append("lut_state_changed")
    # A release is not the end of the JPEG pipeline. Keep tail callbacks visible.
    presses, pending = [], False
    for e in keys:
        if e["down"] & FULL:
            if pending:
                issues.append("repeated_full_without_release")
            else:
                presses.append(e)
            pending = True
        if e["up"] & FULL:
            if not pending:
                issues.append("unpaired_release")
            pending = False
    if pending:
        issues.append("missing_release")
    if not presses:
        issues.append("no_full_press")
    if timed and presses and timed[0]["t"] < presses[0]["t"]:
        issues.append("earlier_cdu")
    if len(presses) > 1:
        issues.append("multiple_presses_tail_ambiguous")
    # One press per capture avoids assigning a queued frame to the next press.
    allowed_issues = {"prepass_unknown_when_baking_off",
                      "possible_retries_or_buffer_reuse",
                      "timebase_unverified"}
    if allow_unknown:
        allowed_issues.add("unknown_event_tags")
    blockers = sorted(set(issues).difference(allowed_issues))
    good = not blockers
    raw = [e["t"] for e in timed]
    cdu_gaps = [(b-a)*scale for a,b in zip(raw,raw[1:])] if good and len(raw) >= 2 else []
    grid_score = (gap_grid.score(cdu_gaps, vd_ms=vd_ms, tolerance_ms=grid_tolerance_ms)
                  if hz and cdu_gaps else None)
    identity = frame_identity.trace_frames(events, size, invalid_reasons=blockers)
    return dict(version=h["version"], profile=PROFILES[h["profile"]-1], session=h["session"],
                sources=h["sources"], issues=sorted(set(issues)),
                caveats=sorted(set(caveats)), size=size, size_source=size_source,
                min_area=min_area, observed_sizes=observed_sizes, unit="ms" if hz else "ticks",
                hz=hz, timebase_build_id=calibration.get("build_id") if calibration else None,
                full_presses=len(presses), matched_callbacks=len(hits),
                small_callbacks=small_callbacks, unknown_events=len(unknown),
                dropped_capacity=dropped_capacity, dropped_stop=dropped_stop,
                mode_changes=mode_changes,
                usable_callbacks=len(timed), events_unit="ticks", events=events,
                frames=identity["frames_detail"],
                frame_identity={k: v for k, v in identity.items() if k != "frames_detail"},
                full_to_first_cdu=(raw[0]-presses[0]["t"])*scale if good and raw else None,
                cdu_gaps=cdu_gaps, cdu_gap_grid=grid_score,
                pre_encode_work=stats([e["work"]*scale for e in timed] if good else []),
                exposure_lag=None, sync_lag=None, actual_fps=None)


def calibrate(sample, pause=time.sleep, now=time.perf_counter, identity=None):
    failures, readings, ids = [], [], []
    for i in range(5):
        if i:
            pause(0.5)
        t = now()
        tick = sample() & MASK
        end = now()
        if not (math.isfinite(t) and math.isfinite(end)) or end < t:
            failures.append("invalid_host_timestamp")
        readings.append(((t + end) / 2.0, tick, end - t))
        if callable(identity):
            ids.append(identity())
        elif identity is not None:
            ids.append(identity)
    if ids and len(set(ids)) != 1:
        failures.append("timebase_identity_changed")
    rates, rate_errors = [], []
    for a, b in zip(readings, readings[1:]):
        dt = b[0] - a[0]
        d = _safe_delta(a[1], b[1])
        if not math.isfinite(dt) or dt <= 0:
            failures.append("non_monotonic_host_time")
            rates.append(None)
            rate_errors.append(None)
            continue
        if d is None:
            failures.append("tick_ambiguous_or_non_monotonic")
            rates.append(None)
            rate_errors.append(None)
            continue
        if d == 0:
            failures.append("tick_not_advancing")
        r = d / dt
        rates.append(r)
        rate_errors.append(r * ((a[2] + b[2]) / 2.0) / dt)
    total_ticks = _safe_delta(readings[0][1], readings[-1][1])
    total_dt = readings[-1][0] - readings[0][0]
    if total_ticks is None:
        failures.append("tick_ambiguous_or_non_monotonic")
    elif total_dt <= 0:
        failures.append("non_monotonic_host_time")
    elif total_ticks == 0 and "tick_not_advancing" not in failures:
        failures.append("tick_not_advancing")
    total_err = (readings[0][2] + readings[-1][2]) / 2.0
    hz = hz_min = hz_max = None
    if total_ticks and total_dt > 0:
        hz = total_ticks / total_dt
        dt_low = total_dt - total_err
        if dt_low <= 0:
            failures.append("clock_roundtrip_exceeds_interval")
        else:
            hz_min = total_ticks / (total_dt + total_err)
            hz_max = total_ticks / dt_low
    worst = max(r[2] for r in readings)
    stable = (not failures and hz is not None and hz > 0 and worst < 0.05
              and hz_min is not None and (hz_max - hz_min) / (2 * hz) < 0.05
              and all(r is not None and r > 0 and abs(r / hz - 1) < 0.05
                      for r in rates))
    return dict(hz_estimate=hz if stable else None,
                hz_min=hz_min if stable else None,
                hz_max=hz_max if stable else None,
                rates=rates, rate_errors=rate_errors,
                max_roundtrip_ms=1000 * worst, samples=readings,
                stable=bool(stable), failures=sorted(set(failures)),
                build_id=ids[0] if ids else None)


def device(dep, args):
    """Use the existing resident's transport, with no automatic install or hook changes."""
    build = getattr(args, "build", None)
    manifest = fm.verify_manifest(build)
    binary = Path(manifest["files"]["bin"]["path"])
    image = binary.read_bytes()
    if not 0 < len(image) <= 48980 or dep.read_bytes(0x00E040AC, len(image)) != image:
        raise ValueError("resident differs from local stage2_v2.bin")
    build_info = {"build_dir": manifest["build_dir"],
                  **{k: manifest["files"][k]["sha256"] for k in ("bin", "elf", "syms")}}
    def cmd(op, tag=0):
        result = dep.rpc_cmd(RPC, arg8=op, length=tag)
        if result["initialized"] != 1:
            raise ValueError("resident not initialized")
        return result["rc"]
    addr = cmd(0)
    if addr % 4 or not 0xE10000 <= addr <= 0xE38000 - HEADER_V2.size - CAP*RECORD.size:
        raise ValueError("no supported trace resident")
    def read_header():
        prefix = dep.read_bytes(addr, 8)
        return header(dep.read_bytes(addr, header_size(prefix)))
    before = read_header()
    if args.action == "status":
        return before
    if args.action == "clock":
        if before["active"] or before["writers"]:
            raise ValueError("calibrate only while idle")
        result = calibrate(lambda: cmd(3), identity=build_info["bin"])
        result["build"] = build_info
        return result
    if args.action == "start":
        tag = PROFILES.index(args.profile)+1
        rc = cmd(1, tag)
        if rc == -2:
            raise ValueError("key and CDU callbacks required (check ui --show hide and jpg-diag)")
        if rc:
            raise ValueError(f"trace start rejected ({rc})")
        h = read_header()
        if not h["active"] or h["profile"] != tag:
            raise ValueError("session not armed")
        if h["session"] == before["session"]:
            raise ValueError("stale session: previous stopped run was not replaced")
        if h["count"] or h["overflow"] or h["sources"] & 3 != 3:
            raise ValueError("new session header is not clean")
        return h
    if args.action != "stop" or cmd(2):
        raise ValueError("stop rejected")
    for _ in range(30):
        h = read_header()
        if not h["active"] and not h["writers"]:
            break
        time.sleep(0.02)
    else:
        raise ValueError("writers still active, retry stop")
    if h["session"] != before["session"]:
        raise ValueError("session changed during stop")
    n = HEADER_BY_VERSION[h["version"]].size + min(h["count"], CAP)*RECORD.size
    data = dep.read_bytes(addr, n)
    try:
        data_header = header(data)
    except ValueError as exc:
        raise ValueError(f"corrupt trace header: {exc}") from exc
    if data_header != h or read_header() != h or dep.read_bytes(addr, n) != data:
        raise ValueError("unstable snapshot, retry stop")
    with args.out.open("xb") as f:
        f.write(data)
    report = analyze(data)
    report.pop("events")
    return dict(file=str(args.out), build=build_info, **report)


def register(sub):
    trace = sub.add_parser("flash-trace", help="Stage-2 timing recorder")
    trace.add_argument("--build", type=Path, help="Stage-2 build directory (default: build)")
    ops = trace.add_subparsers(dest="action", required=True)
    ops.add_parser("status")
    ops.add_parser("clock")
    ops.add_parser("start").add_argument("--profile", choices=PROFILES, required=True)
    ops.add_parser("stop").add_argument("--out", required=True, type=Path)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("files", type=Path, nargs="+")
    p.add_argument("--hz", type=float)
    p.add_argument("--calibration", type=Path, help="calibration JSON from flash-trace clock")
    p.add_argument("--expected-build-id", help="reject calibration from another build")
    p.add_argument("--size", nargs=2, type=int, metavar=("WIDTH", "HEIGHT"))
    p.add_argument("--min-area", type=int, default=MIN_MEASURABLE_AREA,
                   help="minimum inferred JPEG callback area in pixels")
    p.add_argument("--allow-unknown", action="store_true",
                   help="keep metrics when trace contains unknown event kinds")
    p.add_argument("--vd-ms", type=float, default=gap_grid.VD_MS,
                   help="hypothesis VD interval in ms (default: S5 59.94 Hz)")
    p.add_argument("--grid-tolerance-ms", type=float, default=gap_grid.GRID_TOLERANCE_MS,
                   help="tolerance for CDU gap grid scoring")
    p.add_argument("--events", action="store_true")
    args = p.parse_args(argv)
    calibration = json.loads(args.calibration.read_text(encoding="utf-8")) if args.calibration else None
    if calibration and calibration.get("stable") and not args.expected_build_id:
        p.error("stable calibration requires --expected-build-id from the capture build")
    groups = {}
    runs = []
    for f in args.files:
        r = analyze(f.read_bytes(), args.hz, tuple(args.size) if args.size else None,
                    calibration=calibration, expected_build_id=args.expected_build_id,
                    min_area=args.min_area, allow_unknown=args.allow_unknown,
                    vd_ms=args.vd_ms, grid_tolerance_ms=args.grid_tolerance_ms)
        if not args.events:
            r.pop("events")
        runs.append(dict(file=str(f), **r))
        if r["full_to_first_cdu"] is not None:
            k = r["profile"]
            groups.setdefault(k, []).append(r)
    summary = {k: dict(first_cdu=stats([r["full_to_first_cdu"] for r in group]),
                       cdu_gap=stats([g for r in group for g in r["cdu_gaps"]]))
               for k, group in groups.items()}
    print(json.dumps(dict(runs=runs, software_markers_only=summary), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
