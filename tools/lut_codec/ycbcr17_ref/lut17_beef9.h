#ifndef LUT17_BEEF9_H
#define LUT17_BEEF9_H

#include <stdint.h>

enum { LUT17_BEEF9_NODES = 729, LUT17_BEEF9_WORDS = 2 + LUT17_BEEF9_NODES * 2 };

/* out_words holds 1,460 halfwords (2,920 bytes). lut17 holds the 4,913
 * Direct-YCbCr words defined in lut17_core.h. Output and inputs must use
 * separate buffers. slot_map, if supplied, is a 729-entry permutation
 * indexed by G, B, R (R fastest). NULL selects linear B, G, R order.
 * Return 0 on success or -1 before writing if a required pointer is NULL
 * or a slot_map entry is out of range. The caller supplies the bijection. */
int lut17_bake_beef9(uint16_t *out_words, const uint32_t *lut17,
                     const uint16_t *slot_map);

#endif
