#include <stddef.h>
#include <stdint.h>
#include "../../contracts/lut_wire_v1.h"
#include "s1_patch_sites.h"

#define S1_ISP_LUT_BANKS      8u
#define S1_ISP_LUT_MAX_WORDS  729u
#define S1_ISP_BANK_CAP       125u

#define PTP_RC_OK             0x2001u
#define PTP_RC_UNSUPPORTED    0x2005u
#define PTP_RC_INVALID_PARAM  0x201Du

/* Match 0x33873e hardware descriptor layout */
typedef struct {
    uint16_t count;
    uint16_t pad;
    const uint32_t *words;
} isp_lut_bank_t;

typedef struct {
    uint32_t slot_or_mode;
    const isp_lut_bank_t *banks; /* Mutated += 8 by 0x33873e */
} isp_lut_upload_req_t;

/* Match 0x0562dce0 / 0x0562dd00 fixed PTP records */
typedef struct __attribute__((packed)) {
    uint32_t length;
    uint16_t type;
    uint16_t code;
    uint32_t txid;
    uint32_t params[5];
} s1_ptp_record_t;

extern void s1_clean_dcache_range(const void *start, size_t len);
extern void s1_isp_lut_upload_raw(isp_lut_upload_req_t *req);
extern volatile s1_ptp_record_t s1_ptp_cmd_rec;
extern volatile s1_ptp_record_t s1_ptp_resp_rec;

/* PoC modes:
 * 0 = bypass (direct pass-through to 0x33873e, still logs hits & captures original)
 * 1 = shadow passthrough (verifies proxy copy introduces zero corruption)
 * 2 = swap c0 <-> c2 in 18-bit (3x6-bit) packed words (violent color-swap PoC)
 * 3 = invert all three 6-bit channels (63 - c) (fallback violent PoC)
 * 4 = inject custom 729-word table stored in g_custom_lut_words
 */
typedef struct {
    uint32_t magic;
    volatile uint32_t poc_mode;
    volatile uint32_t upload_hits;
    volatile uint32_t last_slot_mode;
    volatile uint32_t last_total_words;
    volatile uint32_t last_orig_word0;
    uint16_t last_bank_counts[S1_ISP_LUT_BANKS];
} s1_glue_state_t;

static s1_glue_state_t g_state = {
    .magic = LUT_WIRE_MAGIC,
    .poc_mode = 0u,
};

static uint32_t g_captured_orig_words[S1_ISP_LUT_MAX_WORDS];
static uint32_t g_shadow_out_words[S1_ISP_LUT_MAX_WORDS];
static uint32_t g_custom_lut_words[S1_ISP_LUT_MAX_WORDS];

static struct {
    volatile uint16_t *isp_site;
    volatile uint32_t *isp_veneer;
    volatile uint16_t *ptp_site;
    volatile uint32_t *ptp_veneer;
    uint16_t isp_original[2];
    uint16_t ptp_original[2];
} g_installed_hooks;

/* -------- WT-4 HAL weak symbol overrides -------- */

void hal_dcache_clean(const void *addr, size_t len) {
    if (!addr || len == 0u) {
        return;
    }
    uintptr_t start = ((uintptr_t)addr) & ~(uintptr_t)63u;
    uintptr_t end   = (((uintptr_t)addr) + len + 63u) & ~(uintptr_t)63u;
    s1_clean_dcache_range((const void *)start, (size_t)(end - start));
}

__attribute__((weak)) void hal_icache_sync(void) {
#ifdef __arm__
    uint32_t zero = 0u;
    __asm__ volatile (
        "dsb sy\n\t"
        "mcr p15, 0, %0, c7, c1, 0\n\t" /* ICIALLUIS */
        "mcr p15, 0, %0, c7, c1, 6\n\t" /* BPIALLIS */
        "dsb sy\n\t"
        "isb"
        : : "r" (zero) : "memory");
#endif
}

static int diag_range_contains(uint32_t addr, size_t len, uintptr_t start, size_t size) {
    if ((uintptr_t)addr < start) {
        return 0;
    }
    uintptr_t offset = (uintptr_t)addr - start;
    return offset < size && len <= size - offset;
}

static int diag_addr_allowed(uint32_t addr, size_t len) {
    if (len == 0u || (addr & 3u) || (len & 3u) || len - 1u > UINT32_MAX - addr) {
        return 0;
    }

    return diag_range_contains(addr, len, (uintptr_t)&g_state, sizeof(g_state)) ||
           diag_range_contains(addr, len, (uintptr_t)g_captured_orig_words, sizeof(g_captured_orig_words)) ||
           diag_range_contains(addr, len, (uintptr_t)g_shadow_out_words, sizeof(g_shadow_out_words)) ||
           diag_range_contains(addr, len, (uintptr_t)g_custom_lut_words, sizeof(g_custom_lut_words)) ||
           diag_range_contains(addr, len, 0x02C28000u, 0x8000u) ||
           diag_range_contains(addr, len, 0x0562DCE0u, 0x320u) ||
           diag_range_contains(addr, len, 0x7C18A000u, 0x2000u) ||
           diag_range_contains(addr, len, S1_VENEER_ISP_ADDR, S1_VENEER_GUARD_WORDS * sizeof(uint32_t)) ||
           diag_range_contains(addr, len, S1_VENEER_PTP_ADDR, S1_VENEER_GUARD_WORDS * sizeof(uint32_t));
}

/* Read plugin objects and MMIO with aligned word loads, including struct fields. */
typedef uint32_t __attribute__((may_alias)) diag_word_t;

int hal_diag_read(uint32_t addr, uint8_t *buf, size_t len) {
    if (!buf || !diag_addr_allowed(addr, len)) {
        return -1;
    }
    volatile const diag_word_t *src = (volatile const diag_word_t *)(uintptr_t)addr;
    for (size_t i = 0; i < len; i += 4u) {
        uint32_t word = src[i >> 2];
        buf[i] = (uint8_t)word;
        buf[i + 1u] = (uint8_t)(word >> 8);
        buf[i + 2u] = (uint8_t)(word >> 16);
        buf[i + 3u] = (uint8_t)(word >> 24);
    }
    return 0;
}

int hal_diag_write(uint32_t addr, const uint8_t *buf, size_t len) {
    (void)addr;
    (void)buf;
    (void)len;
    return -1;
}

/* -------- Patch Site 1: Main ISP 8-bank 9^3 LUT Upload Proxy -------- */

static inline uint32_t transform_word18(uint32_t w, uint32_t mode) {
    uint32_t c0 =  w        & 0x3Fu;
    uint32_t c1 = (w >> 6)  & 0x3Fu;
    uint32_t c2 = (w >> 12) & 0x3Fu;
    uint32_t hi =  w & ~0x3FFFFu;

    if (mode == 2u) {
        return hi | c2 | (c1 << 6) | (c0 << 12);
    }
    if (mode == 3u) {
        return hi | (63u - c0) | ((63u - c1) << 6) | ((63u - c2) << 12);
    }
    return w;
}

void glue_isp_lut_upload_proxy(isp_lut_upload_req_t *req) {
    if (!req || !req->banks) {
        s1_isp_lut_upload_raw(req);
        return;
    }

    const isp_lut_bank_t *orig_banks = req->banks;
    uint32_t mode = g_state.poc_mode;

    g_state.upload_hits++;
    g_state.last_slot_mode = req->slot_or_mode;

    /* Snapshot original bank counts + words for USB 0x9F03 inspection */
    uint32_t cursor = 0u;
    isp_lut_bank_t shadow_banks[S1_ISP_LUT_BANKS];

    for (uint32_t b = 0u; b < S1_ISP_LUT_BANKS; ++b) {
        uint16_t cnt = orig_banks[b].count;
        if (cnt > S1_ISP_BANK_CAP) {
            cnt = S1_ISP_BANK_CAP;
        }
        g_state.last_bank_counts[b] = cnt;

        const uint32_t *src = orig_banks[b].words;
        shadow_banks[b].count = cnt;
        shadow_banks[b].pad   = orig_banks[b].pad;
        shadow_banks[b].words = &g_shadow_out_words[cursor];

        for (uint32_t i = 0u; i < cnt && cursor < S1_ISP_LUT_MAX_WORDS; ++i, ++cursor) {
            uint32_t w = src ? src[i] : 0u;
            g_captured_orig_words[cursor] = w;
            if (b == 0u && i == 0u) {
                g_state.last_orig_word0 = w;
            }
            if (mode == 4u) {
                g_shadow_out_words[cursor] = g_custom_lut_words[cursor];
            } else {
                g_shadow_out_words[cursor] = transform_word18(w, mode);
            }
        }
    }
    g_state.last_total_words = cursor;

    if (mode == 0u) {
        s1_isp_lut_upload_raw(req);
        return;
    }

    isp_lut_upload_req_t fake_req;
    fake_req.slot_or_mode = req->slot_or_mode;
    fake_req.banks = shadow_banks;
    s1_isp_lut_upload_raw(&fake_req);

    /* Preserve 0x33873e's post-condition (req->banks advanced by 8 entries) */
    req->banks = orig_banks + S1_ISP_LUT_BANKS;
}

/* -------- Patch Site 2: Zero-Data-Phase PTP Micro-Bridge (0x1c66d9a) -------- */

static void set_resp_params(uint32_t n_params, uint32_t p0, uint32_t p1,
                            uint32_t p2, uint32_t p3, uint32_t p4) {
    s1_ptp_resp_rec.length    = 12u + (n_params << 2);
    s1_ptp_resp_rec.type      = 3u;
    s1_ptp_resp_rec.txid      = s1_ptp_cmd_rec.txid;
    s1_ptp_resp_rec.params[0] = p0;
    s1_ptp_resp_rec.params[1] = p1;
    s1_ptp_resp_rec.params[2] = p2;
    s1_ptp_resp_rec.params[3] = p3;
    s1_ptp_resp_rec.params[4] = p4;
}

/* Called via 4-byte BL at 0x1c66d9a; returns PTP response code in r0.
 * Execution resumes at 0x1c66d9e: strh r0, [r4, #6]; b.n 0x1c66fe0. */
uint32_t glue_ptp_default_hook(void) {
    uint16_t op = s1_ptp_cmd_rec.code;

    if (op == PTP_OP_LUT_STATUS) { /* 0x9F01: status + buffer pointers for 0x9F03 */
        set_resp_params(5u,
                        g_state.magic,
                        g_state.upload_hits,
                        g_state.poc_mode,
                        (uint32_t)(uintptr_t)&g_state,
                        (uint32_t)(uintptr_t)g_captured_orig_words);
        return PTP_RC_OK;
    }

    if (op == PTP_OP_LUT_STREAM) { /* 0x9F02: quick PoC mode switch / custom word poke */
        uint32_t mode = s1_ptp_cmd_rec.params[0];
        if (mode <= 4u) {
            g_state.poc_mode = mode;
            set_resp_params(2u, g_state.poc_mode, g_state.upload_hits, 0u, 0u, 0u);
            return PTP_RC_OK;
        }
        /* mode == 0x100: write 1 custom 32-bit word: params[1]=idx(0..728), params[2]=word */
        if (mode == 0x100u && s1_ptp_cmd_rec.params[1] < S1_ISP_LUT_MAX_WORDS) {
            uint32_t idx = s1_ptp_cmd_rec.params[1];
            g_custom_lut_words[idx] = s1_ptp_cmd_rec.params[2];
            set_resp_params(2u, idx, g_custom_lut_words[idx], 0u, 0u, 0u);
            return PTP_RC_OK;
        }
        return PTP_RC_INVALID_PARAM;
    }

    if (op == PTP_OP_DIAG_MEM) { /* 0x9F03: aligned read of four words */
        uint32_t addr = s1_ptp_cmd_rec.params[0];
        uint32_t dir  = s1_ptp_cmd_rec.params[1];
        if (dir != 0u) {
            return PTP_RC_INVALID_PARAM;
        }

        uint32_t out[4];
        out[0] = 0u;
        out[1] = 0u;
        out[2] = 0u;
        out[3] = 0u;
        if (hal_diag_read(addr, (uint8_t *)out, sizeof(out)) != 0) {
            return PTP_RC_INVALID_PARAM;
        }
        set_resp_params(4u, out[0], out[1], out[2], out[3], 0u);
        return PTP_RC_OK;
    }

    /* Fall through to stock behavior */
    s1_ptp_resp_rec.length = 12u;
    return PTP_RC_UNSUPPORTED;
}

/* -------- V2.40 hook installation -------- */

static void write_veneer(volatile uint32_t *slot, const uint16_t hw[4]) {
    slot[0] = ((uint32_t)hw[1] << 16) | hw[0];
    slot[1] = ((uint32_t)hw[3] << 16) | hw[2];
    hal_dcache_clean((const void *)slot, 2u * sizeof(*slot));
}

static void write_site(volatile uint16_t *site, const uint16_t hw[2]) {
    site[0] = hw[0];
    site[1] = hw[1];
    hal_dcache_clean((const void *)site, 2u * sizeof(*site));
}

int glue_install_hooks_at(volatile uint16_t *isp_site, volatile uint32_t *isp_veneer,
                          volatile uint16_t *ptp_site, volatile uint32_t *ptp_veneer,
                          uint32_t isp_target_addr, uint32_t ptp_target_addr) {
    if (g_installed_hooks.isp_site) {
        return S1_GLUE_ERR_ALREADY_INSTALLED;
    }
    if (!isp_site || !isp_veneer || !ptp_site || !ptp_veneer ||
        (((uintptr_t)isp_site | (uintptr_t)ptp_site) & 1u) ||
        (((uintptr_t)isp_veneer | (uintptr_t)ptp_veneer) & 3u)) {
        return S1_GLUE_ERR_ALIGN;
    }

    uint16_t isp_abs[4], ptp_abs[4];
    if (encode_thumb2_abs_veneer(S1_VENEER_ISP_ADDR, isp_target_addr, isp_abs) != S1_GLUE_OK ||
        encode_thumb2_abs_veneer(S1_VENEER_PTP_ADDR, ptp_target_addr, ptp_abs) != S1_GLUE_OK) {
        return S1_GLUE_ERR_ALIGN;
    }

    uint16_t isp_bl[2], ptp_bl[2], exp_isp[2];
    if (encode_thumb2_bl(S1_PATCH_ISP_LUT_BL_ADDR, S1_VENEER_ISP_ADDR, isp_bl) != 0 ||
        encode_thumb2_bl(S1_PATCH_PTP_DEFAULT_ADDR, S1_VENEER_PTP_ADDR, ptp_bl) != 0 ||
        encode_thumb2_bl(S1_PATCH_ISP_LUT_BL_ADDR, S1_ISP_LUT_ORIG_TARGET, exp_isp) != 0) {
        return S1_GLUE_ERR_RANGE;
    }

    for (size_t i = 0; i < S1_VENEER_GUARD_WORDS; ++i) {
        if (isp_veneer[i] != UINT32_MAX || ptp_veneer[i] != UINT32_MAX) {
            return S1_GLUE_ERR_SLOT_OCCUPIED;
        }
    }

    uint16_t isp_hw0 = isp_site[0];
    uint16_t isp_hw1 = isp_site[1];
    uint16_t ptp_hw0 = ptp_site[0];
    uint16_t ptp_hw1 = ptp_site[1];
    if (isp_hw0 != exp_isp[0] || isp_hw1 != exp_isp[1] ||
        ptp_hw0 != S1_PTP_DEFAULT_ORIG_HW0 || ptp_hw1 != S1_PTP_DEFAULT_ORIG_HW1) {
        return S1_GLUE_ERR_SITE_MISMATCH;
    }

    g_installed_hooks.isp_site = isp_site;
    g_installed_hooks.isp_veneer = isp_veneer;
    g_installed_hooks.ptp_site = ptp_site;
    g_installed_hooks.ptp_veneer = ptp_veneer;
    g_installed_hooks.isp_original[0] = isp_hw0;
    g_installed_hooks.isp_original[1] = isp_hw1;
    g_installed_hooks.ptp_original[0] = ptp_hw0;
    g_installed_hooks.ptp_original[1] = ptp_hw1;

    write_veneer(isp_veneer, isp_abs);
    write_veneer(ptp_veneer, ptp_abs);
    write_site(isp_site, isp_bl);
    write_site(ptp_site, ptp_bl);
    hal_icache_sync();
    return S1_GLUE_OK;
}

int glue_install_hooks(void) {
    return glue_install_hooks_at((volatile uint16_t *)(uintptr_t)S1_PATCH_ISP_LUT_BL_ADDR,
                                 (volatile uint32_t *)(uintptr_t)S1_VENEER_ISP_ADDR,
                                 (volatile uint16_t *)(uintptr_t)S1_PATCH_PTP_DEFAULT_ADDR,
                                 (volatile uint32_t *)(uintptr_t)S1_VENEER_PTP_ADDR,
                                 (uint32_t)(uintptr_t)glue_isp_lut_upload_proxy,
                                 (uint32_t)(uintptr_t)glue_ptp_default_hook);
}

int glue_uninstall_hooks(void) {
    if (!g_installed_hooks.isp_site) {
        return S1_GLUE_OK;
    }

    write_site(g_installed_hooks.isp_site, g_installed_hooks.isp_original);
    write_site(g_installed_hooks.ptp_site, g_installed_hooks.ptp_original);
    hal_icache_sync();

    const uint16_t erased[4] = {UINT16_MAX, UINT16_MAX, UINT16_MAX, UINT16_MAX};
    write_veneer(g_installed_hooks.isp_veneer, erased);
    write_veneer(g_installed_hooks.ptp_veneer, erased);
    g_installed_hooks.isp_site = NULL;
    return S1_GLUE_OK;
}
