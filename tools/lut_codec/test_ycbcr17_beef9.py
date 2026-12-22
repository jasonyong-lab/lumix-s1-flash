"""Direct-YCbCr rebake precision, slot layout and Cortex-A7 resource limits."""

import ctypes
import itertools
import random
import shutil
import struct
import subprocess
from statistics import mean

import pytest

from tools.lut_codec import s1_lut_bake as bake
from test_ycbcr17_ref import GRID, SOURCE, _float_tetrahedron, _pack_lut


RGB_CODES = (*range(0, 256, 32), 255)
RGB_POINTS = tuple((r, g, b) for b, g, r in itertools.product(RGB_CODES, repeat=3))
SLOTS = len(RGB_POINTS)
WORDS = 2 + 2 * SLOTS
OUTPUT = ctypes.c_uint16 * WORDS
LUT_PTR = ctypes.POINTER(ctypes.c_uint32)
HALFWORD_PTR = ctypes.POINTER(ctypes.c_uint16)
LUT = ctypes.c_uint32 * (17**3)
FLAGS = ["-O2", "-std=c99", "-ffreestanding", "-fno-builtin", "-Wall", "-Wextra", "-Werror"]
CORE = SOURCE / "lut17_core.c"
MODULE = SOURCE / "lut17_beef9.c"


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    cc = shutil.which("cc") or shutil.which("gcc")
    assert cc, "A host C99 compiler (cc or gcc) is required"
    lib = tmp_path_factory.mktemp("lut17_beef9") / "liblut17_beef9.so"
    subprocess.run(
        [cc, *FLAGS, "-fPIC", "-shared", CORE, SOURCE / "lut17_chain.c", MODULE, "-o", lib],
        check=True,
    )
    api = ctypes.CDLL(str(lib))
    api.lut17_bake_beef9.argtypes = [HALFWORD_PTR, LUT_PTR, HALFWORD_PTR]
    api.lut17_bake_beef9.restype = ctypes.c_int
    api.lut17_compose_chain.argtypes = [
        LUT_PTR, ctypes.POINTER(ctypes.c_uint8), ctypes.POINTER(LUT_PTR),
        ctypes.POINTER(ctypes.c_uint), ctypes.c_size_t,
    ]
    api.lut17_compose_chain.restype = ctypes.c_int
    return api


def _rebake(api, lut, slot_map=None):
    out = OUTPUT(*([0xA5A5] * WORDS))
    assert api.lut17_bake_beef9(out, lut, slot_map) == 0
    return struct.pack(f"<{WORDS}H", *out)


def _slot_tables(layout):
    tables = bake.S1LutTables.synthetic_identity()
    if layout == "synthetic":
        return tables
    entries = tables.map_b74a44
    if layout == "linear":
        # The Python lookup is G, B, R. NULL in C uses B, G, R destinations.
        entries = [
            entries[b * 81 + g * 9 + r] for g, b, r in itertools.product(range(9), repeat=3)
        ]
    else:
        entries = entries[::-1]
    return bake.S1LutTables(entries, tables.row_base, tables.row_len)


def test_identity(api):
    # An identity in the Direct-YCbCr domain preserves even out-of-gamut nodes.
    lut = _pack_lut([(y, cb, cr) for cr, cb, y in itertools.product(GRID, repeat=3)])
    blob = _rebake(api, lut)
    actual = bake.decode_s1_slot_blob(blob, _slot_tables("linear"))
    expected = [tuple((v * 63 + 127) // 255 for v in rgb) for rgb in RGB_POINTS]
    peaks = tuple(max(abs(a - b) for a, b in zip(channel, ref))
                  for channel, ref in zip(zip(*actual), zip(*expected)))
    gray = [i for i, (r, g, b) in enumerate(RGB_POINTS) if r == g == b]
    print(f"Identity: {len(actual)} nodes, max RGB errors {peaks}, {len(gray)} exact gray nodes")
    assert max(peaks) <= 1
    assert all(actual[i] == expected[i] for i in gray)


def _reference_rgb6(nodes, rgb):
    def clip(value):
        return min(255, max(0, value))

    r, g, b = rgb
    ycbcr = (
        clip((77 * r + 150 * g + 29 * b + 128) // 256),
        clip((-43 * r - 85 * g + 128 * b + 128) // 256 + 128),
        clip((128 * r - 107 * g - 21 * b + 128) // 256 + 128),
    )
    y, cb, cr = (int(v + 0.5) for v in _float_tetrahedron(nodes, ycbcr, snap=True))
    cb, cr = cb - 128, cr - 128
    rgb8 = (
        y + (359 * cr + 128) // 256,
        y - (88 * cb + 183 * cr + 128) // 256,
        y + (454 * cb + 128) // 256,
    )
    return tuple((clip(v) * 63 + 127) // 255 for v in rgb8)


@pytest.mark.parametrize("layout", ["linear", "synthetic", "reversed"])
def test_matches_python_packing(api, layout):
    rng = random.Random(0xBEEF)
    nodes = [tuple(rng.randrange(256) for _ in range(3)) for _ in range(17**3)]
    tables = _slot_tables(layout)
    slot_map = None if layout == "linear" else (ctypes.c_uint16 * SLOTS)(*tables.dst_indices)
    actual = _rebake(api, _pack_lut(nodes), slot_map)
    raw12 = [tuple(v * 64 for v in _reference_rgb6(nodes, rgb)) for rgb in RGB_POINTS]
    assert actual == bake.bake_s1_slot_blob(None, tables, raw12=raw12)


@pytest.mark.parametrize("composed", [False, True], ids=["swap_rb", "chain"])
def test_matches_direct_rgb_bake(api, composed):
    def swap_rb(r, g, b):
        return b, g, r

    def color_grade(r, g, b):
        return 0.08 + 0.82 * r, 0.04 + 0.90 * g, 0.03 + 0.92 * b

    def from_rgb(look):
        source = [look(*rgb) for rgb in bake.make_identity_9cube()]
        return LUT(*struct.unpack("<4913I", bake.bake_ycbcr17_blob(9, source)))

    lut = from_rgb(swap_rb)
    points = [swap_rb(*(v / 255 for v in rgb)) for rgb in RGB_POINTS]
    if composed:
        grade = from_rgb(color_grade)
        layers = (LUT_PTR * 2)(lut, grade)
        strength = 65
        pcts = (ctypes.c_uint * 2)(100, strength)
        merged = LUT()
        assert api.lut17_compose_chain(merged, None, layers, pcts, len(layers)) == 0
        lut = merged
        alpha = strength / 100
        points = [tuple((1 - alpha) * v + alpha * target
                        for v, target in zip(rgb, color_grade(*rgb))) for rgb in points]

    tables = _slot_tables("synthetic")
    slot_map = (ctypes.c_uint16 * SLOTS)(*tables.dst_indices)
    actual = bake.decode_s1_slot_blob(_rebake(api, lut, slot_map), tables)
    expected = bake.decode_s1_slot_blob(bake.bake_s1_slot_blob(points, tables), tables)
    rmse = tuple(mean((a - b) ** 2 for a, b in zip(channel, ref)) ** 0.5
                 for channel, ref in zip(zip(*actual), zip(*expected)))
    print(f"{'Chain' if composed else 'Swap R/B'}: {len(actual)} nodes, RGB RMSE {rmse}")
    assert max(rmse) <= 1.5
    for primary, dominant in (((255, 0, 0), 2), ((0, 255, 0), 1), ((0, 0, 255), 0)):
        result = actual[RGB_POINTS.index(primary)]
        assert result[dominant] >= 55
        assert all(code <= 8 for channel, code in enumerate(result) if channel != dominant)


def test_invalid_inputs_preserve_output(api):
    out = OUTPUT(*([0xA5A5] * WORDS))
    before = bytes(out)
    lut = LUT()
    slot_map = (ctypes.c_uint16 * SLOTS)(*bake.S1LutTables.synthetic_identity().dst_indices)

    assert api.lut17_bake_beef9(None, lut, None) == -1
    assert api.lut17_bake_beef9(out, None, None) == -1
    assert bytes(out) == before
    slot_map[-1] = SLOTS
    assert api.lut17_bake_beef9(out, lut, slot_map) == -1
    assert bytes(out) == before


def test_cortex_a7_size_and_stack(tmp_path):
    subprocess.run(
        ["arm-none-eabi-gcc", "-mcpu=cortex-a7", "-mthumb", "-mfloat-abi=soft", *FLAGS, "-fstack-usage",
         "-c", MODULE, CORE],
        cwd=tmp_path, check=True,
    )
    report = subprocess.check_output(
        ["arm-none-eabi-size", "-A", "lut17_beef9.o"], cwd=tmp_path, text=True
    )
    print(report.strip())
    sizes = {parts[0]: int(parts[1]) for line in report.splitlines()
             if len(parts := line.split()) == 3 and parts[0].startswith(".")}
    assert sizes[".text"] > 0
    assert sizes[".data"] == sizes[".bss"] == 0

    frames = {}
    for source, symbol in ((MODULE, "lut17_bake_beef9"), (CORE, "lut17_pixel")):
        for line in (tmp_path / source.with_suffix(".su").name).read_text().splitlines():
            location, size, kind = line.split("\t")
            if location.rsplit(":", 1)[-1] == symbol:
                assert kind == "static", line
                frames[symbol] = int(size)
    stack = frames["lut17_bake_beef9"] + frames["lut17_pixel"]
    print(f"Cortex-A7 stack: {frames}, peak {stack} bytes")
    assert stack < 256
