// contracts/lut_wire_v1.h
#ifndef LUT_WIRE_V1_H
#define LUT_WIRE_V1_H
#include <stdint.h>

#define LUT_WIRE_MAGIC      0x54554C31u /* "1LUT" */
#define LUT_WIRE_VERSION    1u

#define PTP_OP_LUT_STATUS   0x9F01u
#define PTP_OP_LUT_STREAM   0x9F02u
#define PTP_OP_DIAG_MEM     0x9F03u

#define LUT_FLAG_ENABLE     (1u << 0)
#define LUT_FLAG_COMMIT_NOW (1u << 1)
#define LUT_FLAG_BYPASS     (1u << 2)

typedef struct __attribute__((packed)) {
    uint32_t magic;
    uint16_t version;
    uint8_t  grid_size;     /* 17 or 33 */
    uint8_t  pixel_fmt;     /* 0=RGB12_PAD16, 1=RGB10_PACKED, 2=RGB16 */
    uint32_t payload_size;
    uint32_t crc32;
    uint32_t flags;
    uint8_t  reserved[12];
} lut_wire_hdr_t;           /* 32 bytes */

typedef struct __attribute__((packed)) {
    uint32_t magic;
    uint32_t active_profile_id;
    uint32_t active_lut_crc;
    uint32_t commit_counter;
    uint32_t reload_counter;
    uint16_t strength_permille; /* 0..1000 */
    uint16_t state_flags;
    uint32_t target_buf_addr;
    uint8_t  reserved[36];
} lut_status_resp_t;        /* 64 bytes */

#endif
