#ifndef S1_PATCH_SITES_H
#define S1_PATCH_SITES_H

#include <stdint.h>

/* Patch Site 1: Sole call site to 0x33873e (program) */
#define S1_PATCH_ISP_LUT_BL_ADDR    0x0057B1E4u
#define S1_ISP_LUT_ORIG_TARGET     0x0033873Eu
#define S1_VENEER_ISP_ADDR         0x00E02000u

/* Patch Site 2: Default unknown-opcode branch in 0x1c66bbc (postboot5) */
#define S1_PATCH_PTP_DEFAULT_ADDR  0x01C66D9Au
#define S1_PTP_DEFAULT_ORIG_HW0    0xF242u /* movw r0, #0x2005 */
#define S1_PTP_DEFAULT_ORIG_HW1    0x0005u
#define S1_VENEER_PTP_ADDR         0x01CB0000u
#define S1_VENEER_GUARD_WORDS      4u

/* Backup call sites for 0x54f088 (0x7c19d000 6x17 table), if needed */
#define S1_BACKUP_7C19_BL_ADDR_1    0x0039B6C8u
#define S1_BACKUP_7C19_BL_ADDR_2    0x00600598u

enum s1_glue_result {
    S1_GLUE_OK = 0,
    S1_GLUE_ERR_ALIGN = -1,
    S1_GLUE_ERR_RANGE = -2,
    S1_GLUE_ERR_SLOT_OCCUPIED = -3,
    S1_GLUE_ERR_SITE_MISMATCH = -4,
    S1_GLUE_ERR_ALREADY_INSTALLED = -5,
};

/* Thumb-2 32-bit BL encoder (target & pc must be within +-16 MiB) */
static inline int encode_thumb2_bl(uint32_t pc, uint32_t target, uint16_t out_hw[2]) {
    int32_t off = (int32_t)((target & ~1u) - (pc + 4u));
    if (off < -16777216 || off > 16777214 || (off & 1)) {
        return -1;
    }
    uint32_t u  = (uint32_t)off;
    uint32_t s  = (u >> 24) & 1u;
    uint32_t i1 = (u >> 23) & 1u;
    uint32_t i2 = (u >> 22) & 1u;
    uint32_t j1 = (~(i1 ^ s)) & 1u;
    uint32_t j2 = (~(i2 ^ s)) & 1u;
    uint32_t imm10 = (u >> 12) & 0x3FFu;
    uint32_t imm11 = (u >> 1)  & 0x7FFu;

    out_hw[0] = (uint16_t)(0xF000u | (s << 10) | imm10);
    out_hw[1] = (uint16_t)(0xD000u | (j1 << 13) | (j2 << 11) | imm11);
    return 0;
}

static inline int encode_thumb2_abs_veneer(uint32_t veneer_addr, uint32_t target_addr,
                                          uint16_t out_hw[4]) {
    if ((veneer_addr & 3u) != 0u) {
        return S1_GLUE_ERR_ALIGN;
    }

    uint32_t t = target_addr | 1u;
    out_hw[0] = 0xF8DFu; /* ldr.w pc, [pc, #0] */
    out_hw[1] = 0xF000u;
    out_hw[2] = (uint16_t)(t & 0xFFFFu);
    out_hw[3] = (uint16_t)(t >> 16);
    return S1_GLUE_OK;
}

/* The caller serializes patch operations and quiesces execution at both sites
 * and veneers on all cores. The PTP site spans two aligned words. */
int glue_install_hooks(void);
int glue_uninstall_hooks(void);

/* Use the V2.40 virtual addresses for encoding and these pointers for access. */
int glue_install_hooks_at(volatile uint16_t *isp_site, volatile uint32_t *isp_veneer,
                          volatile uint16_t *ptp_site, volatile uint32_t *ptp_veneer,
                          uint32_t isp_target_addr, uint32_t ptp_target_addr);

void hal_icache_sync(void);

#endif
