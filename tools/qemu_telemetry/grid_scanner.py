"""Detect separable three-axis staircases in mapped binary dumps."""

import argparse
import json
import mmap
import re
import struct
from dataclasses import asdict, dataclass
from pathlib import Path

RGB16 = struct.Struct("<3H")
RGB10 = struct.Struct("<I")

# Cheap bytewise seeds: consecutive x nodes differ in only one channel.
# A packed 10-bit channel affects at most two adjacent bytes.
SEEDS = {
    "rgb16le": re.compile(rb"(?=(..)(..)(..)(?!\1\2\3)(?:..\2\3|\1..\3|\1\2..))", re.S),
    "rgb10le": re.compile(rb"(?=(.)(.)(.)(.)(?!\1\2\3\4)(?:..\3\4|\1..\4|\1\2..))", re.S),
}


@dataclass(frozen=True)
class Grid:
    offset: int
    address: int
    length: int
    grid_size: int
    row_stride_nodes: int
    plane_stride_nodes: int
    pixel_format: str
    axis_channels: tuple[int, int, int]
    axis_directions: tuple[int, int, int]

    def rows(self):
        """Yield (offset, byte length) for occupied rows, excluding padding."""
        width = RGB16.size if self.pixel_format == "rgb16le" else RGB10.size
        for z in range(self.grid_size):
            for y in range(self.grid_size):
                yield (
                    self.offset + (z * self.plane_stride_nodes + y * self.row_stride_nodes) * width,
                    self.grid_size * width,
                )


def _layouts():
    for size in (33, 17, 9):
        row_spans = (size, *(alignment * ((size + alignment - 1) // alignment)
                             for alignment in (18, 32)))
        for row in dict.fromkeys(row_spans):
            for rows_per_plane in dict.fromkeys((size, row)):
                plane = row * rows_per_plane
                nodes = (size - 1) * (plane + row) + size
                yield size, row, plane, nodes


LAYOUTS = tuple(_layouts())
SHARED_STRIDES = {
    (size, row, plane) for size, row, plane, _ in LAYOUTS
    if any(larger > size and (larger_row, larger_plane) == (row, plane)
           for larger, larger_row, larger_plane, _ in LAYOUTS)
}


def _rgb16(data, offset):
    return RGB16.unpack_from(data, offset)


def _rgb10(data, offset):
    packed, = RGB10.unpack_from(data, offset)
    # Values above 1023 in the top lane reject nonzero reserved high bits.
    return packed & 1023, (packed >> 10) & 1023, packed >> 20


def _axis_channel(origin, step):
    changed = [channel for channel in range(3) if origin[channel] != step[channel]]
    return changed[0] if len(changed) == 1 else None


def _has_extension(data, start, size, strides, unpack, axes, directions, levels):
    """Reject an inner window that visibly continues along a shared padded layout."""
    for axis, (stride, channel, direction) in enumerate(zip(strides, axes, directions)):
        left, right = (other for other in range(3) if other != axis)
        for sign in (-1, 1):
            edge = 0 if sign < 0 else size - 1
            slab = start + (edge + sign) * stride
            far_corner = slab + (size - 1) * (strides[left] + strides[right])
            if slab < 0 or far_corner + strides[0] > len(data):
                continue
            value = unpack(data, slab)[channel]
            if (value - levels[axis][edge]) * sign * direction <= 0:
                continue
            corners_match = True
            for i, j in ((0, 0), (size - 1, 0), (0, size - 1), (size - 1, size - 1)):
                point = unpack(data, slab + i * strides[left] + j * strides[right])
                if (point[channel], point[axes[left]], point[axes[right]]) != (
                    value, levels[left][i], levels[right][j],
                ):
                    corners_match = False
                    break
            if corners_match:
                return True
    return False


def _verify(data, start, size, row, plane, codec, unpack, origin, x_channel):
    width = codec.size
    strides = (width, row * width, plane * width)
    axes = (x_channel, *(
        _axis_channel(origin, unpack(data, start + stride)) for stride in strides[1:]
    ))
    if None in axes or len(set(axes)) != 3:
        return None

    directions = []
    levels = []
    for stride, channel in zip(strides, axes):
        first = unpack(data, start + stride)[channel]
        direction = 1 if first > origin[channel] else -1
        previous = origin[channel]
        axis_levels = [previous]
        for i in range(1, size):
            point = unpack(data, start + i * stride)
            value = point[channel]
            if (value - previous) * direction <= 0:
                return None
            if codec is RGB10 and point[2] > 1023:
                return None
            if any(point[k] != origin[k] for k in range(3) if k != channel):
                return None
            axis_levels.append(value)
            previous = value
        directions.append(direction)
        levels.append(axis_levels)

    # Compare entire rows. Axis probes alone accept tables with corrupted interiors.
    x_values, y_values, z_values = levels
    shifts = tuple(10 * channel for channel in axes)
    if codec is RGB10:
        x_bits = tuple(x << shifts[0] for x in x_values)
    else:
        rgb = list(origin)
        inverse = tuple(axes.index(channel) for channel in range(3))
        x_bytes = tuple(struct.pack("<H", x) for x in x_values)
    for z, z_value in enumerate(z_values):
        for y, y_value in enumerate(y_values):
            if codec is RGB10:
                yz_bits = (y_value << shifts[1]) | (z_value << shifts[2])
                expected = b"".join(codec.pack(x | yz_bits) for x in x_bits)
            else:
                rgb[axes[1]] = y_value
                rgb[axes[2]] = z_value
                parts = tuple(struct.pack("<H", value) for value in rgb)
                expected = b"".join(
                    b"".join(x if axis == 0 else parts[k] for k, axis in enumerate(inverse))
                    for x in x_bytes
                )
            offset = start + (z * plane + y * row) * width
            if data[offset:offset + len(expected)] != expected:
                return None
    if (size, row, plane) in SHARED_STRIDES and _has_extension(
        data, start, size, strides, unpack, axes, directions, levels,
    ):
        return None
    return axes, tuple(directions)


def scan_image(path: str | Path, *, base_address: int = 0):
    """Yield maximal grids per pixel encoding, including byte-unaligned starts."""
    if base_address < 0:
        raise ValueError("base address must be nonnegative")

    with Path(path).open("rb") as source:
        if not source.seek(0, 2):
            return
        with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as data:
            for pixel_format, codec, unpack in (
                ("rgb16le", RGB16, _rgb16), ("rgb10le", RGB10, _rgb10)
            ):
                position = 0
                last_start = len(data) - 9**3 * codec.size
                while position <= last_start:
                    seed = SEEDS[pixel_format].search(data, position)
                    if seed is None or seed.start() > last_start:
                        break
                    start = seed.start()
                    position = start + 1
                    origin = unpack(data, start)
                    step = unpack(data, start + codec.size)
                    if codec is RGB10 and max(origin[2], step[2]) > 1023:
                        continue
                    x_channel = _axis_channel(origin, step)
                    if x_channel is None:
                        continue
                    for size, row, plane, nodes in LAYOUTS:
                        length = nodes * codec.size
                        if start + length > len(data):
                            continue
                        result = _verify(data, start, size, row, plane, codec, unpack, origin, x_channel)
                        if result is not None:
                            axes, directions = result
                            yield Grid(
                                start, base_address + start, length, size, row, plane,
                                pixel_format, axes, directions,
                            )
                            # A smaller lattice inside this occupied span is a subwindow.
                            position = start + length
                            break


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--base", type=lambda value: int(value, 0), default=0)
    args = parser.parse_args(argv)
    grids = sorted(scan_image(args.image, base_address=args.base), key=lambda grid: grid.address)
    print(json.dumps([asdict(grid) for grid in grids], indent=2))


if __name__ == "__main__":
    main()
