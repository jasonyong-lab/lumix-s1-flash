#ifndef MC892_USBCHARGE_H
#define MC892_USBCHARGE_H

#include "qemu/typedefs.h"
#include "mc892_dwc3.h"

Chardev *mc892_usbcharge_create(MC892DWC3 *usb);
void mc892_usbcharge_reset(Chardev *chr);

#endif
