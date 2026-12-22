/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef MC892_DWC3_H
#define MC892_DWC3_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define TYPE_MC892_DWC3 "mc892-dwc3"
#define MC892_DWC3_BASE UINT32_C(0x7c200000)
#define MC892_DWC3_SIZE UINT32_C(0x70000)
#define MC892_DWC3_INTID 151u
#define MC892_DWC3_ENDPOINTS 16u

typedef struct MC892DWC3 MC892DWC3;

/* A NULL buffer probes the entire range in the given direction. A successful
 * probe must stay valid through the synchronous DMA operation. Callbacks must
 * not reenter the core. All entry points run serially (under the BQL in QEMU).
 */
typedef bool (*MC892DWC3DMA)(void *opaque, uint64_t address, uint8_t *buffer,
                           size_t bytes, bool to_guest);
typedef void (*MC892DWC3IRQ)(void *opaque, unsigned intid, bool level);

MC892DWC3 *mc892_dwc3_new(MC892DWC3DMA dma, MC892DWC3IRQ irq, void *opaque);
void mc892_dwc3_free(MC892DWC3 *s);
void mc892_dwc3_reset(MC892DWC3 *s);
/* Absolute physical addresses. The MMIO interface accepts aligned LE32 only. */
bool mc892_dwc3_read(const MC892DWC3 *s, uint64_t addr, unsigned size,
                     uint32_t *value);
bool mc892_dwc3_write(MC892DWC3 *s, uint64_t addr, unsigned size, uint32_t value);

typedef enum {
    MC892_DWC3_HIGH = 0,
    MC892_DWC3_FULL = 1,
    MC892_DWC3_LOW = 2,
    MC892_DWC3_SUPER = 4,
} MC892DWC3Speed;

/* Attach now or on RUN_STOP. Link bring-up and bus reset emit Reset followed
 * by ConnectDone at the negotiated speed.
 */
bool mc892_dwc3_host_connect(MC892DWC3 *s, MC892DWC3Speed speed);
void mc892_dwc3_host_disconnect(MC892DWC3 *s);
bool mc892_dwc3_host_reset(MC892DWC3 *s);
bool mc892_dwc3_host_attached(const MC892DWC3 *s);

typedef enum {
    MC892_DWC3_SETUP, MC892_DWC3_OUT, MC892_DWC3_IN,
} MC892DWC3Token;

typedef enum {
    MC892_DWC3_EMPTY, MC892_DWC3_OK, MC892_DWC3_PENDING, MC892_DWC3_BUSY,
    MC892_DWC3_STALL, MC892_DWC3_OFFLINE, MC892_DWC3_INVALID,
    MC892_DWC3_DMA_ERROR, MC892_DWC3_CANCELLED, MC892_DWC3_NO_SPACE,
} MC892DWC3Result;

/* Each physical EP has one slot until take(), including after completion.
 * queue() returns OK when accepted. OUT/SETUP copy the caller's data. IN takes
 * a NULL pointer and size is the maximum to read. EP is 2*num + direction.
 * take() returns the transfer result and actual bytes. A too-small IN buffer
 * returns NO_SPACE and the required size without consuming the result.
 */
MC892DWC3Result mc892_dwc3_host_queue(MC892DWC3 *s, unsigned ep,
                                    MC892DWC3Token token, const uint8_t *data,
                                    size_t size);
MC892DWC3Result mc892_dwc3_host_take(MC892DWC3 *s, unsigned ep, uint8_t *data,
                                   size_t capacity, size_t *actual);

#ifndef MC892_STANDALONE
/* /machine/mc892-dwc3 QMP: host-link accepts connect-hs, connect-ss, reset,
 * and disconnect. Set host-ep<N> to queue, get it to take one result, and
 * get state to inspect the controller without consuming anything.
 */
#define MC892_DWC3_QMP_MAX_TRANSFER (64u * 1024u)
struct Object;
struct MemoryRegion;
struct DeviceState;
typedef struct MC892DWC3Device MC892DWC3Device;
MC892DWC3Device *mc892_dwc3_init(struct Object *parent,
                                struct MemoryRegion *sysmem,
                                struct DeviceState *gic, bool host_at_power_on);
MC892DWC3 *mc892_dwc3_get_core(MC892DWC3Device *d);
#endif

#endif
