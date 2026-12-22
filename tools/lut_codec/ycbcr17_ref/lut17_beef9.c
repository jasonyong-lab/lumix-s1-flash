#include "lut17_beef9.h"

#include "lut17_core.h"

static uint8_t input_chroma(uint32_t numerator)
{
    /* The biased matrix numerator is in [256, 65536]. Only the top
     * endpoint needs saturation before converting to a byte. */
    return (uint8_t)((numerator - (numerator >> 16)) >> 8);
}

static unsigned quantize6(int32_t q8)
{
    /* Offset before shifting to keep floor rounding portable for negatives. */
    int32_t value = ((q8 + 65536) >> 8) - 256;
    if (value < 0)
        value = 0;
    if (value > 255)
        value = 255;
    /* Exact division by 255 with rounding for eight-bit inputs. */
    unsigned n = (unsigned)value * 63u + 128u;
    return (n + (n >> 8)) >> 8;
}

int lut17_bake_beef9(uint16_t *out_words, const uint32_t *lut17,
                     const uint16_t *slot_map)
{
    if (out_words == NULL || lut17 == NULL)
        return -1;

    if (slot_map != NULL) {
        for (unsigned i = 0; i < LUT17_BEEF9_NODES; ++i) {
            if (slot_map[i] >= LUT17_BEEF9_NODES)
                return -1;
        }
    }

    uint16_t *linear = out_words + 2;
    for (int32_t ib = 0; ib < 9; ++ib) {
        int32_t b = ib == 8 ? 255 : ib << 5;
        for (int32_t ig = 0; ig < 9; ++ig) {
            int32_t g = ig == 8 ? 255 : ig << 5;
            int32_t y_base = 150 * g + 29 * b + 128;
            int32_t cb_base = -85 * g + 128 * b + 128 * 256 + 128;
            int32_t cr_base = -107 * g - 21 * b + 128 * 256 + 128;
            const uint16_t *slots = slot_map ? slot_map + ig * 81 + ib * 9 : NULL;
            for (int32_t ir = 0; ir < 9; ++ir, linear += 2) {
                int32_t r = ir == 8 ? 255 : ir << 5;
                uint8_t y = (uint8_t)((77 * r + y_base) >> 8);
                uint8_t cb = input_chroma((uint32_t)(cb_base - 43 * r));
                uint8_t cr = input_chroma((uint32_t)(cr_base + 128 * r));
                uint32_t pixel = lut17_pixel(lut17, y, cb, cr, 8u);
                int32_t yo = (int32_t)(pixel & 255u) << 8;
                int32_t cbo = (int32_t)((pixel >> 8) & 255u) - 128;
                int32_t cro = (int32_t)((pixel >> 16) & 255u) - 128;

                unsigned r6 = quantize6(yo + 359 * cro + 128);
                /* Moving the green subtraction inside floor changes +128 to +127. */
                unsigned g6 = quantize6(yo - 88 * cbo - 183 * cro + 127);
                unsigned b6 = quantize6(yo + 454 * cbo + 128);
                uint16_t *entry = slots ? out_words + 2 + slots[ir] * 2 : linear;

                entry[0] = (uint16_t)(r6 | (b6 << 6) | (g6 << 12));
                entry[1] = (uint16_t)(g6 >> 4);
            }
        }
    }

    out_words[0] = 0xBEEFu;
    out_words[1] = 0x0001u;
    return 0;
}
