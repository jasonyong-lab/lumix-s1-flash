#include "mc892_rt_plugin.h"

MC892_RT_PLUGIN(MC892_CAP_LUT | MC892_CAP_VIDEO);

#define PROGRAM UINT32_C(0x00130000)
#define QUALITY_JUMPS UINT32_C(0x004a47cc)
#define LUT_SLOT_TABLE UINT32_C(0x026ce0fc)
#define ALL_I_BPS UINT32_C(400000000)

struct video_row {
    uint16_t qid, format_id;
    uint32_t case_offset, ui_va, format_offset, selector0, selector1, profile0, profile1;
};

static const struct video_row all_i[] = {
#include "v240_video_rows.inc"
};

_Static_assert(sizeof(all_i) / sizeof(*all_i) == 18, "V2.40 400M QID count");

static const volatile uint32_t *program_words(uint32_t offset)
{
    return (const volatile uint32_t *)(uintptr_t)(PROGRAM + offset);
}

static uint32_t h264_all_i(uint32_t offset)
{
    const volatile uint32_t *p = program_words(offset);
    return p[4] == 2u && p[6] == ALL_I_BPS;
}

static uint32_t probe_video(struct mc892_rt_result *result)
{
    uint32_t matched = 0;
    const volatile uint32_t *dispatch = program_words(QUALITY_JUMPS);
    for (uint32_t i = 0; i < sizeof(all_i) / sizeof(*all_i); ++i) {
        const struct video_row *row = &all_i[i];
        const volatile uint32_t *ui = (const volatile uint32_t *)(uintptr_t)row->ui_va;
        const volatile uint32_t *fmt = program_words(row->format_offset);
        uint32_t fmt_id = fmt[0], bps = fmt[6];
        uint32_t checks = 0;
        if (dispatch[row->qid] == row->case_offset - QUALITY_JUMPS) {
            checks |= 1u;
        }
        if (ui[0] == row->qid && ui[5] == 400u) {
            checks |= 2u;
        }
        if (fmt_id == row->format_id && fmt[4] == 1u && fmt[5] == 2u &&
            bps == ALL_I_BPS && fmt[7] == 1u && fmt[11] == row->selector0 && fmt[12] == row->selector1) {
            checks |= 4u;
        }
        checks |= h264_all_i(row->profile0) << 3;
        checks |= h264_all_i(row->profile1) << 4;
        matched += checks == 31u;
        mc892_rt_emit(result, MC892_RT_VIDEO_ROW, row->qid, fmt_id, bps, checks);
    }
    return matched;
}

uint32_t mc892_plugin_entry(const struct mc892_rt_context *ctx, struct mc892_rt_result *result)
{
    mc892_rt_begin(result);
    if (!mc892_rt_context_valid(ctx) || ctx->flags) {
        return mc892_rt_finish(result, MC892_RT_BAD_CONTEXT);
    }

    uint32_t entry = (uint32_t)(uintptr_t)mc892_rt_avio_reader();
    const volatile uint16_t *code = (const volatile uint16_t *)(uintptr_t)(entry & ~1u);
    uint32_t first = code[0], second = code[1];
    uint32_t parser_matches = (entry & 1u) && first == 0xe92du && second == 0x4ff0u;
    mc892_rt_emit(result, MC892_RT_AVIO, entry, first, second, parser_matches);
    const volatile uint32_t *slots = (const volatile uint32_t *)(uintptr_t)LUT_SLOT_TABLE;
    uint32_t slot0 = slots[0], slot1 = slots[1], slot2 = slots[2], slot3 = slots[3];
    mc892_rt_emit(result, MC892_RT_LUT_SLOTS, slot0, slot1, slot2, slot3);
    mc892_rt_emit(result, MC892_RT_MODE, mc892_rt_read_word(MC892_RT_MODE_STATE),
                  mc892_rt_read_word(MC892_RT_MODE_FLAGS), 0, 0);

    uint32_t matched = probe_video(result);
    uint32_t count = sizeof(all_i) / sizeof(*all_i);
    mc892_rt_emit(result, MC892_RT_VIDEO_TOTAL, matched, count, 0, 0);
    return mc892_rt_finish(result, matched == count && parser_matches ? MC892_RT_OK : MC892_RT_MISMATCH);
}
