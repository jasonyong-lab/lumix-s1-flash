"""Compare aligned image samples or directories of extracted frames in 8-bit RGB."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from time import monotonic

import numpy as np
from PIL import Image, ImageOps


IDENTITY_LIMIT = 2.0
SWAP_MARGIN = 20.0
MODES = ("identity", "swap_rb")
RAW_SUFFIXES = {".raw", ".rgb", ".rgb24"}
IMAGE_SUFFIXES = {".bmp", ".jpeg", ".jpg", ".png", ".ppm", ".tif", ".tiff"} | RAW_SUFFIXES
COUNT_FIELDS = ("ran", "passed", "failed", "errors", "skipped", "expected_failures", "unexpected_successes")
EXIT_CODES = {"PASS": 0, "FAIL": 1, "ERROR": 2}


def _frames(path: Path) -> list[Path]:
    if path.is_dir():
        return sorted(file for file in path.iterdir() if file.is_file() and file.suffix.lower() in IMAGE_SUFFIXES)
    return [path]


def _read_rgb(path: Path, raw_size: tuple[int, int] | None) -> np.ndarray:
    if path.suffix.lower() in RAW_SUFFIXES:
        if raw_size is None:
            raise ValueError(f"{path}: headerless RGB24 requires --raw-size WIDTH HEIGHT")
        width, height = raw_size
        data = path.read_bytes()
        if len(data) != width * height * 3:
            raise ValueError(f"{path}: byte length does not match the RGB24 dimensions")
        return np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3)
    with Image.open(path) as image:
        return np.asarray(ImageOps.exif_transpose(image).convert("RGB"))


def _read_rois(path: Path) -> dict[str, list[int]]:
    rois = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rois, dict) or not rois:
        raise ValueError("ROI JSON must be a nonempty object mapping names to [x, y, width, height]")
    for name, box in rois.items():
        if (not name or not isinstance(box, list) or len(box) != 4
                or any(type(value) is not int for value in box)):
            raise ValueError(f"ROI {name!r} must have a name and four integer coordinates")
        x, y, width, height = box
        if min(x, y) < 0 or min(width, height) < 1:
            raise ValueError(f"ROI {name!r} must have a nonnegative origin and positive dimensions")
    return rois


def _dominance(rgb: np.ndarray, dominant: int) -> np.ndarray:
    return rgb[..., dominant] - np.maximum(rgb[..., 1], rgb[..., 2 - dominant])


def _check_patch(name: str, before: np.ndarray, after: np.ndarray, mode: str) -> dict:
    count = before.size // 3
    row = {"roi": name, "pixel_count": count, "status": "FAIL",
           "baseline_rgb_mean": None, "processed_rgb_mean": None}
    if not count:
        row["reason"] = "baseline has no pixels with the required channel dominance"
        return row
    baseline = before.reshape(-1, 3).mean(axis=0)
    processed = after.reshape(-1, 3).mean(axis=0)
    row.update(baseline_rgb_mean=baseline.tolist(), processed_rgb_mean=processed.tolist())
    if mode == "identity":
        delta = np.abs(processed - baseline)
        passed = bool(np.all(delta < IDENTITY_LIMIT))
        row.update(abs_rgb_mean_delta=delta.tolist(), exclusive_limit=IDENTITY_LIMIT)
    else:
        channel = 0 if name == "red" else 2
        baseline_margin = float(_dominance(baseline, channel))
        processed_margin = float(_dominance(processed, 2 - channel))
        passed = min(baseline_margin, processed_margin) >= SWAP_MARGIN
        row.update(baseline_dominance=baseline_margin, processed_dominance=processed_margin,
                   minimum_dominance=SWAP_MARGIN,
                   abs_rgb_mean_delta_from_swap=np.abs(processed - baseline[::-1]).tolist())
    row["status"] = "PASS" if passed else "FAIL"
    return row


def _compare_frames(baseline: Path, processed: Path, mode: str, rois: dict | None,
                    raw_size: tuple[int, int] | None) -> list[dict]:
    before = _read_rgb(baseline, raw_size)
    after = _read_rgb(processed, raw_size)
    if before.shape != after.shape:
        raise ValueError(f"image dimensions differ: {baseline} {before.shape[:2]} / {processed} {after.shape[:2]}")
    height, width = before.shape[:2]
    if mode == "identity" and rois is None:
        rois = {"image": [0, 0, width, height]}
    boxes = rois.items() if rois is not None else (("red", None), ("blue", None))
    signed = before.astype(np.int16) if rois is None else None
    rows = []
    for name, box in boxes:
        if box is None:
            mask = _dominance(signed, 0 if name == "red" else 2) >= SWAP_MARGIN
            reference, result = before[mask], after[mask]
        else:
            x, y, w, h = box
            if x + w > width or y + h > height:
                raise ValueError(f"ROI {name!r} lies outside {width}x{height} image {baseline}")
            reference, result = before[y:y+h, x:x+w], after[y:y+h, x:x+w]
        row = _check_patch(name, reference, result, mode)
        row.update(baseline=str(baseline), processed=str(processed), roi_xywh=box)
        rows.append(row)
    return rows


def verify_pixels(baseline: Path | str, processed: Path | str, *, mode: str,
                  roi_json: Path | str | None = None,
                  raw_size: tuple[int, int] | None = None) -> dict:
    """Return a gate-style receipt with one check per ROI and frame pair."""
    start = monotonic()
    baseline, processed = Path(baseline), Path(processed)
    checks = []
    try:
        if mode not in MODES:
            raise ValueError(f"unknown verification mode: {mode}")
        if raw_size is not None and (len(raw_size) != 2 or any(type(v) is not int or v < 1 for v in raw_size)):
            raise ValueError("raw dimensions must be two positive integers")
        rois = _read_rois(Path(roi_json)) if roi_json is not None else None
        if mode == "swap_rb" and rois is not None:
            if not {"red", "blue"} <= rois.keys():
                raise ValueError("swap_rb ROI JSON requires red and blue patches")
            rois = {name: rois[name] for name in ("red", "blue")}
        if baseline.is_dir() != processed.is_dir():
            raise ValueError("provide two images or two extracted-frame directories")
        bases, results = _frames(baseline), _frames(processed)
        if not bases or len(bases) != len(results):
            raise ValueError(f"frame counts must match and be nonzero (baseline={len(bases)}, processed={len(results)})")
        for base, result in zip(bases, results):
            checks.extend(_compare_frames(base, result, mode, rois, raw_size))
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        checks.append({"status": "ERROR", "error": str(error)})

    counts = dict.fromkeys(COUNT_FIELDS, 0)
    counts.update(ran=len(checks), passed=sum(c["status"] == "PASS" for c in checks),
                  failed=sum(c["status"] == "FAIL" for c in checks),
                  errors=sum(c["status"] == "ERROR" for c in checks))
    status = "ERROR" if counts["errors"] else "FAIL" if counts["failed"] else "PASS"
    elapsed = monotonic() - start
    suite = {"suite": "lut_pixel_verifier", "status": status, "exit_code": EXIT_CODES[status],
             "elapsed_s": elapsed, "seconds": elapsed, "checks": checks, **counts}
    return {"status": status, "python": sys.executable, "worktree": str(Path(__file__).resolve().parents[2]),
            "suites": [suite], "suite_count": 1, "totals": counts, "unmatched_filters": [],
            "mode": mode, "baseline": str(baseline), "processed": str(processed),
            "roi_json": str(roi_json) if roi_json is not None else None,
            "raw_size": list(raw_size) if raw_size is not None else None}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--processed", required=True, type=Path)
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--roi-json", type=Path, help="named [x, y, width, height] rectangles")
    parser.add_argument("--raw-size", nargs=2, type=int, metavar=("WIDTH", "HEIGHT"))
    parser.add_argument("--report", type=Path, help="write the JSON receipt to a file instead of stdout")
    args = parser.parse_args(argv)
    if args.report:
        try:
            if args.report.exists():
                inputs = _frames(args.baseline) + _frames(args.processed)
                if args.roi_json:
                    inputs.append(args.roi_json)
                if any(path.exists() and args.report.samefile(path) for path in inputs):
                    raise ValueError("choose a report path separate from the input files")
        except (OSError, ValueError) as error:
            parser.exit(2, f"{error}\n")
    raw_size = tuple(args.raw_size) if args.raw_size else None
    receipt = verify_pixels(args.baseline, args.processed, mode=args.mode, roi_json=args.roi_json, raw_size=raw_size)
    receipt["suites"][0]["command"] = [sys.executable, str(Path(__file__).resolve()), *argv]
    report = json.dumps(receipt, indent=2, ensure_ascii=False, allow_nan=False)
    if args.report:
        try:
            args.report.write_text(report + "\n", encoding="utf-8")
        except OSError as error:
            parser.exit(2, f"{error}\n")
    else:
        print(report)
    return EXIT_CODES[receipt["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
