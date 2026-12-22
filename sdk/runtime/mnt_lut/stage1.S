/* DC-S1 (MC892 V2.40) Hardened Stage-1 Block-Write Stub.
 *
 * Link range: 0x00E04054..0x00E040AB (<= 88 B budget, 80 B actual).
 * Entered from the cold opcode-0x3A handler entry at 0x01C52600
 * (patched from stock `e92d 4ff1` to `f5b1 9528` = `b.w 0x00E04054`;
 * 0x01C53C60 stays untouched so no hot I-Cache line is ever patched).
 *
 * Entry register contract (0x01C53C6A -> 0x01C53A90 -> 0x01C53C60):
 *   r0 = r5 = 0x0562A36C (copied RX frame buffer)
 *   r4 = 1, r6 = 0x0552F43C, r7..r11 preserved, lr = 0x01C53C89
 *
 * Frame format:
 *   [0..2]=01 00 FF  [3]=0x3A  [4]=sub  [5]=arg8  [6..7]=len(le16)
 *   [8..11]=dst(le32)  [12..12+len)=data
 *
 * Behavior:
 *   - sub == 0x01: self-contained copy data[0..len) -> dst, clean D-cache to
 *     PoU (0x005B767D), broadcast SMP ICIALLUIS + BPIALLIS + dsb + isb,
 *     publish u16[0x0562A2CC+2]=3 / +4=2, and tail-call stock 0x01C52378.
 *   - sub != 0x01: tail-branch directly to Stage-2 at 0x00E040AC.
 */
    .syntax unified
    .arch armv7-a
    .thumb

    .section .text.stage1_entry, "ax", %progbits
    .align 2
    .global stage1_entry
    .type   stage1_entry, %function
    .thumb_func
stage1_entry:
    ldrb    r1, [r0, #4]          /* sub                                   */
    cmp     r1, #1
    bne.w   stage2_entry          /* 0x00E040AC                            */
    push    {r4, lr}
    ldrh    r1, [r0, #6]          /* len (le16)                            */
    ldr     r4, [r0, #8]          /* dst                                   */
    adds    r0, r0, #12           /* src = frame + 12                      */
    mov     r2, r1                /* save len for cache_clean_range (r2)   */
    cbz     r1, 2f                /* allow len == 0 as pure cache-sync     */
1:
    subs    r1, r1, #1
    ldrb    r3, [r0, r1]
    strb    r3, [r4, r1]
    bne     1b
2:
    mov     r0, r4                /* r0 = dst, r2 = len                    */
    bl      cache_clean_range     /* 0x005B767D: 64 B align + D-clean PoU  */
    movs    r0, #0
    dsb     sy
    mcr     p15, 0, r0, c7, c1, 0 /* ICIALLUIS (4-core SMP I-cache inv)    */
    mcr     p15, 0, r0, c7, c1, 6 /* BPIALLIS  (4-core SMP BTB inv)        */
    dsb     sy
    isb
    pop.w   {r4, lr}
    sub.w   r2, r5, #160          /* r2 = 0x0562A36C - 0xA0 = 0x0562A2CC   */
    movs    r3, #3
    strh    r3, [r2, #2]          /* [0x0562A2CC+2] = 3 (reply ready)      */
    movs    r3, #2
    strh    r3, [r2, #4]          /* [0x0562A2CC+4] = 2 (matches stock 9C) */
    mov     r0, r5                /* r0 = 0x0562A36C                       */
    movs    r1, #0                /* status byte = 0x00 (OK)               */
    b.w     success_reply         /* 0x01C52378 -> 16 B reply + ret to lr  */
    .size   stage1_entry, . - stage1_entry

    .thumb_set stage2_entry,      0x00E040AC
    .thumb_set cache_clean_range, 0x005B767D
    .thumb_set success_reply,     0x01C52378
