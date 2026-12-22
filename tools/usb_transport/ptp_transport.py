"""USB Still Image Class PTP containers, sessions and transport backends."""

from __future__ import annotations

import struct
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from enum import IntEnum
from threading import RLock

from .lut_wire import (
    DIAG_PAGE_SIZE, DIAG_READ, DIAG_WRITE, LUT_FLAG_BYPASS, LUT_FLAG_COMMIT_NOW,
    LUT_WIRE_MAGIC, PTP_OP_DIAG_MEM, PTP_OP_LUT_STATUS, PTP_OP_LUT_STREAM,
    UINT32_MAX, LUTHeader, LUTStatus, diag_chunks, validate_stream_params,
)

DEFAULT_VID = 0x04DA
DEFAULT_PID = 0x2374
# ISO 15740: OpenSession is 0x1002 and CloseSession is 0x1003. 0x1001 is
# GetDeviceInfo and must never be sent as a session opener.
SESSION_OPCODES = (0x1002, 0x1003)
# Earlier drafts shipped (0x1001, 0x1002); keep the pair reachable for the
# vendor firmware built against that mistake, but never as the default.
LEGACY_SESSION_OPCODES = (0x1001, 0x1002)

PTP_RC_OK = 0x2001
PTP_RC_GENERAL_ERROR = 0x2002
PTP_RC_SESSION_NOT_OPEN = 0x2003
PTP_RC_INVALID_TRANSACTION = 0x2004
PTP_RC_OPERATION_NOT_SUPPORTED = 0x2005
PTP_RC_INVALID_PARAMETER = 0x201D
PTP_RC_SESSION_ALREADY_OPEN = 0x201E

HEADER = struct.Struct("<IHHI")
MAX_CONTAINER_SIZE = 16 * 1024 * 1024
BULK_READ_SIZE = 16 * 1024


class ContainerType(IntEnum):
    COMMAND = 1
    DATA = 2
    RESPONSE = 3


class PTPError(Exception):
    """Base class for USB PTP errors."""


class PTPIOError(PTPError):
    """USB transport failure."""


class PTPTimeoutError(PTPIOError):
    """A USB I/O call timed out."""


class PTPProtocolError(PTPError):
    """Malformed or unexpected PTP framing or session state."""


class PTPResponseError(PTPError):
    def __init__(self, opcode: int, response: "PTPContainer"):
        self.opcode = opcode
        self.response_code = response.code
        self.transaction_id = response.transaction_id
        self.params = response.params
        super().__init__(
            f"PTP operation 0x{opcode:04x}, transaction {self.transaction_id}: "
            f"response 0x{response.code:04x}, params {self.params}"
        )


def _note_cleanup_error(exc: BaseException, cleanup_error: PTPError) -> None:
    if hasattr(exc, "add_note"):
        exc.add_note(str(cleanup_error))
    else:
        exc.__notes__ = [*getattr(exc, "__notes__", ()), str(cleanup_error)]


def _check_container_layout(length: int, kind: int) -> None:
    if not HEADER.size <= length <= MAX_CONTAINER_SIZE:
        raise PTPProtocolError(f"invalid PTP container size {length}")
    if kind not in (ContainerType.COMMAND, ContainerType.DATA, ContainerType.RESPONSE):
        raise PTPProtocolError(f"unexpected PTP container type {kind}")
    if kind != ContainerType.DATA and (length > HEADER.size + 20 or length % 4):
        raise PTPProtocolError("invalid PTP parameter block")


def _next_transaction_id(tid: int) -> int:
    return 1 if tid == UINT32_MAX - 1 else tid + 1


@dataclass(frozen=True)
class PTPContainer:
    kind: ContainerType
    code: int
    transaction_id: int
    payload: bytes = b""

    def encode(self) -> bytes:
        length = HEADER.size + len(self.payload)
        _check_container_layout(length, self.kind)
        return HEADER.pack(length, self.kind, self.code, self.transaction_id) + self.payload

    @classmethod
    def decode(cls, frame: bytes) -> "PTPContainer":
        if len(frame) < HEADER.size:
            raise PTPProtocolError("truncated PTP container header")
        length, kind, code, tid = HEADER.unpack_from(frame)
        _check_container_layout(length, kind)
        if length != len(frame):
            raise PTPProtocolError("PTP container length differs from header")
        return cls(ContainerType(kind), code, tid, frame[HEADER.size:])

    @property
    def params(self) -> tuple[int, ...]:
        if self.kind == ContainerType.DATA:
            raise PTPProtocolError("data containers have no parameters")
        return tuple(value for (value,) in struct.iter_unpack("<I", self.payload))


class _ContainerBuffer:
    def __init__(self):
        self.data = bytearray()

    def pop(self) -> PTPContainer | None:
        if len(self.data) < HEADER.size:
            return None
        length, kind, _, _ = HEADER.unpack_from(self.data)
        _check_container_layout(length, kind)
        if len(self.data) < length:
            return None
        container = PTPContainer.decode(bytes(self.data[:length]))
        del self.data[:length]
        return container


class TransportBackend(ABC):
    """The device I/O boundary. Reads may return partial frames or a USB ZLP."""

    @abstractmethod
    def write_bulk(self, data: bytes, timeout_ms: int) -> None:
        """Send one complete frame or raise PTPIOError."""

    @abstractmethod
    def read_bulk(self, size: int, timeout_ms: int) -> bytes:
        """Read at most size bytes. A timeout with no bytes raises PTPTimeoutError."""

    @abstractmethod
    def read_interrupt(self, size: int, timeout_ms: int) -> bytes:
        """Read raw interrupt endpoint data."""

    @abstractmethod
    def close(self) -> None:
        """Release backend resources. Closing an already closed backend is harmless."""


class PyUSBBackend(TransportBackend):
    """PyUSB with its libusb-1.0 backend on Linux and macOS."""

    def __init__(
        self, vid: int = DEFAULT_VID, pid: int = DEFAULT_PID, *,
        preserve_usb_settings: bool = False,
    ):
        try:
            from usb import core, util
            from usb.backend import libusb1
        except ImportError as exc:
            raise PTPIOError("PyUSB is required for physical USB access") from exc

        backend = libusb1.get_backend()
        if backend is None:
            raise PTPIOError("libusb 1.0 backend not found")
        self._core = core
        self._util = util
        try:
            self._device = core.find(idVendor=vid, idProduct=pid, backend=backend)
        except core.USBError as exc:
            raise PTPIOError(f"USB enumeration failed: {exc}") from exc
        if self._device is None:
            raise PTPIOError(f"USB device {vid:04x}:{pid:04x} not found")
        self._interface_number = None
        self._detached = False
        try:
            self._claim_ptp_interface(preserve_usb_settings)
        except (core.USBError, PTPError) as exc:
            try:
                self.close()
            except PTPError as cleanup_error:
                _note_cleanup_error(exc, cleanup_error)
            raise PTPIOError(f"USB device {vid:04x}:{pid:04x}: {exc}") from exc

    def _find_endpoints(self, config, *, default_alternate_only: bool = False):
        util = self._util
        required = (
            (util.ENDPOINT_TYPE_BULK, util.ENDPOINT_IN),
            (util.ENDPOINT_TYPE_BULK, util.ENDPOINT_OUT),
            (util.ENDPOINT_TYPE_INTR, util.ENDPOINT_IN),
        )
        for interface in config:
            if default_alternate_only and interface.bAlternateSetting:
                continue
            if (interface.bInterfaceClass, interface.bInterfaceSubClass,
                    interface.bInterfaceProtocol) != (6, 1, 1):
                continue
            endpoints = {
                (util.endpoint_type(ep.bmAttributes), util.endpoint_direction(ep.bEndpointAddress)): ep
                for ep in interface
            }
            if all(key in endpoints for key in required):
                return interface, *(endpoints[key] for key in required)
        return None

    def _claim_ptp_interface(self, preserve_usb_settings: bool) -> None:
        device = self._device
        try:
            config = device.get_active_configuration()
        except self._core.USBError as exc:
            if preserve_usb_settings or exc.strerror != "Configuration not set":
                raise
            for config in device:
                if self._find_endpoints(config) is not None:
                    device.set_configuration(config.bConfigurationValue)
                    break
            else:
                raise PTPIOError("no USB Still Image configuration")
            config = device.get_active_configuration()

        selected = self._find_endpoints(config, default_alternate_only=preserve_usb_settings)
        if selected is None:
            if preserve_usb_settings:
                raise PTPIOError("no default-alternate PTP interface with the required endpoints")
            raise PTPIOError("no PTP interface with Bulk-IN, Bulk-OUT and Interrupt-IN")
        interface, self.bulk_in, self.bulk_out, self.interrupt_in = selected
        number = interface.bInterfaceNumber
        self._interface_number = number
        if sys.platform.startswith("linux") and device.is_kernel_driver_active(number):
            if preserve_usb_settings:
                raise PTPIOError("PTP interface is held by a kernel driver")
            device.detach_kernel_driver(number)
            self._detached = True
        self._util.claim_interface(device, number)
        if interface.bAlternateSetting:
            device.set_interface_altsetting(number, interface.bAlternateSetting)

    def _io(self, call, *args):
        if self._device is None:
            raise PTPIOError("USB backend is closed")
        try:
            return call(*args)
        except self._core.USBTimeoutError as exc:
            raise PTPTimeoutError(str(exc)) from exc
        except self._core.USBError as exc:
            raise PTPIOError(str(exc)) from exc

    def write_bulk(self, data: bytes, timeout_ms: int) -> None:
        count = self._io(self.bulk_out.write, data, timeout_ms)
        if count != len(data):
            raise PTPIOError(f"short USB bulk write ({count}/{len(data)} bytes)")
        if data and len(data) % (self.bulk_out.wMaxPacketSize & 0x7FF) == 0:
            # The Still Image Class terminates a full-packet final transfer with a ZLP.
            self._io(self.bulk_out.write, b"", timeout_ms)

    def read_bulk(self, size: int, timeout_ms: int) -> bytes:
        packet_size = self.bulk_in.wMaxPacketSize & 0x7FF
        # Keep the libusb buffer packet aligned even when only a header is needed.
        if size < packet_size:
            raise ValueError("bulk read limit is smaller than one USB packet")
        aligned_size = size // packet_size * packet_size
        return bytes(self._io(self.bulk_in.read, aligned_size, timeout_ms))

    def read_interrupt(self, size: int, timeout_ms: int) -> bytes:
        return bytes(self._io(self.interrupt_in.read, size, timeout_ms))

    def close(self) -> None:
        device = self._device
        if device is None:
            return
        self._device = None
        try:
            try:
                if self._detached:
                    try:
                        self._util.release_interface(device, self._interface_number)
                    finally:
                        device.attach_kernel_driver(self._interface_number)
            finally:
                self._util.dispose_resources(device)
        except self._core.USBError as exc:
            raise PTPIOError(f"USB cleanup failed: {exc}") from exc


@dataclass(frozen=True)
class PTPResult:
    response: PTPContainer
    data: bytes | None


class PTPTransport:
    """Serialize transactions on one USB session."""

    def __init__(
        self, backend: TransportBackend, *, timeout_ms: int = 1000,
        read_retries: int = 2, session_opcodes: tuple[int, int] = SESSION_OPCODES,
    ):
        if timeout_ms <= 0 or read_retries < 0:
            raise ValueError("timeout_ms must be positive and read_retries nonnegative")
        self.backend = backend
        self.timeout_ms = timeout_ms
        self.read_retries = read_retries
        self.open_opcode, self.close_opcode = session_opcodes
        self.lock = RLock()
        self.session_id: int | None = None
        self._next_tid = 1
        self._received = _ContainerBuffer()
        self._desynced = self._closed = False

    def _ensure_ready(self) -> None:
        if self._closed:
            raise PTPProtocolError("transport is closed")
        if self._desynced:
            raise PTPProtocolError("PTP synchronization lost; reconnect before issuing commands")

    def _read_container(self) -> PTPContainer:
        retries = self.read_retries
        saw_zlp = False
        while (container := self._received.pop()) is None:
            try:
                data = self.backend.read_bulk(BULK_READ_SIZE, self.timeout_ms)
            except PTPTimeoutError:
                if not retries:
                    raise
                retries -= 1
                continue
            if data:
                self._received.data.extend(data)
                retries = self.read_retries
                saw_zlp = False
            elif saw_zlp:
                raise PTPProtocolError("repeated empty USB reads")
            else:
                saw_zlp = True
        return container

    def _exchange(
        self, opcode: int, tid: int, params: tuple[int, ...],
        data_out: bytes | None = None, expect_data: bool = False,
    ) -> PTPResult:
        if len(params) > 5 or (data_out is not None and expect_data):
            raise ValueError("PTP allows up to five parameters and one data direction")
        command = PTPContainer(
            ContainerType.COMMAND, opcode, tid, struct.pack(f"<{len(params)}I", *params)
        ).encode()
        outgoing = None
        if data_out is not None:
            outgoing = PTPContainer(ContainerType.DATA, opcode, tid, data_out).encode()
        try:
            self.backend.write_bulk(command, self.timeout_ms)
            if outgoing is not None:
                self.backend.write_bulk(outgoing, self.timeout_ms)
            response = self._read_container()
            data = None
            if response.kind == ContainerType.DATA:
                if not expect_data or (response.code, response.transaction_id) != (opcode, tid):
                    raise PTPProtocolError("unexpected PTP data phase or transaction identifier")
                data = response.payload
                response = self._read_container()
            if response.kind != ContainerType.RESPONSE or response.transaction_id != tid:
                raise PTPProtocolError("unexpected PTP response or transaction identifier")
            if response.code == PTP_RC_OK and expect_data and data is None:
                raise PTPProtocolError("successful PTP response omitted its data phase")
        except BaseException:
            # A command may already have taken effect. Never replay it after I/O failure.
            self._desynced = True
            raise
        if response.code != PTP_RC_OK:
            raise PTPResponseError(opcode, response)
        return PTPResult(response, data)

    def open_session(self, session_id: int = 1) -> None:
        with self.lock:
            self._ensure_ready()
            if self.session_id is not None:
                raise PTPProtocolError("session already open")
            if not 1 <= session_id <= UINT32_MAX:
                raise ValueError("session_id must be a nonzero uint32")
            self._exchange(self.open_opcode, 0, (session_id,))
            self.session_id = session_id
            self._next_tid = 1

    def execute(
        self, opcode: int, params: tuple[int, ...] = (), *,
        data_out: bytes | None = None, expect_data: bool = False,
    ) -> PTPResult:
        with self.lock:
            self._ensure_ready()
            if self.session_id is None:
                raise PTPProtocolError("open a PTP session first")
            if opcode in (self.open_opcode, self.close_opcode):
                raise ValueError("use open_session() or close_session() for session operations")
            return self._in_session(opcode, params, data_out, expect_data)

    def _in_session(
        self, opcode: int, params: tuple[int, ...],
        data_out: bytes | None = None, expect_data: bool = False,
    ) -> PTPResult:
        tid = self._next_tid
        try:
            result = self._exchange(opcode, tid, params, data_out, expect_data)
        except PTPResponseError:
            self._next_tid = _next_transaction_id(tid)
            raise
        self._next_tid = _next_transaction_id(tid)
        return result

    def close_session(self) -> None:
        with self.lock:
            self._ensure_ready()
            if self.session_id is not None:
                self._in_session(self.close_opcode, ())
                self.session_id = None

    def close(self) -> None:
        with self.lock:
            if self._closed:
                return
            try:
                if not self._desynced:
                    self.close_session()
            except BaseException as exc:
                try:
                    self.backend.close()
                except PTPError as cleanup_error:
                    _note_cleanup_error(exc, cleanup_error)
                raise
            else:
                self.backend.close()
            finally:
                self.session_id = None
                self._closed = True

    def __enter__(self) -> "PTPTransport":
        try:
            self.open_session()
        except BaseException as exc:
            self.__exit__(type(exc), exc, exc.__traceback__)
            raise
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        try:
            self.close()
        except PTPError as cleanup_error:
            if exc is None:
                raise
            _note_cleanup_error(exc, cleanup_error)


class MockPTPDeviceBackend(TransportBackend):
    """A byte-oriented LUT responder with an isolated diagnostic memory window."""

    def __init__(
        self, *, read_fragment_size: int = BULK_READ_SIZE, diag_base: int = 0,
        diag_size: int = 64 * 1024, session_opcodes: tuple[int, int] = SESSION_OPCODES,
    ):
        if read_fragment_size <= 0 or diag_size < 0 or not 0 <= diag_base <= UINT32_MAX:
            raise ValueError("invalid mock fragment size or diagnostic window")
        if diag_size > UINT32_MAX + 1 - diag_base:
            raise ValueError("mock diagnostic window exceeds uint32 address space")
        self.read_fragment_size = read_fragment_size
        self.read_timeouts = 0
        self.open_opcode, self.close_opcode = session_opcodes
        self.diag_base = diag_base
        self.memory = bytearray(diag_size)
        self.command_log: list[PTPContainer] = []
        self.status = LUTStatus(LUT_WIRE_MAGIC, 0, 0, 0, 0, 0, 0, 0, bytes(36))
        self.session_id: int | None = None
        self.closed = False
        self._next_tid = 1
        self._incoming = _ContainerBuffer()
        self._outgoing = bytearray()
        self._pending: PTPContainer | None = None

    def write_bulk(self, data: bytes, timeout_ms: int) -> None:
        if self.closed:
            raise PTPIOError("mock USB backend is closed")
        self._incoming.data.extend(data)
        while (container := self._incoming.pop()) is not None:
            if self._pending is not None:
                command, self._pending = self._pending, None
                if (container.kind, container.code, container.transaction_id) != (
                    ContainerType.DATA, command.code, command.transaction_id,
                ):
                    raise PTPProtocolError("mock device received an unexpected data container")
                self._finish_data_out(command, container.payload)
            elif container.kind == ContainerType.COMMAND:
                self.command_log.append(container)
                self._handle_command(container)
            else:
                raise PTPProtocolError("mock device expected a command container")

    def _handle_command(self, command: PTPContainer) -> None:
        opcode, tid, params = command.code, command.transaction_id, command.params
        if opcode == self.open_opcode:
            if self.session_id is not None:
                self._reply(command, PTP_RC_SESSION_ALREADY_OPEN)
            elif tid != 0 or len(params) != 1 or not params[0]:
                self._reply(command, PTP_RC_INVALID_PARAMETER)
            else:
                self.session_id, self._next_tid = params[0], 1
                self._reply(command)
            return
        if self.session_id is None:
            self._reply(command, PTP_RC_SESSION_NOT_OPEN)
            return
        if tid != self._next_tid:
            self._reply(command, PTP_RC_INVALID_TRANSACTION)
            return
        self._next_tid = _next_transaction_id(tid)
        if opcode == self.close_opcode and not params:
            self.session_id = None
            self._reply(command)
        else:
            self._handle_operation(command)

    def _handle_operation(self, command: PTPContainer) -> None:
        opcode, params = command.code, command.params
        if opcode == PTP_OP_LUT_STATUS and not params:
            self._reply(command, data=self.status.encode())
        elif opcode == PTP_OP_LUT_STREAM and len(params) == 3:
            self._pending = command
        elif opcode == PTP_OP_DIAG_MEM and len(params) == 3:
            address, size, direction = params
            if direction == DIAG_WRITE:
                self._pending = command
            elif direction == DIAG_READ and (area := self._diag_slice(address, size)) is not None:
                self._reply(command, data=bytes(self.memory[area]))
            else:
                self._reply(command, PTP_RC_INVALID_PARAMETER)
        elif opcode in (self.close_opcode, PTP_OP_LUT_STATUS, PTP_OP_LUT_STREAM, PTP_OP_DIAG_MEM):
            self._reply(command, PTP_RC_INVALID_PARAMETER)
        else:
            self._reply(command, PTP_RC_OPERATION_NOT_SUPPORTED)

    def _diag_slice(self, address: int, size: int) -> slice | None:
        offset = address - self.diag_base
        if (
            0 <= offset <= len(self.memory) - size
            and 0 < size <= DIAG_PAGE_SIZE
            and list(diag_chunks(address, size)) == [(address, size)]
        ):
            return slice(offset, offset + size)
        return None

    def _finish_data_out(self, command: PTPContainer, data: bytes) -> None:
        first, second, third = command.params
        if command.code == PTP_OP_DIAG_MEM:
            area = self._diag_slice(first, second)
            if area is None or len(data) != second:
                self._reply(command, PTP_RC_INVALID_PARAMETER)
                return
            self.memory[area] = data
        else:
            try:
                validate_stream_params(first, second, third)
            except ValueError:
                self._reply(command, PTP_RC_INVALID_PARAMETER)
                return
            crc = self.status.active_lut_crc
            if third & LUT_FLAG_BYPASS:
                if data:
                    self._reply(command, PTP_RC_INVALID_PARAMETER)
                    return
            else:
                try:
                    crc = LUTHeader.from_binlut(data).crc32
                except ValueError:
                    self._reply(command, PTP_RC_GENERAL_ERROR)
                    return
            if third & LUT_FLAG_COMMIT_NOW:
                self.status = replace(
                    self.status, active_lut_crc=crc, strength_permille=second,
                    state_flags=third & ~LUT_FLAG_COMMIT_NOW,
                    commit_counter=(self.status.commit_counter + 1) & UINT32_MAX,
                )
        self._reply(command)

    def _reply(
        self, command: PTPContainer, code: int = PTP_RC_OK, data: bytes | None = None,
        *, params: tuple[int, ...] = (),
    ) -> None:
        tid = command.transaction_id
        if data is not None:
            self._outgoing.extend(PTPContainer(ContainerType.DATA, command.code, tid, data).encode())
        payload = struct.pack(f"<{len(params)}I", *params)
        self._outgoing.extend(PTPContainer(ContainerType.RESPONSE, code, tid, payload).encode())

    def read_bulk(self, size: int, timeout_ms: int) -> bytes:
        if self.closed:
            raise PTPIOError("mock USB backend is closed")
        if self.read_timeouts:
            self.read_timeouts -= 1
            raise PTPTimeoutError("injected mock bulk read timeout")
        if not self._outgoing:
            raise PTPTimeoutError("mock device has no bulk data")
        count = min(size, self.read_fragment_size)
        data = bytes(self._outgoing[:count])
        del self._outgoing[:count]
        return data

    def read_interrupt(self, size: int, timeout_ms: int) -> bytes:
        if self.closed:
            raise PTPIOError("mock USB backend is closed")
        raise PTPTimeoutError("mock device has no interrupt data")

    def close(self) -> None:
        self.closed = True
        self.session_id = None
        self._pending = None
        self._incoming.data.clear()
        self._outgoing.clear()
