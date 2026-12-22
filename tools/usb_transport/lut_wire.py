"""Wire structures shared by the LUT client and the loopback device."""

import struct
import zlib
from dataclasses import dataclass

UINT32_MAX = 0xFFFFFFFF

LUT_WIRE_MAGIC = 0x54554C31
LUT_WIRE_VERSION = 1
PTP_OP_LUT_STATUS = 0x9F01
PTP_OP_LUT_STREAM = 0x9F02
PTP_OP_DIAG_MEM = 0x9F03

LUT_FLAG_ENABLE = 1 << 0
LUT_FLAG_COMMIT_NOW = 1 << 1
LUT_FLAG_BYPASS = 1 << 2
LUT_FLAGS = LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW | LUT_FLAG_BYPASS

LUT_HEADER = struct.Struct("<IHBBIII12s")
LUT_STATUS = struct.Struct("<IIIIIHHI36s")

# Host/mock conventions for fields unspecified by lut_wire_v1.h.
DIAG_READ = 0
DIAG_WRITE = 1
DIAG_PAGE_SIZE = 4096


class LUTWireError(ValueError):
    """A payload does not match the LUT wire format."""


@dataclass(frozen=True)
class LUTHeader:
    magic: int
    version: int
    grid_size: int
    pixel_fmt: int
    payload_size: int
    crc32: int
    flags: int
    reserved: bytes

    @classmethod
    def from_binlut(cls, blob: bytes) -> "LUTHeader":
        if len(blob) < LUT_HEADER.size:
            raise LUTWireError("truncated .binlut header")
        header = cls(*LUT_HEADER.unpack_from(blob))
        if header.magic != LUT_WIRE_MAGIC or header.version != LUT_WIRE_VERSION:
            raise LUTWireError("invalid .binlut magic or version")
        if header.grid_size not in (17, 33) or header.pixel_fmt not in (0, 1, 2):
            raise LUTWireError("unsupported .binlut grid or pixel format")
        payload = memoryview(blob)[LUT_HEADER.size:]
        if len(payload) != header.payload_size:
            raise LUTWireError(".binlut payload size differs from header")
        crc = zlib.crc32(payload)
        if crc != header.crc32:
            raise LUTWireError(
                f".binlut CRC mismatch: header {header.crc32:08x}, computed {crc:08x}"
            )
        return header


@dataclass(frozen=True)
class LUTStatus:
    magic: int
    active_profile_id: int
    active_lut_crc: int
    commit_counter: int
    reload_counter: int
    strength_permille: int
    state_flags: int
    target_buf_addr: int
    reserved: bytes

    @classmethod
    def decode(cls, data: bytes) -> "LUTStatus":
        if len(data) != LUT_STATUS.size:
            raise LUTWireError(f"LUT status must be 64 bytes, received {len(data)}")
        status = cls(*LUT_STATUS.unpack(data))
        if status.magic != LUT_WIRE_MAGIC:
            raise LUTWireError(f"invalid LUT status magic {status.magic:08x}")
        if status.strength_permille > 1000:
            raise LUTWireError(f"invalid LUT status strength {status.strength_permille}")
        return status

    def encode(self) -> bytes:
        return LUT_STATUS.pack(
            self.magic, self.active_profile_id, self.active_lut_crc, self.commit_counter,
            self.reload_counter, self.strength_permille, self.state_flags,
            self.target_buf_addr, self.reserved,
        )


def validate_stream_params(profile_mask: int, strength: int, flags: int) -> None:
    if not 0 <= profile_mask <= UINT32_MAX:
        raise ValueError("profile_mask must fit in uint32")
    if not 0 <= strength <= 1000:
        raise ValueError("strength_permille must be in 0..1000")
    if flags < 0 or flags & ~LUT_FLAGS:
        raise ValueError("unknown LUT flags")


def diag_chunks(address: int, length: int):
    if not (0 <= address <= UINT32_MAX and 0 <= length <= UINT32_MAX + 1 - address):
        raise ValueError("diagnostic range must fit in a uint32 address space")
    while length:
        size = min(length, DIAG_PAGE_SIZE - address % DIAG_PAGE_SIZE)
        yield address, size
        address += size
        length -= size
