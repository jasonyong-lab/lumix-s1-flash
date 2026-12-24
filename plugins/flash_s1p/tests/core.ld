/* SPDX-License-Identifier: GPL-2.0-only
 * Test-only ELF mapping for the external Lutista+ Core. Not a boot image. */
ENTRY(s1_core_main)
MEMORY { stage (rwx) : ORIGIN = 0x00e00000, LENGTH = 256K }
PHDRS { code PT_LOAD FLAGS(5); vars PT_LOAD FLAGS(6); }
SECTIONS
{
  .text : { KEEP(*(.text.s1_core_main)) *(.text*) *(.rodata*) } > stage :code
  .data : { *(.data*) } > stage :vars
  .bss (NOLOAD) : { *(.bss*) *(COMMON) } > stage :vars
  /DISCARD/ : { *(.ARM.exidx*) *(.ARM.extab*) *(.comment) *(.note*) *(.ARM.attributes) }
}
