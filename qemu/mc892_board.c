/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifdef MC892_AUDIT_PLUGIN
/* Built separately as a TCG observer for this machine's single-threaded audit. */
#include <glib.h>
#include <stdio.h>
#include <stdint.h>
#include <inttypes.h>
#include "qemu-plugin.h"

QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;

typedef struct {
    uint64_t pc;
    char hex[9];
    char *assembly;
} Site;
typedef struct {
    unsigned kind, cpu, stage, width;
    uint64_t pc, addr;
    const Site *site;
} Access;

typedef struct { uint64_t first; const Site *last; } Block;
static GHashTable *events;
static GPtrArray *blocks, *sites;
static FILE *report;
static unsigned boot_stage = 1;
static const Site *prev[4];
static unsigned prev_stage[4];
static bool entered[4];

static guint access_hash(gconstpointer p)
{
    const Access *a = p;
    return (a->pc * 2654435761u) ^ (a->addr * 33) ^ (a->stage << 8) ^
           (a->cpu << 4) ^ a->kind ^ a->width;
}
static gboolean access_equal(gconstpointer x, gconstpointer y)
{
    const Access *a = x, *b = y;
    return a->pc == b->pc && a->addr == b->addr && a->kind == b->kind &&
           a->cpu == b->cpu && a->stage == b->stage && a->width == b->width &&
           !strcmp(a->site->hex, b->site->hex);
}
static void record(Access a)
{
    uint64_t *count = g_hash_table_lookup(events, &a);
    if (!count) {
        Access *key = g_new(Access, 1);
        *key = a;
        count = g_new0(uint64_t, 1);
        g_hash_table_insert(events, key, count);
    }
    (*count)++;
}
static unsigned stage_at(uint64_t pc)
{
    if (pc >= 0x7b100000 && pc < 0x7b108000) { return 2; }
    if (pc >= 0x70029d00 && pc < 0x70029e94) { return 1; }
    return boot_stage;
}
static void block_event(unsigned cpu, void *opaque)
{
    const Block *b = opaque;
    if (cpu >= 4 || entered[cpu]) { return; }
    if (prev_stage[cpu]) {
        record((Access){'B', cpu, prev_stage[cpu], 0, prev[cpu]->pc, b->first, prev[cpu]});
    }
    if (b->first == 0x130004) { entered[cpu] = true; }
    prev[cpu] = b->last;
    prev_stage[cpu] = stage_at(b->last->pc);
}
static void memory_event(unsigned cpu, qemu_plugin_meminfo_t info, uint64_t va, void *opaque)
{
    if (cpu >= 4 || entered[cpu]) { return; }
    struct qemu_plugin_hwaddr *h = qemu_plugin_get_hwaddr(info, va);
    if (!h) { return; }
    uint64_t addr = qemu_plugin_hwaddr_phys_addr(h);
    if (!qemu_plugin_hwaddr_is_io(h) && !(addr >= 0x70029ce0 && addr < 0x70029d00) &&
        addr != 0x80008000) { return; }
    const Site *site = opaque;
    uint64_t pc = site->pc;
    bool write = qemu_plugin_mem_is_store(info);
    record((Access){write ? 'W' : 'R', cpu, stage_at(pc),
                    1u << qemu_plugin_mem_size_shift(info), pc, addr, site});
    if (write && addr == 0x7c148000) {
        if (pc == 0x70029d64) { boot_stage = 2; }
        if (pc == 0x7b100134) { boot_stage = 3; }
    }
}
static void translate(qemu_plugin_id_t id, struct qemu_plugin_tb *tb)
{
    size_t n = qemu_plugin_tb_n_insns(tb);
    uint64_t first = qemu_plugin_tb_vaddr(tb);
    if (first >= 0xc000 && first != 0x130004 &&
        !(first >= 0x70029d00 && first < 0x70029e94) &&
        !(first >= 0x7b100000 && first < 0x7b108000)) { return; }
    Block *b = g_new(Block, 1);
    b->first = first;
    g_ptr_array_add(blocks, b);
    qemu_plugin_register_vcpu_tb_exec_cb(tb, block_event, QEMU_PLUGIN_CB_NO_REGS, b);
    for (size_t i = 0; i < n; i++) {
        struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
        Site *site = g_new0(Site, 1);
        const uint8_t *code = qemu_plugin_insn_data(insn);
        site->pc = qemu_plugin_insn_vaddr(insn);
        site->assembly = qemu_plugin_insn_disas(insn);
        g_strstrip(site->assembly);
        g_strdelimit(site->assembly, "\t\r\n", ' ');
        for (unsigned j = 0; j < qemu_plugin_insn_size(insn) && j < 4; j++) {
            snprintf(site->hex + 2*j, 3, "%02x", code[j]);
        }
        g_ptr_array_add(sites, site);
        b->last = site;
        qemu_plugin_register_vcpu_mem_cb(insn, memory_event, QEMU_PLUGIN_CB_NO_REGS,
            QEMU_PLUGIN_MEM_RW, site);
    }
}
static void finish(qemu_plugin_id_t id, void *opaque)
{
    GHashTableIter iter;
    gpointer key, value;
    g_hash_table_iter_init(&iter, events);
    while (g_hash_table_iter_next(&iter, &key, &value)) {
        const Access *a = key;
        fprintf(report, "%c\t%u\t%u\t0x%" PRIx64 "\t0x%" PRIx64 "\t%u\t%" PRIu64 "\t%s\t%s\n",
                a->kind, a->stage, a->cpu, a->pc, a->addr, a->width, *(uint64_t *)value,
                a->site->hex, a->site->assembly);
    }
    fclose(report);
    g_hash_table_destroy(events);
    g_ptr_array_free(blocks, true);
    for (unsigned i = 0; i < sites->len; i++) {
        Site *s = g_ptr_array_index(sites, i);
        g_free(s->assembly);
    }
    g_ptr_array_free(sites, true);
}
QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id, const qemu_info_t *info,
                                            int argc, char **argv)
{
    report = fopen("mc892-audit.tsv", "wx");
    if (!report) { return 1; }
    events = g_hash_table_new_full(access_hash, access_equal, g_free, g_free);
    blocks = g_ptr_array_new_with_free_func(g_free);
    sites = g_ptr_array_new_with_free_func(g_free);
    qemu_plugin_register_vcpu_tb_trans_cb(id, translate);
    qemu_plugin_register_atexit_cb(id, finish, NULL);
    return 0;
}
#else
/*
 * Panasonic DC-S1 MC892 V2.40. Register evidence is in mc892_hw_map.json.
 * The NAND container is an immutable host input. The on-chip ROM is represented
 * by its observed result, the stock first stage at the reset vector.
 */
#include "qemu/osdep.h"
#include "qemu/units.h"
#include "qemu/log.h"
#include "qemu/error-report.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "hw/boards.h"
#include "hw/sysbus.h"
#include "hw/qdev-properties.h"
#include "hw/qdev-clock.h"
#include "hw/clock.h"
#include "qemu/bswap.h"
#include "qemu/timer.h"
#include "hw/i2c/i2c.h"
#include "hw/intc/arm_gic.h"
#include "hw/ssi/pl022.h"
#include "hw/ssi/ssi.h"
#include "hw/irq.h"
#include "exec/address-spaces.h"
#include "target/arm/cpu.h"
#include "sysemu/sysemu.h"
#include "sysemu/qtest.h"
#include "sysemu/reset.h"
#include "mc892_apu0.h"
#include "mc892_bis.h"
#include "mc892_dwc3.h"
#include "mc892_jpeg_cdu.h"
#include "mc892_osd_gpu.h"
#include "mc892_vin.h"
#include "mc892_sd_input.h"
#include "mc892_usbcharge.h"
#include "mc892_wifi_sdio.h"

#define TYPE_MC892 MACHINE_TYPE_NAME("mc892")
OBJECT_DECLARE_SIMPLE_TYPE(MC892State, MC892)
#define NAND_PAGE 2112
#define NAND_BYTES (65536u * NAND_PAGE)
#define CORE_COUNT 4
/* RTOS 0x2975ea and Linux irq_to_desc both bound INTIDs at 0x1c0. */
#define GIC_INPUTS 448

#define TYPE_MC892_POWER_SPI "mc892-power-spi"
#define POWER_SPI_FIRST 0x041a
#define POWER_SPI_LAST  0x0488
OBJECT_DECLARE_SIMPLE_TYPE(MCPowerSPI, MC892_POWER_SPI)
struct MCPowerSPI {
    SSIPeripheral parent;
    uint16_t command;
    unsigned phase;
    uint8_t regs[(POWER_SPI_LAST - POWER_SPI_FIRST) / 2 + 1];
};

static bool power_spi_supported(uint16_t reg)
{
    /* 0x26e850 indexes 0x0420 + 2*i, including status at index 0xc.
     * The remaining addresses are direct calls to 0x33f174/0x33f1a8. */
    return (reg >= 0x0420 && reg <= 0x043e) ||
           reg == 0x041a || reg == 0x041c || reg == 0x044c ||
           reg == 0x045a || reg == 0x0488;
}

static int power_spi_cs(SSIPeripheral *dev, bool level)
{
    MC892_POWER_SPI(dev)->phase = 0;
    return 0;
}

static uint32_t power_spi_transfer(SSIPeripheral *dev, uint32_t value)
{
    MCPowerSPI *s = MC892_POWER_SPI(dev);
    switch (s->phase) {
    case 0:
        s->command = (value & 0xff) << 8;
        s->phase++;
        break;
    case 1:
        s->command |= value & 0xff;
        s->phase++;
        break;
    case 2: {
        uint16_t reg = s->command & ~1u;

        s->phase++;
        if (power_spi_supported(reg)) {
            unsigned index = (reg - POWER_SPI_FIRST) / 2;

            if (s->command & 1) {
                return s->regs[index];
            }
            s->regs[index] = value;
        }
        break;
    }
    }
    return 0;
}

static void power_spi_reset(DeviceState *dev)
{
    MCPowerSPI *s = MC892_POWER_SPI(dev);
    memset(s->regs, 0, sizeof(s->regs));
    s->phase = 0;
}

static void power_spi_realize(SSIPeripheral *dev, Error **errp)
{
}

static void power_spi_class_init(ObjectClass *oc, void *data)
{
    SSIPeripheralClass *sc = SSI_PERIPHERAL_CLASS(oc);
    sc->realize = power_spi_realize;
    sc->transfer = power_spi_transfer;
    sc->set_cs = power_spi_cs;
    sc->cs_polarity = SSI_CS_HIGH;
    DEVICE_CLASS(oc)->reset = power_spi_reset;
}

static const TypeInfo power_spi_type = {
    .name = TYPE_MC892_POWER_SPI,
    .parent = TYPE_SSI_PERIPHERAL,
    .instance_size = sizeof(MCPowerSPI),
    .class_init = power_spi_class_init,
};

#define TYPE_MC892_POWER_I2C "mc892-power-i2c"
OBJECT_DECLARE_SIMPLE_TYPE(MCPowerI2C, MC892_POWER_I2C)
typedef enum {
    POWER_I2C_REGISTER, POWER_I2C_DATA, POWER_I2C_DONE,
} MCPowerI2CPhase;

struct MCPowerI2C {
    I2CSlave parent;
    MCPowerI2CPhase phase;
};

static int power_i2c_event(I2CSlave *dev, enum i2c_event event)
{
    MCPowerI2C *s = MC892_POWER_I2C(dev);

    s->phase = event == I2C_START_SEND ? POWER_I2C_REGISTER : POWER_I2C_DONE;
    return event == I2C_START_RECV || event == I2C_START_SEND_ASYNC ? -1 : 0;
}

static int power_i2c_send(I2CSlave *dev, uint8_t byte)
{
    MCPowerI2C *s = MC892_POWER_I2C(dev);
    bool ack = s->phase == POWER_I2C_DATA && byte == 0x10;

    /* 0x384c0e writes [0x01, 0x10] to 7-bit address 0x30 before sleep.
     * Model the observed write, leaving read and other registers undefined. */
    if (s->phase == POWER_I2C_REGISTER && byte == 0x01) {
        s->phase = POWER_I2C_DATA;
        return 0;
    }
    s->phase = POWER_I2C_DONE;
    return ack ? 0 : -1;
}

static void power_i2c_reset(DeviceState *dev)
{
    MC892_POWER_I2C(dev)->phase = POWER_I2C_DONE;
}

static void power_i2c_class_init(ObjectClass *oc, void *data)
{
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(oc);

    sc->event = power_i2c_event;
    sc->send = power_i2c_send;
    DEVICE_CLASS(oc)->reset = power_i2c_reset;
}

static const TypeInfo power_i2c_type = {
    .name = TYPE_MC892_POWER_I2C,
    .parent = TYPE_I2C_SLAVE,
    .instance_size = sizeof(MCPowerI2C),
    .class_init = power_i2c_class_init,
};

typedef struct {
    uint8_t regs[0x80];
    uint32_t queue[32];
    unsigned head, count, stream, position, column, row;
    bool active;
} MCNand;

typedef struct {
    MemoryRegion mr;
    hwaddr base;
    uint8_t *data;
    MC892State *soc;
} MCRegisterBank;

struct MC892State {
    MachineState parent;
    ARMCPU cpus[CORE_COUNT];
    MemoryRegion boot_rom, sram, boot_window, ddr, high, body, cached, hm_ddr;
    MC892APU0 *apu0;
    MC892BIS *bis;
    MC892DWC3Device *dwc3;
    Chardev *usbcharge;
    MC892DisplayDevice *osd;
    PL022State *ssp2;
    const uint8_t *bis_gpio_bank;
    MemoryRegion dist[CORE_COUNT], timer_b[13], timer_load[26], nand_io, boot_io;
    MemoryRegion hdmi_status;
    struct {
        MemoryRegion *sp804;
        qemu_irq gic_irq;
    } timer[26];
    MCRegisterBank banks[48];
    unsigned nbanks;
    Clock *pclk;
    char *image;
    uint32_t selector;
    bool power_off, vin_enabled, bis_runtime, usb_host_at_power_on, usbcharge_runtime;
    bool jpeg_encode_fixture;
    uint16_t vin_hz;
    uint16_t battery_adc, ssp2_miso;
    qemu_irq bis_cs, power_cs;
    MCNand nand;
};

static const unsigned sectors[4] = { 0, 534, 1060, 1586 };

static void mc892_select(MC892State *s, unsigned selector)
{
    memory_region_transaction_begin();
    memory_region_set_enabled(&s->boot_rom, selector == 0);
    memory_region_set_enabled(&s->boot_window, selector == 0x102);
    s->selector = selector;
    memory_region_transaction_commit();
}

static uint64_t window_read(void *opaque, hwaddr off, unsigned size)
{
    MC892State *s = opaque;
    return s->selector >> (8 * off);
}

static void window_write(void *opaque, hwaddr off, uint64_t value, unsigned size)
{
    MC892State *s = opaque;
    unsigned code = value & 0xfff;
    if (!off && size >= 2 && (code == 0x102 || code == 0x116)) {
        mc892_select(s, code);
        qemu_log_mask(LOG_GUEST_ERROR, "mc892 boot window %#x\n", code);
    }
}

static const MemoryRegionOps window_ops = {
    .read = window_read, .write = window_write, .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
};

static uint64_t hdmi_status_read(void *opaque, hwaddr off, unsigned size)
{
    /* 0x268a5c tests HPD (bit 5). During PHY bring-up 0x268b76
     * waits for bits 3:1 == 7. The disconnected transmitter reports 0. */
    return 0;
}

static void hdmi_status_write(void *opaque, hwaddr off, uint64_t value,
                              unsigned size)
{
    /* Link status is supplied by the transmitter, independent of writes. */
}

static const MemoryRegionOps hdmi_status_ops = {
    .read = hdmi_status_read, .write = hdmi_status_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 4, .max_access_size = 4 },
};

static uint64_t bank_read(void *opaque, hwaddr off, unsigned size)
{
    MCRegisterBank *b = opaque;
    uint64_t value = 0;
    for (unsigned i = 0; i < size; i++) {
        uint8_t byte = b->data[off + i];

        if (b->base == 0x7f080000 && off + i == 0x1c00) {
            /* The BIS ROM drives HSRDY low once both boot controls are high. */
            byte = (byte & ~0x10) | (mc892_bis_ready(b->soc->bis) ? 0 : 0x10);
        }
        if (b->base == 0x7c30a000 && off + i == 0xc9e) {
            /* RTOS 0x2e2c04 debounces bit 18 of the cable-sense word. */
            MC892DWC3 *usb = mc892_dwc3_get_core(b->soc->dwc3);
            byte = (byte & ~4) | (mc892_dwc3_host_attached(usb) ? 4 : 0);
        }
        value |= (uint64_t)byte << (i * 8);
    }
    if (b->base == 0x7f080000 && off == 0x1000) {
        /* MC892 program 0x3816f0 extracts inverted pad input bit 4. */
        value = (value & ~0x10ULL) | (b->soc->power_off ? 0x10 : 0);
    }
    return value;
}

static void bank_write(void *opaque, hwaddr off, uint64_t value, unsigned size)
{
    MCRegisterBank *b = opaque;
    bool apu_control = b->base == MC892_APU0_CONTROL_BANK &&
                       off < MC892_APU0_CONTROL_OFFSET + sizeof(uint32_t) &&
                       off + size > MC892_APU0_CONTROL_OFFSET;
    uint32_t old_word = apu_control ?
        ldl_le_p(b->data + MC892_APU0_CONTROL_OFFSET) : 0;
    for (unsigned i = 0; i < size; i++) {
        b->data[off + i] = value >> (i * 8);
    }
    if (b->base == MC892_PIPELINE_BASE) {
        mc892_osd_display_write(b->soc->osd, b->data, off, size);
    }
    if (apu_control) {
        mc892_apu0_control(b->soc->apu0, old_word,
                           ldl_le_p(b->data + MC892_APU0_CONTROL_OFFSET));
    }
    if (b->base == 0x7f080000 && size == 4 && (value & (1u << 28))) {
        switch (off) {
        case 0x044:
            mc892_bis_boot_control(b->soc->bis, 0, value & 1);
            break;
        case 0x418:
            mc892_bis_boot_control(b->soc->bis, 1, value & 1);
            break;
        case 0x090:
            qemu_set_irq(b->soc->bis_cs, value & 1);
            break;
        case 0x1c04:
            mc892_bis_runtime_feedback(b->soc->bis, value & 1);
            break;
        case 0x1c0c:
            qemu_set_irq(b->soc->power_cs, value & 1);
            break;
        }
    }
    if (b->base == 0x7c015000 && off == 0x10) {
        /* loader2 stores 0x101100ef and polls the complete result at +0x210. */
        stl_le_p(b->data + 0x210, value & 0xfff);
    }
    if (b->base == 0x7c30c000 && off == 0x47c && value == 0x41) {
        /* pvc03v_pcie_link_up samples ELB+0x464 bit 8 after training. */
        stl_le_p(b->data + 0x464, ldl_le_p(b->data + 0x464) | (1u << 8));
    }
    if (b->base == 0x7c160000 && size == 4 && off >= 0xc0 && off <= 0x124) {
        /* MCU power island request. RTOS 0x3b109a samples both acknowledgements. */
        stl_le_p(b->data + off, (value & ~0x110u) | ((value & 1) ? 0x110 : 0));
    }
    if (b->base == 0x7c160000 && size == 4 && (off == 0 || (off >= 0x14 && off <= 0x90))) {
        /* d16c70 table, control bits 4..7 feed the four power-state readbacks. */
        stl_le_p(b->data + off, (value & ~15u) | ((value >> 4) & 15));
    }
    if (b->base == 0x7c3c0000 && size == 4) {
        uint8_t *lane = b->data + (off & ~0xffffULL);
        switch (off & 0xffff) {
        case 0x128:
            /* Synthetic delay range. Loader2 reads the measured span in bits 31:24. */
            stl_le_p(lane + 0x128, (value & 0xffffff) | (40u << 24));
            break;
        case 0xcc:
            if (value == 0x111 || value == 0x221) {
                unsigned tap = ldl_le_p(lane + 0x128) & 0xff;
                unsigned pattern = value == 0x221 ? 0x22 : (off & 0x10000 ? 0x14 : 0x11);
                /* Centered, finite passing eye for the stock two-pattern sweep. */
                stl_le_p(lane + 0x148, tap < 16 ? pattern << 20 : 0);
            } else if (value == 4) {
                unsigned tap = ldl_le_p(lane + 0x124) & 0xff;
                stl_le_p(lane + 0x148, tap < 16 ? 7u << 20 : 0);
            }
            break;
        case 0x100:
            stl_le_p(lane + 0x148, ldl_le_p(lane + 0x148) | 3);
            stl_le_p(lane + 0x100, (value & ~(1u << 28)) | (value == 0x34000000 ? 3 : 0));
            stl_le_p(lane + 0xcc, ldl_le_p(lane + 0xcc) | (1u << 28));
            stl_le_p(lane + 0x8c30, ldl_le_p(lane + 0x8c30) | (1u << 20));
            break;
        case 0xa4:
            stl_le_p(lane + 0xa4, value & ~1u);
            break;
        case 0x170:
            stl_le_p(lane + 0x170, value | ((value & 3) << 2));
            break;
        case 0x94:
            stl_le_p(lane + 0x8c18, 1);
            break;
        case 0x8c40:
            if (!value) {
                stl_le_p(lane + 0x160, 3);
            }
            break;
        case 0x8044:
            stl_le_p(lane + 0x8044, value & ~1u);
            break;
        case 0x8080:
            stl_le_p(lane + 0x8090, 1);
            break;
        case 0x8360:
            stl_le_p(lane + 0x8364, 1);
            break;
        }
    }
    if (b->base >= 0x7f030000 && b->base <= 0x7f032000 &&
        (off == 0 || off == 0x58)) {
        /* ADC0 的通道 11：启动转换且选中该通道时，才锁存电源采样值。 */
        if (b->base == 0x7f030000 && off == 0 && (value & 1) &&
            (ldl_le_p(b->data + 0x0c) & (1 << 11))) {
            stl_le_p(b->data + 0x40, b->soc->battery_adc);
        }
        b->data[off] &= ~1u;
    }
}

static bool bank_accepts(void *opaque, hwaddr off, unsigned size,
                         bool write, MemTxAttrs attrs)
{
    MCRegisterBank *b = opaque;
    uint64_t bytes = memory_region_size(&b->mr);
    return off < bytes && size <= bytes - off;
}

static const MemoryRegionOps bank_ops = {
    .read = bank_read, .write = bank_write, .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4, .accepts = bank_accepts },
};

static void add_bank(MC892State *s, const char *name, hwaddr addr, size_t bytes)
{
    assert(s->nbanks < ARRAY_SIZE(s->banks));
    MCRegisterBank *b = &s->banks[s->nbanks++];
    b->base = addr;
    b->soc = s;
    b->data = g_malloc0(bytes);
    if (addr == 0x7f080000) {
        s->bis_gpio_bank = b->data;
    }
    memory_region_init_io(&b->mr, OBJECT(s), &bank_ops, b, name, bytes);
    memory_region_add_subregion(get_system_memory(), addr, &b->mr);
}

static void nand_queue(MCNand *n)
{
    unsigned index = (n->head + n->count) % ARRAY_SIZE(n->queue);
    if (n->count == ARRAY_SIZE(n->queue)) {
        qemu_log_mask(LOG_GUEST_ERROR, "mc892 NAND FIFO overrun\n");
        return;
    }
    n->queue[index] = n->row < 65536 ? n->row * NAND_PAGE + sectors[n->column] : NAND_BYTES;
    n->count++;
}

static uint8_t nand_byte(MC892State *s)
{
    MCNand *n = &s->nand;
    if (!n->active) {
        if (!n->count) {
            return 0xff;
        }
        n->stream = n->queue[n->head];
        n->position = 0;
        n->head = (n->head + 1) % ARRAY_SIZE(n->queue);
        n->count--;
        n->active = true;
    }
    size_t pos = (size_t)n->stream + n->position++;
    n->active = n->position < 520;  /* 512 data and eight user spare bytes. */
    return pos < NAND_BYTES && s->image ? (uint8_t)s->image[pos] : 0xff;
}

static uint64_t nand_read(void *opaque, hwaddr off, unsigned size)
{
    MC892State *s = opaque;
    MCNand *n = &s->nand;
    uint64_t value = 0;
    for (unsigned i = 0; i < size; i++) {
        unsigned a = off + i;
        uint8_t byte = a < sizeof(n->regs) ? n->regs[a] : 0;
        if (off == 0x1c || off == 0x1d) {
            byte = nand_byte(s);
        } else if (a == 6) {
            byte |= 1;
        } else if (a == 0x22) {
            byte = 15;
        } else if (a == 0x6c) {
            byte = 1;
        }
        value |= (uint64_t)byte << (8 * i);
    }
    return value;
}

static void nand_write(void *opaque, hwaddr off, uint64_t value, unsigned size)
{
    MC892State *s = opaque;
    MCNand *n = &s->nand;
    if (off + size > sizeof(n->regs)) {
        return;
    }
    for (unsigned i = 0; i < size; i++) {
        n->regs[off + i] = value >> (8 * i);
    }
    if (off == 0x40) {
        if (value & 0x10) {
            n->head = n->count = 0;
            n->active = false;
        }
        memset(n->regs + 0x40, 0, 4);
    } else if (off == 4 && size == 2) {
        uint16_t command = value;
        memset(n->regs + 4, 0, 2);
        if (command == 0x8006) {
            /* One ID pair accepted by loader3; synthetic read-only test die. */
            stw_le_p(n->regs + 8, 0xdaec);
        } else if (command == 0x8002) {
            stw_le_p(n->regs + 8, 0x00c0);
        } else if ((command & 0x38e) == 0x38e) {
            unsigned col = lduw_le_p(n->regs + 0x12);
            n->row = lduw_le_p(n->regs + 0x14) | ((uint32_t)n->regs[0x16] << 16);
            n->column = 0;
            for (unsigned i = 1; i < ARRAY_SIZE(sectors); i++) {
                if (col == sectors[i]) {
                    n->column = i;
                }
            }
            nand_queue(n);
        } else if (command == 0x700 && n->column < 3) {
            n->column++;
            nand_queue(n);
        }
    }
}

static const MemoryRegionOps nand_ops = {
    .read = nand_read, .write = nand_write, .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
};

static void mc892_reset(void *opaque)
{
    MC892State *s = opaque;
    mc892_select(s, 0);
    mc892_apu0_reset(s->apu0);
    if (s->usbcharge) {
        mc892_usbcharge_reset(s->usbcharge);
    }
    s->ssp2_miso = 0;
    memset(&s->nand, 0, sizeof(s->nand));
    qemu_irq_raise(s->bis_cs);
    qemu_set_irq(s->power_cs, 0);
    for (unsigned i = 0; i < s->nbanks; i++) {
        MCRegisterBank *b = &s->banks[i];
        memset(b->data, 0, memory_region_size(&b->mr));
    }
    /* The synchronization bytes live in SRAM and reflect cold power-on. */
    memset(memory_region_get_ram_ptr(&s->sram), 0, memory_region_size(&s->sram));
}

static void add_ram(MC892State *s, MemoryRegion *region, const char *name,
                    hwaddr addr, uint64_t bytes)
{
    memory_region_init_ram(region, NULL, name, bytes, &error_fatal);
    memory_region_add_subregion(get_system_memory(), addr, region);
}

static MemTxResult linux_gicd_read(void *opaque, hwaddr off, uint64_t *value,
                                   unsigned size, MemTxAttrs attrs)
{
    GICState *gic = opaque;
    return memory_region_dispatch_read(&gic->iomem, off, value,
                                       MO_LE | size_memop(size), attrs);
}

static MemTxResult linux_gicd_write(void *opaque, hwaddr off, uint64_t value,
                                    unsigned size, MemTxAttrs attrs)
{
    GICState *gic = opaque;
    MemOp op = MO_LE | size_memop(size);
    unsigned irq, bits;
    uint64_t preserve = 0;

    /* The RTOS owns the global enable. Linux enables its interface in GICC_CTLR. */
    if (off < 4) {
        return MEMTX_OK;
    }
    if (off >= 0x100 && off < 0x400) {
        irq = (off & 0x7f) * 8;  /* SPI enable, pending and active set/clear. */
        bits = 1;
    } else if (off >= 0x400 && off < 0xc00) {
        irq = off & 0x3ff;        /* Priority and target bytes. */
        bits = 8;
    } else if (off >= 0xc00 && off < 0xf00) {
        irq = (off - 0xc00) * 4; /* Trigger configuration. */
        bits = 2;
    } else {
        return memory_region_dispatch_write(&gic->iomem, off, value, op, attrs);
    }

    /* Linux gic_init_bases clears SPIs whose ITARGETSR includes CPU3
     * (0xc04ac374..0xc04ac39c). A target on any RTOS CPU keeps the SPI
     * under RTOS control, even when the route also includes CPU3. */
    for (unsigned shift = 0; shift < size * 8 && irq < GIC_INPUTS; shift += bits, irq++) {
        if (irq >= GIC_INTERNAL && (gic->irq_target[irq] & 7)) {
            preserve |= ((1u << bits) - 1u) << shift;
        }
    }
    if (preserve && bits > 1) {
        uint64_t old;
        MemTxResult ret = memory_region_dispatch_read(&gic->iomem, off, &old, op, attrs);
        if (ret != MEMTX_OK) {
            return ret;
        }
        value = (value & ~preserve) | (old & preserve);
    } else {
        value &= ~preserve;
    }
    return memory_region_dispatch_write(&gic->iomem, off, value, op, attrs);
}

static const MemoryRegionOps linux_gicd_ops = {
    .read_with_attrs = linux_gicd_read, .write_with_attrs = linux_gicd_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
};

static DeviceState *mc892_gic(MC892State *s)
{
    DeviceState *gic = qdev_new(TYPE_ARM_GIC);
    SysBusDevice *bus = SYS_BUS_DEVICE(gic);
    qdev_prop_set_uint32(gic, "num-cpu", CORE_COUNT);
    qdev_prop_set_uint32(gic, "num-irq", GIC_INPUTS);
    qdev_prop_set_uint32(gic, "revision", 2);
    sysbus_realize_and_unref(bus, &error_fatal);
    for (unsigned i = 0; i < CORE_COUNT; i++) {
        if (i == 3) {
            memory_region_init_io(&s->dist[i], OBJECT(s), &linux_gicd_ops, ARM_GIC(gic),
                                  "mc892.gicd-cpu3", 0x1000);
        } else {
            MemoryRegion *dist = sysbus_mmio_get_region(bus, 0);
            memory_region_init_alias(&s->dist[i], OBJECT(s), "mc892.gicd", dist, 0, 0x1000);
        }
        memory_region_add_subregion(get_system_memory(), 0x70001000 + 0x8000*i, &s->dist[i]);
        /* Without virtualization regions 2..5 are upstream's explicit per-CPU IFs. */
        sysbus_mmio_map(bus, 2 + i, 0x70002000 + 0x8000*i);
        sysbus_connect_irq(bus, i, qdev_get_gpio_in(DEVICE(&s->cpus[i]), ARM_CPU_IRQ));
        sysbus_connect_irq(bus, CORE_COUNT + i, qdev_get_gpio_in(DEVICE(&s->cpus[i]), ARM_CPU_FIQ));
    }
    return gic;
}

static MemTxResult timer_load_read(void *opaque, hwaddr off, uint64_t *value,
                                   unsigned size, MemTxAttrs attrs)
{
    return memory_region_dispatch_read(opaque, off, value, MO_LE | size_memop(size), attrs);
}

static MemTxResult timer_load_write(void *opaque, hwaddr off, uint64_t value,
                                    unsigned size, MemTxAttrs attrs)
{
    MemoryRegion *sp804 = opaque;
    uint64_t control;
    MemTxResult ret = memory_region_dispatch_write(sp804, off, value,
                                                    MO_LE | size_memop(size), attrs);
    /* 0x37a74c 只重写 LOAD。8.2 的 SP804 在单次计数到零后须重新启动 ptimer。 */
    if (ret == MEMTX_OK &&
        memory_region_dispatch_read(sp804, 8, &control, MO_LEUL, attrs) == MEMTX_OK &&
        (control & 0x81) == 0x81) {
        return memory_region_dispatch_write(sp804, 8, control, MO_LEUL, attrs);
    }
    return ret;
}

static const MemoryRegionOps timer_load_ops = {
    .read_with_attrs = timer_load_read, .write_with_attrs = timer_load_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static void mc892_timer_irq(void *opaque, int channel, int level)
{
    MC892State *s = opaque;
    MemoryRegion *mr = s->timer[channel].sp804;
    uint64_t control;
    qemu_set_irq(s->timer[channel].gic_irq, level);
    /* The DTB assigns channels 20/21 to Linux, which clears its level IRQ at INTCLR. */
    if (level && channel != 20 && channel != 21 &&
        memory_region_dispatch_read(mr, 8, &control, MO_LEUL,
                                    MEMTXATTRS_UNSPECIFIED) == MEMTX_OK &&
        (control & 0x10)) {
        memory_region_dispatch_write(mr, 0xc, 1, MO_LEUL, MEMTXATTRS_UNSPECIFIED);
    }
}

static void add_timers(MC892State *s, DeviceState *gic)
{
    for (unsigned i = 0; i < ARRAY_SIZE(s->timer_b); i++) {
        hwaddr base = 0x7f020000 + 0x1000*i;
        for (unsigned half = 0; half < 2; half++) {
            DeviceState *dev = qdev_new("sp804");
            SysBusDevice *bus = SYS_BUS_DEVICE(dev);
            qdev_prop_set_uint32(dev, "freq0", 27000000);
            qdev_prop_set_uint32(dev, "freq1", 27000000);
            sysbus_realize_and_unref(bus, &error_fatal);
            if (!half) {
                sysbus_mmio_map(bus, 0, base);
            } else {
                /* Upstream ORs the two halves. MC892 exposes a separate SPI for each.
                 * Overlay channel A of a second SP804 on the B register bank. */
                memory_region_init_alias(&s->timer_b[i], OBJECT(s), "mc892.timer-b",
                                         sysbus_mmio_get_region(bus, 0), 0, 0x20);
                memory_region_add_subregion_overlap(get_system_memory(), base + 0x20,
                                                    &s->timer_b[i], 1);
            }
            unsigned channel = 2*i + half;
            MemoryRegion *load = &s->timer_load[channel];
            s->timer[channel].sp804 = sysbus_mmio_get_region(bus, 0);
            s->timer[channel].gic_irq = qdev_get_gpio_in(gic, 4 + channel);
            memory_region_init_io(load, OBJECT(s), &timer_load_ops,
                                  s->timer[channel].sp804, "mc892.timer-load", 4);
            memory_region_add_subregion_overlap(get_system_memory(), base + 0x20*half, load, 2);
            sysbus_connect_irq(bus, 0, qemu_allocate_irq(mc892_timer_irq, s, channel));
        }
    }
}

static void mc892_ssp2_irq(void *opaque, int n, int level)
{
    mc892_apu0_set_ssp2_irq(opaque, level);
}

static void mc892_bis_runtime_edge(void *opaque, int slot, int level)
{
    MC892State *s = opaque;
    bool request = slot == 5;
    uint32_t config = ldl_le_p(s->bis_gpio_bank + (request ? 0x500c : 0x5004));
    unsigned edge_mask = request ? 0x3c : 0x38;

    if ((bool)level != request) {
        return;
    }
    /* Candidate electrical mapping from the stock opposite-polarity
     * configuration words and the H8 and APU handshake routines. */
    bool accepted = (config & 0x3c) == edge_mask &&
                    mc892_apu0_bis_gpio_edge(s->apu0, slot);
    qemu_log_mask(CPU_LOG_EXEC, "BIS GPIO EDGE ns=%" PRId64
                  " slot=%d level=%d config=%08x accepted=%d\n",
                  qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL), slot, level,
                  config, accepted);
}

static bool mc892_bis_runtime_shift(void *opaque, uint16_t mosi, uint16_t *miso)
{
    MC892State *s = opaque;
    PL022State *ssp = s->ssp2;

    /* The H8 host link uses a 16-bit Motorola SPI word. */
    if ((ssp->cr0 & 0x3f) != 0xf) {
        return false;
    }
    bool clocked = pl022_clock_slave(ssp, mosi, miso);
    qemu_log_mask(CPU_LOG_EXEC, "BIS SSP2 CLOCK ns=%" PRId64
                  " cr0=%04x cr1=%04x sr=%02x ris=%02x mis=%02x rx=%d tx=%d accepted=%d\n",
                  qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL), ssp->cr0, ssp->cr1,
                  ssp->sr, ssp->is, ssp->is & ssp->im, ssp->rx_fifo_len,
                  ssp->tx_fifo_len, clocked);
    return clocked;
}

static void ssp2_frame_get(Object *obj, Visitor *v, const char *name,
                           void *opaque, Error **errp)
{
    uint16_t value = MC892(obj)->ssp2_miso;
    visit_type_uint16(v, name, &value, errp);
}

static void ssp2_frame_set(Object *obj, Visitor *v, const char *name,
                           void *opaque, Error **errp)
{
    MC892State *s = MC892(obj);
    uint16_t mosi;

    if (visit_type_uint16(v, name, &mosi, errp) &&
        !pl022_clock_slave(s->ssp2, mosi, &s->ssp2_miso)) {
        error_setg(errp, "SSP2 must be enabled in peripheral mode");
    }
}

static void mc892_init(MachineState *machine)
{
    MC892State *s = MC892(machine);
    MemoryRegion *sysmem = get_system_memory();

    if (s->jpeg_encode_fixture && !qtest_enabled()) {
        error_report("mc892: jpeg-encode-fixture requires the qtest accelerator");
        exit(1);
    }
    if (machine->ram_size != 384 * MiB) {
        error_report("mc892 requires the 384M low-memory model");
        exit(1);
    }
    for (unsigned i = 0; i < CORE_COUNT; i++) {
        object_initialize_child(OBJECT(s), "cpu[*]", &s->cpus[i],
                                ARM_CPU_TYPE_NAME("cortex-a7"));
        qdev_prop_set_uint64(DEVICE(&s->cpus[i]), "mp-affinity", i);
        qdev_realize(DEVICE(&s->cpus[i]), NULL, &error_fatal);
    }
    memory_region_add_subregion(sysmem, 0, machine->ram);
    add_ram(s, &s->sram, "mc892.sram", 0x70028000, 0x4000);
    /* 0x4c4732..0x4c4744 给出的两段片上存储，内容由来宾从 NAND 装入。 */
    s->apu0 = mc892_apu0_create(OBJECT(s), sysmem);
    add_ram(s, &s->body, "mc892.loader2-body", 0x7b100000, MiB);
    add_ram(s, &s->ddr, "mc892.linux-low", 0x80000000, 64*MiB);
    /* CPU0 initializes this RTOS DRAM aperture after the loader3 handoff. */
    memory_region_init_alias(&s->cached, OBJECT(s), "mc892.rtos-dram-window",
                             machine->ram, 64*MiB, machine->ram_size - 64*MiB);
    memory_region_add_subregion(sysmem, 0x84000000, &s->cached);
    /* 0x60f684/0x60f69a load the HM DDR images into adjacent staging
     * ranges. Their DMA storage overlaps live RTOS objects if aliased. */
    memory_region_init_ram(&s->hm_ddr, NULL, "mc892.hm-ddr", 0x320000,
                           &error_fatal);
    memory_region_add_subregion_overlap(sysmem, 0x84268000, &s->hm_ddr, 1);
    add_ram(s, &s->high, "mc892.linux-lpae", 0x1f0000000ULL, 128*MiB);
    memory_region_init_rom(&s->boot_rom, NULL, "mc892.reset", 4096, &error_fatal);
    memory_region_add_subregion_overlap(sysmem, 0, &s->boot_rom, 2);
    memory_region_init_alias(&s->boot_window, OBJECT(s), "mc892.sram-window",
                             &s->sram, 0, 0x4000);
    memory_region_add_subregion_overlap(sysmem, 0, &s->boot_window, 3);
    if (machine->firmware) {
        size_t length;
        g_autoptr(GError) err = NULL;
        if (!g_file_get_contents(machine->firmware, &s->image, &length, &err) ||
            length != NAND_BYTES) {
            error_report("mc892: -bios expects a 132 MiB physical NAND image");
            exit(1);
        }
        uint8_t *dst = memory_region_get_ram_ptr(&s->boot_rom);
        for (unsigned pg = 0; pg < 2; pg++) {
            for (unsigned i = 0; i < 4; i++) {
                memcpy(dst + pg*2048 + 512*i, s->image + pg*NAND_PAGE + sectors[i], 512);
            }
        }
    }
    memory_region_init_io(&s->nand_io, OBJECT(s), &nand_ops, s, "mc892.nand", 0x1000);
    memory_region_add_subregion(sysmem, 0x70021000, &s->nand_io);
    memory_region_init_io(&s->boot_io, OBJECT(s), &window_ops, s, "mc892.bootwin", 4);
    memory_region_add_subregion(sysmem, 0x7c148000, &s->boot_io);
    add_bank(s, "mc892.ddr-ctl", 0x7c015000, 0x1000);
    /* The RTOS reads offset 0x298 during powered-on initialization. */
    add_bank(s, "mc892.soc-control", 0x7c000000, 0x1000);
    /* program 0x251ac4 selects either literal at 0x251ecc/0x251ed0.
     * The halfword setup routines at 0x251ad6, 0x251c16, 0x251e08,
     * 0x2520c8, 0x2521a8..0x252334 and 0x2524d4..0x25268c establish
     * these fields, including the four interleaved 13-entry lanes. */
    static const struct { unsigned start, end; } config_fields[] = {
        { 0x000, 0x008 }, { 0x00c, 0x00e }, { 0x048, 0x04e },
        { 0x050, 0x06c }, { 0x074, 0x1dc },
    };
    for (unsigned n = 0; n < 2; n++) {
        hwaddr base = 0x7c008000 + n * 0x2000;
        for (unsigned j = 0; j < ARRAY_SIZE(config_fields); j++) {
            add_bank(s, "mc892.halfword-config", base + config_fields[j].start,
                     config_fields[j].end - config_fields[j].start);
        }
    }
    /* 0x298dc8 起初始化三组相距 0x2000 的寄存器及两张相邻的配置表。 */
    add_bank(s, "mc892.pipeline-config", MC892_PIPELINE_BASE, 0xa000);
    memory_region_init_io(&s->hdmi_status, OBJECT(s), &hdmi_status_ops, s,
                          "mc892.hdmi-link-status", 4);
    memory_region_add_subregion(sysmem, 0x7f100008, &s->hdmi_status);
    /* 0x268a44 clears the transmitter word, then programs the two
     * adjacent timing words at 0x268a50/54. Preserve those bus writes. */
    add_bank(s, "mc892.hdmi-control", 0x7f100310, 4);
    add_bank(s, "mc892.hdmi-timing", 0x7f100330, 8);
    add_bank(s, "mc892.phy", 0x7c3c0000, 0x40000);
    add_bank(s, "mc892.syscon", 0x7f038000, 0x3000);
    add_bank(s, "mc892.bus-control", 0x7f010000, 0x1000);
    for (unsigned i = 0; i < 3; i++) {
        /* loader3 generates DMAMOV SAR/DAR/CCR and submits DMAGO via DBGINST0/1. */
        DeviceState *dma = qdev_new("pl330");
        object_property_set_link(OBJECT(dma), "memory", OBJECT(sysmem), &error_fatal);
        sysbus_realize_and_unref(SYS_BUS_DEVICE(dma), &error_fatal);
        sysbus_mmio_map(SYS_BUS_DEVICE(dma), 0, 0x7f000000 + i*0x1000);
    }
    add_bank(s, "mc892.gpio", 0x7f080000, 0x10000);
    add_bank(s, "mc892.ddr-config", 0x7c01f000, 0x1000);
    add_bank(s, "mc892.ddr-setup", MC892_APU0_CONTROL_BANK, 0x1000);
    add_bank(s, "mc892.window-config", 0x7c148004, 0xffc);
    add_bank(s, "mc892.interconnect", 0x70100000, 0x10000);
    /* 0x366422 起的半字访问，含 +0 的模式字段及 +0x3e 的启动读数。 */
    add_bank(s, "mc892.body-config", 0x70500000, 0x40);
    /* 0x3cd4ec..0x3cd54a 装入两组参数和一组尾表；组间空洞未映射。 */
    for (unsigned i = 0; i < 2; i++) {
        hwaddr base = 0x7f0e0000 + 0x200*i;
        add_bank(s, "mc892.table-pair", base + 4, 8);
        add_bank(s, "mc892.table-quad", base + 0x1c, 16);
    }
    add_bank(s, "mc892.table-control", 0x7f0e0494, 4);
    add_bank(s, "mc892.table-triple", 0x7f0e04a4, 12);
    add_bank(s, "mc892.table-tail", 0x7f0e0500, 4);
    /* Panel accessors 0x2ac58e/0x2ac5b8 bound register offsets to 500.
     * Configuration 0x2ac4ca..0x2ac4fc writes the separate words. */
    add_bank(s, "mc892.panel-registers", 0x7f0e8000, 0x1f8);
    add_bank(s, "mc892.panel-parameter", 0x7f0e8300, 4);
    add_bank(s, "mc892.panel-control", 0x7f0e8580, 4);
    add_bank(s, "mc892.panel-config", 0x7f0e8780, 0x10);
    add_bank(s, "mc892.boot-release", 0x7c160000, 0x1000);
    /* Stock DTB names these ELB, PHY and DBI. The fixture has no PCIe endpoint. */
    add_bank(s, "mc892.pcie-elb", 0x7c30c000, 0x1000);
    add_bank(s, "mc892.pad-control", 0x7c30a000, 0x1000);
    add_bank(s, "mc892.pcie-phy", 0x7f0f0000, 0x4000);
    add_bank(s, "mc892.pcie-dbi", 0x7c1c0000, 0x2000);
    for (unsigned i = 0; i < 3; i++) {
        add_bank(s, "mc892.adc", 0x7f030000 + i*0x1000, 0x1000);
    }
    DeviceState *gic = mc892_gic(s);
    /* 0x36932a reads the DMP acknowledgement at +0x1800 during startup. */
    s->osd = mc892_osd_gpu_init(OBJECT(s), sysmem, gic);
    if (s->vin_enabled) {
        mc892_vin_init(OBJECT(s), sysmem, gic, s->vin_hz);
    }
    mc892_sd_input_init(OBJECT(s), sysmem, gic);
    s->dwc3 = mc892_dwc3_init(OBJECT(s), sysmem, gic, s->usb_host_at_power_on);
    if (s->usbcharge_runtime) {
        if (serial_hd(2)) {
            error_report("usbcharge-runtime=on owns PL011 channel 2. Remove the third -serial backend");
            exit(EXIT_FAILURE);
        }
        s->usbcharge = mc892_usbcharge_create(mc892_dwc3_get_core(s->dwc3));
    }
    mc892_jpeg_cdu_init(OBJECT(s), sysmem, gic, s->jpeg_encode_fixture);
    mc892_wifi_sdio_init(OBJECT(s), sysmem, gic);
    add_timers(s, gic);
    static const unsigned uart_spi[] = {53, 54, 262, 263, 264};
    s->pclk = clock_new(OBJECT(s), "pclk");
    clock_set_hz(s->pclk, 13500000);
    for (unsigned i = 0; i < ARRAY_SIZE(uart_spi); i++) {
        DeviceState *uart = qdev_new("pl011");
        qdev_prop_set_chr(uart, "chardev", i == 2 && s->usbcharge ?
                          s->usbcharge : serial_hd(i));
        qdev_connect_clock_in(uart, "clk", s->pclk);
        sysbus_realize_and_unref(SYS_BUS_DEVICE(uart), &error_fatal);
        sysbus_mmio_map(SYS_BUS_DEVICE(uart), 0, 0x7f050000 + i*0x1000);
        sysbus_connect_irq(SYS_BUS_DEVICE(uart), 0, qdev_get_gpio_in(gic, uart_spi[i]));
    }
    /* ARM INTID 402 and APU0 slot 3 acknowledge separate GPIO inputs.
     * APU0 slot 4 services SSP2's MIS, IMSC and ICR at 425E..42CD. */
    for (unsigned i = 0; i < 7; i++) {
        DeviceState *ssp = sysbus_create_simple("pl022", 0x7f040000 + i*0x1000, NULL);
        if (i == 0) {
            SSIBus *bus = (SSIBus *)qdev_get_child_bus(ssp, "ssi");

            s->bis = mc892_bis_create(OBJECT(s), bus);
            s->bis_cs = qdev_get_gpio_in_named(DEVICE(s->bis), SSI_GPIO_CS, 0);
            qemu_irq_raise(s->bis_cs);
        } else if (i == 2) {
            s->ssp2 = PL022(ssp);
            /* Candidate MC892 RX depth. Keep the four-word watermark
             * and TX FIFO while testing whether RX overruns the stock
             * 3+13-word APU0 receiver at the H8 midpoint handoff. */
            s->ssp2->rx_fifo_extended = s->bis_runtime;
            sysbus_connect_irq(SYS_BUS_DEVICE(ssp), 0,
                               qemu_allocate_irq(mc892_ssp2_irq, s->apu0, 0));
        } else if (i == 3) {
            SSIBus *bus = (SSIBus *)qdev_get_child_bus(ssp, "ssi");
            DeviceState *power = ssi_create_peripheral(bus, TYPE_MC892_POWER_SPI);
            s->power_cs = qdev_get_gpio_in_named(power, SSI_GPIO_CS, 0);
        }
    }
    if (s->bis_runtime) {
        mc892_bis_connect_runtime(s->bis, mc892_bis_runtime_shift, s);
        qdev_connect_gpio_out_named(DEVICE(s->bis), "h8-request", 0,
            qemu_allocate_irq(mc892_bis_runtime_edge, s, 5));
        qdev_connect_gpio_out_named(DEVICE(s->bis), "h8-strobe", 0,
            qemu_allocate_irq(mc892_bis_runtime_edge, s, 3));
    }
    object_property_add(OBJECT(s), "ssp2-frame", "uint16", ssp2_frame_get,
                        ssp2_frame_set, NULL, NULL);
    /* 0x7daf0c 表中的 RTOS 号 0x7c..0x80 经 0xd183e8 映射为 INTID 282..286。 */
    for (unsigned i = 0; i < 5; i++) {
        DeviceState *i2c = sysbus_create_simple("exynos4210.i2c",
            0x7f058000 + i*0x100, qdev_get_gpio_in(gic, (282 - 32) + i));
        if (i == 0) {
            I2CBus *bus = I2C_BUS(qdev_get_child_bus(i2c, "i2c"));
            i2c_slave_create_simple(bus, TYPE_MC892_POWER_I2C, 0x30);
        }
    }
    qemu_register_reset(mc892_reset, s);
}

static bool power_off_get(Object *obj, Error **errp)
{
    return MC892(obj)->power_off;
}

static void power_off_set(Object *obj, bool value, Error **errp)
{
    MC892(obj)->power_off = value;
}

static void battery_adc_get(Object *obj, Visitor *v, const char *name,
                            void *opaque, Error **errp)
{
    uint16_t value = MC892(obj)->battery_adc;
    visit_type_uint16(v, name, &value, errp);
}

static void battery_adc_set(Object *obj, Visitor *v, const char *name,
                            void *opaque, Error **errp)
{
    uint16_t value;
    if (visit_type_uint16(v, name, &value, errp)) {
        if (value > 0x3ff) {
            error_setg(errp, "battery-adc must be a 10-bit sample (0..1023)");
        } else {
            MC892(obj)->battery_adc = value;
        }
    }
}

static bool vin_get(Object *obj, Error **errp)
{
    return MC892(obj)->vin_enabled;
}

static bool bis_runtime_get(Object *obj, Error **errp)
{
    return MC892(obj)->bis_runtime;
}

static void bis_runtime_set(Object *obj, bool value, Error **errp)
{
    if (phase_check(PHASE_MACHINE_INITIALIZED)) {
        error_setg(errp, "set bis-runtime at machine creation");
        return;
    }
    MC892(obj)->bis_runtime = value;
}

static void vin_set(Object *obj, bool value, Error **errp)
{
    if (phase_check(PHASE_MACHINE_INITIALIZED)) {
        error_setg(errp, "set vin at machine creation");
        return;
    }
    MC892(obj)->vin_enabled = value;
}

static void vin_hz_get(Object *obj, Visitor *v, const char *name,
                       void *opaque, Error **errp)
{
    uint16_t value = MC892(obj)->vin_hz;
    visit_type_uint16(v, name, &value, errp);
}

static void vin_hz_set(Object *obj, Visitor *v, const char *name,
                       void *opaque, Error **errp)
{
    uint16_t value;
    if (!visit_type_uint16(v, name, &value, errp)) {
        return;
    }
    if (value != 30 && value != 60) {
        error_setg(errp, "vin-hz must be 30 or 60");
    } else if (phase_check(PHASE_MACHINE_INITIALIZED)) {
        error_setg(errp, "set vin-hz at machine creation");
    } else {
        MC892(obj)->vin_hz = value;
    }
}

static bool usb_host_at_power_on_get(Object *obj, Error **errp)
{
    return MC892(obj)->usb_host_at_power_on;
}

static void usb_host_at_power_on_set(Object *obj, bool present, Error **errp)
{
    if (phase_check(PHASE_MACHINE_INITIALIZED)) {
        error_setg(errp, "usb-host-at-power-on requires machine creation");
        return;
    }
    MC892(obj)->usb_host_at_power_on = present;
}

static bool usbcharge_runtime_get(Object *obj, Error **errp)
{
    return MC892(obj)->usbcharge_runtime;
}

static void usbcharge_runtime_set(Object *obj, bool enabled, Error **errp)
{
    if (phase_check(PHASE_MACHINE_INITIALIZED)) {
        error_setg(errp, "set usbcharge-runtime at machine creation");
        return;
    }
    MC892(obj)->usbcharge_runtime = enabled;
}

static bool jpeg_encode_fixture_get(Object *obj, Error **errp)
{
    return MC892(obj)->jpeg_encode_fixture;
}

static void jpeg_encode_fixture_set(Object *obj, bool enabled, Error **errp)
{
    if (phase_check(PHASE_MACHINE_INITIALIZED)) {
        error_setg(errp, "set jpeg-encode-fixture at machine creation");
        return;
    }
    MC892(obj)->jpeg_encode_fixture = enabled;
}

static void mc892_class_init(ObjectClass *oc, void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);
    mc->desc = "Panasonic Lumix DC-S1 MC892 V2.40";
    mc->init = mc892_init;
    mc->default_cpus = mc->min_cpus = mc->max_cpus = CORE_COUNT;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a7");
    mc->default_ram_size = 384 * MiB;
    mc->default_ram_id = "mc892.low-ram";
    mc->no_parallel = mc->no_floppy = mc->no_cdrom = true;
    object_class_property_add_bool(oc, "power-off", power_off_get, power_off_set);
    object_class_property_add_bool(oc, "usb-host-at-power-on",
                                   usb_host_at_power_on_get,
                                   usb_host_at_power_on_set);
    object_class_property_add_bool(oc, "usbcharge-runtime",
                                   usbcharge_runtime_get, usbcharge_runtime_set);
    ObjectProperty *jpeg_encode_fixture = object_class_property_add_bool(
        oc, "jpeg-encode-fixture", jpeg_encode_fixture_get, jpeg_encode_fixture_set);
    object_property_set_default_bool(jpeg_encode_fixture, false);
    ObjectProperty *adc = object_class_property_add(oc, "battery-adc", "uint16",
                                                   battery_adc_get, battery_adc_set,
                                                   NULL, NULL);
    /* 0x350 是有电工况的合成 ADC 码，不代表实机电压标定。 */
    object_property_set_default_uint(adc, 0x350);
    ObjectProperty *vin = object_class_property_add_bool(oc, "vin", vin_get, vin_set);
    object_property_set_default_bool(vin, true);
    ObjectProperty *bis_runtime = object_class_property_add_bool(
        oc, "bis-runtime", bis_runtime_get, bis_runtime_set);
    object_property_set_default_bool(bis_runtime, false);
    ObjectProperty *vin_hz = object_class_property_add(oc, "vin-hz", "uint16",
                                                       vin_hz_get, vin_hz_set,
                                                       NULL, NULL);
    object_property_set_default_uint(vin_hz, 30);
}

static const TypeInfo mc892_type = {
    .name = TYPE_MC892,
    .parent = TYPE_MACHINE,
    .instance_size = sizeof(MC892State),
    .class_init = mc892_class_init,
};
static void register_mc892(void)
{
    type_register_static(&power_spi_type);
    type_register_static(&power_i2c_type);
    type_register_static(&mc892_type);
}
type_init(register_mc892)
#endif
