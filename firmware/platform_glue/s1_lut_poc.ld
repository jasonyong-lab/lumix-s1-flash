/* Fixed-address GDB image. The loader zeros [__bss_start, __bss_end). */
INCLUDE s1_symbols.ld
ENTRY(mc892_plugin_entry)

SECTIONS
{
    . = RESIDENT_BASE;
    __image_start = .;
    .text : { KEEP(*(.text.mc892_plugin_entry)) *(.text .text.*) }
    .rodata : { *(.rodata .rodata.*) }
    .mc892_caps : { KEEP(*(.mc892_caps)) }
    .data : { *(.data .data.*) . = ALIGN(16); }
    __image_end = .;
    .bss (NOLOAD) : {
        __bss_start = .;
        *(.bss .bss.*) *(COMMON)
        . = ALIGN(16);
        __bss_end = .;
    }

    /DISCARD/ : { *(.comment .note.GNU-stack .ARM.exidx* .ARM.extab*) }
}

ASSERT((mc892_plugin_entry & ~1) == __image_start, "the SDK entry must be first")
ASSERT(SIZEOF(.mc892_caps) == 4, "declare one SDK capability word")
ASSERT(__bss_start == __image_end, "the zero range must follow the flat image")
ASSERT(__bss_end - RESIDENT_BASE <= RESIDENT_SPAN, "the plugin must fit the resident window")
