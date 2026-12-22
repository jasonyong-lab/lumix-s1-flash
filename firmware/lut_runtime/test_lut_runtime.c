#include "vendor_cmd_router.h"
#define LUT_RT_HAL_STRONG
#include "platform_hal.h"

#include <stdio.h>
#include <string.h>

#define CHECK(condition) do { \
    if (!(condition)) { \
        fprintf(stderr, "%s:%d: %s\n", __func__, __LINE__, #condition); \
        return 1; \
    } \
} while (0)

enum {
    PROFILE = 7,
    PROFILE_MASK = 1u << PROFILE,
    RGB12_PAD16 = 0,
    RGB10_PACKED = 1,
    RGB16 = 2,
    CELLS_17 = 17 * 17 * 17,
    SIZE_17 = CELLS_17 * 6,
    SIZE_33 = 33 * 33 * 33 * 6
};

static uint8_t wire[1 + sizeof(lut_wire_hdr_t) + SIZE_33 + 1];
static uint8_t *const packet = wire + 1;
static uint8_t *const payload = wire + 1 + sizeof(lut_wire_hdr_t);
static uint8_t native[SIZE_17];
static uint8_t other_native[SIZE_17];
static size_t packet_len;
static unsigned int cleans;
static unsigned int refreshes;
static unsigned int critical_depth;
static const void *cleaned;
static size_t cleaned_len;
static int hook_error;
static uint8_t diag_map[64];
static unsigned int diag_calls;
static const uint8_t *old_frame;
static uint8_t old_byte;
static uint8_t new_byte;

static void put16(uint8_t *dst, unsigned int value)
{
    dst[0] = (uint8_t)value;
    dst[1] = (uint8_t)(value >> 8);
}

static void put32(uint8_t *dst, uint32_t value)
{
    put16(dst, value);
    put16(dst + 2, value >> 16);
}

static uint32_t get32(const uint8_t *src)
{
    return (uint32_t)src[0] | ((uint32_t)src[1] << 8) |
           ((uint32_t)src[2] << 16) | ((uint32_t)src[3] << 24);
}

static uint32_t reference_crc(const uint8_t *src, size_t len)
{
    uint32_t crc = UINT32_MAX;
    for (size_t i = 0; i < len; ++i) {
        for (unsigned int bit = 0; bit < 8; ++bit) {
            unsigned int feedback = (crc ^ (src[i] >> bit)) & 1u;
            crc >>= 1;
            if (feedback)
                crc ^= 0xedb88320u;
        }
    }
    return crc ^ UINT32_MAX;
}

static lut_rt_result_t upload(uint32_t mask, uint32_t strength)
{
    const uint32_t params[3] = {mask, strength, 0};
    size_t tx_len = 0;
    return vendor_cmd_dispatch(PTP_OP_LUT_STREAM, params, packet, packet_len,
                               NULL, &tx_len);
}

static lut_rt_result_t send_control(uint32_t flag)
{
    const uint32_t params[3] = {0, 0, flag};
    size_t tx_len = 0;
    return vendor_cmd_dispatch(PTP_OP_LUT_STREAM, params, NULL, 0, NULL, &tx_len);
}

static void finalize_crc(void)
{
    put32(packet + 12, reference_crc(payload, packet_len - sizeof(lut_wire_hdr_t)));
}

static void make_packet(uint8_t grid, uint8_t format, uint32_t flags, uint8_t fill)
{
    const size_t size = (size_t)grid * grid * grid * (format == RGB10_PACKED ? 4u : 6u);
    memset(packet, 0, sizeof(lut_wire_hdr_t));
    put32(packet, LUT_WIRE_MAGIC);
    put16(packet + 4, LUT_WIRE_VERSION);
    packet[6] = grid;
    packet[7] = format;
    put32(packet + 8, (uint32_t)size);
    put32(packet + 16, flags);
    memset(payload, fill, size);
    packet_len = sizeof(lut_wire_hdr_t) + size;
    finalize_crc();
}

static int uniform(const uint8_t *bytes, size_t len, uint8_t expected)
{
    for (size_t i = 0; i < len; ++i)
        if (bytes[i] != expected)
            return 0;
    return 1;
}

static const uint8_t *resolve(void)
{
    return lut_rt_resolve_table(PROFILE, native);
}

void hal_dcache_clean(const void *addr, size_t len)
{
    ++cleans;
    cleaned = addr;
    cleaned_len = len;
    if (critical_depth != 0 || (uintptr_t)addr % LUT_RT_BUFFER_ALIGNMENT != 0)
        hook_error = 1;
    if (old_frame &&
        (resolve() != old_frame || len != SIZE_17 ||
         !uniform(old_frame, len, old_byte) || !uniform(addr, len, new_byte)))
        hook_error = 1;
}

void hal_trigger_isp_refresh(void)
{
    ++refreshes;
    if (critical_depth != 0)
        hook_error = 1;
    if (old_frame) {
        const uint8_t *next = resolve();
        if (next == old_frame || next != cleaned ||
            !uniform(old_frame, SIZE_17, old_byte) ||
            !uniform(next, SIZE_17, new_byte) ||
            lut_rt_bypass() != LUT_RT_ERR_BUSY)
            hook_error = 1;
        old_frame = NULL;
    }
}

void hal_enter_critical(void)
{
    if (critical_depth++ != 0)
        hook_error = 1;
}

void hal_exit_critical(void)
{
    if (critical_depth != 1)
        hook_error = 1;
    --critical_depth;
}

int hal_diag_read(uint32_t addr, void *out, size_t len)
{
    ++diag_calls;
    if (addr > sizeof(diag_map) || len > sizeof(diag_map) - addr)
        return -1;
    memcpy(out, diag_map + addr, len);
    return 0;
}

int hal_diag_write(uint32_t addr, const void *in, size_t len)
{
    ++diag_calls;
    if (addr > sizeof(diag_map) || len > sizeof(diag_map) - addr)
        return -1;
    memcpy(diag_map + addr, in, len);
    return 0;
}

static int initial_status(void)
{
    lut_status_resp_t status;
    lut_rt_get_status(&status);
    CHECK(status.magic == LUT_WIRE_MAGIC);
    CHECK(status.active_profile_id == UINT32_MAX);
    CHECK(status.commit_counter == 0 && status.reload_counter == 0);
    CHECK(status.state_flags == 0 && status.target_buf_addr == 0);
    CHECK(send_control(LUT_FLAG_ENABLE) == LUT_RT_ERR_NO_TABLE);
    CHECK(send_control(LUT_FLAG_COMMIT_NOW) == LUT_RT_ERR_NO_TABLE);
    CHECK(resolve() == native);
    lut_rt_get_status(&status);
    CHECK(status.active_profile_id == PROFILE && status.commit_counter == 1);
    return 0;
}

static int atomic_double_buffer(void)
{
    memset(native, 0, sizeof(native));
    CHECK(lut_rt_bind_native(native, sizeof(native), 17, RGB16) == LUT_RT_OK);

    make_packet(17, RGB16, LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW, 0x4a);
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_OK);
    const uint8_t *first = resolve();
    CHECK(first == cleaned && first != native && cleaned_len == SIZE_17);
    CHECK(uniform(first, SIZE_17, 0x4a));

    unsigned int before_clean = cleans;
    unsigned int before_refresh = refreshes;
    make_packet(17, RGB16, LUT_FLAG_ENABLE, 0x80);
    CHECK(upload(PROFILE_MASK, 500) == LUT_RT_OK);
    CHECK(resolve() == first && uniform(first, SIZE_17, 0x4a));
    CHECK(cleans == before_clean && refreshes == before_refresh);

    old_frame = first;
    old_byte = 0x4a;
    new_byte = 0x40;
    CHECK(send_control(LUT_FLAG_COMMIT_NOW) == LUT_RT_OK);
    CHECK(old_frame == NULL && hook_error == 0);
    CHECK(cleans == before_clean + 1 && refreshes == before_refresh + 1);
    const uint8_t *blended = resolve();
    CHECK(blended != first && uniform(blended, SIZE_17, 0x40));
    CHECK(lut_rt_resolve_table(PROFILE, other_native) == blended);

    for (unsigned int i = 0; i < 4; ++i) {
        const uint8_t sample = (uint8_t)(0x82 + 2 * i);
        old_frame = resolve();
        old_byte = (uint8_t)(0x40 + i);
        new_byte = (uint8_t)(sample / 2);
        make_packet(17, RGB16, LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW, sample);
        CHECK(upload(PROFILE_MASK, 500) == LUT_RT_OK);
        CHECK(old_frame == NULL && hook_error == 0);
        CHECK(uniform(resolve(), SIZE_17, new_byte));
    }

    old_frame = resolve();
    old_byte = 0x44;
    new_byte = 0x3b;
    make_packet(17, RGB16, LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW, new_byte);
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_OK);
    CHECK(old_frame == NULL && hook_error == 0);
    CHECK(uniform(resolve(), SIZE_17, new_byte));
    return 0;
}

static int crc_rollback(void)
{
    CHECK(reference_crc((const uint8_t *)"123456789", 9) == 0xcbf43926u);
    const uint8_t *active = resolve();
    lut_status_resp_t before, after;
    lut_rt_get_status(&before);
    const unsigned int before_clean = cleans;
    const unsigned int before_refresh = refreshes;

    make_packet(17, RGB16, LUT_FLAG_ENABLE, 0x55);
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_OK);
    make_packet(17, RGB16, LUT_FLAG_BYPASS | LUT_FLAG_COMMIT_NOW, 0xa5);
    payload[SIZE_17 - 1] ^= 1;
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_ERR_CRC);
    lut_rt_get_status(&after);
    CHECK(memcmp(&before, &after, sizeof(before)) == 0);
    CHECK(cleans == before_clean && refreshes == before_refresh);
    CHECK(resolve() == active && uniform(active, SIZE_17, 0x3b));
    CHECK(send_control(LUT_FLAG_COMMIT_NOW) == LUT_RT_OK);
    CHECK(uniform(resolve(), SIZE_17, 0x55));
    return 0;
}

static int malformed_packet(void)
{
    lut_status_resp_t before, after;
    lut_rt_get_status(&before);
    make_packet(17, RGB16, LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW, 0x11);
    packet[0] ^= 1;
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_ERR_HEADER);
    packet[0] ^= 1;
    packet[4] = 2;
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_ERR_HEADER);
    packet[4] = 1;
    packet[6] = 19;
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_ERR_SIZE);
    packet[6] = 17;
    packet[7] = 3;
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_ERR_SIZE);
    packet[7] = RGB16;
    packet[19] = 1;
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_ERR_HEADER);
    packet[19] = 0;
    ++packet_len;
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_ERR_SIZE);
    packet_len -= 2;
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_ERR_SIZE);
    ++packet_len;
    put32(packet + 8, UINT32_MAX);
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_ERR_SIZE);
    CHECK(lut_rt_upload(packet, 31, PROFILE_MASK, 1000) == LUT_RT_ERR_SIZE);
    CHECK(lut_rt_upload(NULL, packet_len, PROFILE_MASK, 1000) == LUT_RT_ERR_ARGUMENT);
    CHECK(upload(PROFILE_MASK, UINT32_MAX) == LUT_RT_ERR_ARGUMENT);
    lut_rt_get_status(&after);
    CHECK(memcmp(&before, &after, sizeof(before)) == 0);
    return 0;
}

static int strength_endpoints(void)
{
    make_packet(17, RGB16, LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW, 0xf1);
    const unsigned int before_clean = cleans;
    CHECK(upload(PROFILE_MASK, 0) == LUT_RT_OK);
    CHECK(resolve() == native && cleans == before_clean);
    CHECK(lut_rt_resolve_table(PROFILE, NULL) == NULL);
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_OK);
    CHECK(resolve() == cleaned && cleans == before_clean + 1);
    CHECK(memcmp(resolve(), payload, SIZE_17) == 0);
    return 0;
}

static int strength_rgb16(void)
{
    const uint16_t n[3] = {65535, 1, 12000};
    const uint16_t c[3] = {65535, 2, 50000};
    const uint16_t expected[3] = {65535, 2, 31000};
    make_packet(17, RGB16, LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW, 0);
    for (size_t i = 0; i < SIZE_17; i += 2) {
        put16(native + i, n[(i / 2) % 3]);
        put16(payload + i, c[(i / 2) % 3]);
    }
    finalize_crc();
    CHECK(upload(PROFILE_MASK, 500) == LUT_RT_OK);
    const uint8_t *actual = resolve();
    CHECK(actual != native);
    for (size_t i = 0; i < SIZE_17; i += 2) {
        uint8_t encoded[2];
        put16(encoded, expected[(i / 2) % 3]);
        CHECK(memcmp(actual + i, encoded, sizeof(encoded)) == 0);
    }
    return 0;
}

static int strength_rgb12(void)
{
    memset(native, 0xff, sizeof(native));
    make_packet(17, RGB12_PAD16, LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW, 0xf0);
    CHECK(lut_rt_bind_native(native, sizeof(native), 17, RGB12_PAD16) == LUT_RT_OK);
    CHECK(upload(PROFILE_MASK, 333) == LUT_RT_OK);
    const uint8_t *actual = resolve();
    CHECK(actual != native);
    for (size_t i = 0; i < SIZE_17; i += 2)
        CHECK(actual[i] == 0xfbu && actual[i + 1] == 0x0au); /* 2811 */
    return 0;
}

static int strength_rgb10(void)
{
    const uint32_t n = 1023u | (25u << 10) | (1u << 20) | (3u << 30);
    const uint32_t c = 0u | (125u << 10) | (3u << 20) | (2u << 30);
    const uint32_t expected = 767u | (50u << 10) | (2u << 20);
    make_packet(17, RGB10_PACKED, LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW, 0);
    for (size_t i = 0; i < CELLS_17 * 4u; i += 4) {
        put32(native + i, n);
        put32(payload + i, c);
    }
    finalize_crc();
    CHECK(lut_rt_bind_native(native, CELLS_17 * 4u, 17, RGB10_PACKED) == LUT_RT_OK);
    CHECK(upload(PROFILE_MASK, 250) == LUT_RT_OK);
    const uint8_t *actual = resolve();
    CHECK(actual != native);
    for (size_t i = 0; i < CELLS_17 * 4u; i += 4)
        CHECK(get32(actual + i) == expected);
    return 0;
}

static int native_binding_retry(void)
{
    lut_status_resp_t before, after;
    lut_rt_get_status(&before);
    make_packet(17, RGB16, LUT_FLAG_ENABLE, 0x12);
    CHECK(upload(PROFILE_MASK, 500) == LUT_RT_OK);
    CHECK(send_control(LUT_FLAG_COMMIT_NOW) == LUT_RT_ERR_NATIVE);
    put32(packet + 16, LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW);
    CHECK(upload(PROFILE_MASK, 500) == LUT_RT_ERR_NATIVE);
    lut_rt_get_status(&after);
    CHECK(memcmp(&before, &after, sizeof(before)) == 0);
    CHECK(lut_rt_bind_native(native, sizeof(native) - 1, 17, RGB16) == LUT_RT_ERR_SIZE);
    CHECK(lut_rt_bind_native(native, sizeof(native), 17, RGB16) == LUT_RT_OK);
    CHECK(send_control(LUT_FLAG_COMMIT_NOW) == LUT_RT_OK);
    CHECK(resolve() != native);
    CHECK(lut_rt_bind_native(NULL, 0, 0, 0) == LUT_RT_OK);
    CHECK(resolve() != native);
    return 0;
}

static int reload_and_profile_mask(void)
{
    lut_status_resp_t before, after;
    lut_rt_get_status(&before);
    for (unsigned int i = 1; i <= 4; ++i) {
        make_packet(17, RGB16, LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW, (uint8_t)i);
        CHECK(upload(PROFILE_MASK | (UINT32_C(1) << 31), 1000) == LUT_RT_OK);
        const uint8_t *table = resolve();
        CHECK(table != native && uniform(table, SIZE_17, (uint8_t)i));
        CHECK(lut_rt_resolve_table(31, native) == table);
        CHECK(lut_rt_resolve_table(32, native) == native);
        CHECK(lut_rt_resolve_table(3, native) == native);
    }
    lut_rt_get_status(&after);
    CHECK(after.reload_counter == before.reload_counter + 4);
    CHECK(after.commit_counter == before.commit_counter + 16);
    CHECK(after.active_profile_id == 3 && after.state_flags == LUT_FLAG_ENABLE);
    CHECK(after.active_lut_crc == get32(packet + 12));
    return 0;
}

static int emergency_bypass(void)
{
    const uint8_t *active = resolve();
    const unsigned int before_clean = cleans;
    const unsigned int before_refresh = refreshes;
    lut_status_resp_t status;
    lut_rt_get_status(&status);
    const uint32_t before_reload = status.reload_counter;

    CHECK(send_control(LUT_FLAG_BYPASS) == LUT_RT_OK);
    CHECK(resolve() == native);
    lut_rt_get_status(&status);
    CHECK(status.state_flags == LUT_FLAG_BYPASS && status.target_buf_addr == 0);
    CHECK(send_control(LUT_FLAG_ENABLE) == LUT_RT_OK);
    CHECK(resolve() == active);
    CHECK(refreshes == before_refresh + 2 && cleans == before_clean);
    lut_rt_get_status(&status);
    CHECK(status.reload_counter == before_reload);

    make_packet(17, RGB16, LUT_FLAG_COMMIT_NOW | LUT_FLAG_BYPASS, 0x61);
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_OK);
    CHECK(resolve() == native);
    make_packet(17, RGB16, LUT_FLAG_COMMIT_NOW | LUT_FLAG_ENABLE, 0x62);
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_OK);
    CHECK(resolve() == native); /* bypass remains latched across reloads */
    CHECK(send_control(LUT_FLAG_ENABLE) == LUT_RT_OK);
    CHECK(uniform(resolve(), SIZE_17, 0x62));

    make_packet(17, RGB16, LUT_FLAG_COMMIT_NOW, 0x63);
    CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_OK);
    CHECK(resolve() == native);
    lut_rt_get_status(&status);
    CHECK(status.state_flags == 0);
    CHECK(send_control(LUT_FLAG_ENABLE) == LUT_RT_OK);
    CHECK(uniform(resolve(), SIZE_17, 0x63));
    return 0;
}

static int largest_grid(void)
{
    make_packet(33, RGB16, LUT_FLAG_COMMIT_NOW | LUT_FLAG_ENABLE, 0x69);
    if (LUT_RT_MAX_TABLE_BYTES < SIZE_33) {
        CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_ERR_SIZE);
    } else {
        CHECK(upload(PROFILE_MASK, 1000) == LUT_RT_OK);
        CHECK(cleaned_len == SIZE_33);
        CHECK(uniform(resolve(), SIZE_33, 0x69));
    }
    return 0;
}

static int status_and_router_errors(void)
{
    uint8_t response[sizeof(lut_status_resp_t) + 2];
    memset(response, 0xa5, sizeof(response));
    const void *table = resolve();
    lut_status_resp_t status;
    lut_rt_get_status(&status);
    size_t len = sizeof(lut_status_resp_t) - 1;
    CHECK(vendor_cmd_dispatch(PTP_OP_LUT_STATUS, NULL, NULL, 0, response + 1, &len)
          == LUT_RT_ERR_SIZE);
    CHECK(len == 0 && uniform(response, sizeof(response), 0xa5));
    len = sizeof(lut_status_resp_t);
    CHECK(vendor_cmd_dispatch(PTP_OP_LUT_STATUS, NULL, NULL, 0, response + 1, &len)
          == LUT_RT_OK);
    CHECK(len == 64 && response[0] == 0xa5 && response[65] == 0xa5);
    CHECK(memcmp(response + 1, "1LUT", 4) == 0);
    CHECK(get32(response + 5) == PROFILE);
    CHECK(get32(response + 9) == status.active_lut_crc);
    CHECK(get32(response + 13) == status.commit_counter);
    CHECK(get32(response + 17) == status.reload_counter);
    CHECK(get32(response + 21) == (1000u | (LUT_FLAG_ENABLE << 16)));
    CHECK(get32(response + 25) == (uint32_t)(uintptr_t)table);
    CHECK(uniform(response + 29, 36, 0));

    CHECK(vendor_cmd_dispatch(0xffff, NULL, NULL, 0, NULL, &len) == LUT_RT_ERR_OPCODE);
    CHECK(vendor_cmd_dispatch(PTP_OP_LUT_STATUS, NULL, packet, 1, NULL, &len)
          == LUT_RT_ERR_ARGUMENT);
    CHECK(vendor_cmd_dispatch(PTP_OP_LUT_STATUS, NULL, NULL, 0, NULL, NULL)
          == LUT_RT_ERR_ARGUMENT);
    CHECK(vendor_cmd_dispatch(PTP_OP_LUT_STREAM, NULL, NULL, 0, NULL, &len)
          == LUT_RT_ERR_ARGUMENT);
    CHECK(send_control(LUT_FLAG_ENABLE | LUT_FLAG_BYPASS) == LUT_RT_ERR_ARGUMENT);
    const uint32_t bad_params[3] = {PROFILE_MASK, 1000, LUT_FLAG_BYPASS};
    CHECK(vendor_cmd_dispatch(PTP_OP_LUT_STREAM, bad_params, packet, packet_len,
                              NULL, &len) == LUT_RT_ERR_ARGUMENT);
    return 0;
}

static int diagnostic_gate(void)
{
    uint32_t params[3] = {4, 12, 0};
    uint8_t response[12];
    size_t len = sizeof(response);
    for (size_t i = 0; i < sizeof(diag_map); ++i)
        diag_map[i] = (uint8_t)(i * 3u);
#if defined(ENABLE_DIAG_MEM) && ENABLE_DIAG_MEM
    CHECK(vendor_cmd_dispatch(PTP_OP_DIAG_MEM, params, NULL, 0, response, &len)
          == LUT_RT_OK);
    CHECK(len == sizeof(response) && memcmp(response, diag_map + 4, len) == 0);
    params[0] = 60; /* 60 + 12 lies past the 64-byte platform window */
    len = sizeof(response);
    CHECK(vendor_cmd_dispatch(PTP_OP_DIAG_MEM, params, NULL, 0, response, &len)
          == LUT_RT_ERR_IO && len == 0);
    params[0] = 0;
    len = sizeof(response) - 1;
    CHECK(vendor_cmd_dispatch(PTP_OP_DIAG_MEM, params, NULL, 0, response, &len)
          == LUT_RT_ERR_SIZE && len == 0);
    static const uint8_t written[6] = {0xde, 0xad, 0xbe, 0xef, 0x11, 0x22};
    params[0] = 8;
    params[1] = (uint32_t)sizeof(written);
    params[2] = LUT_DIAG_WRITE;
    CHECK(vendor_cmd_dispatch(PTP_OP_DIAG_MEM, params, written,
                              sizeof(written), NULL, &len) == LUT_RT_OK && len == 0);
    CHECK(memcmp(diag_map + 8, written, sizeof(written)) == 0);
    params[0] = 62;
    CHECK(vendor_cmd_dispatch(PTP_OP_DIAG_MEM, params, written,
                              sizeof(written), NULL, &len) == LUT_RT_ERR_IO);
    params[0] = 8;
    CHECK(vendor_cmd_dispatch(PTP_OP_DIAG_MEM, params, written, 1, NULL, &len)
          == LUT_RT_ERR_ARGUMENT);
    params[2] = 2;
    CHECK(vendor_cmd_dispatch(PTP_OP_DIAG_MEM, params, written,
                              sizeof(written), NULL, &len) == LUT_RT_ERR_ARGUMENT);
    params[1] = 0;
    params[2] = LUT_DIAG_READ;
    CHECK(vendor_cmd_dispatch(PTP_OP_DIAG_MEM, params, NULL, 0, response, &len)
          == LUT_RT_ERR_ARGUMENT);
    CHECK(diag_calls >= 3);
#else
    CHECK(vendor_cmd_dispatch(PTP_OP_DIAG_MEM, params, NULL, 0, response, &len)
          == LUT_RT_ERR_DISABLED && len == 0);
#endif
    CHECK(hook_error == 0 && critical_depth == 0);
    return 0;
}

#define TEST(function) {#function, function}

int main(void)
{
    const struct { const char *name; int (*run)(void); } tests[] = {
        TEST(initial_status), TEST(atomic_double_buffer), TEST(crc_rollback),
        TEST(malformed_packet), TEST(strength_endpoints), TEST(strength_rgb16),
        TEST(strength_rgb12), TEST(strength_rgb10), TEST(native_binding_retry),
        TEST(reload_and_profile_mask), TEST(emergency_bypass), TEST(largest_grid),
        TEST(status_and_router_errors), TEST(diagnostic_gate)
    };
    unsigned int passed = 0;
    unsigned int failed = 0;
    for (size_t i = 0; i < sizeof(tests) / sizeof(tests[0]); ++i) {
        if (tests[i].run() != 0) {
            ++failed;
            printf("FAIL %s\n", tests[i].name);
        } else {
            ++passed;
            printf("PASS %s\n", tests[i].name);
        }
    }
    printf("%u passed, %u failed\n", passed, failed);
    return failed != 0;
}
