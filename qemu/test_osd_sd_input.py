"""MC892 host core, QEMU 8.2.2 board, and frame/control regressions."""

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shlex
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib

if __package__:
    from .mc892_menu_harness import frame_stats
    from .mc892_screen import send_control
else:
    from mc892_menu_harness import frame_stats
    from mc892_screen import send_control

HERE = Path(__file__).resolve().parent
SOURCES = [HERE / "mc892_osd_gpu.c", HERE / "mc892_sd_input.c"]
if not __package__:
    sys.path.insert(0, str(HERE.parent))
import s1_dmp_gpu as dmp
from qemu.local_socket import endpoint
from qemu.fixtures.dmp_t4a1c import CAPTURE_SHA256, capture_path

DMP_TARGET = 0x08CBE800
DMP_LISTS = (0x10000, 0x50000)


def dmp_path(*points):
    path = []
    for opcode, *xy in points:
        path.append(opcode << (24 if opcode <= 0xFF else 16))
        path.extend(struct.unpack(f"<{len(xy)}I", struct.pack(f"<{len(xy)}f", *xy)))
    return tuple(path)


def dmp_rect(width, height):
    return dmp_path((0x28, 0, 0), (0x29, 0, height),
                    (0x28, width, height), (0x29, width, 0))


def dmp_job(path, *, width=6, height=4, address=DMP_TARGET, color=0xFF302010,
            pixel=(), setup=True, dependency=0xFFFF, sequence=0x10001):
    def writes(registers):
        return tuple(word for args in registers for word in dmp.register_write(*args))

    geometry = [(0x85, dependency)]
    paints = []
    if setup:
        geometry += [(0x40, 0x3F0000), (0x44, 0x3F0000), (0x48, 0x3F0000), (0x60, 0x100)]
        dimensions = height << 16 | width
        paints = [(0x1A2, 0), (0x1A3, dimensions), (0x1A4, address), (0xA3, dimensions),
                  (0x184, 8), (0x185, color)]
    return (writes(geometry) + path + writes([(0x7C, 1, 1)]),
            writes([*paints, *pixel, (0xA6, sequence), (0x1A6, 1, 1)]))


def dmp_lists(streams, addresses=DMP_LISTS, counts=None):
    data = tuple(dmp.packed(tuple(words) + (0,) * (len(words) % 2)) for words in streams)
    if counts is None:
        counts = tuple(len(lane) // 8 for lane in data)
    return list(zip(addresses, counts, data, strict=True))

# Public APIs only. Literal bus addresses, hardware encodings and IRQ expectations
# are independent of the implementation's register tables.
HARNESS = r"""
#include "mc892_osd_gpu.h"
#include "mc892_sd_input.h"
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t ram[4096], image[2048];
static MC892OSD gpu;
static MC892SDInput sd;
static unsigned events[100], n_events, copies;
static const uint32_t gpu_base = 0x7c168000, sd_base = 0x7c300000, dma_base = 0x7c300800;

static void irq(void *opaque, unsigned id, bool level)
{
    (void)opaque;
    assert(n_events < 100);
    events[n_events++] = id * 2 + level;
}

static void event(unsigned index, unsigned id, bool level)
{
    assert(index < n_events && events[index] == id * 2 + level);
}

static bool transfer(void *opaque, uint32_t addr, uint8_t *buf, size_t n, bool to_guest)
{
    (void)opaque;
    if (addr > sizeof(ram) || n > sizeof(ram) - addr) {
        return false;
    }
    copies++;
    if (to_guest) {
        memcpy(ram + addr, buf, n);
    } else {
        memcpy(buf, ram + addr, n);
    }
    return true;
}

static bool read_frame(void *opaque, uint64_t pa, void *dst, size_t n)
{
    (void)opaque;
    if (pa > sizeof(ram) || n > sizeof(ram) - pa) {
        return false;
    }
    memcpy(dst, ram + pa, n);
    return true;
}

static uint32_t gr(uint64_t a)
{
    uint32_t v;
    assert(mc892_osd_read(&gpu, gpu_base + a, 4, &v));
    return v;
}

static void gw(uint32_t a, uint32_t v)
{
    assert(mc892_osd_write(&gpu, gpu_base + a, 4, v));
}

static uint32_t rd(uint32_t a)
{
    uint64_t v;
    assert(mc892_sd_read(&sd, a, 4, &v));
    return v;
}

static void wr(uint32_t a, uint32_t v)
{
    assert(mc892_sd_write(&sd, a, 4, v));
}

static void gpu_registers(void)
{
    uint32_t v;
    for (unsigned off = 0; off < 0x20f4; off += 4) {
        assert(mc892_osd_read(&gpu, gpu_base + off, 4, &v) && !v);
        gw(off, 0);
    }
    const unsigned args[] = {0x10, 0x14, 0x18, 0x10d4, 0x10dc, 0x10e4,
                             0x10ec, 0x20e0, 0x20e8, 0xe0, 0xe4, 0xe8, 0xec};
    for (unsigned i = 0; i < sizeof(args) / sizeof(args[0]); i++) {
        gw(args[i], 0x11223300 + i);
        assert(gr(args[i]) == 0x11223300 + i);
    }
    assert(mc892_osd_write(&gpu, gpu_base + 0x11, 1, 0x77));
    assert(mc892_osd_write(&gpu, gpu_base + 0x12, 2, 0xef98));
    assert(gr(0x10) == 0xef987700);
    assert(mc892_osd_read(&gpu, gpu_base + 0x11, 1, &v) && v == 0x77);
    gw(0x10d0, 1); gw(0x10e0, 2); gw(0x20f0, 2);
    gw(0x34, UINT32_MAX); gw(0x58, UINT32_MAX);
    assert(!gr(0x34) && !(gr(0x58) & (1u << 26)) && !n_events);
    assert(!mc892_osd_read(&gpu, gpu_base + 0x20f4, 1, &v));
    assert(!mc892_osd_write(&gpu, gpu_base + 1, 2, 0));
    assert(!mc892_osd_read(&gpu, gpu_base, 8, &v));
    assert(!mc892_osd_read(&gpu, gpu_base, 0, &v));
    assert(!mc892_osd_write(&gpu, UINT64_MAX, 1, 0));
    assert(!mc892_osd_read(&gpu, gpu_base, 4, NULL));
}

static void gpu_irq(void)
{
    gw(0x10d0, 0x10001); gw(0x10e0, 1);
    gw(0x20f0, 1); gw(0x1c, 0x31);
    event(0, 256, true);
    assert(n_events == 1 && gr(0x34) == 0x80000000 && (gr(0x58) & (1u << 26)));
    gw(0x1020, 0);
    assert(n_events == 1 && gr(0x34) == 0x80000000);
    gw(0x1800, 0);
    event(1, 256, false); event(2, 257, true);
    assert(gr(0x34) == 0x04000000);
    gw(0x1c, 0);
    event(3, 257, false); event(4, 258, true);
    assert(gr(0x34) == 0x40000000);
    gw(0xc18, 0);
    event(5, 258, false);
    assert(!gr(0x34));
    gw(0x1214, 1);
    gr(0x1200);
    assert(gr(0x58) & (1u << 26));
    gw(0x1214, 0x01000000);
    assert(gr(0x58) & (1u << 26));
    gr(0x1200);
    assert(!(gr(0x58) & (1u << 26)));
    gw(0x10e0, 1);
    event(6, 256, true);
    mc892_osd_reset(&gpu);
    event(7, 256, false);
    assert(!gr(0x10e0) && !gr(0x58) && !gr(0x34));
    gw(0x20f0, 1);
    event(8, 258, true);
}

static void lcd_vd(void)
{
    uint32_t v;
    assert(mc892_osd_write(&gpu, 0x7c050efc, 4, 0x1234));
    assert(mc892_osd_write(&gpu, 0x7c050ef0, 4, 0x100));
    assert(!n_events);
    assert(mc892_osd_vd(&gpu, 232, true));
    event(0, 232, true);
    assert(mc892_osd_read(&gpu, 0x7c050ef0, 4, &v) && v == 0x08000100);
    assert(mc892_osd_write(&gpu, 0x7c050ef3, 1, 0));
    assert(mc892_osd_read(&gpu, 0x7c050ef0, 4, &v) && v == 0x08000100);
    assert(n_events == 1 && mc892_osd_vd(&gpu, 232, true) && n_events == 1);
    assert(mc892_osd_write(&gpu, 0x7c050ef0, 4, v | 0x100));
    event(1, 232, false);
    assert(mc892_osd_vd(&gpu, 230, false));
    event(2, 230, true);
    assert(mc892_osd_read(&gpu, 0x7c050ef0, 4, &v) && v == 0x100);
    assert(mc892_osd_write(&gpu, 0x7c050ef1, 1, 1));
    event(3, 230, false);
    assert(mc892_osd_read(&gpu, 0x7c050efc, 4, &v) && v == 0x1234);
    assert(!mc892_osd_read(&gpu, 0x7c050ef4, 4, &v));
    assert(!mc892_osd_vd(&gpu, 231, false) && n_events == 4);

    assert(mc892_osd_vd(&gpu, 233, true));
    event(4, 233, true);
    event(5, 233, false);
    assert(!gpu.vd_pending);
    mc892_osd_vd_pair(&gpu, false);
    event(6, 233, true);
    event(7, 233, false);
    event(8, 232, true);
    event(9, 232, false);
    assert(n_events == 10 && !gpu.vd_pending);
    assert(mc892_osd_read(&gpu, 0x7c050ef0, 4, &v) && v == 0x100);
    assert(mc892_osd_write(&gpu, 0x7c05ab04, 4, 1));
    assert(mc892_osd_write(&gpu, 0x7c05ab90, 4, 0x3020));
    assert(mc892_osd_write(&gpu, 0x7c05ab91, 1, 0x40));
    assert(mc892_osd_read(&gpu, 0x7c05ab04, 4, &v) && v == 1);
    assert(mc892_osd_read(&gpu, 0x7c05ab90, 4, &v) && v == 0x4020);
    assert(mc892_osd_read(&gpu, 0x7c05abb0, 4, &v) && !v);
    assert(!mc892_osd_read(&gpu, 0x7c05abb4, 4, &v));
    mc892_osd_reset(&gpu);
    assert(mc892_osd_read(&gpu, 0x7c05ab04, 4, &v) && !v);
}

static void frame_capture(void)
{
    uint8_t out[17] = {0};
    MC892Frame f = {0, 1664, 1200, 0, MC892_RGBA};
    assert(mc892_frame_size(&f) == 7987200);
    assert(!mc892_frame_size(NULL));
    f = (MC892Frame){16, 2, 2, 12, MC892_RGBA};
    memset(ram + 16, 0x43, 8);
    memset(ram + 28, 0x56, 8);
    assert(mc892_frame_capture(&f, read_frame, NULL, out, sizeof(out)));
    assert(!memcmp(out, ram + 16, 8) && !memcmp(out + 8, ram + 28, 8) && !out[16]);
    assert(!mc892_frame_capture(&f, read_frame, NULL, out, 15));
    assert(!mc892_frame_capture(&f, NULL, NULL, out, 16));
    f.address = 4080;
    assert(!mc892_frame_capture(&f, read_frame, NULL, out, 16));
    f.address = UINT64_MAX - 18;
    assert(!mc892_frame_size(&f));
    f.address--; assert(mc892_frame_size(&f) == 16);
    f.stride = 7; assert(!mc892_frame_size(&f));
    f = (MC892Frame){0, 2, 2, 0, MC892_RGB565_LE};
    assert(mc892_frame_size(&f) == 8);
    f.format = MC892_YUYV422; assert(mc892_frame_size(&f) == 8);
    f.width = 3; assert(!mc892_frame_size(&f));
    f.width = UINT32_MAX; f.height = UINT32_MAX; f.format = MC892_RGBA;
    assert(!mc892_frame_size(&f));
    f.width = 1; f.height = 0; assert(!mc892_frame_size(&f));
    f.height = 1; f.format = (MC892PixelFormat)77; assert(!mc892_frame_size(&f));
}

static void cmd(unsigned opcode, uint32_t arg)
{
    wr(sd_base + 0x10, arg & 0xffff);
    wr(sd_base + 0x18, arg >> 16);
    wr(sd_base, opcode);
}

static uint32_t response_word(void)
{
    return rd(sd_base + 0x30) | (rd(sd_base + 0x38) << 16);
}

static void setup_dma(bool reading, uint32_t addr)
{
    wr(dma_base + 0x20, reading ? 0x10031 : 0x31);
    wr(dma_base + 0x80, addr);
}

static void insert(void)
{
    assert(mc892_sd_attach_memory(&sd, image, sizeof(image), true));
}

static void sd_commands(void)
{
    wr(0x7f080410, 0xa501);
    assert(rd(0x7f080410) == 0xa511 && !mc892_sd_set_present(&sd, true));
    cmd(8, 0x1aa);
    assert(rd(sd_base + 0x78) & 0x40);
    assert(!mc892_sd_attach_memory(&sd, image, 513, false));
    insert();
    assert(rd(0x7f080410) == 0xa501 && !rd(sd_base + 0x78));
    cmd(0, 0); assert(!response_word());
    cmd(8, 0x1aa); assert(response_word() == 0x1aa);
    cmd(41, 0); assert(response_word() == (1u << 22));
    cmd(55, 0); assert(response_word() & 0x20);
    cmd(41, 0); assert(response_word() == 0xc0ff8000);
    cmd(3, 0); assert(response_word() == 0x10000);
    cmd(7, 0x10000); assert(response_word() == 0x900);
    cmd(13, 0); assert(response_word() == 0x900);
    cmd(16, 512); assert(response_word() == 0x900);
    cmd(16, 1024); assert(response_word() & (1u << 29));
    cmd(12, 0); assert(response_word() == 0x900);
    cmd(63, 0); assert(response_word() == 1u << 22);
    wr(sd_base + 0x38, 0xffff); assert(response_word() == 1u << 22);
    assert(rd(sd_base + 0x70) == 1);
    wr(sd_base + 0x70, ~1u); assert(!rd(sd_base + 0x70));
    assert(mc892_sd_set_present(&sd, false) && rd(0x7f080410) == 0xa511);
    assert(mc892_sd_set_present(&sd, true) && rd(0x7f080410) == 0xa501);
}

static void sd_dma(void)
{
    insert();
    setup_dma(true, 0); cmd(0x7c11, 1); /* Command flags coexist with CMD17. */
    assert(copies == 1 && !memcmp(ram, image + 512, 512));
    assert(rd(sd_base + 0x70) == 5 && rd(dma_base + 0x40) == 0x20000);
    assert(!n_events);
    wr(dma_base + 0x48, ~0x20000u);
    event(0, 87, true);
    wr(dma_base + 0x48, UINT32_MAX);
    event(1, 87, false);
    wr(dma_base + 0x48, 0);
    event(2, 87, true);
    wr(dma_base + 0x40, ~0x10000u); assert(n_events == 3);
    assert(mc892_sd_write(&sd, dma_base + 0x42, 1, 0xfd));
    event(3, 87, false);
    wr(sd_base + 0x20, 0x100); wr(sd_base + 0x28, 2);
    cmd(18, 2);
    assert(copies == 1);
    wr(sd_base + 0x10, 0); wr(sd_base + 0x28, 1); /* Next command's arguments. */
    setup_dma(true, 512);
    assert(copies == 2 && !memcmp(ram + 512, image + 1024, 1024));
    assert(rd(dma_base + 0x40) == 0x20000);
    event(4, 87, true);
    mc892_sd_set_present(&sd, false);
    event(5, 87, false);
    assert(!rd(dma_base + 0x40) && !rd(dma_base + 0x50));
    cmd(17, 0); assert(rd(dma_base + 0x50) == 0x20000 && copies == 2);
    assert(mc892_sd_set_present(&sd, true));
    cmd(17, 1); wr(dma_base + 0x20, 0x10031);
    mc892_sd_set_present(&sd, false); mc892_sd_set_present(&sd, true);
    wr(dma_base + 0x80, 0); assert(copies == 2);
    cmd(12, 0); setup_dma(true, 0); cmd(17, 0); assert(copies == 3);
}

static void sd_bounds(void)
{
    uint64_t v;
    insert();
    wr(dma_base + 0x58, ~0x20000u);
    const uint32_t lbas[] = {4, 0x10000, UINT32_MAX};
    for (unsigned i = 0; i < 3; i++) {
        cmd(17, lbas[i]); setup_dma(true, 0);
        assert(rd(dma_base + 0x50) == 0x20000 && !rd(dma_base + 0x40));
        event(i * 2, 87, true);
        wr(dma_base + 0x50, ~0x20000u);
        event(i * 2 + 1, 87, false);
    }
    wr(sd_base + 0x20, 0x100); wr(sd_base + 0x28, 2);
    cmd(18, 3); setup_dma(true, 0);    /* Cross end of image. */
    cmd(18, 0); setup_dma(true, 3600); /* Across guest RAM end. */
    cmd(17, 0); setup_dma(true, 0xffffff00u);
    cmd(17, 0); setup_dma(false, 0);   /* Direction mismatch. */
    wr(sd_base + 0x28, 0); cmd(18, 0); setup_dma(true, 0);
    wr(sd_base + 0x28, 2); wr(sd_base + 0x20, 0); cmd(18, 0); setup_dma(true, 0);
    wr(sd_base + 0x98, 256); cmd(17, 0); setup_dma(true, 0);
    assert(!copies && !rd(dma_base + 0x40));
    for (unsigned i = 0; i < sizeof(ram); i++) { assert(ram[i] == 0); }
    assert(!mc892_sd_read(&sd, UINT64_MAX, 1, &v));
    assert(!mc892_sd_write(&sd, dma_base + 0x400, 1, 9));
    assert(!mc892_sd_read(&sd, sd_base + 3, 2, &v));
    assert(!mc892_sd_read(&sd, sd_base, 3, &v));
    assert(!mc892_sd_read(&sd, sd_base, 4, NULL));
    assert(!mc892_sd_write(&sd, sd_base - 1, 1, 4));
    wr(sd_base + 0x7fc, 0x12345678);
    assert(mc892_sd_read(&sd, sd_base + 0x7fe, 2, &v) && v == 0x1234);
    wr(dma_base + 0x3fc, 0x12345678); assert(rd(dma_base + 0x3fc) == 0x12345678);
}

static void sd_backends(const char *path, const char *bad)
{
    assert(mc892_sd_attach_file(&sd, path, false));
    assert(!mc892_sd_attach_file(&sd, bad, true));
    assert(!mc892_sd_attach_file(&sd, ".", false));
    assert(!mc892_sd_attach_file(&sd, "absent", false));
    cmd(17, 1); setup_dma(true, 0);
    for (unsigned i = 0; i < 512; i++) { assert(ram[i] == 0x22); }
    memset(ram, 0xab, 1024);
    wr(dma_base + 0x58, 0); cmd(24, 0); setup_dma(false, 0);
    assert(rd(dma_base + 0x50) == 0x10000 && n_events == 1);
    assert(mc892_sd_attach_file(&sd, path, true));
    event(1, 87, false);
    cmd(17, 0); setup_dma(true, 2048); assert(ram[2048] == 0x11);
    wr(sd_base + 0x20, 0x100); wr(sd_base + 0x28, 2);
    cmd(25, 0); setup_dma(false, 0);
    assert(rd(dma_base + 0x40) & 0x10000);
    mc892_sd_detach(&sd);
    assert(!mc892_sd_set_present(&sd, true));
    assert(mc892_sd_attach_file(&sd, path, false));
    cmd(17, 1); setup_dma(true, 2048); assert(ram[2048] == 0xab);
    assert(mc892_sd_attach_memory(&sd, image, sizeof(image), false));
    uint8_t saved[512]; memcpy(saved, image + 512, 512);
    cmd(24, 1); setup_dma(false, 0);
    assert(!memcmp(saved, image + 512, 512));
    insert(); cmd(24, 1); setup_dma(false, 0);
    assert(!memcmp(image + 512, ram, 512));
}

static void sd_paired_mmio(void)
{
    uint64_t v;
    for (uint32_t a = sd_base; a < dma_base + 0x400; a += 4) {
        assert(mc892_sd_read(&sd, a, 4, &v));
        assert(mc892_sd_write(&sd, a, 4, v));
        for (unsigned byte = 0; byte < 4; byte++) {
            assert(mc892_sd_read(&sd, a + byte, 1, &v));
            assert(mc892_sd_write(&sd, a + byte, 1, v));
        }
    }
    insert();
    assert(mc892_sd_write(&sd, sd_base + 0x10, 8, 1));
    assert(mc892_sd_write(&sd, sd_base + 0x18, 8, 0));
    assert(mc892_sd_write(&sd, sd_base, 8, 17));
    assert(mc892_sd_write(&sd, dma_base + 0x20, 8, 0x10031));
    assert(mc892_sd_write(&sd, dma_base + 0x80, 8, UINT64_C(0x100000000)));
    assert(!copies && rd(dma_base + 0x50) == 0x20000 && !rd(dma_base + 0x40));
    assert(mc892_sd_read(&sd, dma_base + 0x80, 8, &v) && v == UINT64_C(0x100000000));
    assert(mc892_sd_write(&sd, dma_base + 0x50, 8, ~UINT64_C(0x20000)));
    assert(!rd(dma_base + 0x50));
    assert(mc892_sd_write(&sd, dma_base + 0x20, 8, 0x10031));
    assert(mc892_sd_write(&sd, dma_base + 0x80, 8, 0));
    assert(mc892_sd_write(&sd, sd_base, 8, 17));
    assert(copies == 1 && !memcmp(ram, image + 512, 512));
    assert(mc892_sd_read(&sd, dma_base + 0x40, 8, &v) && v == 0x20000);
    assert(!mc892_sd_write(&sd, dma_base + 0x3fc, 8, 0));
    assert(!mc892_sd_read(&sd, dma_base + 4, 8, &v));
    assert(!mc892_sd_write(&sd, 0x7f030000, 8, 0));
    assert(!mc892_sd_write(&sd, UINT64_MAX - 7, 8, 0));
}

static void adc_pads(void)
{
    static const unsigned first[] = {0, 20, 27}, count[] = {12, 7, 4};
    for (unsigned bank = 0; bank < 3; bank++) {
        uint32_t base = 0x7f030000 + bank * 0x1000;
        for (unsigned i = 0; i < count[bank]; i++) {
            uint32_t port = base + 0x14 + 4*i;
            unsigned ch = first[bank] + i;
            assert(mc892_set_adc_sample(&sd, bank, ch, 512 + ch));
            wr(port, 1023);
            wr(base + 8, 3); wr(base + 0xc, 0); wr(base, 1);
            assert(!rd(port) && rd(base + 8) == 3);
            wr(base + 0xc, 1u << i); wr(base + 0x58, 3);
            assert(!rd(port) && rd(base + 0x58) == 2);
            wr(base, 3); assert(rd(base) == 2 && rd(port) == 512 + ch);
        }
        assert(!mc892_set_adc_sample(&sd, bank, first[bank] + count[bank], 34));
        assert(!mc892_sd_write(&sd, base + 0x5c, 4, 1));
    }
    assert(!mc892_set_adc_sample(&sd, 1, 19, 0));
    assert(!mc892_set_adc_sample(&sd, 3, 6, 0));
    assert(!mc892_input_dial(&sd, 1024) && mc892_input_dial(&sd, 400));
    assert(rd(0x7f03002c) == 518);
    wr(0x7f03000c, 0x40); wr(0x7f030000, 1); assert(rd(0x7f03002c) == 400);
    const uint32_t pads[] = {0x7f081c2c, 0x7f081c4c, 0x7f081000, 0x7f081038,
                             0x7f08103c, 0x7f08106c, 0x7f08004c, 0x7f082c3c,
                             0x7f080004, 0x7f080068, 0x7f08040c, 0x7f08104c,
                             0x7f081808, 0x7f082000, 0x7f082050, 0x7f082814,
                             0x7f082004};
    assert(MC892_KEY_PADS == sizeof(pads) / sizeof(*pads));
    for (unsigned i = 0; i < MC892_KEY_PADS; i++) {
        wr(pads[i], 0xa5a0);
        assert(mc892_set_pad_level(&sd, pads[i], 1) && rd(pads[i]) == 0xa5b0);
        assert(mc892_input_key(&sd, i, true, false) && rd(pads[i]) == 0xa5a0);
        assert(mc892_input_key(&sd, i, false, false) && rd(pads[i]) == 0xa5b0);
        assert(mc892_input_key(&sd, i, true, true) && rd(pads[i]) == 0xa5b0);
        assert(mc892_input_key(&sd, i, false, true) && rd(pads[i]) == 0xa5a0);
    }
    assert(!mc892_set_pad_level(&sd, pads[0], 2));
    assert(!mc892_set_pad_level(&sd, 0x7f080410, 0));
    assert(!mc892_input_key(&sd, MC892_KEY_PADS, true, false));
    insert(); mc892_sd_reset(&sd);
    assert(!rd(0x7f080410) && !rd(0x7f03002c));
    wr(0x7f03000c, 0x40); wr(0x7f030000, 1); assert(rd(0x7f03002c) == 400);
}

typedef struct {
    uint32_t address, size;
    uint8_t *data;
} ReplayRegion;

typedef struct {
    ReplayRegion regions[4]; /* Target, optional texture, per-submit command lists. */
    unsigned reads, writes;
} ReplayMemory;

static uint8_t *replay_pointer(ReplayMemory *mem, uint64_t pa, uint64_t n, bool write)
{
    for (unsigned i = 0; i < (write ? 1u : 4u); i++) {
        const ReplayRegion *r = &mem->regions[i];
        if (pa >= r->address && pa - r->address <= r->size &&
            n && n <= r->size - (pa - r->address)) {
            return r->data + (pa - r->address);
        }
    }
    return NULL;
}

static bool replay_range(void *opaque, uint64_t pa, uint64_t n, bool write)
{
    return replay_pointer(opaque, pa, n, write) != NULL;
}

static bool replay_read(void *opaque, uint64_t pa, void *dst, size_t n)
{
    ReplayMemory *mem = opaque;
    const uint8_t *p = replay_pointer(mem, pa, n, false);
    assert(p);
    memcpy(dst, p, n);
    mem->reads++;
    return true;
}

static bool replay_write(void *opaque, uint64_t pa, const void *src, size_t n)
{
    ReplayMemory *mem = opaque;
    uint8_t *p = replay_pointer(mem, pa, n, true);
    assert(p);
    memcpy(p, src, n);
    mem->writes++;
    return true;
}

static uint32_t replay_word(FILE *in)
{
    uint8_t b[4];
    assert(fread(b, 1, sizeof(b), in) == sizeof(b));
    return b[0] | (uint32_t)b[1] << 8 | (uint32_t)b[2] << 16 | (uint32_t)b[3] << 24;
}

static void replay_region(FILE *in, ReplayRegion *r, uint32_t address, bool raw)
{
    *r = (ReplayRegion){ .address = address, .size = replay_word(in) };
    assert(r->size <= (64u << 20));
    if (r->size) {
        r->data = calloc(1, r->size);
        assert(r->data);
        if (raw) {
            assert(fread(r->data, 1, r->size, in) == r->size);
        }
    }
}

static void gpu_replay(const char *input, const char *output)
{
    FILE *in = fopen(input, "rb"), *out = fopen(output, "wb");
    assert(in && out);
    ReplayMemory mem = {0};
    replay_region(in, &mem.regions[0], replay_word(in), false);
    replay_region(in, &mem.regions[1], replay_word(in), true);
    unsigned batches = replay_word(in);
    mc892_osd_core_init(&gpu, NULL, NULL);
    mc892_osd_set_dmp_memory(&gpu, (MC892DMPMemory){
        .opaque = &mem, .range = replay_range, .read = replay_read, .write = replay_write,
    });
    mc892_osd_reset(&gpu);
    for (unsigned batch = 0; batch < batches; batch++) {
        for (unsigned lane = 0; lane < 2; lane++) {
            uint32_t addr = replay_word(in), pairs = replay_word(in);
            replay_region(in, &mem.regions[lane + 2], addr, true);
            gw(0x10d4 + lane * 0x10, addr);
            gw(0x10dc + lane * 0x10, pairs);
        }
        unsigned writes = mem.writes, reads = mem.reads;
        gw(0x10d0, 0x10001);
        assert(mem.writes == writes && mem.reads == reads);
        gw(0x10e0, 1);
        for (unsigned i = 2; i < 4; i++) {
            free(mem.regions[i].data);
            mem.regions[i] = (ReplayRegion){0};
        }
    }
    assert(fgetc(in) == EOF);
    assert(fwrite(mem.regions[0].data, 1, mem.regions[0].size, out) == mem.regions[0].size);
    free(mem.regions[0].data);
    free(mem.regions[1].data);
    assert(fclose(in) == 0 && fclose(out) == 0);
    const MC892DMPStats *stats = &gpu.dmp_stats;
    printf("%" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64
           " %" PRIu64 " %u %u %u\n", stats->decoded_packets, stats->completed_jobs,
           stats->rendered_jobs, stats->pixels_written, stats->skipped_primitives,
           stats->failed_jobs, stats->rejected_batches, stats->last_target, mem.reads, mem.writes);
}

int main(int argc, char **argv)
{
    assert(argc >= 2);
    for (unsigned i = 0; i < sizeof(image); i++) { image[i] = (i / 512) * 31 + i; }
    mc892_osd_core_init(&gpu, irq, NULL);
    mc892_sd_core_init(&sd, transfer, irq, NULL);
    if (!strcmp(argv[1], "gpu_registers")) { gpu_registers(); }
    else if (!strcmp(argv[1], "gpu_irq")) { gpu_irq(); }
    else if (!strcmp(argv[1], "gpu_replay") && argc == 4) { gpu_replay(argv[2], argv[3]); }
    else if (!strcmp(argv[1], "lcd_vd")) { lcd_vd(); }
    else if (!strcmp(argv[1], "frame_capture")) { frame_capture(); }
    else if (!strcmp(argv[1], "sd_commands")) { sd_commands(); }
    else if (!strcmp(argv[1], "sd_dma")) { sd_dma(); }
    else if (!strcmp(argv[1], "sd_bounds")) { sd_bounds(); }
    else if (!strcmp(argv[1], "sd_paired_mmio")) { sd_paired_mmio(); }
    else if (!strcmp(argv[1], "sd_backends") && argc == 4) { sd_backends(argv[2], argv[3]); }
    else if (!strcmp(argv[1], "adc_pads")) { adc_pads(); }
    else { return 2; }
    mc892_sd_detach(&sd);
    return 0;
}
"""


def host_library(case, path):
    """Load a temporary host build and release it before directory cleanup."""
    import ctypes
    if os.name == "nt":
        import _ctypes
        import shutil
        # Resolve runtime DLLs from the same directory as the host compiler.
        with os.add_dll_directory(str(Path(shutil.which("gcc")).parent)):
            library = ctypes.CDLL(str(path))
        case.addClassCleanup(_ctypes.FreeLibrary, library._handle)
        return library
    return ctypes.CDLL(str(path))


def check_object(case, path):
    data = path.read_bytes()
    if os.name == "nt":
        # MinGW x86-64 COFF: machine type, section count, optional header size.
        case.assertEqual(data[:2], b"\x64\x86")
        sections = int.from_bytes(data[2:4], "little")
        case.assertGreater(sections, 0)
        case.assertEqual(data[16:18], b"\x00\x00")
        case.assertGreaterEqual(len(data), 20 + 40 * sections)
    else:
        case.assertEqual(data[:4], b"\x7fELF")


def checked(args, cwd, stdin=None):
    run = subprocess.run(args, cwd=cwd, text=True, input=stdin, capture_output=True,
                         env={**os.environ, "TMPDIR": str(cwd)}, timeout=45)
    if run.returncode or run.stderr:
        raise AssertionError(f"{args[0]} exited {run.returncode}\n{run.stdout}{run.stderr}")
    return run.stdout


class HostCoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="mc892-core-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.work = Path(cls.tmp.name)
        cls.exe = cls.work / "core"
        checked(["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-DMC892_STANDALONE",
                 "-I", HERE, *SOURCES, "-x", "c", "-", "-lm", "-o", cls.exe], cls.work, HARNESS)

    def core(self, *args):
        checked([self.exe, *args], self.work)

    def test_gpu_window_and_byte_lanes(self):
        self.core("gpu_registers")

    def test_gpu_four_submissions_three_interrupts_and_drain(self):
        self.core("gpu_irq")

    def raster(self, batches, *, width=6, height=4, texture=(0, b"")):
        source, frame = self.work / "dmp-input", self.work / "dmp-frame"
        tex_address, tex_bytes = texture
        with source.open("wb") as out:
            out.write(struct.pack("<4I", DMP_TARGET, width * height * 4, tex_address, len(tex_bytes)))
            out.write(tex_bytes)
            out.write(struct.pack("<I", len(batches)))
            for batch in batches:
                for address, pairs, data in batch:
                    out.write(struct.pack("<3I", address, pairs, len(data)))
                    out.write(data)
        line = checked([self.exe, "gpu_replay", source, frame], self.work)
        keys = ("decoded_packets", "completed_jobs", "rendered_jobs", "pixels_written",
                "skipped_primitives", "failed_jobs", "rejected_batches", "last_target",
                "reads", "writes")
        return frame.read_bytes(), dict(zip(keys, map(int, line.split()), strict=True))

    def test_gpu_raster_clear_clip_byte_mask_and_source_over(self):
        clear = dmp_job(dmp_rect(6, 4))
        path = dmp_path((0x28, -1, -1), (0x29, 7, -1), (0x29, 7, 5),
                        (0x29, -1, 5), (0x29, -1, -1))
        overlay = dmp_job(path, setup=False, dependency=0x10001, sequence=0x10002,
                          pixel=[(0x185, 0x80AABB90, 9), (0x1A0, 0x10000), (0x1A5, 1),
                                 (0x115, 1), (0x100, 2),
                                 (0xC0, 3 << 16 | 1), (0xC1, 2 << 16 | 1),
                                 (0xC2, 4 << 16 | 2), (0xC3, 2 << 16 | 1)])
        frame, stats = self.raster([dmp_lists(clear), dmp_lists(overlay)])
        bg = bytes.fromhex("102030ff")
        mixed = bg + bytes.fromhex("502030ff") * 4 + bg
        self.assertEqual(frame, bg * 6 + mixed * 2 + bg * 6)
        self.assertEqual(stats["completed_jobs"], 2)
        self.assertEqual(stats["rendered_jobs"], 2)
        self.assertEqual(stats["pixels_written"], 32)
        self.assertEqual(stats["last_target"], DMP_TARGET)

    def test_gpu_raster_linear_quadratic_and_cubic_paths(self):
        cases = [
            (dmp_path((0x28, 0, 0), (0x29, 4, 0), (0x29, 0, 4), (0x29, 0, 0)),
             ("......", "#.....", "##....", "###...")),
            (dmp_path((0x28, 0, 0), (0x30, 6, 0, 6, 4), (0x29, 0, 4), (0x29, 0, 0)),
             ("######", "######", "#####.", "###...")),
            (dmp_path((0x28, 0, 0), (0x31, 0, 4, 6, 4, 6, 0), (0x29, 0, 0)),
             ("......", ".####.", "######", "######")),
        ]
        color = bytes.fromhex("102030ff")
        for path, rows in cases:
            with self.subTest(path=path):
                frame, stats = self.raster([dmp_lists(dmp_job(path))])
                expected = b"".join(color if pixel == "#" else bytes(4)
                                    for row in rows for pixel in row)
                self.assertEqual(frame, expected)
                self.assertEqual(stats["pixels_written"], sum(row.count("#") for row in rows))

    def test_gpu_raster_nearest_texture_reads_real_texels_and_pitch(self):
        address = 0x100000
        path = dmp_path((0x28, 0, 0), (0x29, 6, 0), (0x29, 6, 4),
                        (0x29, 0, 4), (0x29, 0, 0))
        pixel = [(0x184, 2), (0x152, 4 << 16 | 2), (0x155, address),
                 (0x156, 0x001B0020), (0x158, 2 << 16 | 2)]
        pixel.extend((0x10C + i, dmp.encode_float24(value))
                     for i, value in enumerate((0.25, 0, -0.25, 0, 0.25, 0, 0, 0, 1)))
        a, b, c, d = map(bytes.fromhex, ("102030ff", "aabbccff", "20408080", "00000000"))
        top = bytes.fromhex("ff102030 ffaabbcc")
        bottom = bytes.fromhex("80102040 00000000")
        texels = top + b"!" * 8 + bottom + b"?" * 8
        frame, stats = self.raster([dmp_lists(dmp_job(path, pixel=pixel))],
                                   texture=(address, texels))
        self.assertEqual(frame, (a * 3 + b * 3) * 2 + (c * 3 + d * 3) * 2)
        self.assertEqual((stats["reads"], stats["writes"]), (3, 4))
        self.assertEqual(stats["pixels_written"], 24)
        _, bad = self.raster([dmp_lists(dmp_job(path, pixel=pixel))])
        self.assertEqual((bad["pixels_written"], bad["failed_jobs"]), (0, 1))

    def test_gpu_raster_partial_coverage_composites_source_alpha_once(self):
        clear = dmp_job(dmp_rect(6, 4), color=0xFF101010)
        path = dmp_path((0x28, 0.5, 0), (0x29, 1.5, 0), (0x29, 1.5, 1),
                        (0x29, 0.5, 1), (0x29, 0.5, 0))
        overlay = dmp_job(path, setup=False, dependency=0x10001, sequence=0x10002,
                          pixel=[(0xA3, 8 << 16 | 12), (0xA5, 1),
                                 (0x185, 0x80F0F0F0), (0x1A0, 0x10000), (0x1A5, 1)])
        frame, stats = self.raster([dmp_lists(clear), dmp_lists(overlay)])
        self.assertEqual(frame, bytes.fromhex("101010ff") * 18 +
                         bytes.fromhex("484848ff") * 2 + bytes.fromhex("101010ff") * 4)
        self.assertEqual(stats["pixels_written"], 26)

    def test_gpu_raster_stroke_outline_and_extended_join(self):
        path = dmp_path((0x28, 1, 2.5), (0x2A10, 4097, 2.5), (0x290C, 4, 2.5),
                        (0x3300, 4, 3, 5, 3, 5, 2, 4, 2), (0x2B05, 4097, 2.5))
        geometry, pixel = dmp_job(path)
        geometry = geometry[:-2] + dmp.register_write(0x60, 0) + \
            dmp.register_write(0x69, dmp.encode_float24(0.5)) + geometry[-2:]
        frame, stats = self.raster([dmp_lists((geometry, pixel))])
        self.assertEqual(frame, b"\0" * 28 + bytes.fromhex("102030ff") * 4 + b"\0" * 52)
        self.assertEqual((stats["rendered_jobs"], stats["pixels_written"]), (1, 4))

    def test_gpu_raster_gradient_bank_survives_submit_and_preserves_alpha(self):
        clear = dmp_job(dmp_rect(6, 4), color=0xFF101010,
                        pixel=[(0x16B, 0)] + [(0x16C, 0x80101010 + i) for i in range(128)] +
                        [(0x16B, 0x10000)] + [(0x16C, 0xFFFFFFFF)] * 128)
        path = dmp_path((0x28, 0, 0), (0x29, 6, 0), (0x29, 6, 4),
                        (0x29, 0, 4), (0x29, 0, 0))
        gradient = dmp_job(path, setup=False, dependency=0x10001, sequence=0x10002,
                           pixel=[(0x184, 0), (0x140, 0x50400), (0x16D, 0x113F0000),
                                  (0x107, dmp.encode_float24(0.25)), (0x10B, 0x3F0000),
                                  (0x1A0, 0x10000), (0x1A5, 1)])
        frame, stats = self.raster([dmp_lists(clear), dmp_lists(gradient)])
        self.assertEqual(frame, b"".join(bytes((r, 16, 16, 255)) * 6 for r in (72, 56, 40, 24)))
        self.assertEqual((stats["rendered_jobs"], stats["skipped_primitives"]), (2, 0))

    def test_gpu_raster_rejects_bad_command_ranges_and_entire_malformed_pair(self):
        geometry, pixel = dmp_job(dmp_rect(6, 4))
        next_g, next_p = dmp_job(dmp_rect(6, 4), setup=False, dependency=42)
        cases = [
            ("zero", dmp_lists((geometry, pixel), counts=(0, len(pixel) // 2)), 0),
            ("length", dmp_lists((geometry, pixel), counts=(0xFFFFFFFF, len(pixel) // 2)), 0),
            ("misaligned", dmp_lists((geometry, pixel), (DMP_LISTS[0] + 1, DMP_LISTS[1])), 0),
            ("wrap", dmp_lists((geometry, pixel), (0xFFFFFFF8, DMP_LISTS[1])), 0),
            ("unpaired", dmp_lists((geometry, pixel[:-2])), 2),
            ("truncated", dmp_lists((geometry + (0x30000000, 0), pixel)), 2),
            ("sequence", dmp_lists((geometry + next_g, pixel + next_p)), 2),
        ]
        for reason, batch, reads in cases:
            with self.subTest(reason=reason):
                frame, stats = self.raster([batch])
                self.assertEqual(frame, bytes(len(frame)))
                self.assertEqual((stats["reads"], stats["writes"]), (reads, 0))
                self.assertEqual(stats["completed_jobs"], 0)
                self.assertEqual(stats["rejected_batches"], 1)

    def test_gpu_raster_rejects_invalid_target_and_nonfinite_coordinates(self):
        for args in [
            dmp_job(dmp_rect(6, 4), address=DMP_TARGET + 8),
            dmp_job(dmp_rect(6, 4), width=65535, height=65535),
            dmp_job(dmp_rect(6, 4), address=0xFFFFFFF0),
            dmp_job(dmp_path((0x28, float("nan"), 0), (0x29, 0, 4))),
        ]:
            frame, stats = self.raster([dmp_lists(args)])
            self.assertEqual(frame, bytes(len(frame)))
            self.assertEqual(stats["completed_jobs"], 1)
            self.assertEqual(stats["failed_jobs"], 1)
            self.assertEqual(stats["writes"], 0)

    def test_gpu_raster_real_t4a1c_pair_and_clear_prefix(self):
        with capture_path() as capture:
            batches, digest, _ = dmp.read_trace(capture)
        self.assertIn(digest, CAPTURE_SHA256)

        first = batches[0]
        _, jobs = dmp.analyze([first])
        last_clear = [job for job in jobs if job.operation == "clear_rectangle"][-1]
        offsets = last_clear.geometry_offset + 2, last_clear.pixel_offset + 2
        prefix = tuple(dmp.Stream(s.lane, s.words[:end], s.address)
                       for s, end in zip(first.streams, offsets, strict=True))
        _, prefix_jobs = dmp.analyze([dmp.Batch(1, prefix)])
        oracle = dmp.Rasterizer()
        oracle.replay(prefix_jobs)
        expected = oracle.surfaces[DMP_TARGET].rgba((1024, 682))
        self.assertEqual(sum(any(pixel) for pixel in struct.iter_unpack("<I", expected)), 83160)
        self.assertEqual(hashlib.sha256(expected).hexdigest(),
                         "754bfa68dbc5c581531f1fbcf8f4e24ad7705a334613acd60c0a9b39aca53786")

        def submit(streams):
            return dmp_lists([s.words for s in streams], [s.address for s in streams])

        def crop(raw):
            return b"".join(raw[y * 6400:y * 6400 + 4096] for y in range(682))

        frame, stats = self.raster([submit(prefix)], width=1600, height=1200)
        self.assertEqual(stats["completed_jobs"], last_clear.index)
        self.assertEqual(crop(frame), expected)

        frame, stats = self.raster([submit(batch.streams) for batch in batches],
                                   width=1600, height=1200)
        self.assertEqual(stats["rejected_batches"], 0)
        self.assertEqual(stats["completed_jobs"], 101)
        self.assertEqual(stats["decoded_packets"], 18160)
        self.assertEqual(stats["rendered_jobs"], 98)
        self.assertEqual(stats["skipped_primitives"], 0)
        self.assertEqual(stats["failed_jobs"], 3)  # Capture has no source texture contents.
        self.assertGreater(sum(bool(pixel) for pixel, in struct.iter_unpack("<I", crop(frame))), 83980)

    def test_lcd_vd_routes_and_status(self):
        self.core("lcd_vd")

    def test_frame_capture_pitch_capacity_and_overflow(self):
        self.core("frame_capture")

    def test_sd_commands_and_hotplug(self):
        self.core("sd_commands")

    def test_sd_single_multi_and_irq_lifecycle(self):
        self.core("sd_dma")

    def test_sd_media_dma_and_mmio_bounds(self):
        self.core("sd_bounds")

    def test_sd_paired_register_access_and_high_dma_address(self):
        self.core("sd_paired_mmio")

    def test_sd_file_and_memory_readonly_and_readwrite(self):
        image, bad = self.work / "card", self.work / "invalid"
        image.write_bytes(b"\x11" * 512 + b"\x22" * 512)
        bad.write_bytes(b"!" * 513)
        self.core("sd_backends", image, bad)
        self.assertEqual(image.read_bytes(), b"\xab" * 1024)

    def test_all_adc_channels_and_gpio_pads(self):
        self.core("adc_pads")


def qemu_flags(root):
    obj = root / "obj"
    if (root / "source" / "VERSION").read_text().strip() != "8.2.2":
        raise ValueError(f"expected QEMU 8.2.2 under {root}")
    entries = json.loads((obj / "compile_commands.json").read_text())
    board = next(e for e in entries if Path(e["file"]).name == "mc892_board.c")
    args = iter(board.get("arguments") or shlex.split(board["command"]))
    flags = []
    # Whitelist only includes, defines and machine flags. No object, depfile,
    # compiler cache or write operation from Ninja's original command survives.
    for arg in args:
        if arg in ("-isystem", "-iquote", "-I"):
            inc = next(args)
        elif arg.startswith("-isystem"):
            inc = arg[len("-isystem"):]
        elif arg.startswith("-I"):
            inc = arg[2:]
        elif arg.startswith(("-D", "-m")):
            flags.append(arg)
            continue
        else:
            continue
        flags.extend(("-isystem", str((Path(board["directory"]) / inc).resolve())))
    return flags


class QemuSyntaxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.flags = qemu_flags(qemu_build_root())
        cls.tmp = tempfile.TemporaryDirectory(prefix="mc892-syntax-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.work = Path(cls.tmp.name)

    def test_both_qemu_translation_units(self):
        checked(["gcc", "-std=gnu11", "-fsyntax-only", "-Wall", "-Wextra", "-Werror",
                 "-Wmissing-prototypes", "-Wstrict-prototypes", *self.flags, *SOURCES], self.work)

    def test_documented_five_lines_in_existing_board(self):
        doc = (HERE.parent / "docs/re-mc892-osd-sd-input.md").read_text()
        lines = doc.split("\n```c\n", 1)[1].split("\n```", 1)[0].splitlines()
        self.assertEqual(len(lines), 5)
        board = (HERE / "mc892_board.c").read_text()
        for line in lines:
            self.assertEqual(board.count(line), 1, line)
        positions = [board.index(line) for line in lines]
        self.assertEqual(positions, sorted(positions))
        checked(["gcc", "-std=gnu11", "-fsyntax-only", "-Wall", "-Werror",
                 "-I", HERE, *self.flags, "-x", "c", "-"], self.work, board)


def qemu_build_root():
    local = HERE.parent.parent / "build" / "mc892-qemu"
    installed = Path("/home/user/github-project/lumix/s1/build/mc892-qemu")
    return Path(os.getenv("MC892_QEMU_BUILD", local if local.is_dir() else installed))


class QemuBoardTestCase(unittest.TestCase):
    machine = "mc892"

    @classmethod
    def default_qemu(cls):
        return qemu_build_root() / "obj/qemu-system-arm"

    @classmethod
    def setUpClass(cls):
        cls.qemu = Path(os.getenv("MC892_BOARD_QEMU", cls.default_qemu())).resolve()
        version = subprocess.check_output([cls.qemu, "--version"], text=True, timeout=5)
        if version.splitlines()[0].split()[:4] != ["QEMU", "emulator", "version", "8.2.2"]:
            raise AssertionError(f"expected QEMU 8.2.2 at {cls.qemu}")

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="qt-")
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.qmp_socket = self.work / "qm"
        qt, qm = "unix:qt", "unix:qm"
        if os.name == "nt":
            with socket.socket() as test, socket.socket() as monitor:
                test.bind(("127.0.0.1", 0))
                monitor.bind(("127.0.0.1", 0))
                qt = f"tcp:127.0.0.1:{test.getsockname()[1]}"
                qm = self.qmp_socket = f"tcp:127.0.0.1:{monitor.getsockname()[1]}"
        family, target = endpoint(qt if os.name == "nt" else self.work / "qt")
        errors = self.work / "qemu.log"
        with errors.open("wb") as log:
            proc = subprocess.Popen([self.qemu, "-M", self.machine, "-accel", "qtest",
                 "-nodefaults", "-display", "none", "-qtest-log", os.devnull,
                 "-qtest", qt + ",server=on,wait=off", "-qmp", qm + ",server=on,wait=off"],
                cwd=self.work, stdin=subprocess.DEVNULL, stdout=log, stderr=log)

        def stop():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=4)

        self.addCleanup(stop)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and proc.poll() is None:
            self.peer = socket.socket(family, socket.SOCK_STREAM)
            self.peer.settimeout(5)
            try:
                self.peer.connect(target)
                self.addCleanup(self.peer.close)
                break
            except (FileNotFoundError, ConnectionRefusedError):
                self.peer.close()
                time.sleep(0.025)
        else:
            self.fail(f"QEMU qtest socket unavailable, exit={proc.poll()}\n{errors.read_text()}")
        self.reader = self.peer.makefile("rb")
        self.addCleanup(self.reader.close)

    def qt(self, command):
        self.peer.sendall(command.encode("ascii") + b"\n")
        status, *value = self.reader.readline().decode("ascii").split()
        self.assertEqual(status, "OK", command[:80])
        return value[0] if value else None

    def write(self, address, value, suffix="l"):
        self.qt(f"write{suffix} {address:#x} {value:#x}")

    def read(self, address, suffix="l"):
        return int(self.qt(f"read{suffix} {address:#x}"), 0)

    def load(self, address, data):
        self.qt(f"b64write {address:#x} {len(data)} {base64.b64encode(data).decode('ascii')}")

    def qmp(self, command, **arguments):
        return send_control(self.qmp_socket, {"execute": command, "arguments": arguments,
                                             "id": "qtest-mc892"})["return"]


class QemuBoardTests(QemuBoardTestCase):
    display = "/machine/mc892-osd"
    inputs = "/machine/mc892-sd-input"

    def set_prop(self, path, prop, value):
        self.qmp("qom-set", path=path, property=prop, value=value)

    def display_state(self):
        return self.qmp("qom-get", path=self.display, property="display_state")

    def enable_irqs(self, *ids):
        for intid in ids:
            self.write(0x70001100 + 4 * (intid // 32), 1 << (intid % 32))

    def pending(self, *ids):
        return [i for i in ids if self.read(0x70001200 + 4 * (i // 32)) & (1 << (i % 32))]

    def test_dmp_submissions_ack_and_gic_lines(self):
        dmp = 0x7C168000
        ids = (256, 257, 258)
        self.enable_irqs(*ids)
        self.assertEqual(self.read(dmp + 0x1800), 0)
        self.write(dmp + 0x10D4, 0x23456789)
        self.assertEqual(self.read(dmp + 0x10D4), 0x23456789)
        self.assertEqual(self.display_state()["dmp_registers"]["0x10d4"], 0x23456789)
        for offset, value in ((0x10D0, 0x10001), (0x10E0, 1), (0x1C, 0x10), (0x20F0, 1)):
            self.write(dmp + offset, value)
        self.assertEqual(self.display_state()["dmp_submissions"],
                         dict.fromkeys(("0x10d0", "0x10e0", "0x001c", "0x20f0"), 1))
        for intid, cause, ack in ((256, 0x80000000, 0x1020), (256, 0x80000000, 0x1800),
                                  (257, 0x04000000, 0x1C), (258, 0x40000000, 0xC18)):
            self.assertEqual(self.pending(*ids), [intid])
            self.assertEqual(self.read(dmp + 0x34), cause)
            self.write(dmp + ack, 0)
        self.assertEqual(self.pending(*ids), [])
        self.assertEqual(self.read(dmp + 0x34), 0)
        self.assertTrue(self.read(dmp + 0x58) & (1 << 26))
        self.write(dmp + 0x1214, 1 << 24)
        self.read(dmp + 0x1200)
        self.assertFalse(self.read(dmp + 0x58) & (1 << 26))

    def stage_dmp(self, streams):
        base = 0x7C168000
        for lane, (addr, pairs, data) in enumerate(dmp_lists(streams)):
            self.load(addr, data)
            self.write(base + 0x10D4 + lane * 0x10, addr)
            self.write(base + 0x10DC + lane * 0x10, pairs)

    def test_dmp_raster_paired_doorbells_write_ram_and_feed_r5f(self):
        base, layer = 0x7C168000, 0x7C050C00
        self.stage_dmp(dmp_job(dmp_rect(6, 4), width=16))
        self.enable_irqs(256)
        self.write(base + 0x10E0, 1)
        self.assertEqual(self.read(DMP_TARGET), 0)
        self.assertEqual(self.display_state()["dmp_raster"]["decoded_packets"], 0)
        self.assertEqual(self.pending(256), [256])
        self.write(base + 0x1800, 0)
        # A parameter write between doorbells prepares a later submission.
        self.write(base + 0x10E4, 0x7C168000)
        self.write(base + 0x10D0, 0x10001)
        self.assertEqual(self.pending(256), [256])
        self.assertEqual(self.read(DMP_TARGET), 0xFF302010)
        self.assertEqual(self.read(DMP_TARGET + 6 * 4), 0)

        for offset, value in ((0x120, DMP_TARGET), (0x124, DMP_TARGET),
                              (0x130, 1), (0x134, 6), (0x138, 4)):
            self.write(layer + offset, value)
        frame = self.work / "dmp.rgba"
        self.set_prop(self.display, "auto_capture", {"format": "rgba", "path": str(frame)})
        self.assertEqual(frame.read_bytes(), bytes.fromhex("102030ff") * 24)
        state = self.qmp("qom-get", path=self.display, property="dmp_raster_state")
        self.assertEqual(state, self.display_state()["dmp_raster"])
        self.assertEqual(state, {"decoded_packets": 18, "completed_jobs": 1,
                                 "rendered_jobs": 1, "pixels_written": 24,
                                 "skipped_primitives": 0, "failed_jobs": 0,
                                 "rejected_batches": 0, "last_target": DMP_TARGET})

    def test_dmp_raster_refuses_mmio_and_ranges_crossing_ram_end(self):
        base, mmio, end = 0x7C168000, 0x7F100310, 0x18000000
        self.write(mmio, 0x12345678)
        self.write(end - 4, 0xBCDEF123)
        for address in (mmio, end - 64):
            self.stage_dmp(dmp_job(dmp_rect(6, 4), address=address))
            self.write(base + 0x10D0, 0x10001)
            self.write(base + 0x10E0, 1)
        self.assertEqual(self.read(mmio), 0x12345678)
        self.assertEqual(self.read(end - 4), 0xBCDEF123)
        self.assertEqual(self.read(end - 64), 0)
        self.stage_dmp(dmp_job(dmp_rect(6, 4)))
        self.write(base + 0x10D4, mmio & ~7)
        self.write(base + 0x10D0, 0x10001)
        self.write(base + 0x10E0, 1)
        self.assertEqual(self.read(DMP_TARGET), 0)
        state = self.display_state()["dmp_raster"]
        self.assertEqual((state["completed_jobs"], state["failed_jobs"],
                          state["pixels_written"], state["rejected_batches"]), (2, 2, 0, 1))

    def test_lcd_vd_both_gic_lines_and_pipeline_readback(self):
        ids = (230, 232)
        self.enable_irqs(*ids)
        self.write(0x7C050EFC, 0x5314)
        self.write(0x7C050EF4, 0xDEADBEEF)
        for intid, field in ((230, True), (232, False)):
            self.set_prop(self.display, "vd", {"intid": intid, "status27": field})
            self.assertEqual(self.pending(*ids), [intid])
            self.assertEqual(self.read(0x7C050EF0) & (1 << 27), int(field) << 27)
            self.write(0x7C050EF0, 1 << 8)
            self.assertEqual(self.pending(*ids), [])
        self.assertEqual(self.read(0x7C050EFC), 0x5314)
        self.assertEqual(self.read(0x7C050EF4), 0xDEADBEEF)
        self.assertEqual(self.display_state()["display_write_count"], 0)

    def test_hdmi_disconnected_status_and_configuration(self):
        # The qtest protocol can return zero from an unmapped address.
        tree = self.qmp("human-monitor-command", **{"command-line": "info mtree"})
        self.assertRegex(tree, r"(?m)^\s*0*7f100008-0*7f10000b .*mc892\.hdmi-link-status")
        status = 0x7F100008
        self.assertEqual(self.read(status), 0)
        self.write(status, 0xFFFFFFFF)
        self.assertEqual(self.read(status), 0)
        for address, word in ((0x7F100310, 0x1234), (0x7F100330, 0x83D60),
                              (0x7F100334, 0x83D61)):
            self.write(address, word)
            self.assertEqual(self.read(address), word)
        self.write(0x7F100310, 0)
        self.assertEqual(self.read(0x7F100310), 0)
        self.assertEqual(self.read(status), 0)

    def test_lcd_vd_233_and_pair_use_gic_pending_and_ack(self):
        ids = (232, 233)
        for intid in ids:
            self.write(0x70001800 + intid, 1, "b")  # CPU0 target.
        self.write(0x70001C3A, 0x0A, "b")  # ICFGR: edges for 232 and 233.
        self.enable_irqs(*ids)
        self.write(0x70001000, 1)
        self.write(0x70002000, 1)
        self.write(0x70002004, 0xFF)
        iar, eoir = 0x7000200C, 0x70002010
        with self.assertRaisesRegex(ValueError, "pair requires intid 232"):
            self.set_prop(self.display, "vd", {"intid": 233, "status27": True, "pair": True})
        self.assertEqual(self.pending(*ids), [])

        self.set_prop(self.display, "vd", {"intid": 233, "status27": True})
        self.assertEqual(self.pending(*ids), [233])
        self.assertTrue(self.read(0x7C050EF0) & (1 << 27))
        self.write(0x7C050EF0, 1 << 8)
        self.assertEqual(self.pending(*ids), [233])
        self.assertEqual(self.read(iar), 233)
        self.write(eoir, 233)
        self.assertEqual(self.pending(*ids), [])

        for field in (False, True):
            self.set_prop(self.display, "vd", {"intid": 232, "status27": field, "pair": True})
            self.assertEqual(self.pending(*ids), [232, 233])
            self.assertEqual(self.read(0x7C050EF0) & (1 << 27), int(field) << 27)
            self.assertEqual(self.read(iar), 232)
            self.assertEqual(self.pending(*ids), [233])
            self.write(0x7000129C, 1 << 9)  # ICPENDR7, as in 0x29DF7A.
            self.write(eoir, 232)
            self.assertEqual(self.pending(*ids), [])
            self.assertEqual(self.read(iar), 1023)
        self.assertEqual(self.display_state()["vd_pending"], 0)
        for addr, value in ((0x7C05AB04, 1), (0x7C05AB90, 0x20), (0x7C05AB94, 0x13)):
            self.assertEqual(self.read(addr), 0)
            self.write(addr, value)
            self.assertEqual(self.read(addr), value)
        self.assertEqual(self.display_state()["dmp_write_count"], 0)

    def test_lcd_sync_drives_distinct_status_bits_and_irq_196(self):
        intid, sys_status, lcd_status = 196, 0x7C00011C, 0x7C050EF0
        self.write(0x70001800 + intid, 1, "b")
        self.write(0x70001C31, 0x02, "b")  # ICFGR: edge for 196.
        self.enable_irqs(intid)
        self.write(0x70001000, 1)
        self.write(0x70002000, 1)
        self.write(0x70002004, 0xFF)
        self.write(sys_status, 0x44)
        self.set_prop(self.display, "vd", {"intid": 233, "status27": True})
        with self.assertRaises(ValueError):
            self.set_prop(self.display, "lcd_sync", {"sys_active": True})
        self.assertEqual(self.pending(intid), [])
        for sys_active, lcd_active in ((True, False), (False, True), (False, False)):
            self.set_prop(self.display, "lcd_sync", {
                "sys_active": sys_active, "lcd_active": lcd_active,
            })
            self.assertEqual(self.pending(intid), [intid])
            self.write(sys_status, 0x44 | int(not sys_active))
            self.write(lcd_status, int(not lcd_active) << 28)
            self.assertEqual(self.read(sys_status), 0x44 | int(sys_active))
            self.assertEqual(self.read(lcd_status),
                             (1 << 27) | (int(lcd_active) << 28))
            self.assertEqual(self.read(0x7000200C), intid)
            self.write(0x70002010, intid)
            self.assertEqual(self.pending(intid), [])
        for address in (0x7F0E8000, 0x7F0E81F4, 0x7F0E8300, 0x7F0E8580,
                        0x7F0E8780, 0x7F0E878C):
            self.write(address, address)
            self.assertEqual(self.read(address), address)

    def test_lcd_clock_starts_after_configuration_and_yields_to_manual_input(self):
        ids = (196, 232, 233)
        lcd_status, sys_status = 0x7C050EF0, 0x7C00011C
        field_bits = (1 << 27) | (1 << 28)
        for intid in ids:
            self.write(0x70001800 + intid, 1, "b")
        self.write(0x70001C31, 0x02, "b")  # 196 edge.
        self.write(0x70001C3A, 0x0A, "b")  # 232 and 233 edges.
        self.enable_irqs(*ids)

        self.write(lcd_status, 1 << 8)  # An acknowledgement alone cannot start the clock.
        self.qt("clock_step 48000000")
        self.assertEqual(self.pending(*ids), [])
        self.assertEqual(self.read(sys_status) & 1, 0)

        self.write(lcd_status, 0x32102)  # Initial retail configuration.
        self.qt("clock_step 47999999")
        self.assertEqual(self.pending(*ids), [])
        for step, field in ((1, True), (48000000, False)):
            self.qt(f"clock_step {step}")
            self.assertEqual(self.pending(*ids), list(ids))
            self.assertEqual(self.read(lcd_status) & field_bits, field_bits if field else 0)
            self.assertEqual(self.read(sys_status) & 1, 1)
            self.write(0x70001298, 1 << 4)
            self.write(0x7000129C, (1 << 8) | (1 << 9))

        self.set_prop(self.display, "lcd_sync", {"sys_active": False, "lcd_active": True})
        self.assertEqual(self.pending(*ids), [196])
        self.write(0x70001298, 1 << 4)
        self.write(lcd_status, 0x32102)
        self.qt("clock_step 96000000")
        self.assertEqual(self.pending(*ids), [])
        self.assertEqual(self.read(sys_status) & 1, 0)
        self.assertEqual(self.read(lcd_status) & field_bits, 1 << 28)

        self.qmp("system_reset")
        self.assertEqual(self.read(lcd_status), 0)
        self.qt("clock_step 48000000")
        self.assertEqual(self.read(sys_status) & 1, 0)
        self.write(lcd_status, 0x32102)
        self.qt("clock_step 48000000")
        self.assertEqual(self.read(sys_status) & 1, 1)
        self.assertEqual(self.read(lcd_status) & field_bits, field_bits)

    def test_hm_ddr_dma_window_does_not_alias_rtos_heap(self):
        for address in (0x84268000, 0x842CF8D8, 0x84587FFC):
            low = address ^ 0x80000000
            self.write(low, 0x042D32D8)
            self.write(address, 0xEC3320A5)
            self.assertEqual(self.read(low), 0x042D32D8)
            self.assertEqual(self.read(address), 0xEC3320A5)
        for address in (0x84267FFC, 0x84588000):
            self.write(address, 0xEA43)
            self.assertEqual(self.read(address ^ 0x80000000), 0xEA43)

    def test_sd_read_write_blocks_and_sdma_gic_line(self):
        sd, dma, cd, ram = 0x7C300000, 0x7C300800, 0x7F080410, 0x82000
        card = self.work / "card.img"
        first = bytes(range(256)) * 2
        second = bytes(range(255, -1, -1)) * 2
        card.write_bytes(first + second)
        self.enable_irqs(87)
        self.assertTrue(self.read(cd) & 0x10)
        self.set_prop(self.inputs, "sd_card", {"present": True, "path": str(card), "writable": True})
        self.assertFalse(self.read(cd) & 0x10)

        self.write(sd + 0x10, 1)
        self.write(sd, 17)
        self.write(dma + 0x20, 0x10031, "q")
        self.write(dma + 0x80, ram, "q")
        self.assertEqual(self.read(dma + 0x40), 1 << 17)
        self.assertEqual(base64.b64decode(self.qt(f"b64read {ram:#x} 512")), second)
        self.assertEqual(self.pending(87), [])  # Completion is latched behind the mask.
        self.write(dma + 0x48, 0)
        self.assertEqual(self.pending(87), [87])
        self.write(dma + 0x40, 0)
        self.assertEqual(self.pending(87), [])

        pattern = b"\xa3\x07\x51\xe8" * 128
        self.load(ram, pattern)
        self.write(dma + 0x20, 0x31, "q")
        self.write(dma + 0x80, ram, "q")
        self.write(sd + 0x10, 0)
        self.write(sd, 24)
        self.assertEqual(self.read(dma + 0x40), 1 << 16)
        self.assertEqual(self.pending(87), [87])
        self.assertEqual(card.read_bytes(), pattern + second)
        self.write(dma + 0x40, 0)
        self.assertEqual(self.pending(87), [])
        self.set_prop(self.inputs, "sd_card", {"present": False})
        self.assertTrue(self.read(cd) & 0x10)

    def test_adc_three_banks_and_pads_with_board_defaults(self):
        adc0 = 0x7F030000

        def stats():
            return self.qmp("qom-get", path=self.inputs, property="adc_input_state")

        self.assertEqual(stats(), [])
        self.write(adc0 + 0x0C, 1 << 11)
        self.write(adc0, 1)
        self.assertEqual(self.read(adc0 + 0x40), 0x350)
        self.set_prop("/machine", "battery-adc", 703)
        self.assertEqual(self.read(adc0 + 0x40), 0x350)
        self.write(adc0, 1)
        self.assertEqual(self.read(adc0 + 0x40), 703)
        for bank, ch, local, value in ((0, 6, 6, 400), (1, 24, 4, 600), (2, 30, 3, 900)):
            base = adc0 + bank * 0x1000
            self.set_prop(self.inputs, "set_adc_sample", {"bank": bank, "ch": ch, "value": value})
            expected = {"bank": bank, "channel": ch, "sample": value,
                        "sample_updates": 1, "injected_conversions": 0}
            self.assertEqual(stats()[-1], expected)
            self.write(base + 0x0C, 1 << local)
            self.assertEqual(self.read(base + 0x14 + local * 4), 0)
            self.write(base, 1)
            self.assertEqual(self.read(base), 0)
            self.assertEqual(self.read(base + 0x14 + local * 4), value)
            self.assertEqual(stats()[-1], expected | {"injected_conversions": 1})

        pads = (0x7F081C2C, 0x7F081C4C, 0x7F081000, 0x7F081038,
                0x7F08103C, 0x7F08106C, 0x7F08004C, 0x7F082C3C,
                0x7F080004, 0x7F080068, 0x7F08040C, 0x7F08104C,
                0x7F081808, 0x7F082000, 0x7F082050, 0x7F082814)
        self.assertEqual(self.read(pads[2]) & 0x10, 0)
        self.set_prop("/machine", "power-off", True)
        self.assertEqual(self.read(pads[2], "b") & 0x10, 0x10)
        for pad, address in enumerate(pads):
            self.write(address, 0x89ABCDEF)
            for pressed, bit in ((True, 0), (False, 0x10)):
                self.set_prop(self.inputs, "key", {"pad": pad, "pressed": pressed, "active_high": False})
                self.assertEqual(self.read(address), 0x89ABCDEF | bit)

    def test_mode_dial_changes_both_adc_latches_together(self):
        base = 0x7F031000
        self.write(base + 0x0C, (1 << 2) | (1 << 5))
        self.set_prop(self.inputs, "mode_dial", {"primary": 1023, "secondary": 184})
        self.assertEqual((self.read(base + 0x1C), self.read(base + 0x28)), (0, 0))
        self.write(base, 1)
        self.assertEqual((self.read(base + 0x1C), self.read(base + 0x28)), (1023, 184))
        with self.assertRaisesRegex(ValueError, "mode_dial: invalid input"):
            self.set_prop(self.inputs, "mode_dial", {"primary": 184, "secondary": 1024})
        self.write(base, 1)
        self.assertEqual((self.read(base + 0x1C), self.read(base + 0x28)), (1023, 184))

    def test_gpio501_overrides_only_bit4_when_driven(self):
        addr = 0x7F082804
        self.assertEqual(self.read(addr), 0)
        self.write(addr - 4, 0x47010010ABCDE987, "q")
        self.assertEqual(self.read(addr - 4, "q"), 0x47010010ABCDE987)
        self.write(addr, 0, "b")
        self.assertEqual(self.read(addr), 0x47010000)
        self.qmp("system_reset")
        self.assertEqual(self.read(addr), 0)

        for level in (0, 1):
            self.set_prop(self.inputs, "set_pad_level", {"addr": addr, "level": level})
            self.write(addr, 0x89ABCDEF | ((1 - level) << 4))
            self.assertEqual(self.read(addr), 0x89ABCDEF | (level << 4))
            self.write(addr + 2, 0x1234, "w")
            self.assertEqual(self.read(addr), 0x1234CDEF | (level << 4))
        self.qmp("system_reset")
        self.assertEqual(self.read(addr), 0x10)

    def test_r5f_layer6_auto_capture_pixels_and_ram_alias(self):
        base, pa, pitch = 0x7C050C00, 0x00020000, 128
        out = self.work / "frame.raw"
        rows = (bytes(range(1, 13)), bytes(range(0x91, 0x9D)))
        fixture = rows[0].ljust(pitch, b"\xcb") + rows[1]
        self.assertIsNone(self.display_state()["active"])
        with self.assertRaisesRegex(ValueError, "no complete R5-F"):
            self.set_prop(self.display, "auto_capture", {"path": str(out), "format": "rgba"})
        self.assertFalse(out.exists())

        self.load(pa, fixture)
        self.load(pa ^ 0x80000000, b"\x57" * len(fixture))
        self.write(base + 0x120, pa)
        self.write(base + 0x130, 0xCAFE0002)
        self.write(base + 0x134, 0xABCD0000)
        self.write(base + 0x134, 3, "w")
        self.assertIsNone(self.display_state()["active"])
        self.write(base + 0x138, 0xEF010002)
        active = self.display_state()["active"]
        self.assertEqual(active, {"base": base, "layer": 6, "pa0": pa, "pa1": 0, "stride": pitch,
            "width": 3, "height": 2, "write_count": 5,
            "registers": {"0x120": pa, "0x124": 0, "0x130": 0xCAFE0002,
                          "0x134": 0xABCD0003, "0x138": 0xEF010002}})
        self.assertEqual(self.read(base + 0x134), 0xABCD0003)
        cli = [sys.executable, "-B", HERE / "mc892_screen.py"]
        state = json.loads(checked([*cli, "--socket", self.qmp_socket, "display-state"], self.work))
        self.assertEqual(state["return"]["active"], active)
        checked([*cli, "--socket", self.qmp_socket, "grab", "auto", out], self.work)
        self.assertEqual(out.read_bytes(), b"".join(rows))
        harness = [sys.executable, "-B", HERE / "mc892_menu_harness.py"]
        receipt = json.loads(checked([*harness, "--socket", self.qmp_socket, "--repeat",
                                      "--background", "0", "0", "0", out.with_suffix(".png")], self.work))
        self.assertEqual((receipt["width"], receipt["height"], receipt["pixels"]), (3, 2, 6))
        self.assertEqual(receipt["non_background_pixels"], 4)
        self.assertTrue(receipt["same_frame_sha256_match"])
        self.assertEqual(receipt["virtual_time_ns"], state["return"]["virtual_time_ns"])
        self.assertEqual(receipt["frame_number"], state["return"]["frame_number"])

        ppm = out.with_suffix(".ppm")
        checked([*cli, "frame", out, ppm, "--width", "3", "--height", "2"], self.work)
        self.assertEqual(ppm.read_bytes(), b"P6\n3 2\n255\n" + b"".join(
            row[i:i + 3] for row in rows for i in range(0, len(row), 4)))
        explicit = out.with_name("explicit.raw")
        checked([*cli, "--socket", self.qmp_socket, "grab", hex(pa), explicit,
                 "--width", "3", "--height", "2", "--stride", "128"], self.work)
        self.assertEqual(explicit.read_bytes(), out.read_bytes())

        # The boot ROM overlays low 0x800; only its XOR address is writable DRAM.
        self.load(0x80000800, fixture)
        self.write(base + 0x120, 0x800)
        checked([*cli, "--socket", self.qmp_socket, "grab", "auto", out], self.work)
        self.assertEqual(out.read_bytes(), b"".join(rows))
        self.assertEqual(self.read(base + 0x120), 0x800)

        # The first row fits but the second is outside RAM at both addresses.
        self.write(base + 0x120, 0x17FFFFC0)
        with self.assertRaisesRegex(ValueError, "outside guest RAM"):
            self.set_prop(self.display, "auto_capture", {"path": str(out), "format": "rgba"})
        self.assertEqual(out.read_bytes(), b"".join(rows))

    def test_r5f_other_contexts_layer7_slot_and_reset(self):
        for base in (0x7C052C00, 0x7C058C00, 0x7C054C00):
            for offset, value in ((0x120, 0x20000), (0x130, 1), (0x134, 3), (0x138, 1)):
                self.write(base + offset, value)
            self.assertEqual(self.display_state()["active"]["base"], base)

        out = self.work / "layer7.raw"
        prop = {"path": str(out), "format": "rgb565"}
        payload = bytes.fromhex("00f8e007")
        self.load(0x20000, payload)
        for base in (0x7C052C00, 0x7C058C00):
            for offset, value in ((0x1A0, 0x7C168000), (0x1A4, 0x20000), (0x1A8, 2), (0x1AC, 0x00020001)):
                self.write(base + offset, value)
            active = self.display_state()["active"]
            self.assertEqual((active["base"], active["layer"], active["stride"], active["width"],
                              active["height"], active["write_count"]), (base, 7, 128, 2, 1, 4))
            self.set_prop(self.display, "auto_capture", prop)
            self.assertEqual(out.read_bytes(), payload)
        with self.assertRaisesRegex(ValueError, "outside guest RAM"):
            self.set_prop(self.display, "auto_capture", {**prop, "slot": 0})
        self.assertEqual(out.read_bytes(), payload)
        self.write(base + 0x1A8, 0x10000002)
        self.assertEqual(self.display_state()["active"]["stride"], 64 * 0x10000002)
        with self.assertRaisesRegex(ValueError, "stride is out of range"):
            self.set_prop(self.display, "auto_capture", prop)
        self.assertEqual(out.read_bytes(), payload)
        self.qmp("system_reset")
        self.assertIsNone(self.display_state()["active"])
        self.assertEqual(self.display_state()["display_write_count"], 0)
        self.assertEqual(self.read(base + 0x1A8), 0)


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mc892-screen-")
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)

    def cli(self, *args, ok=True):
        run = subprocess.run([sys.executable, "-B", HERE / "mc892_screen.py", *map(str, args)],
                             text=True, capture_output=True, cwd=self.work, timeout=8)
        if ok:
            self.assertEqual(run.returncode, 0, run.stderr)
            return run.stdout
        self.assertNotEqual(run.returncode, 0)
        return run.stderr

    def test_default_frame_full_resolution(self):
        raw, ppm = self.work / "rgba", self.work / "screen.ppm"
        pixel = b"\x12\x34\x56\xaa"
        raw.write_bytes(pixel * (1664 * 1200))
        self.cli("frame", raw, ppm)
        self.assertEqual(ppm.read_bytes(), b"P6\n1664 1200\n255\n" + pixel[:3] * (1664 * 1200))

    def test_frame_formats_both_containers_with_stride(self):
        with self.subTest("RGB background mode and strict threshold"):
            first = bytes([0, 0, 1, 0, 0, 1, 8, 0, 0, 0, 0, 10])
            initial = frame_stats(first, threshold=8)
            self.assertEqual(initial["background_rgb"], (0, 0, 1))
            self.assertEqual(initial["non_background_ratio"], 1 / 4)
            second = frame_stats(bytes([9, 0, 1]) * 2, initial["background_rgb"], threshold=8)
            self.assertEqual(second["non_background_pixels"], 2)

        rgba = bytes.fromhex("123456789abcdef0")
        rgb = bytes.fromhex("1234569abcde")
        cases = [
            ("rgba", rgba, rgb, rgba),
            ("bgra", bytes.fromhex("56341278debc9af0"), rgb, rgba),
            ("argb", bytes.fromhex("78123456f09abcde"), rgb, rgba),
            ("abgr", bytes.fromhex("78563412f0debc9a"), rgb, rgba),
            ("rgb565", bytes.fromhex("00f8e007"), bytes.fromhex("ff000000ff00"), None),
            ("yuv", bytes([81, 90, 145, 240]), bytes([255, 0, 0, 255, 74, 74]), None),
        ]
        for fmt, row, rgb, png_rgba in cases:
            with self.subTest(fmt=fmt):
                raw = self.work / "source"
                raw.write_bytes(row + b"\xff\x99" + row)
                for ext in ("ppm", "png"):
                    out = self.work / f"frame.{ext}"
                    self.cli("frame", raw, out, "--format", fmt, "--width", 2,
                             "--height", 2, "--stride", len(row) + 2)
                    if ext == "ppm":
                        self.assertEqual(out.read_bytes(), b"P6\n2 2\n255\n" + rgb * 2)
                        continue
                    data = out.read_bytes()
                    self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
                    pos, chunks = 8, {}
                    while pos < len(data):
                        size, kind = struct.unpack_from(">I4s", data, pos)
                        chunk = data[pos + 8:pos + 8 + size]
                        checksum, = struct.unpack_from(">I", data, pos + 8 + size)
                        self.assertEqual(checksum, zlib.crc32(kind + chunk))
                        chunks.setdefault(kind, []).append(chunk)
                        pos += size + 12
                    color = 6 if png_rgba else 2
                    self.assertEqual(chunks[b"IHDR"], [struct.pack(">IIBBBBB", 2, 2, 8, color, 0, 0, 0)])
                    self.assertEqual(chunks[b"IEND"], [b""])
                    self.assertEqual(zlib.decompress(b"".join(chunks[b"IDAT"])),
                                     (b"\0" + (png_rgba or rgb)) * 2)

    def test_mock_dmp_raster_query(self):
        result = json.loads(self.cli("--mock", "dmp-raster-state"))
        self.assertEqual(result["request"], {"execute": "qom-get", "id": "mc892-1",
                                             "arguments": {"path": "/machine/mc892-osd",
                                                           "property": "dmp_raster_state"}})

    def test_invalid_frames_preserve_output(self):
        raw, out = self.work / "input", self.work / "existing.png"
        raw.write_bytes(b"123")
        out.write_bytes(b"existing")
        for args in ([], ["--width", "0"], ["--stride", "3"], ["--format", "yuyv"],
                     ["--width", "4294967296"], ["--stride", "-1"]):
            self.cli("frame", raw, out, "--width", 1, "--height", 1, *args, ok=False)
            self.assertEqual(out.read_bytes(), b"existing")
        raw.write_bytes(b"extra")
        self.cli("frame", raw, out, "--width", 1, "--height", 1, ok=False)
        self.cli("frame", out, out, "--width", 2, "--height", 1, ok=False)
        self.assertEqual(out.read_bytes(), b"existing")

    def test_mock_control_wire_values(self):
        cases = [
            (["key", 2, "down"], "key", {"pad": 2, "pressed": True, "active_high": False}),
            (["key", 7, "up", "--active-high"], "key", {"pad": 7, "pressed": False, "active_high": True}),
            (["key", "KEY_PLAY", "down"], "set_adc_sample", {"bank": 1, "ch": 26, "value": 240}),
            (["key", "play", "up"], "set_adc_sample", {"bank": 1, "ch": 26, "value": 512}),
            (["key", "menu-set", "down"], "set_adc_sample", {"bank": 1, "ch": 20, "value": 387}),
            (["key", "previous-page", "down"], "set_adc_sample", {"bank": 2, "ch": 27, "value": 387}),
            (["key", "next-page", "down"], "set_adc_sample", {"bank": 2, "ch": 27, "value": 184}),
            (["key", "next-page", "up"], "set_adc_sample", {"bank": 2, "ch": 27, "value": 900}),
            (["key", "delete", "down"], "key", {"pad": 4, "pressed": True, "active_high": True}),
            (["pad", "0x7f081c2c", 1], "set_pad_level", {"addr": 0x7f081c2c, "level": 1}),
            (["pad", "0x7f082804", 1], "set_pad_level", {"addr": 0x7f082804, "level": 1}),
            (["adc", 1, 26, 1023], "set_adc_sample", {"bank": 1, "ch": 26, "value": 1023}),
            (["dial", 400], "dial", {"sample": 400}),
            (["selector", 400], "set_adc_sample", {"bank": 0, "ch": 9, "value": 400}),
            (["drive-dial", "self"], "set_adc_sample", {"bank": 0, "ch": 1, "value": 156}),
            (["mode-dial", "M"], "mode_dial", {"primary": 1023, "secondary": 184}),
            (["sd", "insert", "card"], "sd_card", {"present": True, "path": str(self.work / "card"), "writable": False}),
            (["sd", "insert", "card", "--rw"], "sd_card", {"present": True, "path": str(self.work / "card"), "writable": True}),
            (["sd", "eject"], "sd_card", {"present": False}),
            (["sd", "insert"], "sd_card", {"present": True}),
            (["vd", 230, "--status27"], "vd", {"intid": 230, "status27": True}),
            (["vd"], "vd", {"intid": 232, "status27": False}),
            (["vd", 233], "vd", {"intid": 233, "status27": False}),
            (["vd", "232+233", "--status27"], "vd", {"intid": 232, "status27": True, "pair": True}),
            (["lcd-sync", "--lcd-active"], "lcd_sync", {"sys_active": False, "lcd_active": True}),
            (["grab", "0x84000000", "raw"], "capture", {"address": 0x84000000, "width": 1664,
             "height": 1200, "stride": 0, "format": "rgba", "path": str(self.work / "raw")}),
        ]
        for args, prop, value in cases:
            with self.subTest(prop=prop):
                reply = json.loads(self.cli("--mock", *args))
                path = "/machine/mc892-osd" if prop in ("vd", "lcd_sync", "capture") else "/machine/mc892-sd-input"
                self.assertIs(reply["mock"], True)
                self.assertEqual(reply["request"], {"execute": "qom-set", "id": "mc892-1",
                                 "arguments": {"path": path, "property": prop, "value": value}})
                self.assertEqual(reply["reply"]["id"], reply["request"]["id"])
        self.assertFalse((self.work / "raw").exists())

    def test_controls_reject_out_of_range(self):
        for args in (["pad", 0, 1], ["adc", 0, 20, 400], ["dial", 1024],
                     ["key", 17, "down"],
                     ["key", "play", "down", "--active-high"],
                     ["mode-dial", "c3"], ["vd", 231], ["sd", "eject", "card"],
                     ["sd", "insert", "--rw"], ["grab", "0xffffffffffffffff", "raw"]):
            self.cli("--mock", *args, ok=False)
        self.cli("sd", "eject", ok=False)

    def test_unix_qmp_handshake_event_and_rejection(self):
        path = self.work / "qmp"
        def server(listener, reject):
            peer, _ = listener.accept()
            with peer, peer.makefile("rwb") as stream:
                peer.settimeout(4)
                stream.write(b'{"QMP":{"version":{},"capabilities":[]}}\r\n')
                stream.flush()
                caps = json.loads(stream.readline())
                self.assertEqual(caps["execute"], "qmp_capabilities")
                stream.write(json.dumps({"return": {}, "id": caps["id"]}).encode() + b"\n")
                stream.flush()
                cmd = json.loads(stream.readline())
                self.assertEqual(cmd["arguments"]["value"], {"present": False})
                stream.write(b'{"event":"STOP"}\r\n')
                reply = {"error": {"desc": "absent object"}} if reject else {"return": {}}
                stream.write(json.dumps({**reply, "id": cmd["id"]}).encode() + b"\r\n")
                stream.flush()

        unix = hasattr(socket, "AF_UNIX")
        with socket.socket(socket.AF_UNIX if unix else socket.AF_INET) as listener, ThreadPoolExecutor(1) as pool:
            listener.bind(str(path) if unix else ("127.0.0.1", 0))
            if not unix:
                path = f"tcp:127.0.0.1:{listener.getsockname()[1]}"
            listener.listen(1)
            listener.settimeout(4)
            for reject in (False, True):
                future = pool.submit(server, listener, reject)
                output = self.cli("--socket", path, "sd", "eject", ok=not reject)
                future.result(timeout=5)
                if reject:
                    self.assertIn("absent object", output)
                else:
                    self.assertEqual(json.loads(output), {"return": {}, "id": "mc892-1"})


if __name__ == "__main__":
    unittest.main()
