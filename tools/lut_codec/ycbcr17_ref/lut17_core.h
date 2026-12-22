#ifndef LUT17_CORE_H
#define LUT17_CORE_H

#include <stddef.h>
#include <stdint.h>

enum {
    LUT17_EDGE = 17,
    LUT17_NODE_COUNT = LUT17_EDGE * LUT17_EDGE * LUT17_EDGE
};

/* lut holds LUT17_NODE_COUNT words in Y-fastest, Cb-next, Cr-slowest order.
 * From low byte to high byte, a word holds Y, Cb, Cr and zero. Grid nodes
 * are at codes 0, 16, ..., 240, 255. Use bias 8 for rounding or a Bayer
 * offset in [0, 15]. */
uint32_t lut17_pixel(const uint32_t *lut, uint8_t y, uint8_t cb, uint8_t cr,
                     unsigned bias);

/* dst may equal src. dst_y may be NULL or a separate LUT17_NODE_COUNT-byte
 * buffer. Zero percent produces the identity grid without reading src.
 * Values above 100 percent are clamped to 100. */
void lut17_blend(uint32_t *dst, uint8_t *dst_y, const uint32_t *src,
                 unsigned pct);

/* In-place frames with unsigned Y and signed interleaved Cb, Cr. Strides are
 * in bytes. lut_y may be NULL or contain the same Y bytes as lut. Planes and
 * tables occupy separate buffers. A nonzero dither enables the 2x2 pattern
 * from frame coordinate (0, 0). NV12 averages the two rounded/dithered chroma
 * results at the even column, with the half-LSB truncated.
 *
 * Return 0 on success or for an empty frame. Return -1 before writing for an
 * odd width, odd NV12 height, short stride, overflowing span or null required
 * pointer. Buffers must cover the active rows at the supplied strides. */
int lut17_nv16(uint8_t *y, int8_t *c, size_t width, size_t height,
               size_t y_stride, size_t c_stride,
               const uint32_t *lut, const uint8_t *lut_y, int dither);
int lut17_nv12(uint8_t *y, int8_t *c, size_t width, size_t height,
               size_t y_stride, size_t c_stride,
               const uint32_t *lut, const uint8_t *lut_y, int dither);

/* Scalar worker shared with the NEON tail. Width is even and both
 * pointers already address the active portion of a validated row. */
void lut17_nv16_row(uint8_t *y, int8_t *c, size_t width, const uint32_t *lut,
                    const uint8_t *lut_y, unsigned even_bias, unsigned odd_bias);

#endif
