/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef FLASH_S1P_ENGINE_H
#define FLASH_S1P_ENGINE_H
#include <stdint.h>

#define FL_MAGIC 0x31544653u  /* SFT1, little endian */
#define FL_VERSION 1u
#define FL_BUILD 0x00020000u   /* 0.2.0-beta: ABI 2.5 / slot 5 */
#define FL_CAP 512u
#define FL_MASK 0xB00u
#define FL_UNKNOWN 0xffffffffu
#define FL_TICK_HINT 1000u /* nominal only, not a calibration */
#define FL_MEGAPIXELS_MIN 4000000u
#define FL_LOAD(p) __atomic_load_n((p), __ATOMIC_SEQ_CST)
#define FL_STORE(p, v) __atomic_store_n((p), (v), __ATOMIC_SEQ_CST)
#define FL_ADD(p, v) __atomic_fetch_add((p), (v), __ATOMIC_SEQ_CST)

enum { FL_DOWN = 1, FL_UP, FL_MAIN, FL_ESTIMATE, FL_SMALL, FL_INVALID,
       FL_STATE, FL_CHANGE, FL_PROBE_END };
enum { FL_NO_MAP, FL_MAP_100_200, FL_MAP_200_800 };
enum { FL_OVERFLOW = 1, FL_CLOCK = 2, FL_MIXED = 4, FL_BAD_PHOTO = 8,
       FL_KEY_SEQUENCE = 16, FL_OPEN_KEY = 32, FL_STYLE = 64, FL_MODE = 128 };
enum { FL_NV16 = 1, FL_IS_EST = 2, FL_DECIMATED = 4, FL_CH1 = 8 };

enum { FL_FROM_KEY = 1, FL_SAMPLE = 2, FL_OBSERVE = 4, FL_TAIL = 8 };
enum { FL_Y_OFF, FL_Y_OK, FL_Y_CACHE, FL_Y_LAYOUT, FL_Y_RANGE };

typedef struct {
    uint32_t magic, version, header_size, row_size;
    uint32_t session, tag, mapping, pace_ms;
    uint32_t begin, begin_ui, end, end_ui;
    uint32_t count, flags, dropped, hz_hint, build, abi, options, reserved;
} FlHeader;

typedef struct {
    uint32_t tick, ui, kind, a, b, c, y, profile;
} FlEvent;

typedef struct {
    FlHeader h;
    FlEvent events[FL_CAP];
    /* Export appends the CRC at count, including when the table is full. */
    uint32_t trailer;
} FlLog;

typedef struct {
    FlLog log;
    uint32_t active, serial, writers, reserved;
} FlRecorder;

typedef struct {
    uint32_t frames, estimates, small, downs, width, height;
    uint32_t press, ts[3], delta[3], flags, mapping, tag;
    uint32_t y[3], profile, options, pace_ms, session;
    uint32_t half_gap, hold;
    uint32_t observed, changes, lower, upper, max_gap, reads, mode;
} FlReview;

typedef struct {
    uint32_t active, rt, ui, count, samples[3];
} FlWatch;

typedef struct {
    uint32_t started, since, first, proposed, cycles, active, wait_release;
} FlLearn;

_Static_assert(sizeof(FlHeader) == 80 && sizeof(FlEvent) == 32, "SFT1 layout");
_Static_assert(sizeof(FlLog) == 80 + 32*FL_CAP + 4, "SFT1 trailer");

void fl_clear(void *dst, uint32_t size);
int fl_begin(FlRecorder *r, uint32_t tag, uint32_t map, uint32_t pace,
             uint32_t rt, uint32_t ui, uint32_t abi, uint32_t options);
FlEvent *fl_claim(FlRecorder *r, uint32_t ticket);
void fl_commit(FlRecorder *r, FlEvent *slot, const FlEvent *event);
void fl_put(FlRecorder *r, uint32_t ticket, const FlEvent *event);
void fl_close(FlRecorder *r);
int fl_finish(FlRecorder *r, uint32_t rt, uint32_t ui, FlReview *out);
int fl_comparable(const FlReview *a, const FlReview *b);
uint32_t fl_kind(uint32_t w, uint32_t h, uint32_t flags, uint32_t valid);
int fl_watch_press(FlWatch *w, uint32_t rt, uint32_t ui);
uint32_t fl_watch_suggestion(const FlWatch *w);
int fl_fit_power(const FlWatch *trials, uint32_t power, uint32_t iso, uint32_t goal10);
void fl_learn_start(FlLearn *l, uint32_t now);
int fl_learn_event(FlLearn *l, uint32_t held, uint32_t tick);
int fl_learn_timeout(FlLearn *l, uint32_t now);
#endif
