/* DC-S1 (MC892 V2.40) Stage-2 v2 entry & AAPCS-safe CDU Site A/B hook shims.
 *
 * Site A (0x0059D72C) and Site B (0x0065E1B0) both call 0x005E078E(void *param)
 * via Thumb-2 BL. Our shims preserve callee-saved core registers (plus NEON D0-D15
 * when compiled with -DS1_V2_USE_NEON=1), run the C pre-encode baking hook, and
 * tail-call/call the stock 0x005E078E encoder with original r0=param intact.
 */
    .syntax unified
    .arch armv7-a
    .thumb

    .section .text.stage2_entry, "ax", %progbits
    .align 2
    .global stage2_entry
    .type   stage2_entry, %function
    .thumb_func
stage2_entry:
    push.w  {r4-r11, lr}
    sub     sp, sp, #4
    bl      lut39_dispatch
    add     sp, sp, #4
    pop.w   {r4-r11, lr}
    b.w     stock_dispatch_return
    .size   stage2_entry, . - stage2_entry

    .section .text.cdu_hook_shims, "ax", %progbits
    .align 2
    .global cdu_hook_a_entry
    .type   cdu_hook_a_entry, %function
    .thumb_func
cdu_hook_a_entry:
    push.w  {r0-r3, r4, lr}
#if defined(S1_V2_USE_NEON) && (S1_V2_USE_NEON != 0)
    vpush   {d0-d15}
#endif
    bl      cdu_hook_a_c
#if defined(S1_V2_USE_NEON) && (S1_V2_USE_NEON != 0)
    vpop    {d0-d15}
#endif
    pop.w   {r0-r3, r4, lr}
    b.w     stock_cdu_enc_core
    .size   cdu_hook_a_entry, . - cdu_hook_a_entry

    .align 2
    .global cdu_hook_b_entry
    .type   cdu_hook_b_entry, %function
    .thumb_func
cdu_hook_b_entry:
    push.w  {r0-r3, r4, lr}
#if defined(S1_V2_USE_NEON) && (S1_V2_USE_NEON != 0)
    vpush   {d0-d15}
#endif
    bl      cdu_hook_b_c
#if defined(S1_V2_USE_NEON) && (S1_V2_USE_NEON != 0)
    vpop    {d0-d15}
#endif
    pop.w   {r0-r3, r4, lr}
    b.w     stock_cdu_enc_core
    .size   cdu_hook_b_entry, . - cdu_hook_b_entry

    .align 2
    .global cdu_hook_c_entry
    .type   cdu_hook_c_entry, %function
    .thumb_func
cdu_hook_c_entry:
    push.w  {r0-r3, r4, lr}
#if defined(S1_V2_USE_NEON) && (S1_V2_USE_NEON != 0)
    vpush   {d0-d15}
#endif
    bl      cdu_hook_c_c
#if defined(S1_V2_USE_NEON) && (S1_V2_USE_NEON != 0)
    vpop    {d0-d15}
#endif
    pop.w   {r0-r3, r4, lr}
    b.w     stock_cdu_enc_core
    .size   cdu_hook_c_entry, . - cdu_hook_c_entry

    .align 2
    .global egl_swap_hook_entry
    .type   egl_swap_hook_entry, %function
    .thumb_func
egl_swap_hook_entry:
    push.w  {r0-r3, r4, lr}
    bl      egl_swap_hook_c
    pop.w   {r0-r3, r4, lr}
    b.w     stock_egl_swap_buffers
    .size   egl_swap_hook_entry, . - egl_swap_hook_entry

    .align 2
    .global key_filter_hook_entry
    .type   key_filter_hook_entry, %function
    .thumb_func
key_filter_hook_entry:
    push.w  {r0-r3, r4, lr}
    bl      key_filter_hook_c
    pop.w   {r0-r3, r4, lr}
    b.w     stock_key_filter_core
    .size   key_filter_hook_entry, . - key_filter_hook_entry

    .align 2
    .global avio_plane_hook_entry
    .type   avio_plane_hook_entry, %function
    .thumb_func
avio_plane_hook_entry:
    push.w  {r4, lr}
    bl      avio_plane_hook_c
    pop.w   {r4, pc}
    .size   avio_plane_hook_entry, . - avio_plane_hook_entry

    .align 2
    .global touch_poll_hook_entry
    .type   touch_poll_hook_entry, %function
    .thumb_func
touch_poll_hook_entry:
    push.w  {r4, lr}
    bl      touch_poll_hook_c
    pop.w   {r4, pc}
    .size   touch_poll_hook_entry, . - touch_poll_hook_entry

    .align 2
    .global online_manual_hook_entry
    .type   online_manual_hook_entry, %function
    .thumb_func
online_manual_hook_entry:
    push.w  {r4, lr}
    bl      online_manual_hook_c
    pop.w   {r4, pc}
    .size   online_manual_hook_entry, . - online_manual_hook_entry

    .align 2
    .global recq_updater_hook_entry
    .type   recq_updater_hook_entry, %function
    .thumb_func
recq_updater_hook_entry:
    push.w  {r4, lr}
    bl      recq_updater_hook_c
    pop.w   {r4, pc}
    .size   recq_updater_hook_entry, . - recq_updater_hook_entry

    .align 2
    .global ui_heartbeat_hook_entry
    .type   ui_heartbeat_hook_entry, %function
    .thumb_func
ui_heartbeat_hook_entry:
    push.w  {r4, lr}
    bl      ui_heartbeat_hook_c
    pop.w   {r4, pc}
    .size   ui_heartbeat_hook_entry, . - ui_heartbeat_hook_entry

/* Pure-RAM OSD string rename hooks (postboot1 0x01032B0E & 0x01032B40):
 * Intercepts str_id == 0x084F ("在线使用手册" / "線上手冊" / "Online Manual") when
 * g_osd_str_enabled != 0 and returns UTF-16LE "Lumix S1 Mod". Zero osdover writes. */
    .align 2
    .global osd_get_str_hook_entry
    .type   osd_get_str_hook_entry, %function
    .thumb_func
osd_get_str_hook_entry:
    movw    r1, #0x084F
    cmp     r0, r1
    bne     .Losd_str_orig
    ldr     r2, =g_osd_str_enabled
    ldr     r2, [r2]
    cbz     r2, .Losd_str_orig
    ldr     r0, =k_menu_title_s1mod
    bx      lr
.Losd_str_orig:
    movw    r1, #0x3045
    b.w     stock_osd_get_str_cont
    .size   osd_get_str_hook_entry, . - osd_get_str_hook_entry

    .align 2
    .global osd_get_char_hook_entry
    .type   osd_get_char_hook_entry, %function
    .thumb_func
osd_get_char_hook_entry:
    movw    r2, #0x084F
    cmp     r0, r2
    bne     .Losd_char_orig
    ldr     r3, =g_osd_str_enabled
    ldr     r3, [r3]
    cbz     r3, .Losd_char_orig
    cmp     r1, #12
    bhi     .Losd_char_nul
    ldr     r2, =k_menu_title_s1mod
    ldrh.w  r0, [r2, r1, lsl #1]
    bx      lr
.Losd_char_nul:
    movs    r0, #0
    bx      lr
.Losd_char_orig:
    movw    r2, #0x3045
    b.w     stock_osd_get_char_cont
    .size   osd_get_char_hook_entry, . - osd_get_char_hook_entry

    .section .rodata.s1mod_title, "a", %progbits
    .align 2
k_menu_title_s1mod:
    .hword  'L','u','m','i','x',' ','S','1',' ','M','o','d',0

    .thumb_set stock_dispatch_return,   0x01C53C88
    .thumb_set stock_cdu_enc_core,      0x005E00E0
    .thumb_set stock_egl_swap_buffers,  0x0038F5E2
    .thumb_set stock_key_filter_core,   0x00403B6E
    .thumb_set stock_osd_get_char_cont, 0x01032B12
    .thumb_set stock_osd_get_str_cont,  0x01032B44
