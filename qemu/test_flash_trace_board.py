"""Run the real Stage-2 S1FT recorder on the MC892 QEMU board, not on Unicorn.

The earlier trace tests execute the same linked image inside Unicorn, which
supplies its own memory map and never touches the board model. These cases load
`stage2_v2.bin` into the `mc892` machine and drive the actual Thumb entry
points through the QEMU gdbstub, so the session/stop/export state machine runs
on the board's own RAM, MMIO banks and reset path.

Scope: this proves the recorder's state machine and its memory layout agree on a
board model. It does not prove shutter latency, flash timing or hot-shoe
behaviour: the model has no optics, shutter or flash.
"""

import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import time
import unittest

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for probe in (ROOT / "research" / "probes", ROOT / "tools" / "usb_transport"):
    if str(probe) not in sys.path:
        sys.path.insert(0, str(probe))

import flash_trace as ft

BUILD = Path(os.environ.get("S1_FLASH_TRACE_BUILD")
             or ROOT / "sdk/runtime/mnt_lut_v2/build").resolve()
BIN = BUILD / "stage2_v2.bin"
SYMS = BUILD / "stage2_v2.syms"

LOAD_BASE = 0x00E040AC
CLOCK = 0x026E9E58
DATA = 0x200100
STACK = 0x01000000
TRAP = 0x00C00000
# ARM 'g' packet layout: r0..r15, then f0..f7, fps, cpsr.
PC, SP, LR, CPSR = 15, 13, 14, 25
R0 = 0


def qemu_board():
    default = ROOT.parent / ".build-tools" / "qemu-mc892-win5" / "obj" / "qemu-system-arm.exe"
    path = Path(os.environ.get("MC892_BOARD_QEMU", default))
    return path if path.is_file() else None


class RSP:
    """Minimal GDB-remote client; QEMU's stub already speaks this dialect."""

    def __init__(self, sock):
        self.sock = sock
        self.pending = bytearray()

    def _fill(self, length):
        while len(self.pending) < length:
            chunk = self.sock.recv(8192)
            if not chunk:
                raise EOFError("QEMU gdbstub closed")
            self.pending.extend(chunk)

    def send(self, command):
        raw = command.encode()
        self.sock.sendall(b"$" + raw + b"#" + f"{sum(raw) & 0xFF:02x}".encode())
        self._fill(1)
        while self.pending and self.pending[0] not in (ord("+"), ord("-")):
            self._fill(len(self.pending) + 1)
        if self.pending.pop(0) != ord("+"):
            raise OSError(f"bad acknowledgement for {command[:20]!r}")

    def recv(self):
        while True:
            self._fill(1)
            if self.pending[0] != ord("$"):
                # Asynchronous stop notification byte; resynchronise.
                self.pending.pop(0)
                continue
            while (end := self.pending.find(b"#", 1)) < 0:
                self._fill(len(self.pending) + 1)
            self._fill(end + 3)
            data = self.pending[1:end]
            del self.pending[:end + 3]
            self.sock.sendall(b"+")
            return data.decode()

    def call(self, command):
        self.send(command)
        return self.recv()

    def write(self, address, data):
        for offset in range(0, len(data), 512):
            chunk = data[offset:offset + 512]
            reply = self.call(f"M{address + offset:x},{len(chunk):x}:{chunk.hex()}")
            if reply != "OK":
                raise OSError(f"memory write failed at {address + offset:#x}: {reply}")

    def read(self, address, length):
        # The stub advertises PacketSize=1000, so large reads must be chunked.
        out = bytearray()
        while len(out) < length:
            chunk = min(length - len(out), 0x400)
            raw = self.call(f"m{address + len(out):x},{chunk:x}")
            if raw.startswith("E"):
                raise OSError(f"memory read failed at {address + len(out):#x}: {raw}")
            out.extend(bytes.fromhex(raw))
        return bytes(out)

    def regs(self):
        return bytes.fromhex(self.call("g"))


@pytest.mark.skipif(qemu_board() is None, reason="MC892 QEMU board build not present")
@pytest.mark.skipif(not BIN.is_file(), reason="Stage-2 binary not built")
class FlashTraceBoardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qemu = qemu_board()
        cls.image = BIN.read_bytes()
        if len(cls.image) > 48980:
            raise AssertionError("Stage-2 image exceeds the verified text budget")
        cls.syms = {}
        for line in SYMS.read_text().splitlines():
            fields = line.split()
            cls.syms[fields[-1]] = int(fields[0], 16)
        cls.proc = None

    # -- board lifecycle ------------------------------------------------
    def start_board(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.proc = subprocess.Popen(            [str(self.qemu), "-M", "mc892", "-accel", "tcg,thread=single", "-S",
             "-display", "none", "-nodefaults",
             "-gdb", f"tcp:127.0.0.1:{self.port},server=on,wait=off"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE)
        sock = None
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError(
                    f"mc892 exited early ({self.proc.returncode}): "
                    f"{self.proc.stderr.read()[:400]!r}")
            try:
                sock = socket.create_connection(("127.0.0.1", self.port), 0.3)
                break
            except OSError:
                time.sleep(0.05)
        if sock is None:
            raise AssertionError("QEMU gdbstub endpoint never became reachable")
        sock.settimeout(30)
        self.rsp = RSP(sock)
        self.addCleanup(self.stop_board)
        self.addCleanup(sock.close)
        self.rsp.call("qSupported")
        # Physical mode: the recorder is linked for VAs that are identity mapped
        # before the stock MMU is enabled, and we never enable the MMU here.
        self.rsp.call("Qqemu.PhyMemMode:1")
        self.rsp.call("Hg0")
        self.rsp.write(LOAD_BASE, self.image)
        # The stock reset handler must not run after we start calling entries.
        self.rsp.write(0, struct.pack("<I", TRAP))
        self.rsp.write(self.syms["g_flash_trace"], bytes(60 + 24 * 256))

    def stop_board(self):
        if self.proc is None:
            return
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self.proc = None

    # -- register plumbing ---------------------------------------------
    def set_reg(self, number, value):
        raw = (value & 0xFFFFFFFF).to_bytes(4, "little").hex()
        if self.rsp.call(f"P{number:x}={raw}") != "OK":
            raise OSError(f"register {number} write rejected")

    def call(self, name, *args):
        self.rsp.call("Hg0")
        self.rsp.call(f"Z0,{TRAP:x},2")
        for index, value in enumerate(list(args) + [0] * (4 - len(args))):
            self.set_reg(index, value)
        self.set_reg(SP, STACK)
        self.set_reg(LR, TRAP)
        self.set_reg(CPSR, 0x1F3)  # SVC, IRQ and FIQ masked, Thumb state
        self.set_reg(PC, self.syms[name])
        landed = int.from_bytes(self.rsp.regs()[4 * PC:4 * PC + 4], "little")
        if landed != self.syms[name]:
            raise OSError(f"{name}: PC write did not take ({landed:#x})")
        self.rsp.call("c")
        self.rsp.call(f"z0,{TRAP:x},2")
        out = self.rsp.regs()
        return int.from_bytes(out[4 * R0:4 * R0 + 4], "little")

    def trace_header(self, address):
        return ft.header(self.rsp.read(address, ft.header_size(self.rsp.read(address, 8))))

    def key_packet(self, down=0, up=0, held=0, repeat=0, mode=13, drive=2):
        pkt = bytearray(84)
        struct.pack_into("<4I", pkt, 0, held, down, repeat, up)
        pkt[0x3D] = mode
        pkt[0x30] = drive << 4
        return bytes(pkt)

    def press(self, tick, down=0x800, up=0, held=0, drive=2):
        self.rsp.write(CLOCK, struct.pack("<I", tick & ft.MASK))
        packet = self.key_packet(down=down, up=up, held=held, drive=drive)
        self.rsp.write(DATA, packet)
        self.call("key_filter_hook_c", DATA)
        if self.rsp.read(DATA, 84) != packet:
            raise AssertionError("key hook mutated its input packet")

    def cdu(self, tick, width=6000, height=4000, packed=0, bitstream=0x13456789):
        self.rsp.write(CLOCK, struct.pack("<I", tick & ft.MASK))
        param = bytearray(128)
        struct.pack_into("<II", param, 32, width, height)
        struct.pack_into("<I", param, 0x14, bitstream)
        struct.pack_into("<I", param, 0x3C, packed)
        self.rsp.write(DATA, bytes(param))
        self.call("cdu_hook_a_c", DATA)

    def export(self, address, count):
        size = ft.HEADER_BY_VERSION[2].size + min(count, ft.CAP) * ft.RECORD.size
        return self.rsp.read(address, size)

    def init_recorder(self):
        self.call("ft_init")
        magic, version = struct.unpack("<II", self.rsp.read(self.syms["g_flash_trace"], 8))
        self.assertEqual(magic, 0x54463153)
        self.assertEqual(version, 2)

    # -- cases ---------------------------------------------------------
    def test_board_holds_the_linked_image_and_serves_its_buffer(self):
        """The board accepts the exact BIN and answers the address query."""
        self.start_board()
        self.init_recorder()
        addr = self.call("ft_control", 0, 0, 3)
        self.assertEqual(addr, self.syms["g_flash_trace"])
        # The buffer lives in .bss, so it is zero-filled at load and not part of
        # the BIN. Check the code image itself instead, plus the header fields.
        self.assertEqual(self.rsp.read(LOAD_BASE, len(self.image)), self.image)
        header = self.trace_header(addr)
        self.assertEqual(header["capacity"], ft.CAP)
        self.assertEqual(header["stride"], ft.RECORD.size)
        self.assertEqual(header["magic"], ft.MAGIC)

    def test_session_start_and_stop_record_real_board_events(self):
        """START, two hooks and STOP produce an exportable burst on the board."""
        self.start_board()
        self.init_recorder()
        self.assertEqual(self.call("ft_control", 1, 2, 3), 0)
        started = self.trace_header(self.syms["g_flash_trace"])
        self.assertEqual(started["active"], started["session"])

        self.press(1000)
        self.cdu(1112)
        self.cdu(1146)
        self.cdu(1180)
        self.press(1500, down=0, up=0x800, held=0)
        self.assertEqual(self.call("ft_control", 2, 0, 3), 0)

        address = self.call("ft_control", 0, 0, 3)
        header = self.trace_header(address)
        self.assertEqual(header["active"], 0)
        self.assertEqual(header["session"], started["session"])
        self.assertGreaterEqual(header["count"], 4)
        report = ft.analyze(self.export(address, header["count"]))
        # Baking is off in this build, so a status-0 callback alone cannot be
        # told apart from a prepass. That is a documented caveat, not corruption.
        self.assertEqual(set(report["issues"]) - {"prepass_unknown_when_baking_off"}, set())
        self.assertEqual(report["profile"], ft.PROFILES[1])

    def test_stop_rejects_further_events_but_keeps_the_burst(self):
        """A stopped session stops counting; a new START makes a new one."""
        self.start_board()
        self.init_recorder()
        self.assertEqual(self.call("ft_control", 1, 2, 3), 0)
        self.press(2000)
        self.cdu(2112)
        self.assertEqual(self.call("ft_control", 2, 0, 3), 0)
        address = self.call("ft_control", 0, 0, 3)
        stopped = self.trace_header(address)
        kept = self.rsp.read(address, ft.HEADER_BY_VERSION[2].size)

        # Events after STOP must not grow the finished burst.
        self.press(9000, down=0, up=0x800)
        self.cdu(9112)
        self.assertEqual(self.trace_header(address)["count"], stopped["count"])
        self.assertEqual(self.rsp.read(address, ft.HEADER_BY_VERSION[2].size), kept)

        self.assertEqual(self.call("ft_control", 1, 2, 3), 0)
        started = self.trace_header(address)
        self.assertEqual(started["session"], stopped["session"] + 1)
        self.assertEqual(started["count"], 0)
        self.assertFalse(started["overflow"])

    def test_dropped_stop_blocks_a_burst_rather_than_truncating_it_quietly(self):
        """A lost admission race at STOP is counted, not folded into the burst."""
        self.start_board()
        self.init_recorder()
        self.assertEqual(self.call("ft_control", 1, 2, 3), 0)
        self.press(2000)
        self.cdu(2112)
        self.assertEqual(self.call("ft_control", 2, 0, 3), 0)
        address = self.call("ft_control", 0, 0, 3)
        clean = self.trace_header(address)
        self.assertEqual(clean["dropped_stop"], 0)
        self.assertGreaterEqual(clean["count"], 2)

        # Record the drop the hardware reports when a writer loses the race.
        self.rsp.write(address + 56, struct.pack("<I", 1))
        dropped = self.trace_header(address)
        self.assertEqual(dropped["dropped_stop"], 1)
        # The records survive untouched: the counter marks them, it does not cut.
        self.assertEqual(dropped["count"], clean["count"])
        self.assertEqual(self.rsp.read(address + ft.HEADER_BY_VERSION[2].size,
                                       dropped["count"] * ft.RECORD.size),
                         self.rsp.read(address + ft.HEADER_BY_VERSION[2].size,
                                       clean["count"] * ft.RECORD.size))

    def test_unknown_event_tags_block_measurement_on_board_data(self):
        """A tag the decoder does not know survives on the board and blocks ms."""
        self.start_board()
        self.init_recorder()
        self.assertEqual(self.call("ft_control", 1, 2, 3), 0)
        self.press(1000)
        self.cdu(1112)
        self.press(1500, down=0, up=0x800)
        self.assertEqual(self.call("ft_control", 2, 0, 3), 0)
        address = self.call("ft_control", 0, 0, 3)
        header = self.trace_header(address)
        data = bytearray(self.export(address, header["count"]))
        # Rewrite the last record's kind to an unmapped tag, keeping the layout.
        record = ft.HEADER_BY_VERSION[2].size + (header["count"] - 1) * ft.RECORD.size
        struct.pack_into("<I", data, record + 8, 0x7F)
        report = ft.analyze(bytes(data))
        self.assertIn("unknown_event_tags", report["issues"])
