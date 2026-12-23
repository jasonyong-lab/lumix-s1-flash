#!/usr/bin/env python3
"""MC892 PL011 channel 2 byte-stream peer for the STM32 USBCHARGE MCU."""

import argparse
from contextlib import ExitStack, contextmanager
import json
import os
import selectors
import socket
import sys
import time


LONG_COMMANDS = {0x07, 0x18, 0x20, 0x21, 0x22, 0x23}
REPLY_LENGTHS = {
    command: 1 for command in range(0x24) if command != 0x06
}
REPLY_LENGTHS.update({
    0x00: 10, 0x01: 3, 0x02: 3, 0x03: 5, 0x08: 5,
    0x0C: 7, 0x14: 5, 0x15: 3, 0x17: 2, 0x1F: 17,
})
REQUEST_LENGTHS = {
    command: 8 if command in LONG_COMMANDS else 4 for command in REPLY_LENGTHS
}
NOTIFICATIONS = {0x30, 0x31, 0x32}
UPGRADE_START = b"\x41" + bytes(7)
UNKNOWN_REPLY = bytes.fromhex("fe 00 00 00")
VERSION_REPLY = bytes.fromhex("03 00 02 00 00")
# The V2.40 host at 0x2e9e8e treats a first byte of 0xff as no report.
NO_BATTERY_RECORD = b"\xff" + bytes(15)


def jsonl_logger(stream):
    def record(event):
        print(json.dumps({"time_ns": time.time_ns(), **event}), file=stream, flush=True)

    return record


class USBCharge:
    """One serial connection, including any partial request and outstanding notification."""

    def __init__(self, status=bytes(6), record=None, *, link_status=bytes(2),
                 battery_records=(NO_BATTERY_RECORD, NO_BATTERY_RECORD)):
        if len(status) != 6:
            raise ValueError("status must be exactly 6 bytes")
        if len(link_status) != 2:
            raise ValueError("link status must be exactly 2 bytes")
        self.status = bytes(status)
        self.link_status = bytes(link_status)
        records = tuple(battery_records)
        if len(records) != 2 or any(not isinstance(data, (bytes, bytearray))
                                    or len(data) != 16 for data in records):
            raise ValueError("battery_records must contain two 16-byte records")
        self.battery_records = tuple(bytes(data) for data in records)
        self.record = record
        self.pending = bytearray()
        self.notification = None
        self.upgrade_starts = 0

    def _record(self, event, **fields):
        if self.record is not None:
            self.record({"event": event, **fields})

    def notify(self, command, value):
        """Prepare a two-byte MCU notification. Its four-byte reply has no response."""
        if command not in NOTIFICATIONS or not 0 <= value <= 0xFF:
            raise ValueError("notification needs opcode 30/31/32 and one byte")
        if self.notification is not None:
            raise ValueError("previous notification still awaits a host reply")
        self.notification = command
        self._record("notification", opcode=command, rx_bytes=0, tx_bytes=2)
        return bytes((command, value))

    def feed(self, data):
        """Consume complete frames, retaining any trailing partial frame."""
        self.pending.extend(data)
        replies = bytearray()
        offset = 0
        while offset < len(self.pending):
            command = self.pending[offset]
            length = 8 if command == 0x41 else REQUEST_LENGTHS.get(command, 4)
            if len(self.pending) - offset < length:
                break
            frame = self.pending[offset:offset + length]
            offset += length
            reply = self._handle(command, frame)
            replies.extend(reply)
        del self.pending[:offset]
        return bytes(replies)

    def _handle(self, command, frame):
        if command == self.notification:
            self.notification = None
            reply, event = b"", "notification_reply"
        elif frame == UPGRADE_START:
            self.upgrade_starts += 1
            reply, event = b"", "upgrade_start_observed"
        elif command in REPLY_LENGTHS:
            event = "command"
            if command == 0x01:
                reply = b"\x01" + self.link_status
            elif command == 0x03:
                reply = VERSION_REPLY
            elif command == 0x0C:
                reply = b"\x0c" + self.status
            elif command == 0x1F:
                if frame[1] in (1, 2):
                    reply = b"\x1f" + self.battery_records[frame[1] - 1]
                else:
                    reply, event = UNKNOWN_REPLY, "command_rejected"
            elif command in (0x19, 0x1E) and frame[1] not in (0, 1):
                reply, event = UNKNOWN_REPLY, "command_rejected"
            else:
                reply = bytes((command,)) + bytes(REPLY_LENGTHS[command] - 1)
        else:
            reply, event = UNKNOWN_REPLY, "unknown_command"
        self._record(event, opcode=command, rx_bytes=len(frame), tx_bytes=len(reply))
        return reply

    def finish(self):
        self._record("disconnect", partial_rx_bytes=len(self.pending),
                     pending_notification=self.notification, upgrade_starts=self.upgrade_starts)


@contextmanager
def unix_listener(path):
    """Own only the pathname we bind, including when a prior run is still listening."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(path)
        identity = os.lstat(path)
        try:
            listener.listen(1)
            yield listener
        finally:
            try:
                current = os.lstat(path)
                if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                    os.unlink(path)
            except FileNotFoundError:
                pass


def run_connection(peer, device, control_fd=None, *, record_wire=None):
    """Serve a QEMU chardev. Optional control lines are hexadecimal `opcode value`."""
    control = bytearray()
    dropping_line = False
    wire_rx, completed_tx = 0, 0
    try:
        with selectors.SelectSelector() as selector:
            selector.register(peer, selectors.EVENT_READ)
            if control_fd is not None:
                selector.register(control_fd, selectors.EVENT_READ)
            while True:
                # Handle serial data first if a notification reply and a control line are ready.
                for key, _ in sorted(selector.select(), key=lambda item: item[0].fileobj != peer):
                    if key.fileobj == peer:
                        data = peer.recv(4096)
                        if not data:
                            return
                        wire_rx += len(data)
                        reply = device.feed(data)
                        if reply:
                            peer.sendall(reply)
                            completed_tx += len(reply)
                        continue
                    data = (control_fd.recv(256) if isinstance(control_fd, socket.socket)
                            else os.read(control_fd, 256))
                    if not data:
                        selector.unregister(control_fd)
                        continue
                    for byte in data:
                        if byte == 10:
                            if not dropping_line and control.strip():
                                completed_tx += _send_notification(peer, device, control)
                            control.clear()
                            dropping_line = False
                        elif not dropping_line:
                            control.append(byte)
                            if len(control) > 64:
                                control.clear()
                                dropping_line = True
                                device._record("control_line_rejected")
    finally:
        if record_wire is not None:
            record_wire({"event": "wire_totals", "rx_bytes": wire_rx,
                         "completed_tx_bytes": completed_tx})
        device.finish()


def _send_notification(peer, device, line):
    try:
        command, value = (int(field, 16) for field in line.split())
        notification = device.notify(command, value)
    except ValueError:
        device._record("control_line_rejected")
        return 0
    peer.sendall(notification)
    return len(notification)


def _serve_peer(peer, status, link_status, record, control_fd):
    with peer:
        record({"event": "connect"})
        try:
            run_connection(peer, USBCharge(status, record, link_status=link_status),
                           control_fd, record_wire=record)
        except (BrokenPipeError, ConnectionResetError):
            record({"event": "connection_reset"})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", required=True, help="Unix socket path")
    parser.add_argument("--connect", action="store_true", help="connect to a QEMU listener")
    parser.add_argument("--status", default="000000000000", help="six status bytes in hex")
    parser.add_argument("--link-status", default="0000", help="two command 01 data bytes in hex")
    parser.add_argument("--log", help="new JSONL path, default stdout")
    parser.add_argument("--control-stdin", action="store_true", help="read hex notification pairs from stdin")
    args = parser.parse_args(argv)
    try:
        status = bytes.fromhex(args.status)
        if len(status) != 6:
            raise ValueError
    except ValueError:
        parser.error("--status must contain exactly six hexadecimal bytes")
    try:
        link_status = bytes.fromhex(args.link_status)
        if len(link_status) != 2:
            raise ValueError
    except ValueError:
        parser.error("--link-status must contain exactly two hexadecimal bytes")

    control_fd = sys.stdin.fileno() if args.control_stdin else None
    try:
        with ExitStack() as stack:
            if args.connect:
                endpoint = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
                endpoint.connect(args.socket)
            else:
                endpoint = stack.enter_context(unix_listener(args.socket))
            stream = stack.enter_context(open(args.log, "x", encoding="utf-8")) if args.log else sys.stdout
            record = jsonl_logger(stream)
            if args.connect:
                _serve_peer(endpoint, status, link_status, record, control_fd)
            else:
                record({"event": "listening"})
                while True:
                    peer, _ = endpoint.accept()
                    _serve_peer(peer, status, link_status, record, control_fd)
    except KeyboardInterrupt:
        return 0
    except OSError as error:
        print(f"usbcharge: {error.strerror or type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
