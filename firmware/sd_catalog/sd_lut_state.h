#ifndef SD_LUT_STATE_H
#define SD_LUT_STATE_H

#include "sd_lut_catalog.h"

/*
 * The caller supplies a state path, distinct from assets. Save records the
 * last successful load. The record includes the exact basename to prevent a
 * different file with the same hash from being restored. Restore refreshes
 * the catalog and verifies the selected payload before activating it.
 * Missing, torn or corrupt state leaves identity output.
 */
sd_lut_result_t sd_lut_state_save(sd_lut_catalog_t *catalog, const char *path);
sd_lut_result_t sd_lut_state_restore(sd_lut_catalog_t *catalog, const char *path);

#endif
