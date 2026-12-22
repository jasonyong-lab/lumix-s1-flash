/* DC-S1 (MC892 V2.40) Stage-2 entry shim at 0x00E040AC: preserve r4..r11/lr
 * across the C dispatcher, then return on the stock dispatcher continuation
 * 0x01C53C88 (verifies [0x0562A2CC+2] == 3, pops r4..r6, returns r0 = r4 = 1).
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

    .thumb_set stock_dispatch_return, 0x01C53C88
