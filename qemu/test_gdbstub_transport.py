"""Failure paths of the GDB-remote transport used by the board trace tests.

The board cases in `test_flash_trace_board.py` need a live MC892 model. These
cases cover the transport itself against a scripted fake stub, so a broken
timeout, a truncated reply or a leaked QEMU process is caught without one.

Each case names the failure it pins down. They are all consequences of the same
rule: a transport that silently accepts a short reply turns a dead board into a
plausible-looking trace.
"""

import socket
import struct
import threading
import unittest

from qemu.gdbstub import (
    PacketSize, RSP, RSPError, ReadChunk, StubClosed, WriteChunk, chunked_read,
    chunked_write, describe,
)


class FakeStub:
    """A scripted GDB-remote peer that records what the client sent."""

    def __init__(self, *, ack=True, replies=(), close_after=0, prefix=b""):
        self.ack = ack
        self.replies = list(replies)
        self.close_after = close_after
        self.prefix = prefix
        self.received = []
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.thread.join(timeout=5)
        self.server.close()
        return False

    def _serve(self):
        try:
            peer, _ = self.server.accept()
        except OSError:
            return
        with peer:
            sent = 0
            while True:
                try:
                    data = peer.recv(4096)
                except OSError:
                    return
                if not data:
                    return
                for _ in range(data.count(b"$")):
                    self.received.append(data)
                    if self.ack:
                        peer.sendall(b"+")
                    if sent >= len(self.replies) or sent >= self.close_after > 0:
                        return
                    payload = self.replies[sent].encode()
                    peer.sendall(self.prefix + b"$" + payload + b"#"
                                 + f"{sum(payload) & 0xFF:02x}".encode())
                    sent += 1
                    self.prefix = b""


def connect(port, timeout=5):
    return socket.create_connection(("127.0.0.1", port), timeout)


class RSPTests(unittest.TestCase):
    def test_a_missing_acknowledgement_is_an_error_not_a_retry(self):
        """Without '+' the client must stop; resending would duplicate an M write."""
        with FakeStub(ack=False, replies=["OK"]) as stub:
            with connect(stub.port) as sock:
                sock.settimeout(2)
                rsp = RSP(sock)
                with self.assertRaises(RSPError):
                    rsp.call("qSupported")
        self.assertEqual(len(stub.received), 1)

    def test_a_closed_stub_raises_stub_closed(self):
        """EOF mid-reply must not look like an empty successful answer."""
        with FakeStub(replies=[], close_after=1) as stub:
            with connect(stub.port) as sock:
                sock.settimeout(2)
                rsp = RSP(sock)
                with self.assertRaises(StubClosed):
                    rsp.call("qSupported")

    def test_a_bad_checksum_is_rejected(self):
        """A corrupted payload must never reach the caller."""
        with socket.socket() as server_side:
            server = socket.socket()
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            port = server.getsockname()[1]
            result = {}

            def serve():
                peer, _ = server.accept()
                with peer:
                    peer.recv(4096)
                    peer.sendall(b"+")
                    peer.sendall(b"$OK#00")  # checksum of b"OK" is 0x9c

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                with connect(port) as sock:
                    sock.settimeout(2)
                    with self.assertRaises(RSPError):
                        RSP(sock).call("qSupported")
            finally:
                thread.join(timeout=5)
                server.close()
        self.assertEqual(result, {})

    def test_a_stray_stop_byte_before_reply_is_skipped(self):
        """QEMU emits a bare stop byte when the target halts; it is not a packet."""
        with FakeStub(replies=["OK"], prefix=b"\x05") as stub:
            with connect(stub.port) as sock:
                sock.settimeout(2)
                self.assertEqual(RSP(sock).call("m0,4"), "OK")


class ChunkingTests(unittest.TestCase):
    def test_read_splits_at_the_advertised_packet_size(self):
        """A 29236-byte image read must not exceed the stub's packet size."""
        payload = bytes(range(256)) * 8
        asks = []

        def read(address, length):
            asks.append(length)
            return payload[:length]

        out = chunked_read(read, 0x1000, len(payload), limit=ReadChunk)
        self.assertEqual(out, payload)
        self.assertTrue(all(ask <= ReadChunk for ask in asks), asks)
        # A hex-encoded reply doubles in size, so the raw chunk must stay small.
        self.assertLessEqual(ReadChunk * 2 + 16, PacketSize)

    def test_write_budget_accounts_for_hex_encoding(self):
        """An M packet carries two hex chars per byte; the chunk must fit."""
        self.assertLessEqual(WriteChunk * 2 + 32, PacketSize)
        calls = []
        chunked_write(lambda at, chunk: calls.append(len(chunk)),
                      0x1000, b"\x00" * (WriteChunk * 3 + 5), limit=WriteChunk)
        self.assertEqual(calls, [WriteChunk, WriteChunk, WriteChunk, 5])

    def test_a_short_read_raises_instead_of_returning_less(self):
        """Returning fewer bytes would let a truncated trace look complete."""
        with self.assertRaises(RSPError):
            chunked_read(lambda address, length: b"\x00" * (length - 1),
                         0x1000, 32)

    def test_write_is_all_or_nothing(self):
        """A failed chunk must be reported, never silently skipped."""
        calls = []

        def write(address, data):
            calls.append((address, len(data)))
            if len(calls) == 2:
                raise RSPError("boom")

        with self.assertRaises(RSPError):
            chunked_write(write, 0x1000, b"\xaa" * 40, limit=16)
        self.assertEqual([c[1] for c in calls], [16, 16])

    def test_describe_names_the_failing_address(self):
        """A diagnosis without an address cannot be acted on."""
        message = describe(RSPError("boom"), 0x00E040AC)
        self.assertIn("00e040ac", message.lower())


class LeakTests(unittest.TestCase):
    def test_stop_is_idempotent_and_reaps_the_child(self):
        """The 20 leaked mc892 processes from one bad run must not recur."""
        from qemu.gdbstub import reap

        class Child:
            def __init__(self):
                self.killed = []

            def poll(self):
                return None if not self.killed else 0

            def terminate(self):
                self.killed.append("terminate")

            def wait(self, timeout=None):
                if not self.killed:
                    raise AssertionError("wait before terminate")
                return 0

            def kill(self):
                self.killed.append("kill")

        child = Child()
        self.assertTrue(reap(child))
        self.assertEqual(child.killed, ["terminate"])
        self.assertFalse(reap(child))
        self.assertEqual(child.killed, ["terminate"])


if __name__ == "__main__":
    unittest.main()
