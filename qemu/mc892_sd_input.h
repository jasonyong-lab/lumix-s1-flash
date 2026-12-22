/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef MC892_SD_INPUT_H
#define MC892_SD_INPUT_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define MC892_SD_BASE UINT32_C(0x7c300000)
#define MC892_SDMA_BASE UINT32_C(0x7c300800)
#define MC892_CD_PAD UINT32_C(0x7f080410)
#define MC892_ADC_BASE UINT32_C(0x7f030000)
#define MC892_ADC_SIZE 0x5cu
#define MC892_SD_SECTOR 512u
#define MC892_KEY_PADS 17u
#define MC892_INPUT_PADS (MC892_KEY_PADS + 1u)
extern const uint32_t mc892_key_pads[MC892_KEY_PADS];

/* The callback validates the ENTIRE guest range before changing either side. */
typedef bool (*MC892SDTransfer)(void *opaque, uint32_t addr, uint8_t *buf,
                                size_t count, bool to_guest);
typedef void (*MC892SDIRQ)(void *opaque, unsigned intid, bool level);
typedef struct {
    uint32_t host[0x800 / 4], dma[0x400 / 4];
    uint32_t adc[3][MC892_ADC_SIZE / 4], pad[MC892_INPUT_PADS], cd;
    uint16_t samples[3][12], injected[3];
    uint64_t sample_updates[3][12], injected_conversions[3][12];
    uint64_t cmd24, cmd25, written_sectors;
    unsigned levels, driven;
    uint8_t *image;                 /* Borrowed memory, or an owned regular fd. */
    int fd;
    uint64_t bytes;
    uint32_t lba, blocks;           /* Latched on the data command doorbell. */
    bool reading, writable, present, app_cmd, pending, have_mode, have_addr, irq_level;
    MC892SDTransfer transfer;
    MC892SDIRQ irq;
    void *opaque;
} MC892SDInput;

void mc892_sd_core_init(MC892SDInput *s, MC892SDTransfer transfer,
                        MC892SDIRQ irq, void *opaque);
void mc892_sd_reset(MC892SDInput *s);
bool mc892_sd_attach_memory(MC892SDInput *s, uint8_t *image, size_t bytes,
                            bool writable);
bool mc892_sd_attach_file(MC892SDInput *s, const char *path, bool writable);
bool mc892_sd_set_present(MC892SDInput *s, bool present);
void mc892_sd_detach(MC892SDInput *s);
bool mc892_sd_read(MC892SDInput *s, uint64_t addr, unsigned size, uint64_t *out);
bool mc892_sd_write(MC892SDInput *s, uint64_t addr, unsigned size, uint64_t value);

/* Firmware channel numbers: 0..11, 20..26 and 27..30, respectively. */
bool mc892_set_adc_sample(MC892SDInput *s, unsigned bank, unsigned ch, unsigned value);
bool mc892_set_pad_level(MC892SDInput *s, uint32_t addr, unsigned level);
bool mc892_input_key(MC892SDInput *s, unsigned pad, bool pressed, bool active_high);
bool mc892_input_dial(MC892SDInput *s, unsigned sample);

struct Object;
struct MemoryRegion;
struct DeviceState;
void mc892_sd_input_init(struct Object *owner, struct MemoryRegion *sysmem,
                         struct DeviceState *gic);
#endif
