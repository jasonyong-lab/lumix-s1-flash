#!/usr/bin/env python3
"""Compare one MC892 firmware function across two image variants on the same inputs.

The fixture runs the stock CRC32 wrapper (VA 0x587938) inside QEMU
(``-M none -cpu cortex-a7``) over four fixed inputs, using the ``program``
slices that ``s1_hle_runner`` already validates. Each run differs only in the
``program`` bytes handed to the guest:

``A`` stock                     -> reference numbers
``B`` one bit flipped in the IEEE CRC32 table entry 1 (``program + 0xB4D44C``)
``C`` one bit flipped in the SHA-256 K table (``program + 0xB4D848``, control)

``C`` must reproduce ``A`` byte for byte: it proves the difference in ``B``
comes from that table, not from "the image was modified". The expected numbers
are also what the regression asserts in ``test_re_qemu_boot`` for the stock
case (``48830b6a`` for the 90,225,664 B container payload).

Usage::

    python -B qemu/table_diff.py --out build/table-diff          # records JSON
    python -B qemu/table_diff.py --out ... --qemu /usr/bin/qemu-system-arm
"""
import json
import struct
import sys
import zlib
from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qemu import s1_hle_runner as hle

CRC_TABLE_ENTRY = 0xB4D44C      # program offset; stock bytes 96 30 07 77 (0x77073096)
SHA_TABLE_HEAD = 0xB4D848       # program offset; stock bytes 98 2f 8a 42 (0x428A2F98)
STOCK_PAYLOAD_CRC = '48830b6a'  # program component's own CRC over the container payload


def run(parts, payload, qemu, timeout=180):
    """Return one row per CRC input with the guest's status and output word."""
    cases = hle.crc_inputs(payload)
    with TemporaryDirectory(prefix='mc892-table-diff-') as tmp:
        work = Path(tmp)
        opts = {'cwd': work, 'env': {'PATH': '/usr/bin:/bin', 'TMPDIR': tmp},
                'stdin': None, 'capture_output': True, 'check': True}
        images = []
        for label, name, start, end, address, _digest in hle.SLICES:
            (work / (label + '.raw')).write_bytes(parts[name][start:end])
            images.append((label + '.raw', address))
        (work / 'fixtures.raw').write_bytes(b'123456789' + hle.RAMP)
        images.append(('fixtures.raw', 0xE00000))
        (work / 'update.payload').write_bytes(payload)
        images.append(('update.payload', 0x1000000))
        raw = hle._guest(qemu, opts, hle.harness(cases), 0x10000, '128M', images,
                         hle.EXPECTED_PCS, timeout)
    rows = []
    for index, (name, _address, data) in enumerate(cases):
        status, value = struct.unpack_from('<2I', raw, 65544 + 8 * index)
        rows.append({'input': name, 'bytes': len(data), 'return_code': status,
                     'qemu_crc32': f'{value:08x}', 'python_crc32': f'{zlib.crc32(data):08x}'})
    return rows


def variant(parts, offset, flip=0x01):
    """Flip one bit at a component offset and report the byte transition."""
    program = bytearray(parts['program'])
    before = program[offset]
    program[offset] = before ^ flip
    patched = dict(parts)
    patched['program'] = bytes(program)
    return patched, f'{before:02x}->{program[offset]:02x}'


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True, help='new evidence directory')
    parser.add_argument('--qemu', default=str(hle.find_qemu()),
                        help='QEMU 11.1.3 executable used for the slices')
    parser.add_argument('--timeout', type=float, default=180)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    meta, rows, parts, payload = hle.load_sample(hle.FIRMWARE[1], hle.KEY_FILE,
                                                 ('loader3', 'program'))
    report = {'qemu': args.qemu, 'program_sha256_stock': rows['program']['sha256'], 'cases': {}}
    with payload:
        report['cases']['A_stock'] = run(parts, payload, args.qemu, args.timeout)
        crc_parts, crc_transition = variant(parts, CRC_TABLE_ENTRY)
        report['patch_B'] = {'offset': hex(CRC_TABLE_ENTRY), 'byte': crc_transition}
        report['cases']['B_crc_table'] = run(crc_parts, payload, args.qemu, args.timeout)
        sha_parts, sha_transition = variant(parts, SHA_TABLE_HEAD)
        report['patch_control'] = {'offset': hex(SHA_TABLE_HEAD), 'byte': sha_transition}
        report['cases']['C_sha_table'] = run(sha_parts, payload, args.qemu, args.timeout)
    stock = {row['input']: row['qemu_crc32'] for row in report['cases']['A_stock']}
    control = {row['input']: row['qemu_crc32'] for row in report['cases']['C_sha_table']}
    patched = {row['input']: row['qemu_crc32'] for row in report['cases']['B_crc_table']}
    report['verdict'] = {
        'stock_payload_crc32': stock['upd_payload'],
        'stock_matches_reference': stock['upd_payload'] == STOCK_PAYLOAD_CRC,
        'control_identical': control == stock,
        'patched_changed_inputs': sorted(name for name in stock if patched[name] != stock[name]),
        'patched_unchanged_inputs': sorted(name for name in stock if patched[name] == stock[name]),
    }
    (args.out / 'table-diff.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report['verdict'], indent=2))
    for label, run_rows in report['cases'].items():
        print(label, [(row['input'], row['qemu_crc32']) for row in run_rows])


if __name__ == '__main__':
    main()
