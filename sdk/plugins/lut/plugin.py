"""Replay the even-coordinate selection in AVIO_ReadLUTFile."""
from itertools import product
import math
import re

from sdk.host.input import UNKNOWN

CLAMP = 4032
CHANNELS = "RGB"
INTEGER = re.compile(r"[+-]?[0-9]{1,10}")


def vlt_grid(text):
    """Read the integer-grid VLT subset used for offline comparison."""
    lines = [line for raw in text.splitlines() if (line := raw.partition("#")[0].strip())]
    if not lines:
        raise ValueError("missing VLT size")
    header = lines[0].split()
    if len(header) != 2 or header[0] != "LUT_3D_SIZE" or header[1] not in ("9", "17"):
        raise ValueError("invalid VLT size")
    rows = []
    for line in lines[1:]:
        values = line.split()
        if len(values) != 3 or any(INTEGER.fullmatch(v) is None for v in values):
            raise ValueError("invalid VLT RGB row")
        rows.append(tuple(int(value) for value in values))
    return int(header[1]), rows


def grid_values(size, rows):
    if type(size) is not int or size not in (9, 17) or len(rows) != size ** 3:
        raise ValueError("expected a complete 9³ or 17³ RGB grid")
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != 3 or any(
                type(v) is not int or not -(1 << 31) <= v < (1 << 31) for v in row):
            raise ValueError("expected signed 32-bit RGB triples")
    return tuple(tuple(min(CLAMP, v) for v in row) for row in rows)


def index(x, y, z, size):
    return (z * size + y) * size + x


def half_axis(axis):
    return (axis // 2, axis // 2 + 1) if axis % 2 else (axis // 2,)


def compare(full, reduced):
    maximum = [0.0] * 3
    squares = [0.0] * 3
    for z, y, x in product(range(17), repeat=3):
        neighbors = [reduced[index(a, b, c, 9)] for c, b, a in
                     product(half_axis(z), half_axis(y), half_axis(x))]
        for channel, reference in enumerate(full[index(x, y, z, 17)]):
            delta = abs(sum(sample[channel] for sample in neighbors) / len(neighbors) - reference)
            maximum[channel] = max(maximum[channel], delta)
            squares[channel] += delta ** 2
    return {name: {"max_abs_error": maximum[i], "rmse": math.sqrt(squares[i] / len(full))}
            for i, name in enumerate(CHANNELS)}


def analyze(size, rows):
    full = grid_values(size, rows)
    grid9 = tuple(full[index(x, y, z, 17)] for z, y, x in product(range(0, 17, 2), repeat=3)) if size == 17 else full
    return {"input_size": size, "input_points": len(full), "retained_points": len(grid9), "upper_clamp": CLAMP,
            "comparison_method": "trilinear_vs_clamped_full_grid" if size == 17 else UNKNOWN,
            "comparison_points": len(full) if size == 17 else UNKNOWN,
            "channel_errors": compare(full, grid9) if size == 17 else UNKNOWN,
            "upper_clipped_channels": {name: sum(row[i] > CLAMP for row in rows)
                                        for i, name in enumerate(CHANNELS)},
            "grid9_xyz_x_fastest": grid9}


def init(source):
    if isinstance(source, str):
        size, rows = vlt_grid(source)
    else:
        size, rows = source["size"], source["samples"]
        if not isinstance(rows, tuple):
            raise ValueError("RGB samples must be an array")
    return {"grid": (size, rows)}


def tick(state, _):
    state["report"] = analyze(*state["grid"])


def render(state):
    return state["report"]


def deinit(state):
    state.clear()
