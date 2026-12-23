/* S1 timing recorder. Append-only until stopped, never overwrite a live slot.
 * Menu and host commands share a non-blocking lock. Event writers may
 * overlap across cores. Only stopped, drained snapshots are exportable. */
#include "flash_trace.h"
#include "flash_panel.h"

struct ft_buffer g_flash_trace;
typedef char ft_record_size[(sizeof(struct ft_record) == 24) ? 1 : -1];
typedef char ft_buffer_size[(sizeof(struct ft_buffer) == 60 + 24 * FT_CAPACITY) ? 1 : -1];

static uint32_t mode_last;
static uint32_t mode_known;

/* noinline keeps a stable scheduling point for deterministic interleaving tests */
static __attribute__((noinline)) uint32_t tick(void)
{
    return ft_port_tick();
}

static uint32_t busy;
int ft_try_lock(void)
{
    return !__atomic_exchange_n(&busy, 1, __ATOMIC_ACQUIRE);
}

void ft_unlock(void)
{
    __atomic_store_n(&busy, 0, __ATOMIC_RELEASE);
}

void ft_init(void)
{
    busy = 0;
    mode_last = mode_known = 0;
    ft_panel_init();
    /* lut_init has just zeroed .bss, but a direct re-init must not keep stale sessions. */
    g_flash_trace.magic = 0x54463153u; /* S1FT, little endian */
    g_flash_trace.version = 2;
    g_flash_trace.stride = sizeof(struct ft_record);
    g_flash_trace.capacity = FT_CAPACITY;
    g_flash_trace.session = 0;
    g_flash_trace.active = 0;
    g_flash_trace.writers = 0;
    g_flash_trace.count = 0;
    g_flash_trace.overflow = 0;
    g_flash_trace.profile = 0;
    g_flash_trace.sources = 0;
    g_flash_trace.start_tick = 0;
    g_flash_trace.stop_tick = 0;
    g_flash_trace.dropped_capacity = 0;
    g_flash_trace.dropped_stop = 0;
}

void ft_shutdown(void)
{
    if (__atomic_exchange_n(&g_flash_trace.active, 0, __ATOMIC_SEQ_CST))
        g_flash_trace.stop_tick = tick();
}

int ft_control(uint32_t cmd, uint32_t profile, uint32_t sources)
{
    if (cmd == 0) {
#if UINTPTR_MAX > UINT32_MAX
        return -1; /* address queries are only defined on 32-bit targets */
#else
        return (int)(uintptr_t)&g_flash_trace;
#endif
    }
    if (cmd == 3) return (int)tick();
    if (!ft_try_lock()) return -3;
    int rc = -1;
    if (cmd == 1) rc = ft_start_locked(profile, sources);
    if (cmd == 2) {
        ft_shutdown();
        rc = 0;
    }
    ft_unlock();
    return rc;
}

int ft_start_locked(uint32_t profile, uint32_t sources)
{
    struct ft_buffer *t = &g_flash_trace;
    if (profile < 1 || profile > 6) return -1;
    if ((sources & 3u) != 3u) return -2; /* no implicit hook installation */
    if (ft_enabled() || __atomic_load_n(&t->writers, __ATOMIC_SEQ_CST)) return -3;
    t->session++;
    if (!t->session) t->session = 1;
    t->profile = profile;
    t->sources = sources;
    t->count = t->overflow = t->stop_tick = 0;
    t->dropped_capacity = t->dropped_stop = 0;
    mode_last = mode_known = 0;
    t->start_tick = tick();
    __atomic_store_n(&t->active, t->session, __ATOMIC_SEQ_CST);
    return 0;
}

static void finish(struct ft_record *r)
{
    struct ft_buffer *t = &g_flash_trace;
    if (r) r->seq = (uint32_t)(r - t->events) + 1u;
    __atomic_fetch_sub(&t->writers, 1u, __ATOMIC_SEQ_CST);
}

static struct ft_record *reserve(uint32_t kind)
{
    struct ft_buffer *t = &g_flash_trace;
    uint32_t id = __atomic_load_n(&t->active, __ATOMIC_SEQ_CST);
    if (!id) return 0;
    __atomic_fetch_add(&t->writers, 1u, __ATOMIC_SEQ_CST);
    if (__atomic_load_n(&t->active, __ATOMIC_SEQ_CST) != id) {
        /* Not admitted: STOP may already have drained this session and
         * START may have reset the counters. Only undo registration.
         * After this check writers pins the session through finish(). */
        finish(0);
        return 0;
    }
    /* Read time before publishing a slot, then re-check the session. If stop
     * cleared active after this read, abort without consuming a ticket: an
     * accepted event's tick is therefore never later than stop_tick. */
    uint32_t when = tick();
    if (__atomic_load_n(&t->active, __ATOMIC_SEQ_CST) != id) {
        __atomic_fetch_add(&t->dropped_stop, 1u, __ATOMIC_RELAXED);
        finish(0);
        return 0;
    }
    uint32_t i = __atomic_fetch_add(&t->count, 1u, __ATOMIC_RELAXED);
    if (i >= FT_CAPACITY) {
        __atomic_store_n(&t->overflow, 1u, __ATOMIC_RELAXED);
        __atomic_fetch_add(&t->dropped_capacity, 1u, __ATOMIC_RELAXED);
        ft_shutdown();
        finish(0);
        return 0;
    }
    struct ft_record *r = &t->events[i];
    r->tick = when;
    r->kind = kind;
    return r;
}

static void note_mode(uint32_t mode_drive)
{
    if (mode_known && mode_last == mode_drive) return;
    struct ft_record *r = reserve(3);
    if (!r) return;
    r->a = 0;
    r->b = 0;
    r->c = mode_drive;
    mode_last = mode_drive;
    mode_known = 1;
    finish(r);
}

void ft_key_event(uint32_t held, uint32_t down, uint32_t repeat, uint32_t up,
                  uint32_t mode_drive)
{
    note_mode(mode_drive);
    const uint32_t mask = 0xA00u;
    if (!((down | up) & mask)) return;
    struct ft_record *r = reserve(1);
    if (!r) return;
    r->a = (down & mask) | ((up & mask) << 16);
    r->b = (held & mask) | ((repeat & mask) << 16);
    r->c = mode_drive;
    finish(r);
}

struct ft_record *ft_cdu_begin(uint32_t site, uint32_t dims, uint32_t flags)
{
    struct ft_record *r = reserve(2);
    if (r) {
        r->a = site | (flags << 8);
        r->b = dims;
    }
    return r;
}

void ft_cdu_end(struct ft_record *r, uint32_t status)
{
    if (!r) return;
    r->c = tick() - r->tick;
    r->a |= status << 16;
    finish(r);
}
