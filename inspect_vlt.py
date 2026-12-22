"""Check a Panasonic VariCam Rev.1.0 VLT and its DC-S1 import filename."""

import argparse
import json
from itertools import product
from pathlib import Path
import re


GRID_SIZE = 17
RGB = re.compile(r" *([0-9]+) +([0-9]+) +([0-9]+) *")


def inspect_vlt(path: Path, grid: list | None = None) -> dict:
    with path.open(encoding="ascii") as stream:
        if stream.readline().rstrip("\n") != "# panasonic vlt file version 1.0":
            raise ValueError("line 1: expected Panasonic VLT version 1.0")
        source = re.fullmatch(r'# source vlt file "([^"]*)"', stream.readline().rstrip("\n"))
        if source is None or not source[1].isprintable():
            raise ValueError("line 2: expected a quoted source VLT name (may be empty)")
        if stream.readline().rstrip("\n") != f"LUT_3D_SIZE {GRID_SIZE}":
            raise ValueError(f"line 3: expected LUT_3D_SIZE {GRID_SIZE}")
        if stream.readline() != "\n":
            raise ValueError("line 4: expected a blank line")

        count = 0
        min_value, max_value = 4095, 0
        for line_number, line in enumerate(stream, start=5):
            if count == GRID_SIZE ** 3:
                raise ValueError(f"line {line_number}: extra data after {count} RGB rows")
            match = RGB.fullmatch(line.rstrip("\n"))
            if match is None:
                raise ValueError(f"line {line_number}: expected three unsigned integers separated by spaces")
            rgb = tuple(map(int, match.groups()))
            if max(rgb) > 4095:
                raise ValueError(f"line {line_number}: RGB values must be in 0..4095")
            min_value = min(min_value, *rgb)
            max_value = max(max_value, *rgb)
            if grid is not None:
                grid.append(rgb)
            count += 1
        if count != GRID_SIZE ** 3:
            raise ValueError(f"expected {GRID_SIZE ** 3} RGB rows, found {count}")

    return {
        "filename": path.name,
        "s1_filename_ok": bool(re.fullmatch(r"[A-Za-z0-9]{1,8}", path.stem)),
        "grid_size": GRID_SIZE,
        "rgb_rows": count,
        "min_value": min_value,
        "max_value": max_value,
    }


def sample_rgb(grid, rgb):
    """Trilinear reference on the documented 0, 256, ..., 3840, 4095 input lattice."""
    axes = []
    for code in rgb:
        lo = min(int(code // 256), 15)
        weight = (code - lo * 256) / (255 if lo == 15 else 256)
        axes.append(((lo, 1 - weight), (lo + 1, weight)))
    result = [0.0] * 3
    for (r, wr), (g, wg), (b, wb) in product(*axes):
        node = grid[(b * GRID_SIZE + g) * GRID_SIZE + r]
        for i in range(3):
            result[i] += node[i] * wr * wg * wb
    return [round(v, 4) for v in result]


def write_chart(path, grid):
    # Upper row is the supplied VLT input code, lower row is the sampled output.
    patches = [(v, v, v) for v in (0, 512, 1024, 2048, 3072, 4095)]
    patches += [(4095, 0, 0), (0, 4095, 0), (0, 0, 4095), (2048, 1024, 512)]
    with path.open("wb") as out:
        out.write(f"P6\n{len(patches) * 40} 80\n255\n".encode("ascii"))
        for row in (patches, [sample_rgb(grid, v) for v in patches]):
            stripe = b"".join(bytes(round(v * 255 / 4095) for v in rgb) * 40 for rgb in row)
            out.write(stripe * 40)


def write_cube(path, grid):
    # CUBE uses uniform normalized knots. The final VLT interval has width 255.
    knots = [i * 4095 / (GRID_SIZE - 1) for i in range(GRID_SIZE)]
    with path.open("w", encoding="ascii", newline="\n") as out:
        out.write(f"LUT_3D_SIZE {GRID_SIZE}\n")
        for b, g, r in product(knots, repeat=3):
            rgb = sample_rgb(grid, (r, g, b))
            out.write(" ".join(f"{v / 4095:.9f}" for v in rgb) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lut", type=Path, help="Local .vlt file or directory for batch checking")
    parser.add_argument("--probe", nargs=3, type=int, metavar=("R", "G", "B"), help="12-bit input codes")
    parser.add_argument("--chart", type=Path, help="write a before/after code-value patch chart (.ppm)")
    parser.add_argument("--cube", type=Path, help="write a desktop normalized 17-point 3D .cube")
    args = parser.parse_args()
    path = args.lut
    if path.is_dir():
        if args.chart or args.cube or args.probe:
            parser.error("choose one VLT for preview or conversion")
        try:
            files = sorted(f for f in path.iterdir() if f.is_file() and f.suffix.lower() == ".vlt")
        except OSError as error:
            parser.exit(1, f"{error}\n")
        reports = []
        for file in files:
            try:
                reports.append(inspect_vlt(file))
            except (OSError, ValueError) as error:
                reports.append({"filename": file.name, "error": str(error)})
        passed = sum(r.get("s1_filename_ok", False) for r in reports)
        print(json.dumps({"files": reports, "total": len(files), "passed": passed}, ensure_ascii=False, indent=2))
        if not files or passed != len(files):
            parser.exit(1, f"{passed}/{len(files)} VLT files ready by content and filename\n")
        return
    if path.suffix.lower() != ".vlt":
        parser.error("expected a .vlt file")
    if args.probe and any(v < 0 or v > 4095 for v in args.probe):
        parser.error("probe channels must be in 0..4095")
    if args.chart and args.chart.suffix.lower() != ".ppm":
        parser.error("choose a separate .ppm output")
    if args.cube and args.cube.suffix.lower() != ".cube":
        parser.error("choose a separate .cube output")
    try:
        if any(out and out.exists() and out.samefile(path) for out in (args.chart, args.cube)):
            parser.error("choose an output separate from the source VLT")
        grid = [] if args.probe or args.chart or args.cube else None
        report = inspect_vlt(path, grid)
        if args.probe:
            report["input_rgb"] = args.probe
            report["output_rgb"] = sample_rgb(grid, args.probe)
        if args.chart:
            write_chart(args.chart, grid)
            report["chart"] = str(args.chart)
        if args.cube:
            write_cube(args.cube, grid)
            report["cube"] = str(args.cube)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report["s1_filename_ok"] and grid is None:
        parser.exit(1, "DC-S1 expects 1 to 8 ASCII letters or digits before .vlt\n")


if __name__ == "__main__":
    main()
