# SPDX-License-Identifier: GPL-2.0-only
"""Host-side parser for the Lutista+ plugin slot format. No device access."""
from dataclasses import dataclass
import hashlib
import struct
import zlib


ARENA = 0x00E50000
SLOT = 65536
BASE = ARENA + 4 * SLOT
MAGIC = 0x4C503153
HEADER = struct.Struct("<IHHIIIIII32s")
CORE_MAGIC = 0x4B443153
ABI = (2, 3)


@dataclass(frozen=True)
class Image:
    slot: int
    minor: int
    base: int
    entry: int
    bss: int
    data: bytes


def parse(blob: bytes, *, flash: bool = False) -> Image:
    if len(blob) < HEADER.size:
        raise ValueError("truncated S1P header")
    mag, major, minor, base, entry, size, bss, crc, flags, digest = HEADER.unpack_from(blob)
    if mag != MAGIC or major != ABI[0] or flags:
        raise ValueError("unsupported S1P magic, ABI or flags")
    slot, remain = divmod(base - ARENA, SLOT)
    if remain or not 0 <= slot < 16:
        raise ValueError("invalid slot")
    if flash and (base != BASE or entry != (BASE | 1) or minor != ABI[1]):
        raise ValueError("expected FLASH.S1P for ABI 2.3+, slot 4")
    if (size == 0 or size + bss > SLOT or len(blob) != size + HEADER.size or
            not base <= entry < base + size or not (entry & 1)):
        raise ValueError("invalid S1P length, BSS or Thumb entry")
    data = blob[HEADER.size:]
    if zlib.crc32(data) != crc or hashlib.sha256(data).digest() != digest:
        raise ValueError("invalid S1P payload checksum")
    return Image(slot, minor, base, entry, bss, data)


def pack(data: bytes, entry: int, bss: int) -> bytes:
    if bss < 0:
        raise ValueError("negative BSS span")
    hdr = HEADER.pack(MAGIC, *ABI, BASE, entry, len(data), bss,
                      zlib.crc32(data), 0, hashlib.sha256(data).digest())
    blob = hdr + data
    parse(blob, flash=True)
    return blob
