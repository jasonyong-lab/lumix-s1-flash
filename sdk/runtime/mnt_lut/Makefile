# DC-S1 (MC892 V2.40) hardened two-stage resident LUT payload.
# Build outputs stay in ignored build/ (never commit *.bin files).
CC      := arm-none-eabi-gcc
LD      := arm-none-eabi-ld
OBJCOPY := arm-none-eabi-objcopy
NM      := arm-none-eabi-nm
SIZE    := arm-none-eabi-size
OUT     ?= build

CFLAGS  := -std=c11 -Wall -Wextra -Werror -mcpu=cortex-a7 -mthumb -mfloat-abi=soft -Os \
           -ffreestanding -fno-builtin -fno-tree-loop-distribute-patterns -fno-pic \
           -fno-unwind-tables -fno-asynchronous-unwind-tables \
           -ffunction-sections -fdata-sections
LDFLAGS := --build-id=none --no-undefined --fatal-warnings --no-warn-rwx-segments

.PHONY: all clean
all: $(OUT)/stage1.bin $(OUT)/stage2.bin syms

$(OUT)/stage1.o: stage1.S | $(OUT)
	$(CC) -mcpu=cortex-a7 -mthumb -mfloat-abi=soft -c $< -o $@

$(OUT)/stage1.elf: $(OUT)/stage1.o stage1.ld
	$(LD) -T stage1.ld $(LDFLAGS) -Map=$(OUT)/stage1.map -o $@ $<

$(OUT)/stage1.bin: $(OUT)/stage1.elf
	$(OBJCOPY) -O binary $< $@
	$(SIZE) $<

$(OUT)/lut39.o: lut39.c lut39.h | $(OUT)
	$(CC) $(CFLAGS) -c $< -o $@

$(OUT)/stage2_shim.o: stage2_shim.S | $(OUT)
	$(CC) -mcpu=cortex-a7 -mthumb -mfloat-abi=soft -c $< -o $@

$(OUT)/stage2.elf: $(OUT)/lut39.o $(OUT)/stage2_shim.o stage2.ld
	$(LD) -T stage2.ld $(LDFLAGS) -Map=$(OUT)/stage2.map -o $@ $(OUT)/stage2_shim.o $(OUT)/lut39.o

$(OUT)/stage2.bin: $(OUT)/stage2.elf
	$(OBJCOPY) -O binary $< $@
	$(SIZE) $<

syms: $(OUT)/stage1.elf $(OUT)/stage2.elf
	$(NM) -n -S $(OUT)/stage1.elf > $(OUT)/stage1.syms
	$(NM) -n -S $(OUT)/stage2.elf > $(OUT)/stage2.syms

$(OUT):
	mkdir -p $(OUT)

clean:
	rm -rf $(OUT)
