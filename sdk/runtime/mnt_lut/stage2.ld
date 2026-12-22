/* DC-S1 Stage-2: text+rodata <= 0x00E040AC..0x00E046AF (1,540 B);
 * .bss 0x00E046B0..0x00E05FFF (6,480 B); .s1l staging at 0x00E06000..0x00E06BA7.
 */
ENTRY(stage2_entry)
SECTIONS
{
    .text 0x00E040AC : {
        __stage2_start = .;
        KEEP(*(.text.stage2_entry))
        *(.text .text.*)
    }
    .rodata : { *(.rodata .rodata.*) }
    .data : { *(.data .data.*) . = ALIGN(4); }
    __stage2_end = .;
    .bss 0x00E046B0 (NOLOAD) : {
        __bss_start = .;
        *(.bss .bss.*) *(COMMON)
        . = ALIGN(4);
        __bss_end = .;
    }
    /DISCARD/ : { *(.ARM.exidx*) *(.ARM.extab*) *(.ARM.attributes) *(.comment)
                  *(.note*) *(.rel.*) }
}
ASSERT(__stage2_start == 0x00E040AC, "stage2 base must be 0x00E040AC")
ASSERT(__stage2_end <= 0x00E046B0, "stage2 text+rodata exceeds the 1540 B budget")
ASSERT(__bss_end <= 0x00E06000, "bss must end by 0x00E06000")
