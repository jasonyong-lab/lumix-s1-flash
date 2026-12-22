ifneq ($(filter plugin-bin installer-src mc892p,$(MAKECMDGOALS)),)
OUT_DIR ?= /tmp/sim_diag/phase1_step5
endif
OUT_DIR ?= /tmp/sim_diag/phase1_step2
PY ?= /home/user/.conda/envs/deeplearning/bin/python3
# Fixed-address resident image: 11 KiB window inside the program erase tail.
RESIDENT_BASE ?= 0x00E04000
RESIDENT_SPAN ?= 0x2C00
ARM_CC := arm-none-eabi-gcc
ARM_LD := arm-none-eabi-ld
ARM_NM := arm-none-eabi-nm
ARM_OBJCOPY := arm-none-eabi-objcopy
COMMON_FLAGS := -std=c11 -Wall -Wextra -Werror
ARM_FLAGS := -mcpu=cortex-a7 -mthumb -mfloat-abi=soft -Os -ffreestanding \
	-fno-builtin -fno-tree-loop-distribute-patterns
# The host fixture uses the same 32-bit diagnostic addresses as the firmware.
HOST_FLAGS := -fno-pie -no-pie
HEADERS := s1_patch_sites.h ../../contracts/lut_wire_v1.h
PLUGIN_HEADERS := ../../sdk/runtime/mc892_rt_plugin.h ../../sdk/include/mc892_sdk.h
PLUGIN := $(OUT_DIR)/s1_lut_poc
INSTALLER_C := $(OUT_DIR)/s1_lut_poc_installer.c
INSTALLER_OUT := $(OUT_DIR)/installer
MC892P := $(OUT_DIR)/s1_lut_poc.mc892p

.PHONY: arm nm-check test sanitize plugin-bin installer-src mc892p

arm: $(OUT_DIR)/s1_glue.o

$(OUT_DIR)/s1_glue.o: s1_glue.c $(HEADERS) Makefile
	@mkdir -p $(@D)
	$(ARM_CC) -c $(COMMON_FLAGS) $(ARM_FLAGS) $< -o $@

nm-check: $(OUT_DIR)/s1_glue.o
	@undefined="$$( $(ARM_NM) -u $< )" || exit $$?; \
	printf '%s\n' "$$undefined" | awk 'NF { \
		count++; \
		if (NF != 2 || $$1 != "U" || $$2 !~ /^(s1_clean_dcache_range|s1_isp_lut_upload_raw|s1_ptp_cmd_rec|s1_ptp_resp_rec)$$/) { \
			print "Unexpected ARM undefined symbol: " $$0; failed = 1; \
		} \
	} END { if (failed) exit 1; printf "ARM undefined symbols: %d (allowlist passed)\n", count }'

test: $(OUT_DIR)/test_s1_glue
	$<

sanitize: $(OUT_DIR)/test_s1_glue_sanitize
	$<

$(OUT_DIR)/test_s1_glue: test_s1_glue.c s1_glue.c $(HEADERS) Makefile
	@mkdir -p $(@D)
	$(CC) $(COMMON_FLAGS) $(HOST_FLAGS) -O2 test_s1_glue.c s1_glue.c -o $@

$(OUT_DIR)/test_s1_glue_sanitize: test_s1_glue.c s1_glue.c $(HEADERS) Makefile
	@mkdir -p $(@D)
	$(CC) $(COMMON_FLAGS) $(HOST_FLAGS) -O1 -g -fno-omit-frame-pointer \
		-fsanitize=address,undefined -fno-sanitize-recover=all test_s1_glue.c s1_glue.c -o $@

plugin-bin: $(PLUGIN).bin
	@undefined="$$( $(ARM_NM) -u $(PLUGIN).elf )" || exit $$?; \
	if [ -n "$$undefined" ]; then printf '%s\n' "$$undefined"; exit 1; fi
	@printf 'Plugin undefined symbols: 0\n'

$(OUT_DIR)/s1_lut_poc_plugin.o: s1_lut_poc_plugin.c $(HEADERS) $(PLUGIN_HEADERS) Makefile
	@mkdir -p $(@D)
	$(ARM_CC) -c $(COMMON_FLAGS) $(ARM_FLAGS) -ffunction-sections $< -o $@

$(PLUGIN).elf $(PLUGIN).map &: s1_lut_poc.ld s1_symbols.ld $(OUT_DIR)/s1_lut_poc_plugin.o $(OUT_DIR)/s1_glue.o
	$(ARM_LD) -T s1_lut_poc.ld --defsym=RESIDENT_BASE=$(RESIDENT_BASE) \
		--defsym=RESIDENT_SPAN=$(RESIDENT_SPAN) --build-id=none --no-undefined \
		--fatal-warnings --no-warn-rwx-segments -Map=$(PLUGIN).map -o $(PLUGIN).elf \
		$(filter %.o,$^)

$(PLUGIN).bin: $(PLUGIN).elf $(PLUGIN).map
	$(ARM_OBJCOPY) -O binary $< $@

# Single-file PIC .mc892p installer generated from the fixed-address resident image.
$(INSTALLER_C): $(PLUGIN).elf $(PLUGIN).bin gen_mc892p_installer.py
	$(PY) gen_mc892p_installer.py --elf $(PLUGIN).elf --bin $(PLUGIN).bin --out $@

installer-src: $(INSTALLER_C)

$(MC892P): $(INSTALLER_C) ../../sdk/runtime/build_plugin.py
	$(PY) ../../sdk/runtime/build_plugin.py $(INSTALLER_C) --out $(INSTALLER_OUT)
	cp $(INSTALLER_OUT)/s1_lut_poc_installer.mc892p $@
	@printf 'mc892p: %s\n' "$$( wc -c < $@ )"

mc892p: $(MC892P)
