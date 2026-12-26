# SPDX-License-Identifier: GPL-2.0-only
"""Build the standalone slot-5 plugin. Never invokes a camera or firmware packer."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zlib

from s1p import BASE, SLOT, pack

HERE = Path(__file__).resolve().parent
OUT = HERE / "build"
ROOT = next((p for p in HERE.parents if (p / "references/lutista-plus/firmware/abi").is_dir()), HERE)
DEFAULT_SDK = Path(os.environ.get("LUTISTA_SDK", ROOT / "references/lutista-plus-fork"))
SOURCES = ["flash.c", "plugin.c", "menu.c", "export.c", "luma.c", "observe.c", "runtime.c"]
COMMON = """-Wall -Wextra -Werror -std=c11 -finput-charset=UTF-8 -fexec-charset=UTF-8""".split()
ARM_FLAGS = COMMON + """-mcpu=cortex-a7 -mthumb -mfloat-abi=soft -mno-unaligned-access -Os
-ffreestanding -fno-builtin -fno-common -fno-stack-protector -fno-pic -fno-pie
-ffunction-sections -fdata-sections -fstack-usage""".split()


def run(*args, cwd=OUT):
    proc = subprocess.run(list(map(str, args)), cwd=cwd, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    if proc.returncode:
        raise RuntimeError(f"{args[0]} failed ({proc.returncode})\n{proc.stdout}\n{proc.stderr}")
    if proc.stderr:
        print(proc.stderr.strip(), file=sys.stderr)
    return proc.stdout.strip()


def tool(name):
    cmd = "arm-none-eabi-" + name
    found = shutil.which(cmd)
    if found:
        return found
    for path in (ROOT / ".build-tools/arm13").glob("*/bin/" + cmd + ".exe"):
        return str(path)
    raise RuntimeError(f"Please add {cmd} to PATH")


def check_sdk(sdk):
    abi = sdk / "firmware/abi"
    if not (abi / "s1_sdk_abi.h").is_file():
        raise ValueError(f"{abi}: Lutista+ SDK not found. Use --sdk or LUTISTA_SDK")
    return abi


def audit(elf, objects):
    und = run(tool("nm"), "-u", elf)
    if und:
        raise ValueError("undefined references: " + und)
    dis = run(tool("objdump"), "-d", elf)
    for row in dis.splitlines():
        # Skip embedded data, addresses and symbol names.
        instruction = re.match(r"^\s*[0-9a-f]+:\s+(?:[0-9a-f]{4}\s+){1,2}([a-z].*)", row)
        if instruction and re.match(r"(v[a-z]|f(?:ld|st|cp)|blx\s+[0-9])", instruction[1]):
            raise ValueError("unexpected FPU/NEON/ARM instruction: " + row)
    stack = {}
    for obj in objects:
        for line in obj.with_suffix(".su").read_text(encoding="utf-8").splitlines():
            symbol, size, kind = line.split("\t")
            if int(size) > 1024 or kind not in ("static", "dynamic,bounded"):
                raise ValueError("stack frame outside budget: " + line)
            stack[symbol.split(":")[-1]] = int(size)
    return stack


def build(sdk):
    abi = check_sdk(sdk)
    OUT.mkdir(exist_ok=True)
    gcc = tool("gcc")
    objects = []
    for src in SOURCES:
        obj = OUT / Path(src).with_suffix(".o")
        run(gcc, *ARM_FLAGS, "-I" + str(abi), "-c", HERE / src, "-o", obj)
        objects.append(obj)
    elf = OUT / "FLASH.elf"
    run(gcc, *ARM_FLAGS, "-nostdlib", "-Wl,--gc-sections", "-Wl,-Map=FLASH.map",
        "-T", HERE / "plugin.ld", *objects, "-o", elf)
    stack = audit(elf, objects)
    symbols = {name: int(address, 16) for address, _, name in
               (line.split() for line in run(tool("nm"), "-n", elf).splitlines())}
    payload = OUT / "FLASH.raw"
    run(tool("objcopy"), "-O", "binary", elf, payload)
    data = payload.read_bytes()
    entry = symbols["plugin_init"] | 1
    span = symbols["__bss_end"] - BASE
    blob = pack(data, entry, span - len(data))
    report = {
        "format": "S1PL", "abi": "2.3", "full_abi": "2.5", "plugin": "FLASH.S1P", "slot": 5,
        "base": hex(BASE), "entry": hex(entry), "file_bytes": len(blob),
        "payload": len(data), "bss_span": span - len(data), "slot_free": SLOT - span,
        "max_static_frame": max(stack.values()), "frames": stack,
        "payload_crc32": f"{zlib.crc32(data):08x}", "sha256": hashlib.sha256(blob).hexdigest(),
        "compiler": run(gcc, "--version").splitlines()[0],
        "abi_header_sha256": hashlib.sha256((abi / "s1_sdk_abi.h").read_bytes()).hexdigest(),
    }
    (OUT / "FLASH.S1P").write_bytes(blob)
    (OUT / "build.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"FLASH.S1P {len(blob)} B | {span}/{SLOT} B | max frame {max(stack.values())} B")
    print("SHA-256", report["sha256"])
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sdk", type=Path, default=DEFAULT_SDK, help="Lutista+ source tree")
    try:
        build(ap.parse_args().sdk.resolve())
    except (OSError, ValueError, RuntimeError) as exc:
        sys.exit(str(exc))
