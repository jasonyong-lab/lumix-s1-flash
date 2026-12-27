/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef FLASH_S1P_PLUGIN_H
#define FLASH_S1P_PLUGIN_H
#include <stdint.h>
#include "s1_sdk_abi.h"
#include "s1_fw_syms.h"
#include "flash.h"

enum { IDLE, RECORDING, DRAINING, REVIEW, SAVING };
typedef struct {
    uint32_t seq, rt, ui;
} FlSignal;

typedef struct {
    uint32_t state, start, last, last_ui, upper, upper_ui, raw;
    uint32_t reads, max_gap, max_ui_gap, mode;
} FlProbe;

typedef struct {
    const S1SdkApi *api;
    S1KeyHandle key;
    S1PhotoHandle photo;
    S1SchedId timer;
    uint32_t alive, phase, mapping, saved, has_data, phys_seen, physical;
    FlSignal signal[2]; /* separate single-writer slots for photo and physical keys */
    uint32_t photo_on, notified, target, source, sample_on;
    uint32_t previous, period, pace_status, fault, repeat;
    uint32_t tail_state, tail_rt, tail_ui, tail_count;
    int32_t automatic;
    int32_t auto_store;
    uint32_t auto_dirty, auto_armed, auto_resume, auto_error, auto_saved;
    uint32_t auto_session, quiet_count, quiet_rt, quiet_ui, photo_seq, quiet_photo;
    int32_t tag, pace, interval, power, iso, steps, origin, sample, observe, tail;
    char file[16];
    FlProbe probe;
    int32_t test_power, goal10;
    FlWatch trials[8];
    FlLearn learn;
    FlReview review, pair[2];
    FlRecorder recorder;
} FlApp;

extern FlApp fl;
static inline FlWatch *fl_trial(void)
{
    return &fl.trials[(uint32_t)fl.test_power < 8 ? (uint32_t)fl.test_power : 0];
}
extern const S1UiPluginDesc fl_menu;
uint32_t fl_rt(void);
uint32_t fl_ui(void);
void fl_toast(const char *msg, uint8_t style);
int fl_action_record(void *ctx);
void fl_auto_change(int32_t value);
int fl_action_stop_save(void *ctx);
int fl_action_clear(void *ctx);
int fl_action_calibrate(void *ctx);
int fl_action_save(void *ctx);
void fl_pace_change(int32_t value);
void fl_settings_change(int32_t value);
void fl_probe_start(uint32_t ticket);
void fl_probe_poll(uint32_t ticket);
void fl_probe_stop(uint32_t ticket);
void fl_export_pending(void);
int fl_load_preference(void);
int fl_store_preference(uint32_t on);
uint32_t fl_luma(const S1PhotoPass *p);
int plugin_init(const S1SdkApi *api);
#endif
