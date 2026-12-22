/* DC-S1 (MC892 V2.40) Stage-2 v2 Volatile RAM Resident Runtime ABI.
 *
 * Pure volatile RAM layout inside verified RW+X 1 MiB section 0x00E00000..0x00EFFFFF
 * (L1 descriptor 0x00E15C06, 0xFF-erased tail 0x00DF6000..0x00F50000):
 *   0x00E04000..0x00E04053 : g_ctx (84 B, backward-compatible with Stage-1;
 *                            reserved[0]=V2_MAGIC, reserved[1]=STAGE_S1L_V2)
 *   0x00E04054..0x00E040AB : Stage-1 block-write stub (88 B, unchanged)
 *   0x00E040AC..0x00E0FFFF : Stage-2 v2 .text + .rodata + .data (<= 48,980 B)
 *   0x00E10000..0x00E37FFF : Stage-2 v2 .bss (snapshots + 3-layer 17^3 + active 17^3 + beef9 + UI/SD)
 *   0x00E38000..0x00E3DFFF : .s1l staging buffer (24 KiB, used for BOTH v1 and v2 .s1l!)
 *
 * Strictly zero non-volatile (NAND/Flash/EEPROM) writes. Atomic UNHOOK_SELF restores
 * 0x01C52600 (MNT cold hook), 0x0059D72C (CDU Site A), and 0x0065E1B0 (CDU Site B).
 */
#ifndef S1_LUT_V2_H
#define S1_LUT_V2_H

#include <stdint.h>
#include "../mnt_lut/lut39.h"

#define S1L1_FLAG_YCBCR17_JPG  (1u << 1)
#define S1L1_YCBCR17_BYTES     (4913u * 4u)   /* 19,652 B */
#define S1L1_V2_TOTAL_BYTES    (S1L1_HDR_BYTES + S1L1_LV_BYTES + S1L1_YCBCR17_BYTES) /* 22,636 B */
#define STAGE_S1L_V2           0x00E38000u
#define LUT_V2_MAX_CATALOG     64u

/* Verified MC892 V2.40 TRUE hardware CDU_Enc (0x005E00E0) callers:
 *   - Site A (program):   0x0059D7FE (BL  0x005E00E0, orig 0xF042 0xFC6F)
 *   - Site B (program):   0x0065E054 (BL  0x005E00E0, orig 0xF782 0xF844)
 *   - Site C (postboot3): 0x014FE50C (A32 BLX 0x005E00E0, orig 0xFAC386F3)
 * Matches S5 0x068243C0 byte-for-byte:
 *   +0x04 y_addr, +0x08 c_addr, +0x20 w, +0x24 h, +0x28 y_stride, +0x2C c_stride,
 *   +0x3C packed (0=semi-planar), +0x48 fmt_48 (0=NV12, !=0=NV16) */
#define CDU_ENC_CORE_VA        0x005E00E0u
#define CDU_SITE_A_VA          0x0059D7FEu
#define CDU_SITE_A_ORIG_HW0    0xF042u
#define CDU_SITE_A_ORIG_HW1    0xFC6Fu
#define CDU_SITE_B_VA          0x0065E054u
#define CDU_SITE_B_ORIG_HW0    0xF782u
#define CDU_SITE_B_ORIG_HW1    0xF844u
#define CDU_SITE_C_VA          0x014FE50Cu
#define CDU_SITE_C_ORIG_W      0xFAC386F3u

/* Verified MC892 V2.40 MMU Domain Boundaries (program+0x25740C / 0x00D18358) */
#define MC892_DRAM_SAFE_MIN    0x06000000u    /* Exclude vectors/OS/MMIO below 0x06000000 */
#define MC892_CACHED_END       0x16100000u    /* Domain 2 Cached: [0x00000000, 0x16100000) */
#define MC892_UNCACHED_END     0x70000000u    /* Domain 3 Uncached: [0x16100000, 0x70000000) */

/* Verified MC892 V2.40 0x00B74A44 9^3 slot map table & bucket bases */
#define S1_MAP_B74A44_VA       0x00B74A44u

/* Verified MC892 V2.40 postboot3 video duration cap sites (0x013F4F02 stop untouched!) */
#define REC_CAP_INNER_VA       0x013F9B4Au    /* mov r4, r5 (0x462C) -> nop (0xBF00) */
#define REC_CAP_INNER_ORIG     0x462Cu
#define REC_CAP_INNER_PATCH    0xBF00u
#define REC_CAP_OUTER_VA       0x013F78B2u    /* bne.n +8 (0xD104) -> b.n +8 (0xE004) */
#define REC_CAP_OUTER_ORIG     0xD104u
#define REC_CAP_OUTER_PATCH    0xE004u

/* Verified MC892 V2.40 OpenVG/EGL, FDL Vector Font & Key-Filter Hook Sites */
#define EGL_QUERY_SURFACE_VA   0x0038DA88u
#define EGL_SWAP_BUFFERS_VA    0x0038F5E2u
#define VG_LOAD_IDENTITY_VA    0x0042B816u
#define VG_LOAD_MATRIX_VA      0x0042B82Au
#define VG_GET_MATRIX_VA       0x0042B842u
#define VG_TRANSLATE_VA        0x0042B872u
#define VG_SCALE_VA            0x0042B88Eu
#define VG_SETI_VA             0x0042B8FAu
#define VG_SETFV_VA            0x0042B916u
#define VG_GETI_VA             0x0042B974u
#define VG_GETFV_VA            0x0042B9B0u
#define VG_CLEAR_VA            0x0042C030u

/* Verified MC892 V2.40 postboot1 FDL Vector Font Engine (zero heap, LRU cached) */
#define FDL_GLOBAL_BASE_VA     0x04795260u    /* +0 engine, +4 ctx8, +8 ctx1 */
#define FDL_CREATE_PATH_VA     0x00F737ACu    /* uint32_t(const uint8_t *desc12, const char *utf8) */
#define FDL_RELEASE_PATH_VA    0x00F737B4u    /* void(uint32_t path) */
#define FDL_DRAW_PATH_VA       0x00F737E6u    /* int32_t(const uint8_t *desc12, uint32_t path, uint32_t rgba8) */

/* Verified MC892 V2.40 SD / CFexpress FAT32+exFAT Filesystem APIs (program) */
#define FS_RESOLVE_PATH_VA     0x005A7F1Cu    /* int(full_path, &vol, &rel, &flag) */
#define FS_OPEN_VA             0x0048EEA4u    /* uint32_t(vol, &fd, rel, share, mode, cb) */
#define FS_CLOSE_VA            0x0048EF3Cu    /* uint32_t(fd, flags) */
#define FS_READ_VA             0x0048EF84u    /* uint32_t(fd, buf, len, &nread, off_lo, off_hi) */
#define FS_WRITE_VA            0x0048F000u    /* uint32_t(fd, buf, len, &nwr, off_lo, off_hi) */
#define FS_MKDIR_VA            0x0048F334u    /* uint32_t(vol, rel_dir, zero) */
#define FS_FINDFIRST_VA        0x0048F460u    /* uint32_t(vol, &spec, &hdl, buf, &cnt, 0, &tot) */
#define FS_FINDCLOSE_VA        0x0048F54Eu    /* uint32_t(hdl, tot) */
#define FS_GETSIZE_VA          0x0048F57Au    /* uint32_t(fd, stat_buf) */

#define EGL_SWAP_SITE1_VA      0x00F72698u    /* uiTSK239 bl 0x0038F5E2 */
#define EGL_SWAP_SITE1_HW0     0xF41Cu
#define EGL_SWAP_SITE1_HW1     0xDFA3u
#define EGL_SWAP_SITE2_VA      0x00F6B2DCu    /* uiTSK240 bl 0x0038F5E2 */
#define EGL_SWAP_SITE2_HW0     0xF424u
#define EGL_SWAP_SITE2_HW1     0xD981u

#define KEY_FILTER_CORE_VA     0x00403B6Eu    /* void key_filter(uint32_t *pkt) */
#define KEY_FILTER_SITE_VA     0x00403C8Cu    /* bl 0x00403B6E inside 0x00403C12 */
#define KEY_FILTER_ORIG_HW0    0xF7FFu
#define KEY_FILTER_ORIG_HW1    0xFF6Fu

/* Verified MC892 V2.40 Playback Auto-Bypass, Pure Live View Guard & Touch Sites */
#define ADDR_LV_DISP_MODE      0x026D1C64u    /* 0x026D1C58+0x0C: 2 = Playback, !=2 = Live View */
#define ADDR_GUI_SCREEN_BASE   0x04973AA0u    /* +0/+1/+2/+4==0 & +8==0x1001 => pure Live View */
#define AVIO_PLANE_HOOK_VA     0x004D4136u    /* bl 0x0056C3AE inside 0x004D40E8 (sole program caller) */
#define AVIO_PLANE_ORIG_HW0    0xF098u
#define AVIO_PLANE_ORIG_HW1    0xF93Au

#define TPL_GET_TOUCH_VA       0x0057A948u    /* uint32_t TPL_GetTouch(void *buf, uint32_t arg1) */
#define TOUCH_POLL_HOOK_VA     0x00224D6Au    /* bl 0x0057A948 (sole firmware caller) */
#define TOUCH_POLL_ORIG_HW0    0xF355u
#define TOUCH_POLL_ORIG_HW1    0xFDEDu

/* Verified MC892 V2.40 Setup -> Others -> Online Manual Menu Entry Hook */
#define ONLINE_MANUAL_FN_VA    0x006550C6u    /* void online_manual_open(uint32_t mode, uint32_t flag) */
#define ONLINE_MANUAL_HOOK_VA  0x005CAFD4u    /* bl 0x006550C6 (Setup menu Online Manual click) */
#define ONLINE_MANUAL_ORIG_HW0 0xF08Au
#define ONLINE_MANUAL_ORIG_HW1 0xF877u

/* Verified MC892 V2.40 postboot1 OSD localized string lookup hooks (zero osdover writes!) */
#define S1_OSD_STR_ID_ONLINE_MANUAL 0x084Fu   /* 2127: 在线使用手册 / 線上手冊 / Online Manual */
#define OSD_GET_CHAR_VA        0x01032B0Eu    /* movw r2, #0x3045 (0xF243 0x0245) */
#define OSD_GET_CHAR_ORIG_HW0  0xF243u
#define OSD_GET_CHAR_ORIG_HW1  0x0245u
#define OSD_GET_STR_VA         0x01032B40u    /* movw r1, #0x3045 (0xF243 0x0145) */
#define OSD_GET_STR_ORIG_HW0   0xF243u
#define OSD_GET_STR_ORIG_HW1   0x0145u

/* Verified MC892 V2.40 Video Rec-Quality Menu Template Pointers & Visibility Updater (400M ALL-I) */
#define VID_QID_ALLOW_FN_VA    0x004E4566u    /* int is_qid_allowed(uint32_t qid) */
#define VID_MENU_SET_VIS_VA    0x00422AF0u    /* void set_menu_vis(uint32_t qid, uint32_t vis, void *tbl) */
#define VID_RECQ_UPDATER_VA    0x004170B8u    /* void recq_menu_vis_update(void) */
#define VID_RECQ_SITE1_VA      0x003FB0FAu    /* bl 0x004170B8 */
#define VID_RECQ_SITE1_HW0     0xF01Bu
#define VID_RECQ_SITE1_HW1     0xFFDDu
#define VID_RECQ_SITE2_VA      0x0041812Eu    /* b.w 0x004170B8 */
#define VID_RECQ_SITE2_HW0     0xF7FEu
#define VID_RECQ_SITE2_HW1     0xBFC3u
#define VID_RECQ_SITE3_VA      0x0062AAF4u    /* bl 0x004170B8 */
#define VID_RECQ_SITE3_HW0     0xF5ECu
#define VID_RECQ_SITE3_HW1     0xFAE0u
#define VID_MENU_PTR_NTSC_A    0x004E4A0Cu    /* stock -> 0x00C405F8 (29 pairs) */
#define VID_MENU_PTR_MIXED     0x004E4A10u    /* stock -> 0x00C4066E (47 pairs) */
#define VID_MENU_PTR_24HZ      0x004E4A14u    /* stock -> 0x00C4072C (9 pairs) */
#define VID_MENU_PTR_PAL_A     0x004E4A18u    /* stock -> 0x00C40964 (18 pairs) */
#define VID_MENU_PTR_NTSC_B    0x004ADB48u    /* stock -> 0x00C405F8 */
#define VID_MENU_PTR_PAL_B     0x004ADB4Cu    /* stock -> 0x00C40964 */
#define VID_STOCK_TBL_NTSC     0x00C405F8u
#define VID_STOCK_TBL_MIXED    0x00C4066Eu
#define VID_STOCK_TBL_24HZ     0x00C4072Cu
#define VID_STOCK_TBL_PAL      0x00C40964u
/* Verified MC892 V2.40 QID -> Rec Format classifier jump-table (0x0058EB28, index = qid - 2) */
#define VID_FMT_CLF_JTBL_VA    0x0058EB44u
#define VID_FMT_CLF_STOCK_VAL  0x00000372u    /* bx lr (returns 0 = invalid/default) */
#define VID_FMT_CLF_MOV_VAL    0x00000378u    /* movs r0, #6; bx lr (returns 6 = MOV) */
/* Verified MC892 V2.40 RAM 40B video quality table (0x026D3464, lookup 0x004C07AC)
 * and system frequency word (0x026D934C: 0=59.94Hz NTSC, 1=50.00Hz PAL, 2=24.00Hz).
 * On PAL 50Hz (GK/EU) units, 0x8F/0x84/0x9B stock w[3]=3 (29.97p) causes a
 * clock-domain split-brain (0x004ACF10->2/25p vs 0x004C1B50->3/29.97p because
 * 0x0058EB28==6 skips PAL remap). Syncing w[3]: 3->2 matches stock PAL 25p MOV
 * (0xC9/0xDB/0xD7) so sensor, ISP, and VENC (0x200B/0x203A/0x2013) all run 25p. */
#define VID_SYS_FREQ_VA        0x026D934Cu
#define VID_RAM_40B_ROW_0x8F   0x026D4904u    /* idx=132, 4K 400M ALL-I:   w0=0x8F, w3@+12=3 */
#define VID_RAM_40B_ROW_0x84   0x026D4684u    /* idx=116, C4K 400M ALL-I:  w0=0x84, w3@+12=3 */
#define VID_RAM_40B_ROW_0x9B   0x026D4A94u    /* idx=142, 4K-A 400M ALL-I: w0=0x9B, w3@+12=3 */
#define VID_FPS_CODE_25P       2u
#define VID_FPS_CODE_2997P     3u

/* Verified MC892 V2.40 uiTSK dirty-flag commit_ui(), Queue 0x112 wake & 100 Hz heartbeat */
#define UI_COMMIT_FN_VA        0x0058421Cu    /* void commit_ui(void) -> sets [0x026D22A8+0x30]=1 */
#define UI_DIRTY_FLAG_VA       0x026D22D8u    /* [0x026D22A8 + 0x30]: immediate non-throttled dirty flag */
#define UI_DISPLAY_UPD_FN_VA   0x00584530u    /* void UI_DisplayUpdate(void) */
#define UI_HEARTBEAT_SITE_VA   0x002BD8ACu    /* uiTSK main loop: bl 0x00584530 */
#define UI_HEARTBEAT_STOCK_HW0 0xF2C6u
#define UI_HEARTBEAT_STOCK_HW1 0xFE40u
#define UI_SND_MSG_FN_VA       0x00554640u    /* int snd_msg(qid, w0, w1, w4, w2, w3, 0, timeout) */
#define UI_QUEUE_ID            0x0112u        /* uiTSK message queue (0x002BD838) */
#define UI_WAKE_NOOP_MSG2      0x00124113u    /* Verified no-op msg[2] in 0x002BD320 (returns 1) */

/* Extended RPC subcommands (0x01..0x07 remain 100% compatible with lut39.h) */
#define RPC_SUB_JPG_ENABLE     0x10u          /* arg8: 0=off, 1=on (hooks CDU Site A/B on demand) */
#define RPC_SUB_LAYER_LOAD     0x11u          /* arg8: layer_idx (0..2), len: S1L1 v2 len @ STAGE_S1L_V2 */
#define RPC_SUB_LAYER_PCT      0x12u          /* arg8: layer_idx (0..2), msg[6]: pct (0..100) */
#define RPC_SUB_CHAIN_COMMIT   0x13u          /* arg8: out_mask (0x7), compose 0..2 layers -> 17^3 + beef9 */
#define RPC_SUB_JPG_DIAG       0x14u          /* return latest CDU hook baked counter */
#define RPC_SUB_REC_UNLIMIT    0x15u          /* arg8: 0=stock duration, 1=6K/4K unlimited (RAM-only) */
#define RPC_SUB_UI_ENABLE      0x16u          /* arg8: 0=off, 1=on (hooks OpenVG swap + Right-long key) */
#define RPC_SUB_SD_RESCAN      0x17u          /* rescan A:\LUT\*.S1L & B:\LUT\*.S1L; returns count */
#define RPC_SUB_VID_400M       0x18u          /* arg8: 0=stock, 1=unlock 400M 4:2:2 10-bit ALL-I (RAM-only) */

#define LUT_V2_MAX_LAYERS      3u
#define CDU_DIAG_RING_MAX      8u

struct cdu_diag_rec {
    uint8_t  site;       /* 'A' or 'B' */
    uint8_t  status;     /* 0=baked, 1=off, 2=kind/mode, 3=geom, 4=addr, 5=dup, 6=xoff */
    uint8_t  fmt_48;     /* 0=NV12, !=0=NV16 */
    uint8_t  cached;     /* bit0=y_cached, bit1=c_cached */
    uint16_t w;
    uint16_t h;
    uint16_t y_stride;
    uint16_t c_stride;
    uint32_t y_addr;
    uint32_t c_addr;
    uint32_t y_va;
    uint32_t c_va;
};

struct lut_v2_state {
    uint32_t magic;                  /* 0x32563153 "S1V2" */
    volatile uint32_t jpg_enabled;   /* 1 = bake still JPEG via CDU Site A/B */
    volatile uint32_t cdu_hooked;    /* 1 = Site A/B patched */
    volatile uint32_t rec_unlimited; /* 1 = 6K/4K duration cap relaxed in RAM */
    volatile uint32_t ui_enabled;    /* 1 = OpenVG HUD + Right-long key hooks armed */
    volatile uint32_t ui_hooked;     /* 1 = EGL swap + key filter patched */
    volatile uint32_t ui_busy;       /* atomic in-flight counter for UI hooks */
    volatile uint32_t egl_calls;     /* total egl_swap_hook_c invocations */
    volatile uint32_t key_calls;     /* total key_filter_hook_c invocations */
    uint32_t last_sw;                /* last eglQuerySurface width */
    uint32_t last_sh;                /* last eglQuerySurface height */
    uint32_t last_key_pkt[8];        /* last non-zero Q274 pkt[0..7] */
    volatile uint32_t cdu_busy;      /* atomic in-flight counter for safe unload */
    uint32_t dither_en;              /* 1 = 2x2 Bayer dithering */
    uint32_t active_lut_ready;       /* 1 = g_active_lut valid */
    uint32_t layer_ready[LUT_V2_MAX_LAYERS];
    uint32_t layer_pct[LUT_V2_MAX_LAYERS];
    uint32_t calls_a;
    uint32_t calls_b;
    uint32_t calls_c;
    uint32_t jpg_baked;
    uint32_t last_skip;
    uint32_t prev_y_va;
    uint32_t prev_c_va;
    uint32_t prev_w;
    uint32_t prev_h;
    uint32_t sample_before;          /* mid-frame (Y | Cb<<8 | Cr<<16) before LUT */
    uint32_t sample_after;           /* mid-frame (Y | Cb<<8 | Cr<<16) after LUT */
    uint32_t diag_wr;
    struct cdu_diag_rec diag[CDU_DIAG_RING_MAX];
};

uint32_t cdu_hook_a_c(void *param);
uint32_t cdu_hook_b_c(void *param);
uint32_t cdu_hook_c_c(void *param);
uint32_t cdu_hook_a_entry(void *param);
uint32_t cdu_hook_b_entry(void *param);
uint32_t cdu_hook_c_entry(void *param);
void     egl_swap_hook_c(void *dpy, void *surf);
uint32_t egl_swap_hook_entry(void *dpy, void *surf);
void     key_filter_hook_c(uint32_t *pkt);
void     key_filter_hook_entry(uint32_t *pkt);
void     avio_plane_hook_c(uint32_t out_ch, uint32_t type, uint32_t id, uint32_t refresh);
void     avio_plane_hook_entry(uint32_t out_ch, uint32_t type, uint32_t id, uint32_t refresh);
uint32_t touch_poll_hook_c(void *buf, uint32_t arg1);
uint32_t touch_poll_hook_entry(void *buf, uint32_t arg1);
void     online_manual_hook_c(uint32_t mode, uint32_t flag);
void     online_manual_hook_entry(uint32_t mode, uint32_t flag);
void     recq_updater_hook_c(void);
void     recq_updater_hook_entry(void);
void     ui_heartbeat_hook_c(void);
void     ui_heartbeat_hook_entry(void);
void     osd_get_char_hook_entry(void);
void     osd_get_str_hook_entry(void);

#endif /* S1_LUT_V2_H */
