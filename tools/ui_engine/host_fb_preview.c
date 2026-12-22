#include "s1_ui.h"

#include <stddef.h>

typedef struct HostFb {
    uint8_t *pixels;
    int width;
    int height;
    int fresh;
} HostFb;

static void paint_pixels(uint8_t *pixels, size_t bytes, uint32_t rgba8)
{
    uint8_t r = (uint8_t)(rgba8 >> 24), g = (uint8_t)(rgba8 >> 16);
    uint8_t b = (uint8_t)(rgba8 >> 8), a = (uint8_t)rgba8;
    size_t i = 0;
    /* The byte buffer can be unaligned. Whole groups let host compilers
     * combine the byte stores without imposing an alignment requirement. */
    for (; i < (bytes & ~(size_t)15); i += 16) {
        uint8_t *p = pixels + i;
        p[0] = p[4] = p[8] = p[12] = r;
        p[1] = p[5] = p[9] = p[13] = g;
        p[2] = p[6] = p[10] = p[14] = b;
        p[3] = p[7] = p[11] = p[15] = a;
    }
    for (; i < bytes; i += 4) {
        pixels[i] = r;
        pixels[i + 1] = g;
        pixels[i + 2] = b;
        pixels[i + 3] = a;
    }
}

static void fill_rect(void *ctx, int x, int y, int w, int h, uint32_t rgba8)
{
    unsigned a = rgba8 & 255u;
    if (!a || w <= 0 || h <= 0)
        return;

    HostFb *fb = ctx;
    if (x < 0) {
        w += x;
        x = 0;
    }
    if (y < 0) {
        h += y;
        y = 0;
    }
    if (w > fb->width - x)
        w = fb->width - x;
    if (h > fb->height - y)
        h = fb->height - y;
    if (w <= 0 || h <= 0)
        return;

    size_t stride = (size_t)fb->width * 4;
    size_t start = (size_t)y * stride + (size_t)x * 4;
    size_t run = (size_t)w * 4;
    int replace = a == 255;
    if (fb->fresh) {
        /* Both overlay backdrops fill from their first row to the bottom. */
        if (run == stride && y + h == fb->height) {
            paint_pixels(fb->pixels, start, 0);
            replace = 1;
        } else {
            paint_pixels(fb->pixels, stride * (size_t)fb->height, 0);
        }
        fb->fresh = 0;
    }
    if (replace) {
        if (run == stride) {
            run *= (size_t)h;
            h = 1;
        }
        for (int row = 0; row < h; row++, start += stride)
            paint_pixels(fb->pixels + start, run, rgba8);
        return;
    }

    unsigned src = a * 255;
    unsigned inverse_alpha = 255 - a;
    unsigned red = (uint8_t)(rgba8 >> 24) * src;
    unsigned green = (uint8_t)(rgba8 >> 16) * src;
    unsigned blue = (uint8_t)(rgba8 >> 8) * src;
    for (int row = 0; row < h; row++, start += stride) {
        uint8_t *pixel = fb->pixels + start;
        for (size_t i = 0; i < run; i += 4, pixel += 4) {
            /* Source-over in straight alpha, including zero destination alpha. */
            unsigned dst = pixel[3] * inverse_alpha;
            unsigned sum = src + dst;
            unsigned round = sum / 2;
            pixel[0] = (uint8_t)((red + pixel[0] * dst + round) / sum);
            pixel[1] = (uint8_t)((green + pixel[1] * dst + round) / sum);
            pixel[2] = (uint8_t)((blue + pixel[2] * dst + round) / sum);
            pixel[3] = (uint8_t)((sum + 127) / 255);
        }
    }
}

int s1_ui_host_render(const UiState *state, uint8_t *pixels, uint32_t byte_count,
                      int width, int height)
{
    static const UiGfxOps ops = {.fill_rect = fill_rect};
    if (!state || !pixels || width < 480 || height < 360 ||
        width > 32767 || height > 32767)
        return 0;
    size_t required = (size_t)width * height * 4;
    if (byte_count < required)
        return 0;

    HostFb fb = {pixels, width, height, 1};
    s1_ui_render(state, &ops, &fb, width, height);
    if (fb.fresh)
        paint_pixels(pixels, required, 0);
    return 1;
}
