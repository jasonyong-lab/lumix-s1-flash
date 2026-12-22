"""Standalone, build and board tests for PVC SDIO and the virtual MT6630."""

import ctypes as C
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest

import s1_re_index as index
from .test_osd_sd_input import QemuBoardTestCase, checked, qemu_flags

SOURCE = Path(__file__).resolve().with_name("mc892_wifi_sdio.c")
BUILD = Path("/home/user/github-project/lumix/s1/build/mc892-phase6-final")
WARNINGS = (
    "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-O2", "-Wshadow=local",
    "-Wmissing-prototypes", "-Wstrict-prototypes", "-Wredundant-decls",
)

BASE, SIZE = 0x7C304000, 0x1000
HOST_IRQ, SDIO_IRQ = 91, 92
CMD, ARG_LO, ARG_HI, STOP, BLKCNT = 0, 0x10, 0x18, 0x20, 0x28
RESP, INFO1, INFO2, MASK1, MASK2 = 0x30, 0x70, 0x78, 0x80, 0x88
CLK, BLKSZ, IOS, FIFO = 0x90, 0x98, 0xA0, 0xC0
SDIO_ENABLE, SDIO_STATUS, SDIO_MASK = 0xD0, 0xD8, 0xE0
DMA_SELECT, RESET, FIFO_MODE = 0x360, 0x380, 0x390
DMA_CONFIG, DMA_KICK, DMA_DONE, DMA_ERROR, DMA_ADDR = 0x820, 0x828, 0x840, 0x850, 0x880
WRITABLE, CMD_DONE, DATA_END = 0x80, 1, 4
RX_READY, TX_READY = 0x100, 0x200
DMA_WRITE, DMA_READ = 0x10000, 0x20000
RAM = 0x82000000
MAX_TRANSFER = 511 * 512
ALL = 0xFFFFFFFF

DMA = C.CFUNCTYPE(C.c_bool, C.c_void_p, C.c_uint64, C.c_void_p, C.c_size_t, C.c_bool)
IRQ = C.CFUNCTYPE(None, C.c_void_p, C.c_uint, C.c_bool)

WMT_ADDR = (
    bytes.fromhex("0108100001010001d403090200000000ffffffff"),
    bytes.fromhex("0108100001010001fc08090200000800ffffffff"),
)
WMT_ADDR_ACK = bytes.fromhex("0208040000000001")
WMT_FRAG_ACK = bytes.fromhex("0201010000")
WLAN_READY = 1 << 21


def wlan_packet(command, seq, payload, queue=0x8000):
    return struct.pack("<HHBBBB", 8 + len(payload), queue, command, 0xA0, 0, seq) + payload


def stp_wmt_packet(payload):
    header = struct.pack("<HHB", 10 + len(payload), 0, 0x80)
    stp_size = struct.pack(">H", 0x4000 | len(payload))
    return header + stp_size + b"\0" + payload + b"\0\0"


class WifiSDIOTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="mc892-wifi-host-")
        cls.addClassCleanup(tmp.cleanup)
        work = Path(tmp.name)
        output = work / "mc892_wifi_sdio.so"
        checked(["gcc", *WARNINGS, "-DMC892_STANDALONE", "-shared", "-fPIC",
                 SOURCE, "-o", output], work)
        cls.lib = C.CDLL(str(output))
        cls.api = {}
        ptr, u32, u64 = C.c_void_p, C.c_uint32, C.c_uint64
        for name, result, *args in (
            ("new", ptr, DMA, IRQ, ptr), ("free", None, ptr), ("reset", None, ptr),
            ("read", C.c_bool, ptr, u64, C.c_uint, C.POINTER(u32)),
            ("write", C.c_bool, ptr, u64, C.c_uint, u32),
        ):
            fn = getattr(cls.lib, "mc892_wifi_sdio_" + name)
            fn.restype, fn.argtypes = result, args
            cls.api[name] = fn

    def setUp(self):
        self.ram = (C.c_uint8 * (MAX_TRANSFER + 8))()
        self.dma_log, self.irq_log = [], []
        self.deny_transfer = False
        self.dma_callback, self.irq_callback = DMA(self.dma), IRQ(self.irq)
        self.dev = self.api["new"](self.dma_callback, self.irq_callback, None)
        self.assertTrue(self.dev)
        self.addCleanup(self.api["free"], self.dev)

    def dma(self, opaque, address, buf, size, to_guest):
        self.dma_log.append(("access" if buf else "probe", address, size, to_guest))
        offset = address - RAM
        if not 0 <= offset <= len(self.ram) - size:
            return False
        if buf:
            if self.deny_transfer:
                return False
            mem = C.addressof(self.ram) + offset
            C.memmove(mem if to_guest else buf, buf if to_guest else mem, size)
        return True

    def irq(self, opaque, intid, level):
        self.irq_log.append((intid, level))

    def read(self, off):
        value = C.c_uint32()
        self.assertTrue(self.api["read"](self.dev, BASE + off, 4, C.byref(value)))
        return value.value

    def write(self, off, value):
        self.assertTrue(self.api["write"](self.dev, BASE + off, 4, value))

    def command(self, word, arg=0):
        for off, value in ((INFO1, 0), (INFO2, 0), (ARG_LO, arg & 0xFFFF),
                           (ARG_HI, arg >> 16), (CMD, word)):
            self.write(off, value)
        self.assertTrue(self.read(INFO1) & CMD_DONE)
        return self.read(RESP) | self.read(RESP + 8) << 16

    def enumerate(self, enabled=6):
        self.write(CLK, 0x120)
        self.command(0)
        self.assertEqual(self.command(0x705) & 0xF8000000, 0xA0000000)
        rca = self.command(3) & 0xFFFF0000
        self.assertEqual(rca, 1 << 16)
        self.command(7, rca)
        self.cmd52(0, 2, enabled)
        self.assertEqual(self.cmd52(0, 3), enabled)

    def cmd52(self, fn, addr, data=None, raw=False):
        arg = fn << 28 | addr << 9
        if data is not None:
            arg |= (1 << 31) | (raw << 27) | data
        return self.command(0x434, arg)

    def prepare(self, fn, addr, size, *, inc=False, write=False, blocks=None,
                dma=False, dma_addr=RAM, dma_config=None):
        block = size if blocks is None else size // blocks
        for off, value in (
            (STOP, 0x100), (BLKSZ, block), (BLKCNT, blocks or 1),
            (DMA_SELECT, 2 if dma else 0), (FIFO_MODE, 0 if dma else 0x101),
            (DMA_DONE, 0), (DMA_ERROR, 0),
            (DMA_CONFIG, dma_config if dma_config is not None else (0x31 if write else 0x10031)),
            (DMA_ADDR, dma_addr),
        ):
            self.write(off, value)
        count = (size & 0x1FF) if blocks is None else blocks
        arg = (write << 31 | fn << 28 | (blocks is not None) << 27 |
               inc << 26 | addr << 9 | count)
        cmd = 0x4435 | (0x800 if write else 0x1800)
        if blocks and blocks > 1:
            cmd |= 0x2000
        return self.command(cmd, arg)

    def pio(self, fn, addr, size, *, data=None, inc=False, blocks=None):
        self.assertEqual(self.prepare(fn, addr, size, inc=inc, write=data is not None,
                                      blocks=blocks), 0)
        self.write(INFO1, ALL ^ CMD_DONE)
        block = size if blocks is None else size // blocks
        result = bytearray()
        ready = RX_READY if data is None else TX_READY
        for start in range(0, size, block):
            self.assertEqual(self.read(INFO2) & 0x300, ready)
            self.assertFalse(self.read(INFO1) & DATA_END)
            self.write(INFO2, ALL ^ ready)
            for off in range(start, start + block, 4):
                pos = min(off + 4, start + block)
                if data is None:
                    word = self.read(FIFO).to_bytes(4, "little")
                    self.assertEqual(word[pos - off:], bytes(4 - (pos - off)))
                    result.extend(word[:pos - off])
                else:
                    self.write(FIFO, int.from_bytes(data[off:pos].ljust(4, b"\xff"), "little"))
        self.assertTrue(self.read(INFO1) & DATA_END)
        self.assertEqual(self.read(INFO2) & 0x300, 0)
        return bytes(result)

    def card_word(self, fn, addr, value=None):
        data = None if value is None else struct.pack("<I", value)
        return int.from_bytes(self.pio(fn, addr, 4, inc=True, data=data), "little")

    def dma_tx(self, fn, addr, packet):
        size = (len(packet) + 511) & ~511
        self.ram[:size] = packet.ljust(size, b"\0")
        self.assertEqual(self.prepare(fn, addr, size, blocks=size // 512,
                                      dma=True, write=True), 0)
        self.write(DMA_KICK, 1)
        self.assertEqual(self.read(DMA_DONE), DMA_WRITE)
        self.assertEqual(self.read(DMA_ERROR), 0)
        self.assertTrue(self.read(INFO1) & DATA_END)

    def test_reset_access_boundaries_and_ios(self):
        self.assertEqual((self.read(INFO1), self.read(INFO2), self.read(CLK)), (WRITABLE, 0, 0))
        for off in (MASK1, MASK2, SDIO_MASK):
            self.assertEqual(self.read(off), ALL)
        for off, size in ((-4, 4), (SIZE, 4), (0xFFF, 4), (0, 2), (0, 8), (2, 4)):
            with self.subTest(off=off, size=size):
                value = C.c_uint32(0xABCDEF01)
                self.assertFalse(self.api["read"](self.dev, BASE + off, size, C.byref(value)))
                self.assertFalse(self.api["write"](self.dev, BASE + off, size, ALL))
                self.assertEqual(value.value, 0xABCDEF01)
        self.assertFalse(self.api["read"](self.dev, BASE, 4, None))
        for off, value in ((IOS, 0xEE), (IOS, 0x80EE), (CLK, 0x120), (STOP, 0x100),
                           (0x3E0, ALL), (0x3E8, ALL), (0xFFC, ALL), (RESP + 8, ALL)):
            self.write(off, value)
            self.assertEqual(self.read(off), value if off in (IOS, CLK, STOP) else 0)
        self.enumerate()
        self.write(MASK1, ALL ^ CMD_DONE)
        self.command(0x434, 2 << 9)
        self.assertEqual(self.irq_log[-1], (HOST_IRQ, True))
        self.write(RESET, 7)
        self.assertEqual(self.irq_log[-1], (HOST_IRQ, False))
        self.assertEqual((self.read(CLK), self.read(IOS), self.read(RESET)), (0, 0, 0))
        self.write(CLK, 0x100)
        self.assertEqual(self.cmd52(0, 2), 6)  # Host reset preserves card state.
        self.api["reset"](self.dev)
        self.assertEqual(self.read(SDIO_STATUS), 0)
        self.write(CLK, 0x100)
        self.assertEqual(self.cmd52(0, 2), 0)

    def test_clock_gate_and_host_irq_mask_ack_order(self):
        self.assertEqual(self.command(0x705), 0)
        self.assertEqual(self.read(INFO2), 0x40)
        self.assertEqual(self.irq_log, [])
        self.write(MASK2, ALL ^ 0x40)
        self.assertEqual(self.irq_log, [(HOST_IRQ, True)])
        self.write(MASK1, ALL ^ CMD_DONE)
        self.write(INFO2, ALL ^ 0x40)
        self.assertEqual(self.irq_log, [(HOST_IRQ, True)])
        self.write(INFO1, ALL ^ CMD_DONE)
        self.assertEqual(self.irq_log[-1], (HOST_IRQ, False))
        self.write(CLK, 0x100)
        self.assertEqual(self.command(8, 0x1AA), 0)
        self.assertEqual(self.read(INFO2), 0x40)
        self.assertEqual(self.command(0x705, 0x00300000), 0xA0FF8000)
        self.assertEqual([self.read(off) for off in range(RESP, 0x70, 8)],
                         [0x8000, 0xA0FF, 5, 0, 0, 0, 0, 0])
        self.assertFalse(self.read(INFO2) & 0x4000)

    def test_enumeration_cccr_fbr_and_all_three_cis_chains(self):
        self.enumerate(enabled=0)
        self.assertEqual(self.cmd52(0, 2, 0xFF, raw=True), 6)
        self.assertEqual(self.cmd52(0, 3), 6)
        for fn in range(3):
            with self.subTest(function=fn):
                fbr = fn * 0x100
                cis = int.from_bytes(bytes(self.cmd52(0, fbr + 9 + i) for i in range(3)), "little")
                self.assertGreater(cis, 0x2FF)
                self.assertEqual(self.pio(0, cis, 6, inc=True), bytes.fromhex("20047a033066"))
                head = self.pio(0, cis + 6, 2, inc=True)
                self.assertEqual(head, bytes([0x22, 42 if fn else 4]))
                payload = self.pio(0, cis + 8, head[1] + 1, inc=True)
                offset = 12 if fn else 1
                self.assertEqual(payload[0], bool(fn))
                self.assertEqual(int.from_bytes(payload[offset:offset + 2], "little"), 512)
                self.assertEqual(payload[-1], 0xFF)
                self.cmd52(0, fbr + 0x10, 0x80)
                self.cmd52(0, fbr + 0x11, 1)
                self.assertEqual(self.pio(0, fbr + 0x10, 2, inc=True), b"\x80\x01")

    def test_cmd52_function_gates_and_cmd0_card_reset(self):
        self.enumerate(enabled=2)
        self.assertEqual(self.cmd52(3, 0), 0x200)
        self.assertEqual(self.cmd52(2, 4), 0x800)
        self.assertEqual(self.cmd52(1, 0), 0x30)
        self.assertEqual(self.cmd52(0, 2, 0xA0), 0xA0)
        self.assertEqual(self.cmd52(0, 2), 0)
        self.cmd52(0, 2, 6)
        self.command(7, 0)
        self.assertEqual(self.cmd52(1, 0), 0x800)
        self.command(7, 2 << 16)
        self.assertEqual(self.read(INFO2), 0x40)
        self.command(7, 1 << 16)
        self.assertEqual(self.cmd52(1, 0), 0x30)
        self.command(0)
        self.assertEqual(self.cmd52(0, 2), 0)
        self.assertEqual(self.command(3), 0)
        self.assertEqual(self.read(INFO2), 0x40)
        self.enumerate()
        self.cmd52(0, 6, 8)
        self.assertEqual(self.cmd52(0, 3), 0)

    def test_pio_read_write_with_partial_words_at_each_block_boundary(self):
        self.enumerate()
        self.cmd52(0, 0x110, 3)
        self.cmd52(0, 0x111, 0)
        data = bytes.fromhex("112233445566")
        self.pio(1, 0x70, len(data), inc=True, blocks=2, data=data)
        self.assertEqual(self.card_word(1, 0x70), 0x44332211)
        self.assertEqual(self.card_word(1, 0x74), 0x6655)
        self.assertEqual(self.pio(1, 0x70, len(data), inc=True, blocks=2), data)
        self.assertEqual(self.card_word(1, 0x78), 0)
        self.assertEqual(self.dma_log, [])

    def test_pio_pvc_driver_masks_and_block_interrupts(self):
        self.enumerate()
        self.cmd52(0, 0x110, 3)
        self.cmd52(0, 0x111, 0)
        self.write(INFO1, 0)
        self.write(MASK2, RX_READY | TX_READY)
        self.write(MASK1, 0x314 & ~DATA_END)  # pvcsd_request unmasks data end.
        self.assertEqual(self.prepare(1, 0x70, 6, inc=True, write=True, blocks=2), 0)
        self.write(INFO1, ALL ^ CMD_DONE)
        self.write(MASK2, RX_READY)
        for value in (0x332211, 0x665544):
            self.assertEqual(self.read(INFO2) & TX_READY, TX_READY)
            self.write(INFO2, ALL ^ TX_READY)
            self.write(FIFO, value)
        self.assertTrue(self.read(INFO1) & DATA_END)
        self.write(INFO1, ALL ^ DATA_END)
        self.assertEqual(self.irq_log, [(HOST_IRQ, level) for level in (True, False) * 4])

    def test_cmd53_byte_count_zero_and_invalid_geometry(self):
        self.enumerate()
        data = self.pio(0, 0x1000, 512, inc=True)
        self.assertEqual(data[:6], bytes.fromhex("20047a033066"))
        self.assertEqual(data[-1], 0)
        for address, nbytes, blocks in ((0x1FFFF, 2, None), (0, 6, 2)):
            self.assertEqual(self.prepare(0, address, nbytes, inc=True, blocks=blocks), 0x100)
            self.assertEqual(self.read(INFO2), 8)
            self.assertTrue(self.read(INFO1) & DATA_END)
            self.assertEqual(self.read(FIFO), 0)
        self.assertEqual(self.command(0x5C35, 1 << 27), 0x100)  # Zero block count.
        self.assertEqual(self.prepare(7, 0, 3), 0x200)

    def test_dma_directions_descriptor_snapshot_and_w0c(self):
        self.enumerate()
        payload = bytes.fromhex("1122334455667788")
        self.ram[:8] = payload
        self.assertEqual(self.prepare(1, 0x70, 8, inc=True, write=True, dma=True), 0)
        self.assertEqual(self.read(INFO2), 0)
        self.assertEqual(self.dma_log, [])
        self.write(DMA_ADDR, RAM + 8)
        self.write(DMA_CONFIG, 0x10031)
        self.write(BLKSZ, 7)
        self.write(DMA_KICK, 1)
        self.assertEqual(self.dma_log, [(op, RAM, 8, False) for op in ("probe", "access")])
        self.assertEqual((self.read(DMA_DONE), self.read(DMA_ERROR)), (DMA_WRITE, 0))
        self.assertTrue(self.read(INFO1) & DATA_END)
        self.write(DMA_DONE, ALL)
        self.assertEqual(self.read(DMA_DONE), DMA_WRITE)
        self.write(DMA_DONE, ALL ^ DMA_WRITE)
        self.assertEqual(self.read(DMA_DONE), 0)
        self.assertEqual(self.prepare(1, 0x70, 8, inc=True, dma=True, dma_addr=RAM + 8), 0)
        self.write(DMA_KICK, 0)
        self.assertEqual(len(self.dma_log), 2)
        self.write(DMA_KICK, 1)
        self.write(DMA_KICK, 1)
        self.assertEqual(self.dma_log[2:], [(op, RAM + 8, 8, True) for op in ("probe", "access")])
        self.assertEqual(bytes(self.ram[8:17]), payload + b"\0")
        self.assertEqual((self.read(DMA_DONE), self.read(DMA_ERROR)), (DMA_READ, 0))

    def test_dma_bound_rejections_probe_failure_and_maximum(self):
        self.enumerate()
        invalid = ((RAM + 1, 8, None, None), (0xFFFFFFF8, 16, None, None),
                   (RAM, 7, None, None), (RAM, 8, None, 0x31), (RAM, 1024, 4, None))
        for address, nbytes, blocks, mode in invalid:
            with self.subTest(address=address, nbytes=nbytes, blocks=blocks, mode=mode):
                self.prepare(0, 9, nbytes, dma=True, dma_addr=address, blocks=blocks,
                             dma_config=mode)
                self.write(DMA_KICK, 1)
                self.assertEqual((self.read(DMA_DONE), self.read(DMA_ERROR)), (0, DMA_READ))
                self.assertEqual(self.read(INFO2), 8)
                self.write(DMA_ERROR, ALL ^ DMA_READ)
                self.assertEqual(self.read(DMA_ERROR), 0)
        self.assertEqual(self.dma_log, [])
        boundary = RAM + len(self.ram) - 8
        self.assertEqual(self.prepare(0, 9, 16, dma=True, dma_addr=boundary), 0)
        self.write(DMA_KICK, 1)
        self.assertEqual(self.dma_log, [("probe", boundary, 16, True)])
        self.assertEqual(self.read(DMA_ERROR), DMA_READ)
        self.assertEqual(self.prepare(0, 0x1000, MAX_TRANSFER, blocks=511, dma=True), 0)
        self.write(DMA_KICK, 1)
        self.assertEqual(self.read(DMA_DONE), DMA_READ)
        self.assertEqual(self.dma_log[1:], [(op, RAM, MAX_TRANSFER, True) for op in ("probe", "access")])
        self.assertEqual(bytes(self.ram[MAX_TRANSFER - 2:MAX_TRANSFER + 2]), b"\x20\x20\0\0")

    def test_dma_failure_preserves_wmt_reply_and_stop_cancels(self):
        self.enumerate()
        self.cmd52(2, 5, 2)
        self.pio(2, 0x18, 20, data=WMT_ADDR[0])
        self.assertEqual(self.prepare(2, 0x1C, 8, dma=True), 0)
        self.deny_transfer = True
        self.write(DMA_KICK, 1)
        self.assertEqual(self.read(DMA_ERROR), DMA_READ)
        self.assertEqual(self.dma_log, [(op, RAM, 8, True) for op in ("probe", "access")])
        self.assertEqual(bytes(self.ram[:8]), bytes(8))
        self.assertEqual(self.prepare(2, 0x1C, 8, dma=True), 0)
        self.write(STOP, 1)
        self.write(DMA_KICK, 1)
        self.assertEqual(self.read(DMA_DONE), 0)
        self.assertEqual(len(self.dma_log), 2)
        self.assertEqual(self.pio(2, 0x1C, 3), WMT_ADDR_ACK[:3])
        self.assertEqual(self.pio(2, 0x1C, 8), WMT_ADDR_ACK[3:] + bytes(3))

    def test_split_irqs_function_gate_w0c_and_rearm(self):
        self.enumerate()
        self.write(MASK1, ALL ^ DATA_END)
        self.write(SDIO_MASK, ALL ^ 1)
        self.write(SDIO_ENABLE, 1)
        self.cmd52(2, 5, 2)
        self.card_word(2, 0x14, 0xFFFE)
        self.irq_log.clear()
        self.pio(2, 0x18, 20, data=WMT_ADDR[0])
        self.assertEqual(self.irq_log, [(HOST_IRQ, level) for level in (False, True)])
        self.assertEqual(self.read(SDIO_STATUS), 0)  # CCCR IEN is still closed.
        self.cmd52(0, 4, 5)
        self.assertEqual(self.irq_log[-2:], [(HOST_IRQ, False), (SDIO_IRQ, True)])
        self.assertEqual(self.cmd52(0, 5), 4)
        self.write(SDIO_MASK, ALL)
        self.assertEqual(self.irq_log[-1], (SDIO_IRQ, False))
        self.assertEqual(self.read(SDIO_STATUS), 1)
        self.write(SDIO_MASK, ALL ^ 1)
        self.assertEqual(self.irq_log[-1], (SDIO_IRQ, True))
        self.write(SDIO_STATUS, ALL)
        self.assertEqual(self.read(SDIO_STATUS), 1)
        self.write(SDIO_STATUS, ALL ^ 1)
        self.assertEqual(self.irq_log[-1], (SDIO_IRQ, False))
        self.write(SDIO_ENABLE, 0)
        self.write(SDIO_ENABLE, 1)
        self.assertEqual(self.irq_log[-1], (SDIO_IRQ, True))
        self.assertEqual(self.pio(2, 0x1C, 8), WMT_ADDR_ACK)
        self.assertEqual(self.cmd52(0, 5), 0)
        self.api["reset"](self.dev)
        self.assertEqual(self.read(SDIO_STATUS), 0)
        self.assertEqual(self.irq_log[-1], (SDIO_IRQ, False))

    def test_wmt_e3_two_patch_handshake_all_101_fragments(self):
        self.enumerate()
        reset = bytes.fromhex("0f000000804005000107010004000000")
        self.assertEqual(self.card_word(2, 4), 0)
        self.pio(2, 0x18, 20, data=WMT_ADDR[0])
        self.assertEqual(self.pio(2, 0x1C, 8), bytes(8))
        self.cmd52(2, 5, 2)
        self.assertEqual(self.card_word(2, 4), 0x100)
        self.cmd52(2, 5, 1)
        self.assertEqual(self.card_word(2, 4), 0)
        self.cmd52(2, 5, 2)
        self.card_word(2, 0x14, 0xFFFE)
        self.assertEqual(self.card_word(2, 0x14), 0xFFFE)
        self.dma_tx(2, 0x18, reset)
        self.assertEqual(self.card_word(2, 0x10), 0)
        for patch, (total, count) in enumerate(((36236, 37), (63852, 64))):
            address = WMT_ADDR[1][:12] + struct.pack("<I", 0x80000 + 4 * patch) + WMT_ADDR[1][16:]
            self.pio(2, 0x18, 20, data=address)  # Strictly ordered address commands.
            self.assertEqual(self.pio(2, 0x1C, 8), bytes(8))
            for packet in (WMT_ADDR[0], address):
                self.dma_tx(2, 0x18, packet)
                self.assertEqual(self.pio(2, 0x1C, 8), WMT_ADDR_ACK)
            for i, start in enumerate(range(0, total, 1000)):
                chunk = min(total - start, 1000)
                stage = 1 if i == 0 else (3 if i == count - 1 else 2)
                packet = struct.pack("<BBHB", 1, 1, chunk + 1, stage) + bytes([i]) * chunk
                if not i:
                    self.dma_tx(2, 0x18, packet[:4] + b"\x03" + packet[5:])
                    self.assertEqual(self.pio(2, 0x1C, 5), bytes(5))
                self.dma_tx(2, 0x18, packet)
                self.assertEqual(self.pio(2, 0x1C, 5), WMT_FRAG_ACK, (patch, i))
            self.assertEqual(i + 1, count)
            self.dma_tx(2, 0x18, reset)
            self.assertEqual(self.card_word(2, 0x10), (16 << 16) | 0x16)
            self.assertEqual(self.pio(2, 0x1C, 16), bytes.fromhex(
                "10000000804005000207010000000000"))
        self.pio(2, 0x18, 20, data=WMT_ADDR[0])
        self.assertEqual(self.pio(2, 0x1C, 8), bytes(8))

    def test_retail_stp_chip_id_uses_framed_reply_and_status(self):
        self.enumerate()
        self.cmd52(2, 5, 2)
        self.cmd52(0, 4, 5)
        self.card_word(2, 0x14, 0xFFFE)
        self.write(SDIO_ENABLE, 1)
        self.write(SDIO_MASK, ALL ^ 1)
        wire = bytes.fromhex(
            "1e0000008040140001081000020100010800008000000000ffff000000000000")
        self.dma_tx(2, 0x18, wire)
        self.assertEqual(self.read(SDIO_STATUS), 0)
        self.cmd52(2, 4, 1)
        self.assertEqual(self.read(SDIO_STATUS), 1)
        self.assertEqual(self.irq_log[-1], (SDIO_IRQ, True))
        self.assertEqual(self.card_word(2, 0x10), (28 << 16) | 0x16)
        self.assertEqual(self.card_word(2, 0xD8), (28 << 16) | 0x02)
        self.assertEqual(self.pio(2, 0x1C, 28), bytes.fromhex(
            "1c0000008040100002080c0000000001080000803066000000000000"))
        self.assertEqual(self.card_word(2, 0x10), 0)
        self.write(SDIO_STATUS, ALL ^ 1)
        self.assertEqual(self.irq_log[-1], (SDIO_IRQ, False))

    def test_wmt_masked_pad_register_batch(self):
        self.enumerate()
        self.cmd52(2, 5, 2)

        def command(operation, registers):
            fields = b"".join(struct.pack("<III", *reg) for reg in registers)
            payload = struct.pack("<BBHBBBB", 1, 8, 4 + len(fields),
                                  operation, 1, 0, len(registers)) + fields
            self.dma_tx(2, 0x18, stp_wmt_packet(payload))
            size = self.card_word(2, 0x10) >> 16
            return self.pio(2, 0x1C, size)[8:] if size else b""

        registers = (
            (0x8002506C, 0x11100000, 0xFFF00000),
            (0x80025070, 1, 0xF),
            (0x80025300, 4, 4),
        )
        self.assertEqual(command(1, registers)[:8], bytes.fromhex("0208040000000003"))
        self.assertEqual(command(1, [(0x80025070, 0x15, 0x16)])[:8],
                         bytes.fromhex("0208040000000001"))
        self.assertEqual(command(1, [(0x80025070, 0, ALL), (0, 0, ALL)]), b"")
        reply = command(2, [(0x80025070, 0, ALL)])
        self.assertEqual(reply[:8], bytes.fromhex("02080c0000000001"))
        self.assertEqual(struct.unpack_from("<II", reply, 8), (0x80025070, 0x15))

    def test_wmt_configure_fm_mode_echo(self):
        self.enumerate()
        self.cmd52(2, 5, 2)
        for mode in (2, 1):
            self.dma_tx(2, 0x18, stp_wmt_packet(bytes((1, 5, 2, 0, 2, mode))))
            self.assertEqual(self.card_word(2, 0x10), (16 << 16) | 0x16)
            self.assertEqual(self.pio(2, 0x1C, 16)[8:14], bytes((2, 5, 2, 0, 0, mode)))

    def test_wlan_ownership_two_ram_segments_and_ready(self):
        self.enumerate()
        self.assertFalse(self.card_word(1, 0) & WLAN_READY)
        self.card_word(1, 4, 0x200)
        self.assertEqual(self.card_word(1, 4), 0x100)
        self.card_word(1, 4, 0x100)
        self.assertEqual(self.card_word(1, 4), 0)
        start = wlan_packet(2, 10, bytes(8))
        config = wlan_packet(1, 7, struct.pack("<III", 0x91400, 218112, 0x80000009))
        self.dma_tx(1, 0x34, config)
        self.assertEqual(self.card_word(1, 0x90), 0)
        self.card_word(1, 4, 0x200)
        self.dma_tx(1, 0x34, start)
        self.assertFalse(self.card_word(1, 0) & WLAN_READY)
        lengths = ((0x91400, 218112, 0x80000009, 107), (0x209C000, 19264, 0x80000001, 10))
        for i, (target, size, mode, count) in enumerate(lengths):
            seq = 7 + i
            config = wlan_packet(1, seq, struct.pack("<III", target, size, mode))
            self.dma_tx(1, 0x34, config)
            self.assertEqual(self.card_word(1, 0x90), 12)
            ack = self.pio(1, 0x50, 12)
            self.assertEqual((ack[4], ack[5], ack[8]), (1, seq, 0))
            self.assertEqual(self.card_word(1, 0x90), 0)
            for j, pos in enumerate(range(0, size, 2048)):
                payload = bytes([i * 107 + j]) * min(size - pos, 2048)
                self.dma_tx(1, 0x34, wlan_packet(0, 0, payload, queue=0xC000))
            self.assertEqual(j + 1, count)
            self.assertEqual(self.card_word(1, 0x90), 0)  # No per-fragment ACK.
            self.assertFalse(self.card_word(1, 0) & WLAN_READY)
        self.dma_tx(1, 0x34, start)
        self.assertEqual(self.card_word(1, 0), WLAN_READY | 0x6630)
        self.dma_tx(1, 0x34, wlan_packet(0x80, 11, bytes(116)))
        self.assertEqual(self.card_word(1, 0x90), 124 << 16)
        reply = self.pio(1, 0x54, 128)
        self.assertEqual(struct.unpack_from("<HHBB", reply), (124, 0xE000, 1, 11))
        self.assertEqual(self.card_word(1, 0x90), 0)

    def test_wlan_whisr_whier_mailbox_and_bad_config_ack(self):
        self.enumerate()
        self.card_word(1, 4, 0x200)
        self.cmd52(0, 4, 3)
        self.write(SDIO_ENABLE, 1)
        self.write(SDIO_MASK, ALL ^ 1)
        self.card_word(1, 0x14, 0xFFFFFF47)
        self.cmd52(1, 4, 2)
        self.dma_tx(1, 0x34, wlan_packet(1, 0xA7, struct.pack("<III", 1, 2, 3)))
        self.assertEqual(self.read(SDIO_STATUS), 0)
        self.cmd52(1, 4, 1)
        self.assertEqual(self.irq_log[-1], (SDIO_IRQ, True))
        self.card_word(1, 0x0C, 0)
        self.assertEqual(self.pio(1, 0x10, 112), b"\x02" + bytes(111))
        self.assertEqual(self.card_word(1, 0x10), 0)
        self.assertEqual(self.card_word(1, 0x90), 12)
        self.write(SDIO_STATUS, 0)
        self.assertEqual(self.irq_log[-1], (SDIO_IRQ, False))
        self.assertEqual(self.card_word(1, 0x14), 0xFFFFFF47)
        ack = self.pio(1, 0x50, 12)
        self.assertEqual((ack[4], ack[5], ack[8]), (1, 0xA7, 1))
        for address, value in ((0x70, 0x12345678), (0x74, 0x9ABCDEF0)):
            self.card_word(1, address, value)
            self.assertEqual(self.card_word(1, address), value)
        self.assertEqual(self.card_word(1, 0x78) | self.card_word(1, 0x7C), 0)


class QemuWifiSDIOTests(unittest.TestCase):
    def test_header_intids_and_board_window_non_overlap(self):
        names = {parts[1]: parts[2] for line in SOURCE.with_suffix(".h").read_text().splitlines()
                 if len(parts := line.split()) == 3 and parts[0] == "#define"}
        base, size, intid0, intid1 = [index.c_number("MC892_WIFI_SDIO_" + key, names)
                                     for key in ("BASE", "SIZE", "INTID0", "INTID1")]
        self.assertEqual((base, size, intid0, intid1), (BASE, SIZE, HOST_IRQ, SDIO_IRQ))
        self.assertEqual([win for win in index.qemu_windows() if win.start < base + size and base < win.end],
                         [index.Window(base, size, "mc892-wifi-sdio", index.SPECIFIC)])

    def test_8_2_2_object_with_strict_warnings(self):
        root = Path(os.environ.get("MC892_QEMU_BUILD", BUILD)).resolve()
        flags = qemu_flags(root)
        entries = json.loads((root / "obj/compile_commands.json").read_text())
        board = next(entry for entry in entries if Path(entry["file"]).name == "mc892_board.c")
        original = Path(board["directory"]).parent
        for i, flag in enumerate(flags[:-1]):
            if flag == "-isystem" and (path := Path(flags[i + 1])).is_relative_to(original):
                flags[i + 1] = str(root / path.relative_to(original))
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="mc892-wifi-qemu-") as tmp:
            work = Path(tmp)
            obj = work / "mc892_wifi_sdio.o"
            checked(["gcc", *WARNINGS, *flags, "-c", SOURCE, "-o", obj], work)
            self.assertEqual(obj.read_bytes()[:4], b"\x7fELF")


class QemuWifiSDIOBoardTests(QemuBoardTestCase):
    def test_sdio_mmio_and_separate_host_and_card_gic_routes(self):
        def command(word, arg=0):
            for offset, value in ((INFO1, 0), (INFO2, 0), (ARG_LO, arg & 0xFFFF),
                                  (ARG_HI, arg >> 16), (CMD, word)):
                self.write(BASE + offset, value)

        path = "/machine/mc892-wifi-sdio"
        initial = self.qmp("qom-get", path=path, property="state")
        self.assertEqual(self.read(BASE + INFO1), WRITABLE)
        host_bit, card_bit = 1 << (HOST_IRQ % 32), 1 << (SDIO_IRQ % 32)
        pending_reg = 0x70001200 + 4 * (HOST_IRQ // 32)
        self.write(BASE + CLK, 0x120)
        self.write(BASE + MASK1, ALL ^ CMD_DONE)
        command(0x705, 0x00300000)
        self.assertEqual(self.read(BASE + RESP + 8), 0xA0FF)
        self.assertEqual(self.read(pending_reg) & (host_bit | card_bit), host_bit)
        self.write(BASE + MASK1, ALL)
        self.assertEqual(self.read(pending_reg) & (host_bit | card_bit), 0)

        command(3)
        command(7, 1 << 16)
        for fn, address, value in ((0, 2, 4), (0, 4, 5), (2, 5, 2)):
            command(0x434, 1 << 31 | fn << 28 | address << 9 | value)
        self.write(BASE + SDIO_MASK, ALL ^ 1)
        self.write(BASE + SDIO_ENABLE, 1)
        # Function 2 (BT) WMT interrupt mask followed by an address request.
        for address, data, increment in ((0x14, struct.pack("<I", 0xFFFE), 1), (0x18, WMT_ADDR[0], 0)):
            for offset, value in ((STOP, 0x100), (BLKSZ, len(data)), (BLKCNT, 1), (FIFO_MODE, 0x101)):
                self.write(BASE + offset, value)
            command(0x4C35, 1 << 31 | 2 << 28 | increment << 26 | address << 9 | len(data))
            self.assertEqual(self.read(BASE + RESP), 0)
            for word, in struct.iter_unpack("<I", data):
                self.write(BASE + FIFO, word)
        self.assertEqual(self.read(BASE + SDIO_STATUS), 1)
        state = self.qmp("qom-get", path=path, property="state")
        self.assertTrue(state["card-selected"] and state["sdio-irq"])
        self.assertFalse(state["host-irq"])
        self.assertEqual(self.read(pending_reg) & (host_bit | card_bit), card_bit)

        self.qmp("system_reset")
        self.assertEqual(self.read(pending_reg) & (host_bit | card_bit), 0)
        self.assertEqual(self.qmp("qom-get", path=path, property="state"), initial)


if __name__ == "__main__":
    unittest.main()
