"""Index ARMv7-A instruction encodings and data patterns in a raw image."""

import argparse
import json
import struct
from pathlib import Path


ARM_CACHE_OPS = {0xEE070F3A: "DCCMVAC", 0xEE070F3E: "DCCIMVAC"}
THUMB_CACHE_OPS = {0x0F3A: "DCCMVAC", 0x0F3E: "DCCIMVAC"}
CORE_OPCODES = frozenset(range(0x1001, 0x1006))
TABLE_STRIDES = (2, 4, 8, 12, 16)
PROFILE_LABELS = (
    "LUT_3D_SIZE", ".vlt", ".VLT", "PhotoStyle", "PHOTO_STYLE", "ViewAssist",
    "V-Log", "VLOG", "STANDARD", "MONOCHROME", "L.MONOCHROME", "VIVID",
    "NATURAL", "Cinelike",
)
CONTEXT_BYTES = 48


def audit_cache_sync_ops(image: bytes, base_addr: int = 0) -> list:
    """Return encoding matches at offsets aligned within the image."""
    hits = []
    words = memoryview(image)[:len(image) // 4 * 4]
    for index, (word,) in enumerate(struct.iter_unpack("<I", words)):
        mnemonic = ARM_CACHE_OPS.get(word & 0xFFFF0FFF)
        if mnemonic:
            offset = index * 4
            hits.append({"offset": offset, "address": base_addr + offset,
                         "isa": "ARM32", "mnemonic": mnemonic, "rt": (word >> 12) & 0xF})

    offset = image.find(b"\x07\xee")
    while 0 <= offset <= len(image) - 4:
        if offset % 2 == 0:
            hw2, = struct.unpack_from("<H", image, offset + 2)
            mnemonic = THUMB_CACHE_OPS.get(hw2 & 0x0FFF)
            if mnemonic:
                hits.append({"offset": offset, "address": base_addr + offset,
                             "isa": "Thumb-2", "mnemonic": mnemonic, "rt": hw2 >> 12})
        offset = image.find(b"\x07\xee", offset + 1)

    return sorted(hits, key=lambda hit: hit["offset"])


def index_protocol_tables(image: bytes) -> list:
    """Find starts of runs of core opcodes in consecutive slots at each stride."""
    hits = []
    halfwords = memoryview(image)[:len(image) // 2 * 2]
    read_opcode = struct.Struct("<H").unpack_from
    for index, (opcode,) in enumerate(struct.iter_unpack("<H", halfwords)):
        if opcode not in CORE_OPCODES:
            continue
        offset = index * 2
        for stride in TABLE_STRIDES:
            if offset + 2 * stride + 2 > len(image):
                break
            if offset >= stride and read_opcode(image, offset - stride)[0] in CORE_OPCODES:
                continue
            opcodes = [opcode]
            for position in range(offset + stride, len(image) - 1, stride):
                value, = read_opcode(image, position)
                if value not in CORE_OPCODES:
                    break
                opcodes.append(value)
            if len(opcodes) >= 3:
                preview = image[offset:offset + 128]
                hits.append({
                    "offset": offset,
                    "stride": stride,
                    "opcodes": [f"0x{value:04x}" for value in opcodes],
                    "preview_u32": [f"0x{word:08x}" for word, in struct.iter_unpack(
                        "<I", preview[:len(preview) // 4 * 4])],
                })
    return hits


def index_profile_labels(image: bytes) -> dict:
    """Find up to 20 exact ASCII matches per label and their printable context."""
    result = {}
    for label in PROFILE_LABELS:
        encoded = label.encode("ascii")
        matches = result[label] = []
        offset = image.find(encoded)
        while offset >= 0 and len(matches) < 20:
            end = offset + len(encoded)
            left = offset
            while left > max(0, offset - CONTEXT_BYTES) and 32 <= image[left - 1] <= 126:
                left -= 1
            right = end
            while right < min(len(image), end + CONTEXT_BYTES) and 32 <= image[right] <= 126:
                right += 1
            matches.append({
                "offset": offset,
                "context_before": image[left:offset].decode("ascii"),
                "context_after": image[end:right].decode("ascii"),
            })
            offset = image.find(encoded, offset + 1)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, type=Path)
    parser.add_argument("--base-addr", default="0x0")
    parser.add_argument("--out-json", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        base_addr = int(args.base_addr, 0)
        if not 0 <= base_addr <= 0xFFFFFFFF:
            raise ValueError
    except ValueError:
        parser.error("--base-addr must be an unsigned 32-bit address")

    image = args.image.read_bytes()
    report = {
        "base_addr": base_addr,
        "image_size": len(image),
        "cache_sync_ops": audit_cache_sync_ops(image, base_addr),
        "protocol_tables": index_protocol_tables(image),
        "profile_labels": index_profile_labels(image),
    }
    args.out_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
