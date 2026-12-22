/* Standalone A32 guest for QEMU virt-11.1, using its first PL011 UART. */
.syntax unified
.arm
.section .text
.global _start
_start:
    ldr r0, =0x09000000
    adr r1, marker
next_char:
    ldrb r2, [r1], #1
    cmp r2, #0
    beq done
wait_tx:
    ldr r3, [r0, #0x18]      /* UARTFR.TXFF */
    tst r3, #0x20
    bne wait_tx
    str r2, [r0]             /* UARTDR */
    b next_char
done:
    mov r0, #0x18            /* A32 semihosting SYS_EXIT */
    ldr r1, =0x20026         /* ADP_Stopped_ApplicationExit */
    svc #0x123456
    b .                      /* A missing exit is caught by the host timeout. */
marker:
    .asciz "S1LAB_ARM_VIRT_OK\n"
