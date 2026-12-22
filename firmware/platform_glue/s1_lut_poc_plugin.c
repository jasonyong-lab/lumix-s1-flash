#include "s1_patch_sites.h"
#include "../../sdk/runtime/mc892_rt_plugin.h"

MC892_RT_PLUGIN(MC892_CAP_LUT);

volatile int32_t g_poc_install_rc = 0x7FFFFFFF;

__attribute__((noinline)) int s1_lut_poc_init(void)
{
#ifdef __arm__
    uint32_t cpsr;

    /* The caller quiesces other cores. Mask local IRQ across both halfword stores. */
    __asm__ volatile("mrs %0, cpsr\n\tcpsid i" : "=r" (cpsr) : : "memory");
#endif

    int rc = glue_install_hooks();

#ifdef __arm__
    if (!(cpsr & (1u << 7))) {
        __asm__ volatile("cpsie i" : : : "memory");
    }
#endif

    g_poc_install_rc = rc;
    return rc;
}

uint32_t mc892_plugin_entry(const struct mc892_rt_context *context,
                            struct mc892_rt_result *result)
{
    if (!result) {
        return MC892_RT_BAD_CONTEXT;
    }
    mc892_rt_begin(result);
    if (!mc892_rt_context_valid(context) || context->flags) {
        return mc892_rt_finish(result, MC892_RT_BAD_CONTEXT);
    }
    return mc892_rt_finish(result, s1_lut_poc_init() == S1_GLUE_OK ?
                           MC892_RT_OK : MC892_RT_MISMATCH);
}
