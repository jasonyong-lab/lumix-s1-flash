"""Build and validate freestanding Cortex-A7 Thumb-2 MC892 plugins."""

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
HEADER = struct.Struct("<8sHH12s6I")
MAGIC = b"MC892PLG"
FIRMWARE_ID = b"MC892_V240"
ABI_VERSION = 1
RESULT_STRUCT, RESULT_SIZE, RING_CAPACITY = 0x3154524D, 784, 32
CAP_HUD, CAP_LUT, CAP_VIDEO = 1, 2, 8
CAP_MASK = CAP_HUD | CAP_LUT | CAP_VIDEO
MAX_IMAGE = 16 * 1024
MAX_BSS = 16 * 1024
MAX_FOOTPRINT = MAX_IMAGE + MAX_BSS
REBASE = 0x20001000


@dataclass(frozen=True)
class PluginHeader:
    image_size: int
    entry_offset: int
    bss_size: int
    caps: int
    result_struct: int
    result_size: int


def validate_image(image):
    if not HEADER.size + 2 <= len(image) <= MAX_IMAGE:
        raise ValueError("invalid plugin image size")
    magic, abi, size, firmware, *fields = HEADER.unpack_from(image)
    if (magic, abi, size, firmware.rstrip(b"\0")) != (MAGIC, ABI_VERSION, HEADER.size, FIRMWARE_ID):
        raise ValueError("invalid plugin magic, ABI or firmware ID")
    header = PluginHeader(*fields)
    if header.image_size != len(image) or header.image_size % 16:
        raise ValueError("plugin length or image alignment disagrees with header")
    offset = header.entry_offset & ~1
    if not header.entry_offset & 1 or not HEADER.size <= offset <= len(image) - 2:
        raise ValueError("plugin entry must be a bounded Thumb offset")
    if header.bss_size > MAX_BSS or header.bss_size % 16 or len(image) + header.bss_size > MAX_FOOTPRINT:
        raise ValueError("plugin BSS exceeds limit or is misaligned")
    if not header.caps or header.caps & ~CAP_MASK:
        raise ValueError("unsupported plugin capabilities")
    if (header.result_struct, header.result_size) != (RESULT_STRUCT, RESULT_SIZE):
        raise ValueError("unsupported plugin result layout")
    return header


def read_image(path):
    with Path(path).open("rb") as stream:
        image = stream.read(MAX_IMAGE + 1)
    return image, validate_image(image)


def _tool(tool, *args, cwd):
    process = subprocess.run([f"arm-none-eabi-{tool}", *map(str, args)], cwd=cwd,
                             capture_output=True, text=True, timeout=30,
                             env={**os.environ, "LC_ALL": "C"})
    if process.returncode:
        raise ValueError(f"arm-none-eabi-{tool} failed\n{process.stderr.rstrip()}")
    return process.stdout


def _flat_link(directory, base, name):
    elf, binary, cap = (f"{name}.{suffix}" for suffix in ("elf", "bin", "caps"))
    _tool("ld", f"--defsym=MC892_LINK_BASE={base}", "-T", HERE / "plugin.ld",
          "--build-id=none", "--no-undefined", "--fatal-warnings", "--no-warn-rwx-segments",
          "--gc-sections", f"-Map={name}.map", "-o", elf, "plugin.o", cwd=directory)
    if _tool("nm", "--undefined-only", elf, cwd=directory).strip():
        raise ValueError("linked plugin has undefined symbols")
    if "There are no relocations" not in _tool("readelf", "-rW", elf, cwd=directory):
        raise ValueError("linked plugin contains unresolved relocations")
    symbols = {}
    for row in _tool("nm", "-P", elf, cwd=directory).splitlines():
        symbol, _, value, *_ = row.split()
        symbols[symbol] = int(value, 16)
    data = (directory / elf).read_bytes()
    if data[:7] != b"\x7fELF\x01\x01\x01" or struct.unpack_from("<HH", data, 16) != (2, 40):
        raise ValueError("expected a little-endian ARM executable")
    entry, = struct.unpack_from("<I", data, 24)
    if not entry & 1 or (entry & ~1) != base or symbols.get("mc892_plugin_entry") != base:
        raise ValueError("ELF entry must be the first Thumb function")
    _tool("objcopy", "-O", "binary", elf, binary, cwd=directory)
    _tool("objcopy", "--dump-section", f".mc892_caps={cap}", elf, cwd=directory)
    with (directory / binary).open("rb") as stream:
        payload = stream.read(MAX_IMAGE + 1)
    end = symbols["__image_end"]
    if (symbols["__image_start"] != base or end - base != len(payload) or
            len(payload) + HEADER.size > MAX_IMAGE):
        raise ValueError("flat plugin code/data exceeds limit or has an unexpected layout")
    caps, = struct.unpack("<I", (directory / cap).read_bytes())
    return payload, entry - base, symbols["__bss_end"] - end, caps


def build(source, output_directory):
    source, output_directory = Path(source).resolve(), Path(output_directory).resolve()
    if source.suffix != ".c" or not source.is_file():
        raise ValueError("expected one plugin .c file")
    with tempfile.TemporaryDirectory(prefix="mc892-plugin-") as work:
        work = Path(work)
        _tool("gcc", "-c", "-std=c11", "-Os", "-mcpu=cortex-a7", "-mthumb", "-mfloat-abi=soft",
              "-fPIC", "-ffreestanding", "-nostdlib", "-ffunction-sections", "-fdata-sections",
              "-fvisibility=hidden", "-fno-stack-protector", "-fno-unwind-tables",
              "-fno-asynchronous-unwind-tables", "-fno-ident", "-Wall", "-Wextra", "-Werror",
              f"-ffile-prefix-map={source.parent}=.", "-I", HERE, source, "-o", "plugin.o", cwd=work)
        first = _flat_link(work, 0, "plugin")
        if _flat_link(work, REBASE, "rebase") != first:
            raise ValueError("plugin has base-dependent bytes (for example, an absolute data pointer)")
        payload, entry, bss_size, caps = first
        image = HEADER.pack(MAGIC, ABI_VERSION, HEADER.size, FIRMWARE_ID, HEADER.size + len(payload),
                            HEADER.size + entry, bss_size, caps, RESULT_STRUCT, RESULT_SIZE) + payload
        header = validate_image(image)
        output_directory.mkdir(parents=True, exist_ok=True)
        files = {}
        for suffix, data in (("mc892p", image), ("elf", (work / "plugin.elf").read_bytes()),
                             ("map", (work / "plugin.map").read_bytes())):
            path = output_directory / f"{source.stem}.{suffix}"
            path.write_bytes(data)
            files[suffix] = {"name": path.name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        metadata = {**asdict(header), "magic": MAGIC.decode(), "abi_version": ABI_VERSION,
                    "firmware_id": FIRMWARE_ID.decode(), "architecture": "Cortex-A7 Thumb-2 / AAPCS32 soft-float",
                    "pic_rebase": REBASE, "files": files}
        (output_directory / f"{source.stem}.json").write_text(json.dumps(metadata, indent=2) + "\n")
        return metadata


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(build(args.source, args.out), indent=2))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
