import ctypes
import itertools
import random
import shutil
import subprocess
from bisect import bisect_right
from pathlib import Path

import pytest


SOURCE = Path(__file__).resolve().parent / "ycbcr17_ref"
GRID = (*range(0, 256, 16), 255)
STEPS = (1, 17, 289)


@pytest.fixture(scope="module")
def host_build(tmp_path_factory):
    cc = shutil.which("cc") or shutil.which("gcc")
    assert cc, "A host C99 compiler (cc or gcc) is required"
    build = tmp_path_factory.mktemp("lut17")
    executable = build / "test_lut17_harness"
    library = build / "liblut17.so"
    flags = [cc, "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror"]
    core = SOURCE / "lut17_core.c"
    subprocess.run([*flags, core, SOURCE / "test_lut17_harness.c", "-o", executable], check=True)
    subprocess.run(
        [*flags, "-ffreestanding", "-fPIC", "-shared", core, "-o", library], check=True
    )
    return executable, library


@pytest.fixture(scope="module")
def c_pixel(host_build):
    binary = ctypes.CDLL(str(host_build[1]))
    pixel = binary.lut17_pixel
    pixel.argtypes = [
        ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint8,
        ctypes.c_uint,
    ]
    pixel.restype = ctypes.c_uint32
    return pixel


def test_c_harness(host_build):
    subprocess.run([host_build[0]], check=True)


def _clip(value, upper):
    return min(upper, max(0, value))


def _rgb_look_as_ycbcr(y, cb, cr):
    """Sample a nonlinear RGB look with red/blue exchange at a YCbCr node."""
    luma = y / 255
    blue_diff = (cb - 128) / 255
    red_diff = (cr - 128) / 255
    red = _clip(luma + 1.402 * red_diff, 1)
    green = _clip(luma - 0.344136 * blue_diff - 0.714136 * red_diff, 1)
    blue = _clip(luma + 1.772 * blue_diff, 1)

    red, green, blue = 0.22 + 0.55 * blue**2, 0.19 + 0.58 * green, 0.20 + 0.57 * red
    luma = 0.299 * red + 0.587 * green + 0.114 * blue
    components = (
        255 * luma,
        128 + 255 * (blue - luma) / 1.772,
        128 + 255 * (red - luma) / 1.402,
    )
    return tuple(int(_clip(value, 255) + 0.5) for value in components)


def _pack_lut(nodes):
    return (ctypes.c_uint32 * len(nodes))(
        *(y | (cb << 8) | (cr << 16) for y, cb, cr in nodes)
    )


def _float_tetrahedron(nodes, sample, snap=False):
    """Interpolate along the three edges of the selected tetrahedron."""
    lower = [min(15, bisect_right(GRID, v) - 1) for v in sample]
    t = [(v - GRID[k]) / (GRID[k + 1] - GRID[k]) for v, k in zip(sample, lower)]
    if snap:
        t = [round(f * 16) / 16 for f in t]
    index = sum(k * step for k, step in zip(lower, STEPS))
    result = list(nodes[index])
    for axis in sorted(range(3), key=t.__getitem__, reverse=True):
        successor = index + STEPS[axis]
        for channel in range(3):
            result[channel] += t[axis] * (nodes[successor][channel] - nodes[index][channel])
        index = successor
    return result


def _samples():
    boundaries = (0, 1, 15, 16, 127, 128, 239, *range(240, 256))
    yield from itertools.product(GRID, repeat=3)
    yield from itertools.product(boundaries, repeat=3)
    rng = random.Random(0x17)
    for _ in range(25_000):
        yield tuple(rng.randrange(256) for _ in range(3))


def _unpack(pixel):
    assert pixel >> 24 == 0
    return tuple(pixel >> shift & 255 for shift in (0, 8, 16))


def test_nonlinear_lut_against_float(c_pixel):
    nodes = [_rgb_look_as_ycbcr(y, cb, cr) for cr, cb, y in itertools.product(GRID, repeat=3)]
    lut = _pack_lut(nodes)
    worst = (-1.0, None)
    count = 0
    for sample in _samples():
        actual = _unpack(c_pixel(lut, *sample, 8))
        expected = _float_tetrahedron(nodes, sample)
        error = max(abs(a - b) for a, b in zip(actual, expected))
        if error > worst[0]:
            worst = (error, sample)
        count += 1
    print(f"Nonlinear RGB look: {count} triples, maximum error {worst[0]:.6f} LSB at {worst[1]}")
    assert worst[0] <= 1.0, worst


def test_discontinuous_lut_on_fixed_weight_grid(c_pixel):
    # Abrupt node jumps isolate the prescribed weight quantization and rounding.
    rng = random.Random(0xA7)
    nodes = [tuple(rng.randrange(256) for _ in range(3)) for _ in range(17**3)]
    lut = _pack_lut(nodes)
    for sample in _samples():
        ideal = _float_tetrahedron(nodes, sample, snap=True)
        for bias in (2, 6, 8, 10, 14):
            expected = tuple(int(v + bias / 16) for v in ideal)
            assert _unpack(c_pixel(lut, *sample, bias)) == expected, (sample, bias)
