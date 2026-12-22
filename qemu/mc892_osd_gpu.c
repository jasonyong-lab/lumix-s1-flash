/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef MC892_STANDALONE
#include "qemu/osdep.h"
#include "exec/address-spaces.h"
#include "exec/memory.h"
#include "hw/irq.h"
#include "hw/qdev-core.h"
#include "qapi/error.h"
#include "qapi/qmp/qdict.h"
#include "qapi/qmp/qlist.h"
#include "qapi/visitor.h"
#include "qemu/bswap.h"
#include "qemu/module.h"
#include "qemu/rcu.h"
#include "qemu/timer.h"
#include "sysemu/reset.h"
#endif
#include "mc892_osd_gpu.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>

#define DONE_BIT (UINT32_C(1) << 26)
#define LCD_FIELD (UINT32_C(1) << 27)
#define LCD_ACTIVE (UINT32_C(1) << 28)
#define LCD_SYS_ACTIVE UINT32_C(1)
#define LCD_VD_ACK (UINT32_C(1) << 8)

#define DMP_MAX_WORDS 65536u
#define DMP_MAX_JOBS 512u
#define DMP_MAX_EDGES 8192u
#define DMP_MAX_DIMENSION 4096u
#define DMP_MAX_TEXTURE_BYTES (16u << 20)
#define DMP_RASTER_BUDGET (32u << 20)
#define DMP_MAX_CLIPS 32u
#define DMP_CURVE_STEPS 16u

typedef struct {
    const uint8_t *data;
    size_t pos, end;
} DmpStream;

typedef struct {
    uint32_t head;
    const uint8_t *data;
} DmpPacket;

typedef enum { DMP_END, DMP_PACKET, DMP_INVALID } DmpDecode;
typedef enum { DMP_DRAWN, DMP_UNSUPPORTED, DMP_FAILED } DmpDraw;

typedef struct {
    double x, y;
} DmpPoint;

typedef struct {
    DmpPoint a, b;
} DmpEdge;

typedef struct {
    DmpPoint first_normal, normal;
    bool have_segment;
} DmpStroke;

typedef struct {
    double x;
    int direction;
} DmpHit;

typedef struct {
    unsigned x0, y0, x1, y1;
} DmpClip;

typedef struct {
    uint32_t address;
    unsigned width, height, stride;
} DmpSurface;

typedef struct {
    DmpSurface image;
    unsigned width, height;
    double m[9];
    uint8_t *data;
} DmpTexture;

typedef struct {
    DmpTexture texture;
    const uint32_t *gradient;
    double gradient_matrix[9];
    uint8_t solid[4];
    bool blend;
} DmpPaint;

typedef struct {
    DmpEdge edges[DMP_MAX_EDGES];
    DmpHit hits[DMP_MAX_EDGES];
    uint8_t row[DMP_MAX_DIMENSION * 4];
    uint8_t coverage[DMP_MAX_DIMENSION];
    unsigned edge_count;
    uint64_t budget;
} DmpRaster;

static uint32_t dmp_le32(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 |
           (uint32_t)p[3] << 24;
}

static bool dmp_is_register(uint32_t head)
{
    return (head & 0xfff00000) == 0x40000000;
}

/* Parse on 32-bit boundaries. Path packets need not align to a bus word pair. */
static DmpDecode dmp_next_packet(DmpStream *stream, bool geometry, DmpPacket *p)
{
    unsigned words = 0;
    if (stream->pos == stream->end) {
        return DMP_END;
    }
    const uint8_t *data = stream->data + stream->pos;
    uint32_t head = dmp_le32(data);
    if (dmp_is_register(head)) {
        words = 2;
    } else if (geometry && !(head & 0xffff)) {
        switch (head >> 24) {
        case 0x28: case 0x29: case 0x2a: case 0x2b: case 0x2c:
            words = 3;
            break;
        case 0x30:
            words = 5;
            break;
        case 0x31:
            words = 7;
            break;
        case 0x32: case 0x33:
            words = 9;
            break;
        }
    }
    if (head == 0) {
        while (stream->pos < stream->end) {
            if (dmp_le32(stream->data + stream->pos)) {
                return DMP_INVALID;
            }
            stream->pos += 4;
        }
        return DMP_END;
    }
    if (!words || words * 4 > stream->end - stream->pos) {
        return DMP_INVALID;
    }
    *p = (DmpPacket){ head, data + 4 };
    stream->pos += words * 4;
    return DMP_PACKET;
}

static DmpDecode dmp_next_launch(DmpStream *stream, MC892DMPBank *bank,
                                 bool geometry, DmpStream *path,
                                 uint64_t *packets)
{
    unsigned launch = geometry ? 0x007c : 0x01a6;
    size_t start = stream->pos;
    bool path_pending = false;
    DmpDecode status;
    DmpPacket p;

    while ((status = dmp_next_packet(stream, geometry, &p)) == DMP_PACKET) {
        ++*packets;
        if (!dmp_is_register(p.head)) {
            path_pending = true;
            continue;
        }
        unsigned reg = p.head & 0xffff;
        unsigned lanes = (p.head >> 16) & 15;
        uint32_t value = dmp_le32(p.data), mask = 0;
        if (reg < sizeof(bank->written) / sizeof(bank->written[0]) && lanes) {
            for (unsigned i = 0; i < 4; i++) {
                if (lanes & (1u << i)) {
                    mask |= UINT32_C(0xff) << (8 * i);
                }
            }
            bank->words[reg] = (bank->words[reg] & ~mask) | (value & mask);
            bank->written[reg] = true;
        }
        if (!geometry && reg == 0x16b && lanes) {
            /* Bank 0 carries the captured linear gradient's 128 RGBA entries. */
            bank->gradient_upload = lanes == 15 && value == 0;
            if (!(bank->words[reg] >> 16)) {
                bank->gradient_next = 0;
            }
        } else if (!geometry && reg == 0x16c && lanes && bank->gradient_upload) {
            if (lanes == 15 && bank->gradient_next < MC892_DMP_GRADIENT_ENTRIES) {
                bank->gradient[bank->gradient_next++] = value;
            } else {
                bank->gradient_next = MC892_DMP_GRADIENT_ENTRIES + 1;
                bank->gradient_upload = false;
            }
        }
        if (reg == launch && (lanes & value & 1)) {
            if (path) {
                *path = (DmpStream){ stream->data, start, stream->pos - 8 };
            }
            return DMP_PACKET;
        }
    }
    return path_pending ? DMP_INVALID : status;
}

static bool dmp_ram_range(const MC892OSD *s, uint32_t address, uint64_t bytes,
                          bool write)
{
    return address && bytes && bytes <= (UINT64_C(1) << 32) - address &&
           s->dmp_memory.range(s->dmp_memory.opaque, address, bytes, write);
}

static float dmp_binary32(uint32_t word)
{
    float result;
    memcpy(&result, &word, sizeof(result));
    return result;
}

static double dmp_float24(uint32_t word)
{
    /* Rebase float24 to IEEE binary32 without changing the mantissa. */
    unsigned exponent = ((word >> 16) & 0x7f) + 64;
    uint32_t binary = ((word & 0x800000) << 8) | (exponent << 23) |
                      ((word & 0xffff) << 7);
    return (word & 0x7fffff) ? dmp_binary32(binary) : 0;
}

static void dmp_matrix(const uint32_t *words, double m[9])
{
    for (unsigned i = 0; i < 9; i++) {
        m[i] = dmp_float24(words[i]);
    }
}

static bool dmp_same_point(DmpPoint a, DmpPoint b)
{
    return a.x == b.x && a.y == b.y;
}

static bool dmp_add_edge(DmpRaster *r, DmpPoint a, DmpPoint b)
{
    if (a.y == b.y) {
        return true;
    }
    if (r->edge_count == DMP_MAX_EDGES) {
        return false;
    }
    r->edges[r->edge_count++] = (DmpEdge){ a, b };
    return true;
}

static void dmp_curve(DmpPoint a, const DmpPoint *p, unsigned degree,
                      DmpPoint points[DMP_CURVE_STEPS])
{
    /* Fixed subdivisions give a deterministic upper bound on edges per curve. */
    for (unsigned i = 1; i < DMP_CURVE_STEPS; i++) {
        double t = (double)i / DMP_CURVE_STEPS, s = 1 - t;
        DmpPoint next;
        if (degree == 2) {
            next.x = s*s*a.x + 2*s*t*p[0].x + t*t*p[1].x;
            next.y = s*s*a.y + 2*s*t*p[0].y + t*t*p[1].y;
        } else {
            next.x = s*s*s*a.x + 3*s*s*t*p[0].x + 3*s*t*t*p[1].x + t*t*t*p[2].x;
            next.y = s*s*s*a.y + 3*s*s*t*p[0].y + 3*s*t*t*p[1].y + t*t*t*p[2].y;
        }
        points[i - 1] = next;
    }
    points[DMP_CURVE_STEPS - 1] = p[degree - 1];
}

static DmpPoint dmp_transform(const double m[9], DmpPoint p)
{
    return (DmpPoint){ m[0]*p.x + m[3]*p.y + m[6],
                       m[1]*p.x + m[4]*p.y + m[7] };
}

static DmpPoint dmp_offset_point(DmpPoint p, DmpPoint v, int side)
{
    return (DmpPoint){ p.x + side*v.x, p.y + side*v.y };
}

static bool dmp_stroke_polygon(DmpRaster *r, const double m[9],
                               const DmpPoint *p, unsigned count)
{
    double area = 0;
    for (unsigned i = 1; i + 1 < count; i++) {
        area += (p[i].x - p[0].x) * (p[i + 1].y - p[0].y) -
                (p[i].y - p[0].y) * (p[i + 1].x - p[0].x);
    }
    if (area == 0) {
        return true;
    }
    DmpPoint prev = dmp_transform(m, p[0]);
    /* Give every piece the same winding so overlaps are covered only once. */
    for (unsigned i = 1; i <= count; i++) {
        DmpPoint next = dmp_transform(m, p[(area > 0 ? i : count - i) % count]);
        if (!dmp_add_edge(r, prev, next)) {
            return false;
        }
        prev = next;
    }
    return true;
}

static bool dmp_stroke_join(DmpRaster *r, const double m[9], DmpPoint p,
                            DmpPoint a, DmpPoint b)
{
    double cross = a.x*b.y - a.y*b.x;
    int side = cross > 0 ? -1 : 1;
    DmpPoint join[] = { p, dmp_offset_point(p, a, side), dmp_offset_point(p, b, side) };
    return dmp_stroke_polygon(r, m, join, 3);
}

static bool dmp_stroke_line(DmpRaster *r, const double m[9], DmpStroke *stroke,
                            double radius, DmpPoint a, DmpPoint b)
{
    if (dmp_same_point(a, b)) {
        return true;
    }
    double dx = b.x - a.x, dy = b.y - a.y;
    double scale = radius / hypot(dx, dy);
    DmpPoint n = { -dy*scale, dx*scale };
    DmpPoint strip[] = { dmp_offset_point(a, n, 1), dmp_offset_point(a, n, -1),
                         dmp_offset_point(b, n, -1), dmp_offset_point(b, n, 1) };
    if (!stroke->have_segment) {
        stroke->first_normal = n;
        stroke->have_segment = true;
    } else if (!dmp_stroke_join(r, m, a, stroke->normal, n)) {
        return false;
    }
    stroke->normal = n;
    return dmp_stroke_polygon(r, m, strip, 4);
}

static DmpDraw dmp_path_edges(DmpRaster *r, DmpStream path, const uint32_t *g,
                              bool allow_clear)
{
    static const uint32_t clear_heads[] = { 0x28000000, 0x29000000,
                                          0x28000000, 0x29000000 };
    double m[9];
    DmpPoint first = {0}, prev = {0}, rect[4];
    DmpStroke stroke = {0};
    bool stroking = !(g[0x60] & 0x100);
    double radius = dmp_float24(g[0x69]);
    unsigned packets = 0;
    bool have_point = false, open = false, clear = allow_clear;
    DmpPacket p;

    r->edge_count = 0;
    dmp_matrix(g + 0x40, m);
    /* 0x69 matches the path-space join offsets in the retail streams. */
    if (stroking && (radius <= 0 || radius > DMP_MAX_DIMENSION)) {
        return DMP_UNSUPPORTED;
    }
    if (m[2] != 0 || m[5] != 0 || m[8] != 1) {
        return DMP_UNSUPPORTED;
    }
    while (dmp_next_packet(&path, true, &p) == DMP_PACKET) {
        if (dmp_is_register(p.head)) {
            continue;
        }
        unsigned points;
        switch (p.head) {
        case 0x28000000: case 0x29000000: points = 1; break;
        case 0x30000000: points = 2; break;
        case 0x31000000: points = 3; break;
        case 0x290c0000: case 0x2a040000: case 0x2a0c0000: case 0x2a100000:
        case 0x2b050000: case 0x2c000000: points = 1; break;
        case 0x300c0000: points = 2; break;
        case 0x33000000: case 0x33100000: points = 4; break;
        default: return DMP_UNSUPPORTED;
        }
        unsigned op = p.head >> 24;
        if (!stroking && (points == 4 || ((p.head >> 16) & 0xff) ||
                          (op >= 0x2a && op <= 0x2c))) {
            return DMP_UNSUPPORTED;
        }
        DmpPoint next[4];
        for (unsigned i = 0; i < points; i++) {
            DmpPoint raw = { dmp_binary32(dmp_le32(p.data + i * 8)),
                             dmp_binary32(dmp_le32(p.data + i * 8 + 4)) };
            DmpPoint device = dmp_transform(m, raw);
            if (!isfinite(device.x) || !isfinite(device.y) ||
                fabs(device.x) > 0x1p24 || fabs(device.y) > 0x1p24) {
                return DMP_FAILED;
            }
            next[i] = stroking ? raw : device;
            if (clear) {
                clear = packets < 4 && p.head == clear_heads[packets];
                if (clear) {
                    rect[packets] = raw;
                }
            }
        }
        packets++;
        if (op == 0x28) {
            if (stroke.have_segment && dmp_same_point(first, prev) &&
                !dmp_stroke_join(r, m, prev, stroke.normal, stroke.first_normal)) {
                return DMP_UNSUPPORTED;
            }
            stroke.have_segment = false;
            open |= have_point && !dmp_same_point(first, prev);
            first = prev = next[0];
            have_point = true;
            continue;
        }
        if (!have_point) {
            return DMP_FAILED;
        }
        if (op == 0x2a || op == 0x2b) {
            /* Direction hints do not advance the centerline. */
            continue;
        }
        if (op == 0x2c) {
            if (stroke.have_segment) {
                DmpPoint normal = stroke.normal;
                int side = (next[0].x - prev.x)*normal.x +
                           (next[0].y - prev.y)*normal.y < 0 ? -1 : 1;
                DmpPoint join[] = { prev, dmp_offset_point(prev, normal, side), next[0] };
                if (!dmp_stroke_polygon(r, m, join, 3)) {
                    return DMP_UNSUPPORTED;
                }
            }
            continue;
        }
        DmpPoint vertices[DMP_CURVE_STEPS + 2];
        if (op == 0x33) {
            /* Retail encodes a join as an independent cubic outline. */
            vertices[0] = prev;
            vertices[1] = next[0];
            dmp_curve(next[0], next + 1, 3, vertices + 2);
            if (!dmp_stroke_polygon(r, m, vertices, DMP_CURVE_STEPS + 2)) {
                return DMP_UNSUPPORTED;
            }
            continue;
        }
        unsigned segments = 1;
        vertices[0] = next[0];
        if (points > 1) {
            segments = DMP_CURVE_STEPS;
            dmp_curve(prev, next, points, vertices);
        }
        for (unsigned i = 0; i < segments; i++) {
            DmpPoint end = vertices[i];
            if (stroking ? !dmp_stroke_line(r, m, &stroke, radius, prev, end) :
                           !dmp_add_edge(r, prev, end)) {
                return DMP_UNSUPPORTED;
            }
            prev = end;
        }
    }
    if (stroking) {
        if (stroke.have_segment && dmp_same_point(first, prev) &&
            !dmp_stroke_join(r, m, prev, stroke.normal, stroke.first_normal)) {
            return DMP_UNSUPPORTED;
        }
        return DMP_DRAWN;
    }
    if (open || (have_point && !dmp_same_point(first, prev))) {
        /* The clear emitter uses two opposed vertical edges, in path space. */
        if (!clear || packets != 4 || rect[0].x != rect[1].x ||
            rect[2].x != rect[3].x || rect[0].y != rect[3].y ||
            rect[1].y != rect[2].y || rect[0].x >= rect[2].x ||
            rect[0].y >= rect[1].y) {
            return DMP_UNSUPPORTED;
        }
    }
    return DMP_DRAWN;
}

static int dmp_clip_order(const void *a, const void *b)
{
    unsigned x = ((const DmpClip *)a)->x0, y = ((const DmpClip *)b)->x0;
    return (x > y) - (x < y);
}

static int dmp_clips(const MC892DMPBank *pixel, const DmpSurface *target,
                     DmpClip clips[DMP_MAX_CLIPS])
{
    const uint32_t *p = pixel->words;
    if (!(p[0x115] & 1)) {
        clips[0] = (DmpClip){ 0, 0, target->width, target->height };
        return 1;
    }
    unsigned count = p[0x100] & 0xff, used = 0;
    if (count > DMP_MAX_CLIPS) {
        return -1;
    }
    for (unsigned i = 0; i < count; i++) {
        unsigned reg = 0xc0 + 2 * i;
        if (!pixel->written[reg] || !pixel->written[reg + 1]) {
            return -1;
        }
        uint32_t x = p[reg], y = p[reg + 1];
        DmpClip c = { x & 0xffff, y & 0xffff, (x >> 16) + 1, (y >> 16) + 1 };
        c.x1 = c.x1 < target->width ? c.x1 : target->width;
        c.y1 = c.y1 < target->height ? c.y1 : target->height;
        if (c.x0 < c.x1 && c.y0 < c.y1) {
            clips[used++] = c;
        }
    }
    qsort(clips, used, sizeof(*clips), dmp_clip_order);
    return used;
}

static int dmp_hit_order(const void *a, const void *b)
{
    double x = ((const DmpHit *)a)->x, y = ((const DmpHit *)b)->x;
    return (x > y) - (x < y);
}

static unsigned dmp_hits(DmpRaster *r, double y)
{
    unsigned count = 0;
    for (unsigned i = 0; i < r->edge_count; i++) {
        const DmpEdge *e = &r->edges[i];
        bool ascending = e->a.y < e->b.y;
        double lo = ascending ? e->a.y : e->b.y;
        double hi = ascending ? e->b.y : e->a.y;
        if (lo <= y && y < hi) {
            double x = e->a.x + (y - e->a.y) * (e->b.x - e->a.x) /
                       (e->b.y - e->a.y);
            r->hits[count++] = (DmpHit){ x, ascending ? 1 : -1 };
        }
    }
    qsort(r->hits, count, sizeof(*r->hits), dmp_hit_order);
    return count;
}

/* ceil(x - 0.5) clamped before conversion, for pixel-center coverage. */
static unsigned dmp_pixel_bound(double x, unsigned limit)
{
    x -= 0.5;
    if (x <= 0) {
        return 0;
    }
    if (x >= limit) {
        return limit;
    }
    unsigned pixel = x;
    return pixel + (pixel < x);
}

static uint64_t dmp_row_address(const DmpSurface *s, unsigned x, unsigned y)
{
    return (uint64_t)s->address + (s->height - 1 - y) * (uint64_t)s->stride +
           x * 4u;
}

static unsigned dmp_sample_coord(double pos, unsigned limit)
{
    pos *= limit;
    return pos <= 0 ? 0 : pos >= limit ? limit - 1 : (unsigned)pos;
}

static const uint8_t *dmp_sample(const DmpTexture *t, double x, double y)
{
    const double *m = t->m;
    unsigned sx = dmp_sample_coord(m[0]*x + m[1]*y + m[2], t->width);
    unsigned sy = dmp_sample_coord(m[3]*x + m[4]*y + m[5], t->height);
    return t->data + (t->image.height - 1 - sy) * t->image.stride + sx * 4u;
}

static void dmp_unpack_bitmap(uint8_t *rgba, size_t size)
{
    /* Retail 0x001b0020 sources put alpha in byte 0 and premultiply RGB. */
    for (size_t i = 0; i < size; i += 4) {
        unsigned alpha = rgba[i];
        for (unsigned c = 0; c < 3; c++) {
            unsigned component = rgba[i + c + 1];
            rgba[i + c] = !alpha ? 0 : component >= alpha ? 255 :
                          (component * 255 + alpha / 2) / alpha;
        }
        rgba[i + 3] = alpha;
    }
}

static void dmp_unpack_color(uint32_t word, uint8_t rgba[4])
{
    for (unsigned i = 0; i < 4; i++) {
        rgba[i] = word >> (i * 8);
    }
}

static const uint8_t *dmp_paint_color(const DmpPaint *paint, double x, double y,
                                      uint8_t rgba[4])
{
    if (paint->texture.data) {
        return dmp_sample(&paint->texture, x, y);
    }
    if (paint->gradient) {
        const double *m = paint->gradient_matrix;
        unsigned i = dmp_sample_coord(m[3]*x + m[4]*y + m[5], MC892_DMP_GRADIENT_ENTRIES);
        dmp_unpack_color(paint->gradient[i], rgba);
        return rgba;
    }
    return paint->solid;
}

static void dmp_composite(uint8_t *dst, const uint8_t *src, bool blend,
                          unsigned covered, unsigned samples)
{
    unsigned full = samples * 255u;
    unsigned sa = src[3] * covered * 255u;
    unsigned da = dst[3] * (full - covered * (blend ? src[3] : 255u));
    unsigned alpha = sa + da;
    for (unsigned i = 0; i < 3; i++) {
        dst[i] = alpha ? (src[i] * sa + dst[i] * da + alpha / 2) / alpha : 0;
    }
    dst[3] = (alpha + full / 2) / full;
}

static bool dmp_draw_span(MC892OSD *s, DmpRaster *r, const DmpSurface *target,
                          const DmpPaint *paint, unsigned samples, unsigned y,
                          unsigned left, unsigned right)
{
    MC892DMPMemory *mem = &s->dmp_memory;
    uint64_t addr = dmp_row_address(target, left, y);
    size_t bytes = (right - left) * 4u;
    if ((paint->blend || samples > 1) && !mem->read(mem->opaque, addr, r->row, bytes)) {
        return false;
    }
    uint8_t *dst = r->row;
    for (unsigned x = left; x < right; x++, dst += 4) {
        uint8_t rgba[4];
        const uint8_t *color = dmp_paint_color(paint, x + 0.5, y + 0.5, rgba);
        if (paint->blend || r->coverage[x] < samples) {
            dmp_composite(dst, color, paint->blend, r->coverage[x], samples);
        } else {
            memcpy(dst, color, 4);
        }
    }
    if (!mem->write(mem->opaque, addr, r->row, bytes)) {
        return false;
    }
    s->dmp_stats.pixels_written += right - left;
    s->dmp_stats.last_target = target->address;
    return true;
}

static void dmp_cover_span(DmpRaster *r, unsigned scale, unsigned left, unsigned right)
{
    if (left >= right) {
        return;
    }
    unsigned first = left / scale, last = (right - 1) / scale;
    if (first == last) {
        r->coverage[first] += right - left;
        return;
    }
    r->coverage[first] += scale - left % scale;
    for (unsigned x = first + 1; x < last; x++) {
        r->coverage[x] += scale;
    }
    r->coverage[last] += (right - 1) % scale + 1;
}

static void dmp_cover_row(DmpRaster *r, unsigned scale, unsigned width, double y,
                          bool even_odd, const DmpClip *row, unsigned used)
{
    unsigned hits = dmp_hits(r, y), clip_index = 0;
    int winding = 0;
    for (unsigned i = 0; i + 1 < hits && clip_index < used; i++) {
        winding += r->hits[i].direction;
        if (!(even_odd ? winding % 2 : winding)) {
            continue;
        }
        unsigned x0 = dmp_pixel_bound(r->hits[i].x * scale, width * scale);
        unsigned x1 = dmp_pixel_bound(r->hits[i + 1].x * scale, width * scale);
        while (clip_index < used && row[clip_index].x0 < x1) {
            DmpClip c = row[clip_index];
            unsigned left = c.x0 > x0 ? c.x0 : x0;
            unsigned right = c.x1 < x1 ? c.x1 : x1;
            dmp_cover_span(r, scale, left, right);
            if (c.x1 > x1) {
                break;
            }
            clip_index++;
        }
    }
}

static bool dmp_draw_row(MC892OSD *s, DmpRaster *r, const DmpSurface *target,
                         const DmpPaint *paint, bool even_odd, unsigned scale, unsigned y,
                         const DmpClip *clips, unsigned count)
{
    DmpClip row[DMP_MAX_CLIPS];
    unsigned used = 0;
    for (unsigned i = 0; i < count; i++) {
        DmpClip c = clips[i];
        if (y < c.y0 || y >= c.y1) {
            continue;
        }
        c.x0 *= scale;
        c.x1 *= scale;
        if (!used || c.x0 > row[used - 1].x1) {
            row[used++] = c;
        } else if (c.x1 > row[used - 1].x1) {
            row[used - 1].x1 = c.x1;
        }
    }
    if (!used) {
        return true;
    }

    unsigned start = row[0].x0 / scale, end = row[used - 1].x1 / scale;
    memset(r->coverage + start, 0, end - start);
    for (unsigned sample = 0; sample < scale; sample++) {
        dmp_cover_row(r, scale, target->width, y + (sample + 0.5) / scale,
                      even_odd, row, used);
    }
    for (unsigned x = start; x < end;) {
        if (!r->coverage[x]) {
            x++;
            continue;
        }
        unsigned left = x++;
        while (x < end && r->coverage[x]) {
            x++;
        }
        if (!dmp_draw_span(s, r, target, paint, scale * scale, y, left, x)) {
            return false;
        }
    }
    return true;
}

static DmpDraw dmp_draw(MC892OSD *s, DmpRaster *r, const MC892DMPBank *geometry,
                        const MC892DMPBank *pixel, DmpStream path)
{
    const uint32_t *g = geometry->words, *p = pixel->words;
    bool blend = p[0x1a5] & 1;
    unsigned mode = p[0x184] & 15;
    unsigned shift = p[0xa5] & 0xff, band_height = p[0xa3] >> 16;
    DmpSurface target = { p[0x1a4], p[0x1a3] & 0xffff, p[0x1a3] >> 16, 0 };
    DmpPaint paint = {0};
    DmpTexture *tex = &paint.texture;
    DmpClip clips[DMP_MAX_CLIPS];
    size_t tex_bytes = 0;

    if (((p[0x1a0] | p[0x184]) & 0x100) ||
        (p[0x1aa] & 1) || (blend && ((p[0x1a0] >> 16) & 15) != 1) ||
        !pixel->written[0x1a2] || (p[0x1a2] & 0xff) || shift > 2 || !band_height) {
        return DMP_UNSUPPORTED;
    }
    switch (mode) {
    case 0:
        dmp_matrix(p + 0x103, paint.gradient_matrix);
        if (p[0x140] != 0x00050400 || p[0x16d] != 0x113f0000 ||
            pixel->gradient_next != MC892_DMP_GRADIENT_ENTRIES ||
            paint.gradient_matrix[6] || paint.gradient_matrix[7] ||
            paint.gradient_matrix[8] != 1) {
            return DMP_UNSUPPORTED;
        }
        paint.gradient = pixel->gradient;
        break;
    case 2:
        break;
    case 8:
        if (!pixel->written[0x185]) {
            return DMP_UNSUPPORTED;
        }
        dmp_unpack_color(p[0x185], paint.solid);
        break;
    default:
        return DMP_UNSUPPORTED;
    }
    paint.blend = blend && (mode != 8 || paint.solid[3] != 255);
    if (!target.width || !target.height || target.width > DMP_MAX_DIMENSION ||
        target.height > DMP_MAX_DIMENSION || (target.address & 3)) {
        return DMP_FAILED;
    }
    /* Selector 0 uses the emulator's tightly packed RGBA8888 surface. */
    target.stride = target.width * 4;
    int count = dmp_clips(pixel, &target, clips);
    if (count < 0) {
        return DMP_UNSUPPORTED;
    }
    DmpDraw result = dmp_path_edges(r, path, g, mode == 8 && !blend);
    if (result != DMP_DRAWN || !count || !r->edge_count) {
        return result;
    }
    unsigned scale = 1u << shift, y0 = target.height, y1 = 0;
    for (unsigned i = 0; i < r->edge_count; i++) {
        const DmpEdge *e = &r->edges[i];
        unsigned a = dmp_pixel_bound(e->a.y * scale, target.height * scale);
        unsigned b = dmp_pixel_bound(e->b.y * scale, target.height * scale);
        unsigned lo = a < b ? a : b, hi = a > b ? a : b;
        lo /= scale;
        hi = (hi + scale - 1) / scale;
        y0 = y0 < lo ? y0 : lo;
        y1 = y1 > hi ? y1 : hi;
    }
    uint64_t band_end = (uint64_t)p[0xa4] + (band_height >> shift);
    y0 = y0 > p[0xa4] ? y0 : p[0xa4];
    y1 = y1 < band_end ? y1 : band_end;
    if (y0 >= y1) {
        return DMP_DRAWN;
    }

    if (mode == 2) {
        /* The captured 0x001b0020 bitmap uses affine nearest-neighbor sampling. */
        dmp_matrix(p + 0x10c, tex->m);
        if (p[0x156] != 0x001b0020 || tex->m[6] || tex->m[7] || tex->m[8] != 1) {
            return DMP_UNSUPPORTED;
        }
        tex->image = (DmpSurface){ p[0x155], p[0x152] >> 16, p[0x152] & 0xffff,
                                   (p[0x152] >> 16) * 4 };
        tex->width = p[0x158] >> 16;
        tex->height = p[0x158] & 0xffff;
        uint64_t size = (uint64_t)tex->image.height * tex->image.stride;
        if (!tex->width || !tex->height || tex->width > tex->image.width ||
            tex->height > tex->image.height || size > DMP_MAX_TEXTURE_BYTES ||
            (tex->image.address & 3) || !dmp_ram_range(s, tex->image.address, size, false)) {
            return DMP_FAILED;
        }
        tex_bytes = size;
    }
    if (!dmp_ram_range(s, target.address, (uint64_t)target.stride * target.height, true)) {
        return DMP_FAILED;
    }
    /* Bound aggregate scan, sort and pixel work in a synchronous doorbell. */
    uint64_t cost = (uint64_t)(y1 - y0) * scale * (target.width + 4 * r->edge_count + count)
                    + tex_bytes / 4;
    if (cost > r->budget) {
        return DMP_UNSUPPORTED;
    }
    r->budget -= cost;
    if (tex_bytes) {
        /* Sample a snapshot so source and destination may overlap. */
        tex->data = malloc(tex_bytes);
        MC892DMPMemory *mem = &s->dmp_memory;
        if (!tex->data || !mem->read(mem->opaque, tex->image.address, tex->data, tex_bytes)) {
            free(tex->data);
            return DMP_FAILED;
        }
        dmp_unpack_bitmap(tex->data, tex_bytes);
    }

    bool even_odd = (g[0x60] & 0x100) && !(p[0xa5] & 0x100);
    for (unsigned y = y0; y < y1; y++) {
        if (!dmp_draw_row(s, r, &target, &paint, even_odd, scale, y, clips, count)) {
            result = DMP_FAILED;
            break;
        }
    }
    free(tex->data);
    return result;
}

/* Dry-run both lists before any job can write to RAM or change the banks. */
static bool dmp_run_pair(MC892OSD *s, DmpStream geometry, DmpStream pixel,
                         DmpRaster *raster)
{
    MC892DMPBank g = s->dmp_banks[0], p = s->dmp_banks[1];
    uint64_t packets = 0;
    unsigned jobs = 0;
    for (;;) {
        DmpStream path;
        bool have_prev = p.written[0xa6];
        uint32_t prev = p.words[0xa6];
        DmpDecode gs = dmp_next_launch(&geometry, &g, true, &path, &packets);
        DmpDecode ps = dmp_next_launch(&pixel, &p, false, NULL, &packets);
        if (gs == DMP_END && ps == DMP_END) {
            break;
        }
        if (gs != DMP_PACKET || ps != DMP_PACKET || jobs == DMP_MAX_JOBS) {
            return false;
        }
        /* A first job can reset the sequence. Other jobs depend on 00A6
         * from the preceding pixel launch, including across paired submits. */
        uint32_t dependency = g.words[0x85];
        if (jobs ? (g.written[0x85] != have_prev || dependency != prev) :
                   (g.written[0x85] && have_prev && dependency != prev &&
                    dependency != 0xffff)) {
            return false;
        }
        jobs++;
        if (raster) {
            switch (dmp_draw(s, raster, &g, &p, path)) {
            case DMP_DRAWN: s->dmp_stats.rendered_jobs++; break;
            case DMP_UNSUPPORTED: s->dmp_stats.skipped_primitives++; break;
            case DMP_FAILED: s->dmp_stats.failed_jobs++; break;
            }
        }
    }
    if (raster) {
        s->dmp_banks[0] = g;
        s->dmp_banks[1] = p;
        s->dmp_stats.decoded_packets += packets;
        s->dmp_stats.completed_jobs += jobs;
    }
    return true;
}

static void dmp_submit(MC892OSD *s, unsigned lane)
{
    static const unsigned addr_regs[] = { 0x10d4, 0x10e4 };
    static const unsigned len_regs[] = { 0x10dc, 0x10ec };
    MC892DMPMemory *mem = &s->dmp_memory;
    if (!mem->range || !mem->read || !mem->write) {
        return;
    }
    s->dmp_lists[lane] = (MC892DMPList){ s->regs[addr_regs[lane] / 4],
                                        s->regs[len_regs[lane] / 4] };
    s->dmp_ready |= 1u << lane;
    if (s->dmp_ready != 3) {
        return;
    }
    s->dmp_ready = 0;

    size_t sizes[2];
    DmpStream lists[2];
    bool ok = false;
    DmpRaster *raster = NULL;
    uint8_t *raw = NULL;
    for (unsigned i = 0; i < 2; i++) {
        const MC892DMPList *list = &s->dmp_lists[i];
        if (list->pairs > DMP_MAX_WORDS / 2 || (list->address & 7) ||
            !dmp_ram_range(s, list->address, (uint64_t)list->pairs * 8, false)) {
            goto out;
        }
        sizes[i] = list->pairs * 8;
    }
    raw = malloc(sizes[0] + sizes[1]);
    if (!raw) {
        goto out;
    }
    for (unsigned i = 0; i < 2; i++) {
        uint8_t *data = raw + (i ? sizes[0] : 0);
        if (!mem->read(mem->opaque, s->dmp_lists[i].address, data, sizes[i])) {
            goto out;
        }
        lists[i] = (DmpStream){ data, 0, sizes[i] };
    }
    if (!dmp_run_pair(s, lists[0], lists[1], NULL)) {
        goto out;
    }
    raster = malloc(sizeof(*raster));
    if (raster) {
        raster->budget = DMP_RASTER_BUDGET;
        ok = dmp_run_pair(s, lists[0], lists[1], raster);
    }
out:
    free(raster);
    free(raw);
    if (!ok) {
        s->dmp_stats.rejected_batches++;
    }
}

/* ISR 0x369336 clears two engines on the same line. */
static const unsigned sources[] = { 3, 4, 8 };
static const uint32_t causes[] = { 0x80000000, 0x04000000, 0x40000000 };

static void dispatch(MC892OSD *s)
{
    unsigned old = s->active_irq;
    if (old && (s->pending & sources[old - 256])) {
        return;
    }
    s->active_irq = 0;
    s->regs[0x34 / 4] = 0;
    if (old && s->irq) {
        s->irq(s->opaque, old, false);
    }
    /* 0x3693cc compares a whole word. Defer other causes until ISR ack. */
    for (unsigned i = 0; i < 3; i++) {
        if (s->pending & sources[i]) {
            s->regs[0x34 / 4] = causes[i];
            s->active_irq = 256 + i;
            if (s->irq) {
                s->irq(s->opaque, s->active_irq, true);
            }
            break;
        }
    }
}

void mc892_osd_core_init(MC892OSD *s, MC892DisplayIRQ irq, void *opaque)
{
    *s = (MC892OSD){ .irq = irq, .opaque = opaque };
}

void mc892_osd_set_dmp_memory(MC892OSD *s, MC892DMPMemory memory)
{
    s->dmp_memory = memory;
    s->dmp_ready = 0;
}

static void vd_ack(MC892OSD *s)
{
    for (unsigned i = 0; i < 2; i++) {
        if ((s->vd_pending & (1u << i)) && s->irq) {
            s->irq(s->opaque, 230 + 2 * i, false);
        }
    }
    s->vd_pending = 0;
}

void mc892_osd_reset(MC892OSD *s)
{
    MC892DMPMemory memory = s->dmp_memory;
    vd_ack(s);
    if (s->active_irq && s->irq) {
        s->irq(s->opaque, s->active_irq, false);
    }
    mc892_osd_core_init(s, s->irq, s->opaque);
    mc892_osd_set_dmp_memory(s, memory);
}

static uint32_t *osd_word(MC892OSD *s, uint64_t addr, unsigned size)
{
    if ((size != 1 && size != 2 && size != 4) || (addr & (size - 1))) {
        return NULL;
    }
    addr &= ~UINT64_C(3);
    if (addr == MC892_LCD_MODE) {
        return &s->lcd_mode;
    }
    if (addr == MC892_LCD_STATUS) {
        return &s->lcd_status;
    }
    if (addr == MC892_LCD_SYS_STATUS) {
        return &s->lcd_sys_status;
    }
    if (addr >= MC892_LCD_AUX_BASE && addr < MC892_LCD_AUX_BASE + MC892_LCD_AUX_SIZE) {
        return &s->lcd_aux[(addr - MC892_LCD_AUX_BASE) / 4];
    }
    if (addr >= MC892_DMP_BASE && addr < MC892_DMP_BASE + MC892_DMP_SIZE) {
        return &s->regs[(addr - MC892_DMP_BASE) / 4];
    }
    return NULL;
}

bool mc892_osd_read(MC892OSD *s, uint64_t addr, unsigned size, uint32_t *value)
{
    const uint32_t *word = osd_word(s, addr, size);
    if (!word || !value) {
        return false;
    }
    *value = (*word >> ((addr & 3) * 8)) & (UINT32_MAX >> ((4 - size) * 8));
    if ((addr & ~UINT64_C(3)) == MC892_DMP_BASE + 0x1200 && s->drain) {
        s->regs[0x58 / 4] &= ~DONE_BIT;
        s->drain = false;
    }
    return true;
}

bool mc892_osd_write(MC892OSD *s, uint64_t addr, unsigned size, uint32_t value)
{
    uint32_t *word = osd_word(s, addr, size);
    if (!word) {
        return false;
    }
    unsigned shift = (addr & 3) * 8;
    uint32_t mask = (UINT32_MAX >> ((4 - size) * 8)) << shift;
    uint64_t base = addr & ~UINT64_C(3);
    if (base >= MC892_DMP_BASE) {
        s->dmp_write_count++;
    }
    if (base == MC892_LCD_STATUS) {
        mask &= ~LCD_FIELD;
        if (s->external_sync) {
            mask &= ~LCD_ACTIVE;
        }
    } else if (base == MC892_LCD_SYS_STATUS && s->external_sync) {
        mask &= ~LCD_SYS_ACTIVE;
    } else if (base == MC892_DMP_BASE + 0x58) {
        mask &= ~DONE_BIT;
    } else if (base == MC892_DMP_BASE + 0x34) {
        return true;
    }
    *word = (*word & ~mask) | ((value << shift) & mask);
    if (base < MC892_DMP_BASE) {
        /* Our level source stays visible to a level-configured GIC until ISR. */
        if (base == MC892_LCD_STATUS && (mask & *word & LCD_VD_ACK)) {
            vd_ack(s);
        }
        return true;
    }
    unsigned submit = 0, ack = 0;
    switch (base - MC892_DMP_BASE) {
    case 0x10d0: submit = (*word == 0x10001) ? 1 : 0; break;
    case 0x10e0: submit = (*word == 1) ? 2 : 0; break;
    case 0x20f0: submit = (*word == 1) ? 8 : 0; break;
    case 0x001c:
        submit = *word ? 4 : 0;
        ack = 4;
        break;
    case 0x1020: ack = 1; break;
    case 0x1800: ack = 2; break;
    case 0x0c18: ack = 8; break;
    case 0x1214: s->drain = (*word == 0x01000000); break;
    }
    if (submit) {
        if (submit == 1 || submit == 2) {
            dmp_submit(s, submit == 2);
        }
        s->dmp_submissions[__builtin_ctz(submit)]++;
        s->pending |= submit;
        s->regs[0x58 / 4] |= DONE_BIT;
        s->drain = false;
    } else if (!*word) {
        s->pending &= ~ack;
    }
    dispatch(s);
    return true;
}

static void vd_field(MC892OSD *s, bool status27)
{
    s->lcd_status = (s->lcd_status & ~LCD_FIELD) | (status27 ? LCD_FIELD : 0);
}

static void vd_pulse(MC892OSD *s, unsigned intid)
{
    if (s->irq) {
        s->irq(s->opaque, intid, true);
        s->irq(s->opaque, intid, false);
    }
}

#ifndef MC892_STANDALONE
static void lcd_sync(MC892OSD *s, bool sys_active, bool lcd_active)
{
    /* 0x2151f6 registers INTID 196. The sync and VD handlers sample
     * 0x7c00011c bit 0 and 0x7c050ef0 bit 28 at 0x2a1ebc/0x486f24. */
    s->external_sync = true;
    s->lcd_sys_status = (s->lcd_sys_status & ~LCD_SYS_ACTIVE) |
                        (sys_active ? LCD_SYS_ACTIVE : 0);
    s->lcd_status = (s->lcd_status & ~LCD_ACTIVE) |
                    (lcd_active ? LCD_ACTIVE : 0);
    vd_pulse(s, 196);
}
#endif

bool mc892_osd_vd(MC892OSD *s, unsigned intid, bool status27)
{
    if (intid == 233) {
        vd_field(s, status27);
        vd_pulse(s, intid);
        return true;
    }
    if (intid != 230 && intid != 232) {
        return false;
    }
    vd_field(s, status27);
    unsigned bit = 1u << ((intid - 230) / 2);
    if (!(s->vd_pending & bit)) {
        s->vd_pending |= bit;
        if (s->irq) {
            s->irq(s->opaque, intid, true);
        }
    }
    return true;
}

void mc892_osd_vd_pair(MC892OSD *s, bool status27)
{
    vd_field(s, status27);
    /* Retail configures both SPIs as edge-triggered. The 232 handler can
     * consume 233 through ISPENDR7/ICPENDR7 bit 9 (0x29DF7A). */
    vd_pulse(s, 233);
    if (!(s->vd_pending & 2)) {
        vd_pulse(s, 232);
    }
}

size_t mc892_frame_size(const MC892Frame *f)
{
    if (!f || !f->width || !f->height ||
        (f->format != MC892_RGBA && f->format != MC892_RGB565_LE &&
         f->format != MC892_YUYV422) ||
        (f->format == MC892_YUYV422 && (f->width & 1))) {
        return 0;
    }
    uint64_t row = (uint64_t)f->width * (f->format == MC892_RGBA ? 4 : 2);
    uint64_t pitch = f->stride ? f->stride : row;
    /* Bound host allocation, and validate the last guest byte before copying. */
    if (row > 128u * 1024 * 1024 / f->height || pitch < row ||
        UINT64_MAX - f->address < (f->height - 1) * pitch + row - 1) {
        return 0;
    }
    return row * f->height;
}

bool mc892_frame_capture(const MC892Frame *f, MC892FrameRead read_guest,
                         void *opaque, uint8_t *dst, size_t capacity)
{
    size_t bytes = mc892_frame_size(f);
    if (!bytes || !dst || !read_guest || capacity < bytes) {
        return false;
    }
    size_t row = bytes / f->height;
    uint64_t pitch = f->stride ? f->stride : row;
    for (uint32_t y = 0; y < f->height; y++) {
        if (!read_guest(opaque, f->address + y * pitch, dst + y * row, row)) {
            return false;
        }
    }
    return true;
}

#ifndef MC892_STANDALONE
typedef struct {
    MemoryRegion mr;
    uint32_t base;
    MC892DisplayDevice *display;
} DisplayPort;

static const struct {
    uint32_t base, size;
    const char *name;
} display_ports[] = {
    { MC892_DMP_BASE, MC892_DMP_SIZE, "mc892.dmp" },
    { MC892_LCD_STATUS, 4, "mc892.lcd-status" },
    { MC892_LCD_SYS_STATUS, 4, "mc892.lcd-sync-status" },
    { MC892_LCD_MODE, 4, "mc892.lcd-mode" },
    /* 0x2bbcba reads +0x04. 0x2bbcc4 commits shadow words through +0xb0. */
    { MC892_LCD_AUX_BASE, MC892_LCD_AUX_SIZE, "mc892.lcd-aux" },
};

typedef struct {
    uint32_t words[5];
    uint64_t write_count, last_write;
} DisplayLayer;

/* R5-F: layer 7 is used by output 1 and its optional context 2. */
static const struct {
    uint32_t base;
    unsigned type;
} layer_desc[] = {
    { 0x7c050c00, 6 }, { 0x7c052c00, 6 }, { 0x7c058c00, 6 }, { 0x7c054c00, 6 },
    { 0x7c052c00, 7 }, { 0x7c058c00, 7 },
};
static const unsigned layer6_offsets[] = { 0x120, 0x124, 0x130, 0x134, 0x138 };
static const unsigned layer7_offsets[] = { 0x1a0, 0x1a4, 0x1a8, 0x1ac };

struct MC892DisplayDevice {
    Object parent;
    MC892OSD core;
    DisplayPort ports[ARRAY_SIZE(display_ports)];
    DeviceState *gic;
    DisplayLayer layers[ARRAY_SIZE(layer_desc)];
    uint64_t display_write_count, panel_field_number;
    QEMUTimer *panel_timer;
    bool manual_panel;
};

/* Simulated panel cadence from the retail paired-VD and sync replay. */
#define PANEL_FIELD_MS 48

static void display_schedule_field(MC892DisplayDevice *d)
{
    timer_mod(d->panel_timer, qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) + PANEL_FIELD_MS);
}

static void display_panel_field(void *opaque)
{
    MC892DisplayDevice *d = opaque;
    bool field = !(d->core.lcd_status & LCD_FIELD);

    d->panel_field_number++;
    mc892_osd_vd_pair(&d->core, field);
    lcd_sync(&d->core, true, field);
    display_schedule_field(d);
}

static void display_use_manual_panel(MC892DisplayDevice *d)
{
    d->manual_panel = true;
    timer_del(d->panel_timer);
}

static const unsigned *display_offsets(unsigned index, unsigned *count)
{
    if (layer_desc[index].type == 7) {
        *count = ARRAY_SIZE(layer7_offsets);
        return layer7_offsets;
    }
    *count = ARRAY_SIZE(layer6_offsets);
    return layer6_offsets;
}

void mc892_osd_display_write(MC892DisplayDevice *d, const uint8_t *bank,
                             uint32_t offset, unsigned size)
{
    for (unsigned i = 0; i < ARRAY_SIZE(layer_desc); i++) {
        uint32_t base = layer_desc[i].base - MC892_PIPELINE_BASE;
        unsigned count;
        const unsigned *offsets = display_offsets(i, &count);
        DisplayLayer *layer = &d->layers[i];
        bool touched = false;

        for (unsigned j = 0; j < count; j++) {
            uint32_t word = base + offsets[j];
            if (offset < word + 4 && offset + size > word) {
                /* The bank has already applied the guest write's byte lanes. */
                layer->words[j] = ldl_le_p(bank + word);
                touched = true;
            }
        }
        if (touched) {
            layer->write_count++;
            layer->last_write = ++d->display_write_count;
        }
    }
}

typedef struct {
    uint32_t width, height;
    uint64_t stride;
} DisplayLayout;

static DisplayLayout display_layout(const MC892DisplayDevice *d, unsigned i)
{
    const uint32_t *w = d->layers[i].words;
    if (layer_desc[i].type == 7) {
        return (DisplayLayout){ w[3] >> 16, w[3] & 0xffff, 64ULL * w[2] };
    }
    return (DisplayLayout){ w[3] & 0xffff, w[4] & 0xffff, 64ULL * (w[2] & 0xffff) };
}

static int display_active_layer(const MC892DisplayDevice *d)
{
    uint64_t last = 0;
    int active = -1;
    for (unsigned i = 0; i < ARRAY_SIZE(layer_desc); i++) {
        const DisplayLayer *layer = &d->layers[i];
        DisplayLayout layout = display_layout(d, i);
        if (layer->last_write > last && (layer->words[0] || layer->words[1]) &&
            layout.width && layout.height && layout.stride) {
            last = layer->last_write;
            active = i;
        }
    }
    return active;
}

static QDict *display_layer_state(const MC892DisplayDevice *d, unsigned i)
{
    const DisplayLayer *layer = &d->layers[i];
    DisplayLayout layout = display_layout(d, i);
    QDict *state = qdict_new();
    QDict *registers = qdict_new();
    unsigned count;
    const unsigned *offsets = display_offsets(i, &count);

    for (unsigned j = 0; j < count; j++) {
        char key[8];
        snprintf(key, sizeof(key), "0x%03x", offsets[j]);
        qdict_put_int(registers, key, layer->words[j]);
    }
    qdict_put_int(state, "base", layer_desc[i].base);
    qdict_put_int(state, "layer", layer_desc[i].type);
    qdict_put_int(state, "pa0", layer->words[0]);
    qdict_put_int(state, "pa1", layer->words[1]);
    qdict_put_int(state, "stride", layout.stride);
    qdict_put_int(state, "width", layout.width);
    qdict_put_int(state, "height", layout.height);
    qdict_put_int(state, "write_count", layer->write_count);
    qdict_put(state, "registers", registers);
    return state;
}

static QDict *dmp_stats_state(const MC892DMPStats *stats)
{
    QDict *state = qdict_new();
    qdict_put_int(state, "decoded_packets", stats->decoded_packets);
    qdict_put_int(state, "completed_jobs", stats->completed_jobs);
    qdict_put_int(state, "rendered_jobs", stats->rendered_jobs);
    qdict_put_int(state, "pixels_written", stats->pixels_written);
    qdict_put_int(state, "skipped_primitives", stats->skipped_primitives);
    qdict_put_int(state, "failed_jobs", stats->failed_jobs);
    qdict_put_int(state, "rejected_batches", stats->rejected_batches);
    qdict_put_int(state, "last_target", stats->last_target);
    return state;
}

static void display_dmp_get(Object *obj, Visitor *v, const char *name,
                            void *opaque, Error **errp)
{
    MC892DisplayDevice *d = (MC892DisplayDevice *)obj;
    QObject *value = QOBJECT(dmp_stats_state(&d->core.dmp_stats));
    (void)opaque;
    visit_type_any(v, name, &value, errp);
    qobject_unref(value);
}

static void display_state_get(Object *obj, Visitor *v, const char *name,
                              void *opaque, Error **errp)
{
    static const unsigned doorbells[] = { 0x10d0, 0x10e0, 0x001c, 0x20f0 };
    static const unsigned stream_params[] = { 0x10d4, 0x10dc, 0x10e4, 0x10ec };
    MC892DisplayDevice *d = (MC892DisplayDevice *)obj;
    QDict *state = qdict_new(), *counts = qdict_new(), *registers = qdict_new();
    QList *layers = qlist_new();
    int active = display_active_layer(d);
    (void)opaque;

    for (unsigned i = 0; i < ARRAY_SIZE(layer_desc); i++) {
        qlist_append(layers, display_layer_state(d, i));
    }
    if (active < 0) {
        qdict_put_null(state, "active");
    } else {
        qdict_put(state, "active", display_layer_state(d, active));
    }
    for (unsigned i = 0; i < ARRAY_SIZE(doorbells); i++) {
        char key[8];
        snprintf(key, sizeof(key), "0x%04x", doorbells[i]);
        qdict_put_int(counts, key, d->core.dmp_submissions[i]);
        qdict_put_int(registers, key, d->core.regs[doorbells[i] / 4]);
    }
    for (unsigned i = 0; i < ARRAY_SIZE(stream_params); i++) {
        char key[8];
        snprintf(key, sizeof(key), "0x%04x", stream_params[i]);
        qdict_put_int(registers, key, d->core.regs[stream_params[i] / 4]);
    }
    qdict_put(state, "layers", layers);
    qdict_put_int(state, "virtual_time_ns", qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL));
    qdict_put_int(state, "panel_field_number", d->panel_field_number);
    qdict_put_int(state, "frame_number", d->panel_field_number / 2);
    qdict_put_int(state, "display_write_count", d->display_write_count);
    qdict_put_int(state, "dmp_write_count", d->core.dmp_write_count);
    qdict_put(state, "dmp_submissions", counts);
    qdict_put(state, "dmp_registers", registers);
    qdict_put(state, "dmp_raster", dmp_stats_state(&d->core.dmp_stats));
    qdict_put_int(state, "lcd_status", d->core.lcd_status);
    qdict_put_int(state, "lcd_mode", d->core.lcd_mode);
    qdict_put_int(state, "vd_pending", d->core.vd_pending);
    QObject *value = QOBJECT(state);
    visit_type_any(v, name, &value, errp);
    qobject_unref(value);
}

static uint64_t display_read(void *opaque, hwaddr off, unsigned size)
{
    DisplayPort *p = opaque;
    uint32_t value = 0;
    mc892_osd_read(&p->display->core, p->base + off, size, &value);
    return value;
}

static void display_write(void *opaque, hwaddr off, uint64_t value, unsigned size)
{
    DisplayPort *p = opaque;
    MC892DisplayDevice *d = p->display;

    if (mc892_osd_write(&d->core, p->base + off, size, value) &&
        p->base == MC892_LCD_STATUS && !d->manual_panel &&
        !timer_pending(d->panel_timer) &&
        (d->core.lcd_status & ~(LCD_FIELD | LCD_ACTIVE | LCD_VD_ACK))) {
        /* Retail writes the initial LCD configuration here at 0x485242. */
        display_schedule_field(d);
    }
}

static const MemoryRegionOps display_ops = {
    .read = display_read, .write = display_write, .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
    .impl = { .min_access_size = 1, .max_access_size = 4 },
};

static void display_irq(void *opaque, unsigned intid, bool level)
{
    MC892DisplayDevice *d = opaque;
    qemu_set_irq(qdev_get_gpio_in(d->gic, intid - 32), level);
}

static void display_reset(void *opaque)
{
    MC892DisplayDevice *d = opaque;
    timer_del(d->panel_timer);
    d->manual_panel = false;
    mc892_osd_reset(&d->core);
    memset(d->layers, 0, sizeof(d->layers));
    d->display_write_count = 0;
    d->panel_field_number = 0;
}

static bool display_guest_read(void *opaque, uint64_t address, void *dst, size_t n)
{
    return address_space_read(opaque, address, (MemTxAttrs){ .memory = 1 },
                              dst, n) == MEMTX_OK;
}

static bool display_guest_write(void *opaque, uint64_t address, const void *src,
                                size_t n)
{
    return address_space_write(opaque, address, (MemTxAttrs){ .memory = 1 },
                               src, n) == MEMTX_OK;
}

static bool display_ram_range(void *opaque, uint64_t address, uint64_t bytes,
                              bool write)
{
    MemTxAttrs attrs = { .memory = 1 };
    /* Translate through the board's flat view, including the boot ROM overlay. */
    RCU_READ_LOCK_GUARD();
    while (bytes) {
        hwaddr xlat, len = bytes;
        MemoryRegion *mr = address_space_translate(opaque, address, &xlat, &len,
                                                   write, attrs);
        if (!len || len > bytes || !memory_region_is_ram(mr) ||
            memory_region_is_rom(mr) || !memory_access_is_direct(mr, write)) {
            return false;
        }
        address += len;
        bytes -= len;
    }
    return true;
}

static bool display_discover_frame(const MC892DisplayDevice *d, MC892Frame *f,
                                   int slot, Error **errp)
{
    int i = display_active_layer(d);
    if (i < 0) {
        error_setg(errp, "no complete R5-F display source observed");
        return false;
    }
    DisplayLayout layout = display_layout(d, i);
    if (layout.stride > UINT32_MAX) {
        error_setg(errp, "R5-F source stride is out of range");
        return false;
    }
    f->width = layout.width;
    f->height = layout.height;
    f->stride = layout.stride;
    size_t n = mc892_frame_size(f);
    if (!n) {
        error_setg(errp, "invalid R5-F source layout for selected format");
        return false;
    }
    uint64_t span = (uint64_t)(f->height - 1) * f->stride + n / f->height;
    for (int j = 0; j < 2; j++) {
        uint32_t pa = d->layers[i].words[j];
        if ((slot >= 0 && slot != j) || !pa) {
            continue;
        }
        if (display_ram_range(&address_space_memory, pa, span, false)) {
            f->address = pa;
            return true;
        }
        uint32_t alias = pa ^ UINT32_C(0x80000000);
        if (pa < UINT32_C(0xf0000000) &&
            display_ram_range(&address_space_memory, alias, span, false)) {
            f->address = alias;
            return true;
        }
    }
    error_setg(errp, "R5-F source is outside guest RAM");
    return false;
}

static void display_vd_set(Object *obj, Visitor *v, const char *name,
                           void *opaque, Error **errp)
{
    MC892DisplayDevice *d = (MC892DisplayDevice *)obj;
    uint32_t intid;
    bool field, has_pair, pair = false;
    (void)opaque;
    if (visit_start_struct(v, name, NULL, 0, errp)) {
        bool ok = visit_type_uint32(v, "intid", &intid, errp) &&
                  visit_type_bool(v, "status27", &field, errp) &&
                  (!visit_optional(v, "pair", &has_pair) ||
                   visit_type_bool(v, "pair", &pair, errp)) &&
                  visit_check_struct(v, errp);
        visit_end_struct(v, NULL);
        if (!ok) {
            return;
        }
        if (pair) {
            if (intid != 232) {
                error_setg(errp, "LCD VD pair requires intid 232");
                return;
            }
            mc892_osd_vd_pair(&d->core, field);
        } else if (!mc892_osd_vd(&d->core, intid, field)) {
            error_setg(errp, "LCD VD intid must be 230, 232 or 233");
            return;
        }
        display_use_manual_panel(d);
    }
}

static void display_sync_set(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    MC892DisplayDevice *d = (MC892DisplayDevice *)obj;
    bool sys_active, lcd_active;
    (void)opaque;
    if (!visit_start_struct(v, name, NULL, 0, errp)) {
        return;
    }
    bool ok = visit_type_bool(v, "sys_active", &sys_active, errp) &&
              visit_type_bool(v, "lcd_active", &lcd_active, errp) &&
              visit_check_struct(v, errp);
    visit_end_struct(v, NULL);
    if (ok) {
        display_use_manual_panel(d);
        lcd_sync(&d->core, sys_active, lcd_active);
    }
}

static void display_capture(Object *obj, Visitor *v, const char *name,
                            void *opaque, Error **errp)
{
    MC892Frame f = {0};
    g_autofree char *path = NULL, *format = NULL;
    g_autoptr(GError) file_error = NULL;
    bool automatic = !strcmp(name, "auto_capture"), has_slot = false;
    uint32_t slot = 0;
    (void)opaque;
    if (!visit_start_struct(v, name, NULL, 0, errp)) {
        return;
    }
    bool ok;
    if (automatic) {
        ok = !visit_optional(v, "slot", &has_slot) ||
             visit_type_uint32(v, "slot", &slot, errp);
    } else {
        ok = visit_type_uint64(v, "address", &f.address, errp) &&
             visit_type_uint32(v, "width", &f.width, errp) &&
             visit_type_uint32(v, "height", &f.height, errp) &&
             visit_type_uint32(v, "stride", &f.stride, errp);
    }
    ok = ok && visit_type_str(v, "format", &format, errp) &&
         visit_type_str(v, "path", &path, errp) && visit_check_struct(v, errp);
    visit_end_struct(v, NULL);
    if (!ok) {
        return;
    }
    if (!strcmp(format, "rgba")) {
        f.format = MC892_RGBA;
    } else if (!strcmp(format, "rgb565")) {
        f.format = MC892_RGB565_LE;
    } else if (!strcmp(format, "yuyv")) {
        f.format = MC892_YUYV422;
    } else {
        error_setg(errp, "format must be rgba, rgb565 or yuyv");
        return;
    }
    if (has_slot && slot > 1) {
        error_setg(errp, "R5-F source slot must be 0 or 1");
        return;
    }
    if (automatic && !display_discover_frame((MC892DisplayDevice *)obj, &f,
                                             has_slot ? (int)slot : -1, errp)) {
        return;
    }
    size_t n = mc892_frame_size(&f);
    g_autofree uint8_t *pixels = g_try_malloc(n);
    if (!mc892_frame_capture(&f, display_guest_read, &address_space_memory, pixels, n)) {
        error_setg(errp, "invalid frame layout, allocation or guest RAM range");
    } else if (!g_file_set_contents(path, (const char *)pixels, n, &file_error)) {
        error_setg(errp, "%s", file_error->message);
    }
}

static void display_finalize(Object *obj)
{
    MC892DisplayDevice *d = (MC892DisplayDevice *)obj;
    qemu_unregister_reset(display_reset, obj);
    timer_free(d->panel_timer);
}

static const TypeInfo display_type = {
    .name = "mc892-osd-gpu", .parent = TYPE_OBJECT,
    .instance_size = sizeof(MC892DisplayDevice), .instance_finalize = display_finalize,
};

static void display_register(void)
{
    type_register_static(&display_type);
}
type_init(display_register)

MC892DisplayDevice *mc892_osd_gpu_init(Object *owner, MemoryRegion *sysmem,
                                      DeviceState *gic)
{
    Object *obj = object_new(display_type.name);
    MC892DisplayDevice *d = (MC892DisplayDevice *)obj;
    object_property_add_child(owner, "mc892-osd", obj);
    d->gic = gic;
    d->panel_timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, display_panel_field, d);
    mc892_osd_core_init(&d->core, display_irq, d);
    mc892_osd_set_dmp_memory(&d->core, (MC892DMPMemory){
        .opaque = &address_space_memory, .range = display_ram_range,
        .read = display_guest_read, .write = display_guest_write,
    });
    for (unsigned i = 0; i < ARRAY_SIZE(display_ports); i++) {
        DisplayPort *p = &d->ports[i];
        p->base = display_ports[i].base;
        p->display = d;
        memory_region_init_io(&p->mr, obj, &display_ops, p,
                              display_ports[i].name, display_ports[i].size);
        memory_region_add_subregion_overlap(sysmem, p->base, &p->mr, 1);
    }
    object_property_add(obj, "vd", "any", NULL, display_vd_set, NULL, NULL);
    object_property_add(obj, "lcd_sync", "any", NULL, display_sync_set, NULL, NULL);
    object_property_add(obj, "capture", "any", NULL, display_capture, NULL, NULL);
    object_property_add(obj, "display_state", "any", display_state_get, NULL, NULL, NULL);
    object_property_add(obj, "dmp_raster_state", "any", display_dmp_get, NULL, NULL, NULL);
    object_property_add(obj, "auto_capture", "any", NULL, display_capture, NULL, NULL);
    qemu_register_reset(display_reset, d);
    object_unref(obj);
    return d;
}
#endif
