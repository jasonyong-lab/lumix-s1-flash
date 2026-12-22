"""Inspect the stock MC892 V2.40 boot images or run their fixed Cortex-A7 checks."""

import argparse
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile
import zlib


ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))
import inspect_container as upd


FIRMWARE = (Path("firmware/S1___V24.zip"),
            Path("/home/user/github-project/lumix/s1/lumix-s1/firmware/S1___V24.zip"))
KEY_FILE = Path("/home/user/github-project/lumix/S1/S1-key.txt")
QEMU_REL = Path("tools/qemu/usr/bin/qemu-system-arm")
QEMU_PATHS = (Path(__file__).resolve().parents[2] / QEMU_REL,
              Path("/home/user/github-project/lumix/s1") / QEMU_REL)
MEMBER_SHA256 = "1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd"
POSTBOOT = tuple(f"postboot{i}" for i in range(1, 6))
BOOT_PARTS = ("loader1", "loader2", "loader3", "program", *POSTBOOT, "dram_sleep",
              "zboot", "dtb", "zimage", "rootfs1", "rootfs2")
PROGRAM_BASE = 0x130000
POSTBOOT_TABLE = 0xB4D948  # program file offset, five <4I> rows
U32 = struct.Struct("<I")


def default_firmware():
    for path in FIRMWARE:
        if path.is_file():
            return path
    raise FileNotFoundError("MC892 V2.40 ZIP missing at both default paths")


def find_qemu(explicit=None):
    override = explicit or os.environ.get("S1_QEMU")
    candidates = (override,) if override else (*QEMU_PATHS, "qemu-system-arm")
    for candidate in candidates:
        exe = shutil.which(str(candidate))
        if exe:
            return Path(exe).resolve()
    raise FileNotFoundError("qemu-system-arm executable missing at the selected path(s)")


def load_sample(path, key_file, wanted):
    """Pin the member before interpreting version-specific offsets or executing code."""
    parts, entries = {}, {}
    with ExitStack() as stack:
        image, crc = upd.load(path)
        stack.enter_context(image)
        if upd.sha256(image) != MEMBER_SHA256:
            raise ValueError("unexpected UPD member SHA-256 for MC892 V2.40")
        first, length, count = struct.unpack_from("<3I", image, 0x2E0)
        meta = {"model": upd.ascii_field(image[12:28], "model"),
                "bcd": f"{struct.unpack_from('<H', image, 0x1C)[0]:04x}",
                "member_sha256": MEMBER_SHA256, "outer_crc32": f"{crc:08x}",
                "payload_bytes": len(image) - upd.BASE, "first_offset": first,
                "component_bytes": length, "component_count": count}
        decode = None
        for index in range(count):
            row = upd.ENTRY.unpack_from(image, upd.TABLE + index * upd.ENTRY.size)
            raw, offset, size, p14, flag, digest, iv = row
            name = upd.ascii_field(raw, "component")
            if name not in wanted:
                continue
            start = upd.BASE + offset
            with image[start:start + size] as part:
                if flag == 3:
                    if decode is None:
                        decode = stack.enter_context(upd.decoder(upd.read_key(key_file)))
                    plain = decode(iv, part)
                else:
                    plain = bytes(part)
            if upd.sha256(plain) != digest.hex():
                raise ValueError(f"{name}: plaintext SHA-256 mismatch")
            parts[name] = plain
            entries[name] = {"index": index, "size": size, "p14": p14,
                             "member_offset": start, "sha256": digest.hex()}
        if parts.keys() != set(wanted):
            raise ValueError("missing boot component")
        return meta, entries, parts, image[upd.BASE:]


def word(blob, offset):
    return U32.unpack_from(blob, offset)[0]


def branch_target(instruction, address):
    """A32 unconditional B, with architectural PC bias and signed imm24."""
    if instruction >> 24 != 0xEA:
        raise ValueError("expected an A32 B instruction")
    delta = instruction & 0xFFFFFF
    if delta & 0x800000:
        delta -= 1 << 24
    return (address + 8 + 4 * delta) & 0xFFFFFFFF


def pc_literal(blob, offset):
    """Resolve an A32 LDR pc,[pc,#+imm12] inside a firmware component."""
    instruction = word(blob, offset)
    if instruction >> 12 != 0xE59FF:
        raise ValueError("expected an A32 PC-relative transfer")
    return word(blob, offset + 8 + (instruction & 0xFFF))


def parse_load(blob, base):
    if len(blob) < 28 or blob[:4] != b"LOAD":
        raise ValueError("missing 28-byte LOAD header")
    w0, w1, w2, w3, w4, w5 = words = struct.unpack_from("<6I", blob, 4)
    if any(v % 4 for v in (*words, base)):
        raise ValueError("unaligned LOAD range")
    if not (w2 <= w3 == w0 <= w1 and w4 <= w5 and w3 - w2 == w5 - w4):
        raise ValueError("inconsistent MC892 LOAD ranges")
    if not base + 28 <= w4 <= w5 <= base + len(blob):
        raise ValueError("LOAD source outside component")
    return {"words": list(words), "zero_range": [w0, w1], "zero_bytes": w1 - w0,
            "copy_destination": [w2, w3], "copy_source_offsets": [w4 - base, w5 - base],
            "copy_bytes": w5 - w4}


def parse_postboot(program, parts):
    if len(program) < POSTBOOT_TABLE + 16 * len(POSTBOOT):
        raise ValueError("truncated program postboot descriptor table")
    rows = {}
    for i, name in enumerate(POSTBOOT):
        offset = POSTBOOT_TABLE + 16 * i
        source, dest, base, size = struct.unpack_from("<4I", program, offset)
        if size != len(parts[name]) or dest != base:
            raise ValueError(f"{name}: unexpected MC892 descriptor")
        rows[name] = {"descriptor_offset": offset, "storage_source": source,
                      "read_destination": dest, "image_base": base, "size": size,
                      **parse_load(parts[name], base)}
    return rows


def parse_dtb(blob):
    """Decode a v17 FDT and preserve the immediate parent's reg cell widths."""
    if len(blob) < 40:
        raise ValueError("truncated FDT header")
    magic, total, pos, strings, reserve, ver, compat, boot_id, ns, nt = struct.unpack_from(">10I", blob)
    end = pos + nt
    if (magic != 0xD00DFEED or ver != 17 or compat > ver or total > len(blob)
            or not 40 <= reserve < pos or reserve % 8 or pos % 4
            or not pos < end <= strings <= strings + ns <= total):
        raise ValueError("invalid MC892 FDT header or block bounds")
    nodes, stack = {}, []
    while pos + 4 <= end:
        tag, = struct.unpack_from(">I", blob, pos)
        pos += 4
        if tag == 1:
            stop = blob.find(b"\0", pos, end)
            if stop < 0:
                raise ValueError("unterminated FDT node name")
            name = blob[pos:stop].decode("ascii")
            if "/" in name or bool(stack) != bool(name) or (not stack and nodes):
                raise ValueError("invalid FDT node nesting")
            path = (stack[-1].rstrip("/") + "/" + name) if stack else "/"
            if path in nodes:
                raise ValueError("duplicate FDT node")
            stack.append(path)
            nodes[path] = {}
            pos = (stop + 4) & ~3
        elif tag == 2 and stack:
            stack.pop()
        elif tag == 3 and stack and pos + 8 <= end:
            size, index = struct.unpack_from(">2I", blob, pos)
            pos += 8
            stop = blob.find(b"\0", strings + index, strings + ns)
            if stop < 0 or pos + size > end:
                raise ValueError("invalid FDT property bounds")
            name = blob[strings + index:stop].decode("ascii")
            props = nodes[stack[-1]]
            if not name or name in props:
                raise ValueError("invalid or duplicate FDT property")
            props[name] = blob[pos:pos + size]
            pos += (size + 3) & ~3
        elif tag == 4:
            continue
        elif tag == 9 and not stack and "/" in nodes and pos == end:
            break
        else:
            raise ValueError("invalid FDT token or nesting")
    else:
        raise ValueError("missing FDT_END")

    decoded = {}
    for path, props in nodes.items():
        row = {}
        for name in ("compatible", "device_type", "status", "bootargs", "reg-names"):
            if name in props:
                raw = props[name]
                if not raw.endswith(b"\0"):
                    raise ValueError("unterminated FDT string")
                row[name] = raw[:-1].decode("ascii").split("\0")
        for name in ("interrupts", "clock-frequency", "cpu-offset"):
            if name in props:
                if len(props[name]) % 4:
                    raise ValueError("partial FDT cell")
                row[name] = [v for (v,) in struct.iter_unpack(">I", props[name])]
        if "lpae" in props:
            row["lpae"] = True
        if "reg" in props:
            parent = nodes[path.rpartition("/")[0] or "/"]
            na = int.from_bytes(parent.get("#address-cells", b"\x02"), "big")
            nz = int.from_bytes(parent.get("#size-cells", b"\x01"), "big")
            if not (1 <= na <= 4 and 0 <= nz <= 4):
                raise ValueError("invalid FDT reg cell widths")
            stride = 4 * (na + nz)
            reg = props["reg"]
            if len(reg) % stride:
                raise ValueError("partial FDT reg tuple")
            row["reg"] = [
                [int.from_bytes(reg[i:i+4*na], "big"), int.from_bytes(reg[i+4*na:i+stride], "big")]
                for i in range(0, len(reg), stride)]
        decoded[path] = row
    return {"totalsize": total, "version": ver, "boot_cpuid_phys": boot_id, "nodes": decoded}


def static_report(meta, entries, parts):
    loaders = {}
    for name, transfer in (("loader1", 0x168), ("loader2", 0x1B4), ("loader3", 0x23C)):
        blob = parts[name]
        loaders[name] = {"vector_targets": [branch_target(word(blob, i), i) for i in range(0, 32, 4)],
                         "transfer_offset": transfer, "target": pc_literal(blob, transfer)}
    l3, prog, zboot, zi = (parts[n] for n in ("loader3", "program", "zboot", "zimage"))
    zinfo = upd.identify(zi)
    if zinfo["format"] != "ARM zImage" or not zinfo.get("linux_version"):
        raise ValueError("missing zImage header or kernel version")
    start, end = struct.unpack_from("<2I", zi, 0x28)
    if not 0 < end - start <= len(zi):
        raise ValueError("invalid zImage extent")
    roots = {}
    for name in ("rootfs1", "rootfs2"):
        blob = parts[name]
        roots[name] = {**upd.identify(blob), "inodes": word(blob, 4),
                       "bytes_used": struct.unpack_from("<Q", blob, 40)[0]}
    return {"status": "OFFLINE_VERIFIED", "container": meta, "components": entries,
            "loaders": loaders, "program": {"link_base": PROGRAM_BASE,
                "loader3_irq_target": pc_literal(l3, 0x4C), "cores_0_to_2_entry": pc_literal(l3, 0x3E0),
                "first_word_target": pc_literal(prog, 0)},
            "postboot": parse_postboot(prog, parts), "dram_sleep": {
                "thumb_entry": word(prog, 0x254E50), "staging": word(prog, 0x254E58),
                "stack_top": word(prog, 0x254E5C)},
            "zboot": {"mpidr_mask": word(zboot, 0x158), "dtb": word(zboot, 0x15C),
                      "zimage": word(zboot, 0x160)},
            "dtb": parse_dtb(parts["dtb"]), "zimage": {**zinfo, "start": start, "end": end,
                "gzip_offset": zi.index(b"\x1f\x8b\x08")}, "rootfs": roots}


# Every firmware dependency of these calls comes from the same stock UPD.
# Preserve linked addresses so absolute table pointers and ARM/Thumb calls work as shipped.
SLICES = (
    ("l1", "loader3", 0x4E4, 0x11B4, 0x4E4,
     "b968080b45d46cb514831076484b6c865918a8fba3a57992afcd0bdd8b695bf4"),
    ("crc", "program", 0x4578DC, 0x45796C, 0x5878DC,
     "4a81c34674df7f9afba5b747687511675d43f71df0d227155ec50ae3aeae0726"),
    ("copy", "program", 0x39B4A8, 0x39B6A0, 0x4CB4A8,
     "e480303f3b632b47ee4b810a93a76ba4966e50a01678083ebe815a7bebb01f18"),
    ("table", "program", 0xB4D448, 0xB4D848, 0xC7D448,
     "12f3e0576d447eb37b36d82ba0c1c5481b8f0d12fdc70347ce4a076b229d4c86"),
)
ZIMAGE_SLICE = ("compressed_kernel", "zimage", 0, 0x279AE8, 0,
                "94af0819dfcdfa1b5ff22a0da2d8862c5e5f2fd0b459a57e1605628485be7d90")
EXPECTED_PCS = (0x4E4, 0x11A4, 0x587938, 0x5878DC, 0x5878EC, 0x587918, 0x4CB4A8)
ZIMAGE_PCS = (0x280, 0x9D4, 0x2BE4, 0xA54, 0xA6C)
GUARD = 0xA55A39C6
RAMP = bytes(range(256))


def crc_inputs(payload):
    # The empty case uses a valid pointer. The ramp starts at an odd address.
    return (("empty", 0xE00000, b""), ("check_digits", 0xE00000, b"123456789"),
            ("byte_ramp", 0xE00009, RAMP), ("upd_payload", 0x1000000, payload))


def harness(cases):
    # Only the input locations and lengths go into the guest. All expected results stay in Python.
    vectors = "\n".join(f"    .word {addr}, {len(data)}" for _, addr, data in cases)
    return f""".syntax unified
.cpu cortex-a7
.arm
.global _start
_start:
    ldr sp, =0xe0000
    ldr r0, =0x11fffc
    ldr r1, ={GUARD}
    str r1, [r0]
    ldr r0, =0x130000
    str r1, [r0]
    ldr r12, =0x4e4            @ stock A32 section-table constructor
    blx r12
    adr r8, cases
    ldr r9, =0x130004           @ native return status and output word per case
    mov r10, #{len(cases)}
next_crc:
    ldmia r8!, {{r0, r1}}
    add r2, r9, #4
    mvn r3, #0
    str r3, [r2]
    ldr r12, =0x587939         @ Thumb bit set on the stock one-shot wrapper
    blx r12
    str r0, [r9], #8
    subs r10, r10, #1
    bne next_crc
{write_result(0x11FFFC, 8 + 65536 + 8 * len(cases))}
.balign 4
cases:
{vectors}
"""


def write_result(address, size):
    return f"""
    mov r0, #1                 @ SYS_OPEN in binary write mode, private cwd
    adr r1, open_args
    svc #0x123456
    cmp r0, #0
    blt failed
    mov r4, r0
    adr r1, write_args
    str r4, [r1]
    mov r0, #5                 @ SYS_WRITE returns number of unwritten bytes
    svc #0x123456
    cmp r0, #0
    bne failed
    adr r1, write_args
    mov r0, #2                 @ SYS_CLOSE
    svc #0x123456
    cmp r0, #0
    bne failed
    ldr r1, =0x20026           @ ADP_Stopped_ApplicationExit
    b exit_guest
failed:
    ldr r1, =0x20023           @ ADP_Stopped_RunTimeErrorUnknown
exit_guest:
    mov r0, #0x18
    svc #0x123456
    b .
.balign 4
open_args:  .word filename, 5, 10
write_args: .word 0, {address}, {size}
filename:   .ascii "result.dat"
"""


def kernel_harness(size):
    return f""".syntax unified
.cpu cortex-a7
.arm
.global _start
_start:
    ldr sp, =0x1900000
    ldr r4, =0x1000000          @ inflate destination for the stock cache setup
    ldr r12, =0x280
    blx r12
    ldr r0, =0x1000000          @ output, scratch begin/end, saved machine ID
    ldr r1, =0x1a00000
    ldr r2, =0x1a10000
    mov r3, #3
    ldr r12, =0x9d4
    blx r12                    @ returns after decompressing the stock gzip member
{write_result(0x1000000, size)}
"""


def reference_tables():
    """Final identity-mapped 1 MiB sections, independent of the guest's store loops."""
    table = bytearray()
    for index in range(4096):
        attr = 0x11C02
        if index < 0x161:
            attr = 0x15C06
        elif 0x700 <= index < 0x800:
            attr = 0x2002
        table.extend(U32.pack((index << 20) | attr))
    return bytes(table) * 4


def compare_results(raw, cases):
    if len(raw) != 8 + 65536 + 8 * len(cases):
        raise ValueError("incomplete or oversized guest result")
    if word(raw, 0) != GUARD or word(raw, 65540) != GUARD:
        raise ValueError("guest wrote beyond the L1 table range")
    tables = raw[4:65540]
    expected = reference_tables()
    if tables != expected:
        offset = next(i for i, (a, b) in enumerate(zip(tables, expected)) if a != b)
        raise ValueError(f"L1 mismatch in table {offset // 16384}, section {offset % 16384 // 4}")
    crc = []
    for i, (name, _, data) in enumerate(cases):
        status, value = struct.unpack_from("<2I", raw, 65544 + 8 * i)
        reference = zlib.crc32(data)
        if status != 0 or value != reference:
            raise ValueError(f"stock CRC32 status or output mismatch for {name}")
        crc.append({"input": name, "bytes": len(data), "return_code": status,
                    "qemu_crc32": f"{value:08x}", "python_crc32": f"{reference:08x}"})
    return {"loader3_l1": {"status": "QEMU_VERIFIED", "tables": 4, "words_compared": 16384,
                "guard_words_checked": 2, "qemu_sha256": upd.sha256(tables),
                "python_sha256": upd.sha256(expected)},
            "program_crc32": {"status": "QEMU_VERIFIED", "cases": crc}}


def run_native(qemu, parts, payload, timeout):
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and positive")
    cases = crc_inputs(payload)
    sources = {}
    with TemporaryDirectory(prefix="mc892-hle-") as tmp:
        work = Path(tmp)
        opts = {"cwd": work, "env": {**os.environ, "TMPDIR": tmp}, "stdin": subprocess.DEVNULL,
                "capture_output": True, "check": True}
        banner = subprocess.run([qemu, "--version"], timeout=timeout, **opts).stdout
        version = banner.partition(b"\n")[0].decode("ascii", "replace").strip()
        if not version.startswith("QEMU emulator version "):
            raise ValueError("selected executable did not report a QEMU emulator version")
        for label, name, start, end, address, digest in (*SLICES, ZIMAGE_SLICE):
            data = parts[name][start:end]
            if upd.sha256(data) != digest:
                raise ValueError(f"unexpected stock bytes for {label}")
            (work / (label + ".raw")).write_bytes(data)
            sources[label] = {"component": name, "offset": start, "size": end - start,
                              "guest_address": address, "sha256": digest}
        (work / "fixtures.raw").write_bytes(b"123456789" + RAMP)
        (work / "update.payload").write_bytes(payload)
        images = [(row[0] + ".raw", row[4]) for row in SLICES]
        images.extend([("fixtures.raw", 0xE00000), ("update.payload", 0x1000000)])
        raw = _guest(qemu, opts, harness(cases), 0x10000, "128M", images, EXPECTED_PCS, timeout)
        scenarios = compare_results(raw, cases)

        zi = parts["zimage"]
        kernel = zlib.decompress(zi[zi.index(b"\x1f\x8b\x08"):], 31)
        raw = _guest(qemu, opts, kernel_harness(len(kernel)), 0x1800000, "32M",
                     [("compressed_kernel.raw", 0)], ZIMAGE_PCS, timeout)
        if raw != kernel:
            raise ValueError("stock zImage decompression differs from Python")
        scenarios["zimage_inflate"] = {"status": "QEMU_VERIFIED", "bytes_compared": len(raw),
            "qemu_sha256": upd.sha256(raw), "python_sha256": upd.sha256(kernel)}
    return {"status": "QEMU_VERIFIED", "qemu": str(qemu), "version": version, "machine": "none",
            "cpu": "cortex-a7", "accelerator": "tcg", "vcpus": 1, "sources": sources,
            "translated_pcs": {"loader3_and_program": list(EXPECTED_PCS), "zimage": list(ZIMAGE_PCS)},
            "scenarios": scenarios}


def _guest(qemu, opts, assembly, entry, ram, images, pcs, timeout):
    work = opts["cwd"]
    output = work / "result.dat"
    output.unlink(missing_ok=True)  # Each guest must produce its own semihosting result.
    trace_file = work / "guest.trace"
    trace_file.unlink(missing_ok=True)
    (work / "guest.S").write_text(assembly, encoding="ascii")
    subprocess.run(["/usr/bin/arm-none-eabi-as", "-mcpu=cortex-a7", "-o", "guest.o", "guest.S"], **opts)
    subprocess.run(["/usr/bin/arm-none-eabi-ld", f"-Ttext={entry:#x}", "-e", "_start",
                    "-o", "guest.elf", "guest.o"], **opts)
    devices = []
    for filename, address in images:
        devices.extend(["-device", f"loader,file={filename},addr={address:#x},force-raw=on"])
    subprocess.run([qemu, "-M", "none", "-cpu", "cortex-a7", "-accel", "tcg", "-smp", "1",
                    "-m", ram, "-nodefaults", "-display", "none", "-monitor", "none",
                    "-serial", "none", "-semihosting-config", "enable=on,target=native",
                    "-d", "in_asm", "-D", "guest.trace", *devices,
                    "-device", "loader,file=guest.elf,cpu-num=0"], timeout=timeout, **opts)
    if not trace_file.is_file() or not output.is_file():
        raise ValueError("missing QEMU instruction trace or semihosting result")
    trace = trace_file.read_text(encoding="ascii")
    for pc in pcs:
        if f"\n0x{pc:08x}:" not in trace:
            raise ValueError(f"missing QEMU translation at {pc:#x}")
    return output.read_bytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("inspect", "verify"))
    parser.add_argument("--firmware", type=Path)
    parser.add_argument("--key-file", type=Path, default=KEY_FILE)
    parser.add_argument("--qemu", help="QEMU executable (overrides S1_QEMU)")
    parser.add_argument("--timeout", type=float, default=30, help="QEMU process deadline in seconds")
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("timeout must be finite and positive")
    try:
        names = BOOT_PARTS if args.action == "inspect" else ("loader3", "program", "zimage")
        qemu = find_qemu(args.qemu) if args.action == "verify" else None
        meta, entries, parts, payload = load_sample(args.firmware or default_firmware(), args.key_file, names)
        with payload:
            if args.action == "inspect":
                result = static_report(meta, entries, parts)
            else:
                result = run_native(qemu, parts, payload, args.timeout)
                result["container"] = meta
    except subprocess.TimeoutExpired:
        parser.exit(124, f"QEMU timeout after {args.timeout:g} s\n")
    except subprocess.CalledProcessError as exc:
        parser.exit(1, f"{Path(exc.cmd[0]).name} exited with status {exc.returncode}\n")
    except (OSError, ValueError, EOFError, BadZipFile, struct.error, zlib.error) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
