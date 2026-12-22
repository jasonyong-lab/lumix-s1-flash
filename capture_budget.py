"""Estimate DC-S1 burst buffering and recording budgets with fixed rates."""

import argparse
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import json
import math
from pathlib import Path
import re
import subprocess
import sys


def nonnegative(text):
    try:
        value = Decimal(text)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError("expected a finite, nonnegative number") from error
    if not value.is_finite() or value < 0 or not math.isfinite(float(value)) or (value and not float(value)):
        raise argparse.ArgumentTypeError("expected a finite, nonnegative number")
    return Fraction(value) if value else Fraction(0)


def positive(text):
    value = nonnegative(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("expected a positive number")
    return value


def positive_count(text):
    value = positive(text)
    if value.denominator != 1:
        raise argparse.ArgumentTypeError("expected a positive whole number")
    return int(value)


def burst(args, parser):
    raw_or_jpeg = args.raw_mb is not None or args.jpeg_mb is not None
    if args.frame_mb is not None and raw_or_jpeg:
        parser.error("use --frame-mb or both --raw-mb and --jpeg-mb")
    frame = args.frame_mb
    if frame is None:
        if args.raw_mb is None or args.jpeg_mb is None:
            parser.error("use --frame-mb or both --raw-mb and --jpeg-mb")
        frame = args.raw_mb + args.jpeg_mb
    capacity = args.buffer_mb if args.buffer_mb is not None else args.buffer_frames * frame
    if capacity < frame:
        parser.error("the buffer must fit at least one frame")

    fps, write_rate = args.fps, args.card_write_mbs
    duration = args.duration_s
    nominal_shots = args.shots if duration is None else duration * fps // 1
    # Frame 1 arrives at 1/fps. Each subsequent full-speed arrival adds this
    # much to the queue after the card writes during the inter-frame interval.
    growth = frame - write_rate / fps
    fast_capacity = 1 + (capacity - frame) // growth if growth > 0 else nominal_shots
    fast_shots = min(nominal_shots, fast_capacity)
    fast_time = fast_shots / fps
    peak = frame + (fast_shots - 1) * max(0, growth) if fast_shots else Fraction(0)
    last_time = fast_time

    slow_shots = 0
    if nominal_shots > fast_shots:
        first_slow = fast_time + (peak + frame - capacity) / write_rate
        slow_interval = frame / write_rate
        if duration is None:
            slow_shots = args.shots - fast_shots
        elif duration >= first_slow:
            slow_shots = 1 + (duration - first_slow) // slow_interval
        if slow_shots:
            peak = capacity
            last_time = first_slow + (slow_shots - 1) * slow_interval

    stop_time = last_time if duration is None else duration
    pending = max(0, peak - (stop_time - last_time) * write_rate)
    shots = fast_shots + slow_shots
    total_mb = shots * frame
    return dict(status="SIMULATED", shots=shots, duration_s=stop_time, frame_mb=frame,
                full_speed_shots=fast_shots, full_speed_time_s=fast_time,
                steady_fps=min(fps, write_rate / frame), total_write_mb=total_mb,
                total_write_mib=total_mb * 10**6 / 2**20, buffer_capacity_mb=capacity,
                buffer_filled=peak == capacity, peak_buffer_mb=peak, pending_buffer_mb=pending,
                drain_time_s=pending / write_rate)


def lookup_mode(args, parser):
    script = Path(__file__).resolve().with_name("shooting_modes.py")
    command = [sys.executable, "-B", str(script), "--mode", args.s1_mode]
    for flag, value in (("--firmware", args.firmware), ("--region", args.region),
                        ("--system", args.system), ("--fps", args.s1_fps), ("--area", args.s1_area)):
        if value is not None:
            command.extend((flag, str(value)))
    if args.sfu2:
        command.append("--sfu2")
    try:
        run = subprocess.run(command, capture_output=True, text=True)
        if run.returncode:
            parser.exit(2 if run.returncode == 2 else 1,
                        run.stderr or "shooting_modes.py could not find the requested mode\n")
        rows = json.loads(run.stdout)["modes"]
        if len(rows) != 1:
            parser.exit(1, "expected one documented mode matching the recording conditions\n")
        return rows[0]
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"could not read shooting_modes.py output: {error}\n")


def record(args, parser):
    if (args.battery_wh is None) != (args.power_w is None):
        parser.error("--battery-wh and --power-w must be supplied together")

    video = args.video_mbps
    clip_limit = args.clip_limit_s
    clip_source = None if clip_limit is None else "argument"
    reason = None
    if args.s1_mode is not None:
        mode = lookup_mode(args, parser)
        try:
            video = positive(mode["mbps"])
        except argparse.ArgumentTypeError:
            parser.exit(1, "the selected mode has no fixed bitrate; supply --video-mbps\n")
        reason = mode["reason"]
        if clip_limit is None:
            match = re.search(r"(?<!\d)(15\s*分钟|29\s*分\s*59\s*秒)", reason)
            if match:
                clip_limit = 15 * 60 if match[1].startswith("15") else 29 * 60 + 59
                clip_source = "shooting_modes.py:reason"
    elif any((args.firmware, args.sfu2, args.region, args.system, args.s1_fps, args.s1_area)):
        parser.error("mode filters require --s1-mode")

    video_bytes_per_s = video * 10**6 / 8
    audio_bytes_per_s = args.audio_kbps * 1000 / 8
    total_bytes_per_s = (video_bytes_per_s + audio_bytes_per_s) * (1 + args.overhead_pct / 100)
    payload = video_bytes_per_s * args.duration_s
    space = None if args.card_free_gb is None else args.card_free_gb * 10**9 / total_bytes_per_s
    battery = None if args.battery_wh is None else args.battery_wh * 3600 / args.power_w
    limits = {key: value for key, value in (("space", space), ("battery", battery),
                                           ("clip_limit", clip_limit)) if value is not None}
    max_duration = min(limits.values(), default=None)
    bottlenecks = [key for key, value in limits.items() if value == max_duration]
    return dict(status="SIMULATED", duration_s=args.duration_s, s1_mode=args.s1_mode,
                mode_reason=reason, video_mbps=video, audio_kbps=args.audio_kbps,
                overhead_pct=args.overhead_pct, video_payload_bytes=payload,
                video_payload_gb=payload / 10**9, video_payload_gib=payload / 2**30,
                estimated_total_bytes=total_bytes_per_s * args.duration_s,
                space_limit_s=space, battery_limit_s=battery, clip_limit_s=clip_limit,
                clip_limit_source=clip_source, max_continuous_s=max_duration,
                bottleneck=next(iter(bottlenecks), None), bottlenecks=bottlenecks,
                thermal_status="NOT_RUN", vbr_status="NOT_RUN")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    burst_parser = commands.add_parser("burst", help="model a whole-frame queue and concurrent card writing")
    burst_parser.add_argument("--fps", type=positive, required=True)
    burst_parser.add_argument("--frame-mb", type=positive)
    burst_parser.add_argument("--raw-mb", type=positive)
    burst_parser.add_argument("--jpeg-mb", type=positive)
    buffer_group = burst_parser.add_mutually_exclusive_group(required=True)
    buffer_group.add_argument("--buffer-mb", type=positive)
    buffer_group.add_argument("--buffer-frames", type=positive_count)
    burst_parser.add_argument("--card-write-mbs", type=positive, required=True)
    stop = burst_parser.add_mutually_exclusive_group(required=True)
    stop.add_argument("--shots", type=positive_count)
    stop.add_argument("--duration-s", type=positive)
    burst_parser.set_defaults(calculate=burst, parser=burst_parser)

    record_parser = commands.add_parser("record", help="budget storage, power and clip duration")
    bitrate = record_parser.add_mutually_exclusive_group(required=True)
    bitrate.add_argument("--video-mbps", type=positive)
    bitrate.add_argument("--s1-mode")
    record_parser.add_argument("--firmware")
    record_parser.add_argument("--sfu2", action="store_true")
    record_parser.add_argument("--region")
    record_parser.add_argument("--system")
    record_parser.add_argument("--s1-fps", type=positive)
    record_parser.add_argument("--s1-area")
    record_parser.add_argument("--duration-s", type=positive, required=True)
    record_parser.add_argument("--audio-kbps", type=nonnegative, default=Fraction(1536))
    record_parser.add_argument("--overhead-pct", type=nonnegative, default=Fraction(2))
    record_parser.add_argument("--card-free-gb", type=nonnegative)
    record_parser.add_argument("--battery-wh", type=nonnegative)
    record_parser.add_argument("--power-w", type=positive)
    record_parser.add_argument("--clip-limit-s", type=positive)
    record_parser.set_defaults(calculate=record, parser=record_parser)
    args = parser.parse_args()

    result = args.calculate(args, args.parser)
    # Keep decimal inputs exact through frame counts and budget comparisons.
    try:
        for key, value in result.items():
            if isinstance(value, Fraction):
                result[key] = int(value) if value.denominator == 1 else float(value)
    except OverflowError:
        args.parser.error("the calculated budget exceeds the numeric output range")
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
