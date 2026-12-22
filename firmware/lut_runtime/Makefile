CC = gcc
AR ?= ar
ARM_PREFIX ?= arm-none-eabi-
# Match sdk/runtime/build_plugin.py: Cortex-A7, Thumb-2, soft-float.
ARM_CPU_FLAGS ?= -mcpu=cortex-a7 -mthumb -mfloat-abi=soft
BUILD_DIR ?= build

COMMON_FLAGS := -std=c11 -Os -Wall -Wextra -Werror -Wpedantic -ffreestanding -fno-builtin -fPIC
LIB_SOURCES := lut_runtime.c platform_hal.c vendor_cmd_router.c
HEADERS := lut_runtime.h platform_hal.h vendor_cmd_router.h ../../contracts/lut_wire_v1.h
HOST_OBJS := $(LIB_SOURCES:%.c=$(BUILD_DIR)/host/%.o)
DIAG_OBJS := $(LIB_SOURCES:%.c=$(BUILD_DIR)/diag/%.o)
ARM_OBJS := $(LIB_SOURCES:%.c=$(BUILD_DIR)/arm/%.o)
HOST_LIB := $(BUILD_DIR)/host/liblut_runtime.a
DIAG_LIB := $(BUILD_DIR)/diag/liblut_runtime.a
ARM_LIB := $(BUILD_DIR)/arm/liblut_runtime.a
ARM_CHECK := $(BUILD_DIR)/arm/lut_runtime.check.o

.PHONY: all test arm arm-size arm-check golden-check

all: $(HOST_LIB)

test: $(BUILD_DIR)/host/test_lut_runtime $(BUILD_DIR)/diag/test_lut_runtime
	$(BUILD_DIR)/host/test_lut_runtime
	$(BUILD_DIR)/diag/test_lut_runtime

arm: arm-size arm-check

arm-size: $(ARM_CHECK)
	$(ARM_PREFIX)size $(ARM_CHECK)

arm-check: $(ARM_CHECK)
	@undefined="$$($(ARM_PREFIX)nm --undefined-only $(ARM_CHECK))" || exit $$?; \
	if [ -n "$$undefined" ]; then printf '%s\n' "$$undefined"; exit 1; fi; \
	printf '%s\n' 'ARM undefined symbols: 0'

$(HOST_LIB) $(DIAG_LIB):
	$(AR) rcs $@ $^

$(HOST_LIB): $(HOST_OBJS)
$(DIAG_LIB): $(DIAG_OBJS)

$(ARM_LIB): $(ARM_OBJS)
	$(ARM_PREFIX)ar rcs $@ $^

$(ARM_CHECK): $(ARM_LIB)
	$(ARM_PREFIX)ld -r --whole-archive $< --no-whole-archive -o $@

$(BUILD_DIR)/host/%.o: %.c $(HEADERS)
	@mkdir -p $(@D)
	$(CC) $(CPPFLAGS) $(COMMON_FLAGS) $(CFLAGS) -c $< -o $@

$(BUILD_DIR)/diag/%.o: %.c $(HEADERS)
	@mkdir -p $(@D)
	$(CC) $(CPPFLAGS) $(COMMON_FLAGS) $(CFLAGS) -DENABLE_DIAG_MEM=1 -c $< -o $@

$(BUILD_DIR)/arm/%.o: %.c $(HEADERS)
	@mkdir -p $(@D)
	$(ARM_PREFIX)gcc $(ARM_CPU_FLAGS) $(CPPFLAGS) $(COMMON_FLAGS) $(CFLAGS) -c $< -o $@

$(BUILD_DIR)/host/test_lut_runtime: test_lut_runtime.c $(HOST_LIB)
	$(CC) $(CPPFLAGS) -std=c11 -Wall -Wextra -Werror -Wpedantic $(CFLAGS) $^ $(LDFLAGS) -o $@

$(BUILD_DIR)/diag/test_lut_runtime: test_lut_runtime.c $(DIAG_LIB)
	$(CC) $(CPPFLAGS) -std=c11 -Wall -Wextra -Werror -Wpedantic $(CFLAGS) -DENABLE_DIAG_MEM=1 $^ $(LDFLAGS) -o $@

# Cross-language vector: a .binlut produced by tools/lut_codec and parsed by
# tools/usb_transport. Pass GOLDEN_BINLUT=<path>.
golden-check: $(BUILD_DIR)/host/golden_check
	$(BUILD_DIR)/host/golden_check $(GOLDEN_BINLUT)

$(BUILD_DIR)/host/golden_check: golden_check.c $(HOST_LIB)
	$(CC) $(CPPFLAGS) -std=c11 -Wall -Wextra -Werror -Wpedantic $(CFLAGS) $^ $(LDFLAGS) -o $@
