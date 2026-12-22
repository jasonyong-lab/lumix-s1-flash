#ifndef LUT17_CHAIN_H
#define LUT17_CHAIN_H

#include "lut17_core.h"

enum { LUT17_CHAIN_MAX_LAYERS = 4 };

/* Compose layers in array order on the 17^3 grid defined in lut17_core.h.
 * dst_lut holds LUT17_NODE_COUNT words. dst_y may be NULL or hold
 * LUT17_NODE_COUNT bytes. layers and pcts each hold layer_count entries
 * and may be NULL when layer_count is zero. Zero layers or all zero
 * percentages give identity. Percentages above 100 are clamped. A
 * zero-percent layer may be NULL.
 *
 * Output buffers must be separate from each other, input tables and the
 * layers and pcts arrays. With one layer, dst_lut may equal layers[0].
 * Partial overlap is outside the contract.
 *
 * Return -1 without writing if dst_lut is NULL, layer_count exceeds the
 * limit, a required input is NULL or dst_lut equals an input table in a
 * multi-layer chain. Return 0 on success. */
int lut17_compose_chain(uint32_t *dst_lut, uint8_t *dst_y,
                        const uint32_t *const *layers, const unsigned *pcts,
                        size_t layer_count);

#endif
