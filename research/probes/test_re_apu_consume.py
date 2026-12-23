"""MC892 V2.40 APU0 runtime checks with memory-only retail inputs."""
import contextlib
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import tempfile
import unittest

import s1_coproc_re as coproc
import s1_mode_apu_re as mode
from test_re_coproc_isa import apu0_patch, _apu0_qtest_snapshot, _check_apu0_registers
from qemu.test_osd_sd_input import qemu_flags


DATA = 0x7B000000
CODE = 0x7B020000
POINTER = 0x7B00A000
CTRL = 0x7C14071C
SSP = 0x7F042000
ACK = 0x7F085004
ACK5 = 0x7F08500C
GPIO = 0x7F081C04
RING_FIELDS = (mode.RING, mode.PROD, mode.CONS)
STARTUP = tuple((opcode, 0x100 + i, 0x200 + i, 0x300 + i)
                for i, (_, opcode, _) in enumerate(mode.STARTUP_COMMANDS))
APU_SOURCE = Path(__file__).resolve().parents[2] / "qemu"

# Link the production executor against the QEMU headers and a fake scheduler.
# Section GC drops QOM and the ARM MMIO windows, which this harness never creates.
HOST_PROBE = r"""
#include "qemu/osdep.h"
#include "qemu/module.h"
#include <sys/prctl.h>
#undef type_init
#define type_init(function) __attribute__((unused)) static void (*init)(void) = function;
#include "mc892_apu0.c"

AddressSpace address_space_memory;
int qemu_loglevel;
void qemu_log(const char *fmt, ...) {}
void error_report(const char *fmt, ...) {}
void timer_mod(QEMUTimer *ts, int64_t expire) {}
void timer_del(QEMUTimer *ts) {}
int64_t qemu_clock_get_ns(QEMUClockType type) { return 0; }

uint32_t address_space_ldl_le(AddressSpace *as, hwaddr address,
                             MemTxAttrs attrs, MemTxResult *result)
{
    abort();
}

uint16_t address_space_lduw_le(AddressSpace *as, hwaddr address,
                              MemTxAttrs attrs, MemTxResult *result)
{
    abort();
}

void address_space_stl_le(AddressSpace *as, hwaddr address, uint32_t value,
                         MemTxAttrs attrs, MemTxResult *result)
{
    abort();
}

void address_space_stw_le(AddressSpace *as, hwaddr address, uint16_t value,
                         MemTxAttrs attrs, MemTxResult *result)
{
    abort();
}

typedef struct {
    unsigned ack, clocks, tx, rx, level;
    bool reject_ack;
} Probe;

static bool bus(void *opaque, uint32_t address, unsigned size,
                bool write, uint32_t *value)
{
    Probe *p = opaque;
    if (address == SLOT3_ACK) {
        assert(write && size == 4 && *value == 0x3000);
        p->ack++;
        return !p->reject_ack;
    }
    if (address == SSP2_GPIO) {
        assert(write && size == 4 && *value == 0x10000001 - p->level);
        p->level++;
    } else if (address == TIMER_VALUE) {
        assert(!write && size == 4);
        p->clocks++;
        *value = 0x1357;
    } else if (address == SSP2_BASE + 8) {
        assert(size == 2);
        if (write) {
            p->tx++;
        } else {
            p->rx++;
            *value = 0;
        }
    } else {
        assert(size == 2 && (address == SSP2_BASE + 4 ||
                           address == SSP2_BASE + 0xc ||
                           address == SSP2_BASE + 0x14));
        if (!write) {
            *value = (address == SSP2_BASE + 0xc && p->tx > p->rx) ? 4 : 0;
        }
    }
    return true;
}

int main(int argc, char **argv)
{
    MC892APU0 *s = g_new0(MC892APU0, 1);
    Probe probe = { .reject_ack = argc > 1 };
    if (prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0) {
        return 1;
    }
    assert(fread(s->code.bytes, 1, WINDOW_BYTES, stdin) == WINDOW_BYTES);
    assert(fread(s->data.bytes, 1, WINDOW_BYTES, stdin) == WINDOW_BYTES);
    mc892_apu0_set_bus(s, bus, &probe);
    assert(!mc892_apu0_trigger_slot(s, 3));
    stl_le_p(s->data.bytes + 0xa020, SSP2_GPIO);
    stl_le_p(s->data.bytes + 0xa024, SSP2_BASE);
    stl_le_p(s->data.bytes + 0xa02c, SLOT3_ACK);
    mc892_apu0_control(s, RESET_BIT, 0);
    for (unsigned i = 0; i < 8 && s->state == RUNNING; i++) {
        tick(s);
    }
    assert(s->state == WAITING && !s->runtime_poll);
    stl_le_p(s->data.bytes + HOST_POINTER, 0x7b00a000);
    s->state = RUNNING;
    for (unsigned i = 0; i < 64 && s->state == RUNNING; i++) {
        tick(s);
    }
    assert(s->state == WAITING && s->core.pc == 0x3eb3);
    stl_le_p(s->data.bytes + 0x5bac, 1);
    stl_le_p(s->data.bytes + 2 * 0x3450, 1);
    assert(!mc892_apu0_trigger_slot(s, 2));
    assert(mc892_apu0_trigger_slot(s, 3));
    assert(!mc892_apu0_trigger_slot(s, 3));
    for (unsigned i = 0; i < 16 && s->state != HALTED; i++) {
        tick(s);
    }
    assert(s->state == HALTED && probe.ack == 1);
    assert(s->core.pc == (probe.reject_ack ? 0x0531 : 0x1794));
    assert(!local_load(s, RUN_DEFERRED, 4).bits);
    assert(!local_load(s, RUN_REQUEST, 4).bits);
    assert(probe.tx == (probe.reject_ack ? 0 : 16));
    assert(probe.rx == (probe.reject_ack ? 0 : 3));
    assert(probe.clocks == (probe.reject_ack ? 0 : 2));
    assert(probe.level == (probe.reject_ack ? 0 : 2));
    g_free(s);
    return 0;
}
"""


@contextlib.contextmanager
def qtest_session(binary):
    with contextlib.ExitStack() as stack:
        host, child = (stack.enter_context(sock) for sock in socket.socketpair())
        qmp, qmp_child = (stack.enter_context(sock) for sock in socket.socketpair())
        reader = stack.enter_context(host.makefile("rb"))
        qmp_reader = stack.enter_context(qmp.makefile("rb"))
        trace = stack.enter_context(os.fdopen(os.memfd_create("apu0-consume"), "rb"))
        host.settimeout(5)
        qmp.settimeout(5)
        args = [str(binary), "-M", "mc892", "-accel", "qtest", "-nodefaults",
                "-display", "none", "-serial", "none", "-monitor", "none",
                "-qtest", "stdio", "-qtest-log", "/dev/null", "-d", "exec",
                "-chardev", f"socket,id=control,fd={qmp_child.fileno()}",
                "-mon", "chardev=control,mode=control"]
        proc = stack.enter_context(subprocess.Popen(
            args, stdin=child, stdout=child, stderr=trace,
            pass_fds=(qmp_child.fileno(),),
        ))
        child.close()
        qmp_child.close()

        def logs():
            return os.pread(trace.fileno(), os.fstat(trace.fileno()).st_size, 0).decode()

        def command(line):
            host.sendall((line + "\n").encode("ascii"))
            reply = reader.readline().rstrip()
            if reply != b"OK" and not reply.startswith(b"OK "):
                raise AssertionError((line.split()[0], reply[:100]))
            return reply[3:]

        def qmp_command(operation, **arguments):
            qmp.sendall(json.dumps({"execute": operation, "arguments": arguments}).encode() + b"\n")
            while True:
                reply = json.loads(qmp_reader.readline())
                if "event" not in reply:
                    return reply

        try:
            if "QMP" not in json.loads(qmp_reader.readline()):
                raise AssertionError("missing QMP greeting")
            if "return" not in qmp_command("qmp_capabilities"):
                raise AssertionError("QMP capabilities negotiation failed")
            yield command, qmp_command, logs
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def load_qtest(command, parts, *, ssp_loopback=True):
    for base, key in ((DATA, "apu0_data_i"), (CODE, "apu0_code_i")):
        blob = parts[key][:65536]
        for offset in range(0, len(blob), 1024):
            block = blob[offset:offset+1024]
            command(f"write {base+offset:#x} {len(block)} 0x{block.hex()}")
    for offset, address in ((0x20, GPIO), (0x24, SSP), (0x2C, ACK)):
        command(f"writel {POINTER+offset:#x} {address:#x}")
    command("writel 0x7f020028 0x02")
    command("writel 0x7f020020 0x1357")
    if ssp_loopback:
        command(f"writel {SSP:#x} 0x0f")
        command(f"writel {SSP+4:#x} 1")  # APU0 enables SSE in the callback chain.
    command(f"writel {CTRL:#x} 0x1f")
    command(f"writel {CTRL:#x} 0x17")
    step(command, 40)
    if int(command(f"readl {DATA+0x400:#x}"), 0) != 0x2100:
        raise AssertionError("first APU0 reply")
    command(f"writel {DATA+0x408:#x} {POINTER:#x}")
    step(command, 40)
    if int(command(f"readl {DATA+0x404:#x}"), 0) != 1:
        raise AssertionError("second APU0 reply")


def step(command, count):
    for _ in range(count):
        command("clock_step 1000")


def ring_writes(start, records):
    ring, prod, cons = RING_FIELDS
    yield cons, 4, start
    for counter, record in enumerate(records, start):
        slot = ring + 8 * (counter & 63)
        for index, field in enumerate(record):
            yield slot + 2*index, 2, field
    yield prod, 4, start + len(records)


def publish(command, start, records):
    for address, size, value in ring_writes(start, records):
        width = "l" if size == 4 else "w"
        command(f"write{width} {address:#x} {value:#x}")
    command(f"writel {mode.HOST_FLAG:#x} 1")


def trigger(qmp):
    reply = qmp("qom-set", path="/machine/apu0", property="trigger-slot3", value=True)
    if "return" not in reply:
        raise AssertionError(reply)


def consumer_probe(code):
    """Redirect the existing request call only in the isolated ring probe."""
    entry, loop = 0x3EDE, 0x7F00
    displacement = (loop - (entry + 4)) & 0xFFFFFFFF
    edits = {entry + 2: displacement >> 16, entry + 3: displacement & 0xFFFF}
    body = [0xCBDF, 0x0087, 0xCBD7, 0x00C7, 0xCBCF, 0x0107, 0xCBC7, 0x0047]
    displacement = (0x12ED - (loop + len(body) + 4)) & 0xFFFFFFFF
    body.extend((0xD7EA, 0x3360, displacement >> 16, displacement & 0xFFFF))
    body.append(0x4A70)  # R0 != 0: 12ED returned a record.
    displacement = (-(len(body) + 4)) & 0xFFFFFFFF
    body.extend((0xD7EE, 0x1020, displacement >> 16, displacement & 0xFFFF))
    stop = loop + len(body)
    body.extend((0xDA00, 0, 0))  # End sentinel of this fixture.
    edits.update({loop + index: word for index, word in enumerate(body)})
    return apu0_patch(code, edits), stop


def dispatch_probe(code):
    """Use the P6-D isolated call site to enter the retail dispatcher once."""
    entry, wrapper = 0x3EDE, 0x7F00
    displacement = (wrapper - (entry + 4)) & 0xFFFFFFFF
    edits = {entry + 2: displacement >> 16, entry + 3: displacement & 0xFFFF}
    for index, word in enumerate((0xD7E6, 0x730C, 0, 1, 0xA700, 0x2EC8)):
        edits[wrapper + index] = word
    return apu0_patch(code, edits)


class RetailConsume(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.name == "posix":
            import resource
            limits = resource.getrlimit(resource.RLIMIT_CORE)
            resource.setrlimit(resource.RLIMIT_CORE, (0, limits[1]))
            cls.addClassCleanup(resource.setrlimit, resource.RLIMIT_CORE, limits)
        cls.parts, _ = coproc.read_segments(coproc.stock.default_firmware(),
                                            coproc.stock.DEFAULT_KEY_FILE,
                                            names=("apu0_code_i", "apu0_data_i"))
        binary = os.getenv("MC892_BOARD_QEMU")
        build = os.getenv("MC892_QEMU_BUILD")
        cls.binary = Path(binary) if binary else Path(build) / "obj/qemu-system-arm" if build else None
        cls.build = Path(build) if build else cls.binary.parent.parent if cls.binary else None

    def test_retail_wake_encodings(self):
        code = self.parts["apu0_code_i"]
        for pc, expected in {
            0x000E: (0xA700, 0x0295), 0x0296: (0xC140, 0x0000),
            0x0309: (0xD7E6, 0xD300, 0, 0x484A), 0x0312: (0x6E80,),
            0x0531: (0x1020,), 0x053F: (0xD7E6, 0xD900, 0, 0x0218),
            0x3ECC: (0xD7EA, 0x3160, 0, 0x0323),
            0x4213: (0xC74E, 0x0044), 0x421C: (0xA00F, 0xFFFF),
            0x421E: (0xC4A6, 0x4100), 0x4231: (0xC14E, 0x4460),
            0x423B: (0xD7FE, 0x0761, 0, 0x7FE3),
            0x424F: (0xD7E6, 0xDB00, 0, 0x0210),
            0x3EDE: (0xD7EA, 0x3360, 0xFFFF, 0xF2B4),
            0x319E: (0xC140, 0x0000),
            0x3599: (0xD7EA, 0xF360, 0xFFFF, 0xF92B),
            0x2F02: (0xD7EA, 0xF360, 0xFFFF, 0xE3E7),
        }.items():
            actual = tuple(struct.unpack_from("<H", code, 2 * (i ^ 3))[0]
                           for i in range(pc, pc + len(expected)))
            self.assertEqual(actual, expected, f"{pc:04x}")

    def test_retail_subtract_receive_load_and_predication_differential(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        wrapper, call = 0x7F00, 0x3EDE
        delta = (wrapper - (call + 4)) & 0xFFFFFFFF
        edits = {call + 2: delta >> 16, call + 3: delta & 0xFFFF}
        body, expected = [], []

        def result(reg, value):
            address = 0x7000 + 2*len(expected)
            body.extend((0xD7E6, 0xDB00 | reg, 0, address))
            expected.append((address, value))

        for pc, source, initial, destination, literal, value in (
                (0x1730, 0, 0x1E69, 1, 0x18EF, 0x057A),
                (0x2A9D, 5, 0x27C4, 0, 0x01E4, 0x25E0),
                (0x2AA1, 5, 0x27C4, 1, 0x016C, 0x2658),
                (0x35B6, 5, 0x2514, 1, 0x0668, 0x1EAC),
                (0x6D58, 2, 0x10001, 2, 0xFFFE, 3),
                (0x6D58, 2, 2, 2, 0xFFFE, 0xFFFF0004)):
            encoding = tuple(struct.unpack_from("<H", image, 2*((pc+i) ^ 3))[0] for i in range(4))
            self.assertEqual(encoding, (0xD7E5, 0x5300 | destination << 5 | source, 0, literal))
            body.extend((0xD7E6, 0x7300 | source, initial >> 16, initial & 0xFFFF, *encoding))
            result(destination, value)

        for pc, words, reg, value in ((0x1787, (0xC4A6, 0x0000), 0, 0xAA55),
                                       (0x1793, (0x1A00,), 8, 0x1234AA55)):
            actual = tuple(struct.unpack_from("<H", image, 2*((pc+i) ^ 3))[0] for i in range(len(words)))
            self.assertEqual(actual, words)
            body.extend((0xD7E6, 0x7300, 0, 0x7FE0, 0xD7E6, 0x7308, 0x1234, 0x5678, *words))
            result(reg, value)
        index_load = tuple(struct.unpack_from("<H", image, 2*(pc ^ 3))[0] for pc in (0x1780, 0x1781))
        sample_flag = tuple(struct.unpack_from("<H", image, 2*(pc ^ 3))[0] for pc in (0x1779, 0x177A))
        self.assertEqual(index_load, (0xC4A6, 0x5000))
        self.assertEqual(sample_flag, (0xCDC7, 0xA060))
        for address, flag in ((0x7142, 0), (0x7144, 1)):
            body.extend((0xD7E6, 0x7306, 0, address, *sample_flag, 0x4300, 0xC0A0, 0x0040))
            result(0, int(flag == 0))
            body.extend((0xD7E6, 0x7301, 0, address, *index_load))
            result(0, flag)
        for pc, reg, selector, literal, values in ((0x3683, 0, 0x9080, 0x01C0, (0x01C0, 1)),
                                                    (0x48D8, 12, 0x918C, 0x01FF, (0, 0x01FF))):
            words = tuple(struct.unpack_from("<H", image, 2*((pc+i) ^ 3))[0] for i in range(3))
            self.assertEqual(words, (0xED83, selector, literal))
            for initial, value in enumerate(values):
                body.extend((0xD7E6, 0x7300, 0, initial))
                if reg != 0:
                    body.extend((0xD7E6, 0x7300 | reg, 0, initial))
                body.extend((0x4A60, *words))
                result(reg, value)
        stop = wrapper + len(body)
        body.extend((0xDA00, 0, 0))  # End sentinel in the isolated instruction probe.
        edits.update({wrapper + i: word for i, word in enumerate(body)})
        code = apu0_patch(image, edits)
        cpu = coproc.APU0Emulator(code, data, p7d=True)
        with self.binary.open("rb") as executable:
            log, checkpoints, _ = _apu0_qtest_snapshot(
                executable.fileno(), code, data, POINTER, cpu,
                (((DATA+2*0x7FE0, 4, 0xBEEFAA55),
                  (DATA+2*0x7142, 4, 0x5A5A0000), (DATA+2*0x7144, 4, 0xCAFE0001),
                  (DATA+0x420, 4, 1)),),
            )
        for line, snapshot in checkpoints:
            _check_apu0_registers(self, line, snapshot, "isolated instructions")
        self.assertEqual(cpu.halt["pc"], stop)
        writes = [(a.address, a.value.value) for a in cpu.accesses if a.kind == "W" and a.instruction.pc >= wrapper]
        self.assertEqual(writes, expected)
        actual = [(int(off, 16)//2, int(bits, 16)) for pc, off, bits in re.findall(
            r"APU0 STORE .*?pc=(\w+) .*?off=(\w+) size=4 value=(\w+)", log) if int(pc, 16) >= wrapper]
        self.assertEqual(actual, expected)

    def test_retail_bis_receive_high_byte_differential(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        wrapper, call = 0x7F00, 0x3EDE
        delta = (wrapper - (call + 4)) & 0xFFFFFFFF
        edits = {call + 2: delta >> 16, call + 3: delta & 0xFFFF}
        body, expected = [], []
        for pc, source, initial, high_byte in (
                (0x30F3, 8, 0xFEDC8067, 0x80),
                (0x310D, 8, 0xFFFF00FF, 0x00),
                (0x316C, 10, 0xCAFEFE11, 0xFE)):
            words = tuple(struct.unpack_from("<H", image, 2*((pc+i) ^ 3))[0]
                          for i in range(2))
            self.assertEqual(words, (0xC207, 0xF870 | (source - 8)))
            address = 0x7000 + 2*len(expected)
            body.extend((0xD7E6, 0x7300 | source, initial >> 16, initial & 0xFFFF,
                         *words, 0xD7E6, 0xDB08, 0, address))
            expected.append((address, high_byte))
        stop = wrapper + len(body)
        body.extend((0xDA00, 0, 0))
        edits.update({wrapper + i: word for i, word in enumerate(body)})
        code = apu0_patch(image, edits)
        cpu = coproc.APU0Emulator(code, data, p7d=True)
        with self.binary.open("rb") as executable:
            _, checkpoints, _ = _apu0_qtest_snapshot(
                executable.fileno(), code, data, POINTER, cpu, (((DATA+0x420, 4, 1),),),
            )
        for line, snapshot in checkpoints:
            _check_apu0_registers(self, line, snapshot, "BIS reply and checksum bytes")
        self.assertEqual(cpu.halt["pc"], stop)
        self.assertEqual([(address, cpu.arm_read(2*address, 4)) for address, _ in expected],
                         expected)
        self.assertEqual(cpu.state.get(10).value, 0xCAFEFE11)

    def test_retail_bis_tail_load_agreement_differential(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        self.assertEqual(tuple(struct.unpack_from("<H", image, 2*(pc ^ 3))[0]
                               for pc in range(0x30E2, 0x30E5)), (0xED83, 0xB980, 0x7FEF))
        # Follow the tail check and stop at the loop target or after the R8 load.
        code = apu0_patch(image, {0x30B2: 0xDA00, 0x30F3: 0xDA00})
        for tail, neighbor, stop in ((0, 0, 0x30B2), (0x0080, 0, 0x30F3),
                                      (0x0080, 0x5A5A, 0x30E2), (0x8001, 0, 0x30E2)):
            with self.subTest(tail=tail, neighbor=neighbor):
                cpu = coproc.APU0Emulator(code, data, p7d=True)
                inputs = (((DATA+2*0x7FEF, 2, tail), (DATA+2*0x7FF0, 2, neighbor),
                           (DATA+0x420, 4, 1)),)
                with self.binary.open("rb") as executable:
                    _, checkpoints, _ = _apu0_qtest_snapshot(
                        executable.fileno(), code, data, POINTER, cpu, inputs,
                    )
                for line, snapshot in checkpoints:
                    _check_apu0_registers(self, line, snapshot, "BIS tail load")
                self.assertEqual(cpu.halt["pc"], stop)
                if stop == 0x30E2:
                    self.assertEqual(cpu.halt["reason"], "AMBIGUOUS_RECEIVE_TAIL")
                    self.assertIn("reason=ambiguous receive tail", checkpoints[-1][0])
                else:
                    self.assertEqual(cpu.state.get(0).require("BIS tail byte"), tail)
                    if stop == 0x30F3:
                        self.assertEqual(cpu.state.get(8).require("BIS tail in R8"), tail)

    def test_retail_bis_reply_words_keep_only_lower_halves(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        for pc, selector, address in ((0x30FD, 0xB98B, 0x7FEE), (0x3100, 0xB98A, 0x7FED),
                                      (0x3103, 0xB989, 0x7FEC)):
            words = tuple(struct.unpack_from("<H", image, 2*(i ^ 3))[0] for i in range(pc, pc+3))
            self.assertEqual(words, (0xED83, selector, address))
        call = 0x3EDE
        delta = (0x30FD - (call + 4)) & 0xFFFFFFFF
        self.assertEqual(tuple(struct.unpack_from("<H", image, 2*(i ^ 3))[0]
                               for i in (0x12B1, 0x12B2)), (0xCE27, 0xC046))
        # Stop the prefix fixture before entering the ring-full branch.
        code = apu0_patch(image, {call + 2: delta >> 16, call + 3: delta & 0xFFFF, 0x12B7: 0xDA00})
        cases = (
            ((0, 0, 0), 0x0080, 0, 0, 1),
            ((0x0123, 0x4567, 0x789A), 0x6E80, 63, 81, 64),
            ((0x8001, 0xFFFF, 0xFEDC), 0x0080, 0xFFFFFFFF, 127, 0),
        )
        for payload, tail, producer, consumer, next_producer in cases:
            with self.subTest(payload=payload, tail=tail, producer=producer, consumer=consumer):
                cpu = coproc.APU0Emulator(code, data, p7d=True)
                words = tuple((DATA+2*(0x7FEC+i), 2, value)
                              for i, value in enumerate((*payload, tail, 0)))
                with self.binary.open("rb") as executable:
                    _, checkpoints, _ = _apu0_qtest_snapshot(
                        executable.fileno(), code, data, POINTER, cpu,
                        ((*words, (DATA+0x5FC0, 4, producer), (DATA+0x5DBC, 4, consumer),
                          (DATA+0x420, 4, 1)),),
                    )
                for line, snapshot in checkpoints:
                    _check_apu0_registers(self, line, snapshot, "BIS reply words")
                self.assertEqual(cpu.halt["pc"], 0x12B7)
                self.assertEqual(cpu.state.get(6).require("BIS producer count"), producer)
                self.assertEqual(cpu.state.get(7).require("BIS next producer count"), next_producer)
                self.assertEqual(cpu.state.get(0).require("BIS next producer slot"), next_producer & 63)
                self.assertEqual(cpu.state.get(2).require("BIS consumer slot"), consumer & 63)
                self.assertEqual(cpu.arm_read(0x5FC0, 4), producer)
                self.assertEqual(cpu.state.get(8).require("BIS reply tag"), tail >> 8)
                self.assertEqual([(cpu.state.get(r).value, cpu.state.get(r).known) for r in (9, 10, 11)],
                                 [(value, 0xFFFF) for value in payload])
                self.assertEqual(tuple(cpu.state.get(r).require("BIS halfword reply") for r in (17, 18, 19)),
                                 payload)

    def test_retail_bis_reply_ring_index_comparison(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        for pc in (0x12B7, 0x4D97):
            self.assertEqual(tuple(struct.unpack_from("<H", image, 2*(i ^ 3))[0]
                                   for i in (pc, pc+1)), (0xCD0E, 0x9060))
        wrapper, call = 0x7F00, 0x3EDE
        delta = (wrapper - (call + 4)) & 0xFFFFFFFF
        for next_index, consumer_index, unequal in ((1, 0, 1), (0, 63, 1), (0, 0, 0), (20, 20, 0)):
            with self.subTest(next_index=next_index, consumer_index=consumer_index):
                edits = {call+2: delta >> 16, call+3: delta & 0xFFFF, 0x12B9: 0xDA00}
                body = (0xD7E6, 0x7300, 0, next_index, 0xD7E6, 0x7302, 0, consumer_index,
                        0xD7E6, 0x7303, 0xABCD, 0x1234, 0xA700, 0x12B7)
                edits.update({wrapper+i: word for i, word in enumerate(body)})
                code = apu0_patch(image, edits)
                cpu = coproc.APU0Emulator(code, data, p7d=True)
                with self.binary.open("rb") as executable:
                    _, checkpoints, _ = _apu0_qtest_snapshot(
                        executable.fileno(), code, data, POINTER, cpu,
                        (((DATA+2*next_index, 2, 0x5A5A), (DATA+0x420, 4, 1)),),
                    )
                for line, snapshot in checkpoints:
                    _check_apu0_registers(self, line, snapshot, "BIS reply ring indices")
                self.assertEqual(cpu.halt["pc"], 0x12B9)
                self.assertEqual(cpu.state.cc[0].require("reply ring slot available"), unequal)
                self.assertEqual(tuple(cpu.state.get(r).require("comparison input") for r in (0, 2, 3)),
                                 (next_index, consumer_index, 0xABCD1234))

    def test_retail_bis_axis_shift_differential(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        wrapper, call = 0x7F00, 0x3EDE
        delta = (wrapper - (call + 4)) & 0xFFFFFFFF
        edits = {call + 2: delta >> 16, call + 3: delta & 0xFFFF}
        operation, = struct.unpack_from("<H", image, 2*(0x179A ^ 3))
        self.assertEqual(operation, 0x6B83)
        body, expected = [], []
        for axis, shifted in ((1, 8), (2, 16), (3, 24)):
            address = 0x7000 + 4*(axis - 1)
            body.extend((0xD7E6, 0x7305, 0, axis, 0xD7E6, 0x7308, 0x1357, 0x2468,
                         operation, 0xD7E6, 0xDB08, 0, address,
                         0xD7E6, 0xDB05, 0, address + 2))
            expected.extend(((address, shifted), (address + 2, axis)))
        stop = wrapper + len(body)
        body.append(0xDA00)
        edits.update({wrapper + i: word for i, word in enumerate(body)})
        code = apu0_patch(image, edits)
        cpu = coproc.APU0Emulator(code, data, p7d=True)
        with self.binary.open("rb") as executable:
            log, checkpoints, _ = _apu0_qtest_snapshot(
                executable.fileno(), code, data, POINTER, cpu, (((DATA+0x420, 4, 1),),),
            )
        for line, snapshot in checkpoints:
            _check_apu0_registers(self, line, snapshot, "BIS axis shift")
        self.assertEqual(cpu.halt["pc"], stop)
        for address, value in expected:
            self.assertEqual(cpu.arm_read(2*address, 4), value)
            self.assertRegex(log, rf"APU0 STORE .*off={2*address:04x} size=4 value={value:08x}")

    def test_retail_bis_reply_record_halfword_stores(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        self.assertEqual(tuple(struct.unpack_from("<H", image, 2*(i ^ 3))[0]
                               for i in range(0x12D2, 0x12DA)),
                         (0xC48F, 0x8003, 0xC26E, 0x4031, 0xC26E, 0x4052, 0xC26E, 0x4073))
        wrapper, stop = 0x7F00, 0x12DA
        edits = {stop: 0xDA00}
        # Use the retail receive loads and call delay to prepare the data.
        # The wrapper supplies only the slot address and moves the tag to R3.
        for call, target in ((0x3EDE, 0x30FD), (0x3109, wrapper)):
            displacement = (target - (call + 4)) & 0xFFFFFFFF
            edits.update({call+2: displacement >> 16, call+3: displacement & 0xFFFF})
        for count, tail, payload in ((0, 0x0080, (0, 0, 0)),
                                     (70, 0x6E80, (0x0123, 0x4567, 0x789A)),
                                     (0xFFFFFFFF, 0x2380, (0x8001, 0xFEDC, 0xFFFF))):
            with self.subTest(count=count, tail=tail):
                slot = 0x5DC0 + 8*(count & 63)
                body = (0xD7E6, 0x7306, 0, slot//2, 0x0868, 0xA700, 0x12D2)
                code = apu0_patch(image, {**edits, **{wrapper+i: word for i, word in enumerate(body)}})
                cpu = coproc.APU0Emulator(code, data, p7d=True)
                receive = tuple((DATA+2*(0x7FEC+i), 2, value)
                                for i, value in enumerate((*payload, tail, 0)))
                left, right = (DATA+slot-2, 2, 0x5A55), (DATA+slot+8, 2, 0x5AA5)
                with self.binary.open("rb") as executable:
                    _, checkpoints, _ = _apu0_qtest_snapshot(
                        executable.fileno(), code, data, POINTER, cpu,
                        ((*receive, left, right, (DATA+0x5FC0, 4, count), (DATA+0x420, 4, 1)),),
                    )
                for line, snapshot in checkpoints:
                    _check_apu0_registers(self, line, snapshot, "BIS reply record")
                self.assertEqual(cpu.halt["pc"], stop)
                self.assertEqual(tuple(cpu.arm_read(slot+i, 2) for i in (0, 2, 4, 6)), (tail >> 8, *payload))
                self.assertEqual(cpu.arm_read(slot-2, 2), left[2])
                self.assertEqual(cpu.arm_read(slot+8, 2), right[2] if slot+8 != 0x5FC0 else count & 0xFFFF)
                self.assertEqual(cpu.arm_read(0x5FC0, 4), count)
                self.assertEqual(cpu.state.get(6).require("reply slot word address"), slot//2)
                self.assertEqual(tuple(cpu.state.get(r).known for r in (9, 10, 11)), (0xFFFF,)*3)

    def test_retail_bis_reply_publishes_at_wrapped_slot(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        self.assertEqual(tuple(struct.unpack_from("<H", image, 2*(i ^ 3))[0]
                               for i in (0x12CD, 0x12CE)), (0xC4C6, 0x82E0))
        call = 0x3EDE
        delta = (0x30FD - (call + 4)) & 0xFFFFFFFF
        code = apu0_patch(image, {call+2: delta >> 16, call+3: delta & 0xFFFF, 0x3116: 0xDA00})
        producer, consumer = 70, 8
        ring, publish = 0x5DC0, 0x5FC0
        slot = ring + 8 * (producer & 63)
        values = (0x006E, 0x0123, 0xFEDC, 0x8001)
        receive = (*values[1:], 0x6E80, 0)
        incoming = tuple((DATA+2*(0x7FEC+i), 2, value) for i, value in enumerate(receive))
        inputs = ((*incoming, (DATA+publish, 4, producer), (DATA+0x5DBC, 4, consumer),
                   (DATA+slot-2, 2, 0x1234), (DATA+slot+8, 2, 0x5678), (DATA+0x420, 4, 1)),)
        cpu = coproc.APU0Emulator(code, data, p7d=True)
        with self.binary.open("rb") as executable:
            _, checkpoints, _ = _apu0_qtest_snapshot(
                executable.fileno(), code, data, POINTER, cpu, inputs,
            )
        for line, snapshot in checkpoints:
            _check_apu0_registers(self, line, snapshot, "BIS reply publication")
        self.assertEqual(cpu.halt["pc"], 0x3116)
        stores = (0x12D2, 0x12D4, 0x12D6, 0x12D8, 0x12DB)
        writes = [(a.instruction.pc, 2*a.address, a.size, a.value.value) for a in cpu.accesses
                  if a.kind == "W" and a.instruction.pc in stores]
        self.assertEqual(writes, [(pc, slot+2*i, 2, value)
                                  for i, (pc, value) in enumerate(zip(stores, values))]
                                 + [(0x12DB, publish, 4, producer+1)])
        self.assertEqual((cpu.arm_read(slot-2, 2), cpu.arm_read(slot+8, 2)), (0x1234, 0x5678))
        self.assertEqual((cpu.arm_read(publish, 4), cpu.arm_read(0x5DBC, 4)), (producer+1, consumer))

    def test_retail_bis_coefficient_selection_differential(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        wrapper, call = 0x7F00, 0x3EDE
        delta = (wrapper - (call + 4)) & 0xFFFFFFFF
        edits = {call + 2: delta >> 16, call + 3: delta & 0xFFFF}
        pcs = (*range(0x179A, 0x17A2), 0x17A3, 0x17A4)
        select = tuple(struct.unpack_from("<H", image, 2*(pc ^ 3))[0] for pc in pcs)
        self.assertEqual(select, (0x6B83, 0x20E5, 0xCE46, 0x3008,
                                  0xD7E6, 0x7301, 0, 0x056C, 0xCE0E, 0x7008))
        addresses = (0x7120, 0x7122, 0x7124)
        outputs = (0x7000, 0x7002, 0x7004)
        body = []
        for axis, (address, out) in enumerate(zip(addresses, outputs)):
            body.extend((0xD7E6, 0x7300, 0, address, 0xD7E6, 0x7305, 0, axis,
                         *select, 0xD7E6, 0xDB06, 0, out))
        stop = wrapper + len(body)
        body.append(0xDA00)
        edits.update({wrapper + i: word for i, word in enumerate(body)})
        code = apu0_patch(image, edits)
        for first in (8, 0x00010008, 0x00008008):
            with self.subTest(first_selector=first):
                cpu = coproc.APU0Emulator(code, data, p7d=True)
                fields = tuple((DATA + 2*address, 4, value)
                               for address, value in zip(addresses, (first, 8, 0)))
                with self.binary.open("rb") as executable:
                    log, checkpoints, _ = _apu0_qtest_snapshot(
                        executable.fileno(), code, data, POINTER, cpu,
                        ((*fields, (DATA+0x420, 4, 1)),),
                    )
                for line, snapshot in checkpoints:
                    _check_apu0_registers(self, line, snapshot, "BIS coefficient selection")
                if first == 8:
                    self.assertEqual(cpu.halt["pc"], stop)
                    for address, value in zip(outputs, (0x057C, 0x058E, 0x0590)):
                        self.assertEqual(cpu.arm_read(2*address, 4), value)
                        self.assertRegex(log, rf"APU0 STORE .*off={2*address:04x} size=4 value={value:08x}")
                else:
                    self.assertEqual(cpu.halt["words"][:2], (0xCE46, 0x3008))
                    self.assertEqual(cpu.halt["reason"], "AMBIGUOUS_COEFFICIENT_INDEX_WIDTH")
                    self.assertEqual(cpu.state.get(8).value, 0)
                    self.assertNotRegex(log, r"APU0 STORE .*pc=7f[0-9a-f]{2} .*off=e000 size=4")

    def test_retail_bis_reply_echo_differential(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        self.assertEqual(tuple(struct.unpack_from("<H", image, 2*(i ^ 3))[0]
                               for i in range(0x3116, 0x311C)),
                         (0xC74E, 0x0210, 0xD7E6, 0xDB00, 0, 0x007E))
        call, entry, stop = 0x3EDE, 0x310F, 0x311C
        displacement = (entry - (call + 4)) & 0xFFFFFFFF
        code = apu0_patch(image, {call+2: displacement >> 16, call+3: displacement & 0xFFFF, stop: 0xDA00})
        for tail, echo in ((0x0080, 0), (0x2380, 0x23), (0x6E35, 0x6E)):
            with self.subTest(tail=tail):
                cpu = coproc.APU0Emulator(code, data, p7d=True)
                inputs = ((DATA+0xFFDE, 2, tail), (DATA+0xFFE0, 2, 0),
                          (DATA+0xFC, 4, 0xDEADBEEF), (DATA+0x100, 4, 0x5A5A1234), (DATA+0x420, 4, 1))
                with self.binary.open("rb") as executable:
                    log, checkpoints, _ = _apu0_qtest_snapshot(
                        executable.fileno(), code, data, POINTER, cpu, (inputs,),
                    )
                for line, snapshot in checkpoints:
                    _check_apu0_registers(self, line, snapshot, "BIS reply echo")
                self.assertEqual(cpu.halt["pc"], stop)
                self.assertEqual(cpu.state.get(0).require("BIS echo byte"), echo)
                self.assertEqual(cpu.arm_read(0xFC, 4), echo)
                self.assertEqual(cpu.arm_read(0x100, 4), 0x5A5A1234)
                self.assertRegex(log, rf"APU0 STORE .*pc=3118 .*off=00fc size=4 value={echo:08x}")

    def test_retail_bis_reply_sample_mirrors(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        loads = (0x311C, 0x3129, 0x3134)
        extracts = (0x3123, 0x312E, 0x3137)
        stores = (0x3125, 0x3130, 0x3139)
        for index, (load, extract, store) in enumerate(zip(loads, extracts, stores, strict=True)):
            for pc, raw in ((load, (0xED83, 0xB980, 0x7FEC+index)), (extract, (0xC74E, 0x0400)),
                            (store, (0xD7E6, 0xDB00, 0, 0x80+2*index))):
                self.assertEqual(tuple(struct.unpack_from("<H", image, 2*(i ^ 3))[0]
                                       for i in range(pc, pc+len(raw))), raw)
        call = 0x3EDE
        displacement = (loads[0] - (call + 4)) & 0xFFFFFFFF
        samples = (0x0123, 0x89AB, 0xFEDC)
        markers = (0xDEADBEEF, 0xBABA3456, 0xCAFEFFEE)
        receive = tuple((DATA+2*(0x7FEB+i), 2, word)
                        for i, word in enumerate((0x5AA5, *samples, 0x0080)))
        initial = tuple((DATA+0x100+4*i, 4, marker) for i, marker in enumerate(markers))
        for written, stop in enumerate((*extracts, 0x313D)):
            with self.subTest(stop=stop):
                code = apu0_patch(image, {call+2: displacement >> 16, call+3: displacement & 0xFFFF, stop: 0xDA00})
                cpu = coproc.APU0Emulator(code, data, p7d=True)
                with self.binary.open("rb") as executable:
                    log, checkpoints, _ = _apu0_qtest_snapshot(
                        executable.fileno(), code, data, POINTER, cpu,
                        ((*receive, *initial, (DATA+0xFC, 4, 0xAABBCCDD), (DATA+0x10C, 4, 0x5A5A4321),
                          (DATA+0x420, 4, 1)),),
                    )
                for line, snapshot in checkpoints:
                    _check_apu0_registers(self, line, snapshot, "BIS sample mirrors")
                self.assertEqual(cpu.halt["pc"], stop)
                self.assertEqual(cpu.arm_read(0xFC, 4), 0xAABBCCDD)
                self.assertEqual(cpu.arm_read(0x10C, 4), 0x5A5A4321)
                self.assertEqual(tuple(cpu.arm_read(0x100+4*i, 4) for i in range(3)),
                                 samples[:written] + markers[written:])
                r0 = cpu.state.get(0)
                if written < 3:
                    self.assertEqual((r0.value, r0.known), (samples[written], 0xFFFF))
                else:
                    self.assertEqual(r0.require("third sample mirror"), samples[2])
                for i in range(written):
                    self.assertRegex(log, rf"APU0 STORE .*pc={stores[i]:04x} .*off={0x100+4*i:04x} "
                                          rf"size=4 value={samples[i]:08x} known=ffffffff")

    def test_retail_bis_sample_copy_delay_cursor(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        entry, branch, delay, stop = 0x313D, 0x314E, 0x3154, 0x3156
        call, wrapper = 0x3EDE, 0x7F00
        displacement = (wrapper - (call + 4)) & 0xFFFFFFFF
        self.assertEqual(tuple(struct.unpack_from("<H", image, 2*(pc ^ 3))[0]
                               for pc in range(branch, stop)),
                         (0xD7EE, 0x9020, 0xFFFF, 0xFFEB, 0xC26E, 0x6180, 0xC0A6, 0x70A0))
        cases = (
            (0x7FE3, 0x324C, (0x8000, 0x8000, 0x8000, 0, 0, 0, 0, 0, 0)),
            (0x7FE3, 0x4100, (0x101, 0xF202, 0x303, 0x404, 0xB505, 0x606, 0x707, 0x808, 0x9909)),
            (0x7FE4, 0x4170, (0xF111, 0x1222, 0x1333, 0xF444, 0x1555, 0x1666, 0xF777, 0x1888, 0x1999)),
            (0x7FE5, 0x4252, (0x7654, 0x3210, 0x8675, 0x4321, 0x9786, 0x5432, 0xA897, 0x6543, 0xB9A8)),
        )
        for source, base, samples in cases:
            with self.subTest(source=source, base=base):
                body = (0xD7E6, 0x7301, 0, source, 0xD7E6, 0x7306, 0, base, 0xA700, entry)
                edits = {call+2: displacement >> 16, call+3: displacement & 0xFFFF, stop: 0xDA00}
                edits.update({wrapper+i: word for i, word in enumerate(body)})
                code = apu0_patch(image, edits)
                initial = tuple((DATA+2*(base+i), 4, 0xCAFEDEAD) for i in range(-2, 19, 2))
                receive = tuple((DATA+2*(0x7FE3+i), 2, word) for i, word in enumerate(samples))
                inputs = ((*receive, *initial, (DATA+0x420, 4, 1)),)
                cpu = coproc.APU0Emulator(code, data, p7d=True)
                with self.binary.open("rb") as executable:
                    log, checkpoints, _ = _apu0_qtest_snapshot(executable.fileno(), code, data,
                                                               POINTER, cpu, inputs)
                for line, snapshot in checkpoints:
                    _check_apu0_registers(self, line, snapshot, "BIS sample copy delay slot")
                trips = 0x7FE6 - source
                trip = (entry, 0x313F, 0x3140, 0x3142, 0x3144, 0x3146, 0x3148, 0x314A, branch, 0x3152, delay)
                self.assertEqual(tuple(ins.pc for ins in cpu.trace[-len(trip)*trips:]), trip * trips)
                self.assertEqual((cpu.pc, cpu.state.pending, cpu.state.get(1).value, cpu.state.get(6).value),
                                 (stop, None, 0x7FE6, base+2*trips))
                self.assertEqual(cpu.state.cc[0].require("copy loop termination"), 0)
                self.assertFalse(any(access.instruction.pc == delay for access in cpu.accesses))
                for group, pc in enumerate((0x313F, 0x3144, 0x3152)):
                    for i in range(3):
                        offset = 2*(base+6*group+2*i)
                        if i < trips:
                            value = samples[source-0x7FE3+3*group+i]
                            self.assertRegex(log, rf"APU0 STORE .*pc={pc:04x} .*off={offset:04x} "
                                                  rf"size=4 value={value:08x} known=ffffffff")
                        else:
                            value = 0xCAFEDEAD
                        self.assertEqual(cpu.arm_read(offset, 4), value)
                for address in (base-2, base+18):
                    self.assertEqual(cpu.arm_read(2*address, 4), 0xCAFEDEAD)

    def test_retail_sample_setup_prefix_differential(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        data = self.parts["apu0_data_i"][:65536]
        code = self.parts["apu0_code_i"]
        inputs = (((DATA+2*0x3450, 4, 1), (DATA+0x420, 4, 1)),)
        cpu = coproc.APU0Emulator(code, data, p7d=True)
        with self.binary.open("rb") as executable:
            log, checkpoints, _ = _apu0_qtest_snapshot(
                executable.fileno(), code, data, POINTER, cpu, inputs,
            )
        for line, snapshot in checkpoints:
            _check_apu0_registers(self, line, snapshot, "sample setup prefix")
        self.assertRegex(log, r"APU0 FLOW .*pc=31bc target=1726")
        self.assertEqual((cpu.halt["pc"], cpu.halt["words"][:2]), (0x1794, (0xC09E, 0x3110)))
        self.assertEqual((cpu.state.get(1).value, cpu.state.get(6).value), (0x1E66, 0x0554))
        for pc, value in ((0x173D, 0x1E69), (0x173F, 0x057A), (0x1772, 0x1E58), (0x1774, 0x1E66)):
            self.assertEqual([a.value.value for a in cpu.accesses if a.kind == "W" and a.instruction.pc == pc],
                             [value])
            self.assertRegex(log, rf"APU0 STORE .*pc={pc:04x} .*size=4 value={value:08x}")

    def test_retail_bis_receive_checksum_differential(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        call, wrapper = 0x3EDE, 0x7F00
        delta = (wrapper - (call + 4)) & 0xFFFFFFFF
        edits = {call+2: delta >> 16, call+3: delta & 0xFFFF, 0x3181: 0xDA00, 0x3190: 0xDA00}
        # Leave a nonzero accumulator input to distinguish clearing from retaining it.
        body = (0xD7E6, 0x7302, 0, 0x4100, 0xD7E6, 0x730A, 0xABCD, 0x1357, 0xA700, 0x3156)
        edits.update({wrapper+i: word for i, word in enumerate(body)})
        code = apu0_patch(image, edits)
        startup = (0, 0, 0, 0x8000, 0x8000, 0x8000, *([0] * 9))
        sensor = (0x1234, 0xEDCC, 0, 0x8000, 0x8000, 0x8000, *([0] * 6), 0x2E30, 0xEC60, 0x7FFF)
        for prefix, tail, folded, expected in ((startup, 0x0080, 0, 0x3190),
                                                (sensor, 0x23A9, 0x29, 0x3190),
                                                (sensor, 0x23A8, 0x29, 0x3181)):
            with self.subTest(tail=tail):
                frames = tuple((DATA+2*(0x7FE0+i), 2, word) for i, word in enumerate((*prefix, tail)))
                flags = ((DATA+2*0x0276, 4, 0xCAFEDEAD), (DATA+2*0x0208, 4, 0xCAFEDEAD))
                inputs = ((*frames, *flags, (DATA+0x420, 4, 1)),)
                cpu = coproc.APU0Emulator(code, data, p7d=True)
                with self.binary.open("rb") as executable:
                    _, checkpoints, _ = _apu0_qtest_snapshot(executable.fileno(), code, data, POINTER, cpu, inputs)
                for line, snapshot in checkpoints:
                    _check_apu0_registers(self, line, snapshot, "BIS receive checksum")
                self.assertEqual(cpu.pc, expected)
                self.assertEqual(cpu.arm_read(2*(0x4100+0x027A), 4), tail)
                self.assertEqual((cpu.state.get(8).value, cpu.state.get(9).value),
                                 (0 if expected == 0x3190 else folded, tail & 0x7F))
                self.assertEqual([a.address for a in cpu.accesses if a.instruction.pc == 0x3168],
                                 list(range(0x7FE0, 0x7FEF)))
                self.assertEqual(cpu.arm_read(2*0x7FEF, 4), 0 if expected == 0x3190 else tail)
                for address, size, initial in flags:
                    self.assertEqual(cpu.arm_read(address-DATA, size), initial if expected == 0x3190 else 1)

    def test_retail_host_flag_does_not_guess_the_read_width(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        code = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        # The halfword is zero while the longword is not.
        inputs = (((DATA+2*0x3450, 4, 0x10000), (DATA+0x420, 4, 1)),)
        cpu = coproc.APU0Emulator(code, data, p7d=True)
        with self.binary.open("rb") as executable:
            _, checkpoints, _ = _apu0_qtest_snapshot(
                executable.fileno(), code, data, POINTER, cpu, inputs,
            )
        for line, snapshot in checkpoints:
            _check_apu0_registers(self, line, snapshot, "host flag width")
        self.assertEqual((cpu.pc, cpu.halt["reason"]), (0x31B5, "AMBIGUOUS_HOST_FLAG"))
        self.assertIn("reason=ambiguous host flag value", checkpoints[-1][0])

    def test_qtest_slot3(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        with qtest_session(self.binary) as (command, qmp, logs):
            load_qtest(command, self.parts)
            command(f"writel {SSP+4:#x} 3")
            command(f"writel {SSP+8:#x} 0x2987")
            tx = tuple(range(0x5110, 0x5120))
            command(f"write {DATA+2*0x7fc0:#x} 32 0x{struct.pack('<16H', *tx).hex()}")
            publish(command, 0, STARTUP)
            step(command, 3)
            self.assertEqual(int(command(f"readl {mode.CONS:#x}"), 0), 0)
            trigger(qmp)
            step(command, 20)
            log = logs()
            expected = [
                r"SLOT .*pc=000e resume=3eb3",
                r"FLOW .*pc=000e target=0295",
                r"FLOW .*pc=0312 target=0527",
                r"MMIO_W .*pc=0531 addr=7f085004 size=4 value=00003000",
                r"STORE .*pc=053f .*off=0430 size=4 value=00000001",
                r"FLOW .*pc=0361 target=3eb3",
                r"MMIO_R .*pc=3ec4 addr=7f020024 size=4",
                r"STORE .*pc=3ec8 .*off=0430 size=4 value=00000000",
                r"FLOW .*pc=3ecc target=41f3",
                r"MMIO_W .*pc=422c addr=7f081c04 size=4 value=10000001",
                r"MMIO_W .*pc=424d addr=7f081c04 size=4 value=10000000",
                r"STORE .*pc=424f .*off=0420 size=4 value=00000001",
                r"STORE .*pc=3eda .*off=0420 size=4 value=00000000",
                r"FLOW .*pc=3ede target=3196",
                r"FLOW .*pc=31b1 target=1089",
                r"FLOW .*pc=1298 target=31b5",
            ]
            cursor = 0
            for pattern in expected:
                event = re.search(r"APU0 " + pattern, log[cursor:])
                self.assertIsNotNone(event, f"{pattern}\n{log[-4500:]}")
                cursor += event.end()
            self.assertRegex(log, r"APU0 FLOW .*pc=31b8 target=3589")
            self.assertRegex(log, r"MMIO_R .*pc=420d addr=7f042008 size=2 value=00002987")
            writes = re.findall(r"MMIO_W .*pc=4220 addr=7f042008 size=2 value=(\w+)", log)
            reads = re.findall(r"MMIO_R .*pc=4237 addr=7f042008 size=2 value=(\w+)", log)
            self.assertEqual(tuple(int(x, 16) for x in writes), tx)
            self.assertEqual(tuple(int(x, 16) for x in reads), tx[:3])
            self.assertEqual(int(command(f"readl {mode.PROD:#x}"), 0), 17)
            self.assertEqual(int(command(f"readl {mode.CONS:#x}"), 0), 0)

    def test_qtest_slot3_without_object_flag(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        with qtest_session(self.binary) as (command, qmp, logs):
            qmp_args = {"path": "/machine/apu0", "property": "trigger-slot3", "value": True}
            self.assertIn("error", qmp("qom-set", **qmp_args))
            load_qtest(command, self.parts)
            trigger(qmp)
            self.assertIn("error", qmp("qom-set", **qmp_args))
            step(command, 10)
            log = logs()
            self.assertIn("pc=0531 addr=7f085004 size=4 value=00003000", log)
            self.assertNotRegex(log, r"APU0 STORE .*pc=053f ")
            self.assertNotIn("target=41f3", log)
            self.assertRegex(log, r"APU0 FLOW .*pc=0361 target=3eb3")
            self.assertEqual(int(command(f"readl {DATA+0x430:#x}"), 0), 0)
            self.assertEqual(int(command(f"readl {DATA+0x420:#x}"), 0), 0)

    def test_retail_slot5_explicit_gpio_and_context_differential(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        setup = ((POINTER+0x20, 4, GPIO), (POINTER+0x34, 4, ACK5))
        status = DATA + 2*0x02A0
        cases = ((0, (5,)), (1, (((mode.HOST_FLAG, 4, 1), (status, 4, 1)), 5)))
        for level, inputs in cases:
            with self.subTest(level=level), self.binary.open("rb") as executable:
                cpu = coproc.APU0Emulator(image, data, p7d=True)
                self.assertFalse(cpu.trigger_slot(5))
                log, checkpoints, _ = _apu0_qtest_snapshot(
                    executable.fileno(), image, data, POINTER, cpu, inputs, setup=setup,
                )
                for line, snapshot in checkpoints:
                    _check_apu0_registers(self, line, snapshot, f"slot 5 level {level}")
                self.assertRegex(log, r"APU0 SLOT .*slot=5 pc=0020 resume=3eb3")
                self.assertRegex(log, r"APU0 FLOW .*pc=0020 target=042f")
                self.assertRegex(log, r"APU0 FLOW .*pc=04ac target=0544")
                self.assertRegex(log, r"APU0 FLOW .*pc=04fb target=3eb3")
                self.assertEqual([(a.instruction.pc, 2*a.address, a.size, a.value.value) for a in cpu.accesses
                                  if a.kind == "IO_WRITE"],
                                 [(0x054E, ACK5, 4, 0x3000), (0x0569, GPIO, 4, 0x10000000 | level)])
                before, after = checkpoints[-2][1], checkpoints[-1][1]
                for reg in (7, 22):
                    self.assertEqual(before["registers"][reg], after["registers"][reg])
                self.assertEqual(before["lr"], after["lr"])
                self.assertEqual((cpu.pc, cpu.irq_return, cpu.arm_read(status-DATA, 4)), (0x3EB3, None, level))
                self.assertEqual((cpu.arm_read(0x420, 4), cpu.arm_read(0x430, 4)), (0, 0))

    def test_retail_slot4_without_receive_mis_differential(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        data = self.parts["apu0_data_i"][:65536]
        cpu = coproc.APU0Emulator(image, data, p7d=True)
        with self.binary.open("rb") as executable:
            log, checkpoints, _ = _apu0_qtest_snapshot(
                executable.fileno(), image, data, POINTER, cpu, (4,), setup=((POINTER+0x24, 4, SSP),),
            )
        for line, snapshot in checkpoints:
            _check_apu0_registers(self, line, snapshot, "slot 4 without receive MIS")
        self.assertRegex(log, r"APU0 SLOT .*slot=4 pc=0016 resume=3eb3")
        self.assertRegex(log, r"APU0 FLOW .*pc=0016 target=0362")
        self.assertRegex(log, r"APU0 FLOW .*pc=03df target=056d")
        self.assertRegex(log, r"APU0 FLOW .*pc=056e target=425e")
        self.assertRegex(log, r"APU0 FLOW .*pc=042e target=3eb3")
        self.assertEqual([(2*a.address, a.value.value) for a in cpu.accesses if a.kind == "IO_READ"],
                         [(SSP+0x1C, 0)]*4)
        self.assertFalse(any(a.kind == "IO_WRITE" for a in cpu.accesses))
        self.assertEqual((cpu.pc, cpu.irq_return), (0x3EB3, None))

    def test_retail_slot4_external_thirteen_frames(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        with qtest_session(self.binary) as (command, qmp, logs):
            load_qtest(command, self.parts, ssp_loopback=False)
            port = {"path": "/machine", "property": "ssp2-frame"}
            cr1, dr, imsc, mis = (SSP + offset for offset in (4, 8, 20, 28))
            command(f"writew {SSP:#x} 0x2cf")
            command(f"writew {cr1:#x} 6")
            command(f"writew {imsc:#x} 1")
            for value in range(9):
                self.assertIn("return", qmp("qom-set", **port, value=value))
            for _ in range(8):
                command(f"readw {dr:#x}")
            self.assertEqual(int(command(f"readw {mis:#x}"), 0), 1)
            step(command, 5)
            self.assertEqual(int(command(f"readw {mis:#x}"), 0), 0)

            command(f"writew {imsc:#x} 0")
            first = 0x7FE3
            frames = tuple(range(0xA310, 0xA31D))
            for address in (first-1, first+len(frames)):
                command(f"writew {DATA+2*address:#x} 0x7788")
            for value in frames[:4]:
                self.assertIn("return", qmp("qom-set", **port, value=value))
            self.assertEqual(int(command(f"readw {mis:#x}"), 0), 0)
            step(command, 5)
            slot4 = r"APU0 SLOT .*slot=4 pc=0016 resume=3eb3"
            self.assertEqual(len(re.findall(slot4, logs())), 1)
            command(f"writew {imsc:#x} 4")
            self.assertEqual(int(command(f"readw {mis:#x}"), 0), 4)
            step(command, 5)
            for value in frames[4:]:
                self.assertIn("return", qmp("qom-set", **port, value=value))
                step(command, 2)
            step(command, 10)
            log = logs()
            self.assertEqual(len(re.findall(slot4, log)), 2)
            self.assertRegex(log, r"APU0 FLOW .*pc=042e target=3eb3")
            self.assertRegex(log, r"APU0 MMIO_W .*pc=42c9 addr=7f042020 size=2 value=00000001")
            self.assertRegex(log, r"APU0 MMIO_W .*pc=4284 addr=7f042014 size=2 value=00000000")
            self.assertRegex(log, r"APU0 MMIO_W .*pc=42a0 addr=7f042004 size=2 value=00000004")
            self.assertRegex(log, r"APU0 MMIO_W .*pc=42ac addr=7f081c04 size=4 value=10000001")
            values = re.findall(r"APU0 MMIO_R .*pc=4298 addr=7f042008 size=2 value=(\w+)", log)
            self.assertEqual(tuple(int(value, 16) for value in values), frames)
            words = [int(command(f"readw {DATA+2*address:#x}"), 0)
                     for address in range(first-1, first+len(frames)+1)]
            self.assertEqual(words, [0x7788, *frames, 0x7788])
            self.assertEqual(int(command(f"readw {imsc:#x}"), 0), 0)
            self.assertEqual(int(command(f"readw {cr1:#x}"), 0), 4)
            self.assertNotIn("APU0 HALT", log)

    def test_retail_ssp2_first_burst_interrupts_running_dispatch(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        # First packet emitted by the downloaded retail H8 program.
        frames = (0, 0, 0, 0x8000, 0x8000, 0x8000, *([0] * 9), 0x80)
        imsc, mis = SSP + 0x14, SSP + 0x1c
        port = {"path": "/machine", "property": "ssp2-frame"}
        slot4 = r"APU0 SLOT .*slot=4 pc=0016"
        for first_burst in (3, 7):
            with self.subTest(first_burst=first_burst), qtest_session(self.binary) as (command, qmp, logs):
                load_qtest(command, self.parts, ssp_loopback=False)
                command(f"writew {SSP:#x} 0x2cf")
                command(f"writew {SSP+4:#x} 4")
                publish(command, 0, STARTUP)
                step(command, 3)
                trigger(qmp)
                for _ in range(50):
                    step(command, 1)
                    if int(command(f"readl {GPIO:#x}"), 0) == 0x10000001:
                        break
                else:
                    self.fail("APU0 did not request SSP2 clocks")

                for value in frames[:first_burst]:
                    self.assertIn("return", qmp("qom-set", **port, value=value))
                step(command, 7)
                if first_burst == 3:
                    self.assertEqual(int(command(f"readw {imsc:#x}"), 0), 4)
                    for value in frames[3:7]:
                        self.assertIn("return", qmp("qom-set", **port, value=value))
                    step(command, 7)
                    self.assertEqual(int(command(f"readw {mis:#x}"), 0), 4)
                    self.assertNotRegex(logs(), slot4)
                    continue

                self.assertRegex(logs(), slot4 + r" resume=425b")
                self.assertEqual(int(command(f"readw {imsc:#x}"), 0), 0)
                for value in frames[first_burst:]:
                    self.assertIn("return", qmp("qom-set", **port, value=value))
                    step(command, 2)
                step(command, 12)
                log = logs()
                self.assertEqual(len(re.findall(slot4, log)), 1)
                self.assertRegex(log, r"APU0 FLOW .*pc=042e target=425b")
                self.assertRegex(log, r"APU0 FLOW .*pc=425d target=3ed0")
                self.assertEqual(int(command(f"readl {GPIO:#x}"), 0), 0x10000001)
                self.assertEqual(int(command(f"readw {mis:#x}"), 0), 0)
                received = re.findall(r"APU0 MMIO_R .*pc=4298 .*value=(\w+)", log)
                self.assertEqual(tuple(int(word, 16) for word in received), frames[3:])
                self.assertRegex(log, r"APU0 STORE .*pc=429b .*off=ffde size=2 value=00000080")
                self.assertRegex(log, r"APU0 STORE .*pc=318e .*off=ffde size=2 value=00000000")
                completed_buffer = tuple(int(command(f"readw {DATA+2*address:#x}"), 0)
                                         for address in range(0x7FE0, 0x7FF0))
                self.assertEqual(completed_buffer, (*frames[:15], 0))

    def test_retail_slot4_tail_load_targets_r8(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        image = self.parts["apu0_code_i"]
        for pc in (0x30F0, 0x3106):
            self.assertEqual(tuple(struct.unpack_from("<H", image, 2*(i ^ 3))[0]
                                   for i in range(pc, pc+3)), (0xED83, 0xB988, 0x7FEF))
        wrapper, call = 0x7F00, 0x3EDE
        delta = (wrapper - (call + 4)) & 0xFFFFFFFF
        edits = {call + 2: delta >> 16, call + 3: delta & 0xFFFF, 0x30F5: 0xDA00}
        body = (0xD7E6, 0x7300, 0x1234, 0x5678, 0xD7E6, 0x7308, 0xABCD, 0xABEF,
                0xA700, 0x30F0)
        edits.update({wrapper + i: word for i, word in enumerate(body)})
        parts = {**self.parts, "apu0_code_i": apu0_patch(image, edits)}
        frames = (0x8000,) * 3 + (0,) * 9 + (0x0080,)
        for neighbor, stop, r8 in ((0, "30f5", "00000000"), (0x5A5A, "30f0", "abcdabef")):
            with self.subTest(neighbor=neighbor), qtest_session(self.binary) as (command, qmp, logs):
                load_qtest(command, parts, ssp_loopback=False)
                command(f"writew {DATA+2*0x7FF0:#x} {neighbor:#x}")
                command(f"writew {SSP:#x} 0x2cf")
                command(f"writew {SSP+4:#x} 6")
                command(f"writew {SSP+0x14:#x} 4")
                port = {"path": "/machine", "property": "ssp2-frame"}
                for i, value in enumerate(frames, 1):
                    self.assertIn("return", qmp("qom-set", **port, value=value))
                    if i >= 4:
                        step(command, 2)
                step(command, 10)
                received = re.findall(r"APU0 MMIO_R .*pc=4298 .*value=(\w+)", logs())
                self.assertEqual(tuple(int(word, 16) for word in received), frames)
                self.assertEqual(int(command(f"readw {DATA+2*0x7FEF:#x}"), 0), 0x0080)
                self.assertEqual(int(command(f"readw {DATA+2*0x7FF0:#x}"), 0), neighbor)
                command(f"writel {DATA+0x420:#x} 1")
                step(command, 10)
                halt = re.search(r"APU0 HALT [^\n]+", logs())
                self.assertIsNotNone(halt)
                self.assertIn(f"pc={stop} ", halt[0])
                self.assertRegex(halt[0], r"\bR0=12345678/ffffffff")
                self.assertRegex(halt[0], rf"\bR8={r8}/ffffffff")
                if neighbor:
                    self.assertIn("reason=ambiguous receive tail", halt[0])

    def test_qtest_ssp2_fifo_interrupt_is_separate_from_gpio_interrupts(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        pending = 0x70001200 + 4 * (402 // 32)
        gpio_mask = (1 << (401 % 32)) | (1 << (402 % 32))
        imsc = SSP + 0x14
        mis = SSP + 0x1c
        slot4 = r"APU0 SLOT .*slot=4 pc=0016 resume=3eb3"
        with qtest_session(self.binary) as (command, qmp, logs):
            for cycle in range(2):
                load_qtest(command, self.parts, ssp_loopback=False)
                command(f"writew {SSP:#x} 0x2cf")
                command(f"writew {SSP+4:#x} 4")  # Stock starts with SSE clear in slave mode.
                self.assertEqual(int(command(f"readw {mis:#x}"), 0), 0)
                self.assertEqual(len(re.findall(slot4, logs())), cycle)
                command(f"writew {imsc:#x} 8")  # Unmask PL022's empty TX FIFO.
                self.assertEqual(int(command(f"readw {mis:#x}"), 0), 8)
                self.assertFalse(int(command(f"readl {pending:#x}"), 0) & gpio_mask)
                step(command, 10)
                log = logs()
                self.assertEqual(len(re.findall(slot4, log)), cycle + 1)
                self.assertRegex(log, r"APU0 MMIO_W .*pc=4275 addr=7f042014 size=2 value=00000000")
                self.assertEqual(int(command(f"readw {mis:#x}"), 0), 0)
                self.assertFalse(int(command(f"readl {pending:#x}"), 0) & gpio_mask)
                self.assertNotRegex(log, r"APU0 SLOT .*slot=3 pc=000e")
                if cycle == 0:
                    command(f"writew {imsc:#x} 8")
                    self.assertEqual(int(command(f"readw {mis:#x}"), 0), 8)
                    self.assertIn("return", qmp("system_reset"))

    def test_qtest_ssp2_peripheral_uses_external_frames(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        with qtest_session(self.binary) as (command, qmp, _):
            port = {"path": "/machine", "property": "ssp2-frame"}
            cr1, dr, sr, imsc, mis, icr = (SSP + offset for offset in (4, 8, 12, 20, 28, 32))
            self.assertIn("error", qmp("qom-set", **port, value=0xA55A))
            command(f"writew {SSP:#x} 0x2cf")
            command(f"writew {cr1:#x} 4")
            command(f"writew {dr:#x} 0x1234")
            self.assertIn("error", qmp("qom-set", **port, value=0xA55A))
            command(f"writew {cr1:#x} 6")
            self.assertEqual(int(command(f"readw {sr:#x}"), 0) & 5, 0)
            self.assertEqual(int(command(f"readw {dr:#x}"), 0), 0)

            self.assertIn("return", qmp("qom-set", **port, value=0xA55A))
            self.assertEqual(qmp("qom-get", **port)["return"], 0x1234)
            self.assertEqual(int(command(f"readw {sr:#x}"), 0) & 5, 5)
            self.assertEqual(int(command(f"readw {dr:#x}"), 0), 0xA55A)
            self.assertEqual(int(command(f"readw {sr:#x}"), 0) & 5, 1)

            command(f"writew {imsc:#x} 1")
            for value in range(9):
                self.assertIn("return", qmp("qom-set", **port, value=value + 0x200))
            self.assertEqual(int(command(f"readw {mis:#x}"), 0), 1)
            self.assertEqual([int(command(f"readw {dr:#x}"), 0) for _ in range(8)],
                             list(range(0x200, 0x208)))
            self.assertEqual(int(command(f"readw {mis:#x}"), 0), 1)
            command(f"writew {icr:#x} 1")
            self.assertEqual(int(command(f"readw {mis:#x}"), 0), 0)
            self.assertIn("return", qmp("system_reset"))
            self.assertIn("error", qmp("qom-set", **port, value=0xA55A))
            self.assertEqual(qmp("qom-get", **port)["return"], 0)

    def test_offline_retail_dispatch_prefix(self):
        for start in (0, 63):
            for delta, record in enumerate(STARTUP):
                with self.subTest(start=start, record=record[0]):
                    case = mode.dispatch_fixture(self.parts, record[0], consumer=start+delta)
                    self.assertEqual(case["entry"], 0x2F39)
                    self.assertEqual(case["cons_after"], start + delta + 1)

    def test_native_callback(self):
        if self.build is None:
            self.skipTest("set MC892_QEMU_BUILD to compile the offline C harness")
        flags = qemu_flags(self.build)
        libs = subprocess.check_output(["pkg-config", "--libs", "glib-2.0"], text=True).split()
        payload = b"".join(self.parts[key][:65536].ljust(65536, b"\0")
                           for key in ("apu0_code_i", "apu0_data_i"))
        with tempfile.TemporaryDirectory(prefix="mc892-apu0-host-") as tmp:
            binary = Path(tmp) / "probe"
            subprocess.run(["cc", "-std=gnu11", "-O2", "-Wall", "-Werror",
                            "-ffunction-sections", "-fdata-sections", *flags,
                            "-I", str(APU_SOURCE), "-x", "c", "-", "-Wl,--gc-sections",
                            *libs, "-o", binary], input=HOST_PROBE.encode(), check=True)
            for args in ((), ("reject-ack",)):
                subprocess.run([binary, *args], input=payload, check=True, timeout=5, cwd=tmp)

    def test_qtest_retail_ring_consumer_parity(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        code, stop = consumer_probe(self.parts["apu0_code_i"])
        data = self.parts["apu0_data_i"][:65536]
        for start in (0, 63):
            with self.subTest(start=start), self.binary.open("rb") as executable:
                cpu = coproc.APU0Emulator(code, data)
                writes = (*ring_writes(start, STARTUP), (DATA + 0x420, 4, 1))
                log, checkpoints, known = _apu0_qtest_snapshot(
                    executable.fileno(), code, data, POINTER, cpu, (writes,),
                )
                self.assertEqual(cpu.pc, stop)
                self.assertGreater(known, 65000)
                self.assertEqual(cpu.arm_read(mode.CONS - DATA, 4), start+len(STARTUP))
                for line, snapshot in checkpoints:
                    _check_apu0_registers(self, line, snapshot, f"ring@{start}")
                stores = ((int(pc, 16), int(value, 16) & ((1 << (8*int(size))) - 1))
                          for pc, size, value in re.findall(
                              r"APU0 STORE .*?pc=(\w+).*?size=(\d) value=(\w+)", log
                          ))
                receipts = [(pc, value) for pc, value in stores
                            if pc in (0x1311, 0x1318, 0x131A, 0x1320, 0x1325)]
                expected = []
                for counter, (opcode, a0, a1, a2) in enumerate(STARTUP, start+1):
                    expected.extend(zip((0x1311, 0x1318, 0x131A, 0x1320, 0x1325),
                                        (opcode, a0, counter, a1, a2)))
                self.assertEqual(receipts, expected)

    def test_qtest_retail_dispatch_prefix(self):
        if self.binary is None:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD")
        parts = {**self.parts, "apu0_code_i": dispatch_probe(self.parts["apu0_code_i"])}
        for index, record in enumerate((*STARTUP, (0x00B1, 0x012a, 0x9843, 0x1357))):
            with self.subTest(opcode=record[0]), qtest_session(self.binary) as (command, _, logs):
                load_qtest(command, parts)
                publish(command, index, (record,))
                command(f"writel {DATA+0x420:#x} 1")
                step(command, 10)
                log = logs()
                self.assertRegex(log, r"APU0 FLOW .*pc=2f02 target=12ed")
                if record[0] == 0x00B1:
                    self.assertRegex(log, r"APU0 STORE .*pc=2f29 .*off=3cb0 size=4")
                    self.assertRegex(log, r"APU0 STORE .*pc=2f35 .*off=3cb4 size=4")
                else:
                    self.assertRegex(log, r"APU0 FLOW .*pc=2f1b target=2f39")
                self.assertRegex(log, r"APU0 HALT .*pc=2f46 .*raw=c72f,c162,")
                self.assertEqual(int(command(f"readl {mode.CONS:#x}"), 0), index+1)


if __name__ == "__main__":
    unittest.main()
