/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef MC892_JPEG_CDU_H
#define MC892_JPEG_CDU_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define TYPE_MC892_JPEG_CDU "mc892-jpeg-cdu"
#define MC892_JPEG_CDU0_BASE UINT32_C(0x7c064000)
#define MC892_JPEG_CDU0_SIZE UINT32_C(0x1000)
#define MC892_JPEG_CDU1_BASE UINT32_C(0x7c074000)
#define MC892_JPEG_CDU1_SIZE UINT32_C(0x1000)
#define MC892_JPEG_CDU2_BASE UINT32_C(0x7c080000)
#define MC892_JPEG_CDU2_SIZE UINT32_C(0x1000)
#define MC892_JPEG_CDU3_BASE UINT32_C(0x7c090000)
#define MC892_JPEG_CDU3_SIZE UINT32_C(0x1000)
#define MC892_JPEG_CTRL_BASE UINT32_C(0x7c156000)
#define MC892_JPEG_CTRL_SIZE UINT32_C(0x54)
#define MC892_JPEG_JPU_BASE UINT32_C(0x7c157000)
#define MC892_JPEG_JPU_SIZE UINT32_C(0x1000)

#define MC892_JPEG_CDU_CHANNELS 4u
#define MC892_JPEG_CDU0_INTID 320u
#define MC892_JPEG_CDU1_INTID 323u
#define MC892_JPEG_CDU2_INTID 326u
#define MC892_JPEG_CDU3_INTID 329u

typedef struct MC892JPEGCDU MC892JPEGCDU;

/* A NULL buffer probes the entire readable RAM span. A successful probe
 * must remain valid through the synchronous prefix read. Callbacks run
 * serially and must not reenter the core. A NULL write buffer preflights a
 * writable RAM span; its result holds for all row writes in the same step. */
typedef bool (*MC892JPEGDMARead)(void *opaque, uint64_t address,
                                uint8_t *buffer, size_t bytes);
typedef bool (*MC892JPEGDMAWrite)(void *opaque, uint64_t address,
                                 const uint8_t *buffer, size_t bytes);
typedef void (*MC892JPEGIRQ)(void *opaque, unsigned intid, bool level);

MC892JPEGCDU *mc892_jpeg_cdu_new(MC892JPEGDMARead dma, MC892JPEGDMAWrite write,
                               MC892JPEGIRQ irq, void *opaque);
void mc892_jpeg_cdu_free(MC892JPEGCDU *s);
void mc892_jpeg_cdu_reset(MC892JPEGCDU *s);
/* Absolute addresses. Aligned LE32, except the JPU +0x04c LE16 read. */
bool mc892_jpeg_cdu_read(const MC892JPEGCDU *s, uint64_t addr, unsigned size,
                       uint32_t *value);
bool mc892_jpeg_cdu_write(MC892JPEGCDU *s, uint64_t addr, unsigned size,
                        uint32_t value);
/* Retire the currently busy jobs. Reads never advance work. */
void mc892_jpeg_cdu_step(MC892JPEGCDU *s);

#ifndef MC892_STANDALONE
struct Object;
struct MemoryRegion;
struct DeviceState;
typedef struct MC892JPEGCDUDevice MC892JPEGCDUDevice;
MC892JPEGCDUDevice *mc892_jpeg_cdu_init(struct Object *parent,
                                     struct MemoryRegion *sysmem,
                                     struct DeviceState *gic,
                                     bool encode_fixture);
#endif

#endif
