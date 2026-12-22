#ifndef LUT17_NEON_H
#define LUT17_NEON_H

#include "lut17_core.h"

/* Same buffer, stride and return-value contract as lut17_nv16.
 * Uses NEON when enabled at compile time. lut_y may be NULL. */
int lut17_nv16_neon(uint8_t *y, int8_t *c, size_t width, size_t height,
                   size_t y_stride, size_t c_stride,
                   const uint32_t *lut, const uint8_t *lut_y, int dither);

/* Portable check of the offset table and weights used by the NEON kernel.
 * Takes the same LUT, unsigned input codes and bias as lut17_pixel. */
uint32_t lut17_pixel_branchless(const uint32_t *lut, uint8_t y, uint8_t cb,
                               uint8_t cr, unsigned bias);

#endif
