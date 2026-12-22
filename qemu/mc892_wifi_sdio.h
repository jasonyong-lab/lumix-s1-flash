/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef MC892_WIFI_SDIO_H
#define MC892_WIFI_SDIO_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define TYPE_MC892_WIFI_SDIO "mc892-wifi-sdio"
#define MC892_WIFI_SDIO_BASE 0x7c304000u
#define MC892_WIFI_SDIO_SIZE 0x1000u
#define MC892_WIFI_SDIO_INTID0 91u
#define MC892_WIFI_SDIO_INTID1 92u

typedef struct MC892WifiSDIO MC892WifiSDIO;

/* A NULL buffer probes the entire RAM span in the indicated direction.
 * to_guest means a card read. A successful probe must stay valid through
 * the subsequent transfer. Callbacks are synchronous and must not reenter. */
typedef bool (*MC892WifiSDIODMA)(void *opaque, uint64_t address,
                               uint8_t *buffer, size_t bytes, bool to_guest);
typedef void (*MC892WifiSDIOIRQ)(void *opaque, unsigned intid, bool level);

MC892WifiSDIO *mc892_wifi_sdio_new(MC892WifiSDIODMA dma, MC892WifiSDIOIRQ irq,
                                  void *opaque);
void mc892_wifi_sdio_free(MC892WifiSDIO *s);
void mc892_wifi_sdio_reset(MC892WifiSDIO *s);
/* Absolute addresses and aligned little-endian 32-bit accesses. */
bool mc892_wifi_sdio_read(MC892WifiSDIO *s, uint64_t address, unsigned size,
                         uint32_t *value);
bool mc892_wifi_sdio_write(MC892WifiSDIO *s, uint64_t address, unsigned size,
                          uint32_t value);

#ifndef MC892_STANDALONE
struct Object;
struct MemoryRegion;
struct DeviceState;
typedef struct MC892WifiSDIODevice MC892WifiSDIODevice;
MC892WifiSDIODevice *mc892_wifi_sdio_init(struct Object *parent,
                                        struct MemoryRegion *sysmem,
                                        struct DeviceState *gic);
#endif

#endif
