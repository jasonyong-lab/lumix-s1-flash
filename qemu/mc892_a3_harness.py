"""Exercise the MC892 shutter callbacks and verify a writable FAT card."""
import argparse
from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
import math
import mmap
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import warnings

from qemu.mc892_screen import INPUT
from qemu.observe_mc892_boot import QMP

SECTOR_BYTES = 512
SD_COUNTERS = ("cmd24", "cmd25", "written_sectors")


def get_input(qmp, prop):
    return qmp.command("qom-get", path=INPUT, property=prop)


def set_shutter(qmp, stage):
    """Set half, full, or release through the device's GPIO/ADC callbacks."""
    qmp.command("qom-set", path=INPUT, property="shutter", value=stage)


def card_delta(before, after):
    if before.stat().st_size != after.stat().st_size:
        raise ValueError("card image size changed")
    with before.open("rb") as src, after.open("rb") as dst:
        with (mmap.mmap(src.fileno(), 0, access=mmap.ACCESS_READ) as a,
              mmap.mmap(dst.fileno(), 0, access=mmap.ACCESS_READ) as b):
            if len(a) % SECTOR_BYTES:
                raise ValueError("card image size is not a multiple of 512 bytes")
            # Compare whole chunks first so a large unchanged card is cheap.
            changed = []
            chunk = 1024 * 1024
            for start in range(0, len(a), chunk):
                end = min(start + chunk, len(a))
                if a[start:end] != b[start:end]:
                    changed.extend(
                        offset // SECTOR_BYTES for offset in range(start, end, SECTOR_BYTES)
                        if a[offset:offset + SECTOR_BYTES] != b[offset:offset + SECTOR_BYTES]
                    )
            soi_offsets = []
            if changed:
                for lba in changed:
                    start = lba * SECTOR_BYTES
                    # SOI may start in the previous sector and cross into this one.
                    lo = max(start - 2, 0)
                    hi = start + SECTOR_BYTES + 2
                    at = b.find(b"\xff\xd8\xff", lo, hi)
                    while at >= 0:
                        if a[at:at + 3] != b[at:at + 3]:
                            soi_offsets.append(at)
                        at = b.find(b"\xff\xd8\xff", at + 1, hi)
            return {
                "sector_bytes": SECTOR_BYTES,
                "total_sectors": len(a) // SECTOR_BYTES,
                "before_sha256": hashlib.sha256(a).hexdigest(),
                "after_sha256": hashlib.sha256(b).hexdigest(),
                "changed_sectors": len(changed),
                "changed_lbas": changed,
                "new_soi_offsets": sorted(set(soi_offsets)),
            }


def seven_zip(*args):
    return subprocess.check_output(["7z", *args], stderr=subprocess.PIPE)


def fat_files(image):
    listing = seven_zip("l", "-slt", "-sccUTF-8", "-tFAT", "--", str(image)).decode("utf-8")
    header, separator, entries = listing.partition("\n----------\n")
    if not separator or "\nType = FAT\n" not in header:
        raise ValueError("7z did not recognize the FAT volume")
    files = {}
    seen = set()
    for entry in entries.strip().split("\n\n"):
        if not entry:
            continue
        path, _, fields = entry.partition("\n")
        if not path.startswith("Path = "):
            raise ValueError("invalid FAT directory listing")
        path = path.removeprefix("Path = ")
        details = dict(line.split(" = ", 1) for line in fields.splitlines() if " = " in line)
        key = path.casefold()
        if key in seen:
            raise ValueError(f"duplicate FAT path: {path!r}")
        seen.add(key)
        if "D" not in details["Attributes"]:
            files[key] = (path, int(details["Size"]))
    return files


def jpeg_fields(data):
    from PIL import Image

    errors = []
    result = {
        "soi": data.startswith(b"\xff\xd8\xff"),
        "eoi": data.endswith(b"\xff\xd9"),
        "width": None,
        "height": None,
        "exif": {"Make": None, "Model": None},
        "errors": errors,
    }
    if not result["soi"]:
        errors.append("missing JPEG.SOI (FF D8 FF)")
    if not result["eoi"]:
        errors.append("missing JPEG.EOI (FF D9)")
    if result["soi"]:
        try:
            with Image.open(BytesIO(data), formats=["JPEG"]) as image:
                result["width"], result["height"] = image.size
                exif = image.getexif()
                for name, tag in (("Make", 0x010F), ("Model", 0x0110)):
                    value = exif.get(tag)
                    if isinstance(value, str):
                        result["exif"][name] = value.strip() or None
                image.load()
        except Image.UnidentifiedImageError:
            errors.append("JPEG decode / EXIF parse: unidentified JPEG")
        except (OSError, ValueError, SyntaxError, IndexError, struct.error,
                Image.DecompressionBombError) as error:
            errors.append(f"JPEG decode / EXIF parse: {error}")
    errors.extend(f"missing JPEG.SOF.{key}" for key in ("width", "height") if not result[key])
    errors.extend(f"missing EXIF.IFD0.{key}" for key, value in result["exif"].items() if not value)
    result["valid"] = not errors
    return result


def rw2_fields(data):
    """Read PanasonicRaw IFD0 metadata via Pillow's TIFF directory reader."""
    from PIL import TiffImagePlugin

    result = {"header": data.startswith(b"IIU\0"), "ifd0_offset": None,
              "sensor_width": None, "sensor_height": None,
              "make": None, "model": None, "errors": []}
    errors = result["errors"]
    if result["header"]:
        try:
            offset, = struct.unpack_from("<I", data, 4)
            result["ifd0_offset"] = offset
            if not 8 <= offset <= len(data) - 2:
                raise ValueError("IFD0 offset outside file")
            entries, = struct.unpack_from("<H", data, offset)
            if offset + 2 + entries * 12 + 4 > len(data):
                raise ValueError("incomplete IFD0")
            # The RW2 header has version 85. After checking it, use the
            # little-endian TIFF IFD layout without changing any file bytes.
            ifd = TiffImagePlugin.ImageFileDirectory_v2(b"II*\0" + data[4:8])
            with BytesIO(data) as stream, warnings.catch_warnings():
                warnings.simplefilter("error", UserWarning)
                stream.seek(offset)
                ifd.load(stream)
                for key, tag in (("sensor_width", 0x0002), ("sensor_height", 0x0003),
                                 ("make", 0x010F), ("model", 0x0110)):
                    result[key] = ifd.get(tag)
        except (OSError, ValueError, SyntaxError, TypeError, IndexError, struct.error, UserWarning) as error:
            errors.append(f"RW2 IFD0 parse: {error}")
    else:
        errors.append("missing RW2 header (49 49 55 00)")
    for key in ("sensor_width", "sensor_height"):
        if type(result[key]) is not int or result[key] <= 0:
            result[key] = None
            errors.append(f"missing RW2 IFD0 {key}")
    for key in ("make", "model"):
        value = result[key]
        result[key] = (value.strip() or None) if isinstance(value, str) else None
        if not result[key]:
            errors.append(f"missing RW2 IFD0 {key}")
    result["valid"] = not errors
    return result


def inspect_card(before, after):
    report = card_delta(before, after)
    old, new = fat_files(before), fat_files(after)
    added_keys = new.keys() - old.keys()
    added = []
    for key in sorted(added_keys):
        if not key.startswith("dcim/"):
            continue
        path, size = new[key]
        payload = seven_zip("x", "-so", "-spd", "-tFAT", "--", str(after), path)
        if len(payload) != size:
            raise ValueError(f"short or ambiguous extraction for {path!r}: {len(payload)} / {size}")
        entry = {"path": path, "bytes": size, "sha256": hashlib.sha256(payload).hexdigest()}
        suffix = Path(path).suffix.lower()
        if suffix in (".jpg", ".jpeg"):
            entry["jpeg"] = jpeg_fields(payload)
        if suffix == ".rw2":
            entry["rw2"] = rw2_fields(payload)
        added.append(entry)
    jpeg = [entry["jpeg"] for entry in added if "jpeg" in entry]
    raw = [entry["rw2"] for entry in added if "rw2" in entry]
    return report | {
        "filesystem": "FAT",
        "files_before": len(old),
        "files_after": len(new),
        "new_file_count": len(added),
        "new_files": added,
        "new_outside_dcim": [new[key][0] for key in sorted(added_keys) if not key.startswith("dcim/")],
        "jpeg_candidates": len(jpeg),
        "verified_jpegs": sum(fields["valid"] for fields in jpeg),
        "raw_candidates": len(raw),
        "new_rw2_headers": sum(fields["header"] for fields in raw),
        "verified_rw2_metadata": sum(fields["valid"] for fields in raw),
    }


def read_shooting_state(qmp):
    result = {}
    for name, address, count in (("q274_words", 0x028E8F74, 4), ("mode", 0x028EFC98, 1),
                                 ("ready_latch", 0x026CEA18, 1), ("key_route", 0x026D2030, 1),
                                 ("dialog_mask", 0x026D2034, 1)):
        reply = qmp.command("human-monitor-command", **{"command-line": f"xp /{count}xw {address:#x}"})
        words = [int(word, 16) for line in reply.strip().splitlines()
                 for word in line.partition(":")[2].split()]
        if len(words) != count:
            raise ValueError(f"invalid read-only QMP sample for {name}: {reply!r}")
        result[name] = words if count > 1 else words[0]
    return {"monotonic_ns": time.monotonic_ns(), "epoch_ns": time.time_ns(), **result}


@contextmanager
def paused(qmp):
    running = qmp.command("query-status")["running"]
    if running:
        qmp.command("stop")
    try:
        yield
    finally:
        if running:
            qmp.command("cont")


def snapshot(qmp, card, target):
    with paused(qmp):
        counters = get_input(qmp, "sd_write_state")
        with card.open("rb") as src:
            stat = os.fstat(src.fileno())
            if not counters["present"] or not counters["writable"] or (
                counters.get("device"), counters.get("inode"), counters["bytes"]
            ) != (stat.st_dev, stat.st_ino, stat.st_size):
                raise ValueError("requested card is not the attached writable backing file")
            with target.open("xb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
        return counters, get_input(qmp, "shutter_state")


def run_capture(qmp, card, scratch, hold, wait, expect, no_shutter):
    if not qmp.command("query-status")["running"]:
        raise ValueError("QEMU must be running for the shutter sequence")
    initial = read_shooting_state(qmp)
    result = {"expect": expect, "no_shutter": no_shutter, "samples": {"initial": initial},
              "input_events": [], "retail_a3": "UNVERIFIED"}
    if not initial["ready_latch"] or not initial["key_route"] or initial["dialog_mask"]:
        return result | {"status": "NOT_RUN", "retail_a3": "NOT_RUN",
                         "reason": "retail shooting precondition did not pass"}
    before = scratch / "card-before.img"
    after = scratch / "card-after.img"
    before_sd, before_shutter = snapshot(qmp, card, before)
    result["samples"]["start"] = read_shooting_state(qmp)

    def input_slot(stage):
        event = {"stage": stage, "monotonic_ns": time.monotonic_ns(), "epoch_ns": time.time_ns()}
        if not no_shutter:
            set_shutter(qmp, stage)
        result["input_events"].append(event | {"sent": not no_shutter})

    try:
        for label, stage in (("half", "half"), ("full", "full"), ("full_released", "half")):
            input_slot(stage)
            time.sleep(hold)
            result["samples"][label] = read_shooting_state(qmp)
    finally:
        input_slot("release")
    time.sleep(wait)
    result["samples"]["released"] = read_shooting_state(qmp)
    after_sd, after_shutter = snapshot(qmp, card, after)
    result["samples"]["end"] = read_shooting_state(qmp)
    if any(before_sd[key] != after_sd[key] for key in ("device", "inode", "bytes")):
        raise ValueError("attached card changed during capture")
    counters = {key: after_sd[key] - before_sd[key] for key in SD_COUNTERS}
    if min(counters.values()) < 0:
        raise ValueError("SD counters reset during capture")
    files = inspect_card(before, after)
    jpeg_ok = files["jpeg_candidates"] == files["verified_jpegs"] > 0
    raw_ok = files["raw_candidates"] == files["verified_rw2_metadata"] > 0
    format_ok = {"jpeg": jpeg_ok, "raw": raw_ok, "both": jpeg_ok and raw_ok}[expect]
    write_observed = (files["changed_sectors"] > 0 and counters["written_sectors"] > 0
                      and counters["cmd24"] + counters["cmd25"] > 0)
    if no_shutter:
        no_edges = all(before_shutter[key] == after_shutter[key] for key in ("half", "full", "release"))
        status = ("UNCHANGED_CONTROL" if no_edges and not files["changed_sectors"]
                  and not any(counters.values()) else "A3_NOT_MET")
    else:
        status = "CARD_VERIFIED" if format_ok and write_observed else "A3_NOT_MET"
    return result | {"status": status, "sd_delta": counters, "shutter_before": before_shutter,
                     "shutter_after": after_shutter, "card": files}


def positive_seconds(value):
    n = float(value)
    if not math.isfinite(n) or n <= 0:
        raise argparse.ArgumentTypeError("expected finite positive seconds")
    return n


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    capture = sub.add_parser("capture")
    for arg in ("socket", "card", "out"):
        capture.add_argument(f"--{arg}", required=True, type=Path)
    capture.add_argument("--hold", type=positive_seconds, default=0.6)
    capture.add_argument("--wait", type=positive_seconds, default=15)
    capture.add_argument("--expect", choices=("jpeg", "raw", "both"), default="jpeg")
    capture.add_argument("--no-shutter", action="store_true")
    verify = sub.add_parser("verify")
    verify.add_argument("before", type=Path)
    verify.add_argument("after", type=Path)
    args = parser.parse_args(argv)
    created = False
    try:
        if args.command == "verify":
            result = inspect_card(args.before.resolve(), args.after.resolve())
        else:
            args.out.mkdir()
            created = True
            with socket.socket(socket.AF_UNIX) as peer:
                peer.settimeout(10)
                # QEMU can bind a relative name in a deep worktree.
                parent = os.open(args.socket.parent, os.O_DIRECTORY)
                try:
                    peer.connect(f"/proc/self/fd/{parent}/{args.socket.name}")
                finally:
                    os.close(parent)
                with peer.makefile("rwb") as stream:
                    with tempfile.TemporaryDirectory(prefix="a3-card-", dir=args.out) as scratch:
                        result = run_capture(QMP(stream), args.card.resolve(), Path(scratch),
                                             args.hold, args.wait, args.expect, args.no_shutter)
    except (OSError, EOFError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        result = {"status": "ERROR", "error": str(error)}
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            result["stderr"] = error.stderr.decode(errors="replace")
    formatted = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if created:
        with (args.out / "result.json").open("x") as receipt:
            receipt.write(formatted)
    sys.stdout.write(formatted)
    return {"ERROR": 1, "A3_NOT_MET": 2, "NOT_RUN": 3}.get(result.get("status"), 0)


if __name__ == "__main__":
    sys.exit(main())
