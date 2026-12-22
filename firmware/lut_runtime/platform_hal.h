#ifndef LUT_RUNTIME_PLATFORM_HAL_H
#define LUT_RUNTIME_PLATFORM_HAL_H

#include <stddef.h>
#include <stdint.h>

/* Define LUT_RT_HAL_STRONG before including this header in the platform's
 * implementation. The library supplies weak no-op defaults. */
#ifdef LUT_RT_HAL_STRONG
#define LUT_RT_HAL_WEAK
#else
#define LUT_RT_HAL_WEAK __attribute__((weak))
#endif

/* Complete cache maintenance and any required DMA barrier before returning. */
LUT_RT_HAL_WEAK void hal_dcache_clean(const void *addr, size_t len);

/* Called after publication, outside the critical section. Arrange for the ISP
 * to pick up the new pointer and wait until users of the retired pointer,
 * including in-flight frames and DMA, have finished. Synchronize pointer
 * acquisition with that handoff as well as pointer use. May call resolve. */
LUT_RT_HAL_WEAK void hal_trigger_isp_refresh(void);

/* Serialize publication and snapshots against frame callbacks, including IRQ
 * and other cores when applicable. Weak defaults suit serialized use. */
LUT_RT_HAL_WEAK void hal_enter_critical(void);
LUT_RT_HAL_WEAK void hal_exit_critical(void);

/* Raw diagnostic memory window used by PTP_OP_DIAG_MEM when ENABLE_DIAG_MEM is
 * set. The platform glue maps the 32-bit wire address to MMIO or DRAM. Return
 * zero on success. The weak defaults reject every request, so production
 * builds without a platform address map cannot touch arbitrary memory. */
LUT_RT_HAL_WEAK int hal_diag_read(uint32_t addr, void *out, size_t len);
LUT_RT_HAL_WEAK int hal_diag_write(uint32_t addr, const void *in, size_t len);

#undef LUT_RT_HAL_WEAK

#endif
