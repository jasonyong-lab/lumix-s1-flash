"""Read-only MC892 V2.40 resource, storage and sleep-code inspector. JSON goes to stdout."""

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import sys
import zlib
from xml.etree import ElementTree
from zipfile import BadZipFile

import inspect_container as upd
from s1_abi_probe import objdump_rows
from s1_rootfs_inspector import SquashFS
import s1_updater_map as stock


PROGRAM = stock.PROGRAM_BASE
PB1 = 0xF50000
PB3 = 0x13F0000
FONT = 0x0F000000
OSD = 0x01CD0000
SRAM = 0x70028000
HOST = ("program", *stock.POSTBOOT)
STUBS = (
    "storage",
    "postboot2",
    "postboot4",
    "history",
    "fileinfo",
    "ninsho_db",
    "avchd_info",
    "wifi_info",
    "menu_save",
)
ASSETS = ("music", "osdover", "osddata", "koutei_kao", "lns_fpga", "dram_sleep")
LENS_SOF = b"LEICA-LENS-FILE-SOF:"
LENS_EOH = b"LEICA-LENS-FILE-EOH:"
LENS_DISK_ENTRY = struct.Struct(">HBHBIII")
LENS_STORAGE_SIZE = 0x1400000
PART_FORMATS = (
    "ARM loader",
    "ARM/Thumb loader",
    "ARM loader and translation-table initializer",
    "RTOS executable",
    "storage coordinate origin",
    "LOAD overlay",
    "empty LOAD",
    "LOAD overlay",
    "empty LOAD",
    "LOAD overlay",
    "mixed Thumb/ARM SRAM code",
    "EEP overwrite A",
    "EEP overwrite B",
    "EEP adjustment",
    "EEP fixed data",
    "EEP activation A",
    "EEP activation B",
    "zero history template",
    "unsigned 8-bit PCM",
    "FDL fonts and UTF-16LE index",
    "raster and OpenVG objects",
    "FF file-information template",
    "zero recognition database template",
    "DYC0 grayscale plane",
    "zero AVCHD information template",
    "zero wireless information template",
    "FF menu settings template",
    "ARM Linux boot stub",
    "flattened device tree",
    "ARM Linux zImage",
    "SquashFS",
    "SquashFS",
    "APU internal data",
    "empty external APU data",
    "APU internal code",
    "empty external APU code",
    "LENSFPGA MachXO2",
    "USBCHARGE MCU image",
    "zero IPU data",
    "IPU coprocessor program",
    "RC data",
    "RC program",
    "NR data",
    "NR program",
    "HM C program",
    "HM D program",
    "HM C DDR",
    "HM D DDR",
    "CDNN network",
    "CDNN network",
    "HR C program",
    "HR D program",
    "HR C DDR",
)


class FormatError(ValueError):
    pass


def check(condition, message):
    if not condition:
        raise FormatError(message)


def bound(data, start, size, end=None):
    limit = len(data) if end is None else min(end, len(data))
    check(0 <= start <= limit and 0 <= size <= limit - start, "field outside its declared region")


def h(data, pos):
    bound(data, pos, 2)
    return struct.unpack_from("<H", data, pos)[0]


def w(data, pos):
    bound(data, pos, 4)
    return struct.unpack_from("<I", data, pos)[0]


def uniform(data, start, end, value):
    bound(data, start, end - start)
    check(data.count(bytes([value]), start, end) == end - start, "unexpected fill bytes")


def literal(data, pc):
    """Resolve either T1 or T2 LDR literal, in segment-relative coordinates."""
    ins = h(data, pc)
    base = (pc + 4) & ~3
    if ins & 0xF800 == 0x4800:
        loc = base + 4 * (ins & 255)
    else:
        check(ins in (0xF8DF, 0xF85F), "expected Thumb PC-relative literal")
        loc = base + (1 if ins == 0xF8DF else -1) * (h(data, pc + 2) & 0xFFF)
    return loc, w(data, loc)


def read_stock(firmware, key_file):
    wanted = set(HOST + STUBS + ASSETS + ("loader1", "loader2", "loader3", "rootfs1", "rootfs2", "usbcharge"))
    parts, index = {}, []
    image, crc = upd.load(Path(firmware))
    try:
        stock.header_report(image)
        entries = stock.descriptor_table(image)
        digest = upd.sha256(image)
        check(digest == stock.MEMBER_SHA, "expected official MC892 V2.40 member")
        with upd.decoder(upd.read_key(Path(key_file))) as decrypt:
            for i, (name, start, size, p14, flag, expected, iv) in enumerate(entries):
                with image[start : start + size] as block:
                    plain = decrypt(iv, block) if flag == 3 else bytes(block)
                check(hashlib.sha256(plain).digest() == expected, f"{name}: plaintext SHA-256")
                index.append(
                    dict(
                        index=i,
                        name=name,
                        bin_offset=start,
                        size=size,
                        p14=p14,
                        flag=flag,
                        sha256=expected.hex(),
                        structure=PART_FORMATS[i],
                        zero_bytes=plain.count(b"\0"),
                        ff_bytes=plain.count(b"\xff"),
                    )
                )
                if name in wanted:
                    parts[name] = plain
    finally:
        image.release()
    check(set(parts) == wanted, "missing stock partition")
    return (
        parts,
        index,
        dict(member_sha256=digest, payload_crc32=f"{crc:08x}", plaintext_sha256_verified=len(index)),
    )


def bgm_rate(program):
    # BGM stores the rate enum at state+36 and supplies it as the first AVIO audio-format word.
    check(
        h(program, 0x259FB6) == 0x2402
        and program[0x259FDC:0x259FE0] == bytes.fromhex("c6e90804")
        and program[0x259FFE:0x25A002] == bytes.fromhex("c6e90804")
        and program[0x25A08C:0x25A092] == bytes.fromhex("606acde90005"),
        "BGM rate selection",
    )
    diagnostic = literal(program, 0x26F47A)[1] - PROGRAM
    check(program.startswith(b"avio_audio_src_conv_96K24Bto48K24B(", diagnostic), "audio rate diagnostic")
    check(
        program[0x22E4AC:0x22E4B4] == bytes.fromhex("022804d0032806d0")
        and program[0x22E4D4:0x22E4DC] == bytes.fromhex("40f0c8ff640800e0")
        and program[0x22E4DC:0x22E4E8] == bytes.fromhex("1f4642462146384640f0e4ff"),
        "audio rate/bit-depth conversion branches",
    )
    factor = h(program, 0x2A3F2A)
    check(factor == 0x2503, "interpolation divisor")
    return 48000, factor & 255


def music(data, post, address, program):
    # The stock switch reads separate length and address literals for four arms.
    output_rate, factor = bgm_rate(program)
    rate = output_rate // factor
    tracks = []
    for selector, load_size, load_start in (
        (0, 0x24C108, 0x24C112),
        (1, 0x24C118, 0x24C122),
        (2, 0x24C13C, 0x24C146),
        ("default", 0x24C0F4, 0x24C0FE),
    ):
        size_slot, size = literal(post, load_size)
        addr_slot, src = literal(post, load_start)
        start = src - address
        bound(data, start, size)
        check(size and data[start] == 128, "unexpected PCM extent or silence level")
        tracks.append(
            dict(
                selector=selector,
                start=start,
                end=start + size,
                length=size,
                source=src,
                length_literal=size_slot,
                source_literal=addr_slot,
                length_instruction=load_size,
                source_instruction=load_start,
                duration_s=size / rate,
            )
        )
    for i, row in enumerate(tracks):
        end = tracks[i + 1]["start"] if i + 1 < len(tracks) else len(data)
        uniform(data, row["end"], end, 0)
        row["zero_padding"] = [row["end"], end]
    check(tracks[0]["start"] == 0, "expected raw samples at offset zero")
    return dict(
        format="unsigned 8-bit linear PCM",
        header_bytes=0,
        directory_part="postboot3",
        sample_conversion="(byte << 8) - 32768",
        tracks=tracks,
        source_rate_hz=rate,
        channels=1,
        output_rate_hz=output_rate,
        interpolation_factor=factor,
        output_rate_enum=2,
    )


def dyc(data):
    check(data.startswith(b"DYC0"), "expected DYC0")
    version, kind = w(data, 4), w(data, 8)
    width, height = h(data, 12), h(data, 14)
    offset, size, plane, stride = (w(data, i) for i in (16, 20, 24, 28))
    check(
        offset >= 32 and plane == offset and width == stride and width and height and stride * height == size,
        "DYC0 plane geometry",
    )
    bound(data, offset, size)
    uniform(data, 32, offset, 0)
    uniform(data, offset + size, len(data), 255)
    pixels = data[offset : offset + size]
    return dict(
        magic="DYC0",
        version_word=version,
        type_word=kind,
        width=width,
        height=height,
        stride=stride,
        plane_offset=plane,
        plane_bytes=size,
        sample_bits=8,
        plane_sha256=upd.sha256(pixels),
        minimum=min(pixels),
        maximum=max(pixels),
        occupied_levels=len(set(pixels)),
        zero_header=[32, offset],
        ff_tail=[offset + size, len(data)],
    )


def font_offsets(buf, start, end, width):
    bound(buf, start, end - start)
    check((end - start) % width == 0, "partial FDL offset")
    offsets = [int.from_bytes(buf[i : i + width], "little") for i in range(start, end, width)]
    check(
        offsets and offsets[0] == 0 and all(a <= b for a, b in zip(offsets, offsets[1:])),
        "FDL offsets must start at zero and increase monotonically",
    )
    return offsets


def font_trailer(buf, base, cursor):
    info = []
    if w(buf, 0x1E) == 0x4C:
        check(buf[64:68] == b"info" and w(buf, 68) == cursor, "FDL info pointer")
        size = w(buf, 72)
        bound(buf, cursor, size)
        count = h(buf, cursor)
        bound(buf, cursor + 2, 2 * (count + 1), cursor + size)
        limits = [h(buf, cursor + 2 + 2 * i) for i in range(count + 1)]
        check(limits[0] == 2 + 2 * (count + 1) and limits[-1] == size, "FDL info directory")
        for lo, hi in zip(limits, limits[1:]):
            check(lo + 3 <= hi <= size, "FDL info field bounds")
            info.append(
                dict(
                    header=list(buf[cursor + lo : cursor + lo + 3]),
                    span=[base + cursor + lo, base + cursor + hi],
                )
            )
        cursor += size
    extension = w(buf, 0x3A)
    blocks = []
    if extension:
        check(extension == cursor, "FDL extension pointer")
        count = h(buf, cursor)
        cursor += 2
        for _ in range(count):
            tag, size = h(buf, cursor), w(buf, cursor + 2)
            check(size >= 6, "short FDL extension block")
            bound(buf, cursor, size)
            blocks.append(dict(tag=tag, span=[base + cursor, base + cursor + size]))
            cursor += size
    check(cursor == len(buf), "uncovered FDL suffix")
    return dict(info_fields=info, extension_blocks=blocks)


def font(data, start, size):
    bound(data, start, size)
    buf = data[start : start + size]
    check(buf.startswith(b"FDL Font\0"), "FDL signature")
    cmap, glyphs = w(buf, 0x2E), w(buf, 0x32)
    count = h(buf, cmap + 20)
    index = cmap + w(buf, cmap + 4)
    check(count and cmap + 22 + count * 6 <= index < len(buf), "FDL cmap extent")
    ranges, total, previous = [], 0, -1
    for i in range(count):
        lo, hi, first_id = struct.unpack_from("<HHH", buf, cmap + 22 + i * 6)
        check(previous < lo <= hi and first_id == total, "FDL range/glyph-ID discontinuity")
        ranges.append([lo, hi, first_id])
        total += hi - lo + 1
        previous = hi
    stop = index + (total + 1) * 3
    check(stop == w(buf, 0x22) and stop <= glyphs <= size, "FDL glyph offset table extent")
    offsets = font_offsets(buf, index, stop, 3)
    check(h(buf, 0x1C) == previous + 1 == w(buf, cmap), "FDL character limit")
    # Each auxiliary directory has one end sentinel; the next data bank starts at that sentinel.
    t0, t1 = w(buf, 0x1E), w(buf, 0x26)
    d0, d1 = w(buf, 0x22), w(buf, 0x2A)
    aux = []
    for width, count, table, next_table, begin, finish in (
        (2, h(buf, 0x18), t0, t1, d0, d1),
        (3, h(buf, 0x1A), t1, cmap, d1, glyphs),
    ):
        check(next_table - table == width * (count + 1), "FDL auxiliary directory size")
        entries = font_offsets(buf, table, next_table, width)
        check(begin + entries[-1] == finish, "FDL auxiliary data sentinel")
        aux.append(
            dict(
                count=count,
                offset_bytes=width,
                table=[start + table, start + next_table],
                data=[start + begin, start + finish],
                offsets=entries,
            )
        )
    end = glyphs + offsets[-1]
    bound(buf, glyphs, offsets[-1])
    return dict(
        start=start,
        end=start + size,
        cmap=start + cmap,
        glyph_count=total,
        auxiliary_directories=aux,
        ranges=ranges,
        offset24_table=[start + index, start + stop],
        glyph_offsets=offsets,
        glyph_data=[start + glyphs, start + end],
        suffix=[start + end, start + size],
        trailer=font_trailer(buf, start, end),
        empty_glyph_slots=sum(a == b for a, b in zip(offsets, offsets[1:])),
    )


FONT_LOADS = (
    (0x19728, 0x19724),
    (0x1970C, 0x19708),
    (0x19746, 0x19742),
    (0x19734, None),
    (0x196FE, 0x196FA),
    (0x1971A, 0x19716),
    (0x196F0, 0x196EC),
)
LANG = (
    "ja",
    "en",
    "de",
    "fr",
    "es",
    "it",
    "zh-Hans",
    "zh-Hant",
    "ru",
    "pl",
    "cs",
    "hu",
    "nl",
    "th",
    "ko",
    "tr",
    "pt",
    None,
    "ar",
    "fa",
    None,
    "fi",
    "da",
    "sv",
    "el",
    "vi",
    "hi",
    "ro",
    "uk",
)


def thumb_movw(data, pos):
    a, b = h(data, pos), h(data, pos + 2)
    check(a & 0xFBF0 == 0xF240 and not b & 0x8000, "expected Thumb MOVW")
    return ((a & 15) << 12) | ((a & 0x400) << 1) | ((b >> 4) & 0x700) | (b & 255)


def languages(data, post):
    fonts = []
    for addr_pc, size_pc in FONT_LOADS:
        size = literal(post, size_pc)[1] if size_pc else thumb_movw(post, 0x19736)
        fonts.append(font(data, literal(post, addr_pc)[1] - FONT, size))
    for previous, following in zip(fonts, fonts[1:]):
        uniform(data, previous["end"], following["start"], 0)
    n = thumb_movw(post, 0xE2B0E) + 1
    check(n == thumb_movw(post, 0xE2B40) + 1, "string and character index bounds differ")
    langtab = literal(post, 0xE2B1A)[1] - PB1
    bases = [w(post, langtab + 4 * (len(LANG) + i)) - FONT for i in range(len(LANG))]
    first = min(literal(post, pc)[1] - FONT for pc in (0xE291C, 0xE294E))
    table_end = first + 4 * n * len(LANG)
    used_end = len(data.rstrip(b"\xff"))
    check(table_end == min(bases) and table_end <= used_end, "language pool/table boundary")
    pool_ends = dict(zip(sorted(bases), sorted(bases)[1:] + [used_end]))
    rows = []
    check(post[0xE292A:0xE292E] == bytes.fromhex("dfe805f0"), "language TBB opcode")
    for j in range(len(LANG)):
        pc = 0xE292E + 2 * post[0xE292E + j]
        pool_pc, table_pc = (0xE291A, 0xE291C) if pc == 0xE29F2 else (pc, pc + 2)
        start = literal(post, table_pc)[1] - FONT
        slot, remainder = divmod(start - first, 4 * n)
        check(
            literal(post, pool_pc)[1] == FONT + bases[j] and 0 <= slot < len(LANG) and not remainder,
            "language dispatch and getter disagree",
        )
        d0, d1 = bases[j], pool_ends[bases[j]]
        counts, seen = Counter(), set()
        pointers, examples = [], {}
        lo, hi = d1, d0
        nonempty = 0
        other_pool = []
        for item, (ptr,) in enumerate(struct.iter_unpack("<I", data[start : start + 4 * n])):
            pointers.append(ptr)
            local = ptr >= FONT
            buf, offset, limit = (data, ptr - FONT, used_end) if local else (post, ptr - PB1, len(post))
            check(offset % 2 == 0 and (table_end if local else 0) <= offset < limit, "language pointer range")
            if local:
                limit = pool_ends[max(b for b in bases if b <= offset)]
                if not d0 <= offset < d1:
                    other_pool.append([item, offset])
            counts["osdover" if local else "postboot1"] += 1
            nonempty += h(buf, offset) != 0
            if ptr not in seen or item in (0, 2, 29, 30):
                z = buf.find(b"\0\0", offset, limit)
                while z != -1 and z & 1:
                    z = buf.find(b"\0\0", z + 1, limit)
                check(z >= 0, "unterminated UTF-16LE string")
                value = buf[offset:z].decode("utf-16le")
                if item in (0, 2, 29, 30):
                    examples[item] = value
                if local and d0 <= offset < d1:
                    lo, hi = min(lo, offset), max(hi, z + 2)
                seen.add(ptr)
        rows.append(
            dict(
                language_id=j,
                physical_slot=slot,
                language_inferred=LANG[slot],
                case_offset=pc,
                table=[start, start + 4 * n],
                slots=n,
                pool=[d0, d1],
                local_references=counts["osdover"],
                postboot1_references=counts["postboot1"],
                distinct_pointers=len(seen),
                nonempty_slots=nonempty,
                local_string_extent=[lo, hi],
                other_pool=other_pool,
                pointers=pointers,
                examples=examples,
            )
        )
    check(len({r["physical_slot"] for r in rows}) == len(LANG), "duplicate language table")
    uniform(data, fonts[-1]["end"], first, 0)
    return dict(
        fonts=fonts,
        after_last_font=[fonts[-1]["end"], first],
        pointer_table=[first, table_end],
        entries_per_language=n,
        languages=rows,
        strings_end=used_end,
        ff_tail=[used_end, len(data)],
    )


def crc16(data):
    """Non-reflected MSB-first polynomial 0x8005, initial value zero."""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ (0x8005 if crc & 0x8000 else 0)) & 0xFFFF
    return crc


def efb_record(data, start, end=None):
    """Decode one length-delimited 0x72 record within the command stream."""
    end = len(data) if end is None else end
    check(0 <= start <= end <= len(data), "invalid 0x72 record bounds")
    bound(data, start, 4, end)
    opcode, flags, selector, length = data[start:start + 4]
    check(opcode == 0x72, "expected 0x72 record")
    stop = start + 4 + length
    bound(data, start, 4 + length, end)
    payload = data[start + 4:stop]
    record = dict(offset=start, end=stop, flags=flags, selector=selector, length=length,
                  payload=payload.hex(), interface="UNKNOWN", registers=None,
                  vendor_opcode_name="UNKNOWN", flags_bit4="UNKNOWN", bit7_variant="UNKNOWN")
    if not flags & 0x80 and selector == 0x40 and length == 5:
        registers = dict(zip(("CR", "CMDR", "BR0", "BR1", "TXDR"), payload))
        record.update(interface="EFB master I2C1", registers=registers,
                      i2c_enabled=bool(registers["CR"] & 0x80),
                      clock_stretch_disabled=bool(registers["CMDR"] & 4),
                      prescale=registers["BR0"] | registers["BR1"] << 8)
    return record


def fpga(data):
    check(data.startswith(b"LENSFPGA\0"), "LENSFPGA signature")
    revision, size = h(data, 10), w(data, 12)
    end = 16 + size
    bound(data, 16, size)
    uniform(data, end, len(data), 255)
    sync = data.find(bytes.fromhex("ffffbdb3"), 16, end)
    check(sync >= 19 and data[16:18] == b"\xff\0" and data[sync - 1] == 255, "Diamond preamble")
    fields = data[18 : sync - 1].rstrip(b"\0").decode("ascii").split("\0")
    meta = {}
    for field in fields[1:]:
        name, separator, value = field.partition(": ")
        check(separator and name and name not in meta, "malformed Diamond metadata")
        meta[name] = value
    check({"Part", "Rows", "Cols", "Bits", "Bitstream CRC"} <= meta.keys(), "missing Diamond metadata")
    check(meta["Part"].strip() == "LCMXO2-4000ZE-3CSBGA132", "unexpected FPGA part")
    rows, cols = int(meta["Rows"]), int(meta["Cols"])
    check((rows, cols) == (623, 1560) and rows * cols == int(meta["Bits"]), "MachXO2 frame geometry")
    commands = []
    pos = sync + 4

    def take(n):
        nonlocal pos
        bound(data, pos, n, end)
        pos += n
        return data[pos - n : pos]

    def expect(value):
        check(take(len(value)) == value, "unexpected bitstream command or padding")

    def command(name, opcode, size):
        start = pos
        raw = take(size)
        check(raw[0] == opcode, f"expected {name} at {start:#x}")
        commands.append(dict(offset=start, op=opcode, name=name, header=raw[:4].hex()))
        return raw

    expect(b"\xff" * 2)
    command("LSC_RESET_CRC", 0x3B, 4)
    crc_start = pos
    idcode = int.from_bytes(command("VERIFY_ID", 0xE2, 8)[4:], "big")
    dictionary = command("LSC_WRITE_COMP_DIC", 2, 12)[4:][::-1]
    ctrl0 = int.from_bytes(command("LSC_PROG_CNTRL0", 0x22, 8)[4:], "big")
    dummy = pos
    expect(b"\xff" * 4)
    command("LSC_INIT_ADDRESS", 0x46, 4)
    header = command("LSC_PROG_INCR_CMP", 0xB8, 4)
    check(header[1] == 0xE0 and int.from_bytes(header[2:], "big") == rows, "frame count/CRC flags")
    first = pos
    packed = hashlib.sha256()
    bits = 0

    def read_bits(n):
        nonlocal bits
        bit = bits
        bits += n
        bound(data, first, (bits + 7) // 8, end)
        word = int.from_bytes(data[first + bit // 8 : first + (bits + 7) // 8], "big")
        return (word >> (-bits % 8)) & ((1 << n) - 1)

    frames = []
    frame_bytes = (cols + 63) // 64 * 8
    for _ in range(rows):
        start = first + bits // 8
        expanded = bytearray(frame_bytes)
        for i in range(frame_bytes):
            if read_bits(1):
                if read_bits(1):
                    expanded[i] = read_bits(8)
                else:
                    use_dictionary = read_bits(1)
                    symbol = read_bits(3)
                    expanded[i] = dictionary[symbol] if use_dictionary else 1 << symbol
        check(not any(expanded[: frame_bytes - cols // 8]), "nonzero MachXO2 expanded frame padding")
        check(read_bits(-bits % 8) == 0, "nonzero compressed frame alignment")
        packed.update(expanded)
        frames.append([start, first + bits // 8])
    pos = first + bits // 8
    frame_end = pos
    check_crc = crc16(data[crc_start:dummy] + data[dummy + 4 : pos])
    check(int.from_bytes(take(2), "big") == check_crc, "configuration frame CRC16")
    expect(b"\xff" * 8)
    extra_start = pos
    efb_records = []
    while pos < end and data[pos] == 0x72:
        record = efb_record(data, pos, end)
        command("0x72 record", 0x72, record["end"] - pos)
        efb_records.append(record)
    check(bool(efb_records), "missing 0x72 record")
    extra = data[extra_start:efb_records[0]["end"]]
    user_start = pos
    usercode = int.from_bytes(command("ISC_PROGRAM_USERCODE", 0xC2, 8)[4:], "big")
    user_crc = crc16(data[extra_start:pos])
    check(int.from_bytes(take(2), "big") == user_crc, "usercode CRC16")
    check(int.from_bytes(command("LSC_PROG_CNTRL0", 0x22, 8)[4:], "big") == ctrl0, "CTRL0 mismatch")
    command("ISC_PROGRAM_DONE", 0x5E, 4)
    dummy_end = pos
    expect(b"\xff" * 4)
    check(pos == end, "LENSFPGA payload length")
    # Diamond renders this CRC in reversed bit order over preamble through final dummy bytes.
    full_crc = int(f"{crc16(data[sync:end]):016b}"[::-1], 2)
    check(full_crc == int(meta["Bitstream CRC"], 16), "Diamond metadata CRC16")
    return dict(
        magic="LENSFPGA",
        revision_word=revision,
        reserved_08=h(data, 8),
        bitstream=[16, end],
        declared_length=size,
        metadata={k: v.strip() for k, v in meta.items()},
        sync=sync,
        commands=commands,
        device_id=idcode,
        ctrl0=ctrl0,
        expanded_frame_bytes=frame_bytes,
        frame_payload_bits=cols,
        frame_prefix_padding_bytes=frame_bytes - cols // 8,
        dictionary_on_wire=dictionary[::-1].hex(),
        compressed_frames=[first, frame_end],
        frames=frames,
        expanded_sha256=packed.hexdigest(),
        frame_crc16=check_crc,
        frame_crc_spans=[[crc_start, dummy], [dummy + 4, frame_end]],
        usercode=usercode,
        usercode_crc16=user_crc,
        usercode_crc_span=[extra_start, user_start + 8],
        metadata_crc16=full_crc,
        metadata_crc_span=[sync, end],
        record_72=extra.hex(),
        efb_configurations=efb_records,
        ctrl0_bit30="UNKNOWN",
        explicit_feature_row_command=False,
        feature_row_value=None,
        stream_dummy=[dummy_end, end],
        outer_ff=[end, len(data)],
    )


def parse_lens_directory(data, *, buffer_base=0):
    """Decode the fixed-storage view. A zero buffer base produces relative pointers in the 36-byte records."""
    view = memoryview(data)
    limit = min(len(view), LENS_STORAGE_SIZE)
    directory_limit = min(limit, 0x1650)  # P+257530 first reads 5,712 bytes for the directory.
    check(0 <= buffer_base <= 0xFFFFFFFF, "lens buffer base outside 32-bit address space")
    bound(view, 0, 60, directory_limit)
    check(view[:20] == LENS_SOF, "lens directory SOF")
    count, = struct.unpack_from(">H", view, 0x3A)
    # The fixed object's first slot is at +76 and the trailer is at +9292.
    check(count <= (9292 - 76) // 36, "lens directory exceeds memory slots")
    trailer = 60 + count * LENS_DISK_ENTRY.size
    bound(view, trailer, len(LENS_EOH), directory_limit)
    check(view[trailer:trailer + 20] == LENS_EOH, "lens directory EOH")
    directory_end = trailer + len(LENS_EOH)
    metadata = {}
    tag = b"CABRIOLET\0"
    if view[directory_end:directory_end + len(tag)] == tag:
        bound(view, directory_end, 12, directory_limit)
        versions, = struct.unpack_from(">H", view, directory_end + 10)
        directory_end += 12
        bound(view, directory_end, 4 * versions, directory_limit)
        for i in range(versions):
            slot, major, minor = struct.unpack_from(">HBB", view, directory_end + 4 * i)
            check(slot < count, "CABRIOLET slot outside lens directory")
            metadata[slot] = tag + bytes((major, minor))
        directory_end += 4 * versions

    entries = []
    payload_total = 0
    for slot in range(count):
        pos = 60 + slot * LENS_DISK_ENTRY.size
        fields = LENS_DISK_ENTRY.unpack_from(view, pos)
        offset, length, crc = fields[4:]
        bound(view, offset, length, limit)
        payload_total += length
        check(payload_total <= LENS_STORAGE_SIZE, "lens payload total exceeds bulk buffer")
        check(not length or offset >= directory_end, "lens payload overlaps directory")
        pointer = buffer_base + offset
        check(pointer <= 0xFFFFFFFF and pointer + length <= 1 << 32, "lens data pointer overflow")
        check(zlib.crc32(view[offset:offset + length]) == crc, f"lens entry {slot} CRC32")
        record = bytearray(36)
        struct.pack_into("<HBHBIII", record, 1, *fields)
        struct.pack_into("<I", record, 0x20, pointer)
        if slot in metadata:
            record[0] = 1
            record[19:31] = metadata[slot]
        entries.append(dict(disk_offset=pos, object_offset=76 + 36 * slot, payload_offset=offset,
                            length=length, crc32=crc, data_pointer=pointer, memory_hex=record.hex()))
    return dict(header_bytes=60, disk_stride=LENS_DISK_ENTRY.size, memory_stride=36, count=count,
                trailer_offset=trailer, directory_end=directory_end, buffer_base=buffer_base,
                header_halfwords={hex(i): struct.unpack_from(">H", view, i)[0] for i in (20, 52, 56, 58)},
                entries=entries)


def lens_driver(program, storage_address, stream_size):
    """Resolve host I²C and runtime FPGA I/O separately from the embedded EFB configuration."""
    source = literal(program, 0x28D6E2)[1]
    check(source == storage_address == 0x43A60000 and stream_size == 0x9310, "stock lens FPGA source/size")
    for pc, raw in (
        (0x28CEE2, "2046dff1c8f905f11006"), (0x28CF34, "a9f775fa61898842"), (0x46C270, "fff75bff"),
        (0x46C158, "10223146381d2ff7a4e91421684600f012f9"), (0x46C174, "00f0fff89df816000009c007f3d1"),
        (0x46C27E, "80200870"), (0x46C384, "01780120faf507f9"), (0x46C39C, "01780120faf5fbf8"),
        (0x2661FC, "04f770fd"), (0x16AA7C, "50f825406068"), (0x16AB1E, "e060"),
        (0x23650A, "123a0b46092403e032f8025b23f8025b641ef9d2"),
        (0x236546, "14f8016b01f8016b3044c0b26d1ef7d2"), (0x236556, "0870082103e032f8024b23f8024b491ef9d2"),
        (0x236424, "1838c08f7047"),
        (0x2364B4, "283308b1464b6833202a05d92022"), (0x2365E2, "4033202a05d9202203e031f8020b23f8020b"),
        (0x16DC34, "62f036bd"),
    ):
        check(program.startswith(bytes.fromhex(raw), pc), f"lens driver instruction at +{pc:x}")
    channel, address_byte = program[0x46C39E], program[0x46C27E]
    address_slot = literal(program, 0x46C27C)[1]
    check(all(literal(program, pc)[1] == address_slot for pc in (0x46C380, 0x46C392)), "I2C address slot")
    table = literal(program, 0x16AA7A)[1] - PROGRAM
    controller = w(program, table + 4 * channel)
    gpio = literal(program, 0x1D061E)[1]
    check(controller == 0x7F058100 and gpio == 0x7F086000, "lens I2C/GPIO base")
    tx = literal(program, 0x23653E)[1]
    base = literal(program, 0x236422)[1] - program[0x236424]
    rx = literal(program, 0x236504)[1] - program[0x23650A]
    buffers = [literal(program, pc)[1] + program[pc + 2] for pc in (0x2364B2, 0x2364B8)]
    write_base = literal(program, 0x2365DC)[1]
    check(base == 0x70500000 and buffers == [write_base, literal(program, 0x2365E0)[1] + program[0x2365E2]],
          "lens double-buffer read/write bases")
    return dict(storage_address=source, stream_size=stream_size, channel=channel, address_byte=address_byte,
                controller_table_offset=table, controller=controller, chunk_bytes=program[0x46C158],
                control_status_offset=4 * ((h(program, 0x16AA80) >> 6) & 31),
                data_offset=4 * ((h(program, 0x16AB1E) >> 6) & 31),
                window_base=base, receive=dict(offset=rx - base, halfwords=program[0x23650E]),
                transmit=dict(offset=tx - base, halfwords=program[0x236558]),
                version_offset=2 * ((h(program, 0x236426) >> 6) & 31),
                buffer_offsets=[addr - base for addr in buffers], buffer_max_halfwords=program[0x2364BC],
                gpio=gpio, lens_test="NOT_RUN", contact_protocol="UNKNOWN")


def retail_lens_directory(program, usbcharge, part):
    source = literal(program, 0x25752E)[1]
    check(source == literal(program, 0x257892)[1] == literal(program, 0x28D804)[1]
          == part["storage_address"] == 0x43A80000, "lens directory/USBCHARGE storage address")
    for pc, marker in ((0x257570, LENS_SOF), (0x2574FC, LENS_EOH)):
        insn = h(program, pc)
        address = ((pc + 4) & ~3) + (insn & 255) * 4
        check(insn >> 8 == 0xA0 and program.startswith(marker, address), "lens directory reader marker")
    check(program[0x257542] == 60 and program[0x2575E8] == LENS_DISK_ENTRY.size
          and program.startswith(bytes.fromhex("06ebc600216804eb80074d37"), 0x2575D2)
          and program.startswith(bytes.fromhex("07f153004af3fceb4044f866"), 0x2578B2)
          and program.startswith(bytes.fromhex("fff19ffe"), 0x257BF6), "lens directory layout or CRC call")
    check(usbcharge.startswith(b"USBCHARGE\0"), "stock directory address signature")
    return dict(storage_address=source, header_source_offset=0x25752E, bulk_source_offset=0x257892,
                part=part["name"], sha256=part["sha256"], observed_magic="USBCHARGE",
                directory_present=usbcharge.startswith(LENS_SOF), directory=None, online_lens_list="UNKNOWN")


def decode_rle(raw, width, height, palette=None):
    """Decode tightly packed pixels. Target row pitch padding is a display-buffer property."""
    target = width * height
    check(width > 0 and height > 0 and target <= 16 << 20, "RLE dimensions")
    pixels = bytearray()
    pos = 0
    unit = 4 if palette is None else 1
    while len(pixels) < target * 4:
        bound(raw, pos, 1)
        op = raw[pos]
        pos += 1
        if op == 0x80:
            bound(raw, pos, 1)
            count = raw[pos]
            pos += 1
            if count == 255:
                count += h(raw, pos)
                pos += 2
            prior = pixels[-width * 4 :]
            check(
                count and len(prior) == width * 4 and len(pixels) // 4 + count <= target,
                "RLE previous-row reference",
            )
            pixels.extend((prior * ((count + width - 1) // width))[: count * 4])
        else:
            count = op & 127
            if count == 127:
                count += h(raw, pos)
                pos += 2
            check(count and len(pixels) // 4 + count <= target, "RLE exceeds output")
            values = 1 if op & 128 else count
            bound(raw, pos, unit * values)
            span = raw[pos : pos + unit * values]
            pos += len(span)
            if palette is not None:
                check(max(span) < len(palette), "palette index outside resource")
                span = b"".join(palette[i] for i in span)
            pixels.extend(span * count if op & 128 else span)
    return pos, upd.sha256(pixels)


def row_runs(raw, width, height):
    bound(raw, 0, 2 * height)
    starts = [h(raw, 2 * i) for i in range(height)]
    check(starts and starts[0] == 2 * height, "row directory size")
    pixels = bytearray()
    end = 0
    for i, start in enumerate(starts):
        pos = start
        stop = starts[i + 1] if i + 1 < height else len(raw)
        count = 0
        while count < width:
            bound(raw, pos, 1, stop)
            op = raw[pos]
            pos += 1
            n = op & 127
            check(n and count + n <= width, "row run length")
            size = 1 if op & 128 else n
            bound(raw, pos, size, stop)
            pixels.extend(raw[pos : pos + size] * (n if op & 128 else 1))
            pos += size
            count += n
        bound(raw, pos, 1, stop)
        check(raw[pos] == 0 and (i + 1 == height or pos + 1 == stop), "row terminator")
        end = pos + 1
    return end, upd.sha256(pixels)


def vector_record(data, a, b, styled):
    layer_count, array = w(data, a + 8), w(data, a + 12) - OSD
    check(0 < layer_count and a + 16 <= array and array + 4 * layer_count == b, "vector layer directory")
    counts, segments, coords = Counter(), 0, 0
    layers = []
    # OpenVG path segment arities, independent of the relative/absolute low bit.
    arity = (0, 2, 2, 1, 1, 4, 6, 2, 4, 5, 5, 5, 5)
    for j in range(layer_count):
        desc = w(data, array + 4 * j) - OSD
        descriptor_size = 64 if styled else 8
        check(a + 16 <= desc and desc + descriptor_size <= array, "vector layer descriptor")
        kind = w(data, desc)
        q = w(data, desc + descriptor_size - 4) - OSD
        check(a + 16 <= q < desc and q % 4 == 0, "vector geometry pointer")
        counts[kind] += 1
        layer = dict(descriptor=desc, kind=kind, geometry=q)
        layers.append(layer)
        if styled:
            rule, mode, cap, join = struct.unpack_from("<4I", data, desc + 4)
            check(rule in (0x1900, 0x1901) and (mode, cap, join) == (2, 0x1700, 0x1800), "OpenVG style")
            paint, color, extra = struct.unpack_from("<3I", data, desc + 32)
            check(paint in (0x1B00, 0x1B01), "OpenVG fill paint")
            layer.update(fill_rule=rule, fill_color_word=color, paint_type=paint)
            if paint == 0x1B01:
                g = extra - OSD
                check(a + 16 <= g and g + 32 <= desc and w(data, g) == 0x1A04, "linear gradient header")
                count, points = w(data, g + 24), w(data, g + 28) - OSD
                check(a + 16 <= points and count > 0, "linear gradient stops")
                bound(data, points, 20 * count, g)
                stops = list(struct.iter_unpack("<5f", data[points : points + 20 * count]))
                check(all(all(math.isfinite(v) for v in s) for s in stops), "nonfinite gradient stop")
                layer.update(
                    gradient=g,
                    gradient_line=struct.unpack_from("<4f", data, g + 4),
                    stop_table=points,
                    stop_count=count,
                )
        if kind == 7:
            bound(data, q, 12, desc)
            n, ops, xy = w(data, q), w(data, q + 4) - OSD, w(data, q + 8) - OSD
            check(n and a + 16 <= ops <= xy < q and ops + n <= xy, "OpenVG segment pointers")
            codes = data[ops : ops + n]
            check(all(c // 2 < len(arity) for c in codes), "unknown OpenVG path segment")
            scalars = sum(arity[c // 2] for c in codes)
            bound(data, xy, scalars * 4, q)
            layer.update(commands=[ops, ops + n], coordinates=[xy, xy + scalars * 4])
            segments += n
            coords += scalars
        elif kind == 6:
            n = w(data, q)
            points = w(data, q + 4) - OSD
            check(a + 16 <= points and n > 0, "vector point list")
            bound(data, points, 8 * n, q)
            layer.update(points=[points, points + 8 * n], point_count=n)
        else:
            check(kind in (2, 4), "unrecognized geometry type")
            bound(data, q, 16, desc)
            layer["parameters"] = struct.unpack_from("<4f", data, q)
    return dict(
        layers=layer_count,
        layer_table=array,
        layer_records=layers,
        primitives=dict(counts),
        segment_codes=segments,
        float_coords=coords,
    )


def resource(data, a, b):
    bound(data, a, b - a)
    check(b - a >= 12, "short OSD resource")
    tag, width, height = struct.unpack_from("<3H", data, a)
    check(h(data, a + 6) == 0, "OSD descriptor padding")
    record = dict(start=a, end=b, type=tag, width=width, height=height)
    if tag in (10, 11):
        record.update(vector_record(data, a, b, tag == 10))
        return record
    src = w(data, a + 8) - OSD
    if tag == 3:
        check((width, height, src, b - a) == (0, 0, -OSD, 12), "empty OSD record")
        return record
    check(a + 12 <= src < b and width and height, "raster pointer/geometry")
    if tag in (2, 4):
        stride = (width + 7) // 8 if tag == 2 else width
        size = stride * height
        bound(data, src, size, b)
        record.update(stride=stride, packed_bits_per_pixel=1 if tag == 2 else 8)
    elif tag == 6:
        size, record["decoded_sha256"] = row_runs(data[src:b], width, height)
    else:
        check(tag in (7, 9), "unknown stock resource type")
        palette = None
        if tag == 7:
            clut, colors = w(data, a + 12) - OSD, w(data, a + 16)
            check(0 < colors <= 256 and a + 20 <= clut and clut + 4 * colors == src, "OSD palette extent")
            palette = [data[i : i + 4] for i in range(clut, src, 4)]
            record.update(palette=[clut, src], colors=colors)
        size, record["decoded_sha256"] = decode_rle(data[src:b], width * 2, height * 2, palette)
        record.update(pixel_width=2 * width, pixel_height=2 * height)
    check(0 <= b - src - size < 4, "raster record alignment")
    uniform(data, src + size, b, 0)
    record["payload"] = [src, src + size]
    return record


def osddata(data, post):
    tables, records = [], {}
    limit = literal(post, 0xE2CA0)[1]
    # CMP.W r4,#1008 and BLS include ID 1008 in the alternate bank.
    check(post[0xE2C70:0xE2C76] == bytes.fromhex("b4f57c7f00d9"), "alternate OSD ID limit")
    for pc, count in ((0xE2C68, thumb_movw(post, 0xE2C56)), (0xE2C80, 1009)):
        table = literal(post, pc)[1] - PB1
        bound(post, table, 8 * count)
        ids = []
        for i in range(count):
            a, b = (addr - OSD for addr in struct.unpack_from("<II", post, table + i * 8))
            check(a % 4 == b % 4 == 0 and 0 <= a < b <= limit, "OSD ID table bounds")
            if a not in records:
                records[a] = resource(data, a, b)
            check(records[a]["end"] == b, "alias with conflicting extent")
            ids.append(a)
        tables.append(dict(postboot1_offset=table, count=count, record_starts=ids))
    ordered = sorted(records.values(), key=lambda row: row["start"])
    end = 0
    for r in ordered:
        check(r["start"] == end + 4 and w(data, end) == 0, "OSD inter-record separator")
        end = r["end"]
    # A separate terminal type-2 object has zero dimensions, an address and 64 KiB of zeros.
    q = end + 4
    check(
        w(data, end) == 0
        and w(data, q) == 2
        and w(data, q + 4) == 0
        and w(data, q + 8) == OSD + q + 12
        and limit == q + 16 + 65536,
        "OSD terminal record",
    )
    uniform(data, q + 12, limit + 4, 0)
    uniform(data, limit + 4, len(data), 255)
    return dict(
        link_base=OSD,
        type_counts=dict(Counter(r["type"] for r in ordered)),
        unique_records=len(ordered),
        indices=tables,
        records=ordered,
        terminal_header=[q, q + 12],
        terminal_zero=[q + 12, limit + 4],
        host_page_limit=limit,
        ff_tail=[limit + 4, len(data)],
    )


# Each run has one ISA. Names describe operations in this stripped object.
# Shared epilogues and branches into another routine are kept at their actual addresses.
SLEEP_CODE = [
    ("T32", 0x056, [(0, "sleep_entry")]),
    (
        "T32",
        0x18C,
        [
            (0x05C, "control_e5"),
            (0x064, "dram_channel_sequence"),
            (0x0C8, "four_channel_transition"),
            (0x13C, "four_channel_restore"),
        ],
    ),
    ("T32", 0x1B2, [(0x198, "select_power_sequence")]),
    (
        "T32",
        0x378,
        [
            (0x1B4, "serial_register_write"),
            (0x1E8, "serial_register_read"),
            (0x220, "read_four_control_bytes"),
            (0x24E, "write_four_control_bytes"),
            (0x27C, "clear_control_41c"),
            (0x284, "get_control_41a"),
            (0x294, "set_control_41a"),
            (0x29C, "timed_set_control_488"),
            (0x2D0, "final_control_488"),
            (0x2EC, "set_controls_44c_45a"),
            (0x304, "set_control_44c"),
            (0x30C, "set_control_488"),
            (0x314, "masked_control_488"),
            (0x332, "timed_control_bits"),
            (0x362, "serial_init_wrapper"),
            (0x376, "return_stub"),
        ],
    ),
    (
        "T32",
        0x474,
        [(0x380, "configure_serial_window"), (0x394, "configure_serial_port"), (0x3C0, "exchange_fifo_bytes")],
    ),
    ("T32", 0x496, [(0x48C, "read_down_counter")]),
    (
        "T32",
        0x696,
        [
            (0x49C, "return_zero"),
            (0x4A0, "commit_four_words_and_wait"),
            (0x4BE, "clear_four_words"),
            (0x4D0, "write_four_words"),
            (0x4E8, "read_four_words"),
            (0x500, "read_core_id"),
            (0x50A, "validate_lock_index"),
            (0x51A, "save_mask_irq"),
            (0x534, "acquire_recursive_lock"),
            (0x59C, "restore_irq"),
            (0x5AC, "release_recursive_lock"),
            (0x600, "translate_four_windows"),
            (0x666, "translate_2_to_3"),
            (0x66E, "translate_3_to_2"),
            (0x676, "translate_2_to_1"),
            (0x67E, "translate_1_to_2"),
            (0x686, "translate_3_to_1"),
            (0x68E, "translate_1_to_3"),
        ],
    ),
    (
        "T32",
        0xA3E,
        [
            (0x6A4, "clean_invalidate_range"),
            (0x6FE, "clean_invalidate_all_wrapper"),
            (0x708, "clean_range"),
            (0x760, "clean_all_wrapper"),
            (0x76A, "return_seven"),
            (0x76E, "icache_wrapper"),
            (0x778, "barrier"),
            (0x780, "mask_irq"),
            (0x78E, "unmask_irq"),
            (0x79C, "clean_invalidate_mva"),
            (0x7D6, "clean_invalidate_set_way"),
            (0x886, "clean_invalidate_level"),
            (0x910, "clean_mva"),
            (0x94A, "clean_set_way"),
            (0x9FA, "invalidate_icache_predictor"),
        ],
    ),
    (
        "A32",
        0xF14,
        [
            (0xA40, "bank_read"),
            (0xA48, "bank_write"),
            (0xA50, "bank_or"),
            (0xA64, "bank_and"),
            (0xA78, "bank_poll"),
            (0xAB0, "word_read"),
            (0xAB8, "word_write"),
            (0xAC0, "word_or"),
            (0xAD0, "word_and"),
            (0xAE0, "word_poll"),
            (0xB14, "delay"),
            (0xB38, "dram_request"),
            (0xC0C, "four_bank_status"),
            (0xCA0, "set_channel_window"),
            (0xD8C, "set_four_windows"),
            (0xE60, "pack_channel_flags"),
            (0xECC, "write_channel_flags"),
            (0xEF8, "select_channel_mask"),
        ],
    ),
    (
        "T32",
        0xFD2,
        [
            (0xF54, "return_stub_2"),
            (0xF56, "timed_control_clear"),
            (0xF8C, "timed_control_set"),
            (0xFB8, "wait_counter_delta"),
        ],
    ),
    ("T32", 0xFD6, [(0xFD4, "switch_to_arm")]),
    ("A32", 0xFDC, [(0xFD8, "tail_to_bank_write")]),
]


def sleep_code(data):
    check(len(data) == 6144, "dram_sleep length")
    functions, regions = [], []
    cursor = 0
    for isa, stop, routines in SLEEP_CODE:
        start = routines[0][0]
        if start > cursor:
            regions.append(
                dict(kind="literal_or_alignment", start=cursor, end=start, hex=data[cursor:start].hex())
            )
        decoded = objdump_rows(data[start:stop], SRAM + start, isa == "T32")
        blocks = {entry: dict(name=name, start=entry, isa=isa, instructions=[]) for entry, name in routines}
        cursor = start
        for pc, width, op, args in decoded:
            check(pc == SRAM + cursor and op and op != ".word", "gap or invalid sleep instruction")
            if cursor in blocks:
                current = blocks[cursor]
            current["instructions"].append([cursor, width, op, args])
            cursor += width
        check(cursor == stop and all(x["instructions"] for x in blocks.values()), "sleep function boundary")
        functions.extend(blocks.values())
        regions.append(dict(kind=isa, start=start, end=stop))
    for a, b, kind in (
        (0xFDC, 0xFE8, "channel_masks"),
        (0xFE8, 0x1004, "serial_port_bases"),
        (0x1004, 0x106C, "timer_bases"),
        (0x106C, 0x10AC, "four_translation_rows"),
    ):
        check(a == cursor, "sleep table coverage")
        regions.append(dict(kind=kind, start=a, end=b, words=[w(data, i) for i in range(a, b, 4)]))
        cursor = b
    uniform(data, cursor, len(data), 255)
    regions.append(dict(kind="fill_ff", start=cursor, end=len(data)))
    check(sum(r["end"] - r["start"] for r in regions) == len(data), "sleep byte coverage")
    starts = {r[0] for fn in functions for r in fn["instructions"]}
    calls = []
    for fn in functions:
        for off, width, op, args in fn["instructions"]:
            match = re.search(r"0x([0-9a-f]+)$", args)
            if match and (op.startswith("b") or op in ("cbz", "cbnz")):
                dst = int(match[1], 16) - SRAM
                check(dst in starts, "sleep branch into data")
                calls.append([off, op, dst])
    mmio = {}
    for fn in functions:
        for off, width, op, args in fn["instructions"]:
            match = re.search(r"\[pc, #(-?\d+)\]", args)
            if match and op.startswith("ldr"):
                pool = ((off + 4) & ~3 if fn["isa"] == "T32" else off + 8) + int(match[1])
                mmio[off] = [pool, w(data, pool)]
    check(
        mmio[0xA][1] == 0x7F081000 and mmio[0x4A0][1] == mmio[0x4E8][1] == 0x7C0151F0,
        "sleep status and retention registers",
    )
    check([0xFD8, "b", 0xA48] in calls and h(data, 0xFD4) == 0x4778, "Thumb/ARM sleep bridge")
    modes = {
        "0": dict(entry_call=0x14, indirect_control=0x488, and_mask=0xE5, or_mask=0),
        "1": dict(
            entry_branch=0x12,
            sctlr_clear_mask=5,
            cache_call=0x4C,
            channel_call=0x50,
            banks=[0x7C3C0000, 0x7C3D0000, 0x7C3F0000, 0x7C3E0000],
            status_offset=0x120,
            status_mask=1 << 31,
        ),
    }
    return dict(
        base=SRAM,
        size=len(data),
        regions=regions,
        functions=functions,
        branches=calls,
        modes=modes,
        mode_join=0x18,
        retention_commit=dict(
            input_bit=9,
            inhibit_bit=4,
            committed_bit=8,
            status=mmio[0xA][1],
            registers_base=mmio[0x4A0][1],
            word_offsets=[4, 8, 12, 16],
            commit_values=[0, 1],
            wait=0x4BA,
        ),
        alternate_exit=dict(store_address=mmio[0xA][1] + 0x50, value=0x10000000, wait=0x38),
        pc_literal_reads=mmio,
        instruction_count=len(starts),
        code_bytes=sum(r["end"] - r["start"] for r in regions if r["kind"] in ("T32", "A32")),
        literal_table_bytes=cursor - sum(r["end"] - r["start"] for r in regions if r["kind"] in ("T32", "A32")),
        ff_bytes=len(data) - cursor,
    )


def code_window(data, base, a, b, thumb=True):
    bound(data, a, b - a)
    rows = objdump_rows(data[a:b], base + a, thumb)
    return dict(
        offset=a,
        end=b,
        va=base + a,
        sha256=upd.sha256(data[a:b]),
        instructions=[[va - base, op, args] for va, _, op, args in rows],
    )


# Disassembly excerpts for the paths discussed in the report. Control-flow edges use link VAs.
WINDOWS = {
    "program": {
        "upd_count_and_walk": (0x28D10A, 0x28D134),
        "upd_descriptor": (0x461974, 0x4619E0),
        "storage_marker": (0x28D1A0, 0x28D1CC),
        "upd_sector_coordinates": (0x28D52A, 0x28D53C),
        "upd_storage_filter": (0x28D4CE, 0x28D52A),
        "upd_next_component": (0x28D56A, 0x28D57A),
        "sector_transfer": (0x147932, 0x147956),
        "sector_parameter_block": (0x1475BC, 0x1475EE),
        "storage_read_sector": (0x147A80, 0x147AD2),
        "storage_read_wrapper": (0x147BEC, 0x147BFC),
        "persistent_names": (0x28D310, 0x28D344),
        "object_open": (0x163F1A, 0x163F76),
        "object_open_caller": (0x110A04, 0x110A10),
        "object_read": (0x16401C, 0x164040),
        "conditional_db_reads": (0x46DB02, 0x46DBB6),
        "menu_store_read": (0x583C80, 0x583CBE),
        "camset_path_format": (0x516988, 0x5169A6),
        "menu_store_write": (0x583CBE, 0x583CFC),
        "menu_requests": (0x2C567E, 0x2C56DC),
        "menu_request_dispatch": (0xEBD88, 0xEBDA8),
        "wireless_crc32": (0x4578DC, 0x457934),
        "bgm_get": (0x47ECEA, 0x47ED26),
        "bgm_fetch_veneer": (0x55A714, 0x55A718),
        "bgm_control": (0x193850, 0x19386E),
        "bgm_start": (0x193874, 0x19389C),
        "unsigned_conversion_veneer": (0x557DE0, 0x557DE4),
        "u8_to_s16": (0x2A4044, 0x2A4068),
        "threefold_interpolator": (0x2A3EFA, 0x2A3F58),
        "bgm_buffers": (0x259F7A, 0x25A00C),
        "bgm_format": (0x25A08C, 0x25A098),
        "bgm_audio_init": (0x25A0DA, 0x25A0EC),
        "audio_format_api": (0x193B32, 0x193B42),
        "convert_rate_or_depth": (0x22E4AC, 0x22E4E8),
        "decimate_96k_to_48k": (0x26F468, 0x26F4AC),
        "convert_24_to_16_bits": (0x26F4B0, 0x26F4EA),
        "beep_id_lookup": (0x19A99C, 0x19A9BE),
        "beep_api": (0x19849E, 0x1984BA),
        "dyc_partition_header": (0x28D8AA, 0x28D8BA),
        "factory_portrait_input": (0x4062F2, 0x40631A),
        "factory_portrait_veneer": (0x557DF0, 0x557DF4),
        "factory_portrait_result": (0x406336, 0x406396),
        "dyc_file_path": (0x406284, 0x4062BC),
        "dyc_header_reader": (0x4F69B4, 0x4F69F8),
        "fpga_container": (0x28D6DC, 0x28D712),
        "fpga_revision": (0x28CF1A, 0x28CF46),
        "fpga_payload": (0x28CEDA, 0x28CF1A),
        "fpga_transfer": (0x46C208, 0x46C278),
        "fpga_stream_chunks": (0x46C14C, 0x46C18C),
        "host_i2c_wrappers": (0x46C376, 0x46C3A6),
        "host_i2c_controller": (0x16AA74, 0x16AA86),
        "host_i2c_data_status": (0x16AB14, 0x16AB2A),
        "lens_read_frame": (0x236502, 0x236536),
        "lens_write_frame": (0x236536, 0x23656C),
        "lens_gpio_setup": (0x1D0612, 0x1D064C),
        "lens_gpio_callback": (0x1D06A4, 0x1D06C0),
        "lens_disk_header": (0x25752E, 0x257578),
        "lens_disk_entries": (0x2575D2, 0x25761C),
        "lens_data_pointer": (0x2578A6, 0x2578BE),
        "lens_entry_crc": (0x257BE0, 0x257C10),
        "sleep_read": (0x254AE4, 0x254AFA),
        "sleep_sram_entry": (0x254BAA, 0x254BB6),
        "sleep_sram_stack": (0x254C12, 0x254C26),
        "sleep_mode_0": (0x254C76, 0x254C8A),
        "sleep_mode_1": (0x254D76, 0x254D8A),
        "overlay_lookup": (0x1C19BC, 0x1C1A32),
        "linux_load": (0x1669FE, 0x166A78),
        "apu_pair_reads": (0x392604, 0x392624),
        "hm_reads": (0x4DF64E, 0x4DF700),
        "hr_reads": (0x431370, 0x4313A2),
    },
    "postboot1": {
        "font_dispatch": (0x196E6, 0x19750),
        "lang_switch": (0xE2AEC, 0xE2B0E),
        "lang_default": (0xE290C, 0xE292E),
        "lang_cache": (0xE29F2, 0xE2A14),
        "get_char_and_string": (0xE2B0E, 0xE2B6E),
        "osd_page": (0xE2BAE, 0xE2BC4),
        "osd_page_select": (0xE2BD2, 0xE2C4E),
        "osd_get": (0xE2C4E, 0xE2C84),
        "osd_prefetch": (0xE2CA0, 0xE2CB6),
        "ui_id_to_resource": (0xBF400, 0xBF412),
        "raster_dispatch": (0x59392, 0x593B6),
        "direct_color_runs": (0x58F14, 0x58FEA),
        "palette_runs": (0x59024, 0x590DC),
        "mask_draw": (0x5BEEC, 0x5BF32),
        "mask_bits": (0x59138, 0x59178),
        "index_row_decode": (0x59B9E, 0x59BFA),
        "vector_layer_dispatch": (0x58BE4, 0x58C2C),
    },
    "postboot3": {
        "bgm_acquire": (0x250E54, 0x250E70),
        "bgm_select": (0x24C0D8, 0x24C14C),
        "db_read": (0x24C4B6, 0x24C4EC),
        "factory_selector": (0x24C536, 0x24C56A),
        "factory_image_read": (0x24C56A, 0x24C5A8),
        "rc_nr_reads": (0x16010, 0x16074),
        "recognition_store": (0x24C4EC, 0x24C536),
    },
    "postboot5": {"wifi_read_and_check": (0x80E0, 0x813C), "wifi_prepare_and_store": (0x81CA, 0x81F4)},
}


def rootfs_evidence(parts):
    result = {}
    terms = (*STUBS, "CAMSET", "koutei_kao", "LENSFPGA")
    for name in ("rootfs1", "rootfs2"):
        fs = SquashFS(parts[name])
        hits = []
        count = 0
        for path, node in fs.entries.items():
            if node.kind != "file":
                continue
            data = fs.read_file(path)
            count += 1
            for term in terms:
                for encoding in ("ascii", "utf-16le"):
                    # Report literal substrings. These also find unrelated names such as curl_fileinfo.
                    key = term.encode(encoding)
                    first = data.find(key)
                    if first >= 0:
                        hits.append([path, term, encoding, first, data.count(key)])
        result[name] = dict(regular_paths_scanned=count, literal_hits=hits)
        if name == "rootfs1":
            path = "/etc/menuxml/MC892_allmenu.xml"
            tree = ElementTree.fromstring(fs.read_file(path))
            result[name]["menu_xml"] = dict(
                path=path, menuset=tree.find("menuset").attrib, tags=dict(Counter(x.tag for x in tree.iter()))
            )
    return result


def host_report(parts, index):
    pr, pb, p3 = (parts[k] for k in ("program", "postboot1", "postboot3"))
    origin = index[4]["p14"]
    base = {"program": PROGRAM, "postboot1": PB1, "postboot3": PB3, "postboot5": 0x1BF0000}
    host = {
        name: {key: code_window(parts[name], base[name], a, b) for key, (a, b) in spans.items()}
        for name, spans in WINDOWS.items()
    }
    # 23*4 is the on-disk stride in the format >= 0x200 branch of the device's descriptor reader.
    check(
        upd.ENTRY.size == 92 and pr[0x4619A4:0x4619AC] == bytes.fromhex("c1ebc10303eb0111"),
        "host UPD descriptor stride",
    )
    check(origin & 0x1FFFF == 0 and h(pr, 0x28D1BE) == 0x2000 + (origin >> 17), "storage/default origin")
    exclude = []
    for pc in (0x28D4E4, 0x28D4F0, 0x28D4FC, 0x28D50E, 0x28D51A):
        a, b = h(pr, pc), h(pr, pc + 2)
        check(a & 0xFBFF == 0xF2AF and (b & 0x8F00) == 0x0100, "expected SUBW r1,pc from name filter")
        immediate = ((a & 0x400) << 1) | ((b >> 4) & 0x700) | (b & 255)
        loc = ((pc + 4) & ~3) - immediate
        name = pr[loc : loc + 12].split(b"\0", 1)[0].decode("ascii")
        exclude.append(name)
    check(exclude == [row["name"] for row in index[:5]], "unexpected sector-loop exceptions")
    jumps = []
    for name, pc, expected in (
        ("loader1", 0x168, 0x70029D00),
        ("loader2", 0x1B4, 0x7B100000),
        ("loader3", 0x23C, 0x330),
        ("loader3", 0x3E0, 0x130004),
        ("loader3", 0x4C, 0x130000),
        ("program", 0, 0x6D2CD0),
    ):
        dest = stock.arm_pc_literal(parts[name], pc)
        check(dest == expected, "stock startup branch destination")
        jumps.append(dict(part=name, offset=pc, destination=dest))
    for row in index:
        row["host_descriptor_offset"] = upd.TABLE + row["index"] * upd.ENTRY.size
        row["descriptor_consumer"] = "program+0x461974"
        if row["index"] >= 4:
            delta = row["p14"] - origin
            check(delta % 512 == 0, "unaligned storage coordinate")
            row.update(storage_address=0x40000000 + delta, storage_sector=delta // 512)
            if row["name"] not in exclude and row["size"]:
                check(row["size"] % 512 == 0, "partial block in updater sector loop")
                row["sector_consumer"] = dict(
                    part="program", offset=0x28D538, first=delta // 512, count=row["size"] // 512
                )

    # Cross-check the operands supplying sources, independently of the UPD SHA checks.
    sites = {
        10: ("program", 0x254AEA),
        15: ("program", 0x489DDC),
        16: ("program", 0x489DE2),
        17: ("program", 0x46DB1E),
        18: ("postboot3", 0x24C112),
        19: ("program", 0x28D89A),
        20: ("postboot1", 0xE2BB4),
        21: ("program", 0x46DB44),
        22: ("postboot3", 0x24C4CC),
        23: ("postboot3", 0x24C542),
        25: ("program", 0x46DB8C),
        26: ("program", 0x583CA4),
        27: ("program", 0x1669FE),
        28: ("program", 0x166A10),
        29: ("program", 0x166A20),
        30: ("program", 0x166A40),
        31: ("program", 0x166A6C),
        32: ("program", 0x39260E),
        34: ("program", 0x39261E),
        36: ("program", 0x28D6E2),
        37: ("program", 0x28D804),
        40: ("postboot3", 0x1602A),
        41: ("postboot3", 0x16028),
        42: ("postboot3", 0x16024),
        43: ("postboot3", 0x16022),
        44: ("program", 0x4DF654),
        45: ("program", 0x4DF664),
        46: ("program", 0x4DF682),
        47: ("program", 0x4DF698),
        48: ("program", 0x4DF6BC),
        49: ("program", 0x4DF6E8),
        50: ("program", 0x431376),
        51: ("program", 0x431386),
        52: ("program", 0x431394),
    }
    for i, (name, site) in sites.items():
        pool, value = literal(parts[name], site)
        check(value == index[i]["storage_address"], f"storage source mismatch in {name} at {site:#x}")
        index[i]["source_operand"] = [name, site, pool]
    for site in (0x80F0, 0x81E4):
        check(literal(parts["postboot5"], site)[1] == index[25]["storage_address"], "wireless object source")
    for i in (33, 35):
        row, first = index[i], index[i - 1]
        check(
            row["storage_address"] == first["storage_address"] + first["size"] and row["size"] == first["size"],
            "paired APU extent",
        )
        row["source_with_preceding_partition"] = first["source_operand"]

    pair_base = literal(pr, 0x163F4A)[1] - PROGRAM
    handles = []
    for j, i in enumerate((11, 12, 13, 14, 17, 19, 20, 21, 22, 23, 24, 25)):
        a = pair_base + 8 * j
        src, length = w(pr, a), w(pr, a + 4)
        check(src == index[i]["storage_address"] and length >= index[i]["size"], "object handle extent")
        handles.append(dict(part=index[i]["name"], slot=j, table_offset=a, address=src, host_capacity=length))
        index[i]["handle_slot"] = j
    overlays = []
    ov = literal(pr, 0x1C19BC)[1] - PROGRAM
    for j, name in enumerate(stock.POSTBOOT):
        rec = index[5 + j]
        src, dst, header, cap = struct.unpack_from("<4I", pr, ov + 16 * j)
        check(src == rec["storage_address"] and cap == rec["size"] and dst == header, "overlay binding")
        desc = stock.load_header(parts[name], dst)
        overlays.append(
            dict(part=name, table_offset=ov + 16 * j, source=src, destination=dst, size=cap, header=desc)
        )
    sound_base = literal(pr, 0x19A9A0)[1] - PROGRAM
    count = h(pr, 0x19A99C) & 255
    check(count == 27 and all(w(pr, sound_base + 32 * i) == i for i in range(count)), "sound ID table")
    # Loader2 supplies the SRAM byte from the result of its own Thumb state classification.
    loader = parts["loader2"]
    check(
        w(loader, 0x1A9C) == 0x70029CF4 and (w(loader, 0x191C), w(loader, 0x1920)) == (0xE59F1178, 0xE5C10000),
        "wake flag writer",
    )
    host["loader2"] = {
        "flag_value": code_window(loader, 0x70029D00, 0x1DDC, 0x1E12),
        "flag_return": code_window(loader, 0x70029D00, 0x1EB8, 0x1EC2),
        "flag_store": code_window(loader, 0x70029D00, 0x1918, 0x1928, False),
        "flag_read": code_window(loader, 0x70029D00, 0x1950, 0x1964, False),
    }
    ipu_sources = {
        index[i]["name"]: {
            name: parts[name].count(struct.pack("<I", index[i]["storage_address"])) for name in HOST
        }
        for i in (38, 39)
    }
    return dict(
        disassembly=host,
        logical_origin_p14=origin,
        storage_base=0x40000000,
        sector_bytes=512,
        object_handles=handles,
        overlays=overlays,
        sector_loop_excluded_names=exclude,
        startup_jumps=jumps,
        beep_table=dict(part="program", offset=sound_base, count=count, stride=32),
        ipu_source_word_hits=ipu_sources,
        dedicated_ipu_load=None,
    )


def stub_report(parts, host):
    result = {}
    for name in STUBS:
        data = parts[name]
        row = dict(size=len(data), zero_bytes=data.count(b"\0"), ff_bytes=data.count(b"\xff"))
        if name == "storage":
            check(not data, "storage anchor has data")
            row["format"] = "zero_length_anchor"
        elif name.startswith("postboot"):
            overlay = next(r for r in host["overlays"] if r["part"] == name)
            header = overlay["header"]
            check(
                header["paired_span_bytes"] == 0 and header["words"][0] == header["words"][1],
                "stub LOAD copy or zero range nonempty",
            )
            uniform(data, 28, len(data), 255)
            row.update(format="empty_LOAD", header=header, ff_tail=[28, len(data)])
        else:
            value = 255 if name in ("fileinfo", "menu_save") else 0
            uniform(data, 0, len(data), value)
            row.update(format="uniform_template", fill=value)
            if name == "wifi_info":
                program, post = parts["program"], parts["postboot5"]
                table = literal(program, 0x4578F4)[1] - PROGRAM
                for i in range(256):
                    crc = i
                    for _ in range(8):
                        crc = (crc >> 1) ^ (0xEDB88320 if crc & 1 else 0)
                    check(w(program, table + 4 * i) == crc, "wireless CRC32 lookup table")
                check(
                    literal(post, 0x80FE)[1] == literal(post, 0x81CC)[1] == len(data) - 4,
                    "wireless CRC32 extent",
                )
                stored, computed = w(data, 0), zlib.crc32(data[4:])
                row.update(
                    crc32_range=[4, len(data)],
                    stored_crc32=stored,
                    computed_crc32=computed,
                    runtime_crc_matches=stored == computed,
                    program_crc_table=table,
                )
        result[name] = row
    return result


def analyze(parts, index, target):
    host = host_report(parts, index)
    lens_fpga = fpga(parts["lns_fpga"])
    lens_fpga["host_driver"] = lens_driver(parts["program"], index[36]["storage_address"], lens_fpga["declared_length"])
    coverage = dict(
        descriptors_verified=len(index),
        plaintext_hashes_verified=target["plaintext_sha256_verified"],
        nonempty_storage_partitions=sum("sector_consumer" in row for row in index),
        requested_partition_count=len(STUBS) + len(ASSETS),
        persistent_and_stub_count=len(STUBS),
        dedicated_ipu_runtime_loader="unresolved",
        avchd_business_caller="unresolved",
        camset_to_internal_field_mapping="unresolved",
        device_execution="not_run",
    )
    return dict(
        target=target,
        coverage=coverage,
        partitions=index,
        host=host,
        stubs=stub_report(parts, host),
        music=music(parts["music"], parts["postboot3"], index[18]["storage_address"], parts["program"]),
        osdover=languages(parts["osdover"], parts["postboot1"]),
        osddata=osddata(parts["osddata"], parts["postboot1"]),
        koutei_kao=dyc(parts["koutei_kao"]),
        lns_fpga=lens_fpga,
        lens_directory=retail_lens_directory(parts["program"], parts["usbcharge"], index[37]),
        dram_sleep=sleep_code(parts["dram_sleep"]),
        rootfs=rootfs_evidence(parts),
    )


def inspect(firmware=None, key_file=stock.DEFAULT_KEY_FILE):
    return analyze(*read_stock(firmware or stock.default_firmware(), key_file))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("firmware", type=Path, nargs="?")
    source.add_argument("--lens-directory", type=Path, help="read a standalone lens directory and its payloads")
    parser.add_argument("--key-file", type=Path, default=stock.DEFAULT_KEY_FILE)
    args = parser.parse_args()
    try:
        if args.lens_directory is None:
            report = inspect(args.firmware, args.key_file)
        else:
            with args.lens_directory.open("rb") as stream:
                report = parse_lens_directory(stream.read(LENS_STORAGE_SIZE))
    except (ValueError, OSError, BadZipFile, EOFError) as exc:
        parser.exit(1, f"{exc}\n")
    json.dump(report, sys.stdout, ensure_ascii=False, separators=(",", ":"))
    print()


if __name__ == "__main__":
    main()
