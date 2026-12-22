#ifndef S1_FLASH_TRACE_H
#define S1_FLASH_TRACE_H
#include <stdint.h>

/* Only already installed callbacks. No hardware configuration or flash I/O. */
#define RPC_SUB_FLASH_TRACE 0x19u
#define FT_CAPACITY 256u
struct ft_record {
    uint32_t seq, tick, kind, a, b, c;
};
struct ft_buffer {
    uint32_t magic, version, stride, capacity;
    uint32_t session, active, writers, count, overflow;
    uint32_t profile, sources, start_tick, stop_tick;
    uint32_t dropped_capacity, dropped_stop;
    struct ft_record events[FT_CAPACITY];
};
extern struct ft_buffer g_flash_trace;
/* Port supplies a wrapping monotonic 32-bit counter. */
uint32_t ft_port_tick(void);
void ft_init(void);
void ft_shutdown(void);
int ft_control(uint32_t cmd, uint32_t profile, uint32_t sources);
void ft_key_event(uint32_t held, uint32_t down, uint32_t repeat, uint32_t up,
                  uint32_t mode_drive);
struct ft_record *ft_cdu_begin(uint32_t site, uint32_t dims, uint32_t flags);
void ft_cdu_end(struct ft_record *record, uint32_t status);

static inline int ft_enabled(void)
{
    return __atomic_load_n(&g_flash_trace.active, __ATOMIC_RELAXED) != 0;
}
#endif
