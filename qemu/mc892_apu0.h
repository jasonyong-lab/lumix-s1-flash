/* SPDX-License-Identifier: GPL-2.0-or-later */
/* MC892 V2.40 APU0 bus interface. */
#ifndef HW_ARM_MC892_APU0_H
#define HW_ARM_MC892_APU0_H

#include "exec/memory.h"

typedef struct MC892APU0 MC892APU0;

#define MC892_APU0_CONTROL_BANK   0x7c140000u
#define MC892_APU0_CONTROL_OFFSET 0x71cu

MC892APU0 *mc892_apu0_create(Object *owner, MemoryRegion *system_memory);
void mc892_apu0_reset(MC892APU0 *s);
/* A falling reset edge schedules execution. The bus windows survive a reset. */
void mc892_apu0_control(MC892APU0 *s, uint32_t old_word, uint32_t new_word);

/* BQL held. Accept a slot-3 request once the retail runtime poll is reached. */
bool mc892_apu0_trigger_slot(MC892APU0 *s, unsigned slot);
/* BQL held. Route the board GPIO request and strobe to their APU vectors. */
bool mc892_apu0_bis_gpio_edge(MC892APU0 *s, unsigned slot);
/* BQL held. Forward SSP2's combined, level-sensitive IRQ to slot 4. */
void mc892_apu0_set_ssp2_irq(MC892APU0 *s, bool level);

/* Byte-addressed transfers. Return false to report an unsuccessful access.
 * NULL restores the system-memory backend. The core owns no callback state. */
typedef bool (*MC892APU0Bus)(void *opaque, uint32_t address, unsigned size,
                            bool write, uint32_t *value);
void mc892_apu0_set_bus(MC892APU0 *s, MC892APU0Bus bus, void *opaque);

#endif
