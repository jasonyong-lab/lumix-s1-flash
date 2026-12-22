#ifndef SD_LUT_INTERNAL_H
#define SD_LUT_INTERNAL_H

#include "sd_lut_catalog.h"

#define SD_LUT_CRC32_INIT UINT32_C(0xffffffff)

static inline uint16_t sd_lut_get_le16(const uint8_t *bytes)
{
    return (uint16_t)((uint16_t)bytes[0] | (uint16_t)bytes[1] << 8);
}

static inline uint32_t sd_lut_get_le32(const uint8_t *bytes)
{
    return (uint32_t)bytes[0] | (uint32_t)bytes[1] << 8 |
           (uint32_t)bytes[2] << 16 | (uint32_t)bytes[3] << 24;
}

uint32_t sd_lut_crc32_update(uint32_t crc, const uint8_t *bytes, size_t length);
sd_lut_result_t sd_lut_read_exact(const fs_hal_t *fs, void *file, uint8_t *bytes,
                                  size_t length);
sd_lut_result_t sd_lut_read_end(const fs_hal_t *fs, void *file);
uint32_t sd_lut_name_hash(const char *name);
sd_lut_result_t sd_lut_load_matching(sd_lut_catalog_t *catalog, const char *name,
                                     uint16_t strength_permille, bool enabled);

#endif
