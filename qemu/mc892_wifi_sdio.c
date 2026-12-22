/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef MC892_STANDALONE
#include "qemu/osdep.h"
#endif
#include "mc892_wifi_sdio.h"

#include <stdlib.h>
#include <string.h>

enum PVCRegister {
    CMD = 0x00, ARG_LO = 0x10, ARG_HI = 0x18, STOP = 0x20, BLKCNT = 0x28,
    RESP0 = 0x30, RESP_LAST = 0x68, INFO1 = 0x70, INFO2 = 0x78,
    MASK1 = 0x80, MASK2 = 0x88, CLK = 0x90, BLKSZ = 0x98, IOS = 0xa0,
    FIFO = 0xc0, SDIO_ENABLE = 0xd0, SDIO_STATUS = 0xd8, SDIO_MASK = 0xe0,
    DMA_SELECT = 0x360, RESET = 0x380, FIFO_MODE = 0x390,
    EXT_STATUS0 = 0x3e0, EXT_STATUS1 = 0x3e8, DMA_CONFIG = 0x820,
    DMA_KICK = 0x828, DMA_DONE = 0x840, DMA_ERROR = 0x850, DMA_ADDR = 0x880,
};

enum {
    CMD_DONE = 1u, DATA_END = 4u, WRITABLE = 0x80u,
    DATA_TIMEOUT = 0x08u, CMD_TIMEOUT = 0x40u,
    RX_READY = 0x100u, TX_READY = 0x200u, CLK_ENABLE = 0x100u,
    DMA_WRITE = 0x31u, DMA_READ = 0x10031u,
    DMA_WRITE_STATUS = 1u << 16, DMA_READ_STATUS = 1u << 17,
    R5_ERROR = 1u << 11, R5_FUNCTION = 1u << 9, R5_RANGE = 1u << 8,
    SDIO_ADDR_SPACE = 0x20000, MAX_BLOCK = 512, MAX_BLOCKS = 511,
    MAX_TRANSFER = MAX_BLOCK * MAX_BLOCKS,
    CCCR_IOEX = 2, CCCR_IORX = 3, CCCR_IENX = 4, CCCR_INTX = 5,
    CCCR_ABORT = 6, CCCR_IF = 7, FUNCTIONS = 0x06,
    WLAN_FN = 1, WMT_FN = 2, CARD_RCA = 1,
};

enum {
    WCIR = 0x00, WHLPCR = 0x04, WHCR = 0x0c, WHISR = 0x10, WHIER = 0x14,
    WTDR1 = 0x34, WRDR0 = 0x50, WRDR1 = 0x54, WRPLR = 0x90,
    H2DSM0 = 0x70, H2DSM1 = 0x74, D2HRM0 = 0x78, D2HRM1 = 0x7c,
    WMT_OWNER = 0x04, WMT_ISR = 0x10, WMT_IER = 0x14, WMT_TX = 0x18, WMT_RX = 0x1c,
    WMT_MERGED_ISR = 0xd8,
    WLAN_READY = 1u << 21, DRIVER_OWN = 1u << 8,
    WLAN_RX0 = 1u << 1, WLAN_RX1 = 1u << 2, WMT_RX_PENDING = 1u << 1,
    WMT_TX_EMPTY = 1u << 2, WMT_TX_ONE = 1u << 4,
    STP_SDIO_HEADER = 4, STP_HEADER = 4, STP_TRAILER = 2, STP_WMT = 4,
    WLAN_CHUNK = 2048, WMT_CHUNK = 1000,
};

/* The CIS identifies the virtual card. OCR, CCCR revision and tuple
 * bytes outside the P7-F fields are deterministic model values. */
enum { COMMON_CIS = 0x1000, WLAN_CIS = 0x1100, WMT_CIS = 0x1200 };
static const uint8_t common_cis[] = {
    0x20, 4, 0x7a, 0x03, 0x30, 0x66,
    0x22, 4, 0, 0, 2, 0x32,
    0xff,
};
static const uint8_t function_cis[51] = {
    0x20, 4, 0x7a, 0x03, 0x30, 0x66,
    0x22, 42, 1, [8 + 13] = 2, [8 + 28] = 100,
    [50] = 0xff,
};

static const uint8_t wmt_address[2][20] = {
    { 1, 8, 16, 0, 1, 1, 0, 1, 0xd4, 3, 9, 2, 0, 0, 0, 0, 255, 255, 255, 255 },
    { 1, 8, 16, 0, 1, 1, 0, 1, 0xfc, 8, 9, 2, 0, 0, 8, 0, 255, 255, 255, 255 },
};
static const uint8_t wmt_address_ack[] = { 2, 8, 4, 0, 0, 0, 0, 1 };
static const uint8_t wmt_fragment_ack[] = { 2, 1, 1, 0, 0 };
static const uint8_t wmt_patch_reset[] = { 1, 7, 1, 0, 4 };
static const uint8_t wmt_patch_reset_ack[] = { 2, 7, 1, 0, 0 };
static const uint32_t wmt_patch_bytes[] = { 36236, 63852 };
static const uint32_t wmt_pad_regs[] = { 0x8002506c, 0x80025070, 0x80025300 };

static const struct {
    uint32_t address, bytes, mode;
} wlan_sections[] = {
    { 0x91400, 218112, 0x80000009 },
    { 0x209c000, 19264, 0x80000001 },
};

typedef struct Reply {
    uint8_t data[124];
    unsigned len, consumed;
} Reply;

typedef struct Card {
    bool op_cond, rca, selected;
    uint8_t io_enable, irq_enable, bus_if;
    uint16_t block_size[3];
    bool wlan_own, wlan_irq_enable, wlan_ready, wmt_own;
    bool wmt_irq_enable, wmt_framed_rx, wmt_tx_done;
    uint32_t whcr, whisr, whier, h2d[2], wmt_ier;
    Reply wlan_rx[2], wmt_rx;
    uint32_t wmt_pad[sizeof(wmt_pad_regs) / sizeof(*wmt_pad_regs)];
    unsigned wlan_section, wlan_left;
    unsigned wmt_patch, wmt_addresses, wmt_received;
} Card;

typedef struct Transfer {
    bool active, write, dma, increment, rejected;
    unsigned fn, address, bytes, block, position;
    uint32_t dma_address, dma_config;
} Transfer;

struct MC892WifiSDIO {
    MC892WifiSDIODMA dma;
    MC892WifiSDIOIRQ irq;
    void *opaque;
    uint32_t reg[(DMA_ADDR + 4) / 4];
    bool irq_level[2];
    uint8_t irq_sources;
    Card card;
    Transfer xfer;
    uint8_t buffer[MAX_TRANSFER];
};

static uint32_t load_le(const uint8_t *data, unsigned bytes)
{
    uint32_t value = 0;

    for (unsigned i = 0; i < bytes; i++) {
        value |= (uint32_t)data[i] << (8 * i);
    }
    return value;
}

static void store_le(uint8_t *data, unsigned bytes, uint32_t value)
{
    for (unsigned i = 0; i < bytes; i++) {
        data[i] = value >> (8 * i);
    }
}

static unsigned reply_left(const Reply *reply)
{
    return reply->len - reply->consumed;
}

static void reply_set(Reply *reply, const uint8_t *data, unsigned len)
{
    memcpy(reply->data, data, len);
    reply->len = len;
    reply->consumed = 0;
}

static uint32_t wmt_irq_status(const Card *c)
{
    uint32_t status = c->wmt_tx_done ? WMT_TX_EMPTY | WMT_TX_ONE : 0;

    if (c->wmt_framed_rx && reply_left(&c->wmt_rx)) {
        status |= WMT_RX_PENDING | c->wmt_rx.len << 16;
    }
    return status;
}

static unsigned card_pending(const Card *c)
{
    unsigned pending = 0;
    bool wmt_pending = (c->wmt_ier & WMT_RX_PENDING) && reply_left(&c->wmt_rx);

    if (c->wlan_irq_enable && (c->whisr & c->whier)) {
        pending |= 1u << WLAN_FN;
    }
    if (c->wmt_framed_rx || c->wmt_tx_done) {
        wmt_pending = c->wmt_irq_enable && (c->wmt_ier & wmt_irq_status(c) & 0xffff);
    }
    if (wmt_pending) {
        pending |= 1u << WMT_FN;
    }
    return pending & c->io_enable;
}

static void update_irq(MC892WifiSDIO *s, unsigned index, bool level)
{
    static const unsigned intid[] = { MC892_WIFI_SDIO_INTID0, MC892_WIFI_SDIO_INTID1 };

    if (s->irq_level[index] != level) {
        s->irq_level[index] = level;
        if (s->irq) {
            s->irq(s->opaque, intid[index], level);
        }
    }
}

static void update_irqs(MC892WifiSDIO *s, bool rearm)
{
    uint32_t *r = s->reg;
    unsigned sources = 0;

    if (s->card.selected && (s->card.irq_enable & 1)) {
        sources = card_pending(&s->card) & s->card.irq_enable;
    }
    if (sources & (rearm ? FUNCTIONS : ~s->irq_sources)) {
        r[SDIO_STATUS / 4] |= 1;
    }
    s->irq_sources = sources;
    update_irq(s, 0, (r[INFO1 / 4] & ~r[MASK1 / 4]) ||
                     (r[INFO2 / 4] & ~r[MASK2 / 4]));
    update_irq(s, 1, r[SDIO_ENABLE / 4] & r[SDIO_STATUS / 4] & ~r[SDIO_MASK / 4] & 1);
}

static void card_reset(Card *c)
{
    memset(c, 0, sizeof(*c));
    for (unsigned i = 0; i < 3; i++) {
        c->block_size[i] = MAX_BLOCK;
    }
}

static void host_reset(MC892WifiSDIO *s)
{
    memset(s->reg, 0, sizeof(s->reg));
    s->xfer = (Transfer){0};
    s->reg[MASK1 / 4] = s->reg[MASK2 / 4] = s->reg[SDIO_MASK / 4] = UINT32_MAX;
    update_irqs(s, false);
}

MC892WifiSDIO *mc892_wifi_sdio_new(MC892WifiSDIODMA dma, MC892WifiSDIOIRQ irq,
                                  void *opaque)
{
    MC892WifiSDIO *s = calloc(1, sizeof(*s));

    if (s) {
        s->dma = dma;
        s->irq = irq;
        s->opaque = opaque;
        mc892_wifi_sdio_reset(s);
    }
    return s;
}

void mc892_wifi_sdio_free(MC892WifiSDIO *s)
{
    if (s) {
        mc892_wifi_sdio_reset(s);
        free(s);
    }
}

void mc892_wifi_sdio_reset(MC892WifiSDIO *s)
{
    card_reset(&s->card);
    host_reset(s);
}

static uint8_t common_read(const Card *c, unsigned address)
{
    static const unsigned cis[] = { COMMON_CIS, WLAN_CIS, WMT_CIS };
    unsigned fn = address >> 8;

    switch (address) {
    case 0: return 0x11; /* CCCR and SDIO 1.10. */
    case CCCR_IOEX:
    case CCCR_IORX: return c->io_enable;
    case CCCR_IENX: return c->irq_enable;
    case CCCR_INTX: return card_pending(c);
    case CCCR_IF: return c->bus_if;
    case 8: return 2; /* Multi-block I/O. */
    }
    if (address >= COMMON_CIS && address < COMMON_CIS + sizeof(common_cis)) {
        return common_cis[address - COMMON_CIS];
    }
    if (address >= WLAN_CIS && address < WLAN_CIS + sizeof(function_cis)) {
        return function_cis[address - WLAN_CIS];
    }
    if (address >= WMT_CIS && address < WMT_CIS + sizeof(function_cis)) {
        return function_cis[address - WMT_CIS];
    }
    if (fn < 3) {
        switch (address & 0xffu) {
        case 0: return 0x0f; /* Extended class code for each function. */
        case 1: return 0xff;
        case 9: case 10: case 11: return cis[fn] >> (8 * ((address & 0xffu) - 9));
        case 0x10: return c->block_size[fn];
        case 0x11: return c->block_size[fn] >> 8;
        }
    }
    return 0;
}

static uint8_t card_read_byte(const Card *c, unsigned fn, unsigned address)
{
    uint32_t word = 0;

    if (!fn) {
        return common_read(c, address);
    }
    if (fn == WLAN_FN) {
        switch (address & ~3u) {
        case WCIR: word = 0x6630 | (c->wlan_ready ? WLAN_READY : 0); break;
        case WHLPCR: word = c->wlan_own ? DRIVER_OWN : 0; break;
        case WHCR: word = c->whcr; break;
        case WHISR: word = c->whisr; break;
        case WHIER: word = c->whier; break;
        case H2DSM0: word = c->h2d[0]; break;
        case H2DSM1: word = c->h2d[1]; break;
        case D2HRM0: case D2HRM1: break; /* No unsolicited mailbox event. */
        case WRPLR:
            word = reply_left(&c->wlan_rx[0]) | (reply_left(&c->wlan_rx[1]) << 16);
            break;
        }
    } else {
        switch (address & ~3u) {
        case WMT_OWNER: word = c->wmt_own ? DRIVER_OWN : 0; break;
        case WMT_ISR: case WMT_MERGED_ISR: word = wmt_irq_status(c); break;
        case WMT_IER: word = c->wmt_ier; break;
        }
    }
    return word >> (8 * (address & 3u));
}

static void card_write_byte(Card *c, unsigned fn, unsigned address, uint8_t value)
{
    unsigned lane = 8 * (address & 3u);
    uint32_t data = (uint32_t)value << lane;
    uint32_t mask = 0xffu << lane;
    uint32_t *reg = NULL;

    if (!fn) {
        unsigned fbr = address >> 8;

        switch (address) {
        case CCCR_IOEX: c->io_enable = value & FUNCTIONS; return;
        case CCCR_IENX: c->irq_enable = value & (FUNCTIONS | 1u); return;
        case CCCR_ABORT:
            if (value & 8) {
                card_reset(c);
            }
            return;
        case CCCR_IF: c->bus_if = value; return;
        }
        if (fbr < 3 && (address & 0xfeu) == 0x10) {
            c->block_size[fbr] = (c->block_size[fbr] & ~mask) | data;
        }
        return;
    }
    if (fn == WLAN_FN) {
        switch (address) {
        case WHLPCR:
            if (value & 1) {
                c->wlan_irq_enable = true;
            } else if (value & 2) {
                c->wlan_irq_enable = false;
            }
            return;
        case WHLPCR + 1:
            if (value & 2) {
                c->wlan_own = true;
            } else if (value & 1) {
                c->wlan_own = false;
            }
            return;
        }
        switch (address & ~3u) {
        case WHCR: reg = &c->whcr; break;
        case WHISR:
            if (c->whcr & 2) {
                c->whisr &= ~data;
            }
            return;
        case WHIER: reg = &c->whier; break;
        case H2DSM0: reg = &c->h2d[0]; break;
        case H2DSM1: reg = &c->h2d[1]; break;
        }
    } else {
        if (address == WMT_OWNER) {
            if (value & 1) {
                c->wmt_irq_enable = true;
            } else if (value & 2) {
                c->wmt_irq_enable = false;
            }
        } else if (address == WMT_OWNER + 1) {
            if (value == 2) {
                c->wmt_own = true;
            } else if (value == 1) {
                c->wmt_own = false;
            }
        } else if ((address & ~3u) == WMT_IER) {
            reg = &c->wmt_ier;
        }
    }
    if (reg) {
        *reg = (*reg & ~mask) | data;
    }
}

static void wmt_reply(Card *c, const uint8_t *data, unsigned size, bool framed)
{
    c->wmt_framed_rx = framed;
    if (framed) {
        /* Replies fit one extended-mode STP packet, padded to a word. */
        uint8_t wire[32] = {0};
        unsigned header = STP_SDIO_HEADER + STP_HEADER;
        unsigned total = (header + size + STP_TRAILER + 3) & ~3u;

        store_le(wire, 2, total);
        wire[4] = 0x80;
        wire[5] = STP_WMT << 4;
        wire[6] = size;
        memcpy(wire + header, data, size);
        reply_set(&c->wmt_rx, wire, total);
        c->wmt_tx_done = true;
    } else {
        reply_set(&c->wmt_rx, data, size);
    }
}

static unsigned wmt_pad_index(uint32_t address)
{
    unsigned nr = sizeof(wmt_pad_regs) / sizeof(*wmt_pad_regs);

    for (unsigned i = 0; i < nr; i++) {
        if (wmt_pad_regs[i] == address) {
            return i;
        }
    }
    return nr;
}

static bool wmt_reg_command(Card *c, const uint8_t *data, unsigned size)
{
    uint8_t reply[16] = {2, 8, 4, 0};
    unsigned count;

    if (size < 8 || data[1] != 8 || data[5] != 1 || data[6]) {
        return false;
    }
    count = data[7];
    if (!count || size != 8 + count * 12) {
        return false;
    }
    reply[7] = count;
    if (data[4] == 2 && count == 1) {
        uint32_t address = load_le(data + 8, 4);
        uint32_t value;

        switch (address) {
        case 0x80000008: value = 0x6630; break;
        case 0x80000000: value = 0x8a11; break; /* E3 patch family. */
        case 0x80000004: value = 0; break; /* Virtual firmware revision. */
        default: {
            unsigned reg = wmt_pad_index(address);

            if (reg >= sizeof(c->wmt_pad) / sizeof(*c->wmt_pad)) {
                return false;
            }
            value = c->wmt_pad[reg];
            break;
        }
        }
        reply[2] = 12;
        store_le(reply + 8, 4, address);
        store_le(reply + 12, 4, value & load_le(data + 16, 4));
        wmt_reply(c, reply, sizeof(reply), true);
        return true;
    }
    if (data[4] == 1 && count <= sizeof(c->wmt_pad) / sizeof(*c->wmt_pad)) {
        uint32_t pad[sizeof(c->wmt_pad) / sizeof(*c->wmt_pad)];

        memcpy(pad, c->wmt_pad, sizeof(pad));
        for (unsigned i = 0; i < count; i++) {
            const uint8_t *entry = data + 8 + i * 12;
            unsigned reg = wmt_pad_index(load_le(entry, 4));
            uint32_t value = load_le(entry + 4, 4), mask = load_le(entry + 8, 4);

            if (reg >= sizeof(pad) / sizeof(*pad)) {
                return false;
            }
            pad[reg] = (pad[reg] & ~mask) | (value & mask);
        }
        memcpy(c->wmt_pad, pad, sizeof(c->wmt_pad));
        wmt_reply(c, reply, 8, true);
        return true;
    }
    return false;
}

static void wmt_tx(Card *c, const uint8_t *data, unsigned bytes)
{
    const unsigned overhead = STP_SDIO_HEADER + STP_HEADER + STP_TRAILER;
    unsigned size, remaining, chunk, stage;
    bool framed = false;

    if (!c->wmt_own || reply_left(&c->wmt_rx)) {
        return;
    }
    if (bytes >= overhead && !data[2] && !data[3] && data[4] == 0x80 &&
        data[5] >> 4 == STP_WMT && !data[7]) {
        unsigned total = load_le(data, 2);

        size = (data[5] & 15) * 256 + data[6];
        if (total > bytes || total < size + overhead || total > size + overhead + 3) {
            return;
        }
        data += STP_SDIO_HEADER + STP_HEADER;
        bytes = size;
        framed = true;
    }
    if (bytes < 5 || data[0] != 1) {
        return;
    }
    size = load_le(data + 2, 2) + 4;
    if (size > bytes || (framed && size != bytes)) {
        return;
    }
    if (framed && wmt_reg_command(c, data, size)) {
        return;
    }
    if (framed && size == 6 && data[1] == 5 && data[4] == 2) {
        /* FM communication mode acknowledgement echoes the selected mode. */
        uint8_t reply[] = {2, 5, 2, 0, 0, data[5]};

        wmt_reply(c, reply, sizeof(reply), true);
        return;
    }
    if (framed && c->wmt_patch && !c->wmt_addresses &&
        size == sizeof(wmt_patch_reset) && !memcmp(data, wmt_patch_reset, size)) {
        wmt_reply(c, wmt_patch_reset_ack, sizeof(wmt_patch_reset_ack), true);
        return;
    }
    if (c->wmt_patch >= sizeof(wmt_patch_bytes) / sizeof(*wmt_patch_bytes)) {
        return;
    }
    if (c->wmt_addresses < 2) {
        const uint8_t *expected = wmt_address[c->wmt_addresses];
        /* Retail copies four dynamic address bytes into the second template. */
        unsigned prefix = c->wmt_addresses ? 12 : 16;

        if (size == 20 && !memcmp(data, expected, prefix) &&
            !memcmp(data + 16, expected + 16, 4)) {
            c->wmt_addresses++;
            wmt_reply(c, wmt_address_ack, sizeof(wmt_address_ack), framed);
        }
        return;
    }
    remaining = wmt_patch_bytes[c->wmt_patch] - c->wmt_received;
    chunk = remaining < WMT_CHUNK ? remaining : WMT_CHUNK;
    stage = remaining <= WMT_CHUNK ? 3 : (c->wmt_received ? 2 : 1);
    if (data[1] == 1 && data[4] == stage && size == chunk + 5) {
        c->wmt_received += chunk;
        if (remaining == chunk) {
            c->wmt_patch++;
            c->wmt_addresses = c->wmt_received = 0;
        }
        wmt_reply(c, wmt_fragment_ack, sizeof(wmt_fragment_ack), framed);
    }
}

static void wlan_tx(Card *c, const uint8_t *data, unsigned bytes)
{
    unsigned size, queue, n = c->wlan_section;
    unsigned sections = sizeof(wlan_sections) / sizeof(*wlan_sections);

    if (!c->wlan_own || bytes < 8 || data[5] != 0xa0) {
        return;
    }
    size = load_le(data, 2);
    queue = load_le(data + 2, 2);
    if (size < 8 || size > bytes || (size & 3u)) {
        return;
    }
    if (queue == 0x8000 && data[4] == 1 && size == 20 &&
        !reply_left(&c->wlan_rx[0])) {
        uint8_t ack[12] = { 12, 0, 0, 0, 1, data[7] };

        if (!c->wlan_left && n < sections &&
            load_le(data + 8, 4) == wlan_sections[n].address &&
            load_le(data + 12, 4) == wlan_sections[n].bytes &&
            load_le(data + 16, 4) == wlan_sections[n].mode) {
            c->wlan_left = wlan_sections[n].bytes;
        } else {
            ack[8] = 1;
        }
        reply_set(&c->wlan_rx[0], ack, sizeof(ack));
        c->whisr |= WLAN_RX0;
    } else if (queue == 0xc000 && data[4] == 0 && size > 8 &&
               size - 8 <= WLAN_CHUNK && size - 8 <= c->wlan_left) {
        c->wlan_left -= size - 8;
        if (!c->wlan_left) {
            c->wlan_section++;
        }
    } else if (queue == 0x8000 && data[4] == 2 && size == 16 && n == sections &&
               !load_le(data + 8, 4) && !load_le(data + 12, 4)) {
        c->wlan_ready = true;
    } else if (queue == 0x8000 && data[4] == 0x80 && size == 124 &&
               c->wlan_ready && !reply_left(&c->wlan_rx[1])) {
        uint8_t event[124] = { 124, 0, 0, 0xe0, 1, data[7] };

        reply_set(&c->wlan_rx[1], event, sizeof(event));
        c->whisr |= WLAN_RX1;
    }
}

static Reply *read_port(Card *c, const Transfer *x)
{
    if (x->increment) {
        return NULL;
    }
    if (x->fn == WLAN_FN && (x->address == WRDR0 || x->address == WRDR1)) {
        return &c->wlan_rx[x->address == WRDR1];
    }
    if (x->fn == WMT_FN && x->address == WMT_RX) {
        return &c->wmt_rx;
    }
    return NULL;
}

static bool irq_status_read(const Transfer *x)
{
    return x->fn == WLAN_FN && x->address == WHISR && x->bytes >= 4;
}

/* Reading into the staging buffer does not consume card state. DMA commits
 * read side effects only after the guest memory write succeeds. */
static void stage_read(MC892WifiSDIO *s)
{
    const Transfer *x = &s->xfer;
    Reply *reply = read_port(&s->card, x);

    if (reply) {
        unsigned used = reply_left(reply);

        if (used > x->bytes) {
            used = x->bytes;
        }
        memcpy(s->buffer, reply->data + reply->consumed, used);
        memset(s->buffer + used, 0, x->bytes - used);
    } else if (irq_status_read(x) && !x->increment) {
        store_le(s->buffer, 4, s->card.whisr);
        memset(s->buffer + 4, 0, x->bytes - 4);
    } else {
        for (unsigned i = 0; i < x->bytes; i++) {
            unsigned address = x->address + (x->increment ? i : 0);

            s->buffer[i] = card_read_byte(&s->card, x->fn, address);
        }
    }
}

static void commit_transfer(MC892WifiSDIO *s)
{
    const Transfer *x = &s->xfer;
    Card *c = &s->card;

    if (!x->write) {
        Reply *reply = read_port(c, x);

        if (reply) {
            unsigned left = reply_left(reply);

            reply->consumed += left < x->bytes ? left : x->bytes;
            if (!reply_left(reply) && x->fn == WLAN_FN) {
                c->whisr &= ~(x->address == WRDR0 ? WLAN_RX0 : WLAN_RX1);
            }
        } else if (irq_status_read(x) && !(c->whcr & 2)) {
            c->whisr = 0;
        } else if (x->fn == WMT_FN && x->increment && x->bytes == 4 &&
                   (x->address == WMT_ISR || x->address == WMT_MERGED_ISR)) {
            c->wmt_tx_done = false;
        }
    } else if (!x->increment && x->fn == WLAN_FN && x->address == WTDR1) {
        wlan_tx(c, s->buffer, x->bytes);
    } else if (!x->increment && x->fn == WMT_FN && x->address == WMT_TX) {
        wmt_tx(c, s->buffer, x->bytes);
    } else {
        for (unsigned i = 0; i < x->bytes; i++) {
            unsigned address = x->address + (x->increment ? i : 0);

            card_write_byte(c, x->fn, address, s->buffer[i]);
        }
    }
}

static void cancel_transfer(MC892WifiSDIO *s)
{
    s->xfer = (Transfer){0};
    s->reg[INFO2 / 4] &= ~(RX_READY | TX_READY);
}

static void complete_transfer(MC892WifiSDIO *s, bool ok)
{
    cancel_transfer(s);
    s->reg[INFO1 / 4] |= DATA_END;
    if (!ok) {
        s->reg[INFO2 / 4] |= DATA_TIMEOUT;
    }
}

static void dma_kick(MC892WifiSDIO *s)
{
    const Transfer *x = &s->xfer;
    uint32_t address = x->dma_address;
    uint32_t status = x->write ? DMA_WRITE_STATUS : DMA_READ_STATUS;
    bool ok;

    if (!x->active || !x->dma) {
        return;
    }
    ok = !x->rejected && x->dma_config == (x->write ? DMA_WRITE : DMA_READ) &&
         !(address & 7u) && !(x->bytes & 7u) &&
         (uint64_t)address + x->bytes <= UINT64_C(0x100000000) && s->dma &&
         s->dma(s->opaque, address, NULL, x->bytes, !x->write);
    if (ok) {
        if (!x->write) {
            stage_read(s);
        }
        ok = s->dma(s->opaque, address, s->buffer, x->bytes, !x->write);
    }
    if (ok) {
        commit_transfer(s);
    }
    s->reg[(ok ? DMA_DONE : DMA_ERROR) / 4] |= status;
    complete_transfer(s, ok);
}

static uint32_t fifo_word(MC892WifiSDIO *s, bool write, uint32_t value)
{
    Transfer *x = &s->xfer;
    unsigned left, width;
    uint32_t ready = write ? TX_READY : RX_READY;

    if (!x->active || x->dma || x->write != write) {
        return 0;
    }
    left = x->block - x->position % x->block;
    width = left < 4 ? left : 4;
    if (write) {
        store_le(s->buffer + x->position, width, value);
    } else {
        value = load_le(s->buffer + x->position, width);
    }
    x->position += width;
    if (x->position == x->bytes) {
        commit_transfer(s);
        complete_transfer(s, true);
    } else if (left == width) {
        s->reg[INFO2 / 4] |= ready;
    }
    return value;
}

static uint32_t function_error(const Card *c, unsigned fn)
{
    if (fn > WMT_FN) {
        return R5_FUNCTION;
    }
    if (fn && (!c->selected || !(c->io_enable & (1u << fn)))) {
        return R5_ERROR;
    }
    return 0;
}

static uint32_t cmd52(Card *c, uint32_t arg)
{
    unsigned fn = (arg >> 28) & 7u;
    unsigned address = (arg >> 9) & (SDIO_ADDR_SPACE - 1);
    uint32_t error = function_error(c, fn);

    if (error) {
        return error;
    }
    if (arg >> 31) {
        card_write_byte(c, fn, address, arg);
        if (!(arg & (1u << 27))) {
            return arg & 0xffu;
        }
    }
    return card_read_byte(c, fn, address);
}

static uint32_t cmd53(MC892WifiSDIO *s, uint32_t arg)
{
    uint32_t *r = s->reg;
    Transfer *x = &s->xfer;
    bool block_mode = arg & (1u << 27);
    unsigned blocks = block_mode ? (arg & 0x1ffu) : 1;
    unsigned count = arg & 0x1ffu;
    uint32_t error;

    *x = (Transfer){
        .active = true, .write = arg >> 31, .dma = (r[DMA_SELECT / 4] & 2) != 0,
        .increment = (arg & (1u << 26)) != 0, .fn = (arg >> 28) & 7u,
        .address = (arg >> 9) & (SDIO_ADDR_SPACE - 1),
        .dma_address = r[DMA_ADDR / 4], .dma_config = r[DMA_CONFIG / 4],
    };
    error = function_error(&s->card, x->fn);
    if (!error) {
        x->block = block_mode ? s->card.block_size[x->fn] : (count ? count : 512);
        x->bytes = blocks * x->block;
        if (!blocks || !x->block || x->block > MAX_BLOCK ||
            r[BLKSZ / 4] != x->block || r[BLKCNT / 4] != blocks ||
            (x->increment && x->bytes > SDIO_ADDR_SPACE - x->address)) {
            error = R5_RANGE;
        }
    }
    x->rejected = error != 0;
    if (!x->dma) {
        if (error) {
            complete_transfer(s, false);
        } else {
            if (!x->write) {
                stage_read(s);
            }
            r[INFO2 / 4] |= x->write ? TX_READY : RX_READY;
        }
    }
    return error;
}

static void issue_command(MC892WifiSDIO *s, unsigned command)
{
    uint32_t *r = s->reg;
    Card *c = &s->card;
    uint32_t arg = r[ARG_LO / 4] | (r[ARG_HI / 4] << 16);
    uint32_t resp = 0;
    unsigned opcode = command & 0x3f;

    cancel_transfer(s);
    for (unsigned reg = RESP0; reg <= RESP_LAST; reg += 8) {
        r[reg / 4] = 0;
    }
    r[CMD / 4] = command;
    if (!(r[CLK / 4] & CLK_ENABLE)) {
        r[INFO2 / 4] |= CMD_TIMEOUT;
    } else {
        switch (opcode) {
        case 0: card_reset(c); break;
        case 5:
            c->op_cond = true;
            resp = 0xa0ff8000u; /* Ready, two functions, SDIO only, synthetic OCR. */
            break;
        case 3:
            if (c->op_cond) {
                c->rca = true;
                resp = CARD_RCA << 16;
            } else {
                r[INFO2 / 4] |= CMD_TIMEOUT;
            }
            break;
        case 7:
            c->selected = c->rca && (arg >> 16) == CARD_RCA;
            if (arg && !c->selected) {
                r[INFO2 / 4] |= CMD_TIMEOUT;
            }
            break;
        case 52: resp = cmd52(c, arg); break;
        case 53: resp = cmd53(s, arg); break;
        default: r[INFO2 / 4] |= CMD_TIMEOUT; break;
        }
    }
    r[RESP0 / 4] = resp & 0xffffu;
    r[(RESP0 + 8) / 4] = resp >> 16;
    r[(RESP0 + 16) / 4] = opcode;
    r[INFO1 / 4] |= CMD_DONE;
}

static bool valid_mmio(uint64_t address, unsigned size)
{
    return size == 4 && !(address & 3) && address >= MC892_WIFI_SDIO_BASE &&
           address - MC892_WIFI_SDIO_BASE < MC892_WIFI_SDIO_SIZE;
}

bool mc892_wifi_sdio_read(MC892WifiSDIO *s, uint64_t address, unsigned size,
                         uint32_t *value)
{
    unsigned off;

    if (!value || !valid_mmio(address, size)) {
        return false;
    }
    off = address - MC892_WIFI_SDIO_BASE;
    *value = off <= DMA_ADDR ? s->reg[off / 4] : 0;
    if (off == FIFO) {
        *value = fifo_word(s, false, 0);
        update_irqs(s, false);
    } else if (off == INFO1) {
        *value |= WRITABLE;
    }
    return true;
}

bool mc892_wifi_sdio_write(MC892WifiSDIO *s, uint64_t address, unsigned size,
                          uint32_t value)
{
    uint32_t *r = s->reg;
    bool rearm = false;
    unsigned off;

    if (!valid_mmio(address, size)) {
        return false;
    }
    off = address - MC892_WIFI_SDIO_BASE;
    switch (off) {
    case CMD: issue_command(s, value); break;
    case FIFO: fifo_word(s, true, value); break;
    case RESET:
        if (value & 7) {
            host_reset(s);
        }
        break;
    case STOP:
        if ((value & 1) && s->xfer.active) {
            cancel_transfer(s);
        }
        r[off / 4] = value;
        break;
    case DMA_KICK:
        if (value & 1) {
            dma_kick(s);
        }
        break;
    case INFO1: case INFO2: case SDIO_STATUS:
    case EXT_STATUS0: case EXT_STATUS1: case DMA_DONE: case DMA_ERROR:
        r[off / 4] &= value;
        break;
    case SDIO_ENABLE:
        rearm = (value & ~r[off / 4] & 1) != 0;
        r[off / 4] = value;
        break;
    case ARG_LO: case ARG_HI:
        r[off / 4] = value & 0xffffu;
        break;
    case BLKCNT: case MASK1: case MASK2: case CLK: case BLKSZ: case IOS:
    case SDIO_MASK: case DMA_SELECT: case FIFO_MODE: case DMA_CONFIG: case DMA_ADDR:
        r[off / 4] = value;
        break;
    }
    update_irqs(s, rearm);
    return true;
}

#ifndef MC892_STANDALONE
#include "exec/address-spaces.h"
#include "hw/irq.h"
#include "hw/sysbus.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qapi/qmp/qdict.h"
#include "qemu/rcu.h"

struct MC892WifiSDIODevice {
    SysBusDevice parent_obj;
    MemoryRegion mmio;
    MemoryRegion *sysmem;
    AddressSpace dma_as;
    qemu_irq irq[2];
    MC892WifiSDIO *core;
};
DECLARE_INSTANCE_CHECKER(MC892WifiSDIODevice, MC892_WIFI_SDIO, TYPE_MC892_WIFI_SDIO)

static bool wifi_dma(void *opaque, uint64_t address, uint8_t *buffer,
                     size_t bytes, bool to_guest)
{
    MC892WifiSDIODevice *d = opaque;
    MemTxAttrs attrs = { .memory = 1 };
    hwaddr next = address;
    size_t left = bytes;

    RCU_READ_LOCK_GUARD();
    while (left) {
        hwaddr translated, length = left;
        MemoryRegion *mr = address_space_translate(&d->dma_as, next, &translated,
                                                  &length, to_guest, attrs);

        if (!length || length > left || !memory_region_is_ram(mr) ||
            memory_region_is_rom(mr) || memory_region_is_ram_device(mr) ||
            !memory_access_is_direct(mr, to_guest)) {
            return false;
        }
        next += length;
        left -= length;
    }
    if (!buffer) {
        return true;
    }
    if (to_guest) {
        return address_space_write(&d->dma_as, address, attrs, buffer, bytes) == MEMTX_OK;
    }
    return address_space_read(&d->dma_as, address, attrs, buffer, bytes) == MEMTX_OK;
}

static void wifi_irq(void *opaque, unsigned intid, bool level)
{
    MC892WifiSDIODevice *d = opaque;

    qemu_set_irq(d->irq[intid == MC892_WIFI_SDIO_INTID1], level);
}

static uint64_t wifi_mmio_read(void *opaque, hwaddr off, unsigned size)
{
    MC892WifiSDIODevice *d = opaque;
    uint32_t value = 0;

    mc892_wifi_sdio_read(d->core, MC892_WIFI_SDIO_BASE + off, size, &value);
    return value;
}

static void wifi_mmio_write(void *opaque, hwaddr off, uint64_t value,
                            unsigned size)
{
    MC892WifiSDIODevice *d = opaque;

    mc892_wifi_sdio_write(d->core, MC892_WIFI_SDIO_BASE + off, size, value);
}

static const MemoryRegionOps wifi_ops = {
    .read = wifi_mmio_read,
    .write = wifi_mmio_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 4, .max_access_size = 4, .unaligned = false },
    .impl = { .min_access_size = 4, .max_access_size = 4 },
};

static void wifi_state_get(Object *obj, Visitor *v, const char *name,
                           void *opaque, Error **errp)
{
    const MC892WifiSDIO *s = MC892_WIFI_SDIO(obj)->core;
    QDict *dict = qdict_new();
    QObject *out = QOBJECT(dict);

    (void)opaque;
    if (s) {
        qdict_put_bool(dict, "clock-enabled", s->reg[CLK / 4] & CLK_ENABLE);
        qdict_put_bool(dict, "host-irq", s->irq_level[0]);
        qdict_put_bool(dict, "sdio-irq", s->irq_level[1]);
        qdict_put_bool(dict, "card-selected", s->card.selected);
        qdict_put_int(dict, "functions-enabled", s->card.io_enable);
        qdict_put_int(dict, "transfer-remaining", s->xfer.bytes - s->xfer.position);
        qdict_put_bool(dict, "dma-pending", s->xfer.active && s->xfer.dma);
        qdict_put_int(dict, "wmt-patches", s->card.wmt_patch);
        qdict_put_bool(dict, "wlan-driver-own", s->card.wlan_own);
        qdict_put_int(dict, "wlan-sections", s->card.wlan_section);
        qdict_put_bool(dict, "wlan-ready", s->card.wlan_ready);
    }
    visit_type_any(v, name, &out, errp);
    qobject_unref(out);
}

static void wifi_realize(DeviceState *dev, Error **errp)
{
    MC892WifiSDIODevice *d = MC892_WIFI_SDIO(dev);

    if (!d->sysmem) {
        error_setg(errp, "MC892 Wi-Fi SDIO requires board system memory");
        return;
    }
    d->core = mc892_wifi_sdio_new(wifi_dma, wifi_irq, d);
    if (!d->core) {
        error_setg(errp, "unable to allocate MC892 Wi-Fi SDIO core");
        return;
    }
    address_space_init(&d->dma_as, d->sysmem, TYPE_MC892_WIFI_SDIO);
    memory_region_add_subregion(d->sysmem, MC892_WIFI_SDIO_BASE, &d->mmio);
}

static void wifi_unrealize(DeviceState *dev)
{
    MC892WifiSDIODevice *d = MC892_WIFI_SDIO(dev);

    memory_region_del_subregion(d->sysmem, &d->mmio);
    mc892_wifi_sdio_free(d->core);
    d->core = NULL;
    address_space_destroy(&d->dma_as);
}

static void wifi_reset(DeviceState *dev)
{
    mc892_wifi_sdio_reset(MC892_WIFI_SDIO(dev)->core);
}

static void wifi_instance_init(Object *obj)
{
    MC892WifiSDIODevice *d = MC892_WIFI_SDIO(obj);

    memory_region_init_io(&d->mmio, obj, &wifi_ops, d, TYPE_MC892_WIFI_SDIO,
                          MC892_WIFI_SDIO_SIZE);
    sysbus_init_irq(SYS_BUS_DEVICE(obj), &d->irq[0]);
    sysbus_init_irq(SYS_BUS_DEVICE(obj), &d->irq[1]);
}

static void wifi_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    (void)data;
    dc->user_creatable = false;
    dc->realize = wifi_realize;
    dc->unrealize = wifi_unrealize;
    dc->reset = wifi_reset;
    object_class_property_add(klass, "state", "any", wifi_state_get, NULL, NULL, NULL);
}

static const TypeInfo wifi_type = {
    .name = TYPE_MC892_WIFI_SDIO,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(MC892WifiSDIODevice),
    .instance_init = wifi_instance_init,
    .class_init = wifi_class_init,
};

static void wifi_register_types(void)
{
    type_register_static(&wifi_type);
}
type_init(wifi_register_types)

MC892WifiSDIODevice *mc892_wifi_sdio_init(Object *parent, MemoryRegion *sysmem,
                                        DeviceState *gic)
{
    DeviceState *dev = qdev_new(TYPE_MC892_WIFI_SDIO);
    MC892WifiSDIODevice *d = MC892_WIFI_SDIO(dev);
    SysBusDevice *bus = SYS_BUS_DEVICE(dev);

    d->sysmem = sysmem;
    object_property_add_child(parent, TYPE_MC892_WIFI_SDIO, OBJECT(dev));
    sysbus_realize_and_unref(bus, &error_fatal);
    sysbus_connect_irq(bus, 0, qdev_get_gpio_in(gic, MC892_WIFI_SDIO_INTID0 - 32));
    sysbus_connect_irq(bus, 1, qdev_get_gpio_in(gic, MC892_WIFI_SDIO_INTID1 - 32));
    return d;
}
#endif
