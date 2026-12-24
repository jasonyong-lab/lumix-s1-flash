/* SPDX-License-Identifier: GPL-2.0-only
 * Optional read-only MC892 V2.40 observation, explicitly armed per boot.
 * The OEM event word is a mailbox, not a monotonic counter. A->B->A can
 * disappear entirely between polls. No worker calls or sentinel writes.
 */
#include "plugin.h"

static uint32_t mailbox(void)
{
    return *(const volatile uint32_t *)(uintptr_t)S1_VA_MSHUT_EV_TYPE_U32;
}

static uint32_t mode_bytes(void)
{
    const volatile uint8_t *p = (const volatile uint8_t *)(uintptr_t)S1_VA_AF_STATUS_BASE;
    uint32_t focus = p[S1_AF_OFF_FOCUS_MODE_U8];
    uint32_t drive = p[S1_AF_OFF_LOG_DRIVE_U8];
    return focus | (drive << 8);
}

void fl_probe_start(uint32_t ticket)
{
    FlProbe *p = &fl.probe;
    if (!ticket || p->state || !(fl.recorder.log.h.options & FL_OBSERVE)) return;
    p->start = p->last = fl_rt();
    p->last_ui = fl_ui();
    p->raw = mailbox();
    p->upper = fl_rt();
    p->upper_ui = fl_ui();
    p->mode = mode_bytes();
    p->reads = p->state = 1;
    const FlEvent e = {p->upper, p->upper_ui, FL_STATE, p->raw, 0,
                       p->last, p->last_ui, p->mode};
    fl_put(&fl.recorder,ticket,&e);
}

void fl_probe_stop(uint32_t ticket)
{
    FlProbe *p = &fl.probe;
    if (!ticket || p->state != 1) return;
    p->state = 2;
    const FlEvent e = {p->upper,p->upper_ui,FL_PROBE_END,p->raw,p->reads,
                       p->max_gap,p->max_ui_gap,p->mode};
    fl_put(&fl.recorder,ticket,&e);
}

/* uiTSK only. Capture the *previous read's lower bound* and the current
 * read's upper bound. Only changes consume entries, plus begin and end. */
void fl_probe_poll(uint32_t ticket)
{
    FlProbe *p = &fl.probe;
    if (!ticket || p->state != 1) return;
    uint32_t low = fl_rt(), low_ui = fl_ui();
    if (low - p->start > 5000u || low_ui - p->last_ui >= 0x80000000u || p->reads >= 1024u) {
        fl_probe_stop(ticket);
        return;
    }
    uint32_t raw = mailbox();
    uint32_t upper = fl_rt(), upper_ui = fl_ui();
    uint32_t mode = mode_bytes();
    uint32_t gap = upper - p->last, ui_gap = upper_ui - p->last_ui;
    if (p->max_gap < gap) p->max_gap = gap;
    if (p->max_ui_gap < ui_gap) p->max_ui_gap = ui_gap;
    if (mode != p->mode) p->max_ui_gap = FL_UNKNOWN;
    if (raw != p->raw) {
        const FlEvent e = {upper,upper_ui,FL_CHANGE,p->raw,raw,p->last,p->last_ui,mode};
        fl_put(&fl.recorder,ticket,&e);
    }
    p->last = low;
    p->last_ui = low_ui;
    p->upper = upper;
    p->upper_ui = upper_ui;
    p->raw = raw;
    ++p->reads;
}
