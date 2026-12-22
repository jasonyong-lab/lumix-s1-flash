#include "lut17_core.h"

enum {
    CB_STEP = LUT17_EDGE,
    CR_STEP = LUT17_EDGE * LUT17_EDGE,
    DIAGONAL = 1 + CB_STEP + CR_STEP,
    CHROMA_BASE_BITS = 13,
    FRACTION_BITS = 5,
    HIGH_SHIFT = CHROMA_BASE_BITS + FRACTION_BITS,
    STEP_SHIFT = HIGH_SHIFT + FRACTION_BITS
};

struct tetrahedron {
    unsigned i0, i1, i2, i3;
    unsigned k0, k1, k2, k3;
};

static inline unsigned grid_weight(unsigned value)
{
    /* The final cell spans 15 codes. Round its fraction to sixteenths. */
    return (value & 15u) + (value >= 248u);
}

/* Keep the cell base, sorted chroma weights and first chroma step in one ARM
 * argument register. The two or four lumas that share chroma reuse it. */
static inline unsigned select_chroma(unsigned cb, unsigned cr)
{
    unsigned cbw = grid_weight(cb), crw = grid_weight(cr);
    unsigned base = (cb >> 4) * CB_STEP + (cr >> 4) * CR_STEP;
    if (cbw >= crw)
        return base | (crw << CHROMA_BASE_BITS) | (cbw << HIGH_SHIFT) |
               ((unsigned)CB_STEP << STEP_SHIFT);
    return base | (cbw << CHROMA_BASE_BITS) | (crw << HIGH_SHIFT) |
           ((unsigned)CR_STEP << STEP_SHIFT);
}

static inline struct tetrahedron select_tetrahedron(unsigned y, unsigned cell)
{
    unsigned yw = grid_weight(y);
    unsigned high = (cell >> HIGH_SHIFT) & 31u, low = (cell >> CHROMA_BASE_BITS) & 31u;
    unsigned base = (cell & ((1u << CHROMA_BASE_BITS) - 1u)) + (y >> 4);
    unsigned i1 = base + (cell >> STEP_SHIFT);
    unsigned i2 = base + CB_STEP + CR_STEP;
    unsigned mid;
    /* Insert Y into the sorted axes. Its stride is one node. */
    if (yw >= high) {
        i2 = i1 + 1;
        i1 = base + 1;
        mid = high;
        high = yw;
    } else if (yw >= low) {
        i2 = i1 + 1;
        mid = yw;
    } else {
        mid = low;
        low = yw;
    }
    struct tetrahedron t = {
        base, i1, i2, base + DIAGONAL,
        16u - high, high - mid, mid - low, low
    };
    return t;
}

static inline uint32_t weighted_sum(struct tetrahedron t, uint32_t a,
                                    uint32_t b, uint32_t c, uint32_t d)
{
    return t.k0 * a + t.k1 * b + t.k2 * c + t.k3 * d;
}

static uint32_t pixel_ycbcr(const uint32_t *lut, unsigned y, unsigned cell,
                            unsigned bias)
{
    const uint32_t y_cr_mask = 0x00ff00ffu;
    struct tetrahedron t = select_tetrahedron(y, cell);
    uint32_t a = lut[t.i0], b = lut[t.i1], c = lut[t.i2], d = lut[t.i3];

    /* The 16-bit lanes cannot carry into one another (sum <= 4095 each). */
    uint32_t y_cr = weighted_sum(t, a & y_cr_mask, b & y_cr_mask,
                                c & y_cr_mask, d & y_cr_mask);
    uint32_t cb_sum = weighted_sum(t, (a >> 8) & 255u, (b >> 8) & 255u,
                                  (c >> 8) & 255u, (d >> 8) & 255u);
    y_cr = ((y_cr + bias * 0x00010001u) >> 4) & y_cr_mask;
    return y_cr | (((cb_sum + bias) >> 4) << 8);
}

uint32_t lut17_pixel(const uint32_t *lut, uint8_t y, uint8_t cb, uint8_t cr,
                     unsigned bias)
{
    return pixel_ycbcr(lut, y, select_chroma(cb, cr), bias);
}

static uint8_t pixel_y(const uint32_t *lut, const uint8_t *lut_y,
                       unsigned y, unsigned cell, unsigned bias)
{
    struct tetrahedron t = select_tetrahedron(y, cell);
    uint32_t sum;

    if (lut_y != NULL) {
        sum = weighted_sum(t, lut_y[t.i0], lut_y[t.i1], lut_y[t.i2], lut_y[t.i3]);
    } else {
        sum = weighted_sum(t, (uint8_t)lut[t.i0], (uint8_t)lut[t.i1],
                           (uint8_t)lut[t.i2], (uint8_t)lut[t.i3]);
    }
    return (uint8_t)((sum + bias) >> 4);
}

static const uint8_t grid_values[LUT17_EDGE] = {
    0, 16, 32, 48, 64, 80, 96, 112, 128, 144, 160, 176, 192, 208, 224, 240, 255
};

void lut17_blend(uint32_t *dst, uint8_t *dst_y, const uint32_t *src, unsigned pct)
{
    const uint32_t mask = 0x00ff00ffu;

    if (pct >= 100u) {
        for (unsigned i = 0; i < LUT17_NODE_COUNT; ++i)
            dst[i] = src[i] & 0x00ffffffu;
    } else if (pct == 0) {
        uint32_t *node = dst;
        for (unsigned cr = 0; cr < LUT17_EDGE; ++cr) {
            for (unsigned cb = 0; cb < LUT17_EDGE; ++cb) {
                uint32_t chroma = (uint32_t)grid_values[cr] << 16 | (uint32_t)grid_values[cb] << 8;
                for (unsigned y = 0; y < LUT17_EDGE; ++y)
                    *node++ = chroma | grid_values[y];
            }
        }
    } else {
        unsigned alpha = (pct * 256u + 50u) / 100u;
        unsigned inverse = 256u - alpha;
        unsigned i = 0;

        for (unsigned cr = 0; cr < LUT17_EDGE; ++cr) {
            uint32_t cr_base = (inverse * grid_values[cr] << 16) + 0x00800080u;
            for (unsigned cb = 0; cb < LUT17_EDGE; ++cb) {
                unsigned cb_base = inverse * grid_values[cb] + 128u;
                for (unsigned y = 0; y < LUT17_EDGE; ++y, ++i) {
                    uint32_t node = src[i];
                    uint32_t y_cr = alpha * (node & mask) + cr_base + inverse * grid_values[y];
                    unsigned cb_sum = alpha * (uint8_t)(node >> 8) + cb_base;
                    dst[i] = ((y_cr >> 8) & mask) | (cb_sum & 0xff00u);
                }
            }
        }
    }
    if (dst_y != NULL) {
        for (unsigned i = 0; i < LUT17_NODE_COUNT; ++i)
            dst_y[i] = (uint8_t)dst[i];
    }
}

/* Called with positive rows and width. Check (rows - 1) * stride + width. */
static int valid_span(size_t stride, size_t width, size_t rows)
{
    return stride >= width && (rows == 1 || stride <= (SIZE_MAX - width) / (rows - 1));
}

static uint8_t decode_chroma(int8_t c)
{
    return (uint8_t)((int32_t)c + 128);
}

static int8_t encode_chroma(unsigned c)
{
    return (int8_t)((int32_t)c - 128);
}

void lut17_nv16_row(uint8_t *y, int8_t *c, size_t width, const uint32_t *lut,
                    const uint8_t *lut_y, unsigned even_bias, unsigned odd_bias)
{
    for (size_t x = 0; x < width; x += 2) {
        unsigned cell = select_chroma(decode_chroma(c[x]), decode_chroma(c[x + 1]));
        uint32_t even = pixel_ycbcr(lut, y[x], cell, even_bias);

        y[x] = (uint8_t)even;
        y[x + 1] = pixel_y(lut, lut_y, y[x + 1], cell, odd_bias);
        c[x] = encode_chroma((even >> 8) & 255u);
        c[x + 1] = encode_chroma(even >> 16);
    }
}

int lut17_nv16(uint8_t *y, int8_t *c, size_t width, size_t height,
               size_t y_stride, size_t c_stride,
               const uint32_t *lut, const uint8_t *lut_y, int dither)
{
    if (width == 0 || height == 0)
        return 0;
    if ((width & 1u) || y == NULL || c == NULL || lut == NULL ||
        !valid_span(y_stride, width, height) || !valid_span(c_stride, width, height))
        return -1;

    /* Pack the even and odd Bayer biases. XOR advances 2/10 to 14/6. */
    unsigned bias_pair = dither ? 0x0a02u : 0x0808u;
    unsigned next_row = dither ? 0x0c0cu : 0;
    for (size_t row = 0; row < height; ++row, bias_pair ^= next_row)
        lut17_nv16_row(y + row * y_stride, c + row * c_stride, width,
                       lut, lut_y, (uint8_t)bias_pair, bias_pair >> 8);
    return 0;
}

int lut17_nv12(uint8_t *y, int8_t *c, size_t width, size_t height,
               size_t y_stride, size_t c_stride,
               const uint32_t *lut, const uint8_t *lut_y, int dither)
{
    if (width == 0 || height == 0)
        return 0;
    if (((width | height) & 1u) || y == NULL || c == NULL || lut == NULL ||
        !valid_span(y_stride, width, height) || !valid_span(c_stride, width, height / 2))
        return -1;

    unsigned top_even_bias = dither ? 2u : 8u;
    unsigned top_odd_bias = dither ? 10u : 8u;
    unsigned bottom_even_bias = dither ? 14u : 8u;
    unsigned bottom_odd_bias = dither ? 6u : 8u;

    for (size_t row = 0; row < height; row += 2) {
        uint8_t *top_y = y + row * y_stride;
        uint8_t *bottom_y = top_y + y_stride;
        int8_t *c_row = c + (row / 2) * c_stride;

        for (size_t x = 0; x < width; x += 2) {
            unsigned cell = select_chroma(decode_chroma(c_row[x]), decode_chroma(c_row[x + 1]));
            uint32_t top = pixel_ycbcr(lut, top_y[x], cell, top_even_bias);
            uint32_t bottom = pixel_ycbcr(lut, bottom_y[x], cell, bottom_even_bias);

            top_y[x] = (uint8_t)top;
            bottom_y[x] = (uint8_t)bottom;
            top_y[x + 1] = pixel_y(lut, lut_y, top_y[x + 1], cell, top_odd_bias);
            bottom_y[x + 1] = pixel_y(lut, lut_y, bottom_y[x + 1], cell, bottom_odd_bias);
            c_row[x] = encode_chroma((((top >> 8) & 255u) + ((bottom >> 8) & 255u)) >> 1);
            c_row[x + 1] = encode_chroma(((top >> 16) + (bottom >> 16)) >> 1);
        }
    }
    return 0;
}
