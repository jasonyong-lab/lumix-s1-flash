#ifndef MC892_RT_PLUGIN_H
#define MC892_RT_PLUGIN_H

#include "../include/mc892_sdk.h"

#define MC892_RT_MAGIC "MC892PLG"
#define MC892_RT_ABI_VERSION 1u
#define MC892_RT_FIRMWARE_ID "MC892_V240"
#define MC892_RT_RESULT_V1 UINT32_C(0x3154524d) /* MRT1 */
#define MC892_RT_RING_CAPACITY 32u

/* Little-endian. entry_offset is relative to the header and carries bit 0. */
struct mc892_rt_header {
    char magic[8];
    uint16_t abi_version;
    uint16_t header_size;
    char firmware_id[12];
    uint32_t image_size;
    uint32_t entry_offset;
    uint32_t bss_size;
    uint32_t caps;
    uint32_t result_struct;
    uint32_t result_size;
};

enum mc892_rt_record_kind {
    MC892_RT_TASKS = 1,
    MC892_RT_MODE = 2,
    MC892_RT_HUD = 3,
    MC892_RT_AVIO = 4,
    MC892_RT_LUT_SLOTS = 5,
    MC892_RT_VIDEO_ROW = 6,
    MC892_RT_VIDEO_TOTAL = 7
};

enum mc892_rt_status {
    MC892_RT_OK = 0,
    MC892_RT_BAD_CONTEXT = 1,
    MC892_RT_MISMATCH = 2
};

enum mc892_rt_flags {
    MC892_RT_HUD_DRAW = 1u,
    MC892_RT_HUD_RESTORE = 2u,
    MC892_RT_HUD_TOGGLE = 3u
};

struct mc892_rt_record {
    uint32_t sequence;
    uint32_t kind;
    uint32_t data[4];
};

struct mc892_rt_result {
    uint32_t magic;
    uint32_t size;
    uint32_t status;
    uint32_t written;
    struct mc892_rt_record ring[MC892_RT_RING_CAPACITY];
};

struct mc892_rt_context {
    uint32_t size;
    uint32_t firmware_bcd;
    uint32_t flags;
    uint32_t framebuffer;
    uint32_t width;
    uint32_t height;
    uint32_t stride;
    uint32_t state;
    uint32_t state_size;
};

_Static_assert(sizeof(struct mc892_rt_header) == 48, "runtime header layout");
_Static_assert(sizeof(struct mc892_rt_result) == 784, "runtime result layout");
_Static_assert(sizeof(struct mc892_rt_context) == 36, "runtime context layout");

/* Each translation unit declares one capability word and one AAPCS entry. */
#define MC892_RT_PLUGIN(caps) \
    __attribute__((used, section(".mc892_caps"))) \
    const uint32_t mc892_plugin_caps = (caps)

uint32_t mc892_plugin_entry(const struct mc892_rt_context *context,
                            struct mc892_rt_result *result);

static inline int mc892_rt_context_valid(const struct mc892_rt_context *context)
{
    return context && context->size == sizeof(*context) &&
           context->firmware_bcd == MC892_FIRMWARE_VERSION_BCD;
}

static inline void mc892_rt_begin(struct mc892_rt_result *result)
{
    result->magic = 0;
    result->size = sizeof(*result);
    result->written = 0;
}

static inline void mc892_rt_emit(struct mc892_rt_result *result, uint32_t kind,
                                 uint32_t a, uint32_t b, uint32_t c, uint32_t d)
{
    uint32_t sequence = result->written;
    if (sequence == UINT32_MAX) {
        return;
    }
    struct mc892_rt_record *record = &result->ring[sequence % MC892_RT_RING_CAPACITY];
    record->sequence = sequence;
    record->kind = kind;
    record->data[0] = a;
    record->data[1] = b;
    record->data[2] = c;
    record->data[3] = d;
    result->written = sequence + 1u;
}

static inline uint32_t mc892_rt_finish(struct mc892_rt_result *result, uint32_t status)
{
    result->status = status;
    __asm__ volatile("dmb ishst" ::: "memory");
    result->magic = MC892_RT_RESULT_V1;
    return status;
}

#define MC892_RT_TCB_INDEX UINT32_C(0x02a5fbe4)
#define MC892_RT_MODE_STATE UINT32_C(0x028efc98)
#define MC892_RT_MODE_FLAGS UINT32_C(0x026d21fc)
#define MC892_RT_FB UINT32_C(0x08cbe800)
#define MC892_RT_FB_ALT UINT32_C(0x09411800)
#define MC892_RT_WIDTH 1024u
#define MC892_RT_HEIGHT 682u
#define MC892_RT_STRIDE 6400u

static inline uint32_t mc892_rt_read_word(uint32_t va)
{
    return *(const volatile uint32_t *)(uintptr_t)va;
}

static inline uint32_t mc892_rt_tick(void)
{
    return mc892_rt_read_word(MC892_TICK_VA);
}

/* Use a live slot only if all three ThreadX/MC892 identity checks agree. */
static inline const volatile uint32_t *mc892_rt_tcb(uint32_t slot)
{
    if (slot >= MC892_TCB_COUNT) {
        return 0;
    }
    uint32_t va = MC892_TCB_BASE + slot * MC892_TCB_STRIDE;
    const volatile uint32_t *tcb = (const volatile uint32_t *)(uintptr_t)va;
    return tcb[0] == UINT32_C(0x54485244) && tcb[48] == slot + 1u &&
           mc892_rt_read_word(MC892_RT_TCB_INDEX + 4u * slot) == va ? tcb : 0;
}

static inline int mc892_rt_frame_valid(const struct mc892_rt_context *context)
{
    return mc892_rt_context_valid(context) &&
           (context->framebuffer == MC892_RT_FB || context->framebuffer == MC892_RT_FB_ALT) &&
           context->width == MC892_RT_WIDTH && context->height == MC892_RT_HEIGHT &&
           context->stride == MC892_RT_STRIDE;
}

/* Callers validate the layout before drawing. The result is NULL outside it. */
static inline volatile uint32_t *mc892_rt_pixel(const struct mc892_rt_context *context,
                                                uint32_t x, uint32_t y)
{
    if (!mc892_rt_frame_valid(context) || x >= MC892_RT_WIDTH || y >= MC892_RT_HEIGHT) {
        return 0;
    }
    return (volatile uint32_t *)(uintptr_t)(context->framebuffer + y * MC892_RT_STRIDE + x * 4u);
}

/* Slots refer directly to mc892_sdk.h. The SDK test checks names and ISA bits.
 * Native calls require their firmware context. The paused probes only inspect
 * these anchors and do their own bounded RAM I/O.
 */
typedef int32_t (*mc892_rt_avio_reader_fn)(uint32_t id, uint32_t buffer_va, int32_t length);
typedef uint32_t (*mc892_rt_egl_swap_fn)(uint32_t display_va, uint32_t surface_va);

static inline mc892_rt_avio_reader_fn mc892_rt_avio_reader(void)
{
    return (mc892_rt_avio_reader_fn)(uintptr_t)mc892_abi_v24[65].thumb_pointer;
}

static inline mc892_rt_egl_swap_fn mc892_rt_egl_swap_buffers(void)
{
    return (mc892_rt_egl_swap_fn)(uintptr_t)mc892_abi_v24[41].thumb_pointer;
}

#endif
