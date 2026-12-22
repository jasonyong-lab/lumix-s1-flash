#ifndef MC892_PLUGIN_ABI_H
#define MC892_PLUGIN_ABI_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define MC892_PLUGIN_ABI_MAJOR 1u
#define MC892_PLUGIN_ABI_MINOR 0u

enum mc892_caps {
    MC892_CAP_HUD = 1u << 0,
    MC892_CAP_LUT = 1u << 1,
    MC892_CAP_PTP = 1u << 2,
    MC892_CAP_VIDEO = 1u << 3
};

enum mc892_observation {
    MC892_UNKNOWN = 0,
    MC892_OBSERVED = 1
};

enum {
    MC892_TCB_COUNT = 294,
    MC892_TCB_STRIDE = 324,
    MC892_KEY_EVENT_COUNT = 2
};

#define MC892_TICK_VA UINT32_C(0x026E9E58)
#define MC892_TCB_BASE UINT32_C(0x02A48400)

struct mc892_u32_observation {
    uint32_t status;
    uint32_t value;
};

struct mc892_task_snapshot {
    uint32_t id;
    uint32_t guest_va;
    uint32_t index_pointer;
    uint32_t record_id;
    uint32_t thread_signature;
    uint32_t live;
    uint32_t vendor_state;
    uint32_t threadx_state;
    uint32_t wait_reason;
    uint32_t priority;
    struct mc892_u32_observation running_cpu;
    struct mc892_u32_observation stack_bytes;
    struct mc892_u32_observation saved_sp_used_bytes;
    struct mc892_u32_observation live_sp_used_bytes;
    struct mc892_u32_observation fill_high_water_bytes;
};

struct mc892_event_snapshot {
    uint32_t id;
    struct mc892_u32_observation bitmap;
};

/* Host-owned, borrowed for the duration of a callback. */
struct mc892_snapshot {
    uint32_t size;
    struct mc892_u32_observation tick;
    struct mc892_u32_observation live_count;
    struct mc892_u32_observation non_dormant_count;
    struct mc892_u32_observation ready_count;
    uint32_t task_count;
    const struct mc892_task_snapshot *tasks;
    struct mc892_event_snapshot events[MC892_KEY_EVENT_COUNT]; /* 99, 100 */
};

/* Sink accepts bounded text for a host report. Success is 0. */
struct mc892_render_sink {
    void *context;
    int32_t (*emit)(void *context, const char *text, uint32_t bytes);
};

struct mc892_plugin_descriptor {
    uint32_t size;
    uint32_t major;
    uint32_t minor;
    uint32_t caps;
    int32_t (*init)(void **state);
    int32_t (*tick)(void *state, const struct mc892_snapshot *snapshot);
    int32_t (*render)(const void *state, const struct mc892_render_sink *sink);
    void (*deinit)(void *state);
};

#ifdef __cplusplus
}
#endif

#endif
