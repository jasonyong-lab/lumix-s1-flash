"""Package the BIS ROM's accepted SSP0 download for a local H8S simulator."""

import argparse
import base64
from pathlib import Path
import struct

from qemu.mc892_screen import send_control


ELF_HEADER = struct.Struct(">16sHHIIIIIHHHHHH")
PROGRAM_HEADER = struct.Struct(">8I")
SECTION_HEADER = struct.Struct(">10I")
WINDOWS = (
    (0x200, 0xFE00, b".text", 5, 6),
    (0xFFD000, 0x1000, b".ffd000", 6, 3),
    (0xFFE000, 0x1000, b".ffe000", 5, 6),
)


def build_h8s_elf(image):
    """Wrap the three downloaded windows without adding boot parameters."""
    if not isinstance(image, dict):
        raise ValueError("invalid BIS boot image")
    windows = image.get("windows")
    entry = image.get("entry")
    if entry != WINDOWS[0][0] or not isinstance(windows, list) or len(windows) != len(WINDOWS):
        raise ValueError("invalid BIS boot image")

    programs = []
    sections = [bytes(SECTION_HEADER.size)]
    strings = bytearray(b"\0")
    payload = bytearray()
    first_offset = ELF_HEADER.size + len(WINDOWS) * PROGRAM_HEADER.size
    for window, (address, capacity, label, program_flags, section_flags) in zip(windows, WINDOWS):
        if not isinstance(window, dict) or window.get("address") != address:
            raise ValueError(f"expected BIS window {address:#x}")
        encoded = window.get("data")
        if not isinstance(encoded, str) or len(encoded) > 4 * ((capacity + 2) // 3):
            raise ValueError(f"invalid data for BIS window {address:#x}")
        data = base64.b64decode(encoded, validate=True)
        if not data or len(data) % 4 or len(data) > capacity:
            raise ValueError(f"invalid size for BIS window {address:#x}")

        offset = first_offset + len(payload)
        programs.append(PROGRAM_HEADER.pack(
            1, offset, address, address, len(data), len(data), program_flags, 1))
        sections.append(SECTION_HEADER.pack(
            len(strings), 1, section_flags, address, offset, len(data), 0, 0, 1, 0))
        payload.extend(data)
        strings.extend(label + b"\0")

    names_offset = first_offset + len(payload)
    names_index = len(sections)
    names_label = len(strings)
    strings.extend(b".shstrtab\0")
    sections.append(SECTION_HEADER.pack(
        names_label, 3, 0, 0, names_offset, len(strings), 0, 0, 1, 0))
    payload.extend(strings)
    payload.extend(b"\0" * (-(first_offset + len(payload)) % 4))
    table_offset = first_offset + len(payload)
    ident = b"\x7fELF\x01\x02\x01".ljust(16, b"\0")
    # EM_H8_300 with the GNU H8S machine flag.
    header = ELF_HEADER.pack(
        ident, 2, 46, 1, entry, ELF_HEADER.size, table_offset, 0x820000, ELF_HEADER.size,
        PROGRAM_HEADER.size, len(programs), SECTION_HEADER.size, len(sections), names_index)
    return header + b"".join(programs) + payload + b"".join(sections)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("socket", type=Path, help="Unix QMP socket after the BIS E2 launch")
    parser.add_argument("output", type=Path, help="new ELF destination")
    args = parser.parse_args(argv)

    try:
        request = {"execute": "qom-get", "id": "mc892-bis-image",
                   "arguments": {"path": "/machine/mc892-bis", "property": "boot-image"}}
        reply = send_control(args.socket, request, reply_limit=128 * 1024)
        data = build_h8s_elf(reply["return"])
        with args.output.open("xb") as output:
            output.write(data)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
