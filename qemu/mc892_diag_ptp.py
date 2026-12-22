#!/usr/bin/env python3
"""Run the opt-in MC892 DIAG_SHIM using retail NAND, UART1 and guest loopback."""

import argparse
from contextlib import ExitStack
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import re
import select
import socket
import struct
import subprocess
import sys
import time

from qemu import mc892_ptp_bridge as ptp
from qemu import mc892_ptp_peer as peer_fsm
from qemu import observe_mc892_boot as boot
from qemu.mc892_usbcharge_sim import jsonl_logger, unix_listener


MODE = "DIAG_SHIM"
UART = 0x7F051000
ZIMAGE_ENTRY = 0x83C00000
DTB = 0x83FFF000
INITRD = 0x83000000
PAGE = 4096
MAX_INITRD = 64 * 1024

# Two-byte magic, kind, stream ID (zero for status/peer), little-endian payload size.
HEADER = struct.Struct("<2sBBH")
MAGIC = b"D4"
OPEN, OPENED, DATA, CLOSE, STATUS, PEER_EVENT, PEER_BUFFER = range(1, 8)
KIND = {OPEN: "open", OPENED: "opened", DATA: "data", CLOSE: "close", STATUS: "status",
        PEER_EVENT: "peer_event", PEER_BUFFER: "peer_buffer"}
STATUS_VALUE = struct.Struct("<Bi")
STATUS_NAMES = (
    "", "uart_ready", "root_mount", "root_switch", "init_exec_error", "loopback",
    "forwarder_pid", "retail_pid1", "psm_socket", "retail_ptpip_executable",
    "retail_ptpip_listening", "diagnostic_ptpip_fork", "diagnostic_ptpip_exec_error",
    "diagnostic_peer_listening", "diagnostic_peer_connected", "diagnostic_peer_buffer",
    "diagnostic_peer_error",
)
CHUNK = 512
MAX_PENDING = 64 * 1024
PTP_TIMEOUT = 12
EVENT_BYTES = peer_fsm.EVENT_BYTES
PEER_BUFFER_SLOT = peer_fsm.PEER_BUFFER_SLOT


def _check_frame(kind, stream, size):
    if stream == 0:
        if (kind == STATUS and size == STATUS_VALUE.size
                or kind == PEER_EVENT and size == EVENT_BYTES
                or kind == PEER_BUFFER and 1 < size <= 1 + PEER_BUFFER_SLOT):
            return
    if 1 <= stream <= 255 and (kind in (OPEN, OPENED) and size == 0
                               or kind == CLOSE and size == 4
                               or kind == DATA and 0 < size <= CHUNK):
        return
    raise ValueError("invalid diagnostic frame kind, stream or length")


def encode_frame(kind, stream, payload=b""):
    _check_frame(kind, stream, len(payload))
    return HEADER.pack(MAGIC, kind, stream, len(payload)) + payload


class FrameDecoder:
    """Decode a sequence of UART frames across arbitrary byte-stream boundaries."""

    def __init__(self):
        self.pending = bytearray()

    def feed(self, data):
        self.pending.extend(data)
        offset = 0
        frames = []
        while len(self.pending) - offset >= HEADER.size:
            magic, kind, stream, size = HEADER.unpack_from(self.pending, offset)
            if magic != MAGIC:
                raise ValueError("invalid diagnostic UART magic")
            _check_frame(kind, stream, size)
            start = offset + HEADER.size
            if len(self.pending) - start < size:
                break
            offset = start + size
            frames.append((kind, stream, bytes(self.pending[start:offset])))
        del self.pending[:offset]
        return frames


@dataclass
class Stream:
    peer: socket.socket
    connected: bool = False
    remote_closed: bool = False
    channel: str | None = None
    from_client: bytearray = field(default_factory=bytearray)
    to_client: bytearray = field(default_factory=bytearray)


class Relay:
    """Forward up to two simultaneous TCP clients over the diagnostic UART."""

    def __init__(self, uart, listener, record, diagnostic_peer=False):
        self.uart, self.listener, self.record = uart, listener, record
        self.uart.setblocking(False)
        self.listener.setblocking(False)
        self.decoder = FrameDecoder()
        self.to_guest = bytearray()
        self.streams = {}
        self.next_id = 1
        self.status = {}
        self.diagnostic_peer = (
            peer_fsm.DiagnosticPeer(self._send_peer_record, self._write_peer_buffer)
            if diagnostic_peer else None
        )

    def _send_peer_record(self, wire):
        event = peer_fsm.decode_record(wire)
        self.record({"event": "diagnostic_peer_event", "direction": "to_retail",
                     "subtype": event.subtype, "control": event.control,
                     "sequence": event.sequence})
        self._queue(PEER_EVENT, 0, wire)

    def _write_peer_buffer(self, slot, container):
        self.record({"event": "diagnostic_peer_buffer_write", "slot": slot,
                     "bytes": len(container)})
        self._queue(PEER_BUFFER, 0, peer_fsm.encode_buffer_frame(slot, container))

    def close(self):
        for stream in self.streams.values():
            stream.peer.close()
        self.streams.clear()

    def _queue(self, kind, stream, payload=b""):
        self.to_guest.extend(encode_frame(kind, stream, payload))
        self.record({"event": "uart_tx", "kind": KIND[kind], "stream": stream,
                     "payload_bytes": len(payload)})

    def _accept(self):
        peer, _ = self.listener.accept()
        if len(self.streams) >= 2 or self.next_id > 255:
            peer.close()
            self.record({"event": "accept_rejected"})
            return
        peer.setblocking(False)
        peer.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        stream = self.next_id
        self.next_id += 1
        self.streams[stream] = Stream(peer)
        self._queue(OPEN, stream)

    def _drop(self, stream, *, notify):
        closed = self.streams.pop(stream)
        closed.peer.close()
        if closed.channel == "command" and self.diagnostic_peer:
            self.diagnostic_peer.disconnect()
        if notify:
            self._queue(CLOSE, stream, bytes(4))

    def _from_guest(self, kind, stream_id, payload):
        self.record({"event": "uart_rx", "kind": KIND[kind], "stream": stream_id,
                     "payload_bytes": len(payload)})
        if kind == STATUS:
            phase, value = STATUS_VALUE.unpack(payload)
            if not 0 < phase < len(STATUS_NAMES):
                raise ValueError("unknown guest diagnostic status")
            name = STATUS_NAMES[phase]
            self.status[name] = value
            self.record({"event": "guest_status", "stage": name, "value": value})
            if name == "diagnostic_peer_buffer" and self.diagnostic_peer:
                address = value & 0xffffffff
                self.diagnostic_peer.set_buffer(address)
                self.record({"event": "diagnostic_peer_buffer", "pa": hex(address),
                             "bytes": 2 * PEER_BUFFER_SLOT})
            return
        if kind == PEER_BUFFER and self.diagnostic_peer:
            slot, container = peer_fsm.decode_buffer_frame(payload)
            self.record({"event": "diagnostic_peer_buffer_read", "slot": slot,
                         "bytes": len(container)})
            self.diagnostic_peer.receive_buffer(slot, container)
            return
        if kind == PEER_EVENT and self.diagnostic_peer:
            try:
                event = peer_fsm.decode_record(payload)
            except ValueError:
                words = [hex(w) for w in peer_fsm.EVENT_HEADER.unpack_from(payload)]
                self.record({"event": "diagnostic_peer_bad_header", "header_words": words})
                raise
            self.record({"event": "diagnostic_peer_event", "direction": "from_retail",
                         "subtype": event.subtype, "control": event.control,
                         "sequence": event.sequence})
            self.diagnostic_peer.receive(payload)
            return
        if kind in (PEER_EVENT, PEER_BUFFER):
            raise ValueError("unexpected guest diagnostic peer frame")
        if kind == OPEN:
            raise ValueError("guest sent a host-only OPEN")
        stream = self.streams.get(stream_id)
        if stream is None:
            return
        if kind == OPENED and not stream.connected and not stream.remote_closed:
            stream.connected = True
        elif kind == DATA and stream.connected and not stream.remote_closed:
            stream.to_client.extend(payload)
            if len(stream.to_client) > MAX_PENDING:
                self.record({"event": "client_queue_full", "stream": stream_id})
                self._drop(stream_id, notify=True)
        elif kind == CLOSE and not stream.remote_closed:
            error, = struct.unpack("<i", payload)
            self.record({"event": "guest_close", "stream": stream_id, "errno": error})
            stream.remote_closed = True
            if not stream.to_client:
                self._drop(stream_id, notify=False)
        else:
            raise ValueError("unexpected guest frame for stream state")

    def _from_client(self, stream_id, stream):
        data = stream.peer.recv(CHUNK)
        if not data:
            self._drop(stream_id, notify=True)
            return
        stream.from_client.extend(data)
        while len(stream.from_client) >= ptp.HEADER.size:
            length, kind = ptp.HEADER.unpack_from(stream.from_client)
            if not ptp.HEADER.size <= length <= CHUNK:
                raise ptp.ProtocolError("invalid diagnostic client packet length")
            if len(stream.from_client) < length:
                return
            packet = bytes(stream.from_client[:length])
            del stream.from_client[:length]
            stream.channel = ptp.check_client_packet(kind, packet[ptp.HEADER.size:], stream.channel)
            event = {"event": "ptpip_request", "stream": stream_id, "channel": stream.channel,
                     "packet_type": kind, "length": length}
            if kind == ptp.OP_REQUEST:
                _, opcode, transaction = ptp.REQUEST.unpack_from(packet, ptp.HEADER.size)
                event.update(opcode=f"{opcode:04x}", transaction=transaction)
                if self.diagnostic_peer:
                    self.diagnostic_peer.expect_operation(packet)
            self.record(event)
            self._queue(DATA, stream_id, packet)

    def step(self, timeout=0.05):
        readable, writable = [self.uart], []
        if len(self.to_guest) < MAX_PENDING:
            readable.append(self.listener)
            readable.extend(s.peer for s in self.streams.values()
                            if s.connected and not s.remote_closed)
        if self.to_guest:
            writable.append(self.uart)
        writable.extend(s.peer for s in self.streams.values() if s.to_client)
        ready, output, _ = select.select(readable, writable, [], timeout)
        if self.uart in ready:
            data = self.uart.recv(4096)
            if not data:
                if self.decoder.pending:
                    raise EOFError("guest UART closed with a partial diagnostic frame")
                raise EOFError("guest UART closed")
            for frame in self.decoder.feed(data):
                self._from_guest(*frame)
        if self.uart in output:
            try:
                sent = self.uart.send(self.to_guest)
            except BlockingIOError:
                sent = 0
            del self.to_guest[:sent]
        if self.listener in ready:
            self._accept()
        for stream_id, stream in list(self.streams.items()):
            try:
                if stream.peer in output:
                    del stream.to_client[:stream.peer.send(stream.to_client)]
                    if not stream.to_client and stream.remote_closed:
                        self._drop(stream_id, notify=False)
                        continue
                if stream.peer in ready and not stream.remote_closed:
                    self._from_client(stream_id, stream)
            except BlockingIOError:
                continue
            except (OSError, ValueError) as error:
                self.record({"event": "client_closed", "stream": stream_id, "reason": str(error)})
                self._drop(stream_id, notify=not stream.remote_closed)


def _cpio_entry(inode, name, mode, data=b"", major=0, minor=0):
    name = name.encode("ascii") + b"\0"
    fields = (inode, mode, 0, 0, 1, 0, len(data), 0, 0, major, minor, len(name), 0)
    entry = b"070701" + "".join(f"{value:08x}" for value in fields).encode("ascii") + name
    return entry + bytes(-len(entry) % 4) + data + bytes(-len(data) % 4)


def initramfs(executable):
    """Build the small newc overlay in RAM. Both device nodes are for the guest."""
    entries = (
        ("dev", 0o40755, b"", 0, 0), ("retail", 0o40755, b"", 0, 0),
        ("dev/mem", 0o20600, b"", 1, 1), ("dev/mtdblock0", 0o60600, b"", 31, 0),
        ("dev/kmsg", 0o20600, b"", 1, 11), ("dev/console", 0o20600, b"", 5, 1),
        ("init", 0o100755, executable, 0, 0), ("TRAILER!!!", 0, b"", 0, 0),
    )
    archive = b"".join(_cpio_entry(n, *entry) for n, entry in enumerate(entries, start=1))
    if len(archive) > MAX_INITRD:
        raise ValueError("diagnostic initramfs exceeds its reserved RAM range")
    return archive


def build_guest(work, compiler, start_ptpip, diagnostic_peer=False):
    source, executable = work / "diag-init.c", work / "diag-init.elf"
    source.write_text(GUEST_SOURCE, encoding="ascii")
    with (work / "compiler.log").open("xb") as log:
        subprocess.run(
            [compiler, "-Os", "-ffreestanding", "-fno-builtin", "-fno-stack-protector",
             "-Wall", "-Wextra", "-Werror", "-march=armv7-a", "-marm", "-mfloat-abi=soft",
             "-nostdlib", "-static", "-no-pie", "-Wl,--build-id=none,-e,_start,-z,noexecstack",
             "-s", f"-DUART_BASE={UART:#x}", f"-DFRAME_CHUNK={CHUNK}",
             f"-DSTART_PTPIP={int(start_ptpip)}", f"-DDIAGNOSTIC_PEER={int(diagnostic_peer)}",
             str(source), "-o", str(executable)],
            cwd=work, stdout=log, stderr=log, check=True, timeout=30,
        )
    archive = initramfs(executable.read_bytes())
    (work / "diag-initramfs.cpio").write_bytes(archive)
    return archive


def _read_ram(rsp, address, length):
    return b"".join(rsp.memory(address + offset, min(1024, length - offset))
                    for offset in range(0, length, 1024))


def _write_ram(rsp, address, data):
    for offset in range(0, len(data), 1024):
        chunk = data[offset:offset + 1024]
        rsp.ok(f"M{address + offset:x},{len(chunk):x}:{chunk.hex()}")
    if _read_ram(rsp, address, len(data)) != data:
        raise OSError(f"DIAG_SHIM RAM readback mismatch at {address:#x}")


def install_overlay(rsp, sock, work, archive, record):
    rsp.call("?")
    rsp.ok("Hc-1")
    rsp.ok(f"Z1,{ZIMAGE_ENTRY:x},4")
    rsp.send("c")
    packet = boot._wait_stop(rsp, sock, 55)
    thread = boot._thread_number(packet)
    regs = rsp.regs(f"{thread:x}")
    if (boot._stop_signal(packet), thread, regs[15], regs[2]) != (5, 4, ZIMAGE_ENTRY, DTB):
        raise RuntimeError(f"unexpected CPU3 zImage handoff: {packet}, PC={regs[15]:#x}, r2={regs[2]:#x}")
    rsp.ok(f"z1,{ZIMAGE_ENTRY:x},4")
    with rsp.physical_mode():
        original = _read_ram(rsp, DTB, PAGE)
        magic, size = struct.unpack_from(">II", original)
        if magic != 0xD00DFEED or not 40 <= size <= PAGE:
            raise ValueError("retail DTB is missing at CPU3 r2")
        stock, patched = work / "retail.dtb", work / "diag.dtb"
        stock.write_bytes(original[:size])
        patched.write_bytes(original[:size])
        end = INITRD + len(archive)
        with (work / "fdtput.log").open("xb") as log:
            for name, address in (("start", INITRD), ("end", end)):
                subprocess.run(["fdtput", "-t", "x", str(patched), "/chosen",
                                f"linux,initrd-{name}", f"{address:x}"],
                               check=True, timeout=5, cwd=work, stdout=log, stderr=log)
        new_dtb = patched.read_bytes()
        if len(new_dtb) > PAGE:
            raise ValueError("DT properties exceed the retail DTB page")
        _write_ram(rsp, INITRD, archive)
        _write_ram(rsp, DTB, new_dtb)
    record({"event": "ram_overlay", "cpu": 3, "pc": hex(ZIMAGE_ENTRY), "dtb": hex(DTB),
            "retail_dtb_sha256": boot.sha256_file(stock), "diag_dtb_sha256": boot.sha256_file(patched),
            "initrd_start": hex(INITRD), "initrd_end": hex(end),
            "initrd_sha256": boot.sha256_file(work / "diag-initramfs.cpio")})
    rsp.send("c")


def _stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _client_probe(relay, work, name, flag, record):
    argv = [sys.executable, "-B", "-m", ptp.__name__, "--port",
            str(relay.listener.getsockname()[1]), "--timeout", str(PTP_TIMEOUT), flag]
    record({"event": "host_probe", "name": name, "argv": argv})
    with (work / f"{name}.stdout").open("xb") as out, (work / f"{name}.stderr").open("xb") as err:
        client = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        try:
            until = time.monotonic() + 3 * PTP_TIMEOUT
            while client.poll() is None and time.monotonic() < until:
                relay.step()
        finally:
            _stop(client)
    record({"event": "host_probe_result", "name": name, "returncode": client.returncode})
    return client.returncode == 0


def _pump_for(relay, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        relay.step()


def _wait_diagnostic_peer(relay, record):
    if relay.diagnostic_peer.ready:
        return
    # The retail receive task can still be polling its first listener when the
    # local stop/start events arrive. Wake that poll without a PTP/IP request.
    port = relay.listener.getsockname()[1]
    record({"event": "diagnostic_peer_tcp_wakeup", "ptpip_payload_bytes": 0})
    with socket.create_connection((ptp.LOOPBACK, port), timeout=2):
        deadline = time.monotonic() + PTP_TIMEOUT
        while not relay.diagnostic_peer.ready and time.monotonic() < deadline:
            relay.step()
    _pump_for(relay, 1)
    if not relay.diagnostic_peer.ready:
        raise TimeoutError("retail ptpip did not acknowledge the diagnostic startup event")


def check_two_transports(relay, record):
    """Measure simultaneous guest TCP connects without sending application data."""
    _pump_for(relay, 1)
    if relay.streams:
        raise RuntimeError("previous PTP clients are still connected")
    port = relay.listener.getsockname()[1]
    with ExitStack() as stack:
        for _ in range(2):
            stack.enter_context(socket.create_connection((ptp.LOOPBACK, port), timeout=2))
        deadline = time.monotonic() + 4
        opened = []
        while time.monotonic() < deadline:
            relay.step()
            opened = [n for n, stream in relay.streams.items() if stream.connected and not stream.remote_closed]
            if len(opened) == 2:
                break
        record({"event": "tcp_transport_check", "streams": opened, "ptpip_payload_bytes": 0})
    _pump_for(relay, 0.2)
    return len(opened)


def _capture_linux(rsp, sock, proc, work):
    boot._wait_stop(rsp, sock, 0)
    with boot._connect(work / "qmp.sock", proc) as monitor, monitor.makefile("rwb") as io:
        with rsp.physical_mode():
            report = boot.linux_printk(boot.GuestRAM(rsp, boot.QMP(io)))
    lines = re.findall(rb"[\x20-\x7e\t]{6,}", report)
    (work / "guest-printk.log").write_bytes(b"\n".join(lines) + b"\n")


def run(args):
    if boot.sha256_file(args.nand) != boot.NAND_SHA256:
        raise ValueError("retail NAND SHA-256 mismatch")
    qemu = str(args.qemu.resolve())
    version = subprocess.run([qemu, "--version"], capture_output=True, text=True, check=True, timeout=5)
    version = version.stdout.splitlines()[0]
    if not re.search(r"\b8\.2\.2\b", version):
        raise ValueError(f"expected QEMU 8.2.2, got {version}")
    work = boot._prepare_output(args.out)
    archive = build_guest(work, args.compiler, args.start_retail_ptpip, args.diagnostic_peer)
    chardev = work / "ptp.sock"
    argv = [qemu, "-M", "mc892", "-smp", "4", "-accel", "tcg,thread=single",
            "-S", "-bios", str(args.nand.resolve()), "-nodefaults", "-display", "none", "-monitor", "none",
            "-qmp", "unix:qmp.sock,server=on,wait=off", "-gdb", "unix:gdb.sock,server=on,wait=off",
            "-serial", "null", "-chardev", f"socket,id=ptp,path={chardev},server=off",
            "-serial", "chardev:ptp", "-serial", "null"]
    if args.uart_audit:
        argv += ["-plugin", str(args.uart_audit.resolve())]
    results = {"mode": MODE, "diagnostic_peer": args.diagnostic_peer,
               "pong": False, "get_device_info": False, "extensions": False,
               "simultaneous_tcp_streams": 0}
    with ExitStack() as stack:
        log = stack.enter_context((work / "events.jsonl").open("x", encoding="utf-8"))
        record = jsonl_logger(log)
        err = stack.enter_context((work / "qemu.stderr").open("xb"))
        unix = stack.enter_context(unix_listener(str(chardev)))
        unix.settimeout(8)
        listener = stack.enter_context(socket.create_server((ptp.LOOPBACK, 0)))
        proc = subprocess.Popen(argv, cwd=work, stdin=subprocess.DEVNULL, stdout=err, stderr=err)
        stack.callback(_stop, proc)
        record({"event": "run", "mode": MODE, "pid": proc.pid, "argv": argv, "qemu_version": version,
                "nand_sha256": boot.NAND_SHA256, "guest_uart": hex(UART),
                "guest_target": "127.0.0.1:15740", "start_retail_ptpip": args.start_retail_ptpip,
                "diagnostic_peer": args.diagnostic_peer})
        try:
            uart = stack.enter_context(unix.accept()[0])
            relay = Relay(uart, listener, record, args.diagnostic_peer)
            stack.callback(relay.close)
            sock = stack.enter_context(boot._connect(work / "gdb.sock", proc))
            rsp = boot.RSP(sock)
            install_overlay(rsp, sock, work, archive, record)
            try:
                deadline = time.monotonic() + args.seconds
                while relay.status.get("retail_ptpip_listening") != 1 and time.monotonic() < deadline:
                    relay.step()
                if "forwarder_pid" in relay.status:
                    if args.diagnostic_peer and relay.status.get("retail_ptpip_listening") == 1:
                        _wait_diagnostic_peer(relay, record)
                    results["pong"] = _client_probe(relay, work, "probe", "--probe-only", record)
                    if results["pong"]:
                        results["simultaneous_tcp_streams"] = 2
                        _pump_for(relay, 1)
                        results["get_device_info"] = _client_probe(
                            relay, work, "device-info", "--device-info-only", record)
                        if args.diagnostic_peer:
                            _pump_for(relay, 1)
                            results["extensions"] = _client_probe(
                                relay, work, "extensions", "--extensions-only", record)
                    elif relay.status.get("retail_ptpip_listening") == 1:
                        results["simultaneous_tcp_streams"] = check_two_transports(relay, record)
            finally:
                results["guest_status"] = relay.status
                try:
                    _capture_linux(rsp, sock, proc, work)
                except (OSError, EOFError, RuntimeError) as error:
                    record({"event": "printk_unavailable", "reason": str(error)})
        except (OSError, EOFError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            results["stop"] = str(error)
            record({"event": "stop", "reason": str(error)})
        finally:
            _stop(proc)
            results["nand_sha256_after"] = boot.sha256_file(args.nand)
            (work / "summary.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
            if results["nand_sha256_after"] != boot.NAND_SHA256:
                raise RuntimeError("NAND changed during DIAG_SHIM")
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True, help="private MC892 QEMU 8.2.2 executable")
    parser.add_argument("--nand", type=Path, required=True, help="pinned read-only retail NAND")
    parser.add_argument("--out", type=Path, required=True, help="new directory outside the worktree")
    parser.add_argument("--compiler", default="arm-none-eabi-gcc")
    parser.add_argument("--uart-audit", type=Path, help="optional read-only QEMU UART MMIO audit plugin")
    parser.add_argument("--start-retail-ptpip", action="store_true",
                        help="try the original ptpip executable if the original init does not start its listener")
    parser.add_argument("--diagnostic-peer", action="store_true",
                        help="give the explicitly started retail ptpip a private synthetic Unix peer")
    parser.add_argument("--seconds", type=float, default=35, help="seconds to wait for the retail listener")
    args = parser.parse_args(argv)
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error("--seconds must be finite and positive")
    if args.diagnostic_peer and not args.start_retail_ptpip:
        parser.error("--diagnostic-peer requires --start-retail-ptpip")
    try:
        results = run(args)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{MODE}: {error}\n")
    print(json.dumps(results))
    completed = results["pong"] and (not args.diagnostic_peer or
                                     results["get_device_info"] and results["extensions"])
    return 0 if completed else 1


# Freestanding Linux ARM EABI. Building an external initramfs needs neither
# access to the firmware container nor an ARM Linux userspace toolchain.
GUEST_SOURCE = r"""
#include <stdint.h>

enum {
    SYS_EXIT = 1, SYS_FORK = 2, SYS_READ = 3, SYS_WRITE = 4, SYS_OPEN = 5, SYS_CLOSE = 6,
    SYS_EXECVE = 11, SYS_CHDIR = 12, SYS_GETPID = 20, SYS_MOUNT = 21, SYS_ACCESS = 33,
    SYS_IOCTL = 54, SYS_CHROOT = 61, SYS_DUP2 = 63, SYS_READLINK = 85, SYS_NANOSLEEP = 162,
    SYS_MMAP2 = 192, SYS_CLOCK_GETTIME = 263, SYS_SOCKET = 281, SYS_BIND = 282,
    SYS_CONNECT = 283, SYS_LISTEN = 284, SYS_ACCEPT = 285, SYS_SEND = 289, SYS_RECV = 291,
    SYS_UNSHARE = 337,
};

enum {
    OPEN = 1, OPENED, DATA, CLOSE, STATUS, PEER_EVENT, PEER_BUFFER,
    UART_READY = 1, ROOT_MOUNT, ROOT_SWITCH, INIT_EXEC_ERROR, LOOPBACK,
    FORWARDER_PID, RETAIL_PID1, PSM_SOCKET, PTP_EXECUTABLE, PTP_LISTENING,
    PTP_FORK, PTP_EXEC_ERROR, PEER_LISTENING, PEER_CONNECTED, PEER_BUFFER_PA, PEER_ERROR,
};

enum {
    DR = 0x00 / 4, FR = 0x18 / 4, IBRD = 0x24 / 4, FBRD = 0x28 / 4,
    LCR_H = 0x2c / 4, CR = 0x30 / 4, IMSC = 0x38 / 4, ICR = 0x44 / 4,
    RXFE = 0x10, TXFF = 0x20, HEADER_SIZE = 6,
    PENDING = 8192, EINTR = 4, EAGAIN = 11, ENOBUFS = 105,
    AF_INET = 2, SOCK_STREAM = 1, MSG_DONTWAIT = 0x40, MSG_NOSIGNAL = 0x4000,
    AF_UNIX = 1, SOCK_NONBLOCK = 0x800, EVENT_BYTES = 488,
    PEER_DATA_MAX = 256, PEER_RESP_OFFSET = 256, PEER_RESP_MAX = 128,
    PEER_CMD_OFFSET = 384, PEER_CMD_BYTES = 32,
};
static volatile uint32_t *uart;
static const char retail_init[] = "/sbin/init";
static const char ptpip[] = "/usr/pvc/bin/ptpip";
static const char psm_socket[] = "/tmp/unix_sockstream_ptpip";

#define PTR(x) ((uintptr_t)(x))
#define CALL(n, a, b, c) syscall6(n, a, b, c, 0, 0, 0)

static inline long syscall6(long n, long a, long b, long c, long d, long e, long f)
{
    register long nr asm("r7") = n;
    register long r0 asm("r0") = a;
    register long r1 asm("r1") = b;
    register long r2 asm("r2") = c;
    register long r3 asm("r3") = d;
    register long r4 asm("r4") = e;
    register long r5 asm("r5") = f;
    asm volatile("svc 0" : "+r"(r0) : "r"(nr), "r"(r1), "r"(r2), "r"(r3),
                 "r"(r4), "r"(r5) : "memory", "cc");
    return r0;
}

static void put(uint8_t byte)
{
    while (uart[FR] & TXFF) {}
    uart[DR] = byte;
}

static void frame(unsigned kind, unsigned stream, const uint8_t *data, unsigned size)
{
    put('D');
    put('4');
    put(kind);
    put(stream);
    put(size);
    put(size >> 8);
    for (unsigned i = 0; i < size; i++) {
        put(data[i]);
    }
}

static void status(unsigned phase, int value)
{
    if (uart) {
        uint32_t word = value;
        uint8_t payload[] = {phase, word, word >> 8, word >> 16, word >> 24};
        frame(STATUS, 0, payload, sizeof(payload));
    }
}

static void kernel_note(const char *message, unsigned length)
{
    long fd = CALL(SYS_OPEN, PTR("/dev/kmsg"), 1, 0);
    if (fd >= 0) {
        CALL(SYS_WRITE, fd, PTR(message), length);
        CALL(SYS_CLOSE, fd, 0, 0);
    }
}
#define KERNEL_NOTE(text) kernel_note("<5>DIAG_SHIM " text "\n", sizeof("<5>DIAG_SHIM " text "\n") - 1)

static void map_uart(void)
{
    long fd = CALL(SYS_OPEN, PTR("/dev/mem"), 0x1002, 0); /* O_RDWR | O_DSYNC */
    if (fd < 0) {
        KERNEL_NOTE("open /dev/mem failed");
        return;
    }
    unsigned long mapping = syscall6(SYS_MMAP2, 0, 4096, 3, 1, fd, UART_BASE >> 12);
    CALL(SYS_CLOSE, fd, 0, 0);
    if (mapping >= (unsigned long)-4095) {
        KERNEL_NOTE("mmap UART1 failed");
        return;
    }
    uart = (volatile uint32_t *)mapping;
    uart[CR] = 0;
    uart[IMSC] = 0;
    uart[ICR] = 0x7ff;
    uart[IBRD] = 7;
    uart[FBRD] = 21;
    uart[LCR_H] = 0x70; /* 8N1 with FIFO, distinct from retail USBCHARGE on ch2. */
    uart[CR] = 0x301;
    status(UART_READY, uart[0xfe0 / 4] & 0xff);
}

static long loopback_up(void)
{
    struct {
        char name[16];
        uint16_t flags;
        char reserved[14];
    } ifreq = {"lo", 0, {0}};
    long fd = CALL(SYS_SOCKET, AF_INET, SOCK_STREAM, 0);
    if (fd < 0) {
        return fd;
    }
    long result = CALL(SYS_IOCTL, fd, 0x8913, PTR(&ifreq)); /* SIOCGIFFLAGS */
    if (result == 0 && !(ifreq.flags & 1)) {
        ifreq.flags |= 1;
        result = CALL(SYS_IOCTL, fd, 0x8914, PTR(&ifreq)); /* SIOCSIFFLAGS, IFF_UP */
    }
    CALL(SYS_CLOSE, fd, 0, 0);
    return result;
}

struct stream {
    unsigned id;
    int fd;
    unsigned pending;
    uint8_t buffer[PENDING];
};
static struct stream channels[2];

/* Share the nonblocking Unix/TCP write path. The caller owns failure reporting. */
static long send_pending(struct stream *stream)
{
    if (!stream->pending) {
        return 0;
    }
    long sent = syscall6(SYS_SEND, stream->fd, PTR(stream->buffer), stream->pending,
                         MSG_DONTWAIT | MSG_NOSIGNAL, 0, 0);
    if (sent <= 0) {
        return sent == -EINTR || sent == -EAGAIN ? 0 : sent;
    }
    stream->pending -= sent;
    for (unsigned i = 0; i < stream->pending; i++) {
        stream->buffer[i] = stream->buffer[i + sent];
    }
    return sent;
}

#if DIAGNOSTIC_PEER
static int peer_listener = -1;
static struct stream peer = {.fd = -1};
static volatile uint8_t *peer_buffer;

static long setup_peer(void)
{
    long rc = CALL(SYS_UNSHARE, 0x20000, 0, 0); /* CLONE_NEWNS */
    if (rc < 0) {
        return rc;
    }
    rc = syscall6(SYS_MOUNT, 0, PTR("/"), 0, 0x44000, 0, 0); /* MS_REC | MS_PRIVATE */
    if (rc < 0) {
        return rc;
    }
    rc = syscall6(SYS_MOUNT, PTR("tmpfs"), PTR("/tmp"), PTR("tmpfs"), 0, PTR("mode=0700"), 0);
    if (rc < 0) {
        return rc;
    }

    long icsm = CALL(SYS_OPEN, PTR("/dev/icsm"), 2, 0);
    if (icsm < 0) {
        return icsm;
    }
    uint32_t block[5] = {1, 0, 0, 0, 0};
    rc = CALL(SYS_IOCTL, icsm, 0xc0145d01, PTR(block)); /* Allocate one Linux ICSM block. */
    CALL(SYS_CLOSE, icsm, 0, 0);
    if (rc < 0) {
        return rc;
    }
    uint32_t address = block[1];
    if (address < 0x80005000 || address >= 0x80006000 || address % 512 || block[2] != 512) {
        return -22;
    }
    long mem = CALL(SYS_OPEN, PTR("/dev/mem"), 0x1002, 0);
    if (mem < 0) {
        return mem;
    }
    unsigned long mapping = syscall6(SYS_MMAP2, 0, 4096, 3, 1, mem, address >> 12);
    CALL(SYS_CLOSE, mem, 0, 0);
    if (mapping >= (unsigned long)-4095) {
        return (long)mapping;
    }
    peer_buffer = (volatile uint8_t *)mapping + (address & 4095);

    static const struct {
        uint16_t family;
        char path[sizeof(psm_socket)];
    } local = {AF_UNIX, "/tmp/unix_sockstream_ptpip"};
    long fd = CALL(SYS_SOCKET, AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK, 0);
    if (fd < 0) {
        return fd;
    }
    rc = CALL(SYS_BIND, fd, PTR(&local), sizeof(local));
    if (rc == 0) {
        rc = CALL(SYS_LISTEN, fd, 1, 0);
    }
    if (rc < 0) {
        CALL(SYS_CLOSE, fd, 0, 0);
        return rc;
    }
    peer_listener = fd;
    status(PEER_BUFFER_PA, address);
    return 0;
}

static void receive_peer_frame(unsigned kind, const uint8_t *data, unsigned size)
{
    if (peer.fd < 0) {
        status(PEER_ERROR, -107); /* ENOTCONN */
        return;
    }
    if (kind == PEER_BUFFER) {
        unsigned slot = data[0];
        unsigned offset = slot == 0 ? 0 : PEER_RESP_OFFSET;
        unsigned limit = slot == 0 ? PEER_DATA_MAX : PEER_RESP_MAX;
        if (slot > 1 || size - 1 > limit) {
            status(PEER_ERROR, -22);
            return;
        }
        for (unsigned n = 1; n < size; n++) {
            peer_buffer[offset + n - 1] = data[n];
        }
    } else if (size > PENDING - peer.pending) {
        status(PEER_ERROR, -ENOBUFS);
    } else {
        for (unsigned n = 0; n < size; n++) {
            peer.buffer[peer.pending++] = data[n];
        }
    }
}

static unsigned pump_peer(void)
{
    static uint8_t event[EVENT_BYTES];
    static unsigned used;
    if (peer_listener < 0) {
        return 0;
    }
    if (peer.fd < 0) {
        long fd = CALL(SYS_ACCEPT, peer_listener, 0, 0);
        if (fd < 0) {
            return 0;
        }
        peer.fd = fd;
        status(PEER_CONNECTED, 1);
    }
    long sent = send_pending(&peer);
    long count = sent < 0 ? sent : syscall6(SYS_RECV, peer.fd, PTR(event + used),
                                            sizeof(event) - used, MSG_DONTWAIT, 0, 0);
    if (count > 0) {
        used += count;
        if (used == sizeof(event)) {
            uint32_t control = event[4] | ((uint32_t)event[5] << 8)
                               | ((uint32_t)event[6] << 16) | ((uint32_t)event[7] << 24);
            uint32_t subtype = event[16] | ((uint32_t)event[17] << 8)
                               | ((uint32_t)event[18] << 16) | ((uint32_t)event[19] << 24);
            if (control == 0 && subtype == 0x0d) {
                uint8_t cmd[1 + PEER_CMD_BYTES];
                cmd[0] = 2;
                for (unsigned i = 0; i < PEER_CMD_BYTES; i++) {
                    cmd[1 + i] = peer_buffer[PEER_CMD_OFFSET + i];
                }
                frame(PEER_BUFFER, 0, cmd, sizeof(cmd));
            }
            frame(PEER_EVENT, 0, event, sizeof(event));
            used = 0;
        }
        return 1;
    }
    if (count != -EINTR && count != -EAGAIN) {
        status(PEER_ERROR, count);
        CALL(SYS_CLOSE, peer.fd, 0, 0);
        peer.fd = -1;
        peer.pending = used = 0;
    }
    return sent > 0;
}
#endif

static void closed(unsigned id, unsigned error)
{
    uint8_t payload[] = {error, error >> 8, error >> 16, error >> 24};
    frame(CLOSE, id, payload, sizeof(payload));
}

static void drop(struct stream *stream)
{
    CALL(SYS_CLOSE, stream->fd, 0, 0);
    stream->id = 0;
    stream->pending = 0;
}

static void open_stream(unsigned id)
{
    struct stream *slot = 0;
    for (unsigned i = 0; i < 2; i++) {
        if (channels[i].id == id) {
            return;
        }
        if (channels[i].id == 0) {
            slot = &channels[i];
        }
    }
    if (!slot) {
        closed(id, ENOBUFS);
        return;
    }
    static const uint8_t sockaddr[] = {2, 0, 0x3d, 0x7c, 127, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0};
    long fd = CALL(SYS_SOCKET, AF_INET, SOCK_STREAM, 0);
    if (fd < 0) {
        closed(id, -fd);
        return;
    }
    long result = CALL(SYS_CONNECT, fd, PTR(sockaddr), sizeof(sockaddr));
    if (result < 0) {
        CALL(SYS_CLOSE, fd, 0, 0);
        closed(id, -result);
        return;
    }
    slot->id = id;
    slot->fd = fd;
    frame(OPENED, id, 0, 0);
}

static void receive_frame(unsigned kind, unsigned id, const uint8_t *data, unsigned size)
{
#if DIAGNOSTIC_PEER
    if (id == 0) {
        receive_peer_frame(kind, data, size);
        return;
    }
#endif
    if (kind == OPEN) {
        open_stream(id);
        return;
    }
    for (unsigned i = 0; i < 2; i++) {
        struct stream *stream = &channels[i];
        if (stream->id != id) {
            continue;
        }
        if (kind == CLOSE) {
            drop(stream);
        } else if (size > PENDING - stream->pending) {
            closed(id, ENOBUFS);
            drop(stream);
        } else {
            for (unsigned n = 0; n < size; n++) {
                stream->buffer[stream->pending++] = data[n];
            }
        }
        return;
    }
}

static unsigned from_uart(void)
{
    static uint8_t wire[HEADER_SIZE + FRAME_CHUNK];
    static unsigned used, total;
    unsigned read = 0;
    while (read < sizeof(wire) && !(uart[FR] & RXFE)) {
        uint8_t byte = uart[DR];
        read++;
        if ((used == 0 && byte != 'D') || (used == 1 && byte != '4')) {
            used = (byte == 'D');
            continue;
        }
        wire[used++] = byte;
        if (used == HEADER_SIZE) {
            unsigned kind = wire[2];
            unsigned size = wire[4] | (wire[5] << 8);
            int valid = wire[3] != 0 && ((kind == OPEN && size == 0) || (kind == CLOSE && size == 4)
                                         || (kind == DATA && size > 0 && size <= FRAME_CHUNK));
#if DIAGNOSTIC_PEER
            valid |= wire[3] == 0 && ((kind == PEER_EVENT && size == EVENT_BYTES)
                                      || (kind == PEER_BUFFER && size > 1 && size <= 1 + PEER_DATA_MAX));
#endif
            if (!valid) {
                used = 0;
                continue;
            }
            total = HEADER_SIZE + size;
        }
        if (used >= HEADER_SIZE && used == total) {
            receive_frame(wire[2], wire[3], wire + HEADER_SIZE, used - HEADER_SIZE);
            used = 0;
        }
    }
    return read;
}

static unsigned pump_tcp(struct stream *stream)
{
    if (!stream->id) {
        return 0;
    }
    long sent = send_pending(stream);
    if (sent < 0) {
        closed(stream->id, -sent);
        drop(stream);
        return 1;
    }
    uint8_t data[FRAME_CHUNK];
    long count = syscall6(SYS_RECV, stream->fd, PTR(data), sizeof(data), MSG_DONTWAIT, 0, 0);
    if (count > 0) {
        frame(DATA, stream->id, data, count);
        return 1;
    }
    if (count != -EINTR && count != -EAGAIN) {
        closed(stream->id, -count);
        drop(stream);
        return 1;
    }
    return sent > 0;
}

static int matches(const char *data, const char *key, unsigned bytes)
{
    for (unsigned i = 0; i < bytes; i++) {
        if (data[i] != key[i]) {
            return 0;
        }
    }
    return 1;
}

static long listening(void)
{
    char data[4096];
    static const char ipv4_any[] = " 00000000:3D7C 00000000:0000 0A ";
    static const char ipv4_loopback[] = " 0100007F:3D7C 00000000:0000 0A ";
    long fd = CALL(SYS_OPEN, PTR("/proc/net/tcp"), 0, 0);
    if (fd < 0) {
        return fd;
    }
    long size = CALL(SYS_READ, fd, PTR(data), sizeof(data));
    CALL(SYS_CLOSE, fd, 0, 0);
    if (size < 0) {
        return size;
    }
    for (long i = 0; i + (long)sizeof(ipv4_any) <= size; i++) {
        if (matches(data + i, ipv4_any, sizeof(ipv4_any) - 1)
            || matches(data + i, ipv4_loopback, sizeof(ipv4_loopback) - 1)) {
            return 1;
        }
    }
    return 0;
}

static void changed(unsigned phase, long actual, long *previous)
{
    if (actual != *previous) {
        status(phase, actual);
        *previous = actual;
    }
}

static void sample(long now)
{
    static long prev_init = -4096, prev_psm = -4096, prev_ptp = -4096, prev_listen = -4096;
    char exe[16];
    long bytes = CALL(SYS_READLINK, PTR("/proc/1/exe"), PTR(exe), sizeof(exe));
    long init = bytes < 0 ? bytes : (bytes == (long)sizeof(retail_init) - 1
        && matches(exe, retail_init, sizeof(retail_init) - 1));
    changed(RETAIL_PID1, init, &prev_init);
#if DIAGNOSTIC_PEER
    const char *stock_socket = "/proc/1/root/tmp/unix_sockstream_ptpip";
#else
    const char *stock_socket = psm_socket;
#endif
    changed(PSM_SOCKET, CALL(SYS_ACCESS, PTR(stock_socket), 0, 0), &prev_psm);
    changed(PTP_EXECUTABLE, CALL(SYS_ACCESS, PTR(ptpip), 1, 0), &prev_ptp);
    changed(PTP_LISTENING, listening(), &prev_listen);
#if START_PTPIP
    static long available_at = -1;
    static int attempted;
    if (prev_ptp == 0 && available_at < 0) {
        available_at = now;
    }
    if (!attempted && prev_psm == 0 && available_at >= 0 && now - available_at >= 5 && prev_listen == 0) {
        attempted = 1;
#if DIAGNOSTIC_PEER
        long rc = setup_peer();
        status(PEER_LISTENING, rc);
        if (rc < 0) {
            return;
        }
#endif
        long pid = CALL(SYS_FORK, 0, 0, 0);
        if (pid == 0) {
#if DIAGNOSTIC_PEER
            if (peer_listener >= 0) {
                CALL(SYS_CLOSE, peer_listener, 0, 0);
            }
#endif
            /* Keep ptpip's IPC socket off FD 1 so glibc printf() cannot corrupt it. */
            long null_fd = CALL(SYS_OPEN, PTR("/dev/null"), 2, 0);
            if (null_fd >= 0) {
                for (unsigned fd = 0; fd < 3; fd++) {
                    if (null_fd != (long)fd) {
                        CALL(SYS_DUP2, null_fd, fd, 0);
                    }
                }
                if (null_fd >= 3) {
                    CALL(SYS_CLOSE, null_fd, 0, 0);
                }
            }
            const char *argv[] = {ptpip, 0};
            const char *env[] = {"HOME=/", "TERM=linux", "LD_LIBRARY_PATH=/usr/pvc/lib", 0};
            status(PTP_EXEC_ERROR, CALL(SYS_EXECVE, PTR(ptpip), PTR(argv), PTR(env)));
            CALL(SYS_EXIT, 1, 0, 0);
        }
        status(PTP_FORK, pid);
    }
#else
    (void)now;
#endif
}

static __attribute__((noreturn)) void forward(void)
{
    status(FORWARDER_PID, CALL(SYS_GETPID, 0, 0, 0));
    status(LOOPBACK, loopback_up());
    const long idle[] = {0, 1000000};
    long last_sample = -1;
    for (;;) {
        unsigned activity = from_uart();
        for (unsigned i = 0; i < 2; i++) {
            activity += pump_tcp(&channels[i]);
        }
#if DIAGNOSTIC_PEER
        activity += pump_peer();
#endif
        long now[2];
        if (CALL(SYS_CLOCK_GETTIME, 1, PTR(now), 0) == 0 && now[0] != last_sample) {
            last_sample = now[0];
            sample(last_sample);
        }
        if (!activity) {
            CALL(SYS_NANOSLEEP, PTR(idle), 0, 0);
        }
    }
}

__attribute__((noreturn)) void _start(void)
{
    map_uart();
    long result = syscall6(SYS_MOUNT, PTR("/dev/mtdblock0"), PTR("/retail"), PTR("squashfs"),
                           1, 0, 0); /* MS_RDONLY */
    status(ROOT_MOUNT, result);
    if (result == 0) {
        result = CALL(SYS_CHDIR, PTR("/retail"), 0, 0);
    }
    if (result == 0) {
        result = syscall6(SYS_MOUNT, PTR("."), PTR("/"), 0, 8192, 0, 0); /* MS_MOVE */
    }
    if (result == 0) {
        result = CALL(SYS_CHROOT, PTR("."), 0, 0);
    }
    status(ROOT_SWITCH, result);
    if (result == 0) {
        if (uart && CALL(SYS_FORK, 0, 0, 0) == 0) {
            forward();
        }
        const char *argv[] = {"init", 0};
        const char *env[] = {"HOME=/", "TERM=linux", 0};
        status(INIT_EXEC_ERROR, CALL(SYS_EXECVE, PTR(retail_init), PTR(argv), PTR(env)));
    }
    KERNEL_NOTE("retail init handoff failed");
    CALL(SYS_EXIT, 1, 0, 0);
    __builtin_unreachable();
}
"""


if __name__ == "__main__":
    sys.exit(main())
