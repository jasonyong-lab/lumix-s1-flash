#include "mc892_rt_plugin.h"

MC892_RT_PLUGIN(MC892_CAP_HUD);

enum { BAR_X = 16, BAR_Y = 16, BAR_WIDTH = 544, BAR_HEIGHT = 30 };
enum { GUIDE_PIXELS = 4 * (36 * 2 + 2 * 34), HUD_PIXELS = BAR_WIDTH * BAR_HEIGHT + GUIDE_PIXELS };
#define HUD_ACTIVE UINT32_C(0x31445548)
#define RGBA(r, g, b) (UINT32_C(0xff000000) | ((b) << 16) | ((g) << 8) | (r))

struct hud_state {
    uint32_t active;
    uint32_t prior[HUD_PIXELS];
};

struct rect { uint16_t x, y, width, height; };

/* Rectangles are disjoint, so every visible pixel has one saved value. */
static const struct rect guides[] = {
    {48, 76, 36, 2}, {48, 78, 2, 34},
    {940, 76, 36, 2}, {974, 78, 2, 34},
    {48, 604, 36, 2}, {48, 570, 2, 34},
    {940, 604, 36, 2}, {974, 570, 2, 34},
};

/* Five columns, bit 0 at the top. Only the HUD alphabet is needed. */
static const uint8_t digits[16][5] = {
    {0x3e,0x41,0x41,0x41,0x3e}, {0,0x42,0x7f,0x40,0},
    {0x62,0x51,0x49,0x49,0x46}, {0x22,0x41,0x49,0x49,0x36},
    {0x18,0x14,0x12,0x7f,0x10}, {0x2f,0x49,0x49,0x49,0x31},
    {0x3e,0x49,0x49,0x49,0x32}, {1,0x71,9,5,3},
    {0x36,0x49,0x49,0x49,0x36}, {0x26,0x49,0x49,0x49,0x3e},
    {0x7e,0x09,0x09,0x09,0x7e}, {0x7f,0x49,0x49,0x49,0x36},
    {0x3e,0x41,0x41,0x41,0x22}, {0x7f,0x41,0x41,0x22,0x1c},
    {0x7f,0x49,0x49,0x49,0x41}, {0x7f,9,9,9,1},
};

static const uint8_t letters[26][5] = {
    ['I'-'A'] = {0,0x41,0x7f,0x41,0}, ['K'-'A'] = {0x7f,8,0x14,0x22,0x41},
    ['M'-'A'] = {0x7f,2,0x0c,2,0x7f}, ['O'-'A'] = {0x3e,0x41,0x41,0x41,0x3e},
    ['R'-'A'] = {0x7f,9,0x19,0x29,0x46}, ['T'-'A'] = {1,1,0x7f,1,1},
    ['Y'-'A'] = {1,2,0x7c,2,1},
};

static uint32_t tint(uint32_t flags)
{
    return (flags & 0xffu) == 0x0fu ? RGBA(76, 235, 166) : RGBA(53, 212, 250);
}

static uint32_t paint_rect(const struct mc892_rt_context *ctx, const struct rect *r,
                           uint32_t *saved, uint32_t color, int restore)
{
    uint32_t count = 0;
    for (uint32_t dy = 0; dy < r->height; ++dy) {
        volatile uint32_t *pixel = mc892_rt_pixel(ctx, r->x, r->y + dy);
        for (uint32_t dx = 0; dx < r->width; ++dx) {
            if (restore) {
                pixel[dx] = saved[count];
            } else {
                saved[count] = pixel[dx];
                pixel[dx] = color;
            }
            ++count;
        }
    }
    return count;
}

static void text(const struct mc892_rt_context *ctx, uint32_t *x, const char *s, uint32_t color)
{
    for (; *s && *x + 10u < BAR_X + BAR_WIDTH; ++s, *x += 12u) {
        if (*s == ' ') {
            continue;
        }
        const uint8_t *glyph = *s <= '9' ? digits[*s - '0'] :
            *s <= 'F' ? digits[*s - 'A' + 10] : letters[*s - 'A'];
        for (uint32_t y = 0; y < 7u; ++y) {
            volatile uint32_t *row = mc892_rt_pixel(ctx, *x, BAR_Y + 8u + 2u * y);
            for (uint32_t i = 0; i < 5u; ++i) {
                if (glyph[i] & (1u << y)) {
                    row[2u * i] = row[2u * i + 1u] = color;
                    row[MC892_RT_STRIDE / 4u + 2u * i] =
                        row[MC892_RT_STRIDE / 4u + 2u * i + 1u] = color;
                }
            }
        }
    }
}

static void number(const struct mc892_rt_context *ctx, uint32_t *x, uint32_t value,
                   uint32_t base, uint32_t places, uint32_t color)
{
    char buf[9];
    buf[places] = '\0';
    while (places) {
        uint32_t digit = value % base;
        buf[--places] = (char)(digit < 10u ? '0' + digit : 'A' + digit - 10u);
        value /= base;
    }
    text(ctx, x, buf, color);
}

uint32_t mc892_plugin_entry(const struct mc892_rt_context *ctx, struct mc892_rt_result *result)
{
    mc892_rt_begin(result);
    if (!mc892_rt_frame_valid(ctx) || !ctx->state || (ctx->state & 3u) ||
        ctx->state_size < sizeof(struct hud_state) || ctx->state > UINT32_MAX - ctx->state_size ||
        ctx->flags < MC892_RT_HUD_DRAW || ctx->flags > MC892_RT_HUD_TOGGLE) {
        return mc892_rt_finish(result, MC892_RT_BAD_CONTEXT);
    }
    struct hud_state *state = (struct hud_state *)(uintptr_t)ctx->state;
    int active = state->active == HUD_ACTIVE;
    int restore = ctx->flags == MC892_RT_HUD_RESTORE || (ctx->flags == MC892_RT_HUD_TOGGLE && active);
    if (state->active && !active) {
        return mc892_rt_finish(result, MC892_RT_BAD_CONTEXT);
    }

    uint32_t tick = mc892_rt_tick();
    uint32_t mode = mc892_rt_read_word(MC892_RT_MODE_STATE);
    uint32_t flags = mc892_rt_read_word(MC892_RT_MODE_FLAGS);
    uint32_t live = 0, ready = 0, non_dormant = 0;
    for (uint32_t slot = 0; slot < MC892_TCB_COUNT; ++slot) {
        const volatile uint32_t *tcb = mc892_rt_tcb(slot);
        if (tcb) {
            uint32_t vendor = tcb[59];
            ++live;
            ready += tcb[12] == 0;
            non_dormant += vendor != 0 && vendor != 16;
        }
    }
    mc892_rt_emit(result, MC892_RT_TASKS, tick, live, ready, non_dormant);
    mc892_rt_emit(result, MC892_RT_MODE, mode, flags, MC892_TCB_COUNT, 0);

    uint32_t written = 0;
    if (active != !restore) {
        const struct rect bar = {BAR_X, BAR_Y, BAR_WIDTH, BAR_HEIGHT};
        uint32_t accent = tint(flags);
        written += paint_rect(ctx, &bar, state->prior, RGBA(13, 27, 38), restore);
        for (uint32_t i = 0; i < sizeof(guides) / sizeof(*guides); ++i) {
            written += paint_rect(ctx, &guides[i], state->prior + written, accent, restore);
        }
        if (!restore) {
            uint32_t x = BAR_X + 12u;
            text(ctx, &x, "TICK ", accent);
            number(ctx, &x, tick, 16u, 8u, RGBA(235, 247, 255));
            text(ctx, &x, "  TCB ", accent);
            number(ctx, &x, live, 10u, 3u, RGBA(235, 247, 255));
            text(ctx, &x, "  RDY ", accent);
            number(ctx, &x, ready, 10u, 3u, RGBA(235, 247, 255));
            text(ctx, &x, "  MODE ", accent);
            number(ctx, &x, mode, 16u, 4u, RGBA(235, 247, 255));
            for (uint32_t i = 0; i < 4u; ++i) {
                volatile uint32_t *pixel = mc892_rt_pixel(ctx, BAR_X + BAR_WIDTH - 8u, BAR_Y + 3u + 6u * i);
                uint32_t mark = flags & (1u << i) ? accent : RGBA(65, 82, 95);
                for (uint32_t y = 0; y < 4; ++y) {
                    for (uint32_t col = 0; col < 4; ++col) {
                        pixel[y * MC892_RT_STRIDE / 4u + col] = mark;
                    }
                }
            }
        }
        state->active = restore ? 0 : HUD_ACTIVE;
    }
    mc892_rt_emit(result, MC892_RT_HUD, state->active == HUD_ACTIVE, written,
                  ctx->width, ctx->height);
    return mc892_rt_finish(result, MC892_RT_OK);
}
