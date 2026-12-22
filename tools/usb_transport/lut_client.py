"""Host interface to the project LUT and diagnostic PTP extensions."""

from .lut_wire import (
    DIAG_READ, DIAG_WRITE, LUT_FLAG_BYPASS, LUT_FLAG_COMMIT_NOW, LUT_FLAG_ENABLE,
    PTP_OP_DIAG_MEM, PTP_OP_LUT_STATUS, PTP_OP_LUT_STREAM, UINT32_MAX,
    LUTHeader, LUTStatus, LUTWireError, diag_chunks, validate_stream_params,
)
from .ptp_transport import PTPError, PTPTransport

DEFAULT_PUSH_FLAGS = LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW


class LUTVerificationError(PTPError):
    """A response was successful but the post-commit LUT status disagrees."""


class LUTClient:
    def __init__(self, transport: PTPTransport):
        self.transport = transport

    def status(self) -> LUTStatus:
        result = self.transport.execute(PTP_OP_LUT_STATUS, expect_data=True)
        return LUTStatus.decode(result.data)

    def _commit(self, profile_mask: int, strength: int, flags: int, data: bytes) -> LUTStatus:
        validate_stream_params(profile_mask, strength, flags)
        with self.transport.lock:
            before = self.status()
            self.transport.execute(PTP_OP_LUT_STREAM, (profile_mask, strength, flags), data_out=data)
            after = self.status()
        advance = (after.commit_counter - before.commit_counter) & UINT32_MAX
        if not 0 < advance < (1 << 31):
            raise LUTVerificationError(
                f"LUT commit counter did not advance ({before.commit_counter} -> {after.commit_counter})"
            )
        return after

    def push(
        self, binlut: bytes, *, profile_mask: int = 1, strength_permille: int = 1000,
        flags: int = DEFAULT_PUSH_FLAGS,
    ) -> LUTStatus:
        if not flags & LUT_FLAG_COMMIT_NOW or flags & LUT_FLAG_BYPASS:
            raise ValueError("push requires COMMIT_NOW and forbids BYPASS")
        header = LUTHeader.from_binlut(binlut)
        status = self._commit(profile_mask, strength_permille, flags, binlut)
        if status.active_lut_crc != header.crc32:
            raise LUTVerificationError(
                f"active LUT CRC {status.active_lut_crc:08x} differs from upload {header.crc32:08x}"
            )
        return status

    def bypass(self, *, profile_mask: int = 1) -> LUTStatus:
        status = self._commit(profile_mask, 0, LUT_FLAG_BYPASS | LUT_FLAG_COMMIT_NOW, b"")
        if not status.state_flags & LUT_FLAG_BYPASS:
            raise LUTVerificationError("device status did not report BYPASS")
        return status

    def diag_read(self, address: int, length: int) -> bytes:
        data = bytearray()
        with self.transport.lock:
            for offset, size in diag_chunks(address, length):
                result = self.transport.execute(
                    PTP_OP_DIAG_MEM, (offset, size, DIAG_READ), expect_data=True,
                )
                if len(result.data) != size:
                    raise LUTWireError(
                        f"diagnostic read at 0x{offset:08x} returned {len(result.data)}/{size} bytes"
                    )
                data.extend(result.data)
        return bytes(data)

    def diag_write(self, address: int, data: bytes) -> None:
        """Write to the peer's diagnostic window. Completed chunks take effect immediately."""
        with self.transport.lock:
            for offset, size in diag_chunks(address, len(data)):
                start = offset - address
                self.transport.execute(
                    PTP_OP_DIAG_MEM, (offset, size, DIAG_WRITE), data_out=data[start:start + size],
                )
