/* Flat little-endian image. The Python packer prefixes the wire header. */
ENTRY(mc892_plugin_entry)
SECTIONS
{
    . = MC892_LINK_BASE;
    __image_start = .;
    .text : { *(.text.mc892_plugin_entry) *(.text .text.*) }
    .rodata : { *(.rodata .rodata.*) }
    .mc892_caps : { KEEP(*(.mc892_caps)) }
    .data : { *(.data .data.*) *(.got .got.*) }
    .image_end : { BYTE(0); . = ALIGN(16); }
    __image_end = .;
    .bss (NOLOAD) : {
        *(.bss .bss.*) *(COMMON)
        . = ALIGN(16);
    }
    __bss_end = .;

    /DISCARD/ : { *(.comment .note.GNU-stack .ARM.exidx* .ARM.extab*) }
}

ASSERT(SIZEOF(.mc892_caps) == 4, "declare exactly one MC892_RT_PLUGIN capability word")
ASSERT((__image_end - __image_start) <= (16384 - 48), "flat plugin code/data exceeds limit")
ASSERT((__bss_end - __image_end) <= 16384, "plugin BSS exceeds limit")
ASSERT(ALIGNOF(.text) <= 16 && ALIGNOF(.rodata) <= 16 && ALIGNOF(.data) <= 16 &&
       ALIGNOF(.bss) <= 16, "runtime section alignment exceeds 16 bytes")
