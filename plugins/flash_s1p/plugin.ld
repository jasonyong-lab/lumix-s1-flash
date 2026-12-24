/* SPDX-License-Identifier: GPL-2.0-only */
ENTRY(plugin_init)
MEMORY { slot (rwx) : ORIGIN = 0x00e90000, LENGTH = 64K }
PHDRS { code PT_LOAD FLAGS(5); vars PT_LOAD FLAGS(6); }
SECTIONS
{
  .text : { KEEP(*(.text.plugin_init)) *(.text*) *(.rodata*) } > slot :code
  .data : { *(.data*) } > slot :vars
  .bss (NOLOAD) : { *(.bss*) *(COMMON) . = ALIGN(4); __bss_end = .; } > slot :vars
  /DISCARD/ : { *(.ARM.exidx*) *(.ARM.extab*) *(.comment) *(.note*) *(.ARM.attributes) }
}
ASSERT(__bss_end <= ORIGIN(slot) + LENGTH(slot), "FLASH exceeds plugin slot")
