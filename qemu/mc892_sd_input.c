/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifdef MC892_STANDALONE
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#ifndef _FILE_OFFSET_BITS
#define _FILE_OFFSET_BITS 64
#endif
#else
#include "qemu/osdep.h"
#include "exec/address-spaces.h"
#include "exec/memory.h"
#include "hw/irq.h"
#include "hw/qdev-core.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qapi/qmp/qdict.h"
#include "qapi/qmp/qlist.h"
#include "qemu/module.h"
#include "qemu/rcu.h"
#include "sysemu/reset.h"
#endif
#include "mc892_sd_input.h"
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#ifdef _WIN32
#include <io.h>
#endif

enum {
    CMD = 0, ARG_LO = 0x10, ARG_HI = 0x18, STOP = 0x20, COUNT = 0x28,
    RESP_LO = 0x30, RESP_HI = 0x38, INFO1 = 0x70, INFO2 = 0x78, SIZE_REG = 0x98,
    MODE = 0x20, DONE = 0x40, DONE_MASK = 0x48, ERR = 0x50, ERR_MASK = 0x58,
    ADDR = 0x80, READ_END = 1u << 17, WRITE_END = 1u << 16
};
#define HOST(s, offset) ((s)->host[(offset) / 4])
#define DMA(s, offset) ((s)->dma[(offset) / 4])
#define MC892_GPIO501_PAD UINT32_C(0x7f082804)

const uint32_t mc892_key_pads[MC892_KEY_PADS] = {
    0x7f081c2c, 0x7f081c4c, 0x7f081000, 0x7f081038,
    0x7f08103c, 0x7f08106c, 0x7f08004c, 0x7f082c3c,
    0x7f080004, 0x7f080068, 0x7f08040c, 0x7f08104c,
    0x7f081808, 0x7f082000, 0x7f082050, 0x7f082814,
    0x7f082004,
};
static const unsigned first_channel[] = { 0, 20, 27 };
static const unsigned channels[] = { 12, 7, 4 };

static void update_sd_irq(MC892SDInput *s)
{
    bool level = (DMA(s, DONE) & ~DMA(s, DONE_MASK)) ||
                 (DMA(s, ERR) & ~DMA(s, ERR_MASK));
    if (level != s->irq_level) {
        s->irq_level = level;
        if (s->irq) {
            s->irq(s->opaque, 87, level);
        }
    }
}

static void reset_controller(MC892SDInput *s)
{
    memset(s->host, 0, sizeof(s->host));
    memset(s->dma, 0, sizeof(s->dma));
    HOST(s, SIZE_REG) = MC892_SD_SECTOR;
    DMA(s, DONE_MASK) = DMA(s, ERR_MASK) = UINT32_MAX;
    s->pending = s->app_cmd = s->have_mode = s->have_addr = false;
    update_sd_irq(s);
}

void mc892_sd_reset(MC892SDInput *s)
{
    reset_controller(s);
    memset(s->adc, 0, sizeof(s->adc));
    memset(s->pad, 0, sizeof(s->pad));
    s->cd = 0;
}

void mc892_sd_core_init(MC892SDInput *s, MC892SDTransfer transfer,
                        MC892SDIRQ irq, void *opaque)
{
    *s = (MC892SDInput){ .fd = -1, .transfer = transfer, .irq = irq, .opaque = opaque };
    mc892_sd_reset(s);
}

bool mc892_sd_set_present(MC892SDInput *s, bool present)
{
    if (present && !s->bytes) {
        return false;
    }
    if (s->present != present) {
        s->present = present;
        reset_controller(s);
    }
    return true;
}

void mc892_sd_detach(MC892SDInput *s)
{
    mc892_sd_set_present(s, false);
    if (s->fd >= 0) {
        close(s->fd);
        s->fd = -1;
    }
    s->bytes = 0;
    s->image = NULL;
    s->writable = false;
}

bool mc892_sd_attach_memory(MC892SDInput *s, uint8_t *image, size_t bytes,
                            bool writable)
{
    if (!image || !bytes || bytes % MC892_SD_SECTOR) {
        return false;
    }
    mc892_sd_detach(s);
    s->image = image;
    s->bytes = bytes;
    s->writable = writable;
    return mc892_sd_set_present(s, true);
}

bool mc892_sd_attach_file(MC892SDInput *s, const char *path, bool writable)
{
    struct stat st;
    if (!path) {
        return false;
    }
    int flags = writable ? O_RDWR : O_RDONLY;
#ifdef _WIN32
    int fd = open(path, flags | _O_BINARY);
#else
    int fd = open(path, flags | O_NONBLOCK | O_CLOEXEC);
#endif
    if (fd < 0) {
        return false;
    }
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size <= 0 ||
        st.st_size % MC892_SD_SECTOR) {
        close(fd);
        return false;
    }
    mc892_sd_detach(s);
    s->fd = fd;
    s->bytes = st.st_size;
    s->writable = writable;
    return mc892_sd_set_present(s, true);
}

static bool media_io(MC892SDInput *s, uint64_t offset, uint8_t *buf,
                     size_t bytes, bool reading)
{
    if (s->image) {
        if (reading) {
            memcpy(buf, s->image + offset, bytes);
        } else {
            memcpy(s->image + offset, buf, bytes);
        }
        return true;
    }
    struct stat st;
    if (fstat(s->fd, &st) || st.st_size < 0 || offset + bytes > (uint64_t)st.st_size) {
        return false;
    }
    while (bytes) {
#ifdef _WIN32
        if (_lseeki64(s->fd, offset, SEEK_SET) < 0) {
            return false;
        }
        ssize_t n = reading ? _read(s->fd, buf, (unsigned)bytes)
                            : _write(s->fd, buf, (unsigned)bytes);
#else
        ssize_t n = reading ? pread(s->fd, buf, bytes, offset)
                            : pwrite(s->fd, buf, bytes, offset);
#endif
        if (n < 0 && errno == EINTR) {
            continue;
        }
        if (n <= 0) {
            return false;
        }
        offset += n;
        buf += n;
        bytes -= n;
    }
    return true;
}

static void response(MC892SDInput *s, uint32_t value)
{
    HOST(s, RESP_LO) = value & 0xffff;
    HOST(s, RESP_HI) = value >> 16;
}

static void data_end(MC892SDInput *s, bool reading, bool ok)
{
    s->pending = s->have_mode = s->have_addr = false;
    if (ok) {
        HOST(s, INFO1) |= 4;
    } else {
        HOST(s, INFO2) |= 0x40;
    }
    DMA(s, ok ? DONE : ERR) |= reading ? READ_END : WRITE_END;
    update_sd_irq(s);
}

static void try_transfer(MC892SDInput *s)
{
    if (!s->pending || !s->have_mode || !s->have_addr) {
        return;
    }
    bool reading = s->reading;
    uint64_t offset = (uint64_t)s->lba * MC892_SD_SECTOR;
    size_t bytes = s->blocks * MC892_SD_SECTOR;
    uint32_t addr = DMA(s, ADDR);
    bool ok = false;
    if (s->present && s->transfer && (reading || s->writable) &&
        DMA(s, MODE) == (reading ? 0x10031u : 0x31u) &&
        DMA(s, ADDR + 4) == 0 &&
        offset <= s->bytes && bytes <= s->bytes - offset &&
        (uint64_t)addr + bytes <= (UINT64_C(1) << 32)) {
        uint8_t *buf = malloc(bytes);
        if (buf) {
            if (reading) {
                ok = media_io(s, offset, buf, bytes, true) &&
                     s->transfer(s->opaque, addr, buf, bytes, true);
            } else {
                ok = s->transfer(s->opaque, addr, buf, bytes, false) &&
                     media_io(s, offset, buf, bytes, false);
                if (ok) {
                    s->written_sectors += s->blocks;
                }
            }
            free(buf);
        }
    }
    data_end(s, reading, ok);
}

static void issue_command(MC892SDInput *s)
{
    unsigned cmd = HOST(s, CMD) & 63;
    bool app = s->app_cmd;
    bool data = cmd == 17 || cmd == 18 || cmd == 24 || cmd == 25;
    s->cmd24 += cmd == 24;
    s->cmd25 += cmd == 25;
    if (s->pending || cmd == 0 || cmd == 12) {
        s->have_addr = s->have_mode = false;
    }
    s->pending = s->app_cmd = false;
    response(s, 0);
    if (!s->present) {
        HOST(s, INFO2) |= 0x40;
        if (data) {
            data_end(s, cmd == 17 || cmd == 18, false);
        }
        return;
    }
    HOST(s, INFO1) |= 1;
    if (data) {
        bool multi = cmd == 18 || cmd == 25;
        s->reading = cmd == 17 || cmd == 18;
        s->lba = ((HOST(s, ARG_HI) & 0xffff) << 16) | (HOST(s, ARG_LO) & 0xffff);
        s->blocks = multi ? HOST(s, COUNT) & 0xffff : 1;
        if (!s->blocks || (multi && !(HOST(s, STOP) & 0x100)) ||
            HOST(s, SIZE_REG) != MC892_SD_SECTOR) {
            data_end(s, s->reading, false);
            return;
        }
        s->pending = true;
        response(s, 0x900);
        try_transfer(s);
        return;
    }
    /* Minimal synthetic high-capacity card, fixed RCA 1. */
    switch (cmd) {
    case 0: break;
    case 3: response(s, 1u << 16); break;
    case 8: response(s, HOST(s, ARG_LO) & 0xfff); break;
    case 7: case 12: case 13: response(s, 0x900); break;
    case 16:
        response(s, HOST(s, ARG_LO) == 512 && !HOST(s, ARG_HI) ? 0x900 : 1u << 29);
        break;
    case 55: s->app_cmd = true; response(s, 0x920); break;
    case 41: response(s, app ? 0xc0ff8000 : 1u << 22); break;
    default: response(s, 1u << 22); break;
    }
}

bool mc892_set_adc_sample(MC892SDInput *s, unsigned bank, unsigned ch, unsigned value)
{
    if (bank >= 3 || ch < first_channel[bank] ||
        ch - first_channel[bank] >= channels[bank] || value > 1023) {
        return false;
    }
    unsigned local = ch - first_channel[bank];
    s->samples[bank][local] = value;
    s->injected[bank] |= 1u << local;
    s->sample_updates[bank][local]++;
    return true;
}

static unsigned pad_index(uint64_t addr)
{
    for (unsigned i = 0; i < MC892_KEY_PADS; i++) {
        if (mc892_key_pads[i] == addr) {
            return i;
        }
    }
    /* GPIO 501 is an address-only input. */
    return addr == MC892_GPIO501_PAD ? MC892_KEY_PADS : MC892_INPUT_PADS;
}

bool mc892_set_pad_level(MC892SDInput *s, uint32_t addr, unsigned level)
{
    unsigned i = pad_index(addr);
    if (level > 1 || i == MC892_INPUT_PADS) {
        return false;
    }
    unsigned bit = 1u << i;
    s->driven |= bit;
    s->levels = (s->levels & ~bit) | (level ? bit : 0);
    return true;
}

bool mc892_input_key(MC892SDInput *s, unsigned pad, bool pressed, bool active_high)
{
    return pad < MC892_KEY_PADS &&
           mc892_set_pad_level(s, mc892_key_pads[pad], pressed == active_high);
}

bool mc892_input_dial(MC892SDInput *s, unsigned sample)
{
    return mc892_set_adc_sample(s, 0, 6, sample);
}

static void adc_start(MC892SDInput *s, unsigned bank)
{
    uint32_t *regs = s->adc[bank];
    for (unsigned i = 0; i < channels[bank]; i++) {
        if (regs[0x0c / 4] & (1u << i)) {
            regs[0x14 / 4 + i] = s->samples[bank][i];
            if (s->injected[bank] & (1u << i)) {
                s->injected_conversions[bank][i]++;
            }
        }
    }
    regs[0] &= ~1u;
}

static uint32_t *input_word(MC892SDInput *s, uint64_t addr)
{
    if (addr >= MC892_SD_BASE && addr < MC892_SDMA_BASE) {
        return &s->host[(addr - MC892_SD_BASE) / 4];
    }
    if (addr >= MC892_SDMA_BASE && addr < MC892_SDMA_BASE + sizeof(s->dma)) {
        return &s->dma[(addr - MC892_SDMA_BASE) / 4];
    }
    if (addr >= MC892_ADC_BASE && addr < MC892_ADC_BASE + 0x3000) {
        unsigned off = (addr - MC892_ADC_BASE) % 0x1000;
        return off < MC892_ADC_SIZE ? &s->adc[(addr - MC892_ADC_BASE) / 0x1000][off / 4]
                                   : NULL;
    }
    if (addr == MC892_CD_PAD) {
        return &s->cd;
    }
    unsigned i = pad_index(addr);
    return i == MC892_INPUT_PADS ? NULL : &s->pad[i];
}

static bool valid_word_access(uint64_t addr, unsigned size)
{
    return (size == 1 || size == 2 || size == 4) && !(addr & (size - 1));
}

static bool sd_pair(uint64_t addr)
{
    return !(addr & 7) && addr >= MC892_SD_BASE && addr < MC892_SDMA_BASE + 0x400;
}

bool mc892_sd_read(MC892SDInput *s, uint64_t addr, unsigned size, uint64_t *out)
{
    if (size == 8 && out && sd_pair(addr)) {
        uint64_t low, high;
        if (!mc892_sd_read(s, addr, 4, &low) || !mc892_sd_read(s, addr + 4, 4, &high)) {
            return false;
        }
        *out = (high << 32) | low;
        return true;
    }
    uint64_t base = addr & ~UINT64_C(3);
    const uint32_t *reg = input_word(s, base);
    if (!reg || !out || !valid_word_access(addr, size)) {
        return false;
    }
    uint32_t word = *reg;
    if (base == MC892_CD_PAD) {
        word = (word & ~16u) | (s->present ? 0 : 16u);
    } else if (base >= 0x7f080000 && base < 0x7f090000) {
        unsigned index = reg - s->pad;
        if (s->driven & (1u << index)) {
            word = (word & ~16u) | (((s->levels >> index) & 1u) << 4);
        }
    }
    *out = (word >> ((addr & 3) * 8)) & (UINT32_MAX >> ((4 - size) * 8));
    return true;
}

bool mc892_sd_write(MC892SDInput *s, uint64_t addr, unsigned size, uint64_t value)
{
    if (size == 8 && sd_pair(addr)) {
        /* Commit both STRD halves before a low-word doorbell can start DMA. */
        return mc892_sd_write(s, addr + 4, 4, value >> 32) &&
               mc892_sd_write(s, addr, 4, (uint32_t)value);
    }
    uint64_t base = addr & ~UINT64_C(3);
    uint32_t *reg = input_word(s, base);
    if (!reg || !valid_word_access(addr, size)) {
        return false;
    }
    if (base >= MC892_ADC_BASE && base < MC892_ADC_BASE + 0x3000) {
        unsigned bank = (base - MC892_ADC_BASE) / 0x1000;
        unsigned off = (base - MC892_ADC_BASE) % 0x1000;
        if (off >= 0x14 && off < 0x14 + channels[bank] * 4) {
            return true; /* Result registers are supplied by a conversion. */
        }
    }
    unsigned shift = (addr & 3) * 8;
    uint32_t mask = (UINT32_MAX >> ((4 - size) * 8)) << shift;
    uint32_t merged = (*reg & ~mask) | ((value << shift) & mask);
    if (base == MC892_SDMA_BASE + DONE || base == MC892_SDMA_BASE + ERR ||
        base == MC892_SD_BASE + INFO1 || base == MC892_SD_BASE + INFO2) {
        *reg &= merged; /* ISR writes ~handled, zero clears a pending bit. */
        update_sd_irq(s);
    } else if (base >= MC892_SD_BASE + RESP_LO && base <= MC892_SD_BASE + RESP_HI) {
        return true;
    } else {
        *reg = merged;
        if (base == MC892_SD_BASE + CMD && (mask & 0xff)) {
            issue_command(s);
        } else if (size == 4 &&
                   (base == MC892_SDMA_BASE + MODE || base == MC892_SDMA_BASE + ADDR)) {
            if (base == MC892_SDMA_BASE + MODE) {
                s->have_mode = true;
            } else {
                s->have_addr = true; /* Physical address zero is valid. */
            }
            try_transfer(s);
        } else if (base == MC892_SDMA_BASE + DONE_MASK || base == MC892_SDMA_BASE + ERR_MASK) {
            update_sd_irq(s);
        } else if (base >= MC892_ADC_BASE && base < MC892_ADC_BASE + 0x3000) {
            unsigned bank = (base - MC892_ADC_BASE) / 0x1000;
            unsigned off = (base - MC892_ADC_BASE) % 0x1000;
            if (off == 0 && (merged & 1)) {
                adc_start(s, bank);
            } else if (off == 0x58) {
                *reg &= ~1u;
            }
        }
    }
    return true;
}

#ifndef MC892_STANDALONE
typedef struct InputDevice InputDevice;
typedef struct {
    MemoryRegion mr;
    uint32_t base;
    InputDevice *device;
} InputPort;

struct InputDevice {
    Object parent;
    MC892SDInput core;
    Object *board;
    qemu_irq irq;
    InputPort ports[2 + 3 + 1 + MC892_INPUT_PADS];
    unsigned port_count;
    uint64_t shutter_half, shutter_full, shutter_release;
};

static uint64_t input_read(void *opaque, hwaddr off, unsigned size)
{
    InputPort *p = opaque;
    InputDevice *d = p->device;
    uint64_t result = 0;
    /* This pad already has a live board property, until explicitly driven. */
    if (p->base == mc892_key_pads[2] && !(d->core.driven & (1u << 2))) {
        bool high = object_property_get_bool(d->board, "power-off", &error_abort);
        d->core.pad[2] = (d->core.pad[2] & ~16u) | (high ? 16u : 0);
    }
    mc892_sd_read(&d->core, p->base + off, size, &result);
    return result;
}

static void input_write(void *opaque, hwaddr off, uint64_t value, unsigned size)
{
    InputPort *p = opaque;
    InputDevice *d = p->device;
    if (p->base == MC892_ADC_BASE && !off && (value & 1) &&
        !(d->core.injected[0] & (1u << 11))) {
        d->core.samples[0][11] = object_property_get_uint(d->board, "battery-adc",
                                                          &error_abort);
    }
    mc892_sd_write(&d->core, p->base + off, size, value);
}

static bool input_accepts(void *opaque, hwaddr off, unsigned size, bool writing,
                          MemTxAttrs attrs)
{
    InputPort *p = opaque;
    (void)writing;
    (void)attrs;
    return size != 8 || sd_pair(p->base + off);
}

static const MemoryRegionOps input_ops = {
    .read = input_read, .write = input_write, .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .accepts = input_accepts },
    .impl = { .min_access_size = 1, .max_access_size = 8 },
};

static bool input_transfer(void *opaque, uint32_t addr, uint8_t *buf,
                           size_t bytes, bool to_guest)
{
    MemTxAttrs attrs = { .memory = 1 };
    hwaddr next = addr;
    size_t left = bytes;
    (void)opaque;
    /* Validate every span, including ROM overlays, before touching guest RAM. */
    RCU_READ_LOCK_GUARD();
    while (left) {
        hwaddr xlat, len = left;
        MemoryRegion *mr = address_space_translate(&address_space_memory, next,
                                                  &xlat, &len, to_guest, attrs);
        if (!len || len > left || !memory_region_is_ram(mr) ||
            !memory_access_is_direct(mr, to_guest)) {
            return false;
        }
        next += len;
        left -= len;
    }
    if (to_guest) {
        return address_space_write(&address_space_memory, addr, attrs, buf, bytes) == MEMTX_OK;
    }
    return address_space_read(&address_space_memory, addr, attrs, buf, bytes) == MEMTX_OK;
}

static void input_irq(void *opaque, unsigned intid, bool level)
{
    InputDevice *d = opaque;
    assert(intid == 87);
    qemu_set_irq(d->irq, level);
}

static void input_reset(void *opaque)
{
    InputDevice *d = opaque;
    mc892_sd_reset(&d->core);
}

static void adc_input_state(Object *obj, Visitor *v, const char *name,
                            void *opaque, Error **errp)
{
    const MC892SDInput *s = &((InputDevice *)obj)->core;
    QList *state = qlist_new();
    (void)opaque;

    for (unsigned bank = 0; bank < ARRAY_SIZE(channels); bank++) {
        for (unsigned i = 0; i < channels[bank]; i++) {
            if (!(s->injected[bank] & (1u << i))) {
                continue;
            }
            QDict *channel = qdict_new();
            qdict_put_int(channel, "bank", bank);
            qdict_put_int(channel, "channel", first_channel[bank] + i);
            qdict_put_int(channel, "sample", s->samples[bank][i]);
            qdict_put_int(channel, "sample_updates", s->sample_updates[bank][i]);
            qdict_put_int(channel, "injected_conversions", s->injected_conversions[bank][i]);
            qlist_append(state, channel);
        }
    }
    QObject *value = QOBJECT(state);
    visit_type_any(v, name, &value, errp);
    qobject_unref(value);
}

/* Retail V2.40 shutter contacts. The firmware drives the mechanical FPC. */
static void shutter_set(Object *obj, Visitor *v, const char *name,
                        void *opaque, Error **errp)
{
    InputDevice *d = (InputDevice *)obj;
    g_autofree char *stage = NULL;
    (void)opaque;
    if (!visit_type_str(v, name, &stage, errp)) {
        return;
    }
    bool full = !strcmp(stage, "full");
    bool half = !strcmp(stage, "half");
    bool release = !strcmp(stage, "release");
    if (!full && !half && !release) {
        error_setg(errp, "shutter stage must be half, full or release");
        return;
    }
    mc892_input_key(&d->core, 3, !release, false);
    mc892_set_adc_sample(&d->core, 1, 21, full ? 184 : 800);
    d->shutter_full += full;
    d->shutter_half += half;
    d->shutter_release += release;
}

static void input_counters(Object *obj, Visitor *v, const char *name,
                           void *opaque, Error **errp)
{
    const InputDevice *d = (InputDevice *)obj;
    const MC892SDInput *s = &d->core;
    QDict *state = qdict_new();
    (void)opaque;
    if (!strcmp(name, "shutter_state")) {
        qdict_put_int(state, "half", d->shutter_half);
        qdict_put_int(state, "full", d->shutter_full);
        qdict_put_int(state, "release", d->shutter_release);
        qdict_put_bool(state, "gpio_driven", s->driven & (1u << 3));
        qdict_put_bool(state, "gpio_high", s->levels & (1u << 3));
        qdict_put_int(state, "adc1_ch21_sample", s->samples[1][1]);
        qdict_put_int(state, "adc1_ch21_updates", s->sample_updates[1][1]);
        qdict_put_int(state, "adc1_ch21_conversions", s->injected_conversions[1][1]);
    } else {
        struct stat medium;
        qdict_put_int(state, "cmd24", s->cmd24);
        qdict_put_int(state, "cmd25", s->cmd25);
        qdict_put_int(state, "written_sectors", s->written_sectors);
        qdict_put_bool(state, "present", s->present);
        qdict_put_bool(state, "writable", s->writable);
        qdict_put_int(state, "bytes", s->bytes);
        if (s->fd >= 0 && fstat(s->fd, &medium) == 0) {
            qdict_put_int(state, "device", medium.st_dev);
            qdict_put_int(state, "inode", medium.st_ino);
        }
    }
    QObject *value = QOBJECT(state);
    visit_type_any(v, name, &value, errp);
    qobject_unref(value);
}

/* Structured values on ordinary qom-set. Validate ALL fields before applying. */
static void input_control(Object *obj, Visitor *v, const char *name,
                          void *opaque, Error **errp)
{
    MC892SDInput *s = &((InputDevice *)obj)->core;
    uint32_t bank = 0, ch = 0, value = 0, addr = 0, pad = 0;
    uint32_t primary = 0, secondary = 0;
    bool pressed = false, high = false, present = false, writable = false;
    bool has_path = false, has_writable = false;
    g_autofree char *path = NULL;
    const char *op = opaque;
    bool ok;
    if (!visit_start_struct(v, name, NULL, 0, errp)) {
        return;
    }
    if (!strcmp(op, "set_adc_sample")) {
        ok = visit_type_uint32(v, "bank", &bank, errp) &&
             visit_type_uint32(v, "ch", &ch, errp) &&
             visit_type_uint32(v, "value", &value, errp);
    } else if (!strcmp(op, "set_pad_level")) {
        ok = visit_type_uint32(v, "addr", &addr, errp) &&
             visit_type_uint32(v, "level", &value, errp);
    } else if (!strcmp(op, "key")) {
        ok = visit_type_uint32(v, "pad", &pad, errp) &&
             visit_type_bool(v, "pressed", &pressed, errp) &&
             visit_type_bool(v, "active_high", &high, errp);
    } else if (!strcmp(op, "dial")) {
        ok = visit_type_uint32(v, "sample", &value, errp);
    } else if (!strcmp(op, "mode_dial")) {
        ok = visit_type_uint32(v, "primary", &primary, errp) &&
             visit_type_uint32(v, "secondary", &secondary, errp);
    } else {
        ok = visit_type_bool(v, "present", &present, errp) &&
             (!visit_optional(v, "path", &has_path) || visit_type_str(v, "path", &path, errp)) &&
             (!visit_optional(v, "writable", &has_writable) ||
              visit_type_bool(v, "writable", &writable, errp));
    }
    ok = ok && visit_check_struct(v, errp);
    visit_end_struct(v, NULL);
    if (!ok) {
        return;
    }
    if (!strcmp(op, "set_adc_sample")) {
        ok = mc892_set_adc_sample(s, bank, ch, value);
    } else if (!strcmp(op, "set_pad_level")) {
        ok = mc892_set_pad_level(s, addr, value);
    } else if (!strcmp(op, "key")) {
        ok = mc892_input_key(s, pad, pressed, high);
    } else if (!strcmp(op, "dial")) {
        ok = mc892_input_dial(s, value);
    } else if (!strcmp(op, "mode_dial")) {
        ok = primary <= 1023 && secondary <= 1023;
        if (ok) {
            mc892_set_adc_sample(s, 1, 22, primary);
            mc892_set_adc_sample(s, 1, 25, secondary);
        }
    } else if (has_path) {
        ok = present && mc892_sd_attach_file(s, path, writable);
    } else {
        ok = !has_writable && mc892_sd_set_present(s, present);
    }
    if (!ok) {
        error_setg(errp, "%s: invalid input, missing medium or unavailable image", op);
    }
}

static void input_finalize(Object *obj)
{
    InputDevice *d = (InputDevice *)obj;
    qemu_unregister_reset(input_reset, d);
    mc892_sd_detach(&d->core);
}

static const TypeInfo input_type = {
    .name = "mc892-sd-input", .parent = TYPE_OBJECT,
    .instance_size = sizeof(InputDevice), .instance_finalize = input_finalize,
};

static void input_register(void)
{
    type_register_static(&input_type);
}
type_init(input_register)

static void input_map(InputDevice *d, MemoryRegion *sysmem, const char *name,
                      uint32_t base, uint32_t size)
{
    assert(d->port_count < ARRAY_SIZE(d->ports));
    InputPort *p = &d->ports[d->port_count++];
    p->device = d;
    p->base = base;
    memory_region_init_io(&p->mr, OBJECT(d), &input_ops, p, name, size);
    memory_region_add_subregion_overlap(sysmem, base, &p->mr, 1);
}

void mc892_sd_input_init(Object *owner, MemoryRegion *sysmem, DeviceState *gic)
{
    static const char *const controls[] = {
        "set_adc_sample", "set_pad_level", "key", "dial", "mode_dial", "sd_card"
    };
    Object *obj = object_new(input_type.name);
    InputDevice *d = (InputDevice *)obj;
    object_property_add_child(owner, "mc892-sd-input", obj);
    d->board = owner;
    d->irq = qdev_get_gpio_in(gic, 87 - 32);
    mc892_sd_core_init(&d->core, input_transfer, input_irq, d);
    input_map(d, sysmem, "mc892.sd", MC892_SD_BASE, sizeof(d->core.host));
    input_map(d, sysmem, "mc892.sdma", MC892_SDMA_BASE, sizeof(d->core.dma));
    for (unsigned i = 0; i < 3; i++) {
        input_map(d, sysmem, "mc892.adc-input", MC892_ADC_BASE + i * 0x1000, MC892_ADC_SIZE);
    }
    input_map(d, sysmem, "mc892.card-detect", MC892_CD_PAD, 4);
    for (unsigned i = 0; i < MC892_KEY_PADS; i++) {
        input_map(d, sysmem, "mc892.key-pad", mc892_key_pads[i], 4);
    }
    input_map(d, sysmem, "mc892.gpio-input", MC892_GPIO501_PAD, 4);
    for (unsigned i = 0; i < ARRAY_SIZE(controls); i++) {
        object_property_add(obj, controls[i], "any", NULL, input_control, NULL,
                            (void *)controls[i]);
    }
    object_property_add(obj, "adc_input_state", "any", adc_input_state, NULL, NULL, NULL);
    object_property_add(obj, "shutter", "str", NULL, shutter_set, NULL, NULL);
    object_property_add(obj, "shutter_state", "any", input_counters, NULL, NULL, NULL);
    object_property_add(obj, "sd_write_state", "any", input_counters, NULL, NULL, NULL);
    qemu_register_reset(input_reset, d);
    object_unref(obj);
}
#endif
