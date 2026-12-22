/* DC-S1 (MC892 V2.40) Hardened Resident LUT Payload ABI.
 *
 * Resident window: 0x00E04000..0x00E06C00 (0x2C00 = 11,264 B, RW+X section
 * 0x00E15C06, 0xFF-erased at retail steady state).
 *   0x00E04000..0x00E04053 : g_ctx (84 B)
 *   0x00E04054..0x00E040AB : Stage-1 self-contained block-write stub (<= 88 B)
 *   0x00E040AC..0x00E046AF : Stage-2 .text + .rodata (<= 1,540 B)
 *   0x00E046B0..0x00E05FFF : .bss snapshots (6,468 B <= 6,480 B)
 *   0x00E06000..0x00E06BA7 : .s1l staging buffer (2,984 B, 88 B spare)
 */
#ifndef S1_LUT39_H
#define S1_LUT39_H

#include <stdint.h>

#define S1L1_MAGIC          0x314C3153u   /* "S1L1" little-endian */
#define S1L1_HDR_BYTES      64u
#define S1L1_LV_BYTES       2920u         /* 4 B BEEF header + 729 * 4 B */
#define S1L1_FLAG_BEEF9_LV  (1u << 0)

#define LV_MAGIC            0xBEEFu
#define LV_VERSION          1u

#define SLOT_ID1            0x00166C00u
#define SLOT_ID2            0x00167800u

#define LUT_SET_ENTRY       0x0056C3AEu   /* void (output, type, slot_id, force) */
#define GATE_RECOMPUTE      0x004D40E8u   /* int  (mode) */
#define CACHE_CLEAN_RANGE   0x005B767Cu   /* int  (va, unused, len) 64 B aligned */

#define HOOK_SITE_VA        0x01C52600u   /* cold opcode-0x3A handler entry */
#define HOOK_ORIG_HW0       0xE92Du       /* stmdb sp!, {r0, r4..fp, lr} */
#define HOOK_ORIG_HW1       0x4FF1u

#define REG_STATE_A         0x02823474u   /* per-output type/id words, 0x28 B */
#define REG_CAP             0x028234A4u   /* 3 x 15 B capability rows, snap 0x40 B */
#define REG_STATE_B         0x028234D4u   /* per-mode slot existence bits, 0x18 B */
#define REG_GATE            0x0282363Cu   /* setting records 2/3, 3 x 0xA0 B */
#define REG_SLOTCTL         0x026CE110u   /* 0x026CE11C active bits, 0x14 B */

#define RPC_SUB_BLOCK_WRITE  0x01u        /* handled in Stage-1 */
#define RPC_SUB_LUT_INIT     0x02u
#define RPC_SUB_LUT_APPLY    0x03u
#define RPC_SUB_LUT_BYPASS   0x04u
#define RPC_SUB_LUT_SHUTDOWN 0x05u
#define RPC_SUB_GET_STATUS   0x06u
#define RPC_SUB_UNHOOK_SELF  0x07u        /* shutdown + restore 0x01C52600 + SMP sync */

enum lut39_result {
    LUT39_OK           = 0,
    LUT39_ERR_NOT_INIT = -1,
    LUT39_ERR_ARG      = -2,
    LUT39_ERR_MAGIC    = -3,
    LUT39_ERR_VERSION  = -4,
    LUT39_ERR_FLAGS    = -5,
    LUT39_ERR_LV_SIZE  = -6,
    LUT39_ERR_CRC      = -7,
    LUT39_ERR_PAYLOAD  = -8,
    LUT39_ERR_ALIGN    = -9,
};

struct lut39_ctx {
    uint32_t magic;          /* 0x4C555439 "9TUL" once init succeeded */
    uint32_t initialized;
    uint32_t active_slot;    /* 1 or 2 while armed, 0 after bypass/shutdown */
    uint32_t apply_ok;
    uint32_t apply_err;
    uint32_t crc_rejects;
    uint32_t bypass_calls;
    uint32_t last_crc;
    uint32_t last_error;
    uint32_t snapshot_ok;
    uint32_t restore_ok;
    uint32_t activate_rc[3];
    uint32_t reserved[6];    /* reserved[4] @ 0x00E04050 = reply_seq */
};

int lut_init(void);
int lut_apply_s1l(const uint8_t *s1l_buf, uint32_t s1l_len, uint32_t out_mask);
int lut_bypass(uint32_t out_mask);
int lut_shutdown(void);
int lut_unhook_self(void);

#endif /* S1_LUT39_H */
