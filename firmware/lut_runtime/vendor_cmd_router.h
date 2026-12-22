#ifndef LUT_RUNTIME_VENDOR_CMD_ROUTER_H
#define LUT_RUNTIME_VENDOR_CMD_ROUTER_H

#include "lut_runtime.h"

#define LUT_DIAG_READ 0u
#define LUT_DIAG_WRITE 1u

/* params and response capacity are host-order. Wire data is little-endian.
 * On entry *tx_len is capacity, and on return it is bytes written.
 *
 * LUT_STATUS: no RX, returns lut_status_resp_t.
 * LUT_STREAM with RX: params = {profile_mask, strength_permille, 0}.
 * LUT_STREAM without RX: params = {0, 0, one LUT_FLAG_* control}. COMMIT_NOW
 * publishes the staged upload, BYPASS latches native output, ENABLE resumes
 * the last committed upload and clears bypass. Commands have no response body.
 * DIAG_MEM (opt-in): params = {address, length, direction}. Direction 0 reads
 * length bytes from the platform window into the data phase; direction 1
 * writes the data phase to the window. The window comes from the platform's
 * hal_diag_read/hal_diag_write; without them every request fails. */
lut_rt_result_t vendor_cmd_dispatch(uint16_t opcode, const uint32_t params[3],
                                    const uint8_t *rx_buf, size_t rx_len,
                                    uint8_t *tx_buf, size_t *tx_len);

#endif
