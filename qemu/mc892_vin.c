/* SPDX-License-Identifier: GPL-2.0-or-later */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "qemu/timer.h"
#include "exec/memory.h"
#include "hw/irq.h"
#include "hw/qdev-core.h"
#include "sysemu/reset.h"
#include "mc892_vin.h"

#define VIN_CONTROL 0x7b193400
#define VIN_ARM 0x7b193448
#define VIN_CONFIG 0x7b197020
#define VIN_FIELD_END 0x7b19b008

/* Keep the rest of the loader2 aperture backed by the existing RAM. */
static const struct {
    hwaddr base;
    unsigned size;
} vin_windows[] = {
    { VIN_CONTROL, 0x4c },
    { 0x7b196800, 4 }, { 0x7b196914, 4 }, { 0x7b196950, 8 },
    { 0x7b196960, 0x3c }, { 0x7b1969a0, 8 }, { 0x7b1969bc, 8 },
    { 0x7b196c88, 4 },
    { VIN_CONFIG, 4 },
    { 0x7b1976ac, 4 }, { 0x7b1977fc, 8 }, { 0x7b19794c, 12 },
    { VIN_FIELD_END, 4 },
};

typedef struct MC892Vin MC892Vin;

typedef struct {
    MemoryRegion mr;
    MC892Vin *vin;
    hwaddr base;
    uint8_t data[0x4c];
} VinWindow;

struct MC892Vin {
    Object parent;
    VinWindow windows[ARRAY_SIZE(vin_windows)];
    QEMUTimer *timer;
    qemu_irq fields[2];
    int64_t half_field_ns;
    unsigned next_irq;
    bool armed;
    bool configured;
    bool end_pending;
};

static void vin_tick(void *opaque)
{
    MC892Vin *s = opaque;
    int64_t interval = s->half_field_ns;

    if (s->next_irq == 0 && s->end_pending) {
        /* Coalesce fields while the previous end event is unserviced. */
        qemu_irq_pulse(s->fields[1]);
        interval *= 2;
    } else {
        s->end_pending = s->next_irq == 1;
        qemu_irq_pulse(s->fields[s->next_irq]);
        s->next_irq ^= 1;
    }
    timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + interval);
}

static uint64_t vin_read(void *opaque, hwaddr off, unsigned size)
{
    VinWindow *w = opaque;

    /* The 193 ISR reads this word even when its data bits are zero. Treat
     * the read as service of the model's field end (silicon effect UNKNOWN). */
    if (w->base == VIN_FIELD_END && size == 4) {
        w->vin->end_pending = false;
    }
    /* The ISR samples status fields. Reset-zero latches match the no-pixel
     * path exercised by the original 192/193 pair with RAM behind this bus. */
    return ldn_le_p(w->data + off, size);
}

static void vin_write(void *opaque, hwaddr off, uint64_t value, unsigned size)
{
    VinWindow *w = opaque;
    MC892Vin *s = w->vin;
    bool running = s->armed && s->configured;

    stn_le_p(w->data + off, size, value);
    if (w->base == VIN_CONTROL && off >= VIN_ARM - VIN_CONTROL) {
        s->armed = ldl_le_p(w->data + VIN_ARM - VIN_CONTROL) == 1;
    } else if (w->base == VIN_CONFIG) {
        s->configured = true;
    }

    if (!s->armed || !s->configured) {
        timer_del(s->timer);
    } else if (!running) {
        s->next_irq = 0;
        s->end_pending = false;
        timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + 2 * s->half_field_ns);
    }
}

static const MemoryRegionOps vin_ops = {
    .read = vin_read,
    .write = vin_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .impl.min_access_size = 1,
    .impl.max_access_size = 4,
};

static void vin_reset(void *opaque)
{
    MC892Vin *s = opaque;

    timer_del(s->timer);
    s->armed = s->configured = false;
    s->end_pending = false;
    s->next_irq = 0;
    for (unsigned i = 0; i < ARRAY_SIZE(s->windows); i++) {
        memset(s->windows[i].data, 0, sizeof(s->windows[i].data));
    }
    qemu_irq_lower(s->fields[0]);
    qemu_irq_lower(s->fields[1]);
}

static void vin_finalize(Object *obj)
{
    MC892Vin *s = (MC892Vin *)obj;

    qemu_unregister_reset(vin_reset, s);
    timer_free(s->timer);
}

static const TypeInfo vin_type = {
    .name = "mc892-vin",
    .parent = TYPE_OBJECT,
    .instance_size = sizeof(MC892Vin),
    .instance_finalize = vin_finalize,
};

static void vin_register(void)
{
    type_register_static(&vin_type);
}
type_init(vin_register)

void mc892_vin_init(Object *owner, MemoryRegion *sysmem, DeviceState *gic,
                    unsigned field_hz)
{
    Object *obj = object_new(vin_type.name);
    MC892Vin *s = (MC892Vin *)obj;

    object_property_add_child(owner, "mc892-vin", obj);
    s->half_field_ns = NANOSECONDS_PER_SECOND / (2 * field_hz);
    s->fields[0] = qdev_get_gpio_in(gic, 192 - 32);
    s->fields[1] = qdev_get_gpio_in(gic, 193 - 32);
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, vin_tick, s);
    for (unsigned i = 0; i < ARRAY_SIZE(vin_windows); i++) {
        VinWindow *w = &s->windows[i];

        w->vin = s;
        w->base = vin_windows[i].base;
        memory_region_init_io(&w->mr, obj, &vin_ops, w, "mc892.vin",
                              vin_windows[i].size);
        memory_region_add_subregion_overlap(sysmem, w->base, &w->mr, 1);
    }
    qemu_register_reset(vin_reset, s);
    object_unref(obj);
}
