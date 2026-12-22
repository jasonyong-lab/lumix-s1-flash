"""Pure Python peer for the MC892 ptpip service's diagnostic IPC.

The 488-byte little-endian record starts with [0x39, control, sequence,
zero, subtype] as five uint32s at offsets 0x00/04/08/0c/10. Control 0
initiates an exchange, and 1 is an acknowledgement or a startup notice.
Echo the sequence for synchronous requests. Async notifications use sequence
zero in the diagnostic transport.

Retail /usr/pvc/bin/ptpip IPC subtypes (verified from ptpip strings/disasm):
- Peer -> ptpip (control 0, ACKed by ptpip with control 1):
    0: [API]Start_Req          2: [API]Send_Session_Res
    3: [API]Send_Res           4: [API]Send_Data
    7: [API]Recv_Req           9: [API]Stop_Compulsorily
- ptpip -> Peer (control 0, ACKed by peer with control 1 echoing sequence):
    0x0a: startup notice (control 1)
    0x0c: ptpip_session_req         0x0d: ptpip_operation_req
    0x0e: ptpip_operation_res       0x10: ptpip_cancel_packet
    0x11: ptpip_stop                0x13: ptpip_session_establish
    0x15: ptpip_data_send_comp

Operation delivery uses a USB-style RX buffer posted by the peer via
subtype 7 ([API]Recv_Req, 0x136ec). Without an active Recv_Req buffer in
lgOpeContAdr, ptpip_recv_task blocks in 0x12fac -> pthread_cond_wait at
0x13178 on the first Type-6 OperationRequest. With Recv_Req posted to slot 2
(buffer_pa + 0x180, 128 B), ptpip writes a 32-byte USB Command container
(<IHHI5I>) into slot 2 and emits subtype 0x0d (ptpip_operation_req) with
descriptor (pa, valid_bytes=32, max_size, status=1).

For operations with a data phase (0x1001, 0x9104), the peer stages the USB
Data container (kind 2) in slot 0 (buffer_pa + 0x000, 256 B), sends subtype 4
([API]Send_Data), waits for subtype 0x15 (ptpip_data_send_comp, status=1 on
final EndDataPacket 0x20000008 -> 0x12abc) so Send_Res cannot race Send_Data
(0x16004/0x183d8), and then stages the USB Response container (kind 3) in
slot 1 (buffer_pa + 0x100, 128 B) and sends subtype 3 ([API]Send_Res). After
ptpip emits subtype 0x0e (ptpip_operation_res), the peer re-posts subtype 7
([API]Recv_Req) for the next operation.
"""

from dataclasses import dataclass
import struct


EVENT_BYTES = 488
EVENT_HEADER = struct.Struct("<5I")
PTPIP_EVENT = 0x39
PEER_BUFFER_SLOT = 256
DATA_SLOT, RESPONSE_SLOT, COMMAND_SLOT = 0, 1, 2
SLOT_OFFSETS = (0, 256, 384)
SLOT_SIZES = (256, 128, 128)
_SLOT_TO_KIND = {DATA_SLOT: 2, RESPONSE_SLOT: 3, COMMAND_SLOT: 1}
_KIND_TO_SLOT = {kind: slot for slot, kind in _SLOT_TO_KIND.items()}
USB_CONTAINER = struct.Struct("<IHHI")
_USB_COMMAND_PARAMS = struct.Struct("<5I")
_BUFFER_DESCRIPTOR = struct.Struct("<III")
_INCOMING_DESCRIPTOR = struct.Struct("<IIIH")
_WIRE_HEADER = struct.Struct("<II")
_WIRE_REQUEST = struct.Struct("<IHI")
_UINT32_MAX = 0xFFFFFFFF

_START_REQ, _SEND_SESSION_RES, _SEND_RES, _SEND_DATA = 0, 2, 3, 4
_RECV_REQ, _STOP_COMPULSORILY = 7, 9
_STARTUP, _SESSION_REQ, _OPERATION_REQ, _OPERATION_RES = 0x0A, 0x0C, 0x0D, 0x0E
_STOP, _SESSION_ESTABLISH, _DATA_SEND_COMP = 0x11, 0x13, 0x15
_ASYNC_ACKS = {_START_REQ, _SEND_SESSION_RES, _SEND_RES, _SEND_DATA, _RECV_REQ, _STOP_COMPULSORILY}

VERSION = 0x00010000
GET_DEVICE_INFO = 0x1001
OPEN_MC892_SESSION, CLOSE_MC892_SESSION, GET_MC892_INFO = 0x9102, 0x9103, 0x9104
MC892_SESSION_ID = 0x00010001
_OK, _SESSION_NOT_OPEN = 0x2001, 0x2003
_READ_ONLY_OPERATIONS = {
    GET_DEVICE_INFO: 0, OPEN_MC892_SESSION: 1, CLOSE_MC892_SESSION: 0, GET_MC892_INFO: 0,
}
# Diagnostic fixtures follow mc892_ptp_bridge.py's read-only loopback profile.
_NAME = "MC892 DIAG_SHIM"
_IDENTITY_PREFIX = b"MC892-PTP-DIAG!!" + _NAME.encode("utf-16le").ljust(80, b"\0")
_MC892_INFO = struct.pack("<8I", 0x00010001, 0x07E30002, 20, 0, 0, 0, 3, 0xFFFFF011)
_MODEL = (_NAME + "\0").encode("utf-16le")
_DEVICE_INFO = (
    struct.pack("<HIHBHI", 100, 0, 0, 0, 0, len(_READ_ONLY_OPERATIONS))
    + struct.pack("<4H", *_READ_ONLY_OPERATIONS)
    + bytes(17)
    + bytes((len(_MODEL) // 2,)) + _MODEL
    + bytes(2)
)


@dataclass(frozen=True)
class EventRecord:
    control: int
    sequence: int
    subtype: int
    body: bytes


def encode_record(subtype, *, control=0, sequence=0, body=b""):
    """Encode a fixed-size IPC record, padding its body with zeros."""
    if control not in (0, 1) or len(body) > EVENT_BYTES - EVENT_HEADER.size:
        raise ValueError("invalid PTP/IP IPC record control or body size")
    try:
        header = EVENT_HEADER.pack(PTPIP_EVENT, control, sequence, 0, subtype)
    except struct.error as error:
        raise ValueError("invalid PTP/IP IPC record header word") from error
    return (header + body).ljust(EVENT_BYTES, b"\0")


def decode_record(wire):
    """Validate a complete IPC record and return its body with padding intact."""
    if len(wire) != EVENT_BYTES:
        raise ValueError("PTP/IP IPC record must be 488 bytes")
    # Retail ptpip leaves header word +0x0c uninitialized on stack (11f5c/11a20).
    event, control, sequence, _unused, subtype = EVENT_HEADER.unpack_from(wire)
    if event != PTPIP_EVENT or control not in (0, 1):
        raise ValueError("invalid PTP/IP IPC record header")
    return EventRecord(control, sequence, subtype, bytes(wire[EVENT_HEADER.size:]))


def encode_usb_container(kind, code, transaction, payload=b""):
    """Encode a USB-format command (1), data (2), or response (3) container."""
    if kind not in _KIND_TO_SLOT:
        raise ValueError("invalid shared USB container kind or size")
    slot = _KIND_TO_SLOT[kind]
    length = USB_CONTAINER.size + len(payload)
    if length > SLOT_SIZES[slot]:
        raise ValueError("invalid shared USB container kind or size")
    if kind == 1 and len(payload) != _USB_COMMAND_PARAMS.size:
        raise ValueError("invalid USB command container parameter size")
    if kind == 3 and (len(payload) % 4 or len(payload) > 20):
        raise ValueError("invalid USB response parameter size")
    try:
        return USB_CONTAINER.pack(length, kind, code, transaction) + payload
    except struct.error as error:
        raise ValueError("invalid shared USB container header field") from error


def decode_usb_container(wire):
    """Return (kind, code, transaction, payload) from exact container bytes."""
    if not USB_CONTAINER.size <= len(wire) <= PEER_BUFFER_SLOT:
        raise ValueError("invalid shared USB container size")
    length, kind, code, transaction = USB_CONTAINER.unpack_from(wire)
    if length != len(wire) or kind not in _KIND_TO_SLOT:
        raise ValueError("invalid shared USB container header")
    slot = _KIND_TO_SLOT[kind]
    if length > SLOT_SIZES[slot]:
        raise ValueError("invalid shared USB container size")
    payload = bytes(wire[USB_CONTAINER.size:])
    if kind == 1 and len(payload) != _USB_COMMAND_PARAMS.size:
        raise ValueError("invalid USB command container parameter size")
    if kind == 3 and (len(payload) % 4 or len(payload) > 20):
        raise ValueError("invalid USB response parameter size")
    return kind, code, transaction, payload


def encode_buffer_frame(slot, container):
    """Prefix a container with the relay's one-byte buffer slot."""
    kind, _, _, _ = decode_usb_container(container)
    if _SLOT_TO_KIND.get(slot) != kind:
        raise ValueError("USB container kind does not match its shared slot")
    return bytes((slot,)) + container


def decode_buffer_frame(frame):
    """Return (slot, container) from a complete relay buffer frame body."""
    if not 1 + USB_CONTAINER.size <= len(frame) <= 1 + PEER_BUFFER_SLOT:
        raise ValueError("invalid shared buffer frame size")
    slot, container = frame[0], bytes(frame[1:])
    kind, _, _, _ = decode_usb_container(container)
    if _SLOT_TO_KIND.get(slot) != kind:
        raise ValueError("USB container kind does not match its shared slot")
    return slot, container


class DiagnosticPeer:
    """Handle retail IPC using ordered send_record(bytes), write_buffer(slot, bytes) callbacks.

    Call expect_operation() with an approved client's complete wire request
    before forwarding it, receive_buffer() when the guest forwards a Recv_Req
    command container (slot 2), and receive() with complete incoming IPC records.
    Calls are serial. The caller forwards one operation at a time and waits
    for its TCP response before reusing the shared slots.
    """

    def __init__(self, send_record, write_buffer):
        self._send_record = send_record
        self._write_buffer = write_buffer
        self.buffer_pa = None
        self.ready = False
        self._starting = False
        self.disconnect()

    def set_buffer(self, address):
        """Register the relay's aligned 512-byte ICSM allocation."""
        if not 0x80005000 <= address < 0x80006000 or address % (2 * PEER_BUFFER_SLOT):
            raise ValueError("invalid diagnostic peer shared block address")
        self.buffer_pa = address

    def disconnect(self):
        """Clear TCP association and vendor session, keeping IPC startup and buffer state."""
        self.command_initialized = False
        self.link_acknowledged = False
        self.session_open = False
        self._connection = None
        self._expected = None
        self._command_container = None
        self._pending_response = None

    def receive_buffer(self, slot, container):
        """Stage a 32-byte USB Command container copied from guest slot 2."""
        if slot != COMMAND_SLOT:
            raise ValueError("guest may only forward the Recv_Req command slot")
        kind, _, _, _ = decode_usb_container(container)
        if kind != 1:
            raise ValueError("expected a USB command container in slot 2")
        self._command_container = container

    def expect_operation(self, packet):
        """Approve a single outstanding type-6 request before guest delivery."""
        if not self.command_initialized:
            raise ValueError("PTP/IP command channel is uninitialized")
        if self._expected is not None:
            raise ValueError("a PTP/IP operation is already pending")
        if len(packet) < _WIRE_HEADER.size + _WIRE_REQUEST.size:
            raise ValueError("truncated PTP/IP operation request")
        length, packet_type = _WIRE_HEADER.unpack_from(packet)
        phase, opcode, transaction = _WIRE_REQUEST.unpack_from(packet, _WIRE_HEADER.size)
        if length != len(packet) or packet_type != 6 or phase != 1:
            raise ValueError("invalid read-only PTP/IP operation header")
        count = self._parameter_count(opcode)
        offset = _WIRE_HEADER.size + _WIRE_REQUEST.size
        if length != offset + 4 * count:
            raise ValueError("invalid read-only PTP/IP operation parameter length")
        parameters = struct.unpack_from(f"<{count}I", packet, offset)
        if opcode == OPEN_MC892_SESSION and parameters[0] >> 16 != 1:
            raise ValueError("MC892 session parameter must have high word 0x0001")
        self._expected = opcode, transaction, parameters

    def receive(self, wire):
        """Consume one service record and emit any matching IPC replies."""
        event = decode_record(wire)
        if event.control == 1:
            self._handle_ack(event.subtype)
        elif event.subtype == _SESSION_REQ:
            if not self.ready:
                raise ValueError("PTP/IP peer startup is incomplete")
            connection, = struct.unpack_from("<I", event.body, 0x78 - EVENT_HEADER.size)
            self.disconnect()
            self._ack(event)
            self._emit(_SEND_SESSION_RES, _IDENTITY_PREFIX + struct.pack("<III", VERSION, connection, 0))
            self._connection = None if connection in (0, _UINT32_MAX) else connection
            self.command_initialized = True
        elif event.subtype == _STOP:
            self.disconnect()
            self._ack(event)
        elif event.subtype == _SESSION_ESTABLISH and self.command_initialized:
            self._ack(event)
            self.link_acknowledged = True
            if self.buffer_pa is not None:
                self._post_recv_req()
        elif event.subtype == _OPERATION_REQ and self.command_initialized:
            self._operation(event)
        elif event.subtype == _DATA_SEND_COMP and self.command_initialized:
            self._data_complete(event)
        elif event.subtype == _OPERATION_RES and self.ready:
            self._ack(event)
            if self.command_initialized and self.buffer_pa is not None:
                self._post_recv_req()
        else:
            raise ValueError(f"unexpected PTP/IP IPC request {event.subtype:#x} for peer state")

    def _handle_ack(self, subtype):
        if subtype == _STARTUP:
            self.disconnect()
            self.ready = False
            self._starting = True
            self._emit(_STOP_COMPULSORILY)
            self._emit(_START_REQ, _IDENTITY_PREFIX + struct.pack("<III", VERSION, 0, 0))
        elif subtype == _START_REQ and self._starting:
            self.ready = True
            self._starting = False
        elif subtype not in _ASYNC_ACKS:
            raise ValueError(f"unexpected PTP/IP IPC acknowledgement {subtype:#x}")

    def _emit(self, subtype, body=b""):
        self._send_record(encode_record(subtype, body=body))

    def _ack(self, event):
        self._send_record(encode_record(event.subtype, control=1, sequence=event.sequence))

    def _post_recv_req(self):
        address = self.buffer_pa + SLOT_OFFSETS[COMMAND_SLOT]
        span = SLOT_SIZES[COMMAND_SLOT]
        self._emit(_RECV_REQ, _BUFFER_DESCRIPTOR.pack(address, span, span))

    @staticmethod
    def _parameter_count(opcode):
        if opcode not in _READ_ONLY_OPERATIONS:
            raise PermissionError(f"0x{opcode:04x} is outside the read-only operation allowlist")
        return _READ_ONLY_OPERATIONS[opcode]

    def _operation(self, event):
        if self.buffer_pa is None:
            raise ValueError("diagnostic peer shared block is unavailable")
        if self._pending_response is not None:
            raise ValueError("a PTP/IP data phase is already in flight")
        pa, valid_bytes, _, status = _INCOMING_DESCRIPTOR.unpack_from(event.body)
        if pa != self.buffer_pa + SLOT_OFFSETS[COMMAND_SLOT] or valid_bytes != 32 or status != 1:
            raise ValueError("unexpected Recv_Req completion descriptor")
        if self._command_container is None:
            raise ValueError("missing guest USB command container for ptpip_operation_req")
        _, opcode, transaction, payload = decode_usb_container(self._command_container)
        words = _USB_COMMAND_PARAMS.unpack(payload)
        count = self._parameter_count(opcode)
        if self._expected != (opcode, transaction, tuple(words[:count])) or any(words[count:]):
            raise ValueError("retail IPC operation differs from the approved PTP/IP request")

        code, data, response = _OK, b"", b""
        session_open = self.session_open
        if opcode == GET_DEVICE_INFO:
            data = _DEVICE_INFO
        elif opcode == OPEN_MC892_SESSION:
            session_open = True
            response = struct.pack("<I", MC892_SESSION_ID)
        elif not session_open:
            code = _SESSION_NOT_OPEN
        elif opcode == CLOSE_MC892_SESSION:
            session_open = False
        elif opcode == GET_MC892_INFO:
            data = _MC892_INFO

        try:
            self._ack(event)
            if data:
                self._pending_response = (code, transaction, response)
                self._container(DATA_SLOT, _SEND_DATA, encode_usb_container(2, opcode, transaction, data))
            else:
                self._container(RESPONSE_SLOT, _SEND_RES, encode_usb_container(3, code, transaction, response))
        except Exception:
            self.disconnect()
            raise
        self._command_container = None
        self._expected = None
        self.session_open = session_open

    def _data_complete(self, event):
        _, _, _, status = _INCOMING_DESCRIPTOR.unpack_from(event.body)
        if status != 1 or self._pending_response is None:
            raise ValueError("unexpected ptpip_data_send_comp event")
        code, transaction, response = self._pending_response
        self._pending_response = None
        try:
            self._ack(event)
            self._container(RESPONSE_SLOT, _SEND_RES, encode_usb_container(3, code, transaction, response))
        except Exception:
            self.disconnect()
            raise

    def _container(self, slot, subtype, wire):
        self._write_buffer(slot, wire)
        address = self.buffer_pa + SLOT_OFFSETS[slot]
        self._emit(subtype, _BUFFER_DESCRIPTOR.pack(address, len(wire), SLOT_SIZES[slot]))
