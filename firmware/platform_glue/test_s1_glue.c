#define _GNU_SOURCE
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/mman.h>
#include <unistd.h>

#include "../../contracts/lut_wire_v1.h"
#include "s1_patch_sites.h"

/* Host stubs for the RTOS ABI used by s1_glue.c. */
typedef struct {
    uint16_t count;
    uint16_t pad;
    const uint32_t *words;
} isp_lut_bank_t;

typedef struct {
    uint32_t slot_or_mode;
    const isp_lut_bank_t *banks;
} isp_lut_upload_req_t;

typedef struct __attribute__((packed)) {
    uint32_t length;
    uint16_t type;
    uint16_t code;
    uint32_t txid;
    uint32_t params[5];
} s1_ptp_record_t;

volatile s1_ptp_record_t s1_ptp_cmd_rec;
volatile s1_ptp_record_t s1_ptp_resp_rec;

void glue_isp_lut_upload_proxy(isp_lut_upload_req_t *req);
uint32_t glue_ptp_default_hook(void);
int hal_diag_read(uint32_t addr, uint8_t *buf, size_t len);
int hal_diag_write(uint32_t addr, const uint8_t *buf, size_t len);

enum patch_region { ISP_VENEER, PTP_VENEER, ISP_SITE, PTP_SITE, SYNC };

static _Alignas(64) uint32_t veneers[2][16];
/* The PTP site starts two bytes into a word, as on the camera. */
static _Alignas(64) uint16_t sites[2][32];
static uint16_t original[2][2];
static const uint16_t branch[2][2] = {{0xF086u, 0xDF0Cu}, {0xF049u, 0xF931u}};
static const uint32_t targets[2] = {0x12345678u, 0x9ABCDE01u};
static const uint32_t literals[2] = {0x12345679u, 0x9ABCDE01u};

struct cache_event {
    enum patch_region region;
    unsigned patched_mask;
};

static const struct cache_event install_events[] = {
    {ISP_VENEER, 1u}, {PTP_VENEER, 3u}, {ISP_SITE, 7u}, {PTP_SITE, 15u}, {SYNC, 15u},
};
static const struct cache_event uninstall_events[] = {
    {ISP_SITE, 11u}, {PTP_SITE, 3u}, {SYNC, 3u}, {ISP_VENEER, 2u}, {PTP_VENEER, 0u},
};

static const struct cache_event *expected_events;
static size_t event_limit, event_count;

static void expect_patch_memory(unsigned mask) {
    for (size_t i = 0u; i < 2u; ++i) {
        int veneer_patched = (mask & (1u << (ISP_VENEER + i))) != 0u;
        int site_patched = (mask & (1u << (ISP_SITE + i))) != 0u;
        assert(veneers[i][0] == (veneer_patched ? 0xF000F8DFu : UINT32_MAX));
        assert(veneers[i][1] == (veneer_patched ? literals[i] : UINT32_MAX));
        assert(veneers[i][2] == UINT32_MAX && veneers[i][3] == UINT32_MAX);
        assert(veneers[i][4] == 0xCAFE1234u);
        const uint16_t *expected = site_patched ? branch[i] : original[i];
        assert(sites[i][i] == expected[0] && sites[i][i + 1u] == expected[1]);
        assert(sites[i][i + 2u] == 0xA55Au);
    }
    assert(sites[1][0] == 0xA55Au);
}

static void check_cache_event(enum patch_region region) {
    assert(event_count < event_limit);
    assert(expected_events[event_count].region == region);
    expect_patch_memory(expected_events[event_count].patched_mask);
    ++event_count;
}

void s1_clean_dcache_range(const void *addr, size_t len) {
    assert(len == 64u);
    if (addr == veneers[0]) {
        check_cache_event(ISP_VENEER);
    } else if (addr == veneers[1]) {
        check_cache_event(PTP_VENEER);
    } else if (addr == sites[0]) {
        check_cache_event(ISP_SITE);
    } else {
        assert(addr == sites[1]);
        check_cache_event(PTP_SITE);
    }
}

void hal_icache_sync(void) {
    check_cache_event(SYNC);
}

static void init_patch_memory(void) {
    assert(encode_thumb2_bl(S1_PATCH_ISP_LUT_BL_ADDR, S1_ISP_LUT_ORIG_TARGET, original[0]) == 0);
    original[1][0] = S1_PTP_DEFAULT_ORIG_HW0;
    original[1][1] = S1_PTP_DEFAULT_ORIG_HW1;
    for (size_t i = 0u; i < 2u; ++i) {
        for (size_t j = 0u; j < S1_VENEER_GUARD_WORDS; ++j) {
            veneers[i][j] = UINT32_MAX;
        }
        veneers[i][4] = 0xCAFE1234u;
        sites[i][i] = original[i][0];
        sites[i][i + 1u] = original[i][1];
        sites[i][i + 2u] = 0xA55Au;
    }
    sites[1][0] = 0xA55Au;
    event_limit = 0u;
    event_count = 0u;
}

static int install_fixture(void) {
    return glue_install_hooks_at(sites[0], veneers[0], sites[1] + 1, veneers[1], targets[0], targets[1]);
}

static void test_branch_encoding(void) {
    uint16_t hw[2];
    assert(encode_thumb2_bl(S1_PATCH_ISP_LUT_BL_ADDR, S1_VENEER_ISP_ADDR, hw) == 0);
    assert(hw[0] == branch[0][0] && hw[1] == branch[0][1]);
    assert(encode_thumb2_bl(S1_PATCH_PTP_DEFAULT_ADDR, S1_VENEER_PTP_ADDR, hw) == 0);
    assert(hw[0] == branch[1][0] && hw[1] == branch[1][1]);
    assert(encode_thumb2_bl(S1_PATCH_ISP_LUT_BL_ADDR, 0x02000000u, hw) != 0);
}

static void test_veneer_encoding(void) {
    uint16_t hw[4];
    const uint32_t slots[] = {S1_VENEER_ISP_ADDR, S1_VENEER_PTP_ADDR};
    for (size_t i = 0u; i < 2u; ++i) {
        assert(encode_thumb2_abs_veneer(slots[i], targets[i], hw) == S1_GLUE_OK);
        assert(hw[0] == 0xF8DFu && hw[1] == 0xF000u);
        assert(hw[2] == (uint16_t)literals[i] && hw[3] == literals[i] >> 16);
        assert(encode_thumb2_abs_veneer(slots[i] + 2u, 0u, hw) == S1_GLUE_ERR_ALIGN);
        assert(hw[0] == 0xF8DFu && hw[1] == 0xF000u);
        assert(hw[2] == (uint16_t)literals[i] && hw[3] == literals[i] >> 16);
    }
}

static void test_install_uninstall(void) {
    init_patch_memory();
    for (size_t cycle = 0u; cycle < 2u; ++cycle) {
        expected_events = install_events;
        event_limit = sizeof(install_events) / sizeof(*install_events);
        event_count = 0u;
        assert(install_fixture() == S1_GLUE_OK);
        assert(event_count == event_limit);
        assert(glue_install_hooks() == S1_GLUE_ERR_ALREADY_INSTALLED);
        expect_patch_memory(15u);

        expected_events = uninstall_events;
        event_limit = sizeof(uninstall_events) / sizeof(*uninstall_events);
        event_count = 0u;
        assert(glue_uninstall_hooks() == S1_GLUE_OK);
        assert(event_count == event_limit);
        assert(glue_uninstall_hooks() == S1_GLUE_OK);
        expect_patch_memory(0u);
    }
}

static void test_install_alignment(void) {
    init_patch_memory();
    volatile uint32_t *misaligned = (volatile uint32_t *)(void *)((uint8_t *)veneers[1] + 2u);
    assert(glue_install_hooks_at(sites[0], veneers[0], sites[1] + 1, misaligned, 0u, 0u) == S1_GLUE_ERR_ALIGN);
    expect_patch_memory(0u);
}

static void test_install_occupied(void) {
    init_patch_memory();
    for (size_t i = 0u; i < 2u; ++i) {
        for (size_t j = 0u; j < S1_VENEER_GUARD_WORDS; ++j) {
            veneers[i][j] = 0x12345678u;
            assert(install_fixture() == S1_GLUE_ERR_SLOT_OCCUPIED);
            assert(veneers[i][j] == 0x12345678u);
            veneers[i][j] = UINT32_MAX;
            expect_patch_memory(0u);
        }
    }
}

static void test_install_site_mismatch(void) {
    init_patch_memory();
    for (size_t i = 0u; i < 2u; ++i) {
        for (size_t j = 0u; j < 2u; ++j) {
            sites[i][i + j] = 0xBE00u;
            assert(install_fixture() == S1_GLUE_ERR_SITE_MISMATCH);
            assert(sites[i][i + j] == 0xBE00u);
            sites[i][i + j] = original[i][j];
            expect_patch_memory(0u);
        }
    }
}

static uint32_t ptp(uint16_t op, uint32_t p0, uint32_t p1, uint32_t p2) {
    s1_ptp_cmd_rec.code = op;
    s1_ptp_cmd_rec.txid = 0x2468u;
    s1_ptp_cmd_rec.params[0] = p0;
    s1_ptp_cmd_rec.params[1] = p1;
    s1_ptp_cmd_rec.params[2] = p2;
    return glue_ptp_default_hook();
}

static void test_ptp_status(void) {
    assert(ptp(0x9F01u, 0u, 0u, 0u) == 0x2001u);
    assert(s1_ptp_resp_rec.length == 32u && s1_ptp_resp_rec.type == 3u);
    assert(s1_ptp_resp_rec.txid == 0x2468u && s1_ptp_resp_rec.params[0] == 0x54554C31u);
    assert(s1_ptp_resp_rec.params[3] != 0u && s1_ptp_resp_rec.params[4] != 0u);
}

static void test_ptp_stream(void) {
    assert(ptp(0x9F02u, 3u, 0u, 0u) == 0x2001u);
    assert(s1_ptp_resp_rec.length == 20u && s1_ptp_resp_rec.params[0] == 3u);
    assert(ptp(0x9F02u, 5u, 0u, 0u) == 0x201Du);
    assert(ptp(0x9F01u, 0u, 0u, 0u) == 0x2001u);
    assert(s1_ptp_resp_rec.params[2] == 3u);
    assert(ptp(0x9F02u, 0x100u, 729u, 0u) == 0x201Du);
    assert(ptp(0x9F02u, 0x100u, 728u, 0x98765432u) == 0x2001u);
    assert(s1_ptp_resp_rec.params[0] == 728u && s1_ptp_resp_rec.params[1] == 0x98765432u);
}

enum { BANKS = 8, LUT_WORDS = 729 };
static uint32_t upload_words[LUT_WORDS];
static unsigned upload_calls;
static const isp_lut_bank_t *input_banks;
static unsigned upload_mode;

void s1_isp_lut_upload_raw(isp_lut_upload_req_t *req) {
    ++upload_calls;
    assert(req->slot_or_mode == 7u);
    assert((req->banks == input_banks) == (upload_mode == 0u));
    size_t cursor = 0u;
    for (size_t i = 0u; i < BANKS; ++i) {
        assert(req->banks[i].count == input_banks[i].count);
        assert(req->banks[i].pad == input_banks[i].pad);
        for (size_t j = 0u; j < req->banks[i].count; ++j) {
            assert(cursor < LUT_WORDS);
            upload_words[cursor++] = req->banks[i].words[j];
        }
    }
    assert(cursor == LUT_WORDS);
    req->banks += BANKS;
}

static void check_lut_mode(unsigned mode) {
    uint32_t words[LUT_WORDS], reversed[LUT_WORDS], captured[LUT_WORDS];
    isp_lut_bank_t banks[BANKS];
    for (size_t i = 0u; i < LUT_WORDS; ++i) {
        uint32_t c0 = (i * 3u + 1u) % 64u, c1 = (i * 5u + 8u) % 64u, c2 = (i * 7u + 31u) % 64u;
        words[i] = 0xA5C00000u + c0 + 64u * c1 + 4096u * c2;
        reversed[i] = 0xA5C00000u + c2 + 64u * c1 + 4096u * c0;
    }
    for (size_t i = 0u; i < BANKS; ++i) {
        banks[i].count = (i == BANKS - 1u) ? 92u : 91u;
        banks[i].pad = (uint16_t)(i + 1u);
        banks[i].words = words + 91u * i;
    }
    assert(ptp(PTP_OP_LUT_STREAM, mode, 0u, 0u) == 0x2001u);
    assert(ptp(PTP_OP_LUT_STREAM, 0x100u, 0u, 0x12345678u) == 0x2001u);
    assert(ptp(PTP_OP_LUT_STREAM, 0x100u, 728u, 0x98765432u) == 0x2001u);

    input_banks = banks;
    upload_mode = mode;
    upload_calls = 0u;
    isp_lut_upload_req_t req = {7u, banks};
    glue_isp_lut_upload_proxy(&req);
    assert(upload_calls == 1u && req.banks == banks + BANKS && req.slot_or_mode == 7u);
    assert(ptp(PTP_OP_LUT_STATUS, 0u, 0u, 0u) == 0x2001u);
    uint32_t capture_addr = s1_ptp_resp_rec.params[4];
    assert(hal_diag_read(capture_addr, (uint8_t *)captured, sizeof(captured)) == 0);
    assert(hal_diag_read(capture_addr, (uint8_t *)captured, sizeof(captured) + 4u) == -1);
    for (size_t i = 0u; i < LUT_WORDS; ++i) {
        uint32_t expected = words[i];
        if (mode == 2u) {
            expected = reversed[i];
        } else if (mode == 3u) {
            expected ^= 0x3FFFFu;
        } else if (mode == 4u) {
            expected = 0u;
            if (i == 0u) {
                expected = 0x12345678u;
            } else if (i == LUT_WORDS - 1u) {
                expected = 0x98765432u;
            }
        }
        assert(upload_words[i] == expected);
        assert(captured[i] == words[i]);
    }
}

static void test_ptp_diag_plugin(void) {
    assert(ptp(PTP_OP_LUT_STATUS, 0u, 0u, 0u) == 0x2001u);
    uint32_t addr = s1_ptp_resp_rec.params[3];
    assert(ptp(0x9F03u, addr, 0u, 0u) == 0x2001u);
    assert(s1_ptp_resp_rec.length == 28u && s1_ptp_resp_rec.params[0] == LUT_WIRE_MAGIC);
    assert(ptp(0x9F03u, addr + 32u, 0u, 0u) == 0x201Du);
    assert(ptp(0x9F03u, addr + 2u, 0u, 0u) == 0x201Du);
    assert(ptp(0x9F03u, addr, 1u, 0u) == 0x201Du);
    assert(ptp(0x9F03u, addr, 2u, 0u) == 0x201Du);
    uint8_t scratch[5];
    assert(hal_diag_read(addr, scratch + 1, 4u) == 0);
    assert(scratch[1] == 0x31u && scratch[2] == 0x4Cu && scratch[3] == 0x55u && scratch[4] == 0x54u);
    assert(hal_diag_write(addr, scratch, 4u) == -1);
    assert(hal_diag_read(addr, scratch, 3u) == -1);
    assert(hal_diag_read(addr, scratch, 0u) == -1);
    assert(hal_diag_read(addr, NULL, 4u) == -1);
    assert(hal_diag_read(addr, scratch, SIZE_MAX & ~(size_t)3u) == -1);
    assert(ptp(0x9F03u, 0xFFFFFFFCu, 0u, 0u) == 0x201Du);
    assert(ptp(0x9F03u, addr, 0u, 0u) == 0x2001u);
    assert(s1_ptp_resp_rec.params[0] == LUT_WIRE_MAGIC);
}

static void test_ptp_diag_fixed(void) {
    const uint32_t regions[][2] = {
        {0x02C28000u, 0x02C30000u}, {0x0562DCE0u, 0x0562E000u},
        {0x7C18A000u, 0x7C18C000u}, {0x00E02000u, 0x00E02010u},
        {0x01CB0000u, 0x01CB0010u},
    };
    long page_size = sysconf(_SC_PAGESIZE);
    assert(page_size > 0);
    for (size_t i = 0u; i < sizeof(regions) / sizeof(*regions); ++i) {
        uint32_t start = regions[i][0], end = regions[i][1];
        uintptr_t map_start = start - start % (uintptr_t)page_size;
        uintptr_t map_end = end - 1u - (end - 1u) % (uintptr_t)page_size + (uintptr_t)page_size;
        size_t map_len = map_end - map_start;
        void *map = mmap((void *)map_start, map_len, PROT_READ | PROT_WRITE,
                         MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
        assert(map == (void *)map_start);
        ((uint32_t *)(uintptr_t)start)[0] = 0x34563456u;
        ((uint32_t *)(uintptr_t)(end - 4u))[0] = 0x789A789Au;
        assert(ptp(0x9F03u, start, 0u, 0u) == 0x2001u);
        assert(s1_ptp_resp_rec.params[0] == 0x34563456u);
        assert(ptp(0x9F03u, end - 16u, 0u, 0u) == 0x2001u);
        assert(s1_ptp_resp_rec.params[3] == 0x789A789Au);
        assert(ptp(0x9F03u, start - 4u, 0u, 0u) == 0x201Du);
        assert(ptp(0x9F03u, end - 12u, 0u, 0u) == 0x201Du);
        assert(ptp(0x9F03u, end, 0u, 0u) == 0x201Du);
        assert(munmap(map, map_len) == 0);
    }
}

static void test_ptp_unknown(void) {
    assert(ptp(0x9F01u, 0u, 0u, 0u) == 0x2001u && s1_ptp_resp_rec.length == 32u);
    assert(ptp(0x9999u, 0u, 0u, 0u) == 0x2005u && s1_ptp_resp_rec.length == 12u);
}

int main(void) {
    static void (*const tests[])(void) = {
        test_branch_encoding, test_veneer_encoding, test_install_uninstall,
        test_install_alignment, test_install_occupied, test_install_site_mismatch,
        test_ptp_status, test_ptp_stream, test_ptp_diag_plugin, test_ptp_diag_fixed, test_ptp_unknown,
    };
    size_t count = sizeof(tests) / sizeof(*tests);
    for (size_t i = 0u; i < count; ++i) {
        tests[i]();
    }
    for (unsigned mode = 0u; mode <= 4u; ++mode) {
        check_lut_mode(mode);
        ++count;
    }
    printf("PASS: %zu tests (including 5 LUT modes)\n", count);
    return 0;
}
