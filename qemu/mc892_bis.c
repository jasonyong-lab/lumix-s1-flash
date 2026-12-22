/* SPDX-License-Identifier: GPL-2.0-or-later */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "qemu/log.h"
#include "qemu/timer.h"
#include "hw/irq.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qapi/qmp/qdict.h"
#include "qapi/qmp/qlist.h"
#include "mc892_bis.h"

#define TYPE_MC892_BIS "mc892-bis"
OBJECT_DECLARE_SIMPLE_TYPE(MC892BIS, MC892_BIS)

typedef enum {
    BIS_SETUP, BIS_ADDRESS, BIS_LENGTH, BIS_UPLOAD, BIS_PAYLOAD,
    BIS_FINISH, BIS_CONFIRM, BIS_ENTRY, BIS_START, BIS_STARTED, BIS_REJECTED,
} BISPhase;

typedef enum {
    H8_OFF, H8_TIMER0_START, H8_TIMER0_RELOAD, H8_TIMER2, H8_WAIT_LOW,
    H8_WAIT_HIGH, H8_SHIFT, H8_WAIT_MIDPOINT, H8_COMPLETE, H8_TIMEOUT,
} H8Phase;

/* Effective clocks for this behavioral model. Board oscillator, prescalers,
 * and the FF40D01C divider encoding have not been measured on hardware. */
#define H8_TIMER_HZ 4500000
#define H8_SSP2_HZ 9000000
#define H8_WORD_NS DIV_ROUND_UP(16 * NANOSECONDS_PER_SECOND, H8_SSP2_HZ)
#define H8_HANDSHAKE_NS (20 * SCALE_MS)

/* Original 0x26f80a loads these three windows. Keep payload validation
 * at the wire level. Hashes of particular firmware variants are audit data. */
static const struct {
    uint32_t address;
    unsigned offset, capacity;
    uint8_t mode;
} bis_windows[] = {
    { 0x000200, 0x00200, 0xfe00, 0x21 },
    { 0xffd000, 0x10000, 0x1000, 0x23 },
    { 0xffe000, 0x11000, 0x1000, 0x22 },
};

/* 0x26f62e visits the prefix of the original table at 0x00cdca34
 * in this order. Commands have a trailing 0xa0 and each byte has its own CS. */
static const uint8_t bis_setup[][4] = {
    { 0xf5, 2, 0, 0 }, { 0xf4, 1, 0, 0 }, { 0xf0, 0, 0, 3 },
    { 0xf2, 0x77, 0x90, 0 }, { 0xf3, 1, 0, 0 }, { 0xf0, 1, 0, 3 },
    { 0xf1, 1, 0, 0 }, { 0xf2, 0x33, 0x90, 0 }, { 0xf2, 0x11, 0x90, 0 },
};

struct MC892BIS {
    SSIPeripheral parent;
    BISPhase phase;
    unsigned setup, window;
    unsigned packet_size, burst_size;
    unsigned declared[ARRAY_SIZE(bis_windows)], received[ARRAY_SIZE(bis_windows)];
    bool enable[2];
    uint8_t packet[5], burst[4], memory[0x12000];
    QEMUTimer *runtime_timer;
    MC892BISShift shift;
    void *shift_opaque;
    qemu_irq request, strobe;
    H8Phase runtime_phase;
    bool feedback, select_high;
    int64_t next_word;
    unsigned words, timer0_callbacks, timer2_callbacks;
    uint16_t tx[16], rx[16];
};

static void bis_runtime_reset(MC892BIS *s)
{
    if (s->runtime_timer) {
        timer_del(s->runtime_timer);
    }
    s->runtime_phase = H8_OFF;
    s->select_high = true;
    s->words = s->timer0_callbacks = s->timer2_callbacks = 0;
    qemu_set_irq(s->request, 0);
    qemu_set_irq(s->strobe, 1);
}

static void bis_clear(MC892BIS *s)
{
    bis_runtime_reset(s);
    s->phase = BIS_SETUP;
    s->setup = s->window = s->packet_size = s->burst_size = 0;
    memset(s->declared, 0, sizeof(s->declared));
    memset(s->received, 0, sizeof(s->received));
}

bool mc892_bis_ready(const MC892BIS *s)
{
    return s->enable[0] && s->enable[1];
}

void mc892_bis_boot_control(MC892BIS *s, unsigned pin, bool level)
{
    bool was_ready = mc892_bis_ready(s);

    s->enable[pin] = level;
    if (was_ready && !mc892_bis_ready(s)) {
        bis_clear(s);
    }
}

static void bis_schedule_counter(MC892BIS *s, unsigned reload)
{
    timer_mod(s->runtime_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
              (reload + 1) * NANOSECONDS_PER_SECOND / H8_TIMER_HZ);
}

static void bis_prepare_exchange(MC892BIS *s)
{
    const uint8_t *data = s->memory + bis_windows[1].offset;
    static const int gain[] = { -1, 1, 1 }; /* 031C..0330 */

    /* Cold-path subset of 290C. 1490 clears the buffer; 2942 skips 2102
     * on the first callback. 5C06/5C1A/5C2E and 29CE..29EC use the
     * unmodified FFDxxx boot data before there are sensor updates. */
    memset(s->tx, 0, sizeof(s->tx));
    memset(s->rx, 0, sizeof(s->rx));
    for (unsigned i = 0; i < 3; i++) {
        int sample = lduw_be_p(data + 0x51a + 8 * i);
        s->tx[3 + i] = (sample - 0x8000) * gain[i];
        s->tx[9 + i] = lduw_be_p(data + 0x55a + 8 * i);
    }
}

static void bis_begin_shift(MC892BIS *s, int64_t now)
{
    s->runtime_phase = H8_SHIFT;
    s->next_word = now + H8_WORD_NS;
    timer_mod(s->runtime_timer, s->next_word);
}

void mc892_bis_runtime_feedback(MC892BIS *s, bool level)
{
    if (s->feedback == level) {
        return;
    }
    s->feedback = level;
    if (!s->runtime_timer) {
        return;
    }
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    qemu_log_mask(CPU_LOG_EXEC, "BIS H8 FEEDBACK ns=%" PRId64
                  " level=%d phase=%u\n", now, level, s->runtime_phase);
    if (!level && s->runtime_phase == H8_WAIT_LOW) {
        s->runtime_phase = H8_WAIT_HIGH;
        timer_mod(s->runtime_timer, now + H8_HANDSHAKE_NS);
        qemu_set_irq(s->strobe, 0);
    } else if (level && s->runtime_phase == H8_WAIT_HIGH) {
        qemu_set_irq(s->strobe, 1);
        s->select_high = false;
        qemu_log_mask(CPU_LOG_EXEC, "BIS H8 SELECT ns=%" PRId64
                      " cs=0 mode=2 spi_hz=%d\n", now, H8_SSP2_HZ);
        bis_begin_shift(s, now);
    } else if (!level && s->runtime_phase == H8_WAIT_MIDPOINT) {
        bis_begin_shift(s, now);
    }
}

static void bis_shift_words(MC892BIS *s, int64_t now)
{
    unsigned end = s->words < 8 ? 8 : ARRAY_SIZE(s->tx);

    /* A late virtual-clock dispatch may cover more than one wire word.
     * Stop at the firmware's midpoint GPIO check even if more are due. */
    while (s->words < end && s->next_word <= now) {
        unsigned i = s->words;
        if (i == ARRAY_SIZE(s->tx) - 1) {
            uint16_t checksum = 0;
            for (unsigned k = 0; k < i; k++) {
                checksum += s->tx[k];
            }
            /* 1690..16D8: echo received control byte, set bit 7 in checksum. */
            s->tx[i] = ((s->rx[3] & 0xff) << 8) |
                       ((checksum + (checksum >> 8)) & 0xff) | 0x80;
        }
        if (!s->shift(s->shift_opaque, s->tx[i], &s->rx[i])) {
            s->select_high = true;
            s->runtime_phase = H8_TIMEOUT;
            qemu_log_mask(CPU_LOG_EXEC, "BIS H8 CLOCK_REJECTED ns=%" PRId64
                          " index=%u\n", now, i + 1);
            return;
        }
        s->words++;
        qemu_log_mask(CPU_LOG_EXEC, "BIS H8 WORD ns=%" PRId64
                      " due=%" PRId64 " index=%u mosi=%04x miso=%04x\n",
                      now, s->next_word, s->words, s->tx[i], s->rx[i]);
        s->next_word += H8_WORD_NS;
    }
    if (s->words < end) {
        timer_mod(s->runtime_timer, s->next_word);
    } else if (s->words == ARRAY_SIZE(s->tx)) {
        s->select_high = true;
        s->runtime_phase = H8_COMPLETE;
        qemu_log_mask(CPU_LOG_EXEC, "BIS H8 SELECT ns=%" PRId64 " cs=1\n", now);
    } else if (s->feedback) {
        s->runtime_phase = H8_WAIT_MIDPOINT;
        timer_mod(s->runtime_timer, now + H8_HANDSHAKE_NS);
    } else {
        timer_mod(s->runtime_timer, s->next_word);
    }
}

static void bis_runtime_tick(void *opaque)
{
    MC892BIS *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    switch (s->runtime_phase) {
    case H8_TIMER0_START:
        s->timer0_callbacks++;
        s->runtime_phase = H8_TIMER0_RELOAD;
        qemu_log_mask(CPU_LOG_EXEC, "BIS H8 TIMER ns=%" PRId64 " vector=00b0 pc=4e04\n", now);
        bis_schedule_counter(s, 0x2327);
        break;
    case H8_TIMER0_RELOAD:
        s->timer0_callbacks++;
        s->runtime_phase = H8_TIMER2;
        qemu_log_mask(CPU_LOG_EXEC, "BIS H8 TIMER ns=%" PRId64 " vector=00b0 pc=4f5e\n", now);
        bis_schedule_counter(s, 0x2327);
        break;
    case H8_TIMER2:
        s->timer2_callbacks++;
        qemu_log_mask(CPU_LOG_EXEC, "BIS H8 TIMER ns=%" PRId64
                      " vector=00b8 pc=290c feedback=%d\n", now, s->feedback);
        if (!s->feedback) {
            bis_schedule_counter(s, 0x2327);
            break;
        }
        bis_prepare_exchange(s);
        s->runtime_phase = H8_WAIT_LOW;
        timer_mod(s->runtime_timer, now + H8_HANDSHAKE_NS);
        qemu_set_irq(s->request, 1);
        break;
    case H8_SHIFT:
        bis_shift_words(s, now);
        break;
    case H8_WAIT_LOW:
    case H8_WAIT_HIGH:
    case H8_WAIT_MIDPOINT:
        qemu_log_mask(CPU_LOG_EXEC, "BIS H8 TIMEOUT ns=%" PRId64 " phase=%u words=%u\n",
                      now, s->runtime_phase, s->words);
        s->runtime_phase = H8_TIMEOUT;
        s->select_high = true;
        qemu_set_irq(s->request, 0);
        qemu_set_irq(s->strobe, 1);
        break;
    default:
        break;
    }
}

void mc892_bis_connect_runtime(MC892BIS *s, MC892BISShift shift, void *opaque)
{
    s->shift = shift;
    s->shift_opaque = opaque;
    s->runtime_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, bis_runtime_tick, s);
}

static bool bis_packet(MC892BIS *s)
{
    const uint8_t *p = s->packet;
    uint32_t param = p[1] | (p[2] << 8) | (p[3] << 16);
    unsigned i = s->window;

    if (p[4] != 0xa0) {
        return false;
    }
    switch (s->phase) {
    case BIS_SETUP:
        if (memcmp(p, bis_setup[s->setup], sizeof(bis_setup[0]))) {
            return false;
        }
        if (++s->setup == ARRAY_SIZE(bis_setup)) {
            s->phase = BIS_ADDRESS;
        }
        return true;
    case BIS_ADDRESS:
        if (p[0] != 0xe3 || param != bis_windows[i].address) {
            return false;
        }
        s->phase = BIS_LENGTH;
        return true;
    case BIS_LENGTH:
        if (p[0] != 0xe4 || !param || param % 4 ||
            param > bis_windows[i].capacity) {
            return false;
        }
        s->declared[i] = param;
        s->phase = BIS_UPLOAD;
        return true;
    case BIS_UPLOAD:
        if (p[0] != 0xe1 || param != (0x11 | (bis_windows[i].mode << 8))) {
            return false;
        }
        s->phase = BIS_PAYLOAD;
        return true;
    case BIS_FINISH:
        if (p[0] != 0x66 || param) {
            return false;
        }
        s->phase = BIS_CONFIRM;
        return true;
    case BIS_CONFIRM:
        if (p[0] != 0x67 || param) {
            return false;
        }
        s->phase = ++s->window == ARRAY_SIZE(bis_windows) ? BIS_ENTRY : BIS_ADDRESS;
        return true;
    case BIS_ENTRY:
        if (p[0] != 0xe5 || param != bis_windows[0].address) {
            return false;
        }
        s->phase = BIS_START;
        return true;
    case BIS_START:
        if (p[0] != 0xe2 || param) {
            return false;
        }
        s->phase = BIS_STARTED;
        qemu_log_mask(CPU_LOG_EXEC, "MC892 BIS bootstrap launch accepted ns=%" PRId64 "\n",
                      qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL));
        /* E2 completes on the SSP0 CS rising edge. Model the first H8
         * exchange only when the uploaded data covers its inputs. */
        if (s->runtime_timer && s->received[1] >= 0x56c) {
            s->runtime_phase = H8_TIMER0_START;
            bis_schedule_counter(s, 0x1193);
        }
        return true;
    default:
        return false;
    }
}

static bool bis_burst(MC892BIS *s)
{
    if (s->phase == BIS_PAYLOAD) {
        unsigned i = s->window;

        if (s->burst_size != 4 || s->declared[i] - s->received[i] < 4) {
            return false;
        }
        memcpy(s->memory + bis_windows[i].offset + s->received[i], s->burst, 4);
        s->received[i] += 4;
        if (s->received[i] == s->declared[i]) {
            s->phase = BIS_FINISH;
        }
        return true;
    }
    if (s->burst_size != 1) {
        return false;
    }
    s->packet[s->packet_size++] = s->burst[0];
    if (s->packet_size < sizeof(s->packet)) {
        return true;
    }
    s->packet_size = 0;
    return bis_packet(s);
}

static int bis_select(SSIPeripheral *dev, bool high)
{
    MC892BIS *s = MC892_BIS(dev);

    if (high && mc892_bis_ready(s) && s->burst_size &&
        s->phase != BIS_STARTED && s->phase != BIS_REJECTED && !bis_burst(s)) {
        qemu_log_mask(LOG_GUEST_ERROR, "MC892 BIS rejected SSP0 burst in phase %u\n",
                      s->phase);
        s->phase = BIS_REJECTED;
    }
    s->burst_size = 0;
    return 0;
}

static uint32_t bis_transfer(SSIPeripheral *dev, uint32_t value)
{
    MC892BIS *s = MC892_BIS(dev);

    if (mc892_bis_ready(s) && s->burst_size <= sizeof(s->burst)) {
        if (s->burst_size < sizeof(s->burst)) {
            s->burst[s->burst_size] = value;
        }
        s->burst_size++;
    }
    /* The ROM status/timing and the launched MCU's data plane need peer traces. */
    return 0;
}

static void bis_state_get(Object *obj, Visitor *v, const char *name,
                          void *opaque, Error **errp)
{
    MC892BIS *s = MC892_BIS(obj);
    QDict *dict = qdict_new();
    QList *windows = qlist_new();

    qdict_put_bool(dict, "ready", mc892_bis_ready(s));
    qdict_put_bool(dict, "launch-accepted", s->phase == BIS_STARTED);
    qdict_put_bool(dict, "rejected", s->phase == BIS_REJECTED);
    qdict_put_int(dict, "h8-runtime-phase", s->runtime_phase);
    qdict_put_int(dict, "h8-timer0-callbacks", s->timer0_callbacks);
    qdict_put_int(dict, "h8-timer2-callbacks", s->timer2_callbacks);
    qdict_put_int(dict, "h8-spi-words", s->words);
    qdict_put_bool(dict, "h8-spi-select-high", s->select_high);
    qdict_put_bool(dict, "h8-feedback", s->feedback);
    for (unsigned i = 0; i < ARRAY_SIZE(bis_windows); i++) {
        QDict *window = qdict_new();

        qdict_put_int(window, "address", bis_windows[i].address);
        qdict_put_int(window, "declared", s->declared[i]);
        qdict_put_int(window, "received", s->received[i]);
        if (s->received[i]) {
            g_autofree char *hash = g_compute_checksum_for_data(
                G_CHECKSUM_SHA256, s->memory + bis_windows[i].offset, s->received[i]);
            qdict_put_str(window, "sha256", hash);
        }
        qlist_append(windows, window);
    }
    qdict_put(dict, "windows", windows);
    QObject *out = QOBJECT(dict);

    visit_type_any(v, name, &out, errp);
    qobject_unref(out);
}

static void bis_boot_image_get(Object *obj, Visitor *v, const char *name,
                               void *opaque, Error **errp)
{
    MC892BIS *s = MC892_BIS(obj);

    if (s->phase != BIS_STARTED) {
        error_setg(errp, "BIS boot image requires an accepted E2 launch");
        return;
    }

    QDict *image = qdict_new();
    QList *windows = qlist_new();
    qdict_put_int(image, "entry", bis_windows[0].address);
    for (unsigned i = 0; i < ARRAY_SIZE(bis_windows); i++) {
        QDict *window = qdict_new();
        g_autofree char *data = g_base64_encode(s->memory + bis_windows[i].offset,
                                               s->received[i]);

        qdict_put_int(window, "address", bis_windows[i].address);
        qdict_put_str(window, "data", data);
        qlist_append(windows, window);
    }
    qdict_put(image, "windows", windows);
    QObject *out = QOBJECT(image);

    visit_type_any(v, name, &out, errp);
    qobject_unref(out);
}

static void bis_reset(DeviceState *dev)
{
    MC892BIS *s = MC892_BIS(dev);

    s->enable[0] = s->enable[1] = false;
    s->feedback = false;
    bis_clear(s);
}

static void bis_realize(SSIPeripheral *dev, Error **errp)
{
    MC892BIS *s = MC892_BIS(dev);
    qdev_init_gpio_out_named(DEVICE(dev), &s->request, "h8-request", 1);
    qdev_init_gpio_out_named(DEVICE(dev), &s->strobe, "h8-strobe", 1);
}

static void bis_class_init(ObjectClass *klass, void *opaque)
{
    SSIPeripheralClass *ssc = SSI_PERIPHERAL_CLASS(klass);

    ssc->transfer = bis_transfer;
    ssc->set_cs = bis_select;
    ssc->realize = bis_realize;
    ssc->cs_polarity = SSI_CS_LOW;
    DEVICE_CLASS(klass)->reset = bis_reset;
    object_class_property_add(klass, "state", "any", bis_state_get, NULL, NULL, NULL);
    object_class_property_add(klass, "boot-image", "any", bis_boot_image_get,
                              NULL, NULL, NULL);
}

static const TypeInfo bis_type = {
    .name = TYPE_MC892_BIS,
    .parent = TYPE_SSI_PERIPHERAL,
    .instance_size = sizeof(MC892BIS),
    .class_init = bis_class_init,
};

static void bis_register_types(void)
{
    type_register_static(&bis_type);
}
type_init(bis_register_types)

MC892BIS *mc892_bis_create(Object *parent, SSIBus *bus)
{
    DeviceState *dev = qdev_new(TYPE_MC892_BIS);

    object_property_add_child(parent, TYPE_MC892_BIS, OBJECT(dev));
    ssi_realize_and_unref(dev, bus, &error_fatal);
    return MC892_BIS(dev);
}
