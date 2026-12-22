/* DC-S1 (MC892 V2.40) Stage-2 v2 linker script (FDL CJK UI + SD Catalog + 17^3 JPEG).
 *
 * Fits inside verified RW+X 1 MiB section 0x00E00000..0x00EFFFFF (L1 desc 0x00E15C06):
 *   0x00E040AC..0x00E0FFFF : .text + .rodata + .data (<= 48,980 B)
 *   0x00E10000..0x00E37FFF : .bss (<= 163,840 B; snapshots + 3x 17^3 + active 17^3 + beef9 + 64-LUT SD catalog + UI)
 *   0x00E38000..0x00E3DFFF : .s1l v2 staging buffer (24 KiB, outside .bss)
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

    .bss 0x00E10000 (NOLOAD) : {
        __bss_start = .;
        *(.bss .bss.*) *(COMMON)
        . = ALIGN(4);
        __bss_end = .;
    }
    /DISCARD/ : { *(.ARM.exidx*) *(.ARM.extab*) *(.ARM.attributes) *(.comment)
                  *(.note*) *(.rel.*) }
}
ASSERT(__stage2_start == 0x00E040AC, "stage2_v2 base must be 0x00E040AC")
ASSERT(__stage2_end <= 0x00E10000, "stage2_v2 text+rodata exceeds 48980 B budget")
ASSERT(__bss_end <= 0x00E38000, "stage2_v2 bss must end before 0x00E38000 staging")
