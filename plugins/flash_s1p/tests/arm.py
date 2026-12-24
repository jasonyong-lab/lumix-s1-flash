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

from unicorn import Uc, UcError, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE
from unicorn.arm_const import (UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_CPU_ARM_CORTEX_A7)

from core import OUT, syms
from s1p import BASE, SLOT, parse

ENV, CORE, STATE = 0xDFC000, 0xE00000, 0xE41000
WORK, STACK, RET = 0x3000000, 0x3040000, 0x3008000
RT, UI = 0x026E9E58, 0x026D6E2C
REG = [UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3]
CAM = "B:\\"
PLUGIN = CAM + "FLASH.S1P"
FILES = CAM + "S1_PLUG.LST"


class Core:
    def __init__(self, blob=None, listing=b"# SDK integration\r\nFLASH.S1P\r\n", variant="core"):
        self.blob = blob if blob is not None else (OUT / "FLASH.S1P").read_bytes()
        self.s = syms(OUT / variant / "test.elf")
        self.f = syms(OUT / "FLASH.elf")
        self.fs = {FILES: listing, PLUGIN: self.blob}
        self.handles = {}
        self.operations = []
        self.u = u = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        u.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A7)
        for addr, size in ((ENV, 0xF51000 - ENV), (WORK, 0x40000), (0x26C0000, 0x50000),
                           (0x554000, 0x2000), (0x584000, 0x1000), (0x2900000, 0x1000),
                           (0xA1000000, 0x4000000)):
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
            "s1_heap_init": lambda *_: 0,  # no platform DRAM allocator in this test
            "s1_hook_inline": self.install, "s1_hook_bl": self.install,
            "s1_fs_file_exists": lambda p, *_: int(self.string(p) in self.fs),
            "s1_fs_dir_exists": lambda *_: 0,
            0x58421C: lambda *_: 0,  # platform screen invalidate
            0x554058: lambda *a: self.open(*a), 0x55420A: lambda *a: self.close(*a),
            0x554218: lambda *a: self.read_file(*a),
            0x554248: lambda *a: self.write_file(*a), 0x5542FC: lambda *a: self.size(*a),
            callbacks[3]-1: lambda p, n, *_: zlib.crc32(self.bytes(p, n)),
            callbacks[4]-1: self.sha,
        }
        for va in callbacks[:3]:
            hooks[va-1] = lambda *_: 0
        for name, fn in hooks.items():
            addr = self.s[name] if isinstance(name, str) else name
            u.hook_add(UC_HOOK_CODE, self.intercept, fn, addr, addr)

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
            u.emu_start(addr | 1, RET, count=3000000)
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
