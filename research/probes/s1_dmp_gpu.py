#!/usr/bin/env python3
"""Decode MC892 V2.40 paired DMP lists and replay a bounded subset offline."""

import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import struct
import sys
import zlib


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CAPTURE = Path(
    "/home/user/github-project/lumix/s1/build/e2e-logs/mc892-t4a1c-run/"
    "osd-233-probe/dmp-commands.json"
)
ISA = json.loads((ROOT / "registry/mc892_dmp_isa.json").read_text(encoding="utf-8"))
PATH_PACKETS = {int(tag, 16): info for tag, info in ISA["path_packets"].items()}
TRAILER = tuple(int(word, 16) for word in ISA["trailer"]["pixel_words"])
DISPLAY_PA = 0x08CBE800
MAX_SURFACE_BYTES = 128 << 20


class DmpError(ValueError):
    """Invalid input or DMP stream."""


class UnsupportedJob(DmpError):
    """A decoded operation is outside the software renderer's subset."""


def require(condition, message):
    if not condition:
        raise DmpError(message)


def u32(value):
    require(type(value) is int and 0 <= value <= 0xFFFFFFFF, "expected a uint32")
    return value


def hexword(value):
    return f"0x{value:08x}"


def packed(words):
    return struct.pack(f"<{len(words)}I", *words)


@dataclass(frozen=True)
class Packet:
    offset: int  # 32-bit word offset in this lane
    kind: str
    head: int
    data: tuple

    @property
    def register(self):
        return self.head & 0xFFFF

    @property
    def mask(self):
        return self.head >> 16 & 0xF


def decode_words(words, lane, *, strict=True):
    """Read from 32-bit boundaries. In tolerant mode preserve an opaque tail."""
    require(lane in (0, 1), "expected geometry or pixel lane")
    words = tuple(map(u32, words))
    offset = 0
    padding_start = len(words)
    while padding_start and words[padding_start - 1] == 0:
        padding_start -= 1
    while offset < len(words):
        head = words[offset]
        if head & 0xFFF00000 == 0x40000000:
            kind, size = "register", 2
        elif lane == 0 and head & 0xFFFF == 0 and head >> 24 in PATH_PACKETS:
            info = PATH_PACKETS[head >> 24]
            kind, size = info["name"], info["words"]
        elif offset >= padding_start:
            yield Packet(offset, "padding", 0, words[offset + 1:])
            break
        else:
            if strict:
                raise DmpError(f"lane {lane} word {offset}: unrecognized header {hexword(head)}")
            yield Packet(offset, "unknown", head, words[offset + 1:])
            break
        require(offset + size <= len(words), f"lane {lane} word {offset}: truncated {kind} packet")
        yield Packet(offset, kind, head, words[offset + 1:offset + size])
        offset += size


@dataclass(frozen=True)
class Stream:
    lane: int
    words: tuple
    address: int | None = None

    @property
    def sha256(self):
        return hashlib.sha256(packed(self.words)).hexdigest()


@dataclass(frozen=True)
class Batch:
    number: int
    streams: tuple


def read_trace(path):
    """Return batches, input SHA-256 and capture provenance."""
    raw = Path(path).read_bytes()
    document = json.loads(raw)
    require(isinstance(document, dict), "expected a trace object")
    if "batches" in document:
        records = document["batches"]
        require(isinstance(records, list) and records, "expected synthetic batches")
        batches = []
        for number, record in enumerate(records, 1):
            require(isinstance(record, dict) and all(isinstance(record.get(key), list)
                    for key in ("geometry", "pixel")), f"synthetic batch {number}: expected two word lists")
            batches.append(Batch(number, tuple(
                Stream(lane, tuple(map(u32, record[key])))
                for lane, key in enumerate(ISA["capture_lanes"])
            )))
        return batches, hashlib.sha256(raw).hexdigest(), "SIMULATED"

    groups = document.get("groups")
    require(isinstance(groups, list) and groups, "expected capture groups")
    batches = []
    for number, group in enumerate(groups, 1):
        require(isinstance(group, dict) and group.get("batch") == number,
                f"expected capture batch {number}")
        entries = group.get("streams")
        descriptor = group.get("descriptor_words")
        require(isinstance(entries, list) and len(entries) == 2 and
                isinstance(descriptor, list) and len(descriptor) == 4,
                f"batch {number}: expected two lanes and four descriptor words")
        tuple(map(u32, descriptor))
        streams = []
        for lane, entry in enumerate(entries):
            where = f"batch {number} lane {lane}"
            require(isinstance(entry, dict) and entry.get("stream") == lane and
                    entry.get("group") == number, f"{where}: inconsistent lane identity")
            base_reg, length_reg, doorbell = (("0x10d4", "0x10dc", "0x10d0") if lane == 0 else
                                                ("0x10e4", "0x10ec", "0x10e0"))
            require((entry.get("bus_base_reg"), entry.get("bus_length_reg"), entry.get("doorbell")) ==
                    (base_reg, length_reg, doorbell), f"{where}: unexpected MMIO registers")
            pairs = entry.get("raw_pairs_le32")
            require(isinstance(pairs, list), f"{where}: expected word pairs")
            words = []
            for pair in pairs:
                require(isinstance(pair, list) and len(pair) == 2, f"{where}: malformed word pair")
                words.extend(map(u32, pair))
            address = u32(entry.get("address"))
            require((address, len(words)) == tuple(descriptor[lane * 2:lane * 2 + 2])
                    and entry.get("word_count") == len(words)
                    and entry.get("bus_word_pairs") == len(pairs)
                    and address % 8 == 0 and address + len(words) * 4 <= 1 << 32,
                    f"{where}: descriptor or length mismatch")
            raw_matches = sum(head >> 30 == 1 for head, _ in pairs)
            require(entry.get("num_0x4_class_pairs") == raw_matches
                    and entry.get("num_other_pairs") == len(pairs) - raw_matches,
                    f"{where}: acquisition pair counts mismatch")
            stream = Stream(lane, tuple(words), address)
            require(stream.sha256 == entry.get("raw_sha256"), f"{where}: stream SHA-256 mismatch")
            streams.append(stream)
        batches.append(Batch(number, tuple(streams)))
    return batches, hashlib.sha256(raw).hexdigest(), "OFFLINE_VERIFIED"


def register_write(register, value, mask=15):
    u32(value)
    require(type(register) is int and 0 <= register <= 0xFFFF and
            type(mask) is int and 0 <= mask <= 15, "invalid register or byte mask")
    return 0x40000000 | mask << 16 | register, value


def apply_write(bank, packet):
    if not packet.mask:
        return
    mask = sum(0xFF << (8 * byte) for byte in range(4) if packet.mask & (1 << byte))
    register = packet.register
    bank[register] = bank.get(register, 0) & ~mask | packet.data[0] & mask


def is_launch(packet, register):
    return (packet.kind == "register" and packet.register == register and
            bool(packet.mask & packet.data[0] & 1))


@dataclass(frozen=True)
class Job:
    batch: int
    index: int
    geometry_offset: int
    pixel_offset: int
    geometry: dict
    pixel: dict
    path: tuple

    @property
    def address(self):
        return self.pixel.get(0x1A4)

    @property
    def dimensions(self):
        value = self.pixel.get(0x1A3, 0)
        return value & 0xFFFF, value >> 16

    @property
    def format_code(self):
        value = self.pixel.get(0x1A2)
        return None if value is None else value & 0xFF

    @property
    def mask_target(self):
        return bool((self.pixel.get(0x1A0, 0) | self.pixel.get(0x184, 0)) & 0x100)

    @property
    def operation(self):
        paint = self.pixel.get(0x184, 0) & 15
        if self.mask_target:
            return "mask_path"
        if paint == 8 and not self.pixel.get(0x1A5, 0) & 1 and clear_rectangle(self.path) is not None:
            return "clear_rectangle"
        if paint == 2:
            return "textured_path"
        if not self.geometry.get(0x60, 0) & 0x100:
            return "stroke_path"
        return "solid_path" if paint == 8 else f"path_paint_mode_{paint}"


def jobs_for_batch(batch, geometry_packets, pixel_packets, state):
    """Snapshot the two banks at their launch markers, preserving state across submits."""
    geometry, pixel = state
    paths = []
    path = []
    for packet in geometry_packets:
        if packet.kind == "register":
            apply_write(geometry, packet)
            if is_launch(packet, 0x7C):
                paths.append((packet.offset, geometry.copy(), tuple(path)))
                path.clear()
        elif packet.kind not in ("padding", "unknown"):
            path.append(packet)
    pixels = []
    for packet in pixel_packets:
        if packet.kind == "register":
            apply_write(pixel, packet)
            if is_launch(packet, 0x1A6):
                pixels.append((packet.offset, pixel.copy()))
    require(not path and len(paths) == len(pixels), f"batch {batch}: unpaired launch or path data")
    result = []
    for index, ((g_offset, g_bank, path), (p_offset, p_bank)) in enumerate(zip(paths, pixels), 1):
        if result:
            require(g_bank.get(0x85) == result[-1].pixel.get(0xA6),
                    f"batch {batch} job {index}: sequence dependency mismatch")
        result.append(Job(batch, index, g_offset, p_offset, g_bank, p_bank, path))
    return result


def lookup_register(lane, register):
    for key, entry in ISA["registers"][ISA["capture_lanes"][lane]].items():
        low, _, high = key.partition("-")
        if int(low, 16) <= register <= int(high or low, 16):
            return entry
    return {"name": "UNKNOWN", "evidence": "UNKNOWN"}


def stream_summary(stream, packets, details=False):
    registers = Counter(f"0x{p.register:04x}" for p in packets if p.kind == "register")
    path = Counter(f"0x{p.head >> 16:04x}" for p in packets if p.kind not in
                   ("register", "padding", "unknown"))
    padding = sum(1 + len(p.data) for p in packets if p.kind == "padding")
    apparent_headers = sum(head >> 30 == 1 for head in stream.words[::2])
    summary = {
        "lane": stream.lane, "kind": ISA["capture_lanes"][stream.lane],
        "address": stream.address, "sha256": stream.sha256, "words": len(stream.words),
        "pairs": len(stream.words) // 2 if len(stream.words) % 2 == 0 else None,
        "raw_pair_class_4": apparent_headers, "register_packets": sum(registers.values()),
        "aligned_register_headers": sum(p.kind == "register" and p.offset % 2 == 0 for p in packets),
        "path_packets": sum(path.values()), "path_payload_words": sum(
            len(p.data) for p in packets if p.kind not in ("register", "padding", "unknown")
        ),
        "padding_words": padding, "unknown_words": sum(1 + len(p.data) for p in packets if p.kind == "unknown"),
        "register_ids": dict(sorted(registers.items())), "path_headers": dict(sorted(path.items())),
    }
    if details:
        summary["packets"] = [
            {
                "word_offset": p.offset, "kind": p.kind, "header": hexword(p.head),
                "payload": list(map(hexword, p.data)),
                **({"register": f"0x{p.register:04x}", "mask": p.mask,
                    "meaning": lookup_register(stream.lane, p.register)} if p.kind == "register" else {}),
            }
            for p in packets
        ]
    return summary


def counts_by(items):
    return dict(sorted(Counter(items).items()))


def job_report(job):
    pixel, geometry = job.pixel, job.geometry
    return {
        "job": job.index, "geometry_launch_word": job.geometry_offset, "pixel_launch_word": job.pixel_offset,
        "previous_sequence": geometry.get(0x85), "sequence": pixel.get(0xA6),
        "operation": job.operation, "target": job.address, "dimensions": job.dimensions,
        "format_code": job.format_code,
        "solid_color_word": pixel.get(0x185) if pixel.get(0x184, 0) & 15 == 8 else None,
        "source": pixel.get(0x155) if job.operation == "textured_path" else None,
        "clear_rectangle": clear_rectangle(job.path) if job.operation == "clear_rectangle" else None,
        "path_headers": counts_by(f"0x{p.head >> 16:04x}" for p in job.path),
        "geometry_registers": {f"0x{k:04x}": hexword(v) for k, v in sorted(geometry.items())},
        "pixel_registers": {f"0x{k:04x}": hexword(v) for k, v in sorted(pixel.items())},
    }


def analyze(batches, *, details=False, strict=True):
    state = ({}, {})
    jobs = []
    report = {"batches": [], "streams": 0}
    totals = Counter()
    for batch in batches:
        geo, pix = (tuple(decode_words(s.words, s.lane, strict=strict)) for s in batch.streams)
        summaries = [stream_summary(s, p, details) for s, p in zip(batch.streams, (geo, pix))]
        unknown = any(row["unknown_words"] for row in summaries)
        batch_jobs = None
        if not unknown and state is not None:
            batch_jobs = jobs_for_batch(batch.number, geo, pix, state)
            jobs.extend(batch_jobs)
        else:
            state = None  # an opaque tail may have changed either bank
        layouts = dict.fromkeys(
            (hexword(j.address), *j.dimensions, j.format_code) for j in batch_jobs or () if j.address is not None
        )
        row = {
            "batch": batch.number, "streams": summaries,
            "jobs": len(batch_jobs) if batch_jobs is not None else None,
            "operations": counts_by(j.operation for j in batch_jobs or ()),
            "targets": counts_by(hexword(j.address) if j.address is not None else "UNKNOWN"
                                 for j in batch_jobs or ()),
            "target_layouts": [
                {"address": address, "width": width, "height": height, "format_code": code,
                 "row_bytes_at_4bpp": width * 4 if code == 0 else None}
                for address, width, height, code in layouts
            ],
            "solid_color_words": counts_by(
                hexword(j.pixel[0x185]) for j in batch_jobs or ()
                if j.pixel.get(0x184, 0) & 15 == 8 and 0x185 in j.pixel
            ),
            "target_writes": [
                {"word_offset": p.offset, "mask": p.mask, "value": hexword(p.data[0])}
                for p in pix if p.kind == "register" and p.register == 0x1A4
            ],
            "temporary_band_addresses": sorted({
                hexword(p.data[0]) for p in pix if p.kind == "register" and p.register == 0xA0
            }),
            "sampled_image_addresses": sorted({
                hexword(j.pixel[0x155]) for j in batch_jobs or ()
                if j.operation == "textured_path" and 0x155 in j.pixel
            }),
            "display_words": {
                hexword(addr): sum(s.words.count(addr) for s in batch.streams)
                for addr in (DISPLAY_PA, DISPLAY_PA ^ 0x80000000)
            },
        }
        if details:
            row["draws"] = [job_report(j) for j in batch_jobs or ()]
        report["batches"].append(row)
        report["streams"] += len(summaries)
        for s in summaries:
            totals.update({key: s[key] or 0 for key in (
                "pairs", "words", "raw_pair_class_4", "aligned_register_headers", "register_packets",
                "path_packets", "path_payload_words", "padding_words", "unknown_words",
            )})
    report.update(totals)
    report["jobs"] = len(jobs)
    return report, jobs


def point(packet):
    return struct.unpack("<2f", packed(packet.data))


def clear_rectangle(path):
    """The clear emitter writes two opposed vertical edges with separate moves."""
    if tuple(p.head for p in path) != (0x28000000, 0x29000000, 0x28000000, 0x29000000):
        return None
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = map(point, path)
    if all(map(math.isfinite, (x0, x1, x2, x3, y0, y1, y2, y3))) and (
        x0 == x1 and x2 == x3 and y0 == y3 and y1 == y2 and x0 < x2 and y0 < y1
    ):
        return x0, y0, x2, y1
    return None


def float24(word):
    magnitude = word & 0x7FFFFF
    if not magnitude:
        return 0.0
    return math.ldexp((-1 if word & 0x800000 else 1) * (1 + (word & 0xFFFF) / 65536),
                      (word >> 16 & 0x7F) - 63)


def encode_float24(value):
    """The V2.40 encoder rebiases IEEE binary32 and rounds the mantissa."""
    bits, = struct.unpack("<I", struct.pack("<f", value))
    exponent = bits >> 23 & 255
    sign = bits >> 8 & 0x800000
    if exponent <= 64:
        return 0
    if exponent >= 191:
        return sign | 0x7F0000
    return (sign | (exponent - 64) << 16 | (bits >> 7 & 0xFFFF)) + (bits >> 6 & 1)


def pair16(word):
    return word & 0xFFFF, word >> 16


def matrix(bank, start):
    return tuple(float24(bank.get(start + i, 0)) for i in range(9))


def path_edges(job):
    m = matrix(job.geometry, 0x40)
    if (m[2], m[5], m[8]) != (0, 0, 1):
        raise UnsupportedJob("non-affine or missing path matrix")
    if any(p.head not in (0x28000000, 0x29000000) for p in job.path):
        raise UnsupportedJob("curved or extended path")
    clear = job.operation == "clear_rectangle"
    edges = []
    first = previous = None
    for packet in job.path:
        x, y = point(packet)
        p = (m[0] * x + m[3] * y + m[6], m[1] * x + m[4] * y + m[7])
        if not all(map(math.isfinite, p)):
            raise DmpError("non-finite path coordinate")
        if packet.kind == "move":
            if previous != first and not clear:
                raise UnsupportedJob("open contour")
            first = previous = p
        else:
            if previous is None:
                raise DmpError("line before move")
            if p[1] != previous[1]:
                edges.append((*previous, *p))
            previous = p
    if previous != first and not clear:
        raise UnsupportedJob("open contour")
    return edges


# These are host storage layouts, independent of the hardware enum in 0x01a2.
BYTE_ORDERS = {
    "RGBA8888": (0, 1, 2, 3), "BGRA8888": (2, 1, 0, 3),
    "ARGB8888": (3, 0, 1, 2), "ABGR8888": (3, 2, 1, 0),
}
BYTES_PER_PIXEL = dict.fromkeys(BYTE_ORDERS, 4) | {"RGB565": 2, "A8": 1}


class Surface:
    def __init__(self, address, width, height, pixel_format="RGBA8888", stride=None, raw=None):
        self.address = u32(address)
        require(type(width) is int and type(height) is int and
                0 < width <= 0xFFFF and 0 < height <= 0xFFFF, "invalid surface dimensions")
        require(isinstance(pixel_format, str) and pixel_format in BYTES_PER_PIXEL, "unknown host pixel format")
        self.width, self.height, self.pixel_format = width, height, pixel_format
        self.bpp = BYTES_PER_PIXEL[pixel_format]
        self.stride = width * self.bpp if stride is None else stride
        require(type(self.stride) is int and width * self.bpp <= self.stride <= MAX_SURFACE_BYTES,
                "invalid surface stride")
        size = self.stride * height
        require(size <= MAX_SURFACE_BYTES and address + size <= 1 << 32, "surface range exceeds bounds")
        if raw is not None:
            require(len(raw) == size, "surface input size differs from stride and height")
        self.storage = bytearray(size if raw is None else raw)

    @property
    def end(self):
        return self.address + len(self.storage)

    def encode(self, rgba):
        r, g, b, a = rgba
        if self.pixel_format == "RGB565":
            return struct.pack("<H", (r >> 3) << 11 | (g >> 2) << 5 | b >> 3)
        if self.pixel_format == "A8":
            return bytes((a,))
        return bytes(rgba[i] for i in BYTE_ORDERS[self.pixel_format])

    def pixel(self, x, y, storage=None):
        """Read normalized RGBA at OpenVG coordinates from host backing storage."""
        require(0 <= x < self.width and 0 <= y < self.height, "surface read outside bounds")
        offset = self.offset(x, y)
        data = self.storage if storage is None else storage
        if self.pixel_format == "A8":
            return 0, 0, 0, data[offset]
        if self.pixel_format == "RGB565":
            value, = struct.unpack_from("<H", data, offset)
            channels = value >> 11, value >> 5 & 63, value & 31
            return (*(round(ch * 255 / scale) for ch, scale in zip(channels, (31, 63, 31))), 255)
        result = [0] * 4
        for src, dest in enumerate(BYTE_ORDERS[self.pixel_format]):
            result[dest] = data[offset + src]
        return tuple(result)

    def offset(self, x, y):
        return (self.height - 1 - y) * self.stride + x * self.bpp

    def rgba(self, crop=None):
        """Export a tight top-down RGBA image, optionally cropped from top left."""
        width, height = (self.width, self.height) if crop is None else crop
        require(type(width) is int and type(height) is int and
                0 < width <= self.width and 0 < height <= self.height, "crop outside surface")
        require(width * height * 4 <= MAX_SURFACE_BYTES, "RGBA export exceeds bounds")
        if self.pixel_format == "RGBA8888":
            return b"".join(self.storage[y:y + width * 4] for y in
                            range(0, height * self.stride, self.stride))
        return b"".join(bytes(self.pixel(x, y))
                        for y in range(self.height - 1, self.height - 1 - height, -1)
                        for x in range(width))


def source_over(src, dst):
    sa, da = src[3], dst[3]
    alpha = sa * 255 + da * (255 - sa)
    if not alpha:
        return 0, 0, 0, 0
    rgb = tuple((s * sa * 255 + d * da * (255 - sa) + alpha // 2) // alpha
                for s, d in zip(src[:3], dst[:3]))
    return (*rgb, (alpha + 127) // 255)


def coverage_spans(edges, y, even_odd):
    hits = []
    pos = y + 0.5
    for ax, ay, bx, by in edges:
        if min(ay, by) <= pos < max(ay, by):
            hits.append((ax + (pos - ay) * (bx - ax) / (by - ay), 1 if by > ay else -1))
    hits.sort()
    winding = 0
    for (x, direction), (next_x, _) in zip(hits, hits[1:]):
        winding += direction
        inside = bool(winding & 1) if even_odd else winding != 0
        if inside:
            yield math.ceil(x - 0.5), math.ceil(next_x - 0.5)


def scissor_windows(bank, width, height):
    if not bank.get(0x115, 0) & 1:
        return [(0, 0, width, height)]
    count = bank.get(0x100, 0) & 0xFF
    if count > 32 or any(0xC0 + i not in bank for i in range(count * 2)):
        raise UnsupportedJob("incomplete scissor state")
    windows = []
    for i in range(count):
        x, right = pair16(bank[0xC0 + i * 2])
        y, top = pair16(bank[0xC1 + i * 2])
        windows.append((x, y, min(right + 1, width), min(top + 1, height)))
    return windows


def clipped_spans(x0, x1, y, windows):
    intervals = sorted((max(x0, left), min(x1, right)) for left, low, right, top in windows
                       if low <= y < top and max(x0, left) < min(x1, right))
    previous_end = x0
    for left, right in intervals:
        if right > previous_end:
            yield max(left, previous_end), right
            previous_end = right


class Rasterizer:
    """Pixel-center software replay of the clear and straight-path subset."""

    def __init__(self):
        self.surfaces = {}
        self.allocated = 0

    def add_surface(self, surface):
        size = len(surface.storage)
        require(self.allocated + size <= MAX_SURFACE_BYTES, "surface memory limit")
        require(all(surface.end <= s.address or s.end <= surface.address for s in self.surfaces.values()),
                "overlapping surface ranges")
        self.surfaces[surface.address] = surface
        self.allocated += size
        return surface

    def target(self, job):
        width, height = job.dimensions
        if not job.address or not width or not height:
            raise UnsupportedJob("missing destination address or dimensions")
        target = self.surfaces.get(job.address)
        if target is None:
            # Selector 0 uses the reviewed 32-bit surface path. Host storage is normalized RGBA.
            if job.format_code != 0:
                raise UnsupportedJob("destination format requires explicit a priori layout")
            target = self.add_surface(Surface(job.address, width, height))
        if (target.width, target.height) != (width, height):
            raise UnsupportedJob("destination dimensions changed at the same base")
        return target

    def texture(self, bank):
        source = self.surfaces.get(bank.get(0x155))
        if source is None:
            raise UnsupportedJob("missing sampled image data")
        height, width = pair16(bank.get(0x158, 0))
        _, pitch = pair16(bank.get(0x152, 0))
        if not (0 < width <= source.width and 0 < height <= source.height and
                pitch * source.bpp == source.stride):
            raise UnsupportedJob("sampled image dimensions or pitch mismatch")
        m = matrix(bank, 0x10C)
        if m[6:] != (0, 0, 1):
            raise UnsupportedJob("non-affine or missing image matrix")
        return source, width, height, m

    def draw(self, job):
        bank = job.pixel
        if job.mask_target:
            raise UnsupportedJob("mask target")
        if not job.geometry.get(0x60, 0) & 0x100:
            raise UnsupportedJob("stroke path")
        paint = bank.get(0x184, 0) & 15
        if paint not in (2, 8) or paint == 8 and 0x185 not in bank:
            raise UnsupportedJob(f"paint mode {paint}")
        blend = bool(bank.get(0x1A5, 0) & 1)
        if blend and bank.get(0x1A0, 0) >> 16 & 15 != 1:
            raise UnsupportedJob("blend selector outside source-over")
        if bank.get(0x1AA, 0) & 1:
            raise UnsupportedJob("input mask")
        edges = path_edges(job)
        width, height = job.dimensions
        band_start = bank.get(0xA4, 0)
        shift = bank.get(0xA5, 0) & 0xFF
        band_height = bank.get(0xA3, 0) >> 16
        if shift > 2 or not band_height:
            raise UnsupportedJob("missing or unsupported band dimensions")
        windows = scissor_windows(bank, width, height)
        texture = self.texture(bank) if paint == 2 else None
        target = self.target(job)
        solid = tuple(bank.get(0x185, 0).to_bytes(4, "little"))
        solid_raw = target.encode(solid)
        if texture:
            source, tex_width, tex_height, m = texture
            snapshot = bytes(source.storage) if source is target else source.storage
        if not edges:
            return 0
        y_low = math.ceil(min(min(e[1], e[3]) for e in edges) - 0.5)
        y_high = math.ceil(max(max(e[1], e[3]) for e in edges) - 0.5)
        y_low = max(0, band_start, y_low)
        y_high = min(height, band_start + (band_height >> shift), y_high)
        written = 0
        for y in range(y_low, y_high):
            for x0, x1 in coverage_spans(edges, y, even_odd=not bank.get(0xA5, 0) & 0x100):
                for left, right in clipped_spans(x0, x1, y, windows):
                    offset = target.offset(left, y)
                    if not texture and (not blend or solid[3] == 255):
                        data = solid_raw * (right - left)
                        target.storage[offset:offset + len(data)] = data
                        written += right - left
                        continue
                    for x in range(left, right):
                        color = solid
                        if texture:
                            u = m[0] * (x + 0.5) + m[1] * (y + 0.5) + m[2]
                            v = m[3] * (x + 0.5) + m[4] * (y + 0.5) + m[5]
                            sx = min(tex_width - 1, max(0, math.floor(u * tex_width)))
                            sy = min(tex_height - 1, max(0, math.floor(v * tex_height)))
                            color = source.pixel(sx, sy, snapshot)
                        if blend:
                            color = source_over(color, target.pixel(x, y))
                        i = target.offset(x, y)
                        target.storage[i:i + target.bpp] = target.encode(color)
                        written += 1
        return written

    def replay(self, jobs):
        outcomes = []
        for job in jobs:
            entry = {"batch": job.batch, "job": job.index, "operation": job.operation}
            try:
                entry["pixels_written"] = self.draw(job)
            except UnsupportedJob as exc:
                entry["skipped"] = str(exc)
            outcomes.append(entry)
        return outcomes


def png(width, height, rgba):
    require(0 < width <= 0xFFFF and 0 < height <= 0xFFFF and len(rgba) == width * height * 4,
            "PNG dimensions differ from RGBA")

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data +
                struct.pack(">I", zlib.crc32(kind + data)))

    scanlines = b"".join(b"\0" + rgba[i:i + width * 4] for i in range(0, len(rgba), width * 4))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">2I5B", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b""))


def verify_program(program):
    base = int(ISA["program_base"], 16)
    for name, start, end, digest in ISA["instruction_windows"]:
        lo, hi = int(start, 16) - base, int(end, 16) - base
        require(0 <= lo < hi <= len(program), f"{name}: window outside program")
        require(hashlib.sha256(program[lo:hi]).hexdigest() == digest, f"{name}: instruction-window mismatch")
    return len(ISA["instruction_windows"])


def verify_firmware(path=None):
    """Use the existing in-memory UPD reader; return only verified provenance."""
    from qemu.s1_hle_runner import load_sample
    import s1_updater_map as stock

    source = stock.default_firmware() if path is None else Path(path)
    meta, _, parts, payload = load_sample(source, stock.DEFAULT_KEY_FILE, ("program",))
    payload.release()
    return {"evidence": "DISASM_VERIFIED", "member_sha256": meta["member_sha256"],
            "instruction_windows": verify_program(parts["program"])}


def path_pair(opcode, x, y):
    return opcode << 24, *struct.unpack("<2I", struct.pack("<2f", x, y))


def demo_batch():
    """Build a native-encoded fixture with a clear, a fill and a sampled rectangle."""
    g, p = [], []

    def emit(words, registers):
        for reg, value in registers.items():
            words.extend(register_write(reg, value))

    identity = (1, 0, 0, 0, 1, 0, 0, 0, 1)
    emit(g, {0x40 + i: encode_float24(v) for i, v in enumerate(identity)})
    emit(g, {0x60: 0x100, 0x85: 0xFFFF})
    emit(p, {0x1A2: 0, 0x1A3: 4 | 3 << 16, 0x1A4: 0x1000, 0xA3: 4 | 3 << 16,
             0x184: 8, 0x185: 0xFF302010})
    for op, x, y in ((0x28, 0, 0), (0x29, 0, 3), (0x28, 4, 3), (0x29, 4, 0)):
        g.extend(path_pair(op, x, y))
    for seq, address, color in ((1, 0x1000, 0xFF302010), (2, 0x1000, 0xFF2D64FA), (3, 0x2000, None)):
        if seq > 1:
            for op, x, y in ((0x28, 1, 1), (0x29, 3, 1), (0x29, 3, 3), (0x29, 1, 3), (0x29, 1, 1)):
                g.extend(path_pair(op, x, y))
        g.extend(register_write(0x7C, 1, 1))
        g.extend(register_write(0x85, 0x10000 | seq))
        if color is not None:
            emit(p, {0x185: color})
        else:
            emit(p, {0x1A4: address, 0x184: 2, 0x155: 0x1000,
                     0x158: 4 << 16 | 3, 0x152: 4 << 16 | 3})
            for i, value in enumerate((0.25, 0, 0, 0, 1 / 3, 0, 0, 0, 1)):
                p.extend(register_write(0x10C + i, encode_float24(value), 7))
        p.extend(register_write(0xA6, 0x10000 | seq))
        p.extend(register_write(0x1A6, 1, 1))
    p.extend(TRAILER)
    for lane in (g, p):
        lane.extend([0] * (-len(lane) % ISA["trailer"]["alignment_words"]))
    return Batch(1, (Stream(0, tuple(g)), Stream(1, tuple(p))))


def load_surfaces(rasterizer, manifest):
    rows = json.loads(manifest.read_bytes())
    require(isinstance(rows, list), "surface manifest must be a list")
    for row in rows:
        require(isinstance(row, dict) and all(k in row for k in ("address", "width", "height", "format")),
                "expected address, width, height and format for surface")
        address = int(row["address"], 0) if isinstance(row["address"], str) else row["address"]
        raw_path = manifest.parent / row["raw"] if "raw" in row else None
        if raw_path is not None:
            require(raw_path.stat().st_size <= MAX_SURFACE_BYTES, "surface input exceeds bounds")
        rasterizer.add_surface(Surface(address, row["width"], row["height"], row["format"], row.get("stride"),
                                       raw_path.read_bytes() if raw_path is not None else None))


def export_surface(rasterizer, args, default_address):
    address = default_address if args.surface is None else args.surface
    surface = rasterizer.surfaces.get(address)
    require(surface is not None, "selected surface did not materialize")
    width, height = args.crop or (surface.width, surface.height)
    rgba = surface.rgba((width, height))
    if args.rgba is not None:
        args.rgba.write_bytes(rgba)
    if args.png is not None:
        args.png.write_bytes(png(width, height, rgba))
    nonzero = sum(value != 0 for (value,) in struct.iter_unpack("<I", rgba))
    return {"address": hexword(address), "width": width, "height": height, "backing_stride": surface.stride,
            "rgba_bytes": len(rgba), "rgba_sha256": hashlib.sha256(rgba).hexdigest(), "nonzero_pixels": nonzero}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    decode = sub.add_parser("decode", help="verify and decode a capture or synthetic word lists")
    decode.add_argument("trace", type=Path, nargs="?", default=DEFAULT_CAPTURE)
    decode.add_argument("--details", action="store_true", help="include ordered packets and launch state")
    decode.add_argument("--allow-unknown", action="store_true", help="preserve opaque word tails")
    replay = sub.add_parser("replay", help="run the software subset against a capture or word lists")
    replay.add_argument("trace", type=Path, nargs="?", default=DEFAULT_CAPTURE)
    replay.add_argument("--surfaces", type=Path, help="JSON with explicit source/target host layouts")
    demo = sub.add_parser("demo", help="run a deterministic two-surface synthetic stream")
    demo.add_argument("--write-stream", type=Path, help="save synthetic word lists for decode and replay")
    for command in (replay, demo):
        command.add_argument("--surface", type=lambda text: int(text, 0))
        command.add_argument("--crop", type=int, nargs=2, metavar=("WIDTH", "HEIGHT"))
        command.add_argument("--rgba", type=Path, help="write tight top-down RGBA")
        command.add_argument("--png", type=Path, help="write a PNG")
    verify = sub.add_parser("verify-firmware", help="verify frozen instruction windows in memory")
    verify.add_argument("--firmware", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "verify-firmware":
            report = verify_firmware(args.firmware)
        elif args.action == "decode":
            batches, digest, provenance = read_trace(args.trace)
            report, _ = analyze(batches, details=args.details, strict=not args.allow_unknown)
            report.update(evidence=provenance, input_sha256=digest)
        else:
            rasterizer = Rasterizer()
            digest = None
            if args.action == "demo":
                batch = demo_batch()
                batches, address = [batch], 0x2000
                if args.write_stream is not None:
                    streams = {ISA["capture_lanes"][s.lane]: s.words for s in batch.streams}
                    args.write_stream.write_text(json.dumps({"batches": [streams]}) + "\n", encoding="utf-8")
            else:
                batches, digest, _ = read_trace(args.trace)
                address = DISPLAY_PA
                if args.surfaces is not None:
                    load_surfaces(rasterizer, args.surfaces)
            _, jobs = analyze(batches)
            draws = rasterizer.replay(jobs)
            report = {"evidence": "SIMULATED", "input_sha256": digest, "jobs": len(draws),
                      "applied_jobs": sum("pixels_written" in row for row in draws), "draws": draws,
                      "surface": export_surface(rasterizer, args, address)}
    except (OSError, ValueError, TypeError, struct.error) as exc:
        print(f"DMP: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
