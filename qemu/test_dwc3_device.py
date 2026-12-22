"""Replay the DWC3 contract and exercise the QMP USB host on the MC892 board."""

import ctypes as C
import os
from pathlib import Path
import socket
import struct
import tempfile
import unittest
from unittest.mock import Mock, call

from . import mc892_usb_host as usb
from .mc892_ptp_bridge import device_info_fixture
from .mc892_ptp_peer import decode_usb_container, encode_usb_container
from .test_osd_sd_input import QemuBoardTestCase, checked, qemu_flags


SOURCE = Path(__file__).resolve().with_name("mc892_dwc3.c")
QEMU_BUILD = Path("/home/user/github-project/lumix/s1/build/mc892-clean-final")
BASE = 0x7C200000
GSBUSCFG0, GCTL, GSNPSID = 0xC100, 0xC110, 0xC120
USB2PHY, USB3PIPE = 0xC200, 0xC2C0
GEVNTADRLO, GEVNTADRHI, GEVNTSIZ, GEVNTCOUNT = 0xC400, 0xC404, 0xC408, 0xC40C
DCFG, DCTL, DEVTEN, DSTS, DALEPENA = 0xC700, 0xC704, 0xC708, 0xC70C, 0xC720
RUN, CSFTRST, HALTED = 1 << 31, 1 << 30, 1 << 22
ACTIVE, ERROR = 0x400, 0x8000
LST, CHN, ISP, IOC = 2, 4, 0x400, 0x800
SETUP, OUT, IN = range(3)
EMPTY, OK, PENDING, BUSY, STALL, OFFLINE, INVALID, DMA_ERROR, CANCELLED, NO_SPACE = range(10)
RAM_BASE, RAM_SIZE = 0x1F0000000, 0x8000
RING, SETUP_BUFFER = RAM_BASE + 0x100, RAM_BASE + 0x4000
TRB = struct.Struct("<4I")
CONTROL = struct.Struct("<BBHHH")
DMA = C.CFUNCTYPE(C.c_bool, C.c_void_p, C.c_uint64, C.c_void_p, C.c_size_t, C.c_bool)
IRQ = C.CFUNCTYPE(None, C.c_void_p, C.c_uint, C.c_bool)


def ep_event(ep, kind, status=0, param=0):
    return (ep << 1) | (kind << 6) | (status << 12) | (param << 16)


def trb_address(ep):
    return RAM_BASE + 0x800 + 0x200 * ep


class Dwc3DeviceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="mc892-dwc3-host-")
        cls.addClassCleanup(tmp.cleanup)
        cwd = Path(tmp.name)
        lib = cwd / "mc892_dwc3.so"
        checked([
            "gcc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", "-DMC892_STANDALONE",
            "-shared", "-fPIC", SOURCE, "-o", lib,
        ], cwd)
        cls.lib = C.CDLL(str(lib))
        ptr, u32, u64, size = C.c_void_p, C.c_uint32, C.c_uint64, C.c_size_t
        signatures = {
            "new": (ptr, DMA, IRQ, ptr),
            "free": (None, ptr),
            "reset": (None, ptr),
            "read": (C.c_bool, ptr, u64, C.c_uint, C.POINTER(u32)),
            "write": (C.c_bool, ptr, u64, C.c_uint, u32),
            "host_connect": (C.c_bool, ptr, C.c_int),
            "host_disconnect": (None, ptr),
            "host_reset": (C.c_bool, ptr),
            "host_queue": (C.c_int, ptr, C.c_uint, C.c_int, ptr, size),
            "host_take": (C.c_int, ptr, C.c_uint, ptr, size, C.POINTER(size)),
        }
        for name, (result, *args) in signatures.items():
            fn = getattr(cls.lib, f"mc892_dwc3_{name}")
            fn.restype, fn.argtypes = result, args

    def setUp(self):
        self.ram = bytearray(RAM_SIZE)
        self.ram_view = (C.c_uint8 * RAM_SIZE).from_buffer(self.ram)
        self.irq = []
        self.trace = []
        self.consumer = 0
        self.dma_callback = DMA(self.dma)
        self.irq_callback = IRQ(self.on_irq)
        self.dev = self.lib.mc892_dwc3_new(self.dma_callback, self.irq_callback, None)
        self.assertTrue(self.dev)
        self.addCleanup(self.lib.mc892_dwc3_free, self.dev)

    def dma(self, opaque, address, data, size, to_guest):
        offset = address - RAM_BASE
        if offset < 0 or offset + size > len(self.ram):
            return False
        if data:
            ram = C.addressof(self.ram_view) + offset
            if to_guest:
                C.memmove(ram, data, size)
                self.trace.append(("dma", address, size))
            else:
                C.memmove(data, ram, size)
        return True

    def on_irq(self, opaque, intid, level):
        self.irq.append((intid, level))
        self.trace.append(("irq", intid, level))

    def read(self, off):
        value = C.c_uint32()
        self.assertTrue(self.lib.mc892_dwc3_read(self.dev, BASE + off, 4, C.byref(value)))
        return value.value

    def write(self, off, value):
        self.assertTrue(self.lib.mc892_dwc3_write(self.dev, BASE + off, 4, value))

    def ram_read(self, addr, size):
        off = addr - RAM_BASE
        return bytes(self.ram[off:off + size])

    def ram_write(self, addr, data):
        off = addr - RAM_BASE
        self.ram[off:off + len(data)] = data

    def word(self, address):
        return struct.unpack("<I", self.ram_read(address, 4))[0]

    def ring(self, address=RING, size=256):
        self.write(GEVNTADRLO, address & 0xFFFFFFFF)
        self.write(GEVNTADRHI, address >> 32)
        self.write(GEVNTSIZ, size)
        self.write(GEVNTCOUNT, 0)
        self.consumer = 0

    def events(self, *expected):
        self.assertEqual(self.read(GEVNTCOUNT), 4 * len(expected))
        got = []
        for _ in expected:
            got.append(self.word(RING + self.consumer))
            self.consumer = (self.consumer + 4) % 256
            self.write(GEVNTCOUNT, 4)
        self.assertEqual(got, list(expected))
        self.assertEqual(self.read(GEVNTCOUNT), 0)

    def connect(self, speed=4):
        self.assertTrue(self.lib.mc892_dwc3_host_connect(self.dev, speed))

    def bus(self, speed=4):
        self.ring()
        self.write(DCFG, speed)
        self.write(DEVTEN, 0x1E1F)
        self.write(DCTL, RUN)
        self.connect(speed)
        self.events(0x101, 0x201)

    def command(self, ep, op, *, p0=0, p1=0, p2=0, expect_error=False):
        base = 0xC800 + 16 * ep
        for offset, value in ((8, p0), (4, p1), (0, p2)):
            self.write(base + offset, value)
        self.write(base + 12, op | ACTIVE)
        result = self.read(base + 12)
        self.assertEqual(result & (ACTIVE | ERROR), ERROR if expect_error else 0)
        self.assertEqual(result & 0xF, op & 0xF)
        return (result >> 16) & 0x7F

    def config_ep(self, ep, kind=0, max_packet=64, event_bits=None, allocate=True):
        if event_bits is None:
            event_bits = 0x500 if ep < 2 else 0x700
        fifo = (ep // 2) << 17 if ep & 1 else 0
        self.command(ep, 1, p0=(max_packet << 3) | (kind << 1) | fifo,
                     p1=(ep << 25) | event_bits)
        if allocate:
            self.command(ep, 2, p0=1)
            self.write(DALEPENA, self.read(DALEPENA) | (1 << ep))

    def config_control(self):
        self.command(0, 9)
        self.config_ep(0)
        self.config_ep(1)

    def put_trb(self, addr, buf, size, kind, flags=LST | IOC):
        self.ram_write(addr, TRB.pack(buf & 0xFFFFFFFF, buf >> 32, size, (kind << 4) | flags | 1))

    def trb_status(self, addr):
        return TRB.unpack(self.ram_read(addr, 16))[2:]

    def start(self, ep, addr, expect_error=False):
        result = self.command(ep, 6, p0=addr >> 32, p1=addr & 0xFFFFFFFF,
                              expect_error=expect_error)
        if not expect_error:
            self.assertGreater(result, 0)
        return result

    def arm(self, ep, buf, size, kind, flags=LST | IOC):
        addr = trb_address(ep)
        self.put_trb(addr, buf, size, kind, flags)
        return self.start(ep, addr)

    def queue(self, ep, token, data=b"", *, size=None):
        buf = C.create_string_buffer(data) if data else None
        return self.lib.mc892_dwc3_host_queue(
            self.dev, ep, token, buf, len(data) if size is None else size,
        )

    def take(self, ep, capacity=0):
        data = C.create_string_buffer(capacity) if capacity else None
        actual = C.c_size_t()
        status = self.lib.mc892_dwc3_host_take(self.dev, ep, data, capacity, C.byref(actual))
        return status, actual.value, data.raw[:actual.value] if data else b""

    def setup_request(self, request):
        self.arm(0, SETUP_BUFFER, 8, 2)
        self.assertEqual(self.queue(0, SETUP, request), OK)
        self.assertEqual(self.take(0), (OK, 8, b""))
        self.assertEqual(self.ram_read(SETUP_BUFFER, 8), request)
        self.assertEqual(self.trb_status(trb_address(0)), (0, 0x822))
        self.events(ep_event(0, 1, 12))

    def finish_status(self, ep, trb_type):
        self.assertEqual(self.queue(ep, IN if ep & 1 else OUT), OK)
        self.assertEqual(self.take(ep), (PENDING, 0, b""))
        self.events(ep_event(ep, 3, 2))
        self.arm(ep, 0, 0, trb_type)
        self.assertEqual(self.take(ep), (OK, 0, b""))
        self.assertEqual(self.trb_status(trb_address(ep)), (0, (trb_type << 4) | 0x802))
        self.events(ep_event(ep, 1, 12))

    def test_retail_probe_order_and_run_stop(self):
        self.assertEqual(self.read(GSNPSID), 0x5533250A)
        self.assertEqual(self.read(GSNPSID) & 0xFFFF0000, 0x55330000)
        offsets = [0xC140 + 4 * i for i in range(8)] + [0xC600]
        caps = [self.read(off) for off in offsets]
        self.assertEqual(caps, [0x40204048, 0x8000, 0, 0x210015, 0, 0, 0, 0, 0])
        self.assertEqual((caps[1] >> 15) & 0x3F, 1)
        total, in_eps = (caps[3] >> 12) & 0x3F, (caps[3] >> 18) & 0x1F
        self.assertEqual((total, in_eps, total - in_eps, caps[3] & 3), (16, 8, 8, 1))
        for off in (*offsets, GSNPSID, DSTS):
            before = self.read(off)
            self.write(off, 0xFFFFFFFF)
            self.assertEqual(self.read(off), before)

        self.write(DCTL, CSFTRST)
        self.assertEqual(self.read(DCTL), 0)
        self.assertEqual(self.read(DSTS), HALTED)
        self.write(GCTL, self.read(GCTL) | 0x800)
        for phy in (USB3PIPE, USB2PHY):
            self.write(phy, self.read(phy) | RUN)
            self.assertEqual(self.read(phy), RUN)
        self.assertEqual(self.read(GCTL) & 0x800, 0x800)
        for phy in (USB3PIPE, USB2PHY):
            self.write(phy, self.read(phy) & ~RUN)
            self.assertEqual(self.read(phy), 0)
        self.write(GCTL, self.read(GCTL) & ~0x800)
        self.write(GSBUSCFG0, (self.read(GSBUSCFG0) & ~0xFF) | 2)
        self.write(GCTL, (self.read(GCTL) & ~0x3000) | 0x2000)
        self.assertEqual(self.read(GCTL), 0x2000)
        self.assertEqual(self.read(GSBUSCFG0), 2)
        self.ring()
        self.assertEqual([self.read(reg) for reg in (GEVNTADRLO, GEVNTADRHI, GEVNTSIZ)],
                         [0xF0000100, 1, 256])
        self.write(DCFG, 4)
        self.write(DEVTEN, 0x1E1F)
        self.config_control()
        setup = CONTROL.pack(0x80, 6, 0x100, 0, 18)
        self.arm(0, SETUP_BUFFER, len(setup), 2)
        self.connect()
        self.assertEqual(self.read(DSTS), HALTED)
        self.assertEqual(self.queue(0, SETUP, setup), OFFLINE)
        self.events()
        self.trace.clear()

        self.write(DCTL, RUN)
        self.assertEqual(self.read(DCTL), RUN)
        self.assertEqual(self.read(DSTS), 4)
        self.assertEqual(self.read(DEVTEN), 0x1E1F)
        self.assertEqual(self.trace, [
            ("dma", RING, 4), ("irq", 151, True), ("dma", RING + 4, 4),
        ])
        self.events(0x101, 0x201)
        for ep in range(2):
            self.config_ep(ep, max_packet=512, allocate=False)
        self.assertEqual(self.queue(0, SETUP, setup), OK)
        self.assertEqual(self.take(0), (OK, 8, b""))
        self.events(ep_event(0, 1, 12))
        self.write(DCTL, 0)
        self.assertEqual(self.read(DSTS), HALTED)
        self.events(1)
        self.write(DCFG, 0)
        self.write(DCTL, RUN)
        self.assertEqual(self.read(DSTS), 0)
        self.events(0x101, 0x201)
        self.write(DEVTEN, 1 << 1)
        self.assertTrue(self.lib.mc892_dwc3_host_reset(self.dev))
        self.events(0x101)
        self.lib.mc892_dwc3_host_disconnect(self.dev)
        self.events()
        self.assertFalse(self.lib.mc892_dwc3_host_reset(self.dev))
        self.assertFalse(self.lib.mc892_dwc3_host_connect(self.dev, 7))

    def test_event_ring_wrap_mask_deduct_and_overflow(self):
        self.ring()
        self.write(DEVTEN, 7)
        self.write(DCTL, RUN)
        self.connect(0)
        self.assertEqual(self.irq, [(151, True)])
        self.assertEqual(self.read(GEVNTCOUNT), 8)
        self.write(GEVNTCOUNT, 0)
        self.write(GEVNTCOUNT, 3)
        self.assertEqual(self.read(GEVNTCOUNT), 8)
        self.write(GEVNTCOUNT, 7)
        self.assertEqual(self.read(GEVNTCOUNT), 4)
        self.assertEqual(self.irq, [(151, True)])
        self.write(GEVNTSIZ, 0x80000100)
        self.assertEqual(self.irq[-1], (151, False))
        for _ in range(31):
            self.assertTrue(self.lib.mc892_dwc3_host_reset(self.dev))
        self.assertEqual(self.read(GEVNTCOUNT), 252)
        self.assertEqual(self.word(RING + 248), 0x101)
        self.assertEqual(self.word(RING + 252), 0x201)

        self.lib.mc892_dwc3_host_disconnect(self.dev)
        self.assertEqual(self.read(GEVNTCOUNT), 256)
        self.assertEqual((self.word(RING), self.word(RING + 4)), (1, 0x201))
        full_ring = self.ram_read(RING, 256)
        self.connect(0)
        self.assertEqual(self.ram_read(RING, 256), full_ring)
        self.assertEqual(self.read(GEVNTCOUNT), 256)
        self.assertEqual(self.irq, [(151, True), (151, False)])

        self.write(GEVNTSIZ, 256)
        self.write(GEVNTCOUNT, 4)
        self.assertEqual(self.irq, [(151, True), (151, False), (151, True)])
        self.assertEqual(self.read(GEVNTCOUNT), 252)
        self.write(GEVNTSIZ, 0x80000100)
        self.write(GEVNTCOUNT, 0xFFFFFFFF)
        self.write(GEVNTSIZ, 256)
        self.assertEqual(self.irq, [(151, True), (151, False)] * 2)
        self.assertEqual(self.read(GEVNTCOUNT), 0)
        self.lib.mc892_dwc3_host_disconnect(self.dev)
        self.assertEqual(self.word(RING + 4), 1)
        self.assertEqual(self.read(GEVNTCOUNT), 4)
        self.write(GEVNTCOUNT, 4)
        self.assertEqual(self.irq, [(151, True), (151, False)] * 3)

    def test_event_dma_range_failure_does_not_publish(self):
        self.ring(RAM_BASE + RAM_SIZE - 4)
        self.ram_write(RAM_BASE + RAM_SIZE - 4, b"tail")
        self.write(DEVTEN, 7)
        self.write(DCTL, RUN)
        self.connect(0)
        self.assertEqual(self.ram_read(RAM_BASE + RAM_SIZE - 4, 4), b"tail")
        self.assertEqual(self.irq, [])
        self.events()
        for addr in ((1 << 64) - 4, RING + 1):
            self.ring(addr)
            self.assertTrue(self.lib.mc892_dwc3_host_reset(self.dev))
            self.events()
        self.ring()
        self.assertTrue(self.lib.mc892_dwc3_host_reset(self.dev))
        self.events(0x101, 0x201)

    def test_soft_reset_cancels_waiters_and_lowers_irq(self):
        self.bus()
        self.config_control()
        self.command(0, 9 | (2 << 16))
        self.config_ep(4, kind=2)
        self.write(GSBUSCFG0, 2)
        self.write(USB3PIPE, 1 << 17)
        self.assertEqual(self.queue(4, OUT, b"pending"), OK)
        self.assertEqual(self.take(4), (PENDING, 0, b""))
        self.assertEqual(self.read(GEVNTCOUNT), 4)
        self.assertEqual(self.irq[-1], (151, True))
        self.write(DCTL, CSFTRST | RUN)
        for off in (DCTL, DCFG, DEVTEN, DALEPENA, GEVNTSIZ, GEVNTCOUNT, GEVNTADRHI, 0xC84C):
            self.assertEqual(self.read(off), 0)
        self.assertEqual(self.irq[-1], (151, False))
        self.assertEqual(self.read(DSTS), HALTED)
        self.assertEqual(self.read(GSBUSCFG0), 2)
        self.assertEqual(self.read(USB3PIPE), 1 << 17)
        self.assertEqual(self.read(GSNPSID), 0x5533250A)
        self.assertEqual(self.take(4), (CANCELLED, 0, b""))
        self.assertEqual(self.take(4), (EMPTY, 0, b""))
        self.ring()
        self.write(DEVTEN, 7)
        self.write(DCTL, RUN)
        self.events(0x101, 0x201)
        self.lib.mc892_dwc3_reset(self.dev)
        self.assertEqual(self.read(GSBUSCFG0), 0)
        self.assertEqual(self.read(DSTS), HALTED)
        self.assertFalse(self.lib.mc892_dwc3_host_reset(self.dev))

    def test_ep0_get_descriptor_three_stage(self):
        self.bus(0)
        self.config_control()
        request = CONTROL.pack(0x80, 6, 0x0100, 0, 64)
        self.setup_request(request)
        self.assertEqual(self.queue(0, OUT), INVALID)
        self.assertEqual(self.queue(1, IN, size=64), OK)
        self.events(ep_event(1, 3, 1))
        descriptor = bytes.fromhex("12 01 00 02 00 00 00 40 da 04 82 23 00 01 01 02 03 01")
        buffer = RAM_BASE + 0x4100
        self.ram_write(buffer, descriptor)
        self.arm(1, buffer, len(descriptor), 5)
        self.assertEqual(self.take(1, 8)[:2], (NO_SPACE, 18))
        self.assertEqual(self.queue(1, IN, size=18), BUSY)
        self.assertEqual(self.take(1, 64), (OK, 18, descriptor))
        self.assertEqual(self.trb_status(trb_address(1)), (0, 0x852))
        self.events(ep_event(1, 1, 12))
        self.finish_status(0, 4)
        self.arm(0, SETUP_BUFFER, 8, 2)

    def test_ep0_set_address_and_set_configuration_two_stage(self):
        self.bus(0)
        self.config_control()
        self.setup_request(CONTROL.pack(0, 5, 23, 0, 0))
        self.assertEqual(self.read(DCFG) >> 3, 0)
        self.write(DCFG, 23 << 3)
        self.assertEqual(self.queue(0, OUT), INVALID)
        self.put_trb(trb_address(1), 0, 0, 4)
        self.start(1, trb_address(1), expect_error=True)
        self.assertEqual(self.trb_status(trb_address(1)), (0, 0x843))
        self.finish_status(1, 3)
        self.assertEqual(self.read(DCFG) >> 3, 23)

        self.setup_request(CONTROL.pack(0, 9, 1, 0, 0))
        self.command(0, 9 | (2 << 16))
        self.config_ep(3, kind=2, max_packet=512)
        self.config_ep(4, kind=2, max_packet=512)
        self.config_ep(7, kind=3, max_packet=64)
        self.finish_status(1, 3)
        self.assertEqual(self.read(DALEPENA), 0x9B)
        self.arm(0, SETUP_BUFFER, 8, 2)
        self.assertTrue(self.lib.mc892_dwc3_host_reset(self.dev))
        self.assertEqual(self.read(DCFG) >> 3, 0)
        self.events(0x101, 0x201)
        self.assertEqual(self.queue(0, SETUP, CONTROL.pack(0, 5, 1, 0, 0)), OK)
        self.assertEqual(self.take(0), (OK, 8, b""))

    def test_ep0_out_data_and_explicit_in_zlp(self):
        self.bus(0)
        self.config_control()
        self.setup_request(CONTROL.pack(0x40, 0x5A, 0, 0, 12))
        buffer = RAM_BASE + 0x4200
        self.ram_write(buffer, b"\xA5" * 64)
        self.arm(0, buffer, 64, 5, LST | ISP | IOC)
        self.assertEqual(self.queue(0, OUT, b"control data"), OK)
        self.assertEqual(self.take(0), (OK, 12, b""))
        self.assertEqual(self.ram_read(buffer, 64), b"control data" + b"\xA5" * 52)
        self.assertEqual(self.trb_status(trb_address(0)), (52, 0xC52))
        self.events(ep_event(0, 1, 14))
        self.finish_status(1, 4)

        self.setup_request(CONTROL.pack(0xC0, 0x5B, 0, 0, 128))
        payload = bytes(range(64))
        self.ram_write(buffer, payload)
        self.arm(1, buffer, len(payload), 5)
        self.assertEqual(self.queue(1, IN, size=128), OK)
        self.assertEqual(self.take(1, 128), (OK, 64, payload))
        self.events(ep_event(1, 1, 12))
        self.assertEqual(self.queue(0, OUT), INVALID)
        self.arm(1, 0, 0, 5)
        self.assertEqual(self.queue(1, IN, size=64), OK)
        self.assertEqual(self.take(1), (OK, 0, b""))
        self.events(ep_event(1, 1, 12))
        self.finish_status(0, 4)

    def test_bulk_ptp_get_device_info_and_interrupt(self):
        self.bus(0)
        self.command(0, 9)
        self.config_ep(4, kind=2, max_packet=512)
        self.config_ep(3, kind=2, max_packet=512)
        self.config_ep(7, kind=3)
        buffer = RAM_BASE + 0x4400
        command = struct.pack("<IHHI", 12, 1, 0x1001, 0)
        self.ram_write(buffer, b"\xA5" * 512)
        self.assertEqual(self.queue(4, OUT, command), OK)
        self.assertEqual(self.queue(4, OUT, command), BUSY)
        self.events(ep_event(4, 3))
        self.trace.clear()
        self.arm(4, buffer, 512, 1, LST | ISP | IOC)
        self.assertEqual(self.take(4), (OK, 12, b""))
        self.assertEqual(self.trace, [
            ("dma", buffer, 12), ("dma", trb_address(4) + 8, 8),
            ("dma", RING + 12, 4), ("irq", 151, True),
        ])
        self.assertEqual(struct.unpack("<IHHI", self.ram_read(buffer, 12)), (12, 1, 0x1001, 0))
        self.assertEqual(self.ram_read(buffer + 12, 500), b"\xA5" * 500)
        self.assertEqual(self.trb_status(trb_address(4)), (500, 0xC12))
        self.events(ep_event(4, 1, 14))

        dataset = device_info_fixture("MC892 USB fixture")
        for kind, code, data in ((2, 0x1001, dataset), (3, 0x2001, b"")):
            container = encode_usb_container(kind, code, 0, data)
            self.ram_write(buffer, container)
            self.arm(3, buffer, len(container), 1)
            self.assertEqual(self.queue(3, IN, size=512), OK)
            status, actual, received = self.take(3, 512)
            self.assertEqual((status, actual, received), (OK, len(container), container))
            self.assertEqual(decode_usb_container(received), (kind, code, 0, data))
            self.assertEqual(self.trb_status(trb_address(3)), (0, 0x812))
            self.events(ep_event(3, 1, 12))

        interrupt = struct.pack("<IHHI", 12, 4, 0x4002, 0)
        self.ram_write(buffer, interrupt)
        self.arm(7, buffer, len(interrupt), 1)
        self.assertEqual(self.queue(7, IN, size=64), OK)
        self.assertEqual(self.take(7, 64), (OK, 12, interrupt))
        self.events(ep_event(7, 1, 12))

    def test_chained_dma_and_update_with_same_resource(self):
        self.bus()
        self.command(0, 9)
        self.config_ep(4, kind=2)
        addr = trb_address(4)
        b0, b1 = RAM_BASE + 0x4600, RAM_BASE + 0x4700
        self.put_trb(addr, b0, 4, 1, CHN | IOC)
        self.put_trb(addr + 16, b1, 8, 1, LST)
        self.start(4, addr)
        self.assertEqual(self.queue(4, OUT, b"abcdefghijkl"), OK)
        self.assertEqual(self.take(4), (OK, 12, b""))
        self.assertEqual((self.ram_read(b0, 4), self.ram_read(b1, 8)), (b"abcd", b"efghijkl"))
        self.assertEqual(self.trb_status(addr), (0, 0x814))
        self.assertEqual(self.trb_status(addr + 16), (0, 0x12))
        self.events(ep_event(4, 2, 4), ep_event(4, 1, 8))

        self.put_trb(addr, b0, 4, 1, IOC)
        self.ram_write(addr + 16, bytes(16))
        resource = self.start(4, addr)
        self.assertEqual(self.queue(4, OUT, b"1234"), OK)
        self.assertEqual(self.take(4), (OK, 4, b""))
        self.events(ep_event(4, 2, 4))
        self.assertEqual(self.queue(4, OUT, b"6789"), OK)
        self.assertEqual(self.take(4), (PENDING, 0, b""))
        self.events(ep_event(4, 3, 8))
        self.put_trb(addr + 16, b1, 4, 1)
        self.command(4, 7, expect_error=True)
        self.assertEqual(self.take(4), (PENDING, 0, b""))
        self.assertEqual(self.command(4, 7 | (resource << 16)), resource)
        self.assertEqual(self.take(4), (OK, 4, b""))
        self.assertEqual(self.ram_read(b1, 4), b"6789")
        self.events(ep_event(4, 1, 12))

    def test_short_isp_and_endpoint_event_enables(self):
        self.bus()
        self.command(0, 9)
        self.config_ep(4, kind=2, event_bits=0x100)
        addr = trb_address(4)
        buf = RAM_BASE + 0x4800
        self.assertEqual(self.queue(4, OUT, b"abc"), OK)
        self.assertEqual(self.take(4), (PENDING, 0, b""))
        self.events()
        self.put_trb(addr, buf, 8, 1, CHN | ISP)
        self.put_trb(addr + 16, buf + 8, 4, 1)
        self.start(4, addr)
        self.assertEqual(self.take(4), (OK, 3, b""))
        self.assertEqual(self.ram_read(buf, 12), b"abc" + bytes(9))
        self.assertEqual(self.trb_status(addr), (5, 0x414))
        self.assertEqual(self.trb_status(addr + 16), (4, 0x813))
        self.events(ep_event(4, 1, 2))

        self.config_ep(4, kind=2, event_bits=0, allocate=False)
        self.arm(4, buf, 4, 1)
        self.assertEqual(self.queue(4, OUT, b"oversize"), OK)
        self.assertEqual(self.take(4), (INVALID, 0, b""))
        self.assertEqual(self.trb_status(addr), (4, 0x813))
        self.assertEqual(self.ram_read(buf, 4), b"abc\0")
        self.assertEqual(self.queue(4, OUT, b"next"), OK)
        self.assertEqual(self.take(4), (OK, 4, b""))
        self.assertEqual(self.ram_read(buf, 4), b"next")
        self.events()

    def test_stall_clear_and_end_transfer(self):
        self.bus()
        self.command(0, 9)
        self.config_ep(4, kind=2)
        addr = trb_address(4)
        buf = RAM_BASE + 0x4800
        self.command(4, 4)
        self.assertEqual(self.queue(4, OUT, b"halt"), OK)
        self.assertEqual(self.take(4), (STALL, 0, b""))
        self.events()
        self.command(4, 5)
        self.put_trb(addr, buf, 4, 1, CHN)
        resource = self.start(4, addr)
        self.assertEqual(self.queue(4, OUT, b"cancel78"), OK)
        self.assertEqual(self.take(4), (PENDING, 0, b""))
        self.events(ep_event(4, 3, 8))
        self.command(4, 8, expect_error=True)
        self.assertEqual(self.take(4), (PENDING, 0, b""))
        self.command(4, 8 | (resource << 16) | 0x900)
        self.assertEqual(self.take(4), (CANCELLED, 0, b""))
        self.assertEqual(self.trb_status(addr), (4, 0x15))
        self.assertEqual(self.ram_read(buf, 4), bytes(4))
        self.events(ep_event(4, 7, 0, 0x800 | resource))
        self.command(4, 7 | (resource << 16), expect_error=True)
        self.assertNotEqual(self.arm(4, buf, 4, 1), resource)
        self.assertEqual(self.queue(4, OUT, b"good"), OK)
        self.assertEqual(self.take(4), (OK, 4, b""))
        self.assertEqual(self.ram_read(buf, 4), b"good")
        self.events(ep_event(4, 1, 12))

    def test_ep0_stall_and_setup_rearm(self):
        self.bus()
        self.config_control()
        request = CONTROL.pack(0, 9, 1, 0, 0)
        self.setup_request(request)
        self.assertEqual(self.queue(1, IN), OK)
        self.events(ep_event(1, 3, 2))
        self.command(0, 4)
        self.assertEqual(self.take(1), (STALL, 0, b""))
        self.assertEqual(self.queue(1, IN), OK)
        self.assertEqual(self.take(1), (STALL, 0, b""))
        self.setup_request(request)
        self.finish_status(1, 3)

    def test_illegal_mmio_command_and_trb_addresses(self):
        value = C.c_uint32(0xABCDEF01)
        for off, width in ((-4, 4), (0x70000, 4), (1, 4), (GCTL, 1), (GCTL, 8)):
            with self.subTest(off=off, width=width):
                self.assertFalse(self.lib.mc892_dwc3_read(self.dev, BASE + off, width,
                                                        C.byref(value)))
                self.assertFalse(self.lib.mc892_dwc3_write(self.dev, BASE + off, width, 0))
        self.assertEqual(value.value, 0xABCDEF01)
        self.assertFalse(self.lib.mc892_dwc3_read(self.dev, BASE + GCTL, 4, None))
        self.assertEqual(self.read(0x6FFFC), 0)
        self.assertEqual(self.read(GCTL), 0x2000)
        self.command(16, 6, expect_error=True)
        self.command(31, 4, expect_error=True)
        self.command(0, 0xF, expect_error=True)
        self.command(1, 9, expect_error=True)
        self.command(0, 9 | (2 << 16), expect_error=True)
        self.assertEqual(self.queue(16, OUT, b"x"), INVALID)
        self.assertEqual(self.queue(4, IN, size=1), INVALID)
        self.assertEqual(self.queue(4, OUT, b"x"), OFFLINE)
        self.command(0, 9)
        self.command(4, 1, p0=(64 << 3) | 4, p1=(3 << 25) | 0x700,
                     p2=0xA5A5, expect_error=True)
        self.assertEqual([self.read(off) for off in (0xC840, 0xC844, 0xC848)],
                         [0xA5A5, (3 << 25) | 0x700, (64 << 3) | 4])
        self.command(4, 1, p0=(64 << 3) | 4, p1=(4 << 25) | 0x701, expect_error=True)
        self.command(4, 2, p0=1, expect_error=True)
        self.write(0xC84C, 6)
        self.assertEqual(self.read(0xC84C), 6)
        self.config_ep(4, kind=2)
        self.write(DALEPENA, 0xFFFFFFFF)
        self.assertEqual(self.read(DALEPENA), 0xFFFF)
        addr = trb_address(4)
        self.start(4, addr + 4, expect_error=True)
        self.start(4, RAM_BASE + RAM_SIZE, expect_error=True)
        self.start(4, (1 << 64) - 16, expect_error=True)
        self.start(4, addr, expect_error=True)  # HWO clear
        self.put_trb(addr, SETUP_BUFFER, 8, 2)
        self.start(4, addr, expect_error=True)  # Wrong TRBCTL
        for buffer in (RAM_BASE + RAM_SIZE - 4, (1 << 64) - 4):
            self.put_trb(addr, buffer, 8, 1)
            before = self.ram_read(addr, 16)
            self.start(4, addr, expect_error=True)
            self.assertEqual(self.ram_read(addr, 16), before)
        self.events()
        self.assertEqual(self.irq, [])

    def test_chain_range_error_preserves_first_trb_and_payload(self):
        self.bus()
        self.command(0, 9)
        self.config_ep(4, kind=2)
        addr = trb_address(4)
        buf = RAM_BASE + 0x4800
        self.put_trb(addr, buf, 4, 1, CHN)
        self.put_trb(addr + 16, RAM_BASE + RAM_SIZE - 2, 4, 1)
        self.start(4, addr)
        self.assertEqual(self.queue(4, OUT, b"12345678"), OK)
        self.assertEqual(self.take(4), (DMA_ERROR, 0, b""))
        self.assertEqual(self.ram_read(buf, 4), bytes(4))
        self.assertEqual(self.trb_status(addr), (4, 0x15))
        self.assertEqual(self.trb_status(addr + 16), (4, 0x813))
        self.events(ep_event(4, 1, 1))


class QemuDwc3BoardTests(QemuBoardTestCase):
    @classmethod
    def default_qemu(cls):
        return Path(os.environ.get("MC892_QEMU_BUILD", QEMU_BUILD)) / "obj/qemu-system-arm"

    def state(self):
        return self.qmp("qom-get", path="/machine/mc892-dwc3", property="state")

    def configure(self):
        for register, value in ((GCTL, 0x2004), (DCTL, RUN), (GEVNTADRLO, RING & 0xFFFFFFFF),
                                (GEVNTADRHI, RING >> 32), (GEVNTSIZ, 0x80000100)):
            self.write(BASE + register, value)
            self.assertEqual(self.read(BASE + register), value)

    def assert_device_reset(self):
        for register in (DCTL, GEVNTADRLO, GEVNTADRHI, GEVNTSIZ, GEVNTCOUNT):
            self.assertEqual(self.read(BASE + register), 0, f"register offset {register:#x}")
        self.assertEqual(self.read(BASE + DSTS), HALTED)
        state = self.state()
        self.assertFalse(state["running"])
        self.assertFalse(state["irq"])
        self.assertEqual(state["pending-event-bytes"], 0)
        self.assertEqual(state["ring-write-offset"], 0)

    def test_mmio_and_qom_state(self):
        signature = self.read(BASE + GSNPSID)
        self.assertEqual(signature, 0x5533250A)
        self.assertEqual(self.read(BASE + GCTL), 0x2000)
        self.assert_device_reset()
        self.configure()
        state = self.state()
        self.assertEqual(state["gsnpsid"], signature)
        self.assertEqual(state["ghwparams"],
                         [self.read(BASE + 0xC140 + 4 * i) for i in range(8)] +
                         [self.read(BASE + 0xC600)])
        self.assertTrue(state["running"])
        self.assertFalse(state["attached"])
        self.assertFalse(state["connected"])

    def test_soft_reset_clears_device_registers(self):
        self.configure()
        self.write(BASE + DCTL, CSFTRST)
        self.assert_device_reset()
        self.assertEqual(self.read(BASE + GCTL), 0x2004)

    def test_system_reset_restores_power_on_state(self):
        initial = self.state()
        self.configure()
        self.qmp("system_reset")
        self.assert_device_reset()
        self.assertEqual(self.read(BASE + GCTL), 0x2000)
        self.assertEqual(self.state(), initial)

    def usb_host(self):
        peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(peer.close)
        peer.settimeout(5)
        peer.connect(os.fspath(self.qmp_socket))
        stream = peer.makefile("rwb")
        self.addCleanup(stream.close)
        return usb.USBHost(usb.QMP(stream).command)

    def endpoint_command(self, ep, op, p0=0, p1=0):
        mailbox = BASE + 0xC800 + 16 * ep
        self.write(mailbox + 8, p0)
        self.write(mailbox + 4, p1)
        self.write(mailbox + 12, op | ACTIVE)
        self.assertEqual(self.read(mailbox + 12) & (ACTIVE | ERROR), 0)

    def arm_transfer(self, ep, buffer, length, trb_type):
        trb = trb_address(ep)
        self.load(trb, TRB.pack(buffer & 0xffffffff, buffer >> 32, length,
                                (trb_type << 4) | IOC | LST | 1))
        self.endpoint_command(ep, 6, trb >> 32, trb & 0xffffffff)

    def test_host_cable_sense_precedes_gadget_and_preserves_other_bits(self):
        host = self.usb_host()
        pad_status = 0x7c30ac9c
        cable_bit = 1 << 18
        other_bits = 0x15a12c81
        self.write(pad_status, other_bits | cable_bit)
        self.assertEqual(self.read(pad_status), other_bits)

        for speed in ("hs", "ss"):
            with self.subTest(speed=speed):
                self.write(pad_status, other_bits)
                host.connect(speed)
                self.assertEqual(self.read(pad_status), other_bits | cable_bit)
                self.assertEqual(self.read(pad_status + 2, "b"), 0xa5)
                self.assertFalse(host.state()["running"])
                self.write(pad_status + 2, 0x81, "b")
                self.assertEqual(self.read(pad_status + 2, "w"), 0x1585)
                host.disconnect()
                self.assertEqual(self.read(pad_status), 0x15812c81)

        host.connect("ss")
        host.command("system_reset")
        self.assertEqual(self.read(pad_status) & cable_bit, 0)

    def test_qmp_host_link_and_setup_in_out_with_lpae_dma(self):
        host = self.usb_host()
        target = 0x70001800 + 151
        trigger = 0x70001c00 + 151 // 4
        self.write(target, 1, "b")
        self.write(trigger, 0x82, "b")
        self.assertEqual(self.read(target, "b"), 1)
        self.assertEqual(self.read(trigger, "b") & 0x82, 0x82)
        with self.assertRaisesRegex(usb.QMPError, "reset: offline"):
            host.reset()
        host.connect("ss")
        self.assertTrue(host.state()["attached"])
        self.assertFalse(host.state()["connected"])
        with self.assertRaisesRegex(usb.QMPError, "connect: busy"):
            host.connect("hs")

        for register, value in ((GEVNTADRLO, RING & 0xffffffff), (GEVNTADRHI, RING >> 32),
                                (GEVNTSIZ, 256), (DCFG, 4), (DEVTEN, 7)):
            self.write(BASE + register, value)
        self.assertEqual(self.read(target, "b"), 8)
        self.assertEqual(self.read(trigger, "b") & 0x82, 0x02)
        self.endpoint_command(0, 9)
        for ep in range(4):
            kind = 0 if ep < 2 else 2
            self.endpoint_command(ep, 1, (512 << 3) | (kind << 1), (ep << 25) | 0x700)
            self.endpoint_command(ep, 2, 1)
        self.write(BASE + DALEPENA, 0xf)
        self.arm_transfer(0, SETUP_BUFFER, 8, 2)
        self.write(BASE + DCTL, RUN)
        state = host.wait_ready()
        self.assertEqual(state["speed"], 4)
        self.assertEqual(state["ring-address"], RING)
        self.assertEqual(state["pending-event-bytes"], 8)
        self.assertTrue(state["irq"])
        self.assertEqual((self.read(RING), self.read(RING + 4)), (0x101, 0x201))
        self.write(BASE + GEVNTCOUNT, 8)
        self.assertFalse(host.state()["irq"])

        request = CONTROL.pack(0x80, 6, 0x100, 0, 4)
        host.submit(0, "setup", request)
        self.assertEqual(host.state()["endpoints"][0]["host-slot"], "ok")
        self.assertEqual(host.poll(0), usb.Transfer("ok", 8, b""))
        self.assertEqual(host.poll(0), usb.Transfer("empty", 0, b""))
        self.assertEqual(self.read(SETUP_BUFFER), int.from_bytes(request[:4], "little"))
        self.assertEqual(self.read(SETUP_BUFFER + 4), int.from_bytes(request[4:], "little"))
        self.assertEqual(self.read(trb_address(0) + 12) & 1, 0)
        host.submit(1, "in", 4)
        self.assertEqual(host.poll(1), usb.Transfer("pending", 0, b""))
        with self.assertRaisesRegex(usb.QMPError, "queue: busy"):
            host.submit(1, "in", 4)
        self.load(SETUP_BUFFER + 0x40, b"desc")
        self.arm_transfer(1, SETUP_BUFFER + 0x40, 4, 5)
        self.assertEqual(host.poll(1), usb.Transfer("ok", 4, b"desc"))
        host.submit(0, "out", b"")
        self.assertEqual(host.poll(0), usb.Transfer("pending", 0, b""))
        self.arm_transfer(0, 0, 0, 4)
        self.assertEqual(host.poll(0), usb.Transfer("ok", 0, b""))

        self.arm_transfer(2, SETUP_BUFFER + 0x80, 16, 1)
        host.submit(2, "out", b"PTP!")
        self.assertEqual(host.poll(2), usb.Transfer("ok", 4, b""))
        self.assertEqual(self.read(SETUP_BUFFER + 0x80), int.from_bytes(b"PTP!", "little"))
        host.submit(3, "in", 16)
        self.assertEqual(host.poll(3).status, "pending")
        self.write(BASE + DCFG, 4 | (1 << 3))
        host.reset()
        self.assertEqual(host.poll(3), usb.Transfer("cancelled", 0, b""))
        self.assertEqual(self.read(BASE + DCFG), 4)
        self.assertEqual(host.state()["packets"], 4)
        host.disconnect()
        self.assertFalse(host.state()["attached"])
        self.assertFalse(host.state()["connected"])
        host.connect("hs")
        self.assertEqual(host.state()["speed"], 0)

    def test_qmp_rejects_malformed_transfer_without_creating_slot(self):
        host = self.usb_host()
        for value in ({"token": "out", "data": "0 "}, {"token": "out", "data": "1"},
                      {"token": "in", "length": -1}, {"token": "in", "length": 1.0},
                      {"token": "in", "length": usb.MAX_TRANSFER + 1},
                      {"token": "setup", "data": "", "length": 0}, None):
            with self.subTest(value=value), self.assertRaises(usb.QMPError):
                host.command("qom-set", path=usb.DWC3, property="host-ep0", value=value)
        self.assertEqual(host.poll(0), usb.Transfer("empty", 0, b""))
        with self.assertRaisesRegex(usb.QMPError, "queue: offline"):
            host.submit(0, "setup", bytes(8))


class USBHostTests(unittest.TestCase):
    def test_control_out_and_in_status_directions(self):
        host = usb.USBHost(Mock())
        host.transfer = Mock(side_effect=(b"", b"firm", b"", b"", b"", b""))
        self.assertEqual(host.control(0x80, 6, 0x100, length=4), b"firm")
        self.assertEqual(host.control(0x40, 2, data=b"AB"), b"")
        self.assertEqual([args[:3] for args, _ in host.transfer.call_args_list], [
            (0, "setup", CONTROL.pack(0x80, 6, 0x100, 0, 4)), (1, "in", 4), (0, "out", b""),
            (0, "setup", CONTROL.pack(0x40, 2, 0, 0, 2)), (0, "out", b"AB"), (1, "in", 0),
        ])

    def test_chapter9_enumeration_checks_identity_endpoints_and_strings(self):
        host = Mock()
        device = bytes.fromhex("1201000200000040da048223000101000001")
        config = bytes.fromhex("090227000101008001090400000306010102"
                               "070502020002000705810200020007058303400008")
        language = bytes.fromhex("04030904")
        product = b"\x0c\x03" + "DC-S1".encode("utf-16le")
        ptp = b"\x08\x03" + "PTP".encode("utf-16le")
        host.control.side_effect = [device[:8], b"", device, config[:9], config,
                                    language[:2], language, product[:2], product, ptp[:2], ptp,
                                    b"", b"\x01"]
        result = usb.enumerate_device(host)
        self.assertEqual((result["vid"], result["pid"], result["address"]), (0x04da, 0x2382, 1))
        self.assertEqual(result["strings"], {"1": "DC-S1", "2": "PTP"})
        self.assertEqual(usb.bulk_endpoints(result["pid"], result["configuration"]), (2, 0x81))
        self.assertEqual(host.control.call_args_list[:3], [call(0x80, 6, 0x100, length=8),
                         call(0, 5, 1), call(0x80, 6, 0x100, length=18)])
        self.assertEqual(host.control.call_args_list[-2:], [call(0, 9, 1), call(0x80, 8, length=1)])
        with self.assertRaisesRegex(usb.USBError, "descriptor length"):
            usb.configuration(config[:9] + b"\0" * (len(config) - 9))
        with self.assertRaisesRegex(usb.USBError, "missing unique interface"):
            usb.bulk_endpoints(usb.MNT_PID, result["configuration"])

    def test_read_only_ptp_handles_split_and_coalesced_bulk_containers(self):
        host = Mock(timeout=1)
        info = device_info_fixture("DC-S1 Test")
        data = struct.pack("<IHHI", 12 + len(info), 2, 0x1001, 1) + info

        def response(transaction):
            return struct.pack("<IHHI", 12, 3, 0x2001, transaction)

        host.transfer.side_effect = [b"", response(0), b"", data[:5], b"",
                                     data[5:] + response(1), b"", response(2)]
        result = usb.PTP(host, 2, 0x81).session()
        self.assertEqual(result["device-info"]["model"], "DC-S1 Test")
        self.assertEqual(result["device-info-wire"], info.hex())
        commands = [args[2] for args, _ in host.transfer.call_args_list if args[:2] == (4, "out")]
        self.assertEqual(commands, [bytes.fromhex("10000000010002100000000001000000"),
                                    bytes.fromhex("0c0000000100011001000000"),
                                    bytes.fromhex("0c0000000100031002000000")])

    def test_ptp_rejects_wrong_transaction_and_malformed_device_info(self):
        host = Mock(timeout=1)
        host.transfer.side_effect = [b"", struct.pack("<IHHI", 12, 3, 0x2001, 9)]
        with self.assertRaisesRegex(usb.USBError, "invalid PTP response"):
            usb.PTP(host, 2, 0x81).session()
        with self.assertRaisesRegex(usb.USBError, "truncated"):
            usb.device_info(device_info_fixture("DC-S1")[:-1])


class QemuDwc3CompileTests(unittest.TestCase):
    def test_qemu_8_2_2_object_has_no_warnings(self):
        root = Path(os.environ.get("MC892_QEMU_BUILD", QEMU_BUILD))
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="mc892-dwc3-qemu-") as tmp:
            work = Path(tmp)
            obj = work / "mc892_dwc3.o"
            checked([
                "gcc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-O2", "-Wshadow=local",
                "-Wmissing-prototypes", "-Wstrict-prototypes", "-Wredundant-decls",
                *qemu_flags(root), "-c", SOURCE, "-o", obj,
            ], work)
            self.assertEqual(obj.read_bytes()[:4], b"\x7fELF")


if __name__ == "__main__":
    unittest.main()
