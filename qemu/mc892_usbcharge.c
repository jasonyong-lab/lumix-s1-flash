/* MC892 board-local USBCHARGE runtime peer for PL011 channel 2. */
#include "qemu/osdep.h"
#include "chardev/char.h"
#include "qapi/error.h"
#include "qemu/fifo8.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "mc892_usbcharge.h"

#define TYPE_MC892_USBCHARGE "chardev-mc892-usbcharge"
#define USBCHARGE_CHAR_US 100

typedef struct {
    Chardev parent;
    MC892DWC3 *usb;
    QEMUTimer *rx_timer;
    Fifo8 replies;
    uint8_t request[8];
    unsigned request_used;
} MC892USBCharge;

DECLARE_INSTANCE_CHECKER(MC892USBCharge, MC892_USBCHARGE, TYPE_MC892_USBCHARGE)

/* V2.40 program +0xCAEFF8 and USBCHARGE application +0x103F4. */
static const uint8_t reply_length[] = {
    /* 00–07 */ 10, 3, 3, 5, 1, 1, 0, 1,
    /* 08–0f */  5, 1, 1, 1, 7, 1, 1, 1,
    /* 10–17 */  1, 1, 1, 1, 5, 3, 1, 2,
    /* 18–1f */  1, 1, 1, 1, 1, 1, 1, 17,
    /* 20–23 */  1, 1, 1, 1,
};

static uint8_t usbcharge_port_status(MC892USBCharge *s)
{
    /* Synthetic electrical inputs to the MCU, sampled on each 01 request.
     * GPIOC IDR at 0x50000C10 and charger I2C 0x09 register 0x31 are
     * in the MCU domain. The cable model drives both pins and makes the
     * charger enter state 2 through the predicate at STM32 0x08002E98. */
    bool attached = mc892_dwc3_host_attached(s->usb);
    uint16_t gpioc_idr = attached ? (1u << 13) | (1u << 14) : 0;
    uint16_t charger_reg31 = attached ? 0x2040 : 0;
    unsigned charger_state = (charger_reg31 & 0xb840) == 0x2040 ? 2 : 0;

    return ((gpioc_idr >> 13) & 3) | ((charger_state == 2) << 2);
}

static void usbcharge_reply(MC892USBCharge *s)
{
    uint8_t op = s->request[0];
    uint8_t selector = s->request[1];
    unsigned len = op < ARRAY_SIZE(reply_length) ? reply_length[op] : 0;
    uint8_t reply[17] = { op };

    if (op == 0x41 && !memcmp(s->request + 1, (uint8_t[7]) { 0 }, 7)) {
        return; /* Upgrade request observed. Bootloader is outside the model. */
    }
    if (!len || (op == 0x1f && selector != 1 && selector != 2) ||
        ((op == 0x19 || op == 0x1e) && selector > 1)) {
        reply[0] = 0xfe;
        len = 4;
    } else if (op == 0x01) {
        reply[2] = usbcharge_port_status(s);
    } else if (op == 0x03) {
        reply[2] = 2;
    } else if (op == 0x1f) {
        reply[1] = 0xff; /* No battery record, as in the serial peer. */
    }
    if (fifo8_num_free(&s->replies) < len) {
        qemu_log_mask(LOG_GUEST_ERROR, "mc892-usbcharge: RX queue full\n");
        return;
    }
    fifo8_push_all(&s->replies, reply, len);
    if (!timer_pending(s->rx_timer)) {
        timer_mod(s->rx_timer, qemu_clock_get_us(QEMU_CLOCK_VIRTUAL) + USBCHARGE_CHAR_US);
    }
}

static int usbcharge_write(Chardev *chr, const uint8_t *buf, int len)
{
    MC892USBCharge *s = MC892_USBCHARGE(chr);

    for (int i = 0; i < len; i++) {
        s->request[s->request_used++] = buf[i];
        uint8_t op = s->request[0];
        unsigned frame_size = op == 0x07 || op == 0x18 ||
                              (op >= 0x20 && op <= 0x23) || op == 0x41 ? 8 : 4;

        if (s->request_used == frame_size) {
            usbcharge_reply(s);
            s->request_used = 0;
        }
    }
    return len;
}

static void usbcharge_rx(void *opaque)
{
    Chardev *chr = CHARDEV(opaque);
    MC892USBCharge *s = MC892_USBCHARGE(chr);

    /* Deliver outside UARTDR writes, one byte at a time as PL011 allows. */
    if (qemu_chr_be_can_write(chr)) {
        uint8_t byte = fifo8_pop(&s->replies);

        qemu_chr_be_write(chr, &byte, 1);
    }
    if (!fifo8_is_empty(&s->replies)) {
        timer_mod(s->rx_timer, qemu_clock_get_us(QEMU_CLOCK_VIRTUAL) + USBCHARGE_CHAR_US);
    }
}

void mc892_usbcharge_reset(Chardev *chr)
{
    MC892USBCharge *s = MC892_USBCHARGE(chr);

    timer_del(s->rx_timer);
    fifo8_reset(&s->replies);
    s->request_used = 0;
}

static void usbcharge_finalize(Object *obj)
{
    MC892USBCharge *s = MC892_USBCHARGE(obj);

    timer_free(s->rx_timer);
    fifo8_destroy(&s->replies);
}

static void usbcharge_class_init(ObjectClass *oc, void *data)
{
    ChardevClass *cc = CHARDEV_CLASS(oc);

    cc->internal = true;
    cc->chr_write = usbcharge_write;
}

static const TypeInfo usbcharge_type = {
    .name = TYPE_MC892_USBCHARGE,
    .parent = TYPE_CHARDEV,
    .instance_size = sizeof(MC892USBCharge),
    .instance_finalize = usbcharge_finalize,
    .class_init = usbcharge_class_init,
};

static void usbcharge_register_types(void)
{
    type_register_static(&usbcharge_type);
}
type_init(usbcharge_register_types)

Chardev *mc892_usbcharge_create(MC892DWC3 *usb)
{
    Chardev *chr = qemu_chardev_new("mc892-usbcharge", TYPE_MC892_USBCHARGE,
                                   NULL, NULL, &error_fatal);
    MC892USBCharge *s = MC892_USBCHARGE(chr);

    s->usb = usb;
    fifo8_create(&s->replies, 256);
    s->rx_timer = timer_new_us(QEMU_CLOCK_VIRTUAL, usbcharge_rx, chr);
    return chr;
}
