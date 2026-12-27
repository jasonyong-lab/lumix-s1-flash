/* SPDX-License-Identifier: GPL-2.0-only */
#include <stddef.h>
#include "plugin.h"

FlApp fl;

#ifdef S1_HOST_TEST
extern uint32_t test_rt, test_ui;
uint32_t fl_rt(void) { return test_rt; }
uint32_t fl_ui(void) { return test_ui; }
#else
uint32_t fl_rt(void) { return *(const volatile uint32_t *)(uintptr_t)S1_VA_RTOS_TICK_MS; }
uint32_t fl_ui(void) { return *(const volatile uint32_t *)(uintptr_t)S1_RAM_UI_TICK_VA; }
#endif

void fl_toast(const char *msg, uint8_t style)
{
    if (FL_LOAD(&fl.alive)) {
        fl.api->ui_show_toast(msg, style);
    }
}

static int photo_mode(uint32_t on)
{
    if (fl.photo_on == on) return 1;
    if (fl.photo < 0 || fl.api->photo_set_active(fl.photo, (int)on) != 0) {
        fl.fault = 1;
        return 0;
    }
    fl.photo_on = on;
    fl.fault = 0;
    return 1;
}

static uint32_t held_bits(void)
{
    if (!fl.physical) return 0;
    return (fl.api->key_is_phys_held(S1_KEY_ID_SHUTTER_HALF) > 0 ? 0x100u : 0u) |
           (fl.api->key_is_phys_held(S1_KEY_ID_SHUTTER_FULL) > 0 ? 0x200u : 0u) |
           (fl.api->key_is_phys_held(S1_KEY_ID_MOVIE) > 0 ? 0x800u : 0u);
}

static void signal_event(FlSignal *s, uint32_t rt, uint32_t ui)
{
    FL_ADD(&s->seq, 1);
    FL_STORE(&s->rt, rt);
    FL_STORE(&s->ui, ui);
    FL_ADD(&s->seq, 1);
}

static int key_event(const S1KeyEventInfo *ev, void *arg)
{
    (void)arg;
    if (!ev || !FL_LOAD(&fl.alive)) return S1_KEY_PASS;
    if (ev->key_id == S1_KEY_ID_CENTER || ev->key_id == S1_KEY_ID_JOY_CENTER) {
        fl.repeat = ev->ev_type == S1_KEY_EV_REPEAT;
        return S1_KEY_PASS;
    }
    if (fl_trial()->active && ev->ev_type == S1_KEY_EV_PRESS &&
        ev->key_id != S1_KEY_ID_CENTER && ev->key_id != S1_KEY_ID_JOY_CENTER)
        fl_trial()->active = 0;
    /* v2.3 has no physical-key accessor. Never turn mixed software/hardware
     * packets into shutter measurements on that Core. */
    if (!fl.physical) return S1_KEY_PASS;
    uint32_t ticket = FL_LOAD(&fl.recorder.active);
    uint32_t pace_keys = FL_LOAD(&fl.target) && fl.source;
    if (!ticket && !fl.learn.active && !pace_keys) return S1_KEY_PASS;
    uint32_t bit = ev->key_id == S1_KEY_ID_SHUTTER_HALF ? 0x100u :
                   ev->key_id == S1_KEY_ID_SHUTTER_FULL ? 0x200u :
                   ev->key_id == S1_KEY_ID_MOVIE ? 0x800u : 0u;
    if (!bit || (ev->ev_type != S1_KEY_EV_PRESS && ev->ev_type != S1_KEY_EV_RELEASE))
        return S1_KEY_PASS;
    uint32_t now = fl_rt();
    uint32_t held = held_bits();
    uint32_t down = ev->ev_type == S1_KEY_EV_PRESS;
    /* Ignore uncorroborated software edges. PASS is unconditional. */
    uint32_t repeated = fl.phys_seen & bit;
    if (down) {
        if (!(held & bit) || !(ev->raw_b0_trig & bit)) return S1_KEY_PASS;
        fl.phys_seen |= bit;
    } else {
        if ((held & bit) || !(fl.phys_seen & bit)) return S1_KEY_PASS;
        fl.phys_seen &= ~bit;
    }
    if (fl.learn.active) {
        uint32_t previous = fl.learn.cycles;
        int ret = fl_learn_event(&fl.learn, held, ev->tick);
        if (ret > 0) {
            /* On simultaneous release Core dispatches one event per bit.
             * The rest of this packet may arrive after learning stopped. */
            fl.phys_seen = 0;
            fl.mapping = (uint32_t)ret;
            fl_toast("快门校准完成|Shutter learned", S1_UI_TOAST_OK);
        } else if (ret < 0) {
            fl_toast("两次不一致，请重试|Key mismatch. Retry", S1_UI_TOAST_WARN);
        } else if (!previous && fl.learn.cycles == 1) {
            fl_toast("已识别一次，再做一次|1 of 2. Repeat", S1_UI_TOAST_INFO);
        }
    } else {
        uint32_t full = fl.mapping == FL_MAP_100_200 ? 0x200u : 0x800u;
        uint32_t half = fl.mapping == FL_MAP_100_200 ? 0x100u : 0x200u;
        if (pace_keys && fl.mapping && down && !repeated && bit == full && (held & half) &&
            ev->screen == S1_KEY_SCOPE_LIVEVIEW)
            signal_event(&fl.signal[1], now, ev->tick);
        const FlEvent row = {now, ev->tick, down ? FL_DOWN : FL_UP, bit, held,
                             ev->raw_b0_trig & FL_MASK, 0, 0};
        fl_put(&fl.recorder, ticket, &row);
        if (ticket && bit == full && fl.mapping) {
            if (down && !repeated && (held & half)) {
                fl_probe_start(ticket);
                if (fl.tail) fl.tail_state = 1;
            } else if (!down && fl.tail_state == 1) {
                fl.tail_state = 2;
                fl.tail_rt = now;
                fl.tail_ui = ev->tick;
                fl.tail_count = FL_LOAD(&fl.recorder.reserved);
            }
        }
    }
    return S1_KEY_PASS;
}

/* Under Core's photo lock. Optional 64 reads, no mutation, UI or file I/O. */
static void photo_event(void *arg, S1PhotoPass *p)
{
    (void)arg;
    if (!p || !FL_LOAD(&fl.alive)) return;
    /* Continue tracking activity even after the 512-row recorder fills. */
    FL_ADD(&fl.photo_seq, 1);
    uint32_t ticket = FL_LOAD(&fl.recorder.active);
    uint32_t target = FL_LOAD(&fl.target);
    if (!ticket && (!target || FL_LOAD(&fl.source))) return;
    FlEvent *slot = fl_claim(&fl.recorder,ticket);
    uint32_t rt = fl_rt(), ui = fl_ui();
    uint32_t flags = (p->is_nv16 ? FL_NV16 : 0u) | (p->is_est ? FL_IS_EST : 0u) |
        (p->decimated ? FL_DECIMATED : 0u) | (p->ch ? FL_CH1 : 0u);
    uint32_t valid = p->slice_count > 0 && p->slice_count <= S1_PHOTO_MAX_SLICES &&
                     p->bake_h && p->bake_h <= p->h && p->ch <= 1;
    uint32_t kind = fl_kind(p->w, p->h, flags, valid);
    uint32_t step = valid ? p->slices[0].phys_step : 0u;
    uint32_t extra = flags | ((step & 255u) << 8) |
                     ((p->skip_step & 255u) << 16) | ((p->slice_count & 255u) << 24);
    uint32_t y = (slot && kind == FL_MAIN && FL_LOAD(&fl.sample_on)) ? fl_luma(p) : 0;
    const FlEvent row = {rt, ui, kind, p->w, p->h, extra, y, p->photo_style_raw};
    if (slot) fl_commit(&fl.recorder,slot,&row);
    if (target && kind == FL_MAIN && !FL_LOAD(&fl.source))
        signal_event(&fl.signal[0], rt, ui);
}

static void pace_tick(void)
{
    uint32_t target = FL_LOAD(&fl.target);
    const FlSignal *s = &fl.signal[FL_LOAD(&fl.source)];
    uint32_t seq = FL_LOAD(&s->seq);
    if (!target || (seq & 1u) || seq == fl.notified) return;
    uint32_t rt = FL_LOAD(&s->rt), ui = FL_LOAD(&s->ui);
    uint32_t age = fl_rt() - rt, ui_age = fl_ui() - ui;
    if (seq != FL_LOAD(&s->seq)) return;
    /* Both counters must advance. Do not replay an overdue prompt after sleep. */
    if (age >= 0x80000000u || ui_age >= 0x80000000u ||
        age > target + 1500u || ui_age > (target + 1500u) / 8u) {
        fl.notified = seq;
        fl.pace_status = 3;
        return;
    }
    if (fl.previous != seq) {
        fl.previous = seq;
        fl.pace_status = 1;
    }
    if (age < target || !ui_age) return;
    fl.notified = seq;
    if (age > ui_age * 24u + 50u || age + 50u < ui_age * 6u) {
        fl.pace_status = 3;
        return;
    }
    if (seq != FL_LOAD(&s->seq) || !FL_LOAD(&fl.target)) return;
    fl.pace_status = 2;
    if (fl.api->key_get_screen_state() == S1_KEY_SCOPE_LIVEVIEW)
        fl_toast("自定间隔已到|Interval elapsed", S1_UI_TOAST_INFO);
}

static void finish_record(void)
{
    if (!fl_finish(&fl.recorder, fl_rt(), fl_ui(), &fl.review)) return;
    fl.has_data = fl.recorder.log.h.count != 0u;
    fl.phase = REVIEW;
    if (fl.auto_session && !fl.review.frames) {
        /* Half presses, estimates and thumbnails alone are not photos. */
        fl.has_data = 0;
        fl.phase = IDLE;
        return;
    }
    if (fl.has_data && (fl.review.tag == 1 || fl.review.tag == 2))
        fl.pair[fl.review.tag - 1] = fl.review;
    if (fl.auto_session) {
        fl.phase = SAVING;
        return;
    }
    if (!fl.has_data) fl_toast("没有事件|No events", S1_UI_TOAST_WARN);
    else if (fl.review.flags) fl_toast("已停止，请检查记录|Stopped. Check log", S1_UI_TOAST_WARN);
    else fl_toast("已停止，可回看或导出|Review or export", S1_UI_TOAST_OK);
}

static void close_record(void)
{
    fl_probe_stop(FL_LOAD(&fl.recorder.active));
    fl_close(&fl.recorder);
    fl.phase = DRAINING;
    (void)photo_mode(fl.pace && !fl.source);
    finish_record();
}

/* Optional quiet tail. A new row (including a late JPEG) restarts the wait.
 * Neither a timer nor a release ever writes to storage. */
static int tail_done(void)
{
    if (fl.tail_state != 2 || !fl.tail) return 0;
    uint32_t count = FL_LOAD(&fl.recorder.reserved);
    uint32_t rt = fl_rt(), ui = fl_ui();
    if (count != fl.tail_count || FL_LOAD(&fl.recorder.writers) || held_bits()) {
        fl.tail_rt = rt;
        fl.tail_ui = ui;
        fl.tail_count = count;
        return 0;
    }
    uint32_t age = rt - fl.tail_rt, ticks = ui - fl.tail_ui;
    return age >= 2000u && ticks >= 154u && age < 30000u &&
           ticks < 4000u && age < ticks*24u && age > ticks*6u;
}

static int start_session(void);

/* Stay off the shutter and JPEG paths. Count quiet time only while both
 * clocks advance normally, with no keys held or outstanding producers. */
static int auto_quiet(void)
{
    uint32_t count = FL_LOAD(&fl.recorder.reserved);
    if (!count) return 0;
    uint32_t now = fl_rt(), ui = fl_ui();
    uint32_t photos = FL_LOAD(&fl.photo_seq);
    uint32_t elapsed = now - fl.quiet_rt, ticks = ui - fl.quiet_ui;
    if (count != fl.quiet_count || photos != fl.quiet_photo ||
        held_bits() || FL_LOAD(&fl.recorder.writers) ||
        elapsed >= 30000u || ticks >= 4000u ||
        elapsed > ticks*24u+100u || ticks*6u > elapsed+100u) {
        fl.quiet_count = count;
        fl.quiet_photo = photos;
        fl.quiet_rt = now;
        fl.quiet_ui = ui;
        return 0;
    }
    return elapsed >= 5000u && ticks >= 385u;
}

static void auto_tick(void)
{
    if (fl.phase == RECORDING) {
        if (!auto_quiet()) return;
        close_record();
    } else if (fl.phase == DRAINING) finish_record();
    if (fl.phase == DRAINING || held_bits()) return;
    if (fl.phase == SAVING) {
        fl_export_pending();
        if (!fl.saved) {
            fl.auto_session = 0; /* paused, keep REVIEW for manual export */
            fl.api->ui_invalidate();
            return;
        }
    }
    fl.auto_session = 0;
    if (fl.automatic && start_session() == 0) return;
    fl.api->ui_invalidate();
}

#define AUTO_KEY "flash.auto.v1"
#define AUTO_ON 0x464C4101u

/* One user decision per card. Keep all VFS operations out of key and
 * photo callbacks. Supersede both alternating KV slots on opt-out. */
static void save_preference(void)
{
    fl.auto_dirty = 0;
    uint32_t v = fl.auto_armed ? AUTO_ON : 0u;
    int rc = fl.api->kv_set_u32(fl.auto_kv,AUTO_KEY,v);
    if (!rc) rc = fl.api->kv_flush();
    if (!rc && !v) {
        rc = fl.api->kv_set_u32(fl.auto_kv,AUTO_KEY,2u);
        if (!rc) rc = fl.api->kv_flush();
    }
    fl.auto_error = rc != 0;
    if (rc) {
        /* Never leave an unconfirmed ON pending for a later Core flush. */
        (void)fl.api->kv_set_u32(fl.auto_kv,AUTO_KEY,0u);
        fl.automatic = fl.auto_armed = 0;
        if (fl.auto_session && fl.phase == RECORDING) close_record();
        fl_toast(v ? "设置写入失败，已停用|Not saved. Disabled" :
                 "关闭未保存，重启请检查|Check switch on restart", S1_UI_TOAST_WARN);
    }
    fl.api->ui_invalidate();
}

static void timer_event(void *ctx)
{
    (void)ctx;
    if (!FL_LOAD(&fl.alive)) return;
    if (fl.auto_dirty && !held_bits()) save_preference();
    if (fl.auto_resume && !held_bits()) {
        fl.auto_resume = 0;
        if (fl.automatic && fl.phase == IDLE) (void)start_session();
    }
    if (fl.auto_session) {
        auto_tick();
        pace_tick();
        return;
    }
    if (fl.phase == SAVING) {
        fl_export_pending();
        return;
    }
    if (fl.phase == RECORDING && fl.probe.state == 1)
        fl_probe_poll(FL_LOAD(&fl.recorder.active));
    if (fl.phase == RECORDING && (!FL_LOAD(&fl.recorder.active) || tail_done())) {
        close_record();
        return;
    }
    else if (fl.phase == DRAINING) finish_record();
    if (fl_trial()->active && (fl_rt() - fl_trial()->rt > 10000u || fl_ui() - fl_trial()->ui > 800u)) {
        fl_trial()->active = 0;
        fl_toast("手动测时超时|Tap timer expired", S1_UI_TOAST_WARN);
    }
    if (fl_learn_timeout(&fl.learn, fl_rt()))
        fl_toast("校准超时|Learning timed out", S1_UI_TOAST_WARN);
    pace_tick();
}

int fl_action_record(void *ctx)
{
    (void)ctx;
    if (!FL_LOAD(&fl.alive) || fl.repeat) return -1;
    if (fl.automatic || fl.auto_session) {
        fl_toast("请先关闭自动采集|Turn off auto capture", S1_UI_TOAST_WARN);
        return -1;
    }
    if (fl.phase == RECORDING) {
        close_record();
        return 0;
    }
    return start_session();
}

static int start_session(void)
{
    if (fl.phase == DRAINING || fl.phase == SAVING || fl.learn.active) {
        fl_toast("请先结束当前任务|Finish current task", S1_UI_TOAST_WARN);
        return -1;
    }
    if (fl.has_data && !fl.saved) {
        fl_toast("请先导出或清除记录|Save or discard first", S1_UI_TOAST_WARN);
        return -1;
    }
    if (held_bits()) {
        fl_toast("请先松开快门|Release shutter", S1_UI_TOAST_WARN);
        return -1;
    }
    if ((fl.observe || fl.tail) && !fl.mapping) {
        fl_toast("请先校准快门|Learn shutter first", S1_UI_TOAST_WARN);
        return -1;
    }
    fl_trial()->active = 0;
    fl_clear(&fl.probe,sizeof(fl.probe));
    fl.tail_state = 0;
    if (!photo_mode(1)) {
        fl_toast("照片接口不可用|Photo service unavailable", S1_UI_TOAST_WARN);
        return -1;
    }
    uint32_t abi = ((uint32_t)fl.api->abi_major << 16) | fl.api->abi_minor;
    uint32_t options = (fl.sample ? FL_SAMPLE : 0u) |
                       (fl.observe ? FL_OBSERVE : 0u) |
                       (fl.tail ? FL_TAIL : 0u) |
                       (fl.source && fl.pace ? FL_FROM_KEY : 0u);
    FL_STORE(&fl.sample_on, fl.sample != 0);
    if (!fl_begin(&fl.recorder, (uint32_t)fl.tag, fl.mapping, FL_LOAD(&fl.target),
                  fl_rt(), fl_ui(), abi, options)) {
        (void)photo_mode(fl.pace && !fl.source);
        fl_toast("记录器忙|Recorder busy", S1_UI_TOAST_WARN);
        return -1;
    }
    fl.saved = fl.has_data = fl.phys_seen = 0;
    fl.file[0] = 0;
    fl.phase = RECORDING;
    fl_clear(&fl.review, sizeof(fl.review));
    if (fl.automatic) {
        fl.auto_session = 1;
        fl.quiet_count = 0;
        return 0;
    }
    fl_toast(!fl.physical ? "记录中，仅 JPEG|Recording JPEG only" :
             fl.mapping ? "记录中|Recording" : "记录中，快门未校准|REC. Keys not set",
             S1_UI_TOAST_INFO);
    return 0;
}

void fl_auto_change(int32_t value)
{
    if (!FL_LOAD(&fl.alive)) return;
    /* The stock REMOTE UI can invoke toggles without a camera key. */
    if (!fl.physical || fl.api->key_is_phys_held(S1_KEY_ID_CENTER) <= 0 || fl.repeat) {
        fl.automatic = fl.auto_armed;
        fl_toast("请在机身按 SET|Use camera SET", S1_UI_TOAST_WARN);
        return;
    }
    if (!!value == !!fl.auto_armed) return;
    if (value) {
        if (fl.auto_session || fl.phase == RECORDING || fl.auto_kv < 0 ||
            fl.observe || fl.tail || fl.repeat) {
            fl.automatic = 0;
            fl_toast("需 2.5，先停录并关闭观察和两秒停录|Check Core and modes", S1_UI_TOAST_WARN);
            return;
        }
        if (start_session() != 0) { fl.automatic = 0; return; }
        fl.auto_armed = fl.auto_dirty = 1;
        fl_toast("自动采集已开，静默五秒存卡|Auto capture on", S1_UI_TOAST_INFO);
    } else {
        fl.auto_resume = fl.auto_armed = 0;
        fl.auto_dirty = 1;
        if (fl.auto_session && fl.phase == RECORDING) close_record();
        fl_toast(fl.phase == IDLE || fl.phase == REVIEW ? "自动采集已关|Auto capture off" :
                 "已关，等待存卡，请勿关机|Finishing save", S1_UI_TOAST_INFO);
    }
}

/* A separate, explicit shortcut. Never schedule a write from shutter events,
 * quiet-tail auto-stop, an outstanding producer, or a failed stop. */
int fl_action_stop_save(void *ctx)
{
    (void)ctx;
    if (!FL_LOAD(&fl.alive) || fl.repeat || fl.learn.active || fl.auto_session ||
        (fl.phase != RECORDING && fl.phase != REVIEW)) return -1;
    if (held_bits()) {
        fl_toast("请先松开快门|Release shutter", S1_UI_TOAST_WARN);
        return -1;
    }
    if (fl.phase == RECORDING) close_record();
    if (fl.phase != REVIEW || !fl.has_data) return -1;
    return fl_action_save(0);
}

int fl_action_clear(void *ctx)
{
    (void)ctx;
    if (fl.repeat) return -1;
    if (fl.phase != REVIEW || !FL_LOAD(&fl.alive)) {
        fl_toast("请先停止记录|Stop first", S1_UI_TOAST_WARN);
        return -1;
    }
    if ((fl.review.tag == 1 || fl.review.tag == 2) &&
        fl.pair[fl.review.tag - 1].session == fl.review.session)
        fl_clear(&fl.pair[fl.review.tag - 1], sizeof(FlReview));
    fl.phase = IDLE;
    fl.saved = fl.has_data = 0;
    fl.file[0] = 0;
    fl_clear(&fl.review, sizeof(fl.review));
    fl_toast("已清除本次内存记录|Session discarded", S1_UI_TOAST_INFO);
    return 0;
}

int fl_action_calibrate(void *ctx)
{
    (void)ctx;
    if (!FL_LOAD(&fl.alive) || fl.repeat) return -1;
    if (!fl.physical) {
        fl_toast("快门校准需 Core 2.4|Core 2.4 required", S1_UI_TOAST_WARN);
        return -1;
    }
    if (fl.learn.active) {
        fl.learn.active = 0;
        fl_toast("校准已取消|Learning cancelled", S1_UI_TOAST_INFO);
        return 0;
    }
    if (fl.phase == RECORDING || fl.phase == DRAINING || fl.phase == SAVING ||
        held_bits()) {
        fl_toast("先停止记录并松开快门|Stop and release", S1_UI_TOAST_WARN);
        return -1;
    }
    if (fl.pace && fl.source) fl_pace_change(0);
    fl.mapping = fl.phys_seen = 0;
    fl_trial()->active = 0;
    fl_learn_start(&fl.learn, fl_rt());
    fl_toast("半按停顿再全按，松开，重复两次|Half, hold, full, release twice",
             S1_UI_TOAST_INFO);
    return 0;
}

void fl_pace_change(int32_t value)
{
    if (!FL_LOAD(&fl.alive)) return;
    if (fl.phase == RECORDING || fl.phase == DRAINING) {
        fl.pace = FL_LOAD(&fl.target) != 0;
        fl_toast("记录中设置已锁定|Settings locked", S1_UI_TOAST_WARN);
        return;
    }
    FL_STORE(&fl.target, 0);
    fl.pace_status = 0;
    if (!fl.physical && fl.origin) {
        fl_toast("Core 2.3 仅支持 JPEG 起算|2.3 uses JPEG timer", S1_UI_TOAST_WARN);
        fl.origin = 0;
    }
    fl.pace = value != 0;
    FL_STORE(&fl.source, fl.origin != 0);
    if (!photo_mode(fl.pace && !fl.source)) {
        fl.pace = 0;
        fl_toast("照片接口异常|Check photo service", S1_UI_TOAST_WARN);
        return;
    }
    if (fl.pace && fl.source && (!fl.mapping || fl.learn.active || held_bits())) {
        fl.pace = 0;
        fl_toast("请先校准并松开快门|Learn keys and release", S1_UI_TOAST_WARN);
        return;
    }
    if (fl.pace) {
        if (fl.source) fl.phys_seen = 0;
        fl.notified = FL_LOAD(&fl.signal[fl.source].seq);
        fl.previous = fl.notified;
        FL_STORE(&fl.target, (uint32_t)fl.interval);
        fl_toast("仅计时，请确认灯已回电|Timer only. Check light", S1_UI_TOAST_INFO);
    }
}

void fl_settings_change(int32_t value)
{
    (void)value;
    if (fl.phase == RECORDING || fl.phase == DRAINING) {
        fl.tag = (int32_t)fl.recorder.log.h.tag;
        fl.interval = (int32_t)fl.period;
        fl.origin = (int32_t)fl.source;
        fl.sample = (int32_t)fl.sample_on;
        fl.observe = (fl.recorder.log.h.options & FL_OBSERVE) != 0;
        fl.tail = (fl.recorder.log.h.options & FL_TAIL) != 0;
        fl_toast("记录中设置已锁定|Settings locked", S1_UI_TOAST_WARN);
    } else {
        if (!fl.physical && (fl.observe || fl.tail || fl.origin)) {
            fl.observe = fl.tail = fl.origin = 0;
            fl_toast("按键功能需 Core 2.4|Key features need 2.4", S1_UI_TOAST_WARN);
            return;
        }
        int changed = (uint32_t)fl.interval != fl.period || (uint32_t)fl.origin != fl.source;
        fl.period = (uint32_t)fl.interval;
        if (changed) fl_pace_change(fl.pace);
    }
}

static void shutdown(void *ctx, uint32_t reason)
{
    (void)ctx;
    (void)reason;
    if (!__atomic_exchange_n(&fl.alive, 0, __ATOMIC_SEQ_CST)) return;
    fl_close(&fl.recorder);
    FL_STORE(&fl.target, 0);
    if (fl.timer >= 0) (void)fl.api->sched_del_timer(fl.timer);
    if (fl.key >= 0) (void)fl.api->key_unregister(fl.key);
    if (fl.photo >= 0) {
        if (fl.photo_on) (void)fl.api->photo_set_active(fl.photo, 0);
        (void)fl.api->photo_unregister(fl.photo);
    }
}

__attribute__((section(".text.plugin_init")))
int plugin_init(const S1SdkApi *api)
{
    /* Check the v2.3 prefix before touching any function pointer. The old
     * table ends at sched_post_deferred. Never dereference its missing tail. */
    if (!api || api->abi_major != 2 || api->abi_minor < 3 ||
        api->struct_size < offsetof(S1SdkApi, sched_post_deferred) + sizeof(api->sched_post_deferred))
        return -1;
    if (api->abi_minor >= 4 &&
        api->struct_size < offsetof(S1SdkApi, ui_register_lv_hud) + sizeof(api->ui_register_lv_hud))
        return -1;
    if (!api->ui_register_plugin || !api->ui_show_toast || !api->ui_invalidate ||
        !api->key_register || !api->key_unregister || (api->abi_minor >= 4 && !api->key_is_phys_held) ||
        !api->key_get_screen_state || !api->photo_register || !api->photo_unregister ||
        !api->photo_set_active || !api->sched_add_timer || !api->sched_del_timer ||
        !api->deinit_register) return -2;
    if (FL_LOAD(&fl.alive)) return -3;
    fl_clear(&fl, sizeof(fl));
    fl.api = api;
    fl.physical = api->abi_minor >= 4;
    fl.timer = fl.key = fl.photo = -1;
    fl.interval = 800;
    fl.power = 4;
    fl.iso = 1;
    fl.steps = 1;
    fl.goal10 = 50;
    FL_STORE(&fl.alive, 1);

    const S1KeyHookSpec keys = {
        .key_id=S1_KEY_ID_ANY, .events=S1_KEY_EV_PRESS | S1_KEY_EV_RELEASE | S1_KEY_EV_REPEAT,
        .scope=S1_KEY_SCOPE_ALL, .priority=251, .cb=key_event
    };
    const S1PhotoEffectSpec photos = {
        .plugin_fourcc=0x48534C46u,
        .flags=S1_PHOTO_FLAG_NO_DAG_SERIAL | S1_PHOTO_FLAG_DECIMATED_NV16 | S1_PHOTO_FLAG_NV12,
        .min_w=1600, .min_h=512, .process=photo_event
    };
    int rc = -4;
    if (api->deinit_register(shutdown, 0) < 0) goto fail;
    rc = -5;
    fl.key = api->key_register(&keys);
    if (fl.key < 0) goto fail;
    rc = -6;
    fl.timer = api->sched_add_timer(0, timer_event, 0);
    if (fl.timer < 0) goto fail;
    rc = -7;
    fl.photo = api->photo_register(&photos);
    if (fl.photo < 0) goto fail;
    /* UI has no unregister API. It must be the last fallible step. */
    rc = -8;
    if (api->ui_register_plugin(&fl_menu) < 0) goto fail;
    fl.period = (uint32_t)fl.interval;
    fl.test_power = fl.power;
    fl.auto_kv = -1;
    if (api->abi_minor >= 5u && api->kv_open_self && api->kv_get_u32 &&
        api->kv_set_u32 && api->kv_flush) {
        fl.auto_kv = api->kv_open_self();
        uint32_t v = 0;
        if (fl.auto_kv >= 0 && !api->kv_get_u32(fl.auto_kv,AUTO_KEY,&v) && v == AUTO_ON)
            fl.automatic = fl.auto_armed = fl.auto_resume = 1;
    }
    return 0;
fail:
    shutdown(0, S1_DEINIT_ROLLBACK);
    return rc;
}
