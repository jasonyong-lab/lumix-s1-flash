"""Generate synthetic calibration targets and measure local images, video, and timestamps."""

import argparse
from collections import Counter
from contextlib import contextmanager
from fractions import Fraction
import json
import math
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}


class ParameterError(ValueError):
    """An invalid command-line argument."""


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ParameterError(message)


def fps_value(value):
    try:
        rate = float(Fraction(value))
    except (ValueError, ZeroDivisionError, OverflowError) as error:
        raise argparse.ArgumentTypeError("FPS must be a positive number or fraction") from error
    if not math.isfinite(rate) or rate <= 0:
        raise argparse.ArgumentTypeError("FPS must be positive and finite")
    return rate


def size_value(value):
    if not re.fullmatch(r"[1-9][0-9]*[xX][1-9][0-9]*", value):
        raise argparse.ArgumentTypeError("size must be WIDTHxHEIGHT")
    return tuple(map(int, value.lower().split("x")))


def numeric_option(value, name, *, allow_zero=False):
    if not math.isfinite(value) or (value < 0 if allow_zero else value <= 0):
        requirement = "nonnegative" if allow_zero else "positive"
        raise ParameterError(f"{name} must be {requirement} and finite")


def gray_image(path):
    with Image.open(path) as image:
        return image.convert("L")


def frame_sort_key(path):
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", path.name)]


@contextmanager
def media_frames(source):
    if source.is_dir():
        paths = sorted(
            (path for path in source.iterdir() if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES),
            key=lambda path: (frame_sort_key(path), path.name),
        )
        if not paths:
            raise ValueError("no supported images in the input directory")
        yield paths, None
        return
    if not source.is_file():
        raise FileNotFoundError(f"input file does not exist: {source}")
    if source.suffix.lower() in IMAGE_SUFFIXES:
        yield [source], None
        return

    with TemporaryDirectory(prefix="calib-video-") as folder:
        decoded = Path(folder)
        with (decoded / "ffmpeg.log").open("w+b") as log:
            run = subprocess.run(
                ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-noautorotate", "-i",
                 str(source.resolve()), "-map", "0:V:0", "-vf", "showinfo=checksum=0",
                 "-fps_mode", "passthrough", "-start_number", "0", "-threads", "1",
                 str(decoded / "%09d.png")],
                stdout=subprocess.DEVNULL, stderr=log,
            )
            if run.returncode:
                log.seek(max(0, log.tell() - 4096))
                raise ValueError("ffmpeg could not decode video: " + log.read().decode(errors="replace").strip())
            log.seek(0)
            rate = None
            for line in log:
                match = re.search(rb"config in .*frame_rate: ([1-9]\d*/[1-9]\d*)", line)
                if match:
                    rate = float(Fraction(match[1].decode()))
                    break
        paths = sorted(decoded.glob("*.png"))
        if not paths:
            raise ValueError("video contains no decoded frames")
        yield paths, rate


def rolling_demo(args):
    width, height = args.size
    if width < 5 or height < 3 or args.count < 2:
        raise ParameterError("rolling-shutter demo requires at least 5x3 pixels and two frames")
    numeric_option(args.readout_ms, "readout-ms", allow_zero=True)
    speed = args.speed_px_per_frame
    numeric_option(abs(speed), "absolute speed-px-per-frame")
    displacement = speed * (args.count - 1)
    skew = speed * args.fps * (args.readout_ms / 1000)
    if not math.isfinite(displacement) or not math.isfinite(skew) or abs(displacement) + abs(skew) > width - 4:
        raise ParameterError("line would leave the image; increase width or reduce speed, readout, or count")

    args.out.mkdir(parents=True, exist_ok=True)
    controls = (("rolling", skew, args.readout_ms), ("global", 0.0, 0.0))
    groups, outputs = {}, []
    for name, tilt, readout in controls:
        group = dict(readout_ms=readout, slope_px_per_row=tilt / (height - 1))
        if args.format != "mov":
            group["png_dir"] = str(args.out / name)
            outputs.append(args.out / name)
        if args.format != "png":
            group["video"] = str(args.out / f"{name}.mov")
            outputs.append(args.out / f"{name}.mov")
        groups[name] = group
    for path in outputs:
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"output already exists: {path}")

    rows = np.arange(height)
    with TemporaryDirectory(prefix=".calib-rolling-", dir=args.out) as folder:
        staging = Path(folder)
        for name, tilt, _ in controls:
            png_dir = staging / name
            png_dir.mkdir()
            for index in range(args.count):
                centers = ((width - 1 - displacement - tilt) / 2
                           + index * speed + rows * tilt / (height - 1))
                left = np.floor(centers).astype(int)
                right_weight = np.rint(255 * (centers - left)).astype(np.uint8)
                pixels = np.zeros((height, width), dtype=np.uint8)
                pixels[rows, left] = 255 - right_weight
                pixels[rows, left + 1] = right_weight
                Image.fromarray(pixels).save(png_dir / f"frame_{index:06d}.png")
            if args.format != "png":
                subprocess.run(
                    ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y", "-framerate",
                     str(args.fps), "-i", str(png_dir.resolve() / "frame_%06d.png"),
                     "-c:v", "png", "-pix_fmt", "rgb24", "-threads", "1",
                     str((staging / f"{name}.mov").resolve())],
                    capture_output=True, text=True, check=True,
                )
        for path in outputs:
            (staging / path.name).rename(path)
    return dict(fps=args.fps, speed_px_per_frame=speed, count=args.count, size=args.size, groups=groups)


def line_fit(image):
    height, width = image.shape
    if height < 3 or width < 3:
        raise ValueError("line analysis requires at least 3x3 pixels")
    contrast = image - np.median(image, axis=1, keepdims=True)
    if np.median(-contrast.min(axis=1)) > np.median(contrast.max(axis=1)):
        contrast = -contrast
    peaks = contrast.argmax(axis=1)
    rows = np.arange(height)
    columns = np.arange(width)
    background = contrast <= 0
    left = np.max(np.where(background & (columns < peaks[:, None]), columns, -1), axis=1)
    right = np.min(np.where(background & (columns > peaks[:, None]), columns, width), axis=1)
    valid = (contrast[rows, peaks] >= 8) & (left >= 0) & (right < width)
    if np.count_nonzero(valid) < max(3, math.ceil(height / 2)):
        raise ValueError("a high-contrast line must be visible inside at least half the rows")

    rows = rows[valid]
    centers = []
    for row in rows:
        start, stop = left[row] + 1, right[row]
        weights = contrast[row, start:stop]
        centers.append(np.dot(columns[start:stop], weights) / weights.sum())
    centers = np.asarray(centers)

    centered_rows = rows - rows.mean()
    centered_x = centers - centers[0]
    centered_x -= centered_x.mean()
    slope = float(np.dot(centered_rows, centered_x) / np.dot(centered_rows, centered_rows))
    center_x = float(centers.mean() + slope * ((height - 1) / 2 - rows.mean()))
    residuals = centered_x - slope * centered_rows
    return slope, center_x, float(residuals @ residuals), float(centered_x @ centered_x), len(rows)


def r_squared(residual, total):
    return 1.0 - residual / total if total > 0 else 1.0


def rolling_analyze(args):
    speed = args.speed_px_per_frame
    if speed is not None:
        numeric_option(abs(speed), "absolute speed-px-per-frame")
    with media_frames(args.input) as (paths, video_fps):
        fps = args.fps if args.fps is not None else video_fps
        if fps is None:
            raise ParameterError("--fps is required for images or video without a nominal frame rate")
        fits = []
        dimensions = None
        for path in paths:
            image = gray_image(path)
            if dimensions is not None and image.size != dimensions:
                raise ValueError("all frames must have the same dimensions")
            dimensions = image.size
            fits.append(line_fit(np.asarray(image)))

    slopes, centers, residuals, totals, row_counts = map(np.asarray, zip(*fits))
    if speed is None:
        if len(fits) < 2:
            raise ParameterError("--speed-px-per-frame is required for a single frame")
        indices = np.arange(len(fits)) - (len(fits) - 1) / 2
        speed = float((indices @ (centers - centers.mean())) / (indices @ indices))
        if abs(speed) < 1e-9:
            raise ValueError("the input frames have no measurable horizontal motion; supply a measured speed")

    height = dimensions[1]
    slope = float(np.average(slopes, weights=row_counts))
    velocity = speed * fps
    if not math.isfinite(velocity) or velocity == 0:
        raise ParameterError("speed and FPS must yield a finite nonzero pixel velocity")
    row_time_s = slope / velocity if slope else 0.0
    frames = [
        dict(index=i, slope_px_per_row=m, center_x_px=center, r_squared=r_squared(sse, sst), rows_used=n)
        for i, (m, center, sse, sst, n) in enumerate(fits)
    ]
    return dict(fps=fps, speed_px_per_frame=speed, slope_px_per_row=slope,
                estimated_readout_ms=1000 * (height - 1) * row_time_s, row_time_us=1e6 * row_time_s,
                r_squared=r_squared(float(residuals.sum()), float(totals.sum())), frames=frames)


def focus_demo(args):
    width, height = args.size
    if width < 8 or height < 8 or args.count < 3:
        raise ParameterError("focus-sweep demo requires at least 8x8 pixels and three frames")
    args.out.mkdir(parents=True, exist_ok=True)
    if any(args.out.glob("frame_*.png")):
        raise ValueError(f"frame output directory already contains a sequence: {args.out}")
    target = Image.new("L", args.size)
    target.paste(255, (width // 2, 0, width, height))
    best = args.count // 2
    frames = []
    with TemporaryDirectory(prefix=".calib-focus-", dir=args.out) as folder:
        staging = Path(folder)
        for index in range(args.count):
            sigma = 1.5 * abs(index - best)
            name = f"frame_{index:06d}.png"
            target.filter(ImageFilter.GaussianBlur(sigma)).save(staging / name)
            frames.append(dict(index=index, sigma=sigma, file=str(args.out / name)))
        for path in sorted(staging.iterdir()):
            path.rename(args.out / path.name)
    return dict(size=args.size, best_frame=best, frames=frames)


def focus_metrics(image):
    middle = image[1:-1, 1:-1]
    left, right = image[1:-1, :-2], image[1:-1, 2:]
    top, bottom = image[:-2, 1:-1], image[2:, 1:-1]
    tl, tr = image[:-2, :-2], image[:-2, 2:]
    bl, br = image[2:, :-2], image[2:, 2:]
    gx = tr + 2 * right + br - tl - 2 * left - bl
    gy = bl + 2 * bottom + br - tl - 2 * top - tr
    return dict(tenengrad=float(np.mean(gx ** 2 + gy ** 2)),
                laplacian_variance=float(np.var(left + right + top + bottom - 4 * middle)))


def focus_analyze(args):
    roi = args.roi
    if roi is not None and (min(roi[:2]) < 0 or min(roi[2:]) < 3):
        raise ParameterError("ROI requires nonnegative X/Y and width/height of at least three")
    with media_frames(args.input) as (paths, _):
        frames = []
        dimensions = None
        for index, path in enumerate(paths):
            image = gray_image(path)
            width, height = image.size
            if dimensions is not None and image.size != dimensions:
                raise ValueError("all frames must have the same dimensions")
            dimensions = image.size
            if roi is None:
                roi = (width // 4, height // 4, width - 2 * (width // 4), height - 2 * (height // 4))
            x, y, w, h = roi
            if w < 3 or h < 3 or x + w > width or y + h > height:
                raise ValueError("ROI must fit in each frame and contain at least 3x3 pixels")
            patch = image.crop((x, y, x + w, y + h))
            frames.append(dict(index=index, **focus_metrics(np.asarray(patch, dtype=np.float64))))
    best = max(frames, key=lambda frame: frame["tenengrad"])
    return dict(roi=roi, ranking_metric="tenengrad", frames=frames, best_frame=best["index"])


def target_measurement(image):
    mask = np.asarray(image.convert("L")) < 128
    rows = np.flatnonzero(mask.any(axis=1))
    cols = np.flatnonzero(mask.any(axis=0))
    if len(rows) < 2 or len(cols) < 2:
        raise ValueError("no dark target with a measurable width and height")
    if rows[0] == 0 or rows[-1] == image.height - 1 or cols[0] == 0 or cols[-1] == image.width - 1:
        raise ValueError("dark target touches the image border")
    width, height = int(cols[-1] - cols[0] + 1), int(rows[-1] - rows[0] + 1)
    aspect_ratio = width / height
    return dict(width_px=width, height_px=height, aspect_ratio=aspect_ratio,
                relative_error=abs(aspect_ratio - 1.0))


def scaled_width(width, factor):
    result = width * factor
    if not math.isfinite(result) or result >= 2 ** 31 or result < 1.5:
        raise ParameterError("factor yields an unsupported output width")
    return round(result)


def desqueeze_demo(args):
    numeric_option(args.factor, "factor")
    width, height = args.size
    if args.factor < 1 or width * 3 != height * 4 or height < 12:
        raise ParameterError("desqueeze demo requires a 4:3 size with height at least 12 and factor >= 1")
    wide = scaled_width(width, args.factor)
    chart = Image.new("L", (wide, height), 255)
    draw = ImageDraw.Draw(chart)
    spacing = max(4, height // 12)
    for x in range(spacing, wide, spacing):
        draw.line((x, 0, x, height - 1), fill=204)
    for y in range(spacing, height, spacing):
        draw.line((0, y, wide - 1, y), fill=204)
    diameter = height * 2 // 3
    x, y = (wide - diameter) // 2, (height - diameter) // 2
    draw.ellipse((x, y, x + diameter - 1, y + diameter - 1), fill=0)
    squeezed = chart.resize(args.size, Image.Resampling.LANCZOS)
    before = target_measurement(squeezed)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    squeezed.save(args.out)
    return dict(file=str(args.out), size=args.size, factor=args.factor, before=before)


def desqueeze_verify(args):
    numeric_option(args.factor, "factor")
    numeric_option(args.tolerance, "tolerance", allow_zero=True)
    with Image.open(args.input) as image:
        squeezed = image.convert("RGB")
    before = target_measurement(squeezed)
    width = scaled_width(squeezed.width, args.factor)
    restored = squeezed.resize((width, squeezed.height), Image.Resampling.LANCZOS)
    after = target_measurement(restored)
    mismatches = []
    if after["relative_error"] > args.tolerance:
        mismatches.append(dict(field="aspect_ratio", expected=1.0, actual=after["aspect_ratio"]))
    result = dict(factor=args.factor, tolerance=args.tolerance,
                  before=before, after=after, mismatches=mismatches)
    if args.out is not None:
        if args.out.resolve() == args.input.resolve():
            raise ParameterError("comparison output must differ from input")
        panel = Image.new("RGB", (squeezed.width + restored.width, squeezed.height))
        panel.paste(squeezed, (0, 0))
        panel.paste(restored, (squeezed.width, 0))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        panel.save(args.out)
        result["comparison"] = str(args.out)
    return result


def sequence_number(value, name, *, allow_zero=False):
    if type(value) not in (int, float) or not math.isfinite(value) or (not allow_zero and value <= 0):
        raise ValueError(f"invalid {name}")
    if allow_zero and value < 0:
        raise ValueError(f"invalid {name}")
    return float(value)


def check_sequence(data, tolerance):
    if not isinstance(data, dict) or not isinstance(data.get("frames"), list):
        raise ValueError("expected an object containing a frames array")
    count = data.get("count")
    if type(count) is not int or count < 1:
        raise ValueError("count must be a positive integer")
    interval = sequence_number(data.get("interval_s"), "interval_s")
    default_exposure = sequence_number(data.get("exposure_s"), "exposure_s", allow_zero=True)
    indices, times, exposures = [], [], []
    for frame in data["frames"]:
        if not isinstance(frame, dict) or type(frame.get("index")) is not int:
            raise ValueError("each frame requires an integer index")
        indices.append(frame["index"])
        timestamp = frame.get("timestamp_s")
        if type(timestamp) not in (int, float) or not math.isfinite(timestamp):
            raise ValueError("each frame requires a finite timestamp_s")
        times.append(float(timestamp))
        exposures.append(sequence_number(frame.get("exposure_s", default_exposure),
                                         "frame exposure_s", allow_zero=True))

    index_counts = Counter(indices)
    missing = [index for index in range(count) if index not in index_counts]
    out_of_range = sorted(index for index in index_counts if not 0 <= index < count)
    duplicates = sorted(index for index, frequency in index_counts.items() if frequency > 1)
    duplicate_times = sorted(time for time, frequency in Counter(times).items() if frequency > 1)
    index_monotonic = all(a < b for a, b in zip(indices, indices[1:]))
    timestamp_monotonic = all(a < b for a, b in zip(times, times[1:]))
    expected_span = (count - 1) * interval
    span = times[-1] - times[0] if times else None
    span_matches = span is not None and math.isclose(span, expected_span, rel_tol=0, abs_tol=tolerance)
    default_conflict = default_exposure >= interval
    conflicts = [
        dict(position=position, index=index, exposure_s=exposure)
        for position, (index, exposure) in enumerate(zip(indices, exposures))
        if exposure >= interval
    ]
    gap_mismatches = []
    for first, second, start, end in zip(indices, indices[1:], times, times[1:]):
        if 0 <= first < second < count:
            expected = (second - first) * interval
            if not math.isclose(end - start, expected, rel_tol=0, abs_tol=tolerance):
                gap_mismatches.append(dict(first_index=first, last_index=second,
                                           expected_s=expected, actual_s=end - start))
    comparisons = [
        ("frame_count", count, len(indices)),
        ("missing_indices", [], missing),
        ("out_of_range_indices", [], out_of_range),
        ("duplicate_indices", [], duplicates),
        ("duplicate_timestamps_s", [], duplicate_times),
        ("index_monotonic", True, index_monotonic),
        ("timestamp_monotonic", True, timestamp_monotonic),
        ("default_exposure_conflict", False, default_conflict),
        ("exposure_conflicts", [], conflicts),
        ("timestamp_gap_mismatches", [], gap_mismatches),
    ]
    mismatches = [
        dict(field=field, expected=expected, actual=actual)
        for field, expected, actual in comparisons if expected != actual
    ]
    if not span_matches:
        mismatches.append(dict(field="span_s", expected=expected_span, actual=span))
    return dict(count=count, actual_count=len(indices), interval_s=interval, exposure_s=default_exposure,
                tolerance_s=tolerance, missing_indices=missing, duplicate_indices=duplicates,
                out_of_range_indices=out_of_range, duplicate_timestamps_s=duplicate_times,
                index_monotonic=index_monotonic, timestamp_monotonic=timestamp_monotonic,
                monotonic=index_monotonic and timestamp_monotonic,
                span_s=span, expected_span_s=expected_span, span_matches=span_matches,
                first_timestamp_s=times[0] if times else None, last_timestamp_s=times[-1] if times else None,
                default_exposure_conflict=default_conflict, exposure_conflicts=conflicts,
                timestamp_gap_mismatches=gap_mismatches, mismatches=mismatches)


def sequence_demo(args):
    numeric_option(args.interval_s, "interval-s")
    numeric_option(args.exposure_s, "exposure-s", allow_zero=True)
    if args.count < 1 or not math.isfinite(args.start_s):
        raise ParameterError("count must be positive and start-s must be finite")
    frames = [
        dict(index=index, timestamp_s=args.start_s + index * args.interval_s)
        for index in range(args.count)
    ]
    data = dict(count=args.count, interval_s=args.interval_s, exposure_s=args.exposure_s, frames=frames)
    result = check_sequence(data, args.tolerance_s)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return dict(file=str(args.out), frames=frames, **result)


def sequence_check(args):
    data = json.loads(args.input.read_text(encoding="utf-8"))
    return dict(file=str(args.input), **check_sequence(data, args.tolerance_s))


def build_parser():
    parser = JsonArgumentParser(
        description=__doc__,
        epilog="Actions can also be selected with --mode ACTION, e.g. rolling-shutter --mode analyze.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    rolling = commands.add_parser("rolling-shutter", help="measure line skew across sensor rows")
    actions = rolling.add_subparsers(dest="action", required=True)
    demo = actions.add_parser("demo", help="generate rolling and global-shutter control sequences")
    demo.set_defaults(handler=rolling_demo)
    demo.add_argument("--out", type=Path, required=True, help="output directory")
    demo.add_argument("--format", choices=("png", "mov", "both"), default="both")
    demo.add_argument("--size", type=size_value, default=(256, 128))
    demo.add_argument("--count", "--frames", type=int, default=8)
    demo.add_argument("--fps", type=fps_value, default=30.0)
    demo.add_argument("--speed-px-per-frame", "--speed", type=float, default=12.0)
    demo.add_argument("--readout-ms", type=float, default=18.0, help="first-to-last row readout time")
    analyze = actions.add_parser(
        "analyze", help="fit a single isolated bright or dark line",
        description="Measure a horizontally moving, isolated bright or dark line at constant speed and FPS.",
    )
    analyze.set_defaults(handler=rolling_analyze)
    analyze.add_argument("input", type=Path, help="image, image directory, or video")
    analyze.add_argument("--fps", type=fps_value, help="required for images, optional video override")
    analyze.add_argument("--speed-px-per-frame", "--speed", type=float,
                         help="signed motion (+right), estimated from consecutive frames if omitted")

    focus = commands.add_parser("focus-sweep", help="score edge sharpness in a fixed ROI")
    actions = focus.add_subparsers(dest="action", required=True)
    demo = actions.add_parser("demo", help="generate an edge chart at several blur radii")
    demo.set_defaults(handler=focus_demo)
    demo.add_argument("--out", type=Path, required=True, help="output directory")
    demo.add_argument("--size", type=size_value, default=(256, 128))
    demo.add_argument("--count", "--frames", type=int, default=9)
    analyze = actions.add_parser("analyze", help="rank frames by mean squared Sobel gradient")
    analyze.set_defaults(handler=focus_analyze)
    analyze.add_argument("input", type=Path, help="image, image directory, or video")
    analyze.add_argument("--roi", nargs=4, type=int, metavar=("X", "Y", "W", "H"),
                         help="fixed rectangle, defaults to the central half in each dimension")

    desqueeze = commands.add_parser("desqueeze", help="measure a circular target before and after resizing")
    actions = desqueeze.add_subparsers(dest="action", required=True)
    demo = actions.add_parser("demo", help="generate a horizontally squeezed 4:3 chart")
    demo.set_defaults(handler=desqueeze_demo)
    demo.add_argument("--out", type=Path, required=True, help="output image, e.g. chart.png")
    demo.add_argument("--factor", type=float, default=1.5)
    demo.add_argument("--size", type=size_value, default=(416, 312))
    verify = actions.add_parser("verify", help="measure the bounding box of an isolated dark target")
    verify.set_defaults(handler=desqueeze_verify)
    verify.add_argument("input", type=Path)
    verify.add_argument("--factor", type=float, required=True)
    verify.add_argument("--tolerance", type=float, default=0.025, help="maximum relative aspect-ratio error")
    verify.add_argument("--out", type=Path, help="optional side-by-side comparison PNG")

    sequence = commands.add_parser("sequence", help="verify zero-based frame indices and exposure start times")
    actions = sequence.add_subparsers(dest="action", required=True)
    demo = actions.add_parser("demo", help="generate and check a sequence JSON file")
    demo.set_defaults(handler=sequence_demo)
    demo.add_argument("--out", type=Path, required=True, help="output JSON")
    demo.add_argument("--count", type=int, default=6)
    demo.add_argument("--interval-s", type=float, default=2.0)
    demo.add_argument("--exposure-s", type=float, default=0.5)
    demo.add_argument("--start-s", type=float, default=0.0)
    check = actions.add_parser("check", help="check count, interval_s, exposure_s and frames with index/timestamp_s")
    check.set_defaults(handler=sequence_check)
    check.add_argument("input", type=Path, help="input JSON")
    for action in (demo, check):
        action.add_argument("--tolerance-s", type=float, default=1e-6, help="absolute timing tolerance")
    return parser


def normalize_mode(argv):
    for index, token in enumerate(argv[1:], start=1):
        if token == "--":
            break
        if token == "--mode" and index + 1 < len(argv):
            return [argv[0], argv[index + 1], *argv[1:index], *argv[index + 2:]]
        if token.startswith("--mode="):
            return [argv[0], token.split("=", 1)[1], *argv[1:index], *argv[index + 1:]]
    return argv


def main(argv=None):
    argv = normalize_mode(list(sys.argv[1:] if argv is None else argv))
    status = "SIMULATED" if argv[1:2] == ["demo"] else "OFFLINE_VERIFIED"
    try:
        args = build_parser().parse_args(argv)
        if args.command == "sequence":
            numeric_option(args.tolerance_s, "tolerance-s", allow_zero=True)
        result = args.handler(args)
        output = json.dumps(dict(status=status, **result), indent=2, ensure_ascii=False, allow_nan=False)
        code = 1 if result.get("mismatches") else 0
    except ParameterError as error:
        output, code = json.dumps(dict(status=status, error=str(error))), 2
    except subprocess.CalledProcessError as error:
        output, code = json.dumps(dict(status=status, error=error.stderr.strip() or str(error))), 1
    except (OSError, ValueError, OverflowError, Image.DecompressionBombError) as error:
        output, code = json.dumps(dict(status=status, error=str(error))), 1
    print(output)
    return code


if __name__ == "__main__":
    sys.exit(main())
