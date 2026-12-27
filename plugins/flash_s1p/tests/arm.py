# SPDX-License-Identifier: GPL-2.0-only
"""Run the actual S1P and the unmodified Lutista+ Core as Thumb code.
This is an isolated SDK integration test. No camera firmware or hardware.
Only the platform boundary is simulated: RAM, VFS, cache, hook installation,
two clocks, hash functions, input and synthetic CDU buffers.
"""
import hashlib
import struct
import unittest
import zlib

from unicorn import (Uc, UcError, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE,
                     UC_HOOK_MEM_READ_UNMAPPED)
from unicorn.arm_const import (UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_CPU_ARM_CORTEX_A7)

from core import OUT, syms
from s1p import ARENA, BASE, SLOT, parse

ENV, CORE, STATE = 0xDFC000, 0xE00000, 0xE41000
WORK, STACK, RET = 0x3000000, 0x3040000, 0x3008000
RT, UI = 0x026E9E58, 0x026D6E2C
REG = [UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3]
CAM = "B:\\"
PLUGIN = CAM + "FLASH.S1P"
FILES = CAM + "S1_PLUG.LST"
# Stock RTOS allocator entry points used by Core 2.5. Core 2.5 calls these
# with tag=1: heap fallback 2 MiB/flags 0x0400 (cached Pool 3), and the KV,
# LUT, REMOTE and BACKUP bounce buffers with flags 0x0800 (uncached Pool 1).
DRAM_ALLOC, DRAM_FREE = 0x005E96E0, 0x005E979A
DRAM_GET_ADDR, DRAM_GET_SIZE, DMA_TO_CPU_VA = 0x005E991A, 0x005E995A, 0x004CB980
# s1_heap.c: Pool 3 DMA 0x86100000..0x960FFFFF -> cached VA 0x06100000..
# s1_photo.c/s1_kv.c: Pool 1 DMA 0x96100000..0xEFFFFFFF -> uncached VA
# 0x16100000..0x6FFFFFFF. Both are dma-0x80000000. The MMU also maps Bank-1
# uncached DMA 0x02000000..0x7FFFFFFF to VA dma+0x80000000; dram_to_va()
# models the full verified table even though these allocators use Pool 3/1.
DRAM_CACHED_VA, DRAM_UNCACHED_VA = 0x06100000, 0x16100000
DRAM_WINDOW = 0x1000000  # mapped prefix of each pool, sufficient for boot
DRAM_ALIGN = 128         # stock alloc: (size + 127) & ~127 for tag=1
DRAM_POOLS = {
    "pool3": (0x86100000, DRAM_CACHED_VA, 0x10000000),
    "pool1": (0x96100000, DRAM_UNCACHED_VA, 0x59000000),
}
DRAM_FLAGS = {0x0400: "pool3", 0x0800: "pool1", 0: "pool1"}


class Core:
    def __init__(self, blob=None, listing=b"# SDK integration\r\nFLASH.S1P\r\n", variant="core",
                 plugins=None):
        self.blob = blob if blob is not None else (OUT / "FLASH.S1P").read_bytes()
        self.s = syms(OUT / variant / "test.elf")
        self.f = syms(OUT / "FLASH.elf")
        self.fs = {FILES: listing, PLUGIN: self.blob}
        for name, data in (plugins or {}).items():
            assert name not in ("FLASH.S1P",) and name.upper().endswith(".S1P")
            self.fs[CAM + name] = data
        self.handles = {}
        self.dram = {}
        self.dram_next = 0
        self.dram_pools = {name: {"next": 0, "free": []} for name in DRAM_POOLS}
        self.operations = []
        self.u = u = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        u.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A7)
        for addr, size in ((ENV, 0xF51000 - ENV), (WORK, 0x40000), (0x26C0000, 0x50000),
                           (0x554000, 0x2000), (0x584000, 0x1000), (0x2900000, 0x1000),
                           (0xA1000000, 0x4000000),
                           (DRAM_CACHED_VA, DRAM_WINDOW), (DRAM_UNCACHED_VA, DRAM_WINDOW),
                           (DRAM_ALLOC & ~0xFFF, 0x2000), (DMA_TO_CPU_VA & ~0xFFF, 0x1000),
                           (0x013F0000, 0x1000),  # PB3 "LOAD" magic absent in this fixture
                           (0x002B3000, 0x1000)):  # stock words zero: fingerprint hooks stay off
            u.mem_map(addr, size)
        u.mem_write(CORE, (OUT / variant / "test.raw").read_bytes())
        u.mem_write(BASE, b"\xAD" * SLOT)
        self.write32(0x026C6ABC, 1)
        self.write32(0x026C6A8C, 0x1001)
        self.clock(1000, 77)
        callbacks = [WORK + 0x9000 + n * 4 + 1 for n in range(5)]
        env = [0x56453153, 2, 76, 1 << 16] + [0] * 7 + callbacks + [WORK + 0x4000, 2048, 0]
        self.write32(ENV, *env)
        hooks = {
            "s1_hook_inline": self.install, "s1_hook_bl": self.install,
            "s1_fs_file_exists": lambda p, *_: int(self.string(p) in self.fs),
            "s1_fs_dir_exists": lambda *_: 0,
            # No subdirectories exist in this flat virtual card. Returning
            # zero entries is the success result of an empty directory.
            "s1_fs_dir_list": lambda *_: 0,
            0x58421C: lambda *_: 0,  # platform screen invalidate
            0x554058: lambda *a: self.open(*a), 0x55420A: lambda *a: self.close(*a),
            0x554218: lambda *a: self.read_file(*a),
            0x554248: lambda *a: self.write_file(*a), 0x5542FC: lambda *a: self.size(*a),
            callbacks[3]-1: lambda p, n, *_: zlib.crc32(self.bytes(p, n)),
            callbacks[4]-1: self.sha,
            # Core 2.5's real heap, KV bounce buffer and BACKUP staging ask
            # the stock RTOS allocator for blocks. Model the documented
            # handle/DMA/uncached-VA boundary, not a private Core table.
            DRAM_ALLOC: self.dram_alloc, DRAM_FREE: self.dram_free,
            DRAM_GET_ADDR: self.dram_get_addr, DRAM_GET_SIZE: self.dram_get_size,
            DMA_TO_CPU_VA: self.dram_to_va,
        }
        for va in callbacks[:3]:
            hooks[va-1] = lambda *_: 0
        for name, fn in hooks.items():
            addr = self.s[name] if isinstance(name, str) else name
            u.hook_add(UC_HOOK_CODE, self.intercept, fn, addr, addr)
        self.stock_pages = set()
        # Upstream plugins validate stock-firmware instruction fingerprints
        # before installing optional hooks. Retail code is not loaded here:
        # reads of its low VA window see zero, so those optional hooks stay
        # off. Instruction fetches or writes never use this fallback.
        if plugins:
            u.hook_add(UC_HOOK_MEM_READ_UNMAPPED, self.stock_read, None, 0x00130000, 0x09FFFFFF)

    def stock_read(self, u, access, address, size, value, ctx):
        page = address & ~0xFFF
        if page < 0x00130000 or page > 0x09FFF000:
            return False
        if page not in self.stock_pages:
            self.stock_pages.add(page)
            u.mem_map(page, 0x1000)
        return True

    def bytes(self, p, n):
        return bytes(self.u.mem_read(p, n))

    def word(self, p):
        return int.from_bytes(self.bytes(p, 4), "little")

    def write32(self, p, *words):
        self.u.mem_write(p, struct.pack(f"<{len(words)}I", *words))

    def string(self, p):
        if not p:
            return ""
        value = bytearray()
        while len(value) < 256:
            ch = self.bytes(p + len(value), 1)
            if not ch[0]:
                return value.decode()
            value.extend(ch)
        raise ValueError(f"unterminated string at {p:#x}")

    def clock(self, ms, ticks=None):
        self.ms, self.ui = ms & 0xffffffff, (ms // 13 if ticks is None else ticks) & 0xffffffff
        self.write32(RT, self.ms)
        self.write32(UI, self.ui)

    def intercept(self, u, address, size, fn):
        rc = fn(*(u.reg_read(reg) for reg in REG))
        u.reg_write(REG[0], rc & 0xffffffff)
        u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

    def install(self, site, target, ident, orig):
        if orig:
            self.write32(orig, 0)
        if ident:
            self.write32(ident, 0)
        return 0

    def sha(self, p, n, dst, _):
        self.u.mem_write(dst, hashlib.sha256(self.bytes(p, n)).digest())
        return 0

    def dram_alloc(self, size, tag, flags, *_):
        """Model the stock handle allocator's tag=1 Pool 3 / Pool 1 paths.

        The stock allocator rounds the request up to 128 bytes. Its pool
        selector maps flags 0x0400 to cached Pool 3 and 0x0800 to uncached
        Pool 1 (with Pool 2 fallback on exhaustion; both pools are nearly
        empty here). flags=0 also starts in uncached Pool 1 per s1_heap.c.
        Only the mapped prefix of each large pool is modelled.
        """
        if tag != 1:
            raise ValueError(f"unmodelled stock DRAM tag {tag:#x} (Core 2.5 callers use 1)")
        if flags not in DRAM_FLAGS:
            raise ValueError(f"unmodelled stock DRAM flags {flags:#x}")
        span = (size + (DRAM_ALIGN - 1)) & ~(DRAM_ALIGN - 1)
        if span == 0 or span > DRAM_WINDOW:
            return 0xFFFFFFFF
        name = DRAM_FLAGS[flags]
        dma_base, va_base, pool_size = DRAM_POOLS[name]
        limit = min(pool_size, DRAM_WINDOW)
        pool = self.dram_pools[name]
        offset = None
        pool["free"].sort()
        for i, (start, length) in enumerate(pool["free"]):
            if length >= span:
                offset = start
                rest = length - span
                if rest:
                    pool["free"][i] = (start + span, rest)
                else:
                    pool["free"].pop(i)
                break
        if offset is None:
            offset = pool["next"]
            if offset + span > limit:
                return 0xFFFFFFFF
            pool["next"] += span
        if self.dram_next >= 4096:
            raise ValueError("too many live stock DRAM handles")
        self.dram_next += 1
        handle = 0x1000 + self.dram_next
        va = va_base + offset
        self.u.mem_write(va, b"\0" * span)
        self.dram[handle] = {"pool": name, "offset": offset, "dma": dma_base + offset,
                             "va": va, "size": span, "requested": size, "tag": tag,
                             "flags": flags}
        return handle

    def dram_free(self, handle, *_):
        if handle not in self.dram:
            raise ValueError(f"stock DRAM free of unknown handle {handle:#x}")
        rec = self.dram.pop(handle)
        spans = self.dram_pools[rec["pool"]]["free"]
        spans.append((rec["offset"], rec["size"]))
        spans.sort()
        merged = []
        for start, length in spans:
            if merged and merged[-1][0] + merged[-1][1] == start:
                merged[-1] = (merged[-1][0], merged[-1][1] + length)
            else:
                merged.append((start, length))
        spans[:] = merged
        return 0

    def dram_get_addr(self, handle, *_):
        if handle not in self.dram:
            raise ValueError(f"stock DRAM get_addr of unknown handle {handle:#x}")
        return self.dram[handle]["dma"]

    def dram_get_size(self, handle, *_):
        if handle not in self.dram:
            raise ValueError(f"stock DRAM get_size of unknown handle {handle:#x}")
        return self.dram[handle]["size"]

    def dram_to_va(self, dma, *_):
        """The verified MC892 MMU window table (s1_photo.c, 0x00D18358)."""
        dma &= 0xFFFFFFFF
        if 0x82000000 <= dma < 0x96100000:
            return dma - 0x80000000  # cached Bank-0 alias
        if 0x96100000 <= dma < 0xF0000000:
            return dma - 0x80000000  # uncached Bank-0 alias
        if 0x02000000 <= dma < 0x80000000:
            return dma + 0x80000000  # uncached Bank-1 alias
        if dma >= 0xF0000000:
            return dma              # already-translated high uncached VA
        raise ValueError(f"DMA address outside the verified MMU windows: {dma:#x}")

    def open(self, h, p, disp, mode):
        path = self.string(p)
        self.operations.append(("open", path, disp, mode))
        if disp == 2 and mode == 0:
            if path not in self.fs:
                return -1
        elif disp == 1 and mode == 1:
            self.fs[path] = b""
        else:
            raise ValueError((path, disp, mode))
        assert h not in self.handles
        self.handles[h] = (path, 0, mode)
        return 0

    def read_file(self, h, p, n, _):
        path, pos, mode = self.handles[h]
        assert mode == 0
        data = self.fs[path][pos:pos+n]
        self.u.mem_write(p, data)
        self.handles[h] = (path, pos+len(data), mode)
        return len(data)

    def write_file(self, h, p, n, _):
        path, pos, mode = self.handles[h]
        assert mode == 1 and pos == len(self.fs[path])
        self.fs[path] += self.bytes(p, n)
        self.handles[h] = (path, pos+n, mode)
        return n

    def close(self, h, *_):
        del self.handles[h]
        return 0

    def size(self, h, *_):
        self.u.reg_write(REG[1], 0)
        return len(self.fs[self.handles[h][0]])

    def call(self, function, *args):
        addr = self.s[function] if isinstance(function, str) else function
        u = self.u
        for reg, arg in zip(REG, (*args, 0, 0, 0, 0)):
            u.reg_write(reg, arg)
        u.reg_write(UC_ARM_REG_SP, STACK)
        u.reg_write(UC_ARM_REG_LR, RET | 1)
        try:
            u.emu_start(addr | 1, RET, count=20000000)
        except UcError as exc:
            raise RuntimeError(f"{function} PC={u.reg_read(UC_ARM_REG_PC):#x} "
                               f"LR={u.reg_read(UC_ARM_REG_LR):#x}: {exc}") from exc
        if u.reg_read(UC_ARM_REG_PC) != RET or u.reg_read(UC_ARM_REG_SP) != STACK:
            raise ValueError(f"{function}: runaway or stack imbalance")
        return u.reg_read(REG[0])

    def load(self):
        assert self.call("s1_core_main", ENV) == 0
        assert self.word(STATE) == 0x53433153
        assert not self.handles

    def packet(self, held, pressed=0, released=0, physical=True, check=False):
        pkt = struct.pack("<24I", held, pressed, 0, released, *([0]*20))
        self.u.mem_write(WORK, pkt)
        if "s1_key_process_packet_ex" in self.s:
            self.call("s1_key_process_packet_ex", WORK, self.ui, 1, int(physical))
        else:
            self.call("s1_key_process_packet", WORK, self.ui, 1)
        if check and pkt != self.bytes(WORK, len(pkt)):
            raise AssertionError("Shutter packet changed")

    def button(self, *masks):
        for k in masks:
            self.clock(self.ms+39)
            self.packet(k, k)
            self.clock(self.ms+39)
            self.packet(0, 0, k)

    def items(self):
        ptrs = WORK+0x1800
        n = self.call("s1_ui_get_active_items", ptrs, 32)
        return [self.word(ptrs + i*4) for i in range(n)]

    def labels(self):
        return [self.string(self.word(p+4)).split("|")[0] for p in self.items()]

    def main(self, name):
        self.call("s1_ui_open_menu")
        self.button(8)
        labels = self.labels()
        if name not in labels and "手动记录" in labels:
            page = "拍摄工具" if name in ("拍摄节奏","连拍配灯","手动降功率","连拍亮度","运行时版本") else "手动记录"
            self.button(*[8]*labels.index(page),16)
            labels = self.labels()
        self.button(*[8]*labels.index(name))
        assert self.call("s1_ui_get_active_cursor") == labels.index(name)

    def toast(self):
        return self.string(self.call("s1_ui_get_toast", 0)).split("|")[0]

    def tick(self, ms):
        self.clock(ms)
        self.call("hook_core_ui_heartbeat")

    def learn(self, half=0x100, full=0x200):
        self.main("快门校准")
        self.button(16, 16)
        for _ in range(2):
            self.clock(self.ms+180)
            self.packet(half, half, check=True)
            self.clock(self.ms+312)
            self.packet(half | full, full, check=True)
            self.clock(self.ms+130)
            self.packet(0, released=half | full, check=True)

    def photo(self, ms, *, est=0, w=6000, h=4000):
        self.clock(ms)
        pitch = (w + 127) & ~127
        packet = WORK+0x2000
        self.write32(packet, 0, 0x21000000, 0x23000000)
        self.write32(packet+0x20, w, h, pitch, pitch)
        self.write32(packet+0x44, 1, 1)
        self.write32(packet+0x74, 0xffffffff if est else 8*1024*1024)
        self.call("hook_cdu_jpeg_enc", packet)

    def value(self, label, subpage=False):
        ptr = self.items()[self.labels().index(label)]
        fn = self.word(ptr+12)  # S1UiItem.info.fmt_value / subpage.fmt_summary
        buf = WORK + 0x2400
        self.u.mem_write(buf, b"\x7f"*96)
        self.call(fn, buf, 64)
        assert self.bytes(buf+64, 32) == b"\x7f"*32
        return self.string(buf)

    def go(self, page):
        self.main(page)
        self.button(16)

    def record(self):
        self.main("开始或停止记录")
        self.button(16)

    def export(self):
        self.main("导出到卡")
        self.button(16, 16)
        self.tick(self.ms+80)
        return self.fs[CAM+self.toast()]

    def set_y(self, sample):
        for y in range(25, 40, 2):
            for x in range(25, 40, 2):
                va = 0xa1000000 + (4000*y//64)*6016 + (6000*x//64)
                self.u.mem_write(va, bytes([sample]))

    def burst(self, deltas, levels):
        self.main("测试标签")
        self.button(16, 8, 16)  # advance one tag (unset -> A -> B)
        self.record()
        assert self.toast() == "记录中"
        self.clock(self.ms+170)
        self.packet(0x100, 0x100, check=True)
        self.clock(self.ms+260)
        self.packet(0x300, 0x200, check=True)
        t = self.ms
        self.photo(t+54, est=1)
        for d, level in zip(deltas, levels):
            self.set_y(level)
            self.photo(t+d)
        self.clock(self.ms+169)
        self.packet(0, released=0x300, check=True)
        self.record()
        self.go("记录回看")

    def observe(self):
        self.go("快门校准")
        self.button(8,8,8,8,16,16)
        assert self.value("首变区间 TK")=="ON"

    @property
    def log(self):
        return self.string(STATE + 76 + 16*28 + 16*36 + 4)


class TestArm(unittest.TestCase):
    def test_load(self):
        c = Core()
        c.load()
        self.assertEqual((c.word(STATE+20), c.word(STATE+24)), (1, 0), c.log)
        img = parse(c.blob, flash=True)
        self.assertEqual(c.bytes(BASE, len(img.data)), img.data)
        self.assertEqual(c.bytes(BASE+len(img.data)+img.bss, 16), b"\xAD"*16)
        self.assertEqual(c.word(c.s["s_active_count"]), 0)

    def test_stock_dram_pools_alignment_and_reuse(self):
        # s1_heap.c: flags 0x0400 -> Pool 3 cached. s1_kv/LUT/BACKUP:
        # flags 0x0800 -> Pool 1 uncached. Requests are rounded to 128 B.
        c = Core()
        h_cached = c.dram_alloc(0x1234, 1, 0x0400)
        self.assertEqual(c.dram_get_size(h_cached), 0x1280)
        self.assertEqual(c.dram_get_addr(h_cached), 0x86100000)
        self.assertEqual(c.dram_to_va(0x86100000), 0x06100000)
        self.assertEqual(c.dram[h_cached]["va"], 0x06100000)
        h_uc = c.dram_alloc(0x1234, 1, 0x0800)
        self.assertEqual(c.dram_get_size(h_uc), 0x1280)
        self.assertEqual(c.dram_get_addr(h_uc), 0x96100000)
        self.assertEqual(c.dram_to_va(0x96100000), 0x16100000)
        self.assertEqual(c.dram[h_uc]["va"], 0x16100000)
        h_next = c.dram_alloc(0x4000, 1, 0x0800)
        self.assertEqual(c.dram_get_addr(h_next), 0x96101280)
        self.assertEqual(c.dram_get_size(h_next), 0x4000)
        # The whole MMU table, not just addresses owned by live handles.
        self.assertEqual(c.dram_to_va(0x50000000), 0xD0000000)
        self.assertEqual(c.dram_to_va(0x82000000), 0x02000000)
        self.assertEqual(c.dram_to_va(0x960FFFFF), 0x160FFFFF)
        self.assertEqual(c.dram_to_va(0xEFFFFFFF), 0x6FFFFFFF)
        self.assertEqual(c.dram_to_va(0xF8000000), 0xF8000000)
        for bad in (0, 0x01FFFFFF, 0x80000000, 0x81FFFFFF):
            with self.assertRaises(ValueError):
                c.dram_to_va(bad)
        with self.assertRaises(ValueError):
            c.dram_alloc(128, 1, 0x2000)
        with self.assertRaises(ValueError):
            c.dram_alloc(128, 5, 0x0800)
        # Free is handle checked, reclaims and coalesces; allocation reuses it.
        c.dram_free(h_uc)
        self.assertNotIn(h_uc, c.dram)
        with self.assertRaises(ValueError):
            c.dram_free(h_uc)
        h_reuse = c.dram_alloc(0x1000, 1, 0x0800)
        self.assertEqual(c.dram_get_addr(h_reuse), 0x96100000)
        c.dram_free(h_reuse)
        c.dram_free(h_next)
        h_merged = c.dram_alloc(0x5000, 1, 0x0800)
        self.assertEqual(c.dram_get_addr(h_merged), 0x96100000)
        self.assertEqual(c.dram_get_size(h_merged), 0x5000)
        # flags=0 starts in uncached Pool 1 per the stock selector comment.
        c.dram_free(h_merged)
        h_default = c.dram_alloc(0x80, 1, 0)
        self.assertEqual(c.dram_get_addr(h_default), 0x96100000)
        self.assertEqual(c.dram_to_va(0x96100000), 0x16100000)

    def test_first_boot_profiles_without_backup_sentinel(self):
        for wifi in (False, True):
            with self.subTest(wifi=wifi):
                plugins = {"REMOTE.S1P": (OUT / "upstream/REMOTE.S1P").read_bytes()} if wifi else {}
                listing = (b"REMOTE.S1P\r\n" if wifi else b"") + b"FLASH.S1P\r\n"
                c = Core(listing=listing, plugins=plugins)
                before = c.fs.copy()
                c.load()
                self.assertEqual((c.word(STATE+20), c.word(STATE+24)), (1 + wifi, 0), c.log)
                self.assertEqual(c.string(c.call("s1_ui_get_tab_title", int(wifi))), "FLASH")
                self.assertEqual(c.fs, before)
                self.assertFalse(any("S1_BAK.BIN" in op[1] for op in c.operations))
                c.call("s1_deinit_run_all", 0)
                self.assertFalse(c.handles)

    def test_real_core25_five_upstream_plus_flash(self):
        names = ("LUT.S1P", "UNLOCK.S1P", "TOOLS.S1P", "REMOTE.S1P", "BACKUP.S1P")
        built = {name: (OUT / "upstream" / name).read_bytes() for name in names}
        listing = b"# v2.5 default five + FLASH\r\n" + "".join(n+"\r\n" for n in names).encode()
        listing += b"FLASH.S1P\r\n"
        c = Core(listing=listing, plugins=built)
        # BACKUP only registers its tab at boot when S1_BAK.BIN already exists;
        # otherwise it performs a 512 KiB stock-EEPROM/RTOS-crypto export.
        c.fs[CAM + "S1_BAK.BIN"] = b""
        c.load()
        self.assertEqual((c.word(STATE+20), c.word(STATE+24)), (6, 0), c.log)
        handles = sorted((r["flags"], r["size"], r["dma"], r["va"])
                         for r in c.dram.values())
        self.assertEqual(handles, [
            (0x0400, 2 * 1024 * 1024, 0x86100000, 0x06100000),
            (0x0800, 8 * 1024, 0x96100000, 0x16100000),
            (0x0800, 16 * 1024, 0x96102000, 0x16102000),
        ])
        self.assertNotIn("SLOT_BUSY", c.log)
        titles = [c.string(c.call("s1_ui_get_tab_title", i)) for i in range(6)]
        self.assertEqual(titles[5], "FLASH")
        self.assertTrue(all(titles[:5]) and len(set(titles)) == 6, titles)
        for name in names:
            img = parse(built[name])
            self.assertEqual(img.slot, names.index(name))
            self.assertIn(name, c.log.splitlines())
        self.assertFalse(c.handles)
        self.assertEqual(c.word(c.s["s_active_count"]), 0)
        c.call("s1_deinit_run_all", 0)
        self.assertEqual(c.word(c.s["s_active_count"]), 0)
        self.assertFalse(c.handles)


    def test_menu_and_shutter(self):
        c = Core()
        c.load()
        self.assertEqual(c.string(c.call("s1_ui_get_tab_title", 0)), "FLASH")
        c.learn()
        self.assertEqual(c.toast(), "快门校准完成")
        c.main("开始或停止记录")
        c.button(16)
        self.assertEqual(c.toast(), "记录中")
        self.assertEqual(c.word(c.s["s_active_count"]), 1)
        start = c.ms
        c.clock(start+130)
        c.packet(0x100, 0x100, check=True)
        c.clock(start+320)
        c.packet(0x300, 0x200, check=True)
        c.photo(start+380, est=1)
        c.photo(start+440)
        c.photo(start+627)
        c.photo(start+819)
        c.clock(start+900)
        c.packet(0, released=0x300, check=True)
        c.main("开始或停止记录")
        c.button(16)
        self.assertIn("已停止，可回看", c.toast())
        self.assertEqual(c.word(c.s["s_active_count"]), 0)
        c.main("导出到卡")
        c.button(16)
        self.assertFalse(any(p.endswith(".SFT") for p in c.fs))
        c.button(16)
        c.tick(c.ms+80)
        log, = [p for p in c.fs if p.endswith(".SFT")]
        self.assertEqual(CAM+c.toast(), log)
        data = c.fs[log]
        self.assertEqual(zlib.crc32(data[:-4]), int.from_bytes(data[-4:], "little"))
        header = struct.unpack_from("<18I", data)
        self.assertEqual(header[6], 1)
        self.assertEqual(header[12:15], (8, 0, 0))
        self.assertFalse(c.handles)


    def auto_switch(self, c):
        c.main("自动闪光采集并存卡")
        c.button(16)

    def test_auto_sessions(self):
        c = Core()
        c.load()
        self.auto_switch(c)
        self.assertIn("自动采集已开", c.toast())
        files = lambda: [v for k,v in c.fs.items() if k.endswith(".SFT")]
        c.tick(c.ms+6000)
        c.photo(c.ms+80,est=1)
        c.tick(c.ms+50)
        c.tick(c.ms+5100)
        self.assertFalse(files())
        c.photo(c.ms+200)
        c.tick(c.ms+50)
        c.photo(c.ms+4400)
        c.tick(c.ms+900)
        c.tick(c.ms+4800)
        self.assertFalse(files())
        c.tick(c.ms+300)
        self.assertEqual(len(files()), 1)
        self.assertEqual(struct.unpack_from("<I",files()[0],48)[0], 2)
        self.assertEqual(c.word(c.s["s_active_count"]),1)
        c.photo(c.ms+100)
        c.tick(c.ms+80)
        c.tick(c.ms+5100)
        self.assertEqual(len(files()),2)
        for data in files():
            self.assertEqual(zlib.crc32(data[:-4]),int.from_bytes(data[-4:],"little"))
        self.auto_switch(c)
        c.tick(c.ms+80)
        self.assertEqual(c.word(c.s["s_active_count"]),0)
        c.photo(c.ms+100)
        c.tick(c.ms+5100)
        self.assertEqual(len(files()),2)
        self.assertFalse(c.handles)

    def test_auto_hold_stop_failure(self):
        c = Core()
        c.load()
        self.auto_switch(c)
        c.packet(0x100,0x100,check=True)
        c.photo(c.ms+50)
        c.tick(c.ms+80)
        c.tick(c.ms+5100)
        self.assertFalse(any(k.endswith(".SFT") for k in c.fs))
        c.packet(0,released=0x100,check=True)
        c.tick(c.ms+80)
        self.auto_switch(c)
        self.assertFalse(any(k.endswith(".SFT") for k in c.fs))
        c.tick(c.ms+100)
        self.assertEqual(sum(k.endswith(".SFT") for k in c.fs),1)
        self.auto_switch(c)
        c.photo(c.ms+50)
        c.tick(c.ms+80)
        write = c.write_file
        c.write_file = lambda *_:0
        c.tick(c.ms+5100)
        self.assertIn("写入失败",c.toast())
        self.assertEqual(c.word(c.s["s_active_count"]),0)
        c.write_file = write
        self.auto_switch(c)
        self.assertIn("已关",c.toast())
        c.tick(c.ms+80)
        self.auto_switch(c)
        self.assertIn("请先导出",c.toast())
        self.assertEqual(c.export()[:4],b"SFT1")
        self.assertFalse(c.handles)

    def test_auto_reboot(self):
        def reboot(fs):
            c = Core()
            c.fs.update(fs)
            c.load()
            c.tick(c.ms+80)
            return c
        c = reboot({})
        original = c.fs.copy()
        c.main("自动闪光采集并存卡")
        c.packet(16,16,physical=False)
        c.packet(0,released=16,physical=False)
        c.tick(c.ms+80)
        self.assertEqual(c.fs,original)
        self.assertEqual(c.word(c.s["s_active_count"]),0)
        self.auto_switch(c)
        c.tick(c.ms+80)
        changed = set(c.fs)-set(original)
        self.assertEqual(len(changed),1)
        c = reboot(c.fs)
        self.assertEqual(c.word(c.s["s_active_count"]),1)
        before = c.operations.copy()
        for _ in range(600):
            c.tick(c.ms+100)
        self.assertEqual(c.operations,before)
        c.photo(c.ms+40)
        c.tick(c.ms+80)
        c.tick(c.ms+5100)
        self.assertEqual(sum(k.endswith(".SFT") for k in c.fs),1)
        self.assertNotIn(".SFT",c.toast())
        self.auto_switch(c)
        c.tick(c.ms+80)
        self.assertEqual(reboot(c.fs).word(c.s["s_active_count"]),0)
        for key in set(c.fs)-set(original):
            if not key.endswith(".SFT"):
                after = reboot({**c.fs,key:b"corrupt"})
                self.assertEqual(after.word(after.s["s_active_count"]),0)

    def test_auto_preference_failure(self):
        c = Core()
        c.load()
        c.write_file = lambda *_:0
        self.auto_switch(c)
        c.tick(c.ms+80)
        self.assertIn("设置写入失败",c.toast())
        self.assertEqual(c.word(c.s["s_active_count"]),0)
        before = c.operations.copy()
        c.tick(c.ms+5100)
        self.assertEqual(c.operations,before)

    def test_isolated_card_preference(self):
        marker = CAM+"FLAUTO.CFG"
        def boot(data):
            c = Core()
            c.fs.update(data)
            c.load()
            c.tick(c.ms+80)
            return c
        c = boot({})
        self.auto_switch(c)
        c.tick(c.ms+80)
        on = c.fs[marker]
        self.assertEqual(len(on),16)
        self.assertFalse(any("S1_UD_" in op[1] and op[3] for op in c.operations if op[0]=="open"))
        for bad in (b"",on[:-1],on+b"x",b"X"+on[1:],b"other user's file"):
            c = boot({marker:bad})
            self.assertEqual(c.word(c.s["s_active_count"]),0)
            self.auto_switch(c)
            c.tick(c.ms+80)
            self.assertEqual(c.fs[marker],bad)
            self.assertEqual(c.word(c.s["s_active_count"]),0)
            self.assertFalse(c.handles)

    def test_preference_silent_damage_and_retry(self):
        marker = CAM+"FLAUTO.CFG"
        for mode in ("silent","denied","lost","close"):
            c = Core()
            c.load()
            self.auto_switch(c)
            c.tick(c.ms+80)
            original=c.fs.copy()
            old_open,old_write,old_close=c.open,c.write_file,c.close
            def opener(h,p,disp,access):
                if mode=="denied" and access==1:
                    return -1
                return old_open(h,p,disp,access)
            def writer(*args):
                n=old_write(*args)
                if mode=="silent":
                    c.fs[marker]=c.fs[marker][:-1]+b"!"
                if mode=="lost":
                    c.fs[marker]=original[marker]
                return n
            def closer(h,*args):
                writing=c.handles[h][2]==1
                rc=old_close(h,*args)
                return -1 if mode=="close" and writing else rc
            c.open,c.write_file,c.close=opener,writer,closer
            self.auto_switch(c)
            c.tick(c.ms+80)
            self.assertIn("关闭未保存",c.toast(),mode)
            self.assertEqual(c.word(c.s["s_active_count"]),0)
            self.assertFalse(c.handles)
            self.assertFalse(any("S1_UD_" in op[1] and op[3] for op in c.operations if op[0]=="open"))
            c.open,c.write_file,c.close=old_open,old_write,old_close
            if mode!="silent":
                self.auto_switch(c)  # retry OFF, never reactivate
                c.tick(c.ms+80)
                self.assertEqual(c.word(c.s["s_active_count"]),0)
            after=Core()
            after.fs.update(c.fs)
            after.load()
            after.tick(after.ms+80)
            self.assertEqual(after.word(after.s["s_active_count"]),0,mode)

    def test_log_collision_exhaustion(self):
        c=Core()
        c.load()
        self.auto_switch(c)
        c.tick(c.ms+80)
        c.photo(c.ms+100)
        c.tick(c.ms+80)
        c.tick(c.ms+5200)
        first=next(n for n in c.fs if n.endswith(".SFT"))
        seed=int(first[-10:-4],16)
        occupied={CAM+"FL%06X.SFT"%((seed+i)&0xffffff):b"old log" for i in range(16)}
        c=Core()
        c.fs.update(occupied)
        c.load()
        self.auto_switch(c)
        c.tick(c.ms+80)
        c.photo(c.ms+100)
        c.tick(c.ms+80)
        c.tick(c.ms+5200)
        self.assertIn("文件名冲突",c.toast())
        self.assertEqual({n:b for n,b in c.fs.items() if n.endswith(".SFT")},occupied)
        self.assertFalse(c.handles)

    def test_auto_capacity(self):
        c = Core()
        c.load()
        self.auto_switch(c)
        for _ in range(513):
            c.photo(c.ms+100)
        c.tick(c.ms+60)
        c.photo(c.ms+4500)
        c.tick(c.ms+800)
        self.assertFalse(any(k.endswith(".SFT") for k in c.fs))
        c.tick(c.ms+5100)
        data, = [b for k,b in c.fs.items() if k.endswith(".SFT")]
        self.assertEqual(len(data), 16468)
        self.assertTrue(struct.unpack_from("<I",data,52)[0] & 1)
        self.assertEqual(c.word(c.s["s_active_count"]),1)
        self.assertFalse(c.handles)

    def test_auto_guardrails(self):
        c = Core()
        c.load()
        c.photo(c.ms+80)
        c.tick(c.ms+5100)
        self.assertFalse(any(k.endswith(".SFT") for k in c.fs))
        c.record()
        self.auto_switch(c)
        self.assertIn("先停录",c.toast())
        c.photo(c.ms+100)
        c.tick(c.ms+80)
        c.tick(c.ms+5100)
        self.assertFalse(any(k.endswith(".SFT") for k in c.fs))
        c.record()
        c.export()
        self.auto_switch(c)
        c.record()
        self.assertIn("请先关闭自动采集", c.toast())
        c.photo(c.ms+50)
        c.tick(c.ms+80)
        c.tick(c.ms+60000)  # suspend gap is not quiet time
        self.assertEqual(sum(k.endswith(".SFT") for k in c.fs),1)
        c.call("s1_deinit_run_all",0)
        c.tick(c.ms+5100)
        self.assertEqual(sum(k.endswith(".SFT") for k in c.fs),1)
        self.assertFalse(c.handles)

    def test_stop_save_shortcut(self):
        c = Core()
        c.load()
        c.learn()
        c.record()
        c.photo(c.ms+150)
        # HALF itself dismisses the UI. Exercise the handler while the
        # physical key is still held, then test a normal menu selection.
        c.packet(0x100, 0x100, check=True)
        self.assertEqual(c.call(c.f["fl_action_stop_save"], 0), 0xffffffff)
        self.assertEqual(c.toast(), "请先松开快门")
        c.tick(c.ms+80)
        self.assertFalse(any(n.endswith(".SFT") for n in c.fs))
        c.packet(0, released=0x100, check=True)
        c.main("停止并存卡")
        c.button(16)
        self.assertFalse(any(n.endswith(".SFT") for n in c.fs))
        c.tick(c.ms+80)
        name, = [n for n in c.fs if n.endswith(".SFT")]
        data = c.fs[name]
        self.assertEqual(data[:4], b"SFT1")
        self.assertEqual(zlib.crc32(data[:-4]), int.from_bytes(data[-4:], "little"))
        before = c.fs.copy()
        c.main("停止并存卡")
        c.button(16)
        c.tick(c.ms+80)
        self.assertEqual(c.fs, before)
        self.assertFalse(c.handles)

    def test_brightness(self):
        c = Core()
        c.load()
        c.go("连拍亮度")
        c.button(16)
        c.record()
        c.button(128)
        first = c.ms
        for j, sample in enumerate((142, 126, 58)):
            c.set_y(sample)
            c.photo(first + 300*j + 220)
        c.record()
        c.go("连拍亮度")
        self.assertEqual(c.value("上次前三张 Y"), "142 / 126 / 58")
        self.assertEqual(c.value("后两张相对首张"), "-16 / -84")
        self.assertEqual(c.value("采样检查"), "OK")
        data = c.export()
        self.assertEqual(len(data), 80+3*32+4)
        for i, sample in enumerate((142, 126, 58)):
            self.assertEqual(struct.unpack_from("<I", data, 80+i*32+24)[0], (1 << 24) | sample)
        self.assertEqual(c.word(c.s["s_active_count"]), 0)

    def test_key_cue(self):
        c = Core()
        c.load()
        c.learn(0x200, 0x800)
        self.assertEqual(c.toast(), "快门校准完成")
        c.go("拍摄节奏")
        c.button(8, 2, 4, 16)
        self.assertIn("仅计时", c.toast())
        self.assertEqual(c.word(c.s["s_active_count"]), 0)
        c.button(128, 128)
        start = c.ms + 1200
        c.clock(start-130)
        c.packet(0x200, 0x200, check=True)
        c.clock(start)
        c.packet(0xA00, 0x800, check=True)
        c.clock(start+100)
        c.packet(0, released=0xA00, check=True)
        c.tick(start+750)
        self.assertNotIn("间隔已到", c.toast())
        c.tick(start+810)
        self.assertIn("间隔已到", c.toast())
        c.tick(start+2000)
        self.assertEqual(c.toast(), "")
        c.packet(0x800, 0x800, physical=False)
        c.tick(start+2840)
        self.assertEqual(c.toast(), "")
        # A movie key alone is not a two-stage shutter.
        c.packet(0x800, 0x800, check=True)
        c.tick(start+3680)
        self.assertEqual(c.toast(), "")
        c.packet(0,released=0x800,check=True)

    def test_calculator(self):
        c = Core()
        c.load()
        c.go("手动降功率")
        self.assertEqual(c.value("等效闪光亮度"), "1/32  ISO 200")
        self.assertEqual(c.value("单次能量比例"), "1/2")
        c.button(8, 8, 2, 2)
        self.assertEqual(c.value("等效闪光亮度"), "1/128  ISO 800")
        self.assertEqual(c.value("环境光亮度增量"), "+3 EV")


    def test_watch(self):
        c = Core()
        c.load()
        c.go("拍摄节奏")
        c.button(8, 8, 8, 16)
        self.assertEqual(c.value("手测次数"), "0 / 3")
        c.button(8)
        for delay in (610, 740, 690):
            c.button(16)
            c.clock(c.ms+delay-78)
            c.button(16)
        self.assertEqual(c.value("各次约 ms"), "610 / 740 / 690")
        self.assertEqual(c.value("最慢加一成取整"), "850 ms")
        c.button(8, 8, 8, 8, 16, 16)
        self.assertEqual(c.toast(), "已更新自定间隔")
        c.button(128, 128)
        self.assertEqual(c.value("拍摄节奏"), "OFF")
        c.go("拍摄节奏")
        c.button(16, 128)
        self.assertEqual(c.value("拍摄节奏"), "JPEG 850 ms")

    def test_save_retry_and_shutdown(self):
        c = Core()
        c.load()
        c.record()
        c.photo(c.ms+150)
        c.record()
        c.main("导出到卡")
        save_write = c.write_file
        c.write_file = lambda *_: 0
        c.button(16, 16)
        self.assertNotIn(".SFT", ",".join(c.fs))
        c.tick(c.ms+80)
        self.assertIn("写入失败", c.toast())
        c.record()
        self.assertIn("请先导出", c.toast())
        c.write_file = save_write
        data = c.export()
        self.assertGreater(len(data), 100)
        self.assertEqual(sum(n.endswith(".SFT") for n in c.fs), 2)
        self.assertFalse(c.handles)
        c.record()
        self.assertEqual(c.word(c.s["s_active_count"]), 1)
        c.call("s1_deinit_run_all", 1)
        self.assertEqual(c.word(c.s["s_active_count"]), 0)
        c.tick(c.ms+800)
        self.assertFalse(c.handles)

    def test_corrupt_and_conflicting_plugins(self):
        blob = (OUT / "FLASH.S1P").read_bytes()
        for broken in [blob[:63], blob[:-1], blob[:33]+bytes([blob[33]^1])+blob[34:],
                       blob[:-1]+bytes([blob[-1]^1])]:
            c = Core(broken)
            c.load()
            self.assertEqual((c.word(STATE+20), c.word(STATE+24)), (0, 1), c.log)
            self.assertEqual(c.word(c.s["s_active_count"]), 0)
        c = Core(listing=b"FLASH.S1P\nFLASH.S1P\n")
        c.load()
        self.assertEqual((c.word(STATE+20), c.word(STATE+24)), (1, 1), c.log)
        self.assertIn("SLOT_BUSY", c.log)


    def test_paired_menu(self):
        c = Core()
        c.load()
        c.learn()
        c.go("连拍亮度")
        c.button(16)
        c.burst([132, 317, 507], [58, 56, 60])
        self.assertEqual(c.value("主图候选 / 预遍 / 小图"), "3 / 1 / 0")
        self.assertEqual(c.value("全按至 JPEG  TK"), "132")
        self.assertEqual(c.value("JPEG 间隔  TK"), "185 / 190")
        self.assertEqual(c.value("最近 B-A  TK"), "--")
        a = c.export()
        c.burst([155, 370, 557], [159, 153, 72])
        self.assertEqual(c.value("标签与尺寸"), "B  6000x4000")
        self.assertEqual(c.value("最近 B-A  TK"), "+23 +30 -3")
        b = c.export()
        self.assertNotEqual(a, b)
        self.assertFalse(c.handles)
        (OUT / "simulated-A.SFT").write_bytes(a)
        (OUT / "simulated-B.SFT").write_bytes(b)

    def test_jpeg_cue_rearm(self):
        c = Core()
        c.load()
        c.go("拍摄节奏")
        c.button(16, 128, 128)
        start = c.ms+2000
        c.photo(start)
        c.photo(start+500)
        c.tick(start+801)
        self.assertEqual(c.toast(), "")
        c.photo(start+1030, est=1)
        c.tick(start+1310)
        self.assertIn("间隔已到", c.toast())
        c.tick(start+2500)
        self.assertEqual(c.toast(), "")
        c.photo(start+3000)
        c.tick(start+7500)
        self.assertEqual(c.toast(), "")
        c.go("拍摄节奏")
        self.assertEqual(c.value("定时状态"), "CLOCK?")


    def test_capacity_and_short_dma(self):
        c = Core()
        c.load()
        c.record()
        c.button(128)
        start = c.ms
        for i in range(513):
            c.photo(start+20+120*i)
        c.tick(c.ms+160)
        self.assertEqual(c.word(c.s["s_active_count"]),0)
        self.assertEqual(c.word(c.s["s_bakes_run"]),0)
        c.go("记录回看")
        self.assertEqual(c.value("记录检查"),"FULL")
        self.assertEqual(c.value("JPEG 间隔  TK"),"-- / --")
        self.assertEqual(c.value("主图候选 / 预遍 / 小图"),"512 / 0 / 0")
        writes,reads = [],[]
        wr,rd = c.write_file,c.read_file
        def partial_write(h,p,n,x):
            self.assertEqual(p%64,0)
            writes.append(n)
            return wr(h,p,min(1319,n),x)
        def partial_read(h,p,n,x):
            self.assertEqual(p%64,0)
            reads.append(n)
            return rd(h,p,min(701,n),x)
        c.write_file,c.read_file = partial_write,partial_read
        data=c.export()
        self.assertEqual(len(data),16468)
        self.assertEqual(struct.unpack_from("<3I",data,48),(512,1,1))
        self.assertEqual(zlib.crc32(data[:-4]),int.from_bytes(data[-4:],"little"))
        self.assertEqual(max(writes),2048)
        self.assertEqual(max(reads),2048)
        self.assertGreater(len(writes),9)
        self.assertGreater(len(reads),len(writes))
        self.assertFalse(c.handles)
        self.assertEqual(c.bytes(BASE+parse(c.blob).bss+len(c.blob)-64,16),b"\xad"*16)

    def test_io_errors(self):
        for case in ("open","close","size","read","corrupt"):
            with self.subTest(case=case):
                c = Core()
                c.load()
                c.record()
                c.photo(c.ms+345)
                c.record()
                c.main("导出到卡")
                c.button(16,16)
                op,cl,rd,sz=c.open,c.close,c.read_file,c.size
                if case=="open":
                    c.open=lambda h,p,d,m: -1 if d==1 else op(h,p,d,m)
                elif case=="close":
                    def bad_close(*args):
                        cl(*args)
                        return -1
                    c.close=bad_close
                elif case=="size":
                    c.size=lambda *args: sz(*args)+1
                elif case=="read":
                    c.read_file=lambda *_: 0
                else:
                    def corrupt(h,p,n,x):
                        r=rd(h,p,n,x)
                        c.u.mem_write(p,b"\x00")
                        return r
                    c.read_file=corrupt
                c.tick(c.ms+80)
                self.assertIn("失败",c.toast())
                self.assertFalse(c.handles)
                prev={k:v for k,v in c.fs.items() if k.endswith(".SFT")}
                c.open,c.close,c.read_file,c.size=op,cl,rd,sz
                c.record()
                self.assertIn("请先导出",c.toast())
                data=c.export()
                self.assertEqual(len(data),116)
                self.assertEqual(zlib.crc32(data[:-4]),int.from_bytes(data[-4:],"little"))
                self.assertFalse(c.handles)
                for path,content in prev.items():
                    self.assertEqual(c.fs[path],content)
                    self.assertNotEqual(CAM+c.toast(),path)

    def test_abi_floor_and_rollback(self):
        for name in ("s1_deinit_register","s1_key_register","s1_sched_add_timer",
                     "s1_photo_register","s1_ui_register_plugin"):
            with self.subTest(service=name):
                c = Core()
                va=c.s[name]
                def block_plugin(u,address,size,fn):
                    lr=u.reg_read(UC_ARM_REG_LR)
                    if BASE<=lr<BASE+SLOT:
                        u.reg_write(REG[0],0xffffffff)
                        u.reg_write(UC_ARM_REG_PC,lr)
                c.u.hook_add(UC_HOOK_CODE,block_plugin,None,va,va)
                c.load()
                self.assertEqual((c.word(STATE+20),c.word(STATE+24)),(0,1),c.log)
                self.assertIn("PLUG_INIT_FAIL",c.log)
                self.assertEqual(c.word(c.s["s_active_count"]),0)
                self.assertEqual(c.bytes(c.s["s_slots"],1),b"\0")
                c.call("s1_deinit_run_all",1)
                c.tick(c.ms+150)
                self.assertFalse(c.handles)
        c=Core()
        c.load()
        api=c.s["g_sdk_api"]
        self.assertEqual(c.call(BASE,api),0xfffffffd)
        self.assertEqual(c.call(BASE,0),0xffffffff)
        c.write32(api,0x00020002)
        self.assertEqual(c.call(BASE,api),0xffffffff)
        c.write32(api,0x00040002,36)
        self.assertEqual(c.call(BASE,api),0xffffffff)


    def test_readonly_mailbox(self):
        from unicorn import UC_HOOK_MEM_WRITE, UC_HOOK_MEM_READ
        for scenario in ("edge", "missed", "af"):
            with self.subTest(scenario=scenario):
                c = Core()
                c.load()
                mailbox = 0x02bf516c
                c.u.mem_map(0x02bf5000,0x1000)
                c.u.mem_map(0x02906000,0x1000)
                c.u.mem_write(0x02906dcd, b"\x03")
                c.u.mem_write(0x02906dd1, b"\x01")
                c.write32(mailbox,3)
                accessed=[]
                def record(u,access,addr,length,val,ctx):
                    accessed.append((ctx,addr,length))
                for k,op in ((UC_HOOK_MEM_WRITE,"write"),(UC_HOOK_MEM_READ,"read")):
                    c.u.hook_add(k,record,op,0x02bf5000,0x02bf5fff)
                    c.u.hook_add(k,record,op,0x02906000,0x02906fff)
                c.observe()
                c.record()
                self.assertIn("校准",c.toast())
                c.learn()
                c.record()
                c.button(128)
                self.assertEqual(accessed,[])
                t=c.ms+300
                c.clock(t-200)
                c.packet(0x100,0x100,check=True)
                c.clock(t)
                c.packet(0x300,0x200,check=True)
                c.tick(t+13)
                c.tick(t+26)
                c.write32(mailbox,1)
                if scenario=="missed":
                    c.write32(mailbox,3)  # return between two polls
                c.tick(t+39)
                if scenario=="af":
                    c.u.mem_write(0x02906dcd,b"\x04")
                c.tick(t+52)
                c.u.mem_write(0x02906dcd,b"\x03")
                c.write32(mailbox,3)
                c.tick(t+65)
                for d in (112,317,522):
                    c.photo(t+d)
                c.clock(t+660)
                c.packet(0,released=0x300,check=True)
                c.tick(t+5001)
                n=len(accessed)
                c.tick(t+5100)
                self.assertEqual(n,len(accessed))
                c.record()
                c.go("记录回看")
                if scenario=="af":
                    self.assertEqual(c.value("记录检查"),"MODE")
                c.button(*([8]*6),16)
                self.assertEqual(c.value("对焦与驱动码"),"MF / D1")
                self.assertEqual(c.value("最长采样间隔 TK"),"13")
                self.assertEqual(c.value("读取与变化次数"),"6 / 0" if scenario=="missed" else "6 / 2")
                self.assertEqual(c.value("首变区间 TK"),
                                 {"edge":"26..39","missed":"NO CHANGE","af":"--"}[scenario])
                data=c.export()
                (OUT / f"probe-{scenario}.SFT").write_bytes(data)
                self.assertEqual(sum(addr==mailbox for _,addr,_ in accessed),6)
                self.assertTrue(all(op=="read" for op,_,_ in accessed))
                self.assertEqual(c.word(mailbox),3)


    def test_measured_power_plan(self):
        c=Core()
        c.load()
        c.go("连拍配灯")
        self.assertEqual(c.value("目标间隔上限"),"200 ms")
        self.assertEqual(c.value("试拍功率及 ISO"),"NEED TEST")
        c.button(1,1,1,1,1)
        self.assertEqual(c.value("目标间隔上限"),"400 ms")
        c.button(8,8,8,16,8)
        for d in (610,740,690):
            c.button(16)
            c.clock(c.ms+d-78)
            c.button(16)
        c.button(128)
        self.assertEqual(c.value("试拍功率及 ISO"),"TOO SLOW")
        c.button(16,16,8,16,8)
        self.assertEqual(c.value("手测次数"),"0 / 3")
        for d in (330,310,290):
            c.button(16)
            c.clock(c.ms+d-78)
            c.button(16)
        c.button(128)
        self.assertEqual(c.value("逐档测回电"),"2 / 8")
        self.assertEqual(c.value("试拍功率及 ISO"),"1/32 ISO 200")
        self.assertEqual(c.value("本档测时加余量"),"400 ms")
        self.assertEqual(c.value("环境光增量"),"+1 EV")
        c.button(8,8,8,8,8,16,16)
        self.assertIn("只更新提示间隔", c.toast())
        c.button(8,16,16)
        self.assertEqual(c.value("试拍功率及 ISO"),"NEED TEST")
        c.go("拍摄节奏")
        c.button(16,128)
        self.assertEqual(c.value("拍摄节奏"),"JPEG 400 ms")


    def test_quiet_tail_and_late_photo(self):
        c=Core()
        c.load()
        c.learn()
        c.main("松开后静默两秒停录")
        c.button(16)
        c.record()
        t=c.ms+260
        c.clock(t-183)
        c.packet(0x100,0x100,check=True)
        c.clock(t)
        c.packet(0x300,0x200,check=True)
        c.photo(t+147)
        c.photo(t+380)
        c.clock(t+485)
        c.packet(0,released=0x300,check=True)
        c.tick(t+502)
        c.photo(t+2320)
        c.tick(t+2520)
        c.tick(t+4320)
        self.assertEqual(c.word(c.s["s_active_count"]),1)
        c.tick(t+4540)
        self.assertEqual(c.word(c.s["s_active_count"]),0)
        self.assertIn("已停止", c.toast())
        self.assertFalse(any(p.endswith(".SFT") for p in c.fs))
        c.go("记录回看")
        self.assertEqual(c.value("半按准备 / 全按持续 TK"),"183 / 485")
        self.assertEqual(c.value("主图候选 / 预遍 / 小图"),"3 / 0 / 0")
        data=c.export()
        self.assertEqual(struct.unpack_from("<I",data,72)[0],8)
        (OUT / "tail.SFT").write_bytes(data)

    def test_long_set_no_duplicate_start_or_save(self):
        c=Core()
        c.load()
        def long_set():
            c.packet(16,16)
            for i in range(6):
                c.clock(c.ms+104)
                c.write32(WORK,16,0,16,0,*([0]*20))
                c.call("s1_key_process_packet_ex", WORK, c.ui, 1, 1)
            c.clock(c.ms+39)
            c.packet(0,released=16)
        c.main("开始或停止记录")
        long_set()
        self.assertEqual(c.word(c.s["s_active_count"]),1)
        c.photo(c.ms+150)
        c.record()
        c.main("导出到卡")
        long_set()
        c.tick(c.ms+80)
        self.assertFalse(any(p.endswith(".SFT") for p in c.fs))
        c.export()
        self.assertEqual(sum(p.endswith(".SFT") for p in c.fs),1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
