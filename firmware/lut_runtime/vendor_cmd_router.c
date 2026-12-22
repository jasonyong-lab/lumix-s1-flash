#include "vendor_cmd_router.h"
#include "platform_hal.h"

static void put16(uint8_t *out, uint16_t value)
{
    out[0] = (uint8_t)value;
    out[1] = (uint8_t)(value >> 8);
}

static void put32(uint8_t *out, uint32_t value)
{
    put16(out, (uint16_t)value);
    put16(out + 2, (uint16_t)(value >> 16));
}

static void write_status(uint8_t *out)
{
    lut_status_resp_t status;
    lut_rt_get_status(&status);

    put32(out + offsetof(lut_status_resp_t, magic), status.magic);
    put32(out + offsetof(lut_status_resp_t, active_profile_id), status.active_profile_id);
    put32(out + offsetof(lut_status_resp_t, active_lut_crc), status.active_lut_crc);
    put32(out + offsetof(lut_status_resp_t, commit_counter), status.commit_counter);
    put32(out + offsetof(lut_status_resp_t, reload_counter), status.reload_counter);
    put16(out + offsetof(lut_status_resp_t, strength_permille), status.strength_permille);
    put16(out + offsetof(lut_status_resp_t, state_flags), status.state_flags);
    put32(out + offsetof(lut_status_resp_t, target_buf_addr), status.target_buf_addr);
    for (size_t i = 0; i < sizeof(status.reserved); ++i)
        out[offsetof(lut_status_resp_t, reserved) + i] = status.reserved[i];
}

static lut_rt_result_t stream(const uint32_t params[3],
                              const uint8_t *rx, size_t len)
{
    if (!params)
        return LUT_RT_ERR_ARGUMENT;
    if (len != 0u) {
        if (params[2] != 0u)
            return LUT_RT_ERR_ARGUMENT;
        return lut_rt_upload(rx, len, params[0], params[1]);
    }
    if (params[0] != 0u || params[1] != 0u)
        return LUT_RT_ERR_ARGUMENT;

    switch (params[2]) {
    case LUT_FLAG_COMMIT_NOW:
        return lut_rt_commit_staged();
    case LUT_FLAG_BYPASS:
        return lut_rt_bypass();
    case LUT_FLAG_ENABLE:
        return lut_rt_enable();
    default:
        return LUT_RT_ERR_ARGUMENT;
    }
}

#if defined(ENABLE_DIAG_MEM) && ENABLE_DIAG_MEM
/* Raw platform memory window: params = {address, length, direction}.
 * Direction 0 reads into the data phase, direction 1 writes the data phase.
 * The weak HAL rejects requests until the platform glue maps the window. */
static lut_rt_result_t diag_mem(const uint32_t params[3],
                                const uint8_t *rx, size_t rx_len,
                                uint8_t *tx, size_t capacity, size_t *tx_len)
{
    if (!params || params[1] == 0u)
        return LUT_RT_ERR_ARGUMENT;
    const size_t count = params[1];

    if (params[2] == LUT_DIAG_READ) {
        if (rx_len != 0u || !tx)
            return LUT_RT_ERR_ARGUMENT;
        if (capacity < count)
            return LUT_RT_ERR_SIZE;
        if (hal_diag_read(params[0], tx, count) != 0)
            return LUT_RT_ERR_IO;
        *tx_len = count;
        return LUT_RT_OK;
    }
    if (params[2] == LUT_DIAG_WRITE) {
        if (!rx || rx_len != count)
            return LUT_RT_ERR_ARGUMENT;
        return hal_diag_write(params[0], rx, count) == 0 ? LUT_RT_OK
                                                         : LUT_RT_ERR_IO;
    }
    return LUT_RT_ERR_ARGUMENT;
}
#endif

lut_rt_result_t vendor_cmd_dispatch(uint16_t opcode, const uint32_t params[3],
                                    const uint8_t *rx_buf, size_t rx_len,
                                    uint8_t *tx_buf, size_t *tx_len)
{
    if (!tx_len)
        return LUT_RT_ERR_ARGUMENT;
    const size_t capacity = tx_buf ? *tx_len : 0u;
    *tx_len = 0;

    switch (opcode) {
    case PTP_OP_LUT_STATUS:
        if (rx_len != 0u)
            return LUT_RT_ERR_ARGUMENT;
        if (capacity < sizeof(lut_status_resp_t))
            return LUT_RT_ERR_SIZE;
        write_status(tx_buf);
        *tx_len = sizeof(lut_status_resp_t);
        return LUT_RT_OK;
    case PTP_OP_LUT_STREAM:
        return stream(params, rx_buf, rx_len);
    case PTP_OP_DIAG_MEM:
#if defined(ENABLE_DIAG_MEM) && ENABLE_DIAG_MEM
        return diag_mem(params, rx_buf, rx_len, tx_buf, capacity, tx_len);
#else
        return LUT_RT_ERR_DISABLED;
#endif
    default:
        return LUT_RT_ERR_OPCODE;
    }
}
