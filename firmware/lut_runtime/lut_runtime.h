#ifndef LUT_RUNTIME_H
#define LUT_RUNTIME_H

#include <stddef.h>
#include <stdint.h>

#include "../../contracts/lut_wire_v1.h"

/* Bytes per table buffer. The default fits 17^3 RGB16 (29,478 B), keeping the
 * three static buffers at ~88.4 KiB of BSS. Build with
 * -DLUT_RT_MAX_TABLE_BYTES=215622u for 33^3 tables; that needs the platform
 * link script to place .bss in free DRAM instead of the code image. */
#ifndef LUT_RT_MAX_TABLE_BYTES
#define LUT_RT_MAX_TABLE_BYTES (17u * 17u * 17u * 6u)
#endif

#ifndef LUT_RT_BUFFER_ALIGNMENT
#define LUT_RT_BUFFER_ALIGNMENT 64u
#endif

typedef enum {
    LUT_RT_OK = 0,
    LUT_RT_ERR_ARGUMENT = -1,
    LUT_RT_ERR_HEADER = -2,
    LUT_RT_ERR_SIZE = -3,
    LUT_RT_ERR_CRC = -4,
    LUT_RT_ERR_NATIVE = -5,
    LUT_RT_ERR_NO_TABLE = -6,
    LUT_RT_ERR_BUSY = -7,
    LUT_RT_ERR_OPCODE = -8,
    LUT_RT_ERR_DISABLED = -9,
    LUT_RT_ERR_IO = -10
} lut_rt_result_t;

/* Partial strength uses one native table shared by the selected profiles.
 * Match the upload's grid, channel order and pixel format. Keep the native
 * source outside the runtime buffers and stable through blending.
 * Pass NULL and zero length to clear the binding for future commits. */
lut_rt_result_t lut_rt_bind_native(const void *table, size_t len,
                                 uint8_t grid_size, uint8_t pixel_fmt);

/* packet is one complete little-endian v1 header and payload, stable for the
 * call. RGB12_PAD16 uses bits 0..11 in each 16-bit channel, RGB10_PACKED uses
 * three 10-bit channels in bits 0..29 of each word, and RGB16 uses all 16
 * bits per channel. CRC32 covers the wire payload including padding bits.
 * profile_mask uses bit N for profile N (0..31). Control calls may return
 * LUT_RT_ERR_BUSY while another control operation is in progress. */
lut_rt_result_t lut_rt_upload(const void *packet, size_t len,
                             uint32_t profile_mask, uint32_t strength_permille);
lut_rt_result_t lut_rt_commit_staged(void);
lut_rt_result_t lut_rt_bypass(void);
lut_rt_result_t lut_rt_enable(void);

/* The platform keeps returned pointers valid through their last frame use by
 * draining retired readers in hal_trigger_isp_refresh(). */
const void *lut_rt_resolve_table(uint32_t profile_id, const void *default_table);

/* commit_counter counts resolves, reload_counter counts published uploads.
 * active_profile_id is UINT32_MAX until the first resolve. The CRC identifies
 * the last committed upload, and target_buf_addr is zero for native output. */
void lut_rt_get_status(lut_status_resp_t *status);

#endif
