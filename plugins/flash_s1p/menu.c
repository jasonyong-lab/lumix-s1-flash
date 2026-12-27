/* SPDX-License-Identifier: GPL-2.0-only */
#include "plugin.h"

#define LEN(a) (sizeof(a)/sizeof((a)[0]))
#define INFO(lbl, fn) { .type=S1_UI_INFO, .label=lbl, .u.info={200, fn} }
#define ACT(lbl, txt, fn, opts) { .type=S1_UI_ACTION, .flags=opts, .label=lbl, .u.action={txt,fn,0} }
#define SUB(lbl, pg, fmt) { .type=S1_UI_SUBPAGE, .label=lbl, .u.subpage={&pg,fmt} }
#define PAGE(name, lbl, items) static const S1UiPage name={lbl,items,LEN(items)}
#define TOGGLE(lbl, ptr, fn) { .type=S1_UI_TOGGLE, .label=lbl, .u.toggle={ptr,fn} }
#define ENUM(lbl, ptr, options, id, fn) { .type=S1_UI_ENUM, .label=lbl, \
    .flags=(id) ? S1_UI_FLAG_PERSIST : 0, .persist_id=id, .u.enm={ptr,options,LEN(options),fn} }
#define INTERVAL(id) { .type=S1_UI_INT, .label="自定间隔|Interval", .persist_id=id, \
    .flags=(id) ? S1_UI_FLAG_PERSIST : 0, .u.num={&fl.interval,100,10000,50,10,0,"ms",fl_settings_change} }

typedef struct { char *p; uint32_t n; } Text;
static void add(Text *b, const char *s)
{
    while (*s && b->n > 1) { *b->p++ = *s++; --b->n; }
    if (b->n) *b->p = 0;
}
static void number(Text *b, uint32_t x)
{
    char s[11];
    char *p = &s[10];
    *p = 0;
    do { *--p = (char)('0' + x%10u); x /= 10u; } while (x);
    add(b,p);
}
static void metric(Text *b, uint32_t x)
{
    if (x == FL_UNKNOWN) add(b,"--");
    else number(b,x);
}

#define FMT(name) static void name(char *buf,uint32_t cap) { Text b={buf,cap};
static const char *const tags[] = {
    "未指定|No label","A 无引闪|A No trigger","B 单触点|B Single",
    "C 多触点|C Multi","D 全组|D All"
};
static const char *const origins[] = {"主图回调|JPEG pass", "物理全按|Full press"};
static const char *const powers[] = {"1/1","1/2","1/4","1/8","1/16","1/32","1/64","1/128"};
static const char *const sensitivities[] = {"50","100","200","400","800","1600","3200","6400"};
static const char *const tags_short[] = {"-", "A", "B", "C", "D"};

FMT(status)
    if (fl.learn.active) {
        add(&b,"LEARN "); number(&b,fl.learn.cycles); add(&b,"/2");
    } else if (fl.phase == RECORDING) {
        add(&b,"REC "); add(&b,tags_short[fl.recorder.log.h.tag]);
        add(&b,"  "); number(&b,FL_LOAD(&fl.recorder.reserved)); add(&b,"/512");
    } else if (fl.phase == DRAINING) add(&b,"DRAIN");
    else if (fl.phase == SAVING) add(&b,"SAVE...");
    else if (fl.saved) add(&b,fl.file);
    else if (fl.has_data) {
        add(&b,fl.review.flags ? "CHECK " : "STOP ");
        add(&b,tags_short[fl.review.tag]); add(&b,"  JPEG "); number(&b,fl.review.frames);
    } else if (fl.fault) add(&b,"PHOTO ERR");
    else add(&b,"IDLE");
}
FMT(mapping)
    if (!fl.physical) { add(&b,"CORE 2.4+"); return; }
    if (fl.learn.active) { add(&b,"LEARN "); number(&b,fl.learn.cycles); add(&b,"/2"); }
    else if (fl.mapping == FL_MAP_100_200) add(&b,"100 / 200");
    else if (fl.mapping == FL_MAP_200_800) add(&b,"200 / 800");
    else add(&b,"--");
}
FMT(pace)
    if (!fl.pace) add(&b,"OFF");
    else { add(&b,fl.source ? "KEY " : "JPEG "); number(&b,(uint32_t)fl.interval); add(&b," ms"); }
}
FMT(pace_state)
    const char *s[] = {"IDLE","WAIT","ELAPSED","CLOCK?"};
    add(&b,fl.fault ? "PHOTO ERR" : s[fl.pace_status]);
}
FMT(pace_limit)
    if (fl.interval < 100 || fl.interval > 10000) { add(&b,"--"); return; }
    uint32_t fps100 = 100000u / (uint32_t)fl.interval;
    number(&b,fps100 / 100u); add(&b,".");
    if (fps100 % 100u < 10u) add(&b,"0");
    number(&b,fps100 % 100u); add(&b," /s");
}
static int valid_power(void)
{
    return (uint32_t)fl.power < LEN(powers) && (uint32_t)fl.iso < LEN(sensitivities) &&
        fl.steps >= 1 && fl.steps <= 3;
}
FMT(power_result)
    if (!valid_power()) { add(&b,"--"); return; }
    int32_t i = fl.power + fl.steps;
    if (i >= (int32_t)LEN(powers)) { add(&b,"< 1/128"); return; }
    add(&b,powers[i]); add(&b,"  ISO ");
    number(&b,50u << (uint32_t)(fl.iso + fl.steps));
}
FMT(power_gain)
    if (!valid_power()) { add(&b,"--"); return; }
    add(&b,"1/"); number(&b,1u << (uint32_t)fl.steps);
}
FMT(ambient)
    if (!valid_power()) { add(&b,"--"); return; }
    add(&b,"+"); number(&b,(uint32_t)fl.steps); add(&b," EV");
}
FMT(learn_hint)
    add(&b,"~ 0.5 s");
}
FMT(learn_state)
    if (!fl.learn.active) { add(&b,fl.mapping ? "OK" : "--"); return; }
    number(&b,fl.learn.cycles); add(&b," / 2");
}
FMT(counts)
    if (!fl.has_data) { add(&b,"--"); return; }
    number(&b,fl.review.frames); add(&b," / "); number(&b,fl.review.estimates);
    add(&b," / "); number(&b,fl.review.small);
}
FMT(key_times)
    metric(&b,fl.has_data ? fl.review.half_gap : FL_UNKNOWN); add(&b," / ");
    metric(&b,fl.has_data ? fl.review.hold : FL_UNKNOWN);
}
FMT(first)
    metric(&b,fl.has_data ? fl.review.delta[0] : FL_UNKNOWN);
}
FMT(gaps)
    metric(&b,fl.has_data ? fl.review.delta[1] : FL_UNKNOWN); add(&b," / ");
    metric(&b,fl.has_data ? fl.review.delta[2] : FL_UNKNOWN);
}
FMT(quality)
    uint32_t f = fl.review.flags;
    add(&b,!fl.has_data ? "--" : (f&FL_OVERFLOW) ? "FULL" : (f&FL_CLOCK) ? "CLOCK" :
        (f&FL_MIXED) ? "SIZE" : (f&FL_STYLE) ? "STYLE" : (f&FL_MODE) ? "MODE" : (f&FL_BAD_PHOTO) ? "PHOTO" :
        (f&(FL_KEY_SEQUENCE|FL_OPEN_KEY)) ? "KEY EDGE" :
        !fl.review.mapping ? "NO KEY MAP" : !fl.review.frames ? "NO JPEG" :
        fl.review.downs != 1 ? "PRESS COUNT" : fl.review.delta[0] == FL_UNKNOWN ? "TIME?" :
        fl.review.frames != 3 ? "NOT 3" :
        fl.review.delta[1] == FL_UNKNOWN || fl.review.delta[2] == FL_UNKNOWN ? "TIE" : "OK");
}
FMT(pair_diff)
    if (!fl_comparable(&fl.pair[0], &fl.pair[1])) { add(&b,"--"); return; }
    for (unsigned i = 0; i < 3; ++i) {
        uint32_t a = fl.pair[0].delta[i], c = fl.pair[1].delta[i];
        if (i) add(&b," ");
        add(&b,c >= a ? "+" : "-");
        number(&b,c >= a ? c-a : a-c);
    }
}
FMT(shot)
    if (!fl.has_data) { add(&b,"--"); return; }
    add(&b,tags_short[fl.review.tag]); add(&b,"  ");
    number(&b,fl.review.width); add(&b,"x"); number(&b,fl.review.height);
}
FMT(alert_note)
    add(&b,fl.origin ? "KEY + TIMER" : "JPEG + TIMER");
}
static int three_y(void)
{
    const FlReview *v = &fl.review;
    return fl.has_data && (v->options & FL_SAMPLE) && v->frames == 3 &&
        !(v->flags & (FL_OVERFLOW | FL_BAD_PHOTO | FL_MIXED | FL_STYLE)) &&
        v->y[0] >> 24 == FL_Y_OK && v->y[1] >> 24 == FL_Y_OK && v->y[2] >> 24 == FL_Y_OK;
}
FMT(brightness)
    if (!fl.has_data || !(fl.review.options & FL_SAMPLE)) {
        add(&b,fl.sample ? "ON" : "OFF");
        return;
    }
    for (unsigned i = 0; i < 3; ++i) {
        if (i) add(&b," / ");
        uint32_t y = fl.review.y[i];
        metric(&b,y >> 24 == FL_Y_OK ? y & 255u : FL_UNKNOWN);
    }
}
FMT(y_shift)
    if (!three_y()) { add(&b,"--"); return; }
    for (unsigned i = 1; i < 3; ++i) {
        uint32_t a = fl.review.y[0] & 255u, c = fl.review.y[i] & 255u;
        if (i > 1) add(&b," / ");
        add(&b,c >= a ? "+" : "-");
        number(&b,c >= a ? c-a : a-c);
    }
}
FMT(y_check)
    const FlReview *v = &fl.review;
    if (!fl.has_data || !(v->options & FL_SAMPLE)) { add(&b,"--"); return; }
    if (v->frames != 3u) { add(&b,"NOT 3"); return; }
    uint32_t extremes = 0;
    for (unsigned i = 0; i < 3u; ++i) {
        uint32_t y = v->y[i], rc = y >> 24;
        if (rc != FL_Y_OK) {
            add(&b,rc == FL_Y_CACHE ? "CACHE" : rc == FL_Y_RANGE ? "RANGE" : "LAYOUT");
            return;
        }
        if (((y >> 8) & 255u) >= 16 || ((y >> 16) & 255u) >= 16) ++extremes;
    }
    add(&b,!three_y() ? "CHECK" : extremes ? "LOW / HIGH" : "OK");
}
FMT(y_note)
    add(&b,"8 x 8");
}
static int clear_pair(void *ctx)
{
    (void)ctx;
    if (fl.repeat) return -1;
    fl_clear(&fl.pair,sizeof(fl.pair));
    fl_toast("对照已清空|Pair cleared",S1_UI_TOAST_INFO);
    return 0;
}

FMT(watch_status)
    if (fl_trial()->active) { add(&b,"SET..."); return; }
    number(&b,fl_trial()->count); add(&b," / 3");
}
FMT(watch_times)
    if (!fl_trial()->count) { add(&b,"--"); return; }
    for (uint32_t i = 0; i < fl_trial()->count; ++i) {
        if (i) add(&b," / ");
        number(&b,fl_trial()->samples[i]);
    }
}
FMT(watch_next)
    uint32_t ms = fl_watch_suggestion(fl_trial());
    if (!ms) { add(&b,"--"); return; }
    if (ms > 10000) { add(&b,"> 10 s"); return; }
    number(&b,ms); add(&b," ms");
}
static int watch_press(void *ctx)
{
    (void)ctx;
    if (fl.repeat) return -1;
    if (!FL_LOAD(&fl.alive) || fl.phase == RECORDING || fl.phase == DRAINING ||
        fl.phase == SAVING || fl.learn.active) {
        fl_toast("请先停止记录或校准|Stop recording or learning",S1_UI_TOAST_WARN);
        return -1;
    }
    int rc = fl_watch_press(fl_trial(),fl_rt(),fl_ui());
    if (rc == -2) fl_toast("已测三次，请应用或清空|Apply or clear first",S1_UI_TOAST_WARN);
    else if (rc < 0) fl_toast("计时异常，请重试|Invalid time. Retry",S1_UI_TOAST_WARN);
    else if (!rc) fl_toast("回电灯亮时再按 SET|Tap SET at ready light",S1_UI_TOAST_INFO);
    else fl_toast(fl_trial()->count == 3 ? "已测三次|Three times saved" : "已记录一次|Time saved",
                  S1_UI_TOAST_OK);
    return rc < 0 ? -1 : 0;
}
static int watch_apply(void *ctx)
{
    (void)ctx;
    if (fl.repeat) return -1;
    uint32_t ms = fl_watch_suggestion(fl_trial());
    if (!ms || ms > 10000 || !FL_LOAD(&fl.alive) || fl.phase == RECORDING ||
        fl.phase == DRAINING || fl.phase == SAVING || fl.learn.active) {
        fl_toast("需三次有效且不超过范围|Check samples and range",S1_UI_TOAST_WARN);
        return -1;
    }
    fl.interval = (int32_t)ms;
    fl_settings_change(fl.interval);
    fl_toast("已更新自定间隔|Interval updated",S1_UI_TOAST_OK);
    return 0;
}
static int watch_reset(void *ctx)
{
    (void)ctx;
    if (fl.repeat) return -1;
    fl_clear(fl_trial(),sizeof(FlWatch));
    fl_toast("手动测时已清空|Tap timer reset",S1_UI_TOAST_INFO);
    return 0;
}
static void select_trial(int32_t value)
{
    (void)value;
    for (unsigned i=0; i<8; ++i) fl.trials[i].active = 0;
}
static int reset_trials(void *ctx)
{
    (void)ctx;
    if (fl.repeat) return -1;
    fl_clear(&fl.trials,sizeof(fl.trials));
    fl_toast("全部测时已清空|All trial times cleared",S1_UI_TOAST_INFO);
    return 0;
}
static const S1UiItem watch_items[] = {
    ENUM("本次试闪功率|Trial power",&fl.test_power,powers,0,select_trial),
    ACT("试闪和回电各按一次|Tap at test and ready","SET",watch_press,0),
    INFO("手测次数|Manual trials",watch_status),
    INFO("各次约 ms|Approx ms",watch_times),
    INFO("最慢加一成取整|Slowest + 10%",watch_next),
    ACT("用作自定间隔|Apply interval","SET",watch_apply,S1_UI_FLAG_CONFIRM),
    ACT("清空当前档|Clear this level","CLEAR",watch_reset,S1_UI_FLAG_CONFIRM)
};
PAGE(watch_page,"手动测回电|Manual timer",watch_items);

static int fit(void)
{
    return fl_fit_power(fl.trials,(uint32_t)fl.power,(uint32_t)fl.iso,(uint32_t)fl.goal10);
}
FMT(fit_result)
    int i = fit();
    if (i < 0) {
        add(&b,i == -3 ? "ISO > 51200" : i == -2 ? "TOO SLOW" : "NEED TEST");
        return;
    }
    add(&b,powers[i]); add(&b," ISO ");
    number(&b,50u << (uint32_t)(fl.iso+i-fl.power));
}
FMT(fit_time)
    int i = fit();
    if (i < 0) { add(&b,"--"); return; }
    number(&b,fl_watch_suggestion(&fl.trials[i])); add(&b," ms");
}
FMT(fit_ambient)
    int i = fit();
    if (i < 0) { add(&b,"--"); return; }
    add(&b,"+"); number(&b,(uint32_t)(i-fl.power)); add(&b," EV");
}
FMT(fit_limit)
    if (fl.goal10 < 5 || fl.goal10 > 100) { add(&b,"--"); return; }
    number(&b,10000u/(uint32_t)fl.goal10); add(&b," ms");
}
FMT(fit_count)
    uint32_t tested = 0;
    for (unsigned i = 0; i<8; ++i) tested += fl_watch_suggestion(&fl.trials[i]) != 0;
    number(&b,tested); add(&b," / 8");
}
static int fit_apply(void *ctx)
{
    (void)ctx;
    if (fl.repeat) return -1;
    int i = fit();
    if (i < 0 || !FL_LOAD(&fl.alive) || fl.phase == RECORDING || fl.phase == DRAINING ||
        fl.phase == SAVING || fl.learn.active) {
        fl_toast("暂无可用档或正在记录|No match or busy",S1_UI_TOAST_WARN);
        return -1;
    }
    fl.interval = (int32_t)fl_watch_suggestion(&fl.trials[i]);
    fl_settings_change(fl.interval);
    fl_toast("只更新提示间隔，请手动调灯和 ISO|Timer only. Set flash and ISO",S1_UI_TOAST_OK);
    return 0;
}
static const S1UiItem fit_items[] = {
    { .type=S1_UI_INT, .label="目标频率|Target rate", .flags=S1_UI_FLAG_PERSIST,
      .persist_id=5, .u.num={&fl.goal10,5,100,5,2,1,"/s",0} },
    ENUM("当前灯功率|Starting power",&fl.power,powers,0,0),
    ENUM("当前 ISO|Starting ISO",&fl.iso,sensitivities,0,0),
    SUB("逐档测回电|Time each power",watch_page,fit_count),
    INFO("目标间隔上限|Time budget",fit_limit),
    INFO("试拍功率及 ISO|Try power / ISO",fit_result),
    INFO("本档测时加余量|Trial with margin",fit_time),
    INFO("环境光增量|Ambient increase",fit_ambient),
    ACT("仅采用提示间隔|Use timer only","SET",fit_apply,S1_UI_FLAG_CONFIRM),
    ACT("换灯后清空全档|Reset all trials","CLEAR",reset_trials,S1_UI_FLAG_CONFIRM)
};
PAGE(fit_page,"连拍配灯|Burst setup",fit_items);

static const S1UiItem rhythm_items[] = {
    TOGGLE("间隔提示|Pace cue",&fl.pace,fl_pace_change),
    ENUM("计时起点|Start from",&fl.origin,origins,0,fl_settings_change),
    INTERVAL(1),
    SUB("手动测回电|Time ready light",watch_page,watch_status),
    INFO("定时状态|Timer",pace_state),
    INFO("对应节奏|Cadence",pace_limit),
    INFO("仅计时，请核对灯态|Check flash readiness",alert_note)
};
PAGE(rhythm,"拍摄节奏|Pace",rhythm_items);

static const S1UiItem power_items[] = {
    ENUM("当前灯功率|Flash power",&fl.power,powers,2,0),
    ENUM("当前 ISO|Current ISO",&fl.iso,sensitivities,3,0),
    { .type=S1_UI_INT, .label="降低档数|Reduce by", .flags=S1_UI_FLAG_PERSIST,
      .persist_id=4, .u.num={&fl.steps,1,3,1,1,0,"EV",0} },
    INFO("等效闪光亮度|Same flash exposure",power_result),
    INFO("单次能量比例|Energy ratio",power_gain),
    INFO("环境光亮度增量|Ambient increase",ambient)
};
PAGE(power_page,"手动功率换算|Manual power",power_items);

static const S1UiItem brightness_items[] = {
    TOGGLE("记录时测中心亮度|Sample while recording",&fl.sample,fl_settings_change),
    INFO("固定构图，中央点阵|Fixed scene, center",y_note),
    INFO("上次前三张 Y|Last first 3 Y",brightness),
    INFO("后两张相对首张|Y change from first",y_shift),
    INFO("采样检查|Sampling check",y_check)
};
PAGE(light_page,"连拍亮度|Burst light",brightness_items);

FMT(auto_status)
    if (fl.auto_store < 0) add(&b,"需要 Core 2.5|Requires Core 2.5");
    else if (fl.auto_dirty) add(&b,"正在保存设置|Saving preference");
    else if (fl.auto_error == 2u) add(&b,"关闭未保存，SET 重试|Retry OFF with SET");
    else if (fl.auto_error) add(&b,"设置未保存，请查卡|Check card");
    else if (fl.auto_resume) add(&b,"请松开快门|Release shutter");
    else if (fl.automatic && !fl.auto_session)
        add(&b,fl.has_data && !fl.saved ? "已暂停，关闭后手动导出|Turn off, then export" :
               "已暂停，请重新开启|Restart capture");
    else if (fl.phase==SAVING || fl.phase==DRAINING) add(&b,"存卡中，请勿关机|Saving. Keep power on");
    else if (fl.auto_session) add(&b,FL_LOAD(&fl.recorder.reserved) ?
        "等待存卡|Waiting to save" : "正常拍照即可|Ready to shoot");
    else if (fl.phase==RECORDING) add(&b,"手动记录中|Manual recording");
    else if (fl.has_data && !fl.saved) add(&b,"记录未导出|Unsaved log");
    else add(&b,"按 SET 开启|Press SET to start");
}
FMT(saved_count)
    number(&b,fl.auto_saved);
    add(&b," 组|");
    number(&b,fl.auto_saved);
}
FMT(manual_hint)
    add(&b,"校准与导出|Keys and export");
}
FMT(tools_hint)
    add(&b,"回电与亮度|Timing and light");
}
FMT(core_version)
    add(&b,"2."); number(&b,fl.api->abi_minor);
    add(&b,fl.physical ? "  KEY + JPEG" : "  JPEG");
}
FMT(probe_range)
    const FlReview *v = &fl.review;
    if (fl.phase == RECORDING && fl.observe) {
        add(&b,fl.probe.state == 1 ? "POLL" : fl.probe.state == 2 ? "END" : "ARM");
        return;
    }
    if (!v->observed) { add(&b,fl.observe ? "ON" : "OFF"); return; }
    if (v->flags || v->downs != 1 || v->reads < 2 ||
        v->lower > v->upper || v->upper > 0x7fffffffu) { add(&b,"--"); return; }
    if (!v->changes) { add(&b,"NO CHANGE"); return; }
    number(&b,v->lower); add(&b,".."); number(&b,v->upper);
}
FMT(probe_stats)
    if (!fl.review.observed) { add(&b,"--"); return; }
    number(&b,fl.review.reads); add(&b," / "); number(&b,fl.review.changes);
}
FMT(probe_gap)
    if (fl.review.reads < 2) { add(&b,"--"); return; }
    number(&b,fl.review.max_gap);
}
FMT(probe_mode)
    if (!fl.review.observed) { add(&b,"--"); return; }
    uint32_t mode = fl.review.mode, af = mode & 255u;
    add(&b,af == 3 ? "MF" : af == 4 ? "AF-S" : af == 5 ? "AF-C" : af == 6 ? "AF-F" : "?");
    add(&b," / D"); number(&b,mode >> 8);
}
FMT(probe_hint)
    add(&b,"<= 5 s");
}
static const S1UiItem probe_items[] = {
    TOGGLE("观察快门事件|Observe shutter word",&fl.observe,fl_settings_change),
    INFO("仅采样，可能漏变|Polling can miss events",probe_hint),
    INFO("首变区间 TK|First change TK",probe_range),
    INFO("读取与变化次数|Reads / changes",probe_stats),
    INFO("最长采样间隔 TK|Max interval TK",probe_gap),
    INFO("对焦与驱动码|Focus / drive code",probe_mode)
};
PAGE(probe_page,"事件观察|Observe",probe_items);

static const S1UiItem key_items[] = {
    ACT("学习或取消|Learn or cancel","SET",fl_action_calibrate,0),
    INFO("半按停顿再全按|Half, pause, full",learn_hint),
    INFO("完全松开，做两次|Release fully, twice",learn_state),
    INFO("半按与全按位|Half / full masks",mapping),
    SUB("观察快门事件|Observe shutter word",probe_page,probe_range)
};
PAGE(keys_page,"快门校准|Shutter",key_items);

static const S1UiItem compare_items[] = {
    INFO("最近 A 与 B 差值|Last B minus A",pair_diff),
    ACT("重置两组|Reset both","RESET",clear_pair,S1_UI_FLAG_CONFIRM)
};
PAGE(compare,"首张与两段间隔 TK|First and gaps TK",compare_items);

static const S1UiItem review_items[] = {
    INFO("标签与尺寸|Tag and size",shot),
    INFO("主图候选 / 预遍 / 小图|Main / est / small",counts),
    INFO("全按至 JPEG  TK|Full to JPEG  TK",first),
    INFO("JPEG 间隔  TK|JPEG gaps  TK",gaps),
    INFO("记录检查|Session check",quality),
    SUB("最近 B-A  TK|Recent B-A  TK",compare,pair_diff),
    SUB("观察快门事件|Observe shutter word",probe_page,probe_range),
    INFO("半按准备 / 全按持续 TK|Half lead / hold TK",key_times),
    ACT("放弃本次记录|Discard session","CLEAR",fl_action_clear,S1_UI_FLAG_CONFIRM)
};
PAGE(review_page,"JPEG 回看|JPEG review",review_items);

static const S1UiItem tool_items[] = {
    SUB("拍摄节奏|Pace cue",rhythm,pace),
    SUB("连拍配灯|Burst setup",fit_page,fit_result),
    SUB("手动降功率|Manual power",power_page,power_result),
    SUB("连拍亮度|Burst light",light_page,brightness),
    INFO("运行时版本|Core version",core_version)
};
PAGE(tool_page,"拍摄工具|Tools",tool_items);
static const S1UiItem manual_items[] = {
    SUB("快门校准|Shutter",keys_page,mapping),
    ENUM("测试标签|Session label",&fl.tag,tags,0,fl_settings_change),
    ACT("开始或停止记录|Start or stop","REC / STOP",fl_action_record,0),
    ACT("停止并存卡|Stop and save","STOP + SAVE",fl_action_stop_save,0),
    SUB("记录回看|Review",review_page,status),
    ACT("导出到卡|Export to card","SAVE",fl_action_save,S1_UI_FLAG_CONFIRM),
    TOGGLE("松开后静默两秒停录|Auto-stop after 2s quiet",&fl.tail,fl_settings_change)
};
PAGE(manual_page,"手动记录|Manual log",manual_items);
static const S1UiItem main_items[] = {
    TOGGLE("自动闪光采集并存卡|Auto capture + save",&fl.automatic,fl_auto_change),
    INFO("采集状态|Capture status",auto_status),
    INFO("本次自动存卡|Saved this boot",saved_count),
    SUB("手动记录|Manual log",manual_page,manual_hint),
    SUB("拍摄工具|Tools",tool_page,tools_hint)
};
static const S1UiItem float_items[] = {
    TOGGLE("间隔提示|Pace cue",&fl.pace,fl_pace_change),
    INTERVAL(0),
    ACT("开始或停止记录|Start or stop","REC / STOP",fl_action_record,0),
    INFO("记录状态|Session",status),
    INFO("全按至 JPEG  TK|Full to JPEG  TK",first),
    INFO("JPEG 间隔  TK|JPEG gaps  TK",gaps),
    INFO("前三张亮度|First 3 Y",brightness)
};
const S1UiPluginDesc fl_menu = {
    .tab_title="FLASH", .main_items=main_items, .main_count=LEN(main_items),
    .float_items=float_items, .float_count=LEN(float_items),
    .default_hotkey=S1_UI_HOTKEY_EXPOSE, .default_float_en=0
};
