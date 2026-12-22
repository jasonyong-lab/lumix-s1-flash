CC ?= cc
ARM_CC ?= arm-none-eabi-gcc
CFLAGS ?= -O2
BASE_CFLAGS = -std=c11 -pedantic -Wall -Wextra -Werror -Wconversion \
              -Wshadow -Wstrict-prototypes -Wmissing-prototypes -Wvla
SOURCES = sd_lut_catalog.c sd_lut_state.c
HEADERS = fs_hal.h sd_lut_catalog.h sd_lut_state.h sd_lut_internal.h \
          ../../contracts/lut_wire_v1.h

.PHONY: test sanitize arm-check

test: build/test_sd_lut
	./$<

sanitize: build/test_sd_lut_sanitize
	./$<

arm-check: build/sd_lut_catalog.o build/sd_lut_state.o

build/test_sd_lut: $(SOURCES) $(HEADERS) test_sd_lut.c | build
	$(CC) $(CPPFLAGS) $(BASE_CFLAGS) $(CFLAGS) $(SOURCES) test_sd_lut.c $(LDFLAGS) -o $@

build/test_sd_lut_sanitize: $(SOURCES) $(HEADERS) test_sd_lut.c | build
	$(CC) $(CPPFLAGS) $(BASE_CFLAGS) -O1 -g -fno-omit-frame-pointer -fno-pie \
		-fsanitize=address,undefined -fno-sanitize-recover=all $(SOURCES) \
		test_sd_lut.c $(LDFLAGS) -no-pie -o $@

build/%.o: %.c $(HEADERS) | build
	$(ARM_CC) $(CPPFLAGS) $(BASE_CFLAGS) -mcpu=cortex-a7 -mthumb -mfloat-abi=soft \
		-ffreestanding -fstack-usage -Wstack-usage=8192 -c $< -o $@

build:
	mkdir -p $@
