"""Inspect a DC-S1 UPD container offline. Keyed inspection also requires Node.js."""

import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import re
import struct
import subprocess
from zipfile import BadZipFile, ZipFile
from lzma import LZMAError
import zlib


BASE = 0x200
TABLE = 0x2EC
ENTRY = struct.Struct("<12s4I32s16s16x")
KEY_FIELD = re.compile(rb"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])")


class ContainerError(ValueError):
    pass


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_key(path):
    fields = KEY_FIELD.findall(path.read_bytes())
    if len(fields) != 1:
        raise ValueError("key file must contain exactly one 32-digit hexadecimal field")
    return bytes.fromhex(fields[0].decode("ascii"))


# MC892 uses the first five rounds of the AES-128 schedule, with no MixColumns
# in round five. The stdin protocol is key[16], then (sizeLE, IV, ciphertext)
# for each segment. The private stdout pipe carries exactly size plaintext bytes.
_NODE = r"""
const fs = require('node:fs');
function read(buffer, allowEOF = false) {
    for (let pos = 0; pos < buffer.length;) {
        const n = fs.readSync(0, buffer, pos, buffer.length - pos, null);
        if (!n && allowEOF && !pos) return false;
        if (!n) throw Error('truncated frame');
        pos += n;
    }
    return true;
}

const sub = Buffer.from(
    '637c777bf26b6fc53001672bfed7ab76ca82c97dfa5947f0add4a2af9ca472c0' +
    'b7fd9326363ff7cc34a5e5f171d8311504c723c31896059a071280e2eb27b275' +
    '09832c1a1b6e5aa0523bd6b329e32f8453d100ed20fcb15b6acbbe394a4c58cf' +
    'd0efaafb434d338545f9027f503c9fa851a3408f929d38f5bcb6da2110fff3d2' +
    'cd0c13ec5f974417c4a77e3d645d197360814fdc222a908846eeb814de5e0bdb' +
    'e0323a0a4906245cc2d3ac629195e479e7c8376d8dd54ea96c56f4ea657aae08' +
    'ba78252e1ca6b4c6e8dd741f4bbd8b8a703eb5664803f60e613557b986c11d9e' +
    'e1f8981169d98e949b1e87e9ce5528df8ca1890dbfe6426841992d0fb054bb16', 'hex');
const inv = new Uint8Array(256);
const mix = new Uint32Array(256);
const xtime = x => ((x << 1) ^ (x & 128 ? 0x11b : 0)) & 255;
for (let x = 0; x < 256; ++x) {
    inv[sub[x]] = x;
    const x2 = xtime(x), x4 = xtime(x2), x8 = xtime(x4);
    mix[x] = ((x8 ^ x4 ^ x2) << 24) | ((x8 ^ x) << 16)
           | ((x8 ^ x4 ^ x) << 8) | (x8 ^ x2 ^ x);
}
const ror = (x, n) => (x >>> n) | (x << (32 - n));
const t0 = Uint32Array.from(inv, x => mix[x]);
const t1 = t0.map(x => ror(x, 8)), t2 = t0.map(x => ror(x, 16)), t3 = t0.map(x => ror(x, 24));

const key = Buffer.alloc(16);
read(key);
const rk = new Uint32Array(24);
for (let i = 0; i < 4; ++i) rk[i] = key.readUInt32BE(4 * i);
for (let i = 4; i < 24; ++i) {
    let w = rk[i - 1];
    if (i % 4 === 0) {
        const rc = 1 << (i / 4 - 1);
        w = ((sub[w >>> 16 & 255] ^ rc) << 24) | (sub[w >>> 8 & 255] << 16)
          | (sub[w & 255] << 8) | sub[w >>> 24];
    }
    rk[i] = rk[i - 4] ^ w;
}
for (let i = 4; i < 20; ++i) {
    const w = rk[i];
    rk[i] = mix[w >>> 24] ^ ror(mix[w >>> 16 & 255], 8)
          ^ ror(mix[w >>> 8 & 255], 16) ^ ror(mix[w & 255], 24);
}

function middle(a, b, c, d) {
    return t0[a >>> 24] ^ t1[b >>> 16 & 255] ^ t2[c >>> 8 & 255] ^ t3[d & 255];
}
function last(a, b, c, d) {
    return (inv[a >>> 24] << 24) | (inv[b >>> 16 & 255] << 16)
         | (inv[c >>> 8 & 255] << 8) | inv[d & 255];
}
function decrypt(data, frame) {
    let iv0 = frame.readUInt32BE(4), iv1 = frame.readUInt32BE(8);
    let iv2 = frame.readUInt32BE(12), iv3 = frame.readUInt32BE(16);
    for (let i = 0; i < data.length; i += 16) {
        const x = data.readUInt32BE(i), y = data.readUInt32BE(i+4);
        const z = data.readUInt32BE(i+8), w = data.readUInt32BE(i+12);
        let a = x ^ rk[20], b = y ^ rk[21], c = z ^ rk[22], d = w ^ rk[23];
        for (let r = 16; r >= 4; r -= 4) {
            const na = middle(a,d,c,b) ^ rk[r], nb = middle(b,a,d,c) ^ rk[r+1];
            const nc = middle(c,b,a,d) ^ rk[r+2], nd = middle(d,c,b,a) ^ rk[r+3];
            a = na; b = nb; c = nc; d = nd;
        }
        data.writeUInt32BE((last(a,d,c,b) ^ rk[0] ^ iv0) >>> 0, i);
        data.writeUInt32BE((last(b,a,d,c) ^ rk[1] ^ iv1) >>> 0, i+4);
        data.writeUInt32BE((last(c,b,a,d) ^ rk[2] ^ iv2) >>> 0, i+8);
        data.writeUInt32BE((last(d,c,b,a) ^ rk[3] ^ iv3) >>> 0, i+12);
        iv0 = x; iv1 = y; iv2 = z; iv3 = w;
    }
}
const frame = Buffer.alloc(20);
while (read(frame, true)) {
    const data = Buffer.allocUnsafe(frame.readUInt32LE(0));
    read(data);
    decrypt(data, frame);
    for (let pos = 0; pos < data.length;)
        pos += fs.writeSync(1, data, pos, data.length - pos);
}
"""


@contextmanager
def decoder(key):
    with subprocess.Popen(["node", "-e", _NODE], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            proc.stdin.write(key)

            def decode(iv, data):
                proc.stdin.write(struct.pack("<I", len(data)) + iv)
                proc.stdin.write(data)
                proc.stdin.flush()
                plain = proc.stdout.read(len(data))
                if len(plain) != len(data):
                    raise ContainerError("AES decoder returned incomplete data")
                return plain

            yield decode
            proc.stdin.close()
            if proc.wait():
                raise ContainerError("AES decoder failed")
        finally:
            if proc.poll() is None:
                proc.kill()


def load(path):
    """Read the member once without extracting it or using its name as a path."""
    with ExitStack() as stack:
        stream = stack.enter_context(path.open("rb"))
        if path.suffix.lower() == ".zip":
            archive = stack.enter_context(ZipFile(stream))
            members = archive.infolist()
            if len(members) != 1 or members[0].is_dir():
                raise ContainerError("expected exactly one ZIP file member")
            stream = stack.enter_context(archive.open(members[0]))
            size = members[0].file_size
        else:
            size = os.fstat(stream.fileno()).st_size
        header = stream.read(BASE)
        if len(header) != BASE or header[:4] != b"UPD\0":
            raise ContainerError("invalid UPD header")
        if struct.unpack_from("<II", header, 4) != (BASE, BASE):
            raise ContainerError("invalid header size or format")
        if struct.unpack_from("<II", header, 0x38) != (BASE, size - BASE):
            raise ContainerError("invalid payload base or length")

        buf = io.BytesIO()
        buf.write(header)
        crc = 0
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            crc = zlib.crc32(chunk, crc)
            buf.write(chunk)
        if buf.tell() != size:
            raise ContainerError("truncated container")
        if crc != struct.unpack_from("<I", header, 0x40)[0]:
            raise ContainerError("outer CRC32 mismatch")
        return buf.getbuffer(), crc


def ascii_field(data, kind):
    value = bytes(data).rstrip(b"\0")
    if not re.fullmatch(rb"[!-~]+", value):
        raise ContainerError(f"invalid {kind}")
    return value.decode("ascii")


def compatible(blob):
    """Read root compatible from bounded FDT structure and strings blocks."""
    if len(blob) < 40:
        return []
    total, pos, strings = struct.unpack_from(">3I", blob, 4)
    nstrings, nstruct = struct.unpack_from(">2I", blob, 32)
    end = pos + nstruct
    if max(end, strings + nstrings) > total or total > len(blob):
        return []
    depth = 0
    while pos + 4 <= end:
        tag, = struct.unpack_from(">I", blob, pos)
        pos += 4
        if tag == 1:  # FDT_BEGIN_NODE
            terminator = blob.find(b"\0", pos, end)
            if terminator < 0:
                break
            pos = (terminator + 4) & ~3
            depth += 1
        elif tag == 2:
            depth -= 1
        elif tag == 3 and pos + 8 <= end:  # FDT_PROP
            length, name = struct.unpack_from(">2I", blob, pos)
            pos += 8
            if pos + length > end:
                break
            if depth == 1 and name + 11 <= nstrings and blob.startswith(b"compatible\0", strings + name):
                return [v.decode("ascii", "replace") for v in blob[pos:pos+length].split(b"\0") if v]
            pos += (length + 3) & ~3
        elif tag != 4:  # NOP
            break
    return []


def identify(data):
    if not data:
        return {"format": "empty"}
    if data.startswith(b"\xd0\x0d\xfe\xed"):
        return {"format": "FDT", "compatible": compatible(data)}
    if data.startswith(b"hsqs") and len(data) >= 32:
        major, minor = struct.unpack_from("<HH", data, 28)
        return {"format": f"SquashFS {major}.{minor}"}
    if data[0x24:0x28] == b"\x18\x28\x6f\x01":
        result = {"format": "ARM zImage"}
        gzip_pos = data.find(b"\x1f\x8b\x08")
        if gzip_pos >= 0:
            try:
                kernel = zlib.decompressobj(31).decompress(data[gzip_pos:], 32 << 20)
                version = re.search(rb"Linux version ([!-~]+)", kernel)
                if version:
                    result["linux_version"] = version[1].decode("ascii")
            except zlib.error:
                pass
        return result
    result = {"format": "unknown"}
    for magic in (b"LOAD", b"FDL Font\0", b"CDNN"):
        if data.startswith(magic):
            result["format"] = magic.rstrip(b"\0").decode()
            break
    else:
        if data.count(0) == len(data):
            result["format"] = "all_zero"
    hints = [name for name in ("ThreadX", "FreeRTOS") if name.encode() in data]
    if hints:
        result["hints"] = hints
    return result


def inspect(path, key, summary_only=False):
    data, crc = load(path)
    if len(data) < TABLE or data[:0x40] != data[0x2A0:0x2E0]:
        raise ContainerError("duplicate UPD header mismatch")
    if bytes(data[BASE:BASE+10]) != b"panasonic\0":
        raise ContainerError("invalid panasonic marker")
    model = ascii_field(data[12:28], "container ID")
    version, = struct.unpack_from("<H", data, 0x1C)
    digits = f"{version:04x}"
    if not digits.isdecimal():
        raise ContainerError("invalid BCD version")
    digest = data[0x220:0x260]
    first, total, count = struct.unpack_from("<III", data, 0x2E0)
    if (not count or TABLE + count * ENTRY.size > BASE + first
            or BASE + first + total != len(data)):
        raise ContainerError("invalid component descriptor bounds")

    entries = []
    ivs = []
    cursor = first
    for i in range(count):
        name, offset, size, flash, flag, expected, iv = ENTRY.unpack_from(data, TABLE + i * ENTRY.size)
        if offset != cursor or offset + size > first + total:
            raise ContainerError(f"entry {i}: noncontiguous or out of bounds")
        if flag not in (2, 3) or (flag == 3 and size % 16):
            raise ContainerError(f"entry {i}: invalid flag or CBC length")
        entries.append(dict(name=ascii_field(name, "component name"), offset=offset, size=size,
                            flash_addr=flash, flag=flag, sha256=expected.hex(), iv_nonzero=any(iv)))
        ivs.append(iv)
        cursor += size
    if cursor != first + total:
        raise ContainerError("entries do not cover the component area")

    verified = 0
    with ExitStack() as stack:
        decode = None
        for i, (entry, iv) in enumerate(zip(entries, ivs)):
            start = BASE + entry["offset"]
            part = data[start:start + entry["size"]]
            if entry["flag"] == 3:
                if key is None:
                    entry["status"] = "SKIPPED_NO_KEY"
                    continue
                if decode is None:
                    decode = stack.enter_context(decoder(key))
                plain = decode(iv, part)
            else:
                plain = part
            if sha256(plain) != entry["sha256"]:
                raise ContainerError(f"entry {i}: SHA-256 mismatch")
            entry["status"] = "OFFLINE_VERIFIED"
            if not summary_only:
                entry.update(identify(bytes(plain)))
            verified += 1

    report = dict(status="OFFLINE_VERIFIED" if verified == count else "PARTIALLY_VERIFIED",
                  container_id=model, version=f"{int(digits[:2])}.{digits[2]}.{digits[3]}",
                  header_size=BASE, header_format=BASE, headers_match=True, vendor="panasonic",
                  size=len(data), sha256=sha256(data), payload_base=BASE, payload_length=len(data)-BASE,
                  outer_crc32=f"{crc:08x}", digest_region={"sha256": sha256(digest), "nonzero": any(digest)},
                  first_offset=first, component_length=total, verified_entries=verified,
                  skipped_entries=count-verified, total_entries=count)
    if not summary_only:
        report["entries"] = entries
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path)
    parser.add_argument("--key-file", type=Path, help="file with one hexadecimal AES-128 key")
    parser.add_argument("--summary-only", action="store_true", help="omit per-component output")
    args = parser.parse_args()
    if args.firmware.suffix.lower() not in {".bin", ".zip"}:
        parser.error("expected a .zip or .bin firmware file")
    try:
        try:
            key = read_key(args.key_file) if args.key_file is not None else None
        except ValueError as exc:
            parser.error(str(exc))
        report = inspect(args.firmware, key, args.summary_only)
    except (ContainerError, OSError, BadZipFile, EOFError, RuntimeError, LZMAError, zlib.error) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    main()
