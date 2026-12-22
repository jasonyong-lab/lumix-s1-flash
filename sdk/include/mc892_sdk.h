#ifndef MC892_SDK_H
#define MC892_SDK_H

#include "mc892_plugin_abi.h"

#define MC892_FIRMWARE_VERSION_BCD 0x0240u
#define MC892_LANGUAGE_COUNT 29u
#define MC892_LANGUAGE_MAX_ID 12357u
#define MC892_LUT_RGB_UPPER_CLAMP 4032u

/* Static reference metadata. Guest addresses are integers in the update's link space. */
struct mc892_task_config_le32 {
    uint32_t attr;
    uint32_t start_arg;
    uint32_t entry;
    uint32_t prio;
    uint32_t stack_bytes;
    uint32_t stack_base;
};

struct mc892_abi_ref {
    const char *name;
    const char *group;
    const char *component;
    uint32_t va;
    uint32_t thumb_pointer;
    const char *signature;
};

static const struct mc892_abi_ref mc892_abi_v24[] = {
/* ABI rows begin */
    {"cre_tsk", "rtos", "program", UINT32_C(0x0021F5B0), UINT32_C(0x0021F5B1), "i32(i32 id, const config6le32 *cfg)"},
    {"sta_tsk", "rtos", "program", UINT32_C(0x00299C80), UINT32_C(0x00299C81), "i32(i32 id, u32 start_arg)"},
    {"act_tsk", "rtos", "program", UINT32_C(0x0054F34A), UINT32_C(0x0054F34B), "i32(i32 id)"},
    {"dly_tsk", "rtos", "program", UINT32_C(0x004CBAB4), UINT32_C(0x004CBAB5), "i32(u32 ticks)"},
    {"tslp_tsk", "rtos", "program", UINT32_C(0x005D12B0), UINT32_C(0x005D12B1), "i32(i32 timeout)"},
    {"wup_tsk", "rtos", "program", UINT32_C(0x00537D8C), UINT32_C(0x00537D8D), "i32(i32 id)"},
    {"byte_pool_alloc", "memory", "program", UINT32_C(0x0032FDDA), UINT32_C(0x0032FDDB), "guest_va(u32 bytes)"},
    {"byte_pool_free", "memory", "program", UINT32_C(0x0032FDF8), UINT32_C(0x0032FDF9), "UNKNOWN(guest_va ptr)"},
    {"byte_pool_init", "memory", "program", UINT32_C(0x0068E3E8), UINT32_C(0x0068E3E9), "i32(guest_va pool, guest_va name, guest_va base, u32 bytes)"},
    {"domain3_alloc", "memory", "program", UINT32_C(0x003B51CC), UINT32_C(0x003B51CD), "guest_va(u32 bytes, u32 align)"},
    {"domain3_free", "memory", "program", UINT32_C(0x003B51E4), UINT32_C(0x003B51E5), "i32(guest_va ptr)"},
    {"eglGetError", "egl", "program", UINT32_C(0x0038C67C), UINT32_C(0x0038C67D), "UNKNOWN"},
    {"eglGetDisplay", "egl", "program", UINT32_C(0x0038C698), UINT32_C(0x0038C699), "UNKNOWN"},
    {"eglInitialize", "egl", "program", UINT32_C(0x0038C6B2), UINT32_C(0x0038C6B3), "u32(guest_va dpy, guest_va major_out, guest_va minor_out)"},
    {"eglTerminate", "egl", "program", UINT32_C(0x0038CA24), UINT32_C(0x0038CA25), "UNKNOWN"},
    {"eglGetConfigs", "egl", "program", UINT32_C(0x0038CB6E), UINT32_C(0x0038CB6F), "UNKNOWN"},
    {"eglChooseConfig", "egl", "program", UINT32_C(0x0038CCC2), UINT32_C(0x0038CCC3), "UNKNOWN"},
    {"eglGetConfigAttrib", "egl", "program", UINT32_C(0x0038D2AE), UINT32_C(0x0038D2AF), "UNKNOWN"},
    {"eglCreateWindowSurface", "egl", "program", UINT32_C(0x0038D5EE), UINT32_C(0x0038D5EF), "UNKNOWN"},
    {"eglCreatePbufferSurface", "egl", "program", UINT32_C(0x0038D7E0), UINT32_C(0x0038D7E1), "UNKNOWN"},
    {"eglCreatePixmapSurface", "egl", "program", UINT32_C(0x0038D9F0), UINT32_C(0x0038D9F1), "UNKNOWN"},
    {"eglDestroySurface", "egl", "program", UINT32_C(0x0038DA00), UINT32_C(0x0038DA01), "UNKNOWN"},
    {"eglQuerySurface", "egl", "program", UINT32_C(0x0038DA88), UINT32_C(0x0038DA89), "UNKNOWN"},
    {"eglBindAPI", "egl", "program", UINT32_C(0x0038DC4C), UINT32_C(0x0038DC4D), "UNKNOWN"},
    {"eglQueryAPI", "egl", "program", UINT32_C(0x0038DC8E), UINT32_C(0x0038DC8F), "UNKNOWN"},
    {"eglWaitClient", "egl", "program", UINT32_C(0x0038DCAA), UINT32_C(0x0038DCAB), "UNKNOWN"},
    {"eglReleaseThread", "egl", "program", UINT32_C(0x0038DCCE), UINT32_C(0x0038DCCF), "UNKNOWN"},
    {"eglCreatePbufferFromClientBuffer", "egl", "program", UINT32_C(0x0038E180), UINT32_C(0x0038E181), "UNKNOWN"},
    {"eglSurfaceAttrib", "egl", "program", UINT32_C(0x0038E196), UINT32_C(0x0038E197), "UNKNOWN"},
    {"eglBindTexImage", "egl", "program", UINT32_C(0x0038E71A), UINT32_C(0x0038E71B), "UNKNOWN"},
    {"eglReleaseTexImage", "egl", "program", UINT32_C(0x0038E76A), UINT32_C(0x0038E76B), "UNKNOWN"},
    {"eglSwapInterval", "egl", "program", UINT32_C(0x0038E7B8), UINT32_C(0x0038E7B9), "UNKNOWN"},
    {"eglCreateContext", "egl", "program", UINT32_C(0x0038E86A), UINT32_C(0x0038E86B), "UNKNOWN"},
    {"eglDestroyContext", "egl", "program", UINT32_C(0x0038ECF6), UINT32_C(0x0038ECF7), "UNKNOWN"},
    {"eglMakeCurrent", "egl", "program", UINT32_C(0x0038ED80), UINT32_C(0x0038ED81), "u32(guest_va dpy, guest_va draw, guest_va read, guest_va ctx)"},
    {"eglGetCurrentContext", "egl", "program", UINT32_C(0x0038F1FE), UINT32_C(0x0038F1FF), "UNKNOWN"},
    {"eglGetCurrentSurface", "egl", "program", UINT32_C(0x0038F25A), UINT32_C(0x0038F25B), "UNKNOWN"},
    {"eglGetCurrentDisplay", "egl", "program", UINT32_C(0x0038F2E4), UINT32_C(0x0038F2E5), "UNKNOWN"},
    {"eglQueryContext", "egl", "program", UINT32_C(0x0038F334), UINT32_C(0x0038F335), "UNKNOWN"},
    {"eglWaitGL", "egl", "program", UINT32_C(0x0038F53A), UINT32_C(0x0038F53B), "UNKNOWN"},
    {"eglWaitNative", "egl", "program", UINT32_C(0x0038F560), UINT32_C(0x0038F561), "UNKNOWN"},
    {"eglSwapBuffers", "egl", "program", UINT32_C(0x0038F5E2), UINT32_C(0x0038F5E3), "u32(guest_va dpy, guest_va surface)"},
    {"eglCopyBuffers", "egl", "program", UINT32_C(0x0038F744), UINT32_C(0x0038F745), "UNKNOWN"},
    {"eglGetProcAddress", "egl", "program", UINT32_C(0x0038FA2A), UINT32_C(0x0038FA2B), "UNKNOWN"},
    {"eglQueryDisplayDMP", "egl", "program", UINT32_C(0x0038FAA8), UINT32_C(0x0038FAA9), "UNKNOWN"},
    {"eglQueryFrameDMP", "egl", "program", UINT32_C(0x0038FC6A), UINT32_C(0x0038FC6B), "UNKNOWN"},
    {"eglDumpReferenceColorBufferDMPX", "egl", "program", UINT32_C(0x0038FD26), UINT32_C(0x0038FD27), "UNKNOWN"},
    {"vgCreateImageDataDMP", "vg", "program", UINT32_C(0x0042CE7E), UINT32_C(0x0042CE7F), "UNKNOWN"},
    {"vgDrawSubImageDMP", "vg", "program", UINT32_C(0x0042CC92), UINT32_C(0x0042CC93), "UNKNOWN"},
    {"vgDrawSubImagesDMP", "vg", "program", UINT32_C(0x0042CCEE), UINT32_C(0x0042CCEF), "UNKNOWN"},
    {"vgMultiDrawImageDMP", "vg", "program", UINT32_C(0x0042CD54), UINT32_C(0x0042CD55), "UNKNOWN"},
    {"vgDrawPathDataDMP", "vg", "program", UINT32_C(0x0042CDA8), UINT32_C(0x0042CDA9), "UNKNOWN(i32 fmt, i32 type, f32 scale, f32 bias, i32 count, guest_va seg, guest_va coords, u32 paint_mode)"},
    {"vgDrawPathDataArraysDMP", "vg", "program", UINT32_C(0x0042CE12), UINT32_C(0x0042CE13), "UNKNOWN"},
    {"vgCreateImageStandardDataDMP", "vg", "program", UINT32_C(0x0042CEB6), UINT32_C(0x0042CEB7), "UNKNOWN"},
    {"fdl_context_submit", "text", "postboot1", UINT32_C(0x00F6988E), UINT32_C(0x00F6988F), "UNKNOWN"},
    {"fdl_text_submit", "text", "postboot1", UINT32_C(0x00F7F34E), UINT32_C(0x00F7F34F), "i32(guest_va ctx, guest_va utf16le, i32 count, guest_va work, u32 word0, u32 word1, u32 word2, u32 word3)"},
    {"language_string_pointer", "text", "postboot1", UINT32_C(0x01032B40), UINT32_C(0x01032B41), "guest_va(u32 string_id)"},
    {"language_code_unit", "text", "postboot1", UINT32_C(0x01032B0E), UINT32_C(0x01032B0F), "u16(u32 string_id, u32 index)"},
    {"fs_open", "filesystem", "program", UINT32_C(0x0048EEA4), UINT32_C(0x0048EEA5), "i32(guest_va volume, guest_va handle_out, guest_va path, u32 access, u32 mode, u32 aux)"},
    {"fs_close", "filesystem", "program", UINT32_C(0x0048EF3C), UINT32_C(0x0048EF3D), "i32(u32 handle, u32 aux)"},
    {"fs_read", "filesystem", "program", UINT32_C(0x0048EF84), UINT32_C(0x0048EF85), "i32(u32 handle, guest_va buf, u32 bytes, guest_va actual_out, u32 flag, guest_va opt8)"},
    {"fs_write", "filesystem", "program", UINT32_C(0x0048F000), UINT32_C(0x0048F001), "i32(u32 handle, guest_va buf, u32 bytes, guest_va actual_out, u32 flag, guest_va opt8)"},
    {"fs_seek", "filesystem", "program", UINT32_C(0x0048F086), UINT32_C(0x0048F087), "i32(u32 handle, u32 unused, u32 offset_lo, u32 offset_hi, u32 negate, u32 origin, u32 aux)"},
    {"fs_mkdir", "filesystem", "program", UINT32_C(0x0048F334), UINT32_C(0x0048F335), "i32(guest_va volume, guest_va path, u32 aux)"},
    {"AUDIO_PlaySound", "media", "program", UINT32_C(0x002C849E), UINT32_C(0x002C849F), "i32(u32 id, u32 volume)"},
    {"AVIO_ReadLUTFile", "media", "program", UINT32_C(0x0056C58E), UINT32_C(0x0056C58F), "i32(u32 id, guest_va buffer, i32 length)"},
    {"AVIO_ViewAssistSet", "media", "program", UINT32_C(0x0056C8D8), UINT32_C(0x0056C8D9), "UNKNOWN(u32 output, u32 type, u32 id)"},
    {"dcache_clean_invalidate_range", "cache", "program", UINT32_C(0x0026CC50), UINT32_C(0x0026CC51), "UNKNOWN(guest_va start, u32 bytes)"},
    {"domain_convert", "domain", "program", UINT32_C(0x0038740C), UINT32_C(0x0038740D), "i32(guest_va addr, u32 src, guest_va out, u32 dst)"},
    {"domain_2_to_3", "domain", "program", UINT32_C(0x00387472), UINT32_C(0x00387473), "i32(guest_va addr, guest_va out)"},
    {"domain_3_to_2", "domain", "program", UINT32_C(0x0038747A), UINT32_C(0x0038747B), "i32(guest_va addr, guest_va out)"},
    {"domain_2_to_1", "domain", "program", UINT32_C(0x00387482), UINT32_C(0x00387483), "i32(guest_va addr, guest_va out)"},
    {"domain_1_to_2", "domain", "program", UINT32_C(0x0038748A), UINT32_C(0x0038748B), "i32(guest_va addr, guest_va out)"},
    {"domain_3_to_1", "domain", "program", UINT32_C(0x00387492), UINT32_C(0x00387493), "i32(guest_va addr, guest_va out)"},
    {"domain_1_to_3", "domain", "program", UINT32_C(0x0038749A), UINT32_C(0x0038749B), "i32(guest_va addr, guest_va out)"},
    {"ptp_9102", "ptp", "postboot5", UINT32_C(0x01C62A92), UINT32_C(0x01C62A93), "UNKNOWN"},
    {"ptp_9103", "ptp", "postboot5", UINT32_C(0x01C62A58), UINT32_C(0x01C62A59), "UNKNOWN"},
    {"ptp_9104", "ptp", "postboot5", UINT32_C(0x01C62952), UINT32_C(0x01C62953), "UNKNOWN"},
    {"ptp_9801", "ptp", "postboot5", UINT32_C(0x01C64A48), UINT32_C(0x01C64A49), "UNKNOWN"},
    {"ptp_9802", "ptp", "postboot5", UINT32_C(0x01C64920), UINT32_C(0x01C64921), "UNKNOWN"},
    {"ptp_9803", "ptp", "postboot5", UINT32_C(0x01C63F56), UINT32_C(0x01C63F57), "UNKNOWN"},
    {"ptp_9805", "ptp", "postboot5", UINT32_C(0x01C63EAC), UINT32_C(0x01C63EAD), "UNKNOWN"},
    {"ptp_9804_default", "ptp", "postboot5", UINT32_C(0x01C66D9A), UINT32_C(0x01C66D9B), "UNKNOWN"},
/* ABI rows end */
};

struct mc892_ptp_ref {
    uint16_t opcode;
    uint16_t default_response;
    uint32_t case_va;
    uint32_t handler_va;
};

static const struct mc892_ptp_ref mc892_ptp_v24[] = {
/* PTP rows begin */
    {UINT16_C(0x9102), UINT16_C(0x0000), UINT32_C(0x01C66FD6), UINT32_C(0x01C62A92)},
    {UINT16_C(0x9103), UINT16_C(0x0000), UINT32_C(0x01C66FDC), UINT32_C(0x01C62A58)},
    {UINT16_C(0x9104), UINT16_C(0x0000), UINT32_C(0x01C66FE8), UINT32_C(0x01C62952)},
    {UINT16_C(0x9801), UINT16_C(0x0000), UINT32_C(0x01C66E9E), UINT32_C(0x01C64A48)},
    {UINT16_C(0x9802), UINT16_C(0x0000), UINT32_C(0x01C66EA6), UINT32_C(0x01C64920)},
    {UINT16_C(0x9803), UINT16_C(0x0000), UINT32_C(0x01C66EAE), UINT32_C(0x01C63F56)},
    {UINT16_C(0x9804), UINT16_C(0x2005), UINT32_C(0x01C66D9A), UINT32_C(0x00000000)},
    {UINT16_C(0x9805), UINT16_C(0x0000), UINT32_C(0x01C66EB6), UINT32_C(0x01C63EAC)},
/* PTP rows end */
};

#endif
