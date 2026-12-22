#include "lut17_chain.h"

static uint32_t sample(const uint32_t *lut, uint32_t input)
{
    return lut17_pixel(lut, (uint8_t)input, (uint8_t)(input >> 8),
                       (uint8_t)(input >> 16), 8u);
}

static void apply_layer(uint32_t *dst, const uint32_t *lut, unsigned pct)
{
    if (pct >= 100u) {
        for (size_t i = 0; i < LUT17_NODE_COUNT; ++i)
            dst[i] = sample(lut, dst[i]);
        return;
    }

    const uint32_t mask = 0x00ff00ffu;
    unsigned alpha = (pct * 256u + 50u) / 100u;
    unsigned inverse = 256u - alpha;
    for (size_t i = 0; i < LUT17_NODE_COUNT; ++i) {
        uint32_t input = dst[i];
        uint32_t target = sample(lut, input);
        /* Each 16-bit lane is bounded by 255 * 256 + 128. */
        uint32_t y_cr = alpha * (target & mask) + inverse * (input & mask) + 0x00800080u;
        unsigned cb = alpha * (uint8_t)(target >> 8) + inverse * (uint8_t)(input >> 8) + 128u;
        dst[i] = ((y_cr >> 8) & mask) | (cb & 0xff00u);
    }
}

int lut17_compose_chain(uint32_t *dst_lut, uint8_t *dst_y,
                        const uint32_t *const *layers, const unsigned *pcts,
                        size_t layer_count)
{
    if (dst_lut == NULL || layer_count > LUT17_CHAIN_MAX_LAYERS ||
        (layer_count != 0 && (layers == NULL || pcts == NULL)))
        return -1;

    size_t first = 0;
    unsigned active = 0;
    for (size_t i = 0; i < layer_count; ++i) {
        unsigned pct = pcts[i];
        if ((pct != 0 && layers[i] == NULL) ||
            (layer_count > 1 && dst_lut == layers[i]))
            return -1;
        if (pct != 0) {
            if (active == 0)
                first = i;
            ++active;
        }
    }

    if (active == 0) {
        lut17_blend(dst_lut, dst_y, NULL, 0);
        return 0;
    }

    /* The first layer is evaluated at grid nodes. Later passes sample one
     * table at a time, walking the destination sequentially in place. */
    lut17_blend(dst_lut, active == 1 ? dst_y : NULL, layers[first], pcts[first]);
    if (active == 1)
        return 0;
    for (size_t i = first + 1; i < layer_count; ++i) {
        if (pcts[i] != 0)
            apply_layer(dst_lut, layers[i], pcts[i]);
    }
    if (dst_y != NULL) {
        for (size_t i = 0; i < LUT17_NODE_COUNT; ++i)
            dst_y[i] = (uint8_t)dst_lut[i];
    }
    return 0;
}
