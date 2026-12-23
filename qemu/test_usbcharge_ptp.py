"""Offline protocol regressions. All traffic uses synthetic bytes and local sockets."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from qemu import mc892_diag_ptp as diag
from qemu import mc892_ptp_bridge as ptp
from qemu import mc892_ptp_peer as peer_fsm
from qemu import mc892_usbcharge_sim as usb
from qemu import test_osd_sd_input as board
from sdk.plugins.ptp.plugin import Cursor, device_info


HOST_REQUEST_LENGTHS = (
    4, 4, 4, 4, 4, 4, 0, 8, 4, 4, 4, 4, 4, 4, 4, 4,
    4, 4, 4, 4, 4, 4, 4, 4, 8, 4, 4, 4, 4, 4, 4, 4,
    8, 8, 8, 8,
)
HOST_REPLY_LENGTHS = (
    10, 3, 3, 5, 1, 1, 0, 1, 5, 1, 1, 1, 7, 1, 1, 1,
    1, 1, 1, 1, 5, 3, 1, 2, 1, 1, 1, 1, 1, 1, 1, 17,
    1, 1, 1, 1,
)


def recv_exact(peer, size):
    data = bytearray()
    while len(data) < size:
        chunk = peer.recv(size - len(data))
        if not chunk:
            raise EOFError("test peer closed before sending expected bytes")
        data.extend(chunk)
    return bytes(data)


class USBChargeBoardTests(board.QemuBoardTestCase):
    """UART contract on the built board with no retail firmware loaded."""

    machine = "mc892,usbcharge-runtime=on,usb-host-at-power-on=on"
    uartdr = 0x7F052000
    uartfr = uartdr + 0x18
    rx_empty = 1 << 4

    def send(self, data):
        for byte in data:
            self.write(self.uartdr, byte)

    def reply(self, length):
        data = bytearray()
        for _ in range(length):
            self.qt("clock_step 100000")
            self.assertFalse(self.read(self.uartfr) & self.rx_empty)
            data.append(self.read(self.uartdr))
        self.qt("clock_step 100000")
        self.assertTrue(self.read(self.uartfr) & self.rx_empty)
        return bytes(data)

    def test_all_35_runtime_commands(self):
        peer = usb.USBCharge(link_status=b"\0\x07")
        for op, length in enumerate(HOST_REQUEST_LENGTHS):
            if length:
                with self.subTest(opcode=op):
                    frame = bytes((op, 1 if op == 0x1F else 0)) + bytes(length - 2)
                    self.send(frame[:-1])
                    self.reply(0)
                    self.send(frame[-1:])
                    self.assertEqual(self.reply(HOST_REPLY_LENGTHS[op]), peer.feed(frame))

    def test_link_state_and_partial_request_reset(self):
        command = b"\x01\0\0\0"
        self.qmp("qom-set", path="/machine/mc892-dwc3", property="host-link", value="disconnect")
        self.send(command)
        self.assertEqual(self.reply(3), b"\x01\0\0")

        self.send(command[:2])
        self.qmp("system_reset")
        self.send(command)
        self.assertEqual(self.reply(3), b"\x01\0\x07")


class USBChargeTests(unittest.TestCase):
    def test_link_status_reply_preserves_the_other_status_commands(self):
        request = bytes.fromhex("01 00 00 00")
        self.assertEqual(usb.USBCharge().feed(request), bytes.fromhex("01 00 00"))
        device = usb.USBCharge(link_status=bytes.fromhex("20 07"))
        self.assertEqual(device.feed(request[:2]), b"")
        self.assertEqual(device.feed(request[2:] + bytes.fromhex("15 00 00 00")),
                         bytes.fromhex("01 20 07 15 00 00"))
        with self.assertRaisesRegex(ValueError, "exactly 2 bytes"):
            usb.USBCharge(link_status=b"\0")

    def test_all_35_normal_commands_and_all_split_points(self):
        expected_requests = {op: n for op, n in enumerate(HOST_REQUEST_LENGTHS) if n}
        expected_replies = {op: n for op, n in enumerate(HOST_REPLY_LENGTHS) if n}
        self.assertEqual(len(expected_requests), 35)
        self.assertEqual(usb.REQUEST_LENGTHS, expected_requests)
        self.assertEqual(usb.REPLY_LENGTHS, expected_replies)
        for opcode, length in expected_requests.items():
            frame = bytes((opcode,)) + b"\x41" * (length - 1)
            expected = bytes((opcode,)) + bytes(expected_replies[opcode] - 1)
            if opcode == 3:
                expected = bytes.fromhex("03 00 02 00 00")
            elif opcode in (0x19, 0x1E, 0x1F):
                frame = bytes((opcode, 1, 0x41, 0x41))
                if opcode == 0x1F:
                    expected = b"\x1f\xff" + bytes(15)
            for split in range(length):
                with self.subTest(opcode=hex(opcode), split=split):
                    device = usb.USBCharge()
                    self.assertEqual(device.feed(frame[:split]), b"")
                    self.assertEqual(device.feed(frame[split:]), expected)
                    self.assertEqual(device.pending, b"")

    def test_exact_boot_replies_and_configurable_status(self):
        request = bytes.fromhex("03 00 00 00 0c 00 00 00 0f 00 00 00 10 00 00 00")
        self.assertEqual(usb.USBCharge().feed(request),
                         bytes.fromhex("03 00 02 00 00 0c 00 00 00 00 00 00 0f 10"))
        configured = usb.USBCharge(bytes.fromhex("11 22 33 44 55 66"))
        self.assertEqual(configured.feed(request),
                         bytes.fromhex("03 00 02 00 00 0c 11 22 33 44 55 66 0f 10"))
        with self.assertRaises(ValueError):
            usb.USBCharge(b"\0" * 7)

    def test_notification_rows_take_four_byte_host_replies(self):
        rows = []
        device = usb.USBCharge(record=rows.append)
        self.assertEqual(usb.NOTIFICATIONS, {0x30, 0x31, 0x32})
        for opcode, value in zip((0x30, 0x31, 0x32), (0, 0x80, 0xFF)):
            with self.subTest(opcode=hex(opcode)):
                self.assertEqual(device.notify(opcode, value), bytes((opcode, value)))
                with self.assertRaises(ValueError):
                    device.notify(opcode, value)
                self.assertEqual(device.feed(b"\x10\0\0\0" + bytes((opcode, 0x41, 0x03))), b"\x10")
                self.assertEqual(device.notification, opcode)
                self.assertEqual(device.feed(b"\x0c\x0f\0\0\0"), b"\x0f")
                self.assertIsNone(device.notification)
        self.assertEqual([(r["opcode"], r["rx_bytes"], r["tx_bytes"]) for r in rows
                          if r["event"] == "notification_reply"],
                         [(0x30, 4, 0), (0x31, 4, 0), (0x32, 4, 0)])
        for command, value in ((0x2F, 0), (0x30, -1), (0x32, 256)):
            with self.assertRaises(ValueError):
                device.notify(command, value)

    def test_39_table_entries_and_upgrade_observe_only(self):
        self.assertEqual(len(usb.REQUEST_LENGTHS.keys() | usb.NOTIFICATIONS | {0x41}), 39)
        rows = []
        device = usb.USBCharge(record=rows.append)
        start = b"\x41" + bytes(7)
        for byte in start[:7]:
            self.assertEqual(device.feed(bytes((byte,))), b"")
            self.assertEqual(device.upgrade_starts, 0)
        self.assertEqual(device.feed(start[7:] + b"\x0f\0\0\0" + start), b"\x0f")
        invalid = b"\x41" + bytes(6) + b"\x01"
        self.assertEqual(device.feed(invalid), bytes.fromhex("fe 00 00 00"))
        device.finish()
        self.assertEqual(device.upgrade_starts, 2)
        self.assertEqual([r for r in rows if r["event"] == "upgrade_start_observed"],
                         [{"event": "upgrade_start_observed", "opcode": 0x41,
                           "rx_bytes": 8, "tx_bytes": 0}] * 2)
        self.assertEqual(rows[-1]["upgrade_starts"], 2)

    def test_unknown_commands_and_coalesced_frames(self):
        device = usb.USBCharge()
        frames = bytes.fromhex("06 03 30 41 07 0f 10 0c 0f 03 41 30 32 01 02 03 ff 00 00 00 10")
        expected = bytes.fromhex("fe 00 00 00 07 fe 00 00 00 fe 00 00 00")
        self.assertEqual(device.feed(frames), expected)
        self.assertEqual(device.feed(bytes(3)), b"\x10")

    def test_serial_logs_contain_metadata_only(self):
        output = io.StringIO()
        device = usb.USBCharge(record=usb.jsonl_logger(output))
        device.feed(b"\x20abcdefg" + b"\xfaXYZ")
        device.notify(0x30, 93)
        device.feed(b"\x30ABC\x03")
        device.finish()
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([record["event"] for record in rows],
                         ["command", "unknown_command", "notification", "notification_reply", "disconnect"])
        self.assertEqual(set(rows[0]), {"time_ns", "event", "opcode", "rx_bytes", "tx_bytes"})
        self.assertEqual(rows[-1]["partial_rx_bytes"], 1)

    @unittest.skipUnless(hasattr(socket, "AF_UNIX"), "requires Unix socket path ownership and POSIX pipes")
    def test_unix_socket_end_to_end_with_live_notification(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "charge.sock"
            control_read, control_write = os.pipe()
            try:
                with usb.unix_listener(str(path)) as listener, ThreadPoolExecutor(1) as worker:
                    with self.assertRaises(OSError):
                        with usb.unix_listener(str(path)):
                            self.fail("socket pathname must be exclusive")
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as host:
                        host.settimeout(2)
                        host.connect(str(path))
                        device_peer, _ = listener.accept()
                        with device_peer:
                            device_peer.settimeout(2)
                            rows = []
                            task = worker.submit(usb.run_connection, device_peer,
                                                 usb.USBCharge(record=rows.append), control_read)
                            host.sendall(b"\x03\0")
                            host.sendall(b"\0\0\x0c\0\0\0")
                            self.assertEqual(recv_exact(host, 12), bytes.fromhex("03 00 02 00 00 0c 00 00 00 00 00 00"))
                            os.write(control_write, b"31 ")
                            os.write(control_write, b"a5\n")
                            self.assertEqual(recv_exact(host, 2), b"\x31\xa5")
                            host.sendall(b"\x31\0\0\0\x10\0\0\0")
                            self.assertEqual(recv_exact(host, 1), b"\x10")
                            host.shutdown(socket.SHUT_WR)
                            task.result(timeout=2)
                        self.assertEqual([r["event"] for r in rows],
                                         ["command", "command", "notification", "notification_reply",
                                          "command", "disconnect"])
                self.assertFalse(path.exists())
            finally:
                os.close(control_read)
                os.close(control_write)

    def test_live_notification_over_socketpair(self):
        host, device = socket.socketpair()
        reader, writer = socket.socketpair()
        rows = []
        with host, device, reader, writer, ThreadPoolExecutor(1) as pool:
            host.settimeout(3)
            task = pool.submit(usb.run_connection, device, usb.USBCharge(record=rows.append), reader)
            try:
                host.sendall(bytes.fromhex("03 00 00 00 0c 00 00 00"))
                self.assertEqual(recv_exact(host, 12), bytes.fromhex("03 00 02 00 00 0c 00 00 00 00 00 00"))
                writer.sendall(b"31 a5\n")
                self.assertEqual(recv_exact(host, 2), bytes.fromhex("31 a5"))
                host.sendall(bytes.fromhex("31 00 00 00 10 00 00 00"))
                self.assertEqual(recv_exact(host, 1), b"\x10")
            finally:
                host.shutdown(socket.SHUT_WR)
                task.result(timeout=3)
        self.assertEqual([r["event"] for r in rows],
                         ["command", "command", "notification", "notification_reply", "command", "disconnect"])

    def test_socket_receipt_counts_bytes_delivered_and_partial_request(self):
        host, peer = socket.socketpair()
        with host, peer, ThreadPoolExecutor(1) as worker:
            host.settimeout(2)
            peer.settimeout(2)
            rows = []
            task = worker.submit(usb.run_connection, peer, usb.USBCharge(record=rows.append),
                                 record_wire=rows.append)
            host.sendall(bytes.fromhex("03 00 00 00 0c"))
            self.assertEqual(recv_exact(host, 5), usb.VERSION_REPLY)
            host.shutdown(socket.SHUT_WR)
            task.result(timeout=2)
        self.assertEqual(rows[-2], {"event": "wire_totals", "rx_bytes": 5, "completed_tx_bytes": 5})
        self.assertEqual(rows[-1]["partial_rx_bytes"], 1)


@contextmanager
def loopback_mock():
    with socket.create_server(("127.0.0.1", 0)) as listener, ThreadPoolExecutor(1) as worker:
        listener.settimeout(2)
        task = worker.submit(ptp.serve_mock, listener, 2)
        try:
            with ptp.PTPClient.connect(port=listener.getsockname()[1], timeout=2) as client:
                yield client
        finally:
            task.result(timeout=3)


class PTPTests(unittest.TestCase):
    def test_device_info_fixture_model_round_trips_at_wire_boundaries(self):
        cases = (("", 0), ("S1", 3), ("相机📷", 5), ("MC892 loopback mock", 20),
                 ("x" * 254, 255), ("📷" * 127, 255))
        for model, count in cases:
            with self.subTest(model_length=len(model), count=count):
                wire = ptp.device_info_fixture(model)
                self.assertEqual(wire[40], count)
                self.assertEqual(len(wire), 43 + count * 2)
                self.assertEqual(wire[-2:], b"\0\0")
                if count:
                    self.assertEqual(wire[-4:-2], b"\0\0")
                cursor = Cursor(wire)
                self.assertEqual(device_info(cursor), {
                    "standard_version": 100, "vendor_extension_id": 0, "vendor_extension_version": 0,
                    "vendor_extension_description": "", "functional_mode": 0,
                    "operations": [0x1001, 0x9102, 0x9103, 0x9104], "events": [],
                    "device_properties": [], "capture_formats": [], "image_formats": [],
                    "manufacturer": "", "model": model, "device_version": "", "serial_number": "",
                })
                cursor.end()

    def test_device_info_fixture_rejects_invalid_model_strings(self):
        for model in ("x" * 255, "📷" * 128, "\0", "S1\0extra"):
            with self.subTest(model_length=len(model)), self.assertRaisesRegex(ValueError, "code units|NUL"):
                ptp.device_info_fixture(model)
        with self.assertRaises(UnicodeEncodeError):
            ptp.device_info_fixture("\ud800")
        wire = ptp.device_info_fixture("S1")
        with self.assertRaisesRegex(ValueError, "truncated PTP dataset"):
            device_info(Cursor(wire[:-1]))
        with self.assertRaisesRegex(ValueError, "unterminated PTP string"):
            device_info(Cursor(wire[:-4] + b"xx" + wire[-2:]))

    def test_pong_and_little_endian_frame_codec(self):
        wire = bytes.fromhex("08 00 00 00 0e 00 00 00")
        self.assertEqual(ptp.encode_packet(14), wire)
        self.assertEqual(ptp.decode_packet(wire), (14, b""))
        self.assertIsNone(ptp.validate_pong(wire))
        self.assertEqual(ptp.encode_packet(0x11223344, b"ab"),
                         bytes.fromhex("0a 00 00 00 44 33 22 11 61 62"))
        for invalid in (wire[:-1], wire[:4] + b"\x0d" + wire[5:], ptp.encode_packet(14, b"\0")):
            with self.assertRaises(ptp.ProtocolError):
                ptp.validate_pong(invalid)

    def test_truncated_invalid_and_concatenated_frames(self):
        frame = ptp.encode_packet(14, b"abcd")
        for malformed in (frame[:5], frame[:-1], frame[:8], frame + frame, struct.pack("<II", 7, 14),
                          struct.pack("<II", 1 << 31, 14)):
            with self.subTest(length=len(malformed)), self.assertRaises(ptp.ProtocolError):
                ptp.decode_packet(malformed)
        for partial in (frame[:5], frame[:-1], frame[:8]):
            host, peer = socket.socketpair()
            with host, peer:
                peer.sendall(partial)
                peer.shutdown(socket.SHUT_WR)
                with self.assertRaisesRegex(ptp.ProtocolError, "truncated"):
                    ptp.read_packet(host)

    def test_stream_frame_split_and_coalescing(self):
        host, peer = socket.socketpair()
        with host, peer:
            peer.sendall(b"\x0a\0\0")
            peer.sendall(b"\0\x09\0\0\0ab" + bytes.fromhex("08 00 00 00 0e 00 00 00"))
            self.assertEqual(ptp.read_packet(host), (9, b"ab"))
            self.assertEqual(ptp.read_packet(host), (14, b""))

    def test_loopback_ping_open_query_get_device_info_close(self):
        with loopback_mock() as client:
            self.assertEqual(client.probe(), bytes.fromhex("08 00 00 00 0e 00 00 00"))
            opened = client.operation(0x9102, 0x00010001)
            self.assertEqual((opened.parameters, opened.transaction_id, opened.data), ((0x10001,), 0, b""))
            vendor = client.operation(0x9104)
            self.assertEqual(vendor.data, bytes.fromhex(
                "01 00 01 00 02 00 e3 07 14 00 00 00 00 00 00 00"
                " 00 00 00 00 00 00 00 00 03 00 00 00 11 f0 ff ff"))
            self.assertEqual(vendor.usb_data_container(),
                             bytes.fromhex("2c 00 00 00 02 00 04 91 01 00 00 00") + vendor.data)
            standard = client.operation(0x1001)
            self.assertEqual(struct.unpack_from("<I4H", standard.data, 11),
                             (4, 0x1001, 0x9102, 0x9103, 0x9104))
            closed = client.operation(0x9103)
            self.assertEqual((closed.parameters, closed.transaction_id, closed.data), ((), 3, b""))
            with self.assertRaises(ptp.OperationError) as error:
                client.operation(0x9103)
            self.assertEqual(error.exception.response, 0x2003)
            with self.assertRaises(ptp.OperationError):
                client.operation(0x9104)

    def test_transaction_ids_restart_after_close_and_skip_reserved_values(self):
        with loopback_mock() as client:
            for _ in range(2):
                self.assertEqual(client.operation(0x1001).transaction_id, 0)
            self.assertEqual(client.operation(0x9102, 0x10001).transaction_id, 0)
            self.assertEqual(client.operation(0x9104).transaction_id, 1)
            self.assertEqual(client.operation(0x1001).transaction_id, 2)
            client.transaction_id = 0xFFFFFFFE
            self.assertEqual(client.operation(0x9104).transaction_id, 0xFFFFFFFE)
            self.assertEqual(client.operation(0x9104).transaction_id, 1)
            self.assertEqual(client.operation(0x9103).transaction_id, 2)
            self.assertEqual(client.operation(0x1001).transaction_id, 0)
            self.assertEqual(client.operation(0x9102, 0x10001).transaction_id, 0)
            self.assertEqual(client.operation(0x9103).transaction_id, 1)

    def _run_client_cli(self, listener, *mode):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = ptp.main(["--port", str(listener.getsockname()[1]), "--timeout", "2", *mode])
        self.assertEqual(status, 0, stderr.getvalue())
        self.assertEqual(stderr.getvalue(), "")
        return json.loads(stdout.getvalue())

    def test_initialization_and_open_report_actual_peer_values(self):
        connection_id = 0xA1B2C3D4
        connection_wire = struct.pack("<I", connection_id)
        identity = bytes(16) + "相机回执\0".encode("utf-16le") + b"\0\0\x01\0"
        command_ack = ptp.encode_packet(2, connection_wire + identity)
        event_ack = bytes.fromhex("08 00 00 00 04 00 00 00")
        open_parameters = (0x10002, 0xFEDCBA98)

        def serve(listener):
            with listener.accept()[0] as command:
                command.settimeout(2)
                self.assertEqual(ptp.read_packet(command)[0], 1)
                command.sendall(command_ack)
                with listener.accept()[0] as events:
                    events.settimeout(2)
                    self.assertEqual(ptp.read_packet(events), (3, connection_wire))
                    events.sendall(event_ack)
                    self.assertEqual(ptp.read_packet(events), (13, b""))
                    events.sendall(ptp.PONG_WIRE)
                    self.assertEqual(ptp.read_packet(command), (6, struct.pack("<IHII", 1, 0x9102, 0, 0x10001)))
                    command.sendall(ptp.encode_packet(7, struct.pack("<HIII", 0x2001, 0, *open_parameters)))
                    session_open = ptp._mock_operation(command, *ptp.read_packet(command), True)
                    self.assertFalse(ptp._mock_operation(command, *ptp.read_packet(command), session_open))

        with socket.create_server(("127.0.0.1", 0)) as listener, ThreadPoolExecutor(1) as worker:
            listener.settimeout(2)
            task = worker.submit(serve, listener)
            result = self._run_client_cli(listener, "--extensions-only")
            task.result(timeout=3)
        self.assertEqual(result["connection_id"], connection_id)
        self.assertEqual(result["init_command_ack_bytes"], len(command_ack))
        self.assertEqual(result["init_event_ack"], "08 00 00 00 04 00 00 00")
        self.assertEqual(result["9102_response_parameters"], list(open_parameters))

    def test_cli_modes_report_receipts_and_send_only_expected_operations(self):
        initialization = {"connection_id": 1, "init_command_ack_bytes": 54,
                          "init_event_ack": "08 00 00 00 04 00 00 00", "pong": "08 00 00 00 0e 00 00 00"}
        extensions = {"9102": "2001", "9103": "2001", "9104": "2001", "9102_response_parameters": [0x10001],
                      "9104_dataset_bytes": 32, "9104_usb_container_bytes": 44}
        device_info_size = {"1001_dataset_bytes": 83}
        cases = (
            (["--probe-only"], [], {}),
            (["--device-info-only"], [(0x1001, 0)], {"1001": "2001", **device_info_size}),
            (["--extensions-only"], [(0x9102, 0), (0x9104, 1), (0x9103, 2)], extensions),
            ([], [(0x9102, 0), (0x9104, 1), (0x1001, 2), (0x9103, 3)], {**extensions, **device_info_size}),
        )
        for mode, operations, fields in cases:
            with self.subTest(mode=mode), socket.create_server(("127.0.0.1", 0)) as listener:
                listener.settimeout(2)
                with patch.object(ptp, "_mock_operation", wraps=ptp._mock_operation) as observed:
                    with ThreadPoolExecutor(1) as worker:
                        task = worker.submit(ptp.serve_mock, listener, 2)
                        result = self._run_client_cli(listener, *mode)
                        task.result(timeout=3)
                    self.assertEqual(result, {**initialization, **fields})
                    requests = [call.args[1:3] for call in observed.call_args_list]
                    expected = [(6, struct.pack("<IHI", 1, opcode, transaction)
                                 + (b"\x01\x00\x01\x00" if opcode == 0x9102 else b""))
                                for opcode, transaction in operations]
                    self.assertEqual(requests, expected)

    def test_mock_cli_serves_probe_on_ephemeral_port(self):
        with subprocess.Popen(
            [sys.executable, "-B", "-m", "qemu.mc892_ptp_bridge", "--mock", "--port", "0", "--timeout", "2"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as mock:
            try:
                # Windows select() accepts sockets only. The mock also has a
                # bounded accept timeout so the reader cannot outlive it.
                with ThreadPoolExecutor(1) as reader:
                    line = reader.submit(mock.stdout.readline)
                    try:
                        announcement = json.loads(line.result(timeout=5))
                    except TimeoutError:
                        mock.kill()
                        raise
                self.assertEqual(announcement["mode"], "mock")
                self.assertGreater(announcement["port"], 0)
                probe = subprocess.run(
                    [sys.executable, "-B", "-m", "qemu.mc892_ptp_bridge", "--probe-only",
                     "--port", str(announcement["port"]), "--timeout", "2"],
                    capture_output=True, text=True, timeout=5,
                )
                self.assertEqual(probe.returncode, 0, probe.stderr)
                self.assertEqual(json.loads(probe.stdout)["pong"], "08 00 00 00 0e 00 00 00")
                stdout, stderr = mock.communicate(timeout=5)
                self.assertEqual(mock.returncode, 0, stderr)
                self.assertEqual((stdout, stderr), ("", ""))
            finally:
                if mock.poll() is None:
                    mock.kill()

    def test_write_and_unknown_opcodes_are_rejected_before_io(self):
        host, peer = socket.socketpair()
        with host, peer:
            peer.setblocking(False)
            client = ptp.PTPClient(host, None)
            for opcode in (0x100B, 0x100C, 0x100D, 0x100E, 0x1010, 0x1016, 0x9804, 0xFFFF):
                with self.subTest(opcode=hex(opcode)), self.assertRaises(PermissionError):
                    client.operation(opcode)
            for args in ((0x9102,), (0x9102, 1), (0x9103, 0), (0x9104, 0), (0x1001, 0)):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    client.operation(*args)
            self.assertEqual(client.transaction_id, 0)
            with self.assertRaises(BlockingIOError):
                peer.recv(1)

    def test_diagnostic_packets_enforce_channel_and_read_only_request(self):
        command = ptp.check_client_packet(ptp.INIT_COMMAND, ptp._init_identity(bytes(16), "test"), None)
        events = ptp.check_client_packet(ptp.INIT_EVENT, bytes(4), None)
        self.assertEqual((command, events), ("command", "events"))
        for op, tail in ((0x1001, b""), (0x9102, struct.pack("<I", 0x10001)), (0x9104, b""), (0x9103, b"")):
            wire = ptp.REQUEST.pack(1, op, 4) + tail
            self.assertEqual(ptp.check_client_packet(ptp.OP_REQUEST, wire, command), command)
            with self.assertRaises(ptp.ProtocolError):
                ptp.check_client_packet(ptp.OP_REQUEST, wire, events)
        self.assertEqual(ptp.check_client_packet(ptp.PING, b"", events), events)
        with self.assertRaises(PermissionError):
            ptp.check_client_packet(ptp.OP_REQUEST, ptp.REQUEST.pack(1, 0x100B, 4), command)
        with self.assertRaises(ptp.ProtocolError):
            ptp.check_client_packet(ptp.OP_REQUEST, ptp.REQUEST.pack(2, 0x1001, 4), command)
        with self.assertRaises(ptp.ProtocolError):
            ptp.check_client_packet(ptp.START_DATA, bytes(12), command)

    def test_mock_independently_rejects_writes_and_outbound_data_phase(self):
        with loopback_mock() as client:
            for request in (struct.pack("<IHI", 1, 0x100B, 13), struct.pack("<IHI", 2, 0x1001, 13)):
                client.command.sendall(ptp.encode_packet(6, request))
                self.assertEqual(ptp.read_packet(client.command), (7, struct.pack("<HI", 0x2005, 13)))
            self.assertEqual(client.probe(), ptp.PONG_WIRE)

    def test_query_rejects_malformed_data_or_transaction(self):
        transaction = struct.pack("<I", 1)
        start = ptp.encode_packet(9, struct.pack("<IQ", 1, 32))
        response = ptp.encode_packet(7, struct.pack("<HI", 0x2001, 1))
        end = ptp.encode_packet(12, transaction + bytes(32))
        invalid = (
            (response, "expected a nonempty"),
            (start + ptp.encode_packet(12, transaction + bytes(31)) + response, "incomplete PTP/IP data"),
            (start + ptp.encode_packet(12, bytes(36)) + response, "invalid PTP/IP data packet"),
            (start + end + ptp.encode_packet(7, struct.pack("<HI", 0x2001, 2)), "response transaction ID mismatch"),
            (ptp.encode_packet(9, struct.pack("<IQ", 1, 44)) + ptp.encode_packet(12, transaction + bytes(44))
             + response, "must return a 32-byte"),
            (start + end[:-1], "truncated PTP/IP packet"),
        )
        for wire, message in invalid:
            host, peer = socket.socketpair()
            with self.subTest(message=message), host, peer:
                peer.sendall(wire)
                peer.shutdown(socket.SHUT_WR)
                with self.assertRaisesRegex(ptp.ProtocolError, message):
                    ptp.PTPClient(host, None).operation(0x9104)


class DiagnosticRelayTests(unittest.TestCase):
    def test_multiplex_codec_all_split_points(self):
        frames = [
            (diag.OPEN, 1, b""), (diag.OPEN, 2, b""), (diag.DATA, 2, b"event"),
            (diag.STATUS, 0, diag.STATUS_VALUE.pack(1, -2)), (diag.DATA, 1, bytes(diag.CHUNK)),
            (diag.CLOSE, 2, struct.pack("<i", 111)),
            (diag.PEER_EVENT, 0, peer_fsm.encode_record(0x0D)),
            (diag.PEER_BUFFER, 0, b"\x02" + struct.pack("<IHHI20x", 32, 1, 0x1001, 0)),
        ]
        wire = b"".join(diag.encode_frame(*frame) for frame in frames)
        self.assertEqual(wire[:6], b"D4\x01\x01\0\0")
        for split in range(len(wire) + 1):
            decoder = diag.FrameDecoder()
            self.assertEqual(decoder.feed(wire[:split]) + decoder.feed(wire[split:]), frames)
            self.assertFalse(decoder.pending)

    def test_multiplex_codec_rejects_invalid_headers(self):
        for magic, kind, stream, length in (
            (b"D3", diag.OPEN, 1, 0), (b"D4", diag.OPEN, 0, 0), (b"D4", diag.STATUS, 1, 5),
            (b"D4", diag.DATA, 1, 0), (b"D4", diag.DATA, 1, diag.CHUNK + 1),
            (b"D4", diag.CLOSE, 2, 3), (b"D4", 255, 2, 0),
            (b"D4", diag.PEER_EVENT, 1, 488), (b"D4", diag.PEER_EVENT, 0, 487),
            (b"D4", diag.PEER_BUFFER, 1, 33), (b"D4", diag.PEER_BUFFER, 0, 1),
            (b"D4", diag.PEER_BUFFER, 0, 258),
        ):
            with self.subTest(kind=kind, stream=stream, length=length), self.assertRaises(ValueError):
                diag.FrameDecoder().feed(diag.HEADER.pack(magic, kind, stream, length))

    def _until(self, relay, condition):
        deadline = time.monotonic() + 2
        while not condition():
            self.assertLess(time.monotonic(), deadline, "diagnostic relay did not make progress")
            relay.step(0.01)

    @contextmanager
    def _relay(self, *, diagnostic_peer=False):
        host, uart = socket.socketpair()
        with host, uart, socket.create_server((ptp.LOOPBACK, 0)) as listener:
            uart.settimeout(2)
            rows = []
            relay = diag.Relay(host, listener, rows.append, diagnostic_peer=diagnostic_peer)
            try:
                yield relay, uart, listener.getsockname(), rows
            finally:
                relay.close()

    def test_two_tcp_streams_cross_serial_and_close_independently(self):
        with self._relay() as (relay, uart, address, rows):
            with socket.create_connection(address, 2) as command, socket.create_connection(address, 2) as events:
                self._until(relay, lambda: len(relay.streams) == 2 and not relay.to_guest)
                self.assertEqual(recv_exact(uart, 12),
                                 diag.encode_frame(diag.OPEN, 1) + diag.encode_frame(diag.OPEN, 2))
                opened = diag.encode_frame(diag.OPENED, 1) + diag.encode_frame(diag.OPENED, 2)
                uart.sendall(opened[:5])
                relay.step()
                self.assertFalse(any(s.connected for s in relay.streams.values()))
                uart.sendall(opened[5:])
                self._until(relay, lambda: all(s.connected for s in relay.streams.values()))

                init_cmd = ptp.encode_packet(ptp.INIT_COMMAND, ptp._init_identity(bytes(16), "test"))
                init_evt = ptp.encode_packet(ptp.INIT_EVENT, struct.pack("<I", 5))
                command.sendall(init_cmd[:3])
                events.sendall(init_evt)
                event_wire = diag.encode_frame(diag.DATA, 2, init_evt)
                self._until(relay, lambda: relay.streams[2].channel == "events" and not relay.to_guest)
                self.assertEqual(recv_exact(uart, len(event_wire)), event_wire)
                command.sendall(init_cmd[3:])
                command_wire = diag.encode_frame(diag.DATA, 1, init_cmd)
                self._until(relay, lambda: relay.streams[1].channel == "command" and not relay.to_guest)
                self.assertEqual(recv_exact(uart, len(command_wire)), command_wire)

                ack = ptp.encode_packet(ptp.INIT_COMMAND_ACK, struct.pack("<I", 5)
                                        + ptp._init_identity(bytes(16), "fixture"))
                uart.sendall(diag.encode_frame(diag.DATA, 2, ptp.PONG_WIRE)
                             + diag.encode_frame(diag.DATA, 1, ack)
                             + diag.encode_frame(diag.CLOSE, 1, bytes(4)))
                self._until(relay, lambda: 1 not in relay.streams and not relay.streams[2].to_client)
                self.assertEqual(recv_exact(command, len(ack)), ack)
                self.assertEqual(command.recv(1), b"")
                self.assertEqual(recv_exact(events, 8), ptp.PONG_WIRE)

                events.sendall(ptp.encode_packet(ptp.PING))
                ping = diag.encode_frame(diag.DATA, 2, ptp.encode_packet(ptp.PING))
                self._until(relay, lambda: any(r.get("packet_type") == ptp.PING for r in rows)
                            and not relay.to_guest)
                self.assertEqual(recv_exact(uart, len(ping)), ping)

    def test_relay_closes_disallowed_operation_before_uart(self):
        with self._relay() as (relay, uart, address, rows), socket.create_connection(address, 2) as client:
            self._until(relay, lambda: len(relay.streams) == 1 and not relay.to_guest)
            self.assertEqual(recv_exact(uart, 6), diag.encode_frame(diag.OPEN, 1))
            uart.sendall(diag.encode_frame(diag.OPENED, 1))
            init = ptp.encode_packet(ptp.INIT_COMMAND, ptp._init_identity(bytes(16), "test"))
            write = ptp.encode_packet(ptp.OP_REQUEST, ptp.REQUEST.pack(1, 0x100B, 0))
            client.sendall(init + write)
            self._until(relay, lambda: not relay.streams and not relay.to_guest)
            expected = diag.encode_frame(diag.DATA, 1, init) + diag.encode_frame(diag.CLOSE, 1, bytes(4))
            self.assertEqual(recv_exact(uart, len(expected)), expected)
            self.assertEqual([r["packet_type"] for r in rows if r["event"] == "ptpip_request"], [1])

    def test_diagnostic_peer_operation_across_local_sockets(self):
        buffer_pa = 0x80005000
        status = diag.STATUS_NAMES.index("diagnostic_peer_buffer")

        def event(subtype, *, control=0, sequence=0, body=b""):
            return diag.PEER_EVENT, 0, peer_fsm.encode_record(
                subtype, control=control, sequence=sequence, body=body)

        with (self._relay(diagnostic_peer=True) as (relay, uart, address, _),
              socket.create_connection(address, 2) as client):
            peer = relay.diagnostic_peer
            self.assertIsInstance(peer, peer_fsm.DiagnosticPeer)
            decoder = diag.FrameDecoder()

            def send(*frames):
                uart.sendall(b"".join(diag.encode_frame(*frame) for frame in frames))

            def expect(*frames):
                received = []

                def complete():
                    if select.select([uart], [], [], 0)[0]:
                        received.extend(decoder.feed(uart.recv(4096)))
                    return len(received) >= len(frames) and not relay.to_guest

                self._until(relay, complete)
                self.assertEqual(received, list(frames))
                self.assertFalse(decoder.pending)

            expect((diag.OPEN, 1, b""))
            send((diag.OPENED, 1, b""),
                 (diag.STATUS, 0, diag.STATUS_VALUE.pack(status, buffer_pa - 2**32)),
                 event(0x0A, control=1))
            identity = b"MC892-PTP-DIAG!!" + "MC892 DIAG_SHIM".encode("utf-16le").ljust(80, b"\0")
            expect(event(9), event(0, body=identity + struct.pack("<III", 0x10000, 0, 0)))
            send(event(9, control=1), event(0, control=1))

            init = ptp.encode_packet(ptp.INIT_COMMAND, ptp._init_identity(bytes(16), "test"))
            client.sendall(init)
            expect((diag.DATA, 1, init))
            connection = struct.pack("<I", 1)
            send(event(0x0C, sequence=10, body=bytes(0x78 - 20) + connection))
            expect(event(0x0C, control=1, sequence=10),
                   event(2, body=identity + struct.pack("<III", 0x10000, 1, 0)))
            recv_req = event(7, body=struct.pack("<III", buffer_pa + 384, 128, 128))
            ack_body = connection + ptp._init_identity(bytes(16), "fixture")
            send(event(2, control=1), event(0x13, sequence=11),
                 (diag.DATA, 1, ptp.encode_packet(ptp.INIT_COMMAND_ACK, ack_body)))
            expect(event(0x13, control=1, sequence=11), recv_req)
            self._until(relay, lambda: not relay.streams[1].to_client)
            self.assertEqual(ptp.read_packet(client), (ptp.INIT_COMMAND_ACK, ack_body))

            request = ptp.encode_packet(ptp.OP_REQUEST, ptp.REQUEST.pack(1, 0x1001, 4))
            client.sendall(request)
            expect((diag.DATA, 1, request))
            command = struct.pack("<IHHI5I", 32, 1, 0x1001, 4, 0, 0, 0, 0, 0)
            send(event(7, control=1),
                 (diag.PEER_BUFFER, 0, bytes((2,)) + command),
                 event(0x0D, sequence=12, body=struct.pack("<IIIH", buffer_pa + 384, 32, 128, 1)))
            dataset = ptp.device_info_fixture("MC892 DIAG_SHIM")
            data = struct.pack("<IHHI", 87, 2, 0x1001, 4) + dataset
            expect(event(0x0D, control=1, sequence=12),
                   (diag.PEER_BUFFER, 0, bytes((0,)) + data),
                   event(4, body=struct.pack("<III", buffer_pa, 87, 256)))

            send(event(4, control=1), event(0x15, sequence=13, body=struct.pack("<IIIH", 0, 0, 0, 1)))
            response = struct.pack("<IHHI", 12, 3, 0x2001, 4)
            expect(event(0x15, control=1, sequence=13),
                   (diag.PEER_BUFFER, 0, bytes((1,)) + response),
                   event(3, body=struct.pack("<III", buffer_pa + 256, 12, 128)))
            start = struct.pack("<IQ", 4, len(dataset))
            end = struct.pack("<I", 4) + data[12:]
            result = struct.pack("<HI", 0x2001, 4)
            send(event(3, control=1), event(0x0E, sequence=14),
                 (diag.DATA, 1, ptp.encode_packet(ptp.START_DATA, start)
                  + ptp.encode_packet(ptp.END_DATA, end) + ptp.encode_packet(ptp.OP_RESPONSE, result)))
            expect(event(0x0E, control=1, sequence=14), recv_req)
            self._until(relay, lambda: not relay.streams[1].to_client)
            self.assertEqual(ptp.read_packet(client), (ptp.START_DATA, start))
            self.assertEqual(ptp.read_packet(client), (ptp.END_DATA, end))
            self.assertEqual(ptp.read_packet(client), (ptp.OP_RESPONSE, result))
            self.assertTrue(peer.command_initialized)
            self.assertTrue(peer.link_acknowledged)

            with patch.object(peer, "disconnect", wraps=peer.disconnect) as disconnect:
                client.shutdown(socket.SHUT_WR)
                expect((diag.CLOSE, 1, bytes(4)))
                disconnect.assert_called_once_with()
            self.assertEqual(relay.streams, {})
            self.assertFalse(peer.command_initialized)
            self.assertFalse(peer.link_acknowledged)
            self.assertTrue(peer.ready)
            self.assertEqual(peer.buffer_pa, buffer_pa)

    def test_diagnostic_peer_cli_requires_explicit_retail_start(self):
        args = ["--qemu", "qemu", "--nand", "nand.img", "--out", "run", "--diagnostic-peer"]
        with patch.object(diag, "run") as run, redirect_stderr(io.StringIO()) as stderr:
            with self.assertRaises(SystemExit) as error:
                diag.main(args)
            self.assertEqual(error.exception.code, 2)
            self.assertIn("--diagnostic-peer requires --start-retail-ptpip", stderr.getvalue())
            run.assert_not_called()

        results = dict(pong=True, get_device_info=True, extensions=True)
        with patch.object(diag, "run", return_value=results) as run, redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(diag.main(args + ["--start-retail-ptpip"]), 0)
            self.assertEqual(json.loads(stdout.getvalue()), results)
            config, = run.call_args.args
            self.assertTrue(config.diagnostic_peer)
            self.assertTrue(config.start_retail_ptpip)

    def test_initramfs_contains_only_diagnostic_entries(self):
        archive = diag.initramfs(b"\x7fELF")
        entries, offset = {}, 0
        while offset < len(archive):
            self.assertEqual(archive[offset:offset + 6], b"070701")
            fields = [int(archive[i:i + 8], 16) for i in range(offset + 6, offset + 110, 8)]
            size, major, minor, name_size = fields[6], fields[9], fields[10], fields[11]
            offset += 110
            name = archive[offset:offset + name_size - 1].decode("ascii")
            offset = (offset + name_size + 3) & ~3
            entries[name] = fields[1], major, minor, archive[offset:offset + size]
            offset = (offset + size + 3) & ~3
        self.assertEqual(tuple(entries), ("dev", "retail", "dev/mem", "dev/mtdblock0", "dev/kmsg",
                                          "dev/console", "init", "TRAILER!!!"))
        self.assertEqual(entries["dev/mem"], (0o20600, 1, 1, b""))
        self.assertEqual(entries["dev/mtdblock0"], (0o60600, 31, 0, b""))
        self.assertEqual(entries["init"], (0o100755, 0, 0, b"\x7fELF"))
        with self.assertRaises(ValueError):
            diag.initramfs(bytes(diag.MAX_INITRD))


if __name__ == "__main__":
    unittest.main()
