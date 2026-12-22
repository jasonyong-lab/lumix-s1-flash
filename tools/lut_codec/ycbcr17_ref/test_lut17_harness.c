#include "lut17_core.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(condition) do { \
    if (!(condition)) { \
        fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #condition); \
        exit(EXIT_FAILURE); \
    } \
} while (0)

static uint32_t pack(unsigned y, unsigned cb, unsigned cr)
{
    return y | (cb << 8) | (cr << 16);
}

static unsigned channel(uint32_t packed, unsigned channel_index)
{
    return (packed >> (channel_index * 8)) & 255u;
}

static unsigned node_value(unsigned index)
{
    unsigned code = 16u * index;
    return code > 255u ? 255u : code;
}

static void check_strength(const uint32_t *lut)
{
    const unsigned strengths[] = {0, 37, 50, 100};
    uint32_t blended[LUT17_NODE_COUNT], in_place[LUT17_NODE_COUNT];
    uint8_t blended_y[LUT17_NODE_COUNT], in_place_y[LUT17_NODE_COUNT];

    for (size_t s = 0; s < sizeof(strengths) / sizeof(strengths[0]); ++s) {
        unsigned pct = strengths[s];
        int alpha = (int)((pct * 256u + 50u) / 100u);

        memcpy(in_place, lut, sizeof(in_place));
        lut17_blend(blended, blended_y, lut, pct);
        lut17_blend(in_place, in_place_y, in_place, pct);
        CHECK(memcmp(blended, in_place, sizeof(blended)) == 0);
        CHECK(memcmp(blended_y, in_place_y, sizeof(blended_y)) == 0);

        for (unsigned i = 0; i < LUT17_NODE_COUNT; ++i) {
            const unsigned identity[] = {
                node_value(i % 17u), node_value(i / 17u % 17u), node_value(i / 289u)
            };

            CHECK(blended[i] >> 24 == 0);
            CHECK(blended_y[i] == channel(blended[i], 0));
            if (pct == 100)
                CHECK(blended[i] == lut[i]);
            for (unsigned k = 0; k < 3; ++k) {
                int source = (int)channel(lut[i], k);
                int result = (int)channel(blended[i], k);
                int error = result * 256 - (source * alpha + (int)identity[k] * (256 - alpha));

                CHECK(error > -128 && error <= 128);
            }
        }
    }
}

static void check_identity(const uint32_t *lut)
{
    uint32_t identity[LUT17_NODE_COUNT];

    lut17_blend(identity, NULL, lut, 0);
    for (unsigned cr = 0; cr < 256; ++cr) {
        for (unsigned cb = 0; cb < 256; ++cb) {
            for (unsigned y = 0; y < 256; ++y) {
                uint32_t expected = pack(y, cb, cr);
                uint32_t actual = lut17_pixel(identity, (uint8_t)y, (uint8_t)cb, (uint8_t)cr, 8);

                if (actual != expected) {
                    fprintf(stderr, "identity (%u, %u, %u): got 0x%08x, expected 0x%08x\n",
                            y, cb, cr, (unsigned)actual, (unsigned)expected);
                    exit(EXIT_FAILURE);
                }
            }
        }
    }
    puts("Identity: 16777216 triples, maximum error 0 LSB");
}

static void check_frame(const uint32_t *lut, const uint8_t *lut_y, int nv12, int dither,
                        size_t width, size_t height, size_t y_stride, size_t c_stride)
{
    const unsigned bayer[2][2] = {{2, 10}, {14, 6}};
    enum { GUARD = 19 };
    size_t rows_per_chroma = nv12 ? 2u : 1u;
    size_t c_height = height / rows_per_chroma;
    size_t y_size = 2 * GUARD + height * y_stride;
    size_t c_size = 2 * GUARD + c_height * c_stride;
    uint8_t *y_mem = malloc(y_size), *want_y_mem = malloc(y_size);
    int8_t *c_mem = malloc(c_size), *want_c_mem = malloc(c_size);
    uint8_t *y, *want_y;
    int8_t *c, *want_c;
    int status;

    CHECK(y_mem && want_y_mem && c_mem && want_c_mem);
    y = y_mem + GUARD;
    want_y = want_y_mem + GUARD;
    c = c_mem + GUARD;
    want_c = want_c_mem + GUARD;
    memset(y_mem, 0x5a, y_size);
    memset(c_mem, 0xa5, c_size);
    for (size_t row = 0; row < height; ++row) {
        for (size_t x = 0; x < width; ++x)
            y[row * y_stride + x] = (uint8_t)(127u + 11u * row + 29u * x);
    }
    for (size_t row = 0; row < c_height; ++row) {
        for (size_t x = 0; x < width; x += 2) {
            c[row * c_stride + x] = (int8_t)((int)((23u * row + 7u * x) % 256u) - 128);
            c[row * c_stride + x + 1] = (int8_t)(127 - (int)((31u * row + 9u * x) % 256u));
        }
    }
    memcpy(want_y_mem, y_mem, y_size);
    memcpy(want_c_mem, c_mem, c_size);

    for (size_t row = 0; row < height; ++row) {
        for (size_t x = 0; x < width; ++x) {
            size_t even_x = x - x % 2;
            size_t c_index = row / rows_per_chroma * c_stride + even_x;
            size_t y_index = row * y_stride + x;
            unsigned bias = dither ? bayer[row % 2][x % 2] : 8u;
            uint32_t pixel = lut17_pixel(lut, y[y_index], (uint8_t)(c[c_index] + 128),
                                         (uint8_t)(c[c_index + 1] + 128), bias);

            want_y[y_index] = (uint8_t)pixel;
            if (x % 2 == 0) {
                for (unsigned k = 1; k <= 2; ++k) {
                    int sample = (int)channel(pixel, k) - 128;
                    int8_t *expected = &want_c[c_index + k - 1];

                    if (nv12 && row % 2 != 0)
                        sample = ((sample + *expected + 256) / 2) - 128;
                    *expected = (int8_t)sample;
                }
            }
        }
    }

    if (nv12)
        status = lut17_nv12(y, c, width, height, y_stride, c_stride, lut, lut_y, dither);
    else
        status = lut17_nv16(y, c, width, height, y_stride, c_stride, lut, lut_y, dither);
    if (status != 0 || memcmp(y_mem, want_y_mem, y_size) != 0 ||
        memcmp(c_mem, want_c_mem, c_size) != 0) {
        fprintf(stderr, "NV%d %zux%zu strides %zu/%zu dither=%d lut_y=%d frame mismatch\n",
                nv12 ? 12 : 16, width, height, y_stride, c_stride, dither, lut_y != NULL);
        exit(EXIT_FAILURE);
    }

    free(y_mem);
    free(c_mem);
    free(want_y_mem);
    free(want_c_mem);
}

static void check_invalid_geometry(const uint32_t *lut)
{
    uint8_t y[8] = {0};
    int8_t c[8] = {0};

    CHECK(lut17_nv16(NULL, NULL, 0, 1, 0, 0, NULL, NULL, 0) == 0);
    CHECK(lut17_nv12(NULL, NULL, 4, 0, 0, 0, NULL, NULL, 0) == 0);
    CHECK(lut17_nv16(y, c, 3, 2, 4, 4, lut, NULL, 0) == -1);
    CHECK(lut17_nv12(y, c, 4, 1, 4, 4, lut, NULL, 0) == -1);
    CHECK(lut17_nv16(y, c, 4, 2, 3, 4, lut, NULL, 0) == -1);
    CHECK(lut17_nv12(y, c, 4, 2, 4, 3, lut, NULL, 0) == -1);
    CHECK(lut17_nv16(y, c, 4, 2, 4, SIZE_MAX, lut, NULL, 0) == -1);
    CHECK(lut17_nv12(y, c, 4, 2, SIZE_MAX, 4, lut, NULL, 0) == -1);
    CHECK(lut17_nv16(y, NULL, 4, 2, 4, 4, lut, NULL, 0) == -1);
    CHECK(lut17_nv12(y, c, 4, 2, 4, 4, NULL, NULL, 0) == -1);
    for (size_t i = 0; i < sizeof(y); ++i)
        CHECK(y[i] == 0 && c[i] == 0);
}

int main(void)
{
    const size_t layouts[][4] = {
        {32, 16, 32, 32}, {30, 18, 30, 30}, {30, 18, 37, 45},
        {1620, 6, 1631, 1664}, {2, 2, 2, 2},
    };
    uint32_t lut[LUT17_NODE_COUNT];
    uint8_t lut_y[LUT17_NODE_COUNT];

    for (unsigned i = 0; i < LUT17_NODE_COUNT; ++i) {
        unsigned y = i % 17u, cb = i / 17u % 17u, cr = i / 289u;

        lut[i] = pack((y * y + 19u * cb + 7u * cr) % 256u,
                      (13u * y + 3u * cb + 17u * cr) % 256u,
                      (23u * y + 11u * cb + cr * cr) % 256u);
        lut_y[i] = (uint8_t)lut[i];
    }
    check_strength(lut);
    check_identity(lut);
    check_invalid_geometry(lut);
    for (size_t i = 0; i < sizeof(layouts) / sizeof(layouts[0]); ++i) {
        for (int nv12 = 0; nv12 <= 1; ++nv12) {
            for (int dither = 0; dither <= 1; ++dither) {
                for (int have_y = 0; have_y <= 1; ++have_y) {
                    check_frame(lut, have_y ? lut_y : NULL, nv12, dither,
                                layouts[i][0], layouts[i][1], layouts[i][2], layouts[i][3]);
                }
            }
        }
    }
    puts("PASS: strength, NV16/NV12, dithering, strides and guard bytes");
    return EXIT_SUCCESS;
}
