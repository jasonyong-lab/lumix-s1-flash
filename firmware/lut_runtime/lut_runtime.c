#include "lut_runtime.h"
#define LUT_RT_HAL_STRONG
#include "platform_hal.h"

#include <stdatomic.h>

enum { RGB12_PAD16, RGB10_PACKED, RGB16 };
enum { WIRE_FLAGS = LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW | LUT_FLAG_BYPASS };

_Static_assert(sizeof(lut_wire_hdr_t) == 32, "v1 LUT header size");
_Static_assert(sizeof(lut_status_resp_t) == 64, "v1 LUT status size");
_Static_assert(ATOMIC_POINTER_LOCK_FREE == 2, "lock-free LUT publication required");
_Static_assert(LUT_RT_MAX_TABLE_BYTES > 0, "positive LUT capacity required");
_Static_assert(LUT_RT_BUFFER_ALIGNMENT > 0 &&
               (LUT_RT_BUFFER_ALIGNMENT & (LUT_RT_BUFFER_ALIGNMENT - 1u)) == 0,
               "LUT alignment must be a power of two");

typedef struct {
    size_t size;
    uint32_t crc;
    uint32_t mask;
    uint32_t flags;
    uint16_t strength;
    uint8_t grid;
    uint8_t format;
} lut_upload_t;

_Alignas(LUT_RT_BUFFER_ALIGNMENT) static uint8_t buf_staging[LUT_RT_MAX_TABLE_BYTES];
_Alignas(LUT_RT_BUFFER_ALIGNMENT) static uint8_t buf_active[LUT_RT_MAX_TABLE_BYTES];
_Alignas(LUT_RT_BUFFER_ALIGNMENT) static uint8_t buf_blended[LUT_RT_MAX_TABLE_BYTES];

/* The physical buffers rotate. Keep the rendered table out of the next
 * staging and blend writes, even while bypass suppresses it. */
static uint8_t *staging = buf_staging;
static uint8_t *prepared;
static _Atomic(const uint8_t *) published;
static atomic_flag control = ATOMIC_FLAG_INIT;
static lut_upload_t pending;
static lut_upload_t committed;
static uint8_t enabled;
static uint8_t bypassed;
static const uint8_t *native_table;
static uint8_t native_grid;
static uint8_t native_format;
static uint32_t active_profile_id = UINT32_MAX;
static uint32_t commit_counter;
static uint32_t reload_counter;

static uint32_t read16(const uint8_t *data)
{
    return (uint32_t)data[0] | ((uint32_t)data[1] << 8);
}

static uint32_t read32(const uint8_t *data)
{
    return read16(data) | (read16(data + 2) << 16);
}

static void write16(uint8_t *data, uint32_t value)
{
    data[0] = (uint8_t)value;
    data[1] = (uint8_t)(value >> 8);
}

static void write32(uint8_t *data, uint32_t value)
{
    write16(data, value);
    write16(data + 2, value >> 16);
}

static void copy_bytes(uint8_t *dst, const uint8_t *src, size_t len)
{
    for (size_t i = 0; i < len; ++i)
        dst[i] = src[i];
}

static uint32_t crc32(const uint8_t *data, size_t len)
{
    uint32_t crc = UINT32_MAX;
    for (size_t i = 0; i < len; ++i) {
        crc ^= data[i];
        for (unsigned int bit = 0; bit < 8; ++bit)
            crc = (crc >> 1) ^ (0xedb88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}

static size_t table_size(uint8_t grid, uint8_t format)
{
    if ((grid != 17u && grid != 33u) || format > RGB16)
        return 0;
    return (size_t)grid * grid * grid * (format == RGB10_PACKED ? 4u : 6u);
}

static uint32_t mix(uint32_t native, uint32_t custom, uint32_t strength)
{
    return (native * (1000u - strength) + custom * strength + 500u) / 1000u;
}

static void blend(uint8_t *dst, const uint8_t *src, const lut_upload_t *upload)
{
    if (upload->format == RGB10_PACKED) {
        for (size_t i = 0; i < upload->size; i += 4) {
            const uint32_t n = read32(native_table + i);
            const uint32_t c = read32(src + i);
            uint32_t value = 0;
            for (unsigned int shift = 0; shift < 30; shift += 10)
                value |= mix((n >> shift) & 1023u, (c >> shift) & 1023u,
                             upload->strength) << shift;
            write32(dst + i, value);
        }
        return;
    }

    const uint32_t mask = upload->format == RGB12_PAD16 ? 4095u : 65535u;
    for (size_t i = 0; i < upload->size; i += 2)
        write16(dst + i, mix(read16(native_table + i) & mask,
                            read16(src + i) & mask, upload->strength));
}

static uint8_t *spare_buffer(const uint8_t *first, const uint8_t *second)
{
    if (buf_staging != first && buf_staging != second)
        return buf_staging;
    if (buf_active != first && buf_active != second)
        return buf_active;
    return buf_blended;
}

static int acquire_control(void)
{
    return !atomic_flag_test_and_set_explicit(&control, memory_order_acquire);
}

static lut_rt_result_t release_control(lut_rt_result_t result)
{
    atomic_flag_clear_explicit(&control, memory_order_release);
    return result;
}

static int needs_native(const lut_upload_t *upload)
{
    return upload->strength > 0u && upload->strength < 1000u;
}

static int has_native(const lut_upload_t *upload)
{
    return !needs_native(upload) ||
           (native_table && native_grid == upload->grid &&
            native_format == upload->format);
}

/* Called inside the HAL critical section with control held. */
static void publish(void)
{
    atomic_store_explicit(&published, enabled && !bypassed ? prepared : NULL,
                          memory_order_release);
}

static void commit_pending(void)
{
    uint8_t *next = NULL;
    if (needs_native(&pending)) {
        next = spare_buffer(staging, prepared);
        blend(next, staging, &pending);
    } else if (pending.strength == 1000u) {
        next = staging;
    }
    if (next)
        hal_dcache_clean(next, pending.size);

    hal_enter_critical();
    prepared = next;
    committed = pending;
    enabled = (pending.flags & LUT_FLAG_ENABLE) != 0u;
    bypassed |= (pending.flags & LUT_FLAG_BYPASS) != 0u;
    ++reload_counter;
    publish();
    hal_exit_critical();

    hal_trigger_isp_refresh();
    staging = spare_buffer(staging, prepared);
    pending.size = 0;
}

lut_rt_result_t lut_rt_bind_native(const void *table, size_t len,
                                 uint8_t grid_size, uint8_t pixel_fmt)
{
    if ((!table && len != 0u) ||
        (table && (len == 0u || len > LUT_RT_MAX_TABLE_BYTES ||
                   len != table_size(grid_size, pixel_fmt))))
        return LUT_RT_ERR_SIZE;
    if (!acquire_control())
        return LUT_RT_ERR_BUSY;
    if (table == buf_staging || table == buf_active || table == buf_blended)
        return release_control(LUT_RT_ERR_ARGUMENT);
    native_table = table;
    native_grid = grid_size;
    native_format = pixel_fmt;
    return release_control(LUT_RT_OK);
}

lut_rt_result_t lut_rt_upload(const void *packet, size_t len,
                             uint32_t profile_mask, uint32_t strength_permille)
{
    if (!packet || strength_permille > 1000u)
        return LUT_RT_ERR_ARGUMENT;
    if (len < sizeof(lut_wire_hdr_t))
        return LUT_RT_ERR_SIZE;

    const uint8_t *bytes = packet;
    if (read32(bytes + offsetof(lut_wire_hdr_t, magic)) != LUT_WIRE_MAGIC ||
        read16(bytes + offsetof(lut_wire_hdr_t, version)) != LUT_WIRE_VERSION)
        return LUT_RT_ERR_HEADER;

    const lut_upload_t upload = {
        .size = read32(bytes + offsetof(lut_wire_hdr_t, payload_size)),
        .crc = read32(bytes + offsetof(lut_wire_hdr_t, crc32)),
        .mask = profile_mask,
        .flags = read32(bytes + offsetof(lut_wire_hdr_t, flags)),
        .strength = (uint16_t)strength_permille,
        .grid = bytes[offsetof(lut_wire_hdr_t, grid_size)],
        .format = bytes[offsetof(lut_wire_hdr_t, pixel_fmt)]
    };
    if ((upload.flags & ~(uint32_t)WIRE_FLAGS) != 0u)
        return LUT_RT_ERR_HEADER;
    if (upload.size == 0u || upload.size > LUT_RT_MAX_TABLE_BYTES ||
        upload.size != table_size(upload.grid, upload.format) ||
        upload.size != len - sizeof(lut_wire_hdr_t))
        return LUT_RT_ERR_SIZE;

    if (!acquire_control())
        return LUT_RT_ERR_BUSY;
    const uint8_t *payload = bytes + sizeof(lut_wire_hdr_t);
    if (crc32(payload, upload.size) != upload.crc)
        return release_control(LUT_RT_ERR_CRC);
    if ((upload.flags & LUT_FLAG_COMMIT_NOW) && !has_native(&upload))
        return release_control(LUT_RT_ERR_NATIVE);

    copy_bytes(staging, payload, upload.size);
    pending = upload;
    if (pending.flags & LUT_FLAG_COMMIT_NOW)
        commit_pending();
    return release_control(LUT_RT_OK);
}

lut_rt_result_t lut_rt_commit_staged(void)
{
    if (!acquire_control())
        return LUT_RT_ERR_BUSY;
    if (pending.size == 0u)
        return release_control(LUT_RT_ERR_NO_TABLE);
    if (!has_native(&pending))
        return release_control(LUT_RT_ERR_NATIVE);
    commit_pending();
    return release_control(LUT_RT_OK);
}

static lut_rt_result_t set_bypass(int bypass)
{
    if (!acquire_control())
        return LUT_RT_ERR_BUSY;
    if (!bypass && committed.size == 0u)
        return release_control(LUT_RT_ERR_NO_TABLE);

    hal_enter_critical();
    bypassed = (uint8_t)bypass;
    if (!bypass)
        enabled = 1;
    publish();
    hal_exit_critical();

    hal_trigger_isp_refresh();
    return release_control(LUT_RT_OK);
}

lut_rt_result_t lut_rt_bypass(void)
{
    return set_bypass(1);
}

lut_rt_result_t lut_rt_enable(void)
{
    return set_bypass(0);
}

const void *lut_rt_resolve_table(uint32_t profile_id, const void *default_table)
{
    hal_enter_critical();
    ++commit_counter;
    active_profile_id = profile_id;
    const uint8_t *table = atomic_load_explicit(&published, memory_order_acquire);
    if (!table || profile_id >= 32u || !(committed.mask & (1u << profile_id)))
        table = default_table;
    hal_exit_critical();
    return table;
}

void lut_rt_get_status(lut_status_resp_t *status)
{
    if (!status)
        return;
    hal_enter_critical();
    status->magic = LUT_WIRE_MAGIC;
    status->active_profile_id = active_profile_id;
    status->active_lut_crc = committed.crc;
    status->commit_counter = commit_counter;
    status->reload_counter = reload_counter;
    status->strength_permille = committed.strength;
    status->state_flags = bypassed ? LUT_FLAG_BYPASS :
                          (enabled ? LUT_FLAG_ENABLE : 0u);
    status->target_buf_addr =
        (uint32_t)(uintptr_t)atomic_load_explicit(&published, memory_order_acquire);
    hal_exit_critical();
    for (size_t i = 0; i < sizeof(status->reserved); ++i)
        status->reserved[i] = 0;
}
