"""Host validators + Thumb execution of the actual linked Stage-2 callbacks."""
import hashlib
import json
import os
import shutil
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS.parent.parent / 'research' / 'probes'))
import flash_trace as ft
import flash_manifest as fm
import s1_hw_deploy as deploy

BUILD = Path(os.environ.get("S1_FLASH_TRACE_BUILD") or
             TOOLS.parents[1]/"sdk/runtime/mnt_lut_v2/build").resolve()
BIN = BUILD/"stage2_v2.bin"
CLOCK = 0x026E9E58
DATA = 0x200100
RETURN = 0x20F000
STACK_MAIN = 0x20E400
STACK_NEST = 0x20FC00
REPLY_STUB = 0x01C522BC
FRAME = 0x0562A36C
G_CTX = 0x00E04000


def make_reply(opcode, payload):
    f = bytearray(16)
    f[0:4] = bytes([0x01, 0x00, 0xFF, opcode])
    f[4:14] = bytes(payload).ljust(10, b"\x00")[:10]
    f[14] = sum(f[1:14]) & 0xFF
    f[15] = 0
    return bytes(f)


class Arm:
    def __init__(self):
        import unicorn
        import unicorn.arm_const as regs
        if not BIN.is_file():
            raise FileNotFoundError(f"missing Stage-2 binary: {BIN}")
        self.regs = regs
        self.build = fm.verify_manifest(BUILD)
        assert fm.sha256_file(BIN) == self.build["files"]["bin"]["sha256"]
        assert fm.sha256_file(BUILD/"stage2_v2.syms") == self.build["files"]["syms"]["sha256"]
        self.loaded = {"build_dir": str(BUILD), "bin_sha256": self.build["files"]["bin"]["sha256"],
                       "elf_sha256": self.build["files"]["elf"]["sha256"],
                       "syms_sha256": self.build["files"]["syms"]["sha256"]}
        self.cpu = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_THUMB)
        self.cpu.mem_map(0xE00000, 0x40000)
        self.cpu.mem_map(0x200000, 0x10000)
        self.cpu.mem_map(CLOCK & ~4095, 4096)
        self.cpu.mem_map(0x026D1000, 0x1000)
        self.cpu.mem_map(0x04973000, 0x1000)
        self.cpu.mem_map(0x01C52000, 0x1000)
        self.cpu.mem_map(0x0562A000, 0x1000)
        self.cpu.mem_write(0xE040AC, BIN.read_bytes())
        self.sym = {}
        for line in (BUILD/"stage2_v2.syms").read_text().splitlines():
            fields = line.split()
            self.sym[fields[-1]] = int(fields[0], 16)
        self.call("ft_init")
        self.sources = 3
        self.v2 = self.sym["g_v2"]

    def call(self, name, *args, sp=None):
        c, r = self.cpu, self.regs
        for i, value in enumerate(args):
            c.reg_write(r.UC_ARM_REG_R0+i, value)
        c.reg_write(r.UC_ARM_REG_SP, sp if sp is not None else RETURN)
        c.reg_write(r.UC_ARM_REG_LR, RETURN | 1)
        c.emu_start(self.sym[name] | 1, RETURN, count=60000)
        assert c.reg_read(r.UC_ARM_REG_PC) == RETURN
        return c.reg_read(r.UC_ARM_REG_R0)

    def rpc_cmd(self, sub, arg8, length):
        assert sub == ft.RPC
        rc = self.call("ft_control", arg8, length, self.sources)
        return {"rc": struct.unpack("<i", struct.pack("<I", rc))[0], "initialized": 1}

    def read_bytes(self, addr, size):
        return bytes(self.cpu.mem_read(addr, size))

    def tick(self, t):
        self.cpu.mem_write(CLOCK, struct.pack("<I", t & ft.MASK))

    def key_packet(self, down=0, up=0, held=0, repeat=0, mode=13, drive=2):
        pkt = bytearray(84)
        struct.pack_into("<4I", pkt, 0, held, down, repeat, up)
        pkt[0x3D], pkt[0x30] = mode, drive << 4
        return bytes(pkt)

    def key(self, t, down=0, up=0, held=0, repeat=0, mode=13, drive=2):
        self.tick(t)
        pkt = self.key_packet(down, up, held, repeat, mode, drive)
        self.cpu.mem_write(DATA, pkt)
        self.call("key_filter_hook_c", DATA)
        assert self.read_bytes(DATA, 84) == pkt

    def cdu(self, t, site="a", w=6000, h=4000, prepass=False, packed=0, bitstream=0x13456789,
            y_stride=0, c_stride=0):
        self.tick(t)
        p = bytearray(128)
        struct.pack_into("<II", p, 32, w, h)
        struct.pack_into("<II", p, 0x28, y_stride, c_stride)
        struct.pack_into("<II", p, 0x14, 0 if prepass else bitstream, 0)
        if prepass:
            struct.pack_into("<I", p, 0x74, 0xFFFFFFFF)
        struct.pack_into("<I", p, 0x3C, packed)
        self.cpu.mem_write(DATA, bytes(p))
        self.call("cdu_hook_"+site+"_c", DATA)
        assert self.read_bytes(DATA, 128) == bytes(p)

    def command(self, action, **kw):
        return ft.device(self, SimpleNamespace(action=action, **kw))


def test_build_manifest_binding(tmp_path):
    a = Arm()
    assert a.loaded["bin_sha256"] == a.build["files"]["bin"]["sha256"]
    # Negative: mismatched symbol table is rejected.
    bad = tmp_path/"badbuild"
    bad.mkdir()
    for name in ("bin", "elf", "syms"):
        shutil.copyfile(BUILD/f"stage2_v2.{name}", bad/f"stage2_v2.{name}")
    fm.write_manifest(bad)
    assert fm.verify_manifest(bad)["files"]["syms"]["sha256"] == a.loaded["syms_sha256"]
    syms = bad/"stage2_v2.syms"
    syms.write_text(syms.read_text() + "\n00000000 00000000 T tampered\n")
    with pytest.raises(ValueError, match="build artifact mismatch"):
        fm.verify_manifest(bad)
    with pytest.raises(FileNotFoundError):
        fm.verify_manifest(tmp_path/"missing")


def test_actual_arm_burst_and_clock_wrap(tmp_path):
    a = Arm()
    a.tick(0xfffffff0)
    a.key(0xfffffff0, ft.FULL)
    assert a.command("status")["count"] == 0
    a.command("start", profile="single-m")
    with pytest.raises(ValueError):
        a.command("start", profile="multi-m")
    a.key(0xfffffff3, ft.HALF, held=ft.HALF)
    a.key(0xfffffffa, ft.FULL, held=ft.FULL|ft.HALF)
    a.key(1, held=ft.FULL, repeat=ft.FULL)
    a.cdu(31, "c", 160, 120)
    a.cdu(44)
    a.cdu(244, "b")
    a.key(260, up=ft.FULL|ft.HALF)
    a.cdu(444, "c")
    path = tmp_path/"arm.s1ft"
    a.command("stop", out=path)
    a.key(465, ft.FULL)
    a.cdu(500)
    assert a.command("status")["count"] == 8
    r = ft.analyze(path.read_bytes(), 1000)
    assert r["full_to_first_cdu"] == 50
    assert r["cdu_gaps"] == [200, 200]
    assert r["actual_fps"] is r["sync_lag"] is r["exposure_lag"] is None
    assert r["matched_callbacks"] == 3
    assert r["events"][0]["drive"] == 2
    keys = [e for e in r["events"] if e["kind"] == "key"]
    assert keys[-1]["up"] == ft.FULL|ft.HALF
    assert r["issues"] == ["prepass_unknown_when_baking_off"]
    assert "multiple_callback_sizes" in r["caveats"]
    with pytest.raises(FileExistsError):
        a.command("stop", out=path)
    a.command("start", profile="none")
    assert a.command("status")["count"] == 0


def test_arm_key_semantics_and_passthrough(tmp_path):
    import s1_input_map as im
    a = Arm()
    a.cpu.mem_write(a.v2 + 16, struct.pack("<I", 0))  # ui_enabled = 0
    a.command("start", profile="single-m")
    seq = [
        (10, dict(down=ft.HALF, held=ft.HALF)),
        (20, dict(down=ft.FULL, held=ft.FULL|ft.HALF)),
        (25, dict(up=ft.FULL, held=ft.HALF)),               # full release, half still held
        (30, dict(down=ft.FULL, held=ft.FULL|ft.HALF)),     # second full press while half held
        (35, dict(up=ft.HALF, held=ft.FULL)),
        (40, dict(up=ft.FULL, held=0)),                      # release-only mask includes full
        (45, dict(held=ft.HALF, repeat=ft.HALF)),            # repeat-only ignored
        (50, dict(up=ft.HALF)),                              # pure release packet kept
        (55, dict(up=ft.FULL)),
    ]
    for t, kw in seq:
        a.tick(t)
        pkt = a.key_packet(**kw)
        a.cpu.mem_write(DATA, pkt)
        a.call("key_filter_hook_c", DATA)
        assert a.read_bytes(DATA, 84) == pkt
    # Panel hidden (ui_enabled=1, mode default UI_MODE_HIDDEN=0): shutter passthrough.
    a.cpu.mem_write(a.v2 + 16, struct.pack("<I", 1))
    a.tick(60)
    pkt = a.key_packet(down=ft.FULL, held=ft.FULL)
    a.cpu.mem_write(DATA, pkt)
    a.call("key_filter_hook_c", DATA)
    assert a.read_bytes(DATA, 84) == pkt
    pkt = a.key_packet(up=ft.FULL)
    a.cpu.mem_write(DATA, pkt)
    a.call("key_filter_hook_c", DATA)
    assert a.read_bytes(DATA, 84) == pkt
    path = tmp_path/"keys.s1ft"
    a.command("stop", out=path)
    raw = path.read_bytes()
    r = ft.analyze(raw, 1000)
    ev = [e for e in r["events"] if e["kind"] == "key"]
    # 8 key packets recorded (repeat-only ignored), plus two hidden-panel packets.
    expected = [kw for _, kw in seq if not (kw.get("repeat") and not kw.get("down") and not kw.get("up"))]
    assert len(ev) == len(expected) + 2
    for e, kw in zip(ev, expected):
        d = im.decode_q274(a.key_packet(**kw))
        assert (e["down"], e["up"], e["held"], e["repeat"], e["mode"], e["drive"]) == (
            d["press"] & 0xA00, d["release"] & 0xA00, d["held"] & 0xA00,
            d["repeat"] & 0xA00, d["mode"], d["drive_nibble"])
    assert ev[-2]["down"] == ft.FULL and ev[-1]["up"] == ft.FULL
    assert r["full_presses"] == 3 and "multiple_presses_tail_ambiguous" in r["issues"]


def test_arm_overlap_stop_and_drain(tmp_path):
    a = Arm()
    a.sources = 2
    with pytest.raises(ValueError, match="callbacks"):
        a.command("start", profile="none")
    a.sources = 3
    a.command("start", profile="none")
    a.key(7, ft.FULL)
    rec = a.call("ft_cdu_begin", 65, 6000 | 4000 << 16, 3)
    a.key(25, up=ft.FULL)
    a.call("ft_shutdown")
    assert a.command("status")["writers"] == 1
    with pytest.raises(ValueError):
        a.command("start", profile="none")
    a.tick(42)
    a.call("ft_cdu_end", rec, 0)
    r = a.command("stop", out=tmp_path/"drained")
    assert r["pre_encode_work"]["median"] == 35


def test_arm_deterministic_stop_before_tick(tmp_path):
    """Writer passes its checks, is pre-empted before reading time; stop happens;
    writer resumes at a later tick. It must abort instead of emitting t > stop_tick."""
    a = Arm()
    a.command("start", profile="single-m")
    a.tick(100)
    pkt = a.key_packet(down=ft.FULL, held=ft.FULL)
    a.cpu.mem_write(DATA, pkt)
    c, r = a.cpu, a.regs
    tick_addr = a.sym["tick"]
    import unicorn
    import unicorn.arm_const as regs
    hits = []
    h = c.hook_add(unicorn.UC_HOOK_CODE,
                   lambda uc, address, size, ud: (hits.append(address), uc.emu_stop()),
                   begin=tick_addr, end=tick_addr)
    c.ctl_remove_cache(0xE00000, 0xE40000)
    c.reg_write(r.UC_ARM_REG_R0, DATA)
    c.reg_write(r.UC_ARM_REG_SP, STACK_MAIN)
    c.reg_write(r.UC_ARM_REG_LR, RETURN | 1)
    c.emu_start(a.sym["ft_key"] | 1, RETURN, count=60000)
    c.hook_del(h)
    c.ctl_remove_cache(0xE00000, 0xE40000)
    assert len(hits) == 1 and c.reg_read(r.UC_ARM_REG_PC) & ~1 == tick_addr
    saved = c.context_save()
    assert a.command("status")["writers"] == 1
    a.tick(200)
    a.call("ft_shutdown", sp=STACK_NEST)
    a.tick(300)
    c.context_restore(saved)
    c.emu_start(tick_addr | 1, RETURN, count=60000)
    assert c.reg_read(regs.UC_ARM_REG_PC) == RETURN
    # Release the packet unchanged too.
    assert a.read_bytes(DATA, 84) == pkt
    h = a.command("status")
    assert h["active"] == 0 and h["writers"] == 0 and h["count"] == 0
    assert h["stop_tick"] == 200
    assert h["dropped_stop"] == 1
    path = tmp_path/"preempt.s1ft"
    a.command("stop", out=path)
    assert ft.decode(path.read_bytes())[0]["count"] == 0


def test_arm_prepass_excluded_when_baking_off(tmp_path):
    a = Arm()
    a.command("start", profile="single-m")
    a.key(10, ft.FULL)
    a.cdu(20, "c", 6000, 4000, prepass=True)
    a.cdu(30, "b", 6000, 4000, bitstream=0)  # second prepass form: bitstream zero
    a.cdu(40)
    a.cdu(240)
    a.key(260, up=ft.FULL)
    a.cdu(440)
    p = tmp_path/"prepass.s1ft"
    a.command("stop", out=p)
    r = ft.analyze(p.read_bytes(), 1000)
    assert r["matched_callbacks"] == 3
    assert r["usable_callbacks"] == 3
    assert r["full_to_first_cdu"] == 30
    assert r["cdu_gaps"] == [200, 200]
    assert [e for e in r["events"] if e["kind"] == "cdu"][0]["status"] == "prepass"


def test_arm_overflow_and_reset(tmp_path):
    a = Arm()
    a.command("start", profile="single-m")
    for i in range(260):
        a.key(i, ft.FULL if i%2 == 0 else 0, ft.FULL if i%2 else 0)
    h = a.command("status")
    assert h["count"] == 257 and h["active"] == 0 and h["overflow"]
    r = a.command("stop", out=tmp_path/"overflow")
    assert "overflow" in r["issues"] and r["full_to_first_cdu"] is None
    a.command("start", profile="multi-m")
    assert not a.command("status")["overflow"]
    a.call("ft_init")
    h = a.command("status")
    assert h["session"] == 0 and h["active"] == 0 and h["writers"] == 0 and h["count"] == 0


def capture(events, stop=500, session=4, active=0, writers=0, mode=2, sources=3, overflow=False,
            start=0, version=1, dropped_capacity=0, dropped_stop=0):
    fields = [0x54463153, version, 24, 256, session, active, writers,
              len(events), int(overflow), mode, sources, start, stop]
    if version == 2:
        fields.extend((dropped_capacity, dropped_stop))
        hdr = ft.HEADER_V2.pack(*fields)
    else:
        hdr = ft.HEADER.pack(*fields)
    return hdr + b"".join(ft.RECORD.pack(i, *e) for i,e in enumerate(events, 1))


DOWN = (20, 1, ft.FULL, ft.FULL, 13)
UP = (33, 1, ft.FULL<<16, 0, 13)
MAIN = (70, 2, 65 | 768, 6000 | 4000<<16, 12)
MAIN2 = (270, 2, 65 | 768, 6000 | 4000<<16, 12)
MAIN3 = (470, 2, 65 | 768, 6000 | 4000<<16, 12)
DUP = (80, 2, 65 | 768 | 5<<16, 6000 | 4000<<16, 12)
THUMB = (75, 2, 65 | 768, 160 | 120<<16, 5)
PREPASS = (42, 2, 65 | 768 | 6<<16, 6000 | 4000<<16, 0)


def test_decode_timeline():
    r = ft.analyze(capture([DOWN, UP, PREPASS, MAIN]))
    assert r["full_to_first_cdu"] == 50 and r["unit"] == "ticks"
    assert r["issues"] == [] and r["pre_encode_work"]["median"] == 12
    for ev in ([MAIN], [DOWN, MAIN], [DOWN, UP, DOWN, UP, MAIN], [DOWN, UP]):
        r = ft.analyze(capture(ev))
        assert r["full_to_first_cdu"] is None and r["issues"]
    # Two cores reserve slots in one order and read time in the reverse order.
    # Slot 3 (tick 270) precedes slot 4 (tick 60); decode must order by time.
    out_of_order = capture([DOWN, UP, (270, 2, 65 | 768, 6000 | 4000<<16, 12),
                            (60, 2, 65 | 768, 6000 | 4000<<16, 12)], stop=400)
    r = ft.analyze(out_of_order)
    assert [(e["seq"], e["t"]) for e in r["events"]] == [(1, 20), (2, 33), (4, 60), (3, 270)]
    assert r["cdu_gaps"] == [210]


def test_jpeg_duplicate_thumbnails_raw_and_tail():
    # Same-size retry / buffer reuse: status duplicate is flagged and not a frame.
    r = ft.analyze(capture([DOWN, UP, MAIN, DUP, MAIN2]))
    assert r["matched_callbacks"] == 3 and r["usable_callbacks"] == 2
    assert r["cdu_gaps"] == [200]
    assert "possible_retries_or_buffer_reuse" in r["issues"]
    assert r["actual_fps"] is None and r["exposure_lag"] is None
    # Three frames interleaved with same-size thumbnails.
    events = [DOWN, UP]
    for base in (MAIN, MAIN2, MAIN3):
        events.append(base)
        events.append((base[0] + 5,) + THUMB[1:])
    r = ft.analyze(capture(events, stop=500))
    assert r["matched_callbacks"] == 3 and r["usable_callbacks"] == 3
    assert r["cdu_gaps"] == [200, 200]
    assert r["size"] == (6000, 4000)
    assert r["small_callbacks"] == 3
    assert "multiple_callback_sizes" in r["caveats"]
    # RAW / preview-only single callback is below the measurement-area gate.
    preview = (70, 2, 65 | 768, 1024 | 768<<16, 3)
    r = ft.analyze(capture([DOWN, UP, preview]))
    assert r["matched_callbacks"] == 0 and r["size"] is None
    assert "callbacks_below_measurement_area" in r["issues"]
    assert "no_matching_cdu" not in r["issues"]
    assert r["size_source"] == "none_below_measurement_area"
    assert r["actual_fps"] is None and r["exposure_lag"] is None
    # Explicit user-confirmed size may still measure a non-default resolution.
    r = ft.analyze(capture([DOWN, UP, preview]), size=(1024, 768))
    assert r["matched_callbacks"] == 1 and r["full_to_first_cdu"] == 50
    # Tail callbacks after release stay visible and are not dropped as errors.
    r = ft.analyze(capture([DOWN, UP, MAIN, MAIN2]))
    assert r["matched_callbacks"] == 2 and r["cdu_gaps"] == [200]
    assert r["issues"] == []


def test_invalid_data():
    raw = capture([DOWN, UP, MAIN])
    for x in (raw[:3], raw[:-1], raw+b"0", bytes(4)+raw[4:], raw[:52]+bytes(4)+raw[56:],
              capture([MAIN], stop=4), capture([DOWN, UP, MAIN], active=4),
              capture([DOWN, UP, MAIN], writers=1)):
        with pytest.raises(ValueError):
            ft.decode(x)
    for hz in (-1, 0, float("inf"), float("nan")):
        with pytest.raises(ValueError):
            ft.analyze(raw, hz)
    # Header active/writers drained, contiguous seq, but event tick after stop_tick.
    late = capture([DOWN, UP, (600, 2, 65 | 768, 6000 | 4000<<16, 12)], stop=500)
    with pytest.raises(ValueError, match="outside trace"):
        ft.decode(late)


def test_clock_calibrate_edge_cases():
    t = [0.0]
    def pause(delay):
        t[0] += delay
    def clock():
        return t[0]
    # Wrap through 2^32: 0xfffff000 + 1000 Hz * host seconds.
    cal = ft.calibrate(lambda: int(0xfffff000 + t[0] * 1000) & ft.MASK, pause, clock)
    assert cal["stable"] and cal["hz_estimate"] == 1000 and cal["failures"] == []
    assert cal["hz_min"] <= 1000 <= cal["hz_max"]
    assert len(cal["samples"]) == 5
    # Stopped clock -> unstable, no exception, explicit reason.
    cal = ft.calibrate(lambda: 7, pause, clock)
    assert not cal["stable"] and cal["hz_estimate"] is None
    assert "tick_not_advancing" in cal["failures"]
    # Non-monotonic tick jump > half period -> reject, no ValueError escape.
    seq = iter([1000, 1200, 500, 1800, 2000])
    cal = ft.calibrate(lambda: next(seq), pause, clock)
    assert not cal["stable"] and "tick_ambiguous_or_non_monotonic" in cal["failures"]
    # Half-period ambiguity on total span (each step is below half, the sum is not).
    seq2 = iter([0, 0x30000000, 0x60000000, 0x90000000, 0x90000000])
    cal = ft.calibrate(lambda: next(seq2), pause, clock)
    assert not cal["stable"] and "tick_ambiguous_or_non_monotonic" in cal["failures"]
    # USB jitter: one read round-trip 80 ms exceeds 50 ms gate.
    host = [0.0]
    def now():
        host[0] += 0.05 if len(host) == 1 else 0.0
        return host[0]
    cal = ft.calibrate(lambda: int(t[0] * 1000) & ft.MASK, pause, now)
    assert not cal["stable"] and cal["max_roundtrip_ms"] >= 50
    # Mixed build identity during one calibration is refused.
    ident = iter(["binA", "binA", "binB", "binB", "binB"])
    cal = ft.calibrate(lambda: int(t[0] * 1000) & ft.MASK, pause, clock, identity=lambda: next(ident))
    assert not cal["stable"] and "timebase_identity_changed" in cal["failures"]
    # Stable calibration: build match enforced, unstable calibration falls back to ticks.
    ident = iter(["binA"] * 5)
    cal = ft.calibrate(lambda: int(t[0] * 1000) & ft.MASK, pause, clock, identity=lambda: next(ident))
    assert cal["stable"] and cal["build_id"] == "binA"
    raw = capture([DOWN, UP, MAIN])
    r = ft.analyze(raw, calibration=cal, expected_build_id="binA")
    assert r["unit"] == "ms" and r["full_to_first_cdu"] == 50
    with pytest.raises(ValueError, match="mixed timebase"):
        ft.analyze(raw, calibration=cal, expected_build_id="binB")
    bad = ft.calibrate(lambda: 7, pause, clock)
    r = ft.analyze(raw, calibration=bad)
    assert r["unit"] == "ticks" and r["hz"] is None
    assert "timebase_unverified" in r["issues"] and r["full_to_first_cdu"] == 50


def test_device_error_paths(tmp_path):
    a = Arm()
    a.command("start", profile="none")
    a.key(5, ft.FULL)
    # Corrupt / wrong-version headers.
    addr = a.call("ft_control", 0, 0, 3)
    saved = a.read_bytes(addr, ft.HEADER.size)
    a.cpu.mem_write(addr, struct.pack("<I", 0x12345678))
    with pytest.raises(ValueError, match="missing S1FT"):
        a.command("status")
    a.cpu.mem_write(addr, saved[:4] + struct.pack("<I", 99) + saved[8:])
    with pytest.raises(ValueError, match="missing S1FT"):
        a.command("status")
    a.cpu.mem_write(addr, saved)
    # Unstable snapshot: bytes change between the two verification reads.
    class Wobble(Arm):
        pass
    w = Arm()
    w.command("start", profile="none")
    w.key(5, ft.FULL)
    w.tick(12)
    w.call("ft_shutdown")
    original = w.read_bytes
    counts = {"full": 0}
    def wobble(addr, size):
        data = original(addr, size)
        if addr != 0xE040AC and size > ft.HEADER_V2.size:
            counts["full"] += 1
            if counts["full"] == 1:
                return data[:-1] + bytes([data[-1] ^ 1])
        return data
    w.read_bytes = wobble
    with pytest.raises(ValueError, match="unstable snapshot"):
        ft.device(w, SimpleNamespace(action="stop", out=tmp_path/"wobble"))
    # Transfer interruption propagates as an error rather than success.
    w2 = Arm()
    w2.command("start", profile="none")
    def boom(addr, size):
        raise OSError("USB transfer interrupted")
    w2.read_bytes = boom
    with pytest.raises(OSError, match="interrupted"):
        ft.device(w2, SimpleNamespace(action="stop", out=tmp_path/"interrupted"))
    # Profile label mismatch / stale session / resident mismatch via fake deps.
    class Fake:
        def __init__(self, hdr, rc=0, image=None):
            self.hdr = hdr
            self.rc = rc
            self.image = image if image is not None else BIN.read_bytes()
        def rpc_cmd(self, sub, arg8, length):
            if arg8 == 0:
                return {"rc": 0xE10000, "initialized": 1}
            if arg8 == 1:
                return {"rc": self.rc, "initialized": 1}
            return {"rc": 0, "initialized": 1}
        def read_bytes(self, addr, size):
            if addr == 0xE040AC:
                return self.image[:size] if size <= len(self.image) else self.image
            return bytes(self.hdr.pack(*range(0, 0)))  if size == 0 else bytes(self.hdr.raw)
    # Resident mismatch.
    bad_res = Fake(ft.HEADER, image=b"\x00" * 10)
    with pytest.raises(ValueError, match="resident differs"):
        ft.device(bad_res, SimpleNamespace(action="status"))
    # Label mismatch: armed session claims another profile.
    hdr = ft.HEADER.pack(0x54463153, 1, 24, 256, 2, 5, 0, 0, 0, 2, 3, 0, 0)
    wrong_label = ft.HEADER.pack(0x54463153, 1, 24, 256, 3, 5, 0, 0, 0, 1, 3, 0, 0)
    class WrongLabel(Fake):
        def read_bytes(self, addr, size):
            if addr == 0xE040AC:
                return self.image[:size]
            return wrong_label
    with pytest.raises(ValueError, match="session not armed"):
        ft.device(WrongLabel(ft.HEADER, rc=0), SimpleNamespace(action="start", profile="single-m"))
    # start must observe session change and matching profile; this one does not change session.
    class Stale(Fake):
        def read_bytes(self, addr, size):
            if addr == 0xE040AC:
                return self.image[:size]
            return hdr
    with pytest.raises(ValueError, match="stale session"):
        ft.device(Stale(ft.HEADER, rc=0), SimpleNamespace(action="start", profile="single-m"))


def test_rpc_dispatch_reply_roundtrip(tmp_path):
    """Real 0x3A frame -> lut39_dispatch -> ft_control -> reply payload -> host parser."""
    a = Arm()
    c, r = a.cpu, a.regs
    c.mem_write(REPLY_STUB, struct.pack("<H", 0x4770))  # bx lr
    c.mem_write(G_CTX, struct.pack("<II", 0x4C555439, 1))  # ctx_live
    c.mem_write(a.v2 + 8, struct.pack("<I", 1))    # cdu_hooked
    c.mem_write(a.v2 + 20, struct.pack("<I", 1))   # ui_hooked
    replies = []
    def hook(uc, address, size, ud):
        sp = uc.reg_read(a.regs.UC_ARM_REG_SP)
        plen, pptr = struct.unpack("<II", bytes(uc.mem_read(sp, 8)))
        payload = bytes(uc.mem_read(pptr, plen))
        replies.append(payload)
    import unicorn
    c.hook_add(unicorn.UC_HOOK_CODE, hook, begin=REPLY_STUB, end=REPLY_STUB + 1)

    def dispatch(arg8, length=0):
        frame = deploy.build_rpc_cmd(ft.RPC, arg8, length)
        assert len(frame) == 12 and frame[4] == ft.RPC and frame[5] == arg8
        c.mem_write(DATA, frame)
        before = len(replies)
        a.call("lut39_dispatch", DATA)
        assert len(replies) == before + 1
        p = replies[-1]
        assert len(p) == 10 and p[8:] == b"\x00\x00"
        # Reply payload starts with 32-bit rc; status word follows.
        rep = make_reply(0x36, p)
        parsed = deploy.parse_rpc_status_reply(rep, ft.RPC)
        assert parsed["rc"] == struct.unpack("<i", p[:4])[0]
        assert parsed["active_slot"] == p[4]
        assert parsed["initialized"] == p[5]
        return parsed

    # status/address command
    addr = dispatch(0)["rc"]
    assert addr == a.sym["g_flash_trace"]
    # Not-initialized resident is refused by dispatch, not silently served.
    c.mem_write(G_CTX + 4, struct.pack("<I", 0))
    assert dispatch(0)["rc"] == -1
    c.mem_write(G_CTX + 4, struct.pack("<I", 1))
    # start uses arg8=op, length=profile tag
    a.tick(0xF0000000)
    assert dispatch(1, 2)["rc"] == 0
    h = a.command("status")
    assert h["active"] and h["profile"] == 2 and h["sources"] & 3 == 3
    assert dispatch(1, 3)["rc"] == -3
    # clock tick with high bit set is delivered as signed rc, host masks back.
    rc = dispatch(3)["rc"]
    assert rc == -268435456 and (rc & ft.MASK) == 0xF0000000
    # stop via dispatch and export through device()
    a.key(0xF0000001, ft.FULL)
    a.key(0xF0000010, up=ft.FULL)
    assert dispatch(2)["rc"] == 0
    h = a.command("status")
    assert not h["active"] and not h["writers"] and h["count"] == 3
    out = tmp_path/"dispatch.s1ft"
    report = ft.device(a, SimpleNamespace(action="stop", out=out))
    assert report["matched_callbacks"] == 0 and report["issues"]
    assert report["build"]["bin"] == a.loaded["bin_sha256"]


def test_clock_and_cli():
    t = [0]
    def pause(delay):
        t[0] += delay
    def clock():
        return t[0]
    assert ft.calibrate(lambda: int(t[0]*1000)-10, pause, clock)["hz_estimate"] == 1000
    assert not ft.calibrate(lambda: 7, pause, clock)["stable"]
    assert deploy.build_parser().parse_args(["flash-trace", "start", "--profile", "single-m"]).action == "start"
    assert deploy.build_rpc_cmd(ft.RPC, 1, 2)[4:8] == bytes([0x19, 1, 2, 0])


def test_arm_stale_writer_cannot_join_next_session(tmp_path):
    """Writer paused between tick read and slot publish; stop, then try to start:
    the old generation is rejected until the writer aborts, and never appears in the next session."""
    import unicorn
    a = Arm()
    a.command("start", profile="none")
    a.tick(100)
    pkt = a.key_packet(down=ft.FULL, held=ft.FULL)
    a.cpu.mem_write(DATA, pkt)
    c, r = a.cpu, a.regs
    tick_addr = a.sym["tick"]
    hits = []
    h = c.hook_add(unicorn.UC_HOOK_CODE,
                   lambda uc, address, size, ud: (hits.append(address), uc.emu_stop()),
                   begin=tick_addr, end=tick_addr)
    c.ctl_remove_cache(0xE00000, 0xE40000)
    c.reg_write(r.UC_ARM_REG_R0, DATA)
    c.reg_write(r.UC_ARM_REG_SP, STACK_MAIN)
    c.reg_write(r.UC_ARM_REG_LR, RETURN | 1)
    c.emu_start(a.sym["ft_key"] | 1, RETURN, count=60000)
    c.hook_del(h)
    c.ctl_remove_cache(0xE00000, 0xE40000)
    assert len(hits) == 1
    saved = c.context_save()
    a.tick(150)
    a.call("ft_shutdown", sp=STACK_NEST)
    assert a.command("status")["writers"] == 1
    # New session refused while the old writer is still in flight (ft_control -> -3).
    assert a.call("ft_control", 1, 1, 3) == (1 << 32) - 3
    a.tick(200)
    c.context_restore(saved)
    c.emu_start(tick_addr | 1, RETURN, count=60000)
    h = a.command("status")
    assert h["active"] == 0 and h["writers"] == 0 and h["count"] == 0
    assert h["stop_tick"] == 150
    assert a.call("ft_control", 1, 1, 3) == 0
    a.key(210, up=ft.FULL)
    a.key(220, ft.FULL)
    p = tmp_path / "next.s1ft"
    rep = a.command("stop", out=p)
    ev = [e for e in ft.decode(p.read_bytes())[1] if e["kind"] == "key"]
    assert rep["session"] == 2 and ev[0]["up"] == ft.FULL
    assert [e["t"] for e in ev] == [10, 20]


@pytest.mark.parametrize("packed", [0, 1])
def test_short_cdu_parameter_with_baking_off_or_packed(packed):
    a = Arm()
    a.command("start", profile="single-m")
    short = bytearray(0x4c)
    if packed:
        for off in (4, 84):  # jpg_enabled + active_lut_ready
            a.cpu.mem_write(a.v2 + off, struct.pack("<I", 1))
        struct.pack_into("<I", short, 0x3c, 1)
    struct.pack_into("<I", short, 0x14, 1234)
    addr = 0x210000 - len(short)
    a.cpu.mem_write(addr, bytes(short))
    a.call("cdu_hook_a_c", addr)
    assert a.read_bytes(addr, len(short)) == bytes(short)
    base = a.sym["g_flash_trace"]
    hsize = ft.header_size(a.read_bytes(base, 8))
    evt = a.read_bytes(base + hsize, ft.RECORD.size)
    assert ft.RECORD.unpack(evt)[3] >> 16 == (2 if packed else 1)


def panel_text(a, row):
    a.call("ft_panel_text", row, DATA)
    return a.read_bytes(DATA, 24).split(b"\0")[0].decode("ascii")


def test_arm_sys_menu_to_saved_review_and_export(tmp_path):
    a = Arm()
    ui = a.sym["g_ui"]
    a.call("s1_ui_init", ui, 0, 0, a.sym["ui_action_cb"] | 1)

    def keys(*events):
        for event in events:
            a.call("s1_ui_handle_event", ui, event)

    # Open bar, SET, left to rail, up wraps to SYS, SET, then TRACE.
    keys(0, 7, 3, 1, 7, 2, 2, 2)
    assert panel_text(a, 0) == "B SINGLE M"
    keys(7)
    assert panel_text(a, 1) == "NO HOOK"
    for off in (8, 20):
        a.cpu.mem_write(a.v2 + off, struct.pack("<I", 1))
    assert a.call("flash_sources") == 3
    keys(4)  # held right must not start
    assert panel_text(a, 1) == "NO HOOK"
    a.tick(0xfffffff0)
    keys(7)
    assert panel_text(a, 1) == "STOP"
    keys(9)  # shutter dismisses the menu
    a.key(10, ft.FULL)
    a.cdu(20, w=640, h=480)
    a.cdu(60)
    a.cdu(260)
    a.key(280, up=ft.FULL)
    a.cdu(470)
    keys(0, 7, 2, 2, 2, 7)
    assert [panel_text(a, i) for i in range(1, 4)] == ["RAW JPG", "50", "200/210"]
    keys(7)  # cannot accidentally discard the stopped session
    path = tmp_path / "menu.s1ft"
    a.command("stop", out=path)
    r = ft.analyze(path.read_bytes())
    assert r["session"] == 1 and r["profile"] == "single-m"
    assert r["full_to_first_cdu"] == 50 and r["cdu_gaps"] == [200, 210]
    keys(1, 7, 2)
    assert panel_text(a, 1) == "REPLACE?"
    assert panel_text(a, 2) == "-"
    keys(7)
    assert panel_text(a, 0) == "C MULTI M" and panel_text(a, 1) == "STOP"


def test_arm_review_while_writer_drains():
    a = Arm()
    a.call("ft_panel_press", 1, 3)
    a.key(1, ft.FULL)
    pending = a.call("ft_cdu_begin", ord("A"), 6000 | 4000 << 16, 0)
    a.call("ft_panel_press", 1, 3)
    assert panel_text(a, 2) == "-"
    a.call("ft_cdu_end", pending, 1)
    a.call("ft_panel_press", 1, 3)
    assert panel_text(a, 1) == "CHECK KEY"
    assert panel_text(a, 2) == "-"

def test_real_prepass_shape_stride_is_not_geometry(tmp_path):
    a = Arm()
    a.command("start", profile="single-m")
    for off in (4, 84):
        a.cpu.mem_write(a.v2 + off, struct.pack("<I", 1))
    a.key(10, ft.FULL)
    a.cdu(20, "c", 6000, 1120, prepass=True, y_stride=38400, c_stride=38400)
    a.key(30, up=ft.FULL)
    path = tmp_path / "real-prepass.s1ft"
    a.command("stop", out=path)
    events = ft.decode(path.read_bytes())[1]
    cdu = [e for e in events if e["kind"] == "cdu"]
    assert cdu[0]["status"] == "prepass"
    assert (cdu[0]["width"], cdu[0]["height"]) == (6000, 1120)


def test_bitstream_zero_with_invalid_stride_is_geometry(tmp_path):
    a = Arm()
    a.command("start", profile="single-m")
    for off in (4, 84):
        a.cpu.mem_write(a.v2 + off, struct.pack("<I", 1))
    a.key(10, ft.FULL)
    a.cdu(20, "c", 6000, 1120, bitstream=0, y_stride=38400, c_stride=38400)
    a.key(30, up=ft.FULL)
    path = tmp_path / "invalid-stride.s1ft"
    a.command("stop", out=path)
    events = ft.decode(path.read_bytes())[1]
    cdu = [e for e in events if e["kind"] == "cdu"]
    assert cdu[0]["status"] == "geometry"


def test_flat_clock_is_not_a_measurement():
    r = ft.analyze(capture([], start=70, stop=70))
    assert "flat_clock" in r["issues"]
    assert r["full_to_first_cdu"] is None
    assert r["cdu_gaps"] == []


def test_unknown_tag_is_preserved_but_blocks_metrics():
    unknown = (50, 4, 7, 8, 9)
    raw = capture([DOWN, UP, unknown, MAIN])
    r = ft.analyze(raw)
    assert r["unknown_events"] == 1
    assert "unknown_event_tags" in r["issues"]
    assert r["full_to_first_cdu"] is None
    u = [e for e in r["events"] if e["kind"] == "unknown"][0]
    assert (u["tag"], u["a"], u["b"], u["c"]) == (4, 7, 8, 9)
    r = ft.analyze(raw, allow_unknown=True)
    assert r["full_to_first_cdu"] == 50


def test_panel_small_callback_is_not_named_jpg():
    a = Arm()
    a.call("ft_panel_press", 1, 3)
    a.key(10, ft.FULL)
    a.cdu(20, w=160, h=120)
    a.key(30, up=ft.FULL)
    a.call("ft_panel_press", 1, 3)
    assert panel_text(a, 1) == "SMALL JPG"
    assert panel_text(a, 2) == "-"

def test_site_c_has_a_distinct_counter():
    a = Arm()
    a.cdu(20, "c")
    counts = struct.unpack("<3I", a.read_bytes(a.v2 + 112, 12))
    assert counts == (0, 0, 1)
    a.cdu(30, "a")
    a.cdu(40, "b")
    counts = struct.unpack("<3I", a.read_bytes(a.v2 + 112, 12))
    assert counts == (1, 1, 1)


def test_panel_shows_drain_while_writer_is_pending():
    a = Arm()
    a.call("ft_panel_press", 1, 3)
    a.key(10, ft.FULL)
    pending = a.call("ft_cdu_begin", ord("A"), 6000 | 4000 << 16, 0)
    a.call("ft_panel_press", 1, 3)
    assert panel_text(a, 1) == "DRAIN"
    a.call("ft_cdu_end", pending, 1)
    assert panel_text(a, 1) == "REVIEW"


def test_panel_mode_change_includes_mode_events():
    a = Arm()
    a.call("ft_panel_press", 1, 3)
    a.key(10, mode=13, drive=2)
    a.key(20, mode=13, drive=3, down=ft.FULL, held=ft.FULL)
    a.key(30, mode=13, drive=3, up=ft.FULL)
    a.call("ft_panel_press", 1, 3)
    assert panel_text(a, 1) == "MODE CHANGE"

def test_v2_header_is_additive_and_reports_dropped_stop():
    clean = capture([DOWN, UP, MAIN], version=2)
    r = ft.analyze(clean)
    assert r["version"] == 2 and r["full_to_first_cdu"] == 50
    assert r["dropped_capacity"] == r["dropped_stop"] == 0
    dropped = capture([DOWN, UP, MAIN], version=2, dropped_stop=2)
    r = ft.analyze(dropped)
    assert r["dropped_stop"] == 2
    assert "events_dropped_during_stop" in r["issues"]
    assert r["full_to_first_cdu"] is None


def test_mode_events_distinguish_drive_change_before_shutter():
    mode1 = (20, 3, 0, 0, 13 | (2 << 8))
    mode2 = (50, 3, 0, 0, 13 | (3 << 8))
    r = ft.analyze(capture([mode1, DOWN, UP, mode2, MAIN], version=2))
    assert [(e["t"], e["mode"], e["drive"]) for e in r["mode_changes"]] == [
        (20, 13, 2), (50, 13, 3)]
    assert "mode_or_drive_changed" in r["issues"]
    assert r["full_to_first_cdu"] is None
    duplicate = ft.analyze(capture([mode1, (21, 3, 0, 0, 13 | (2 << 8)),
                                    DOWN, UP, MAIN], version=2))
    assert [(e["t"], e["mode"], e["drive"]) for e in duplicate["mode_changes"]] == [(20, 13, 2)]
    assert "mode_or_drive_changed" not in duplicate["issues"]
    assert duplicate["full_to_first_cdu"] == 50


def test_arm_overflow_reports_capacity_drop(tmp_path):
    a = Arm()
    a.command("start", profile="single-m")
    for i in range(260):
        a.key(i, ft.FULL if i % 2 == 0 else 0, ft.FULL if i % 2 else 0)
    h = a.command("status")
    assert h["overflow"] and h["dropped_capacity"] == 1
    path = tmp_path / "drop-v2.s1ft"
    r = a.command("stop", out=path)
    assert r["version"] == 2 and r["dropped_capacity"] == 1


def test_arm_records_mode_change_before_shutter(tmp_path):
    a = Arm()
    a.command("start", profile="single-m")
    a.key(10, mode=13, drive=2)
    a.key(20, mode=13, drive=3, down=ft.FULL, held=ft.FULL)
    a.key(30, mode=13, drive=3, up=ft.FULL)
    path = tmp_path / "mode.s1ft"
    a.command("stop", out=path)
    events = ft.decode(path.read_bytes())[1]
    modes = [e for e in events if e["kind"] == "mode"]
    assert [(e["t"], e["mode"], e["drive"]) for e in modes] == [(10, 13, 2), (20, 13, 3)]
    r = ft.analyze(path.read_bytes())
    assert "mode_or_drive_changed" in r["issues"]


@pytest.mark.parametrize("restart", [False, True])
def test_stale_reservation_cannot_change_snapshot(restart):
    import unicorn
    a = Arm()
    a.command("start", profile="single-m")
    cpu, regs = a.cpu, a.regs
    active = a.sym["g_flash_trace"] + 20
    seen = []

    def pause_after_read(cpu, addr, size, data):
        if seen:
            cpu.emu_stop()

    read = cpu.hook_add(unicorn.UC_HOOK_MEM_READ, lambda *args: seen.append(True),
                        begin=active, end=active)
    step = cpu.hook_add(unicorn.UC_HOOK_CODE, pause_after_read)
    cpu.reg_write(regs.UC_ARM_REG_SP, STACK_MAIN)
    cpu.reg_write(regs.UC_ARM_REG_LR, RETURN | 1)
    cpu.emu_start(a.sym["ft_cdu_begin"] | 1, RETURN, count=60000)
    cpu.hook_del(read)
    cpu.hook_del(step)
    cpu.ctl_remove_cache(0xE00000, 0xE40000)
    saved = cpu.context_save()
    assert seen and not a.command("status")["writers"]
    a.tick(100)
    a.call("ft_shutdown", sp=STACK_NEST)
    if restart:
        assert a.call("ft_control", 1, 2, 3, sp=STACK_NEST) == 0
    before = a.command("status")
    cpu.context_restore(saved)
    cpu.emu_start(cpu.reg_read(regs.UC_ARM_REG_PC) | 1, RETURN, count=60000)
    assert cpu.reg_read(regs.UC_ARM_REG_PC) == RETURN
    assert cpu.reg_read(regs.UC_ARM_REG_R0) == 0
    assert a.command("status") == before


@pytest.mark.parametrize("flat,expected", [(False, "DROPPED"), (True, "CLOCK")])
def test_panel_rejects_invalid_timing(flat, expected):
    a = Arm()
    a.call("ft_panel_press", 1, 3)
    a.key(0 if flat else 10, ft.FULL)
    a.cdu(0 if flat else 20)
    a.key(0 if flat else 30, up=ft.FULL)
    if not flat:
        a.cpu.mem_write(a.sym["g_flash_trace"] + 56, struct.pack("<I", 1))
    a.call("ft_panel_press", 1, 3)
    assert panel_text(a, 1) == expected
    assert panel_text(a, 2) == panel_text(a, 3) == "-"


@pytest.mark.parametrize("multi", [False, True])
def test_identity_rejects_unreliable_timing(multi):
    events = [DOWN, UP, (120, 1, ft.FULL, 0, 13), (130, *MAIN[1:]),
              (140, 1, ft.FULL << 16, 0, 13)] if multi else [DOWN, UP, MAIN]
    report = ft.analyze(capture(events, version=2, dropped_stop=int(not multi)))
    assert report["full_to_first_cdu"] is None
    assert report["frame_identity"]["complete"] == report["frame_identity"]["measured"] == 0
    frame = report["frames"][-1]
    assert frame["jpeg_tick"] is not None and frame["latency_ticks"] is None
    assert frame["invalid_reasons"]
