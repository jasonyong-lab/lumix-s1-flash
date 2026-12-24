/* SPDX-License-Identifier: GPL-2.0-only */
#include "flash.h"

void fl_clear(void *dst, uint32_t n)
{
    uint8_t *p = dst;
    while (n--) *p++ = 0;
}

int fl_begin(FlRecorder *r, uint32_t tag, uint32_t map, uint32_t pace,
             uint32_t rt, uint32_t ui, uint32_t abi, uint32_t options)
{
    if (FL_LOAD(&r->active) || FL_LOAD(&r->writers) || tag > 4 || map > 2 ||
        (options & ~(FL_FROM_KEY | FL_SAMPLE | FL_OBSERVE | FL_TAIL)) ||
        ((options & (FL_OBSERVE | FL_TAIL)) && !map) || ((options & FL_FROM_KEY) && (!map || !pace)) ||
        (pace && (pace < 100 || pace > 10000))) return 0;
    if (++r->serial == 0) ++r->serial;
    FlHeader *h = &r->log.h;
    fl_clear(h, sizeof(*h));
    h->magic = FL_MAGIC;
    h->version = FL_VERSION;
    h->header_size = sizeof(*h);
    h->row_size = sizeof(FlEvent);
    h->session = r->serial;
    h->tag = tag;
    h->mapping = map;
    h->pace_ms = pace;
    h->begin = rt;
    h->begin_ui = ui;
    h->hz_hint = FL_TICK_HINT;
    h->build = FL_BUILD;
    h->abi = abi;
    h->options = options;
    FL_STORE(&r->reserved, 0);
    FL_STORE(&r->active, r->serial);
    return 1;
}

/* Admission precedes sampling. A successful claim pins the session through
 * commit even if STOP arrives during the optional luma reads. No producer
 * waits for another. Closed-generation tickets cannot write into a new log. */
FlEvent *fl_claim(FlRecorder *r, uint32_t ticket)
{
    if (!ticket) return 0;
    FL_ADD(&r->writers, 1);
    if (FL_LOAD(&r->active) == ticket) {
        uint32_t n = FL_ADD(&r->reserved, 1);
        if (n < FL_CAP) return &r->log.events[n];
        uint32_t expected = ticket;
        (void)__atomic_compare_exchange_n(&r->active, &expected, 0, 0,
                                          __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
    }
    FL_ADD(&r->writers, (uint32_t)-1);
    return 0;
}

void fl_commit(FlRecorder *r, FlEvent *slot, const FlEvent *e)
{
    *slot = *e;
    FL_ADD(&r->writers, (uint32_t)-1);
}

void fl_put(FlRecorder *r, uint32_t ticket, const FlEvent *e)
{
    FlEvent *slot = fl_claim(r,ticket);
    if (slot) fl_commit(r,slot,e);
}

void fl_close(FlRecorder *r)
{
    FL_STORE(&r->active, 0);
}

uint32_t fl_kind(uint32_t w, uint32_t h, uint32_t flags, uint32_t valid)
{
    if (!valid || !w || !h || w > 8192 || h > 6144 || (w & 1u))
        return FL_INVALID;
    if (flags & (FL_IS_EST | FL_DECIMATED)) return FL_ESTIMATE;
    if (w * h < FL_MEGAPIXELS_MIN) return FL_SMALL;
    return FL_MAIN;
}

static uint32_t span(uint32_t later, uint32_t earlier)
{
    uint32_t d = later - earlier;
    return d && d < 0x80000000u ? d : FL_UNKNOWN;
}

/* Two callback contexts may commit in reverse order. Stable ordering on
 * elapsed ticks only after stop preserves ties without manufacturing gaps. */
static void order(FlLog *log)
{
    uint32_t t0 = log->h.begin;
    for (uint32_t i = 1; i < log->h.count; ++i) {
        FlEvent e = log->events[i];
        uint32_t j = i;
        while (j && log->events[j-1].tick - t0 > e.tick - t0) {
            log->events[j] = log->events[j-1];
            --j;
        }
        if (j != i) log->events[j] = e;
    }
}

int fl_finish(FlRecorder *r, uint32_t rt, uint32_t ui, FlReview *v)
{
    if (FL_LOAD(&r->active) || FL_LOAD(&r->writers) || !r->log.h.session) return 0;
    FlHeader *h = &r->log.h;
    uint32_t count = FL_LOAD(&r->reserved);
    h->end = rt;
    h->end_ui = ui;
    h->count = count > FL_CAP ? FL_CAP : count;
    h->dropped = count - h->count;
    h->flags = h->dropped ? FL_OVERFLOW : 0u;
    uint32_t elapsed = rt - h->begin;
    uint32_t elapsed_ui = ui - h->begin_ui;
    if (!elapsed || !elapsed_ui || elapsed >= 0x80000000u || elapsed_ui >= 0x80000000u)
        h->flags |= FL_CLOCK;
    fl_clear(v, sizeof(*v));
    v->mapping = h->mapping;
    v->tag = h->tag;
    v->session = h->session;
    v->options = h->options;
    v->pace_ms = h->pace_ms;
    uint32_t full = h->mapping == FL_MAP_100_200 ? 0x200u :
                    h->mapping == FL_MAP_200_800 ? 0x800u : 0u;
    uint32_t half = h->mapping == FL_MAP_100_200 ? 0x100u : 0x200u;
    uint32_t down = 0, half_down = 0, half_rt = 0;
    v->half_gap = v->hold = FL_UNKNOWN;
    order(&r->log);
    for (uint32_t i = 0; i < h->count; ++i) {
        const FlEvent *e = &r->log.events[i];
        if (e->tick - h->begin > elapsed || e->ui - h->begin_ui > elapsed_ui)
            h->flags |= FL_CLOCK;
        if (e->kind == FL_DOWN && e->a == half) {
            if (!half_down) half_rt = e->tick;
            half_down = 1;
        } else if (e->kind == FL_UP && e->a == half) {
            half_down = 0;
        } else if (e->kind == FL_DOWN && e->a == full) {
            if (down || !(e->b & half)) h->flags |= FL_KEY_SEQUENCE;
            down = 1;
            if (!v->downs++) {
                v->press = e->tick;
                if (half_down) v->half_gap = span(e->tick,half_rt);
            }
        } else if (e->kind == FL_UP && e->a == full) {
            if (!down) h->flags |= FL_KEY_SEQUENCE;
            else if (v->downs == 1) v->hold = span(e->tick,v->press);
            down = 0;
        } else if (e->kind == FL_MAIN) {
            if (!v->frames) {
                v->width = e->a;
                v->height = e->b;
                v->profile = e->profile;
            } else if (e->a != v->width || e->b != v->height) {
                h->flags |= FL_MIXED;
            }
            if (e->profile != v->profile) h->flags |= FL_STYLE;
            if (v->frames < 3) {
                v->ts[v->frames] = e->tick;
                v->y[v->frames] = e->y;
            }
            ++v->frames;
        } else if (e->kind == FL_ESTIMATE) ++v->estimates;
        else if (e->kind == FL_SMALL) ++v->small;
        else if (e->kind == FL_INVALID) h->flags |= FL_BAD_PHOTO;
        else if (e->kind == FL_STATE) {
            v->observed = 1;
            v->mode = e->profile;
        } else if (e->kind == FL_CHANGE || e->kind == FL_PROBE_END) {
            if (v->mode != e->profile) h->flags |= FL_MODE;
            if (e->kind == FL_CHANGE) {
                if (e->c - h->begin > e->tick - h->begin ||
                    e->y - h->begin_ui > e->ui - h->begin_ui) h->flags |= FL_CLOCK;
                if (!v->changes++) {
                    v->lower = e->c - v->press;
                    v->upper = e->tick - v->press;
                }
            } else {
                v->reads = e->b;
                v->max_gap = e->c;
                if (e->y == FL_UNKNOWN) h->flags |= FL_MODE;
            }
        }
    }
    if (down) h->flags |= FL_OPEN_KEY;
    v->flags = h->flags;
    if (v->downs != 1 || h->flags) v->hold = v->half_gap = FL_UNKNOWN;
    for (uint32_t i = 0; i < 3; ++i) v->delta[i] = FL_UNKNOWN;
    if (!(h->flags & (FL_OVERFLOW | FL_CLOCK | FL_MIXED | FL_BAD_PHOTO | FL_STYLE | FL_MODE))) {
        if (!h->flags && v->downs == 1 && v->frames)
            v->delta[0] = span(v->ts[0], v->press);
        if (v->frames >= 2) v->delta[1] = span(v->ts[1], v->ts[0]);
        if (v->frames >= 3) v->delta[2] = span(v->ts[2], v->ts[1]);
    }
    return 1;
}

int fl_comparable(const FlReview *a, const FlReview *b)
{
    if (a->tag != 1 || b->tag != 2 || a->flags || b->flags ||
        a->mapping != b->mapping || !a->mapping || a->downs != 1 || b->downs != 1 ||
        a->frames != 3 || b->frames != 3 || a->width != b->width ||
        a->height != b->height || a->profile != b->profile ||
        a->options != b->options || a->pace_ms != b->pace_ms ||
        a->observed != b->observed || a->mode != b->mode ||
        ((a->options & FL_OBSERVE) && (!a->observed || !a->reads || !b->reads))) return 0;
    for (uint32_t i = 0; i < 3; ++i)
        if (a->delta[i] == FL_UNKNOWN || b->delta[i] == FL_UNKNOWN) return 0;
    return 1;
}

/* A physical two-stage shutter produces a stable half, a second edge, and
 * full release. Learn twice. Never infer a mapping from just one key press. */
void fl_learn_start(FlLearn *l, uint32_t now)
{
    fl_clear(l, sizeof(*l));
    l->started = now;
    l->active = 1;
}

int fl_learn_timeout(FlLearn *l, uint32_t now)
{
    if (!l->active || now - l->started < 30000u) return 0;
    l->active = 0;
    return 1;
}

int fl_learn_event(FlLearn *l, uint32_t held, uint32_t tick)
{
    if (!l->active) return 0;
    held &= FL_MASK;
    if (!held) {
        if (l->wait_release == 1) ++l->cycles;
        l->first = l->wait_release = 0;
        if (l->cycles >= 2) {
            l->active = 0;
            return (int)l->proposed;
        }
        return 0;
    }
    if (l->wait_release) {
        /* Do not learn 100/200 if a third stage then appeared. */
        if (l->wait_release == 1 && l->proposed == FL_MAP_100_200 && (held & 0x800u))
            l->wait_release = 2;
        return 0;
    }
    if (!l->first) {
        if (held & 0x800u) {
            l->wait_release = 2;
            return 0;
        }
        l->since = tick;
        l->first = held;
        return 0;
    }
    if (held == l->first) return 0;
    uint32_t candidate = FL_NO_MAP;
    if (tick - l->since >= 10u && tick - l->since < 0x80000000u) {
        if (l->first == 0x100u && held == 0x300u) candidate = FL_MAP_100_200;
        if ((l->first & 0x200u) && (held & 0xA00u) == 0xA00u) candidate = FL_MAP_200_800;
    }
    if (!candidate) {
        l->wait_release = 2;
        return 0;
    }
    if (l->cycles && candidate != l->proposed) {
        l->active = 0;
        return -1;
    }
    l->proposed = candidate;
    l->wait_release = 1;
    return 0;
}

/* Manual stopwatch: a pair of user taps brackets each observed ready light.
 * Reject stale or stalled clocks. No action changes any camera setting. */
int fl_watch_press(FlWatch *w, uint32_t rt, uint32_t ui)
{
    if (!w->active) {
        if (w->count >= 3) return -2;
        w->rt = rt;
        w->ui = ui;
        w->active = 1;
        return 0;
    }
    w->active = 0;
    uint32_t d = rt - w->rt, u = ui - w->ui;
    if (d < 150 || d > 10000 || !u || u > 1000) return -1;
    uint32_t expected = 13u * u;
    uint32_t tolerance = 32u + d / 10u;
    if (d > expected + tolerance || expected > d + tolerance) return -1;
    w->samples[w->count++] = d;
    return 1;
}

uint32_t fl_watch_suggestion(const FlWatch *w)
{
    if (w->active || w->count != 3) return 0;
    uint32_t maximum = w->samples[0];
    for (unsigned i = 1; i < 3; ++i)
        if (w->samples[i] > maximum) maximum = w->samples[i];
    /* +10%, round up to the next 50 ms interval. Never clamp downward. */
    return ((maximum * 11u + 499u) / 500u) * 50u;
}

/* Choose the smallest change from the current manual-power/ISO pair.
 * A level is eligible only with its own fresh three-trial timing record.
 * goal10 is a requested frequency in tenths per second, not measured fps. */
int fl_fit_power(const FlWatch *trials, uint32_t power, uint32_t iso, uint32_t goal10)
{
    int tested = 0, fast = 0;
    if (power > 7 || iso > 7 || goal10 < 5 || goal10 > 100) return -1;
    for (uint32_t i=power; i<8; ++i) {
        uint32_t period = fl_watch_suggestion(&trials[i]);
        if (!period) continue;
        tested = 1;
        if (period > 10000u/goal10) continue;
        fast = 1;
        if (iso + i - power <= 10) return (int)i;
    }
    return fast ? -3 : tested ? -2 : -1;
}
