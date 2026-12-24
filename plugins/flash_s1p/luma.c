/* SPDX-License-Identifier: GPL-2.0-only */
#include "plugin.h"

/* Optional, fixed-cost scene check. Only uncached, dense single-slice planes
 * already mapped and validated by the SDK. Reject aliases, cropped passes and
 * anything that would need touching DMA cache state. No plane pointer escapes.
 * Top byte = reason, next = bright samples, next = dark samples, low = mean. */
uint32_t fl_luma(const S1PhotoPass *p)
{
    if (!p || p->ch || p->is_est || p->decimated || p->skip_step > 1 ||
        p->slice_count != 1 || p->w < 1600 || p->w > 8192 || (p->w & 1u) ||
        p->h < 512 || p->h > 6144 || p->bake_h != p->h || p->phys_h != p->h)
        return FL_Y_LAYOUT << 24;
    if (p->y_cached) return FL_Y_CACHE << 24;

    const S1PhotoSlice *s = &p->slices[0];
    if (s->y_va != p->y_va || s->h != p->h || s->phys_row0 || s->phys_step != 1 ||
        s->ys != p->y_stride || s->ys < p->w || s->ys > 16384u || (s->ys & 127u))
        return FL_Y_LAYOUT << 24;
    uint32_t addr = s->y_va;
    uint32_t span = (s->h - 1u) * s->ys + p->w;
    /* Uncached CPU windows, matching s1_photo.c on MC892. Reject wrap. */
    if (!((addr >= 0x16100000u && addr <= 0x70000000u - span) ||
          (addr >= 0x82000000u && addr <= 0xffffffffu - span)))
        return FL_Y_RANGE << 24;

    uint32_t sum = 0, low = 0, high = 0;
    for (uint32_t y = 25; y < 40; y += 2) {
        uint32_t row = addr + (p->h * y / 64u) * s->ys;
        for (uint32_t x = 25; x < 40; x += 2) {
            uint32_t va = row + p->w * x / 64u;
#ifdef S1_HOST_TEST
            extern uint8_t test_pixel(uint32_t va);
            uint32_t v = test_pixel(va);
#else
            uint32_t v = *(const volatile uint8_t *)(uintptr_t)va;
#endif
            sum += v;
            low += v <= 16u;
            high += v >= 235u;
        }
    }
    return (FL_Y_OK << 24) | (high << 16) | (low << 8) | ((sum + 32u) / 64u);
}
