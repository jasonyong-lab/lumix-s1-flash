#include "mc892_rt_plugin.h"

MC892_RT_PLUGIN(MC892_CAP_HUD);

/* ABI 1 extension records and flag packing are decoded by plugin_suite.py. */
enum { HUD_GUIDES = 8, HUD_STATUS = 9, HUD_LUMA = 10, HUD_BOUNDARY = 11 };
enum { BADGE_WIDTH = 204, BADGE_HEIGHT = 30, MAX_PATCHES = 9600 };
#define HUD_ACTIVE UINT32_C(0x32445548)
#define BOUNDARY_SLOT UINT32_C(0x04795db8)
#define RENDER_STATE UINT32_C(0x04816160)

struct patch {
    uint32_t index, original;
};

struct hud_state {
    uint32_t active, framebuffer, count;
    struct patch patches[MAX_PATCHES];
};

/* Worst case: a full badge, both guide lines and 64 zebra marks every 32 rows. */
_Static_assert(BADGE_WIDTH * BADGE_HEIGHT + 2 * MC892_RT_WIDTH +
               64 * ((MC892_RT_HEIGHT + 31) / 32) <= MAX_PATCHES, "HUD patch bound");
_Static_assert(sizeof(struct hud_state) <= 0x14000, "HUD scratch budget");

static volatile uint32_t *pixel(const struct mc892_rt_context *ctx, uint32_t index)
{
    return (volatile uint32_t *)(uintptr_t)(ctx->framebuffer + 4 * index);
}

static void paint(const struct mc892_rt_context *ctx, struct hud_state *state,
                  uint32_t x, uint32_t y, uint32_t color)
{
    uint32_t index = y * (MC892_RT_STRIDE / 4) + x;
    volatile uint32_t *p = pixel(ctx, index);
    uint32_t original = *p;
    if (original != color) {
        state->patches[state->count++] = (struct patch){index, original};
        *p = color;
    }
}

static const uint8_t glyphs[][7] = {
    {14,17,19,21,25,17,14}, {4,12,4,4,4,4,14}, {14,17,1,2,4,8,31},
    {30,1,1,14,1,1,30}, {2,6,10,18,31,2,2}, {31,16,16,30,1,1,30},
    {6,8,16,30,17,17,14}, {31,1,2,4,8,8,8}, {14,17,17,14,17,17,14},
    {14,17,17,15,1,2,12}, {14,17,17,31,17,17,17}, {30,17,17,30,17,17,30},
    {15,16,16,16,16,16,15}, {30,17,17,17,17,17,30}, {31,16,16,30,16,16,31},
    {31,16,16,30,16,16,16}, {17,27,21,21,17,17,17}, {31,4,4,4,4,4,4},
    {15,16,16,14,1,1,30}, {0,0,0,31,0,0,0}, {0,0,0,0,0,0,0}
};

static void hex_field(uint8_t *field, uint32_t length, uint32_t value)
{
    while (length) {
        field[--length] = value & 15u;
        value >>= 4;
    }
}

static void badge(const struct mc892_rt_context *ctx, struct hud_state *state,
                  uint32_t mode, uint32_t tick, uint32_t battery, uint32_t free_bytes)
{
    /* Two 2x-scaled rows: M <mode> T <tick>, B <ADC> S <free bytes>. */
    uint8_t lines[2][17] = {
        {16,20,0,0,0,0,20,17,20,0,0,0,0,0,0,0,0},
        {11,20,19,19,19,20,18,20,19,19,19,19,19,20,20,20,20}
    };
    hex_field(&lines[0][2], 4, mode);
    hex_field(&lines[0][9], 8, tick);
    if (battery != UINT32_MAX) {
        hex_field(&lines[1][2], 3, battery);
    }
    if (free_bytes != UINT32_MAX) {
        hex_field(&lines[1][8], 5, free_bytes);
    }
    for (uint32_t y = 0; y < BADGE_HEIGHT; ++y) {
        for (uint32_t x = 0; x < BADGE_WIDTH; ++x) {
            uint32_t gx = (x % 12) / 2, gy = (y % 15) / 2;
            uint8_t glyph = lines[y / 15][x / 12];
            uint32_t ink = gx < 5 && gy < 7 && (glyphs[glyph][gy] & (16u >> gx));
            paint(ctx, state, x + 8, y + 8, ink ? 0xffe9ffec : 0xff252319);
        }
    }
}

uint32_t mc892_plugin_entry(const struct mc892_rt_context *ctx, struct mc892_rt_result *result)
{
    mc892_rt_begin(result);
    if (!mc892_rt_frame_valid(ctx) || !ctx->state || (ctx->state & 3u) ||
        ctx->state_size < sizeof(struct hud_state) || (ctx->flags >> 24) ||
        ((ctx->flags >> 2) & 3u) == 3u || !(ctx->flags & 3u)) {
        return mc892_rt_finish(result, MC892_RT_BAD_CONTEXT);
    }
    struct hud_state *state = (struct hud_state *)(uintptr_t)ctx->state;
    uint32_t action = ctx->flags & 3u;
    if (action == MC892_RT_HUD_RESTORE || (action == MC892_RT_HUD_TOGGLE && state->active)) {
        if (state->active != HUD_ACTIVE || state->framebuffer != ctx->framebuffer ||
            state->count > MAX_PATCHES) {
            return mc892_rt_finish(result, MC892_RT_BAD_CONTEXT);
        }
        uint32_t count = state->count;
        for (uint32_t i = 0; i < count; ++i) {
            uint32_t index = state->patches[i].index;
            uint32_t row = index / (MC892_RT_STRIDE / 4);
            uint32_t col = index % (MC892_RT_STRIDE / 4);
            if (row >= ctx->height || col >= ctx->width) {
                return mc892_rt_finish(result, MC892_RT_BAD_CONTEXT);
            }
        }
        for (uint32_t i = count; i; --i) {
            struct patch entry = state->patches[i - 1];
            *pixel(ctx, entry.index) = entry.original;
        }
        state->active = state->count = 0;
        mc892_rt_emit(result, MC892_RT_HUD, 0, count, ctx->width, ctx->height);
        return mc892_rt_finish(result, MC892_RT_OK);
    }
    if (state->active || state->count) {
        return mc892_rt_finish(result, MC892_RT_BAD_CONTEXT);
    }
    state->framebuffer = ctx->framebuffer;
    uint32_t ratio = (ctx->flags >> 2) & 3u;
    uint32_t num = ratio == 0 ? 239 : ratio == 1 ? 16 : 4;
    uint32_t den = ratio == 0 ? 100 : ratio == 1 ? 9 : 3;
    uint32_t w = MC892_RT_WIDTH, h = MC892_RT_HEIGHT;
    if (w * den < h * num) {
        h = w * den / num;
    } else {
        w = h * num / den;
    }
    uint32_t left = (MC892_RT_WIDTH - w) / 2, top = (MC892_RT_HEIGHT - h) / 2;
    uint32_t sum = 0, count = 0, bright = 0, marks = 0;
    uint32_t threshold = (ctx->flags >> 5) & 255u;
    if (ctx->flags & 16u) {
        /* Sample the original composited RGBA, independent of its alpha. */
        for (uint32_t y = 0; y < ctx->height; y += 8) {
            for (uint32_t x = 0; x < ctx->width; x += 8) {
                uint32_t rgba = *pixel(ctx, y * (MC892_RT_STRIDE / 4) + x);
                uint32_t luma = (54 * (rgba & 255u) + 183 * ((rgba >> 8) & 255u) +
                                 19 * ((rgba >> 16) & 255u) + 128) >> 8;
                sum += luma;
                ++count;
                if (luma >= threshold) {
                    ++bright;
                    if ((y & 31u) == 0 && ((x + y) & 8u) == 0) {
                        paint(ctx, state, x, y, 0xff00dfff);
                        ++marks;
                    }
                }
            }
        }
    }
    for (uint32_t x = left; x < left + w && top; ++x) {
        paint(ctx, state, x, top, 0xffecf5ff);
        paint(ctx, state, x, top + h - 1, 0xffecf5ff);
    }
    for (uint32_t y = top; y < top + h && left; ++y) {
        paint(ctx, state, left, y, 0xffecf5ff);
        paint(ctx, state, left + w - 1, y, 0xffecf5ff);
    }

    uint32_t free_bytes = UINT32_MAX;
    const volatile uint32_t *task = mc892_rt_tcb(238); /* uiTSK239 pre-swap path */
    if (task) {
        uint32_t sp = task[2], low = task[3], top_inclusive = task[4], size = task[5];
        if (low && size && size <= 0x20000 && low + size > low &&
            low + size - 1 == top_inclusive && low <= sp && sp <= low + size) {
            free_bytes = sp - low;
        }
    }
    uint32_t mode = mc892_rt_read_word(MC892_RT_MODE_STATE), tick = mc892_rt_tick();
    uint32_t battery = ctx->flags & (1u << 13) ? (ctx->flags >> 14) & 1023u : UINT32_MAX;
    badge(ctx, state, mode, tick, battery, free_bytes);
    state->active = HUD_ACTIVE;
    mc892_rt_emit(result, MC892_RT_HUD, 1, state->count, ctx->width, ctx->height);
    mc892_rt_emit(result, HUD_GUIDES, left, top, w, h);
    mc892_rt_emit(result, HUD_STATUS, mode, tick, battery, free_bytes);
    mc892_rt_emit(result, HUD_LUMA, count, sum, bright, marks);
    mc892_rt_emit(result, HUD_BOUNDARY, mc892_rt_read_word(BOUNDARY_SLOT),
                  mc892_rt_read_word(RENDER_STATE), mc892_rt_read_word(RENDER_STATE + 12),
                  ctx->framebuffer);
    return mc892_rt_finish(result, MC892_RT_OK);
}
