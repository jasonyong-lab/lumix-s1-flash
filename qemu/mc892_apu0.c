/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Panasonic MC892 APU0. T1-B/T1-F, V2.40 observed instruction fields.
 * P: direct data and control flow; I: inferred arithmetic/stack/loops;
 * C: internal port shadows; S: paired STEP; U: opaque scalar results.
 * Addresses and immediates come from the live code window. All access to
 * the two stores, including DMA and this virtual timer, runs under the BQL.
 */
#include "qemu/osdep.h"
#include "mc892_apu0.h"
#include "exec/address-spaces.h"
#include "hw/core/cpu.h"
#include "qapi/error.h"
#include "qemu/bitops.h"
#include "qemu/bswap.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"

#define TYPE_MC892_APU0 "mc892-apu0"
#define WINDOW_BYTES (64u * 1024)
#define WINDOW_WORDS (WINDOW_BYTES / 2)
#define APU_DATA_BASE 0x7b000000u
#define APU_CODE_BASE 0x7b020000u
#define RESET_BIT (1u << 3)
#define HOST_STATUS 0x400u
#define HOST_POINTER 0x408u
#define RUN_OBJECT 0x414u
#define RUN_REQUEST 0x420u
#define RUN_DEFERRED 0x430u
#define RUN_STATUS 0x540u
#define RUN_OBJECT_FLAG 0x3deu  /* APU word displacement */
#define TIMER_VALUE 0x7f020024u
#define SSP2_BASE 0x7f042000u
#define SLOT3_ACK 0x7f085004u
#define SLOT5_ACK 0x7f08500cu
#define SSP2_GPIO 0x7f081c04u
#define SLOT3_VECTOR 0x000eu
#define SLOT4_VECTOR 0x0016u
#define SLOT5_VECTOR 0x0020u
#define SLICE_STEPS 64
#define SLICE_NS 1000
#define SP_REG 22

/* For each unknown bit retain a contributing source, including through
 * half-register aliases, bit masks, shifts and byte-granular bus accesses. */
enum {
    SOURCE_PC = 0x10000, SOURCE_REG = 0x20000, SOURCE_CR = 0x30000,
    SOURCE_XR = 0x40000, SOURCE_PRED = 0x50000, SOURCE_STEP = 0x60000,
    SOURCE_PORT = 0x70000, SOURCE_LR = 0x80000,
};
typedef struct {
    uint32_t bits, known, origin[32];
} Value;

typedef struct {
    uint32_t start, end, extra;
} BlockRepeat;

typedef struct {
    Value r[32], lr, pred[8], cr[32], xr[32], step[8], port[4];
    Value irq_shadow[6];
    uint32_t pc, target;
    BlockRepeat block[2];      /* immediate-count and register-count loops */
    unsigned slots;
    int repeat;                /* -1: no prefix, otherwise remaining executions */
    uint16_t mode;
    bool irq_masked;
} Core;

typedef struct {
    MemoryRegion region;
    MC892APU0 *apu;
    bool code;
    uint8_t bytes[WINDOW_BYTES];
} Window;

struct MC892APU0 {
    Object parent;
    Window code, data;
    uint8_t unknown[WINDOW_BYTES];
    uint32_t origin[WINDOW_BYTES][8];
    QEMUTimer *timer;
    MC892APU0Bus bus;
    void *bus_opaque;
    enum { IDLE, RUNNING, WAITING, HALTED } state;
    uint64_t generation, retired, writes;
    Core core;
    /* Recognition of a retired load, compare, conditional back edge. */
    unsigned poll_stage, poll_reg;
    uint32_t poll_start, poll_end;
    uint32_t poll_flag;
    bool runtime_poll;
    unsigned pending_slot;
    bool ssp2_irq;
    bool in_slot;
    uint32_t irq_return;
    bool ssp2_interrupted_run;
    Value interrupted_pred[8];
};

typedef struct {
    uint32_t offset;
    unsigned size;
    Value value;
    bool external;
} Store;

typedef struct {
    MC892APU0 *apu;
    Core next;
    uint32_t pc;
    uint16_t words[4];
    unsigned length, stores;
    Store store[2];            /* largest covered parallel store or double push */
    const char *fault;
    uint32_t detail;
    bool transfer;
    bool irq_return;
} Instruction;

static Value constant(uint32_t bits)
{
    return (Value) { .bits = bits, .known = UINT32_MAX };
}

static Value unknown(uint32_t origin)
{
    Value v = { 0 };
    for (unsigned k = 0; k < 32; k++) {
        v.origin[k] = origin;
    }
    return v;
}

static uint32_t source(Value v)
{
    return v.known == UINT32_MAX ? 0 : v.origin[ctz32(~v.known)];
}

static Value logical(Value a, Value b, uint32_t bits, uint32_t known)
{
    Value v = { .bits = bits & known, .known = known };
    for (uint32_t holes = ~known; holes; holes &= holes - 1) {
        unsigned k = ctz32(holes);
        v.origin[k] = (a.known & (1u << k)) ? b.origin[k] : a.origin[k];
    }
    return v;
}

static Value bit_and(Value a, Value b)
{
    uint32_t known = (a.known & b.known) | (a.known & ~a.bits) |
                     (b.known & ~b.bits);
    return logical(a, b, a.bits & b.bits, known);
}

static Value bit_or(Value a, Value b)
{
    return logical(a, b, a.bits | b.bits, (a.known & b.known) | a.bits | b.bits);
}

static Value add(Value a, Value b)
{
    if ((a.known & b.known) == UINT32_MAX) {
        return constant(a.bits + b.bits);
    }
    Value v = { 0 };
    unsigned carry = 0;
    uint32_t carry_origin = 0;
    for (unsigned k = 0; k < 32; k++) {
        uint32_t mask = 1u << k;
        unsigned ones = !!(a.bits & mask) + !!(b.bits & mask) + carry;
        unsigned holes = !(a.known & mask) + !(b.known & mask) + !!carry_origin;
        uint32_t origin = !(a.known & mask) ? a.origin[k] :
                          !(b.known & mask) ? b.origin[k] : carry_origin;
        if (holes) {
            v.origin[k] = origin;
        } else {
            v.known |= mask;
            v.bits |= (ones & 1) << k;
        }
        /* The carry is the majority of the three input bits. */
        carry = ones >= 2;
        carry_origin = !carry && ones + holes >= 2 ? origin : 0;
    }
    return v;
}

static Value shift(Value a, int count)
{
    if (count <= -32 || count >= 32) {
        return constant(0);
    }
    Value v = {
        .bits = count < 0 ? a.bits >> -count : a.bits << count,
        .known = count < 0 ? ~(~a.known >> -count) : ~(~a.known << count),
    };
    for (uint32_t holes = ~v.known; holes; holes &= holes - 1) {
        int k = ctz32(holes);
        v.origin[k] = a.origin[k - count];
    }
    return v;
}

static Value compare_values(Value a, Value b, bool unequal)
{
    uint32_t common = a.known & b.known;
    if (((a.bits ^ b.bits) & common) || common == UINT32_MAX) {
        return constant((a.bits == b.bits) != unequal);
    }
    return (Value) { .known = ~1u, .origin = { common == a.known ? source(a) : source(b) } };
}

static Value compare(Value a, uint32_t imm, bool unequal)
{
    return compare_values(a, constant(imm), unequal);
}

static Value get(const Core *c, unsigned reg)
{
    if (reg >= 16 && reg < 20) {
        return bit_and(c->r[reg - 8], constant(UINT16_MAX));
    }
    return c->r[reg];
}

static void put(Core *c, unsigned reg, Value v)
{
    if (reg >= 16 && reg < 20) {
        reg -= 8;
        v = bit_or(bit_and(c->r[reg], constant(~(uint32_t)UINT16_MAX)),
                   bit_and(v, constant(UINT16_MAX)));
    }
    c->r[reg] = v;
}

static void fail(Instruction *i, const char *reason, uint32_t detail)
{
    if (!i->fault) {
        i->fault = reason;
        i->detail = detail;
    }
}

static bool span(uint64_t offset, unsigned size)
{
    return size && offset < WINDOW_BYTES && size <= WINDOW_BYTES - offset;
}

static bool overlaps(uint64_t offset, unsigned size, uint32_t start, uint32_t end)
{
    return offset < end && offset + size > start;
}

static unsigned width(uint16_t h)
{
    if (h < 0xa000 || h == 0xd4f6) {
        return 1;
    }
    if (h < 0xd7e0 || h == 0xe507 || h == 0xe706 || h == 0xe707) {
        return 2;
    }
    return h < 0xd800 || h >= 0xf800 ? 4 : 3;
}

static uint16_t fetch(MC892APU0 *s, uint32_t pc)
{
    /* Callers check logical boundaries before applying the lane reversal. */
    return lduw_le_p(s->code.bytes + 2 * (pc ^ 3u));
}

static bool insn_span(Instruction *i, uint32_t pc, unsigned *n)
{
    if (pc >= WINDOW_WORDS) {
        fail(i, "fetch outside code", pc);
        return false;
    }
    *n = width(fetch(i->apu, pc));
    if (*n > WINDOW_WORDS - pc) {
        fail(i, "truncated instruction", pc);
        return false;
    }
    return true;
}

static uint32_t skip(Instruction *i, uint32_t pc, unsigned count)
{
    while (count--) {
        unsigned n;
        if (!insn_span(i, pc, &n)) {
            break;
        }
        pc += n;
    }
    return pc;
}

static Value local_load(const MC892APU0 *s, uint32_t offset, unsigned size)
{
    uint32_t holes = ldn_le_p(s->unknown + offset, size);
    Value v = { .bits = ldn_le_p(s->data.bytes + offset, size), .known = ~holes };
    while (holes) {
        unsigned bit = ctz32(holes);
        v.origin[bit] = s->origin[offset + bit / 8][bit % 8];
        holes &= holes - 1;
    }
    return v;
}

static bool external_span(uint64_t address, unsigned size, bool write)
{
    if (size == 4) {
        return write ? address == SLOT3_ACK || address == SLOT5_ACK || address == SSP2_GPIO
                     : address == TIMER_VALUE;
    }
    if (size == 2) {
        return address == SSP2_BASE + 4 || address == SSP2_BASE + 8 ||
               address == SSP2_BASE + 0x14 || address == SSP2_BASE + 0x20 ||
               (!write && (address == SSP2_BASE + 0x0c || address == SSP2_BASE + 0x1c));
    }
    return false;
}

static bool system_bus(void *opaque, uint32_t address, unsigned size,
                       bool write, uint32_t *value)
{
    AddressSpace *as = &address_space_memory;
    MemTxResult result;

    if (write && size == 2) {
        address_space_stw_le(as, address, *value, MEMTXATTRS_UNSPECIFIED, &result);
    } else if (write) {
        address_space_stl_le(as, address, *value, MEMTXATTRS_UNSPECIFIED, &result);
    } else if (size == 2) {
        *value = address_space_lduw_le(as, address, MEMTXATTRS_UNSPECIFIED, &result);
    } else {
        *value = address_space_ldl_le(as, address, MEMTXATTRS_UNSPECIFIED, &result);
    }
    return result == MEMTX_OK;
}

static bool bus_access(Instruction *i, uint32_t address, unsigned size,
                       bool write, uint32_t *value)
{
    MC892APU0 *s = i->apu;
    if (!s->bus(s->bus_opaque, address, size, write, value)) {
        fail(i, write ? "external write failed" : "external read failed", address);
        return false;
    }
    qemu_log_mask(CPU_LOG_EXEC, "APU0 MMIO_%c gen=%" PRIu64 " ns=%" PRId64 " seq=%" PRIu64
                  " pc=%04x addr=%08x size=%u value=%08x\n",
                  write ? 'W' : 'R', s->generation,
                  qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL), s->retired + 1,
                  i->pc, address, size, *value);
    return true;
}

static Value load_data(Instruction *i, Value addr, unsigned size)
{
    uint64_t off = (uint64_t)addr.bits * 2;
    if (addr.known != UINT32_MAX) {
        fail(i, "symbolic read address", source(addr));
    } else if (span(off, size)) {
        return local_load(i->apu, off, size);
    } else if (external_span(off, size, false)) {
        uint32_t value = 0;
        if (bus_access(i, off, size, false, &value)) {
            return constant(size == 2 ? value & UINT16_MAX : value);
        }
    } else {
        fail(i, "data read outside window", addr.bits);
    }
    return unknown(source(addr));
}

static void store_data(Instruction *i, Value addr, unsigned size, Value v)
{
    uint64_t off = (uint64_t)addr.bits * 2;
    if (addr.known != UINT32_MAX) {
        fail(i, "symbolic write address", source(addr));
    } else if (!span(off, size) && !external_span(off, size, true)) {
        fail(i, "data write outside window", addr.bits);
    } else if ((!span(off, size) || overlaps(off, size, HOST_STATUS, HOST_POINTER + 4)) &&
               (~v.known & MAKE_64BIT_MASK(0, 8 * size))) {
        fail(i, span(off, size) ? "symbolic mailbox output" : "symbolic external write",
             source(v));
    } else {
        g_assert(i->stores < ARRAY_SIZE(i->store));
        i->store[i->stores++] = (Store) { off, size, v, !span(off, size) };
    }
}

static void push(Instruction *i, Value v)
{
    Value sp = add(get(&i->next, SP_REG), constant(-2));
    store_data(i, sp, 4, v);
    put(&i->next, SP_REG, sp);
}

static Value pop(Instruction *i)
{
    Value sp = get(&i->next, SP_REG);
    Value v = load_data(i, sp, 4);
    put(&i->next, SP_REG, add(sp, constant(2)));
    return v;
}

static void branch(Instruction *i, int64_t target, unsigned slots, bool link)
{
    Core *c = &i->next;
    if (target < 0 || target >= WINDOW_WORDS) {
        fail(i, "branch outside code", target);
        return;
    }
    if (i->apu->core.slots || i->apu->core.repeat >= 0) {
        fail(i, "transfer nested in slot or repeat", target);
        return;
    }
    if (link) {
        c->lr = constant(skip(i, c->pc, slots));
    }
    i->transfer = true;
    c->slots = slots;
    c->target = target;
    if (!slots) {
        c->pc = target;
    }
}

static bool test_predicate(Instruction *i, unsigned index, bool invert)
{
    Value v = i->next.pred[index];
    if (!(v.known & 1)) {
        fail(i, "symbolic predicate", source(v));
        return false;
    }
    return (v.bits != 0) != invert;
}

static bool predicate(Instruction *i, unsigned form)
{
    switch (form) {
    case 0x3300: case 0x3360: case 0x1320:
        return true;
    case 0x1020:
        return test_predicate(i, 0, false);
    case 0x1120: case 0x3160:
        return test_predicate(i, 0, true);
    case 0x1321: case 0x1322: case 0x1326:
        return test_predicate(i, form & 7, false);
    default:
        fail(i, "unknown branch predicate", form);
        return false;
    }
}

/* C: internal shadow registers. Only observed selectors have a model.
 * In particular these masked read/modify/writes drive no external device. */
static const unsigned port_selector[] = { 0x300, 0x308, 0x30c, 0x414 };

static void io_port(Instruction *i, uint16_t h, uint16_t b)
{
    Core *c = &i->next;
    unsigned a = ((h & 1) << 2) | (b >> 14);
    unsigned r = (b >> 11) & 7;
    bool write = b & 32;
    Value sel = get(c, write ? r : a);
    if (sel.known != UINT32_MAX) {
        fail(i, "symbolic port selector", source(sel));
        return;
    }
    for (unsigned k = 0; k < ARRAY_SIZE(port_selector); k++) {
        if (sel.bits == port_selector[k]) {
            if (write) {
                c->port[k] = get(c, a);
            } else {
                put(c, r, c->port[k]);
            }
            return;
        }
    }
    fail(i, "unmodeled port", sel.bits);
}

static bool short_op(Instruction *i, uint16_t h)
{
    Core *c = &i->next;
    unsigned reg = h & 31;
    Value v;
    switch (h) {
    case 0: case 1: case 2: case 0xd4f6:
        return true; /* padding and the observed repeat prefix separator */
    case 0x0260:
        put(c, 8, constant(0));
        return true;
    case 0x4c60:
        /* 3162 seeds the receive checksum accumulated in R18 (R10 low). */
        put(c, 18, constant(0));
        return true;
    case 0x0910: case 0x0931: case 0x0952:
        /* Moving an accumulator's low half back into itself tests that half. */
        v = get(c, reg);
        put(c, (h >> 5) & 31, v);
        c->pred[1] = compare(v, 0, false);
        c->pred[2] = compare(v, 0, true);
        return true;
    case 0x20e2: case 0x20e5: case 0x20f2: case 0x26e6: {
        unsigned acc = 8 + ((h >> 9) & 3);
        put(c, acc, add(get(c, acc), get(c, reg)));
        return true;
    }
    case 0x4cd0: case 0x4ce0:
        put(c, 10, add(get(c, 10), constant(h == 0x4cd0 ? 1 : -1)));
        return true;
    case 0x597e:
        put(c, 10, shift(get(c, 10), sextract32(h, 0, 6)));
        return true;
    case 0x6b83:
        put(c, 8, shift(get(c, (h >> 9) & 7), h & 31));
        return true;
    case 0x6062: case 0x6072:
        /* I: latch the signed low half before executing the body. */
        v = get(c, reg);
        if ((v.known & UINT16_MAX) != UINT16_MAX) {
            fail(i, "symbolic repeat count", source(v));
        } else {
            c->repeat = MAX(0, (int)(int16_t)v.bits + 1);
        }
        return true;
    case 0x6200: case 0x6210: case 0x6230:
        if (c->lr.known != UINT32_MAX) {
            fail(i, "symbolic return address", source(c->lr));
        } else {
            branch(i, c->lr.bits, (h >> 4) & 3, false);
        }
        return true;
    case 0x6440:
        if (!i->apu->in_slot || c->irq_masked) {
            return false;
        }
        if (i->apu->ssp2_interrupted_run) {
            /* The wrapper can change predicates. Their hardware restoration
             * is unresolved, so keep only bits shared by both outcomes. */
            for (unsigned k = 0; k < ARRAY_SIZE(c->pred); k++) {
                Value before = i->apu->interrupted_pred[k], after = c->pred[k];
                uint32_t common = before.known & after.known &
                                  ~(before.bits ^ after.bits);
                if (common != before.known || common != after.known) {
                    c->pred[k] = unknown(SOURCE_PC | i->pc);
                    c->pred[k].bits = after.bits & common;
                    c->pred[k].known = common;
                }
            }
        }
        branch(i, i->apu->irq_return, 0, false);
        i->irq_return = true;
        return true;
    case 0x6686:
        push(i, c->lr);
        return true;
    case 0x6687:
        c->lr = pop(i);
        return true;
    case 0x6ae0: case 0x6ae3: case 0x6ae4:
        push(i, get(c, reg));
        push(i, get(c, reg + 1));
        return true;
    case 0x66c4: case 0x66c5: case 0x66c6: case 0x66c7:
        if (!i->apu->in_slot) {
            return false;
        }
        push(i, c->irq_shadow[h & 3]);
        return true;
    case 0x6e80:
        v = get(c, 0);
        if (v.known != UINT32_MAX) {
            fail(i, "symbolic indirect call", source(v));
        } else {
            branch(i, v.bits, 0, true);
        }
        return true;
    case 0x9680:
        put(c, 16, unknown(SOURCE_PC | i->pc));
        return true;
    case 0x983f: case 0x987f:
        put(c, 8, bit_and(get(c, 8), constant(h & 255)));
        return true;
    }

    if ((h & 0xfc00) == 0x0800) {
        put(c, (h >> 5) & 31, get(c, reg));
    } else if (h >= 0x1000 && h < 0x1280 && ((h >> 3) & 3) < 3) {
        unsigned src = (h >> 5) & 31;
        unsigned size = src < 16 ? 4 : 2;
        unsigned mode = (h >> 3) & 3;
        Value addr = get(c, h & 7);
        store_data(i, addr, size, get(c, src));
        if (mode) {
            int stride = (int)size / 2;
            put(c, h & 7, add(addr, constant(mode == 1 ? stride : -stride)));
        }
    } else if (h == 0x1820 || h == 0x1822 || h == 0x1840 || h == 0x1a00) {
        unsigned dst = (h >> 5) & 31;
        put(c, dst, load_data(i, get(c, reg & 7), dst < 16 ? 4 : 2));
    } else if ((h & 0xe300) == 0x4300) {
        put(c, (h >> 10) & 7, constant((int8_t)h));
    } else if ((h & 0xffe0) == 0x4a60) {
        c->pred[0] = compare(get(c, h & 15), 0, h & 16);
    } else if ((h & 0xffe0) == 0x52e0) {
        push(i, get(c, reg));
    } else if ((h & 0xffe0) == 0x5600) {
        put(c, reg, pop(i));
    } else if ((h & 0xfff8) == 0x56c8) {
        put(c, h & 7, add(get(c, h & 7), constant(1)));
    } else if ((h & 0xf180) == 0x6100) {
        v = add(get(c, 7), constant(sextract32(h, 0, 7)));
        put(c, (h >> 9) & 7, load_data(i, v, 4));
    } else if ((h & 0xff00) == 0x6c00) {
        c->repeat = (h & 255) + 1;
    } else if ((h >> 8) == 0x90 || (h >> 8) == 0x91) {
        unsigned dst = 8 + ((h >> 8) & 3);
        put(c, dst, add(get(c, dst), constant((int8_t)h)));
    } else if ((h & 0xff00) == 0x9e00) {
        put(c, 8, constant((int8_t)h));
    } else {
        return false;
    }
    return true;
}

/* Paired save/restore forms in the six retail IRQ wrappers.
 * Scalar accumulators use R8..R15. Extended banks retain opaque values. */
static bool slot_context(Instruction *i, uint16_t b)
{
    Core *c = &i->next;
    unsigned reg = b & 31;
    if (!i->apu->in_slot) {
        return false;
    }
    switch (b) {
    case 0x3c63: case 0x3c65: case 0x3c66: case 0x3c67: case 0x3c68:
    case 0x3c69: case 0x3c6a: case 0x3c70: case 0x3c71:
        push(i, c->cr[reg]);
        return true;
    case 0x2c23: case 0x2c25: case 0x2c26: case 0x2c27: case 0x2c28:
    case 0x2c29: case 0x2c2a: case 0x2c30: case 0x2c31:
        c->cr[reg] = pop(i);
        return true;
    case 0x3b48: case 0x3b49: case 0x3b4a: case 0x3b4b:
    case 0x3b4c: case 0x3b4d: case 0x3b4e: case 0x3b4f:
        push(i, get(c, reg));
        return true;
    case 0x0b08: case 0x0b09: case 0x0b0a: case 0x0b0b:
    case 0x0b0c: case 0x0b0d: case 0x0b0e: case 0x0b0f:
        put(c, reg, pop(i));
        return true;
    case 0x185f: case 0x1c5e: case 0x1c60: case 0x1c62:
        push(i, c->xr[reg]);
        return true;
    case 0x081f: case 0x0c1e: case 0x0c20: case 0x0c22:
        c->xr[reg] = pop(i);
        return true;
    default:
        return false;
    }
}

static bool double_op(Instruction *i, uint16_t h, uint16_t b)
{
    Core *c = &i->next;
    unsigned src = b & 31, dst = b >> 14;
    Value v = get(c, src);
    switch (h) {
    case 0xa002: case 0xa00c: case 0xa00e: case 0xa00f: case 0xa110: {
        bool reg_count = h & 0x100;
        BlockRepeat *loop = &c->block[reg_count];
        if ((h == 0xa002 && b != 1 && b != 0x0032) ||
            (h == 0xa00c && b != 8) ||
            ((h == 0xa00e || h == 0xa00f) && b != 0xffff) ||
            (h == 0xa110 && b != 0x0081) ||
            loop->end || c->repeat >= 0) {
            return false;
        }
        uint32_t marker = c->pc + (int16_t)b;
        loop->start = c->pc;
        /* The displacement locates the first of three final instructions.
         * FFFF locates the prefix itself through its final halfword. */
        if (h == 0xa00e || h == 0xa00f) {
            marker = i->pc;
            if (h == 0xa00e && c->pc < WINDOW_WORDS && fetch(i->apu, c->pc) == 0xd4f6) {
                /* 3165: the separator precedes the two-instruction sum. */
                marker = c->pc;
                loop->start = c->pc + 1;
            }
        }
        loop->end = skip(i, marker, 3);
        loop->extra = h & 31;
        if (reg_count) {
            Value count = get(c, h & 31);
            if ((count.known & UINT16_MAX) != UINT16_MAX) {
                fail(i, "symbolic repeat count", source(count));
            } else {
                loop->extra = MAX(0, (int16_t)count.bits);
            }
        }
        return true;
    }
    case 0xa700:
        branch(i, b, 0, false);
        return true;
    case 0xa554: {
        if (b != 0x7fef) {
            return false;
        }
        /* 318d clears R8 after both compare paths. The next receiver
         * polls this word again. The store width is still ambiguous. */
        Value acc = get(c, 8), old = local_load(i->apu, 2 * b, 4);
        if (((old.known & acc.known) & 0xffff0000u) != 0xffff0000u ||
            ((old.bits ^ acc.bits) & 0xffff0000u)) {
            fail(i, "ambiguous receive tail store width", b);
        } else {
            store_data(i, constant(b), 2, acc);
        }
        return true;
    }
    case 0xaae0: case 0xaae1:
        c->pred[1] = compare(get(c, h & 31), b, false);
        c->pred[2] = compare(get(c, h & 31), b, true);
        return true;
    case 0xaee0:
        put(c, h & 31, bit_or(get(c, h & 31), constant(b)));
        return true;
    case 0xaff0:
        if (b == 2 || b == 4 || b == 8) {
            put(c, h & 31, bit_and(get(c, h & 31), constant(~(uint32_t)b)));
        } else {
            put(c, h & 31, unknown(SOURCE_PC | i->pc));
        }
        return true;
    case 0xafe1:
        put(c, h & 31, unknown(SOURCE_PC | i->pc));
        return true;
    case 0xb05f: case 0xb0df:
        dst = 8 + ((h >> 7) & 3);
        put(c, dst, add(get(c, dst), constant((int16_t)b)));
        return true;
    case 0xc09e: {
        unsigned index = (b >> 5) & 31;
        switch (b >> 10) {
        case 9: c->cr[index] = v; return true;
        case 10: put(c, index, c->cr[src]); return true;
        case 13: c->xr[index] = v; return true;
        default: return false;
        }
    }
    case 0xc0a7:
        return slot_context(i, b);
    case 0xc0a6:
        if (b == 0x70a0) {
            /* Inferred from 3154's three-column copy and the independent
             * longword cursors at 43f5, 440e and 45e4. */
            put(c, 6, add(get(c, 6), constant(2)));
            return true;
        }
        if (b != 0x8020 && b != 0x802c && b != 0x8030) {
            return false;
        }
        c->mode = b;
        return true;
    case 0xc0a0: case 0xc0a2:
        if (b & 0xc020) {
            return false;
        }
        if (test_predicate(i, 0, h == 0xc0a2)) {
            put(c, src, constant((int8_t)(b >> 6)));
        }
        return true;
    case 0xc0f6:
        if (!i->apu->in_slot || (b != 0x59b2 && b != 0x59b3)) {
            return false;
        }
        push(i, c->irq_shadow[4 + (b & 1)]);
        return true;
    case 0xc0fe:
        if (!i->apu->in_slot || (b != 0x0982 && b != 0x0983)) {
            return false;
        }
        c->irq_shadow[4 + (b & 1)] = pop(i);
        return true;
    case 0xc140:
        if (b != 0 && b != 0x4000) {
            return false;
        }
        c->irq_masked = b == 0;
        return true;
    case 0xc14e:
        /* These selectors test PL022 SR.RNE or one of the four MIS bits. */
        if ((b & 0xf9ff) != 0x4060) {
            return false;
        }
        c->pred[0] = compare(bit_and(v, constant(1u << ((b >> 9) & 3))), 0, false);
        return true;
    case 0xc166:
        if (b == 0x1d28) {
            /* 3174 skips the error path if the folded checksum matches. */
            c->pred[1] = compare_values(v, get(c, (b >> 5) & 31), false);
            return true;
        }
        if (b != 0x2d28) {
            return false;
        }
        c->pred[0] = compare_values(v, get(c, (b >> 5) & 31), true);
        return true;
    case 0xc16a: case 0xc16b: {
        Value first_step, second_step;
        if (h == 0xc16a && b == 0x7460) {
            first_step = c->step[(b >> 8) & 7];
            second_step = c->step[(b >> 5) & 7];
        } else if (h == 0xc16b && b == 0x1d20) {
            /* The 0566 table uses longwords and its index counts entries. */
            first_step = constant(2);
            second_step = constant(1);
        } else {
            return false;
        }
        dst |= (h & 1) << 2;
        unsigned other = (b >> 11) & 7;
        Value left = add(get(c, dst), first_step);
        Value right = add(get(c, other), second_step);
        put(c, dst, left);
        put(c, other, right);
        return true;
    }
    case 0xc256: case 0xc257:
        if ((h == 0xc256 && (b == 0x0838 || b == 0x4018)) ||
            (h == 0xc257 && (b == 0x2838 || b == 0x6018))) {
            io_port(i, h, b);
            return true;
        }
        return false;
    case 0xc207: case 0xc217:
        if ((h == 0xc207 && b != 0xf870 && b != 0xf872) ||
            (h == 0xc217 && b != 0xff60)) {
            return false;
        }
        put(c, 8 + ((h >> 3) & 3), shift(v, sextract32(b, 8, 6)));
        return true;
    case 0xc266: case 0xc267: case 0xc26e: case 0xc26f: {
        if ((b & 0xd000) != 0x4000) {
            return false;
        }
        int disp = sextract32(((h & 1) << 6) | ((b >> 5) & 63), 0, 7);
        Value addr = add(get(c, 6 + ((b >> 11) & 1)), constant(disp));
        unsigned size = b & 0x2000 ? 4 : 2;
        if (h & 8) {
            store_data(i, addr, size, v);
        } else {
            put(c, src, load_data(i, addr, size));
        }
        return true;
    }
    case 0xc336: case 0xcf86:
        if ((h == 0xc336 && b != 0x4081) || (h == 0xcf86 && b != 0x1000)) {
            return false;
        }
        put(c, dst, unknown(SOURCE_PC | i->pc));
        return true;
    case 0xcf8f:
        if (b != 0x0fc2 && b != 0x1fc2) {
            return false;
        }
        put(c, 9, bit_and(v, constant((b >> 6) & 255)));
        return true;
    case 0xc3c6: case 0xc3d6: {
        Value imm = constant((b >> 6) & 255);
        put(c, dst, h == 0xc3c6 ? bit_and(v, imm) : bit_or(v, imm));
        return true;
    }
    case 0xc3f6: case 0xc3f7:
        dst |= (h & 1) << 2;
        put(c, dst, add(get(c, dst), constant(sextract32(b, 0, 14) >> 1)));
        return true;
    case 0xc45a:
        if (b != 0x45bb) {
            return false;
        }
        for (unsigned r = 0; r < 2; r++) {
            Value addr = get(c, r);
            store_data(i, addr, 4, get(c, 11));
            put(c, r, add(addr, constant(4)));
        }
        return true;
    case 0xc48e: case 0xc48f:
        if (b & 0x3fe0) {
            return false;
        }
        store_data(i, get(c, dst | ((h & 1) << 2)), 2, v);
        return true;
    case 0xc4a6: case 0xc4a7: {
        if ((h == 0xc4a7 && b != 0x8000) ||
            (h == 0xc4a6 && b != 0 && b != 0x4100 &&
             b != 0x1000 && b != 0x5000)) {
            return false;
        }
        unsigned base = dst | ((h & 1) << 2);
        /* 5000 selects one halfword in the host's axis index table. */
        unsigned size = (b & 0x1000) && b != 0x5000 ? 4 : 2;
        Value address = get(c, base);
        Value loaded = load_data(i, address, size);
        if (b == 0x5000 && (!(loaded.known & 0x8000) ||
                            (loaded.bits & 0x8000))) {
            fail(i, "ambiguous halfword extension", source(loaded));
            return true;
        }
        put(c, src, loaded);
        if (b & 0x100) {
            put(c, base, add(address, constant(size / 2)));
        }
        return true;
    }
    case 0xc4c8: case 0xc4ca:
        if (b != 0x3fe0) {
            return false;
        }
        if (!test_predicate(i, 0, h & 2)) {
            return true;
        }
        /* fall through */
    case 0xc4c6: case 0xc4ce: case 0xc4cf:
        if ((b & 0xe0) != 0xe0 || (h == 0xc4c6 && b != 0x82e0)) {
            return false;
        }
        put(c, dst | ((h & 1) << 2), shift(v, sextract32(b, 8, 6)));
        return true;
    case 0xc637: case 0xc63f:
        if ((b & 0xffe0) != 0xd0a0) {
            return false;
        }
        push(i, v);
        push(i, get(c, 6 + !!(h & 8)));
        return true;
    case 0xc706: case 0xc70e: case 0xc716:
        if ((b & 0xf000) != 0x1000 || (h == 0xc716 && b != 0x1012)) {
            return false;
        }
        put(c, 8 + ((h >> 3) & 3), add(get(c, (b >> 5) & 31), v));
        return true;
    case 0xc707: case 0xc70f:
        if ((b & 0xc0e0) != 0x8060) {
            return false;
        }
        c->pred[0] = compare(v, (b >> 8) & 63, h == 0xc70f);
        return true;
    case 0xc71e:
        if ((b & 0xf000) == 0x1000) {
            put(c, 11, add(get(c, (b >> 5) & 31), v));
        } else if (b == 0x3161) {
            put(c, 11, bit_or(get(c, 11), v));
        } else {
            return false;
        }
        return true;
    case 0xc74e:
        if (b == 0x0210 || b == 0x0400) {
            int pos = (b >> 1) & 31;
            unsigned length = (b >> 6) & 31;
            put(c, dst, bit_and(shift(get(c, (b >> 11) & 7), -pos),
                                constant((1u << length) - 1)));
            return true;
        }
        if (b == 0x0044) {
            /* The receive FIFO drain tests only whether this bit is set. */
            put(c, dst, bit_and(get(c, 0), constant(src)));
            return true;
        }
        return false;
    case 0xcbc7: case 0xcbcf: case 0xcbd7: case 0xcbdf:
        if ((b & 0xc03f) != 7) {
            return false;
        }
        put(c, 8 + ((h >> 3) & 3), add(v, constant(-(b >> 6))));
        return true;
    case 0xcc26:
        if (b != 0x8042 && b != 0x4107 && b != 0x8088) {
            return false;
        }
        put(c, dst, add(v, constant(-((b >> 6) & 255))));
        return true;
    case 0xcd0e:
        if (b != 0x9060) {
            return false;
        }
        c->pred[0] = compare_values(v, get(c, (b >> 11) & 7), true);
        return true;
    case 0xcd86: {
        if (b != 0xe068) {
            return false;
        }
        Value address = get(c, b >> 14);
        if (address.known != UINT32_MAX || address.bits >= WINDOW_WORDS - 1) {
            fail(i, "ambiguous host flag address", source(address));
            return true;
        }
        Value flag = local_load(i->apu, 2 * address.bits, 4);
        if (flag.known != UINT32_MAX || flag.bits > 1) {
            fail(i, "ambiguous host flag value", address.bits);
            return true;
        }
        /* The retail host stores 0 or 1. Both candidate load widths give
         * the same zero test; the low-field accumulator result is unresolved. */
        c->pred[0] = compare(flag, 0, false);
        put(c, src, unknown(SOURCE_PC | i->pc));
        return true;
    }
    case 0xcdc7: {
        if (b != 0xa060) {
            return false;
        }
        Value address = get(c, dst | ((h & 1) << 2));
        if (address.known != UINT32_MAX || address.bits >= WINDOW_WORDS) {
            fail(i, "ambiguous sample flag address", source(address));
            return true;
        }
        Value flag = local_load(i->apu, 2 * address.bits, 2);
        c->pred[0] = compare(flag, 0, false);
        put(c, src, unknown(SOURCE_PC | i->pc));
        return true;
    }
    case 0xce06: case 0xce07:
        if (b & 0x07e0) {
            return false;
        }
        put(c, (b >> 11) & 7, add(get(c, dst | ((h & 1) << 2)), v));
        return true;
    case 0xce0e: case 0xce0f:
        if ((h == 0xce0e && b != 0x4008 && b != 0x7008) ||
            (h == 0xce0f && b != 0xa006)) {
            return false;
        }
        put(c, (b >> 11) & 7, add(get(c, dst | ((h & 1) << 2)), shift(v, 1)));
        return true;
    case 0xce46: {
        if (b != 0x3008) {
            return false;
        }
        Value address = get(c, dst);
        if (address.known != UINT32_MAX || address.bits >= WINDOW_WORDS - 1) {
            fail(i, "ambiguous coefficient index address", source(address));
            return true;
        }
        Value index = local_load(i->apu, 2 * address.bits, 4);
        /* The read widths and extensions agree on these nonnegative halfwords. */
        if (index.known != UINT32_MAX || index.bits >= 0x8000) {
            fail(i, "ambiguous coefficient index width", address.bits);
            return true;
        }
        put(c, src, add(v, index));
        return true;
    }
    case 0xce16:
        if (b != 0x7009) {
            return false;
        }
        put(c, (b >> 11) & 7, add(get(c, dst), shift(v, 2)));
        return true;
    case 0xce26: case 0xce27:
        if ((h == 0xce26 && b != 0x4080 && b != 0x0081 && b != 0x0141) ||
            (h == 0xce27 && b != 0xc046)) {
            return false;
        }
        put(c, dst | ((h & 1) << 2), add(v, constant((b >> 6) & 255)));
        return true;
    case 0xcec6: case 0xcece: case 0xced6: case 0xcede:
        if (b & 0xc000) {
            return false;
        }
        put(c, 8 + ((h >> 3) & 3), add(v, constant(b >> 6)));
        return true;
    }

    if ((h & 0xffe0) == 0xa4e0) {
        put(c, h & 31, constant((int16_t)b));
    } else if (h == 0xa8f6) {
        put(c, h & 31, add(get(c, h & 31), constant((int16_t)b)));
    } else {
        return false;
    }
    return true;
}

static bool triple_op(Instruction *i, uint16_t h, uint16_t b, uint16_t imm)
{
    Core *c = &i->next;
    unsigned src = b & 31;
    Value v = get(c, src);
    switch (h) {
    case 0xed16:
        if ((b & 0xf980) != 0xb180) {
            return false;
        }
        put(c, 8 + ((b >> 9) & 3), add(v, constant((int16_t)imm)));
        return true;
    case 0xed4a: {
        if ((b & 0xffe0) != 0x0980) {
            return false;
        }
        uint32_t factor = (int16_t)imm;
        Value product = constant(0);
        if (v.known == UINT32_MAX) {
            product = constant(v.bits * factor);
        } else {
            for (; factor; factor &= factor - 1) {
                product = add(product, shift(v, ctz32(factor)));
            }
        }
        put(c, 14, product);
        return true;
    }
    case 0xed83: {
        unsigned cond = (b >> 8) & 3;
        if ((b & 0xfce0) == 0x9080 && cond != 2) {
            if (cond == 3 || test_predicate(i, 0, cond == 1)) {
                put(c, src, constant(imm));
            }
        } else if ((b & 0xff80) == 0x9980) {
            put(c, 8 + ((b >> 5) & 3), constant(0));
            put(c, src, constant(imm));
        } else if (b == 0xa983 || b == 0xa984) {
            c->step[b & 7] = constant((int16_t)imm);
        } else if ((b == 0xb980 || b == 0xb982 || b == 0xb988) && imm == 0x7fef) {
            Value tail = local_load(i->apu, 2 * imm, 4);
            const uint32_t upper = 0xffff8000u;

            /* Signed halfword, unsigned halfword and longword agree here. */
            if ((tail.known & upper) != upper || (tail.bits & upper)) {
                fail(i, "ambiguous receive tail", imm);
            } else {
                put(c, src, tail);
            }
        } else if (imm >= 0x7fec && imm <= 0x7fee &&
                   (b == 0xb980 || b == 0xb989 + (imm - 0x7fec))) {
            /* Both the reply record and the mirrors use this lower half. */
            Value low = local_load(i->apu, 2 * imm, 2);
            Value high = bit_and(unknown(SOURCE_PC | i->pc), constant(0xffff0000u));
            put(c, src, bit_or(low, high));
        } else if (b == 0xbdc3) {
            store_data(i, constant(imm), 4, v);
        } else {
            return false;
        }
        return true;
    }
    case 0xedb0: {
        unsigned form = b & 0xffe0;
        if (form != 0x7180 && form != 0x7580 && form != 0x7980 && form != 0x7d80) {
            return false;
        }
        Value addr = add(get(c, 6 + ((b >> 11) & 1)), constant((int16_t)imm));
        if (b & 0x400) {
            store_data(i, addr, 4, v);
        } else {
            put(c, src, load_data(i, addr, 4));
        }
        return true;
    }
    case 0xedb1:
        if (b != 0xf18a) {
            return false;
        }
        c->pred[6] = compare(v, imm, false);
        return true;
    case 0xf7c6:
        if (b == 0xa017 && imm == 0xb1ee && i->apu->in_slot) {
            for (int k = 3; k >= 0; k--) {
                c->irq_shadow[k] = pop(i);
            }
            return true;
        }
        if (b == 0xa002 && imm == 0x0807 && i->apu->in_slot) {
            put(c, 2, pop(i));
            put(c, 1, pop(i));
            put(c, 0, pop(i));
            put(c, 7, pop(i));
            return true;
        }
        if ((b == 0xa005 && imm != 0x2067) ||
            (b != 0xa005 && ((b != 0xa007 && b != 0xa800) || imm != 0x2883))) {
            return false;
        }
        put(c, b == 0xa800 ? 30 : src, pop(i));
        put(c, (imm >> 11) & 7, pop(i));
        put(c, (imm >> 5) & 7, pop(i));
        put(c, imm & 31, pop(i));
        return true;
    default:
        return false;
    }
}

static bool long_op(Instruction *i, uint16_t h, uint16_t b, uint32_t imm)
{
    Core *c = &i->next;
    unsigned src = b & 31;
    Value v = get(c, src);
    switch (h) {
    case 0xd7ea: case 0xd7ee:
        if (predicate(i, b & 0x3fff)) {
            int64_t target = b & 32 ? (int64_t)c->pc + (int32_t)imm : imm;
            branch(i, target, b >> 14, h == 0xd7ea);
        }
        return true;
    case 0xd7e5: {
        Value result;
        switch (b & 0xff00) {
        case 0x5300: result = add(v, constant(-imm)); break;
        case 0x6300: result = add(v, constant(imm)); break;
        case 0xa300: result = bit_and(v, constant(imm)); break;
        case 0xb300: result = bit_or(v, constant(imm)); break;
        default: return false;
        }
        put(c, (b >> 5) & 7, result);
        return true;
    }
    case 0xd7e6: case 0xd7e7: {
        unsigned form = b & 0xfce0, cond = (b >> 8) & 3;
        if (form == 0xc000 || form == 0xd000 ||
            form == 0xc800 || form == 0xd800) {
            bool store = b & 0x800;
            unsigned size = b & 0x1000 ? 4 : 2;
            if (cond == 2 || (h == 0xd7e7 && (store || cond != 3))) {
                return false;
            }
            if (cond == 3 || test_predicate(i, 0, cond == 1)) {
                if (store) {
                    store_data(i, constant(imm), size, v);
                } else {
                    put(c, src, load_data(i, constant(imm), size));
                }
            }
        } else if (h != 0xd7e6) {
            return false;
        } else if (form == 0x7000 && cond != 2) {
            if (cond == 3 || test_predicate(i, 0, cond == 1)) {
                put(c, src, constant(imm));
            }
        } else if ((b & 0xff80) == 0x7b00) {
            put(c, 8 + ((b >> 5) & 3), constant(0));
            put(c, src, constant(imm));
        } else {
            return false;
        }
        return true;
    }
    case 0xd7e9:
        if ((b & 0xf300) != 0x6300) {
            return false;
        }
        put(c, 8 + ((b >> 10) & 3), bit_and(v, constant(imm)));
        return true;
    case 0xd7f9:
        if ((b & 0xf3e0) != 0x0300) {
            return false;
        }
        put(c, 8 + ((b >> 10) & 3), add(v, load_data(i, constant(imm), 4)));
        return true;
    case 0xd7fe:
        /* This selector bounds the receive cursor in 41F3. */
        if (b != 0x0761) {
            return false;
        }
        c->pred[0] = v.known == UINT32_MAX
            ? constant((int32_t)v.bits < (int32_t)imm)
            : bit_and(unknown(source(v)), constant(1));
        return true;
    case 0xf9c8:
        if (b != 0xa0e3 || imm) {
            return false;
        }
        /* Restore the scalar saved after the frame pointer, then the frame. */
        put(c, src, pop(i));
        put(c, (b >> 5) & 7, pop(i));
        return true;
    default:
        return false;
    }
}

static void dump_value(GString *line, const char *name, unsigned n, Value v)
{
    g_string_append_printf(line, " %s%u=%08x/%08x@%x", name, n,
                           v.bits, v.known, source(v));
}

static void dump_core(MC892APU0 *s, GString *out, const Core *c)
{
    g_string_append_printf(out, " target=%04x slots=%u repeat=%d block=%04x..%04x/%u mode=%04x",
                          c->target, c->slots, c->repeat, c->block[0].start,
                          c->block[0].end, c->block[0].extra, c->mode);
    g_string_append_printf(out, " rblock=%04x..%04x/%u",
                           c->block[1].start, c->block[1].end, c->block[1].extra);
    dump_value(out, "LR", 0, c->lr);
    for (unsigned k = 0; k < ARRAY_SIZE(c->r); k++) {
        dump_value(out, "R", k, get(c, k));
        dump_value(out, "CR", k, c->cr[k]);
        dump_value(out, "XR", k, c->xr[k]);
    }
    for (unsigned k = 0; k < ARRAY_SIZE(c->step); k++) {
        dump_value(out, "P", k, c->pred[k]);
        dump_value(out, "STEP", k, c->step[k]);
    }
    for (unsigned k = 0; k < ARRAY_SIZE(port_selector); k++) {
        dump_value(out, "I", port_selector[k], c->port[k]);
    }
    if (qemu_loglevel_mask(CPU_LOG_EXEC)) {
        g_autofree char *data = g_compute_checksum_for_data(
            G_CHECKSUM_SHA256, s->data.bytes, WINDOW_BYTES);
        g_autofree char *unknown = g_compute_checksum_for_data(
            G_CHECKSUM_SHA256, s->unknown, WINDOW_BYTES);
        g_autofree char *code = g_compute_checksum_for_data(
            G_CHECKSUM_SHA256, s->code.bytes, WINDOW_BYTES);
        g_string_append_printf(out, " sram=%s unknown=%s code=%s", data, unknown, code);
    }
}

static void halt(Instruction *i)
{
    MC892APU0 *s = i->apu;
    const Core *c = &s->core;
    g_autoptr(GString) out = g_string_new("");
    s->state = HALTED;
    timer_del(s->timer);
    g_string_append_printf(out, "APU0 HALT gen=%" PRIu64 " ns=%" PRId64
                           " pc=%04x retired=%" PRIu64 " writes=%" PRIu64
                           " reason=%s detail=%x raw=",
                           s->generation, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL),
                           c->pc, s->retired, s->writes, i->fault, i->detail);
    for (unsigned k = 0; k < 4 && c->pc + (uint64_t)k < WINDOW_WORDS; k++) {
        g_string_append_printf(out, "%s%04x", k ? "," : "", fetch(s, c->pc + k));
    }
    dump_core(s, out, c);
    error_report("%s", out->str);
}

static bool plain_flow(const Core *c)
{
    return !c->slots && c->repeat < 0 && !c->block[0].end && !c->block[1].end;
}

static bool is_value(Value v, uint32_t bits)
{
    return v.known == UINT32_MAX && v.bits == bits;
}

static void park_poll(Instruction *i, uint32_t start, bool runtime)
{
    MC892APU0 *s = i->apu;
    s->poll_start = start;
    s->poll_end = i->pc + i->length;
    s->runtime_poll = runtime;
    s->state = WAITING;
    if (qemu_loglevel_mask(CPU_LOG_EXEC)) {
        g_autoptr(GString) out = g_string_new("");
        g_string_append_printf(out, "APU0 WAIT gen=%" PRIu64 " ns=%" PRId64
                               " pc=%04x back=%04x retired=%" PRIu64
                               " writes=%" PRIu64 " kind=%s",
                               s->generation, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL),
                               start, i->pc, s->retired, s->writes,
                               runtime ? "runtime" : "handshake");
        if (runtime) {
            g_string_append_printf(out, " watch=%04x", s->poll_flag);
            dump_core(s, out, &i->next);
        }
        qemu_log("%s\n", out->str);
    }
}

/* At this verified back edge the next lap must be a fixed point, including
 * the predicated store. A write to any input, destination or code lane wakes
 * execution. The code geometry is checked at the actual target in SRAM. */
static void runtime_idle(Instruction *i)
{
    static const uint16_t loop[] = {
        0xd7e6, 0xd306, 0, RUN_OBJECT / 2,
        0xedb0, 0x7180, RUN_OBJECT_FLAG, 0x4a70,
        0xd7e6, 0xd900, 0, RUN_STATUS / 2,
        0xd7e6, 0xd300, 0, RUN_DEFERRED / 2, 0x4a60,
        0xd7e6, 0xd105, 0x3f81, 0x0012,
        0xd7e6, 0xd904, 0, RUN_DEFERRED / 2,
        0xd7ea, 0x3160, 0, 0x0323,
        0xd7e6, 0xd303, 0, RUN_REQUEST / 2, 0xc70f, 0x8163,
        0xd7ee, 0x1020, 0xffff, 0xffd9,
    };
    MC892APU0 *s = i->apu;
    uint32_t end = i->pc + i->length, start = i->next.pc;
    if (!i->transfer || end < start || end - start != ARRAY_SIZE(loop)) {
        return;
    }
    for (unsigned k = 0; k < ARRAY_SIZE(loop); k++) {
        if (fetch(s, start + k) != loop[k]) {
            return;
        }
    }
    Value object = local_load(s, RUN_OBJECT, 4);
    Value request = local_load(s, RUN_REQUEST, 4);
    uint64_t flag_offset = 2 * ((uint64_t)object.bits + RUN_OBJECT_FLAG);
    if (object.known != UINT32_MAX || !span(flag_offset, 4) ||
        !is_value(get(&i->next, 6), object.bits) ||
        request.known != UINT32_MAX || request.bits == 1 ||
        !is_value(get(&i->next, 3), request.bits) ||
        !is_value(local_load(s, RUN_DEFERRED, 4), 0) ||
        !is_value(get(&i->next, 0), 0)) {
        return;
    }
    Value flag = local_load(s, flag_offset, 4);
    if (!flag.bits && (!is_value(flag, 0) ||
                       !is_value(local_load(s, RUN_STATUS, 4), 0))) {
        return;
    }
    s->poll_flag = flag_offset;
    park_poll(i, start, true);
}

/* Match the executed loop, never a firmware PC. Establish that both
 * destinations already held their resulting values on entry to this lap.
 * No slot, repeat, other load, or write may intervene. */
static void retired_poll(Instruction *i)
{
    MC892APU0 *s = i->apu;
    uint16_t h = i->words[0], b = i->words[1];
    if (!plain_flow(&s->core) || !plain_flow(&i->next)) {
        s->poll_stage = 0;
    } else if (h == 0xd7e6 && (b & 0xfff0) == 0xd300 &&
               !i->words[2] && i->words[3] == HOST_POINTER / 2 &&
               is_value(get(&s->core, b & 15), 0) &&
               is_value(get(&i->next, b & 15), 0) &&
               is_value(s->core.pred[0], 1)) {
        s->poll_reg = b & 15;
        s->poll_start = i->pc;
        s->poll_stage = 1;
    } else if (s->poll_stage == 1 && i->pc == s->poll_start + 4 &&
               h == (0x4a60 | s->poll_reg)) {
        s->poll_stage = 2;
    } else {
        if (s->poll_stage == 2 && i->pc == s->poll_start + 5 &&
            h == 0xd7ee && b == 0x1020 && i->transfer &&
            i->next.pc == s->poll_start &&
            is_value(local_load(s, HOST_POINTER, 4), 0)) {
            park_poll(i, s->poll_start, false);
        } else if (h == 0xd7ee && b == 0x1020) {
            runtime_idle(i);
        }
        s->poll_stage = 0;
    }
}

static void commit(Instruction *i, bool executed)
{
    MC892APU0 *s = i->apu;
    Store *external = NULL;
    for (unsigned k = 0; k < i->stores; k++) {
        if (i->store[k].external) {
            if (external) {
                fail(i, "multiple external writes", i->store[k].offset);
                halt(i);
                return;
            }
            external = &i->store[k];
        }
    }
    if (external) {
        uint32_t value = external->value.bits &
                         MAKE_64BIT_MASK(0, 8 * external->size);
        if (!bus_access(i, external->offset, external->size, true, &value)) {
            halt(i);
            return;
        }
    }
    s->retired += executed;
    for (unsigned k = 0; k < i->stores; k++) {
        Store *w = &i->store[k];
        if (w->external) {
            continue;
        }
        stn_le_p(s->data.bytes + w->offset, w->size, w->value.bits);
        stn_le_p(s->unknown + w->offset, w->size, ~w->value.known);
        for (uint32_t holes = (uint32_t)MAKE_64BIT_MASK(0, 8 * w->size) & ~w->value.known;
             holes; holes &= holes - 1) {
            unsigned bit = ctz32(holes);
            s->origin[w->offset + bit / 8][bit % 8] = w->value.origin[bit];
        }
        s->writes++;
        qemu_log_mask(CPU_LOG_EXEC,
                      "APU0 STORE gen=%" PRIu64 " ns=%" PRId64 " seq=%" PRIu64
                      " pc=%04x len=%u raw=%04x,%04x,%04x,%04x off=%04x size=%u"
                      " value=%08x known=%08x origin=%x\n",
                      s->generation, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL), s->retired,
                      i->pc, i->length, i->words[0], i->words[1], i->words[2],
                      i->words[3], w->offset, w->size, w->value.bits,
                      w->value.known, source(w->value));
    }
    if (i->irq_return) {
        s->in_slot = false;
    }
    if (i->transfer && s->runtime_poll && qemu_loglevel_mask(CPU_LOG_EXEC)) {
        qemu_log("APU0 FLOW gen=%" PRIu64 " seq=%" PRIu64 " pc=%04x target=%04x\n",
                 s->generation, s->retired, i->pc, i->next.target);
    }
    retired_poll(i);
    s->core = i->next;
}

static void step_one(MC892APU0 *s)
{
    Instruction i = { .apu = s, .pc = s->core.pc, .next = s->core };
    if (!insn_span(&i, i.pc, &i.length)) {
        halt(&i);
        return;
    }
    for (unsigned k = 0; k < i.length; k++) {
        i.words[k] = fetch(s, i.pc + k);
    }
    uint16_t h = i.words[0], b = i.words[1];
    bool body = s->core.repeat >= 0 && h != 0xd4f6;
    bool executed = !body || s->core.repeat != 0;
    i.next.pc += i.length;
    if (body && (h == 0x6062 || h == 0x6072 || (h & 0xff00) == 0x6c00)) {
        fail(&i, "nested repeat", h);
    } else if (executed) {
        bool decoded;
        switch (i.length) {
        case 1: decoded = short_op(&i, h); break;
        case 2: decoded = double_op(&i, h, b); break;
        case 3: decoded = triple_op(&i, h, b, i.words[2]); break;
        default:
            decoded = long_op(&i, h, b, ((uint32_t)i.words[2] << 16) | i.words[3]);
        }
        if (!decoded) {
            fail(&i, "unmodeled instruction", h);
        }
    }
    if (i.fault) {
        halt(&i);
        return;
    }
    if (body) {
        i.next.repeat = s->core.repeat - 1;
        if (i.next.repeat > 0) {
            i.next.pc = i.pc;
        } else {
            i.next.repeat = -1;
        }
    }
    if (s->core.slots && --i.next.slots == 0) {
        i.next.pc = i.next.target;
    }
    for (unsigned k = 0; k < ARRAY_SIZE(i.next.block); k++) {
        BlockRepeat *loop = &i.next.block[k];
        if (loop->end && i.next.pc == loop->end) {
            if (loop->extra) {
                loop->extra--;
                i.next.pc = loop->start;
            } else {
                loop->end = 0;
            }
        }
    }
    commit(&i, executed);
}

static void schedule(MC892APU0 *s)
{
    timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + SLICE_NS);
}

static bool runtime_irq_ready(const MC892APU0 *s)
{
    return s->runtime_poll && !s->in_slot && !s->core.irq_masked;
}

static bool slot_pending(const MC892APU0 *s)
{
    return s->state == WAITING && runtime_irq_ready(s) &&
           (s->pending_slot || s->ssp2_irq);
}

static void enter_slot(MC892APU0 *s, unsigned slot)
{
    static const uint16_t vectors[] = {
        [3] = SLOT3_VECTOR, [4] = SLOT4_VECTOR, [5] = SLOT5_VECTOR,
    };
    s->ssp2_interrupted_run = s->state == RUNNING;
    if (s->ssp2_interrupted_run) {
        memcpy(s->interrupted_pred, s->core.pred, sizeof(s->interrupted_pred));
    }
    s->in_slot = true;
    s->irq_return = s->core.pc;
    s->core.pc = vectors[slot];
    s->state = RUNNING;
    qemu_log_mask(CPU_LOG_EXEC, "APU0 SLOT gen=%" PRIu64 " ns=%" PRId64
                  " slot=%u pc=%04x resume=%04x\n", s->generation,
                  qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL), slot, s->core.pc, s->irq_return);
}

static void tick(void *opaque)
{
    MC892APU0 *s = opaque;
    if (slot_pending(s)) {
        unsigned slot = s->pending_slot ? s->pending_slot : 4;
        s->pending_slot = 0;
        enter_slot(s, slot);
    }
    for (unsigned k = 0; k < SLICE_STEPS && s->state == RUNNING; k++) {
        /* Vector entry latches a return PC. Retire delay slots and repeats
         * before taking a live SSP2 interrupt. */
        if (s->ssp2_irq && runtime_irq_ready(s) && plain_flow(&s->core)) {
            enter_slot(s, 4);
        }
        step_one(s);
    }
    if (s->state == RUNNING || slot_pending(s)) {
        schedule(s);
    }
}

static void trace_bus(MC892APU0 *s, const char *op, hwaddr off,
                      unsigned size, uint64_t value)
{
    if (qemu_loglevel_mask(CPU_LOG_EXEC)) {
        uint64_t pc = current_cpu ? CPU_GET_CLASS(current_cpu)->get_pc(current_cpu) : 0;
        qemu_log("APU0 BUS_%s gen=%" PRIu64 " ns=%" PRId64 " cpu=%d pc=%08" PRIx64
                 " off=%04" HWADDR_PRIx " size=%u value=%08" PRIx64 "\n",
                 op, s->generation, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL),
                 current_cpu ? current_cpu->cpu_index : -1, pc, off, size, value);
    }
}

static bool runtime_bus(const MC892APU0 *s, hwaddr off, unsigned size)
{
    if (overlaps(off, size, HOST_STATUS, 0x600)) {
        return true;
    }
    /* The runtime block is named by M[020A]. Its flag precedes the
     * ARM command records. Suppress tracing until that pointer exists. */
    Value object = local_load(s, RUN_OBJECT, 4);
    uint64_t flag = 2 * ((uint64_t)object.bits + RUN_OBJECT_FLAG);
    return object.bits && object.known == UINT32_MAX && span(flag, 4) &&
           overlaps(off, size, flag, flag + 0x220);
}

static MemTxResult window_read(void *opaque, hwaddr off, uint64_t *value,
                               unsigned size, MemTxAttrs attrs)
{
    Window *w = opaque;
    MC892APU0 *s = w->apu;
    *value = 0;
    if (!span(off, size)) {
        return MEMTX_ERROR;
    }
    if (!w->code) {
        for (unsigned k = 0; k < size; k++) {
            if (s->unknown[off + k]) {
                error_report("APU0 unmodeled bus read gen=%" PRIu64
                             " off=%04" HWADDR_PRIx " unknown=%02x origin=%x",
                             s->generation, off + k, s->unknown[off + k],
                             s->origin[off + k][ctz32(s->unknown[off + k])]);
                return MEMTX_ERROR;
            }
        }
    }
    *value = ldn_le_p(w->bytes + off, size);
    if (!w->code && s->generation && *value &&
        qemu_loglevel_mask(CPU_LOG_EXEC) && runtime_bus(s, off, size)) {
        trace_bus(s, "R", off, size, *value);
    }
    return MEMTX_OK;
}

static MemTxResult window_write(void *opaque, hwaddr off, uint64_t value,
                                unsigned size, MemTxAttrs attrs)
{
    Window *w = opaque;
    MC892APU0 *s = w->apu;
    bool wake = false;
    if (!span(off, size)) {
        return MEMTX_ERROR;
    }
    stn_le_p(w->bytes + off, size, value);
    if (!w->code) {
        memset(s->unknown + off, 0, size);
        if (s->state == WAITING && s->runtime_poll) {
            wake = overlaps(off, size, RUN_OBJECT, RUN_OBJECT + 4) ||
                   overlaps(off, size, RUN_REQUEST, RUN_REQUEST + 4) ||
                   overlaps(off, size, RUN_DEFERRED, RUN_DEFERRED + 4) ||
                   overlaps(off, size, RUN_STATUS, RUN_STATUS + 4) ||
                   overlaps(off, size, s->poll_flag, s->poll_flag + 4);
        } else {
            wake = overlaps(off, size, HOST_POINTER, HOST_POINTER + 4);
        }
        if (s->generation && qemu_loglevel_mask(CPU_LOG_EXEC) &&
            runtime_bus(s, off, size)) {
            trace_bus(s, "W", off, size, value);
        }
    } else {
        s->poll_stage = 0;
        if (s->state == WAITING) {
            for (unsigned j = 0; j < size; j++) {
                uint32_t pc = ((off + j) / 2) ^ 3;
                wake |= pc >= s->poll_start && pc < s->poll_end;
            }
        }
    }
    if (s->state == WAITING && wake) {
        qemu_log_mask(CPU_LOG_EXEC, "APU0 WAKE gen=%" PRIu64 " ns=%" PRId64
                      " off=%04" HWADDR_PRIx " size=%u code=%u\n",
                      s->generation, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL),
                      off, size, w->code);
        s->state = RUNNING;
        schedule(s);
    }
    return MEMTX_OK;
}

static const MemoryRegionOps window_ops = {
    .read_with_attrs = window_read,
    .write_with_attrs = window_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void reset_core(MC892APU0 *s)
{
    timer_del(s->timer);
    s->state = IDLE;
    s->poll_stage = 0;
    s->runtime_poll = false;
    s->pending_slot = 0;
    s->in_slot = false;
}

void mc892_apu0_reset(MC892APU0 *s)
{
    reset_core(s);
}

static bool queue_slot(MC892APU0 *s, unsigned slot)
{
    if (!s->runtime_poll || s->pending_slot ||
        (s->state != WAITING && s->state != RUNNING)) {
        return false;
    }
    s->pending_slot = slot;
    if (s->state == WAITING) {
        schedule(s);
    }
    return true;
}

bool mc892_apu0_trigger_slot(MC892APU0 *s, unsigned slot)
{
    return slot == 3 && queue_slot(s, slot);
}

bool mc892_apu0_bis_gpio_edge(MC892APU0 *s, unsigned slot)
{
    return (slot == 3 || slot == 5) && queue_slot(s, slot);
}

void mc892_apu0_set_ssp2_irq(MC892APU0 *s, bool level)
{
    if (s->ssp2_irq == level) {
        return;
    }
    s->ssp2_irq = level;
    qemu_log_mask(CPU_LOG_EXEC, "APU0 SSP2_IRQ ns=%" PRId64 " level=%d\n",
                  qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL), level);
    if (level && slot_pending(s)) {
        schedule(s);
    }
}

void mc892_apu0_set_bus(MC892APU0 *s, MC892APU0Bus bus, void *opaque)
{
    s->bus = bus ? bus : system_bus;
    s->bus_opaque = opaque;
}

void mc892_apu0_control(MC892APU0 *s, uint32_t old_word, uint32_t new_word)
{
    if (!((old_word ^ new_word) & RESET_BIT)) {
        return;
    }
    reset_core(s);
    if (new_word & RESET_BIT) {
        return;
    }
    /* Falling edge resets the core; both bus-visible stores survive. */
    Core *c = &s->core;
    memset(c, 0, sizeof(*c));
    for (unsigned k = 0; k < ARRAY_SIZE(c->r); k++) {
        c->r[k] = unknown(SOURCE_REG | k);
        c->cr[k] = unknown(SOURCE_CR | k);
        c->xr[k] = unknown(SOURCE_XR | k);
    }
    for (unsigned k = 0; k < ARRAY_SIZE(c->pred); k++) {
        c->pred[k] = unknown(SOURCE_PRED | k);
        c->step[k] = unknown(SOURCE_STEP | k);
    }
    for (unsigned k = 0; k < ARRAY_SIZE(port_selector); k++) {
        c->port[k] = unknown(SOURCE_PORT | port_selector[k]);
    }
    for (unsigned k = 0; k < ARRAY_SIZE(c->irq_shadow); k++) {
        c->irq_shadow[k] = unknown(SOURCE_CR | (0x100 + k));
    }
    c->lr = unknown(SOURCE_LR);
    c->repeat = -1;
    s->generation++;
    s->retired = s->writes = 0;
    s->state = RUNNING;
    qemu_log_mask(CPU_LOG_EXEC, "APU0 RELEASE gen=%" PRIu64 " ns=%" PRId64
                  " ctrl=%08x->%08x pc=%04x\n", s->generation,
                  qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL), old_word, new_word, c->pc);
    schedule(s);
}

static void init_window(MC892APU0 *s, Window *w, MemoryRegion *parent,
                        bool code, hwaddr address, const char *name)
{
    w->apu = s;
    w->code = code;
    memory_region_init_io(&w->region, OBJECT(s), &window_ops, w, name, WINDOW_BYTES);
    memory_region_add_subregion(parent, address, &w->region);
}

static void set_trigger_slot3(Object *obj, bool value, Error **errp)
{
    if (value && !mc892_apu0_trigger_slot((MC892APU0 *)obj, 3)) {
        error_setg(errp, "APU0 slot 3 requires an active runtime poll");
    }
}

static void set_trigger_slot5(Object *obj, bool value, Error **errp)
{
    /* The explicit diagnostic request is independent of board IRQ routing. */
    if (value && !queue_slot((MC892APU0 *)obj, 5)) {
        error_setg(errp, "APU0 slot 5 requires an active runtime poll");
    }
}

static void set_trigger_slot4(Object *obj, bool value, Error **errp)
{
    if (value && !queue_slot((MC892APU0 *)obj, 4)) {
        error_setg(errp, "APU0 slot 4 requires an active runtime poll");
    }
}

MC892APU0 *mc892_apu0_create(Object *owner, MemoryRegion *system_memory)
{
    Object *obj = object_new(TYPE_MC892_APU0);
    MC892APU0 *s = (MC892APU0 *)obj;
    object_property_add_child(owner, "apu0", obj);
    object_unref(obj);
    init_window(s, &s->data, system_memory, false, APU_DATA_BASE, "mc892.apu0-data");
    init_window(s, &s->code, system_memory, true, APU_CODE_BASE, "mc892.apu0-code");
    mc892_apu0_set_bus(s, NULL, NULL);
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, tick, s);
    object_property_add_bool(obj, "trigger-slot3", NULL, set_trigger_slot3);
    object_property_add_bool(obj, "trigger-slot4", NULL, set_trigger_slot4);
    object_property_add_bool(obj, "trigger-slot5", NULL, set_trigger_slot5);
    return s;
}

static void apu_finalize(Object *obj)
{
    MC892APU0 *s = (MC892APU0 *)obj;
    if (s->timer) {
        timer_del(s->timer);
        timer_free(s->timer);
    }
}

static const TypeInfo apu_type = {
    .name = TYPE_MC892_APU0,
    .parent = TYPE_OBJECT,
    .instance_size = sizeof(MC892APU0),
    .instance_finalize = apu_finalize,
};

static void register_apu(void)
{
    type_register_static(&apu_type);
}
type_init(register_apu)
