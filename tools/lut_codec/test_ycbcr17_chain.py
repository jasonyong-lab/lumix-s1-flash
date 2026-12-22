import ctypes
import itertools
import random
import shutil
import subprocess
from statistics import mean

import pytest

from test_ycbcr17_ref import GRID, SOURCE, _float_tetrahedron, _pack_lut, _unpack


NODES = tuple((y, cb, cr) for cr, cb, y in itertools.product(GRID, repeat=3))
WORD_PTR = ctypes.POINTER(ctypes.c_uint32)
BYTE_PTR = ctypes.POINTER(ctypes.c_uint8)
LUT = ctypes.c_uint32 * len(NODES)
Y_TABLE = ctypes.c_uint8 * len(NODES)


@pytest.fixture(scope="module")
def chain_api(tmp_path_factory):
    cc = shutil.which("cc") or shutil.which("gcc")
    assert cc, "A host C99 compiler (cc or gcc) is required"
    lib = tmp_path_factory.mktemp("lut17_chain") / "liblut17_chain.so"
    subprocess.run(
        [
            cc,
            "-std=c99",
            "-O2",
            "-ffreestanding",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-fPIC",
            "-shared",
            SOURCE / "lut17_core.c",
            SOURCE / "lut17_chain.c",
            "-o",
            lib,
        ],
        check=True,
    )
    api = ctypes.CDLL(str(lib))
    api.lut17_compose_chain.argtypes = [
        WORD_PTR,
        BYTE_PTR,
        ctypes.POINTER(WORD_PTR),
        ctypes.POINTER(ctypes.c_uint),
        ctypes.c_size_t,
    ]
    api.lut17_compose_chain.restype = ctypes.c_int
    api.lut17_blend.argtypes = [WORD_PTR, BYTE_PTR, WORD_PTR, ctypes.c_uint]
    api.lut17_blend.restype = None
    api.lut17_nv16.argtypes = [
        BYTE_PTR,
        ctypes.POINTER(ctypes.c_int8),
        *([ctypes.c_size_t] * 4),
        WORD_PTR,
        BYTE_PTR,
        ctypes.c_int,
    ]
    api.lut17_nv16.restype = ctypes.c_int
    return api


def _inputs(layers, pcts):
    return (WORD_PTR * len(layers))(*layers), (ctypes.c_uint * len(pcts))(*pcts)


def _compose(api, layers, pcts, *, with_y=True):
    lut, y_table = LUT(), Y_TABLE() if with_y else None
    assert (
        api.lut17_compose_chain(lut, y_table, *_inputs(layers, pcts), len(layers)) == 0
    )
    if y_table is not None:
        assert bytes(y_table) == bytes(word & 255 for word in lut)
    return lut, y_table


def _random_nodes(seed):
    rng = random.Random(seed)
    return [tuple(rng.randrange(256) for _ in range(3)) for _ in NODES]


@pytest.fixture(scope="module")
def looks():
    # Smooth looks with quadratic cross-channel terms and two Cb/Cr exchanges.
    return tuple(
        [tuple(int(v + 0.5) for v in look(y, cb, cr)) for y, cb, cr in NODES]
        for look in (
            lambda y, cb, cr: (
                24 + 0.56 * y + 0.08 * cb**2 / 255,
                28 + 0.64 * cr + 0.06 * y,
                34 + 0.60 * cb + 0.08 * y,
            ),
            lambda y, cb, cr: (
                16 + 0.65 * y + 0.12 * cr,
                17 + 0.78 * cb + 0.06 * cr,
                22 + 0.67 * cr + 0.10 * y**2 / 255,
            ),
            lambda y, cb, cr: (
                18 + 0.66 * y + 0.15 * cb,
                26 + 0.65 * cr + 0.09 * cb,
                25 + 0.68 * cb + 0.10 * cr,
            ),
        )
    )


def test_zero_layers_and_zero_concentrations(chain_api):
    identity = _pack_lut(NODES)
    lut, y_table = LUT(), Y_TABLE()
    assert chain_api.lut17_compose_chain(lut, y_table, None, None, 0) == 0
    assert bytes(lut) == bytes(identity)
    assert bytes(y_table) == bytes(y for y, _, _ in NODES)
    chain_api.lut17_blend(lut, y_table, None, 0)
    assert bytes(lut) == bytes(identity)
    assert bytes(y_table) == bytes(y for y, _, _ in NODES)

    source = _pack_lut(_random_nodes(17))
    lut, _ = _compose(chain_api, (None, source, None, source), (0, 0, 0, 0))
    assert bytes(lut) == bytes(identity)


def test_one_layer_matches_blend_at_every_percent(chain_api):
    source = _pack_lut(_random_nodes(0xA7))
    expected, expected_y = LUT(), Y_TABLE()
    dst, dst_y, in_place = LUT(), Y_TABLE(), LUT()
    for pct in (*range(101), 101, ctypes.c_uint(-1).value):
        chain_api.lut17_blend(expected, expected_y, source, pct)
        assert (
            chain_api.lut17_compose_chain(dst, dst_y, *_inputs([source], [pct]), 1) == 0
        )
        assert bytes(dst) == bytes(expected), pct
        assert bytes(dst_y) == bytes(expected_y), pct

        in_place[:] = source[:]
        assert (
            chain_api.lut17_compose_chain(
                in_place, dst_y, *_inputs([in_place], [pct]), 1
            )
            == 0
        )
        assert bytes(in_place) == bytes(expected), pct
        assert bytes(dst_y) == bytes(expected_y), pct


def test_invalid_parameters_preserve_both_outputs(chain_api):
    source = _pack_lut(NODES)
    dst = LUT(*([0xDEADBEEF] * len(NODES)))
    dst_y = Y_TABLE(*([0xA5] * len(NODES)))
    original = bytes(dst), bytes(dst_y)
    layers, pcts = _inputs([source], [100])
    cases = (
        (None, layers, pcts, 1),
        (dst, *_inputs([source] * 5, [100] * 5), 5),
        (dst, None, pcts, 1),
        (dst, layers, None, 1),
        (dst, *_inputs([source, None], [100, 1]), 2),
        (dst, *_inputs([source, dst], [100, 50]), 2),
    )
    for output, inputs, concentrations, count in cases:
        assert (
            chain_api.lut17_compose_chain(output, dst_y, inputs, concentrations, count)
            == -1
        )
        assert (bytes(dst), bytes(dst_y)) == original


def _float_chain(sources, pcts, point):
    for nodes, pct in zip(sources, pcts):
        alpha = pct / 100
        target = _float_tetrahedron(nodes, point)
        point = tuple((1 - alpha) * a + alpha * b for a, b in zip(point, target))
    return point


@pytest.mark.parametrize("pcts", [(100, 50), (100, 50, 25)])
def test_chain_against_float(chain_api, looks, pcts):
    sources = looks[: len(pcts)]
    lut, _ = _compose(chain_api, tuple(map(_pack_lut, sources)), pcts)
    worst = max(
        (
            max(
                abs(a - b)
                for a, b in zip(_unpack(word), _float_chain(sources, pcts, point))
            ),
            point,
        )
        for word, point in zip(lut, NODES)
    )
    print(
        f"{pcts}: {len(NODES)} nodes, maximum {worst[0]:.6f} LSB at Y/Cb/Cr={worst[1]}"
    )
    assert worst[0] <= 2, worst


def test_order_and_identity_insertion(chain_api, looks):
    layers = tuple(map(_pack_lut, looks))
    pcts = (100, 50, 25)
    forward, forward_y = _compose(chain_api, layers, pcts)
    # Reverse the layer-strength pairs to isolate order from concentration.
    reverse, _ = _compose(chain_api, layers[::-1], pcts[::-1], with_y=False)
    assert bytes(forward) != bytes(reverse)

    identity = _pack_lut(NODES)
    for i in range(len(layers) + 1):
        lut, y_table = _compose(
            chain_api,
            layers[:i] + (identity,) + layers[i:],
            pcts[:i] + (73,) + pcts[i:],
        )
        assert bytes(lut) == bytes(forward)
        assert bytes(y_table) == bytes(forward_y)


def test_four_layers_and_fixed_rounding(chain_api):
    sources = [_random_nodes(0xA7 + i) for i in range(4)]
    pcts = (37, 101, 65, 88)
    layers = tuple(map(_pack_lut, sources))
    lut, _ = _compose(chain_api, layers, pcts)
    skipped, _ = _compose(chain_api, (layers[0], None, *layers[1:3]), (37, 0, 101, 65))
    without_zero, _ = _compose(chain_api, layers[:3], pcts[:3])
    assert bytes(skipped) == bytes(without_zero)

    for word, node in zip(lut, NODES):
        point = node
        for source, pct in zip(sources, pcts):
            alpha = int(min(pct, 100) * 256 / 100 + 0.5) / 256
            target = _float_tetrahedron(source, point, snap=True)
            point = tuple(
                int((1 - alpha) * a + alpha * int(b + 0.5) + 0.5)
                for a, b in zip(point, target)
            )
        assert _unpack(word) == point, node


def _nv16_frame():
    width, height = 512, 7
    y_stride, c_stride = width + 3, width + 5
    y = (ctypes.c_uint8 * (y_stride * height))(*([0xA5] * (y_stride * height)))
    c = (ctypes.c_int8 * (c_stride * height))(*([-91] * (c_stride * height)))
    blocks = ((32, 64, 80), (96, 96, 112), (160, 144, 160), (224, 192, 208))
    for row in range(height):
        for pair in range(width // 2):
            x = pair * 2
            if row < 3:
                luma, cb, cr = blocks[pair // 64]
                odd_luma = luma
            else:
                luma = pair
                odd_luma = min(255, pair + row - 2)
                cb = pair * (7 - row) // 4
                cr = pair * row // 6
            y[row * y_stride + x : row * y_stride + x + 2] = (luma, odd_luma)
            c[row * c_stride + x : row * c_stride + x + 2] = (cb - 128, cr - 128)
    return y, c, width, height, y_stride, c_stride


def _nv16_rows(y, c, width, height, y_stride, c_stride):
    rows = []
    for row in range(height):
        y_start, c_start = row * y_stride, row * c_stride
        y_row = y[y_start : y_start + width]
        c_row = [v + 128 for v in c[c_start : c_start + width]]
        assert y[y_start + width : y_start + y_stride] == [0xA5] * (y_stride - width)
        assert c[c_start + width : c_start + c_stride] == [-91] * (c_stride - width)
        rows.append((y_row[::2], y_row[1::2], c_row[::2], c_row[1::2]))
    return rows


@pytest.mark.parametrize("pcts", [(100, 50), (100, 50, 25)])
def test_nv16_composed_vs_serial(chain_api, looks, pcts):
    layers = tuple(map(_pack_lut, looks[: len(pcts)]))
    lut, y_table = _compose(chain_api, layers, pcts)
    composed = _nv16_frame()
    assert chain_api.lut17_nv16(*composed, lut, y_table, 0) == 0

    serial = _nv16_frame()
    for layer, pct in zip(layers, pcts):
        blended, blended_y = LUT(), Y_TABLE()
        chain_api.lut17_blend(blended, blended_y, layer, pct)
        assert chain_api.lut17_nv16(*serial, blended, blended_y, 0) == 0

    actual, expected = _nv16_rows(*composed), _nv16_rows(*serial)
    for index, name in enumerate(("Y even", "Y odd", "Cb", "Cr")):
        errors = [
            abs(a - b)
            for ar, er in zip(actual, expected)
            for a, b in zip(ar[index], er[index])
        ]
        peak, average = max(errors), mean(errors)
        print(
            f"{pcts}: NV16 {name}, n={len(errors)}, max={peak}, mean={average:.3f} LSB"
        )
        # Serial rounds at each pass; the composed table interpolates once per pixel.
        assert peak <= 4 and average <= 1, (name, peak, average)
        for rows in (actual, expected):
            for row in rows[:3]:
                values = row[index]
                assert all(len(set(values[x : x + 64])) == 1 for x in range(0, 256, 64))
                assert all(b - a >= 8 for a, b in itertools.pairwise(values[::64]))
            for row in rows[3:]:
                values = row[index]
                assert values[-1] - values[0] >= 40
                assert all(b >= a - 1 for a, b in itertools.pairwise(values))


def test_cortex_a7_size_and_stack(tmp_path):
    flags = [
        "-mcpu=cortex-a7",
        "-mthumb",
        "-mfloat-abi=soft",
        "-O2",
        "-std=c99",
        "-ffreestanding",
        "-fno-builtin",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-fstack-usage",
    ]
    sources = [SOURCE / "lut17_chain.c", SOURCE / "lut17_core.c"]
    subprocess.run(
        ["arm-none-eabi-gcc", *flags, "-c", *sources], cwd=tmp_path, check=True
    )
    report = subprocess.check_output(
        ["arm-none-eabi-size", "-A", "lut17_chain.o"], cwd=tmp_path, text=True
    )
    print(report.strip())
    sizes = {
        fields[0]: int(fields[1])
        for line in report.splitlines()
        if len(fields := line.split()) == 3 and fields[0].startswith(".")
    }
    assert sizes[".text"] > 0
    assert sizes[".data"] == sizes[".bss"] == 0

    frames = {}
    for source in sources:
        for row in (tmp_path / source.with_suffix(".su").name).read_text().splitlines():
            location, size, kind = row.split("\t")
            if (name := location.rsplit(":", 1)[-1]) in (
                "lut17_compose_chain",
                "lut17_pixel",
                "lut17_blend",
            ):
                assert kind == "static", row
                frames[name] = int(size)
    stack = frames["lut17_compose_chain"] + max(
        frames["lut17_pixel"], frames["lut17_blend"]
    )
    print(f"Cortex-A7 stack: {frames}, peak {stack} bytes")
    assert stack < 256
