"""Inspect MC892 V2.40 Linux, IPC and USB evidence without extracting to disk."""

import argparse
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import re
import struct
import sys
import json
from xml.etree import ElementTree
from zipfile import BadZipFile
import zlib

import inspect_container as upd


ROOT = Path(__file__).resolve().parents[2]
LOCAL_ZIP = ROOT / "firmware/S1___V24.zip"
FALLBACK_ZIP = Path("/home/user/github-project/lumix/s1/lumix-s1/firmware/S1___V24.zip")
PARTS = ("program", "postboot5", "dtb", "zimage", "rootfs1", "rootfs2")
ROOTFS = ("rootfs1", "rootfs2")
DRIVER_FAMILIES = {
    "pl011_8250": r"(?:amba_pl011|pl011|serial8250|uart8250|8250|early_serial8250)(?:_|$)",
    "slip_ppp": r"(?:slip|slhc|slcan|ppp|pppoe|pppox|pppol2tp|bsd_comp)(?:_|$)",
    "virtio": r"(?:virtio|virtnet)(?:_|$)",
    "ethernet_nic": (r"(?:smc91\w*|smsc911\w*|lan911\w*|e1000\w*|e100|igb|8139too|"
                     r"rtl8139|r8169|ne2k\w*|pcnet32|stmmac|dwmac|dm9000|bcmgenet|"
                     r"fec|tulip|xilinx_emaclite|macb|gem|tg3|bnx2\w*|r6040|atl1\w*|"
                     r"forcedeth|sky2|xen_netfront)(?:_|$)"),
    "usb_host_nic": (r"(?:usbnet|asix|ax88179_178a|pegasus|cdc_ether|cdc_ncm|cdc_mbim|"
                     r"rndis_host|smsc75xx|smsc95xx|r8152|rtl8150)(?:_|$)"),
    "usb_ecm_ncm_rndis": (r"(?:ecm|ncm|rndis|g_ether|g_ncm|g_cdc|g_multi|"
                          r"gether|usb_f_ecm|usb_f_ncm|usb_f_rndis|usb_f_eem|u_ether)(?:_|$)"),
    "pcie_wifi": r"(?:ath9k|ath10k_pci|iwlwifi|iwl_pcie|brcmf_pcie|dhd|mwifiex_pcie)(?:_|$)",
}
NO_FRAGMENT = 0xffffffff
META_SIZE = 8192
MAX_BYTES = 128 << 20  # In-memory file/image ceiling for this camera inspector.
KINDS = ("", "dir", "file", "symlink", "block", "char", "fifo", "socket")


class FormatError(ValueError):
    """A truncated, inconsistent or unsupported on-disk representation."""


def default_firmware():
    return LOCAL_ZIP if LOCAL_ZIP.is_file() else FALLBACK_ZIP


def read_segments(path, key_file, names=PARTS):
    """Verify selected plaintext segments against the hashes in the MC892 UPD table."""
    wanted = set(names)
    if not wanted or wanted.difference(PARTS):
        raise ValueError("expected MC892 Linux/USB segment names")
    path = Path(path)
    if path in (Path("firmware/S1___V24.zip"), LOCAL_ZIP) and not path.is_file():
        path = default_firmware()
    image, _ = upd.load(path)
    if (len(image) < upd.TABLE or image[:0x40] != image[0x2a0:0x2e0]
            or image[upd.BASE:upd.BASE + 10] != b"panasonic\0"
            or upd.ascii_field(image[12:28], "model") != "MC892"
            or struct.unpack_from("<H", image, 0x1c)[0] != 0x0240):
        raise FormatError("expected MC892 V2.40 UPD headers")
    first, length, count = struct.unpack_from("<III", image, 0x2e0)
    if (not count or upd.TABLE + count * upd.ENTRY.size > upd.BASE + first
            or upd.BASE + first + length != len(image)):
        raise FormatError("invalid UPD component table")
    selected = {}
    cursor = first
    for index in range(count):
        raw_name, start, size, _, flag, digest, iv = upd.ENTRY.unpack_from(
            image, upd.TABLE + index * upd.ENTRY.size)
        name = upd.ascii_field(raw_name, "component name")
        if (start != cursor or start + size > first + length or flag not in (2, 3)
                or (flag == 3 and size % 16)):
            raise FormatError("invalid component range or encoding")
        cursor += size
        if name in wanted:
            if name in selected:
                raise FormatError("duplicate component")
            selected[name] = (upd.BASE + start, size, flag, digest, iv)
    if cursor != first + length or selected.keys() != wanted:
        raise FormatError("incomplete component coverage")
    result = {}
    with upd.decoder(upd.read_key(Path(key_file))) as decode:
        for name, (start, size, flag, digest, iv) in selected.items():
            data = image[start:start + size]
            plain = decode(iv, data) if flag == 3 else bytes(data)
            if upd.sha256(plain) != digest.hex():
                raise FormatError(f"{name}: component SHA-256 mismatch")
            result[name] = plain
    return result


def region(data, start, size):
    if start < 0 or size < 0 or start + size > len(data):
        raise FormatError("field outside input")
    return data[start:start + size]


def inflate(data, limit, *, gzip=False, padding=False):
    stream = zlib.decompressobj(31 if gzip else 15)
    try:
        plain = stream.decompress(data, limit + 1)
    except zlib.error as error:
        raise FormatError("invalid deflate data") from error
    if len(plain) > limit or not stream.eof:
        raise FormatError("truncated or oversized deflate stream")
    if stream.unused_data and (not padding or any(stream.unused_data)):
        raise FormatError("unexpected bytes after deflate stream")
    return plain


def lzo1x(data, limit):
    """Decode one SquashFS LZO1X (v0) block, bounding both input and output."""
    pos = 0
    out = bytearray()

    def byte():
        nonlocal pos
        if pos >= len(data):
            raise FormatError("truncated LZO block")
        value = data[pos]
        pos += 1
        return value

    def length(token, mask):
        count = token & mask
        if count:
            return count
        count = mask
        while True:
            part = byte()
            if part:
                return count + part
            count += 255
            if count > limit:
                raise FormatError("oversized LZO length")

    def literals(count):
        nonlocal pos
        if pos + count > len(data) or len(out) + count > limit:
            raise FormatError("invalid LZO literals")
        out.extend(data[pos:pos + count])
        pos += count

    state = 0
    token = byte()
    if token > 17:
        literals(token - 17)
        state = min(4, token - 17)
        token = byte()
    while True:
        if token < 16 and state == 0:
            literals(3 + length(token, 15))
            state = 4
        else:
            if token < 16:
                count = 3 if state == 4 else 2
                base = 2049 if state == 4 else 1
                distance = base + (token >> 2) + (byte() << 2)
                tail = token & 3
            elif token < 64:
                far = token < 32
                count = 2 + length(token, 7 if far else 31)
                pair = byte() | (byte() << 8)
                distance = pair >> 2
                if far:
                    distance += (token & 8) << 11
                    if distance == 0:
                        if count != 3 or pos != len(data):
                            raise FormatError("invalid LZO terminator")
                        return bytes(out)
                    distance += 16384
                else:
                    distance += 1
                tail = pair & 3
            else:
                count = 1 + (token >> 5)
                distance = 1 + ((token >> 2) & 7) + (byte() << 3)
                tail = token & 3
            if distance > len(out) or len(out) + count > limit:
                raise FormatError("invalid LZO back-reference")
            start = len(out) - distance
            pattern = out[start:start + min(distance, count)]
            if count > distance:
                pattern = (pattern * ((count + distance - 1) // distance))[:count]
            out.extend(pattern)
            literals(tail)
            state = tail
        token = byte()


@dataclass
class Inode:
    number: int
    kind: str
    mode: int
    size: int = 0
    start: int = 0
    offset: int = 0
    fragment: int = NO_FRAGMENT
    blocks: tuple = ()
    target: str = ""
    device: int = 0


class _Cursor:
    """A logical position in a sequence of possibly compressed metadata blocks."""

    def __init__(self, fs, block, offset, end):
        self.fs, self.block, self.offset, self.end = fs, block, offset, end

    def read(self, count):
        out = bytearray()
        while len(out) < count:
            data, next_block = self.fs._metadata(self.block, self.end)
            if self.offset >= len(data):
                raise FormatError("metadata reference outside decoded block")
            n = min(count - len(out), len(data) - self.offset)
            out.extend(data[self.offset:self.offset + n])
            self.offset += n
            if self.offset == len(data):
                self.block, self.offset = next_block, 0
        return bytes(out)

    def fields(self, fmt):
        return struct.unpack(fmt, self.read(struct.calcsize(fmt)))


class SquashFS:
    """In-memory little-endian SquashFS 4.0 reader for zlib and LZO1X images."""

    def __init__(self, data):
        self.wrapper = "gzip" if data[:3] == b"\x1f\x8b\x08" else "raw"
        if self.wrapper == "gzip":
            data = inflate(data, MAX_BYTES, gzip=True, padding=True)
        (magic, self.inode_count, _, self.block_size, self.fragment_count, self.compression,
         block_log, self.flags, _, major, minor, root_ref, self.bytes_used, id_table,
         xattr_table, self.inode_table, self.dir_table, self.frag_table,
         export_table) = struct.unpack("<5I6H8Q", region(data, 0, 96))
        if magic != 0x73717368 or (major, minor) != (4, 0):
            raise FormatError("expected little-endian SquashFS 4.0")
        if self.compression not in (1, 3):
            raise FormatError(f"unsupported SquashFS compressor {self.compression}")
        if (not 12 <= block_log <= 20 or self.block_size != 1 << block_log
                or not self.inode_count or not 96 <= self.inode_table < self.dir_table
                or not self.dir_table <= self.bytes_used <= len(data)):
            raise FormatError("invalid SquashFS geometry")
        self.image = memoryview(data)[:self.bytes_used]
        self._meta_cache = {}
        self._fragments = {}
        self._inodes = {}
        self._refs = {}
        self._dir_end = min(p for p in (self.frag_table, export_table, id_table,
                                        xattr_table, self.bytes_used) if p >= self.dir_table)
        if self.fragment_count:
            pages = (self.fragment_count + 511) // 512
            pointers = region(self.image, self.frag_table, pages * 8)
            self._frag_pages = tuple(p for p, in struct.iter_unpack("<Q", pointers))
            if (min(self._frag_pages) < self.dir_table or max(self._frag_pages) >= self.frag_table
                    or sorted(set(self._frag_pages)) != list(self._frag_pages)):
                raise FormatError("invalid fragment index")
            self._dir_end = min(self._dir_end, self._frag_pages[0])
        self.entries = self._walk(root_ref)
        self.export_checked = bool(self.flags & 0x80)
        if self.export_checked:
            # The export table indexes inode references by (inode number - 1).
            for first in range(0, self.inode_count, META_SIZE // 8):
                slot = export_table + (first // (META_SIZE // 8)) * 8
                page, = struct.unpack("<Q", region(self.image, slot, 8))
                if not self.dir_table <= page < export_table:
                    raise FormatError("invalid inode export index")
                cur = _Cursor(self, page, 0, export_table)
                count = min(META_SIZE // 8, self.inode_count - first)
                refs = cur.fields(f"<{count}Q")
                if any(self._refs[first + i + 1] != ref for i, ref in enumerate(refs)):
                    raise FormatError("inode export table disagrees with directory traversal")

    def _decode(self, data, limit):
        return inflate(data, limit) if self.compression == 1 else lzo1x(data, limit)

    def _metadata(self, block, end):
        if block not in self._meta_cache:
            header, = struct.unpack("<H", region(self.image, block, 2))
            size = header & 0x7fff
            if not 0 < size <= META_SIZE or block + 2 + size > end:
                raise FormatError("invalid metadata block length")
            stored = region(self.image, block + 2, size)
            plain = bytes(stored) if header & 0x8000 else self._decode(stored, META_SIZE)
            if not plain:
                raise FormatError("empty metadata block")
            self._meta_cache[block] = (plain, block + 2 + size)
        plain, after = self._meta_cache[block]
        if after > end:
            raise FormatError("metadata block crosses table boundary")
        return plain, after

    def _inode(self, ref):
        if ref in self._inodes:
            return self._inodes[ref]
        cur = _Cursor(self, self.inode_table + (ref >> 16), ref & 0xffff, self.dir_table)
        typ, mode, _, _, _, number = cur.fields("<4H2I")
        if not 1 <= typ <= 14 or not 1 <= number <= self.inode_count or number in self._refs:
            raise FormatError("invalid or conflicting inode")
        node = Inode(number, KINDS[(typ - 1) % 7 + 1], mode)
        if typ == 1:
            node.start, _, node.size, node.offset, _ = cur.fields("<IIHHI")
        elif typ == 8:
            _, node.size, node.start, _, _, node.offset, _ = cur.fields("<4I2HI")
        elif node.kind == "file":
            if typ == 2:
                node.start, node.fragment, node.offset, node.size = cur.fields("<4I")
            else:
                node.start, node.size, _, _, node.fragment, node.offset, _ = cur.fields("<3Q4I")
            if (node.size > MAX_BYTES
                    or (node.fragment != NO_FRAGMENT and node.fragment >= self.fragment_count)):
                raise FormatError("invalid file size or fragment index")
            blocks, tail = divmod(node.size, self.block_size)
            if tail and node.fragment == NO_FRAGMENT:
                blocks += 1
            node.blocks = cur.fields(f"<{blocks}I")
        elif node.kind == "symlink":
            _, node.size = cur.fields("<2I")
            if node.size > META_SIZE:
                raise FormatError("oversized symlink")
            node.target = cur.read(node.size).decode("utf-8", "surrogateescape")
        elif node.kind in ("block", "char"):
            _, node.device = cur.fields("<II")
        self._inodes[ref] = node
        self._refs[number] = ref
        return node

    def _children(self, node):
        if not 3 <= node.size <= MAX_BYTES:
            raise FormatError("invalid directory size")
        cur = _Cursor(self, self.dir_table + node.start, node.offset, self._dir_end)
        data = cur.read(node.size - 3)  # '.' and '..' are implicit.
        pos = 0
        while pos < len(data):
            count, group_block, first_ino = struct.unpack("<III", region(data, pos, 12))
            pos += 12
            if count >= 256:
                raise FormatError("oversized directory group")
            for _ in range(count + 1):
                off, delta, typ, last = struct.unpack("<HhHH", region(data, pos, 8))
                name = region(data, pos + 8, last + 1)
                pos += 9 + last
                if (last >= 256 or b"/" in name or b"\0" in name
                        or name in (b".", b"..") or not 1 <= typ <= 7):
                    raise FormatError("invalid directory entry")
                child = self._inode((group_block << 16) | off)
                if child.number != first_ino + delta or child.kind != KINDS[typ]:
                    raise FormatError("directory/inode mismatch")
                yield name.decode("utf-8", "surrogateescape"), child

    def _walk(self, root_ref):
        root = self._inode(root_ref)
        if root.kind != "dir":
            raise FormatError("root is not a directory")
        entries = {"/": root}
        visited = {root.number}
        todo = ["/"]
        while todo:
            parent = todo.pop()
            for name, child in self._children(entries[parent]):
                path = parent.rstrip("/") + "/" + name
                if path in entries:
                    raise FormatError("duplicate directory entry")
                entries[path] = child
                if child.kind == "dir":
                    if child.number in visited:
                        raise FormatError("directory loop or alias")
                    visited.add(child.number)
                    todo.append(path)
        if len(self._refs) != self.inode_count:
            raise FormatError("reachable inode count differs from superblock")
        return dict(sorted(entries.items()))

    def _data_block(self, start, descriptor):
        size = descriptor & 0xffffff
        if (descriptor >> 25 or not 0 < size <= self.block_size
                or start < 96 or start + size > self.inode_table):
            raise FormatError("invalid data block")
        data = region(self.image, start, size)
        return bytes(data) if descriptor & (1 << 24) else self._decode(data, self.block_size)

    def _fragment(self, index):
        if index not in self._fragments:
            page, slot = divmod(index, 512)
            cur = _Cursor(self, self._frag_pages[page], slot * 16, self.frag_table)
            start, desc, _ = cur.fields("<QII")
            self._fragments[index] = self._data_block(start, desc)
        return self._fragments[index]

    def read_file(self, path):
        """Read a regular file by its image path. Symlinks are listed verbatim."""
        path = "/" + path.lstrip("/")
        if path not in self.entries:
            raise FileNotFoundError(f"missing image path: {path}")
        node = self.entries[path]
        if node.kind != "file":
            raise ValueError(f"{path}: expected a regular file, found {node.kind}")
        out = bytearray()
        start = node.start
        for desc in node.blocks:
            expected = min(self.block_size, node.size - len(out))
            data = self._data_block(start, desc) if desc else bytes(expected)
            if len(data) != expected:
                raise FormatError("incorrect decoded data block length")
            out.extend(data)
            start += desc & 0xffffff
        tail = node.size - len(out)
        if tail:
            out.extend(region(self._fragment(node.fragment), node.offset, tail))
        return bytes(out)

    def listing(self):
        rows = []
        for path, node in self.entries.items():
            row = dict(path=path, inode=node.number, kind=node.kind, mode=f"{node.mode:04o}")
            if node.kind == "file":
                row["size"] = node.size
            elif node.kind == "symlink":
                row["target"] = node.target
            elif node.kind in ("block", "char"):
                dev = node.device
                row["major"] = (dev >> 8) & 0xfff
                row["minor"] = (dev & 0xff) | ((dev >> 12) & 0xfff00)
            rows.append(row)
        return rows


def _cstring(table, offset):
    end = table.find(b"\0", offset)
    if not 0 <= offset <= end:
        raise FormatError("invalid ELF string reference")
    return table[offset:end].decode("utf-8", "replace")


def elf_metadata(data):
    """Read ELF32 LE section headers, PT_INTERP, DT_NEEDED and dynamic symbols."""
    (ident, typ, machine, version, _, phoff, shoff, flags, ehsize, phsize,
     phnum, shsize, shnum, shstrings) = struct.unpack("<16sHH5I6H", region(data, 0, 52))
    if (ident[:7] != b"\x7fELF\x01\x01\x01" or version != 1 or ehsize != 52
            or not shnum or not 0 < shstrings < shnum or shsize < 40
            or (phnum and phsize < 32)):
        raise FormatError("expected sectioned ELF32 little-endian")
    region(data, shoff, shnum * shsize)
    headers = [struct.unpack_from("<10I", data, shoff + i * shsize) for i in range(shnum)]

    def string_table(index):
        if index >= shnum or headers[index][1] != 3:
            raise FormatError("invalid ELF string table link")
        h = headers[index]
        return region(data, h[4], h[5])

    names = string_table(shstrings)
    sections, needed, symbols = [], [], []
    for name, kind, sflags, address, off, size, link, _, _, stride in headers:
        secname = _cstring(names, name)
        if kind != 8:  # SHT_NOBITS has no file representation.
            region(data, off, size)
        sections.append(dict(name=secname, type=kind, offset=off, address=address,
                             size=size, flags=sflags))
        if kind not in (6, 11):
            continue
        if stride < (8 if kind == 6 else 16) or size % stride:
            raise FormatError("invalid ELF dynamic entry stride")
        strings = string_table(link)
        for pos in range(off, off + size, stride):
            if kind == 6:
                tag, value = struct.unpack_from("<II", data, pos)
                if tag == 0:
                    break
                if tag == 1:
                    needed.append(_cstring(strings, value))
            else:
                key, _, _, info, _, section = struct.unpack_from("<IIIBBH", data, pos)
                if key:
                    symbols.append(dict(name=_cstring(strings, key), defined=section != 0,
                                        type=info & 15, binding=info >> 4))
    region(data, phoff, phnum * phsize)
    interpreter = None
    for i in range(phnum):
        kind, off, _, _, size, _, _, _ = struct.unpack_from("<8I", data, phoff + phsize*i)
        if kind == 3:
            interpreter = _cstring(region(data, off, size), 0)
    return dict(format="ELF32-LE", machine=machine, type=typ, flags=flags,
                interpreter=interpreter, size=len(data), sha256=upd.sha256(data),
                sections=sections, needed=needed, dynamic_symbols=symbols)


def _anchors(data, strings):
    """Offsets in this file/segment, never pointers in a running device."""
    result = {}
    for value in strings:
        offset = data.find(value.encode("ascii"))
        if offset >= 0:
            result[value] = offset
    return result


def _u32(data, offset):
    return struct.unpack("<I", region(data, offset, 4))[0]


def _elf_offset(sections, address, size=1):
    for sec in sections:
        delta = address - sec["address"]
        if (sec["flags"] & 2 and sec["type"] != 8 and 0 <= delta
                and delta + size <= sec["size"]):
            return sec["offset"] + delta
    raise FormatError("ELF reference outside a file-backed allocated section")


def _a32_immediate(word):
    value = word & 255
    rotate = ((word >> 8) & 15) * 2
    return ((value >> rotate) | (value << (32 - rotate))) & 0xffffffff


def _a32_half(data, offset, reg, high=False):
    word = _u32(data, offset)
    expected = (0xe3400000 if high else 0xe3000000) | (reg << 12)
    if word & 0xfff0f000 != expected:
        raise FormatError("unexpected ARM MOVW/MOVT argument")
    return (word >> 4 & 0xf000) | (word & 0xfff)


def _a32_target(word, address):
    if word >> 28 == 15 or word & 0x0e000000 != 0x0a000000:
        return None
    displacement = word & 0xffffff
    if displacement & 0x800000:
        displacement -= 1 << 24
    return (address + 8 + 4 * displacement) & 0xffffffff


def _arm_plt(data, info):
    """Bind this firmware's ARM PLT stubs to their actual R_ARM_JUMP_SLOT cells."""
    by_name = {sec["name"]: sec for sec in info["sections"]}
    plt = by_name[".plt"]
    rel = by_name[".rel.plt"]
    syms = by_name[".dynsym"]
    strings = by_name[".dynstr"]
    names = region(data, strings["offset"], strings["size"])
    slots = {}
    for got, r_info in struct.iter_unpack("<II", region(data, rel["offset"], rel["size"])):
        index = r_info >> 8
        if r_info & 255 != 22 or (index + 1) * 16 > syms["size"]:
            raise FormatError("unexpected ARM PLT relocation")
        slots[got] = _cstring(names, _u32(data, syms["offset"] + 16 * index))
    if plt["size"] != 20 + 12 * len(slots):
        raise FormatError("unexpected ARM PLT layout")
    result = {}
    for pos in range(20, plt["size"], 12):
        off = plt["offset"] + pos
        a, b, c = struct.unpack("<III", region(data, off, 12))
        if (a & 0xfffff000, b & 0xfffff000, c & 0xfffff000) != (
                0xe28fc000, 0xe28cc000, 0xe5bcf000):
            raise FormatError("unexpected ARM PLT stub")
        address = plt["address"] + pos
        got = (address + 8 + _a32_immediate(a) + _a32_immediate(b) + (c & 4095)) & 0xffffffff
        if got not in slots:
            raise FormatError("PLT stub does not match a relocation")
        result[address] = slots[got]
    return result


def _icc_calls(data, info, imports):
    text = next(sec for sec in info["sections"] if sec["name"] == ".text")
    targets = {addr: name for addr, name in _arm_plt(data, info).items() if name in imports}
    rows = []
    for delta in range(0, text["size"] - 3, 4):
        off = text["offset"] + delta
        word = _u32(data, off)
        name = targets.get(_a32_target(word, text["address"] + delta))
        if not name:
            continue
        row = dict(symbol=name, file_offset=off, branch="BL" if word & (1 << 24) else "B",
                   argument_status="UNKNOWN")
        arg = _u32(data, off - 4)
        if name == "CPU_Icc_Open" and arg & 0xfff0f000 == 0xe3000000:
            value = _a32_half(data, off - 4, 0)
            row.update(argument_status="DISASM_VERIFIED", argument=value, minor=value & 0x3fff)
        elif name == "CPU_Icsm_Open" and arg & 0xfffff000 == 0xe2840000:
            row.update(argument_status="DISASM_VERIFIED", handle_base="r4",
                       handle_offset=_a32_immediate(arg))
        rows.append(row)
    return rows


def _icc_library_paths(data, info, is_shared):
    sections = info["sections"]
    code = next(sec for sec in sections if sec["name"] == ".text")
    bias = code["address"] - code["offset"]
    plt = _arm_plt(data, info)

    def pc_string(load):
        word = _u32(data, load)
        if word & 0xfffff000 != 0xe59f3000 or _u32(data, load + 4) != 0xe08f3003:
            raise FormatError("unexpected ARM PC-relative path reference")
        literal = _u32(data, load + 8 + (word & 4095))
        offset = _elf_offset(sections, (bias + load + 12 + literal) & 0xffffffff)
        return _cstring(data, offset)

    def check_bl(off, name):
        word = _u32(data, off)
        if word >> 24 != 0xeb or plt.get(_a32_target(word, off + bias)) != name:
            raise FormatError("unexpected library call in ICC path construction")

    if is_shared:
        check_bl(0x990, "open")
        return dict(node=pc_string(0x980), open_offset=0x990)
    if (_a32_target(_u32(data, 0xab0), 0xab0) != 0x9f4
            or tuple(_u32(data, p) for p in (0xae4, 0xaf0, 0xaf4, 0xafc, 0xb00)) !=
            (0xe7ed3053, 0xe3530000, 0x0a000002, 0xe353000f, 0x9a000001)):
        raise FormatError("ICC channel mask or range check changed")
    for off, name in ((0xa18, "open"), (0xb34, "snprintf"), (0xb54, "open")):
        check_bl(off, name)
    return dict(control=pc_string(0xa08), control_open_offset=0xa18,
                format=pc_string(0xb20), prefix=pc_string(0xb2c), minor_mask=0x3fff,
                data_open_offset=0xb54)


def icc_channel_map(one, two):
    """Census stored ELFs, then verify named calls and path construction in V2.40."""
    api = {"CPU_Icc_Open", "CPU_Icsm_Open"}
    applications = {"nwa", "usbd", "psm", "ptpip", "link", "picm", "lvdp", "bt", "nws", "pcictrl"}
    peers = re.compile(rb"/tmp/unix_sockstream_(?:nwa|ptpip|psm_cgi|psm_picmate|psm_lvdp|nws_psm|nws_link)\x00")
    counts, elf_types, literals, providers, callers, apps = {}, {}, {}, {}, {}, {}
    members = {row["minor"]: dict(node=row["path"], major=row["major"], minor=row["minor"],
                                  owners=[], status="NO_FIXED_OWNER_OBSERVED")
               for row in one.listing() if re.fullmatch(r"/dev/icc\d+", row["path"])}
    for partition, fs in zip(ROOTFS, (one, two)):
        counts[partition] = 0
        types = Counter()
        for path, inode in fs.entries.items():
            if inode.kind != "file":
                continue
            data = fs.read_file(path)
            if not data.startswith(b"\x7fELF"):
                continue
            counts[partition] += 1
            info = elf_metadata(data)
            types[{1: "ET_REL", 2: "ET_EXEC", 3: "ET_DYN"}.get(info["type"], "OTHER")] += 1
            source = partition + ":" + path
            app = path.rsplit("/", 1)[-1] if path.startswith("/usr/pvc/bin/") else ""
            paths = sorted(set(v.decode() for v in re.findall(rb"/dev/ic(?:c|sm)[!-~]*", data)))
            if paths:
                literals[source] = paths
            names = [sym for sym in info["dynamic_symbols"] if sym["name"] in api]
            imports = sorted(sym["name"] for sym in names if not sym["defined"])
            if app in applications:
                apps[source] = dict(imports=imports, unix_path_literals=sorted(set(
                    m.group()[:-1].decode() for m in peers.finditer(data))))
            if any(sym["defined"] for sym in names):
                providers[source] = _icc_library_paths(data, info, path.endswith("/libicsm.so"))
            if imports:
                calls = _icc_calls(data, info, imports)
                callers[source] = calls
                for row in calls:
                    if "minor" in row and row["minor"] in members:
                        member = members[row["minor"]]
                        member["owners"].append(source)
                        member["status"] = "DISASM_VERIFIED"
        elf_types[partition] = dict(types)
    lib = "rootfs1:/usr/pvc/lib/libicc.so"
    if providers[lib]["control"] != members[0]["node"]:
        raise FormatError("ICC control path disagrees with the filesystem")
    members[0].update(status="DISASM_VERIFIED", owners=[lib])
    return dict(elf_counts=counts, elf_types=elf_types, literal_paths=literals, libraries=providers,
                callers=callers, applications=apps, channels=[members[i] for i in sorted(members)],
                hardware="NOT_RUN")


def _usb_interfaces(records):
    interfaces = []
    for desc in records:
        size, kind = desc[:2]
        if kind == 4:
            if size != 9:
                raise FormatError("invalid USB interface descriptor")
            interfaces.append(dict(number=desc[2], alternate=desc[3], endpoint_count=desc[4],
                                   class_triplet=desc[5:8].hex("/"), endpoints=[]))
        elif kind == 5:
            if not interfaces or size not in (7, 9) or desc[2] & 0x70 or not desc[2] & 15:
                raise FormatError("invalid USB endpoint descriptor")
            endpoints = interfaces[-1]["endpoints"]
            if any(ep["address"] == desc[2] for ep in endpoints):
                raise FormatError("duplicate endpoint in interface")
            endpoints.append(dict(address=desc[2], transfer=("control", "iso", "bulk", "interrupt")[
                desc[3] & 3], max_packet=struct.unpack_from("<H", desc, 4)[0], interval=desc[6]))
        elif kind == 0x30:
            if size != 6 or not interfaces or not interfaces[-1]["endpoints"]:
                raise FormatError("invalid SuperSpeed endpoint companion")
            interfaces[-1]["endpoints"][-1]["ss_companion"] = True
    if not interfaces or any(len(i["endpoints"]) != i["endpoint_count"] for i in interfaces):
        raise FormatError("incomplete USB interface")
    return interfaces


def _usb_records(blob, pos, end, count=None):
    records = []
    while pos < end and (count is None or len(records) < count):
        size = blob[pos]
        if size < 2 or pos + size > end:
            raise FormatError("truncated USB descriptor chain")
        records.append(blob[pos:pos + size])
        pos += size
    if count is not None and len(records) != count:
        raise FormatError("incorrect USB descriptor count")
    return records, pos


def functionfs_descriptors(data):
    """Find bounded v2 FunctionFS speed groups, including their class descriptors."""
    result = []
    for match in re.finditer(re.escape(struct.pack("<I", 3)), data):
        start = match.start()
        if start + 12 > len(data):
            continue
        length, flags = struct.unpack_from("<II", data, start + 4)
        end = start + length
        # Accept FS/HS/SS plus flags that do not add header fields.
        if (not flags & 7 or flags & ~(7 | 0x10 | 0x40 | 0x80)
                or length < 16 or end > len(data)):
            continue
        speeds = [label for bit, label in enumerate(("FS", "HS", "SS")) if flags & (1 << bit)]
        pos = start + 12
        if pos + 4 * len(speeds) > end:
            continue
        counts = struct.unpack_from(f"<{len(speeds)}I", data, pos)
        pos += 4 * len(speeds)
        groups = {}
        descriptor_lists = {}
        try:
            for speed, count in zip(speeds, counts):
                offset = pos
                records, pos = _usb_records(data, pos, end, count)
                groups[speed] = _usb_interfaces(records)
                descriptor_lists[speed] = []
                for desc in records:
                    descriptor_lists[speed].append(dict(offset=offset, length=desc[0], type=desc[1],
                                                        bytes_le=desc.hex(" ")))
                    offset += len(desc)
            if pos == end:
                result.append(dict(offset=start, length=length, flags=flags, speeds=groups,
                                   descriptors=descriptor_lists))
        except FormatError:
            continue  # Magic alone also matches ordinary integers in an ELF.
    return result


def functionfs_strings(data):
    """Read the single-string, single-language FunctionFS tables used by MC892."""
    result = []
    for match in re.finditer(re.escape(struct.pack("<I", 2)), data):
        pos = match.start()
        if pos + 19 > len(data):
            continue
        size, count, languages, langid = struct.unpack_from("<IIIH", data, pos + 4)
        if count != 1 or languages != 1 or not langid or not 19 <= size <= len(data) - pos:
            continue
        value = data[pos+18:pos+size]
        if re.fullmatch(rb"[\x20-\x7e]{1,126}\x00", value):
            result.append(dict(offset=pos, length=size, langid=langid, text=value[:-1].decode()))
    return result


def mnt_interface_evidence(data, descriptors, strings):
    """Resolve the usbd registration arguments, FunctionFS events and the local UDC reader."""
    info = elf_metadata(data)
    sections = info["sections"]
    plt = _arm_plt(data, info)
    code = next(sec for sec in sections if sec["name"] == ".text")
    bias = code["address"] - code["offset"]

    def pointer(low, high, reg):
        address = _a32_half(data, low, reg) | (_a32_half(data, high, reg, True) << 16)
        return _elf_offset(sections, address)

    def words(items):
        if any(_u32(data, pos) != value for pos, value in items):
            raise FormatError("unexpected usbd argument or record layout")

    for pos, name in ((0x8ae4, "read"), (0xa440, "memcpy"), (0xb75c, "memcpy"), (0xb7b8, "fopen"),
                      (0xb7e4, "fread"), (0xb140, "sprintf")):
        word = _u32(data, pos)
        if word >> 24 != 0xeb or plt.get(_a32_target(word, pos + bias)) != name:
            raise FormatError("usbd call disagrees with its PLT relocation")
    path_off = pointer(0xbf50, 0xbf58, 0)
    desc_off = pointer(0xbf54, 0xbf64, 1)
    string_off = pointer(0xbf5c, 0xbf68, 2)
    desc = next((r for r in descriptors if r["offset"] == desc_off), None)
    label = next((r for r in strings if r["offset"] == string_off), None)
    registration = _u32(data, 0xbf6c)
    if (registration >> 24 != 0xeb or _a32_target(registration, 0xbf6c) != 0x8d70
            or not desc or not label or label["text"] != "MNT"):
        raise FormatError("unmatched MNT FunctionFS registration")
    module, function, interface, enabled = struct.unpack("<4I", region(data, 0xdd24, 16))
    registration_names = [_cstring(data, _elf_offset(sections, ptr))
                          for ptr in (module, function, interface)]
    words(((0xa438, 0xe3a02064), (0xa43c, 0xe2860d06), (0xb0b4, 0xe5953180),
           (0xb0b8, 0xe0883203), (0xb0bc, 0xe59311a8), (0xb0c0, 0xe59391ac),
           (0xb0c8, 0xe593c1b0), (0xb0cc, 0xe5d301b4), (0xb120, 0xe58dc024)))
    table = pointer(0xb048, 0xb054, 8) + (_u32(data, 0xb0bc) & 4095)
    slot, remainder = divmod(0xdd24 - table, 16)
    if remainder or slot < 0:
        raise FormatError("invalid FunctionFS function row")

    # r6 starts at buffer+12. The event type is at r6-4 and SETUP is case (4-1).
    words(((0x8aac, 0xe3a0900c), (0x8adc, 0xe28d1010), (0x8ae0, 0xe3a02040),
           (0x8af0, 0xe737f910), (0x8af4, 0xe28d601c), (0x8b00, 0xe5563004),
           (0x8b04, 0xe2433001), (0x8b08, 0xe3530004), (0x8b0c, 0x979ff103),
           (0x8c00, 0xe286600c)))
    if _elf_offset(sections, _u32(data, 0x8b14 + 3 * 4)) != 0x8b28:
        raise FormatError("FunctionFS SETUP event branch changed")
    setup_fields = []
    # These are LDRB or LDRH with a negative immediate from r6, in wire order.
    for field, pos, template in (
            ("bmRequestType", 0x8b48, 0xe5561000), ("bRequest", 0x8b40, 0xe5560000),
            ("wValue", 0x8b4c, 0xe156e0b0), ("wIndex", 0x8b58, 0xe15600b0),
            ("wLength", 0x8b5c, 0xe15610b0)):
        word = _u32(data, pos)
        byte = template >> 24 == 0xe5
        mask = 0xfff if byte else 0xf0f
        if word & ~mask != template:
            raise FormatError("unexpected FunctionFS SETUP field access")
        displacement = word & 0xfff if byte else (word >> 4 & 0xf0) | (word & 15)
        setup_fields.append(dict(name=field, offset=12 - displacement, width=1 if byte else 2,
                                 load_offset=pos))

    # fread(buf, 1, 256, stream), after fopen(path, "r"). The 72-byte table has nine rows.
    words(((0xb750, 0xe59f110c), (0xb754, 0xe3a02048), (0xb7d8, 0xe3a01001),
           (0xb7dc, 0xe3a02c01)))
    state_table = _elf_offset(sections, _u32(data, 0xb750 + 8 + (_u32(data, 0xb750) & 4095)), 72)
    states = [dict(value=value, name=_cstring(data, _elf_offset(sections, ptr)))
              for value, ptr in struct.iter_unpack("<II", region(data, state_table, 72))]
    # idVendor and idProduct are separate runtime halfwords passed to the config formatter.
    words(((0xb0e8, 0xe3a08ff5), (0xb0f0, 0xe3a0eff6), (0xb0f4, 0xe19680b8),
           (0xb0fc, 0xe58d8000), (0xb104, 0xe196e0be), (0xb10c, 0xe58de004)))
    fmt = _cstring(data, pointer(0xb11c, 0xb130, 1))
    if any(name not in fmt for name in ("idVendor=%#04x", "idProduct=%#04x", "InterfaceName=%s")):
        raise FormatError("unexpected usbd config format")
    return dict(status="DISASM_VERIFIED", registration_call=0xbf6c, mount_path=_cstring(data, path_off),
                descriptor_offset=desc_off, strings_offset=string_off, label=label["text"],
                class_triplet=desc["speeds"]["FS"][0]["class_triplet"], flags=desc["flags"],
                descriptor_counts={speed: len(rows) for speed, rows in desc["descriptors"].items()},
                function_row=dict(offset=0xdd24, index=slot, module=registration_names[0], function=registration_names[1],
                                  interface=registration_names[2], use_ffs=enabled),
                ep0_event=dict(read_offset=0x8ae4, read_limit=64, stride=12, type_offset=8,
                               setup_type=4, setup_fields=setup_fields),
                udc_state=dict(entry_offset=0xb748, path=_cstring(data, pointer(0xb7a8, 0xb7b0, 0)),
                               mode=_cstring(data, pointer(0xb7ac, 0xb7b4, 1)), table_offset=state_table,
                               fread_limit=256, states=states),
                config=dict(format_call=0xb140, vid_field_offset=_a32_immediate(_u32(data, 0xb0e8)),
                            pid_field_offset=_a32_immediate(_u32(data, 0xb0f0))),
                vendor_status_bulk_header="UNKNOWN", hardware="NOT_RUN")


def usb_wire_tables(data, vid=0x04da):
    """Scan for contiguous USB device and complete configuration descriptors."""
    devices, configs = [], []
    for match in re.finditer(b"\x12\x01", data):
        p = match.start()
        if p + 18 > len(data):
            continue
        usb, = struct.unpack_from("<H", data, p + 2)
        vendor, product = struct.unpack_from("<HH", data, p + 8)
        packet = data[p + 7]
        if (vendor == vid and 0x0100 <= usb <= 0x0399 and 0 < data[p + 17]
                and packet in ((9,) if usb >= 0x0300 else (8, 16, 32, 64))):
            devices.append(dict(offset=p, vid=vendor, pid=product, bcdUSB=usb,
                                num_configurations=data[p + 17]))
    for match in re.finditer(b"\x09\x02", data):
        p = match.start()
        if p + 9 > len(data):
            continue
        size, = struct.unpack_from("<H", data, p + 2)
        if (size < 18 or p + size > len(data) or not data[p+4] or not data[p+5]
                or data[p+7] & 0x9f != 0x80):
            continue
        try:
            records, _ = _usb_records(data, p + 9, p + size)
            if records[0][1] != 4:
                continue
            interfaces = _usb_interfaces(records)
            if len({i["number"] for i in interfaces}) == data[p + 4]:
                configs.append(dict(offset=p, length=size, interfaces=interfaces))
        except FormatError:
            continue
    return dict(device_descriptors=devices, configurations=configs)


def _thumb_movw(data, pos, reg):
    first, second = struct.unpack("<HH", region(data, pos, 4))
    if first & 0xfbf0 != 0xf240 or second & 0x8f00 != reg << 8:
        raise FormatError("unexpected Thumb MOVW operand")
    return ((first & 15) << 12 | (first & 0x400) << 1
            | (second & 0x7000) >> 4 | second & 255)


def _thumb_wide_target(data, pos, *, link):
    first, second = struct.unpack("<HH", region(data, pos, 4))
    if first & 0xf800 != 0xf000 or second & 0xd000 != (0xd000 if link else 0x9000):
        raise FormatError("unexpected Thumb wide branch")
    sign = first >> 10 & 1
    i1 = 1 ^ (second >> 13 & 1) ^ sign
    i2 = 1 ^ (second >> 11 & 1) ^ sign
    delta = sign << 24 | i1 << 23 | i2 << 22 | (first & 1023) << 12 | (second & 2047) << 1
    return pos + 4 + delta - (sign << 25)


def _thumb_bl_target(data, pos):
    return _thumb_wide_target(data, pos, link=True)


def usb_id_arguments(post):
    """Check the V2.40 USB identity call sites and decode only their ID arguments."""
    fixed = []
    shared_calls = set()
    sites = []
    for p in (0x68922, 0x69636, 0x6a32c, 0x6aee6):
        fixed.append(dict(offset=p, vid=_thumb_movw(post, p + 4, 0),
                          pid_argument=_thumb_movw(post, p, 1)))
        shared_calls.add(_thumb_bl_target(post, p + 8))
        sites.append(p + 8)
    selectors = set()
    vids = set()
    for call, move, vid_pos in ((0x6b7fe, 0x6b804, 0x6b808), (0x6bcb8, 0x6bcc0, 0x6bcc2)):
        if region(post, move, 2) != b"\x01\x46":  # mov r1,r0 (selector return)
            raise FormatError("unexpected USB identity argument flow")
        vids.add(_thumb_movw(post, vid_pos, 0))
        selectors.add(_thumb_bl_target(post, call))
        shared_calls.add(_thumb_bl_target(post, vid_pos + 4))
        sites.append(vid_pos + 4)
    if len(shared_calls) != 1 or len(selectors) != 1 or len(vids) != 1:
        raise FormatError("inconsistent USB identity call targets")
    target, = shared_calls
    selector, = selectors
    vid, = vids
    if (region(post, selector + 6, 6) != bytes.fromhex("0988032901d1")
            or region(post, selector + 16, 2) != b"\x70\x47"):
        raise FormatError("USB identity selector/control flow mismatch")
    calls = []
    # Thumb BL has 11110... in the first halfword and 11.1... in the second.
    for match in re.finditer(rb"(?=.[\xf0-\xf7].[\xd0-\xdf\xf0-\xff])", post, re.DOTALL):
        pos = match.start()
        if pos % 2 == 0 and _thumb_bl_target(post, pos) == target:
            calls.append(pos)
    if calls != sites:
        raise FormatError("unaccounted direct USB identity call in this image")
    return dict(status="DISASM_VERIFIED", fixed=fixed, direct_call_count=len(calls), conditional=dict(
        offset=selector, vid=vid,
        default_pid=_thumb_movw(post, selector + 2, 0), comparison=3,
        equal_pid=_thumb_movw(post, selector + 12, 0)), live_enumeration="NOT_RUN")


def standard_ptp_prefixes(post):
    """Read standard-operation prefixes and their contiguous extension suffixes."""
    lead = struct.pack("<5H", *range(0x1001, 0x1006))
    result = []
    for match in re.finditer(re.escape(lead), post):
        pos = match.start()
        values = []
        while pos + 2 <= len(post):
            code, = struct.unpack_from("<H", post, pos)
            if not 0x1001 <= code <= 0x1025:
                break
            values.append(code)
            pos += 2
        extensions = []
        while pos + 2 <= len(post):
            code, = struct.unpack_from("<H", post, pos)
            if code >> 12 != 9:
                break
            extensions.append(code)
            pos += 2
        result.append(dict(offset=match.start(), standard_prefix=values,
                           adjacent_extension_codes=extensions))
    return result


def _half(data, pos):
    return struct.unpack("<H", region(data, pos, 2))[0]


def _thumb_literal(data, pos, reg):
    h = _half(data, pos)
    if h >> 8 != (0x48 | reg):
        raise FormatError("unexpected Thumb literal register")
    return ((pos + 4) & ~3) + 4 * (h & 255)


def _thumb_short_branch(data, pos, *, equal=False):
    h = _half(data, pos)
    mask = 0xff if equal else 0x7ff
    if h & ~mask != (0xd000 if equal else 0xe000):
        raise FormatError("unexpected Thumb short branch")
    sign = (mask + 1) >> 1
    return pos + 4 + 2 * (((h & mask) ^ sign) - sign)


def _expect(data, pos, hex_bytes):
    expected = bytes.fromhex(hex_bytes)
    if region(data, pos, len(expected)) != expected:
        raise FormatError(f"unexpected instruction sequence at +0x{pos:x}")


def mnt_pid_evidence(post, capabilities, mnt):
    """Join the RTOS USB identity/USB-function conversion to the Linux gadget row."""
    source = capabilities["arrays"][0]
    rom = _u32(post, source["literal_pool"]) - source["table_offset"]
    _expect(post, 0x6955e, "2588")  # ldrh r5,[r4]
    _expect(post, 0x69564, "092d 1fd2 dfe805f0")  # mode < 9, TBB [pc,r5]
    mode, table = 4, 0x6956c
    arm = table + 2 * post[table + mode]
    _expect(post, arm, "2046 bde87040")
    builder = _thumb_wide_target(post, arm + 6, link=False)
    _expect(post, builder, "6422 0146")  # preserve the caller's 100-byte configuration
    copy_to = _u32(post, _thumb_literal(post, builder + 4, 0))
    if copy_to != _u32(post, _thumb_literal(post, builder + 16, 4)):
        raise FormatError("USB identity uses a different configuration")
    _expect(post, builder + 24, "0023 2246")  # r2 = copied configuration
    pid = _thumb_movw(post, builder + 28, 1)
    vid = _thumb_movw(post, builder + 32, 0)
    identity = _thumb_bl_target(post, builder + 36)
    _expect(post, identity + 6, "1d46 1446 8846")  # preserve r2 in r4 and PID in r8
    _expect(post, identity + 0x72, "6188 04f10c03 2088")  # forward configuration's first halfword
    forward = _thumb_bl_target(post, identity + 0x7a)
    _expect(post, forward + 8, "2468 34b1 d4f88440")  # configuration callback at +132
    init = _thumb_bl_target(post, 0x69560)
    callbacks = _u32(post, _thumb_literal(post, init, 0))
    install = _thumb_bl_target(post, init + 4)
    _expect(post, install + 2, "0860 7047")
    if _thumb_literal(post, install, 1) != _thumb_literal(post, forward + 2, 4):
        raise FormatError("USB identity and function selection use different callback sets")
    if post[:4] != b"LOAD":
        raise FormatError("missing postboot5 load header")
    ram, _, start, end = struct.unpack_from("<4I", post, 12)
    entry = start + callbacks - ram + 132
    if not start <= entry <= end - 4:
        raise FormatError("USB configuration callback outside initialized data")
    convert = _u32(post, entry - rom)
    if not convert & 1:
        raise FormatError("expected Thumb configuration callback")
    convert = (convert & ~1) - rom
    _expect(post, convert + 18, "3822")  # copy 56 bytes of pairs
    pairs = _u32(post, _thumb_literal(post, convert + 16, 1)) - rom
    _expect(post, convert + 36, "0723 6946 0020 4246 51f830c0 9445 03d1 01ebc000 4068")
    _expect(post, convert + 70, "2860")  # first word of the gadget configuration
    matches = [(i, value) for i, (key, value) in enumerate(
        struct.iter_unpack("<II", region(post, pairs, 56))) if key == mode]
    if len(matches) != 1 or matches[0][1] != mnt["function_row"]["index"]:
        raise FormatError("RTOS function conversion disagrees with the Linux gadget row")
    return dict(status="DISASM_VERIFIED", vid=vid, pid=pid, rtos_mode=mode,
                identity_argument_offset=builder + 28, conversion_table=pairs,
                conversion_pair=pairs + 8 * matches[0][0], linux_function_index=matches[0][1],
                linux_function_row=mnt["function_row"]["offset"], live_enumeration="NOT_RUN")


def still_imaging_pid_evidence(post, usbd, config, descriptors, strings):
    """Trace RTOS mode 3 from the shared USB configuration to Linux's PTP function."""
    mode = 3
    arm = 0x6956c + 2 * post[0x6956c + mode]
    builder = _thumb_wide_target(post, arm + 6, link=False)
    _expect(post, builder, "6422 0146")
    config_ptr = _u32(post, _thumb_literal(post, builder + 4, 0))
    selector = _thumb_bl_target(post, builder + 24)
    if not (config_ptr == _u32(post, _thumb_literal(post, builder + 16, 4))
            == _u32(post, _thumb_literal(post, selector, 1))):
        raise FormatError("PTP PID selector reads a different USB configuration")
    _expect(post, selector + 6, "0988 0329 01d1")
    _expect(post, builder + 30, "0146 2246")
    pid, vid = _thumb_movw(post, selector + 12, 0), _thumb_movw(post, builder + 34, 0)
    if _thumb_bl_target(post, builder + 38) != _thumb_bl_target(post, config["identity_argument_offset"] + 8):
        raise FormatError("USB identity builders disagree")
    table = config["conversion_table"]
    indexes = [v for key, v in struct.iter_unpack("<II", region(post, table, 56)) if key == mode]
    if len(indexes) != 1:
        raise FormatError("missing USB mode 3 in function conversion")
    slot, = indexes
    row = config["linux_function_row"] + 16 * (slot - config["linux_function_index"])
    secs = elf_metadata(usbd)["sections"]
    interface = _cstring(usbd, _elf_offset(secs, _u32(usbd, row + 8)))
    def argument(low, high, reg):
        return _elf_offset(secs, _a32_half(usbd, low, reg) | (_a32_half(usbd, high, reg, True) << 16))
    path = _cstring(usbd, argument(0xce48, 0xce50, 0))
    label_ref, desc_ref = argument(0xce54, 0xce5c, 2), argument(0xce4c, 0xce58, 1)
    label = next((x["text"] for x in strings if x["offset"] == label_ref), "")
    shape = next((x for x in descriptors if x["offset"] == desc_ref), None)
    if (not shape or path != "/tmp/" + interface or interface.upper() != label
            or _a32_target(_u32(usbd, 0xce60), 0xce60) != 0x8d70):
        raise FormatError("PTP Linux function registration disagrees with selected row")
    return dict(status="DISASM_VERIFIED", rtos_mode=mode, vid=vid, pid=pid, linux_function_index=slot,
                linux_function_row=row, mount_path=path, descriptor_offset=desc_ref, label=label,
                class_triplet=shape["speeds"]["FS"][0]["class_triplet"], menu_label="UNKNOWN",
                live_enumeration="NOT_RUN")


def ptp_capability_evidence(post, tables):
    """Follow GetDeviceInfo's selection and the three literal-pool copies on MC892."""
    _expect(post, 0x76c92, "6ff48050 0844 1028 7ed2 dfe800f0")  # r0=opcode-0x1001, TBB
    table_base = 0x76ca0
    selector = table_base + post[table_base] * 2  # TBB entry zero: GetDeviceInfo
    _expect(post, selector, "e888 0328 0bd0 288a 0528 4046 0bd0")
    equal3 = _thumb_short_branch(post, selector + 4, equal=True)
    _expect(post, equal3, "4046")  # mov r0,r8 before the call
    equal5 = _thumb_short_branch(post, selector + 12, equal=True)
    calls = (selector + 14, equal5, equal3 + 2)
    if len(tables) != len(calls):
        raise FormatError("unexpected number of PTP capability arrays")
    biases, copy_targets, rows = set(), set(), []
    for table, call in zip(tables, calls):
        builder = _thumb_bl_target(post, call)
        _expect(post, builder, "2de9f04f")
        load = builder + 10
        literal = _thumb_literal(post, load, 1)
        biases.add(_u32(post, literal) - table["offset"])
        count = _half(post, load + 2)
        if count >> 8 != 0x22:
            raise FormatError("missing capability copy length in r2")
        size = count & 255
        _expect(post, load + 4, "0446 25a8")  # mov r4,r0; add r0,sp,#148
        first, second = struct.unpack_from("<HH", post, load + 8)
        if first & 0xf800 != 0xf000 or second & 0xd001 != 0xc000:
            raise FormatError("expected Thumb BLX to the copy routine")
        # BLX uses an aligned PC and a word-aligned displacement.
        sign = first >> 10 & 1
        i1, i2 = 1 ^ (second >> 13 & 1) ^ sign, 1 ^ (second >> 11 & 1) ^ sign
        delta = sign << 24 | i1 << 23 | i2 << 22 | (first & 1023) << 12 | (second & 2046) << 1
        copy_targets.add(((load + 12) & ~3) + delta - (sign << 25))
        nops = len(table["standard_prefix"]) + len(table["adjacent_extension_codes"])
        padding = size - 2 * nops
        if padding not in (0, 2) or any(region(post, table["offset"] + 2 * nops, padding)):
            raise FormatError("capability copy disagrees with operation-array extent")
        rows.append(dict(table_offset=table["offset"], selection_call=call, builder_offset=builder,
                         literal_load=load, literal_pool=literal, copy_bytes=size, zero_padding=padding))
    if len(biases) != 1 or len(copy_targets) != 1:
        raise FormatError("inconsistent PTP literal references or copy calls")
    return dict(opcode=0x1001, status="DISASM_VERIFIED", tbb_entry=table_base,
                selector_offset=selector, order=["default", "field_6_ne_3_and_field_16_eq_5", "field_6_eq_3"],
                arrays=rows)


def _ptp_9104_data(post):
    """Verify the eight initialized LE32 values used by the 9104 data-container builder."""
    init = _thumb_bl_target(post, 0x6efee)
    if (_u32(post, _thumb_literal(post, init, 0)) !=
            _u32(post, _thumb_literal(post, 0x729d4, 0))):
        raise FormatError("9104 data builder and initializer refer to different records")
    _expect(post, init + 2, "4ff00111 0160")
    _expect(post, init + 10, "4160 1421 8160 0021 c160 0161 4161 0321 8161")
    _expect(post, init + 30, "c161 7047")
    words = [0x10001, _u32(post, _thumb_literal(post, init + 8, 1)), post[init + 12],
             0, 0, 0, post[init + 24], _u32(post, _thumb_literal(post, init + 28, 1))]
    serializer = _thumb_bl_target(post, 0x729d8)
    calls = (18, 30, 42, 54, 66, 78, 90, 100)
    loads = (12, 24, 36, 48, 60, 72, 84, 94)
    encoders = set()
    for index, (load, call) in enumerate(zip(loads, calls)):
        if _half(post, serializer + load) != (0x6820 | (index << 6)):
            raise FormatError("unexpected 9104 record field")
        _expect(post, serializer + (load + (4 if index == 7 else 2)), "0122")
        encoders.add(_thumb_bl_target(post, serializer + call))
    if len(encoders) != 1:
        raise FormatError("9104 field encoders differ")
    encoder, = encoders
    _expect(post, encoder, "07b5 5ab1 9df80000 0870 9df80100 4870 9df80200 8870 9df80300 0ae0")
    _expect(post, encoder + 50, "c870")
    _expect(post, serializer + 108, "a068 0c30 2860")
    size = words[2] + 12
    if size != 4 * len(words):
        raise FormatError("9104 initialized record extent disagrees with serialization")
    return dict(type=2, header_bytes=12, initializer_offset=init, serializer_offset=serializer,
                initialized_payload_words_le=words, initialized_payload_bytes=size,
                initialized_container_bytes=12 + size, vendor_field_meanings="UNKNOWN")


def ptp_extension_evidence(post, tables):
    """Resolve the seven advertised extensions through their normal PTP cases."""
    # Bind the entire compared Thumb range (including its inline TBB vectors) before
    # using any case. Nearby halfwords that happen to look like opcodes are insufficient.
    if upd.sha256(region(post, 0x76c76, 0x76d9a - 0x76c76)) != (
            "d0b98a05ca4f5a542438af0132e93abe221cfb86df20b75bb15d568895a79168"):
        raise FormatError("MC892 PTP comparison tree changed")
    normal = _thumb_movw(post, 0x76c84, 2)
    panasonic = normal + _thumb_movw(post, 0x76cba, 2)
    mtp = _thumb_movw(post, 0x76c78, 3) + _thumb_movw(post, 0x76d38, 3)
    # (decoded opcode, final matching branch, optional branch island, BL in case, input loads)
    # Each input is (field, literal load of command base, adjustment, actual load of field).
    cases = (
        (normal + 0x8000 + post[0x76ce6], 0x76cea, False, 0,
         [("P1", 0x72a92, -32, 0x72a9c)]),
        (panasonic, 0x76cc2, True, 0, []),
        (panasonic + post[0x76cf2], 0x76cf4, True, 2,
         [("transaction_id", 0x72964, -32, 0x7296a)]),
        (mtp + post[0x76d74], 0x76d76, True, 2, [("P1", 0x74a88, 0, 0x74a9c)]),
        (mtp + post[0x76d8a], 0x76d8c, True, 2,
         [("P1", 0x748a6, 0, 0x748b2), ("P2", 0x74922, 0, 0x7492e)]),
        (mtp + post[0x76d8e], 0x76d90, True, 2,
         [("P1", 0x73f70, 0, 0x73f72), ("P2", 0x73f70, 0, 0x73f76)]),
        (mtp + 256 + post[0x76d96], 0x76d98, True, 18,
         [(f"P{i}", 0x73eca, 0, pos) for i, pos in enumerate(
             (0x73ecc, 0x73ed0, 0x73ed4, 0x73ed8, 0x73edc), 1)]),
    )
    advertised = {code: row["offset"] + 2 * (len(row["standard_prefix"]) + index)
                  for row in tables for index, code in enumerate(row["adjacent_extension_codes"])}
    if set(advertised) != {case[0] for case in cases}:
        raise FormatError("PTP case codes disagree with the advertised extensions")
    _expect(post, 0x76c3a, "a4f12002")  # sub.w r2,r4,#32, followed later by ldrh r1,[r2,#6]
    command = _u32(post, _thumb_literal(post, 0x76c36, 4)) - 32
    rows = []
    # Bind the version-specific field accesses below to the actual BL destination.
    field_routines = (0x72a92, 0x72a58, 0x72952, 0x74a48, 0x74920, 0x73f56, 0x73eac)
    for (opcode, branch, island, call_delta, inputs), routine in zip(cases, field_routines):
        dest = _thumb_short_branch(post, branch, equal=island)
        case = _thumb_short_branch(post, dest) if island else dest
        call = case + call_delta
        handler = _thumb_bl_target(post, call)
        if handler != routine:
            raise FormatError("PTP case no longer calls the verified parameter reader")
        fields = []
        for name, literal, adjustment, pos in inputs:
            load = _half(post, pos)
            base = load >> 3 & 7
            ptr = _u32(post, _thumb_literal(post, literal, base))
            kind = load & 0xf800
            if ptr + adjustment != command or kind not in (0x6800, 0x8800):
                raise FormatError("PTP parameter load disagrees with the command record")
            width = 4 if kind == 0x6800 else 2
            fields.append(dict(name=name, offset=(load >> 6 & 31) * width,
                               width=width, load_offset=pos))
        rows.append(dict(opcode=opcode, array_entry=advertised[opcode], branch_offset=branch,
                         case_offset=case, call_offset=call, handler_offset=handler,
                         command_fields=fields))
    if _thumb_bl_target(post, 0x74992) != 0x748a6:
        raise FormatError("9802 format branch no longer calls the verified property reader")
    # Check the response fields discussed below against the serialization instructions.
    _expect(post, 0x72aa2, "0122 b2eb104f")          # compare upper half of P1 with 1
    _expect(post, 0x72abe, "4ff00111 c480 c160")     # response P1=0x00010001
    _expect(post, 0x72a5c, "4169 99b1 0021 4161")   # test and clear session state
    _expect(post, 0x72990, "0222 adf81420")          # data container type 2
    _expect(post, 0x729e2, "0c30 0390")              # length = payload + 12
    _expect(post, 0x74b2a, "1298 1023 564d 6035 03eb4000")  # length = 16 + 2*count
    _expect(post, 0x74a9e, "b2f5605f")  # compare P1 with object format 0x3800
    supported = _thumb_short_branch(post, 0x74aa2, equal=True)
    _expect(post, supported, "0b22 1292 03aa")
    _expect(post, 0x74a7a, "1822 4831")  # copied to sp+12 from the 72-byte displacement
    rom = _u32(post, 0x76244) - tables[0]["offset"]
    prop_table = _u32(post, _thumb_literal(post, 0x74a78, 1)) - rom + 72
    properties = list(struct.unpack_from("<11H", post, prop_table))
    return dict(status="DISASM_VERIFIED", hardware="NOT_RUN", operations=rows,
                open_response=dict(ok=_thumb_movw(post, 0x72ab4, 4),
                                   invalid_parameter=_thumb_movw(post, 0x72a98, 4),
                                   parameter=0x10001),
                close_response=dict(ok=_thumb_movw(post, 0x72a66, 4),
                                    session_not_open=_thumb_movw(post, 0x72a88, 4)),
                vendor_data=_ptp_9104_data(post),
                props_supported_example=dict(format=0x3800, table_offset=prop_table,
                                             properties=properties, data_container_bytes=16 + 2*len(properties)))


def _unpack_zimage(data):
    if data[0x24:0x28] != b"\x18\x28\x6f\x01":
        raise FormatError("invalid ARM zImage magic")
    for m in re.finditer(b"\x1f\x8b\x08", data):
        stream = zlib.decompressobj(31)
        try:
            blob = stream.decompress(data[m.start():], 32 << 20)
        except zlib.error:
            continue
        version = re.search(rb"Linux version ([!-~]+)", blob)
        if version and stream.eof:
            return blob, dict(format="ARM zImage", linux=version[1].decode(), gzip_offset=m.start(),
                              gzip_end=len(data) - len(stream.unused_data), kernel_size=len(blob),
                              kernel_sha256=upd.sha256(blob), banner_offset=version.start(),
                              anchors=_anchors(blob, ("squashfs: version", "PCI host bridge", "mtdblock")))
    raise FormatError("no complete gzip kernel with Linux banner")


def recover_kallsyms(blob):
    """Decode the absolute-address kallsyms layout in the MC892 V2.40 kernel Image."""
    addresses_at, count_at, names_at = 0x39dac0, 0x3bc100, 0x3bc110
    markers_at, tokens_at, index_at = 0x414850, 0x414a40, 0x414dd0
    count = _u32(blob, count_at)
    if count * 4 != count_at - addresses_at:
        raise FormatError("unexpected V2.40 kallsyms count")
    addresses = struct.unpack(f"<{count}I", region(blob, addresses_at, count * 4))
    if (not 0xc0000000 <= addresses[0] <= addresses[-1] < 0xd0000000
            or any(a > b for a, b in zip(addresses, addresses[1:]))):
        raise FormatError("invalid kallsyms address order or range")
    tokens = region(blob, tokens_at, index_at - tokens_at)
    index = struct.unpack("<256H", region(blob, index_at, 512))
    expanded = []
    end = -1
    for start in index:
        if start != end + 1:
            raise FormatError("invalid kallsyms token index")
        end = tokens.find(b"\0", start)
        if end < 0 or not tokens[start:end].isascii():
            raise FormatError("invalid kallsyms token")
        expanded.append(tokens[start:end])
    if any(tokens[end + 1:]) or any(region(blob, count_at + 4, names_at - count_at - 4)):
        raise FormatError("invalid kallsyms table padding")

    names = region(blob, names_at, markers_at - names_at)
    marker_count = (count + 255) // 256
    markers = struct.unpack(f"<{marker_count}I", region(blob, markers_at, marker_count * 4))
    pos, symbols = 0, []
    for i, address in enumerate(addresses):
        if i % 256 == 0 and markers[i // 256] != pos:
            raise FormatError("invalid kallsyms name marker")
        length = region(names, pos, 1)[0]
        name = b"".join(expanded[token] for token in region(names, pos + 1, length))
        if not re.fullmatch(rb"[a-zA-Z][!-~]+", name):
            raise FormatError("invalid expanded kallsyms name")
        symbols.append((address, chr(name[0]), name[1:].decode("ascii")))
        pos += 1 + length
    if (((names_at + pos + 15) & ~15) != markers_at or any(names[pos:])
            or any(region(blob, markers_at + marker_count * 4, tokens_at - markers_at - marker_count * 4))):
        raise FormatError("invalid end of kallsyms names or markers")
    table = dict(count=count, marker_count=marker_count, addresses_offset=addresses_at,
                 count_offset=count_at, names_offset=names_at, markers_offset=markers_at,
                 token_table_offset=tokens_at, token_index_offset=index_at)
    return table, symbols


def kernel_summary(data):
    blob, summary = _unpack_zimage(data)
    table, symbols = recover_kallsyms(blob)
    anchors = ("tun_init", "tun_chr_ioctl", "loopback_net_init", "populate_rootfs",
               "unpack_to_rootfs", "inet_init", "inet6_init", "veth_init", "macvlan_init_module",
               "macvtap_init", "br_init", "sit_init", "tty_init", "pty_init", "usb_udc_init",
               "sdio_register_driver", "cfg80211_init", "ieee80211_init", "hci_sock_init",
               "pvc03v_pcie_probe")
    summary["kallsyms"] = table
    summary["built_in_drivers"] = {name: address for address, _, name in symbols if name in anchors}
    summary["driver_family_symbols"] = {
        family: [name for _, _, name in symbols if re.match(pattern, name)]
        for family, pattern in DRIVER_FAMILIES.items()
    }
    summary["ikconfig"] = "PRESENT" if b"IKCFG_ST" in blob and b"IKCFG_ED" in blob else "NOT_FOUND"
    return summary


def dtb_summary(data):
    """Read board compatibility, chosen root device and peripheral roles from the FDT."""
    (magic, total, nodes, names, _, _, _, _, names_size,
     nodes_size) = struct.unpack(">10I", region(data, 0, 40))
    if magic != 0xd00dfeed or total > len(data) or max(nodes + nodes_size, names + names_size) > total:
        raise FormatError("invalid FDT header")
    tree = region(data, nodes, nodes_size)
    strings = region(data, names, names_size)
    path = []
    result = {}
    pos = 0
    ended = False
    while pos < len(tree):
        tag, = struct.unpack(">I", region(tree, pos, 4))
        pos += 4
        if tag == 1:
            end = tree.find(b"\0", pos)
            if end < 0:
                raise FormatError("unterminated FDT node")
            path.append(tree[pos:end].decode("ascii"))
            pos = (end + 4) & ~3
        elif tag == 2 and path:
            path.pop()
        elif tag == 3 and path:
            size, name = struct.unpack(">II", region(tree, pos, 8))
            pos += 8
            prop = _cstring(strings, name)
            value = region(tree, pos, size)
            if path == [""] and prop == "compatible":
                result["compatible"] = [v.decode("ascii") for v in value.split(b"\0") if v]
            elif path == ["", "chosen"] and prop == "bootargs":
                root = re.search(rb"(?:^|\s)root=([^\s\0]+)", value)
                if root:
                    result["root"] = root[1].decode("ascii")
                    result["root_value_offset"] = nodes + pos + root.start(1)
            elif prop == "dr_mode":
                result["usb_role"] = dict(node="/".join(path), value=value.rstrip(b"\0").decode("ascii"))
            elif prop == "num-lanes" and size == 4:
                result["pcie_lanes"] = dict(node="/".join(path), value=int.from_bytes(value, "big"))
            pos = (pos + size + 3) & ~3
        elif tag == 9 and not path:
            ended = True
            break
        elif tag != 4:
            raise FormatError("invalid FDT structure")
    if not ended or "root" not in result:
        raise FormatError("missing FDT chosen root")
    return result


def menu_summary(data):
    root = ElementTree.fromstring(data)
    menu = root.find("menuset")
    if root.tag != "camrply" or menu is None:
        raise FormatError("unexpected MC892 menu root")
    return dict(root=root.tag, result=root.findtext("result"), menuset=menu.attrib,
                sections={child.tag: sum(1 for _ in child.iter("item")) for child in menu},
                tags=dict(Counter(x.tag for x in root.iter())),
                command_modes=dict(Counter(x.get("cmd_mode") for x in menu.iter("item")
                                           if "cmd_mode" in x.attrib)),
                command_types=dict(Counter(x.get("cmd_type") for x in menu.iter("item")
                                           if "cmd_type" in x.attrib)),
                languages=[x.get("code") for x in menu.iter("language")])


def _script_evidence(fs, path, needles):
    lines = fs.read_file(path).decode("ascii", "replace").splitlines()
    return [{"line": i, "text": line.strip()} for i, line in enumerate(lines, 1)
            if not line.lstrip().startswith("#") and any(needle in line for needle in needles)]


def _linux_elf_evidence(fs, path, strings):
    data = fs.read_file(path)
    info = elf_metadata(data)
    relevant = re.compile(r"^(?:CPU_Ic(?:c|sm)_|ptpip_(?:recv|send)_task$|"
                          r"(?:accept|bind|listen|socket|connect|send|recv|execl|fork|mmap|"
                          r"open|ioctl|XML_Parse|FCG[IX]_Accept|pthread_create)$)")
    info["dynamic_symbols"] = [symbol for symbol in info["dynamic_symbols"]
                               if relevant.search(symbol["name"])]
    info["sections"] = [sec for sec in info["sections"] if sec["name"] in (
        ".text", ".rodata", ".dynsym", ".dynamic", ".modinfo")]
    info["string_offsets"] = _anchors(data, strings)
    return info


def _check_arm_words(data, checks, sections=None):
    for address, *expected in checks:
        size = 4 * len(expected)
        offset = address if sections is None else _elf_offset(sections, address, size)
        if struct.unpack(f"<{len(expected)}I", region(data, offset, size)) != tuple(expected):
            raise FormatError(f"unexpected ARM instruction or literal at +0x{address:x}")


def _check_plt_call(data, sections, plt, address, name):
    word = _u32(data, _elf_offset(sections, address, 4))
    if word >> 24 != 0xeb or plt.get(_a32_target(word, address)) != name:
        raise FormatError(f"expected {name}@plt call at 0x{address:x}")


def _ipc_shared_layout(program, icc, icc_init, shm):
    """Check the RTOS bus layout against the Linux modules' mappings and accesses."""
    base = 0x130000

    def literal(va, reg):
        return _u32(program, _thumb_literal(program, va - base, reg))

    magic = _thumb_movw(program, 0x37a4cc - base, 0)
    if magic != 0x10c0 or _thumb_movw(program, 0x37a62e - base, 0) != magic:
        raise FormatError("unexpected ICC/ICSM header magic")
    for pos, encoded in (
        (0x37a4d0, "18809970"), (0x37a632, "38800020b870"),
        (0x37a4a2, "002030b501461a181171401c0428fadb"),
        (0x37a5c6, "14608168916041685160"),  # pool PA, count and stride stores
        (0x37a5f2, "00f01f0608fa06f5a943"), (0x37a60e, "e160"),
        (0x37a61a, "02eb8c020c325b1c022bc7db"),
        (0x37a626, "0748404210447860"), (0x33bfc6, "022208440271"),
        (0x33bee2, "8260"), (0x38234a, "e880"),
        (0x381f46, "06ebc0305df8252042ea08410160"),
        (0x6bb07a, "bff35f8f54e8000f"), (0x6bb08e, "44e80002"),
    ):
        _expect(program, pos - base, encoded)
    icc_pa, icc_size = icc
    shm_pa, shm_size = shm
    if (icc, shm) != ((0x80001000, 0x1000), (0x80002000, 0x2000)):
        raise FormatError("unexpected module mapping window")
    if literal(0x37a4a0, 3) != icc_pa or literal(0x37a5ac, 2) != shm_pa or _u32(icc_init, 0x39c) != icc_pa:
        raise FormatError("RTOS and Linux IPC addresses disagree")

    # Each row is a Thumb LDR-literal return block in the source/destination switch.
    ring_sites = (
        (0, 1, 0x381da6, 0, 0x18), (0, 2, 0x381daa, 0x10, 0x28),
        (0, 3, 0x381db0, 0x20, 0x38), (1, 0, 0x381dc2, 0, 0x318),
        (1, 2, 0x381dc6, 0x10, 0x328), (1, 3, 0x381dcc, 0x20, 0x338),
        (2, 0, 0x381dde, 0x30, 0x348), (2, 1, 0x381de4, 0x40, 0x358),
        (2, 3, 0x381dea, 0x50, 0x368), (3, 0, 0x381dfe, 0, 0x648),
        (3, 1, 0x381e02, 0, 0x928), (3, 2, 0x381e06, 0x10, 0x938),
    )
    for pos, encoded in (
        (0x381d88, "30b1012813d002281fd0032831d12be0"),
        (0x381d98, "012904d0022904d003292ad104e0"),
        (0x381db6, "21b1022904d003291cd104e0"),
        (0x381dd2, "21b1012905d003290ed105e0"),
        (0x381df0, "29b1012905d0022905d000207047"),
        (0x37a4d8, "102010609180d180"), (0x37a518, "13609180d180"),
    ):
        _expect(program, pos - base, encoded)
    long_size = _thumb_movw(program, 0x37a510 - base, 3)
    if long_size != 0x2e0:
        raise FormatError("unexpected ICC long ring size")
    rings = []
    for src, dst, site, add, expected in ring_sites:
        offset = literal(site, 0) + add - icc_pa
        end = site - base + 2
        tail = (_half(program, end), _half(program, end + 2)) if add else (_half(program, end),)
        if offset != expected or tail != ((0x3000 | add, 0x4770) if add else (0x4770,)):
            raise FormatError("unexpected ICC ring address computation")
        size = long_size if 3 in (src, dst) and 1 not in (src, dst) else 0x10
        rings.append(dict(source_cpu=src, destination_cpu=dst, offset=offset, size=size))
    sgi_base = literal(0x381f2a, 6)
    sgi_table = literal(0x381f26, 0) - base
    if sgi_base != 0x70001f00 or struct.unpack("<4I", region(program, sgi_table, 16)) != (14,) * 4:
        raise FormatError("unexpected RTOS ICC SGIR base or values")

    descriptors_at = literal(0x37a564, 6) - base
    descriptors = struct.unpack("<8I", region(program, descriptors_at, 32))
    if descriptors != (0, 0x80004000, 0x200, 8, 1, 0, 0x200, 8):
        raise FormatError("unexpected ICSM pool descriptors")
    pools, meta, next_pa = [], 8, 0
    for pool, pa, size, count in (descriptors[:4], descriptors[4:]):
        pa = pa or next_pa
        pools.append(dict(pool=pool, metadata_offset=meta, physical_address=pa,
                          block_size=size, block_count=count, initial_bitmap=0xffffffff ^ ((1 << count) - 1)))
        meta += 16  # Three u32 fields and one bitmap word for these eight blocks.
        next_pa = pa + count * size
    lock = literal(0x6bb06e, 4)
    if lock != 0x60200:
        raise FormatError("unexpected RTOS ICSM lock address")
    return dict(physical_address=icc_pa, mapped_bytes=icc_size, header_magic=magic, header_byte_2=0,
                cpu_state_offset=4, channel_bitmap_offset=8, channel_bitmap_stride=4,
                rings=rings, ring_header_bytes=8, frame_header_bytes=4, frame_alignment=4,
                destination_cpu_shift=14, channel_mask=0x3fff, valid_channel_range=[1, 15],
                sgir_base=sgi_base, sgir_cpu_stride=0x8000, sgi_id=14,
                icc1_sgir_values=[(1 << 2) << 16 | 14, (1 << 3) << 16 | 14]), dict(
                physical_address=shm_pa, mapped_bytes=shm_size, header_magic=magic, header_byte_2=0,
                metadata_length_offset=4, metadata_length=meta,
                lock_physical_address=lock, lock_linux_va=0xfe002200,
                ioctl_block_bytes=20,
                ioctl_block_fields={"pool_u16": 0, "physical_address_u32": 4, "length_u32": 8},
                pools=pools, bitmap_zero_means="FREE")


def _ipc_ioctls(icc_text, shm_text, libicc, libicsm):
    # Driver-side command dispatch, argument widths and the stop marker/WFE loop.
    _check_arm_words(icc_text, (
        (0x16b4, 0xe3053c02, 0xe1510003), (0x16d0, 0xe3053c01, 0xe1510003),
        (0x16e0, 0xe3053c04, 0xe1510003, 0x0a000051, 0xe59f31b0),
        (0x171c, 0x058c2004), (0x174c, 0xe58c2008), (0x1780, 0xe3a02008),
        (0x17a4, 0xe1dd30b0, 0xe2033903), (0x17fc, 0xe58d3004), (0x1820, 0xe3a02008),
        (0x1874, 0xe59f202c, 0xe7832004), (0x1888, 0xe320f002, 0xeafffffc),
        (0x18a4, 0xc0085c03, 0x11111111),
    ))
    _check_arm_words(shm_text, (
        (0x370, 0xe59f322c), (0x38c, 0xe59f3214), (0x39c, 0xe59f3208),
        (0x3a8, 0xe243310b, 0xe1510003), (0x3e0, 0xe3a02014), (0x424, 0xe1dd00b4),
        (0x4f4, 0xe3a02014), (0x540, 0xe3a02008),
        (0x5a4, 0x40145d02, 0x40085d04, 0x80145d03),
    ))
    rows = (
        ("/dev/icc0", "query_cross_cpu", 0xc0085c03, 8, 0x41940a44, 0x41940a50, libicc, 0x16ec),
        ("/dev/icc1-15", "read_timeout", 0x5c01, 4, 0x41940f14, 0x41940f1c, libicc, 0x16d0),
        ("/dev/icc1-15", "write_timeout", 0x5c02, 4, 0x41940d40, 0x41940d4c, libicc, 0x16b4),
        ("/dev/icsm", "pool_timeout", 0x40085d04, 8, 0x41c10bf0, 0x41c10bfc, libicsm, 0x38c),
        ("/dev/icsm", "allocate", 0xc0145d01, 20, 0x41c10c68, 0x41c10c74, libicsm, 0x3a8),
        ("/dev/icsm", "release", 0x40145d02, 20, 0x41c10d68, 0x41c10d74, libicsm, 0x370),
        ("/dev/icsm", "physical_address", 0x80145d03, 20, 0x41c110c8, 0x41c110d4, libicsm, 0x39c),
    )
    reports = []
    for node, operation, code, width, argument, site, library, driver_offset in rows:
        data, sections, plt = library
        offset = _elf_offset(sections, argument, 4)
        value = _a32_half(data, offset, 1)
        if code > 0xffff:
            value |= _a32_half(data, offset + 4, 1, high=True) << 16
        _check_plt_call(data, sections, plt, site, "ioctl")
        if value != code:
            raise FormatError(f"userspace and driver ioctl disagree at 0x{site:x}")
        reports.append(dict(node=node, operation=operation, code=value, argument_bytes=width,
                            user_call_va=site, driver_text_offset=driver_offset))
    reports[0]["fields"] = {"destination_and_channel_u16": 0, "cross_cpu_u32": 4}
    reports[3]["fields"] = {"pool_u16": 0, "timeout_u32": 4}
    return reports


def _icc1_catalog(program, post, nwa, dfs):
    base = 0x130000
    data, sections, plt = nwa
    _check_arm_words(data, (
        (0x11368, 0xe3a02f7a), (0x11574, 0xe3a02f7a),  # 488 B copies
        (0x12484, 0xe3a02014), (0x124d4, 0xe3081001),
        (0x124e4, 0xe3a03014, 0xe58dc000, 0xe1cd60bc, 0xe58d5014, 0xe58de010),
        (0x12518, 0xe3a02001), (0x125c4, 0xe3051c04),
        (0x117a4, 0xe58d3320, 0xe28d1e32, 0xe3a03002, 0xe58d3324, 0xebfffed7),
        (0x11b80, 0xe58d2118), (0x11b8c, 0xe3a03002), (0x11b98, 0xe58d311c),
        (0x11ba8, 0xebfffdda), (0x115e4, 0xe3c33002),
        (0x11690, 0xe59d1148), (0x11914, 0xe5dd2160, 0xe3a03001, 0xe5ddc164),
    ), sections)
    for address, name in (
        (0x1136c, "memcpy"), (0x1157c, "memcpy"), (0x12488, "CPU_Icc_Read"),
        (0x124f8, "CPU_Icc_Write"), (0x12520, "CPU_Icsm_GetBlock"),
        (0x125c8, "ioctl"), (0x12620, "CPU_Icsm_MemoryMap"),
    ):
        _check_plt_call(data, sections, plt, address, name)
    dfs_data, dfs_sections, dfs_plt = dfs
    _check_arm_words(dfs_data, (
        (0x11340, 0xe3060914), (0x11348, 0xe3400007), (0x11350, 0xeb0009d2),
        (0x11488, 0xe305200d, 0xe3a03002, 0xe58d2098, 0xe1a00004,
         0xe58d309c, 0xe28d1098, 0xe3a02f7a, 0xe3a03000),
    ), dfs_sections)
    _check_plt_call(dfs_data, dfs_sections, dfs_plt, 0x114a8, "send")
    peer = _cstring(dfs_data, _elf_offset(dfs_sections, 0x76914))
    if peer != "/tmp/unix_sockstream_nwa" or peer.encode() + b"\0" not in data:
        raise FormatError("unexpected dfs→nwa socket path")
    for address, encoded in (
        (0x6b482a, "2888012822d1"), (0x6b4844, "142229466846"),
        (0x6b48dc, "0020adf8000014223346cde901456946"),
        (0x6b48f4, "142803d0"), (0x2967ae, "a0f5a042033a0ad1"),
        (0x2967cc, "a0f5a0420d3a05d1"), (0x2967e0, "b0f5a04f0ad0a0f5a0420f3a09d1"),
        (0x296b5a, "cde90005"), (0x296b74, "adf82000401cadf82200401cadf82400401cadf82600"),
        (0x29707a, "009000200190306800210490"),
    ):
        _expect(program, address - base, encoded)
    for call, target in (
        (0x21ab34, 0x37a4a0), (0x21ab38, 0x37a560), (0x21ab3c, 0x33bf72),
        (0x21ab76, 0x21abdc), (0x21abba, 0x296d1a), (0x6b48f0, 0x278654),
        (0x296b8c, 0x299daa), (0x296bd0, 0x296924), (0x296bd8, 0x299daa),
        (0x296c70, 0x299daa), (0x3814de, 0x299daa), (0x38150c, 0x299daa),
    ):
        if _thumb_bl_target(program, call - base) != target - base:
            raise FormatError(f"unexpected RTOS ICC1 call at 0x{call:x}")
    if (_thumb_movw(program, 0x21abb4 - base, 1) != 488
            or _thumb_movw(program, 0x6b48ec - base, 0) != 0xc001):
        raise FormatError("unexpected RTOS ICC1 block size or frame tag")

    # Each command has a transport classification and at least one checked operand.
    # Internal events and local branches have no asserted cross-core route.
    rows = (
        (0x5000, "linux_to_rtos", "program", 0x2967e0, "checked"),
        (0x5001, "rtos_to_linux", "program", 0x296c0a, "literal"),
        (0x5002, "unknown", "program", 0x6ab77a, 0),
        (0x5003, "linux_to_rtos", "nwa", 0x11b7c, 2),
        (0x5004, "rtos_to_linux", "program", 0x296bc6, 0),
        (0x5005, "rtos_to_linux", "program", 0x3814d0, 0),
        (0x5006, "rtos_to_linux", "program", 0x381500, 0),
        (0x5007, "rtos_to_linux", "nwa", 0x11944, 3),
        (0x5008, "linux_local", "nwa", 0x11c8c, 2),
        (0x5009, "rtos_to_linux", "nwa", 0x115cc, 2),
        (0x500a, "unknown", "postboot5", 0x1c64f80, 3),
        (0x500b, "unknown", "program", 0x6b2cb0, 0),
        (0x500c, "rtos_to_linux", "program", 0x296b56, 0),
        (0x500d, "linux_to_rtos", "dfs", 0x11488, "checked"),
        (0x500e, "rtos_to_linux", "program", 0x297076, 0),
        (0x500f, "linux_to_rtos", "nwa", 0x117a0, 3),
        (0x5011, "unknown", "program", 0x6b2802, 0),
        (0x5012, "unknown", "program", 0x6b28b6, 0),
        (0x5013, "unknown", "postboot5", 0x1c60f00, 2),
        (0x12000, "rtos_common_send", "program", 0x48eabe, "modified_imm"),
        (0x13000, "rtos_common_send", "program", 0x2bcfe0, "modified_imm"),
        (0x13002, "rtos_common_send", "program", 0x2bcbda, "literal"),
        (0x13003, "rtos_common_send", "program", 0x2bcf88, "literal"),
        (0x14000, "rtos_common_send", "program", 0x2978ce, "modified_imm"),
    )
    for address, expected in ((0x48eabe, "4ff490300090"), (0x2bcfe0, "4ff49830cde90006"),
                              (0x2978ce, "4ff4a030cde90004")):
        _expect(program, address - base, expected)
    events = []
    for code, direction, source, va, operand in rows:
        if operand in ("checked", "modified_imm"):
            value = code
        elif source == "nwa":
            value = _a32_half(data, _elf_offset(sections, va, 4), operand)
        elif source == "postboot5":
            value = _thumb_movw(post, va - 0x1bf0000, operand)
        elif operand == "literal":
            reg = 1 if code == 0x5001 else 0
            value = _u32(program, _thumb_literal(program, va - base, reg))
            if code == 0x5001:
                value = _u32(program, value - base)
        else:
            value = _thumb_movw(program, va - base, operand)
        if value != code:
            raise FormatError(f"unexpected ICC1 event at 0x{va:x}")
        row = dict(code=code, direction=direction, source=source, anchor_va=va)
        if code in (0x5003, 0x500d, 0x500f):
            row["control_word"] = 2
        events.append(row)
    for va, reg, code in ((0x1c36d28, 4, 0x5001), (0x1c39cea, 1, 0x5005), (0x1c39d3e, 1, 0x5006)):
        if _thumb_movw(post, va - 0x1bf0000, reg) != code:
            raise FormatError("unexpected postboot5 ICC1 event constructor")
    for va, reg, code in ((0x11ed8, 0, 0x5006), (0x115b4, 2, 0x5004),
                          (0x115c0, 2, 0x500c), (0x115d8, 2, 0x500e)):
        if _a32_half(data, _elf_offset(sections, va, 4), reg) != code:
            raise FormatError("unexpected nwa ICC1 dispatch code")
    return dict(node="/dev/icc1", notification_bytes=20, event_bytes=488,
                notification_fields={"pool_u16": 0, "physical_address_u32": 4, "length_u32": 8},
                event_fields={"command_u32": 0, "control_u32": 4}, dfs_socket=peer,
                rtos_tasks={"initialize_va": 0x21ab32, "send_queue_va": 0x21ab4c, "receive_va": 0x21ab88},
                event_parameter_offsets={"0x5001": [0x10, 0x14, 0x18, 0x1c, 0x20, 0x24, 0x28, 0x70, 0x74, 0x78, 0x7c],
                                         "0x5005": [0x28, 0x2c], "0x5007": [0x28, 0x2c],
                                         "0x5009": [0x10], "0x500c": [0x10, 0x14, 0x18, 0x1c, 0x20, 0x22, 0x24, 0x26],
                                         "0x500e": [0x10]},
                transfers=[dict(source_cpu=3, destination_cpu=2, frame_tag=0x8001, pool=1),
                           dict(source_cpu=2, destination_cpu=3, frame_tag=0xc001, pool=0)],
                events=events)


def _icc2_catalog(program, usbd):
    data, sections, plt = usbd
    _check_arm_words(data, (
        (0x1976c, 0xe30c0002), (0x19780, 0xe3a01001), (0x197c8, 0xe3520080, 0xa3a02080),
        (0x1a180, 0xe3510078), (0x1a190, 0x0a000001), (0x1a19c, 0xe5903000),
        (0x1a1ac, 0xe3530017, 0x979ff103, 0xeafffff6),
        (0x1a430, 0xe2801010), (0x1a438, 0xe3a02064),
        (0x1a474, 0xe3a03001), (0x1a480, 0xe584372c, 0xe5845730),
        (0x1d50c, 0xe58d9000, 0xe1a01006, 0xe58d8004, 0xe1a02005, 0xe58d7008,
         0xe28d0010, 0xe58da00c),
    ), sections)
    for address, name in ((0x19790, "CPU_Icc_Write"), (0x197d0, "CPU_Icc_Read"), (0x1a440, "memcpy")):
        _check_plt_call(data, sections, plt, address, name)
    expected = (
        0x1a95c, 0x1a2a0, 0x1ab88, 0x1a69c, 0x1a42c, 0x1abd0, 0x1a6f8, 0x1a78c,
        0x1a820, 0x1a8b4, 0x1a194, 0x1adb8, 0x1a194, 0x1a520, 0x1a584, 0x1a610,
        0x1a4b8, 0x1a194, 0x1a194, 0x1a3b8, 0x1ab34, 0x1a218, 0x1aad8, 0x1a91c,
    )
    table_va, default = 0x1a1b8, 0x1a194
    table = struct.unpack("<24I", region(data, _elf_offset(sections, table_va, 96), 96))
    if table != expected:
        raise FormatError("unexpected usbd ICC2 dispatch table")
    tx = (
        (4, 0x1b9fc, 100, ((0x1b9bc, 0xe3a0a002), (0x1b9d8, 0xe3a03004, 0xe5093de8),
                           (0x1b9e4, 0xe509ade4, 0xe3a02064), (0x1b9f8, 0xe3a01078, 0xebfff80b))),
        (10, 0x19b30, None, ((0x19b08, 0xe3a0100a), (0x19b10, 0xe3a02002),
                             (0x19b1c, 0xe5831090), (0x19b24, 0xe5832094, 0xe3a01078),
                             (0x19b30, 0xebffffbe))),
        (12, 0x19af0, None, ((0x19ad8, 0xe3a0300c, 0xe5843018, 0xe3a01078, 0xe3a03002),
                             (0x19aec, 0xe584301c, 0xebffffce))),
        (17, 0x1d5a8, 8, ((0x1d588, 0xe3a03008, 0xe58d3004, 0xe3a00011),
                          (0x1d5a4, 0xe3a01002, 0xebffffca))),
        (18, 0x1d60c, 8, ((0x1d5f0, 0xe3a02008, 0xe58d2004, 0xe3a00012),
                          (0x1d608, 0xe3a01002, 0xebffffb1))),
    )
    for _, _, _, checks in tx:
        _check_arm_words(data, checks, sections)
    if (_thumb_movw(program, 0x272e9a - 0x130000, 0) != 0xc002
            or _thumb_bl_target(program, 0x272ea0 - 0x130000) != 0x278654 - 0x130000):
        raise FormatError("unexpected RTOS ICC2 frame tag or sender")
    return dict(node="/dev/icc2", frame_bytes=120, usbd_read_limit=128,
                fields={"command_u32": 0, "category_u32": 4, "word_2_u32": 8,
                        "word_3_u32": 12, "parameters": 16},
                open_argument=0xc002, usbd_write_tag=1, rtos_write_tag=0xc002,
                dispatch_va=0x1a180, jump_table_va=table_va, default_va=default,
                incoming=[dict(command=i, target_va=target, dispatched=target != default)
                          for i, target in enumerate(table)],
                command_4_copy=dict(offset=16, bytes=100), observed_reply_category=1,
                proactive_outgoing=[dict(command=code, category=2, call_va=site, copy_bytes=length)
                                    for code, site, length, _ in tx])


def ipc_protocol_catalog(program, post, one, two):
    """Verify MC892 V2.40 protocol anchors from the RTOS segments and rootfs ELFs."""
    def user_elf(fs, path):
        data = fs.read_file(path)
        info = elf_metadata(data)
        if info["machine"] != 40 or info["type"] not in (2, 3):
            raise FormatError(f"unexpected IPC userspace ELF: {path}")
        return data, info["sections"], _arm_plt(data, info)

    def module_sections(name, names):
        path = f"/lib/modules/3.18.18/extra/{name}.ko"
        data = one.read_file(path)
        info = elf_metadata(data)
        if (info["machine"], info["type"]) != (40, 1):
            raise FormatError(f"unexpected IPC module ELF: {path}")
        by_name = {sec["name"]: sec for sec in info["sections"]}
        if set(names).difference(by_name):
            raise FormatError(f"missing IPC module section: {path}")
        return [region(data, by_name[key]["offset"], by_name[key]["size"]) for key in names]

    icc_text, icc_init, icc_data = module_sections("cpu_iccdrv", (".text", ".init.text", ".data"))
    shm_text, shm_data = module_sections("cpu_icsmdrv", (".text", ".data"))
    layout, shared = _ipc_shared_layout(program, struct.unpack_from("<II", icc_data, 4), icc_init,
                                        struct.unpack_from("<II", shm_data, 8))
    _check_arm_words(icc_text, (
        (0x80, 0xe1d030b0), (0x8c, 0xe1d020b2, 0xe2036903),
        (0x870, 0xe1c480b6), (0x8d4, 0xe1a01781, 0xe2811207, 0xe2811c1f),
        (0x92c, 0xe1836612, 0xe58c6000), (0x1570, 0xe5823008),
    ))
    _check_arm_words(icc_init, (
        (0x1ac, 0xe3a03001, 0xe081e00e, 0xe5ce3004), (0x1c4, 0xe3a0000e),
        (0x1f4, 0xebfffffe, 0xe2505000, 0x1a000008),
        (0x27c, 0xe3a03002, 0xe081e00e, 0xe5ce3004),
    ))
    _check_arm_words(shm_text, (
        (0x100, 0xe1953f9f), (0x110, 0x01852f93), (0x11c, 0xf57ff05f),
        (0x19c, 0xe1c890b0), (0x1b0, 0xe5883004, 0xe5963004, 0xe5883008),
        (0x1c0, 0xf57ff05f, 0xe3a0c000, 0xe583c000, 0xf57ff05f), (0x264, 0xfe002200),
    ))
    libicc = user_elf(one, "/usr/pvc/lib/libicc.so")
    libicsm = user_elf(one, "/usr/pvc/lib/libicsm.so")
    lib_data, lib_sections, lib_plt = libicsm
    _check_plt_call(lib_data, lib_sections, lib_plt, 0x41c109c0, "open")
    if b"/dev/mem\0" not in lib_data or "mmap" not in lib_plt.values():
        raise FormatError("missing ICSM userspace mapping anchors")
    nwa = user_elf(one, "/usr/pvc/bin/nwa")
    ioctls = _ipc_ioctls(icc_text, shm_text, libicc, libicsm)
    ioctls.append(dict(node="/dev/icc1-15", operation="stop_with_marker", code=0x5c04,
                       argument_bytes=4, marker=0x11111111, user_call_va=0x125c8,
                       driver_text_offset=0x16e0))
    return dict(status="DISASM_VERIFIED", hardware="NOT_RUN", icc=layout, icsm=shared, ioctls=ioctls,
                icc1=_icc1_catalog(program, post, nwa, user_elf(one, "/usr/pvc/bin/dfs")),
                icc2=_icc2_catalog(program, user_elf(two, "/usr/pvc/bin/usbd")))


def _ptpip_evidence(data):
    # These are offsets in the verified Linux ELF, not runtime addresses.
    info = elf_metadata(data)
    text = next(s for s in info["sections"] if s["name"] == ".text")
    sections, plt = info["sections"], _arm_plt(data, info)
    base = text["offset"] + 0x1652c - text["address"]
    words = struct.unpack("<16I", region(data, base, 64))
    _check_arm_words(data, (
        (0x164a0, 0xe3a04001), (0x164a8, 0xe3a00002, 0xe1a01004, 0xe3a02000),
        (0x16528, 0xe3a03000),
    ), sections)
    if words[1:10] != (0xe58d3014, 0xe3a04002, 0xe58d3018, 0xe1a00005, 0xe58d301c,
                        0xe28d1010, 0xe1cd41b0, 0xe3a02010, 0xe1cdc1b2):
        raise FormatError("PTP/IP listener instructions differ from V2.40")
    for address, name in ((0x164b8, "socket"), (0x16554, "bind"), (0x16568, "listen")):
        _check_plt_call(data, sections, plt, address, name)
    encoded = _a32_half(data, base, 12)
    port = int.from_bytes(encoded.to_bytes(2, "little"), "big")
    if port != 15740:
        raise FormatError("unexpected V2.40 PTP/IP listener port")
    listener = dict(status="DISASM_VERIFIED", transport="TCP/IPv4", address="0.0.0.0", port=port,
                    address_zero_store_file_offset=base + 4,
                    movw_file_offset=base, bind_call_file_offset=base + 40,
                    listen_call_file_offset=base + 60, live_connection="NOT_RUN")
    # The send path constructs two LE u32 on the stack and passes that buffer to send().
    off = text["offset"] + 0x18330 - text["address"]
    words = struct.unpack("<15I", region(data, off, 60))
    if (words[0] != 0xe28d4008 or words[1] & 0xffffff00 != 0xe3a03000
            or words[2] != 0xe58d3004 or words[5] != 0xe3a05008 or words[6] != 0xe5245008
            or words[11:15] != (0xe1a0100d, 0xe1a02005, 0xe3a03000, 0xebffe338)):
        raise FormatError("PTP/IP probe-response instructions differ from V2.40")
    size, kind = words[5] & 255, words[1] & 255
    probe = dict(status="DISASM_VERIFIED", offset=off, send_call_offset=off + 56,
                 length=size, packet_type=kind, bytes_le=struct.pack("<II", size, kind).hex(" "),
                 capture="NOT_RUN")
    return listener, probe


def _fs_summary(fs):
    return dict(wrapper=fs.wrapper, compression_id=fs.compression,
                codec={1: "zlib", 3: "LZO1X"}[fs.compression], block_size=fs.block_size,
                bytes_used=fs.bytes_used, fragments=fs.fragment_count,
                superblock_inodes=fs.inode_count, unique_inodes=len(fs._refs),
                path_count=len(fs.entries), export_checked=fs.export_checked,
                kinds=dict(Counter(n.kind for n in fs.entries.values())),
                modules=[r for r in fs.listing() if r["path"].endswith(".ko")])


def _driver_inventory(kernel, filesystems):
    modules = {partition: [row["path"] for row in fs["modules"] if row["kind"] == "file"]
               for partition, fs in filesystems.items()}
    names = [(f"{partition}:{path}", Path(path).stem.replace("-", "_"))
             for partition, paths in modules.items() for path in paths]
    required = {"dwc3", "dwc3_pvc03v", "g_ffs", "u_serial", "usb_f_fs", "usb_f_acm",
                "libcomposite", "configfs", "usb_mem", "pvc_sdio", "mtk_hif_sdio", "wlan_gen3",
                "mtk_stp_bt", "mtk_stp_sdio", "mtk_stp_wmt", "mtk_wmt_wifi"}
    families = {}
    for family, pattern in DRIVER_FAMILIES.items():
        symbols = kernel["driver_family_symbols"][family]
        matches = [path for path, name in names if re.match(pattern, name)]
        families[family] = dict(status="PRESENT" if symbols or matches else "NOT_FOUND",
                                kallsyms=symbols, modules=matches)
    return dict(status="OFFLINE_VERIFIED", module_counts={k: len(v) for k, v in modules.items()},
                transport_modules=[path for path, name in names if name in required],
                driver_families=families)


def summarize(parts):
    one, two = (SquashFS(parts[k]) for k in ROOTFS)
    filesystems = {name: _fs_summary(fs) for name, fs in zip(ROOTFS, (one, two))}
    kernel = kernel_summary(parts["zimage"])
    mounts = {p: node.target.removeprefix("/mnt/rfs2") for p, node in one.entries.items()
              if node.kind == "symlink" and node.target.startswith("/mnt/rfs2/")}
    post = parts["postboot5"]
    xml = one.read_file("/etc/menuxml/MC892_allmenu.xml")
    listener, probe = _ptpip_evidence(two.read_file("/usr/pvc/bin/ptpip"))
    protocol = ipc_protocol_catalog(parts["program"], post, one, two)
    protocol["ptpip_listener"] = listener
    wave4 = dict(qemu="NOT_RUN", camera="NOT_RUN", preferred="DIAG_SHIM",
                 guest_endpoint=dict(address="127.0.0.1", port=listener["port"]),
                 routes=["DIAG_SHIM", "DWC3_PERIPHERAL", "SDIO_WLAN", "PCIE_NIC"],
                 slirp_alone="REQUIRES_GUEST_NIC")
    usbd = two.read_file("/usr/pvc/bin/usbd")
    descriptors, string_tables = functionfs_descriptors(usbd), functionfs_strings(usbd)
    operations = standard_ptp_prefixes(post)
    capabilities = ptp_capability_evidence(post, operations)
    mnt = mnt_interface_evidence(usbd, descriptors, string_tables)
    mnt["pid_binding"] = mnt_pid_evidence(post, capabilities, mnt)
    binaries = {}
    for fs, paths in (
            (one, {
                "/usr/pvc/bin/nwa": ("/etc/init.d/netstart", "/etc/init.d/usbdevstart",
                                     "/dev/pvc_pci_power", "/tmp/unix_sockstream_nwa"),
                "/usr/pvc/bin/pcictrl": ("/tmp/unix_sockstream_nwa",),
                "/usr/pvc/lib/libicc.so": ("/dev/icc0", "/dev/icc"),
                "/usr/pvc/lib/libicsm.so": ("/dev/icsm",),
                "/etc/www/cam.fcgi": ("/tmp/unix_sockstream_psm_cgi",),
            }),
            (two, {
                "/usr/pvc/bin/psm": ("/usr/pvc/bin/ptpip", "/tmp/unix_sockstream_ptpip",
                                     "/tmp/unix_sockstream_psm_cgi", "cam.cgi?mode=getstate",
                                     "cam.cgi?mode=getinfo&type=capability", "cam.cgi?mode=startstream",
                                     "<camrply><result>%s</result></camrply>"),
                "/usr/pvc/bin/ptpip": ("/tmp/unix_sockstream_ptpip",),
                "/usr/pvc/bin/usbd": ("/etc/init.d/usbgadget", "/tmp/usbgadget.conf",
                                      "idVendor=%", "idProduct=%", "/tmp/ptp", "/tmp/msc"),
            })):
        label = "rootfs1" if fs is one else "rootfs2"
        for path, strings in paths.items():
            binaries[label + ":" + path] = _linux_elf_evidence(fs, path, strings)
    boot_paths = {
        "/etc/inittab": ("initdefault", "sysinit", "rcS", "pcistart"),
        "/etc/init.d/rcS": ("S??*", ". $i", "$i start"),
        "/etc/init.d/S02-mount": ("mount ", "/usr/pvc/etc/network/run"),
        "/etc/init.d/S03-modules": ("modprobe $module", "load_from_file /etc/modules",
                                    "find /etc/modules.d"),
        "/etc/init.d/S10-ifup": ("./nwa",),
        "/etc/init.d/S20urandom": ("-c /dev/urandom", "read-only file system"),
        "/etc/init.d/pcistart": ("cd ", "./pcictrl"),
        "/etc/init.d/netstart": ("mount ", "cd ", "./net"),
        "/etc/init.d/usbdevstart": ("cd ", "./usbd"),
        "/etc/init.d/wifidevstart": ("ifconfig ", "/etc/init.d/lighttpd start"),
    }
    gadget = "/etc/init.d/usbgadget"
    gfx = one.read_file(gadget)
    defaults = {key.decode(): int(value, 0) for key, value in re.findall(
        rb"(?m)^(idVendor|idProduct|bcdUsb|bcdDevice)=(0x[0-9a-fA-F]+)\s*$", gfx)}
    drivers = {}
    for name in ("cpu_iccdrv", "cpu_icsmdrv", "pvc_pci_power"):
        path = f"/lib/modules/3.18.18/extra/{name}.ko"
        data = one.read_file(path)
        info = elf_metadata(data)
        section = next(sec for sec in info["sections"] if sec["name"] == ".modinfo")
        fields = region(data, section["offset"], section["size"]).split(b"\0")
        drivers[path] = [v.decode("ascii", "replace") for v in fields
                         if v.startswith((b"description=", b"vermagic=", b"depends="))]
    return dict(model="MC892", version="2.40", source="OFFLINE_VERIFIED", hardware="NOT_RUN",
                segments={k: dict(size=len(v), sha256=upd.sha256(v)) for k, v in parts.items()},
                kernel=kernel, device_tree=dtb_summary(parts["dtb"]), filesystems=filesystems,
                driver_inventory=_driver_inventory(kernel, filesystems),
                rfs2_links=dict(count=len(mounts), absent_targets=[
                    p for p, target in mounts.items() if target not in two.entries]),
                boot={p: _script_evidence(one, p, needles) for p, needles in boot_paths.items()},
                menu=menu_summary(xml), elf=binaries,
                ipc=dict(modules_file=one.read_file("/etc/modules").decode().splitlines(),
                         modules=drivers, nodes=[row for row in one.listing()
                             if re.fullmatch(r"/dev/(icc[0-9]+|icsm|pvc_pci_power)", row["path"])],
                         channel_map=icc_channel_map(one, two), protocol_catalog=protocol,
                         runtime_mailbox="UNKNOWN"),
                http=dict(config=_script_evidence(one, "/etc/lighttpd.conf",
                          ("document-root", '"/cam.cgi"', '"socket"', '"bin-path"')),
                          hardware="NOT_RUN"),
                usb=dict(wire_tables={k: usb_wire_tables(parts[k]) for k in ("program", "postboot5")},
                         program_strings=_anchors(parts["program"], ("Panasonic", "DC-S1", "S1___")),
                         id_arguments=usb_id_arguments(post), configfs_defaults=defaults,
                         configfs_source=gadget,
                         configfs_lines=_script_evidence(one, gadget, (
                             "idVendor", "idProduct", ". $2", "mount -t functionfs")),
                         functionfs_source="rootfs2:/usr/pvc/bin/usbd",
                         functionfs=descriptors, functionfs_strings=string_tables,
                         mnt=mnt, still_imaging_mode=still_imaging_pid_evidence(
                             post, usbd, mnt["pid_binding"], descriptors, string_tables),
                         live_pid_mode_binding="NOT_RUN"),
                tether=dict(standard_operation_tables=operations, capabilities=capabilities,
                            extensions=ptp_extension_evidence(post, operations),
                            postboot5_strings=_anchors(post, (
                                "netmw_ptp_Session_Establish_cb", "netmw_ptp_Operation_Request_cb",
                                "netmw_ptp_Operation_Response_cb", "netmw_ptp_Data_Send_Complete_cb",
                                "netmw_ptp_Data_Recv_Complete_cb", "v_PTP_GetDevicePropDesc_DataSet",
                                "USB_ptp_notify_rcv_Res_GetDevicePropDesc",
                                "v_PTP_Leica_Req_ObjTrnsRedy")),
                            ptpip_listener=listener, ptpip_probe_response=probe, wave4=wave4,
                            usb_response_capture="NOT_RUN"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--firmware", type=Path, help="S1___V24.zip or its UPD member")
    source.add_argument("--image", type=Path, help="raw or gzip-wrapped SquashFS image")
    parser.add_argument("--key-file", type=Path, help="external key file for UPD input")
    parser.add_argument("--part", choices=ROOTFS, help="UPD filesystem (default: rootfs1)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("summary", help="static MC892 Linux, USB, IPC and tether evidence as JSON")
    commands.add_parser("list", help="all image paths, including directories, devices and symlinks")
    for name, help_text in (("read", "write one regular file verbatim to stdout"),
                            ("elf", "show ELF headers, libraries and dynamic symbols as JSON")):
        commands.add_parser(name, help=help_text).add_argument("path", help="path inside the image")
    args = parser.parse_args(argv)
    if args.image is None and args.key_file is None:
        parser.error("UPD input requires --key-file")
    if args.image is not None and (args.part or args.key_file):
        parser.error("--part and --key-file apply to UPD input only")
    if args.command == "summary" and (args.image or args.part):
        parser.error("summary needs the complete MC892 firmware input")
    try:
        firmware = args.firmware or default_firmware()
        if args.command == "summary":
            result = summarize(read_segments(firmware, args.key_file))
        else:
            part = args.part or "rootfs1"
            data = (args.image.read_bytes() if args.image is not None
                    else read_segments(firmware, args.key_file, (part,))[part])
            fs = SquashFS(data)
            if args.command == "read":
                sys.stdout.buffer.write(fs.read_file(args.path))
                return 0
            result = fs.listing() if args.command == "list" else elf_metadata(fs.read_file(args.path))
        print(json.dumps(result, ensure_ascii=True, indent=2))
    except (OSError, ValueError, BadZipFile, ElementTree.ParseError, EOFError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
