#include "platform_hal.h"

void hal_dcache_clean(const void *addr, size_t len)
{
    (void)addr;
    (void)len;
}

void hal_trigger_isp_refresh(void) {}
void hal_enter_critical(void) {}
void hal_exit_critical(void) {}

int hal_diag_read(uint32_t addr, void *out, size_t len)
{
    (void)addr;
    (void)out;
    (void)len;
    return -1;
}

int hal_diag_write(uint32_t addr, const void *in, size_t len)
{
    (void)addr;
    (void)in;
    (void)len;
    return -1;
}
