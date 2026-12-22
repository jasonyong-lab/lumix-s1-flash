#include "s1_ui.h"

enum {
    LUT_L1_LUT, LUT_L1_STRENGTH,
    LUT_L2_LUT, LUT_L2_STRENGTH,
    LUT_L3_LUT, LUT_L3_STRENGTH,
    LUT_JPEG, LUT_PB_BYPASS, LUT_DITHER, LUT_RESCAN, LUT_SAVE, LUT_ROWS
};

enum { PANEL_PAGE_ROWS = 6, PANEL_HEADER = 56, PANEL_TABS = 3 };
enum { BAR_LIST_ROWS = 6 };
#ifdef S1_FLASH_PANEL
#include "flash_panel.h"
static const uint8_t row_counts[] = {LUT_ROWS, 1, 6};
#else
static const uint8_t row_counts[] = {LUT_ROWS, 1, 2};
#endif

static void sync_list_scroll(UiState *s)
{
    if (s->lut_count <= BAR_LIST_ROWS) {
        s->list_scroll = 0;
        return;
    }
    uint16_t idx = s->layers[s->active_layer].lut_index;
    uint16_t max_scroll = (uint16_t)(s->lut_count - BAR_LIST_ROWS);
    if (s->list_scroll > max_scroll)
        s->list_scroll = max_scroll;
    if (idx < s->list_scroll)
        s->list_scroll = idx;
    else if (idx >= s->list_scroll + BAR_LIST_ROWS)
        s->list_scroll = (uint16_t)(idx - BAR_LIST_ROWS + 1u);
}

static unsigned step_wrapped(unsigned value, unsigned count, int delta)
{
    if (delta > 0)
        return value + 1u == count ? 0u : value + 1u;
    return value == 0u ? count - 1u : value - 1u;
}

static void report_change(UiState *s, uint32_t dirty, UiAction action,
                          unsigned layer, uint32_t value)
{
    s->dirty |= dirty;
    if (s->action_cb)
        s->action_cb(s->action_ctx, action, layer, value);
}

static void set_mode(UiState *s, UiMode mode)
{
    s->mode = mode;
    if (mode == UI_MODE_BAR)
        s->focus = 1u;
    else if (mode == UI_MODE_PANEL && s->tab == UI_TAB_LUT)
        s->focus = (uint8_t)(s->active_layer * 2u);
    else
        s->focus = 0u;
    s->panel_level = mode == UI_MODE_PANEL;
    s->uninstall_armed = 0;
    s->touch_drag = 0;
    s->touch_moved = 0;
    if (mode == UI_MODE_BAR)
        sync_list_scroll(s);
}

void s1_ui_init(UiState *s, const char *const *lut_names, uint16_t lut_count,
                UiActionCb action_cb, void *action_ctx)
{
    s->lut_names = lut_names;
    s->lut_count = lut_names ? lut_count : 0;
    s->action_cb = action_cb;
    s->action_ctx = action_ctx;
    s->baked_jpegs = 0;
    s->dirty = 0;
    s->tab = UI_TAB_LUT;
    s->focus = 0;
    s->active_layer = 0;
    s->jpeg_enabled = 0;
    s->dither_enabled = 0;
    s->video_unlimited = 0;
    s->pb_bypass = 1;
    s->use_cjk = 0;
    s->generation = 0;
    s->list_scroll = 0;
    s->touch_drag_y = 0;
    s->touch_drag = 0;
    s->touch_moved = 0;
    for (unsigned i = 0; i < UI_LAYER_COUNT; i++) {
        s->layers[i].lut_index = 0;
        s->layers[i].strength = i == 0 ? 100 : 0;
    }
    set_mode(s, UI_MODE_HIDDEN);
}

uint32_t s1_ui_take_dirty(UiState *s)
{
    uint32_t dirty = s->dirty;
    s->dirty = 0;
    return dirty;
}

static void select_lut(UiState *s, unsigned layer, uint16_t index)
{
    if (s->lut_count == 0 || index >= s->lut_count)
        return;
    if (s->layers[layer].lut_index != index) {
        s->layers[layer].lut_index = index;
        report_change(s, UI_DIRTY_LUT_L1 << layer, UI_ACTION_LUT, layer, index);
    }
    if (layer == s->active_layer)
        sync_list_scroll(s);
}

static void edit_lut(UiState *s, unsigned layer, int delta)
{
    if (s->lut_count < 2)
        return;
    uint16_t index = (uint16_t)step_wrapped(s->layers[layer].lut_index,
                                            s->lut_count, delta);
    select_lut(s, layer, index);
}

static void set_strength(UiState *s, unsigned layer, unsigned strength)
{
    if (strength > 100u)
        strength = 100u;
    s->layers[layer].strength = (uint8_t)strength;
    report_change(s, UI_DIRTY_STRENGTH_L1 << layer, UI_ACTION_STRENGTH,
                  layer, strength);
}

static void edit_strength_step(UiState *s, unsigned layer, int step)
{
    int strength = (int)s->layers[layer].strength + step;
    if (strength < 0)
        strength = 0;
    if (strength > 100)
        strength = 100;
    if (strength != s->layers[layer].strength)
        set_strength(s, layer, (unsigned)strength);
}

static void edit_strength(UiState *s, unsigned layer, int delta)
{
    edit_strength_step(s, layer, 5 * delta);
}

static void edit_switch(UiState *s, uint8_t *value, UiAction action,
                        uint32_t dirty)
{
    *value = !*value;
    report_change(s, dirty, action, UI_NO_LAYER, *value);
}

static void bar_event(UiState *s, UiEvent event)
{
    switch (event) {
    /* Row 1: LUT1 / LUT2 / LUT3 layer switch (Left/Right keys or Front dial) */
    case UI_EVT_LEFT:
    case UI_EVT_FRONT_PREV:
        s->focus = 0;
        s->active_layer = (uint8_t)step_wrapped(s->active_layer, UI_LAYER_COUNT, -1);
        sync_list_scroll(s);
        break;
    case UI_EVT_RIGHT:
    case UI_EVT_FRONT_NEXT:
        s->focus = 0;
        s->active_layer = (uint8_t)step_wrapped(s->active_layer, UI_LAYER_COUNT, 1);
        sync_list_scroll(s);
        break;
    /* Left card LUT list: Up/Down keys or Rear Control Wheel */
    case UI_EVT_UP:
    case UI_EVT_WHEEL_PREV:
        s->focus = 1;
        edit_lut(s, s->active_layer, -1);
        break;
    case UI_EVT_DOWN:
    case UI_EVT_WHEEL_NEXT:
        s->focus = 1;
        edit_lut(s, s->active_layer, 1);
        break;
    /* Bottom percentage bar: Rear Top Dial (or legacy DIAL) */
    case UI_EVT_REAR_PREV:
    case UI_EVT_DIAL_PREV:
        s->focus = 2;
        edit_strength(s, s->active_layer, -1);
        break;
    case UI_EVT_REAR_NEXT:
    case UI_EVT_DIAL_NEXT:
        s->focus = 2;
        edit_strength(s, s->active_layer, 1);
        break;
    case UI_EVT_SET:
        set_mode(s, UI_MODE_PANEL);
        break;
    default:
        break;
    }
}

static int panel_dial_editable(const UiState *s)
{
    if (s->tab == UI_TAB_LUT) {
        return s->focus <= LUT_L3_STRENGTH ||
               s->focus == LUT_JPEG || s->focus == LUT_PB_BYPASS ||
               s->focus == LUT_DITHER;
    }
    if (s->tab == UI_TAB_VIDEO) {
        return s->focus == 0;
    }
    return 0;
}

static void panel_activate(UiState *s, int delta)
{
    if (s->tab == UI_TAB_LUT) {
        switch (s->focus) {
        case LUT_L1_LUT:
        case LUT_L2_LUT:
        case LUT_L3_LUT: {
            unsigned layer = (unsigned)s->focus / 2u;
            s->active_layer = (uint8_t)layer;
            edit_lut(s, layer, delta);
            break;
        }
        case LUT_L1_STRENGTH:
        case LUT_L2_STRENGTH:
        case LUT_L3_STRENGTH: {
            unsigned layer = (unsigned)s->focus / 2u;
            s->active_layer = (uint8_t)layer;
            edit_strength(s, layer, delta);
            break;
        }
        case LUT_JPEG:
            edit_switch(s, &s->jpeg_enabled, UI_ACTION_JPEG, UI_DIRTY_JPEG);
            break;
        case LUT_PB_BYPASS:
            edit_switch(s, &s->pb_bypass, UI_ACTION_PB_BYPASS, UI_DIRTY_PB_BYPASS);
            break;
        case LUT_DITHER:
            edit_switch(s, &s->dither_enabled, UI_ACTION_DITHER, UI_DIRTY_DITHER);
            break;
        case LUT_RESCAN:
            report_change(s, UI_DIRTY_RESCAN_SD, UI_ACTION_RESCAN_SD, UI_NO_LAYER, 1);
            break;
        case LUT_SAVE:
            report_change(s, UI_DIRTY_SAVE_CFG, UI_ACTION_SAVE_CFG, UI_NO_LAYER, 1);
            break;
        }
    } else if (s->tab == UI_TAB_VIDEO) {
        edit_switch(s, &s->video_unlimited, UI_ACTION_VIDEO, UI_DIRTY_VIDEO);
#ifdef S1_FLASH_PANEL
    } else if (s->focus >= 2) {
        s->uninstall_armed = 0;
        report_change(s, 0, UI_ACTION_TRACE, UI_NO_LAYER, s->focus - 2u);
        s->generation++;
#endif
    } else if (s->focus == 1) {
        if (s->uninstall_armed) {
            set_mode(s, UI_MODE_HIDDEN);
            report_change(s, UI_DIRTY_UNINSTALL, UI_ACTION_UNINSTALL,
                          UI_NO_LAYER, 1);
        } else {
            s->uninstall_armed = 1;
        }
    }
}

static void panel_event(UiState *s, UiEvent event)
{
    int activate = event == UI_EVT_RIGHT || event == UI_EVT_SET;
    if (!activate)
        s->uninstall_armed = 0;

    if (event == UI_EVT_LEFT || event == UI_EVT_BACK) {
        if (s->panel_level)
            s->panel_level = 0;
        else
            set_mode(s, UI_MODE_HIDDEN);
        return;
    }
    if (activate) {
        if (s->panel_level) {
#ifdef S1_FLASH_PANEL
            /* Do not let a held navigation key toggle recording. */
            if (s->tab == UI_TAB_SYS && s->focus >= 2 && event != UI_EVT_SET)
                return;
#endif
            panel_activate(s, 1);
        } else
            s->panel_level = 1;
        return;
    }

    int is_val_dial = event == UI_EVT_DIAL_NEXT || event == UI_EVT_DIAL_PREV ||
                      event == UI_EVT_FRONT_NEXT || event == UI_EVT_FRONT_PREV ||
                      event == UI_EVT_REAR_NEXT || event == UI_EVT_REAR_PREV;
    int delta = (event == UI_EVT_DOWN || event == UI_EVT_DIAL_NEXT ||
                 event == UI_EVT_FRONT_NEXT || event == UI_EVT_WHEEL_NEXT ||
                 event == UI_EVT_REAR_NEXT) ? 1 : -1;
    if (!s->panel_level) {
        s->tab = (UiTab)step_wrapped(s->tab, PANEL_TABS, delta);
        s->focus = 0;
    } else if (is_val_dial && panel_dial_editable(s)) {
        panel_activate(s, delta);
    } else {
        s->focus = (uint8_t)step_wrapped(s->focus, row_counts[s->tab], delta);
    }
}

static void update_generation(UiState *s, const UiState *before)
{
    int layer_changed = 0;
    for (unsigned i = 0; i < UI_LAYER_COUNT; i++) {
        if (s->layers[i].lut_index != before->layers[i].lut_index ||
            s->layers[i].strength != before->layers[i].strength) {
            layer_changed = 1;
            break;
        }
    }
    if (s->mode != before->mode || s->tab != before->tab ||
        s->focus != before->focus || s->active_layer != before->active_layer ||
        s->panel_level != before->panel_level ||
        s->uninstall_armed != before->uninstall_armed ||
        s->jpeg_enabled != before->jpeg_enabled ||
        s->pb_bypass != before->pb_bypass ||
        s->dither_enabled != before->dither_enabled ||
        s->video_unlimited != before->video_unlimited ||
        s->list_scroll != before->list_scroll ||
        layer_changed) {
        s->generation++;
    }
}

int s1_ui_handle_event(UiState *s, UiEvent event)
{
    if (event != UI_EVT_RIGHT_LONG && event != UI_EVT_SHUTTER_HALF &&
        (s->mode == UI_MODE_HIDDEN || event < UI_EVT_UP || event > UI_EVT_REAR_PREV))
        return 0;
    UiState before = *s;
    if (event == UI_EVT_SHUTTER_HALF)
        set_mode(s, UI_MODE_HIDDEN);
    else if (event == UI_EVT_RIGHT_LONG)
        set_mode(s, s->mode == UI_MODE_HIDDEN ? UI_MODE_BAR :
                    s->mode == UI_MODE_BAR ? UI_MODE_PANEL : UI_MODE_HIDDEN);
    else if (s->mode == UI_MODE_PANEL)
        panel_event(s, event);
    else if (event == UI_EVT_BACK)
        set_mode(s, UI_MODE_HIDDEN);
    else
        bar_event(s, event);
    update_generation(s, &before);
    return event != UI_EVT_SHUTTER_HALF;
}

/* Printable ASCII. Seven stored rows are doubled inside an 8x16 cell. */
#define GLYPH(a,b,c,d,e,f,g) {(a)<<2, (b)<<2, (c)<<2, (d)<<2, (e)<<2, (f)<<2, (g)<<2}
static const uint8_t glyphs[95][7] = {
    GLYPH( 0, 0, 0, 0, 0, 0, 0), /* space */
    GLYPH( 4, 4, 4, 4, 4, 0, 4), /* ! */
    GLYPH(10,10,10, 0, 0, 0, 0), /* " */
    GLYPH(10,31,10,10,31,10, 0), /* # */
    GLYPH( 4,15,20,14, 5,30, 4), /* $ */
    GLYPH(24,25, 2, 4, 8,19, 3), /* % */
    GLYPH(12,18,20, 8,21,18,13), /* & */
    GLYPH( 4, 4, 8, 0, 0, 0, 0), /* ' */
    GLYPH( 2, 4, 8, 8, 8, 4, 2), /* ( */
    GLYPH( 8, 4, 2, 2, 2, 4, 8), /* ) */
    GLYPH( 0,21,14,31,14,21, 0), /* * */
    GLYPH( 0, 4, 4,31, 4, 4, 0), /* + */
    GLYPH( 0, 0, 0, 0, 4, 4, 8), /* , */
    GLYPH( 0, 0, 0,31, 0, 0, 0), /* - */
    GLYPH( 0, 0, 0, 0, 0,12,12), /* . */
    GLYPH( 1, 1, 2, 4, 8,16,16), /* / */
    GLYPH(14,17,19,21,25,17,14), /* 0 */
    GLYPH( 4,12, 4, 4, 4, 4,14), /* 1 */
    GLYPH(14,17, 1, 6, 8,16,31), /* 2 */
    GLYPH(30, 1, 1,14, 1, 1,30), /* 3 */
    GLYPH( 2, 6,10,18,31, 2, 2), /* 4 */
    GLYPH(31,16,16,30, 1, 1,30), /* 5 */
    GLYPH( 6, 8,16,30,17,17,14), /* 6 */
    GLYPH(31, 1, 2, 4, 8, 8, 8), /* 7 */
    GLYPH(14,17,17,14,17,17,14), /* 8 */
    GLYPH(14,17,17,15, 1, 2,12), /* 9 */
    GLYPH( 0,12,12, 0,12,12, 0), /* : */
    GLYPH( 0,12,12, 0, 4, 4, 8), /* ; */
    GLYPH( 2, 4, 8,16, 8, 4, 2), /* < */
    GLYPH( 0, 0,31, 0,31, 0, 0), /* = */
    GLYPH( 8, 4, 2, 1, 2, 4, 8), /* > */
    GLYPH(14,17, 1, 2, 4, 0, 4), /* ? */
    GLYPH(14,17,23,21,23,16,15), /* @ */
    GLYPH(14,17,17,31,17,17,17), /* A */
    GLYPH(30,17,17,30,17,17,30), /* B */
    GLYPH(14,17,16,16,16,17,14), /* C */
    GLYPH(30,17,17,17,17,17,30), /* D */
    GLYPH(31,16,16,30,16,16,31), /* E */
    GLYPH(31,16,16,30,16,16,16), /* F */
    GLYPH(14,17,16,23,17,17,15), /* G */
    GLYPH(17,17,17,31,17,17,17), /* H */
    GLYPH(14, 4, 4, 4, 4, 4,14), /* I */
    GLYPH( 7, 2, 2, 2, 2,18,12), /* J */
    GLYPH(17,18,20,24,20,18,17), /* K */
    GLYPH(16,16,16,16,16,16,31), /* L */
    GLYPH(17,27,21,21,17,17,17), /* M */
    GLYPH(17,25,21,19,17,17,17), /* N */
    GLYPH(14,17,17,17,17,17,14), /* O */
    GLYPH(30,17,17,30,16,16,16), /* P */
    GLYPH(14,17,17,17,21,18,13), /* Q */
    GLYPH(30,17,17,30,20,18,17), /* R */
    GLYPH(15,16,16,14, 1, 1,30), /* S */
    GLYPH(31, 4, 4, 4, 4, 4, 4), /* T */
    GLYPH(17,17,17,17,17,17,14), /* U */
    GLYPH(17,17,17,17,10,10, 4), /* V */
    GLYPH(17,17,17,21,21,21,10), /* W */
    GLYPH(17,17,10, 4,10,17,17), /* X */
    GLYPH(17,17,10, 4, 4, 4, 4), /* Y */
    GLYPH(31, 1, 2, 4, 8,16,31), /* Z */
    GLYPH(14, 8, 8, 8, 8, 8,14), /* [ */
    GLYPH(16,16, 8, 4, 2, 1, 1), /* backslash */
    GLYPH(14, 2, 2, 2, 2, 2,14), /* ] */
    GLYPH( 4,10,17, 0, 0, 0, 0), /* ^ */
    GLYPH( 0, 0, 0, 0, 0, 0,31), /* _ */
    GLYPH( 8, 4, 2, 0, 0, 0, 0), /* grave */
    GLYPH( 0, 0,14, 1,15,17,15), /* a */
    GLYPH(16,16,30,17,17,17,30), /* b */
    GLYPH( 0, 0,14,17,16,17,14), /* c */
    GLYPH( 1, 1,15,17,17,17,15), /* d */
    GLYPH( 0, 0,14,17,31,16,14), /* e */
    GLYPH( 6, 9, 8,28, 8, 8, 8), /* f */
    GLYPH( 0,15,17,17,15, 1,14), /* g */
    GLYPH(16,16,30,17,17,17,17), /* h */
    GLYPH( 4, 0,12, 4, 4, 4,14), /* i */
    GLYPH( 2, 0, 6, 2, 2,18,12), /* j */
    GLYPH(16,16,18,20,24,20,18), /* k */
    GLYPH(12, 4, 4, 4, 4, 4,14), /* l */
    GLYPH( 0, 0,26,21,21,21,21), /* m */
    GLYPH( 0, 0,30,17,17,17,17), /* n */
    GLYPH( 0, 0,14,17,17,17,14), /* o */
    GLYPH( 0,30,17,17,30,16,16), /* p */
    GLYPH( 0,15,17,17,15, 1, 1), /* q */
    GLYPH( 0, 0,22,25,16,16,16), /* r */
    GLYPH( 0, 0,15,16,14, 1,30), /* s */
    GLYPH( 8, 8,28, 8, 8, 9, 6), /* t */
    GLYPH( 0, 0,17,17,17,19,13), /* u */
    GLYPH( 0, 0,17,17,17,10, 4), /* v */
    GLYPH( 0, 0,17,17,21,21,10), /* w */
    GLYPH( 0, 0,17,10, 4,10,17), /* x */
    GLYPH( 0,17,17,17,15, 1,14), /* y */
    GLYPH( 0, 0,31, 2, 4, 8,31), /* z */
    GLYPH( 3, 4, 4,24, 4, 4, 3), /* { */
    GLYPH( 4, 4, 4, 0, 4, 4, 4), /* | */
    GLYPH(24, 4, 4, 3, 4, 4,24), /* } */
    GLYPH( 0, 0, 9,22, 0, 0, 0), /* ~ */
};
#undef GLYPH

static const char *next_char(const char *text)
{
    unsigned lead = (unsigned char)*text++;
    if (lead < 0xc2 || lead > 0xf4)
        return text;
    unsigned extra = lead < 0xe0 ? 1u : lead < 0xf0 ? 2u : 3u;
    while (extra-- && ((unsigned char)*text & 0xc0u) == 0x80u)
        text++;
    return text;
}

static void draw_bitmap(const UiGfxOps *ops, void *ctx, int x, int y,
                        const char *text, int scale, uint32_t color)
{
    int advance = 8 * scale;
    int row_height = 2 * scale;
    for (; *text; text = next_char(text), x += advance) {
        unsigned c = (unsigned char)*text;
        if (c < 0x20 || c > 0x7e)
            c = '?';
        const uint8_t *glyph = glyphs[c - 0x20];
        int row_y = y + scale;
        for (int row = 0; row < 7; row++, row_y += row_height) {
            unsigned bits = glyph[row];
            for (int col_x = x; bits; col_x += scale, bits = (bits << 1) & 0xffu) {
                if (bits & 0x80u) {
                    int left = col_x;
                    do {
                        col_x += scale;
                        bits = (bits << 1) & 0xffu;
                    } while (bits & 0x80u);
                    ops->fill_rect(ctx, left, row_y, col_x - left, row_height, color);
                }
            }
        }
    }
}

void s1_ui_draw_text(const UiGfxOps *ops, void *ctx, int x, int y,
                     const char *text, int scale, uint32_t rgba8)
{
    if (ops && ops->fill_rect && text && (scale == 1 || scale == 2))
        draw_bitmap(ops, ctx, x, y, text, scale, rgba8);
}

#define MENU_BLACK        UINT32_C(0x000000ff)
#define MENU_AMBER        UINT32_C(0xf0ad14ff)
#define MENU_DARK_INK     UINT32_C(0x111111ff)
#define MENU_WHITE        UINT32_C(0xffffffff)
#define MENU_LABEL        UINT32_C(0xe8ecf0ff)
#define MENU_VALUE        UINT32_C(0xc8d0d8ff)
#define MENU_RAIL_ACTIVE  UINT32_C(0x262a34ff)
#define MENU_ROW_INACTIVE UINT32_C(0x1e222cff)
#define MENU_RAIL_INK     UINT32_C(0x8a909aff)
#define MENU_HEADER_EDGE  UINT32_C(0x2a2e36ff)
#define MENU_ROW_EDGE     UINT32_C(0x1e2228ff)
#define BAR_GLASS         UINT32_C(0x0a0c10b0)
#define BAR_FOCUS         UINT32_C(0x262a34dc)
#define BAR_PILL          UINT32_C(0x1a1e28a8)
#define BAR_TRACK         UINT32_C(0x2a3040b0)
#define BAR_AMBER         UINT32_C(0xf0ad14e8)

typedef struct BarLayout {
    /* Left translucent LUT card */
    int card_x, card_y, card_w, card_h;
    int tab_y, tab_h, pill_w, pill_gap;
    int list_y, list_row_h, list_rows;
    /* Bottom translucent percentage bar (no menu button) */
    int bar_x, bar_y, bar_w, bar_h;
    int track_x, track_w, track_y, track_h;
} BarLayout;

static int valid_canvas(int w, int h)
{
    return w >= 480 && h >= 360 && w <= 32767 && h <= 32767;
}

static int text_scale(int w, int h)
{
    return w >= 900 && h >= 600 ? 2 : 1;
}

static void bar_layout(BarLayout *bar, int w, int h, int scale)
{
    int margin_x = w * 3 / 100;
    if (margin_x < 8 * scale)
        margin_x = 8 * scale;

    /* Bottom translucent percentage slider bar */
    bar->bar_x = margin_x;
    bar->bar_w = w - 2 * margin_x;
    bar->bar_h = 38 * scale;
    bar->bar_y = h - bar->bar_h - h * 4 / 100;
    if (bar->bar_y + bar->bar_h > h - 6 * scale)
        bar->bar_y = h - bar->bar_h - 6 * scale;

    int label_room = 52 * scale;
    int pct_room = 54 * scale;
    bar->track_x = bar->bar_x + 12 * scale + label_room;
    bar->track_w = bar->bar_w - 24 * scale - label_room - pct_room;
    if (bar->track_w < 80 * scale)
        bar->track_w = 80 * scale;
    bar->track_h = 5 * scale;
    bar->track_y = bar->bar_y + (bar->bar_h - bar->track_h) / 2;

    /* Left-side translucent card: Row 1 = LUT1/LUT2/LUT3, below = scrollable LUT list */
    bar->card_x = margin_x;
    bar->card_w = w * 42 / 100;
    if (bar->card_w < 210 * scale)
        bar->card_w = 210 * scale;
    if (bar->card_w > w - 2 * margin_x)
        bar->card_w = w - 2 * margin_x;

    bar->tab_h = 26 * scale;
    bar->pill_gap = 4 * scale;
    int pad = 6 * scale;
    bar->pill_w = (bar->card_w - 2 * pad - 2 * bar->pill_gap) / UI_LAYER_COUNT;
    bar->list_rows = BAR_LIST_ROWS;
    bar->list_row_h = 24 * scale;
    int max_card_h = bar->bar_y - h * 10 / 100 - 10 * scale;
    int need_h = pad + bar->tab_h + 6 * scale + bar->list_rows * bar->list_row_h + pad;
    if (need_h > max_card_h && max_card_h > bar->tab_h + 4 * bar->list_row_h) {
        bar->list_row_h = (max_card_h - pad - bar->tab_h - 6 * scale - pad) / bar->list_rows;
        if (bar->list_row_h < 18 * scale)
            bar->list_row_h = 18 * scale;
        need_h = pad + bar->tab_h + 6 * scale + bar->list_rows * bar->list_row_h + pad;
    }
    bar->card_h = need_h;
    bar->card_y = h * 10 / 100;
    if (bar->card_y + bar->card_h + 8 * scale > bar->bar_y)
        bar->card_y = bar->bar_y - bar->card_h - 8 * scale;
    if (bar->card_y < 4 * scale)
        bar->card_y = 4 * scale;

    bar->tab_y = bar->card_y + pad;
    bar->list_y = bar->tab_y + bar->tab_h + 6 * scale;
}

static int bar_pill_x(const BarLayout *bar, int layer, int scale)
{
    return bar->card_x + 6 * scale + layer * (bar->pill_w + bar->pill_gap);
}

typedef struct PanelLayout {
    int rail, row_h, page, pages, list_right;
} PanelLayout;

static void panel_layout(PanelLayout *panel, const UiState *s, int w, int h)
{
    panel->rail = w * 22 / 100;
    panel->row_h = (h - PANEL_HEADER) / PANEL_PAGE_ROWS;
    panel->page = s->focus / PANEL_PAGE_ROWS;
    panel->pages = s->tab == UI_TAB_LUT ? (LUT_ROWS - 1) / PANEL_PAGE_ROWS + 1 : 1;
    panel->list_right = w - (panel->pages > 1 ? 8 : 0);
}

static unsigned bar_scrub_pct(const BarLayout *bar, int x)
{
    int pos = x - bar->track_x;
    int span = bar->track_w - 1;
    if (pos <= 0 || span <= 0)
        return 0u;
    if (pos >= span)
        return 100u;
    return (unsigned)((pos * 100 + span / 2) / span);
}

static int touch_bar_phase(UiState *s, UiTouchPhase phase, int x, int y,
                           int w, int h, int scale)
{
    BarLayout bar;
    bar_layout(&bar, w, h, scale);

    if (phase == UI_TOUCH_UP) {
        int was_drag = s->touch_drag;
        int moved = s->touch_moved;
        s->touch_drag = 0;
        s->touch_moved = 0;
        if (was_drag == 2 && !moved && y >= bar.list_y &&
            y < bar.list_y + bar.list_rows * bar.list_row_h &&
            x >= bar.card_x && x < bar.card_x + bar.card_w) {
            int row = (y - bar.list_y) / bar.list_row_h;
            unsigned idx = (unsigned)s->list_scroll + (unsigned)row;
            if (idx < s->lut_count) {
                s->focus = 1;
                select_lut(s, s->active_layer, (uint16_t)idx);
            }
            return 1;
        }
        return was_drag != 0;
    }

    if (phase == UI_TOUCH_MOVE) {
        if (s->touch_drag == 1) {
            unsigned pct = bar_scrub_pct(&bar, x);
            s->focus = 2;
            if (pct != s->layers[s->active_layer].strength)
                set_strength(s, s->active_layer, pct);
            return 1;
        }
        if (s->touch_drag == 2 && s->lut_count > BAR_LIST_ROWS) {
            int step_px = bar.list_row_h / 2;
            if (step_px < 12)
                step_px = 12;
            int dy = y - s->touch_drag_y;
            if (dy >= step_px || dy <= -step_px) {
                int delta = -dy / step_px;
                int max_scroll = (int)s->lut_count - BAR_LIST_ROWS;
                int next = (int)s->list_scroll + delta;
                if (next < 0)
                    next = 0;
                if (next > max_scroll)
                    next = max_scroll;
                s->list_scroll = (uint16_t)next;
                s->touch_drag_y = (int16_t)y;
                s->touch_moved = 1;
                return 1;
            }
        }
        return 0;
    }

    /* UI_TOUCH_DOWN or UI_TOUCH_TAP */
    if (x >= bar.bar_x && x < bar.bar_x + bar.bar_w &&
        y >= bar.bar_y && y < bar.bar_y + bar.bar_h) {
        unsigned pct = bar_scrub_pct(&bar, x);
        s->focus = 2;
        s->touch_drag = (phase == UI_TOUCH_DOWN) ? 1u : 0u;
        s->touch_moved = 0;
        if (pct != s->layers[s->active_layer].strength)
            set_strength(s, s->active_layer, pct);
        return 1;
    }

    if (x >= bar.card_x && x < bar.card_x + bar.card_w &&
        y >= bar.card_y && y < bar.card_y + bar.card_h) {
        /* Row 1: LUT1 / LUT2 / LUT3 layer selector pills */
        if (y < bar.list_y) {
            for (unsigned layer = 0; layer < UI_LAYER_COUNT; layer++) {
                int left = bar_pill_x(&bar, (int)layer, scale);
                if (x >= left && x < left + bar.pill_w) {
                    s->focus = 0;
                    s->active_layer = (uint8_t)layer;
                    sync_list_scroll(s);
                    return 1;
                }
            }
            return 1;
        }
        /* LUT list rows */
        int row = (y - bar.list_y) / bar.list_row_h;
        if (row >= 0 && row < bar.list_rows) {
            if (phase == UI_TOUCH_DOWN && s->lut_count > BAR_LIST_ROWS) {
                s->touch_drag = 2;
                s->touch_drag_y = (int16_t)y;
                s->touch_moved = 0;
                return 1;
            }
            unsigned idx = (unsigned)s->list_scroll + (unsigned)row;
            if (idx < s->lut_count) {
                s->focus = 1;
                select_lut(s, s->active_layer, (uint16_t)idx);
            }
            return 1;
        }
        return 1;
    }

    /* Tap outside both left LUT card and bottom bar dismisses overlay */
    set_mode(s, UI_MODE_HIDDEN);
    return 1;
}

static int touch_panel(UiState *s, int x, int y, int w, int h, int scale)
{
    if (y < PANEL_HEADER) {
        if (x < 110 + 32 * scale) {
            set_mode(s, UI_MODE_HIDDEN);
            return 1;
        }
        if (s->tab == UI_TAB_LUT && x >= w - 64 * scale) {
            s->focus = s->focus < PANEL_PAGE_ROWS ? PANEL_PAGE_ROWS : 0;
            s->panel_level = 1;
            s->uninstall_armed = 0;
            return 1;
        }
        return 0;
    }

    PanelLayout panel;
    panel_layout(&panel, s, w, h);
    int row = (y - PANEL_HEADER) / panel.row_h;
    if (x < panel.rail) {
        if (row >= PANEL_TABS)
            return 0;
        s->tab = (UiTab)row;
        s->focus = 0;
        s->panel_level = 1;
        s->uninstall_armed = 0;
        return 1;
    }
    int item = panel.page * PANEL_PAGE_ROWS + row;
    if (row >= PANEL_PAGE_ROWS || item >= row_counts[s->tab] || x >= panel.list_right)
        return 0;

    int focused = s->panel_level && s->focus == item;
    if (!focused)
        s->uninstall_armed = 0;
    s->focus = (uint8_t)item;
    s->panel_level = 1;
    if (s->tab == UI_TAB_LUT && item <= LUT_L3_STRENGTH)
        s->active_layer = (uint8_t)((unsigned)item / 2u);
    int step_value = s->tab == UI_TAB_LUT && item <= LUT_L3_STRENGTH;
    if (!step_value) {
        panel_activate(s, 1);
    } else {
        int position = (x - panel.rail) * 100;
        int row_w = panel.list_right - panel.rail;
        if (focused || position >= 60 * row_w)
            panel_activate(s, focused && position < 35 * row_w ? -1 : 1);
    }
    return 1;
}

int s1_ui_handle_touch_phase(UiState *s, UiTouchPhase phase, int x, int y,
                             int w, int h)
{
    if (!s || s->mode == UI_MODE_HIDDEN || !valid_canvas(w, h) ||
        x < 0 || x >= w || y < 0 || y >= h)
        return 0;
    int scale = text_scale(w, h);
    UiState before = *s;
    int handled = 0;
    if (s->mode == UI_MODE_BAR) {
        handled = touch_bar_phase(s, phase, x, y, w, h, scale);
    } else if (phase == UI_TOUCH_TAP || phase == UI_TOUCH_DOWN) {
        handled = touch_panel(s, x, y, w, h, scale);
    }
    if (handled)
        update_generation(s, &before);
    return handled;
}

int s1_ui_handle_touch(UiState *s, int x, int y, int w, int h)
{
    return s1_ui_handle_touch_phase(s, UI_TOUCH_TAP, x, y, w, h);
}

typedef struct Draw {
    const UiGfxOps *ops;
    void *ctx;
    int scale;
} Draw;

static void fill(const Draw *d, int x, int y, int w, int h, uint32_t color)
{
    d->ops->fill_rect(d->ctx, x, y, w, h, color);
}

static void label(const Draw *d, int x, int y, const char *text, uint32_t color)
{
    if (d->ops->draw_text)
        d->ops->draw_text(d->ctx, x, y, text, 16 * d->scale, color);
    else
        draw_bitmap(d->ops, d->ctx, x, y, text, d->scale, color);
}

static int text_width(const Draw *d, const char *text)
{
    if (d->ops->measure_text)
        return d->ops->measure_text(d->ctx, text, 16 * d->scale);
    int cells = 0;
    int wide = d->ops->draw_text != 0;
    for (; *text; text = next_char(text))
        cells += 1 + (wide && (unsigned char)*text >= 0x80);
    return cells * 8 * d->scale;
}

static void append_chevron(char *end)
{
    end[0] = ' ';
    end[1] = '>';
    end[2] = '\0';
}

/* The fixed prefix before start is ASCII. Leave three bytes at end for the
 * chevron, whose advance also counts against the value's available space. */
static int fit_value(const Draw *d, char *text, char *start, char *end, int width)
{
    append_chevron(end);
    if (!d->ops->measure_text) {
        int cell = 8 * d->scale;
        int measured = ((int)(start - text) + 2) * cell;
        int wide = d->ops->draw_text != 0;
        char *cut = start;
        while (cut < end) {
            int advance = wide && (unsigned char)*cut >= 0x80 ? 2 * cell : cell;
            if (measured + advance > width)
                break;
            measured += advance;
            cut = (char *)next_char(cut);
        }
        append_chevron(cut);
        return measured;
    }
    int measured = text_width(d, text);
    if (measured <= width)
        return measured;

    /* Find a fitting UTF-8 prefix without measuring once per removed byte. */
    int fit = -1;
    while (end - start > 1) {
        char *cut = start + (end - start) / 2;
        while (cut > start && ((unsigned char)*cut & 0xc0u) == 0x80u)
            cut--;
        if (cut == start) {
            cut = (char *)next_char(start);
            if (cut >= end)
                break;
        }
        char saved[] = {cut[0], cut[1], cut[2]};
        append_chevron(cut);
        measured = text_width(d, text);
        cut[0] = saved[0];
        cut[1] = saved[1];
        cut[2] = saved[2];
        if (measured <= width) {
            start = cut;
            fit = measured;
        } else {
            end = cut;
        }
    }
    append_chevron(start);
    return fit >= 0 ? fit : text_width(d, text);
}

/* Writes backwards so even UINT32_MAX fits with its trailing NUL. */
static const char *decimal(char *end, uint32_t value)
{
    *--end = '\0';
    do {
        *--end = (char)('0' + value % 10u);
        value /= 10u;
    } while (value);
    return end;
}

static const char *percent(char value[5], unsigned strength)
{
    value[4] = '\0';
    const char *number = decimal(value + 4, strength);
    value[3] = '%';
    return number;
}

enum { LUT_VALUE_BYTES = 96, CHEVRON_BYTES = sizeof(" >") };

static char *lut_value_for_layer(const UiState *s, unsigned layer, char *out, const char *limit)
{
    char number[6];
    unsigned index = s->layers[layer].lut_index;
    unsigned count = s->lut_count;
    const char *name = count ? s->lut_names[index] : "NO LUT";
    if (!name || !*name)
        name = "UNNAMED LUT";

    const char *digits = decimal(number + sizeof(number), count ? index + 1 : 0);
    while (*digits)
        *out++ = *digits++;
    *out++ = '/';
    digits = decimal(number + sizeof(number), count);
    while (*digits)
        *out++ = *digits++;
    *out++ = ' ';

    while (*name) {
        const char *next = next_char(name);
        if (limit - out < next - name)
            break;
        while (name < next)
            *out++ = *name++;
    }
    return out;
}

static const char *switch_text(unsigned enabled, int cjk)
{
    if (cjk)
        return enabled ? "开启" : "关闭";
    return enabled ? "ON" : "OFF";
}

static void pill(const Draw *d, int x, int y, int w, int h, uint32_t color)
{
    int t = d->scale;
    /* Disjoint strips keep alpha uniform across the rounded pill. */
    fill(d, x + 3 * t, y, w - 6 * t, t, color);
    fill(d, x + t, y + t, w - 2 * t, 2 * t, color);
    fill(d, x, y + 3 * t, w, h - 6 * t, color);
    fill(d, x + t, y + h - 3 * t, w - 2 * t, 2 * t, color);
    fill(d, x + 3 * t, y + h - t, w - 6 * t, t, color);
}

static void render_bar(const UiState *s, const Draw *d, int w, int h)
{
    int scale = d->scale;
    BarLayout bar;
    bar_layout(&bar, w, h, scale);
    int active = s->active_layer;
    int strength = s->layers[active].strength;
    unsigned selected = s->layers[active].lut_index;
    unsigned count = s->lut_count;
    unsigned scroll = s->list_scroll;
    if (count <= (unsigned)bar.list_rows)
        scroll = 0;
    else if (scroll > count - (unsigned)bar.list_rows)
        scroll = count - (unsigned)bar.list_rows;

    int line = 16 * scale;
    int tab_text_y = bar.tab_y + (bar.tab_h - line) / 2;
    int list_text_off = (bar.list_row_h - line) / 2;
    int has_scroll = count > (unsigned)bar.list_rows;
    int list_right = bar.card_x + bar.card_w - (has_scroll ? 10 * scale : 6 * scale);
    int list_left = bar.card_x + 6 * scale;
    int list_w = list_right - list_left;

    int level = bar.track_w * strength / 100;
    int thumb_w = 8 * scale;
    int thumb_h = 18 * scale;
    int thumb_x = bar.track_x + level - thumb_w / 2;
    if (thumb_x < bar.track_x)
        thumb_x = bar.track_x;
    if (thumb_x + thumb_w > bar.track_x + bar.track_w)
        thumb_x = bar.track_x + bar.track_w - thumb_w;
    int thumb_y = bar.bar_y + (bar.bar_h - thumb_h) / 2;
    int bar_text_y = bar.bar_y + (bar.bar_h - line) / 2;

    int sb_x = bar.card_x + bar.card_w - 6 * scale;
    int sb_y = bar.list_y + 2 * scale;
    int sb_h = bar.list_rows * bar.list_row_h - 4 * scale;
    int sb_thumb_h = 0, sb_thumb_y = sb_y;
    if (has_scroll && sb_h > 0) {
        sb_thumb_h = sb_h * bar.list_rows / (int)count;
        if (sb_thumb_h < 10 * scale)
            sb_thumb_h = 10 * scale;
        sb_thumb_y = sb_y + (sb_h - sb_thumb_h) * (int)scroll / (int)(count - (unsigned)bar.list_rows);
    }

    /* 1. Translucent dark glass backdrops (left LUT card + bottom percentage bar) */
    fill(d, bar.card_x, bar.card_y, bar.card_w, bar.card_h, BAR_GLASS);
    fill(d, bar.bar_x, bar.bar_y, bar.bar_w, bar.bar_h, BAR_GLASS);

    /* 2. Inactive layer pills & slider/scrollbar tracks */
    for (int layer = 0; layer < UI_LAYER_COUNT; layer++) {
        if (layer != active)
            pill(d, bar_pill_x(&bar, layer, scale), bar.tab_y, bar.pill_w, bar.tab_h, BAR_PILL);
    }
    fill(d, bar.track_x, bar.track_y, bar.track_w, bar.track_h, BAR_TRACK);
    if (has_scroll) {
        if (sb_thumb_y > sb_y)
            fill(d, sb_x, sb_y, 2 * scale, sb_thumb_y - sb_y, BAR_TRACK);
        if (sb_thumb_y + sb_thumb_h < sb_y + sb_h)
            fill(d, sb_x, sb_thumb_y + sb_thumb_h, 2 * scale,
                 sb_y + sb_h - (sb_thumb_y + sb_thumb_h), BAR_TRACK);
    }

    /* 3. Divider & selected LUT row highlight */
    fill(d, bar.card_x + 6 * scale, bar.list_y - 3 * scale,
         bar.card_w - 12 * scale, 1, MENU_HEADER_EDGE);
    int sel_row = (count > 0 && selected >= scroll && selected < scroll + (unsigned)bar.list_rows)
                      ? (int)(selected - scroll) : -1;
    if (sel_row >= 0) {
        fill(d, list_left, bar.list_y + sel_row * bar.list_row_h,
             list_w, bar.list_row_h - 2, BAR_FOCUS);
    }

    /* 4. Amber accents (card/bar top edges, active layer pill, active LUT bar, slider fill) */
    fill(d, bar.card_x, bar.card_y, bar.card_w, 2, BAR_AMBER);
    fill(d, bar.bar_x, bar.bar_y, bar.bar_w, 2, BAR_AMBER);
    int active_x = bar_pill_x(&bar, active, scale);
    pill(d, active_x, bar.tab_y, bar.pill_w, bar.tab_h, BAR_AMBER);
    for (int layer = 0; layer < UI_LAYER_COUNT; layer++) {
        if (layer != active && s->layers[layer].strength) {
            fill(d, bar_pill_x(&bar, layer, scale) + 3 * scale,
                 bar.tab_y + bar.tab_h - scale, bar.pill_w - 6 * scale, scale, BAR_AMBER);
        }
    }
    if (sel_row >= 0) {
        fill(d, list_left, bar.list_y + sel_row * bar.list_row_h,
             3 * scale, bar.list_row_h - 2, BAR_AMBER);
    }
    if (level > 0)
        fill(d, bar.track_x, bar.track_y, level, bar.track_h, BAR_AMBER);
    if (has_scroll && sb_thumb_h > 0)
        fill(d, sb_x, sb_thumb_y, 2 * scale, sb_thumb_h, BAR_AMBER);

    /* 5. Crisp white slider thumb */
    fill(d, thumb_x, thumb_y, thumb_w, thumb_h, MENU_WHITE);

    /* 6. Text: Row 1 = LUT1 / LUT2 / LUT3 */
    for (int layer = 0; layer < UI_LAYER_COUNT; layer++) {
        char tag[] = {'L', 'U', 'T', (char)('1' + layer), '\0'};
        int px = bar_pill_x(&bar, layer, scale);
        uint32_t ink = (layer == active) ? MENU_DARK_INK : MENU_WHITE;
        label(d, px + (bar.pill_w - text_width(d, tag)) / 2, tab_text_y, tag, ink);
    }

    /* 7. Text: Scrollable LUT list inside left card */
    int name_x = list_left + 8 * scale;
    int name_room = list_right - name_x - 4 * scale;
    if (count == 0) {
        label(d, name_x, bar.list_y + list_text_off, "NO LUT", MENU_VALUE);
    } else {
        for (int r = 0; r < bar.list_rows; r++) {
            unsigned idx = scroll + (unsigned)r;
            if (idx >= count)
                break;
            const char *raw = s->lut_names[idx];
            if (!raw || !*raw)
                raw = "UNNAMED LUT";
            char row_buf[LUT_VALUE_BYTES];
            char *p = row_buf;
            char *lim = row_buf + sizeof(row_buf) - 4;
            unsigned num = idx + 1u;
            if (num < 10u) {
                *p++ = '0';
                *p++ = (char)('0' + num);
            } else {
                char numbuf[6];
                const char *dig = decimal(numbuf + sizeof(numbuf), num);
                while (*dig && p < lim)
                    *p++ = *dig++;
            }
            *p++ = ' ';
            while (*raw && p < lim) {
                const char *nxt = next_char(raw);
                if (lim - p < nxt - raw)
                    break;
                while (raw < nxt)
                    *p++ = *raw++;
            }
            *p = '\0';
            /* Trim UTF-8 cleanly to fit inside the left card without overflowing */
            while (p > row_buf && text_width(d, row_buf) > name_room) {
                p--;
                while (p > row_buf && ((unsigned char)*p & 0xc0u) == 0x80u)
                    p--;
                *p = '\0';
            }
            uint32_t col = (idx == selected) ? MENU_WHITE : MENU_VALUE;
            label(d, name_x, bar.list_y + r * bar.list_row_h + list_text_off, row_buf, col);
        }
    }

    /* 8. Text: Bottom percentage bar (active layer tag on left, 1% readout on right) */
    char cur_tag[] = {'L', 'U', 'T', (char)('1' + active), '\0'};
    label(d, bar.bar_x + 12 * scale, bar_text_y, cur_tag, MENU_AMBER);

    char percentage[5];
    const char *number = percent(percentage, (unsigned)strength);
    label(d, bar.bar_x + bar.bar_w - 12 * scale - text_width(d, number),
          bar_text_y, number, MENU_WHITE);
}

static const char *const tab_labels[][2] = {
    {"LUT", "LUT"}, {"VIDEO", "视频"}, {"SYS", "系统"}
};

static const char *const lut_labels[LUT_ROWS][2] = {
    [LUT_L1_LUT]      = {"LUT1",          "LUT1 滤镜"},
    [LUT_L1_STRENGTH] = {"LUT1 STRENGTH", "LUT1 强度"},
    [LUT_L2_LUT]      = {"LUT2",          "LUT2 滤镜"},
    [LUT_L2_STRENGTH] = {"LUT2 STRENGTH", "LUT2 强度"},
    [LUT_L3_LUT]      = {"LUT3",          "LUT3 滤镜"},
    [LUT_L3_STRENGTH] = {"LUT3 STRENGTH", "LUT3 强度"},
    [LUT_JPEG]        = {"JPEG BAKE",     "启用直出LUT"},
    [LUT_PB_BYPASS]   = {"PB BYPASS",     "回放自动旁路"},
    [LUT_DITHER]      = {"DITHER",        "抖动降噪"},
    [LUT_RESCAN]      = {"RESCAN SD",     "扫描SD卡LUT"},
    [LUT_SAVE]        = {"SAVE CONFIG",   "保存配置"}
};

static const char *const sys_labels[][2] = {
    {"BAKED JPEGS", "已烧录张数"}, {"UNINSTALL", "安全卸载"}
#ifdef S1_FLASH_PANEL
    ,{"NEXT MODE", "NEXT MODE"}, {"TRACE", "TRACE"},
    {"KEY-JPG TK", "KEY-JPG TK"}, {"GAPS TK", "GAPS TK"}
#endif
};

static char *panel_value(const UiState *s, int row, char value[LUT_VALUE_BYTES])
{
    int cjk = s->use_cjk != 0;
    const char *text = " ";
    if (s->tab == UI_TAB_VIDEO) {
        text = switch_text(s->video_unlimited, cjk);
    } else if (s->tab == UI_TAB_SYS) {
#ifdef S1_FLASH_PANEL
        if (row >= 2)
            return ft_panel_text((unsigned)row - 2u, value);
#endif
        if (row == 0)
            text = decimal(value + 11, s->baked_jpegs);
        else if (s->uninstall_armed)
            text = cjk ? "再次按SET确认" : "CONFIRM?";
    } else {
        switch (row) {
        case LUT_L1_LUT:
        case LUT_L2_LUT:
        case LUT_L3_LUT:
            return lut_value_for_layer(s, (unsigned)row / 2u, value,
                                       value + LUT_VALUE_BYTES - CHEVRON_BYTES);
        case LUT_L1_STRENGTH:
        case LUT_L2_STRENGTH:
        case LUT_L3_STRENGTH:
            text = percent(value, s->layers[(unsigned)row / 2u].strength);
            break;
        case LUT_JPEG:
            text = switch_text(s->jpeg_enabled, cjk);
            break;
        case LUT_PB_BYPASS:
            text = switch_text(s->pb_bypass, cjk);
            break;
        case LUT_DITHER:
            text = switch_text(s->dither_enabled, cjk);
            break;
        }
    }
    char *out = value;
    while (*text)
        *out++ = *text++;
    return out;
}

static void render_panel(const UiState *s, const Draw *d, int w, int h)
{
    PanelLayout panel;
    panel_layout(&panel, s, w, h);
    int scale = d->scale;
    int line = 16 * scale;
    int pad = 16 * scale;
    int rail = panel.rail;
    int row_h = panel.row_h;
    int count = row_counts[s->tab];
    int page = panel.page;
    int pages = panel.pages;
    int first_row = page * PANEL_PAGE_ROWS;
    int rows = count - first_row;
    if (rows > PANEL_PAGE_ROWS)
        rows = PANEL_PAGE_ROWS;
    int focus_row = s->focus - first_row;
    int row_y = PANEL_HEADER + focus_row * row_h;
    int rail_y = PANEL_HEADER + s->tab * row_h;
    int cjk = s->use_cjk != 0;
    int list_right = panel.list_right;
    int label_x = rail + pad;
    int value_right = list_right - pad;
    int text_offset = (row_h - line) / 2;
    char indicator[] = {(char)('1' + page), '/', (char)('0' + pages), '\0'};

    fill(d, 0, 0, w, h, MENU_BLACK);
    fill(d, 0, PANEL_HEADER - 1, w, 1, MENU_HEADER_EDGE);
    int thumb_h = 0;
    int thumb_y = 0;
    if (pages > 1) {
        int track = row_h * PANEL_PAGE_ROWS - 8;
        int y = PANEL_HEADER + 4;
        thumb_h = track * PANEL_PAGE_ROWS / count;
        thumb_y = y + (track - thumb_h) * page / (pages - 1);
        /* The thumb is opaque, so fill only the exposed track. */
        if (thumb_y > y)
            fill(d, w - 4, y, 2, thumb_y - y, MENU_HEADER_EDGE);
        if (thumb_y + thumb_h < y + track)
            fill(d, w - 4, thumb_y + thumb_h, 2, y + track - thumb_y - thumb_h,
                 MENU_HEADER_EDGE);
    }
    for (int i = 0; i < rows; i++) {
        if (i != focus_row)
            fill(d, rail, PANEL_HEADER + (i + 1) * row_h - 1, list_right - rail,
                 1, MENU_ROW_EDGE);
    }
    if (s->panel_level)
        fill(d, 4, rail_y, rail - 4, row_h, MENU_RAIL_ACTIVE);
    else if (focus_row < rows)
        fill(d, rail, row_y, list_right - rail, row_h, MENU_ROW_INACTIVE);

    fill(d, pad, 12, 4, 32, MENU_AMBER);
    fill(d, 0, rail_y, s->panel_level ? 4 : rail, row_h, MENU_AMBER);
    if (s->panel_level && focus_row < rows)
        fill(d, rail, row_y, list_right - rail, row_h, MENU_AMBER);
    if (thumb_h)
        fill(d, w - 4, thumb_y, 2, thumb_h, MENU_AMBER);

    Draw title = {d->ops, d->ctx, 2};
    label(&title, pad + 14, (PANEL_HEADER - 32) / 2, "Lumix S1 Mod", MENU_WHITE);
    label(d, w - pad - text_width(d, indicator), (PANEL_HEADER - line) / 2, indicator, MENU_VALUE);

    for (int tab = 0; tab < PANEL_TABS; tab++) {
        int active = (int)s->tab == tab;
        uint32_t ink = active ? (s->panel_level ? MENU_WHITE : MENU_DARK_INK) : MENU_RAIL_INK;
        label(d, pad, PANEL_HEADER + tab * row_h + text_offset, tab_labels[tab][cjk], ink);
    }

    uint32_t ink = s->panel_level ? MENU_DARK_INK : MENU_WHITE;
    for (int i = 0; i < rows; i++) {
        char value[LUT_VALUE_BYTES];
        int row = first_row + i;
        int text_y = PANEL_HEADER + i * row_h + text_offset;
        int focused = i == focus_row;
        const char *name = s->tab == UI_TAB_LUT ? lut_labels[row][cjk] :
                           s->tab == UI_TAB_SYS ? sys_labels[row][cjk] :
                           cjk ? "录制不限时" : "REC UNLIMIT";
        label(d, label_x, text_y, name, focused ? ink : MENU_LABEL);
        char *end = panel_value(s, row, value);
        int room = value_right - label_x - text_width(d, name) - 12 * scale;
        int width = fit_value(d, value, value, end, room);
        if (width <= room)
            label(d, value_right - width, text_y, value, focused ? ink : MENU_VALUE);
    }
}

void s1_ui_render(const UiState *s, const UiGfxOps *ops, void *ctx, int w, int h)
{
    if (s->mode == UI_MODE_HIDDEN || !ops || !ops->fill_rect || !valid_canvas(w, h))
        return;
    Draw d = {ops, ctx, text_scale(w, h)};
    if (s->mode == UI_MODE_BAR)
        render_bar(s, &d, w, h);
    else
        render_panel(s, &d, w, h);
}
