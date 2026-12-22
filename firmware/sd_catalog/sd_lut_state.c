#include "sd_lut_state.h"
#include "sd_lut_internal.h"

#include <string.h>

/*
 * SLS1 | hash:u32le | strength:u16le | enabled:u8 | name_length:u8
 *      | name bytes | crc32:u32le over all preceding bytes
 */
enum {
    STATE_HASH = 4,
    STATE_STRENGTH = 8,
    STATE_ENABLED = 10,
    STATE_NAME_LENGTH = 11,
    STATE_PREFIX_SIZE = 12,
    STATE_CRC_SIZE = 4,
    STATE_MAX_SIZE = STATE_PREFIX_SIZE + SD_LUT_NAME_CAPACITY - 1 + STATE_CRC_SIZE,
};

_Static_assert(SD_LUT_NAME_CAPACITY - 1 == UINT8_MAX, "State name length");

static void put_le32(uint8_t *bytes, uint32_t value)
{
    for (unsigned i = 0; i < 4; ++i)
        bytes[i] = (uint8_t)(value >> (i * 8u));
}

static uint32_t record_crc(const uint8_t *bytes, size_t length)
{
    return ~sd_lut_crc32_update(SD_LUT_CRC32_INIT, bytes, length);
}

static sd_lut_result_t write_record(const fs_hal_t *fs, const char *path,
                                    const uint8_t *bytes, size_t length)
{
    void *file = NULL;
    if (fs->fopen(fs->ctx, path, "wb", &file) != FS_HAL_OK || file == NULL)
        return SD_LUT_IO;

    sd_lut_result_t result = SD_LUT_OK;
    while (length != 0) {
        size_t written = 0;
        if (fs->fwrite(fs->ctx, file, bytes, length, &written) != FS_HAL_OK ||
            written == 0 || written > length) {
            result = SD_LUT_IO;
            break;
        }
        bytes += written;
        length -= written;
    }
    if (fs->fclose(fs->ctx, file) != FS_HAL_OK)
        return SD_LUT_IO;
    return result;
}

sd_lut_result_t sd_lut_state_save(sd_lut_catalog_t *catalog, const char *path)
{
    if (catalog == NULL || catalog->fs == NULL || catalog->fs->fwrite == NULL ||
        path == NULL || *path == '\0')
        return SD_LUT_INVALID_ARGUMENT;

    sd_lut_selection_t selection;
    if (!sd_lut_catalog_selection(catalog, &selection))
        return SD_LUT_NOT_FOUND;

    uint8_t record[STATE_MAX_SIZE];
    size_t name_length = strlen(catalog->selected_name);
    size_t crc_offset = STATE_PREFIX_SIZE + name_length;
    memcpy(record, "SLS1", STATE_HASH);
    put_le32(record + STATE_HASH, selection.filename_hash);
    record[STATE_STRENGTH] = (uint8_t)selection.strength_permille;
    record[STATE_STRENGTH + 1] = (uint8_t)(selection.strength_permille >> 8);
    record[STATE_ENABLED] = selection.enabled;
    record[STATE_NAME_LENGTH] = (uint8_t)name_length;
    memcpy(record + STATE_PREFIX_SIZE, catalog->selected_name, name_length);
    put_le32(record + crc_offset, record_crc(record, crc_offset));

    sd_lut_result_t result = write_record(catalog->fs, path, record,
                                          crc_offset + STATE_CRC_SIZE);
    if (result != SD_LUT_OK)
        sd_lut_catalog_invalidate(catalog);
    return result;
}

static sd_lut_result_t read_record(const fs_hal_t *fs, const char *path,
                                   uint8_t *record)
{
    void *file = NULL;
    fs_hal_result_t open = fs->fopen(fs->ctx, path, "rb", &file);
    if (open == FS_HAL_NOT_FOUND)
        return SD_LUT_NOT_FOUND;
    if (open != FS_HAL_OK || file == NULL)
        return SD_LUT_IO;

    sd_lut_result_t result = sd_lut_read_exact(fs, file, record,
                                               STATE_PREFIX_SIZE);
    if (result == SD_LUT_OK) {
        size_t rest = (size_t)record[STATE_NAME_LENGTH] + STATE_CRC_SIZE;
        result = sd_lut_read_exact(fs, file, record + STATE_PREFIX_SIZE, rest);
        if (result == SD_LUT_OK)
            result = sd_lut_read_end(fs, file);
    }
    if (fs->fclose(fs->ctx, file) != FS_HAL_OK)
        return SD_LUT_IO;
    return result;
}

sd_lut_result_t sd_lut_state_restore(sd_lut_catalog_t *catalog, const char *path)
{
    if (catalog == NULL || catalog->fs == NULL)
        return SD_LUT_INVALID_ARGUMENT;
    if (path == NULL || *path == '\0') {
        sd_lut_catalog_invalidate(catalog);
        return SD_LUT_INVALID_ARGUMENT;
    }

    sd_lut_result_t result = sd_lut_catalog_refresh(catalog);
    if (result != SD_LUT_OK)
        return result;

    uint8_t record[STATE_MAX_SIZE];
    result = read_record(catalog->fs, path, record);
    if (result != SD_LUT_OK) {
        if (result == SD_LUT_IO)
            sd_lut_catalog_invalidate(catalog);
        return result;
    }

    size_t name_length = record[STATE_NAME_LENGTH];
    size_t crc_offset = STATE_PREFIX_SIZE + name_length;
    uint16_t strength = sd_lut_get_le16(record + STATE_STRENGTH);
    if (memcmp(record, "SLS1", STATE_HASH) != 0 || name_length == 0 ||
        strength > SD_LUT_MAX_STRENGTH || record[STATE_ENABLED] > 1 ||
        sd_lut_get_le32(record + crc_offset) != record_crc(record, crc_offset) ||
        memchr(record + STATE_PREFIX_SIZE, '\0', name_length) != NULL)
        return SD_LUT_INVALID_DATA;

    /* Reuse the verified CRC field as space for the name terminator. */
    record[crc_offset] = '\0';
    const char *name = (const char *)record + STATE_PREFIX_SIZE;
    if (sd_lut_name_hash(name) != sd_lut_get_le32(record + STATE_HASH))
        return SD_LUT_INVALID_DATA;
    return sd_lut_load_matching(catalog, name, strength, record[STATE_ENABLED] != 0);
}
