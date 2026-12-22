#!/usr/bin/env python3
"""Read-only MC892 PTP/IP diagnostics and a loopback fixture."""

import argparse
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
import json
import select
import socket
import struct
import sys
import uuid


PORT = 15740
LOOPBACK = "127.0.0.1"
VERSION = 0x00010000
MAX_PAYLOAD = 1024 * 1024
INIT_COMMAND, INIT_COMMAND_ACK, INIT_EVENT, INIT_EVENT_ACK, INIT_FAIL = range(1, 6)
OP_REQUEST, OP_RESPONSE, EVENT, START_DATA, DATA = range(6, 11)
END_DATA, PING, PONG = range(12, 15)
OK, SESSION_NOT_OPEN, OP_NOT_SUPPORTED = 0x2001, 0x2003, 0x2005
INVALID_PARAMETER = 0x201D
GET_DEVICE_INFO = 0x1001
OPEN_MC892_SESSION, CLOSE_MC892_SESSION, GET_MC892_INFO = 0x9102, 0x9103, 0x9104
MC892_SESSION_ID = 0x00010001
READ_ONLY_OPERATIONS = {
    GET_DEVICE_INFO: 0, OPEN_MC892_SESSION: 1, CLOSE_MC892_SESSION: 0, GET_MC892_INFO: 0,
}
READ_DATA_OPERATIONS = {GET_DEVICE_INFO, GET_MC892_INFO}
MC892_INFO_PAYLOAD = struct.pack(
    "<8I", 0x00010001, 0x07E30002, 0x14, 0, 0, 0, 3, 0xFFFFF011,
)
PONG_WIRE = bytes.fromhex("08 00 00 00 0e 00 00 00")
HEADER = struct.Struct("<II")
REQUEST = struct.Struct("<IHI")
RESPONSE = struct.Struct("<HI")
DATA_LENGTH = struct.Struct("<IQ")


class ProtocolError(ValueError):
    """A peer sent an invalid or unexpected PTP/IP packet."""


class OperationError(ProtocolError):
    def __init__(self, opcode, response):
        super().__init__(f"operation 0x{opcode:04x} returned 0x{response:04x}")
        self.response = response


def encode_packet(packet_type, payload=b""):
    if len(payload) > MAX_PAYLOAD:
        raise ProtocolError("PTP/IP packet exceeds size limit")
    return HEADER.pack(HEADER.size + len(payload), packet_type) + payload


def _header(header):
    if len(header) < HEADER.size:
        raise ProtocolError("truncated PTP/IP header")
    length, packet_type = HEADER.unpack_from(header)
    if not HEADER.size <= length <= HEADER.size + MAX_PAYLOAD:
        raise ProtocolError("invalid PTP/IP packet length")
    return length, packet_type


def decode_packet(wire):
    length, packet_type = _header(wire)
    if len(wire) != length:
        raise ProtocolError("PTP/IP packet size differs from header")
    return packet_type, wire[HEADER.size:]


def _read_exact(peer, size, *, allow_eof=False):
    data = bytearray()
    while len(data) < size:
        chunk = peer.recv(size - len(data))
        if not chunk:
            if allow_eof and not data:
                raise EOFError("PTP/IP channel closed")
            raise ProtocolError("truncated PTP/IP packet")
        data.extend(chunk)
    return bytes(data)


def read_packet(peer):
    length, packet_type = _header(_read_exact(peer, HEADER.size, allow_eof=True))
    return packet_type, _read_exact(peer, length - HEADER.size)


def validate_pong(wire):
    if wire != PONG_WIRE:
        raise ProtocolError("expected the exact 8-byte PTP/IP Pong")


def _send(peer, packet_type, payload=b""):
    peer.sendall(encode_packet(packet_type, payload))


def _init_identity(guid, name):
    return guid + (name + "\0").encode("utf-16le") + struct.pack("<I", VERSION)


def _valid_identity(payload):
    return (len(payload) >= 22 and len(payload) % 2 == 0
            and payload[-6:-4] == b"\0\0"
            and struct.unpack_from("<I", payload, len(payload) - 4)[0] >> 16 == 1)


def _check_read_only(opcode, parameters):
    if opcode not in READ_ONLY_OPERATIONS:
        raise PermissionError(f"0x{opcode:04x} is outside the read-only operation allowlist")
    if len(parameters) != READ_ONLY_OPERATIONS[opcode]:
        raise ValueError(f"wrong parameter count for 0x{opcode:04x}")
    if opcode == OPEN_MC892_SESSION and parameters[0] >> 16 != 1:
        raise ValueError("MC892 session parameter must have high word 0x0001")


def check_client_packet(packet_type, payload, channel):
    """Validate complete client packets before passing them to the diagnostic UART."""
    if channel is None:
        if packet_type == INIT_COMMAND and _valid_identity(payload):
            return "command"
        if packet_type == INIT_EVENT and len(payload) == 4:
            return "events"
    if channel == "command" and packet_type == OP_REQUEST and _valid_parameter_length(payload, REQUEST):
        phase, opcode, _ = REQUEST.unpack_from(payload)
        if phase == 1:
            _check_read_only(opcode, _parameters(payload, REQUEST))
            return channel
    if channel == "events" and packet_type in (PING, PONG) and not payload:
        return channel
    raise ProtocolError("PTP/IP packet is outside the diagnostic client protocol")


@dataclass(frozen=True)
class OperationResult:
    opcode: int
    transaction_id: int
    parameters: tuple
    data: bytes

    def usb_data_container(self):
        """Reconstruct the USB-format PTP data container for vendor operation 0x9104."""
        if self.opcode != GET_MC892_INFO or len(self.data) != 32:
            raise ValueError("expected the 32-byte MC892 device information dataset")
        return struct.pack("<IHHI", 44, 2, self.opcode, self.transaction_id) + self.data


class PTPClient:
    """A synchronous PTP/IP connection with a fail-closed operation allowlist."""

    def __init__(self, command, events, initialization=None):
        self.command = command
        self.events = events
        self.transaction_id = 0
        self._session_open = False
        self.initialization = initialization

    @classmethod
    @contextmanager
    def connect(cls, host=LOOPBACK, port=PORT, timeout=3):
        with ExitStack() as stack:
            command = stack.enter_context(socket.create_connection((host, port), timeout))
            try:
                _send(command, INIT_COMMAND, _init_identity(uuid.uuid4().bytes, "MC892 diagnostics"))
                packet_type, payload = read_packet(command)
            except (OSError, EOFError, ProtocolError) as error:
                raise ProtocolError(f"command initialization: {error}") from error
            if packet_type == INIT_FAIL:
                raise ProtocolError("PTP/IP command initialization rejected")
            if packet_type != INIT_COMMAND_ACK or not _valid_identity(payload[4:]):
                raise ProtocolError("invalid PTP/IP command initialization reply")
            events = stack.enter_context(socket.create_connection((host, port), timeout))
            try:
                _send(events, INIT_EVENT, payload[:4])
                reply = read_packet(events)
            except (OSError, EOFError, ProtocolError) as error:
                raise ProtocolError(f"event initialization: {error}") from error
            if reply != (INIT_EVENT_ACK, b""):
                raise ProtocolError("invalid PTP/IP event initialization reply")
            initialization = {
                "connection_id": struct.unpack_from("<I", payload)[0],
                "init_command_ack_bytes": HEADER.size + len(payload),
                "init_event_ack": encode_packet(*reply).hex(" "),
            }
            yield cls(command, events, initialization)

    def probe(self):
        _send(self.events, PING)
        while True:
            packet_type, payload = read_packet(self.events)
            if packet_type == EVENT:
                continue
            if packet_type == PING and not payload:
                _send(self.events, PONG)
                continue
            wire = encode_packet(packet_type, payload)
            validate_pong(wire)
            return wire

    def operation(self, opcode, *parameters):
        _check_read_only(opcode, parameters)

        # Preserve the MC892 session opener's wire ID of zero. GetDeviceInfo
        # can also use zero outside a session, without consuming an in-session ID.
        if not self._session_open and opcode in (GET_DEVICE_INFO, OPEN_MC892_SESSION):
            transaction = 0
        else:
            transaction = self.transaction_id or 1
        request = REQUEST.pack(1, opcode, transaction) + struct.pack(f"<{len(parameters)}I", *parameters)
        if transaction:
            self.transaction_id = 1 if transaction == 0xFFFFFFFE else transaction + 1
        _send(self.command, OP_REQUEST, request)
        packet_type, payload = read_packet(self.command)
        data = b""
        has_data = packet_type == START_DATA
        if has_data:
            if opcode not in READ_DATA_OPERATIONS:
                raise ProtocolError("unexpected data phase")
            data = self._read_data(transaction, payload)
            packet_type, payload = read_packet(self.command)
        if packet_type != OP_RESPONSE or not _valid_parameter_length(payload, RESPONSE):
            raise ProtocolError("invalid PTP/IP operation response")
        code, returned_transaction = RESPONSE.unpack_from(payload)
        if returned_transaction != transaction:
            raise ProtocolError("PTP/IP response transaction ID mismatch")
        if code != OK:
            raise OperationError(opcode, code)
        if opcode in READ_DATA_OPERATIONS and (not has_data or not data):
            raise ProtocolError("expected a nonempty PTP/IP data phase")
        if opcode == GET_MC892_INFO and len(data) != 32:
            raise ProtocolError("0x9104 must return a 32-byte PTP/IP dataset")
        if opcode == OPEN_MC892_SESSION and not self._session_open:
            self._session_open = True
            self.transaction_id = 1
        elif opcode == CLOSE_MC892_SESSION:
            self._session_open = False
            self.transaction_id = 0
        return OperationResult(opcode, transaction, _parameters(payload, RESPONSE), data)

    def _read_data(self, transaction, start):
        if len(start) != DATA_LENGTH.size:
            raise ProtocolError("invalid PTP/IP StartData packet")
        data_transaction, length = DATA_LENGTH.unpack(start)
        if data_transaction != transaction or length > MAX_PAYLOAD:
            raise ProtocolError("invalid PTP/IP data transaction or length")
        data = bytearray()
        while True:
            packet_type, payload = read_packet(self.command)
            if (packet_type not in (DATA, END_DATA) or len(payload) < 4
                    or struct.unpack_from("<I", payload)[0] != transaction):
                raise ProtocolError("invalid PTP/IP data packet")
            chunk = payload[4:]
            if len(data) + len(chunk) > length or (packet_type == DATA and not chunk):
                raise ProtocolError("PTP/IP data size differs from StartData")
            data.extend(chunk)
            if packet_type == END_DATA:
                if len(data) != length:
                    raise ProtocolError("incomplete PTP/IP data phase")
                return bytes(data)


def _valid_parameter_length(payload, fields):
    length = len(payload) - fields.size
    return 0 <= length <= 20 and length % 4 == 0


def _parameters(payload, fields):
    return tuple(word for (word,) in struct.iter_unpack("<I", payload[fields.size:]))


def device_info_fixture(model):
    """Encode a synthetic DeviceInfo dataset with a PTP model string."""
    if "\0" in model:
        raise ValueError("PTP model string contains an embedded NUL")
    encoded = model.encode("utf-16le")
    model_units = len(encoded) // 2
    if model_units > 254:
        raise ValueError("PTP model string exceeds 254 UTF-16 code units")
    model_field = bytes((model_units + 1,)) + encoded + b"\0\0" if encoded else b"\0"
    codes = tuple(READ_ONLY_OPERATIONS)
    header = struct.pack("<HIHBHI", 100, 0, 0, 0, 0, len(codes))
    operations = struct.pack(f"<{len(codes)}H", *codes)
    return header + operations + bytes(16) + b"\0" + model_field + b"\0\0"


def serve_mock(listener, timeout=3):
    """Serve one diagnostic session on an already bound IPv4 loopback listener."""
    if listener.family != socket.AF_INET or listener.getsockname()[0] != LOOPBACK:
        raise ValueError("mock requires an IPv4 loopback listener")
    with ExitStack() as stack:
        command = stack.enter_context(listener.accept()[0])
        command.settimeout(timeout)
        packet_type, payload = read_packet(command)
        if packet_type != INIT_COMMAND or not _valid_identity(payload):
            raise ProtocolError("invalid mock command initialization")
        connection_id = struct.pack("<I", 1)
        _send(command, INIT_COMMAND_ACK, connection_id + _init_identity(uuid.uuid4().bytes, "MC892 mock"))
        events = stack.enter_context(listener.accept()[0])
        events.settimeout(timeout)
        if read_packet(events) != (INIT_EVENT, connection_id):
            raise ProtocolError("invalid mock event initialization")
        _send(events, INIT_EVENT_ACK)

        session_open = False
        while True:
            readable, _, _ = select.select([command, events], [], [], timeout)
            if not readable:
                raise TimeoutError("mock session idle timeout")
            for peer in readable:
                try:
                    packet_type, payload = read_packet(peer)
                except EOFError:
                    return
                if peer == events:
                    if (packet_type, payload) != (PING, b""):
                        raise ProtocolError("mock expected an 8-byte Probe Request")
                    _send(events, PONG)
                else:
                    session_open = _mock_operation(command, packet_type, payload, session_open)


def _mock_operation(command, packet_type, payload, session_open):
    if packet_type != OP_REQUEST or not _valid_parameter_length(payload, REQUEST):
        raise ProtocolError("invalid mock operation request")
    phase, opcode, transaction = REQUEST.unpack_from(payload)
    parameters = _parameters(payload, REQUEST)
    code, response_parameters, data = OK, b"", b""
    if phase != 1 or opcode not in READ_ONLY_OPERATIONS:
        code = OP_NOT_SUPPORTED
    elif len(parameters) != READ_ONLY_OPERATIONS[opcode]:
        code = INVALID_PARAMETER
    elif opcode == OPEN_MC892_SESSION:
        if parameters[0] >> 16 != 1:
            code = INVALID_PARAMETER
        else:
            session_open = True
            response_parameters = struct.pack("<I", MC892_SESSION_ID)
    elif opcode == GET_DEVICE_INFO:
        data = device_info_fixture("MC892 loopback mock")
    elif not session_open:
        code = SESSION_NOT_OPEN
    elif opcode == CLOSE_MC892_SESSION:
        session_open = False
    elif opcode == GET_MC892_INFO:
        data = MC892_INFO_PAYLOAD

    if data:
        transaction_wire = struct.pack("<I", transaction)
        _send(command, START_DATA, DATA_LENGTH.pack(transaction, len(data)))
        # Exercise both data packet types even for small datasets.
        _send(command, DATA, transaction_wire + data[:8])
        _send(command, END_DATA, transaction_wire + data[8:])
    _send(command, OP_RESPONSE, RESPONSE.pack(code, transaction) + response_parameters)
    return session_open


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=LOOPBACK, help="PTP/IP peer (default: IPv4 loopback)")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--timeout", type=float, default=3)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--mock", action="store_true", help="serve one local test client; --port 0 selects a free port")
    modes.add_argument("--probe-only", action="store_true", help="initialize TCP channels and check Pong only")
    modes.add_argument("--device-info-only", action="store_true", help="probe and issue only 0x1001 GetDeviceInfo")
    modes.add_argument("--extensions-only", action="store_true", help="probe and issue only 0x9102, 0x9104 and 0x9103")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535 or (args.port == 0 and not args.mock):
        parser.error("invalid port")
    if not 0 < args.timeout < float("inf"):
        parser.error("--timeout must be finite and positive")
    if args.mock and args.host != LOOPBACK:
        parser.error("mock can only listen on 127.0.0.1")
    try:
        if args.mock:
            with socket.create_server((LOOPBACK, args.port)) as listener:
                print(json.dumps({"mode": "mock", "port": listener.getsockname()[1]}), flush=True)
                serve_mock(listener, args.timeout)
        else:
            with PTPClient.connect(args.host, args.port, args.timeout) as client:
                pong = client.probe().hex(" ")
                result = dict(client.initialization, pong=pong)
                if args.probe_only:
                    print(json.dumps(result))
                    return 0
                if args.device_info_only:
                    standard = client.operation(GET_DEVICE_INFO)
                    result.update({"1001": "2001", "1001_dataset_bytes": len(standard.data)})
                    print(json.dumps(result))
                    return 0
                opened = client.operation(OPEN_MC892_SESSION, MC892_SESSION_ID)
                try:
                    vendor = client.operation(GET_MC892_INFO)
                    if not args.extensions_only:
                        standard = client.operation(GET_DEVICE_INFO)
                        result["1001_dataset_bytes"] = len(standard.data)
                except OperationError:
                    with suppress(OSError, EOFError, ProtocolError):
                        client.operation(CLOSE_MC892_SESSION)
                    raise
                client.operation(CLOSE_MC892_SESSION)
            result.update({"9102": "2001", "9103": "2001", "9104": "2001",
                           "9102_response_parameters": opened.parameters,
                           "9104_dataset_bytes": len(vendor.data),
                           "9104_usb_container_bytes": len(vendor.usb_data_container())})
            print(json.dumps(result))
    except (OSError, EOFError, ProtocolError) as error:
        print(f"ptp bridge: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
