# SPDX-License-Identifier: GPL-2.0-only
"""Run both shipped ARM clients against an isolated card and loopback HTTPS.

No retail firmware, device access, production requests, or real credentials.
The chip services, timing, network adapter and Linux syscalls are simulated.
A real host curl can be used at the execve boundary against a test CA.
"""
from pathlib import Path
import hashlib
import json
import os
import secrets
import shutil
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import zlib

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_INTR
from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R7, UC_ARM_REG_PC,
                               UC_ARM_REG_SP, UC_CPU_ARM_CORTEX_A7)
from arm import CAM, WORK, Core, OUT
from core import syms
from build import ARM_FLAGS, run, tool

sys.path.insert(0, str(OUT.parents[2] / "collector"))
import server
from check_roundtrip import Prefix
import export_agent

BASE = "https://xn--29s59y3n6a.site/flash"
API = "/api/flash/v1/sessions"
HEALTH = "/api/flash/v1/health"
HEALTHY = b'{"ok":true,"service":"s1-flash-collector","api":1}\n200:application/json; charset=utf-8'
MAGIC = b"S1-FLASH-UPLOAD/1\n" + BASE.encode("ascii") + b"\n"
CTRL, DATA, QUEUE = 0x81060000, 0x81070000, WORK+0x18000
UPSTREAM = OUT/"upstream"
SD, OBJ = UPSTREAM/"direct", UPSTREAM/"work/direct"
ROOT_PIN = "96bcec06264976f37460779acf28c5a7cfe8a3c0aae11a8ffcee05c0bddf08c6"
BRIDGE = 0x464c0001
WAIT, IDLE, SENDING, OK, CFG, DENIED, IO, NETWORK, TLS, BAD_ACK, FULL, CLIENT, INVALID, LIMIT = range(14)
CODE = secrets.token_urlsafe(32)
CONFIG = MAGIC + CODE.encode("ascii") + b"\n"
A, B = [(OUT/("simulated-"+tag+".SFT")).read_bytes() for tag in "AB"]
NAME = "FL00000A.SFT"


def list_shim(sdk):
    """Use the real REMOTE callback and a flat VFS directory iterator."""
    with tempfile.TemporaryDirectory(dir=OUT) as d:
        p = Path(d)
        src = p / "list.c"
        src.write_text(r"""
#include "s1_sdk_abi.h"
static int enumerate(const char *path, s1_dir_cb_fn cb, void *ctx) {
    if (path[0]!='B' || path[1]!=':' || path[2]!='\\' || path[3]) return -1;
    const S1DirEntry *q = (const S1DirEntry *)0x03018000u;
    int i = 0;
    for (; q[i].name[0]; ++i) if (!cb(q+i,ctx)) break;
    return i;
}
void test_entry(S1SdkApi *a) { a->fs_dir_list = enumerate; }
_Static_assert(sizeof(S1DirEntry)==80, "dir size");
""", encoding="ascii")
        run(tool("gcc"), *ARM_FLAGS, "-I"+str(sdk/"firmware/abi"), "-nostdlib",
            "-Wl,-Ttext=0x03010000,-e,test_entry", src, "-o", p/"list.elf", cwd=p)
        run(tool("objcopy"), "-O", "binary", p/"list.elf", p/"list.bin", cwd=p)
        return syms(p/"list.elf")["test_entry"], (p/"list.bin").read_bytes()


class Card:
    def __init__(self, shim):
        self.sym = syms(OBJ/"REMOTE.elf")
        self.remote = (SD/"REMOTE.S1P").read_bytes()
        self.c = c = Core(listing=b"REMOTE.S1P\r\nFLASH.S1P\r\n",
                          plugins={"REMOTE.S1P": self.remote})
        c.load()
        c.u.mem_map(CTRL, 0x60000)
        entry, code = shim
        c.u.mem_write(WORK+0x10000, code)
        c.call(entry, c.word(self.sym["g_api"]))
        c.u.mem_write(self.sym["g_bridge_active"], b"\1")
        c.write32(self.sym["g_sta_on"], 1)
        c.write32(self.sym["g_last_wifi_st"], 3)
        self.original = c.fs.copy()
        self.attrs = {}
        self.unstable = False

    def reset(self, files):
        self.c.fs = {**self.original, **{CAM+k:v for k, v in files.items()}}
        self.c.operations.clear()
        self.c.u.mem_write(CTRL, bytes(0x60000))
        self.c.write32(self.sym["g_last_wifi_st"], 3)
        self.c.write32(self.sym["g_sta_on"], 1)
        self.attrs = {}
        self.unstable = False

    def tick(self, u):
        c = self.c
        ctrl = bytes(u.mem_read(CTRL, 420))
        c.u.mem_write(CTRL, ctrl)
        command = c.word(CTRL+232)
        if command == 13:
            listing = b"".join(struct.pack("<64sQI4x", name[3:].encode(), len(body),
                                self.attrs.get(name[3:], 0)) for name, body in c.fs.items())
            c.u.mem_write(QUEUE, listing+bytes(80))
        c.call(self.sym["bridge_sched_tick"], 0)
        assert not c.handles
        if self.unstable and command == 14:
            c.fs[CAM+NAME] = B if c.fs[CAM+NAME] == A else A
        n = c.word(CTRL+248)
        assert n <= 16468
        u.mem_write(CTRL, c.bytes(CTRL, 420))
        if n:
            u.mem_write(DATA, c.bytes(DATA, n))


def ack(body, status=201):
    digest = hashlib.sha256(body).hexdigest()
    msg = dict(ok=True, id=digest, sha256=digest, size=len(body), duplicate=status == 200,
               received_at="2026-12-27T06:00:00.123456Z")
    return server._json_bytes(msg)+f"\n{status}:application/json; charset=utf-8".encode()


class Camera:
    def __init__(self, card, files, cfg=CONFIG, mode=2, reply=None):
        self.rt = card
        self.files = {**files}
        if cfg is not None:
            self.files["FLASH.UPL"] = cfg
        card.reset(self.files)
        self.reply = reply or (lambda _, body, *__: (0, ack(body)))
        self.u = u = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        u.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A7)
        self.elf = (SD/"S1_WEB.ELF").read_bytes()
        assert self.elf == (OBJ/"s1_web.elf").read_bytes()
        assert hashlib.sha256(self.elf).digest() in card.remote
        for text in (b"GET /", b"/api/file", b"/api/ui", b"/api/ls", b"hostapd -B", b" --insecure"):
            assert text not in self.elf
        assert (BASE+API).encode() in self.elf and b"/usr/bin/curl" in self.elf
        u.mem_map(0x10000, 0x40000)
        u.mem_map(CTRL, 0x60000)
        u.mem_map(0x100000, 0x20000)
        u.reg_write(UC_ARM_REG_SP, 0x120000)
        self.entry, phoff = struct.unpack_from("<II", self.elf, 24)
        for i in range(struct.unpack_from("<H", self.elf, 44)[0]):
            typ, off, addr, _, n = struct.unpack_from("<5I", self.elf, phoff+i*32)
            if typ == 1 and n:
                u.mem_write(addr, self.elf[off:off+n])
        self.words(0, 0x52423153, BRIDGE, 1, 1, ord("B"))
        self.words(56, mode, 1)
        u.mem_write(CTRL+128, b"TestWiFi\0")
        u.mem_write(CTRL+160, b"Synthetic123\0")
        u.hook_add(UC_HOOK_INTR, self.syscall)
        self.fds = {i:bytearray() for i in range(3)}
        self.child, self.status, self.posted = None, None, []
        self.probes = 0
        self.health = lambda *_: (0, HEALTHY)
        self.waiting = self.aborted = self.started = False
        self.wifi = True
        self.sleep = 0
        self.on_sleep = None
        self.states = []
        self.success = self.skipped = 0

    def words(self, offset, *values):
        self.u.mem_write(CTRL+offset, struct.pack("<"+"I"*len(values), *values))

    def word(self, offset):
        return struct.unpack("<I", self.u.mem_read(CTRL+offset, 4))[0]

    def cstr(self, p):
        return bytes(self.u.mem_read(p, 512)).split(b"\0")[0].decode()

    def strings(self, p):
        out = []
        for i in range(48):
            arg = struct.unpack("<I", self.u.mem_read(p+i*4, 4))[0]
            if not arg:
                return out
            out.append(self.cstr(arg))
        raise AssertionError("unterminated arguments")

    def fd(self, data):
        k = next(i for i in range(64) if i not in self.fds)
        self.fds[k] = data
        return k

    def exec_curl(self, path, argp, envp):
        args, env = self.strings(argp), self.strings(envp)
        assert self.cstr(path) == args[0] == "/usr/bin/curl"
        assert env == ["LD_LIBRARY_PATH=/usr/pvc/lib"]
        assert CODE not in str(args) and CODE not in str(env)
        assert args[1:3] == ["-q","--silent"]
        assert args[-1] in (BASE+API,BASE+HEALTH)
        assert sum(arg.startswith("https:") for arg in args) == 1
        assert args[args.index("--proto")+1] == "=https" and "--tlsv1.2" in args
        assert not {"-L", "--location", "--insecure", "-k"}.intersection(args)
        assert args[args.index("--max-redirs")+1] == "0"
        def channel(option, prefix):
            value = args[args.index(option)+1]
            assert value.startswith(prefix)
            return bytes(self.fds[int(value[len(prefix):])])
        ca = channel("--cacert", "/proc/self/fd/")
        assert hashlib.sha256(ssl.PEM_cert_to_DER_cert(ca.decode())).hexdigest() == ROOT_PIN
        cfg = bytes(self.fds[0])
        assert CODE.encode() not in self.u.mem_read(DATA, 16468)
        if args[-1] == BASE+HEALTH:
            self.probes += 1
            assert not cfg and not {"--config","--data-binary","--header"}.intersection(args)
            assert all(CODE.encode() not in buf for buf in self.fds.values())
            status, reply = self.health(args, None, cfg, ca)
        else:
            assert args[args.index("--config")+1] == "-"
            body = channel("--data-binary", "@/proc/self/fd/")
            server.validate_sft(body)
            assert cfg == ('header = "Authorization: Bearer '+CODE+'"\n').encode()
            self.posted.append(body)
            status, reply = self.reply(args, body, cfg, ca)
        self.status = status << 8
        self.fds[1].extend(reply)
        context, self.fds, stack = self.child
        self.u.context_restore(context)
        self.u.mem_write(0x100000, stack)
        self.child = None
        return 84

    def syscall(self, u, intr, _):
        assert intr == 2, intr
        num = u.reg_read(UC_ARM_REG_R7)
        a, b, c, *_ = [u.reg_read(UC_ARM_REG_R0+i) for i in range(6)]
        result = 0
        if num == 2:  # detach, stock Wi-Fi command (simulated), or upload
            if not self.started:
                self.started = True
            elif self.word(60) == 3 and self.word(252) == SENDING and len(self.fds) > 5:
                self.child = (u.context_save(), self.fds.copy(), bytes(u.mem_read(0x100000, 0x20000)))
            else:
                self.status = 0
                result = 83
        elif num == 3:
            result = min(c, len(self.fds[a]))
            if result:
                u.mem_write(b, bytes(self.fds[a][:result]))
        elif num == 4:
            self.fds[a].extend(u.mem_read(b, c))
            result = c
        elif num == 5:
            path = self.cstr(a)
            assert path in {"/dev/null", "/dev/mem", "/tmp/s1_wpa.conf"}, path
            if path == "/tmp/s1_wpa.conf":
                assert c == 0o600 and b & 0x80
            result = self.fd(bytearray())
        elif num == 6:
            del self.fds[a]
        elif num == 10:
            assert self.cstr(a) == "/tmp/s1_wpa.conf"
        elif num == 11:
            result = self.exec_curl(a, b, c)
        elif num in (20, 64):
            result = 42
        elif num == 33:
            assert self.cstr(a) == "/dev/wmtWifi"
        elif num == 37:
            assert (a, b) == (84, 9)
            self.aborted = True
            self.waiting = False
            self.status = 9
        elif num == 42:
            pipe = bytearray()
            u.mem_write(a, struct.pack("<II", self.fd(pipe), self.fd(pipe)))
        elif num == 54:
            assert b == 0x8915 and self.cstr(c) == "wlan0"
            if self.wifi:
                u.mem_write(c+20, bytes([192, 0, 2, 3]))
            else:
                result = -1
        elif num == 55:
            assert (b,c) in ((4,0o4000), (1031,32768))
        elif num == 63:
            self.fds[b] = self.fds[a]
            result = b
        elif num == 66:
            pass
        elif num == 114:
            assert a in (83,84) and self.status is not None
            if a == 83 or not self.waiting or not self.posted:
                u.mem_write(b, struct.pack("<I", self.status))
                result = a
        elif num == 158:
            self.rt.tick(u)
        elif num == 162:
            seconds, nanos = struct.unpack("<II", u.mem_read(a,8))
            self.sleep += max(1,seconds*10+nanos//100000000)
            self.words(12, self.word(12)+1)
            self.states.append(self.word(252))
            self.success, self.skipped = self.word(48), self.word(416)
            if self.on_sleep:
                self.on_sleep(self)
            if self.sleep >= self.stop_after:
                u.emu_stop()
        elif num == 172:
            assert (a,b) == (1,9)
        elif num == 192:
            assert b == 0x50000
            result = CTRL
        elif num == 281:
            assert (a,b,c) == (2,2,0)  # no TCP listener
            result = self.fd(bytearray())
        else:
            raise AssertionError(f"unexpected syscall {num} at {u.reg_read(UC_ARM_REG_PC):#x}")
        u.reg_write(UC_ARM_REG_R0, result & 0xffffffff)

    def run(self, stop_after=170):
        self.stop_after = stop_after
        self.u.emu_start(self.entry, 0, count=20_000_000)
        assert self.sleep >= self.stop_after, (self.sleep, self.word(252))
        assert self.word(44) == 0
        assert self.child is None and set(self.fds) == {0,1,2}
        assert not self.rt.c.handles
        for op in self.rt.c.operations:
            if op[0] == "open":
                assert op[2:] == (2,0) and op[1].startswith(CAM)
        return self.word(252)


def capture_pair():
    """Use the shipped FLASH menu once, then shoot two groups without SAVE."""
    c = Core(listing=b"REMOTE.S1P\r\nFLASH.S1P\r\n",
             plugins={"REMOTE.S1P": (SD/"REMOTE.S1P").read_bytes()})
    c.load()
    c.call("s1_ui_open_menu")
    c.button(2)
    c.main("自动闪光采集并存卡")
    c.button(16)
    for frames in (1,3):
        for _ in range(frames):
            c.photo(c.ms+200)
            c.tick(c.ms+60)
        c.tick(c.ms+5200)
    result = {n[3:]:b for n,b in c.fs.items() if n.endswith(".SFT")}
    assert len(result) == 2 and not c.handles
    assert [struct.unpack_from("<I",b,48)[0] for b in result.values()] == [1,3]
    c.call("s1_deinit_run_all",0)
    return result


def loopback(card):
    """Pass the firmware's argv and pipe bytes to real curl, substituting
    only the ephemeral local trust root and destination. Never connect off-host."""
    import zipfile
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        temp = Path(tmp)
        key, cert, root = temp/"key.pem", temp/"cert.pem", temp/"data"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", key, "-out", cert, "-days", "1", "-subj", "/CN=127.0.0.1",
                        "-addext", "subjectAltName=IP:127.0.0.1"], check=True,
                       capture_output=True, timeout=20)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        svc = server.create_server(server.CollectorConfig(host="127.0.0.1", port=0,
                                   data_dir=root, tokens=(CODE,)))
        svc.RequestHandlerClass = Prefix
        svc.socket = ctx.wrap_socket(svc.socket, server_side=True)
        thread = threading.Thread(target=svc.serve_forever, daemon=True)
        thread.start()
        url = f"https://127.0.0.1:{svc.server_address[1]}/flash"+API
        # The MSYS launcher can expand @file itself, losing the binary
        # payload before curl sees it. Use the native Windows CLI for this
        # host-side substitution even with the SDK build tools on PATH.
        curl = (str(Path(os.environ["SystemRoot"])/"System32"/"curl.exe")
                if os.name == "nt" else shutil.which("curl"))
        def post(args, body, cfg, ca, wrong_root=False, wrong_token=False):
            argv = [curl, *args[1:-1], url if body else url.replace(API,HEALTH)]
            channels = []
            def path(data, name):
                if sys.platform.startswith("linux"):
                    rd, wr = os.pipe()
                    channels.append(rd)
                    try:
                        os.set_blocking(wr, False)
                        assert os.write(wr, data) == len(data)
                    finally:
                        os.close(wr)
                    return "/proc/self/fd/"+str(rd)
                p = temp/name
                p.write_bytes(data)
                return str(p)
            try:
                argv[argv.index("--cacert")+1] = path(ca if wrong_root else cert.read_bytes(), "ca.pem")
                if body:
                    argv[argv.index("--data-binary")+1] = "@"+path(body, "sample.SFT")
                env = {k:v for k,v in os.environ.items() if not k.lower().endswith("_proxy")}
                result = subprocess.run(argv, input=cfg.replace(CODE.encode(), b"invalid") if wrong_token else cfg,
                                        capture_output=True, timeout=18, env=env, pass_fds=tuple(channels))
                if wrong_root:
                    assert result.returncode in (51,60), (result.returncode, result.stdout[:90])
                    return 60, b""
                assert result.returncode == 0, result.returncode
                return 0, result.stdout
            finally:
                for fd in channels:
                    os.close(fd)
        try:
            for error, flag in [("wrong_root",TLS), ("wrong_token",DENIED)]:
                cam = Camera(card, {NAME:A}, reply=lambda *a: post(*a, **{error: True}))
                cam.health = cam.reply
                assert cam.run() == flag and not cam.success
                assert len(cam.posted) == int(error == "wrong_token")
            cam = Camera(card, {NAME:A, "FL00000B.SFT":B, "FL00000C.SFT":A}, reply=post)
            result = cam.run(230)
            assert result == OK and cam.success == 3 and cam.posted == [A,B,A], (result,cam.success)
            dest = temp/"analysis.zip"
            assert export_agent.export(root, dest, synthetic=True) == export_agent.verify(dest) == 2
            with zipfile.ZipFile(dest) as z:
                manifest = json.loads(z.read("manifest.json"))
                assert sorted(r["seen_count"] for r in manifest["records"]) == [1,2]
                for body in (A, B):
                    assert z.read("raw/"+hashlib.sha256(body).hexdigest()+".SFT") == body
                assert all(CODE.encode() not in z.read(name) for name in z.namelist())
            print("PASS TLS 1.2, untrusted CA, 401, two 201s, duplicate 200, verified Agent ZIP")
            captured = capture_pair()
            cam = Camera(card, captured, reply=post)
            cam.health = post
            assert cam.run(210) == OK and cam.success == 2 and cam.posted == list(captured.values())
            dest = temp/"auto.zip"
            assert export_agent.export(root,dest,synthetic=True) == export_agent.verify(dest) == 4
            with zipfile.ZipFile(dest) as z:
                for body in captured.values():
                    assert z.read("raw/"+hashlib.sha256(body).hexdigest()+".SFT") == body
            print("PASS auto capture -> card -> direct HTTPS -> verified raw records")
        finally:
            svc.shutdown()
            svc.server_close()
            thread.join(timeout=5)


def negatives(card):
    for failure in ((0,b"login\n200:text/html"),(0,HEALTHY+b"\0"),(6,b""),(60,b"")):
        cam = Camera(card,{NAME:A})
        cam.health = lambda *_: failure
        cam.run(1250)
        assert not cam.posted and cam.probes == (1 if failure[0]==60 else 3)
    cam = Camera(card,{NAME:A})
    cam.health = lambda *_: (0,HEALTHY) if cam.probes > 3 else (6,b"")
    assert cam.run(1700)==OK and cam.probes==4 and cam.posted==[A]
    cam = Camera(card,{})
    cam.run(1200)
    assert not cam.posted and not cam.probes
    print("PASS empty queue, no bearer on health, captive portal, DNS outage and recovery")
    for mode in (0,1,3):
        cam = Camera(card, {NAME:A}, mode=mode)
        cam.run(5)
        assert not cam.probes and not cam.posted and not card.c.operations
    cam = Camera(card, {NAME:A})
    cam.wifi = False
    cam.run(25)
    assert not cam.posted and not card.c.operations
    for config in (None, b"", CONFIG[:-1], CONFIG.replace(b"/flash", b"/bad"),
                   MAGIC+b"bad\nurl=anything\n", MAGIC+b'"\n', MAGIC+b" \n",
                   MAGIC+b"a"*1025+b"\n", MAGIC+b"\0\n"):
        cam = Camera(card, {NAME:A}, cfg=config)
        assert cam.run(3) == CFG and not cam.posted
        assert CODE.encode() not in cam.u.mem_read(DATA, 16468)
    print("PASS off/AP/stop, no DHCP address, missing, malformed or misbound opt-in")
    files = {"FL000001.SFT":A, "FL000002.SFT":B, "FL000003.SFT":A,
             "FL000004.SFT":A, "FL000005.SFT":A, "FLABCDEf.SFT":A, "FL010101.JPG":A,
             "FL0011.SFT":A, "other.SFT":A, "FL000007.SFT":b"\0"*16469,
             "FL000008.SFT":b"\0"*115, "FL000009.SFT":A+b"x", "DCIM":b""}
    cam = Camera(card, files)
    card.attrs = {f"FL00000{i}.SFT":v for i,v in enumerate((16,2,4,8,18),1)}
    assert cam.run(4) == IDLE and not cam.posted
    assert all(op[1] == CAM+"FLASH.UPL" for op in card.c.operations)
    def fix(data):
        return bytes(data[:-4]) + struct.pack("<I",zlib.crc32(data[:-4]))
    bad = [A[:-1]+bytes([A[-1]^1])]
    for offset,value in ((0,0),(4,2),(8,79),(12,33),(16,0),(20,5),(24,3),(48,513),
                         (48,1),(52,256),(64,1),(68,0x20004),(72,16),(76,1),(88,10)):
        x = bytearray(A)
        struct.pack_into("<I",x,offset,value)
        bad.append(fix(x))
    files = {f"FL{i:06X}.SFT":b for i,b in enumerate(bad)}
    cam = Camera(card, {**files,"FLABCDEF.SFT":B})
    assert cam.run(450) == OK and cam.posted == [B] and cam.skipped == len(bad)
    cam = Camera(card, {f"FL{i:06X}.SFT":A for i in range(257)})
    assert cam.run(3) == FULL and not cam.posted
    maximum = bytearray(A[:80]+A[80:112]*512+bytes(4))
    struct.pack_into("<I",maximum,48,512)
    maximum = fix(maximum)
    cam = Camera(card, {NAME:maximum})
    assert cam.run(26) == OK and cam.posted == [maximum] and cam.success == 1
    cam = Camera(card, {NAME:A})
    card.unstable = True
    assert cam.run(430) == IO and not cam.posted
    print("PASS inaccessible files, hidden/dirs, bounds, CRC/header/row errors, queue limit, changed reread")
    for rc, response, want, attempts in (
            (0, ack(A,200), OK,1), (0, ack(B), BAD_ACK,1),
            (0, ack(A).replace(b'"ok":true',b'"ok":false'), BAD_ACK,1),
            (0, ack(A).replace(b'"duplicate":false',b'"duplicate":true'), BAD_ACK,1),
            (0, ack(A).replace(b'"size":',b'"size":1'), BAD_ACK,1),
            (0, ack(A).replace(b'"ok":true',b'"ok":true,"ok":true'), BAD_ACK,1),
            (0, ack(A).replace(b"application/json",b"text/html"), BAD_ACK,1),
            (0, ack(A)+b"\x00", BAD_ACK,1), (0, b"x"*1024, BAD_ACK,1),
            (0, b"{}", BAD_ACK,1), (0, b"\n302:text/html", BAD_ACK,1),
            (0, b"\n403:application/json", DENIED,1), (0, b"\n429:application/json", LIMIT,3),
            (0, b"\n503:application/json", NETWORK,3), (6,b"",NETWORK,3),
            (28,b"",NETWORK,3), (35,b"",TLS,1), (77,b"",TLS,1),
            (127,b"",CLIENT,1), (63,b"",BAD_ACK,1)):
        cam = Camera(card, {NAME:A}, reply=lambda *_: (rc,response))
        result = cam.run(1850 if attempts > 1 else 12)
        assert (result,len(cam.posted),cam.success) == (want,attempts,int(want == OK)), (result,want,attempts)
    print("PASS duplicate, false/malformed/oversized receipts, redirects, denial, throttling, unavailable client, TLS, capped retries")
    cam = Camera(card,{NAME:A})
    cam.waiting = True
    def stop(camera):
        if camera.posted:
            camera.words(56,3)
    cam.on_sleep = stop
    cam.run(16)
    assert cam.aborted and not cam.success and len(cam.posted) == 1 and cam.word(60) == 0
    cam = Camera(card,{NAME:A})
    cam.waiting = True
    cam.run(160)
    assert cam.aborted and not cam.success and cam.word(252) == NETWORK
    cam = Camera(card,{NAME:A})
    cam.on_sleep = lambda c: c.words(56,3) if c.sleep == 1 else None
    cam.run(8)
    assert not cam.posted and cam.word(60) == 0
    cam = Camera(card,{})
    def export_after_join(camera):
        if camera.sleep >= 80:
            card.c.fs[CAM+NAME] = A
    cam.on_sleep = export_after_join
    assert cam.run(320) == OK and cam.posted == [A]
    print("PASS cancellation before/during upload, hung client timeout, new SFT after joining")


def isolation():
    for direct in (False,True):
        base = SD if direct else UPSTREAM
        obj = OBJ if direct else UPSTREAM/"work"
        remote = syms(obj/"REMOTE.elf")
        c = Core(listing=b"REMOTE.S1P\r\nFLASH.S1P\r\n",
                 plugins={"REMOTE.S1P": (base/"REMOTE.S1P").read_bytes()})
        c.load()
        c.u.mem_map(CTRL, 0x60000)
        c.u.mem_write(remote["g_bridge_active"], b"\1")
        c.write32(remote["g_sta_on"], 1)
        c.write32(remote["g_last_wifi_st"], 3)
        c.fs[CAM+"FLASH.UPL"] = CONFIG
        c.operations.clear()
        c.write32(CTRL, 0x52423153, BRIDGE if direct else 18, 1, 1, ord("B"))
        c.write32(CTRL+60, 3)
        c.write32(CTRL+216, 0x82000000, 0x40000)
        for cmd in [2,3,4,5,6,7,8,9,10,11,12,14] if direct else [3,4,5,15]:
            for target in ("A:\\flash.upl", "B:\\FLASH.UPL", "C:\\FlAsH.UpL."):
                c.u.mem_write(CTRL+256, target.encode()+b"\0")
                c.write32(CTRL+224, 1, 0, cmd, 0)
                c.call(remote["bridge_sched_tick"], 0)
                assert c.word(CTRL+228) == 1 and c.word(CTRL+236) in (0xffffffff,0xfffffffc)
                assert not c.operations and not c.handles
        c.call("s1_deinit_run_all", 0)
        if direct:
            assert c.word(CTRL+8) == 0 and c.word(CTRL+56) == 3
    print("PASS web credential isolation, no general RPC in direct profile, shutdown cancels")


def test(card):
    cam = Camera(card, {NAME:A})
    assert cam.run() == OK and cam.posted == [A] and cam.success == 1
    print("PASS ARM STA, two reads, bearer via pipe, verified receipt, no repeat")
    loopback(card)
    negatives(card)
    isolation()


if __name__ == "__main__":
    test(Card(list_shim(Path(sys.argv[1]).resolve())))
