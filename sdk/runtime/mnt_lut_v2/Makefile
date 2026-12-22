# DC-S1 (MC892 V2.40) Stage-2 v2 Volatile RAM Resident Runtime (Live View + Still JPEG 17^3 + Multi-LUT).
# Build outputs stay in ignored build/ (never commit *.bin files).
CC      := arm-none-eabi-gcc
LD      := arm-none-eabi-ld
OBJCOPY := arm-none-eabi-objcopy
NM      := arm-none-eabi-nm
SIZE    := arm-none-eabi-size
OUT     ?= build

USE_NEON   ?= 1
HAVE_BEEF9 ?= 1

REF_DIR := ../../../tools/lut_codec/ycbcr17_ref
UI_DIR  := ../../../tools/ui_engine

BASE_CFLAGS := -std=c99 -Wall -Wextra -Werror -mcpu=cortex-a7 -mthumb \
               -ffreestanding -fno-builtin -fno-tree-loop-distribute-patterns -fno-pic \
               -fno-unwind-tables -fno-asynchronous-unwind-tables \
               -ffunction-sections -fdata-sections

SOFT_CFLAGS := $(BASE_CFLAGS) -mfloat-abi=soft -Os \
               -DS1_V2_USE_NEON=$(USE_NEON) -DS1_V2_HAVE_BEEF9=$(HAVE_BEEF9)
NEON_CFLAGS := $(BASE_CFLAGS) -mfpu=neon -mfloat-abi=softfp -O3
ASM_FLAGS   := -mcpu=cortex-a7 -mthumb -mfpu=neon -mfloat-abi=softfp -DS1_V2_USE_NEON=$(USE_NEON)
LDFLAGS     := --build-id=none --no-undefined --fatal-warnings --no-warn-rwx-segments --gc-sections

OBJS := $(OUT)/cdu_hook_shim.o $(OUT)/lut_v2.o $(OUT)/flash_trace.o $(OUT)/flash_panel.o $(OUT)/lut17_core.o $(OUT)/lut17_chain.o $(OUT)/s1_ui.o
ifeq ($(USE_NEON),1)
OBJS += $(OUT)/lut17_neon.o
endif
ifeq ($(HAVE_BEEF9),1)
OBJS += $(OUT)/lut17_beef9.o
endif

.PHONY: all clean syms
all: $(OUT)/stage2_v2.bin syms $(OUT)/stage2_v2.manifest.json

$(OUT)/cdu_hook_shim.o: cdu_hook_shim.S | $(OUT)
	$(CC) $(ASM_FLAGS) -c $< -o $@

$(OUT)/flash_panel.o: flash_panel.c flash_panel.h flash_trace.h | $(OUT)
	$(CC) $(SOFT_CFLAGS) -c $< -o $@

$(OUT)/flash_trace.o: flash_trace.c flash_trace.h flash_panel.h | $(OUT)
	$(CC) $(SOFT_CFLAGS) -c $< -o $@

$(OUT)/lut_v2.o: lut_v2.c lut_v2.h ../../include/mc892_plugin_abi.h flash_panel.h $(UI_DIR)/s1_ui.h flash_trace.h ../mnt_lut/lut39.h | $(OUT)
	$(CC) $(SOFT_CFLAGS) -c $< -o $@

$(OUT)/lut17_core.o: $(REF_DIR)/lut17_core.c $(REF_DIR)/lut17_core.h | $(OUT)
	$(CC) $(BASE_CFLAGS) -mfloat-abi=soft -O2 -c $< -o $@

$(OUT)/lut17_chain.o: $(REF_DIR)/lut17_chain.c $(REF_DIR)/lut17_chain.h | $(OUT)
	$(CC) $(BASE_CFLAGS) -mfloat-abi=soft -O2 -c $< -o $@

$(OUT)/lut17_neon.o: $(REF_DIR)/lut17_neon.c $(REF_DIR)/lut17_neon.h | $(OUT)
	$(CC) $(NEON_CFLAGS) -c $< -o $@

$(OUT)/lut17_beef9.o: $(REF_DIR)/lut17_beef9.c $(REF_DIR)/lut17_beef9.h | $(OUT)
	$(CC) $(BASE_CFLAGS) -mfloat-abi=soft -O2 -c $< -o $@

$(OUT)/s1_ui.o: $(UI_DIR)/s1_ui.c $(UI_DIR)/s1_ui.h flash_panel.h flash_trace.h | $(OUT)
	$(CC) $(BASE_CFLAGS) -mfloat-abi=soft -Os -DS1_FLASH_PANEL -I. -c $< -o $@

$(OUT)/stage2_v2.elf: $(OBJS) stage2_v2.ld
	$(LD) -T stage2_v2.ld $(LDFLAGS) -Map=$(OUT)/stage2_v2.map -o $@ $(OBJS)

$(OUT)/stage2_v2.bin: $(OUT)/stage2_v2.elf
	$(OBJCOPY) -O binary $< $@
	$(SIZE) $<

syms: $(OUT)/stage2_v2.syms

$(OUT)/stage2_v2.syms: $(OUT)/stage2_v2.elf
	$(NM) -n -S $< > $(OUT)/stage2_v2.syms

$(OUT)/stage2_v2.manifest.json: ../../../tools/usb_transport/flash_manifest.py $(OUT)/stage2_v2.bin $(OUT)/stage2_v2.elf $(OUT)/stage2_v2.syms
	python ../../../tools/usb_transport/flash_manifest.py --build $(OUT) --write

$(OUT):
	python -c "from pathlib import Path; Path(r'$(OUT)').mkdir(parents=True, exist_ok=True)"

clean:
	rm -rf $(OUT)
