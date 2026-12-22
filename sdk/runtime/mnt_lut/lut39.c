/* DC-S1 (MC892 V2.40) Hardened Resident LUT Payload.
 *
 * Hardware-verified on retail DC-S1 V2.40 (Standard PhotoStyle live view):
 *   1. Cold hook at 0x01C52600 (5.7 KiB away from hot 0x01C53C6A I-Cache line).
 *   2. Self-contained Stage-1 + SMP ICIALLUIS/BPIALLIS broadcast.
 *   3. D-Cache Clean to PoU (0x005B767D) after ping-pong slot writes/restores.
 *   4. sub=0x07 (UNHOOK_SELF) atomically shuts down, restores 0x01C52600,
 *      and runs SMP I-Cache sync.
 *   5. 0x0056C3AE is void (early-return branch leaves 0x0282348C in r0).
 */
#include "lut39.h"

#define CTX_MAGIC          0x4C555439u /* "9TUL" */
#define LUT39_BYPASS_TYPE  0u          /* Type 0: 3 clean off frames */
#define LUT39_APPLY_FORCE  0u          /* force=0 activates across all channels */

typedef void (*lut_set_fn)(uint32_t output, uint32_t type, uint32_t slot_id, uint32_t force);
typedef int (*gate_fn)(uint32_t mode);
typedef int (*cache_clean_fn)(uint32_t va, uint32_t unused, uint32_t len);
typedef int (*reply16_fn)(uint32_t buf, uint32_t cls, uint32_t r2, uint32_t kind,
                          uint32_t plen, const void *pptr);

struct snap_region {
    uint32_t va;
    uint32_t len;
    uint32_t off;
};

#define SNAP_ARENA_BYTES 0x274u
#define CTX_ADDR         0x00E04000u
#define FRAME_ADDR       0x0562A36Cu
#define STATE_ADDR       0x0562A2CCu
#define STAGE_S1L        0x00E06000u
#define REPLY_SEQ_ADDR   0x00E04050u

#define g_ctx ((struct lut39_ctx *)(uintptr_t)CTX_ADDR)
static uint8_t g_slot_snap[2][S1L1_LV_BYTES];
static uint8_t g_reg_snap[SNAP_ARENA_BYTES];

static const struct snap_region g_regions[] = {
    { REG_STATE_A, 0x28u,  0x000u },
    { REG_CAP,     0x40u,  0x028u },
    { REG_STATE_B, 0x18u,  0x068u },
    { REG_GATE,    0x1E0u, 0x080u },
    { REG_SLOTCTL, 0x14u,  0x260u },
};

#define N_REGIONS (sizeof(g_regions) / sizeof(g_regions[0]))

static void dsb_sy(void)
{
    __asm__ volatile ("dsb sy" ::: "memory");
}

static void dcache_clean(uint32_t va, uint32_t len)
{
    cache_clean_fn fn = (cache_clean_fn)(uintptr_t)(CACHE_CLEAN_RANGE | 1u);
    (void)fn(va, 0u, len);
    dsb_sy();
}

static void icache_sync_smp(uint32_t va, uint32_t len)
{
    dcache_clean(va, len);
    __asm__ volatile (
        "movs r0, #0\n\t"
        "mcr  p15, 0, r0, c7, c1, 0\n\t"
        "mcr  p15, 0, r0, c7, c1, 6\n\t"
        "dsb  sy\n\t"
        "isb\n\t"
        ::: "r0", "memory"
    );
}

static void copy_bytes(volatile uint8_t *dst, const volatile uint8_t *src, uint32_t n)
{
    for (uint32_t i = 0; i < n; ++i) {
        dst[i] = src[i];
    }
}

static uint32_t rd16(const volatile uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8);
}

static uint32_t rd32(const volatile uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}

static uint32_t crc32_ieee(const volatile uint8_t *p, uint32_t n)
{
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t i = 0; i < n; ++i) {
        crc ^= (uint32_t)p[i];
        for (uint32_t bit = 0; bit < 8u; ++bit) {
            crc = (crc >> 1) ^ ((crc & 1u) ? 0xEDB88320u : 0u);
        }
    }
    return ~crc;
}

static void retail_lut_set(uint32_t output, uint32_t type, uint32_t slot_id, uint32_t force)
{
    lut_set_fn fn = (lut_set_fn)(uintptr_t)(LUT_SET_ENTRY | 1u);
    fn(output, type, slot_id, force);
}

static int retail_gate_recompute(uint32_t mode)
{
    gate_fn fn = (gate_fn)(uintptr_t)(GATE_RECOMPUTE | 1u);
    return fn(mode);
}

static uint32_t slot_addr(uint32_t slot_id)
{
    return (slot_id == 2u) ? SLOT_ID2 : SLOT_ID1;
}

static void gate_arm(void)
{
    for (uint32_t mode = 0; mode < 3u; ++mode) {
        volatile uint8_t *cap = (volatile uint8_t *)(uintptr_t)(REG_CAP + mode * 15u + 6u);
        if (*cap == 0u) {
            *cap = 0xFFu;
        }
    }
    for (uint32_t mode = 0; mode < 3u; ++mode) {
        volatile uint8_t *rec = (volatile uint8_t *)(uintptr_t)(REG_GATE + mode * 0xA0u);
        *(volatile uint8_t *)(uintptr_t)(rec + 8u) = 1u;
        *(volatile uint8_t *)(uintptr_t)(rec + 0x50u + 8u) = 1u;
        *(volatile uint32_t *)(uintptr_t)(REG_STATE_B + mode * 8u) = 1u;
        *(volatile uint32_t *)(uintptr_t)(REG_STATE_B + mode * 8u + 4u) = 1u;
    }
}

static void zero_ctx(void)
{
    volatile uint32_t *word = (volatile uint32_t *)(uintptr_t)CTX_ADDR;
    for (uint32_t i = 0; i < (uint32_t)(sizeof(struct lut39_ctx) / 4u); ++i) {
        word[i] = 0u;
    }
}

static void snapshot_take(void)
{
    copy_bytes(g_slot_snap[0], (const volatile uint8_t *)(uintptr_t)SLOT_ID1, S1L1_LV_BYTES);
    copy_bytes(g_slot_snap[1], (const volatile uint8_t *)(uintptr_t)SLOT_ID2, S1L1_LV_BYTES);
    for (uint32_t i = 0; i < (uint32_t)N_REGIONS; ++i) {
        copy_bytes(g_reg_snap + g_regions[i].off,
                   (const volatile uint8_t *)(uintptr_t)g_regions[i].va,
                   g_regions[i].len);
    }
}

static void snapshot_restore(void)
{
    copy_bytes((volatile uint8_t *)(uintptr_t)SLOT_ID1, g_slot_snap[0], S1L1_LV_BYTES);
    copy_bytes((volatile uint8_t *)(uintptr_t)SLOT_ID2, g_slot_snap[1], S1L1_LV_BYTES);
    dcache_clean(SLOT_ID1, S1L1_LV_BYTES);
    dcache_clean(SLOT_ID2, S1L1_LV_BYTES);
    for (uint32_t i = 0; i < (uint32_t)N_REGIONS; ++i) {
        copy_bytes((volatile uint8_t *)(uintptr_t)g_regions[i].va,
                   g_reg_snap + g_regions[i].off,
                   g_regions[i].len);
    }
}

static uint32_t bytes_equal(const volatile uint8_t *a, const volatile uint8_t *b, uint32_t n)
{
    for (uint32_t i = 0; i < n; ++i) {
        if (a[i] != b[i]) {
            return 0u;
        }
    }
    return 1u;
}

static uint32_t snapshot_verify(void)
{
    uint32_t ok = 1u;
    ok &= bytes_equal((const volatile uint8_t *)(uintptr_t)SLOT_ID1, g_slot_snap[0],
                      S1L1_LV_BYTES);
    ok &= bytes_equal((const volatile uint8_t *)(uintptr_t)SLOT_ID2, g_slot_snap[1],
                      S1L1_LV_BYTES);
    for (uint32_t i = 0; i < (uint32_t)N_REGIONS; ++i) {
        ok &= bytes_equal((const volatile uint8_t *)(uintptr_t)g_regions[i].va,
                          g_reg_snap + g_regions[i].off, g_regions[i].len);
    }
    return ok;
}

static int ctx_live(void)
{
    return (g_ctx->magic == CTX_MAGIC) && (g_ctx->initialized != 0u);
}

int lut_init(void)
{
    if (ctx_live()) {
        return LUT39_OK;
    }
    zero_ctx();
    snapshot_take();
    g_ctx->snapshot_ok = 1u;
    gate_arm();
    for (uint32_t mode = 0; mode < 3u; ++mode) {
        (void)retail_gate_recompute(mode);
    }
    dsb_sy();
    g_ctx->magic = CTX_MAGIC;
    g_ctx->initialized = 1u;
    g_ctx->active_slot = 0u;
    return LUT39_OK;
}

int lut_apply_s1l(const uint8_t *s1l_buf, uint32_t s1l_len, uint32_t out_mask)
{
    if (!ctx_live()) {
        return LUT39_ERR_NOT_INIT;
    }
    if (s1l_buf == (const uint8_t *)0 || s1l_len < S1L1_HDR_BYTES + S1L1_LV_BYTES) {
        g_ctx->last_error = (uint32_t)LUT39_ERR_ARG;
        return LUT39_ERR_ARG;
    }

    const volatile uint8_t *buf = (const volatile uint8_t *)s1l_buf;
    uint32_t magic = rd32(buf + 0u);
    uint32_t version = rd16(buf + 4u);
    uint32_t flags = rd16(buf + 6u);
    uint32_t expect_crc = rd32(buf + 8u);
    uint32_t lv_off = rd32(buf + 12u);
    uint32_t lv_size = rd32(buf + 16u);

    if (magic != S1L1_MAGIC) {
        g_ctx->apply_err++;
        g_ctx->last_error = (uint32_t)LUT39_ERR_MAGIC;
        return LUT39_ERR_MAGIC;
    }
    if (version != 1u) {
        g_ctx->apply_err++;
        g_ctx->last_error = (uint32_t)LUT39_ERR_VERSION;
        return LUT39_ERR_VERSION;
    }
    if ((flags & S1L1_FLAG_BEEF9_LV) == 0u) {
        g_ctx->apply_err++;
        g_ctx->last_error = (uint32_t)LUT39_ERR_FLAGS;
        return LUT39_ERR_FLAGS;
    }
    if (lv_size != S1L1_LV_BYTES || lv_off < S1L1_HDR_BYTES ||
        lv_off > s1l_len - S1L1_LV_BYTES) {
        g_ctx->apply_err++;
        g_ctx->last_error = (uint32_t)LUT39_ERR_LV_SIZE;
        return LUT39_ERR_LV_SIZE;
    }

    uint32_t crc = crc32_ieee(buf + S1L1_HDR_BYTES, s1l_len - S1L1_HDR_BYTES);
    g_ctx->last_crc = crc;
    if (crc != expect_crc) {
        g_ctx->crc_rejects++;
        g_ctx->apply_err++;
        g_ctx->last_error = (uint32_t)LUT39_ERR_CRC;
        return LUT39_ERR_CRC;
    }

    if (rd16(buf + lv_off) != LV_MAGIC || rd16(buf + lv_off + 2u) != LV_VERSION) {
        g_ctx->apply_err++;
        g_ctx->last_error = (uint32_t)LUT39_ERR_PAYLOAD;
        return LUT39_ERR_PAYLOAD;
    }

    uint32_t next_id = (g_ctx->active_slot == 1u) ? 2u : 1u;
    uint32_t dst_va = slot_addr(next_id);
    copy_bytes((volatile uint8_t *)(uintptr_t)dst_va, buf + lv_off, S1L1_LV_BYTES);
    dcache_clean(dst_va, S1L1_LV_BYTES);

    gate_arm();

    for (uint32_t ch = 0; ch < 3u; ++ch) {
        if ((out_mask >> ch) & 1u) {
            retail_lut_set(ch, 1u, next_id, LUT39_APPLY_FORCE);
            g_ctx->activate_rc[ch] = 0u;
        }
    }
    dsb_sy();

    g_ctx->active_slot = next_id;
    g_ctx->apply_ok++;
    g_ctx->last_error = 0u;
    return LUT39_OK;
}

int lut_bypass(uint32_t out_mask)
{
    if (!ctx_live()) {
        return LUT39_ERR_NOT_INIT;
    }
    for (uint32_t ch = 0; ch < 3u; ++ch) {
        if ((out_mask >> ch) & 1u) {
            retail_lut_set(ch, LUT39_BYPASS_TYPE, 0u, 0u);
        }
    }
    dsb_sy();
    g_ctx->active_slot = 0u;
    g_ctx->bypass_calls++;
    return LUT39_OK;
}

int lut_shutdown(void)
{
    if (!ctx_live()) {
        return LUT39_ERR_NOT_INIT;
    }
    snapshot_restore();
    for (uint32_t mode = 0; mode < 3u; ++mode) {
        (void)retail_gate_recompute(mode);
    }
    dsb_sy();
    snapshot_restore();
    g_ctx->restore_ok = snapshot_verify();
    g_ctx->initialized = 0u;
    g_ctx->active_slot = 0u;
    return LUT39_OK;
}

int lut_unhook_self(void)
{
    if (ctx_live()) {
        (void)lut_shutdown();
    }
    volatile uint16_t *hook = (volatile uint16_t *)(uintptr_t)HOOK_SITE_VA;
    hook[0] = HOOK_ORIG_HW0;
    hook[1] = HOOK_ORIG_HW1;
    icache_sync_smp(HOOK_SITE_VA, 4u);
    return LUT39_OK;
}

void lut39_dispatch(const uint8_t *msg)
{
    uint32_t sub = msg[4];
    uint32_t arg8 = msg[5];
    uint32_t len = (uint32_t)msg[6] | ((uint32_t)msg[7] << 8);
    int rc;

    switch (sub) {
    case RPC_SUB_LUT_INIT:
        rc = lut_init();
        break;
    case RPC_SUB_LUT_APPLY:
        rc = lut_apply_s1l((const uint8_t *)(uintptr_t)STAGE_S1L, len, arg8);
        break;
    case RPC_SUB_LUT_BYPASS:
        rc = lut_bypass(arg8);
        break;
    case RPC_SUB_LUT_SHUTDOWN:
        rc = lut_shutdown();
        break;
    case RPC_SUB_UNHOOK_SELF:
        rc = lut_unhook_self();
        break;
    default:
        rc = 0;
        break;
    }

    uint32_t payload[3];
    payload[0] = (uint32_t)rc;
    payload[1] = (g_ctx->active_slot & 0xFFu) | ((g_ctx->initialized & 0xFFu) << 8) |
                 ((g_ctx->apply_ok & 0xFFFFu) << 16);
    payload[2] = 0u;

    *(volatile uint32_t *)(uintptr_t)REPLY_SEQ_ADDR += 1u;

    volatile uint16_t *st = (volatile uint16_t *)(uintptr_t)STATE_ADDR;
    st[1] = 3u;
    st[2] = 2u;

    reply16_fn reply = (reply16_fn)(uintptr_t)(0x01C522BCu | 1u);
    (void)reply(FRAME_ADDR, 8u, 0u, 0x36u, 10u, payload);
}
