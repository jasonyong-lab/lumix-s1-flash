#include "lut17_neon.h"

enum {
    CB_STEP = LUT17_EDGE,
    CR_STEP = LUT17_EDGE * LUT17_EDGE,
    DIAGONAL = 1 + CB_STEP + CR_STEP
};

/* Index by the chroma order (bit 2, Cb >= Cr) and the rank of Y (0..2).
 * Steps 1, 17, 289 are all 1 mod 16. The first and second offsets omit
 * their fixed remainder (1 or 2) so each fits a single byte lookup. */
static const uint8_t TET_OFF[2][8] = {
    {CR_STEP >> 4, CR_STEP >> 4, 0, 0, CB_STEP >> 4, CB_STEP >> 4, 0, 0},
    {(CR_STEP + CB_STEP) >> 4, CR_STEP >> 4, CR_STEP >> 4, 0,
     (CR_STEP + CB_STEP) >> 4, CB_STEP >> 4, CB_STEP >> 4, 0}
};

struct tetrahedron {
    unsigned i0, i1, i2, i3;
    unsigned k0, k1, k2, k3;
};

static inline unsigned grid_weight(unsigned value)
{
    return (value & 15u) + (value >= 248u);
}

static inline struct tetrahedron select_tetrahedron(unsigned y, unsigned cb, unsigned cr)
{
    unsigned yw = grid_weight(y), cbw = grid_weight(cb), crw = grid_weight(cr);
    unsigned cb_ge_cr = cbw >= crw;
    unsigned swap = (cbw ^ crw) & (0u - cb_ge_cr);
    unsigned high = crw ^ swap;
    unsigned low = cbw ^ swap;
    unsigned y_ge_hi = yw >= high, y_ge_lo = yw >= low;
    unsigned code = (cb_ge_cr << 2) + y_ge_hi + y_ge_lo;
    unsigned middle = yw + cbw + crw;
    struct tetrahedron t;

    high ^= (high ^ yw) & (0u - y_ge_hi);
    low ^= (low ^ yw) & (y_ge_lo - 1u);
    middle -= high + low;
    t.i0 = (y >> 4) + (cb >> 4) * CB_STEP + (cr >> 4) * CR_STEP;
    t.i1 = t.i0 + ((unsigned)TET_OFF[0][code] << 4) + 1;
    t.i2 = t.i0 + ((unsigned)TET_OFF[1][code] << 4) + 2;
    t.i3 = t.i0 + DIAGONAL;
    t.k0 = 16u - high;
    t.k1 = high - middle;
    t.k2 = middle - low;
    t.k3 = low;
    return t;
}

static inline uint32_t weighted_sum(struct tetrahedron t, uint32_t a, uint32_t b,
                                    uint32_t c, uint32_t d)
{
    return t.k0 * a + t.k1 * b + t.k2 * c + t.k3 * d;
}

uint32_t lut17_pixel_branchless(const uint32_t *lut, uint8_t y, uint8_t cb,
                               uint8_t cr, unsigned bias)
{
    const uint32_t mask = 0x00ff00ffu;
    struct tetrahedron t = select_tetrahedron(y, cb, cr);
    uint32_t a = lut[t.i0], b = lut[t.i1], c = lut[t.i2], d = lut[t.i3];
    uint32_t y_cr = weighted_sum(t, a & mask, b & mask, c & mask, d & mask);
    uint32_t cb_sum = weighted_sum(t, (uint8_t)(a >> 8), (uint8_t)(b >> 8),
                                   (uint8_t)(c >> 8), (uint8_t)(d >> 8));

    return (((y_cr + bias * 0x00010001u) >> 4) & mask) | (((cb_sum + bias) >> 4) << 8);
}

#if defined(__ARM_NEON) || defined(__ARM_NEON__)
#include <arm_neon.h>

struct tetrahedron8 {
    uint16x8_t i0, i1, i2;
    uint8x8_t k0, k1, k2, k3;
};

static inline uint8x8_t grid_weight8(uint8x8_t value)
{
    uint8x8_t last = vcge_u8(value, vdup_n_u8(248));

    /* The all-ones comparison mask adds one on subtraction. */
    return vsub_u8(vand_u8(value, vdup_n_u8(15)), last);
}

static inline struct tetrahedron8 select_tetrahedron8(uint8x8_t y, uint8x8_t c_high,
                                                      uint8x8_t c_low, uint8x8_t c_order,
                                                      uint16x8_t c_base, uint8x8x2_t table)
{
    uint8x8_t yw = grid_weight8(y);
    uint8x8_t code = vsub_u8(vsub_u8(c_order, vcge_u8(yw, c_low)), vcge_u8(yw, c_high));
    uint8x8_t high = vmax_u8(yw, c_high);
    uint8x8_t low = vmin_u8(yw, c_low);
    uint8x8_t middle = vmax_u8(c_low, vmin_u8(yw, c_high));
    struct tetrahedron8 t;

    t.i0 = vaddw_u8(c_base, vshr_n_u8(y, 4));
    t.i1 = vaddq_u16(t.i0, vshll_n_u8(vtbl1_u8(table.val[0], code), 4));
    t.i2 = vaddq_u16(t.i0, vshll_n_u8(vtbl1_u8(table.val[1], code), 4));
    t.k0 = vsub_u8(vdup_n_u8(16), high);
    t.k1 = vsub_u8(high, middle);
    t.k2 = vsub_u8(middle, low);
    t.k3 = low;
    return t;
}

/* ARMv7 NEON has no indexed load. Fill vector lanes at the eight scalar
 * addresses, then deinterleave the packed even-pixel samples. */
static inline uint8x8x3_t gather_ycbcr(const uint32_t *lut, uint16x8_t index)
{
    /* Load into independent D registers before grouping the words. */
#define LOAD_PAIR(a,b) vld1_lane_u32(lut + vgetq_lane_u16(index, b), \
                                   vld1_dup_u32(lut + vgetq_lane_u16(index, a)), 1)
    uint32x4_t lo = vcombine_u32(LOAD_PAIR(0, 1), LOAD_PAIR(2, 3));
    uint32x4_t hi = vcombine_u32(LOAD_PAIR(4, 5), LOAD_PAIR(6, 7));
#undef LOAD_PAIR
    uint8x16x2_t ycr_cbpad = vuzpq_u8(vreinterpretq_u8_u32(lo), vreinterpretq_u8_u32(hi));
    uint8x8x2_t y_cr = vuzp_u8(vget_low_u8(ycr_cbpad.val[0]), vget_high_u8(ycr_cbpad.val[0]));
    uint8x8x2_t cb_pad = vuzp_u8(vget_low_u8(ycr_cbpad.val[1]), vget_high_u8(ycr_cbpad.val[1]));
    uint8x8x3_t samples = {{y_cr.val[0], cb_pad.val[0], y_cr.val[1]}};
    return samples;
}

static inline uint8x8_t gather_y(const uint8_t *lut, uint16x8_t offset)
{
    uint8x8_t samples = vld1_dup_u8(lut + vgetq_lane_u16(offset, 0));

#define LOAD_BYTE(lane) samples = vld1_lane_u8(lut + vgetq_lane_u16(offset, lane), samples, lane)
    LOAD_BYTE(1);
    LOAD_BYTE(2);
    LOAD_BYTE(3);
    LOAD_BYTE(4);
    LOAD_BYTE(5);
    LOAD_BYTE(6);
    LOAD_BYTE(7);
#undef LOAD_BYTE
    return samples;
}

static inline uint16x8x3_t accumulate_ycbcr(uint16x8x3_t sum, uint8x8x3_t samples,
                                           uint8x8_t weight)
{
    sum.val[0] = vmlal_u8(sum.val[0], samples.val[0], weight);
    sum.val[1] = vmlal_u8(sum.val[1], samples.val[1], weight);
    sum.val[2] = vmlal_u8(sum.val[2], samples.val[2], weight);
    return sum;
}

static inline uint8x8x3_t interpolate_ycbcr8(const uint32_t *lut, struct tetrahedron8 t,
                                           uint16x8_t bias)
{
    uint8x8x3_t a = gather_ycbcr(lut, t.i0);
    uint16x8x3_t sum;
    uint8x8x3_t result;

    sum.val[0] = vmull_u8(a.val[0], t.k0);
    sum.val[1] = vmull_u8(a.val[1], t.k0);
    sum.val[2] = vmull_u8(a.val[2], t.k0);
    /* Constant displacements live in the gather bases, shared by all lanes. */
    sum = accumulate_ycbcr(sum, gather_ycbcr(lut + 1, t.i1), t.k1);
    sum = accumulate_ycbcr(sum, gather_ycbcr(lut + 2, t.i2), t.k2);
    sum = accumulate_ycbcr(sum, gather_ycbcr(lut + DIAGONAL, t.i0), t.k3);
    result.val[0] = vshrn_n_u16(vaddq_u16(sum.val[0], bias), 4);
    result.val[1] = vshrn_n_u16(vaddq_u16(sum.val[1], bias), 4);
    result.val[2] = vshrn_n_u16(vaddq_u16(sum.val[2], bias), 4);
    return result;
}

static inline uint8x8_t interpolate_y8(const uint8_t *lut, struct tetrahedron8 t,
                                      unsigned step, int16x8_t shift, uint16x8_t bias)
{
    uint16x8_t offset = vshlq_u16(t.i0, shift);
    uint16x8_t sum = vmull_u8(gather_y(lut, offset), t.k0);

    sum = vmlal_u8(sum, gather_y(lut + step, vshlq_u16(t.i1, shift)), t.k1);
    sum = vmlal_u8(sum, gather_y(lut + 2 * step, vshlq_u16(t.i2, shift)), t.k2);
    sum = vmlal_u8(sum, gather_y(lut + DIAGONAL * step, offset), t.k3);
    return vshrn_n_u16(vaddq_u16(sum, bias), 4);
}

static int valid_span(size_t stride, size_t width, size_t rows)
{
    return stride >= width && (rows == 1 || stride <= (SIZE_MAX - width) / (rows - 1));
}

int lut17_nv16_neon(uint8_t *y, int8_t *c, size_t width, size_t height,
                   size_t y_stride, size_t c_stride,
                   const uint32_t *lut, const uint8_t *lut_y, int dither)
{
    if (width == 0 || height == 0)
        return 0;
    if ((width & 1u) || y == NULL || c == NULL || lut == NULL ||
        !valid_span(y_stride, width, height) || !valid_span(c_stride, width, height))
        return -1;

    /* Use the same luma source for vector and scalar samples. */
    const uint8_t *odd_lut = lut_y;
    unsigned y_shift = 0;
    if (odd_lut == NULL) {
        const uint32_t low_byte = 1;

        odd_lut = (const uint8_t *)lut + (*(const uint8_t *)&low_byte ? 0 : 3);
        y_shift = 2;
    }

    unsigned y_step = 1u << y_shift;
    int16x8_t odd_shift = vdupq_n_s16((int16_t)y_shift);
    uint8x8x2_t table = {{vld1_u8(TET_OFF[0]), vld1_u8(TET_OFF[1])}};
    uint8x8_t sign = vdup_n_u8(0x80);
    unsigned bias_pair = dither ? 0x0a02u : 0x0808u;
    unsigned next_row = dither ? 0x0c0cu : 0;

    for (size_t row = 0; row < height; ++row, bias_pair ^= next_row) {
        uint8_t *y_row = y + row * y_stride;
        uint8_t *c_row = (uint8_t *)c + row * c_stride;
        unsigned even_bias = (uint8_t)bias_pair;
        unsigned odd_bias = bias_pair >> 8;
        uint16x8_t even_bias8 = vdupq_n_u16((uint16_t)even_bias);
        uint16x8_t odd_bias8 = vdupq_n_u16((uint16_t)odd_bias);

        for (size_t blocks = width / 16; blocks; --blocks, y_row += 16, c_row += 16) {
            uint8x8x2_t y_pair = vld2_u8(y_row);
            uint8x8x2_t c_pair = vld2_u8(c_row);
            uint8x8_t cb = veor_u8(c_pair.val[0], sign);
            uint8x8_t cr = veor_u8(c_pair.val[1], sign);
            uint8x8_t cbw = grid_weight8(cb), crw = grid_weight8(cr);
            uint8x8_t c_high = vmax_u8(cbw, crw), c_low = vmin_u8(cbw, crw);
            uint8x8_t c_order = vand_u8(vcge_u8(cbw, crw), vdup_n_u8(4));
            uint16x8_t c_base = vmull_u8(vshr_n_u8(cb, 4), vdup_n_u8(CB_STEP));
            c_base = vmlaq_n_u16(c_base, vmovl_u8(vshr_n_u8(cr, 4)), CR_STEP);

            struct tetrahedron8 even = select_tetrahedron8(y_pair.val[0], c_high, c_low, c_order,
                                                            c_base, table);
            uint8x8x3_t result = interpolate_ycbcr8(lut, even, even_bias8);
            struct tetrahedron8 odd = select_tetrahedron8(y_pair.val[1], c_high, c_low, c_order,
                                                           c_base, table);

            y_pair.val[0] = result.val[0];
            y_pair.val[1] = interpolate_y8(odd_lut, odd, y_step, odd_shift, odd_bias8);
            c_pair.val[0] = veor_u8(result.val[1], sign);
            c_pair.val[1] = veor_u8(result.val[2], sign);
            vst2_u8(y_row, y_pair);
            vst2_u8(c_row, c_pair);
        }

        size_t tail = width % 16;
        if (tail)
            lut17_nv16_row(y_row, (int8_t *)c_row, tail, lut, lut_y, even_bias, odd_bias);
    }
    return 0;
}

#else

int lut17_nv16_neon(uint8_t *y, int8_t *c, size_t width, size_t height,
                   size_t y_stride, size_t c_stride,
                   const uint32_t *lut, const uint8_t *lut_y, int dither)
{
    return lut17_nv16(y, c, width, height, y_stride, c_stride, lut, lut_y, dither);
}

#endif
