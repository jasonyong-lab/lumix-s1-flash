"""Compare A/B/A memory dumps and locate reversible 3D LUT candidates."""

import argparse
import json
import math
from collections import Counter
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path

from .grid_scanner import scan_image

PREFERRED_MIN = 16 * 1024
PREFERRED_MAX = 512 * 1024


def _size_group(length):
    if length < PREFERRED_MIN:
        return "below_16_kib"
    if length <= PREFERRED_MAX:
        return "16_to_512_kib"
    return "above_512_kib"


def _entropy(histogram, size):
    return -sum((count / size) * math.log2(count / size) for count in histogram.values())


def _summary(offset, length, values, differences, base_address):
    return {
        "address": base_address + offset,
        "offset": offset,
        "length": length,
        "size_group": _size_group(length),
        "entropy_bits_per_byte": round(_entropy(values, length), 6),
        "xor_histogram": dict(sorted(differences.items())),
    }


def _runs(files, size, chunk_size, min_length, base_address):
    start = None
    values = Counter()
    differences = Counter()
    for block_start in range(0, size, chunk_size):
        count = min(chunk_size, size - block_start)
        a, b, c = (source.read(count) for source in files)
        if any(len(block) != count for block in (a, b, c)):
            raise ValueError("dump size changed during analysis")
        if a == b:
            if start is not None and block_start - start >= min_length:
                yield _summary(start, block_start - start, values, differences, base_address)
            start = None
            values.clear()
            differences.clear()
            continue
        for offset, (old, new, restored) in enumerate(zip(a, b, c), block_start):
            if old != new and old == restored:
                if start is None:
                    start = offset
                values[new] += 1
                differences[old ^ new] += 1
            elif start is not None:
                if offset - start >= min_length:
                    yield _summary(start, offset - start, values, differences, base_address)
                start = None
                values.clear()
                differences.clear()
    if start is not None and size - start >= min_length:
        yield _summary(start, size - start, values, differences, base_address)


def _candidates(files, images, base_address):
    grids = {}
    for state, image in zip(("A", "B"), images):
        for grid in scan_image(image, base_address=base_address):
            key = (grid.offset, grid.grid_size, grid.row_stride_nodes,
                   grid.plane_stride_nodes, grid.pixel_format)
            if key not in grids:
                grids[key] = (grid, [])
            grids[key][1].append(state)
    for grid, states in grids.values():
        for source in files:
            source.seek(grid.offset)
        a, b, c = (source.read(grid.length) for source in files)
        if any(len(block) != grid.length for block in (a, b, c)):
            raise ValueError("dump size changed during LUT analysis")
        if a != c:
            continue
        # An immutable table with changes only in padding is not a switch candidate.
        if all(
            a[offset - grid.offset:offset - grid.offset + width]
            == b[offset - grid.offset:offset - grid.offset + width]
            for offset, width in grid.rows()
        ):
            continue
        differences = Counter(old ^ new for old, new in zip(a, b) if old != new)
        yield {
            **asdict(grid),
            **_summary(grid.offset, grid.length, Counter(b), differences, base_address),
            "preferred": PREFERRED_MIN <= grid.length <= PREFERRED_MAX,
            "changed_bytes": differences.total(),
            "grid_states": states,
            "grid_reference_state": states[0],
        }


def compare_dumps(
    state_a: str | Path,
    state_b: str | Path,
    state_c: str | Path,
    *,
    base_address: int = 0,
    chunk_size: int = 1024 * 1024,
    min_length: int = 16,
    classify_luts: bool = True,
):
    """Return ranked exact runs and whole-table candidates backed by A/B/A."""
    if base_address < 0 or chunk_size < 1 or min_length < 1:
        raise ValueError("base must be nonnegative and lengths must be positive")
    paths = tuple(map(Path, (state_a, state_b, state_c)))
    sizes = [path.stat().st_size for path in paths]
    if len(set(sizes)) != 1:
        raise ValueError("A, B and C dumps must have the same byte length")
    with ExitStack() as stack:
        files = tuple(stack.enter_context(path.open("rb")) for path in paths)
        runs = list(_runs(files, sizes[0], chunk_size, min_length, base_address))
        candidates = list(_candidates(files, paths[:2], base_address)) if classify_luts else []

    candidates.sort(key=lambda row: (not row["preferred"], -row["length"], row["address"]))
    by_group = {}
    for group in ("16_to_512_kib", "above_512_kib", "below_16_kib"):
        by_group[group] = sorted(
            (run for run in runs if run["size_group"] == group),
            key=lambda run: (-run["length"], run["address"]),
        )
    return {
        "base_address": base_address,
        "dump_length": sizes[0],
        "lut_candidates": candidates,
        "groups": by_group,
    }


def add_offline_arguments(parser):
    parser.add_argument("state_a", type=Path)
    parser.add_argument("state_b", type=Path)
    parser.add_argument("state_c", type=Path)
    parser.add_argument("--base", type=lambda value: int(value, 0), default=0)
    parser.add_argument("--chunk-size", type=int, default=1024 * 1024)
    parser.add_argument("--min-length", type=int, default=16)
    parser.add_argument("--no-grid-scan", action="store_true")


def print_offline(args):
    print(json.dumps(compare_dumps(
        args.state_a, args.state_b, args.state_c, base_address=args.base,
        chunk_size=args.chunk_size, min_length=args.min_length,
        classify_luts=not args.no_grid_scan,
    ), indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_offline_arguments(parser)
    args = parser.parse_args(argv)
    try:
        print_offline(args)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
