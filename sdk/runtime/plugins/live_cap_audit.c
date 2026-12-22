#include "mc892_rt_plugin.h"

MC892_RT_PLUGIN(MC892_CAP_LUT | MC892_CAP_VIDEO);

enum {
    AUDIT_VIDEO = 12, AUDIT_GATE = 13, AUDIT_FALLBACK = 14,
    AUDIT_DURATION = 15, AUDIT_DURATION_CONTEXT = 16, AUDIT_THERMAL = 17,
    AUDIT_LUT = 18, AUDIT_LUT_SLOT = 19, AUDIT_LUT_BANK = 20,
    AUDIT_SWAP = 21, AUDIT_SCANOUT = 22
};

/* V2.40 entries from hooks_v24.json. The loader checks their live mappings. */
struct video_row {
    uint16_t qid, format_id;
    uint32_t case_offset, ui_va, format_offset, selector0, selector1, profile0, profile1;
};

static const struct video_row all_i[] = {
#include "v240_video_rows.inc"
};
static const uint32_t templates[] = {0xc405f8, 0xc4066e, 0xc4072c, 0xc40964};
static const uint32_t template_lengths[] = {29, 47, 9, 18};
static const uint16_t lut_bank_counts[] = {125, 100, 100, 80, 100, 80, 80, 64};
_Static_assert(sizeof(all_i) / sizeof(*all_i) == 18, "V2.40 400M rows");

static uint16_t half(uint32_t va)
{
    return *(const volatile uint16_t *)(uintptr_t)va;
}

static uint8_t byte(uint32_t va)
{
    return *(const volatile uint8_t *)(uintptr_t)va;
}

static void audit_video(struct mc892_rt_result *result)
{
    uint32_t clock = mc892_rt_read_word(0x026d934c);
    uint32_t variant = byte(0x02904609);
    uint32_t selected = (clock == 1 || clock == 2) ? clock : variant == 1 ? 3 : 0;
    uint32_t template = templates[selected], length = template_lengths[selected], hits = 0;
    uint32_t matched = 0;
    for (uint32_t i = 0; i < sizeof(all_i) / sizeof(*all_i); ++i) {
        uint32_t qid = all_i[i].qid, row = all_i[i].ui_va;
        matched += mc892_rt_read_word(row) == qid && mc892_rt_read_word(row + 20) == 400;
        for (uint32_t j = 0; j < length; ++j) {
            if (half(template + 2 * j) == qid) {
                ++hits;
                break;
            }
        }
    }
    mc892_rt_emit(result, AUDIT_VIDEO, matched, sizeof(all_i) / sizeof(*all_i),
                  half(0x0015fd5a), half(0x02904686));
    mc892_rt_emit(result, AUDIT_GATE, clock, byte(0x02900380), byte(0x02900778), variant);
    mc892_rt_emit(result, AUDIT_FALLBACK, byte(0x02904685), byte(0x029041d4),
                  byte(0x029039f4), hits);
}

static void audit_duration(struct mc892_rt_result *result)
{
    mc892_rt_emit(result, AUDIT_DURATION, mc892_rt_read_word(0x049e25e8),
                  mc892_rt_read_word(0x049e25e4), mc892_rt_read_word(0x049e25e0),
                  mc892_rt_read_word(0x049e25bc));
    mc892_rt_emit(result, AUDIT_DURATION_CONTEXT, mc892_rt_read_word(0x049e25b8),
                  mc892_rt_read_word(0x049e2804), half(0x028d9ab4), half(0x00165c26));
    /* Sample the independent NOTIFY_OVERHEAT property; do not call the stop path. */
    uint32_t property = 0x00c3ae30;
    uint32_t check = 2166136261u;
    for (uint32_t i = 0; i < 12; ++i) {
        check = (check ^ byte(property + i)) * 16777619u;
    }
    mc892_rt_emit(result, AUDIT_THERMAL, property, check, 12, 0);
}

static void audit_lut(struct mc892_rt_result *result)
{
    uint32_t points = 0;
    for (uint32_t i = 0; i < 4; ++i) {
        uint32_t va = mc892_rt_read_word(0x026ce100 + i * 4);
        uint32_t verified_va = 0x00166c00 + i * 0xc00;
        /* Slot pointers may be stale or corrupt; only dereference the fixed stock spans. */
        uint32_t header = va == verified_va ? mc892_rt_read_word(verified_va) : 0;
        mc892_rt_emit(result, AUDIT_LUT_SLOT, i + 1, va, header,
                      va == verified_va ? 1u + (header == 0x0001beef) : 0u);
    }
    for (uint32_t i = 0; i < 8; ++i) {
        uint32_t va = 0x02823434 + i * 8;
        uint32_t count = half(va);
        points += count;
        mc892_rt_emit(result, AUDIT_LUT_BANK, i, count, mc892_rt_read_word(va + 4),
                      lut_bank_counts[i]);
    }
    mc892_rt_emit(result, AUDIT_LUT, (uint32_t)(uintptr_t)mc892_rt_avio_reader(),
                  half(0x0015a00a), mc892_rt_read_word(0x026e9af8), points);
}

uint32_t mc892_plugin_entry(const struct mc892_rt_context *ctx, struct mc892_rt_result *result)
{
    mc892_rt_begin(result);
    if (!mc892_rt_context_valid(ctx) || ctx->flags) {
        return mc892_rt_finish(result, MC892_RT_BAD_CONTEXT);
    }
    audit_video(result);
    audit_duration(result);
    audit_lut(result);
    mc892_rt_emit(result, AUDIT_SWAP, mc892_rt_read_word(0x04795db8),
                  mc892_rt_read_word(0x04816160), mc892_rt_read_word(0x0481616c),
                  mc892_rt_read_word(0x02c85510));
    mc892_rt_emit(result, AUDIT_SCANOUT, mc892_rt_read_word(0x02c6b478),
                  mc892_rt_read_word(0x02c6b46c), (uint32_t)(uintptr_t)mc892_rt_egl_swap_buffers(),
                  0x003d2f4f);
    return mc892_rt_finish(result, MC892_RT_OK);
}
