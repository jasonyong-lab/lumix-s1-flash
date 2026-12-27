/* SPDX-License-Identifier: GPL-2.0-only */
#include "plugin.h"

#define IO_BLOCK 2048u
static uint8_t io[IO_BLOCK] __attribute__((aligned(64)));
static uint32_t hnd[8] __attribute__((aligned(64)));

static void name_of(char *path, uint32_t id)
{
    const char *digits = "0123456789ABCDEF";
    for (unsigned i = 0; i < 6; ++i) {
        path[10-i] = digits[id & 15u];
        id >>= 4;
    }
}

static int choose_path(const S1SdkApi *a, char *path, uint32_t id)
{
    for (unsigned i = 0; i < 16; ++i) {
        name_of(path,id+i);
        if (a->fs_file_exists(path) || a->fs_dir_exists(path)) continue;
        /* CREATE_ALWAYS is the only create mode exposed by this Core.
         * Treat a second successful open as occupied even if stat missed it. */
        if (a->vfs_open64(hnd,path,S1_VFS_DISP_OPEN_EXISTING,S1_VFS_MODE_READ_ONLY) == 0) {
            if (a->vfs_close64(hnd) != 0) return -1;
            continue;
        }
        return 0;
    }
    return -1;
}

static int transfer(const S1SdkApi *a, const uint8_t *src, uint32_t size, int writing)
{
    uint32_t done = 0, attempts = 0;
    while (done < size) {
        if (++attempts > 64) return -1;
        uint32_t n = size - done;
        if (n > IO_BLOCK) n = IO_BLOCK;
        int32_t r;
        if (writing) {
            for (uint32_t i = 0; i < n; ++i) io[i] = src[done+i];
            a->dcache_clean((uint32_t)(uintptr_t)io,IO_BLOCK);
            r = a->vfs_write64(hnd,io,n);
        } else {
            a->dcache_clean_inv((uint32_t)(uintptr_t)io,IO_BLOCK);
            r = a->vfs_read64(hnd,io,n);
            a->dcache_clean_inv((uint32_t)(uintptr_t)io,IO_BLOCK);
        }
        if (r <= 0 || (uint32_t)r > n) return -1;
        if (!writing) {
            for (uint32_t i = 0; i < (uint32_t)r; ++i)
                if (io[i] != src[done+i]) return -1;
        }
        done += (uint32_t)r;
    }
    return 0;
}

/* The Core's two shared KV slots also hold unrelated plugins' settings.
 * Never flush them for FLASH opt-in. One card-local file, exact-length
 * markers. Damage or an unknown format must never turn recording on. */
static const uint8_t pref[2][16] = {"S1FLASH/1:OFF\r\n", "S1FLASH/1:YES\r\n"};

static int preference_path(char *path)
{
    const S1SdkApi *a = fl.api;
    volatile S1BootstrapEnv *env = a->boot_env;
    if (a->abi_minor < 5u || !env || env->magic != S1_DK_ENV_MAGIC ||
        env->struct_size < 16u || env->drive_idx > 1u ||
        !a->fs_file_exists || !a->fs_dir_exists || !a->vfs_open64 ||
        !a->vfs_read64 || !a->vfs_write64 || !a->vfs_size64 || !a->vfs_close64 ||
        !a->dcache_clean || !a->dcache_clean_inv) return -1;
    path[0] = (char)('A' + env->drive_idx);
    return 0;
}

static int read_pref(const char *path)
{
    const S1SdkApi *a = fl.api;
    if (a->vfs_open64(hnd,path,S1_VFS_DISP_OPEN_EXISTING,S1_VFS_MODE_READ_ONLY))
        return a->fs_file_exists(path) || a->fs_dir_exists(path) ? -1 : 2;
    int value = -1;
    if (a->vfs_size64(hnd) == (int64_t)sizeof(pref[0])) {
        a->dcache_clean_inv((uint32_t)(uintptr_t)io,IO_BLOCK);
        int32_t n = a->vfs_read64(hnd,io,sizeof(pref[0]));
        a->dcache_clean_inv((uint32_t)(uintptr_t)io,IO_BLOCK);
        if (n == (int32_t)sizeof(pref[0])) {
            for (int v = 0; v <= 1; ++v) {
                unsigned j = 0;
                while (j < sizeof(pref[0]) && io[j] == pref[v][j]) ++j;
                if (j == sizeof(pref[0])) value = v;
            }
        }
    }
    return a->vfs_close64(hnd) ? -1 : value;
}

int fl_load_preference(void)
{
    char path[] = "A:\\FLAUTO.CFG";
    if (preference_path(path)) return -1;
    int v = read_pref(path);
    if (v < 0) fl.auto_error = 1;
    return v == 1;
}

int fl_store_preference(uint32_t on)
{
    const S1SdkApi *a = fl.api;
    char path[] = "A:\\FLAUTO.CFG";
    if (preference_path(path) || on > 1u) return -1;
    int old = read_pref(path);
    if (old < 0) return -1; /* never replace an unrecognised file */
    if (old == (int)on) return 0;
    /* A read fault can look like absence. Never acknowledge a missing
     * previously enabled marker as a durable opt-out. */
    if (old == 2 && fl.auto_store == 1) return -1;
    if (a->vfs_open64(hnd,path,S1_VFS_DISP_CREATE_ALWAYS,S1_VFS_MODE_WRITE_ONLY))
        return -1;
    int rc = transfer(a,pref[on],sizeof(pref[on]),1);
    if (a->vfs_close64(hnd) || rc) return -1;
    return read_pref(path) == (int)on ? 0 : -1;
}

static int fl_write_log(void)
{
    const S1SdkApi *a = fl.api;
    volatile S1BootstrapEnv *env = a->boot_env;
    if (!env || env->magic != S1_DK_ENV_MAGIC ||
        env->struct_size < 16u || env->drive_idx > 2u ||
        !a->crc32 || !a->fs_file_exists || !a->fs_dir_exists ||
        !a->vfs_open64 || !a->vfs_write64 || !a->vfs_close64 ||
        !a->vfs_read64 || !a->vfs_size64 || !a->dcache_clean || !a->dcache_clean_inv)
        return -1;
    FlLog *log = &fl.recorder.log;
    if (fl.phase != SAVING || FL_LOAD(&fl.recorder.active) || FL_LOAD(&fl.recorder.writers) ||
        !log->h.count || log->h.count > FL_CAP) return -2;

    char path[16] = "A:\\FL000000.SFT";
    path[0] = (char)('A' + env->drive_idx);
    uint8_t *bytes = (uint8_t *)(void *)log;
    uint32_t size = sizeof(FlHeader) + log->h.count * sizeof(FlEvent);
    uint32_t crc = a->crc32(bytes,size);
    for (unsigned k = 0; k < 4; ++k) bytes[size+k] = (uint8_t)(crc >> (8u*k));
    size += 4;
    if (choose_path(a,path,crc ^ log->h.session) != 0) return -3;
    if (a->vfs_open64(hnd,path,S1_VFS_DISP_CREATE_ALWAYS,S1_VFS_MODE_WRITE_ONLY) != 0)
        return -4;
    int rc = transfer(a,bytes,size,1);
    int close_rc = a->vfs_close64(hnd);
    if (rc || close_rc) return -5;
    if (a->vfs_open64(hnd,path,S1_VFS_DISP_OPEN_EXISTING,S1_VFS_MODE_READ_ONLY) != 0)
        return -6;
    rc = transfer(a,bytes,size,0);
    if (!rc && a->vfs_size64(hnd) != (int64_t)size) rc = -1;
    close_rc = a->vfs_close64(hnd);
    if (rc || close_rc) return -7;
    for (unsigned i = 0; i <= 12; ++i) fl.file[i] = path[3+i];
    return 0;
}

int fl_action_save(void *ctx)
{
    (void)ctx;
    if (!FL_LOAD(&fl.alive) || fl.repeat) return -1;
    if (fl.phase != REVIEW || !fl.has_data || fl.learn.active) {
        fl_toast("先停止记录并确认有数据|Stop and check data", S1_UI_TOAST_WARN);
        return -1;
    }
    if (fl.saved) {
        fl_toast(fl.file,S1_UI_TOAST_INFO);
        return 0;
    }
    fl.phase = SAVING;
    fl_toast("正在写入，请勿关机|Saving. Keep power on",S1_UI_TOAST_INFO);
    return 0;
}

/* Run on the next Core timer tick, outside the key dispatcher. */
void fl_export_pending(void)
{
    if (!FL_LOAD(&fl.alive) || fl.phase != SAVING) return;
    int rc = fl_write_log();
    fl.phase = REVIEW;
    if (rc) {
        fl_toast(rc == -1 ? "缺少卡接口|Card API missing" :
                 rc == -3 ? "文件名冲突|Name conflict" :
                 rc <= -6 ? "回读失败，可重试|Verify failed. Retry" :
                             "写入失败，可重试|Write failed. Retry",
                 S1_UI_TOAST_WARN);
        return;
    }
    fl.saved = 1;
    if (fl.auto_session) ++fl.auto_saved;
    else fl_toast(fl.file,S1_UI_TOAST_OK);
}
