#ifndef SD_LUT_CATALOG_H
#define SD_LUT_CATALOG_H

#include "fs_hal.h"
#include "../../contracts/lut_wire_v1.h"

#define SD_LUT_NAME_CAPACITY 256u
#define SD_LUT_DIR_CAPACITY 256u
#define SD_LUT_PAGE_ENTRIES 16u
#define SD_LUT_MAX_STRENGTH 1000u

typedef enum {
    SD_LUT_OK,
    SD_LUT_NOT_FOUND,
    SD_LUT_INVALID_ARGUMENT,
    SD_LUT_INVALID_DATA,
    SD_LUT_CONFLICT,
    SD_LUT_IO,
    SD_LUT_SINK_ERROR,
} sd_lut_result_t;

typedef struct {
    uint32_t filename_hash;
    uint16_t strength_permille;
    bool enabled;
} sd_lut_selection_t;

/*
 * bypass disables the active LUT and discards pending data. It must succeed
 * and may be called repeatedly. begin/write may only stage data. commit is
 * called after verification and must keep identity output when enabled is
 * false. The header and chunk pointers are valid only during the callback.
 * Header flags are wire metadata; activation uses the commit arguments.
 */
typedef struct {
    void *ctx;
    void (*bypass)(void *ctx);
    bool (*begin)(void *ctx, const lut_wire_hdr_t *header);
    bool (*write)(void *ctx, const uint8_t *bytes, size_t length);
    bool (*commit)(void *ctx, uint16_t strength_permille, bool enabled);
} sd_lut_sink_t;

/* Public storage for static allocation. Fields are private to the module. */
typedef struct {
    const fs_hal_t *fs;
    sd_lut_sink_t sink;
    char directory[SD_LUT_DIR_CAPACITY];
    char page[SD_LUT_PAGE_ENTRIES][SD_LUT_NAME_CAPACITY];
    size_t count;
    size_t page_start;
    size_t page_length;
    sd_lut_selection_t selection;
    char selected_name[SD_LUT_NAME_CAPACITY];
    bool selected;
} sd_lut_catalog_t;

/*
 * Serialize calls for each instance and keep the HAL alive for its lifetime.
 * The caller must keep the directory stable during operations and refresh
 * after edits. Call invalidate on a media-change notification even while idle.
 */
sd_lut_result_t sd_lut_catalog_init(sd_lut_catalog_t *catalog, const fs_hal_t *fs,
                                    const char *directory,
                                    const sd_lut_sink_t *sink);
void sd_lut_catalog_invalidate(sd_lut_catalog_t *catalog);

/* Refresh bypasses the LUT and validates all candidate headers. Empty is OK. */
sd_lut_result_t sd_lut_catalog_refresh(sd_lut_catalog_t *catalog);
size_t sd_lut_catalog_count(const sd_lut_catalog_t *catalog);

/*
 * Zero-based rank in ASCII case-folded lexicographic order. Case aliases
 * conflict. The returned name lasts until the next mutating call.
 */
sd_lut_result_t sd_lut_catalog_name(sd_lut_catalog_t *catalog, size_t index,
                                    const char **name);
sd_lut_result_t sd_lut_catalog_load(sd_lut_catalog_t *catalog, size_t index,
                                    uint16_t strength_permille, bool enabled);

/* A disabled but successfully loaded LUT still has a selection. */
bool sd_lut_catalog_selection(const sd_lut_catalog_t *catalog,
                               sd_lut_selection_t *selection);

#endif
