"""Compile 3D CUBE, Panasonic VLT, or synthetic calibration tables to binlut."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import struct
import zlib

import numpy as np


# contracts/lut_wire_v1.h, packed little-endian lut_wire_hdr_t.
HEADER = struct.Struct("<IHBBIII12s")
MAGIC = 0x54554C31
VERSION = 1
WIRE_GRIDS = (17, 33)
FLAG_MASK = 0b111
PIXEL_FORMATS = {0: (12, 6), 1: (10, 4), 2: (16, 6)}  # bits/channel, bytes/entry
AXIS_ORDERS = ("R-fastest", "B-fastest")
PRESETS = ("identity", "swap_rb", "mono_cyan")


@dataclass(frozen=True)
class Lut3D:
    """Samples indexed [B, G, R, output channel] with axes in B, G, R order."""

    values: np.ndarray
    axes: tuple[np.ndarray, np.ndarray, np.ndarray]


@dataclass(frozen=True)
class WireHeader:
    magic: int
    version: int
    grid_size: int
    pixel_fmt: int
    payload_size: int
    crc32: int
    flags: int
    reserved: bytes


def load_lut(path: Path | str) -> Lut3D:
    """Read a standalone 3D .cube or 9/17-point Panasonic .vlt file."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in (".cube", ".vlt"):
        raise ValueError("expected a .cube or .vlt input")
    vlt = suffix == ".vlt"
    size = None
    rows = []
    domains = {}
    with path.open(encoding="utf-8-sig") as stream:
        for number, line in enumerate(stream, 1):
            # A quoted TITLE may itself contain '#'.
            if not vlt and re.fullmatch(r'TITLE\s+"[^"]*"\s*(?:#.*)?', line.strip()):
                continue
            fields = line.partition("#")[0].split()
            if not fields:
                continue
            keyword, *args = fields
            try:
                if keyword == "LUT_3D_SIZE":
                    if size is not None or len(args) != 1:
                        raise ValueError("expected one LUT_3D_SIZE declaration")
                    size = int(args[0])
                    if size < 2 or (vlt and size not in (9, 17)):
                        raise ValueError("invalid 3D LUT grid size")
                elif not vlt and keyword in ("DOMAIN_MIN", "DOMAIN_MAX", "LUT_3D_INPUT_RANGE"):
                    if rows or keyword in domains:
                        raise ValueError(f"misplaced or duplicate {keyword}")
                    if len(args) != (2 if keyword == "LUT_3D_INPUT_RANGE" else 3):
                        raise ValueError(f"wrong number of values for {keyword}")
                    domains[keyword] = tuple(map(float, args))
                elif keyword.startswith("LUT_1D"):
                    raise ValueError("1D tables and shapers are unsupported")
                else:
                    if size is None or len(fields) != 3:
                        raise ValueError("expected LUT_3D_SIZE followed by RGB triplets")
                    if len(rows) == size**3:
                        raise ValueError("extra RGB rows")
                    rgb = tuple(map(int if vlt else float, fields))
                    if vlt and not all(0 <= value <= 4095 for value in rgb):
                        raise ValueError("VLT output codes must be in 0..4095")
                    rows.append(rgb)
            except ValueError as error:
                raise ValueError(f"{path}:{number}: {error}") from error

    if size is None:
        raise ValueError(f"{path}: missing LUT_3D_SIZE")
    if len(rows) != size**3:
        raise ValueError(f"{path}: expected {size**3} RGB rows, found {len(rows)}")
    values = np.asarray(rows, dtype=np.float64).reshape((size, size, size, 3))
    if vlt:
        # Panasonic VLT uses power-of-two code steps and ends at code 4095.
        knots = np.minimum(np.arange(size) * (4096 // (size - 1)), 4095) / 4095
        return Lut3D(values / 4095, (knots, knots, knots))

    if "LUT_3D_INPUT_RANGE" in domains:
        if len(domains) != 1:
            raise ValueError(f"{path}: conflicting CUBE input domain declarations")
        lo, hi = domains["LUT_3D_INPUT_RANGE"]
        domains = {"DOMAIN_MIN": (lo,) * 3, "DOMAIN_MAX": (hi,) * 3}
    low = np.asarray(domains.get("DOMAIN_MIN", (0, 0, 0)))
    high = np.asarray(domains.get("DOMAIN_MAX", (1, 1, 1)))
    if not (np.isfinite(low).all() and np.isfinite(high).all() and np.all(low < high)):
        raise ValueError(f"{path}: input domain must be finite and strictly increasing")
    if not np.isfinite(values).all():
        raise ValueError(f"{path}: RGB values must be finite")
    axes = tuple(np.linspace(lo, hi, size) for lo, hi in zip(low[::-1], high[::-1]))
    return Lut3D(values, axes)


def uniform_knots(grid_size: int) -> np.ndarray:
    if not isinstance(grid_size, (int, np.integer)) or grid_size < 2:
        raise ValueError("grid size must be an integer >= 2")
    return np.linspace(0.0, 1.0, grid_size)


def generate_lut(preset: str, grid_size: int = 17) -> Lut3D:
    """Generate a calibration table on a uniform, normalized input grid."""
    if preset not in PRESETS:
        raise ValueError(f"unknown calibration preset: {preset}")
    knots = uniform_knots(grid_size)
    blue, green, red = np.meshgrid(knots, knots, knots, indexing="ij")
    if preset == "identity":
        channels = (red, green, blue)
    elif preset == "swap_rb":
        channels = (blue, green, red)
    else:
        luma = 0.2126 * red + 0.7152 * green + 0.0722 * blue
        channels = (np.zeros_like(luma), luma, luma)
    return Lut3D(np.stack(channels, axis=-1), (knots, knots, knots))


def resample_trilinear(lut: Lut3D, grid_size: int) -> np.ndarray:
    """Sample on a uniform [0, 1] target grid, clamping input to the source domain."""
    destination = uniform_knots(grid_size)
    values = np.asarray(lut.values, dtype=np.float64)
    if (len(lut.axes) != 3 or values.shape != tuple(len(axis) for axis in lut.axes) + (3,)
            or not np.isfinite(values).all()):
        raise ValueError("LUT must contain a finite RGB triplet for each B, G, R node")
    # Linear interpolation along each input axis gives trilinear interpolation.
    for axis, knots in enumerate(lut.axes):
        knots = np.asarray(knots, dtype=np.float64)
        if (knots.ndim != 1 or len(knots) < 2 or not np.isfinite(knots).all()
                or not np.all(knots[1:] > knots[:-1])):
            raise ValueError("source knots must be finite and strictly increasing")
        codes = np.clip(destination, knots[0], knots[-1])
        hi = np.clip(np.searchsorted(knots, codes, side="right"), 1, len(knots) - 1)
        lo = hi - 1
        weight = (codes - knots[lo]) / (knots[hi] - knots[lo])
        weight = np.moveaxis(weight[:, None, None, None], 0, axis)
        values = np.take(values, lo, axis=axis) * (1 - weight) + np.take(values, hi, axis=axis) * weight
    return values


def _layout(grid_size: int, pixel_fmt: int, axis_order: str, row_alignment: int) -> tuple[int, int, int]:
    if not isinstance(grid_size, (int, np.integer)) or grid_size not in WIRE_GRIDS:
        raise ValueError("wire v1 grid size must be 17 or 33")
    if not isinstance(pixel_fmt, (int, np.integer)) or pixel_fmt not in PIXEL_FORMATS:
        raise ValueError("pixel_fmt must be 0, 1 or 2")
    if axis_order not in AXIS_ORDERS:
        raise ValueError("axis order must be R-fastest or B-fastest")
    if not isinstance(row_alignment, (int, np.integer)) or row_alignment < 1:
        raise ValueError("row alignment must be a positive integer")
    bits, pixel_bytes = PIXEL_FORMATS[pixel_fmt]
    row_bytes = int(grid_size) * pixel_bytes
    alignment = int(row_alignment)
    stride = (row_bytes + alignment - 1) // alignment * alignment
    if stride * int(grid_size)**2 > 0xFFFFFFFF:
        raise ValueError("aligned payload exceeds the wire v1 uint32 size")
    return bits, row_bytes, stride


def compile_binlut(lut: Lut3D, grid_size: int, *, pixel_fmt: int = 0,
                   axis_order: str = "R-fastest", row_alignment: int = 1, flags: int = 0) -> bytes:
    """Serialize a packed 32-byte header followed by aligned and quantized RGB rows."""
    bits, row_bytes, stride = _layout(grid_size, pixel_fmt, axis_order, row_alignment)
    grid_size = int(grid_size)
    if not isinstance(flags, (int, np.integer)) or int(flags) & ~FLAG_MASK:
        raise ValueError("flags may only contain the wire v1 ENABLE, COMMIT_NOW and BYPASS bits")
    values = resample_trilinear(lut, grid_size)
    if axis_order == "B-fastest":
        values = values.swapaxes(0, 2)
    maximum = (1 << bits) - 1
    codes = np.floor(np.clip(values, 0, 1) * maximum + 0.5).astype(np.uint16)
    if pixel_fmt == 1:
        rgb = codes.astype(np.uint32)
        packed = (rgb[..., 0] | (rgb[..., 1] << 10) | (rgb[..., 2] << 20)).astype("<u4")
    else:
        packed = codes.astype("<u2", copy=False)
    rows = np.zeros((grid_size**2, stride), dtype=np.uint8)
    rows[:, :row_bytes] = np.ascontiguousarray(packed).view(np.uint8).reshape(-1, row_bytes)
    payload = rows.tobytes()
    header = HEADER.pack(MAGIC, VERSION, grid_size, pixel_fmt, len(payload), zlib.crc32(payload), flags, bytes(12))
    return header + payload


def deserialize_binlut(blob: bytes, *, axis_order: str = "R-fastest",
                       row_alignment: int = 1) -> tuple[WireHeader, np.ndarray]:
    """Validate a package and return integer RGB codes indexed [B, G, R, channel]."""
    if len(blob) < HEADER.size:
        raise ValueError("truncated binlut header")
    header = WireHeader(*HEADER.unpack_from(blob))
    if header.magic != MAGIC or header.version != VERSION:
        raise ValueError("invalid binlut magic or version")
    if any(header.reserved) or header.flags & ~FLAG_MASK:
        raise ValueError("nonzero reserved header bytes or unknown flags")
    bits, row_bytes, stride = _layout(header.grid_size, header.pixel_fmt, axis_order, row_alignment)
    size = header.grid_size
    payload = memoryview(blob)[HEADER.size:]
    if header.payload_size != len(payload) or header.payload_size != size**2 * stride:
        raise ValueError("payload size does not match the header and row alignment")
    if zlib.crc32(payload) != header.crc32:
        raise ValueError("payload CRC32 mismatch")
    rows = np.frombuffer(payload, dtype=np.uint8).reshape(-1, stride)
    if np.any(rows[:, row_bytes:]):
        raise ValueError("row padding must be zero")
    entries = rows[:, :row_bytes].copy()
    maximum = (1 << bits) - 1
    if header.pixel_fmt == 1:
        packed = entries.view("<u4").reshape(size, size, size)
        if np.any(packed >> 30):
            raise ValueError("unused RGB10_PACKED bits must be zero")
        codes = np.stack([(packed >> shift) & maximum for shift in (0, 10, 20)], axis=-1).astype(np.uint16)
    else:
        codes = entries.view("<u2").reshape(size, size, size, 3)
        if np.any(codes > maximum):
            raise ValueError("unused RGB12_PAD16 bits must be zero")
    if axis_order == "B-fastest":
        codes = codes.swapaxes(0, 2)
    return header, codes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", type=Path, help=".cube or .vlt source file")
    source.add_argument("--preset", choices=PRESETS)
    parser.add_argument("--grid-size", action="append", type=int, choices=WIRE_GRIDS,
                        help="repeatable; defaults to both 17 and 33")
    parser.add_argument("--pixel-fmt", type=int, choices=PIXEL_FORMATS, default=0)
    parser.add_argument("--axis-order", choices=AXIS_ORDERS, default="R-fastest")
    parser.add_argument("--row-alignment", type=int, default=1, help="align each row to this many bytes")
    parser.add_argument("--flags", type=lambda value: int(value, 0), default=0)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--output", type=Path, help=".binlut file for a single --grid-size")
    output.add_argument("--output-dir", type=Path, default=Path("."), help="directory for named .binlut files")
    args = parser.parse_args(argv)
    grids = tuple(dict.fromkeys(args.grid_size or WIRE_GRIDS))
    if args.output and (len(grids) != 1 or args.output.suffix.lower() != ".binlut"):
        parser.error("--output requires a .binlut path and a single --grid-size")
    try:
        lut = load_lut(args.input) if args.input else generate_lut(args.preset)
        stem = args.input.stem if args.input else args.preset
        for size in grids:
            destination = args.output or args.output_dir / f"{stem}-{size}.binlut"
            if args.input and destination.exists() and destination.samefile(args.input):
                raise ValueError("choose an output path separate from the source LUT")
            data = compile_binlut(lut, size, pixel_fmt=args.pixel_fmt, axis_order=args.axis_order,
                                  row_alignment=args.row_alignment, flags=args.flags)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            print(destination)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
