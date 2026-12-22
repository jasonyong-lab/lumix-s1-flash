/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef MC892_STANDALONE
#include "qemu/osdep.h"
#include "qemu/rcu.h"
#include "hw/irq.h"
#include "hw/sysbus.h"
#include "qapi/error.h"
#include "qapi/qmp/qdict.h"
#include "qapi/qmp/qlist.h"
#include "qapi/qmp/qnum.h"
#include "qapi/visitor.h"
#else
#include <stdlib.h>
#include <string.h>
#endif
#include "mc892_dwc3.h"

enum {
    GSBUSCFG0 = 0xc100, GCTL = 0xc110, GSNPSID = 0xc120,
    GHWPARAMS0 = 0xc140, GHWPARAMS7 = 0xc15c, GHWPARAMS8 = 0xc600,
    GUSB2PHYCFG0 = 0xc200, GUSB3PIPECTL0 = 0xc2c0,
    GEVNTADRLO = 0xc400, GEVNTADRHI = 0xc404,
    GEVNTSIZ = 0xc408, GEVNTCOUNT = 0xc40c,
    DCFG = 0xc700, DCTL = 0xc704, DEVTEN = 0xc708, DSTS = 0xc70c,
    DALEPENA = 0xc720,
    EP_MAILBOX = 0xc800, EP_STRIDE = 16, EP_SLOTS = 32,
};

#define SNPSID UINT32_C(0x5533250a)
#define CORE_RESET (1u << 11)
#define PERIPHERAL (2u << 12)
#define CSFTRST (1u << 30)
#define RUN_STOP (UINT32_C(1) << 31)
#define DEVCTRLHLT (1u << 22)
#define DEV_SPEED 7u
#define DEV_ADDRESS (0x7fu << 3)
#define EVENT_MASK (UINT32_C(1) << 31)
#define EVENT_BYTES 0xfffcu
#define CMD_ACTIVE (1u << 10)
#define CMD_IOC (1u << 8)
#define CMD_FORCE_REMOVE (1u << 11)
#define CMD_ERROR (1u << 15)
#define CMD_RESOURCE (0x7fu << 16)
#define CMD_TYPE 0xfu
#define TRB_SIZE 0xffffffu
#define EP_ENABLE_MASK ((1u << MC892_DWC3_ENDPOINTS) - 1)

static const uint32_t hwparams[] = {
    0x40204048, 1u << 15, 0,
    ((MC892_DWC3_ENDPOINTS / 2) << 18) | (MC892_DWC3_ENDPOINTS << 12) | 0x15,
    0, 0, 0, 0, 0,
};

enum {
    SETEPCONFIG = 1, SETTRANSFRESOURCE = 2, SETSTALL = 4, CLEARSTALL = 5,
    STARTTRANSFER = 6, UPDATETRANSFER = 7, ENDTRANSFER = 8, STARTCFG = 9,
};
enum { DISCONNECT = 0, USB_RESET = 1, CONNECT_DONE = 2 };
enum { XFER_COMPLETE = 1, XFER_PROGRESS = 2, XFER_NOT_READY = 3, CMD_COMPLETE = 7 };
enum {
    STATUS_BUSERR = 1, STATUS_SHORT = 2, STATUS_IOC = 4, STATUS_LST = 8,
    NRDY_DATA = 1, NRDY_STATUS = 2, NRDY_ACTIVE = 8,
};
enum {
    TRB_HWO = 1, TRB_LST = 2, TRB_CHN = 4, TRB_ISP = 0x400, TRB_IOC = 0x800,
    TRB_NORMAL = 1, TRB_SETUP = 2, TRB_STATUS2 = 3, TRB_STATUS3 = 4, TRB_DATA = 5,
    TRB_BYTES = 16, TRB_LIMIT = 32, SETUP_BYTES = 8,
};
enum { CONTROL_SETUP, CONTROL_DATA, CONTROL_STATUS };

typedef struct {
    MC892DWC3Token token;
    MC892DWC3Result result;
    uint8_t *data;
    size_t size, actual;
    bool notified;
} HostPacket;

typedef struct {
    uint32_t par[3], config1;
    uint64_t trb;
    unsigned max_packet, resource;
    bool active, configured, allocated, stalled;
    HostPacket packet;
} Endpoint;

typedef struct {
    uint64_t addr, buffer;
    uint32_t length, control;
    size_t bytes;
} TRB;

struct MC892DWC3 {
    MC892DWC3DMA dma;
    MC892DWC3IRQ irq;
    void *opaque;
    Endpoint eps[MC892_DWC3_ENDPOINTS];
    uint32_t commands[EP_SLOTS];
    uint32_t gsbuscfg0, gctl, usb2phy, usb3pipe, dcfg, dctl, devten, dalepena;
    uint64_t ring_addr;
    uint32_t ring_size, ring_pos, ring_count;
    bool ring_masked, irq_level, config_started, attached, connected;
    unsigned host_speed, link_speed, next_resource;
    unsigned ctrl_stage, ctrl_direction, ctrl_remaining, ctrl_status_type;
    uint64_t events, dropped_events, command_errors, dma_errors;
    uint64_t packets, bytes_in, bytes_out;
};

static uint32_t load_le32(const uint8_t *p)
{
    return p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}

static void store_le32(uint8_t *p, uint32_t v)
{
    p[0] = v;
    p[1] = v >> 8;
    p[2] = v >> 16;
    p[3] = v >> 24;
}

static bool dma_access(MC892DWC3 *s, uint64_t addr, uint8_t *buf,
                       size_t bytes, bool to_guest)
{
    if (!bytes) {
        return true;
    }
    if (bytes - 1 > UINT64_MAX - addr ||
        !s->dma(s->opaque, addr, buf, bytes, to_guest)) {
        s->dma_errors++;
        return false;
    }
    return true;
}

static void update_irq(MC892DWC3 *s)
{
    bool level = s->ring_count && !s->ring_masked;

    if (level != s->irq_level) {
        s->irq_level = level;
        if (s->irq) {
            s->irq(s->opaque, MC892_DWC3_INTID, level);
        }
    }
}

static void post_event(MC892DWC3 *s, uint32_t event)
{
    uint8_t word[4];

    if (s->ring_count == s->ring_size || (s->ring_addr & 3) ||
        !dma_access(s, s->ring_addr, NULL, s->ring_size, true)) {
        s->dropped_events++;
        return;
    }
    store_le32(word, event);
    if (!dma_access(s, s->ring_addr + s->ring_pos, word, sizeof(word), true)) {
        s->dropped_events++;
        return;
    }
    s->ring_pos = (s->ring_pos + sizeof(word)) % s->ring_size;
    s->ring_count += sizeof(word);
    s->events++;
    update_irq(s);
}

static void device_event(MC892DWC3 *s, unsigned type)
{
    if (s->devten & (1u << type)) {
        post_event(s, 1 | (type << 8));
    }
}

static void endpoint_event(MC892DWC3 *s, unsigned ep, unsigned type,
                           unsigned status, unsigned param)
{
    /* DEPCFG[10:8] enables the three transfer-related event types. */
    if (type == CMD_COMPLETE || (s->eps[ep].config1 & (1u << (7 + type)))) {
        post_event(s, (ep << 1) | (type << 6) | (status << 12) | (param << 16));
    }
}

static void retire(Endpoint *ep, bool keep_index, MC892DWC3Result result)
{
    ep->active = false;
    if (!keep_index) {
        ep->resource = 0;
    }
    if (ep->packet.result == MC892_DWC3_PENDING) {
        ep->packet.result = result;
    }
}

static void reset_device(MC892DWC3 *s)
{
    for (unsigned i = 0; i < MC892_DWC3_ENDPOINTS; i++) {
        Endpoint *ep = &s->eps[i];

        retire(ep, false, MC892_DWC3_CANCELLED);
        *ep = (Endpoint){ .packet = ep->packet };
    }
    memset(s->commands, 0, sizeof(s->commands));
    s->dcfg = s->dctl = s->devten = s->dalepena = 0;
    s->ring_addr = s->ring_size = s->ring_pos = s->ring_count = 0;
    s->ring_masked = s->connected = s->config_started = false;
    s->link_speed = 0;
    s->ctrl_stage = CONTROL_SETUP;
    update_irq(s);
}

MC892DWC3 *mc892_dwc3_new(MC892DWC3DMA dma, MC892DWC3IRQ irq, void *opaque)
{
    MC892DWC3 *s = dma ? calloc(1, sizeof(*s)) : NULL;

    if (s) {
        s->dma = dma;
        s->irq = irq;
        s->opaque = opaque;
        s->gctl = PERIPHERAL;
    }
    return s;
}

static void clear_packet(HostPacket *packet)
{
    free(packet->data);
    *packet = (HostPacket){0};
}

void mc892_dwc3_reset(MC892DWC3 *s)
{
    reset_device(s);
    for (unsigned i = 0; i < MC892_DWC3_ENDPOINTS; i++) {
        clear_packet(&s->eps[i].packet);
    }
    s->gsbuscfg0 = s->usb2phy = s->usb3pipe = 0;
    s->gctl = PERIPHERAL;
    s->attached = false;
    s->host_speed = s->next_resource = 0;
    s->events = s->dropped_events = s->command_errors = s->dma_errors = 0;
    s->packets = s->bytes_in = s->bytes_out = 0;
}

void mc892_dwc3_free(MC892DWC3 *s)
{
    if (s) {
        mc892_dwc3_reset(s);
        free(s);
    }
}

/* Preserve the SETUP already armed by gadget bind before the first bus reset.
 * The gadget may still send ENDTRANSFER for data resources retired on reset.
 */
static void reset_link_transfers(MC892DWC3 *s)
{
    for (unsigned i = 0; i < MC892_DWC3_ENDPOINTS; i++) {
        s->eps[i].stalled = false;
        if (i != 0 || s->ctrl_stage != CONTROL_SETUP) {
            retire(&s->eps[i], i >= 2, MC892_DWC3_CANCELLED);
        } else if (s->eps[i].packet.result == MC892_DWC3_PENDING) {
            s->eps[i].packet.result = MC892_DWC3_CANCELLED;
        }
    }
    s->ctrl_stage = CONTROL_SETUP;
    s->dcfg &= ~DEV_ADDRESS;
}

static unsigned speed_rank(unsigned speed)
{
    static const unsigned ranks[] = { 3, 2, 1, 2, 4 };

    return speed < sizeof(ranks) / sizeof(ranks[0]) ? ranks[speed] : 0;
}

bool mc892_dwc3_host_reset(MC892DWC3 *s)
{
    unsigned limit = s->dcfg & DEV_SPEED;

    if (!s->attached || !(s->dctl & RUN_STOP)) {
        return false;
    }
    if (!speed_rank(limit)) {
        limit = MC892_DWC3_HIGH;
    }
    reset_link_transfers(s);
    s->connected = true;
    s->link_speed = speed_rank(limit) < speed_rank(s->host_speed) ? limit : s->host_speed;
    device_event(s, USB_RESET);
    device_event(s, CONNECT_DONE);
    return true;
}

bool mc892_dwc3_host_connect(MC892DWC3 *s, MC892DWC3Speed speed)
{
    if (!speed_rank(speed)) {
        return false;
    }
    if (s->attached) {
        return s->host_speed == (unsigned)speed;
    }
    s->attached = true;
    s->host_speed = speed;
    mc892_dwc3_host_reset(s);
    return true;
}

bool mc892_dwc3_host_attached(const MC892DWC3 *s)
{
    return s->attached;
}

static void drop_link(MC892DWC3 *s)
{
    if (s->connected) {
        s->connected = false;
        s->link_speed = 0;
        reset_link_transfers(s);
        device_event(s, DISCONNECT);
    }
}

void mc892_dwc3_host_disconnect(MC892DWC3 *s)
{
    s->attached = false;
    drop_link(s);
}

static unsigned trb_type(const MC892DWC3 *s, unsigned ep)
{
    if (ep >= 2) {
        return TRB_NORMAL;
    }
    switch (s->ctrl_stage) {
    case CONTROL_SETUP:
        return ep == 0 ? TRB_SETUP : 0;
    case CONTROL_DATA:
        return ep == s->ctrl_direction ? TRB_DATA : 0;
    default:
        return ep != s->ctrl_direction ? s->ctrl_status_type : 0;
    }
}

static MC892DWC3Result load_trb(MC892DWC3 *s, unsigned ep, uint64_t addr, TRB *trb)
{
    uint8_t raw[TRB_BYTES];
    unsigned type = trb_type(s, ep);

    if (!type || (addr & (TRB_BYTES - 1))) {
        return MC892_DWC3_INVALID;
    }
    if (!dma_access(s, addr, NULL, sizeof(raw), true) ||
        !dma_access(s, addr, raw, sizeof(raw), false)) {
        return MC892_DWC3_DMA_ERROR;
    }
    trb->addr = addr;
    trb->buffer = load_le32(raw) | ((uint64_t)load_le32(raw + 4) << 32);
    trb->length = load_le32(raw + 8) & TRB_SIZE;
    trb->control = load_le32(raw + 12);
    if (!(trb->control & TRB_HWO)) {
        return MC892_DWC3_PENDING;
    }
    if (((trb->control >> 4) & 0x3f) != type ||
        (type == TRB_SETUP && trb->length != SETUP_BYTES) ||
        ((type == TRB_STATUS2 || type == TRB_STATUS3) && trb->length) ||
        (ep < 2 && (trb->control & TRB_CHN))) {
        return MC892_DWC3_INVALID;
    }
    if (!dma_access(s, trb->buffer, NULL, trb->length, !(ep & 1))) {
        return MC892_DWC3_DMA_ERROR;
    }
    return MC892_DWC3_OK;
}

static void not_ready(MC892DWC3 *s, unsigned ep)
{
    Endpoint *endpoint = &s->eps[ep];
    unsigned status = endpoint->active ? NRDY_ACTIVE : 0;

    if (!endpoint->packet.notified) {
        endpoint->packet.notified = true;
        if (ep < 2) {
            if (s->ctrl_stage == CONTROL_DATA) {
                status = NRDY_DATA;
            } else if (s->ctrl_stage == CONTROL_STATUS) {
                status = NRDY_STATUS;
            }
        }
        endpoint_event(s, ep, XFER_NOT_READY, status, 0);
    }
}

static void advance_control(MC892DWC3 *s, unsigned ep, const HostPacket *packet)
{
    switch (s->ctrl_stage) {
    case CONTROL_SETUP:
        s->eps[0].stalled = s->eps[1].stalled = false;
        s->ctrl_remaining = packet->data[6] | (packet->data[7] << 8);
        s->ctrl_direction = s->ctrl_remaining ? packet->data[0] >> 7 : 0;
        s->ctrl_status_type = s->ctrl_remaining ? TRB_STATUS3 : TRB_STATUS2;
        s->ctrl_stage = s->ctrl_remaining ? CONTROL_DATA : CONTROL_STATUS;
        break;
    case CONTROL_DATA:
        s->ctrl_remaining -= packet->actual;
        /* A full-size USB data packet can be followed by another DATA TRB
         * (including a terminating ZLP) before the opposite-direction status.
         */
        if (!s->ctrl_remaining || !packet->actual ||
            packet->actual % s->eps[ep].max_packet) {
            s->ctrl_stage = CONTROL_STATUS;
        }
        break;
    default:
        s->ctrl_stage = CONTROL_SETUP;
        break;
    }
}

/* Plan up to the guest's 32-entry pool before touching any payload or HWO.
 * A chained resource can stay live between host transfers and across UPDATE.
 */
static MC892DWC3Result plan_transfer(MC892DWC3 *s, unsigned ep, TRB *plan,
                                      unsigned *count, bool *complete)
{
    Endpoint *endpoint = &s->eps[ep];
    uint64_t addr = endpoint->trb;
    size_t left = endpoint->packet.size;

    for (unsigned i = 0; i < TRB_LIMIT; i++) {
        TRB *t = &plan[i];
        MC892DWC3Result result = load_trb(s, ep, addr, t);

        if (result != MC892_DWC3_OK) {
            return result;
        }
        t->bytes = left < t->length ? left : t->length;
        left -= t->bytes;
        *complete = ep < 2 || (t->control & TRB_LST) || t->bytes < t->length;
        if (!*complete && addr > UINT64_MAX - TRB_BYTES) {
            s->dma_errors++;
            return MC892_DWC3_DMA_ERROR;
        }
        if (*complete || !(t->control & TRB_CHN) || !left) {
            if (left && !(ep & 1)) {
                return MC892_DWC3_NO_SPACE;
            }
            *count = i + 1;
            return MC892_DWC3_OK;
        }
        addr += TRB_BYTES;
    }
    return MC892_DWC3_INVALID;
}

static bool execute_transfer(MC892DWC3 *s, unsigned ep, TRB *plan, unsigned count)
{
    HostPacket *packet = &s->eps[ep].packet;
    size_t offset = 0;

    for (unsigned i = 0; i < count; i++) {
        TRB *t = &plan[i];

        if (t->bytes && !dma_access(s, t->buffer, packet->data + offset,
                                    t->bytes, !(ep & 1))) {
            return false;
        }
        offset += t->bytes;
    }
    for (unsigned i = 0; i < count; i++) {
        TRB *t = &plan[i];
        uint8_t raw[8];

        store_le32(raw, t->length - t->bytes);
        store_le32(raw + 4, t->control & ~TRB_HWO);
        if (!dma_access(s, t->addr + 8, raw, sizeof(raw), true)) {
            return false;
        }
    }
    packet->actual = offset;
    return true;
}

static void kick_endpoint(MC892DWC3 *s, unsigned ep)
{
    Endpoint *endpoint = &s->eps[ep];
    HostPacket *packet = &endpoint->packet;
    TRB plan[TRB_LIMIT];
    unsigned count;
    bool complete;
    MC892DWC3Result result;

    if (packet->result != MC892_DWC3_PENDING) {
        return;
    }
    if (endpoint->stalled && packet->token != MC892_DWC3_SETUP) {
        packet->result = MC892_DWC3_STALL;
        return;
    }
    if (!endpoint->active) {
        not_ready(s, ep);
        return;
    }
    result = plan_transfer(s, ep, plan, &count, &complete);
    if (result == MC892_DWC3_PENDING) {
        not_ready(s, ep);
        return;
    }
    if (result == MC892_DWC3_NO_SPACE) {
        /* The host can retry with a transfer that fits the posted TRBs. */
        packet->result = MC892_DWC3_INVALID;
        return;
    }
    if (result != MC892_DWC3_OK) {
        retire(endpoint, false, result);
        endpoint_event(s, ep, XFER_COMPLETE, STATUS_BUSERR, 0);
        return;
    }
    if (!execute_transfer(s, ep, plan, count)) {
        retire(endpoint, false, MC892_DWC3_DMA_ERROR);
        endpoint_event(s, ep, XFER_COMPLETE, STATUS_BUSERR, 0);
        return;
    }
    packet->result = MC892_DWC3_OK;
    s->packets++;
    if (ep & 1) {
        s->bytes_in += packet->actual;
    } else {
        s->bytes_out += packet->actual;
    }
    if (complete) {
        retire(endpoint, false, MC892_DWC3_OK);
        if (ep < 2) {
            advance_control(s, ep, packet);
        }
    } else {
        endpoint->trb = plan[count - 1].addr + TRB_BYTES;
    }
    for (unsigned i = 0; i < count; i++) {
        const TRB *t = &plan[i];
        bool last = complete && i == count - 1;
        bool short_packet = t->bytes < t->length;
        unsigned status = (short_packet ? STATUS_SHORT : 0) |
                          ((t->control & TRB_LST) ? STATUS_LST : 0) |
                          ((t->control & TRB_IOC) ? STATUS_IOC : 0);

        if (last && ((t->control & (TRB_IOC | TRB_LST)) ||
                     !(t->control & TRB_CHN) ||
                     (short_packet && (t->control & TRB_ISP)))) {
            endpoint_event(s, ep, XFER_COMPLETE, status, 0);
        } else if (!last && (t->control & TRB_IOC)) {
            endpoint_event(s, ep, XFER_PROGRESS, status, 0);
        }
    }
}

MC892DWC3Result mc892_dwc3_host_queue(MC892DWC3 *s, unsigned ep,
                                    MC892DWC3Token token, const uint8_t *data,
                                    size_t size)
{
    HostPacket *packet;
    unsigned type;
    bool in = token == MC892_DWC3_IN;

    if (ep >= MC892_DWC3_ENDPOINTS || size > TRB_SIZE) {
        return MC892_DWC3_INVALID;
    }
    switch (token) {
    case MC892_DWC3_SETUP:
        if (ep || size != SETUP_BYTES) {
            return MC892_DWC3_INVALID;
        }
        break;
    case MC892_DWC3_OUT:
    case MC892_DWC3_IN:
        if (in != (bool)(ep & 1)) {
            return MC892_DWC3_INVALID;
        }
        break;
    default:
        return MC892_DWC3_INVALID;
    }
    if ((in && data) || (!in && size && !data)) {
        return MC892_DWC3_INVALID;
    }
    if (!s->connected || !(s->dalepena & (1u << ep)) || !s->eps[ep].allocated) {
        return MC892_DWC3_OFFLINE;
    }
    packet = &s->eps[ep].packet;
    if (packet->result != MC892_DWC3_EMPTY) {
        return MC892_DWC3_BUSY;
    }
    type = trb_type(s, ep);
    if (ep < 2 && (token == MC892_DWC3_SETUP || !s->eps[ep].stalled)) {
        if (!type || (type == TRB_SETUP) != (token == MC892_DWC3_SETUP) ||
            (type == TRB_DATA && size > s->ctrl_remaining) ||
            ((type == TRB_STATUS2 || type == TRB_STATUS3) && size)) {
            return MC892_DWC3_INVALID;
        }
    }
    if (size) {
        packet->data = malloc(size);
        if (!packet->data) {
            return MC892_DWC3_NO_SPACE;
        }
        if (!in) {
            memcpy(packet->data, data, size);
        }
    }
    packet->token = token;
    packet->size = size;
    packet->result = MC892_DWC3_PENDING;
    kick_endpoint(s, ep);
    return MC892_DWC3_OK;
}

MC892DWC3Result mc892_dwc3_host_take(MC892DWC3 *s, unsigned ep, uint8_t *data,
                                   size_t capacity, size_t *actual)
{
    HostPacket *packet;
    MC892DWC3Result result;

    if (ep >= MC892_DWC3_ENDPOINTS || !actual) {
        return MC892_DWC3_INVALID;
    }
    packet = &s->eps[ep].packet;
    result = packet->result;
    *actual = packet->actual;
    if (result == MC892_DWC3_PENDING || result == MC892_DWC3_EMPTY) {
        return result;
    }
    if (result == MC892_DWC3_OK && packet->token == MC892_DWC3_IN && packet->actual) {
        if (!data || capacity < packet->actual) {
            return MC892_DWC3_NO_SPACE;
        }
        memcpy(data, packet->data, packet->actual);
    }
    clear_packet(packet);
    return result;
}

static bool endpoint_command(MC892DWC3 *s, unsigned epnum, uint32_t value,
                             unsigned *resource)
{
    Endpoint *ep = &s->eps[epnum];
    unsigned type, max_packet;
    uint64_t addr;
    TRB trb;

    switch (value & CMD_TYPE) {
    case STARTCFG:
        if (epnum || (*resource != 0 && (*resource != 2 || !s->config_started))) {
            return false;
        }
        for (unsigned i = *resource; i < MC892_DWC3_ENDPOINTS; i++) {
            Endpoint *p = &s->eps[i];
            retire(p, false, MC892_DWC3_CANCELLED);
            p->configured = p->allocated = p->stalled = false;
        }
        if (!*resource) {
            s->ctrl_stage = CONTROL_SETUP;
        }
        s->config_started = true;
        return true;
    case SETEPCONFIG:
        type = (ep->par[0] >> 1) & 3;
        max_packet = (ep->par[0] >> 3) & 0x7ff;
        if (!s->config_started || ((ep->par[1] >> 25) & 31) != epnum ||
            (ep->par[1] & 31) || !max_packet || max_packet > 1024 ||
            (epnum < 2 ? type != 0 : type < 2)) {
            return false;
        }
        ep->config1 = ep->par[1];
        ep->max_packet = max_packet;
        ep->configured = true;
        return true;
    case SETTRANSFRESOURCE:
        if (!ep->configured || (ep->par[0] & 0xffff) != 1) {
            return false;
        }
        ep->allocated = true;
        return true;
    case SETSTALL:
    case CLEARSTALL:
        if (!ep->configured) {
            return false;
        }
        ep->stalled = (value & CMD_TYPE) == SETSTALL;
        if (epnum < 2) {
            s->eps[0].stalled = s->eps[1].stalled = ep->stalled;
            if (ep->stalled) {
                retire(&s->eps[0], false, MC892_DWC3_STALL);
                retire(&s->eps[1], false, MC892_DWC3_STALL);
                s->ctrl_stage = CONTROL_SETUP;
            }
        }
        return true;
    case STARTTRANSFER:
        addr = ((uint64_t)ep->par[0] << 32) | ep->par[1];
        if (!(s->dalepena & (1u << epnum)) || !ep->allocated || ep->active ||
            load_trb(s, epnum, addr, &trb) != MC892_DWC3_OK) {
            return false;
        }
        ep->trb = addr;
        ep->active = true;
        s->next_resource = s->next_resource % 127 + 1;
        ep->resource = *resource = s->next_resource;
        return true;
    case UPDATETRANSFER:
        return ep->active && *resource == ep->resource &&
               load_trb(s, epnum, ep->trb, &trb) == MC892_DWC3_OK;
    case ENDTRANSFER:
        if (!*resource || *resource != ep->resource) {
            return false;
        }
        /* Both END variants retire synchronously. The guest reclaims HWO. */
        retire(ep, false, MC892_DWC3_CANCELLED);
        return true;
    default:
        return false;
    }
}

static void command_write(MC892DWC3 *s, unsigned ep, uint32_t value)
{
    unsigned type = value & CMD_TYPE;
    unsigned resource = (value & CMD_RESOURCE) >> 16;
    uint32_t command = value & (CMD_TYPE | CMD_IOC | CMD_FORCE_REMOVE | CMD_RESOURCE);
    bool ok;

    if (!(value & CMD_ACTIVE)) {
        s->commands[ep] = command;
        return;
    }
    ok = ep < MC892_DWC3_ENDPOINTS && endpoint_command(s, ep, value, &resource);
    s->commands[ep] = (command & ~CMD_RESOURCE) | (resource << 16);
    if (!ok) {
        s->commands[ep] |= CMD_ERROR;
        s->command_errors++;
    }
    if (ep < MC892_DWC3_ENDPOINTS && (value & CMD_IOC)) {
        endpoint_event(s, ep, CMD_COMPLETE, ok ? 0 : 8, (type << 8) | resource);
    }
    if (ok && (type == STARTTRANSFER || type == UPDATETRANSFER || type == SETSTALL)) {
        kick_endpoint(s, ep);
    }
}

static bool valid_mmio(uint64_t addr, unsigned size)
{
    return size == 4 && !(addr & 3) && addr >= MC892_DWC3_BASE &&
           addr - MC892_DWC3_BASE < MC892_DWC3_SIZE;
}

bool mc892_dwc3_read(const MC892DWC3 *s, uint64_t addr, unsigned size,
                     uint32_t *value)
{
    uint32_t off;

    if (!value || !valid_mmio(addr, size)) {
        return false;
    }
    off = addr - MC892_DWC3_BASE;
    if (off >= EP_MAILBOX && off < EP_MAILBOX + EP_STRIDE * EP_SLOTS) {
        unsigned ep = (off - EP_MAILBOX) / EP_STRIDE;
        unsigned word = (off % EP_STRIDE) / 4;

        *value = word == 3 ? s->commands[ep] :
                 ep < MC892_DWC3_ENDPOINTS ? s->eps[ep].par[2 - word] : 0;
        return true;
    }
    if (off >= GHWPARAMS0 && off <= GHWPARAMS7) {
        *value = hwparams[(off - GHWPARAMS0) / 4];
        return true;
    }
    switch (off) {
    case GSBUSCFG0: *value = s->gsbuscfg0; break;
    case GCTL: *value = s->gctl; break;
    case GSNPSID: *value = SNPSID; break;
    case GHWPARAMS8: *value = hwparams[8]; break;
    case GUSB2PHYCFG0: *value = s->usb2phy; break;
    case GUSB3PIPECTL0: *value = s->usb3pipe; break;
    case GEVNTADRLO: *value = s->ring_addr; break;
    case GEVNTADRHI: *value = s->ring_addr >> 32; break;
    case GEVNTSIZ: *value = s->ring_size | (s->ring_masked ? EVENT_MASK : 0); break;
    case GEVNTCOUNT: *value = s->ring_count; break;
    case DCFG: *value = s->dcfg; break;
    case DCTL: *value = s->dctl; break;
    case DEVTEN: *value = s->devten; break;
    case DSTS: *value = ((s->dctl & RUN_STOP) ? 0 : DEVCTRLHLT) | s->link_speed; break;
    case DALEPENA: *value = s->dalepena; break;
    default: *value = 0; break;
    }
    return true;
}

static void program_ring(MC892DWC3 *s, uint64_t addr, uint32_t size)
{
    if (addr != s->ring_addr || size != s->ring_size) {
        s->ring_addr = addr;
        s->ring_size = size;
        s->ring_pos = s->ring_count = 0;
    }
    update_irq(s);
}

bool mc892_dwc3_write(MC892DWC3 *s, uint64_t addr, unsigned size, uint32_t value)
{
    uint32_t off;

    if (!valid_mmio(addr, size)) {
        return false;
    }
    off = addr - MC892_DWC3_BASE;
    if (off >= EP_MAILBOX && off < EP_MAILBOX + EP_STRIDE * EP_SLOTS) {
        unsigned ep = (off - EP_MAILBOX) / EP_STRIDE;
        unsigned word = (off % EP_STRIDE) / 4;

        if (word == 3) {
            command_write(s, ep, value);
        } else if (ep < MC892_DWC3_ENDPOINTS) {
            s->eps[ep].par[2 - word] = value;
        }
        return true;
    }
    switch (off) {
    case GSBUSCFG0:
        s->gsbuscfg0 = value;
        break;
    case GCTL:
        if ((value & CORE_RESET) && !(s->gctl & CORE_RESET)) {
            reset_device(s);
        }
        s->gctl = value;
        break;
    case GUSB2PHYCFG0:
        s->usb2phy = value;
        break;
    case GUSB3PIPECTL0:
        s->usb3pipe = value;
        break;
    case GEVNTADRLO:
        program_ring(s, (s->ring_addr & (UINT64_MAX << 32)) | value, s->ring_size);
        break;
    case GEVNTADRHI:
        program_ring(s, (uint32_t)s->ring_addr | ((uint64_t)value << 32), s->ring_size);
        break;
    case GEVNTSIZ:
        s->ring_masked = value & EVENT_MASK;
        program_ring(s, s->ring_addr, value & EVENT_BYTES);
        break;
    case GEVNTCOUNT:
        value &= EVENT_BYTES;
        s->ring_count -= value < s->ring_count ? value : s->ring_count;
        update_irq(s);
        break;
    case DCFG:
        s->dcfg = value;
        break;
    case DCTL: {
        bool was_running = s->dctl & RUN_STOP;

        if (value & CSFTRST) {
            reset_device(s);
            break;
        }
        s->dctl = value;
        if (!(value & RUN_STOP)) {
            drop_link(s);
        } else if (!was_running) {
            mc892_dwc3_host_reset(s);
        }
        break;
    }
    case DEVTEN:
        s->devten = value;
        break;
    case DALEPENA: {
        uint32_t disabled = s->dalepena & ~value;

        s->dalepena = value & EP_ENABLE_MASK;
        for (unsigned i = 0; i < MC892_DWC3_ENDPOINTS; i++) {
            if (disabled & (1u << i)) {
                retire(&s->eps[i], true, MC892_DWC3_CANCELLED);
            }
        }
        if (disabled & 3) {
            retire(&s->eps[0], false, MC892_DWC3_CANCELLED);
            retire(&s->eps[1], false, MC892_DWC3_CANCELLED);
            s->ctrl_stage = CONTROL_SETUP;
        }
        break;
    }
    default:
        break;
    }
    return true;
}

#ifndef MC892_STANDALONE
G_DEFINE_AUTOPTR_CLEANUP_FUNC(QObject, qobject_unref_impl)

struct MC892DWC3Device {
    SysBusDevice parent_obj;
    MemoryRegion mmio;
    MemoryRegion *sysmem;
    MemoryRegion *gicd;
    AddressSpace dma_as;
    qemu_irq irq;
    MC892DWC3 *core;
    bool irq_routed, host_at_power_on;
};
DECLARE_INSTANCE_CHECKER(MC892DWC3Device, MC892_DWC3, TYPE_MC892_DWC3)

static bool qemu_dwc3_dma(void *opaque, uint64_t address, uint8_t *buf,
                          size_t bytes, bool to_guest)
{
    MC892DWC3Device *d = opaque;
    AddressSpace *as = &d->dma_as;
    MemTxAttrs attrs = { .memory = 1 };
    hwaddr next = address;
    size_t left = bytes;

    RCU_READ_LOCK_GUARD();
    while (left) {
        hwaddr translated, length = left;
        MemoryRegion *mr = address_space_translate(as, next, &translated,
                                                  &length, to_guest, attrs);
        if (!length || length > left || !memory_region_is_ram(mr) ||
            memory_region_is_rom(mr) || !memory_access_is_direct(mr, to_guest)) {
            return false;
        }
        next += length;
        left -= length;
    }
    if (!buf) {
        return true;
    }
    if (to_guest) {
        return address_space_write(as, address, attrs, buf, bytes) == MEMTX_OK;
    }
    return address_space_read(as, address, attrs, buf, bytes) == MEMTX_OK;
}

static void qemu_dwc3_irq(void *opaque, unsigned intid, bool level)
{
    MC892DWC3Device *d = opaque;

    assert(intid == MC892_DWC3_INTID);
    qemu_set_irq(d->irq, level);
}

static uint64_t qemu_dwc3_read(void *opaque, hwaddr offset, unsigned size)
{
    MC892DWC3Device *d = opaque;
    uint32_t value = 0;

    mc892_dwc3_read(d->core, MC892_DWC3_BASE + offset, size, &value);
    return value;
}

static void qemu_dwc3_write(void *opaque, hwaddr offset, uint64_t value, unsigned size)
{
    MC892DWC3Device *d = opaque;

    if (offset == GEVNTSIZ && (value & EVENT_BYTES) && !d->irq_routed) {
        const hwaddr config = 0xc00 + MC892_DWC3_INTID / 4;
        const hwaddr target = 0x800 + MC892_DWC3_INTID;
        const unsigned edge = 1u << (2 * (MC892_DWC3_INTID % 4) + 1);
        uint64_t triggers = 0;

        /* The RTOS initializes SPI targets to CPU0. The Linux distributor
         * window protects routes owned by CPUs 0-2. Hand the dedicated DWC3
         * SPI to CPU3 when the gadget driver first provisions its event ring,
         * before it requests the IRQ. Leave subsequent affinity to the guest.
         */
        memory_region_dispatch_read(d->gicd, config, &triggers, MO_8,
                                    MEMTXATTRS_UNSPECIFIED);
        memory_region_dispatch_write(d->gicd, config, triggers & ~edge, MO_8,
                                     MEMTXATTRS_UNSPECIFIED);
        memory_region_dispatch_write(d->gicd, target, 1u << 3, MO_8,
                                     MEMTXATTRS_UNSPECIFIED);
        d->irq_routed = true;
    }
    mc892_dwc3_write(d->core, MC892_DWC3_BASE + offset, size, value);
}

static const MemoryRegionOps dwc3_ops = {
    .read = qemu_dwc3_read,
    .write = qemu_dwc3_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 4, .max_access_size = 4, .unaligned = false },
    .impl = { .min_access_size = 4, .max_access_size = 4 },
};

static const char *host_status(MC892DWC3Result result)
{
    static const char *const names[] = {
        [MC892_DWC3_EMPTY] = "empty", [MC892_DWC3_OK] = "ok",
        [MC892_DWC3_PENDING] = "pending", [MC892_DWC3_BUSY] = "busy",
        [MC892_DWC3_STALL] = "stall", [MC892_DWC3_OFFLINE] = "offline",
        [MC892_DWC3_INVALID] = "invalid", [MC892_DWC3_DMA_ERROR] = "dma-error",
        [MC892_DWC3_CANCELLED] = "cancelled", [MC892_DWC3_NO_SPACE] = "no-space",
    };

    return names[result];
}

static void dwc3_host_link_set(Object *obj, const char *action, Error **errp)
{
    MC892DWC3 *s = MC892_DWC3(obj)->core;

    if (!s) {
        error_setg(errp, "MC892 DWC3 is not realized");
    } else if (!strcmp(action, "disconnect")) {
        mc892_dwc3_host_disconnect(s);
    } else if (!strcmp(action, "reset")) {
        if (!mc892_dwc3_host_reset(s)) {
            error_setg(errp, "MC892 DWC3 host reset: offline");
        }
    } else if (!strcmp(action, "connect-hs") || !strcmp(action, "connect-ss")) {
        MC892DWC3Speed speed = !strcmp(action, "connect-hs") ?
                              MC892_DWC3_HIGH : MC892_DWC3_SUPER;

        if (!mc892_dwc3_host_connect(s, speed)) {
            error_setg(errp, "MC892 DWC3 host connect: busy");
        }
    } else {
        error_setg(errp, "MC892 DWC3 unknown host-link action '%s'", action);
    }
}

static void dwc3_host_ep_set(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    MC892DWC3 *s = MC892_DWC3(obj)->core;
    unsigned ep = GPOINTER_TO_UINT(opaque);
    g_autoptr(QObject) input = NULL;
    QDict *dict;
    const char *kind;
    g_autofree uint8_t *data = NULL;
    uint64_t length;
    MC892DWC3Token token;
    MC892DWC3Result result;

    if (!s) {
        error_setg(errp, "MC892 DWC3 is not realized");
        return;
    }
    if (!visit_type_any(v, name, &input, errp)) {
        return;
    }
    dict = qobject_to(QDict, input);
    kind = dict ? qdict_get_try_str(dict, "token") : NULL;
    if (!kind || qdict_size(dict) != 2) {
        error_setg(errp, "MC892 DWC3 host transfer requires token and length or data");
        return;
    }
    if (!strcmp(kind, "in")) {
        QNum *n = qobject_to(QNum, qdict_get(dict, "length"));

        token = MC892_DWC3_IN;
        if (!n || !qnum_get_try_uint(n, &length) ||
            length > MC892_DWC3_QMP_MAX_TRANSFER) {
            error_setg(errp, "MC892 DWC3 invalid IN length (maximum %u)",
                       MC892_DWC3_QMP_MAX_TRANSFER);
            return;
        }
    } else if (!strcmp(kind, "out") || !strcmp(kind, "setup")) {
        const char *hex = qdict_get_try_str(dict, "data");
        size_t digits = hex ? strlen(hex) : 0;

        token = !strcmp(kind, "setup") ? MC892_DWC3_SETUP : MC892_DWC3_OUT;
        if (!hex || digits % 2 || digits / 2 > MC892_DWC3_QMP_MAX_TRANSFER) {
            error_setg(errp, "MC892 DWC3 invalid transfer data (expected hex bytes)");
            return;
        }
        length = digits / 2;
        data = g_malloc(length);
        for (size_t i = 0; i < length; i++) {
            int hi = g_ascii_xdigit_value(hex[2 * i]);
            int lo = g_ascii_xdigit_value(hex[2 * i + 1]);

            if (hi < 0 || lo < 0) {
                error_setg(errp, "MC892 DWC3 invalid transfer data (expected hex bytes)");
                return;
            }
            data[i] = (hi << 4) | lo;
        }
    } else {
        error_setg(errp, "MC892 DWC3 unknown transfer token '%s'", kind);
        return;
    }
    result = mc892_dwc3_host_queue(s, ep, token, data, length);
    if (result != MC892_DWC3_OK) {
        error_setg(errp, "MC892 DWC3 host-ep%u queue: %s", ep, host_status(result));
    }
}

static void dwc3_host_ep_get(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    MC892DWC3 *s = MC892_DWC3(obj)->core;
    unsigned ep = GPOINTER_TO_UINT(opaque);
    size_t actual;
    MC892DWC3Result result;
    g_autofree char *hex = NULL;
    QDict *dict;
    QObject *out;

    if (!s) {
        error_setg(errp, "MC892 DWC3 is not realized");
        return;
    }
    result = mc892_dwc3_host_take(s, ep, NULL, 0, &actual);
    if (result == MC892_DWC3_NO_SPACE && actual) {
        static const char digits[] = "0123456789abcdef";
        g_autofree uint8_t *data = g_malloc(actual);

        result = mc892_dwc3_host_take(s, ep, data, actual, &actual);
        assert(result == MC892_DWC3_OK);
        hex = g_malloc(2 * actual + 1);
        for (size_t i = 0; i < actual; i++) {
            hex[2 * i] = digits[data[i] >> 4];
            hex[2 * i + 1] = digits[data[i] & 15];
        }
        hex[2 * actual] = 0;
    }

    dict = qdict_new();
    qdict_put_str(dict, "status", host_status(result));
    qdict_put_int(dict, "actual", actual);
    qdict_put_str(dict, "data", hex ? hex : "");
    out = QOBJECT(dict);
    visit_type_any(v, name, &out, errp);
    qobject_unref(out);
}

static void dwc3_state_get(Object *obj, Visitor *v, const char *name,
                           void *opaque, Error **errp)
{
    const MC892DWC3 *s = MC892_DWC3(obj)->core;
    QDict *dict = qdict_new();
    QList *params = qlist_new();
    QObject *out = QOBJECT(dict);

    (void)opaque;
    qdict_put_int(dict, "gsnpsid", SNPSID);
    for (unsigned i = 0; i < ARRAY_SIZE(hwparams); i++) {
        qlist_append_int(params, hwparams[i]);
    }
    qdict_put(dict, "ghwparams", params);
    if (s) {
        QList *endpoints = qlist_new();

        qdict_put_bool(dict, "running", s->dctl & RUN_STOP);
        qdict_put_bool(dict, "attached", s->attached);
        qdict_put_bool(dict, "connected", s->connected);
        qdict_put_int(dict, "speed", s->link_speed);
        qdict_put_bool(dict, "irq", s->irq_level);
        qdict_put_int(dict, "pending-event-bytes", s->ring_count);
        qdict_put(dict, "ring-address", qnum_from_uint(s->ring_addr));
        qdict_put_int(dict, "ring-size", s->ring_size);
        qdict_put_bool(dict, "ring-masked", s->ring_masked);
        qdict_put_int(dict, "ring-write-offset", s->ring_pos);
        qdict_put_int(dict, "dcfg", s->dcfg);
        qdict_put_int(dict, "event-enable", s->devten);
        qdict_put_int(dict, "events", s->events);
        qdict_put_int(dict, "dropped-events", s->dropped_events);
        qdict_put_int(dict, "dma-errors", s->dma_errors);
        qdict_put_int(dict, "command-errors", s->command_errors);
        qdict_put_int(dict, "packets", s->packets);
        qdict_put_int(dict, "bytes-in", s->bytes_in);
        qdict_put_int(dict, "bytes-out", s->bytes_out);
        for (unsigned i = 0; i < MC892_DWC3_ENDPOINTS; i++) {
            const Endpoint *ep = &s->eps[i];
            QDict *entry = qdict_new();

            qdict_put_int(entry, "ep", i);
            qdict_put_bool(entry, "enabled", s->dalepena & (1u << i));
            qdict_put_bool(entry, "configured", ep->configured);
            qdict_put_bool(entry, "allocated", ep->allocated);
            qdict_put_bool(entry, "active", ep->active);
            qdict_put_bool(entry, "stalled", ep->stalled);
            qdict_put_int(entry, "max-packet", ep->max_packet);
            qdict_put_int(entry, "resource", ep->resource);
            qdict_put(entry, "trb-address", qnum_from_uint(ep->trb));
            qdict_put_str(entry, "host-slot", host_status(ep->packet.result));
            qlist_append(endpoints, entry);
        }
        qdict_put(dict, "endpoints", endpoints);
    }
    visit_type_any(v, name, &out, errp);
    qobject_unref(out);
}

static void dwc3_realize(DeviceState *dev, Error **errp)
{
    MC892DWC3Device *d = MC892_DWC3(dev);

    if (!d->sysmem) {
        error_setg(errp, "MC892 DWC3 requires board system memory");
        return;
    }
    d->core = mc892_dwc3_new(qemu_dwc3_dma, qemu_dwc3_irq, d);
    if (!d->core) {
        error_setg(errp, "unable to allocate MC892 DWC3 core");
        return;
    }
    address_space_init(&d->dma_as, d->sysmem, TYPE_MC892_DWC3);
    memory_region_add_subregion(d->sysmem, MC892_DWC3_BASE, &d->mmio);
}

static void dwc3_unrealize(DeviceState *dev)
{
    MC892DWC3Device *d = MC892_DWC3(dev);

    mc892_dwc3_free(d->core);
    d->core = NULL;
    memory_region_del_subregion(d->sysmem, &d->mmio);
    address_space_destroy(&d->dma_as);
}

static void dwc3_reset(DeviceState *dev)
{
    MC892DWC3Device *d = MC892_DWC3(dev);

    d->irq_routed = false;
    mc892_dwc3_reset(d->core);
    if (d->host_at_power_on) {
        mc892_dwc3_host_connect(d->core, MC892_DWC3_HIGH);
    }
}

static void dwc3_instance_init(Object *obj)
{
    MC892DWC3Device *d = MC892_DWC3(obj);

    memory_region_init_io(&d->mmio, obj, &dwc3_ops, d,
                          TYPE_MC892_DWC3, MC892_DWC3_SIZE);
    sysbus_init_irq(SYS_BUS_DEVICE(obj), &d->irq);
}

static void dwc3_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    (void)data;
    dc->user_creatable = false;
    dc->realize = dwc3_realize;
    dc->unrealize = dwc3_unrealize;
    dc->reset = dwc3_reset;
    object_class_property_add(klass, "state", "any", dwc3_state_get, NULL, NULL, NULL);
    object_class_property_add_str(klass, "host-link", NULL, dwc3_host_link_set);
    for (unsigned i = 0; i < MC892_DWC3_ENDPOINTS; i++) {
        g_autofree char *name = g_strdup_printf("host-ep%u", i);

        object_class_property_add(klass, name, "any", dwc3_host_ep_get,
                                  dwc3_host_ep_set, NULL, GUINT_TO_POINTER(i));
    }
}

static const TypeInfo dwc3_type = {
    .name = TYPE_MC892_DWC3,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(MC892DWC3Device),
    .instance_init = dwc3_instance_init,
    .class_init = dwc3_class_init,
};

static void dwc3_register_types(void)
{
    type_register_static(&dwc3_type);
}
type_init(dwc3_register_types)

MC892DWC3Device *mc892_dwc3_init(Object *parent, MemoryRegion *sysmem,
                                DeviceState *gic, bool host_at_power_on)
{
    DeviceState *dev = qdev_new(TYPE_MC892_DWC3);
    MC892DWC3Device *d = MC892_DWC3(dev);
    SysBusDevice *bus = SYS_BUS_DEVICE(dev);

    d->sysmem = sysmem;
    d->host_at_power_on = host_at_power_on;
    d->gicd = sysbus_mmio_get_region(SYS_BUS_DEVICE(gic), 0);
    object_property_add_child(parent, TYPE_MC892_DWC3, OBJECT(dev));
    sysbus_realize_and_unref(bus, &error_fatal);
    sysbus_connect_irq(bus, 0, qdev_get_gpio_in(gic, MC892_DWC3_INTID - 32));
    return d;
}

MC892DWC3 *mc892_dwc3_get_core(MC892DWC3Device *d)
{
    return d->core;
}
#endif
