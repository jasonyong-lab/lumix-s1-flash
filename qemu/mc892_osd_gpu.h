/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef MC892_OSD_GPU_H
#define MC892_OSD_GPU_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define MC892_PIPELINE_BASE UINT32_C(0x7c050000)
#define MC892_DMP_BASE UINT32_C(0x7c168000)
#define MC892_DMP_SIZE 0x20f4u
#define MC892_LCD_STATUS UINT32_C(0x7c050ef0)
#define MC892_LCD_SYS_STATUS UINT32_C(0x7c00011c)
#define MC892_LCD_MODE UINT32_C(0x7c050efc)
#define MC892_LCD_AUX_BASE UINT32_C(0x7c05ab00)
#define MC892_LCD_AUX_SIZE 0xb4u
#define MC892_RENDER_WIDTH 1664u
#define MC892_RENDER_HEIGHT 1200u

typedef void (*MC892DisplayIRQ)(void *opaque, unsigned intid, bool level);
typedef bool (*MC892FrameRead)(void *opaque, uint64_t address, void *dst,
                               size_t bytes);

typedef struct {
    void *opaque;
    bool (*range)(void *opaque, uint64_t address, uint64_t bytes, bool write);
    MC892FrameRead read;
    bool (*write)(void *opaque, uint64_t address, const void *src, size_t bytes);
} MC892DMPMemory;

typedef struct {
    uint64_t decoded_packets, completed_jobs, rendered_jobs, pixels_written;
    uint64_t skipped_primitives, failed_jobs, rejected_batches;
    uint32_t last_target;
} MC892DMPStats;

#define MC892_DMP_GRADIENT_ENTRIES 128u

typedef struct {
    uint32_t words[0x1b6];
    bool written[0x1b6];
    uint32_t gradient[MC892_DMP_GRADIENT_ENTRIES];
    unsigned gradient_next;
    bool gradient_upload;
} MC892DMPBank;

typedef struct {
    uint32_t address, pairs;
} MC892DMPList;

typedef struct {
    uint32_t regs[MC892_DMP_SIZE / 4], lcd_status, lcd_sys_status, lcd_mode;
    uint32_t lcd_aux[MC892_LCD_AUX_SIZE / 4];
    uint64_t dmp_write_count, dmp_submissions[4];
    unsigned pending, active_irq, vd_pending;
    bool drain, external_sync;
    MC892DisplayIRQ irq;
    void *opaque;
    MC892DMPMemory dmp_memory;
    MC892DMPStats dmp_stats;
    MC892DMPBank dmp_banks[2];
    MC892DMPList dmp_lists[2];
    unsigned dmp_ready;
} MC892OSD;

void mc892_osd_core_init(MC892OSD *s, MC892DisplayIRQ irq, void *opaque);
/* Range must certify the entire span as RAM before either transfer callback. */
void mc892_osd_set_dmp_memory(MC892OSD *s, MC892DMPMemory memory);
void mc892_osd_reset(MC892OSD *s);
bool mc892_osd_read(MC892OSD *s, uint64_t addr, unsigned size, uint32_t *value);
bool mc892_osd_write(MC892OSD *s, uint64_t addr, unsigned size, uint32_t value);
bool mc892_osd_vd(MC892OSD *s, unsigned intid, bool status27);
void mc892_osd_vd_pair(MC892OSD *s, bool status27);

typedef enum {
    MC892_RGBA, MC892_RGB565_LE, MC892_YUYV422
} MC892PixelFormat;

typedef struct {
    uint64_t address;
    uint32_t width, height, stride; /* Zero stride selects tightly packed rows. */
    MC892PixelFormat format;
} MC892Frame;

/* Zero means invalid. Output omits source row padding. */
size_t mc892_frame_size(const MC892Frame *frame);
bool mc892_frame_capture(const MC892Frame *frame, MC892FrameRead read_guest,
                         void *opaque, uint8_t *dst, size_t capacity);

struct Object;
struct MemoryRegion;
struct DeviceState;
typedef struct MC892DisplayDevice MC892DisplayDevice;
MC892DisplayDevice *mc892_osd_gpu_init(struct Object *owner,
                                      struct MemoryRegion *sysmem,
                                      struct DeviceState *gic);
/* Observe a completed write to the pipeline bank without taking over readback. */
void mc892_osd_display_write(MC892DisplayDevice *d, const uint8_t *bank,
                             uint32_t offset, unsigned size);
#endif
