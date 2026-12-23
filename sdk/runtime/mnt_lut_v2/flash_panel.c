/* One burst per session. The review is calculated only after all writers
 * drain. Never interpret JPEG callbacks as exposures or flash pulses. */
#include "flash_panel.h"

#define PANEL_MIN_AREA 4000000u

static struct {
    uint32_t next, reviewed, armed, first, gap1, gap2, count;
    const char *status;
} panel;

void ft_panel_init(void)
{
    panel.next = 2;
    panel.reviewed = panel.armed = panel.count = 0;
    panel.status = "START";
}

static const char *review(const struct ft_buffer *t)
{
    uint32_t span = t->stop_tick - t->start_tick;
    uint32_t dims = 0, area = 0, presses = 0, releases = 0, key = 0;
    uint32_t order[3], n = 0;
    int raw = 0, small = 0;
    uint32_t mode_drive = 0;
    int saw_key = 0, saw_mode = 0;
    panel.count = 0;
    if (t->overflow || t->count > FT_CAPACITY) return "OVERFLOW";
    if (t->dropped_stop || t->dropped_capacity) return "DROPPED";
    if (!span || span >= 0x80000000u) return "CLOCK";
    for (uint32_t i = 0; i < t->count; ++i) {
        const struct ft_record *r = &t->events[i];
        uint32_t elapsed = r->tick - t->start_tick;
        if (r->seq != i + 1 || elapsed > span) return "INVALID";
        if (r->kind == 3) {
            if ((saw_mode || saw_key) && mode_drive != r->c) return "MODE CHANGE";
            mode_drive = r->c;
            saw_mode = 1;
            continue;
        }
        if (r->kind == 1) {
            if ((saw_key || saw_mode) && mode_drive != r->c) return "MODE CHANGE";
            mode_drive = r->c;
            saw_key = 1;
            if (r->a & 0x800u) { presses++; key = elapsed; }
            if (r->a & 0x08000000u) {
                if (!presses || elapsed < key) return "KEY ORDER";
                releases++;
            }
            continue;
        }
        uint32_t status = r->a >> 16;
        uint32_t w = r->b & 65535, h = r->b >> 16;
        if (r->kind != 2 || (status > 1 && status != 5) ||
            w < 160 || h < 120 || w > 8192 || h > 6144) continue;
        if (w * h < PANEL_MIN_AREA) { small = 1; continue; }
        if (w * h > area) { area = w * h; dims = r->b; }
    }
    if (presses != 1 || releases != 1) return "CHECK KEY";
    if (!area) return small ? "SMALL JPG" : "NO JPG";
    uint32_t flags = 0;
    for (uint32_t i = 0; i < t->count; ++i) {
        const struct ft_record *r = &t->events[i];
        if (r->kind != 2 || r->b != dims) continue;
        uint32_t status = r->a >> 16;
        if (status == 5) return "RETRY";
        if (status > 1) continue;
        if (n && flags != (r->a & 0x300u)) return "LUT CHANGE";
        flags = r->a & 0x300u;
        if (status == 1) raw = 1;
        if (n == 3) return "EXTRA JPG";
        /* Ticket order may differ from tick order on different cores. */
        uint32_t when = r->tick - t->start_tick, j = n++;
        while (j && order[j - 1] > when) {
            order[j] = order[j - 1];
            --j;
        }
        order[j] = when;
    }
    if (!n || order[0] < key) return "CHECK JPG";
    if (n != 1 && n != 3) return "CHECK N";
    if (n == 3) {
        panel.gap1 = order[1] - order[0];
        panel.gap2 = order[2] - order[1];
        if (!panel.gap1 || !panel.gap2) return "TIED JPG";
    }
    panel.first = order[0] - key;
    panel.count = n;
    return raw ? "RAW JPG" : "JPG";
}

void ft_panel_press(unsigned row, uint32_t sources)
{
    struct ft_buffer *t = &g_flash_trace;
    if (!ft_try_lock()) return;
    if (row == FT_RECORD) {
        if (ft_enabled()) ft_shutdown();
        if (__atomic_load_n(&t->writers, __ATOMIC_SEQ_CST)) {
            panel.status = "DRAIN";
        } else if (t->session && panel.armed != t->session) {
            panel.status = review(t);
            panel.reviewed = t->session;
            panel.next = t->profile <= 4 ? t->profile : 2;
        } else {
            int rc = ft_start_locked(panel.next, sources);
            panel.status = !rc ? "STOP" : rc == -2 ? "NO HOOK" : "BUSY";
            if (!rc) panel.armed = panel.reviewed = panel.count = 0;
        }
    } else if (row == FT_PROFILE && !ft_enabled()) {
        /* A second STOP must never discard the burst. Change NEXT MODE
         * explicitly to arm replacement, cycle back for the same profile. */
        if (!t->session || panel.reviewed == t->session) {
            panel.next = panel.next % 4 + 1;
            panel.armed = t->session;
            panel.status = t->session ? "REPLACE?" : "START";
        }
    }
    ft_unlock();
}

static char *digits(char *p, uint32_t v)
{
    char buf[10];
    unsigned n = 0;
    do { buf[n++] = '0' + v % 10; v /= 10; } while (v);
    while (n) *p++ = buf[--n];
    return p;
}

char *ft_panel_text(unsigned row, char *out)
{
    static const char *const profiles[] = {
        "-", "A NONE", "B SINGLE M", "C MULTI M", "D ALL M", "TTL", "HSS"
    };
    struct ft_buffer *t = &g_flash_trace;
    const char *s = "-";
    if (ft_try_lock()) {
        int live = ft_enabled();
        int pending = __atomic_load_n(&t->writers, __ATOMIC_SEQ_CST) != 0;
        int saved = !live && t->session && panel.reviewed == t->session;
        if (row == FT_PROFILE) {
            uint32_t p = live || (t->session && !saved) ? t->profile : panel.next;
            s = profiles[p <= 6 ? p : 0];
        } else if (row == FT_RECORD) {
            s = live ? "STOP" : pending ? "DRAIN" : t->session && !saved ? "REVIEW" : panel.status;
        } else if (saved && !panel.armed && panel.count) {
            if (row == FT_FIRST) {
                out = digits(out, panel.first);
                s = "";
            } else if (row == FT_GAPS && panel.count == 3) {
                out = digits(out, panel.gap1);
                *out++ = '/';
                out = digits(out, panel.gap2);
                s = "";
            }
        }
        ft_unlock();
    }
    while (*s) *out++ = *s++;
    *out = 0;
    return out;
}
