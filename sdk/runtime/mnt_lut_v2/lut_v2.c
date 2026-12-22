/* DC-S1 (MC892 V2.40) Stage-2 v2 Volatile RAM Resident Runtime.
 *
 * Integrates:
 *   1. Hardware-verified Standard-mode 9^3 0xBEEF Live View ping-pong (from lut39.c).
 *   2. Still-photo JPEG 17^3 Direct-YCbCr baking at CDU Site A (0x0059D72C) & Site B (0x0065E1B0).
 *   3. Verified MC892 V2.40 MMU 3-domain translation (0x0038740C / 0x00D18358):
 *      [0x06000000, 0x16100000) Cached, [0x16100000, 0x70000000) Uncached.
 *   4. Multi-LUT (1..3 layers) independent-strength pre-composition via lut17_compose_chain().
 *   5. Atomic UNHOOK_SELF: disables baking, restores CDU Site A/B & MNT 0x01C52600,
 *      drains atomic cdu_busy, restores original Live View snapshots, SMP I-Cache sync.
 */
#include "lut_v2.h"
#include "flash_panel.h"
#include "../../include/mc892_plugin_abi.h"
#include "../../../tools/lut_codec/ycbcr17_ref/lut17_core.h"
#include "../../../tools/lut_codec/ycbcr17_ref/lut17_chain.h"
#include "../../../tools/ui_engine/s1_ui.h"
#if defined(S1_V2_USE_NEON) && (S1_V2_USE_NEON != 0)
#include "../../../tools/lut_codec/ycbcr17_ref/lut17_neon.h"
#endif
#if defined(S1_V2_HAVE_BEEF9) && (S1_V2_HAVE_BEEF9 != 0)
#include "../../../tools/lut_codec/ycbcr17_ref/lut17_beef9.h"
#endif

#define CTX_MAGIC          0x4C555439u /* "9TUL" */
#define V2_MAGIC           0x32563153u /* "S1V2" */
#define LUT39_BYPASS_TYPE  0u
#define LUT39_APPLY_FORCE  0u
#define SNAP_ARENA_BYTES   0x274u
#define CTX_ADDR           0x00E04000u
#define FRAME_ADDR         0x0562A36Cu
#define STATE_ADDR         0x0562A2CCu
#define REPLY_SEQ_ADDR     0x00E04050u

typedef void (*lut_set_fn)(uint32_t output, uint32_t type, uint32_t slot_id, uint32_t force);
typedef int (*gate_fn)(uint32_t mode);
typedef int (*cache_clean_fn)(uint32_t va, uint32_t unused, uint32_t len);
typedef int (*reply16_fn)(uint32_t buf, uint32_t cls, uint32_t r2, uint32_t kind,
                          uint32_t plen, const void *pptr);
typedef uint32_t (*tpl_get_touch_fn)(void *buf, uint32_t arg1);

struct snap_region {
    uint32_t va;
    uint32_t len;
    uint32_t off;
};

#define g_ctx ((struct lut39_ctx *)(uintptr_t)CTX_ADDR)

/* Static volatile RAM buffers (.bss in 0x00E06400..0x00E1FFFF, zero heap!) */
static uint8_t  g_slot_snap[2][S1L1_LV_BYTES];
static uint8_t  g_reg_snap[SNAP_ARENA_BYTES];
static uint32_t g_layer_lut[LUT_V2_MAX_LAYERS][LUT17_NODE_COUNT];
static uint32_t g_active_lut[LUT17_NODE_COUNT];
static uint8_t  g_active_lut_y[LUT17_NODE_COUNT];
#if defined(S1_V2_HAVE_BEEF9) && (S1_V2_HAVE_BEEF9 != 0)
static uint16_t g_beef9_work[2u + 729u * 2u];
#endif
static uint16_t g_slot_map_729[729u];
static struct lut_v2_state g_v2;
static UiState  g_ui;
static char     g_cat_paths[LUT_V2_MAX_CATALOG][48];
static char     g_cat_titles[LUT_V2_MAX_CATALOG][24];
static const char *g_cat_name_ptrs[LUT_V2_MAX_CATALOG];
static uint8_t  g_cat_from_sd[LUT_V2_MAX_CATALOG];
static uint32_t g_cat_count;
static uint32_t g_layer_lut_idx[LUT_V2_MAX_LAYERS];
static uint32_t g_right_long_latch;
static volatile uint32_t g_lv_want_slot;
static volatile uint32_t g_lv_want_mask;
static volatile uint32_t g_lv_pb_active;
static volatile uint32_t g_avio_hooked;
static volatile uint32_t g_avio_busy;
static volatile uint32_t g_touch_hooked;
static volatile uint32_t g_touch_busy;
static volatile uint32_t g_touch_swallowed;
static volatile uint32_t g_om_hooked;
static volatile uint32_t g_om_busy;
volatile uint32_t        g_osd_str_enabled;
static volatile uint32_t g_osd_str_hooked;
static uint32_t          g_cfg_loaded;
static volatile uint32_t g_recq_hooked;
static volatile uint32_t g_recq_busy;
static uint32_t g_ui_defer_rescan;
static uint32_t g_ui_defer_save_cfg;
static uint32_t g_ui_defer_load_mask;
static uint32_t g_ui_defer_load_idx[LUT_V2_MAX_LAYERS];

static const struct snap_region g_regions[] = {
    { REG_STATE_A, 0x28u,  0x000u },
    { REG_CAP,     0x40u,  0x028u },
    { REG_STATE_B, 0x18u,  0x068u },
    { REG_GATE,    0x1E0u, 0x080u },
    { REG_SLOTCTL, 0x14u,  0x260u },
};
#define N_REGIONS (sizeof(g_regions) / sizeof(g_regions[0]))

static const uint16_t g_s1_row_base[8] = { 0u, 125u, 225u, 325u, 405u, 505u, 585u, 665u };

static inline void dsb_sy(void)
{
    __asm__ volatile ("dsb sy" ::: "memory");
}

static inline void dmb_sy(void)
{
    __asm__ volatile ("dmb sy" ::: "memory");
}

static uint32_t atomic_add_u32(volatile uint32_t *ptr, uint32_t delta)
{
    uint32_t old, tmp, status;
    __asm__ volatile (
        "1:\n\t"
        "ldrex %0, [%3]\n\t"
        "add   %1, %0, %4\n\t"
        "strex %2, %1, [%3]\n\t"
        "cmp   %2, #0\n\t"
        "bne   1b\n\t"
        : "=&r"(old), "=&r"(tmp), "=&r"(status)
        : "r"(ptr), "r"(delta)
        : "cc", "memory"
    );
    return old;
}

static void dcache_clean_fw(uint32_t va, uint32_t len)
{
    cache_clean_fn fn = (cache_clean_fn)(uintptr_t)(CACHE_CLEAN_RANGE | 1u);
    (void)fn(va, 0u, len);
    dsb_sy();
}

static void icache_sync_smp(uint32_t va, uint32_t len)
{
    dcache_clean_fw(va, len);
    __asm__ volatile (
        "movs r0, #0\n\t"
        "mcr  p15, 0, r0, c7, c1, 0\n\t"
        "mcr  p15, 0, r0, c7, c1, 6\n\t"
        "dsb  sy\n\t"
        "isb\n\t"
        ::: "r0", "memory"
    );
}

static inline void dcache_clean_inv_span(uint32_t addr, uint32_t span)
{
    uint32_t p = addr & ~31u;
    uint32_t end = p + span;
    for (; p < end; p += 32u) {
        __asm__ volatile ("mcr p15, 0, %0, c7, c14, 1" :: "r"(p) : "memory");
    }
}

static inline void dcache_clean_span(uint32_t addr, uint32_t span)
{
    uint32_t p = addr & ~31u;
    uint32_t end = p + span;
    for (; p < end; p += 32u) {
        __asm__ volatile ("mcr p15, 0, %0, c7, c10, 1" :: "r"(p) : "memory");
    }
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

static void build_s1_slot_map_from_fw(void)
{
    const volatile uint32_t *tbl = (const volatile uint32_t *)(uintptr_t)S1_MAP_B74A44_VA;
    for (uint32_t i = 0; i < 729u; ++i) {
        uint32_t entry = tbl[i];
        uint32_t bucket = entry & 0xFFFFu;
        uint32_t in_off = (entry >> 16) & 0xFFFFu;
        uint32_t dst = (bucket < 8u) ? (uint32_t)g_s1_row_base[bucket] + in_off : i;
        g_slot_map_729[i] = (uint16_t)((dst < 729u) ? dst : i);
    }
}

/* ============================================================================
 * MC892 V2.40 MMU Address Domain Translation (0x0038740C / 0x00D18358)
 *   Domain 2 Cached   : [0x06000000, 0x16100000) -> cached=1
 *   Domain 3 Uncached : [0x16100000, 0x70000000) -> cached=0
 *   Domain 1 (0x80000000 + offset):
 *     [0x86000000, 0x96100000) -> Domain 2 Cached   (addr - 0x80000000)
 *     [0x96100000, 0xF0000000) -> Domain 3 Uncached (addr - 0x80000000)
 * ============================================================================ */
static uint32_t mc892_cdu_addr_to_cpu_va(uint32_t addr, uint32_t bytes, int *out_cached)
{
    if (bytes == 0u || bytes > 64u * 1024u * 1024u || (addr & 31u)) {
        return 0u;
    }
    if (addr >= MC892_DRAM_SAFE_MIN && addr < MC892_CACHED_END &&
        bytes <= MC892_CACHED_END - addr) {
        *out_cached = 1;
        return addr;
    }
    if (addr >= MC892_CACHED_END && addr < MC892_UNCACHED_END &&
        bytes <= MC892_UNCACHED_END - addr) {
        *out_cached = 0;
        return addr;
    }
    if (addr >= (0x80000000u + MC892_DRAM_SAFE_MIN) &&
        addr < (0x80000000u + MC892_CACHED_END) &&
        bytes <= (0x80000000u + MC892_CACHED_END) - addr) {
        *out_cached = 1;
        return addr - 0x80000000u;
    }
    if (addr >= (0x80000000u + MC892_CACHED_END) &&
        addr < (0x80000000u + MC892_UNCACHED_END) &&
        bytes <= (0x80000000u + MC892_UNCACHED_END) - addr) {
        *out_cached = 0;
        return addr - 0x80000000u;
    }
    return 0u;
}

/* ============================================================================
 * Thumb-2 BL Patch / Atomic Restore for CDU Site A & Site B
 * ============================================================================ */
static void encode_thumb_bl(uint32_t src_va, uint32_t dst_va, uint16_t *hw0, uint16_t *hw1)
{
    int32_t delta = (int32_t)(dst_va & ~1u) - (int32_t)(src_va + 4u);
    uint32_t u = (uint32_t)delta;
    uint32_t S = (u >> 24) & 1u;
    uint32_t I1 = (u >> 23) & 1u;
    uint32_t I2 = (u >> 22) & 1u;
    uint32_t J1 = (1u ^ I1) ^ S;
    uint32_t J2 = (1u ^ I2) ^ S;
    uint32_t imm10 = (u >> 12) & 0x3FFu;
    uint32_t imm11 = (u >> 1) & 0x7FFu;
    *hw0 = (uint16_t)(0xF000u | (S << 10) | imm10);
    *hw1 = (uint16_t)(0xD000u | (J1 << 13) | (J2 << 11) | imm11);
}

static void encode_thumb_bw(uint32_t src_va, uint32_t dst_va, uint16_t *hw0, uint16_t *hw1)
{
    int32_t delta = (int32_t)(dst_va & ~1u) - (int32_t)(src_va + 4u);
    uint32_t u = (uint32_t)delta;
    uint32_t S = (u >> 24) & 1u;
    uint32_t I1 = (u >> 23) & 1u;
    uint32_t I2 = (u >> 22) & 1u;
    uint32_t J1 = (1u ^ I1) ^ S;
    uint32_t J2 = (1u ^ I2) ^ S;
    uint32_t imm10 = (u >> 12) & 0x3FFu;
    uint32_t imm11 = (u >> 1) & 0x7FFu;
    *hw0 = (uint16_t)(0xF000u | (S << 10) | imm10);
    *hw1 = (uint16_t)(0x9000u | (J1 << 13) | (J2 << 11) | imm11);
}

static uint32_t encode_arm_blx_thumb(uint32_t src_va, uint32_t dst_thumb_va)
{
    int32_t delta = (int32_t)(dst_thumb_va & ~1u) - (int32_t)(src_va + 8u);
    uint32_t u = (uint32_t)delta;
    uint32_t H = (u >> 1) & 1u;
    uint32_t imm24 = (u >> 2) & 0x00FFFFFFu;
    return 0xFA000000u | (H << 24) | imm24;
}

static int cdu_hook_install(void)
{
    if (g_v2.cdu_hooked) {
        return LUT39_OK;
    }
    volatile uint16_t *sa = (volatile uint16_t *)(uintptr_t)CDU_SITE_A_VA;
    volatile uint16_t *sb = (volatile uint16_t *)(uintptr_t)CDU_SITE_B_VA;
    volatile uint32_t *sc = (volatile uint32_t *)(uintptr_t)CDU_SITE_C_VA;
    if (sa[0] != CDU_SITE_A_ORIG_HW0 || sa[1] != CDU_SITE_A_ORIG_HW1 ||
        sb[0] != CDU_SITE_B_ORIG_HW0 || sb[1] != CDU_SITE_B_ORIG_HW1) {
        return LUT39_ERR_PAYLOAD;
    }
    uint16_t a0, a1, b0, b1;
    encode_thumb_bl(CDU_SITE_A_VA, (uint32_t)(uintptr_t)&cdu_hook_a_entry, &a0, &a1);
    encode_thumb_bl(CDU_SITE_B_VA, (uint32_t)(uintptr_t)&cdu_hook_b_entry, &b0, &b1);
    sa[0] = a0;
    sa[1] = a1;
    icache_sync_smp(CDU_SITE_A_VA, 4u);
    sb[0] = b0;
    sb[1] = b1;
    icache_sync_smp(CDU_SITE_B_VA, 4u);
    if (*sc == CDU_SITE_C_ORIG_W) {
        *sc = encode_arm_blx_thumb(CDU_SITE_C_VA, (uint32_t)(uintptr_t)&cdu_hook_c_entry);
        icache_sync_smp(CDU_SITE_C_VA, 4u);
    }
    g_v2.cdu_hooked = 1u;
    return LUT39_OK;
}

static void cdu_hook_uninstall(void)
{
    g_v2.jpg_enabled = 0u;
    dmb_sy();
    if (g_v2.cdu_hooked) {
        volatile uint16_t *sa = (volatile uint16_t *)(uintptr_t)CDU_SITE_A_VA;
        volatile uint16_t *sb = (volatile uint16_t *)(uintptr_t)CDU_SITE_B_VA;
        volatile uint32_t *sc = (volatile uint32_t *)(uintptr_t)CDU_SITE_C_VA;
        sa[0] = CDU_SITE_A_ORIG_HW0;
        sa[1] = CDU_SITE_A_ORIG_HW1;
        icache_sync_smp(CDU_SITE_A_VA, 4u);
        sb[0] = CDU_SITE_B_ORIG_HW0;
        sb[1] = CDU_SITE_B_ORIG_HW1;
        icache_sync_smp(CDU_SITE_B_VA, 4u);
        if (*sc != CDU_SITE_C_ORIG_W) {
            *sc = CDU_SITE_C_ORIG_W;
            icache_sync_smp(CDU_SITE_C_VA, 4u);
        }
        g_v2.cdu_hooked = 0u;
    }
    /* Spin-drain any in-flight CDU encode pass before teardown */
    for (uint32_t spin = 0u; g_v2.cdu_busy != 0u && spin < 0x1000000u; ++spin) {
        __asm__ volatile ("yield" ::: "memory");
    }
}

/* ============================================================================
 * Playback Auto-Bypass & Live View Auto-Restore (0x004D4136 -> 0x0056C3AE)
 *   - u8[0x026D1C64] == 2 -> Playback (bypass 9^3 display LUT)
 *   - u8[0x026D1C64] != 2 -> Live View / Rec (restore active 9^3 display LUT)
 * ============================================================================ */
static inline int is_playback_mode(void)
{
    return (*(const volatile uint8_t *)(uintptr_t)ADDR_LV_DISP_MODE) == 2u;
}

void avio_plane_hook_c(uint32_t out_ch, uint32_t type, uint32_t id, uint32_t refresh)
{
    (void)atomic_add_u32(&g_avio_busy, 1u);
    uint32_t want = g_lv_want_slot;
    if (want != 0u && ((g_lv_want_mask >> out_ch) & 1u) != 0u) {
        if (g_ui.pb_bypass && is_playback_mode()) {
            g_lv_pb_active = 1u;
            retail_lut_set(out_ch, LUT39_BYPASS_TYPE, 0u, 0u);
        } else {
            g_lv_pb_active = 0u;
            retail_lut_set(out_ch, 1u, want, LUT39_APPLY_FORCE);
        }
    } else {
        retail_lut_set(out_ch, type, id, refresh);
    }
    (void)atomic_add_u32(&g_avio_busy, 0xFFFFFFFFu);
}

static int avio_plane_hook_install(void)
{
    if (g_avio_hooked) {
        return LUT39_OK;
    }
    volatile uint16_t *ap = (volatile uint16_t *)(uintptr_t)AVIO_PLANE_HOOK_VA;
    if (ap[0] != AVIO_PLANE_ORIG_HW0 || ap[1] != AVIO_PLANE_ORIG_HW1) {
        return LUT39_ERR_PAYLOAD;
    }
    uint16_t h0, h1;
    encode_thumb_bl(AVIO_PLANE_HOOK_VA, (uint32_t)(uintptr_t)&avio_plane_hook_entry, &h0, &h1);
    ap[0] = h0;
    ap[1] = h1;
    icache_sync_smp(AVIO_PLANE_HOOK_VA, 4u);
    g_avio_hooked = 1u;
    return LUT39_OK;
}

static void avio_plane_hook_uninstall(void)
{
    g_lv_want_slot = 0u;
    g_lv_pb_active = 0u;
    dmb_sy();
    if (g_avio_hooked) {
        volatile uint16_t *ap = (volatile uint16_t *)(uintptr_t)AVIO_PLANE_HOOK_VA;
        ap[0] = AVIO_PLANE_ORIG_HW0;
        ap[1] = AVIO_PLANE_ORIG_HW1;
        icache_sync_smp(AVIO_PLANE_HOOK_VA, 4u);
        g_avio_hooked = 0u;
    }
    for (uint32_t spin = 0u; g_avio_busy != 0u && spin < 0x1000000u; ++spin) {
        __asm__ volatile ("yield" ::: "memory");
    }
}

#define TOUCH_RING_N 16u
struct s1_touch_ev {
    uint8_t phase;
    uint8_t rsv;
    int16_t x;
    int16_t y;
};
static struct s1_touch_ev g_touch_ring[TOUCH_RING_N];
static volatile uint32_t  g_touch_wr;
static volatile uint32_t  g_touch_rd;
static volatile uint32_t  g_touch_last_raw; /* tx | (ty << 16) */
static volatile uint32_t  g_touch_last_st;  /* last t[4] state */
static uint32_t           g_touch_prev_state;
static volatile uint32_t  g_ui_vp_w;
static volatile uint32_t  g_ui_vp_h;

static int is_pure_liveview_screen(void)
{
    if (is_playback_mode()) {
        return 0;
    }
    const volatile uint8_t *g = (const volatile uint8_t *)(uintptr_t)ADDR_GUI_SCREEN_BASE;
    uint16_t scr = *(const volatile uint16_t *)(uintptr_t)(ADDR_GUI_SCREEN_BASE + 8u);
    if (scr != 0x1001u) {
        return 0;
    }
    if (g[0] != 0u || g[1] != 0u || g[2] != 0u) {
        return 0;
    }
    if (*(const volatile uint16_t *)(uintptr_t)(ADDR_GUI_SCREEN_BASE + 4u) != 0u) {
        return 0;
    }
    return 1;
}

static void ui_wake_task(void);

static void touch_ring_push(uint8_t phase, int16_t x, int16_t y)
{
    uint32_t wr = g_touch_wr;
    uint32_t rd = g_touch_rd;
    if ((wr - rd) >= TOUCH_RING_N) {
        if (phase == (uint8_t)UI_TOUCH_MOVE) {
            uint32_t last = (wr - 1u) & (TOUCH_RING_N - 1u);
            if (g_touch_ring[last].phase == (uint8_t)UI_TOUCH_MOVE) {
                g_touch_ring[last].x = x;
                g_touch_ring[last].y = y;
                dmb_sy();
            }
        }
        return;
    }
    uint32_t idx = wr & (TOUCH_RING_N - 1u);
    g_touch_ring[idx].phase = phase;
    g_touch_ring[idx].rsv   = 0u;
    g_touch_ring[idx].x     = x;
    g_touch_ring[idx].y     = y;
    dmb_sy();
    g_touch_wr = wr + 1u;
    dmb_sy();
    ui_wake_task();
}

static int drain_touch_ring(int vw, int vh)
{
    uint32_t rd = g_touch_rd;
    uint32_t wr = g_touch_wr;
    if (rd == wr) {
        return 0;
    }
    dmb_sy();
    int any = 0;
    while (rd != wr) {
        struct s1_touch_ev ev = g_touch_ring[rd & (TOUCH_RING_N - 1u)];
        rd++;
        if (g_ui.mode != UI_MODE_HIDDEN) {
            (void)s1_ui_handle_touch_phase(&g_ui, (UiTouchPhase)ev.phase, ev.x, ev.y, vw, vh);
            any = 1;
        }
    }
    dmb_sy();
    g_touch_rd = rd;
    return any;
}

uint32_t touch_poll_hook_c(void *buf, uint32_t arg1)
{
    (void)atomic_add_u32(&g_touch_busy, 1u);
    tpl_get_touch_fn fn = (tpl_get_touch_fn)(uintptr_t)(TPL_GET_TOUCH_VA | 1u);
    uint32_t rc = fn(buf, arg1);
    if (rc != 0u && buf != 0) {
        const uint16_t *t = (const uint16_t *)buf;
        uint16_t tx = t[0]; /* 0..639 */
        uint16_t ty = t[1]; /* 0..479 */
        uint16_t st = t[4]; /* 0=none, 1=down, 2=up, 3=move */
        g_touch_last_raw = (uint32_t)tx | ((uint32_t)ty << 16);
        g_touch_last_st  = (uint32_t)st;
        if (g_v2.ui_enabled && g_ui.mode != UI_MODE_HIDDEN) {
            uint32_t vw = (g_ui_vp_w >= 480u) ? g_ui_vp_w : 1024u;
            uint32_t vh = (g_ui_vp_h >= 360u) ? g_ui_vp_h : 682u;
            if (tx > 639u) tx = 639u;
            if (ty > 479u) ty = 479u;
            int16_t sx = (int16_t)(((uint32_t)tx * vw) / 640u);
            int16_t sy = (int16_t)(((uint32_t)ty * vh) / 480u);
            if (st == 1u || st == 3u) {
                uint8_t ph = (uint8_t)(g_touch_prev_state ? UI_TOUCH_MOVE : UI_TOUCH_DOWN);
                touch_ring_push(ph, sx, sy);
                g_touch_prev_state = 1u;
            } else if (st == 2u || st == 0u) {
                if (g_touch_prev_state) {
                    touch_ring_push((uint8_t)UI_TOUCH_UP, sx, sy);
                    g_touch_prev_state = 0u;
                }
            }
            g_touch_swallowed++;
            rc = 0u;
        } else {
            g_touch_prev_state = 0u;
        }
    } else if (g_v2.ui_enabled && g_ui.mode != UI_MODE_HIDDEN) {
        rc = 0u;
    } else {
        g_touch_prev_state = 0u;
    }
    (void)atomic_add_u32(&g_touch_busy, 0xFFFFFFFFu);
    return rc;
}

/* ============================================================================
 * 6K / High-Speed 4K Video Duration Unlimited Toggle (RAM-Only, 0x013F4F02 Safe)
 *   - 0x013F9B4A: mov r4, r5 (0x462C) <-> nop (0xBF00)
 *   - 0x013F78B2: bne.n +8   (0xD104) <-> b.n +8 (0xE004)
 * ============================================================================ */
static int rec_unlimit_set(int enable)
{
    volatile uint16_t *p_in  = (volatile uint16_t *)(uintptr_t)REC_CAP_INNER_VA;
    volatile uint16_t *p_out = (volatile uint16_t *)(uintptr_t)REC_CAP_OUTER_VA;

    if (enable) {
        if (g_v2.rec_unlimited) {
            return LUT39_OK;
        }
        if (*p_in != REC_CAP_INNER_ORIG || *p_out != REC_CAP_OUTER_ORIG) {
            return LUT39_ERR_PAYLOAD;
        }
        *p_in = REC_CAP_INNER_PATCH;
        icache_sync_smp(REC_CAP_INNER_VA, 2u);
        *p_out = REC_CAP_OUTER_PATCH;
        icache_sync_smp(REC_CAP_OUTER_VA, 2u);
        g_v2.rec_unlimited = 1u;
        return LUT39_OK;
    }

    if (g_v2.rec_unlimited ||
        *p_in == REC_CAP_INNER_PATCH || *p_out == REC_CAP_OUTER_PATCH) {
        if (*p_in == REC_CAP_INNER_PATCH) {
            *p_in = REC_CAP_INNER_ORIG;
            icache_sync_smp(REC_CAP_INNER_VA, 2u);
        }
        if (*p_out == REC_CAP_OUTER_PATCH) {
            *p_out = REC_CAP_OUTER_ORIG;
            icache_sync_smp(REC_CAP_OUTER_VA, 2u);
        }
        g_v2.rec_unlimited = 0u;
    }
    return LUT39_OK;
}

/* ============================================================================
 * Phase B: 400 Mb/s 4:2:2 10-bit ALL-Intra Pure-RAM Menu Template Unlock
 *   Appends MC892 firmware-native 400M ALL-I MOV QIDs to RAM copies of the 4
 *   Rec-Quality menu templates and atomically swaps the 6 template pointers:
 *     - UHD 3840x2160: 0x8F (29.97/25p), 0x93 (23.98p), 0x96 (24.00p)
 *     - C4K 4096x2160: 0x84 (29.97/25p), 0x8A (23.98p), 0x8C (24.00p)
 *     - 4K-A 3328x2496: 0x9B (29.97/25p), 0x9E (23.98p), 0xA1 (24.00p)
 * ============================================================================ */
struct vid_recq_entry {
    uint16_t qid;
    uint16_t flags;
    uint32_t zero;
};

static uint16_t              g_vid_tbl_ntsc[128];
static uint16_t              g_vid_tbl_mixed[160];
static uint16_t              g_vid_tbl_24hz[48];
static struct vid_recq_entry g_vid_ui_tbl_a[128];
static struct vid_recq_entry g_vid_ui_tbl_b[128];
static uint32_t              g_vid_400m_enabled;
static uint32_t              g_vid_pal_w3_patched;

static const struct {
    uint32_t row_va;
    uint32_t qid;
} k_vid_pal_w3_rows[3] = {
    { VID_RAM_40B_ROW_0x8F, 0x8Fu },
    { VID_RAM_40B_ROW_0x84, 0x84u },
    { VID_RAM_40B_ROW_0x9B, 0x9Bu },
};

#define VID_UI_STOCK_TBL_A   0x026B1390u
#define VID_UI_STOCK_TBL_B   0x026B1700u

static const uint32_t k_vid_ui_a_refs[17] = {
    0x0036B3D8u, 0x00374B88u, 0x003CC980u, 0x004173B8u,
    0x004177D0u, 0x00417BE0u, 0x005CC2F0u, 0x005EB834u,
    0x005F8F98u, 0x0062E9DCu, 0x0068A3C4u,
    0x026B6E8Cu, 0x026B7094u, 0x026B7144u, 0x026B7254u,
    0x026B72D4u, 0x026BEDBCu,
};
#define VID_UI_B_REF_VA      0x004173BCu

static void vid_build_ext_ui_tbl(struct vid_recq_entry *dst, uint32_t dst_cap, uint32_t stock_va,
                                 const uint16_t *extra_qids, uint32_t extra_cnt)
{
    const volatile struct vid_recq_entry *src = (const volatile struct vid_recq_entry *)(uintptr_t)stock_va;
    uint32_t n = 0u;
    while (n + 1u < dst_cap && src[n].qid != 0xFFFFu) {
        dst[n].qid   = src[n].qid;
        dst[n].flags = src[n].flags;
        dst[n].zero  = src[n].zero;
        n++;
    }
    for (uint32_t i = 0u; i < extra_cnt && n + 2u < dst_cap; ++i) {
        uint16_t q = extra_qids[i];
        int exists = 0;
        for (uint32_t j = 0u; j < n; ++j) {
            if ((dst[j].qid & 0x7FFFu) == q) {
                exists = 1;
                break;
            }
        }
        if (!exists) {
            dst[n].qid   = q;
            dst[n].flags = 0x0101u;
            dst[n].zero  = 0u;
            n++;
            dst[n].qid   = (uint16_t)(q | 0x8000u);
            dst[n].flags = 0x0101u;
            dst[n].zero  = 0u;
            n++;
        }
    }
    dst[n].qid   = 0xFFFFu;
    dst[n].flags = 0u;
    dst[n].zero  = 0u;
    dcache_clean_fw((uint32_t)(uintptr_t)dst, (n + 1u) * (uint32_t)sizeof(struct vid_recq_entry));
}

static void vid_build_ext_tbl(uint16_t *dst, uint32_t dst_cap, uint32_t stock_va,
                              const uint16_t *extra_qids, uint32_t extra_cnt)
{
    const volatile uint16_t *src = (const volatile uint16_t *)(uintptr_t)stock_va;
    uint32_t n = 0u;
    while (n + 1u < dst_cap && src[n] != 0xFFFFu) {
        dst[n] = src[n];
        n++;
    }
    for (uint32_t i = 0u; i < extra_cnt && n + 2u < dst_cap; ++i) {
        uint16_t q = extra_qids[i];
        int exists = 0;
        for (uint32_t j = 0u; j < n; ++j) {
            if ((dst[j] & 0x7FFFu) == q) {
                exists = 1;
                break;
            }
        }
        if (!exists) {
            dst[n++] = q;
            dst[n++] = (uint16_t)(q | 0x8000u);
        }
    }
    dst[n] = 0xFFFFu;
    dcache_clean_fw((uint32_t)(uintptr_t)dst, (n + 1u) * 2u);
}

typedef int  (*vid_qid_allow_fn)(uint32_t qid);
typedef void (*vid_set_vis_fn)(uint32_t qid, uint32_t vis, void *tbl);
typedef void (*vid_recq_upd_fn)(void);
typedef void (*online_manual_fn)(uint32_t mode, uint32_t flag);
typedef void (*ui_commit_fn)(void);
typedef void (*ui_display_upd_fn)(void);
typedef int  (*ui_snd_msg_fn)(uint32_t qid, uint32_t w0, uint32_t w1, uint32_t w4,
                              uint32_t w2, uint32_t w3, uint32_t zero, uint32_t timeout);

static volatile uint32_t g_ui_dirty;
static volatile uint32_t g_hb_busy;
static volatile uint32_t g_hb_calls;
static uint32_t          g_hb_hooked;

static void ui_wake_task(void)
{
    ((ui_snd_msg_fn)(uintptr_t)(UI_SND_MSG_FN_VA | 1u))(
        UI_QUEUE_ID, 0u, 0u, 0u, UI_WAKE_NOOP_MSG2, 0u, 0u, 0u);
}

static void ui_commit_immediate(void)
{
    *(volatile uint32_t *)(uintptr_t)UI_DIRTY_FLAG_VA = 1u;
    dmb_sy();
    ((ui_commit_fn)(uintptr_t)(UI_COMMIT_FN_VA | 1u))();
}

static void ui_request_repaint(void)
{
    dmb_sy();
    g_ui_dirty = 1u;
    dmb_sy();
    ui_wake_task();
}

static const uint16_t k_vid_400m_all[9] = {
    0x8Fu, 0x93u, 0x96u, 0x84u, 0x8Au, 0x8Cu, 0x9Bu, 0x9Eu, 0xA1u
};

static void vid_400m_refresh_ui_vis(void)
{
    if (!g_vid_400m_enabled) {
        return;
    }
    vid_qid_allow_fn allow = (vid_qid_allow_fn)(uintptr_t)(VID_QID_ALLOW_FN_VA | 1u);
    vid_set_vis_fn setv    = (vid_set_vis_fn)(uintptr_t)(VID_MENU_SET_VIS_VA | 1u);
    for (uint32_t i = 0u; i < 9u; ++i) {
        uint32_t q0 = (uint32_t)k_vid_400m_all[i];
        uint32_t q1 = q0 | 0x8000u;
        uint32_t v0 = (allow(q0) != 0) ? 4u : 2u;
        uint32_t v1 = (allow(q1) != 0) ? 4u : 2u;
        setv(q0, v0, g_vid_ui_tbl_a);
        setv(q1, v1, g_vid_ui_tbl_a);
    }
    dcache_clean_fw((uint32_t)(uintptr_t)g_vid_ui_tbl_a, (uint32_t)sizeof(g_vid_ui_tbl_a));
}

void recq_updater_hook_c(void)
{
    (void)atomic_add_u32(&g_recq_busy, 1u);
    ((vid_recq_upd_fn)(uintptr_t)(VID_RECQ_UPDATER_VA | 1u))();
    vid_400m_refresh_ui_vis();
    (void)atomic_add_u32(&g_recq_busy, 0xFFFFFFFFu);
}

void online_manual_hook_c(uint32_t mode, uint32_t flag)
{
    (void)atomic_add_u32(&g_om_busy, 1u);
    if (g_v2.ui_enabled) {
        g_ui.mode = UI_MODE_PANEL;
        g_ui.panel_level = 1u;
        if (g_ui.tab == UI_TAB_LUT) {
            g_ui.focus = (uint8_t)(g_ui.active_layer * 2u);
        }
        g_right_long_latch = 1u;
        ui_commit_immediate();
        ui_request_repaint();
    } else {
        ((online_manual_fn)(uintptr_t)(ONLINE_MANUAL_FN_VA | 1u))(mode, flag);
    }
    (void)atomic_add_u32(&g_om_busy, 0xFFFFFFFFu);
}

static int vid_400m_set(int enable)
{
    volatile uint32_t *p_ntsc_a = (volatile uint32_t *)(uintptr_t)VID_MENU_PTR_NTSC_A;
    volatile uint32_t *p_mixed  = (volatile uint32_t *)(uintptr_t)VID_MENU_PTR_MIXED;
    volatile uint32_t *p_24hz   = (volatile uint32_t *)(uintptr_t)VID_MENU_PTR_24HZ;
    volatile uint32_t *p_ntsc_b = (volatile uint32_t *)(uintptr_t)VID_MENU_PTR_NTSC_B;
    volatile uint32_t *p_ui_b   = (volatile uint32_t *)(uintptr_t)VID_UI_B_REF_VA;
    volatile uint16_t *r1       = (volatile uint16_t *)(uintptr_t)VID_RECQ_SITE1_VA;
    volatile uint16_t *r2       = (volatile uint16_t *)(uintptr_t)VID_RECQ_SITE2_VA;
    volatile uint16_t *r3       = (volatile uint16_t *)(uintptr_t)VID_RECQ_SITE3_VA;

    if (enable) {
        if (g_vid_400m_enabled) {
            vid_400m_refresh_ui_vis();
            return LUT39_OK;
        }
        if (*p_ntsc_a != VID_STOCK_TBL_NTSC || *p_mixed != VID_STOCK_TBL_MIXED ||
            *p_24hz != VID_STOCK_TBL_24HZ ||
            *p_ntsc_b != VID_STOCK_TBL_NTSC ||
            *p_ui_b != VID_UI_STOCK_TBL_B ||
            r1[0] != VID_RECQ_SITE1_HW0 || r1[1] != VID_RECQ_SITE1_HW1 ||
            r2[0] != VID_RECQ_SITE2_HW0 || r2[1] != VID_RECQ_SITE2_HW1 ||
            r3[0] != VID_RECQ_SITE3_HW0 || r3[1] != VID_RECQ_SITE3_HW1) {
            return LUT39_ERR_PAYLOAD;
        }
        for (uint32_t i = 0u; i < 17u; ++i) {
            if (*(const volatile uint32_t *)(uintptr_t)k_vid_ui_a_refs[i] != VID_UI_STOCK_TBL_A) {
                return LUT39_ERR_PAYLOAD;
            }
        }
        for (uint32_t i = 0u; i < 9u; ++i) {
            uint32_t jva = VID_FMT_CLF_JTBL_VA + ((uint32_t)k_vid_400m_all[i] - 2u) * 4u;
            if (*(const volatile uint32_t *)(uintptr_t)jva != VID_FMT_CLF_STOCK_VAL) {
                return LUT39_ERR_PAYLOAD;
            }
        }
        uint32_t sys_freq = *(const volatile uint32_t *)(uintptr_t)VID_SYS_FREQ_VA;
        if (sys_freq == 1u) {
            for (uint32_t i = 0u; i < 3u; ++i) {
                const volatile uint32_t *row = (const volatile uint32_t *)(uintptr_t)k_vid_pal_w3_rows[i].row_va;
                if (row[0] != k_vid_pal_w3_rows[i].qid || row[3] != VID_FPS_CODE_2997P) {
                    return LUT39_ERR_PAYLOAD;
                }
            }
        }
        /* Live HW verified: GK/EU DC-S1 has sys_freq(0x026D934C)==1 (PAL 50Hz) and checks MIXED
         * (0x004E4A10). Inject 400M (29.97/25p + 23.98p) into NTSC + MIXED, Cinema 24.00p into
         * 24HZ, and sync RAM 40B table w[3]: 3->2 on PAL 50Hz units so sensor/ISP (0x004C1B50)
         * and VENC (0x200B/0x203A/0x2013) both run native 25.00p without clock-domain deadlock. */
        static const uint16_t k_ntsc[6] = { 0x8Fu, 0x93u, 0x84u, 0x8Au, 0x9Bu, 0x9Eu };
        static const uint16_t k_24hz[3] = { 0x96u, 0x8Cu, 0xA1u };

        vid_build_ext_tbl(g_vid_tbl_ntsc,  128u, VID_STOCK_TBL_NTSC,  k_ntsc, 6u);
        vid_build_ext_tbl(g_vid_tbl_mixed, 160u, VID_STOCK_TBL_MIXED, k_ntsc, 6u);
        vid_build_ext_tbl(g_vid_tbl_24hz,   48u, VID_STOCK_TBL_24HZ,  k_24hz, 3u);
        vid_build_ext_ui_tbl(g_vid_ui_tbl_a, 128u, VID_UI_STOCK_TBL_A, k_vid_400m_all, 9u);
        vid_build_ext_ui_tbl(g_vid_ui_tbl_b, 128u, VID_UI_STOCK_TBL_B, k_vid_400m_all, 9u);

        *p_ntsc_a = (uint32_t)(uintptr_t)g_vid_tbl_ntsc;
        *p_mixed  = (uint32_t)(uintptr_t)g_vid_tbl_mixed;
        *p_24hz   = (uint32_t)(uintptr_t)g_vid_tbl_24hz;
        *p_ntsc_b = (uint32_t)(uintptr_t)g_vid_tbl_ntsc;
        icache_sync_smp(VID_MENU_PTR_NTSC_A, 16u);
        icache_sync_smp(VID_MENU_PTR_NTSC_B, 4u);

        for (uint32_t i = 0u; i < 9u; ++i) {
            uint32_t jva = VID_FMT_CLF_JTBL_VA + ((uint32_t)k_vid_400m_all[i] - 2u) * 4u;
            *(volatile uint32_t *)(uintptr_t)jva = VID_FMT_CLF_MOV_VAL;
            icache_sync_smp(jva, 4u);
        }

        if (sys_freq == 1u) {
            for (uint32_t i = 0u; i < 3u; ++i) {
                volatile uint32_t *row = (volatile uint32_t *)(uintptr_t)k_vid_pal_w3_rows[i].row_va;
                row[3] = VID_FPS_CODE_25P;
                dcache_clean_fw(k_vid_pal_w3_rows[i].row_va + 12u, 4u);
            }
            dmb_sy();
            g_vid_pal_w3_patched = 1u;
        }

        uint32_t ui_a_va = (uint32_t)(uintptr_t)g_vid_ui_tbl_a;
        for (uint32_t i = 0u; i < 17u; ++i) {
            *(volatile uint32_t *)(uintptr_t)k_vid_ui_a_refs[i] = ui_a_va;
            icache_sync_smp(k_vid_ui_a_refs[i], 4u);
        }
        *p_ui_b = (uint32_t)(uintptr_t)g_vid_ui_tbl_b;
        icache_sync_smp(VID_UI_B_REF_VA, 4u);

        uint16_t h0, h1;
        encode_thumb_bl(VID_RECQ_SITE1_VA, (uint32_t)(uintptr_t)&recq_updater_hook_entry, &h0, &h1);
        r1[0] = h0; r1[1] = h1;
        icache_sync_smp(VID_RECQ_SITE1_VA, 4u);
        encode_thumb_bw(VID_RECQ_SITE2_VA, (uint32_t)(uintptr_t)&recq_updater_hook_entry, &h0, &h1);
        r2[0] = h0; r2[1] = h1;
        icache_sync_smp(VID_RECQ_SITE2_VA, 4u);
        encode_thumb_bl(VID_RECQ_SITE3_VA, (uint32_t)(uintptr_t)&recq_updater_hook_entry, &h0, &h1);
        r3[0] = h0; r3[1] = h1;
        icache_sync_smp(VID_RECQ_SITE3_VA, 4u);
        g_recq_hooked = 1u;

        g_vid_400m_enabled = 1u;
        vid_400m_refresh_ui_vis();
        return LUT39_OK;
    }

    if (g_recq_hooked) {
        r1[0] = VID_RECQ_SITE1_HW0; r1[1] = VID_RECQ_SITE1_HW1;
        icache_sync_smp(VID_RECQ_SITE1_VA, 4u);
        r2[0] = VID_RECQ_SITE2_HW0; r2[1] = VID_RECQ_SITE2_HW1;
        icache_sync_smp(VID_RECQ_SITE2_VA, 4u);
        r3[0] = VID_RECQ_SITE3_HW0; r3[1] = VID_RECQ_SITE3_HW1;
        icache_sync_smp(VID_RECQ_SITE3_VA, 4u);
        g_recq_hooked = 0u;
        for (uint32_t spin = 0u; g_recq_busy != 0u && spin < 0x1000000u; ++spin) {
            __asm__ volatile ("yield" ::: "memory");
        }
    }
    for (uint32_t i = 0u; i < 3u; ++i) {
        volatile uint32_t *row = (volatile uint32_t *)(uintptr_t)k_vid_pal_w3_rows[i].row_va;
        if (row[0] == k_vid_pal_w3_rows[i].qid && (g_vid_pal_w3_patched || row[3] == VID_FPS_CODE_25P)) {
            row[3] = VID_FPS_CODE_2997P;
            dcache_clean_fw(k_vid_pal_w3_rows[i].row_va + 12u, 4u);
        }
    }
    if (g_vid_pal_w3_patched) {
        dmb_sy();
        g_vid_pal_w3_patched = 0u;
    }
    if (g_vid_400m_enabled || *p_ntsc_a != VID_STOCK_TBL_NTSC || *p_mixed != VID_STOCK_TBL_MIXED ||
        *p_ui_b != VID_UI_STOCK_TBL_B ||
        *(const volatile uint32_t *)(uintptr_t)(VID_FMT_CLF_JTBL_VA + (0x8Fu - 2u) * 4u) != VID_FMT_CLF_STOCK_VAL) {
        *p_ntsc_a = VID_STOCK_TBL_NTSC;
        *p_mixed  = VID_STOCK_TBL_MIXED;
        *p_24hz   = VID_STOCK_TBL_24HZ;
        *p_ntsc_b = VID_STOCK_TBL_NTSC;
        icache_sync_smp(VID_MENU_PTR_NTSC_A, 16u);
        icache_sync_smp(VID_MENU_PTR_NTSC_B, 4u);

        for (uint32_t i = 0u; i < 9u; ++i) {
            uint32_t jva = VID_FMT_CLF_JTBL_VA + ((uint32_t)k_vid_400m_all[i] - 2u) * 4u;
            *(volatile uint32_t *)(uintptr_t)jva = VID_FMT_CLF_STOCK_VAL;
            icache_sync_smp(jva, 4u);
        }

        for (uint32_t i = 0u; i < 17u; ++i) {
            *(volatile uint32_t *)(uintptr_t)k_vid_ui_a_refs[i] = VID_UI_STOCK_TBL_A;
            icache_sync_smp(k_vid_ui_a_refs[i], 4u);
        }
        *p_ui_b = VID_UI_STOCK_TBL_B;
        icache_sync_smp(VID_UI_B_REF_VA, 4u);

        g_vid_400m_enabled = 0u;
    }
    return LUT39_OK;
}

/* ============================================================================
 * In-Camera OpenVG HUD Overlay (0x00F72698 / 0x00F6B2DC) + Rear-Wheel Right-Long
 * Key Filter (0x00403C8C -> 0x00403B6E)
 * ============================================================================ */
typedef int32_t  (*egl_query_surf_fn)(void *dpy, void *surf, int32_t attr, int32_t *val);
typedef void     (*vg_load_id_fn)(void);
typedef void     (*vg_matrix_fn)(uint32_t *mat9);
typedef void     (*vg_xform2_fn)(uint32_t a, uint32_t b);
typedef void     (*vg_seti_fn)(uint32_t param, int32_t val);
typedef void     (*vg_setfv_fn)(uint32_t param, int32_t count, const uint32_t *vals);
typedef int32_t  (*vg_geti_fn)(uint32_t param);
typedef void     (*vg_getfv_fn)(uint32_t param, int32_t count, uint32_t *vals);
typedef void     (*vg_clear_fn)(int32_t x, int32_t y, int32_t w, int32_t h);
typedef uint32_t (*fdl_create_path_fn)(const uint8_t *desc, const char *utf8);
typedef void     (*fdl_release_path_fn)(uint32_t path);
typedef int32_t  (*fdl_draw_path_fn)(const uint8_t *desc, uint32_t path, uint32_t rgba8);

/* Pure-integer i32 -> IEEE-754 float32 bits (zero FPU/libgcc!) */
static uint32_t i32_to_ieee754(int32_t v)
{
    if (v == 0) return 0u;
    uint32_t sign = 0u;
    uint32_t u = (uint32_t)v;
    if (v < 0) {
        sign = 0x80000000u;
        u = (uint32_t)(-v);
    }
    uint32_t lz = (uint32_t)__builtin_clz(u);
    uint32_t exp = 31u - lz;
    uint32_t mant = (exp <= 23u) ? (u << (23u - exp)) : (u >> (exp - 23u));
    return sign | ((exp + 127u) << 23) | (mant & 0x007FFFFFu);
}

/* Pure-integer u8 (0..255) -> IEEE-754 float32 bits in [0.0, 1.0] (zero FPU/libgcc!) */
static uint32_t u8_to_ieee754_norm(uint8_t v)
{
    if (v == 0u) return 0x00000000u;
    if (v == 255u) return 0x3F800000u;
    /* Compute round(v / 255.0 * 2^16) in fixed point then normalize to bit 23 */
    uint32_t q = ((uint32_t)v * 0x010101u + 0x80u) >> 8; /* ~ v/255 * 2^16 in [257, 65280] */
    uint32_t exp = 127u + 7u;
    while ((q & 0x00800000u) == 0u) {
        q <<= 1;
        exp--;
    }
    return (exp << 23) | (q & 0x007FFFFFu);
}

static int fdl_engine_ready(void)
{
    if (*(const volatile uint16_t *)(uintptr_t)FDL_CREATE_PATH_VA == 0xFFFFu) {
        return 0;
    }
    return (*(const volatile uint32_t *)(uintptr_t)FDL_GLOBAL_BASE_VA != 0u) ? 1 : 0;
}

struct vg_ctx {
    int32_t  surf_w;
    int32_t  surf_h;
    uint32_t last_rgba8;
    uint8_t  has_rgba8;
};

static void vg_fill_rect(void *ctx, int x, int y, int w, int h, uint32_t rgba8)
{
    struct vg_ctx *vc = (struct vg_ctx *)ctx;
    if (w <= 0 || h <= 0) return;
    if (!vc->has_rgba8 || vc->last_rgba8 != rgba8) {
        uint32_t color[4];
        color[0] = u8_to_ieee754_norm((uint8_t)((rgba8 >> 24) & 0xFFu));
        color[1] = u8_to_ieee754_norm((uint8_t)((rgba8 >> 16) & 0xFFu));
        color[2] = u8_to_ieee754_norm((uint8_t)((rgba8 >> 8) & 0xFFu));
        color[3] = u8_to_ieee754_norm((uint8_t)(rgba8 & 0xFFu));
        ((vg_setfv_fn)(uintptr_t)(VG_SETFV_VA | 1u))(0x1121u, 4, color);
        vc->last_rgba8 = rgba8;
        vc->has_rgba8 = 1u;
    }
    int32_t vg_y = vc->surf_h - (y + h);
    if (vg_y < 0) vg_y = 0;
    ((vg_clear_fn)(uintptr_t)(VG_CLEAR_VA | 1u))(x, vg_y, w, h);
}

static void vg_draw_rect_border(void *ctx, int x, int y, int w, int h, int t, uint32_t rgba8)
{
    if (t <= 0 || w <= 0 || h <= 0) return;
    vg_fill_rect(ctx, x, y, w, t, rgba8);
    vg_fill_rect(ctx, x, y + h - t, w, t, rgba8);
    vg_fill_rect(ctx, x, y + t, t, h - 2 * t, rgba8);
    vg_fill_rect(ctx, x + w - t, y + t, t, h - 2 * t, rgba8);
}

static const UiGfxOps g_vg_ops_bmp = {
    vg_fill_rect,
    vg_draw_rect_border,
    0,
    0,
};

static void vg_draw_text_fdl(void *ctx, int x, int y, const char *utf8, int px_size, uint32_t rgba8)
{
    const struct vg_ctx *vc = (const struct vg_ctx *)ctx;
    if (!utf8 || !utf8[0]) return;
    if (!fdl_engine_ready()) {
        s1_ui_draw_text(&g_vg_ops_bmp, ctx, x, y, utf8, (px_size >= 22) ? 2 : 1, rgba8);
        return;
    }
    int sz = px_size;
    if (sz < 14) sz = 14;
    if (sz > 36) sz = 36;
    uint8_t desc[12];
    desc[0] = (uint8_t)sz;
    desc[1] = (uint8_t)sz;
    for (uint32_t i = 2u; i < 12u; ++i) desc[i] = 0u;

    uint32_t path = ((fdl_create_path_fn)(uintptr_t)(FDL_CREATE_PATH_VA | 1u))(desc, utf8);
    if (path != 0u) {
        ((vg_seti_fn)(uintptr_t)(VG_SETI_VA | 1u))(0x1100u, 0x1400);
        ((vg_load_id_fn)(uintptr_t)(VG_LOAD_IDENTITY_VA | 1u))();
        ((vg_xform2_fn)(uintptr_t)(VG_TRANSLATE_VA | 1u))(i32_to_ieee754(x), i32_to_ieee754(vc->surf_h - y));
        ((vg_xform2_fn)(uintptr_t)(VG_SCALE_VA | 1u))(0x3F800000u, 0xBF800000u);
        (void)((fdl_draw_path_fn)(uintptr_t)(FDL_DRAW_PATH_VA | 1u))(desc, path, rgba8);
        ((fdl_release_path_fn)(uintptr_t)(FDL_RELEASE_PATH_VA | 1u))(path);
    } else {
        s1_ui_draw_text(&g_vg_ops_bmp, ctx, x, y, utf8, (px_size >= 22) ? 2 : 1, rgba8);
    }
}

static int vg_measure_text_fdl(void *ctx, const char *utf8, int px_size)
{
    (void)ctx;
    if (!utf8) return 0;
    int w = 0;
    const uint8_t *p = (const uint8_t *)utf8;
    while (*p != 0u) {
        uint8_t c = *p++;
        if (c < 0x80u) {
            w += (px_size * 55) / 100;
        } else if ((c & 0xE0u) == 0xC0u && p[0] != 0u) {
            p += 1;
            w += px_size;
        } else if ((c & 0xF0u) == 0xE0u && p[0] != 0u && p[1] != 0u) {
            p += 2;
            w += px_size;
        } else {
            while ((*p & 0xC0u) == 0x80u) p++;
            w += px_size / 2;
        }
    }
    return w;
}

static const UiGfxOps g_vg_ops = {
    vg_fill_rect,
    vg_draw_rect_border,
    vg_draw_text_fdl,
    vg_measure_text_fdl,
};

static void run_deferred_ui_work(void);

void egl_swap_hook_c(void *dpy, void *surf)
{
    g_v2.egl_calls++;
    if (!g_v2.ui_enabled || g_ui.mode == UI_MODE_HIDDEN) {
        return;
    }
    (void)atomic_add_u32(&g_v2.ui_busy, 1u);
    if (g_v2.ui_enabled && g_ui.mode != UI_MODE_HIDDEN) {
        int32_t sw = 960, sh = 640;
        egl_query_surf_fn q = (egl_query_surf_fn)(uintptr_t)(EGL_QUERY_SURFACE_VA | 1u);
        (void)q(dpy, surf, 0x3057, &sw);
        (void)q(dpy, surf, 0x3056, &sh);
        g_v2.last_sw = (uint32_t)sw;
        g_v2.last_sh = (uint32_t)sh;
        if (sw < 480 || sw > 2048 || sh < 360 || sh > 1600) {
            sw = 960;
            sh = 640;
        }
        /* DC-S1 OpenVG surface is 1600x1200 (stride 6400B), but LCD scanout is top-left 1024x682 */
        int32_t vp_w = (sw >= 1024) ? 1024 : sw;
        int32_t vp_h = (sh >= 682)  ? 682  : sh;
        g_ui_vp_w = (uint32_t)vp_w;
        g_ui_vp_h = (uint32_t)vp_h;

        /* Drain continuous touch stream (DOWN/MOVE/UP) immediately at 60 Hz */
        (void)drain_touch_ring(vp_w, vp_h);

        if (g_ui.mode != UI_MODE_HIDDEN) {
            int32_t prev_sc = ((vg_geti_fn)(uintptr_t)(VG_GETI_VA | 1u))(0x1131u);
            int32_t prev_mk = ((vg_geti_fn)(uintptr_t)(VG_GETI_VA | 1u))(0x1130u);
            int32_t prev_mm = ((vg_geti_fn)(uintptr_t)(VG_GETI_VA | 1u))(0x1100u);
            int32_t prev_bm = ((vg_geti_fn)(uintptr_t)(VG_GETI_VA | 1u))(0x1104u);
            int32_t prev_fr = ((vg_geti_fn)(uintptr_t)(VG_GETI_VA | 1u))(0x1101u);
            int32_t prev_sj = ((vg_geti_fn)(uintptr_t)(VG_GETI_VA | 1u))(0x1112u);
            uint32_t prev_clr[4];
            prev_clr[0] = 0u; prev_clr[1] = 0u; prev_clr[2] = 0u; prev_clr[3] = 0u;
            ((vg_getfv_fn)(uintptr_t)(VG_GETFV_VA | 1u))(0x1121u, 4, prev_clr);
            uint32_t prev_mat[9];
            ((vg_seti_fn)(uintptr_t)(VG_SETI_VA | 1u))(0x1100u, 0x1400);
            ((vg_matrix_fn)(uintptr_t)(VG_GET_MATRIX_VA | 1u))(prev_mat);
            if (prev_sc != 0) {
                ((vg_seti_fn)(uintptr_t)(VG_SETI_VA | 1u))(0x1131u, 0);
            }
            if (prev_mk != 0) {
                ((vg_seti_fn)(uintptr_t)(VG_SETI_VA | 1u))(0x1130u, 0);
            }
            struct vg_ctx vc = { sw, sh, 0u, 0u };
            if (g_ui.mode == UI_MODE_PANEL) {
                /* Full-surface opaque black clear across entire 1600x1200 OpenVG surface */
                uint32_t blk[4] = { 0u, 0u, 0u, 0x3F800000u };
                ((vg_setfv_fn)(uintptr_t)(VG_SETFV_VA | 1u))(0x1121u, 4, blk);
                ((vg_clear_fn)(uintptr_t)(VG_CLEAR_VA | 1u))(0, 0, sw, sh);
                vc.last_rgba8 = 0x000000FFu;
                vc.has_rgba8 = 1u;
            }
            g_ui.baked_jpegs = g_v2.jpg_baked;
            g_ui.jpeg_enabled = (uint8_t)(g_v2.jpg_enabled ? 1u : 0u);
            g_ui.video_unlimited = (uint8_t)(g_v2.rec_unlimited ? 1u : 0u);
            g_ui.use_cjk = fdl_engine_ready() ? 1u : 0u;
            s1_ui_render(&g_ui, &g_vg_ops, &vc, vp_w, vp_h);
            ((vg_seti_fn)(uintptr_t)(VG_SETI_VA | 1u))(0x1100u, 0x1400);
            ((vg_matrix_fn)(uintptr_t)(VG_LOAD_MATRIX_VA | 1u))(prev_mat);
            ((vg_setfv_fn)(uintptr_t)(VG_SETFV_VA | 1u))(0x1121u, 4, prev_clr);
            ((vg_seti_fn)(uintptr_t)(VG_SETI_VA | 1u))(0x1112u, prev_sj);
            ((vg_seti_fn)(uintptr_t)(VG_SETI_VA | 1u))(0x1101u, prev_fr);
            ((vg_seti_fn)(uintptr_t)(VG_SETI_VA | 1u))(0x1104u, prev_bm);
            ((vg_seti_fn)(uintptr_t)(VG_SETI_VA | 1u))(0x1100u, prev_mm);
            if (prev_mk != 0) {
                ((vg_seti_fn)(uintptr_t)(VG_SETI_VA | 1u))(0x1130u, prev_mk);
            }
            if (prev_sc != 0) {
                ((vg_seti_fn)(uintptr_t)(VG_SETI_VA | 1u))(0x1131u, prev_sc);
            }
        }
    }
    (void)atomic_add_u32(&g_v2.ui_busy, 0xFFFFFFFFu);
    run_deferred_ui_work();
}

static int lut_chain_commit(uint32_t out_mask);
static int validate_s1l_hdr(const volatile uint8_t *buf, uint32_t s1l_len,
                            uint32_t *out_flags, uint32_t *out_lv_off,
                            uint32_t *out_y_off, uint32_t *out_y_size);

/* ============================================================================
 * SD / CFexpress Card Direct Catalog (A:\LUT\*.S1L, B:\LUT\*.S1L) & Config
 *   Verified MC892 V2.40 FAT32 + exFAT firmware APIs (0x005A7F1C / 0x0048Exxx)
 * ============================================================================ */
typedef int32_t  (*fs_resolve_fn)(const char *full_path, uint32_t *out_vol,
                                  const char **out_rel, uint32_t *out_flag);
typedef uint32_t (*fs_open_fn)(uint32_t vol, uint32_t *out_fd, const char *rel,
                               uint32_t share, uint32_t mode, uint32_t cb);
typedef uint32_t (*fs_close_fn)(uint32_t fd, uint32_t flags);
typedef uint32_t (*fs_read_fn)(uint32_t fd, void *buf, uint32_t len, uint32_t *out_n,
                               uint32_t off_lo, uint32_t off_hi);
typedef uint32_t (*fs_write_fn)(uint32_t fd, const void *buf, uint32_t len, uint32_t *out_n,
                                uint32_t off_lo, uint32_t off_hi);
typedef uint32_t (*fs_getsize_fn)(uint32_t fd, uint32_t *stat_buf);
typedef uint32_t (*fs_findfirst_fn)(uint32_t vol, const void *spec, uint32_t *out_hdl,
                                    void *buf, uint32_t *out_cnt, uint32_t zero, uint32_t *out_tot);
typedef uint32_t (*fs_findclose_fn)(uint32_t hdl, uint32_t tot);

struct s1_find_spec {
    const char *pattern;
    uint16_t    flags;
    uint16_t    max_count;
    uint32_t    reserved;
    void       *cb;
    void       *cb_ctx;
};

struct s1_scan_ctx {
    char drive_letter;
};

static char ascii_upper(char c)
{
    return (c >= 'a' && c <= 'z') ? (char)(c - ('a' - 'A')) : c;
}

static uint32_t str_len_u32(const char *s)
{
    uint32_t n = 0u;
    while (s && s[n] != '\0') n++;
    return n;
}

static int has_s1l_ext(const char *name)
{
    uint32_t n = str_len_u32(name);
    if (n < 5u) return 0;
    return (name[n - 4u] == '.' &&
            ascii_upper(name[n - 3u]) == 'S' &&
            name[n - 2u] == '1' &&
            ascii_upper(name[n - 1u]) == 'L') ? 1 : 0;
}

static int sd_find_cb(const uint8_t *raw128, const uintptr_t *info)
{
    if (!raw128 || !info || !info[1]) return 0;
    if (g_cat_count >= LUT_V2_MAX_CATALOG) return 0;
    const struct s1_scan_ctx *sctx = (const struct s1_scan_ctx *)info[1];
    const char *src = (const char *)raw128;
    const char *base = src;
    for (uint32_t i = 0u; i < 64u && src[i] != '\0'; ++i) {
        if (src[i] == '\\' || src[i] == '/') base = src + i + 1u;
    }
    if (!has_s1l_ext(base)) return 1;

    uint32_t blen = str_len_u32(base);
    if (blen + 8u >= sizeof(g_cat_paths[0])) return 1;

    uint32_t idx = g_cat_count;
    char *dst_p = g_cat_paths[idx];
    dst_p[0] = sctx->drive_letter;
    dst_p[1] = ':';
    dst_p[2] = '\\';
    dst_p[3] = 'L';
    dst_p[4] = 'U';
    dst_p[5] = 'T';
    dst_p[6] = '\\';
    for (uint32_t i = 0u; i <= blen; ++i) dst_p[7u + i] = base[i];

    char *dst_t = g_cat_titles[idx];
    uint32_t tlen = (blen > 4u) ? (blen - 4u) : blen;
    if (tlen > 20u) tlen = 20u;
    dst_t[0] = sctx->drive_letter;
    dst_t[1] = ':';
    for (uint32_t i = 0u; i < tlen; ++i) dst_t[2u + i] = base[i];
    dst_t[2u + tlen] = '\0';

    g_cat_name_ptrs[idx] = dst_t;
    g_cat_from_sd[idx] = 1u;
    g_cat_count = idx + 1u;
    return (g_cat_count < LUT_V2_MAX_CATALOG) ? 1 : 0;
}

static void sd_scan_drive(char drive_letter)
{
    char pat[16];
    pat[0] = drive_letter; pat[1] = ':'; pat[2] = '\\';
    pat[3] = 'L'; pat[4] = 'U'; pat[5] = 'T'; pat[6] = '\\';
    pat[7] = '*'; pat[8] = '.'; pat[9] = 'S'; pat[10] = '1'; pat[11] = 'L'; pat[12] = '\0';

    uint32_t vol = 0u, flag = 0u;
    const char *rel = 0;
    if (((fs_resolve_fn)(uintptr_t)(FS_RESOLVE_PATH_VA | 1u))(pat, &vol, &rel, &flag) != 0 || vol == 0u || !rel) {
        return;
    }
    struct s1_scan_ctx sctx;
    sctx.drive_letter = drive_letter;
    struct s1_find_spec spec;
    spec.pattern   = rel;
    spec.flags     = 3u;
    spec.max_count = 0u;
    spec.reserved  = 0u;
    spec.cb        = (void *)((uintptr_t)&sd_find_cb | 1u);
    spec.cb_ctx    = &sctx;

    uint32_t hdl = 0u, out_cnt = 0u, out_tot = 0u;
    (void)((fs_findfirst_fn)(uintptr_t)(FS_FINDFIRST_VA | 1u))(vol, &spec, &hdl, 0, &out_cnt, 0u, &out_tot);
    if (hdl != 0u) {
        (void)((fs_findclose_fn)(uintptr_t)(FS_FINDCLOSE_VA | 1u))(hdl, out_tot);
    }
}

static void sd_load_config(void);

static uint32_t sd_catalog_rescan(void)
{
    uint32_t prev_cnt = g_cat_count;
    g_cat_count = 0u;
    sd_scan_drive('A');
    sd_scan_drive('B');
    if (g_cat_count == 0u) {
        /* Fall back to built-in 3 USB RAM banks if no SD .S1L files found */
        g_cat_count = (prev_cnt >= LUT_V2_MAX_LAYERS) ? LUT_V2_MAX_LAYERS : LUT_V2_MAX_LAYERS;
        for (uint32_t i = 0u; i < LUT_V2_MAX_LAYERS; ++i) {
            g_cat_from_sd[i] = 0u;
            g_cat_name_ptrs[i] = g_cat_titles[i];
            if (g_cat_titles[i][0] == '\0') {
                g_cat_titles[i][0] = 'L'; g_cat_titles[i][1] = 'U';
                g_cat_titles[i][2] = 'T'; g_cat_titles[i][3] = (char)('1' + i);
                g_cat_titles[i][4] = '\0';
            }
        }
        if (!g_cfg_loaded) {
            sd_load_config();
        }
        return 0u;
    }
    g_ui.lut_names = g_cat_name_ptrs;
    g_ui.lut_count = (uint16_t)g_cat_count;
    for (uint32_t i = 0u; i < LUT_V2_MAX_LAYERS; ++i) {
        if (g_ui.layers[i].lut_index >= g_cat_count) {
            g_ui.layers[i].lut_index = 0u;
        }
    }
    if (!g_cfg_loaded) {
        sd_load_config();
    }
    return g_cat_count;
}

static int sd_load_lut_to_layer(uint32_t layer_idx, uint32_t cat_idx)
{
    if (layer_idx >= LUT_V2_MAX_LAYERS || cat_idx >= g_cat_count) return LUT39_ERR_ARG;
    if (!g_cat_from_sd[cat_idx]) {
        if (cat_idx < LUT_V2_MAX_LAYERS) {
            g_layer_lut_idx[layer_idx] = cat_idx;
            return lut_chain_commit(0x7u);
        }
        return LUT39_ERR_ARG;
    }
    uint32_t vol = 0u, flag = 0u, fd = 0u;
    const char *rel = 0;
    if (((fs_resolve_fn)(uintptr_t)(FS_RESOLVE_PATH_VA | 1u))(g_cat_paths[cat_idx], &vol, &rel, &flag) != 0 || vol == 0u || !rel) {
        return LUT39_ERR_ARG;
    }
    if (((fs_open_fn)(uintptr_t)(FS_OPEN_VA | 1u))(vol, &fd, rel, 0u, 2u, 0u) != 0u) {
        return LUT39_ERR_PAYLOAD;
    }
    uint32_t stat_buf[4];
    stat_buf[0] = 0u; stat_buf[1] = 0u; stat_buf[2] = 0u; stat_buf[3] = 0u;
    uint32_t fsz = 0u;
    if (((fs_getsize_fn)(uintptr_t)(FS_GETSIZE_VA | 1u))(fd, stat_buf) == 0u) {
        fsz = stat_buf[0];
    }
    if (fsz < S1L1_HDR_BYTES + S1L1_LV_BYTES || fsz > 24576u) {
        (void)((fs_close_fn)(uintptr_t)(FS_CLOSE_VA | 1u))(fd, 0u);
        return LUT39_ERR_LV_SIZE;
    }
    uint8_t *stage = (uint8_t *)(uintptr_t)STAGE_S1L_V2;
    uint32_t nread = 0u;
    uint32_t rrc = ((fs_read_fn)(uintptr_t)(FS_READ_VA | 1u))(fd, stage, fsz, &nread, 0u, 0u);
    (void)((fs_close_fn)(uintptr_t)(FS_CLOSE_VA | 1u))(fd, 0u);
    if ((rrc != 0u && rrc != 0xA006u) || nread < fsz) {
        return LUT39_ERR_PAYLOAD;
    }
    uint32_t flags = 0u, lv_off = 0u, y_off = 0u, y_sz = 0u;
    int rc = validate_s1l_hdr(stage, fsz, &flags, &lv_off, &y_off, &y_sz);
    if (rc != LUT39_OK) return rc;
    if ((flags & S1L1_FLAG_YCBCR17_JPG) == 0u) return LUT39_ERR_FLAGS;

    copy_bytes((volatile uint8_t *)g_layer_lut[layer_idx], stage + y_off, S1L1_YCBCR17_BYTES);
    g_v2.layer_ready[layer_idx] = 1u;
    g_layer_lut_idx[layer_idx] = layer_idx;
    return lut_chain_commit(0x7u);
}

struct s1_cfg_blob {
    uint32_t magic;            /* 0x46433153 "S1CF" */
    uint16_t version;          /* 1 */
    uint16_t flags;            /* bit0=jpg, bit1=dither, bit2=pb_bypass, bit3=video_unlimit */
    uint8_t  layer_pct[3];
    uint8_t  active_layer;
    uint16_t layer_cat_idx[3];
    uint16_t rsv;
    uint32_t crc32;
};

static void sd_load_config(void)
{
    const char *paths[2];
    paths[0] = "A:\\S1_CFG.BIN";
    paths[1] = "B:\\S1_CFG.BIN";
    g_cfg_loaded = 1u;
    for (uint32_t k = 0u; k < 2u; ++k) {
        uint32_t vol = 0u, flag = 0u, fd = 0u, nrd = 0u;
        const char *rel = 0;
        if (((fs_resolve_fn)(uintptr_t)(FS_RESOLVE_PATH_VA | 1u))(paths[k], &vol, &rel, &flag) != 0 || vol == 0u || !rel) {
            continue;
        }
        if (((fs_open_fn)(uintptr_t)(FS_OPEN_VA | 1u))(vol, &fd, rel, 0u, 2u, 0u) != 0u) {
            continue;
        }
        struct s1_cfg_blob cfg;
        uint32_t rrc = ((fs_read_fn)(uintptr_t)(FS_READ_VA | 1u))(fd, &cfg, (uint32_t)sizeof(cfg), &nrd, 0u, 0u);
        (void)((fs_close_fn)(uintptr_t)(FS_CLOSE_VA | 1u))(fd, 0u);
        if ((rrc != 0u && rrc != 0xA006u) || nrd != (uint32_t)sizeof(cfg)) {
            continue;
        }
        if (cfg.magic != 0x46433153u || cfg.version != 1u) {
            continue;
        }
        uint32_t want_crc = crc32_ieee((const volatile uint8_t *)&cfg, (uint32_t)(sizeof(cfg) - 4u));
        if (cfg.crc32 != want_crc) {
            continue;
        }
        g_v2.dither_en = (cfg.flags & 2u) ? 1u : 0u;
        g_ui.dither_enabled = (uint8_t)g_v2.dither_en;
        g_ui.pb_bypass = (cfg.flags & 4u) ? 1u : 0u;
        if (cfg.flags & 1u) {
            if (cdu_hook_install() == LUT39_OK) {
                g_v2.jpg_enabled = 1u;
            }
        } else {
            g_v2.jpg_enabled = 0u;
        }
        g_ui.jpeg_enabled = (uint8_t)(g_v2.jpg_enabled ? 1u : 0u);
        (void)rec_unlimit_set((cfg.flags & 8u) ? 1 : 0);
        g_ui.video_unlimited = (uint8_t)(g_v2.rec_unlimited ? 1u : 0u);
        if (cfg.active_layer < LUT_V2_MAX_LAYERS) {
            g_ui.active_layer = cfg.active_layer;
        }
        for (uint32_t i = 0u; i < LUT_V2_MAX_LAYERS; ++i) {
            uint32_t pct = (cfg.layer_pct[i] > 100u) ? 100u : (uint32_t)cfg.layer_pct[i];
            g_v2.layer_pct[i] = pct;
            g_ui.layers[i].strength = (uint8_t)pct;
            if (cfg.layer_cat_idx[i] < g_cat_count) {
                g_ui.layers[i].lut_index = cfg.layer_cat_idx[i];
            }
        }
        break;
    }
}

static void sd_save_config(void)
{
    struct s1_cfg_blob cfg;
    cfg.magic = 0x46433153u;
    cfg.version = 1u;
    cfg.flags = (uint16_t)((g_v2.jpg_enabled ? 1u : 0u) |
                           (g_v2.dither_en ? 2u : 0u) |
                           (g_ui.pb_bypass ? 4u : 0u) |
                           (g_v2.rec_unlimited ? 8u : 0u));
    for (uint32_t i = 0u; i < LUT_V2_MAX_LAYERS; ++i) {
        cfg.layer_pct[i] = (uint8_t)g_v2.layer_pct[i];
        cfg.layer_cat_idx[i] = g_ui.layers[i].lut_index;
    }
    cfg.active_layer = g_ui.active_layer;
    cfg.rsv = 0u;
    cfg.crc32 = crc32_ieee((const volatile uint8_t *)&cfg, (uint32_t)(sizeof(cfg) - 4u));

    const char *paths[2];
    paths[0] = "A:\\S1_CFG.BIN";
    paths[1] = "B:\\S1_CFG.BIN";
    for (uint32_t k = 0u; k < 2u; ++k) {
        uint32_t vol = 0u, flag = 0u, fd = 0u, nwr = 0u;
        const char *rel = 0;
        if (((fs_resolve_fn)(uintptr_t)(FS_RESOLVE_PATH_VA | 1u))(paths[k], &vol, &rel, &flag) != 0 || vol == 0u || !rel) {
            continue;
        }
        if (((fs_open_fn)(uintptr_t)(FS_OPEN_VA | 1u))(vol, &fd, rel, 1u, 1u, 0u) == 0u) {
            (void)((fs_write_fn)(uintptr_t)(FS_WRITE_VA | 1u))(fd, &cfg, (uint32_t)sizeof(cfg), &nwr, 0u, 0u);
            (void)((fs_close_fn)(uintptr_t)(FS_CLOSE_VA | 1u))(fd, 0u);
            break;
        }
    }
}

static __attribute__((noinline)) void ft_key(const uint32_t *pkt)
{
    const uint8_t *raw = (const uint8_t *)pkt;
    ft_key_event(pkt[0], pkt[1], pkt[2], pkt[3],
                 raw[0x3D] | ((uint32_t)(raw[0x30] >> 4) << 8));
}

uint32_t ft_port_tick(void)
{
    return *(volatile const uint32_t *)(uintptr_t)MC892_TICK_VA;
}

static uint32_t flash_sources(void)
{
    return (g_v2.ui_hooked & 1u) | ((g_v2.cdu_hooked & 1u) << 1) |
           ((g_v2.jpg_enabled & 1u) << 2) | ((g_v2.active_lut_ready & 1u) << 3);
}

static uint32_t g_ui_defer_unhook;

static void ui_action_cb(void *ctx, UiAction action, unsigned layer, uint32_t value)
{
    (void)ctx;
    switch (action) {
    case UI_ACTION_LUT:
        if (layer < LUT_V2_MAX_LAYERS && value < g_cat_count) {
            if (g_cat_from_sd[value]) {
                g_ui_defer_load_idx[layer] = value;
                g_ui_defer_load_mask |= (1u << layer);
            } else if (value < LUT_V2_MAX_LAYERS) {
                g_layer_lut_idx[layer] = value;
                (void)lut_chain_commit(0x7u);
            }
        }
        break;
    case UI_ACTION_STRENGTH:
        if (layer < LUT_V2_MAX_LAYERS) {
            g_v2.layer_pct[layer] = (value > 100u) ? 100u : value;
            (void)lut_chain_commit(0x7u);
        }
        break;
    case UI_ACTION_JPEG:
        if (value != 0u) {
            if (cdu_hook_install() == LUT39_OK) {
                g_v2.jpg_enabled = 1u;
            }
        } else {
            g_v2.jpg_enabled = 0u;
        }
        g_ui.jpeg_enabled = (uint8_t)(g_v2.jpg_enabled ? 1u : 0u);
        break;
    case UI_ACTION_DITHER:
        g_v2.dither_en = (value != 0u) ? 1u : 0u;
        break;
    case UI_ACTION_PB_BYPASS:
        if (value == 0u && g_lv_pb_active && g_lv_want_slot != 0u) {
            g_lv_pb_active = 0u;
            gate_arm();
            for (uint32_t ch = 0u; ch < 3u; ++ch) {
                if ((g_lv_want_mask >> ch) & 1u) {
                    retail_lut_set(ch, 1u, g_lv_want_slot, LUT39_APPLY_FORCE);
                }
            }
            dsb_sy();
        }
        break;
    case UI_ACTION_RESCAN_SD:
        g_ui_defer_rescan = 1u;
        break;
    case UI_ACTION_TRACE:
        ft_panel_press(value, flash_sources());
        break;
    case UI_ACTION_SAVE_CFG:
        g_ui_defer_save_cfg = 1u;
        break;
    case UI_ACTION_VIDEO:
        (void)rec_unlimit_set(value != 0u ? 1 : 0);
        g_ui.video_unlimited = (uint8_t)(g_v2.rec_unlimited ? 1u : 0u);
        break;
    case UI_ACTION_UNINSTALL:
        g_ui.mode = UI_MODE_HIDDEN;
        g_ui_defer_unhook = 1u;
        break;
    default:
        break;
    }
}

/* Hardware-verified key bitmasks on real DC-S1 MC892 V2.40 Q274 pkt[0..3]:
 *   0x04 = UP, 0x08 = DOWN, 0x01 = LEFT, 0x02 = RIGHT (FN14), 0x10 = MENU/SET */
#define S1_KEY_LEFT         0x00000001u
#define S1_KEY_RIGHT        0x00000002u
#define S1_KEY_UP           0x00000004u
#define S1_KEY_DOWN         0x00000008u
#define S1_KEY_CENTER       0x00000010u
#define S1_KEY_DISPLAY      0x00000080u
#define S1_KEY_DELETE       0x00000100u
#define S1_KEY_SHUTTER_HALF 0x00000200u
#define S1_KEY_SHUTTER_FULL 0x00000800u
#define S1_KEY_DIAL_L       0x08000000u
#define S1_KEY_DIAL_R       0x10000000u
#define S1_UI_MASK_ALL      (S1_KEY_LEFT | S1_KEY_RIGHT | S1_KEY_UP | S1_KEY_DOWN | \
                             S1_KEY_CENTER | S1_KEY_DISPLAY | S1_KEY_DELETE | \
                             S1_KEY_DIAL_L | S1_KEY_DIAL_R)

#define S1_KEY_BACK_B1      0x00004000u

static void run_deferred_ui_work(void)
{
    int changed = 0;
    if (g_ui_defer_rescan) {
        g_ui_defer_rescan = 0u;
        (void)sd_catalog_rescan();
        changed = 1;
    }
    if (g_ui_defer_load_mask) {
        uint32_t m = g_ui_defer_load_mask;
        g_ui_defer_load_mask = 0u;
        for (uint32_t l = 0u; l < LUT_V2_MAX_LAYERS; ++l) {
            if ((m >> l) & 1u) {
                (void)sd_load_lut_to_layer(l, g_ui_defer_load_idx[l]);
            }
        }
        changed = 1;
    }
    if (g_ui_defer_save_cfg) {
        g_ui_defer_save_cfg = 0u;
        sd_save_config();
        changed = 1;
    }
    if (g_ui_defer_unhook) {
        g_ui_defer_unhook = 0u;
        (void)lut_unhook_self();
        changed = 1;
    }
    if (changed) {
        ui_request_repaint();
    }
}

void ui_heartbeat_hook_c(void)
{
    (void)atomic_add_u32(&g_hb_busy, 1u);
    g_hb_calls++;
    if (g_v2.ui_enabled) {
        int dirty = 0;
        if (g_ui.mode != UI_MODE_HIDDEN && g_touch_rd != g_touch_wr) {
            int vw = (g_ui_vp_w >= 480u) ? (int)g_ui_vp_w : 1024;
            int vh = (g_ui_vp_h >= 360u) ? (int)g_ui_vp_h : 682;
            if (drain_touch_ring(vw, vh)) {
                dirty = 1;
            }
        }
        if (g_ui_dirty != 0u) {
            g_ui_dirty = 0u;
            dmb_sy();
            dirty = 1;
        }
        if (dirty) {
            ui_commit_immediate();
        }
    }
    ((ui_display_upd_fn)(uintptr_t)(UI_DISPLAY_UPD_FN_VA | 1u))();
    (void)atomic_add_u32(&g_hb_busy, 0xFFFFFFFFu);
}

void key_filter_hook_c(uint32_t *pkt)
{
    g_v2.key_calls++;
    if (pkt && ft_enabled()) ft_key(pkt);
    /* Sync Playback <-> Live View 9^3 display LUT auto-bypass on every UI tick */
    uint32_t want_slot = g_lv_want_slot;
    if (want_slot != 0u) {
        int pb = g_ui.pb_bypass ? is_playback_mode() : 0;
        uint32_t mask = g_lv_want_mask;
        if (pb && !g_lv_pb_active) {
            g_lv_pb_active = 1u;
            for (uint32_t ch = 0u; ch < 3u; ++ch) {
                if ((mask >> ch) & 1u) {
                    retail_lut_set(ch, LUT39_BYPASS_TYPE, 0u, 0u);
                }
            }
            dsb_sy();
        } else if (!pb && g_lv_pb_active) {
            g_lv_pb_active = 0u;
            gate_arm();
            for (uint32_t ch = 0u; ch < 3u; ++ch) {
                if ((mask >> ch) & 1u) {
                    retail_lut_set(ch, 1u, want_slot, LUT39_APPLY_FORCE);
                }
            }
            dsb_sy();
        }
    }
    if (!pkt) {
        return;
    }
    int8_t *raw8 = (int8_t *)pkt;
    int32_t d_rear = (int32_t)raw8[0x3E];
    int32_t d_aux  = (int32_t)raw8[0x40] + (int32_t)raw8[0x41] +
                     (int32_t)raw8[0x42] + (int32_t)raw8[0x43];
    if ((pkt[0] | pkt[1] | pkt[2] | pkt[4] | pkt[5]) != 0u || d_rear != 0 || d_aux != 0) {
        for (uint32_t i = 0u; i < 6u; ++i) {
            g_v2.last_key_pkt[i] = pkt[i];
        }
        /* Pack raw8[0x3E] and raw8[0x40..0x43] into last_key_pkt[6..7] for live dial mapping */
        g_v2.last_key_pkt[6] = (uint32_t)(uint8_t)raw8[0x3E];
        g_v2.last_key_pkt[7] = ((uint32_t)(uint8_t)raw8[0x40]) |
                               ((uint32_t)(uint8_t)raw8[0x41] << 8) |
                               ((uint32_t)(uint8_t)raw8[0x42] << 16) |
                               ((uint32_t)(uint8_t)raw8[0x43] << 24);
    }
    if (!g_v2.ui_enabled) {
        return;
    }
    (void)atomic_add_u32(&g_v2.ui_busy, 1u);
    uint32_t hold = pkt[0];
    uint32_t trig = pkt[1];
    uint32_t rep  = pkt[2];

    /* Release latch once physical FN14 / RIGHT trigger button (0x02) is released */
    if ((hold & S1_KEY_RIGHT) == 0u) {
        g_right_long_latch = 0u;
    }

    /* Shutter half/full ALWAYS passes through and immediately dismisses overlay */
    if ((trig & (S1_KEY_SHUTTER_HALF | S1_KEY_SHUTTER_FULL)) != 0u ||
        (hold & (S1_KEY_SHUTTER_HALF | S1_KEY_SHUTTER_FULL)) != 0u) {
        if (g_ui.mode != UI_MODE_HIDDEN) {
            (void)s1_ui_handle_event(&g_ui, UI_EVT_SHUTTER_HALF);
            ui_request_repaint();
        }
        (void)atomic_add_u32(&g_v2.ui_busy, 0xFFFFFFFFu);
        return;
    }

    /* Short-press RIGHT / FN14 (0x02) when hidden opens LUT Overlay ONLY on pure Live View screen
     * (never hijack RIGHT inside stock Panasonic Menu, Q-Menu, Playback, or dialogs!) */
    if (g_ui.mode == UI_MODE_HIDDEN) {
        g_touch_rd = g_touch_wr;
        if (is_pure_liveview_screen()) {
            if ((trig & S1_KEY_RIGHT) != 0u && !g_right_long_latch) {
                g_right_long_latch = 1u;
                (void)s1_ui_handle_event(&g_ui, UI_EVT_RIGHT_LONG);
                ui_request_repaint();
            }
            if (g_right_long_latch || (pkt[3] & S1_KEY_RIGHT) != 0u) {
                pkt[0] &= ~S1_KEY_RIGHT;
                pkt[1] &= ~S1_KEY_RIGHT;
                pkt[2] &= ~S1_KEY_RIGHT;
                pkt[3] &= ~S1_KEY_RIGHT;
            }
        }
        (void)atomic_add_u32(&g_v2.ui_busy, 0xFFFFFFFFu);
        return;
    }

    if (g_ui.mode != UI_MODE_HIDDEN) {
        int handled = 0;
        uint32_t nav = trig | rep;
        uint32_t trig_b1 = pkt[5];
        int32_t d_wheel = d_rear;                                /* raw8[0x3E]: back control wheel */
        int32_t d_front = (int32_t)raw8[0x40];                   /* raw8[0x40]: front dial */
        int32_t d_top_rear = (int32_t)raw8[0x41] + (int32_t)raw8[0x42] + (int32_t)raw8[0x43]; /* rear dial */

        if (nav & S1_KEY_UP)          { (void)s1_ui_handle_event(&g_ui, UI_EVT_UP); handled = 1; }
        else if (nav & S1_KEY_DOWN)   { (void)s1_ui_handle_event(&g_ui, UI_EVT_DOWN); handled = 1; }
        else if (nav & S1_KEY_LEFT)   { (void)s1_ui_handle_event(&g_ui, UI_EVT_LEFT); handled = 1; }
        else if ((nav & S1_KEY_RIGHT) && !g_right_long_latch) { (void)s1_ui_handle_event(&g_ui, UI_EVT_RIGHT); handled = 1; }
        else if (d_wheel > 0 || (nav & S1_KEY_DIAL_R)) {
            (void)s1_ui_handle_event(&g_ui, (g_ui.mode == UI_MODE_PANEL) ? UI_EVT_DOWN : UI_EVT_WHEEL_NEXT);
            handled = 1;
        } else if (d_wheel < 0 || (nav & S1_KEY_DIAL_L)) {
            (void)s1_ui_handle_event(&g_ui, (g_ui.mode == UI_MODE_PANEL) ? UI_EVT_UP : UI_EVT_WHEEL_PREV);
            handled = 1;
        } else if (d_front > 0) {
            (void)s1_ui_handle_event(&g_ui, (g_ui.mode == UI_MODE_PANEL) ? UI_EVT_DIAL_NEXT : UI_EVT_FRONT_NEXT);
            handled = 1;
        } else if (d_front < 0) {
            (void)s1_ui_handle_event(&g_ui, (g_ui.mode == UI_MODE_PANEL) ? UI_EVT_DIAL_PREV : UI_EVT_FRONT_PREV);
            handled = 1;
        } else if (d_top_rear > 0) {
            (void)s1_ui_handle_event(&g_ui, (g_ui.mode == UI_MODE_PANEL) ? UI_EVT_DIAL_NEXT : UI_EVT_REAR_NEXT);
            handled = 1;
        } else if (d_top_rear < 0) {
            (void)s1_ui_handle_event(&g_ui, (g_ui.mode == UI_MODE_PANEL) ? UI_EVT_DIAL_PREV : UI_EVT_REAR_PREV);
            handled = 1;
        }
        else if (trig & S1_KEY_CENTER){ (void)s1_ui_handle_event(&g_ui, UI_EVT_SET); handled = 1; }
        else if ((trig & (S1_KEY_DELETE | S1_KEY_DISPLAY)) || (trig_b1 & S1_KEY_BACK_B1)) { (void)s1_ui_handle_event(&g_ui, UI_EVT_BACK); handled = 1; }

        if (handled) {
            ui_request_repaint();
        }

        /* Anti-penetration: mask consumed UI keys & rotary dial deltas (leave shutter untouched) */
        pkt[0] &= ~S1_UI_MASK_ALL;
        pkt[1] &= ~S1_UI_MASK_ALL;
        pkt[2] &= ~S1_UI_MASK_ALL;
        pkt[3] &= ~S1_UI_MASK_ALL;
        pkt[4] &= ~S1_KEY_BACK_B1;
        pkt[5] &= ~S1_KEY_BACK_B1;
        raw8[0x3E] = 0;
        raw8[0x40] = 0; raw8[0x41] = 0; raw8[0x42] = 0; raw8[0x43] = 0;
    }
    (void)atomic_add_u32(&g_v2.ui_busy, 0xFFFFFFFFu);
    run_deferred_ui_work();
}

static int ui_hook_install(void)
{
    if (g_v2.ui_hooked) {
        return LUT39_OK;
    }
    volatile uint16_t *e1 = (volatile uint16_t *)(uintptr_t)EGL_SWAP_SITE1_VA;
    volatile uint16_t *e2 = (volatile uint16_t *)(uintptr_t)EGL_SWAP_SITE2_VA;
    volatile uint16_t *kf = (volatile uint16_t *)(uintptr_t)KEY_FILTER_SITE_VA;
    if (e1[0] != EGL_SWAP_SITE1_HW0 || e1[1] != EGL_SWAP_SITE1_HW1 ||
        e2[0] != EGL_SWAP_SITE2_HW0 || e2[1] != EGL_SWAP_SITE2_HW1 ||
        kf[0] != KEY_FILTER_ORIG_HW0 || kf[1] != KEY_FILTER_ORIG_HW1) {
        return LUT39_ERR_PAYLOAD;
    }
    uint16_t h0, h1;
    encode_thumb_bl(EGL_SWAP_SITE1_VA, (uint32_t)(uintptr_t)&egl_swap_hook_entry, &h0, &h1);
    e1[0] = h0; e1[1] = h1;
    icache_sync_smp(EGL_SWAP_SITE1_VA, 4u);

    encode_thumb_bl(EGL_SWAP_SITE2_VA, (uint32_t)(uintptr_t)&egl_swap_hook_entry, &h0, &h1);
    e2[0] = h0; e2[1] = h1;
    icache_sync_smp(EGL_SWAP_SITE2_VA, 4u);

    encode_thumb_bl(KEY_FILTER_SITE_VA, (uint32_t)(uintptr_t)&key_filter_hook_entry, &h0, &h1);
    kf[0] = h0; kf[1] = h1;
    icache_sync_smp(KEY_FILTER_SITE_VA, 4u);

    volatile uint16_t *tp = (volatile uint16_t *)(uintptr_t)TOUCH_POLL_HOOK_VA;
    if (!g_touch_hooked && tp[0] == TOUCH_POLL_ORIG_HW0 && tp[1] == TOUCH_POLL_ORIG_HW1) {
        encode_thumb_bl(TOUCH_POLL_HOOK_VA, (uint32_t)(uintptr_t)&touch_poll_hook_entry, &h0, &h1);
        tp[0] = h0; tp[1] = h1;
        icache_sync_smp(TOUCH_POLL_HOOK_VA, 4u);
        g_touch_hooked = 1u;
    }

    volatile uint16_t *om = (volatile uint16_t *)(uintptr_t)ONLINE_MANUAL_HOOK_VA;
    if (!g_om_hooked && om[0] == ONLINE_MANUAL_ORIG_HW0 && om[1] == ONLINE_MANUAL_ORIG_HW1) {
        encode_thumb_bl(ONLINE_MANUAL_HOOK_VA, (uint32_t)(uintptr_t)&online_manual_hook_entry, &h0, &h1);
        om[0] = h0; om[1] = h1;
        icache_sync_smp(ONLINE_MANUAL_HOOK_VA, 4u);
        g_om_hooked = 1u;
    }

    volatile uint16_t *hb = (volatile uint16_t *)(uintptr_t)UI_HEARTBEAT_SITE_VA;
    if (!g_hb_hooked && hb[0] == UI_HEARTBEAT_STOCK_HW0 && hb[1] == UI_HEARTBEAT_STOCK_HW1) {
        encode_thumb_bl(UI_HEARTBEAT_SITE_VA, (uint32_t)(uintptr_t)&ui_heartbeat_hook_entry, &h0, &h1);
        hb[0] = h0; hb[1] = h1;
        icache_sync_smp(UI_HEARTBEAT_SITE_VA, 4u);
        g_hb_hooked = 1u;
    }

    volatile uint16_t *oc = (volatile uint16_t *)(uintptr_t)OSD_GET_CHAR_VA;
    volatile uint16_t *os = (volatile uint16_t *)(uintptr_t)OSD_GET_STR_VA;
    if (!g_osd_str_hooked &&
        oc[0] == OSD_GET_CHAR_ORIG_HW0 && oc[1] == OSD_GET_CHAR_ORIG_HW1 &&
        os[0] == OSD_GET_STR_ORIG_HW0 && os[1] == OSD_GET_STR_ORIG_HW1) {
        encode_thumb_bw(OSD_GET_CHAR_VA, (uint32_t)(uintptr_t)&osd_get_char_hook_entry, &h0, &h1);
        oc[0] = h0; oc[1] = h1;
        icache_sync_smp(OSD_GET_CHAR_VA, 4u);
        encode_thumb_bw(OSD_GET_STR_VA, (uint32_t)(uintptr_t)&osd_get_str_hook_entry, &h0, &h1);
        os[0] = h0; os[1] = h1;
        icache_sync_smp(OSD_GET_STR_VA, 4u);
        g_osd_str_hooked = 1u;
    }

    g_v2.ui_hooked = 1u;
    return LUT39_OK;
}

static void ui_hook_uninstall(void)
{
    g_v2.ui_enabled = 0u;
    g_osd_str_enabled = 0u;
    g_ui.mode = UI_MODE_HIDDEN;
    dmb_sy();
    if (g_osd_str_hooked) {
        volatile uint16_t *oc = (volatile uint16_t *)(uintptr_t)OSD_GET_CHAR_VA;
        volatile uint16_t *os = (volatile uint16_t *)(uintptr_t)OSD_GET_STR_VA;
        oc[0] = OSD_GET_CHAR_ORIG_HW0; oc[1] = OSD_GET_CHAR_ORIG_HW1;
        icache_sync_smp(OSD_GET_CHAR_VA, 4u);
        os[0] = OSD_GET_STR_ORIG_HW0; os[1] = OSD_GET_STR_ORIG_HW1;
        icache_sync_smp(OSD_GET_STR_VA, 4u);
        g_osd_str_hooked = 0u;
    }
    if (g_hb_hooked) {
        volatile uint16_t *hb = (volatile uint16_t *)(uintptr_t)UI_HEARTBEAT_SITE_VA;
        hb[0] = UI_HEARTBEAT_STOCK_HW0; hb[1] = UI_HEARTBEAT_STOCK_HW1;
        icache_sync_smp(UI_HEARTBEAT_SITE_VA, 4u);
        g_hb_hooked = 0u;
    }
    if (g_om_hooked) {
        volatile uint16_t *om = (volatile uint16_t *)(uintptr_t)ONLINE_MANUAL_HOOK_VA;
        om[0] = ONLINE_MANUAL_ORIG_HW0; om[1] = ONLINE_MANUAL_ORIG_HW1;
        icache_sync_smp(ONLINE_MANUAL_HOOK_VA, 4u);
        g_om_hooked = 0u;
    }
    if (g_touch_hooked) {
        volatile uint16_t *tp = (volatile uint16_t *)(uintptr_t)TOUCH_POLL_HOOK_VA;
        tp[0] = TOUCH_POLL_ORIG_HW0; tp[1] = TOUCH_POLL_ORIG_HW1;
        icache_sync_smp(TOUCH_POLL_HOOK_VA, 4u);
        g_touch_hooked = 0u;
    }
    if (g_v2.ui_hooked) {
        volatile uint16_t *e1 = (volatile uint16_t *)(uintptr_t)EGL_SWAP_SITE1_VA;
        volatile uint16_t *e2 = (volatile uint16_t *)(uintptr_t)EGL_SWAP_SITE2_VA;
        volatile uint16_t *kf = (volatile uint16_t *)(uintptr_t)KEY_FILTER_SITE_VA;
        e1[0] = EGL_SWAP_SITE1_HW0; e1[1] = EGL_SWAP_SITE1_HW1;
        icache_sync_smp(EGL_SWAP_SITE1_VA, 4u);
        e2[0] = EGL_SWAP_SITE2_HW0; e2[1] = EGL_SWAP_SITE2_HW1;
        icache_sync_smp(EGL_SWAP_SITE2_VA, 4u);
        kf[0] = KEY_FILTER_ORIG_HW0; kf[1] = KEY_FILTER_ORIG_HW1;
        icache_sync_smp(KEY_FILTER_SITE_VA, 4u);
        g_v2.ui_hooked = 0u;
    }
    for (uint32_t spin = 0u; (g_v2.ui_busy != 0u || g_touch_busy != 0u || g_om_busy != 0u || g_hb_busy != 0u) && spin < 0x1000000u; ++spin) {
        __asm__ volatile ("yield" ::: "memory");
    }
}
/* ============================================================================
 * TRUE CDU_Enc (0x005E00E0) Pre-Encode Still JPEG 17^3 Baking Hook
 * Matches S5 0x068243C0 byte-for-byte:
 *   +0x00 channel, +0x04 y_addr, +0x08 c_addr,
 *   +0x20 w, +0x24 h, +0x28 y_stride, +0x2C c_stride,
 *   +0x3C packed (0=semi-planar), +0x48 fmt_48 (0=NV12 4:2:0, !=0=NV16 4:2:2)
 * ============================================================================ */
static uint32_t cdu_process_still(uint8_t site, void *param)
{
    if (!param) {
        return 7u;
    }
    const volatile uint8_t *p = (const volatile uint8_t *)param;
    uint32_t y_addr   = rd32(p + 0x04u);
    uint32_t c_addr   = rd32(p + 0x08u);
    uint32_t w        = rd16(p + 0x20u);
    uint32_t h        = rd16(p + 0x24u);
    uint32_t y_stride = (rd32(p + 0x28u) + 127u) & ~127u;
    uint32_t c_stride = (rd32(p + 0x2Cu) + 127u) & ~127u;
    uint32_t packed   = rd32(p + 0x3Cu);
    uint32_t fmt_48   = rd32(p + 0x48u);

    struct cdu_diag_rec *rec = &g_v2.diag[g_v2.diag_wr & (CDU_DIAG_RING_MAX - 1u)];
    rec->site     = site;
    rec->status   = 0u;
    rec->fmt_48   = (uint8_t)((fmt_48 != 0u ? 1u : 0u) | ((packed & 7u) << 1));
    rec->cached   = 0u;
    rec->w        = (uint16_t)w;
    rec->h        = (uint16_t)h;
    rec->y_stride = (uint16_t)y_stride;
    rec->c_stride = (uint16_t)c_stride;
    rec->y_addr   = y_addr;
    rec->c_addr   = c_addr;
    rec->y_va     = 0u;
    rec->c_va     = 0u;

    if (!g_v2.jpg_enabled || !g_v2.active_lut_ready) {
        g_v2.prev_y_va = 0u;
        rec->status = 1u;
        g_v2.last_skip = 1u;
        g_v2.diag_wr++;
        return 1u;
    }
    if (packed != 0u) {
        g_v2.prev_y_va = 0u;
        rec->status = 2u;
        g_v2.last_skip = 2u;
        g_v2.diag_wr++;
        return 2u;
    }
    if (w < 160u || w > 8192u || (w & 1u) ||
        h < 120u || h > 6144u || (h & 1u)) {
        g_v2.prev_y_va = 0u;
        rec->status = 3u;
        g_v2.last_skip = 3u;
        g_v2.diag_wr++;
        return 3u;
    }

    /* The real pre-pass uses a 6000x1120 frame with a 38400-byte stride and
     * carries the extended sentinel. Only this strong marker bypasses stride. */
    if (rd32(p + 0x74u) == 0xFFFFFFFFu) {
        rec->status = 6u;
        g_v2.last_skip = 6u;
        g_v2.diag_wr++;
        return 6u;
    }
    if (y_stride < w || y_stride > 16384u || c_stride < w || c_stride > 16384u) {
        g_v2.prev_y_va = 0u;
        rec->status = 3u;
        g_v2.last_skip = 3u;
        g_v2.diag_wr++;
        return 3u;
    }
    if ((rd32(p + 0x14u) & 0x0FFFFFFFu) == 0u) {
        rec->status = 6u;
        g_v2.last_skip = 6u;
        g_v2.diag_wr++;
        return 6u;
    }

    uint32_t c_h     = (fmt_48 != 0u) ? h : (h >> 1);
    uint32_t y_bytes = y_stride * h;
    uint32_t c_bytes = c_stride * c_h;
    int y_cached = 0, c_cached = 0;
    uint32_t y_va = mc892_cdu_addr_to_cpu_va(y_addr, y_bytes, &y_cached);
    uint32_t c_va = mc892_cdu_addr_to_cpu_va(c_addr, c_bytes, &c_cached);
    rec->y_va   = y_va;
    rec->c_va   = c_va;
    rec->cached = (uint8_t)((y_cached ? 1u : 0u) | (c_cached ? 2u : 0u));

    if (y_va == 0u || c_va == 0u ||
        !(y_va + y_bytes <= c_va || c_va + c_bytes <= y_va)) {
        g_v2.prev_y_va = 0u;
        rec->status = 4u;
        g_v2.last_skip = 4u;
        g_v2.diag_wr++;
        return 4u;
    }

    /* Deduplicate 2-pass rate-control retries on the exact same frame buffer */
    if (y_va == g_v2.prev_y_va && c_va == g_v2.prev_c_va &&
        w == g_v2.prev_w && h == g_v2.prev_h) {
        rec->status = 5u;
        g_v2.last_skip = 5u;
        g_v2.diag_wr++;
        return 5u;
    }

    uint32_t span = (w + 31u) & ~31u;
    int dither = (g_v2.dither_en != 0u) ? 1 : 0;
    uint32_t mid_y = h >> 1;
    uint32_t mid_x = (w >> 1) & ~1u;
    uint32_t mid_c_row = (fmt_48 != 0u) ? mid_y : (mid_y >> 1);
    const volatile uint8_t *my_p = (const volatile uint8_t *)(uintptr_t)(y_va + mid_y * y_stride + mid_x);
    const volatile uint8_t *mc_p = (const volatile uint8_t *)(uintptr_t)(c_va + mid_c_row * c_stride + mid_x);
    g_v2.sample_before = (uint32_t)my_p[0] | ((uint32_t)mc_p[0] << 8) | ((uint32_t)mc_p[1] << 16);

    if (fmt_48 != 0u) {
        /* 4:2:2 NV16: per-row L1-hot cache streaming */
        for (uint32_t row = 0u; row < h; ++row) {
            uint32_t y_row = y_va + row * y_stride;
            uint32_t c_row = c_va + row * c_stride;
            if (y_cached) dcache_clean_inv_span(y_row, span);
            if (c_cached) dcache_clean_inv_span(c_row, span);
            if (y_cached || c_cached) dsb_sy();
#if defined(S1_V2_USE_NEON) && (S1_V2_USE_NEON != 0)
            (void)lut17_nv16_neon((uint8_t *)(uintptr_t)y_row, (int8_t *)(uintptr_t)c_row,
                                  w, 1u, y_stride, c_stride, g_active_lut, g_active_lut_y, dither);
#else
            (void)lut17_nv16((uint8_t *)(uintptr_t)y_row, (int8_t *)(uintptr_t)c_row,
                             w, 1u, y_stride, c_stride, g_active_lut, g_active_lut_y, dither);
#endif
            if (y_cached) dcache_clean_span(y_row, span);
            if (c_cached) dcache_clean_span(c_row, span);
        }
    } else {
        /* 4:2:0 NV12: 2 Y rows + 1 C row per iteration */
        for (uint32_t row = 0u; row + 1u < h; row += 2u) {
            uint32_t y0_row = y_va + row * y_stride;
            uint32_t y1_row = y0_row + y_stride;
            uint32_t c_row  = c_va + (row >> 1) * c_stride;
            if (y_cached) {
                dcache_clean_inv_span(y0_row, span);
                dcache_clean_inv_span(y1_row, span);
            }
            if (c_cached) dcache_clean_inv_span(c_row, span);
            if (y_cached || c_cached) dsb_sy();
            (void)lut17_nv12((uint8_t *)(uintptr_t)y0_row, (int8_t *)(uintptr_t)c_row,
                             w, 2u, y_stride, c_stride, g_active_lut, g_active_lut_y, dither);
            if (y_cached) {
                dcache_clean_span(y0_row, span);
                dcache_clean_span(y1_row, span);
            }
            if (c_cached) dcache_clean_span(c_row, span);
        }
    }
    dsb_sy();
    g_v2.sample_after = (uint32_t)my_p[0] | ((uint32_t)mc_p[0] << 8) | ((uint32_t)mc_p[1] << 16);

    g_v2.prev_y_va = y_va;
    g_v2.prev_c_va = c_va;
    g_v2.prev_w    = w;
    g_v2.prev_h    = h;
    g_v2.jpg_baked++;
    g_v2.last_skip = 0u;
    rec->status = 0u;
    g_v2.diag_wr++;
    return 0u;
}

/* The shim calls the stock encoder AFTER we return. Measure only our work.
 * Trace metadata stays within the short header. No image reads for timing. */
static void cdu_timed(uint8_t site, void *param)
{
    struct ft_record *r = 0;
    if (ft_enabled() && param) {
        const volatile uint8_t *p = (const volatile uint8_t *)param;
        uint32_t dims = rd16(p + 0x20u) | ((uint32_t)rd16(p + 0x24u) << 16);
        uint32_t flags = (g_v2.jpg_enabled & 1u) | ((g_v2.active_lut_ready & 1u) << 1);
        r = ft_cdu_begin(site, dims, flags);
    }
    uint32_t result = cdu_process_still(site, param);
    if (r) {
        /* Only the trace classification changes. Keep the original skip
         * diagnostics intact and never access +0x74 in the short header. */
        const volatile uint8_t *p = (const volatile uint8_t *)param;
        if (result == 1u && !rd32(p + 0x3Cu) &&
                !(rd32(p + 0x14u) & 0x0FFFFFFFu)) result = 6u;
        ft_cdu_end(r, result);
    }
}

uint32_t cdu_hook_a_c(void *param)
{
    (void)atomic_add_u32(&g_v2.cdu_busy, 1u);
    g_v2.calls_a++;
    cdu_timed('A', param);
    (void)atomic_add_u32(&g_v2.cdu_busy, 0xFFFFFFFFu);
    return 0u;
}

uint32_t cdu_hook_b_c(void *param)
{
    (void)atomic_add_u32(&g_v2.cdu_busy, 1u);
    g_v2.calls_b++;
    cdu_timed('B', param);
    (void)atomic_add_u32(&g_v2.cdu_busy, 0xFFFFFFFFu);
    return 0u;
}

uint32_t cdu_hook_c_c(void *param)
{
    (void)atomic_add_u32(&g_v2.cdu_busy, 1u);
    g_v2.calls_c++;
    cdu_timed('C', param);
    (void)atomic_add_u32(&g_v2.cdu_busy, 0xFFFFFFFFu);
    return 0u;
}

/* ============================================================================
 * Live View Snapshot, Ping-Pong & Multi-LUT Layer Management
 * ============================================================================ */
static void zero_ctx(void)
{
    volatile uint32_t *word = (volatile uint32_t *)(uintptr_t)CTX_ADDR;
    for (uint32_t i = 0; i < (uint32_t)(sizeof(struct lut39_ctx) / 4u); ++i) {
        word[i] = 0u;
    }
    volatile uint8_t *v2b = (volatile uint8_t *)&g_v2;
    for (uint32_t i = 0; i < (uint32_t)sizeof(g_v2); ++i) {
        v2b[i] = 0u;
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
    dcache_clean_fw(SLOT_ID1, S1L1_LV_BYTES);
    dcache_clean_fw(SLOT_ID2, S1L1_LV_BYTES);
    for (uint32_t i = 0; i < (uint32_t)N_REGIONS; ++i) {
        copy_bytes((volatile uint8_t *)(uintptr_t)g_regions[i].va,
                   g_reg_snap + g_regions[i].off,
                   g_regions[i].len);
    }
}

static uint32_t bytes_equal(const volatile uint8_t *a, const volatile uint8_t *b, uint32_t n)
{
    for (uint32_t i = 0; i < n; ++i) {
        if (a[i] != b[i]) return 0u;
    }
    return 1u;
}

static uint32_t snapshot_verify(void)
{
    uint32_t ok = 1u;
    ok &= bytes_equal((const volatile uint8_t *)(uintptr_t)SLOT_ID1, g_slot_snap[0], S1L1_LV_BYTES);
    ok &= bytes_equal((const volatile uint8_t *)(uintptr_t)SLOT_ID2, g_slot_snap[1], S1L1_LV_BYTES);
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

static void push_liveview_beef9(const uint8_t *beef9_bytes, uint32_t out_mask)
{
    uint32_t next_id = (g_ctx->active_slot == 1u) ? 2u : 1u;
    uint32_t dst_va = slot_addr(next_id);
    copy_bytes((volatile uint8_t *)(uintptr_t)dst_va, beef9_bytes, S1L1_LV_BYTES);
    dcache_clean_fw(dst_va, S1L1_LV_BYTES);
    g_lv_want_slot = next_id;
    g_lv_want_mask = out_mask;
    if (!(g_ui.pb_bypass && is_playback_mode())) {
        g_lv_pb_active = 0u;
        gate_arm();
        for (uint32_t ch = 0; ch < 3u; ++ch) {
            if ((out_mask >> ch) & 1u) {
                retail_lut_set(ch, 1u, next_id, LUT39_APPLY_FORCE);
                g_ctx->activate_rc[ch] = 0u;
            }
        }
        dsb_sy();
    } else {
        g_lv_pb_active = 1u;
    }
    g_ctx->active_slot = next_id;
    g_ctx->apply_ok++;
    g_ctx->last_error = 0u;
}

int lut_init(void)
{
    if (ctx_live()) {
        return LUT39_OK;
    }
    /* Zero entire .bss (0x00E10000..__bss_end) since 0x00E10000 RAM is 0xFF-erased on cold boot! */
    extern uint32_t __bss_start[], __bss_end[];
    for (volatile uint32_t *p = __bss_start; p < __bss_end; ++p) {
        *p = 0u;
    }
    dmb_sy();
    zero_ctx();
    ft_init();
    g_lv_want_slot = 0u;
    g_lv_want_mask = 0u;
    g_lv_pb_active = 0u;
    g_avio_hooked = 0u;
    g_avio_busy = 0u;
    g_touch_hooked = 0u;
    g_touch_busy = 0u;
    g_touch_swallowed = 0u;
    g_om_hooked = 0u;
    g_om_busy = 0u;
    g_recq_hooked = 0u;
    g_recq_busy = 0u;
    g_vid_400m_enabled = 0u;
    g_touch_wr = 0u;
    g_touch_rd = 0u;
    g_touch_prev_state = 0u;
    g_ui_vp_w = 1024u;
    g_ui_vp_h = 682u;
    snapshot_take();
    build_s1_slot_map_from_fw();
    g_ctx->snapshot_ok = 1u;
    gate_arm();
    for (uint32_t mode = 0; mode < 3u; ++mode) {
        (void)retail_gate_recompute(mode);
    }
    dsb_sy();
    (void)avio_plane_hook_install();
    g_ctx->magic = CTX_MAGIC;
    g_ctx->initialized = 1u;
    g_ctx->active_slot = 0u;
    g_ctx->reserved[0] = V2_MAGIC;
    g_ctx->reserved[1] = STAGE_S1L_V2;
    g_v2.magic = V2_MAGIC;
    g_v2.dither_en = 1u;
    g_v2.layer_pct[0] = 100u;
    for (uint32_t i = 0u; i < LUT_V2_MAX_LAYERS; ++i) {
        g_cat_titles[i][0] = 'L';
        g_cat_titles[i][1] = 'U';
        g_cat_titles[i][2] = 'T';
        g_cat_titles[i][3] = (char)('1' + i);
        g_cat_titles[i][4] = '\0';
        g_cat_name_ptrs[i] = g_cat_titles[i];
        g_cat_from_sd[i] = 0u;
        g_layer_lut_idx[i] = i;
    }
    g_cat_count = LUT_V2_MAX_LAYERS;
    g_right_long_latch = 0u;
    g_ui_defer_unhook = 0u;
    g_ui_defer_rescan = 0u;
    g_ui_defer_save_cfg = 0u;
    g_ui_defer_load_mask = 0u;
    s1_ui_init(&g_ui, g_cat_name_ptrs, (uint16_t)g_cat_count, ui_action_cb, 0);
    g_ui.dither_enabled = 1u;
    g_ui.pb_bypass = 1u;
    g_ui.use_cjk = fdl_engine_ready() ? 1u : 0u;
    if (cdu_hook_install() == LUT39_OK) {
        g_v2.jpg_enabled = 1u;
        g_ui.jpeg_enabled = 1u;
    }
    return LUT39_OK;
}

static int validate_s1l_hdr(const volatile uint8_t *buf, uint32_t s1l_len,
                            uint32_t *out_flags, uint32_t *out_lv_off,
                            uint32_t *out_y_off, uint32_t *out_y_size)
{
    if (!buf || s1l_len < S1L1_HDR_BYTES + S1L1_LV_BYTES) {
        return LUT39_ERR_ARG;
    }
    uint32_t magic = rd32(buf + 0u);
    uint32_t ver   = rd16(buf + 4u);
    uint32_t flags = rd16(buf + 6u);
    uint32_t expect_crc = rd32(buf + 8u);
    uint32_t lv_off = rd32(buf + 12u);
    uint32_t lv_sz  = rd32(buf + 16u);
    uint32_t y_off  = rd32(buf + 20u);
    uint32_t y_sz   = rd32(buf + 24u);

    if (magic != S1L1_MAGIC) return LUT39_ERR_MAGIC;
    if (ver != 1u) return LUT39_ERR_VERSION;
    if ((flags & S1L1_FLAG_BEEF9_LV) == 0u) return LUT39_ERR_FLAGS;
    if (lv_sz != S1L1_LV_BYTES || lv_off < S1L1_HDR_BYTES || lv_off > s1l_len - S1L1_LV_BYTES) {
        return LUT39_ERR_LV_SIZE;
    }
    uint32_t crc = crc32_ieee(buf + S1L1_HDR_BYTES, s1l_len - S1L1_HDR_BYTES);
    g_ctx->last_crc = crc;
    if (crc != expect_crc) {
        g_ctx->crc_rejects++;
        return LUT39_ERR_CRC;
    }
    if (rd16(buf + lv_off) != LV_MAGIC || rd16(buf + lv_off + 2u) != LV_VERSION) {
        return LUT39_ERR_PAYLOAD;
    }
    if ((flags & S1L1_FLAG_YCBCR17_JPG) != 0u) {
        if (y_sz != S1L1_YCBCR17_BYTES || y_off < S1L1_HDR_BYTES ||
            y_off > s1l_len - S1L1_YCBCR17_BYTES) {
            return LUT39_ERR_PAYLOAD;
        }
    }
    *out_flags  = flags;
    *out_lv_off = lv_off;
    *out_y_off  = y_off;
    *out_y_size = y_sz;
    return LUT39_OK;
}

int lut_apply_s1l(const uint8_t *s1l_buf, uint32_t s1l_len, uint32_t out_mask)
{
    if (!ctx_live()) return LUT39_ERR_NOT_INIT;
    uint32_t flags = 0u, lv_off = 0u, y_off = 0u, y_sz = 0u;
    int rc = validate_s1l_hdr(s1l_buf, s1l_len, &flags, &lv_off, &y_off, &y_sz);
    if (rc != LUT39_OK) {
        g_ctx->apply_err++;
        g_ctx->last_error = (uint32_t)rc;
        return rc;
    }
    push_liveview_beef9(s1l_buf + lv_off, out_mask);
    if ((flags & S1L1_FLAG_YCBCR17_JPG) != 0u) {
        copy_bytes((volatile uint8_t *)g_layer_lut[0], s1l_buf + y_off, S1L1_YCBCR17_BYTES);
        copy_bytes((volatile uint8_t *)g_active_lut, s1l_buf + y_off, S1L1_YCBCR17_BYTES);
        copy_bytes((volatile uint8_t *)g_cat_titles[0], s1l_buf + 28u, 23u);
        g_cat_titles[0][23] = '\0';
        g_cat_name_ptrs[0] = g_cat_titles[0];
        g_cat_from_sd[0] = 0u;
        if (g_cat_count < LUT_V2_MAX_LAYERS) {
            g_cat_count = LUT_V2_MAX_LAYERS;
            g_ui.lut_count = (uint16_t)g_cat_count;
        }
        for (uint32_t i = 0u; i < LUT17_NODE_COUNT; ++i) {
            g_active_lut_y[i] = (uint8_t)(g_active_lut[i] & 0xFFu);
        }
        g_v2.layer_ready[0] = 1u;
        g_v2.layer_pct[0] = 100u;
        g_layer_lut_idx[0] = 0u;
        g_ui.layers[0].lut_index = 0u;
        g_ui.layers[0].strength = 100u;
        g_v2.active_lut_ready = 1u;
        g_v2.prev_y_va = 0u;
        dsb_sy();
    }
    return LUT39_OK;
}

static int lut_layer_load(uint32_t layer_idx, uint32_t s1l_len)
{
    if (!ctx_live()) return LUT39_ERR_NOT_INIT;
    if (layer_idx >= LUT_V2_MAX_LAYERS) return LUT39_ERR_ARG;
    const uint8_t *buf = (const uint8_t *)(uintptr_t)STAGE_S1L_V2;
    uint32_t flags = 0u, lv_off = 0u, y_off = 0u, y_sz = 0u;
    int rc = validate_s1l_hdr(buf, s1l_len, &flags, &lv_off, &y_off, &y_sz);
    if (rc != LUT39_OK) return rc;
    if ((flags & S1L1_FLAG_YCBCR17_JPG) == 0u) return LUT39_ERR_FLAGS;
    copy_bytes((volatile uint8_t *)g_layer_lut[layer_idx], buf + y_off, S1L1_YCBCR17_BYTES);
    copy_bytes((volatile uint8_t *)g_cat_titles[layer_idx], buf + 28u, 23u);
    g_cat_titles[layer_idx][23] = '\0';
    g_cat_name_ptrs[layer_idx] = g_cat_titles[layer_idx];
    g_cat_from_sd[layer_idx] = 0u;
    if (g_cat_count < LUT_V2_MAX_LAYERS) {
        g_cat_count = LUT_V2_MAX_LAYERS;
        g_ui.lut_count = (uint16_t)g_cat_count;
    }
    g_v2.layer_ready[layer_idx] = 1u;
    g_layer_lut_idx[layer_idx] = layer_idx;
    g_ui.layers[layer_idx].lut_index = (uint16_t)layer_idx;
    if (g_v2.layer_pct[layer_idx] == 0u) {
        g_v2.layer_pct[layer_idx] = 100u;
    }
    g_ui.layers[layer_idx].strength = (uint8_t)g_v2.layer_pct[layer_idx];
    return LUT39_OK;
}

static int lut_chain_commit(uint32_t out_mask)
{
    if (!ctx_live()) return LUT39_ERR_NOT_INIT;
    const uint32_t *ptrs[LUT_V2_MAX_LAYERS];
    unsigned pcts[LUT_V2_MAX_LAYERS];
    size_t count = 0u;
    for (uint32_t i = 0u; i < LUT_V2_MAX_LAYERS; ++i) {
        uint32_t bank = g_layer_lut_idx[i];
        if (bank < LUT_V2_MAX_LAYERS && g_v2.layer_ready[bank] && g_v2.layer_pct[i] > 0u) {
            ptrs[count] = g_layer_lut[bank];
            pcts[count] = g_v2.layer_pct[i];
            count++;
        }
    }
    if (lut17_compose_chain(g_active_lut, g_active_lut_y, ptrs, pcts, count) != 0) {
        return LUT39_ERR_ARG;
    }
    g_v2.active_lut_ready = (count > 0u) ? 1u : 0u;
    g_v2.prev_y_va = 0u;
    dsb_sy();

#if defined(S1_V2_HAVE_BEEF9) && (S1_V2_HAVE_BEEF9 != 0)
    if (out_mask != 0u) {
        if (lut17_bake_beef9(g_beef9_work, g_active_lut, g_slot_map_729) != 0) {
            return LUT39_ERR_PAYLOAD;
        }
        push_liveview_beef9((const uint8_t *)g_beef9_work, out_mask);
    }
#else
    (void)out_mask;
#endif
    return LUT39_OK;
}

int lut_bypass(uint32_t out_mask)
{
    if (!ctx_live()) return LUT39_ERR_NOT_INIT;
    g_lv_want_slot = 0u;
    g_lv_pb_active = 0u;
    g_v2.jpg_enabled = 0u;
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
    ft_shutdown();
    if (!ctx_live()) return LUT39_ERR_NOT_INIT;
    avio_plane_hook_uninstall();
    ui_hook_uninstall();
    cdu_hook_uninstall();
    (void)rec_unlimit_set(0);
    (void)vid_400m_set(0);
    /* Must send Type-0 OFF to hardware ISP BEFORE snapshot_restore(), otherwise
     * stock AVIO state-change check sees Type==0 in RAM and skips disabling HW LUT! */
    for (uint32_t ch = 0u; ch < 3u; ++ch) {
        retail_lut_set(ch, LUT39_BYPASS_TYPE, 0u, 0u);
    }
    dsb_sy();
    snapshot_restore();
    for (uint32_t mode = 0; mode < 3u; ++mode) {
        (void)retail_gate_recompute(mode);
    }
    dsb_sy();
    snapshot_restore();
    g_ctx->restore_ok = snapshot_verify();
    g_ctx->initialized = 0u;
    g_ctx->active_slot = 0u;
    g_v2.active_lut_ready = 0u;
    return g_ctx->restore_ok ? LUT39_OK : LUT39_ERR_PAYLOAD;
}

int lut_unhook_self(void)
{
    ft_shutdown();
    if (ctx_live()) {
        (void)lut_shutdown();
    } else {
        avio_plane_hook_uninstall();
        ui_hook_uninstall();
        cdu_hook_uninstall();
        (void)rec_unlimit_set(0);
    (void)vid_400m_set(0);
    }
    volatile uint16_t *hook = (volatile uint16_t *)(uintptr_t)HOOK_SITE_VA;
    hook[0] = HOOK_ORIG_HW0;
    hook[1] = HOOK_ORIG_HW1;
    icache_sync_smp(HOOK_SITE_VA, 4u);
    return LUT39_OK;
}

void lut39_dispatch(const uint8_t *msg)
{
    uint32_t sub  = msg[4];
    uint32_t arg8 = msg[5];
    uint32_t len  = (uint32_t)msg[6] | ((uint32_t)msg[7] << 8);
    int rc = 0;

    switch (sub) {
    case RPC_SUB_LUT_INIT:
        rc = lut_init();
        break;
    case RPC_SUB_LUT_APPLY:
        /* Stage-2 v2 .text spans 0x00E040AC..0x00E0FFFF; NEVER stage at 0x00E06000!
         * Both v1 (2,984 B) and v2 (22,636 B) .s1l payloads stage at STAGE_S1L_V2 (0x00E38000). */
        rc = lut_apply_s1l((const uint8_t *)(uintptr_t)STAGE_S1L_V2, len, arg8);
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
    case RPC_SUB_JPG_ENABLE:
        if (!ctx_live()) {
            rc = LUT39_ERR_NOT_INIT;
        } else if (arg8 != 0u) {
            rc = cdu_hook_install();
            if (rc == LUT39_OK) {
                g_v2.jpg_enabled = 1u;
                g_ui.jpeg_enabled = 1u;
            }
        } else {
            g_v2.jpg_enabled = 0u;
            g_ui.jpeg_enabled = 0u;
            rc = LUT39_OK;
        }
        break;
    case RPC_SUB_LAYER_LOAD:
        rc = lut_layer_load(arg8, len);
        break;
    case RPC_SUB_LAYER_PCT:
        if (!ctx_live()) {
            rc = LUT39_ERR_NOT_INIT;
        } else if (arg8 >= LUT_V2_MAX_LAYERS) {
            rc = LUT39_ERR_ARG;
        } else {
            uint32_t pct = (uint32_t)msg[6];
            g_v2.layer_pct[arg8] = (pct > 100u) ? 100u : pct;
            g_ui.layers[arg8].strength = (uint8_t)g_v2.layer_pct[arg8];
            rc = LUT39_OK;
        }
        break;
    case RPC_SUB_CHAIN_COMMIT:
        rc = lut_chain_commit(arg8);
        break;
    case RPC_SUB_JPG_DIAG:
        rc = (int)g_v2.jpg_baked;
        break;
    case RPC_SUB_REC_UNLIMIT:
        if (!ctx_live()) {
            rc = LUT39_ERR_NOT_INIT;
        } else {
            rc = rec_unlimit_set(arg8 != 0u ? 1 : 0);
            if (rc == LUT39_OK) {
                g_ui.video_unlimited = (arg8 != 0u) ? 1u : 0u;
            }
        }
        break;
    case RPC_SUB_UI_ENABLE:
        if (!ctx_live()) {
            rc = LUT39_ERR_NOT_INIT;
        } else if (arg8 != 0u) {
            rc = ui_hook_install();
            if (rc == LUT39_OK) {
                g_v2.ui_enabled = 1u;
                g_osd_str_enabled = 1u;
                dmb_sy();
                if (arg8 == 2u) {
                    g_ui.mode = UI_MODE_BAR;
                } else if (arg8 == 3u) {
                    g_ui.mode = UI_MODE_PANEL;
                    g_ui.panel_level = 1u;
                } else if (arg8 == 4u) {
                    g_ui.mode = UI_MODE_HIDDEN;
                }
            }
        } else {
            g_v2.ui_enabled = 0u;
            g_osd_str_enabled = 0u;
            g_ui.mode = UI_MODE_HIDDEN;
            dmb_sy();
            rc = LUT39_OK;
        }
        break;
    case RPC_SUB_SD_RESCAN:
        /* Never run blocking cross-core FS_FINDFIRST synchronously on the USB MNT thread
         * (hardware-verified to freeze Live View); defer to uiTSK via g_ui_defer_rescan! */
        if (!ctx_live()) {
            rc = LUT39_ERR_NOT_INIT;
        } else {
            g_ui_defer_rescan = 1u;
            dmb_sy();
            if (g_v2.ui_enabled) {
                ui_request_repaint();
            }
            rc = (int)g_cat_count;
        }
        break;
    case RPC_SUB_FLASH_TRACE:
        rc = ctx_live() ? ft_control(arg8, len, flash_sources())
            : LUT39_ERR_NOT_INIT;
        break;
    case RPC_SUB_VID_400M:
        rc = ctx_live() ? vid_400m_set(arg8 != 0u ? 1 : 0) : LUT39_ERR_NOT_INIT;
        break;
    default:
        rc = 0;
        break;
    }

    uint32_t payload[3];
    payload[0] = (uint32_t)rc;
    payload[1] = (g_ctx->active_slot & 0xFFu) | ((g_ctx->initialized & 0xFFu) << 8) |
                 ((g_v2.jpg_enabled & 0x01u) << 16) | ((g_v2.cdu_hooked & 0x01u) << 17) |
                 ((g_v2.rec_unlimited & 0x01u) << 18) | ((g_v2.jpg_baked & 0x1FFFu) << 19);
    payload[2] = 0u;

    *(volatile uint32_t *)(uintptr_t)REPLY_SEQ_ADDR += 1u;
    volatile uint16_t *st = (volatile uint16_t *)(uintptr_t)STATE_ADDR;
    st[1] = 3u;
    st[2] = 2u;

    reply16_fn reply = (reply16_fn)(uintptr_t)(0x01C522BCu | 1u);
    (void)reply(FRAME_ADDR, 8u, 0u, 0x36u, 10u, payload);
}
