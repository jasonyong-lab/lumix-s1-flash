"""Byte-level replays for the pure Python MC892 PTP/IP IPC peer."""

import struct
import unittest

from qemu import mc892_ptp_bridge as bridge
from qemu import mc892_ptp_peer as peer


BUFFER = 0x80005000
IDENTITY = b"MC892-PTP-DIAG!!" + "MC892 DIAG_SHIM".encode("utf-16le").ljust(80, b"\0")


def record(subtype, control=0, sequence=0, body=b""):
    return (struct.pack("<5I", 0x39, control, sequence, 0, subtype) + body).ljust(488, b"\0")


def request(opcode, transaction, *parameters, phase=1):
    fields = struct.pack("<IHI", phase, opcode, transaction)
    return bridge.encode_packet(6, fields + struct.pack(f"<{len(parameters)}I", *parameters))


def command(opcode, transaction, *parameters):
    words = parameters + (0,) * (5 - len(parameters))
    return struct.pack("<IHHI5I", 32, 1, opcode, transaction, *words)


def completion(subtype, sequence=0, *, pa=BUFFER + 384, size=32, status=1):
    return record(subtype, sequence=sequence, body=struct.pack("<IIIH", pa, size, 128, status))


class RecordCodecTests(unittest.TestCase):
    def test_header_and_zero_padding(self):
        wire = peer.encode_record(0x13, control=1, sequence=0xFEDCBA98, body=b"x")
        self.assertEqual(wire, record(0x13, 1, 0xFEDCBA98, b"x"))
        event = peer.decode_record(wire)
        self.assertEqual((event.subtype, event.control, event.sequence), (0x13, 1, 0xFEDCBA98))
        self.assertEqual(event.body, b"x" + bytes(467))

    def test_full_body_round_trip_and_oversize_rejection(self):
        body = b"x" * 468
        self.assertEqual(peer.decode_record(peer.encode_record(4, body=body)).body, body)
        with self.assertRaises(ValueError):
            peer.encode_record(4, body=body + b"x")

    def test_nonzero_unused_header_word_is_ignored(self):
        wire = record(0x0D, sequence=19, body=b"abc")
        dirty = wire[:12] + bytes.fromhex("efbeadde") + wire[16:]
        self.assertEqual(peer.decode_record(dirty), peer.decode_record(wire))

    def test_malformed_record_and_out_of_range_header_rejected(self):
        valid = record(0x13)
        for wire in (b"", valid[:-1], valid + b"\0", b"\x38" + valid[1:],
                     valid[:4] + b"\x02" + valid[5:]):
            with self.subTest(wire=wire[:20], length=len(wire)), self.assertRaises(ValueError):
                peer.decode_record(wire)
        for arguments in ({"control": 2}, {"sequence": -1}, {"sequence": 2**32}):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                peer.encode_record(0x13, **arguments)
        with self.assertRaises(ValueError):
            peer.encode_record(2**32)


class BufferCodecTests(unittest.TestCase):
    def test_byte_layout_and_buffer_slot_round_trip(self):
        payload = bridge.MC892_INFO_PAYLOAD
        data = peer.encode_usb_container(2, 0x9104, 0x12345678, payload)
        self.assertEqual(data, bytes.fromhex("2c0000000200049178563412") + payload)
        self.assertEqual(peer.decode_usb_container(data), (2, 0x9104, 0x12345678, payload))
        response = peer.encode_usb_container(3, 0x2001, 0)
        self.assertEqual(response, bytes.fromhex("0c0000000300012000000000"))
        cmd = peer.encode_usb_container(1, 0x9102, 7, struct.pack("<5I", 0x10001, 0, 0, 0, 0))
        self.assertEqual(cmd, command(0x9102, 7, 0x10001))
        self.assertEqual(peer.decode_usb_container(cmd), (1, 0x9102, 7, cmd[12:]))
        self.assertEqual(peer.SLOT_OFFSETS, (0, 256, 384))
        self.assertEqual(peer.SLOT_SIZES, (256, 128, 128))
        for slot, wire in ((0, data), (1, response), (2, cmd)):
            with self.subTest(slot=slot):
                self.assertEqual(peer.encode_buffer_frame(slot, wire), bytes((slot,)) + wire)
                self.assertEqual(peer.decode_buffer_frame(bytes((slot,)) + wire), (slot, wire))

    def test_container_bounds_and_response_alignment(self):
        largest = peer.encode_usb_container(2, 0x1001, 0, bytes(244))
        self.assertEqual(len(largest), 256)
        self.assertEqual(len(peer.encode_buffer_frame(0, largest)), 257)
        response_params = struct.pack("<5I", 0x10001, 0, 0, 0, 0)
        response = peer.encode_usb_container(3, 0x2001, 0, response_params)
        self.assertEqual(len(response), 32)
        self.assertEqual(peer.decode_usb_container(response), (3, 0x2001, 0, response_params))
        for args in ((2, 0x1001, 0, bytes(245)), (1, 0x1001, 0),
                     (2, 0x10000, 0), (2, 0x1001, -1), (3, 0x2001, 0, b"x"),
                     (3, 0x2001, 0, bytes(24)), (3, 0x2001, 0, bytes(117)),
                     (1, 0x1001, 0, bytes(21))):
            with self.subTest(args=args[:3]), self.assertRaises(ValueError):
                peer.encode_usb_container(*args)
        for wire in (b"", largest[:-1], largest + b"\0", struct.pack("<IHHI", 12, 1, 0, 0),
                     struct.pack("<IHHI", 13, 3, 0x2001, 0) + b"x",
                     struct.pack("<IHHI", 129, 3, 0x2001, 0) + bytes(117),
                     struct.pack("<IHHI", 12, 4, 0, 0)):
            with self.subTest(wire=wire[:12]), self.assertRaises(ValueError):
                peer.decode_usb_container(wire)

    def test_wrong_slot_or_partial_frame_rejected(self):
        container = struct.pack("<IHHI", 12, 3, 0x2001, 0)
        for frame in (b"", b"\x01", b"\x00" + container, b"\xff" + container):
            with self.subTest(frame=frame), self.assertRaises(ValueError):
                peer.decode_buffer_frame(frame)
        for slot, wire in ((0, container), (1, command(0x1001, 0)), (2, container), (255, container)):
            with self.subTest(slot=slot):
                with self.assertRaises(ValueError):
                    peer.encode_buffer_frame(slot, wire)
                with self.assertRaises(ValueError):
                    peer.decode_buffer_frame(bytes((slot,)) + wire)


class DiagnosticPeerTests(unittest.TestCase):
    def setUp(self):
        self.outputs = []
        self.peer = peer.DiagnosticPeer(self.send_record, self.write_buffer)
        self.peer.set_buffer(BUFFER)

    def send_record(self, wire):
        self.outputs.append(("record", wire))

    def write_buffer(self, slot, wire):
        self.outputs.append(("buffer", slot, wire))

    def assert_outputs(self, *expected):
        self.assertEqual(self.outputs, list(expected))
        self.outputs.clear()

    def init_command(self):
        body = bytes(0x78 - 20) + struct.pack("<I", 5)
        self.peer.receive(record(0x0C, sequence=12, body=body))
        self.assert_outputs(("record", record(0x0C, 1, 12)),
                            ("record", record(2, body=IDENTITY + struct.pack("<III", 0x10000, 5, 0))))
        self.peer.receive(record(2, control=1))
        self.assertTrue(self.peer.command_initialized)
        self.assertFalse(self.peer.link_acknowledged)

    def connect(self):
        self.peer.receive(record(0x0A, control=1))
        self.assert_outputs(("record", record(9)),
                            ("record", record(0, body=IDENTITY + struct.pack("<III", 0x10000, 0, 0))))
        self.peer.receive(record(9, control=1))
        self.assertFalse(self.peer.ready)
        with self.assertRaisesRegex(ValueError, "startup"):
            self.init_command()
        self.peer.receive(record(0, control=1))
        self.assertTrue(self.peer.ready)
        self.init_command()
        self.peer.receive(record(0x13, sequence=13))
        self.assert_recv_req(0x13, 13)
        self.assertTrue(self.peer.link_acknowledged)

    def assert_recv_req(self, subtype, sequence):
        self.assert_outputs(("record", record(subtype, 1, sequence)),
                            ("record", record(7, body=struct.pack("<III", BUFFER + 384, 128, 128))))
        self.peer.receive(record(7, control=1))
        self.assert_outputs()

    def submit(self, opcode, transaction, *parameters):
        self.peer.expect_operation(request(opcode, transaction, *parameters))
        self.peer.receive_buffer(2, command(opcode, transaction, *parameters))
        self.peer.receive(completion(0x0D, 14))

    def assert_response(self, transaction, *, previous=0x0D, sequence=14, code=0x2001, payload=b""):
        wire = struct.pack("<IHHI", 12 + len(payload), 3, code, transaction) + payload
        self.assert_outputs(("record", record(previous, 1, sequence)),
                            ("buffer", 1, wire),
                            ("record", record(3, body=struct.pack("<III", BUFFER + 256, len(wire), 128))))
        self.peer.receive(record(3, control=1))
        self.assert_outputs()
        self.peer.receive(record(0x0E, sequence=16))
        self.assert_recv_req(0x0E, 16)

    def assert_data_phase(self, opcode, transaction, payload):
        wire = struct.pack("<IHHI", 12 + len(payload), 2, opcode, transaction) + payload
        self.assert_outputs(("record", record(0x0D, 1, 14)),
                            ("buffer", 0, wire),
                            ("record", record(4, body=struct.pack("<III", BUFFER, len(wire), 256))))
        self.peer.receive(record(4, control=1))
        with self.assertRaisesRegex(ValueError, "data_send_comp"):
            self.peer.receive(completion(0x15, status=0))
        self.assert_outputs()
        self.peer.receive(completion(0x15, 15))
        self.assert_response(transaction, previous=0x15, sequence=15)
        with self.assertRaisesRegex(ValueError, "data_send_comp"):
            self.peer.receive(completion(0x15))
        self.assert_outputs()

    def test_get_device_info_replay(self):
        self.connect()
        payload = bridge.device_info_fixture("MC892 DIAG_SHIM")
        self.assertEqual(len(payload), 75)
        self.submit(0x1001, 0)
        self.assert_data_phase(0x1001, 0, payload)
        self.assertFalse(self.peer.session_open)

    def test_vendor_open_read_close_and_session_not_open(self):
        self.connect()
        self.submit(0x9102, 0, 0x10001)
        self.assert_response(0, payload=struct.pack("<I", 0x10001))
        self.assertTrue(self.peer.session_open)
        self.submit(0x9104, 1)
        self.assert_data_phase(0x9104, 1, bridge.MC892_INFO_PAYLOAD)
        self.assertEqual(len(bridge.MC892_INFO_PAYLOAD), 32)
        self.submit(0x9103, 2)
        self.assert_response(2)
        self.assertFalse(self.peer.session_open)
        for opcode in (0x9103, 0x9104):
            with self.subTest(opcode=hex(opcode)):
                self.submit(opcode, 3)
                self.assert_response(3, code=0x2003)

    def test_writes_and_unlisted_operations_rejected_on_both_inputs(self):
        self.connect()
        self.peer.expect_operation(request(0x1001, 0))
        for opcode in (0x1002, 0x100B, 0x100C, 0x1016, 0x9105, 0x9801, 0xFFFF):
            with self.subTest(opcode=hex(opcode)):
                self.peer.receive_buffer(2, command(opcode, 0))
                with self.assertRaises(PermissionError):
                    self.peer.receive(completion(0x0D))
        self.init_command()
        for opcode in (0x1002, 0x100B, 0x100C, 0x1016, 0x9105, 0x9801, 0xFFFF):
            with self.subTest(opcode=hex(opcode)), self.assertRaises(PermissionError):
                self.peer.expect_operation(request(opcode, 0))
        self.assert_outputs()

    def test_malformed_client_request_is_rejected_before_approval(self):
        self.connect()
        normal = request(0x1001, 0)
        for wire in (normal[:-1], normal + b"\0", bridge.encode_packet(13),
                     struct.pack("<II", len(normal), 7) + normal[8:],
                     request(0x1001, 0, 0), request(0x1001, 0, phase=0),
                     request(0x1001, 0, phase=2), request(0x9102, 0), request(0x9102, 0, 1)):
            with self.subTest(wire=wire), self.assertRaises(ValueError):
                self.peer.expect_operation(wire)
        self.assert_outputs()
        self.submit(0x9102, 0, 0x10001)
        self.assert_response(0, payload=struct.pack("<I", 0x10001))

    def test_bad_descriptor_or_command_correlation_keeps_approved_request(self):
        self.connect()
        self.peer.expect_operation(request(0x9102, 8, 0x10001))
        event = completion(0x0D, 14)
        with self.assertRaisesRegex(ValueError, "missing guest USB command"):
            self.peer.receive(event)
        correct = command(0x9102, 8, 0x10001)
        for slot, wire in ((1, correct), (2, struct.pack("<IHHI", 12, 3, 0x2001, 8))):
            with self.subTest(slot=slot), self.assertRaises(ValueError):
                self.peer.receive_buffer(slot, wire)
        self.peer.receive_buffer(2, correct)
        for invalid in (completion(0x0D, pa=BUFFER), completion(0x0D, size=31), completion(0x0D, status=0)):
            with self.subTest(descriptor=invalid[20:34]), self.assertRaisesRegex(ValueError, "descriptor"):
                self.peer.receive(invalid)
        for invalid in (command(0x9104, 8), command(0x9102, 9, 0x10001),
                        command(0x9102, 8, 0x10002), command(0x9102, 8, 0x10001, 1)):
            self.peer.receive_buffer(2, invalid)
            with self.subTest(command=invalid), self.assertRaisesRegex(ValueError, "differs"):
                self.peer.receive(event)
        with self.assertRaisesRegex(ValueError, "already pending"):
            self.peer.expect_operation(request(0x1001, 8))
        self.assertFalse(self.peer.session_open)
        self.assert_outputs()
        self.peer.receive_buffer(2, correct)
        self.peer.receive(event)
        self.assert_response(8, payload=struct.pack("<I", 0x10001))
        with self.assertRaisesRegex(ValueError, "missing guest USB command"):
            self.peer.receive(event)

    def test_unexpected_ipc_subtype_and_invalid_shared_buffer(self):
        self.connect()
        for subtype, control in ((0x18, 0), (0x13, 1), (0x10, 1), (2, 0)):
            with self.subTest(subtype=subtype, control=control), self.assertRaises(ValueError):
                self.peer.receive(record(subtype, control))
        for address in (BUFFER - 512, BUFFER + 256, 0x80006000):
            with self.subTest(address=address), self.assertRaises(ValueError):
                self.peer.set_buffer(address)
        self.assert_outputs()
        self.peer = peer.DiagnosticPeer(self.send_record, self.write_buffer)
        self.peer.receive(record(0x0A, 1))
        self.peer.receive(record(0, 1))
        self.outputs.clear()
        self.init_command()
        self.peer.receive(record(0x13))
        self.assert_outputs(("record", record(0x13, 1)))
        self.peer.expect_operation(request(0x1001, 0))
        with self.assertRaisesRegex(ValueError, "shared block"):
            self.peer.receive(completion(0x0D))
        self.assert_outputs()

    def test_disconnect_and_stop_clear_in_flight_state(self):
        self.connect()
        for stop in (False, True):
            with self.subTest(stop=stop):
                self.submit(0x9102, 0, 0x10001)
                self.assert_response(0, payload=struct.pack("<I", 0x10001))
                self.submit(0x9104, 1)
                self.outputs.clear()
                self.peer.expect_operation(request(0x9103, 2))
                self.peer.receive_buffer(2, command(0x9103, 2))
                if stop:
                    self.peer.receive(record(0x11, sequence=5))
                    self.assert_outputs(("record", record(0x11, 1, 5)))
                else:
                    self.peer.disconnect()
                self.assert_reset()
                self.init_command()
                with self.assertRaisesRegex(ValueError, "data_send_comp"):
                    self.peer.receive(completion(0x15))
                with self.assertRaisesRegex(ValueError, "missing guest USB command"):
                    self.peer.receive(completion(0x0D))
                self.assert_outputs()
                self.submit(0x9104, 0)
                self.assert_response(0, code=0x2003)

    def assert_reset(self):
        self.assertTrue(self.peer.ready)
        self.assertEqual(self.peer.buffer_pa, BUFFER)
        self.assertFalse(self.peer.command_initialized)
        self.assertFalse(self.peer.link_acknowledged)
        self.assertFalse(self.peer.session_open)
        with self.assertRaisesRegex(ValueError, "uninitialized"):
            self.peer.expect_operation(request(0x1001, 0))

    def test_partial_delivery_failure_requires_fresh_connection(self):
        def send_record(wire):
            nonlocal fail_subtype
            if peer.decode_record(wire).subtype == fail_subtype:
                fail_subtype = None
                raise OSError("transport failed")
            self.send_record(wire)

        for fail_subtype in (4, 3):
            with self.subTest(fail_subtype=fail_subtype):
                self.peer = peer.DiagnosticPeer(send_record, self.write_buffer)
                self.peer.set_buffer(BUFFER)
                self.connect()
                if fail_subtype == 4:
                    self.submit(0x9102, 0, 0x10001)
                    self.assert_response(0, payload=struct.pack("<I", 0x10001))
                    with self.assertRaisesRegex(OSError, "transport failed"):
                        self.submit(0x9104, 1)
                    self.assertEqual(self.outputs, [
                        ("record", record(0x0D, 1, 14)),
                        ("buffer", 0, struct.pack("<IHHI", 44, 2, 0x9104, 1) + bridge.MC892_INFO_PAYLOAD),
                    ])
                else:
                    self.submit(0x1001, 0)
                    self.outputs.clear()
                    with self.assertRaisesRegex(OSError, "transport failed"):
                        self.peer.receive(completion(0x15, 15))
                    self.assert_outputs(("record", record(0x15, 1, 15)),
                                        ("buffer", 1, struct.pack("<IHHI", 12, 3, 0x2001, 0)))
                self.outputs.clear()
                self.assert_reset()
                self.init_command()
                self.submit(0x9104, 0)
                self.assert_response(0, code=0x2003)


if __name__ == "__main__":
    unittest.main()
