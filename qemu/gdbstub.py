"""GDB-remote transport for driving the MC892 board model from tests.

QEMU's own stub speaks this dialect, so a small client is enough. The point of
this module is not convenience: it is that every failure is loud. A transport
that accepts a short reply, a missing acknowledgement or a stray byte turns a
dead board into a plausible-looking trace, which is the one outcome the flash
work must never produce.

Layout note: `P` carries the register value in target byte order, and QEMU's
stub advertises `PacketSize=1000`, so multi-kilobyte images must be chunked.
"""

import socket
import struct

# Advertised by QEMU 8.2.2 in its qSupported reply. The limit counts the whole
# packet, and an `M` write hex-encodes its payload, so a raw byte costs two.
PacketSize = 0x1000
WriteChunk = 0x400   # 0x400 raw bytes -> 0x800 hex chars, plus the header
ReadChunk = 0x400    # 0x400 raw bytes -> 0x800 hex chars, plus the header


class RSPError(Exception):
    """A protocol-level failure the caller must not treat as data."""


class StubClosed(RSPError):
    """The stub closed the connection before finishing a reply."""


class RSP:
    """Minimal GDB-remote client.

    Every method raises instead of returning a partial result. The caller is
    expected to close the socket and kill the child on any RSPError.
    """

    def __init__(self, sock):
        self.sock = sock
        self.pending = bytearray()

    def _fill(self, length):
        while len(self.pending) < length:
            try:
                chunk = self.sock.recv(8192)
            except OSError as exc:
                raise RSPError(f"stub read failed: {exc}") from exc
            if not chunk:
                raise StubClosed("QEMU gdbstub closed")
            self.pending.extend(chunk)

    def send(self, command):
        raw = command.encode()
        frame = b"$" + raw + b"#" + f"{sum(raw) & 0xFF:02x}".encode()
        try:
            self.sock.sendall(frame)
        except OSError as exc:
            raise RSPError(f"stub write failed: {exc}") from exc
        # Skip asynchronous notify bytes, then require an explicit ack.
        while True:
            self._fill(1)
            head = self.pending[0]
            if head in (ord("+"), ord("-")):
                break
            self.pending.pop(0)
        if self.pending.pop(0) != ord("+"):
            raise RSPError(f"bad acknowledgement for {command[:20]!r}")

    def recv(self):
        while True:
            self._fill(1)
            if self.pending[0] != ord("$"):
                # A bare stop byte, or leftover framing; never a payload.
                self.pending.pop(0)
                continue
            while (end := self.pending.find(b"#", 1)) < 0:
                self._fill(len(self.pending) + 1)
            self._fill(end + 3)
            data = bytes(self.pending[1:end])
            checksum = bytes(self.pending[end + 1:end + 3])
            del self.pending[:end + 3]
            if int(checksum, 16) != sum(data) & 0xFF:
                raise RSPError("stub packet checksum mismatch")
            try:
                self.sock.sendall(b"+")
            except OSError as exc:
                raise RSPError(f"stub ack failed: {exc}") from exc
            return data.decode()

    def call(self, command):
        self.send(command)
        return self.recv()

    def regs(self):
        """The raw ARM 'g' packet: r0..r15, f0..f7, fps, cpsr."""
        return bytes.fromhex(self.call("g"))

    def read(self, address, length):
        return chunked_read(lambda at, size: self._read_once(at, size),
                            address, length, limit=ReadChunk)

    def _read_once(self, address, length):
        raw = self.call(f"m{address:x},{length:x}")
        if raw.startswith("E"):
            raise RSPError(f"memory read failed at {address:#x}: {raw}")
        data = bytes.fromhex(raw)
        if len(data) != length:
            raise RSPError(f"short read at {address:#x}: {len(data)}/{length}")
        return data

    def write(self, address, data):
        chunked_write(lambda at, chunk: self._write_once(at, chunk),
                      address, data, limit=WriteChunk)

    def _write_once(self, address, data):
        reply = self.call(f"M{address:x},{len(data):x}:{data.hex()}")
        if reply != "OK":
            raise RSPError(f"memory write failed at {address:#x}: {reply}")


def chunked_read(read, address, length, limit=ReadChunk):
    """Read `length` bytes in `limit`-sized pieces, refusing any short reply."""
    out = bytearray()
    while len(out) < length:
        want = min(length - len(out), limit)
        piece = read(address + len(out), want)
        if len(piece) != want:
            raise RSPError(
                f"short read at {address + len(out):#x}: {len(piece)}/{want}")
        out.extend(piece)
    return bytes(out)


def chunked_write(write, address, data, limit=WriteChunk):
    """Write `data` in `limit`-sized pieces; the first failure aborts."""
    for offset in range(0, len(data), limit):
        write(address + offset, data[offset:offset + limit])


def describe(error, address):
    """Name the failing address so a report can be acted on."""
    return f"{error} (at {address:#010x})"


def reap(child, timeout=5):
    """Terminate a child if it is alive; idempotent and never raises.

    Returns True when this call did the reaping.
    """
    if child is None:
        return False
    if child.poll() is not None:
        return False
    child.terminate()
    try:
        child.wait(timeout=timeout)
    except Exception:
        try:
            child.kill()
            child.wait(timeout=timeout)
        except Exception:
            pass
    return True
