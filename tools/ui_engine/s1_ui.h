#ifndef S1_UI_H
#define S1_UI_H

#include <stdint.h>

#define UI_LAYER_COUNT 3

typedef enum UiMode {
    UI_MODE_HIDDEN = 0,
    UI_MODE_BAR = 1,
    UI_MODE_PANEL = 2
} UiMode;

typedef enum UiEvent {
    UI_EVT_RIGHT_LONG,
    UI_EVT_UP,
    UI_EVT_DOWN,
    UI_EVT_LEFT,
    UI_EVT_RIGHT,
    UI_EVT_DIAL_NEXT,
    UI_EVT_DIAL_PREV,
    UI_EVT_SET,
    UI_EVT_BACK,
    UI_EVT_SHUTTER_HALF,
    UI_EVT_FRONT_NEXT,
    UI_EVT_FRONT_PREV,
    UI_EVT_WHEEL_NEXT,
    UI_EVT_WHEEL_PREV,
    UI_EVT_REAR_NEXT,
    UI_EVT_REAR_PREV
} UiEvent;

typedef enum UiTouchPhase {
    UI_TOUCH_TAP  = 0,
    UI_TOUCH_DOWN = 1,
    UI_TOUCH_MOVE = 2,
    UI_TOUCH_UP   = 3
} UiTouchPhase;

typedef enum UiTab {
    UI_TAB_LUT,
    UI_TAB_VIDEO,
    UI_TAB_SYS
} UiTab;

typedef enum UiAction {
    UI_ACTION_LUT,
    UI_ACTION_STRENGTH,
    UI_ACTION_JPEG,
    UI_ACTION_DITHER,
    UI_ACTION_VIDEO,
    UI_ACTION_UNINSTALL,
    UI_ACTION_PB_BYPASS,
    UI_ACTION_RESCAN_SD,
    UI_ACTION_SAVE_CFG,
    UI_ACTION_TRACE
} UiAction;

enum {
    UI_DIRTY_LUT_L1      = 1u << 0, /* Shift by layer index for L2/L3. */
    UI_DIRTY_STRENGTH_L1 = 1u << 3, /* Shift by layer index for L2/L3. */
    UI_DIRTY_JPEG        = 1u << 6,
    UI_DIRTY_DITHER      = 1u << 7,
    UI_DIRTY_VIDEO       = 1u << 8,
    UI_DIRTY_UNINSTALL   = 1u << 9,
    UI_DIRTY_PB_BYPASS   = 1u << 10,
    UI_DIRTY_RESCAN_SD   = 1u << 11,
    UI_DIRTY_SAVE_CFG    = 1u << 12
};

#define UI_NO_LAYER UI_LAYER_COUNT

/* Layer is zero-based, or UI_NO_LAYER for global actions.
 * Value is the new LUT index, percentage, or 0/1. One-shot actions send 1. */
typedef void (*UiActionCb)(void *ctx, UiAction action, unsigned layer,
                           uint32_t value);

/* Origin is top left. Colors are straight alpha packed as 0xRRGGBBAA.
 * Only fill_rect is required. Borders are drawn inside the rectangle.
 * Initialize using member designators to leave optional callbacks null.
 * Text uses top-left positioning
 * in a px_size-high line box. Both text callbacks are optional. Without
 * measurement, ASCII advances px_size / 2 and custom non-ASCII text
 * advances px_size per code point. Borrowed text is valid during the call. */
typedef struct UiGfxOps {
    void (*fill_rect)(void *ctx, int x, int y, int w, int h, uint32_t rgba8);
    void (*draw_rect_border)(void *ctx, int x, int y, int w, int h,
                             int thickness, uint32_t rgba8);
    void (*draw_text)(void *ctx, int x, int y, const char *utf8, int px_size,
                      uint32_t rgba8);
    int (*measure_text)(void *ctx, const char *utf8, int px_size);
} UiGfxOps;

typedef struct UiLayer {
    uint16_t lut_index;
    uint8_t strength;
} UiLayer;

typedef struct UiState {
    const char *const *lut_names;
    UiActionCb action_cb;
    void *action_ctx;
    uint32_t baked_jpegs; /* Caller updates this after successful JPEG bakes. */
    uint32_t dirty;
    uint16_t lut_count;
    UiLayer layers[UI_LAYER_COUNT];
    UiMode mode;
    UiTab tab;
    uint8_t focus;
    uint8_t active_layer;
    uint8_t jpeg_enabled;
    uint8_t dither_enabled;
    uint8_t video_unlimited;
    uint8_t uninstall_armed;
    uint8_t pb_bypass;
    uint8_t use_cjk; /* Set nonzero for Chinese menu labels. */
    uint8_t panel_level; /* 0: category rail, 1: item list. */
    uint16_t generation; /* Wrapping render revision in the existing tail padding. */
    uint16_t list_scroll; /* Top visible LUT row in the left translucent card. */
    int16_t touch_drag_y; /* Anchor Y for continuous LUT list swipe scrolling. */
    uint8_t touch_drag; /* 0: none, 1: scrubbing strength bar, 2: scrolling LUT list. */
    uint8_t touch_moved; /* Nonzero once a list touch became a drag. */
} UiState;

/* Keep the borrowed LUT name array and its NUL-terminated strings alive.
 * A layer contributes when a LUT exists and its strength is nonzero.
 * Init starts hidden with L1 at 100%, L2/L3 at 0%, only PB bypass on and
 * generation zero. Events and taps advance it once when they change render
 * state. Callers using it for caching advance it after direct render-state
 * edits, including changes to the borrowed LUT names. */
void s1_ui_init(UiState *state, const char *const *lut_names, uint16_t lut_count,
                UiActionCb action_cb, void *action_ctx);

/* Returns 1 if consumed. A half-press dismisses either overlay and returns 0.
 * Panel: up/down and dial move within the rail. Right/SET enters the list.
 * In the list, up/down move rows and dial edits values or moves rows.
 * Right/SET activates rows. Left/back returns to the rail, then dismisses.
 * Bar: left/right or front dial switches LUT1..3 layer; up/down or control wheel
 * selects LUT in the left list; rear dial or continuous touch scrubs 0..100%.
 * Send SET once per debounced press so confirmation requires two presses. */
int s1_ui_handle_event(UiState *state, UiEvent event);
/* Returns 1 for a handled tap in top-left canvas coordinates. Uses the same
 * canvas dimensions as s1_ui_render. Send one tap per touch. */
int s1_ui_handle_touch(UiState *state, int x, int y, int width, int height);
/* Continuous touch entry supporting DOWN / MOVE / UP for 1% slider dragging and
 * LUT list touch scrolling. */
int s1_ui_handle_touch_phase(UiState *state, UiTouchPhase phase, int x, int y,
                             int width, int height);
uint32_t s1_ui_take_dirty(UiState *state);

/* The caller prepares the draw target each frame. Hidden emits no operations.
 * The layouts support canvas dimensions from 480x360 to 32767x32767. */
void s1_ui_render(const UiState *state, const UiGfxOps *ops, void *ctx,
                  int width, int height);

/* Built-in bitmap helper. Each glyph advances 8 * scale pixels (scale 1 or 2).
 * Non-ASCII code points and non-printable ASCII are rendered as '?'. */
void s1_ui_draw_text(const UiGfxOps *ops, void *ctx, int x, int y,
                     const char *text, int scale, uint32_t rgba8);

/* Host-only bitmap preview implemented by host_fb_preview.c.
 * Writes a tightly packed RGBA8 frame into caller-owned storage.
 * Returns 1 on success and 0 for invalid arguments. */
int s1_ui_host_render(const UiState *state, uint8_t *pixels, uint32_t byte_count,
                      int width, int height);

#endif
