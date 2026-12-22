/* DC-S1 Stage-1: 0x00E04054..0x00E040AB (88 B budget, self-contained). */
ENTRY(stage1_entry)
SECTIONS
{
    .text 0x00E04054 : {
        __stage1_start = .;
        KEEP(*(.text.stage1_entry))
        *(.text .text.*)
        *(.rodata .rodata.*)
        __stage1_end = .;
    }
    /DISCARD/ : { *(.ARM.exidx*) *(.ARM.extab*) *(.ARM.attributes) *(.comment)
                  *(.note*) *(.rel.*) }
}
ASSERT(__stage1_start == 0x00E04054, "stage1 base must be 0x00E04054")
ASSERT(__stage1_end <= 0x00E040AC, "stage1 must stay inside 0x00E04054..0x00E040AB (88 B)")
