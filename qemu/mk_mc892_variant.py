#!/usr/bin/env python3
"""Build a disposable MC892 NAND with plaintext component byte replacements."""

from argparse import ArgumentParser, ArgumentTypeError
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile


ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))

from qemu.mk_mc892_flash import PAGES, SIZE, pages
from s1_soc_re import stock


def parse_patch(spec):
    """Parse a component-relative offset in decimal or 0x-prefixed hex."""
    try:
        name, offset, replacement = spec.split(":")
        offset = int(offset, 0)
        if not name or offset < 0 or not re.fullmatch(r"[0-9a-fA-F]+", replacement):
            raise ValueError
        return name, offset, bytes.fromhex(replacement)
    except ValueError:
        raise ArgumentTypeError(
            "expected COMPONENT:OFFSET:HEX with a nonnegative offset and whole bytes"
        ) from None


def apply_patches(parts, patches):
    """Replace equally sized ranges in CLI order, leaving the source parts intact."""
    result = parts.copy()
    for name, offset, replacement in patches:
        if name not in result:
            raise ValueError(f"unknown component: {name}")
        payload = result[name]
        end = offset + len(replacement)
        if offset < 0 or not replacement or end > len(payload):
            raise ValueError(f"{name}: patch outside component at offset {offset:#x}")
        result[name] = payload[:offset] + replacement + payload[end:]
    return result


def build(output, firmware=None, patches=()):
    output = Path(output).expanduser().absolute()
    if output.resolve().is_relative_to(ROOT) or output.parent.resolve().is_relative_to(ROOT):
        raise ValueError("output must be outside the repository")
    if os.path.lexists(output):
        raise FileExistsError(f"output exists: {output}")
    parts, rows = stock(firmware=firmware)
    parts = apply_patches(parts, patches)
    with NamedTemporaryFile(dir=output.parent, prefix=".mc892-variant-") as tmp:
        for page in pages(parts, rows):
            tmp.write(page)
        if tmp.tell() != SIZE:
            raise ValueError("incomplete physical NAND")
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, output)
    return SIZE


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--out", required=True, type=Path, help="new file outside the repository")
    parser.add_argument("--firmware", type=Path)
    parser.add_argument("--patch", type=parse_patch, action="append", default=[],
                        metavar="COMPONENT:OFFSET:HEX")
    args = parser.parse_args()
    try:
        size = build(args.out, args.firmware, args.patch)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"{size} bytes, {PAGES} physical pages")


if __name__ == "__main__":
    main()
