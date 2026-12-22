#include <stdio.h>
#include <stdint.h>
#include <string.h>

#include "lut_runtime.h"

static uint8_t buf[64 * 1024];

static uint32_t get32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}

static uint16_t get16(const uint8_t *p)
{
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static void put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

int main(int argc, char **argv)
{
    if (argc != 2) return 1;
    FILE *f = fopen(argv[1], "rb");
    if (!f) return 2;
    size_t n = fread(buf, 1, sizeof buf, f);
    fclose(f);
    if (n < sizeof(lut_wire_hdr_t)) return 3;

    if (get32(buf) != LUT_WIRE_MAGIC || get16(buf + 4) != LUT_WIRE_VERSION) return 4;
    if (buf[6] != 17u || buf[7] != 0u) return 5;
    const uint32_t size = get32(buf + 8);
    if (size != 17u * 17u * 17u * 6u || n != sizeof(lut_wire_hdr_t) + size) return 6;

    put32(buf + 16, LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW);
    if (lut_rt_upload(buf, n, 1u << 7, 1000) != LUT_RT_OK) return 7;
    const uint8_t *table = lut_rt_resolve_table(7, NULL);
    if (!table) return 8;

    static const uint8_t first[6] = {0, 0, 0, 0, 0, 0};
    static const uint8_t last[6] = {0xff, 0x0f, 0xff, 0x0f, 0xff, 0x0f};
    if (memcmp(table, first, sizeof first) != 0) return 9;
    if (memcmp(table + size - sizeof last, last, sizeof last) != 0) return 10;

    buf[sizeof(lut_wire_hdr_t) + 1000] ^= 1u;
    if (lut_rt_upload(buf, n, 1u << 7, 1000) != LUT_RT_ERR_CRC) return 11;
    if (lut_rt_resolve_table(7, NULL) != table) return 12;

    printf("WT-4 golden OK: grid 17 fmt 0 size %u, first/last nodes match\n", size);
    return 0;
}
