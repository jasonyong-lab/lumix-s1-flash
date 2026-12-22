import binascii
from pathlib import Path
import struct
import subprocess
import sys

import numpy as np
import pytest

from tools.lut_codec.lut_compiler import (
    Lut3D, compile_binlut, deserialize_binlut, generate_lut, load_lut, resample_trilinear,
)


@pytest.mark.parametrize("size", [17, 33])
@pytest.mark.parametrize("order", ["R-fastest", "B-fastest"])
@pytest.mark.parametrize("pixel_fmt,bits,pixel_bytes,unit_bytes", [
    (0, 12, 6, bytes.fromhex("ff 0f")),
    (1, 10, 4, bytes.fromhex("ff 03 00 00")),
    (2, 16, 6, bytes.fromhex("ff ff")),
])
def test_wire_bytes_and_roundtrip(size, order, pixel_fmt, bits, pixel_bytes, unit_bytes):
    blob = compile_binlut(generate_lut("identity", 2), size, pixel_fmt=pixel_fmt,
                          axis_order=order, row_alignment=128, flags=5)
    payload = blob[32:]
    row_bytes = size * pixel_bytes
    stride = ((row_bytes + 127) // 128) * 128
    assert blob[:8] == b"1LUT\x01\x00" + bytes((size, pixel_fmt))
    assert blob[8:12] == (size**2 * stride).to_bytes(4, "little")
    assert blob[12:16] == binascii.crc32(payload).to_bytes(4, "little")
    assert blob[16:32] == b"\x05" + bytes(15)
    assert len(blob) == 32 + size**2 * stride
    last_point = payload[row_bytes - pixel_bytes:row_bytes]
    if order == "R-fastest":
        expected = unit_bytes.ljust(pixel_bytes, b"\0")
    elif pixel_fmt == 1:
        expected = bytes.fromhex("00 00 f0 3f")
    else:
        expected = b"\0" * 4 + unit_bytes
    assert last_point == expected
    assert payload[row_bytes:stride] == bytes(stride - row_bytes)

    header, actual = deserialize_binlut(blob, axis_order=order, row_alignment=128)
    assert header.flags == 5
    assert header.grid_size == size
    assert header.pixel_fmt == pixel_fmt
    blue, green, red = np.indices((size, size, size))
    samples = np.stack((red, green, blue), axis=-1)
    maximum = (1 << bits) - 1
    expected_codes = (2 * samples * maximum + size - 1) // (2 * (size - 1))
    np.testing.assert_array_equal(actual, expected_codes)


@pytest.mark.parametrize("offset,byte,match", [
    (0, 0, "magic or version"), (4, 2, "magic or version"),
    (6, 4, "grid size"), (7, 7, "pixel_fmt"), (8, 0, "payload size"),
    (16, 8, "unknown flags"), (20, 1, "reserved header"),
])
def test_rejects_invalid_header(offset, byte, match):
    blob = bytearray(compile_binlut(generate_lut("identity", 2), 17))
    blob[offset] = byte
    with pytest.raises(ValueError, match=match):
        deserialize_binlut(blob)


def test_crc_covers_entries_and_alignment_padding():
    blob = compile_binlut(generate_lut("swap_rb", 2), 17, pixel_fmt=1, row_alignment=128)
    for index in (32, 32 + 17 * 4, len(blob) - 1):
        changed = bytearray(blob)
        changed[index] ^= 1
        with pytest.raises(ValueError, match="CRC32 mismatch"):
            deserialize_binlut(changed, row_alignment=128)
    for invalid in (blob[:-1], blob + b"\0"):
        with pytest.raises(ValueError, match="payload size"):
            deserialize_binlut(invalid, row_alignment=128)
    with pytest.raises(ValueError, match="header"):
        deserialize_binlut(blob[:31])
    with pytest.raises(ValueError, match="row alignment"):
        deserialize_binlut(blob)


def test_numpy_size_and_non_power_of_two_alignment():
    blob = compile_binlut(generate_lut("identity", 2), np.uint8(17), row_alignment=7)
    assert len(blob) == 32 + 17**2 * 105
    assert deserialize_binlut(blob, row_alignment=7)[0].grid_size == 17


@pytest.mark.parametrize("pixel_fmt,offset,mask,match", [
    (0, 1, 0x10, "unused RGB12"), (1, 3, 0x40, "unused RGB10"), (2, 102, 1, "row padding"),
])
def test_noncanonical_payload_rejected_even_with_recomputed_crc(pixel_fmt, offset, mask, match):
    blob = bytearray(compile_binlut(generate_lut("identity", 2), 17, pixel_fmt=pixel_fmt, row_alignment=128))
    blob[32 + offset] |= mask
    struct.pack_into("<I", blob, 12, binascii.crc32(blob[32:]))
    with pytest.raises(ValueError, match=match):
        deserialize_binlut(blob, row_alignment=128)


def test_trilinear_reproduces_mixed_terms_on_nonuniform_knots():
    axes = tuple(np.array(points) for points in ([0, .2, 1], [0, .7, 1], [0, .4, 1]))

    def evaluate(nodes):
        b, g, r = np.meshgrid(*nodes, indexing="ij")
        return np.stack((r * g * b + .5 * b, r * g - .25 * g * b, .2 + r * b + g), axis=-1)

    lut = Lut3D(evaluate(axes), axes)
    target = np.linspace(0, 1, 11)
    np.testing.assert_allclose(resample_trilinear(lut, 11), evaluate((target,) * 3), rtol=0, atol=5e-16)


def test_lut_presets():
    identity = generate_lut("identity", 5).values
    swap = generate_lut("swap_rb", 5).values
    cyan = generate_lut("mono_cyan", 5).values
    np.testing.assert_array_equal(swap, identity[..., [2, 1, 0]])
    np.testing.assert_array_equal(cyan[..., 0], 0)
    np.testing.assert_array_equal(cyan[..., 1], cyan[..., 2])
    np.testing.assert_allclose(cyan[0, 0, 4], [0, .2126, .2126])
    np.testing.assert_allclose(cyan[-1, -1, -1], [0, 1, 1])


def _cube_text(header):
    return '\ufeffTITLE "test # title" # comment\n' + header + "\nLUT_3D_SIZE 2\n" + "\n".join(
        f"{r} {g} {b}" for b in (0, 1) for g in (0, 1) for r in (0, 1)) + "\n"


def test_cube_domain_and_r_fastest_input(tmp_path):
    source = tmp_path / "sample.CUBE"
    source.write_text(_cube_text("DOMAIN_MIN 0.25 -1 0\nDOMAIN_MAX 0.75 1 2"), encoding="utf-8")
    actual = resample_trilinear(load_lut(source), 5)
    np.testing.assert_allclose(actual[1, 3, 2], [.5, .875, .125])
    np.testing.assert_allclose(actual[4, 0, 0], [0, .5, .5])
    np.testing.assert_allclose(actual[0, 4, 4], [1, 1, 0])


def test_cube_resolve_range_and_output_clipping(tmp_path):
    source = tmp_path / "resolve.cube"
    source.write_text(_cube_text("LUT_3D_INPUT_RANGE 0.25 0.75").replace("0 0 0\n", "-0.1 1.5 .5\n"),
                      encoding="utf-8")
    lut = load_lut(source)
    np.testing.assert_allclose(resample_trilinear(lut, 3)[0, 0, 0], [-.1, 1.5, .5])
    _, codes = deserialize_binlut(compile_binlut(lut, 17))
    np.testing.assert_array_equal(codes[0, 0, 0], [0, 4095, 2048])


@pytest.mark.parametrize("size", [9, 17])
def test_vlt_uses_12_bit_values_and_panasonic_code_knots(tmp_path, size):
    source = tmp_path / "sample.vlt"
    rows = [f"{4095 if r == size - 2 else 0} {int(g == 1) * 1024} {int(b == 1) * 2048}"
            for b in range(size) for g in range(size) for r in range(size)]
    source.write_text('# panasonic vlt file version 1.0\n# source vlt file ""\n'
                      f"LUT_3D_SIZE {size}\n\n" + "\n".join(rows), encoding="ascii")
    actual = resample_trilinear(load_lut(source), size)
    step = 4096 // (size - 1)
    normalized = 4095 / 4096
    np.testing.assert_allclose(actual[1, 1, 0], [0, 1024 / 4095 * normalized, 2048 / 4095 * normalized])
    expected_peak = ((size - 2) * 4095 / (size - 1) - (size - 3) * step) / step
    assert actual[0, 0, -2, 0] == pytest.approx(expected_peak, rel=0, abs=1e-14)
    assert actual[0, 0, -1, 0] == 0


@pytest.mark.parametrize("suffix,content,match", [
    ("cube", "1 2 3", "LUT_3D_SIZE"),
    ("cube", "LUT_3D_SIZE 2\n0 0 0", "expected 8 RGB rows"),
    ("cube", "LUT_3D_SIZE 2\n" + "0 0 0\n" * 9, "extra RGB"),
    ("cube", "LUT_1D_SIZE 2\n", "shapers"),
    ("cube", "LUT_3D_SIZE 2\n" + "nan 0 0\n" * 8, "finite"),
    ("cube", "DOMAIN_MIN 1 0 0\nLUT_3D_SIZE 2\n" + "0 0 0\n" * 8, "input domain"),
    ("vlt", "LUT_3D_SIZE 17\n4096 1 0", "0..4095"),
    ("vlt", "LUT_3D_SIZE 17\n0.5 1 0", "invalid literal"),
])
def test_rejects_malformed_lut(tmp_path, suffix, content, match):
    source = tmp_path / f"invalid.{suffix}"
    source.write_text(content, encoding="ascii")
    with pytest.raises(ValueError, match=match):
        load_lut(source)


@pytest.mark.parametrize("kwargs,match", [
    ({"grid_size": 11}, "17 or 33"),
    ({"pixel_fmt": 3}, "pixel_fmt"),
    ({"axis_order": "RGB"}, "axis order"),
    ({"row_alignment": 0}, "positive integer"),
    ({"row_alignment": 2**32}, "uint32 size"),
    ({"flags": 8}, "flags"),
])
def test_rejects_invalid_compile_parameters(kwargs, match):
    with pytest.raises(ValueError, match=match):
        compile_binlut(generate_lut("identity", 2), **({"grid_size": 17} | kwargs))


def test_cli_default_grid_sizes(tmp_path):
    script = Path(__file__).with_name("lut_compiler.py")
    source = tmp_path / "sample.cube"
    source.write_text(_cube_text(""), encoding="utf-8")
    result = subprocess.run([sys.executable, "-B", str(script), "--input", str(source),
                             "--output-dir", str(tmp_path)], check=True, capture_output=True, text=True)
    paths = [Path(path) for path in result.stdout.splitlines()]
    assert [path.name for path in paths] == ["sample-17.binlut", "sample-33.binlut"]
    assert [deserialize_binlut(path.read_bytes())[0].grid_size for path in paths] == [17, 33]
