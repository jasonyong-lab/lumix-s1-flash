import ctypes
import re
import shutil
import subprocess
from pathlib import Path

import pytest


SOURCE = Path(__file__).resolve().parent / "ycbcr17_ref"
CFLAGS = ["-O3", "-std=c99", "-ffreestanding", "-fno-builtin", "-Wall", "-Wextra", "-Werror"]
ARM_FLAGS = ["-mcpu=cortex-a7", "-mthumb", "-mfpu=neon", "-mfloat-abi=softfp"]
SOURCES = [SOURCE / "lut17_core.c", SOURCE / "lut17_neon.c"]

# Keep the full comparison in C to avoid millions of Python-to-C calls.
HARNESS = r"""
#include "lut17_neon.h"

static uint32_t next_value(uint32_t *state)
{
    *state ^= *state << 13;
    *state ^= *state >> 17;
    *state ^= *state << 5;
    return *state;
}

static void fill_lut(uint32_t *lut)
{
    uint32_t state = 0x17a7;

    for (unsigned i = 0; i < LUT17_NODE_COUNT; ++i)
        lut[i] = next_value(&state) & 0xffffffu;
}

uint32_t check_pixels(void)
{
    uint32_t lut[LUT17_NODE_COUNT];

    fill_lut(lut);
    for (uint32_t code = 0; code < 0x1000000u; ++code) {
        uint8_t y = (uint8_t)code, cb = (uint8_t)(code >> 8), cr = (uint8_t)(code >> 16);

        for (unsigned bias = 0; bias < 16; ++bias) {
            if (lut17_pixel_branchless(lut, y, cb, cr, bias) != lut17_pixel(lut, y, cb, cr, bias))
                return 1 + (code << 4) + bias;
        }
    }
    return 0;
}

static int same_bytes(const void *a, const void *b, size_t length)
{
    const uint8_t *left = a, *right = b;

    for (size_t i = 0; i < length; ++i) {
        if (left[i] != right[i])
            return 0;
    }
    return 1;
}

int check_frames(void)
{
    enum { GUARD = 5, FRAME_BYTES = 3 * 1665 + 2 * GUARD };
    const size_t widths[] = {2, 14, 16, 18, 30, 32, 1620};
    const uint8_t edges[] = {0, 1, 15, 16, 127, 128, 239, 240, 247, 248, 254, 255};
    uint32_t lut[LUT17_NODE_COUNT], state = 0xa716;
    uint8_t lut_y[LUT17_NODE_COUNT], y[FRAME_BYTES], want_y[FRAME_BYTES];
    int8_t c[FRAME_BYTES], want_c[FRAME_BYTES];

    fill_lut(lut);
    for (unsigned i = 0; i < LUT17_NODE_COUNT; ++i)
        lut_y[i] = (uint8_t)lut[i];

    for (size_t i = 0; i < sizeof(widths) / sizeof(widths[0]); ++i) {
        size_t width = widths[i];

        for (unsigned layout = 0; layout < 3; ++layout) {
            size_t height = layout == 2 ? 1 : 3;
            size_t ys = layout == 2 ? SIZE_MAX : width + (layout ? 11 : 0);
            size_t cs = layout == 2 ? SIZE_MAX : width + (layout ? 45 : 0);
            size_t y_bytes = (height - 1) * ys + width + 2 * GUARD;
            size_t c_bytes = (height - 1) * cs + width + 2 * GUARD;

            for (int dither = 0; dither >= -1; --dither) {
                for (int have_y = 0; have_y <= 1; ++have_y) {
                    const uint8_t *odd_lut = have_y ? lut_y : NULL;

                    for (size_t j = 0; j < y_bytes; ++j)
                        want_y[j] = y[j] = (uint8_t)next_value(&state);
                    for (size_t j = 0; j < c_bytes; ++j)
                        want_c[j] = c[j] = (int8_t)((int)(next_value(&state) & 255u) - 128);
                    for (size_t row = 0; row < height; ++row) {
                        for (size_t x = 0; x < width && x < sizeof(edges); ++x) {
                            size_t yi = GUARD + row * ys + x, ci = GUARD + row * cs + x;
                            unsigned chroma = edges[(5 * x + row) % sizeof(edges)];

                            want_y[yi] = y[yi] = edges[(x + row) % sizeof(edges)];
                            want_c[ci] = c[ci] = (int8_t)((int)chroma - 128);
                        }
                    }

                    if (lut17_nv16(want_y + GUARD, want_c + GUARD, width, height,
                                   ys, cs, lut, odd_lut, dither) != 0 ||
                        lut17_nv16_neon(y + GUARD, c + GUARD, width, height,
                                        ys, cs, lut, odd_lut, dither) != 0 ||
                        !same_bytes(y, want_y, y_bytes) || !same_bytes(c, want_c, c_bytes))
                        return (int)(1 + i * 12 + layout * 4 + (-dither) * 2 + have_y);
                }
            }
        }
    }
    return 0;
}

int check_invalid(void)
{
    uint8_t y[8] = {0x5a};
    int8_t c[8] = {-37};
    uint32_t lut[LUT17_NODE_COUNT];
    const struct {
        uint8_t *y;
        int8_t *c;
        size_t width, height, ys, cs;
        const uint32_t *lut;
        int expected;
    } cases[] = {
        {NULL, NULL, 0, 3, 0, 0, NULL, 0},
        {NULL, NULL, 3, 0, 0, 0, NULL, 0},
        {y, c, 3, 2, 4, 4, lut, -1},
        {y, c, 4, 2, 3, 4, lut, -1},
        {y, c, 4, 2, 4, 3, lut, -1},
        {y, c, 4, 2, SIZE_MAX, 4, lut, -1},
        {y, c, 4, 2, 4, SIZE_MAX, lut, -1},
        {y, c, 4, SIZE_MAX, 4, 4, lut, -1},
        {NULL, c, 4, 2, 4, 4, lut, -1},
        {y, NULL, 4, 2, 4, 4, lut, -1},
        {y, c, 4, 2, 4, 4, NULL, -1},
    };

    fill_lut(lut);
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); ++i) {
        if (lut17_nv16_neon(cases[i].y, cases[i].c, cases[i].width, cases[i].height,
                            cases[i].ys, cases[i].cs, cases[i].lut, NULL, 1) != cases[i].expected ||
            !same_bytes(y, (uint8_t[8]){0x5a}, sizeof(y)) ||
            !same_bytes(c, (int8_t[8]){-37}, sizeof(c)))
            return (int)(i + 1);
    }
    return 0;
}
"""


def _run(*args, cwd=None):
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc


@pytest.fixture(scope="module")
def host_harness(tmp_path_factory):
    cc = shutil.which("cc") or shutil.which("gcc")
    assert cc, "A host C99 compiler (cc or gcc) is required"
    build = tmp_path_factory.mktemp("lut17_neon_host")
    harness = build / "harness.c"
    harness.write_text(HARNESS, encoding="ascii")
    library = build / "liblut17_neon.so"
    _run(
        cc, *CFLAGS, "-fPIC", "-shared", "-I", SOURCE, *SOURCES, harness, "-o", library
    )
    binary = ctypes.CDLL(str(library))
    for name, result in (
        ("check_pixels", ctypes.c_uint32),
        ("check_frames", ctypes.c_int),
        ("check_invalid", ctypes.c_int),
    ):
        function = getattr(binary, name)
        function.argtypes = []
        function.restype = result
    return binary


def test_cortex_a7_objects(tmp_path):
    for source in SOURCES:
        flags = ARM_FLAGS if source.stem == "lut17_neon" else [*ARM_FLAGS[:2], "-mfloat-abi=soft"]
        obj = tmp_path / source.with_suffix(".o").name
        build = _run("arm-none-eabi-gcc", *flags, *CFLAGS, "-c", source, "-o", obj)
        assert not build.stderr
        report = _run("arm-none-eabi-size", "-A", obj).stdout
        print(report.strip())
        sections = {
            name: int(size)
            for name, size in re.findall(
                r"^\s*(\.\S+)\s+(\d+)\s+\d+\s*$", report, re.MULTILINE
            )
        }
        assert sections[".text"] > 0
        assert sections[".data"] == sections[".bss"] == 0
        if source.stem == "lut17_neon":
            assert sections[".rodata"] >= 16
            disassembly = _run(
                "arm-none-eabi-objdump",
                "-d",
                "--no-show-raw-insn",
                "--disassemble=lut17_nv16_neon",
                obj,
            ).stdout
            instructions = re.findall(
                r"^\s*[0-9a-f]+:\s+([\w.]+)\s", disassembly, re.MULTILINE
            )
            for mnemonic in (
                "vld2.8",
                "veor",
                "vtbl.8",
                "vmull.u8",
                "vmlal.u8",
                "vuzp.8",
                "vshrn.i16",
                "vst2.8",
            ):
                assert mnemonic in instructions
            begin = instructions.index("vld2.8")
            end = len(instructions) - instructions[::-1].index("vst2.8")
            # A literal pool can add an unconditional jump with some compilers.
            branch = re.compile(
                r"(?:b(?:eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)|blx?|cbn?z)(?:\.[nw])?"
            )
            assert not [op for op in instructions[begin:end] if branch.fullmatch(op)]


def test_branchless_pixel_exhaustive(host_harness):
    mismatch = host_harness.check_pixels()
    if mismatch:
        code, bias = divmod(mismatch - 1, 16)
        pytest.fail(f"Y/Cb/Cr={(code & 255, code >> 8 & 255, code >> 16)}, bias={bias}")


def test_nv16_frames_and_guards(host_harness):
    assert host_harness.check_frames() == 0


def test_nv16_invalid_geometry_does_not_write(host_harness):
    assert host_harness.check_invalid() == 0
