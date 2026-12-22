"""Offline regression from RGB LUT baking through the C NV16/NV12 paths."""

import ctypes
import json
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

from tools.lut_codec import s1_lut_bake as bake


@pytest.fixture(scope="module")
def c_core(tmp_path_factory):
    cc = shutil.which("cc") or shutil.which("gcc")
    assert cc, "A host C99 compiler (cc or gcc) is required"
    source = Path(__file__).resolve().parent / "ycbcr17_ref" / "lut17_core.c"
    library = tmp_path_factory.mktemp("baked_ycbcr17") / "liblut17.so"
    subprocess.run(
        [cc, "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIC", "-shared",
         source, "-o", library],
        check=True,
    )
    core = ctypes.CDLL(str(library))
    for name in ("lut17_nv16", "lut17_nv12"):
        apply = getattr(core, name)
        apply.argtypes = [
            ctypes.POINTER(ctypes.c_uint8), ctypes.POINTER(ctypes.c_int8),
            ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint8), ctypes.c_int,
        ]
        apply.restype = ctypes.c_int
    return core


def _bake_and_extract(grid):
    tables = bake.S1LutTables.synthetic_identity()
    slot = bake.bake_s1_slot_blob(grid, tables)
    blob = bake.bake_ycbcr17_blob(9, grid)
    title, extracted_slot, extracted_blob = bake.unpack_s1l1_container(
        bake.pack_s1l1_container("FRAME_TEST", slot, blob)
    )
    assert (title, extracted_slot, extracted_blob) == ("FRAME_TEST", slot, blob)
    return extracted_blob


@pytest.fixture(scope="module")
def identity_blob():
    return _bake_and_extract(bake.make_identity_9cube())


def _apply_frame(apply, blob, width, y_codes, chroma_codes):
    words = struct.unpack("<4913I", blob)
    lut = (ctypes.c_uint32 * len(words))(*words)
    y = (ctypes.c_uint8 * len(y_codes))(*y_codes)
    c = (ctypes.c_int8 * len(chroma_codes))(*(code - 128 for code in chroma_codes))
    assert apply(y, c, width, len(y) // width, width, width, lut, None, 0) == 0
    return list(y), [code + 128 for code in c]


@pytest.mark.parametrize("format_name,chroma_rows", [("nv16", 2), ("nv12", 1)])
def test_identity_gray_ramp(c_core, identity_blob, format_name, chroma_rows):
    y_codes = list(range(256)) + list(reversed(range(256)))
    chroma_codes = [128] * (256 * chroma_rows)
    actual = _apply_frame(
        getattr(c_core, f"lut17_{format_name}"), identity_blob, 256, y_codes, chroma_codes
    )
    assert actual == (y_codes, chroma_codes)


@pytest.mark.parametrize("format_name,chroma_rows", [("nv16", 2), ("nv12", 1)])
def test_identity_color_chart(c_core, identity_blob, format_name, chroma_rows):
    # Six 2x2 color tiles, with distinct luma values in each tile.
    chart = [
        (105, 106, 165), (138, 90, 108), (96, 165, 110),
        (155, 99, 151), (116, 155, 151), (171, 148, 95),
    ]
    width = 2 * len(chart)
    y_codes = [y + delta for row in ((0, 3), (7, 10)) for y, _, _ in chart for delta in row]
    chroma_codes = [code for _, cb, cr in chart for code in (cb, cr)] * chroma_rows
    actual_y, actual_chroma = _apply_frame(
        getattr(c_core, f"lut17_{format_name}"), identity_blob, width, y_codes, chroma_codes
    )
    assert max(abs(a - b) for a, b in zip(actual_y + actual_chroma, y_codes + chroma_codes)) <= 2


def test_swap_rb_nv16(c_core):
    blob = _bake_and_extract([(b, g, r) for r, g, b in bake.make_identity_9cube()])
    # Full-range BT.601 encodings of RGB (224, 24, 24) and (24, 24, 224).
    red_y, red_cb, red_cr = 84, 94, 228
    blue_y, blue_cb, blue_cr = 47, 228, 112
    actual_y, actual_chroma = _apply_frame(
        c_core.lut17_nv16, blob, 4,
        [red_y, red_y, blue_y, blue_y], [red_cb, red_cr, blue_cb, blue_cr],
    )
    expected = [blue_y, blue_y, red_y, red_y, blue_cb, blue_cr, red_cb, red_cr]
    assert max(abs(a - b) for a, b in zip(actual_y + actual_chroma, expected)) <= 2


def test_identity_clips_out_of_gamut_node(identity_blob):
    # Y=255, Cb=0, Cr=128 maps to clipped RGB (255, 255, 28.184).
    offset = (8 * 17 * 17 + 16) * 4
    assert identity_blob[offset : offset + 4] == bytes((229, 15, 146, 0))


@pytest.mark.parametrize("size", [9, 17, 33, 65])
def test_strength_on_gray_axis(size):
    black_grid = [(0.0, 0.0, 0.0)] * size ** 3
    start = (8 * 17 + 8) * 17 * 4
    for strength in (0.0, 0.25):
        blob = bake.bake_ycbcr17_blob(size, black_grid, strength)
        nodes = (*range(0, 256, 16), 255)
        expected = [bytes((round(y * (1 - strength)), 128, 128, 0)) for y in nodes]
        assert blob[start : start + 17 * 4] == b"".join(expected)


@pytest.mark.parametrize("extension", ["cube", "vlt"])
def test_cli_container_headers(tmp_path, identity_blob, extension):
    source = tmp_path / f"identity.{extension}"
    grid = bake.make_identity_9cube()
    if extension == "vlt":
        grid = [tuple(round(channel * 4032) for channel in row) for row in grid]
    source.write_text(
        "LUT_3D_SIZE 9\n" + "".join(f"{r} {g} {b}\n" for r, g, b in grid),
        encoding="ascii",
    )
    tables = bake.S1LutTables.synthetic_identity()
    tables_file = tmp_path / "tables.json"
    tables_file.write_text(json.dumps({"map_b74a44": tables.map_b74a44}), encoding="ascii")
    output = tmp_path / "output.s1l"
    command = [
        sys.executable, "-B", bake.__file__, "--input", str(source), "--tables", str(tables_file),
        "--title", "CLI_TEST", "--out-s1l", str(output),
    ]
    expected_slot = bake.bake_s1_slot_blob(bake.make_identity_9cube(), tables)
    for extra_args, flags, y_offset, ycbcr in (
        ([], 1, 0, b""),
        (["--with-ycbcr17"], 3, 2984, identity_blob),
    ):
        subprocess.run([*command, *extra_args], check=True, capture_output=True)
        blob = output.read_bytes()
        assert len(blob) == (22636 if extra_args else 2984)
        assert struct.unpack_from("<4sHHIIIII24s12s", blob) == (
            b"S1L1", 1, flags, zlib.crc32(blob[64:]), 64, 2920, y_offset, len(ycbcr),
            b"CLI_TEST".ljust(24, b"\0"), bytes(12),
        )
        assert bake.unpack_s1l1_container(blob) == ("CLI_TEST", expected_slot, ycbcr)
        assert bake.verify_s1l1_container(blob) == ("CLI_TEST", expected_slot)


@pytest.mark.parametrize(
    "offset,encoding,value",
    [
        (0, "<4s", b"S5L1"), (4, "<H", 2), (6, "<H", 7), (6, "<H", 2), (6, "<H", 1),
        (12, "<I", 63), (16, "<I", 2919), (20, "<I", 2983), (24, "<I", 19651),
    ],
)
def test_unpack_rejects_invalid_header(identity_blob, offset, encoding, value):
    slot = bake.bake_s1_slot_blob(bake.make_identity_9cube(), bake.S1LutTables.synthetic_identity())
    blob = bytearray(bake.pack_s1l1_container("BAD_HEADER", slot, identity_blob))
    struct.pack_into(encoding, blob, offset, value)
    with pytest.raises(ValueError):
        bake.unpack_s1l1_container(bytes(blob))


def test_unpack_rejects_invalid_payload(identity_blob):
    slot = bake.bake_s1_slot_blob(bake.make_identity_9cube(), bake.S1LutTables.synthetic_identity())
    blob = bake.pack_s1l1_container("BAD_PAYLOAD", slot, identity_blob)
    with pytest.raises(ValueError, match="CRC32"):
        bake.unpack_s1l1_container(blob[:-1] + bytes((blob[-1] ^ 1,)))
    for payload in (blob[64:-1], blob[64:] + b"\0"):
        header = bytearray(blob[:64])
        struct.pack_into("<I", header, 8, zlib.crc32(payload))
        with pytest.raises(ValueError, match="容器长度"):
            bake.unpack_s1l1_container(bytes(header) + payload)
