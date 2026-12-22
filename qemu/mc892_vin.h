/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef MC892_VIN_H
#define MC892_VIN_H

#include "qemu/typedefs.h"

void mc892_vin_init(Object *owner, MemoryRegion *sysmem, DeviceState *gic,
                    unsigned field_hz);

#endif
