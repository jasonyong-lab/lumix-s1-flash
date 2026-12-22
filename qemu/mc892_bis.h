/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_ARM_MC892_BIS_H
#define HW_ARM_MC892_BIS_H

#include "hw/ssi/ssi.h"

typedef struct MC892BIS MC892BIS;
typedef bool (*MC892BISShift)(void *opaque, uint16_t mosi, uint16_t *miso);

MC892BIS *mc892_bis_create(Object *parent, SSIBus *bus);
bool mc892_bis_ready(const MC892BIS *s);
void mc892_bis_boot_control(MC892BIS *s, unsigned pin, bool level);
void mc892_bis_connect_runtime(MC892BIS *s, MC892BISShift shift, void *opaque);
void mc892_bis_runtime_feedback(MC892BIS *s, bool level);

#endif
