#!/usr/bin/env python3
"""Construct the disposable MC892 read-only NAND fixture from the pinned retail UPD."""
from argparse import ArgumentParser
import os
from pathlib import Path
import struct
import sys
from tempfile import NamedTemporaryFile

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from s1_soc_re import stock

DATA = 2048
PAGE = 2112
PAGES = 65536
PPB = 64
BLOCK = PPB * DATA
SIZE = PAGE * PAGES
SECTORS = (0, 534, 1060, 1586)
ERASED = b'\xff' * DATA
BOOT = bytes.fromhex('c9 ff 40 00 00 02 03')
CHAIN = bytes.fromhex('c9 ff 92 00 ff 02 03')
# Metadata-only fixtures for the two empty, mutually linked bad-block tables.
BBT = {2: bytes.fromhex('bb ff 03 00 00 ff'), 3: bytes.fromhex('bb ff 02 00 00 ff')}
# Offsets are relative to the MC892 plaintext component, before physical encoding.
# Normal board verification runs stock. These opt-in controls isolate physical
# retention and analog calibration independently when experimenting with a device model.
SHIMS = {
    'cold-read': ('loader2', 0x1960, bytes.fromhex('0300000a'), bytes.fromhex('0000a0e1')),
    'phy-result': ('loader2', 0x2932, bytes.fromhex('68b1'), bytes.fromhex('0de0')),
}


def with_shims(parts, selected):
    result = parts.copy()
    for choice in selected:
        name, offset, before, after = SHIMS[choice]
        payload = result[name]
        if payload[offset:offset+len(before)] != before:
            raise ValueError(f'{choice}: unexpected stock instruction')
        result[name] = payload[:offset] + after + payload[offset+len(before):]
    return result


def encode_page(data, oob):
    if len(data) > DATA or len(oob) > 8:
        raise ValueError('NAND data or user spare overflow')
    data = data.ljust(DATA, b'\xff')
    page = bytearray(b'\xff') * PAGE
    for i, start in enumerate(SECTORS):
        page[start:start+512] = data[512*i:512*(i+1)]
    page[512:512+len(oob)] = oob
    return page


def page_parts(page):
    if len(page) != PAGE:
        raise ValueError('truncated physical page')
    return b''.join(page[s:s+512] for s in SECTORS), page[512:520]


def pages(parts, rows):
    """Emit each physical page once, padding actual MC892 p14 holes with erased bytes."""
    if len(rows) != 53 or parts.keys() != rows.keys():
        raise ValueError('incomplete MC892 manifest')
    bootnames = ('loader1','loader2','loader3')
    if [len(parts[n]) for n in bootnames] != [2*DATA,19*DATA,24*DATA]:
        raise ValueError('unexpected boot component sizes')
    program_start = rows['program']['p14'] // DATA
    resource = rows['postboot1']['p14']
    if program_start != 4*PPB or resource != rows['storage']['p14'] or resource % BLOCK:
        raise ValueError('unexpected MC892 storage anchors')
    first_resource = resource // DATA
    occupied = {}
    for name, row in rows.items():
        if row['bytes'] != len(parts[name]):
            raise ValueError(f'{name}: manifest size mismatch')
        if name in bootnames or not row['bytes']:
            continue
        address = row['p14']
        if (address % DATA or address + row['bytes'] > PAGES*DATA or
            (name != 'program' and address < resource)):
            raise ValueError(f'{name}: invalid component placement')
        for i in range(0,row['bytes'],DATA):
            pg = (address+i)//DATA
            if pg in occupied:
                raise ValueError('overlapping components')
            occupied[pg] = (name,i)
    for name, first in zip(('loader1',)*4 + ('loader2','loader3'), (0,2,4,6,8,27)):
        for i in range(0,len(parts[name]),DATA):
            occupied[first+i//DATA] = (name,i)
    resource_blocks = {pg//PPB for pg in occupied if pg >= first_resource}
    empty = bytes([255])*PAGE
    for pg in range(PAGES):
        block, within = divmod(pg,PPB)
        item = occupied.get(pg)
        data = ERASED if item is None else parts[item[0]][item[1]:item[1]+DATA]
        if pg < 2*PPB:
            spare = BOOT if pg < 8 else CHAIN
        elif block in BBT and within == 0:
            data, spare = b'\x00\x03', BBT[block]
        elif item and item[0] == 'program':
            spare = b'\x59\xff' + struct.pack('>H',(pg-program_start)//PPB)
        elif block in resource_blocks:
            spare = b'\xdd\xff' + struct.pack('>H',block-first_resource//PPB)
        else:
            yield empty
            continue
        yield encode_page(data,spare)


def build(output, firmware=None, shims=()):
    # Exclusive publication protects the input, existing images and symlinks on retries.
    output = Path(output)
    if os.path.lexists(output):
        raise FileExistsError(f'output exists: {output}')
    parts, rows = stock(firmware=firmware)
    with NamedTemporaryFile(dir=output.parent,prefix='.mc892-nand-') as tmp:
        for page in pages(with_shims(parts,shims),rows):
            tmp.write(page)
        if tmp.tell() != SIZE:
            raise ValueError('incomplete physical NAND')
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name,output)
    return SIZE


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('-o','--out',required=True,type=Path)
    parser.add_argument('--firmware',type=Path)
    parser.add_argument('--shim', choices=tuple(SHIMS), action='append', default=[])
    args = parser.parse_args()
    print(f'{build(args.out,args.firmware,args.shim)} bytes, {PAGES} physical pages')


if __name__ == '__main__':
    main()
