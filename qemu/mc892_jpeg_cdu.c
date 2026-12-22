/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef MC892_STANDALONE
#include "qemu/osdep.h"
#include "qemu/rcu.h"
#include "qemu/timer.h"
#include "hw/irq.h"
#include "hw/sysbus.h"
#include "qapi/error.h"
#include "qapi/qmp/qdict.h"
#include "qapi/qmp/qlist.h"
#include "qapi/visitor.h"
#else
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#endif
#include "mc892_jpeg_cdu.h"
#include <setjmp.h>
#include <jpeglib.h>
#include <jerror.h>

enum {
    JPU_WINDOW = MC892_JPEG_CDU_CHANNELS,
    JPD_CTRL_WINDOW,
    WINDOW_COUNT,
    CDU_CONTROL = 0x000, CDU_ACK = 0x004, CDU_STATUS = 0x00c,
    CDU_RUN = 0x018,
    CDU_CONTROL_START = 1u << 3, CDU_ACK_BIT = 1u << 1,
    CDU_RUN_ENABLE = 1u << 0, CDU_RUN_START = 1u << 8,
    CDU_BUSY = 1u << 8, CDU_PENDING = 1u << 9,

    JPU_MODE = 0x034, JPU_MODE_DECODE = 1, JPU_MODE_ENCODE = 2,
    JPU_ENCODE_LIMIT = 0x048, JPU_OUTPUT_FLAG = 0x04c,
    JPU_STREAM_BASE = 0x060, JPU_STREAM_SIZE = 0x064,
    JPU_STREAM_CURSOR = 0x068, JPU_STREAM_END = 0x070,
    JPU_Y_BASE = 0x078, JPU_Y_STRIDE = 0x07c, JPU_Y_ROWS = 0x080,
    JPU_C_BASE = 0x084, JPU_C_STRIDE = 0x088, JPU_C_ROWS = 0x08c,
    JPU_Y_LAST_BLOCK = 0x098, JPU_WIDTH = 0x0a4, JPU_HEIGHT = 0x0a8, JPU_SAMPLING = 0x0ac,
    JPU_RUN = 0x800, JPU_STATUS = 0x808,
    JPU_RUN_ENABLE = 1u << 0,
    JPU_BUSY = 1u << 0, JPU_DONE = 1u << 1, JPU_DMA_ERROR = 1u << 2,

    JPD_FORMAT = 0x000, JPD_DECODE = 1 << 3, JPD_YUV420 = 2,
    JPD_CONTROL = 0x004, JPD_STATUS = 0x03c,
    JPE_LENGTH_B3 = 0x050, JPE_LENGTH_B2 = 0x02c,
    JPE_LENGTH_B1 = 0x030, JPE_LENGTH_B0 = 0x034,
    JPE_LENGTH_ADJUST = 14,
    JPD_START = 1, JPD_SUCCESS = 0x40, JPD_FAILED = 0x80,
    JPEG_MAX_DIM = 8192,
    STREAM_ALIGNMENT = 128,
    STREAM_PREFIX_BYTES = 128,
    STREAM_MAX_BYTES = 16 * 1024 * 1024,
};
#define STREAM_ADDR_LIMIT UINT32_C(0x20000000)

static const struct {
    uint32_t base, size;
    const char *name;
} windows[WINDOW_COUNT] = {
    { MC892_JPEG_CDU0_BASE, MC892_JPEG_CDU0_SIZE, "mc892-jpeg-cdu.ch0" },
    { MC892_JPEG_CDU1_BASE, MC892_JPEG_CDU1_SIZE, "mc892-jpeg-cdu.ch1" },
    { MC892_JPEG_CDU2_BASE, MC892_JPEG_CDU2_SIZE, "mc892-jpeg-cdu.ch2" },
    { MC892_JPEG_CDU3_BASE, MC892_JPEG_CDU3_SIZE, "mc892-jpeg-cdu.ch3" },
    { MC892_JPEG_JPU_BASE, MC892_JPEG_JPU_SIZE, "mc892-jpeg-cdu.jpu" },
    { MC892_JPEG_CTRL_BASE, MC892_JPEG_CTRL_SIZE, "mc892-jpeg-cdu.jpd-control" },
};

static const unsigned intids[MC892_JPEG_CDU_CHANNELS] = {
    MC892_JPEG_CDU0_INTID, MC892_JPEG_CDU1_INTID,
    MC892_JPEG_CDU2_INTID, MC892_JPEG_CDU3_INTID,
};

typedef struct {
    uint32_t base, size, cursor, end;
    uint32_t encode_limit;
} StreamBuffer;

typedef struct {
    uint32_t base, stride, rows;
} PixelPlane;

typedef struct {
    PixelPlane y, c;
    uint32_t width, height, sampling, last_y_block;
} PictureBuffer;

struct MC892JPEGCDU {
    MC892JPEGDMARead dma;
    MC892JPEGDMAWrite write;
    MC892JPEGIRQ irq;
    void *opaque;
    uint32_t regs[WINDOW_COUNT][MC892_JPEG_JPU_SIZE / 4];
    bool busy[MC892_JPEG_CDU_CHANNELS];
    bool irq_level[MC892_JPEG_CDU_CHANNELS];
    StreamBuffer stream;
    PictureBuffer picture;
    uint32_t jpu_mode;
    bool encode_fixture;
    bool jpu_busy;
    uint32_t jpu_result;
    size_t sampled_bytes, decoded_bytes, encoded_bytes;
};

static void set_irq(MC892JPEGCDU *s, unsigned channel, bool level)
{
    if (s->irq_level[channel] != level) {
        s->irq_level[channel] = level;
        if (s->irq) {
            s->irq(s->opaque, intids[channel], level);
        }
    }
}

MC892JPEGCDU *mc892_jpeg_cdu_new(MC892JPEGDMARead dma, MC892JPEGDMAWrite write,
                               MC892JPEGIRQ irq, void *opaque)
{
    MC892JPEGCDU *s = calloc(1, sizeof(*s));

    if (s) {
        s->dma = dma;
        s->write = write;
        s->irq = irq;
        s->opaque = opaque;
    }
    return s;
}

void mc892_jpeg_cdu_reset(MC892JPEGCDU *s)
{
    memset(s->regs, 0, sizeof(s->regs));
    memset(s->busy, 0, sizeof(s->busy));
    s->stream = (StreamBuffer){0};
    s->picture = (PictureBuffer){0};
    s->jpu_mode = 0;
    s->decoded_bytes = 0;
    s->encoded_bytes = 0;
    s->jpu_busy = false;
    s->jpu_result = 0;
    s->sampled_bytes = 0;
    for (unsigned i = 0; i < MC892_JPEG_CDU_CHANNELS; i++) {
        set_irq(s, i, false);
    }
}

void mc892_jpeg_cdu_free(MC892JPEGCDU *s)
{
    if (s) {
        mc892_jpeg_cdu_reset(s);
        free(s);
    }
}

static bool valid_width(unsigned window, uint64_t off, unsigned size, bool write)
{
    if (window == JPU_WINDOW && off == JPU_OUTPUT_FLAG) {
        return size == 2 && !write;
    }
    return size == 4 && !(off & 3);
}

static int decode(uint64_t addr, unsigned size, bool write, unsigned *off)
{
    for (unsigned i = 0; i < WINDOW_COUNT; i++) {
        if (addr >= windows[i].base && addr - windows[i].base < windows[i].size) {
            *off = addr - windows[i].base;
            return valid_width(i, *off, size, write) ? (int)i : -1;
        }
    }
    return -1;
}

static bool has_register(unsigned window, unsigned off)
{
    if (window == JPD_CTRL_WINDOW) {
        switch (off) {
        case JPD_FORMAT: case JPD_CONTROL: case JPD_STATUS:
        case 0x00c: case 0x010: case 0x01c: case 0x020: case 0x024: case 0x028:
        case 0x02c: case 0x030: case 0x034: case 0x038: case 0x040: case 0x048:
        case 0x050:
            return true;
        default:
            return false;
        }
    }
    if (window == JPU_WINDOW) {
        if (off <= 0x02c) {
            return true;
        }
        switch (off) {
        case 0x034: case 0x040: case 0x044: case JPU_ENCODE_LIMIT: case JPU_OUTPUT_FLAG:
        case 0x050: case 0x054: case 0x058:
        case JPU_STREAM_SIZE: case JPU_STREAM_BASE: case JPU_STREAM_CURSOR:
        case JPU_STREAM_END:
        case 0x078: case 0x07c: case 0x080: case 0x084:
        case 0x088: case 0x08c: case 0x098: case 0x0a4: case 0x0a8: case 0x0ac:
        case 0x0b0: case 0x0b4: case 0x0b8: case 0x0d4:
        case JPU_RUN: case JPU_STATUS: case 0x810:
            return true;
        default:
            return false;
        }
    }
    if (off == CDU_STATUS || off == CDU_RUN) {
        return true;
    }
    switch (window) {
    case 0:
        return off == CDU_CONTROL || off == CDU_ACK;
    case 1:
        switch (off) {
        case CDU_CONTROL: case CDU_ACK: case 0x010: case 0x014:
        case 0x020: case 0x024: case 0x028: case 0x02c:
        case 0x030: case 0x034: case 0x038: case 0x03c:
        case 0x044: case 0x048: case 0x050:
        case 0x104: case 0x108: case 0x10c: case 0x110: case 0x138:
        case 0x180: case 0x184: case 0x188: case 0x18c: case 0x1c4: case 0x1d4:
        case 0x200: case 0x2b4: case 0x2c0: case 0x2cc: case 0x2ec:
        case 0x310: case 0x314: case 0x318: case 0x324:
        case 0x400: case 0x510: case 0x534: case 0x548: case 0x54c: case 0x558:
            return true;
        default:
            return false;
        }
    case 3:
        switch (off) {
        case 0x000: case 0x008: case 0x0a0: case 0x0a8:
        case 0x0ac: case 0x0c4: case 0x204: case 0x208:
            return true;
        default:
            return false;
        }
    default:
        return false;
    }
}

bool mc892_jpeg_cdu_read(const MC892JPEGCDU *s, uint64_t addr, unsigned size,
                       uint32_t *value)
{
    unsigned off;
    int window = decode(addr, size, false, &off);

    if (window < 0 || !value) {
        return false;
    }
    if (window == JPU_WINDOW && off == JPU_STATUS) {
        *value = s->jpu_result | (s->jpu_busy ? JPU_BUSY : 0);
    } else {
        *value = s->regs[window][off / 4];
        if (window < JPU_WINDOW && off == CDU_STATUS) {
            *value |= (s->busy[window] ? CDU_BUSY : 0) |
                      (s->irq_level[window] ? CDU_PENDING : 0);
        }
    }
    return true;
}

static void write_cdu(MC892JPEGCDU *s, unsigned channel, unsigned off,
                      uint32_t value)
{
    uint32_t *reg = &s->regs[channel][off / 4];

    if (channel < 2 && off == CDU_CONTROL) {
        if (value & CDU_CONTROL_START) {
            s->busy[channel] = true;
        }
        value &= ~CDU_CONTROL_START;
    } else if (channel < 2 && off == CDU_ACK) {
        if (value & CDU_ACK_BIT) {
            set_irq(s, channel, false);
        }
        value &= ~CDU_ACK_BIT;
    } else if (off == CDU_STATUS) {
        if (channel >= 2 && !(value & CDU_PENDING)) {
            set_irq(s, channel, false);
        }
        value &= ~(CDU_BUSY | CDU_PENDING);
    } else if (off == CDU_RUN) {
        if ((*reg & CDU_RUN_ENABLE) && !(value & CDU_RUN_ENABLE)) {
            s->busy[channel] = false;
        } else if (channel >= 2 && (value & CDU_RUN_START)) {
            s->busy[channel] = true;
        }
        if (channel >= 2) {
            value &= ~CDU_RUN_START;
        }
    }
    *reg = value;
}

static void set_encode_length(MC892JPEGCDU *s, size_t bytes)
{
    uint32_t *control = s->regs[JPD_CTRL_WINDOW];
    uint32_t count = bytes ? bytes + JPE_LENGTH_ADJUST : 0;

    /* The stock reader combines four word reads and subtracts 14. */
    control[JPE_LENGTH_B3 / 4] = count >> 24;
    control[JPE_LENGTH_B2 / 4] = (count >> 16) & 0xff;
    control[JPE_LENGTH_B1 / 4] = (count >> 8) & 0xff;
    control[JPE_LENGTH_B0 / 4] = count & 0xff;
}

static bool fixture_encode(const MC892JPEGCDU *s, uint32_t mode)
{
    return s->encode_fixture && mode == JPU_MODE_ENCODE;
}

static void submit_jpu(MC892JPEGCDU *s, uint32_t mode)
{
    const uint32_t *regs = s->regs[JPU_WINDOW];
    const uint32_t *control = s->regs[JPD_CTRL_WINDOW];
    uint32_t format = control[JPD_FORMAT / 4] & 0xf;
    uint32_t sampling = regs[JPU_SAMPLING / 4];
    bool encoding = fixture_encode(s, mode);
    uint32_t expected_format = encoding ? sampling : JPD_DECODE | sampling;

    s->stream = (StreamBuffer){
        .base = regs[JPU_STREAM_BASE / 4],
        .size = regs[JPU_STREAM_SIZE / 4],
        .cursor = regs[JPU_STREAM_CURSOR / 4],
        .end = regs[JPU_STREAM_END / 4],
        .encode_limit = regs[JPU_ENCODE_LIMIT / 4],
    };
    s->picture = (PictureBuffer){
        .y = { regs[JPU_Y_BASE / 4], regs[JPU_Y_STRIDE / 4], regs[JPU_Y_ROWS / 4] },
        .c = { regs[JPU_C_BASE / 4], regs[JPU_C_STRIDE / 4], regs[JPU_C_ROWS / 4] },
        .width = regs[JPU_WIDTH / 4],
        .height = regs[JPU_HEIGHT / 4],
        .last_y_block = regs[JPU_Y_LAST_BLOCK / 4],
        .sampling = format == expected_format ? sampling : UINT32_MAX,
    };
    s->jpu_mode = mode;
    s->jpu_busy = true;
    s->jpu_result = 0;
    s->sampled_bytes = 0;
    s->decoded_bytes = 0;
    s->encoded_bytes = 0;
    if (encoding) {
        set_encode_length(s, 0);
    }
    s->regs[JPD_CTRL_WINDOW][JPD_STATUS / 4] = 0;
}

static void write_jpu(MC892JPEGCDU *s, unsigned off, uint32_t value)
{
    uint32_t *regs = s->regs[JPU_WINDOW];

    if (off == JPU_STATUS) {
        if (!value) {
            s->jpu_result = 0;
        }
        return;
    }
    if (off == JPU_RUN) {
        if (!(value & JPU_RUN_ENABLE)) {
            s->jpu_busy = false;
        } else if (!s->jpu_busy && !regs[JPU_MODE / 4]) {
            /* Mode zero remains the standalone DMA sampler used by qtest. */
            submit_jpu(s, 0);
        }
    }
    regs[off / 4] = value;
}

static void write_jpd_control(MC892JPEGCDU *s, unsigned off, uint32_t value)
{
    uint32_t *regs = s->regs[JPD_CTRL_WINDOW];
    const uint32_t *jpu = s->regs[JPU_WINDOW];

    if (off == JPD_STATUS && value) {
        return;
    }
    if (fixture_encode(s, jpu[JPU_MODE / 4]) &&
        (off == JPE_LENGTH_B3 || off == JPE_LENGTH_B2 ||
         off == JPE_LENGTH_B1 || off == JPE_LENGTH_B0)) {
        return;
    }
    if (off == JPD_CONTROL && (value & JPD_START) && !(regs[off / 4] & JPD_START) &&
        (jpu[JPU_RUN / 4] & JPU_RUN_ENABLE) && !s->jpu_busy &&
        jpu[JPU_MODE / 4]) {
        submit_jpu(s, jpu[JPU_MODE / 4]);
    }
    regs[off / 4] = value;
}

bool mc892_jpeg_cdu_write(MC892JPEGCDU *s, uint64_t addr, unsigned size,
                        uint32_t value)
{
    unsigned off;
    int window = decode(addr, size, true, &off);

    if (window < 0) {
        return false;
    }
    if (has_register(window, off)) {
        if (window == JPU_WINDOW) {
            write_jpu(s, off, value);
        } else if (window == JPD_CTRL_WINDOW) {
            write_jpd_control(s, off, value);
        } else {
            write_cdu(s, window, off, value);
        }
    }
    return true;
}

static bool valid_stream(const StreamBuffer *stream)
{
    uint64_t end = (uint64_t)stream->base + stream->size;

    /* The base and span are aligned. The cursor is a byte offset within
     * that buffer. Validate the complete descriptor before probing RAM. */
    return stream->size <= STREAM_MAX_BYTES &&
           stream->cursor < stream->size &&
           !((stream->base | stream->size) & (STREAM_ALIGNMENT - 1)) &&
           end <= STREAM_ADDR_LIMIT && end == stream->end;
}

static bool readable_stream(const MC892JPEGCDU *s)
{
    const StreamBuffer *stream = &s->stream;

    return s->dma && valid_stream(stream) &&
           s->dma(s->opaque, stream->base, NULL, stream->size);
}

static size_t sample_stream(MC892JPEGCDU *s)
{
    uint8_t prefix[STREAM_PREFIX_BYTES];
    const StreamBuffer *stream = &s->stream;
    size_t bytes = stream->size - stream->cursor;

    if (bytes > sizeof(prefix)) {
        bytes = sizeof(prefix);
    }
    return readable_stream(s) &&
           s->dma(s->opaque, stream->base + stream->cursor, prefix, bytes)
           ? bytes : 0;
}

typedef struct {
    struct jpeg_error_mgr parent;
    jmp_buf abort;
} JpegError;

static void jpeg_abort_job(j_common_ptr cinfo)
{
    JpegError *err = (JpegError *)cinfo->err;

    longjmp(err->abort, 1);
}

static void jpeg_decode_message(j_common_ptr cinfo, int level)
{
    /* libjpeg can conceal a truncated stream with a synthesized end marker. */
    if (level < 0) {
        jpeg_abort_job(cinfo);
    }
}

static bool valid_plane(const PixelPlane *plane,
                        unsigned row_bytes, unsigned rows, uint32_t *end)
{
    uint64_t span = (uint64_t)plane->stride * (rows - 1) + row_bytes;
    uint64_t limit = plane->base + span;

    if (((plane->base | plane->stride) & (STREAM_ALIGNMENT - 1)) ||
        plane->stride > UINT16_MAX || plane->stride < row_bytes || plane->rows < rows ||
        limit > STREAM_ADDR_LIMIT) {
        return false;
    }
    *end = limit;
    return true;
}

static bool write_plane(const MC892JPEGCDU *s, const PixelPlane *plane,
                        const uint8_t *pixels, unsigned row_bytes, unsigned rows)
{
    for (unsigned row = 0; row < rows; row++) {
        if (!s->write(s->opaque, plane->base + (uint64_t)row * plane->stride,
                      pixels + (size_t)row * row_bytes, row_bytes)) {
            return false;
        }
    }
    return true;
}

static void decode_420_rows(j_decompress_ptr jpeg, uint8_t *luma, uint8_t *chroma,
                            unsigned width, unsigned height)
{
    JSAMPARRAY rows[3];
    unsigned c_width = (width + 1) / 2;
    unsigned c_height = (height + 1) / 2;

    for (unsigned i = 0; i < 3; i++) {
        unsigned block_rows = i == 0 ? 2 * DCTSIZE : DCTSIZE;

        rows[i] = jpeg->mem->alloc_sarray((j_common_ptr)jpeg, JPOOL_IMAGE,
                  jpeg->comp_info[i].width_in_blocks * DCTSIZE, block_rows);
    }
    for (unsigned top = 0; top < height; top += 2 * DCTSIZE) {
        if (jpeg_read_raw_data(jpeg, rows, 2 * DCTSIZE) != 2 * DCTSIZE) {
            jpeg_abort_job((j_common_ptr)jpeg);
        }
        for (unsigned y = top; y < top + 2 * DCTSIZE && y < height; y++) {
            memcpy(luma + (size_t)y * width, rows[0][y - top], width);
        }
        for (unsigned y = top / 2; y < top / 2 + DCTSIZE && y < c_height; y++) {
            uint8_t *dest = chroma + (size_t)y * (2 * c_width);
            const uint8_t *cb = rows[1][y - top / 2];
            const uint8_t *cr = rows[2][y - top / 2];

            for (unsigned x = 0; x < c_width; x++) {
                dest[2 * x] = cb[x] ^ 0x80;
                dest[2 * x + 1] = cr[x] ^ 0x80;
            }
        }
    }
}

static size_t decode_420(MC892JPEGCDU *s, const uint8_t *input, size_t size)
{
    /* Storage used after longjmp lives outside the C stack frame containing
     * setjmp, or holds pointers assigned before that call. */
    struct jpeg_decompress_struct *jpeg = calloc(1, sizeof(*jpeg));
    JpegError error;
    uint8_t *volatile pixels = NULL;
    volatile size_t written = 0;
    const PictureBuffer *picture = &s->picture;
    unsigned width, height, c_row_bytes, c_height;
    size_t y_bytes, c_bytes;
    uint32_t y_end, c_end;

    if (!jpeg) {
        return 0;
    }
    jpeg->err = jpeg_std_error(&error.parent);
    error.parent.error_exit = jpeg_abort_job;
    error.parent.emit_message = jpeg_decode_message;
    if (setjmp(error.abort)) {
        goto out;
    }
    jpeg_create_decompress(jpeg);
    jpeg_mem_src(jpeg, input, size);
    if (jpeg_read_header(jpeg, TRUE) != JPEG_HEADER_OK ||
        jpeg->jpeg_color_space != JCS_YCbCr || jpeg->num_components != 3 ||
        jpeg->data_precision != 8 || jpeg->progressive_mode ||
        jpeg->arith_code || jpeg_has_multiple_scans(jpeg) ||
        jpeg->comp_info[0].h_samp_factor != 2 || jpeg->comp_info[0].v_samp_factor != 2 ||
        jpeg->comp_info[1].h_samp_factor != 1 || jpeg->comp_info[1].v_samp_factor != 1 ||
        jpeg->comp_info[2].h_samp_factor != 1 || jpeg->comp_info[2].v_samp_factor != 1) {
        goto out;
    }
    width = jpeg->image_width;
    height = jpeg->image_height;
    c_row_bytes = (width + 1) & ~1u;
    c_height = (height + 1) / 2;
    if (!width || !height || width > JPEG_MAX_DIM || height > JPEG_MAX_DIM ||
        ((width + 15) & ~15u) != picture->width ||
        (((height + 7) & ~7u) | 1) != picture->height ||
        !valid_plane(&picture->y, width, height, &y_end) ||
        !s->write(s->opaque, picture->y.base, NULL, y_end - picture->y.base) ||
        (y_end - picture->y.base - 1) / STREAM_ALIGNMENT > picture->last_y_block ||
        !valid_plane(&picture->c, c_row_bytes, c_height, &c_end) ||
        !s->write(s->opaque, picture->c.base, NULL, c_end - picture->c.base) ||
        (picture->y.base < c_end && picture->c.base < y_end)) {
        goto out;
    }
    y_bytes = (size_t)width * height;
    c_bytes = (size_t)c_row_bytes * c_height;
    pixels = malloc(y_bytes + c_bytes);
    if (!pixels) {
        goto out;
    }
    jpeg->raw_data_out = TRUE;
    if (!jpeg_start_decompress(jpeg)) {
        goto out;
    }
    decode_420_rows(jpeg, pixels, pixels + y_bytes, width, height);
    if (jpeg_finish_decompress(jpeg) &&
        write_plane(s, &picture->y, pixels, width, height) &&
        write_plane(s, &picture->c, pixels + y_bytes, c_row_bytes, c_height)) {
        written = y_bytes + c_bytes;
    }
out:
    jpeg_destroy_decompress(jpeg);
    free(pixels);
    free(jpeg);
    return written;
}

static size_t decode_stream(MC892JPEGCDU *s)
{
    const StreamBuffer *stream = &s->stream;
    size_t written = 0;

    if (!s->write || s->jpu_mode != JPU_MODE_DECODE ||
        s->picture.sampling != JPD_YUV420 || !readable_stream(s)) {
        return 0;
    }
    size_t size = stream->size - stream->cursor;
    uint8_t *input = malloc(size);

    if (!input) {
        return 0;
    }
    if (s->dma(s->opaque, stream->base + stream->cursor, input, size)) {
        written = decode_420(s, input, size);
    }
    free(input);
    return written;
}

static void encode_destination_noop(j_compress_ptr jpeg)
{
    /* The caller owns the staging buffer for the entire compression. */
    (void)jpeg;
}

static boolean encode_destination_full(j_compress_ptr jpeg)
{
    ERREXIT(jpeg, JERR_BUFFER_SIZE);
    return FALSE;
}

static bool read_encode_rows(const MC892JPEGCDU *s, const PixelPlane *plane,
                             JSAMPARRAY rows, unsigned first, unsigned count,
                             unsigned height, unsigned width)
{
    for (unsigned row = 0; row < count; row++) {
        unsigned source = first + row;

        if (source >= height) {
            memcpy(rows[row], rows[row - 1], width);
        } else if (!s->dma(s->opaque, plane->base + (uint64_t)source * plane->stride,
                           rows[row], width)) {
            return false;
        }
    }
    return true;
}

static size_t encode_420(MC892JPEGCDU *s, uint8_t *output, size_t capacity)
{
    struct jpeg_compress_struct *jpeg = calloc(1, sizeof(*jpeg));
    struct jpeg_destination_mgr *dest = calloc(1, sizeof(*dest));
    const PictureBuffer *picture = &s->picture;
    unsigned width = picture->width, height = picture->height;
    JpegError error;
    volatile size_t size = 0;
    JSAMPARRAY rows[3], interleaved;

    if (!jpeg || !dest) {
        free(jpeg);
        free(dest);
        return 0;
    }
    jpeg->err = jpeg_std_error(&error.parent);
    error.parent.error_exit = jpeg_abort_job;
    if (setjmp(error.abort)) {
        goto out;
    }
    jpeg_create_compress(jpeg);
    *dest = (struct jpeg_destination_mgr){
        .next_output_byte = output,
        /* libjpeg refills as soon as the buffer is full, including at EOI. */
        .free_in_buffer = capacity + 1,
        .init_destination = encode_destination_noop,
        .empty_output_buffer = encode_destination_full,
        .term_destination = encode_destination_noop,
    };
    jpeg->dest = dest;
    jpeg->image_width = width;
    jpeg->image_height = height;
    jpeg->input_components = 3;
    jpeg->in_color_space = JCS_YCbCr;
    jpeg_set_defaults(jpeg);
    jpeg->raw_data_in = TRUE;
    jpeg_start_compress(jpeg, TRUE);

    for (unsigned i = 0; i < 3; i++) {
        rows[i] = jpeg->mem->alloc_sarray((j_common_ptr)jpeg, JPOOL_IMAGE,
                                         i == 0 ? width : width / 2,
                                         i == 0 ? 2 * DCTSIZE : DCTSIZE);
    }
    interleaved = jpeg->mem->alloc_sarray((j_common_ptr)jpeg, JPOOL_IMAGE,
                                         width, DCTSIZE);
    for (unsigned top = 0; top < height; top += 2 * DCTSIZE) {
        if (!read_encode_rows(s, &picture->y, rows[0], top, 2 * DCTSIZE, height, width) ||
            !read_encode_rows(s, &picture->c, interleaved, top / 2, DCTSIZE,
                              height / 2, width)) {
            goto out;
        }
        for (unsigned row = 0; row < DCTSIZE; row++) {
            for (unsigned x = 0; x < width / 2; x++) {
                rows[1][row][x] = interleaved[row][2 * x] ^ 0x80;
                rows[2][row][x] = interleaved[row][2 * x + 1] ^ 0x80;
            }
        }
        if (jpeg_write_raw_data(jpeg, rows, 2 * DCTSIZE) != 2 * DCTSIZE) {
            goto out;
        }
    }
    jpeg_finish_compress(jpeg);
    size = capacity + 1 - dest->free_in_buffer;
out:
    jpeg_destroy_compress(jpeg);
    free(dest);
    free(jpeg);
    return size;
}

static bool overlaps(uint32_t first, uint32_t end, uint32_t second, uint32_t second_end)
{
    return first < second_end && second < end;
}

static size_t encode_stream(MC892JPEGCDU *s)
{
    const StreamBuffer *stream = &s->stream;
    const PictureBuffer *picture = &s->picture;
    unsigned width = picture->width, height = picture->height;
    uint32_t y_end, c_end;
    size_t size;

    /* Only the offline baseline 4:2:0 full-JPEG mode is modeled. The firmware
     * can prewrite its own header and program custom tables outside this model. */
    if (!s->dma || !s->write || picture->sampling != JPD_YUV420 ||
        !width || width > JPEG_MAX_DIM || width % 16 ||
        !height || height > JPEG_MAX_DIM || height % 8 ||
        !valid_stream(stream) ||
        !stream->encode_limit || stream->encode_limit > stream->size - stream->cursor ||
        !valid_plane(&picture->y, width, height, &y_end) ||
        (y_end - picture->y.base - 1) / STREAM_ALIGNMENT > picture->last_y_block ||
        !valid_plane(&picture->c, width, height / 2, &c_end) ||
        overlaps(picture->y.base, y_end, picture->c.base, c_end) ||
        overlaps(stream->base, stream->end, picture->y.base, y_end) ||
        overlaps(stream->base, stream->end, picture->c.base, c_end) ||
        !s->dma(s->opaque, picture->y.base, NULL, y_end - picture->y.base) ||
        !s->dma(s->opaque, picture->c.base, NULL, c_end - picture->c.base) ||
        !s->write(s->opaque, stream->base, NULL, stream->size)) {
        return 0;
    }

    size_t capacity = stream->encode_limit;
    uint8_t *output = malloc(capacity + 1);

    if (!output) {
        return 0;
    }
    size = encode_420(s, output, capacity);
    if (size && !s->write(s->opaque, stream->base + stream->cursor, output, size)) {
        size = 0;
    }
    free(output);
    return size;
}

void mc892_jpeg_cdu_step(MC892JPEGCDU *s)
{
    for (unsigned i = 0; i < MC892_JPEG_CDU_CHANNELS; i++) {
        if (s->busy[i]) {
            s->busy[i] = false;
            set_irq(s, i, true);
        }
    }
    if (s->jpu_busy) {
        if (fixture_encode(s, s->jpu_mode)) {
            s->encoded_bytes = encode_stream(s);
            set_encode_length(s, s->encoded_bytes);
            s->jpu_result = JPU_DONE | (s->encoded_bytes ? 0 : JPU_DMA_ERROR);
            s->regs[JPD_CTRL_WINDOW][JPD_STATUS / 4] =
                s->encoded_bytes ? JPD_SUCCESS : JPD_FAILED;
        } else if (s->jpu_mode) {
            s->decoded_bytes = decode_stream(s);
            s->jpu_result = JPU_BUSY | JPU_DONE;
            s->regs[JPD_CTRL_WINDOW][JPD_STATUS / 4] =
                s->decoded_bytes ? JPD_SUCCESS : JPD_FAILED;
        } else {
            s->sampled_bytes = sample_stream(s);
            s->jpu_result = s->sampled_bytes ? JPU_DONE : JPU_DMA_ERROR;
        }
        s->jpu_busy = false;
    }
}

#ifndef MC892_STANDALONE
typedef struct {
    MemoryRegion mmio;
    MC892JPEGCDUDevice *device;
    unsigned index;
} JPEGWindow;

struct MC892JPEGCDUDevice {
    SysBusDevice parent_obj;
    MemoryRegion *sysmem;
    AddressSpace dma_as;
    JPEGWindow bank[WINDOW_COUNT];
    qemu_irq irq[MC892_JPEG_CDU_CHANNELS];
    QEMUTimer *timer;
    MC892JPEGCDU *core;
    bool encode_fixture;
};
DECLARE_INSTANCE_CHECKER(MC892JPEGCDUDevice, MC892_JPEG_CDU, TYPE_MC892_JPEG_CDU)

static bool jpeg_dma_ram(MC892JPEGCDUDevice *d, uint64_t address, size_t bytes,
                         bool is_write)
{
    MemTxAttrs attrs = { .memory = 1 };
    hwaddr next = address;
    size_t left = bytes;

    RCU_READ_LOCK_GUARD();
    while (left) {
        hwaddr translated, length = left;
        MemoryRegion *mr = address_space_translate(&d->dma_as, next, &translated,
                                                  &length, is_write, attrs);

        if (!length || length > left || !memory_region_is_ram(mr) ||
            memory_region_is_rom(mr) || !memory_access_is_direct(mr, is_write)) {
            return false;
        }
        next += length;
        left -= length;
    }
    return true;
}

static bool jpeg_dma_read(void *opaque, uint64_t address, uint8_t *buf,
                          size_t bytes)
{
    MC892JPEGCDUDevice *d = opaque;
    MemTxAttrs attrs = { .memory = 1 };

    return jpeg_dma_ram(d, address, bytes, false) &&
           (!buf || address_space_read(&d->dma_as, address, attrs,
                                       buf, bytes) == MEMTX_OK);
}

static bool jpeg_dma_write(void *opaque, uint64_t address, const uint8_t *buf,
                           size_t bytes)
{
    MC892JPEGCDUDevice *d = opaque;
    MemTxAttrs attrs = { .memory = 1 };

    return jpeg_dma_ram(d, address, bytes, true) &&
           (!buf || address_space_write(&d->dma_as, address, attrs,
                                        buf, bytes) == MEMTX_OK);
}

static void jpeg_irq(void *opaque, unsigned intid, bool level)
{
    MC892JPEGCDUDevice *d = opaque;

    for (unsigned i = 0; i < MC892_JPEG_CDU_CHANNELS; i++) {
        if (intids[i] == intid) {
            qemu_set_irq(d->irq[i], level);
            return;
        }
    }
}

static void jpeg_complete(void *opaque)
{
    MC892JPEGCDUDevice *d = opaque;

    mc892_jpeg_cdu_step(d->core);
}

static bool jpeg_mmio_accepts(void *opaque, hwaddr off, unsigned size,
                              bool write, MemTxAttrs attrs)
{
    const JPEGWindow *bank = opaque;

    (void)attrs;
    return valid_width(bank->index, off, size, write);
}

static uint64_t jpeg_mmio_read(void *opaque, hwaddr off, unsigned size)
{
    const JPEGWindow *bank = opaque;
    uint32_t value = 0;

    mc892_jpeg_cdu_read(bank->device->core, windows[bank->index].base + off,
                       size, &value);
    return value;
}

static void jpeg_mmio_write(void *opaque, hwaddr off, uint64_t value, unsigned size)
{
    const JPEGWindow *bank = opaque;
    MC892JPEGCDUDevice *d = bank->device;
    bool busy;

    if (!mc892_jpeg_cdu_write(d->core, windows[bank->index].base + off,
                             size, value)) {
        return;
    }
    busy = d->core->jpu_busy;
    for (unsigned i = 0; i < MC892_JPEG_CDU_CHANNELS; i++) {
        busy |= d->core->busy[i];
    }
    if (!busy) {
        timer_del(d->timer);
    } else if (!timer_pending(d->timer)) {
        timer_mod(d->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + 1000);
    }
}

static const MemoryRegionOps jpeg_ops = {
    .read = jpeg_mmio_read,
    .write = jpeg_mmio_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 2, .max_access_size = 4, .unaligned = false,
        .accepts = jpeg_mmio_accepts,
    },
    .impl = { .min_access_size = 2, .max_access_size = 4 },
};

static void jpeg_state_get(Object *obj, Visitor *v, const char *name,
                           void *opaque, Error **errp)
{
    const MC892JPEGCDU *s = MC892_JPEG_CDU(obj)->core;
    QDict *dict = qdict_new();
    QObject *out = QOBJECT(dict);

    (void)opaque;
    if (s) {
        QList *channels = qlist_new();
        const uint32_t *regs = s->regs[JPU_WINDOW];

        for (unsigned i = 0; i < MC892_JPEG_CDU_CHANNELS; i++) {
            QDict *channel = qdict_new();

            qdict_put_int(channel, "base", windows[i].base);
            qdict_put_int(channel, "intid", intids[i]);
            qdict_put_bool(channel, "busy", s->busy[i]);
            qdict_put_bool(channel, "irq", s->irq_level[i]);
            qlist_append(channels, channel);
        }
        qdict_put(dict, "channels", channels);
        qdict_put_bool(dict, "jpu-busy", s->jpu_busy);
        qdict_put_int(dict, "jpu-result", s->jpu_result);
        qdict_put_int(dict, "stream-base", regs[JPU_STREAM_BASE / 4]);
        qdict_put_int(dict, "stream-size", regs[JPU_STREAM_SIZE / 4]);
        qdict_put_int(dict, "stream-aux", regs[JPU_STREAM_CURSOR / 4]);
        qdict_put_int(dict, "stream-end", regs[JPU_STREAM_END / 4]);
        qdict_put_int(dict, "sampled-bytes", s->sampled_bytes);
        qdict_put_int(dict, "decoded-bytes", s->decoded_bytes);
        if (s->encode_fixture) {
            qdict_put_int(dict, "encoded-bytes", s->encoded_bytes);
        }
        qdict_put_int(dict, "jpd-status", s->regs[JPD_CTRL_WINDOW][JPD_STATUS / 4]);
    }
    visit_type_any(v, name, &out, errp);
    qobject_unref(out);
}

static void jpeg_realize(DeviceState *dev, Error **errp)
{
    MC892JPEGCDUDevice *d = MC892_JPEG_CDU(dev);

    if (!d->sysmem) {
        error_setg(errp, "MC892 JPEG CDU requires board system memory");
        return;
    }
    d->core = mc892_jpeg_cdu_new(jpeg_dma_read, jpeg_dma_write, jpeg_irq, d);
    if (!d->core) {
        error_setg(errp, "unable to allocate MC892 JPEG CDU core");
        return;
    }
    d->core->encode_fixture = d->encode_fixture;
    d->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, jpeg_complete, d);
    address_space_init(&d->dma_as, d->sysmem, TYPE_MC892_JPEG_CDU);
    memory_region_transaction_begin();
    for (unsigned i = 0; i < WINDOW_COUNT; i++) {
        memory_region_add_subregion(d->sysmem, windows[i].base, &d->bank[i].mmio);
    }
    memory_region_transaction_commit();
}

static void jpeg_unrealize(DeviceState *dev)
{
    MC892JPEGCDUDevice *d = MC892_JPEG_CDU(dev);

    timer_del(d->timer);
    timer_free(d->timer);
    d->timer = NULL;
    mc892_jpeg_cdu_free(d->core);
    d->core = NULL;
    memory_region_transaction_begin();
    for (unsigned i = 0; i < WINDOW_COUNT; i++) {
        memory_region_del_subregion(d->sysmem, &d->bank[i].mmio);
    }
    memory_region_transaction_commit();
    address_space_destroy(&d->dma_as);
}

static void jpeg_reset(DeviceState *dev)
{
    MC892JPEGCDUDevice *d = MC892_JPEG_CDU(dev);

    timer_del(d->timer);
    mc892_jpeg_cdu_reset(d->core);
}

static void jpeg_instance_init(Object *obj)
{
    MC892JPEGCDUDevice *d = MC892_JPEG_CDU(obj);

    for (unsigned i = 0; i < WINDOW_COUNT; i++) {
        JPEGWindow *bank = &d->bank[i];

        bank->device = d;
        bank->index = i;
        memory_region_init_io(&bank->mmio, obj, &jpeg_ops, bank,
                              windows[i].name, windows[i].size);
    }
    for (unsigned i = 0; i < MC892_JPEG_CDU_CHANNELS; i++) {
        sysbus_init_irq(SYS_BUS_DEVICE(obj), &d->irq[i]);
    }
}

static void jpeg_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    (void)data;
    dc->user_creatable = false;
    dc->realize = jpeg_realize;
    dc->unrealize = jpeg_unrealize;
    dc->reset = jpeg_reset;
    object_class_property_add(klass, "state", "any", jpeg_state_get, NULL, NULL, NULL);
}

static const TypeInfo jpeg_type = {
    .name = TYPE_MC892_JPEG_CDU,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(MC892JPEGCDUDevice),
    .instance_init = jpeg_instance_init,
    .class_init = jpeg_class_init,
};

static void jpeg_register_types(void)
{
    type_register_static(&jpeg_type);
}
type_init(jpeg_register_types)

MC892JPEGCDUDevice *mc892_jpeg_cdu_init(Object *parent, MemoryRegion *sysmem,
                                     DeviceState *gic, bool encode_fixture)
{
    DeviceState *dev = qdev_new(TYPE_MC892_JPEG_CDU);
    MC892JPEGCDUDevice *d = MC892_JPEG_CDU(dev);
    SysBusDevice *bus = SYS_BUS_DEVICE(dev);

    d->sysmem = sysmem;
    d->encode_fixture = encode_fixture;
    object_property_add_child(parent, TYPE_MC892_JPEG_CDU, OBJECT(dev));
    sysbus_realize_and_unref(bus, &error_fatal);
    for (unsigned i = 0; i < MC892_JPEG_CDU_CHANNELS; i++) {
        sysbus_connect_irq(bus, i, qdev_get_gpio_in(gic, intids[i] - 32));
    }
    return d;
}
#endif
