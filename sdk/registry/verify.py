"""Bind read-only SDK metadata to the two frozen project registries."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
from zipfile import ZipFile

# Python creates non-inheritable descriptors on Windows as well.
READ_FLAGS = os.O_RDONLY | (os.O_BINARY if os.name == "nt" else os.O_NONBLOCK | os.O_CLOEXEC)
ROOT = Path(__file__).resolve().parents[2]
DATA = Path(__file__).resolve().parent
MEMBER_SHA256 = "1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd"
MEMBER_BYTES = 90226176
REGISTRIES = {
    "mc892_v24.json": "b0dbedcffdbed637b662463a2f599c79d6f1fc2be2d61d21ff85a01265cbd6a8",
    "mc892_rtos_abi.json": "6642fe65287591112c302b978486a3bb86e78212ec8669bb752540de3988a103",
}
SDK_TABLES = {
    "abi_v24.json": "dc4646d9417aad958c6f1bfc0796659b5ed5fc300795e1d17a0ffd46a8530c38",
    "ptp_v24.json": "94d56beb4b0b697a1e9bf9fa939f02272856417588391c7b10b4098291a74006",
    "video_v24.json": "4eff9f91ff148c21b4acc0ab0e77d2625e3f948d3920dbb023de89c4054193fd",
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load_pinned(path, digest):
    with path.open("rb") as stream:
        data = stream.read((4 << 20) + 1)
    require(len(data) <= 4 << 20 and sha(data) == digest, f"fingerprint mismatch in {path.name}")
    return json.loads(data)


def sdk_table(name):
    return load_pinned(DATA / name, SDK_TABLES[name])


def check_firmware(path):
    """Hash the original update member without extracting it or reading a key."""
    def check(stream):
        digest = hashlib.sha256()
        header = stream.read(0x40)
        require(len(header) == 0x40 and header[12:28].rstrip(b"\0") == b"MC892"
                and int.from_bytes(header[28:30], "little") == 0x0240, "unexpected firmware header")
        count = len(header)
        digest.update(header)
        while chunk := stream.read(1 << 20):
            count += len(chunk)
            require(count <= MEMBER_BYTES, "firmware member exceeds expected size")
            digest.update(chunk)
        require(count == MEMBER_BYTES and digest.hexdigest() == MEMBER_SHA256, "firmware fingerprint mismatch")

    fd = os.open(path, READ_FLAGS)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_size <= MEMBER_BYTES + (2 << 20),
                "firmware must be a bounded regular file")
        if path.suffix.lower() != ".zip":
            check(source)
            return
        with ZipFile(source) as archive:
            members = archive.infolist()
            require(len(members) == 1 and members[0].filename == "S1___V24.bin"
                    and members[0].file_size == MEMBER_BYTES, "unexpected firmware archive member")
            with archive.open(members[0]) as stream:
                check(stream)


def c_rows(symbols):
    return "\n".join(
        f'    {{"{s["name"]}", "{s["group"]}", "{s["component"]}", '
        f'UINT32_C(0x{s["va"]:08X}), UINT32_C(0x{s["thumb_pointer"]:08X}), '
        f'"{s["signature"]}"}},'
        for s in symbols
    )


def c_ptp_rows(ptp):
    base = 0x1BF0000
    operations = [(o["opcode"], o["case_offset"], o["handler_offset"], 0)
                  for o in ptp["operations"]]
    case = ptp["default_9804"]
    operations.append((case["opcode"], case["case_offset"], None, case["response"]))
    return "\n".join(
        f'    {{UINT16_C(0x{op:04X}), UINT16_C(0x{response:04X}), '
        f'UINT32_C(0x{base + offset:08X}), UINT32_C(0x{base + handler if handler is not None else 0:08X})}},'
        for op, offset, handler, response in sorted(operations)
    )


def at(obj, path):
    for key in path.split("."):
        obj = obj[int(key) if isinstance(obj, list) else key]
    return obj


def verify(root=ROOT):
    v24, rtos = (load_pinned(root / "registry" / name, digest)
                 for name, digest in REGISTRIES.items())
    abi, ptp, video = (sdk_table(name) for name in ("abi_v24.json", "ptp_v24.json", "video_v24.json"))
    require(abi["schema"] == 1 and abi["registry_sha256"] == REGISTRIES, "ABI registry binding mismatch")
    require(abi["target"] == v24["target"] and v24["target"]["bin_sha256"] ==
            rtos["target"]["member_sha256"] == video["firmware_sha256"] == MEMBER_SHA256
            and v24["target"]["version_bcd"] == rtos["target"]["bcd"] == "0240"
            and v24["target"]["bin_size"] == MEMBER_BYTES, "target fingerprint mismatch")
    parts = {p["name"]: p for p in v24["partitions"]}
    require(len(parts) == len(v24["partitions"]) == rtos["target"]["component_count"] == 53
            and len(rtos["verified_components"]) == 12, "partition coverage mismatch")
    for name, row in rtos["verified_components"].items():
        p = parts[name]
        require((p["sha256"], p["size"], p["index"], p["bin_offset"]) ==
                (row["sha256"], row["size"], row["index"], row["member_offset"]), "partition binding mismatch")
    require(all(parts[name]["sha256"] == digest for name, digest in video["segments"].items()),
            "video segment fingerprint mismatch")
    base = abi["components"]
    require(base == {"program": rtos["memory"]["program_link_base"],
                     **{k: rtos["memory"]["modules"][k]["link_interval"][0]
                        for k in ("postboot1", "postboot5")}}, "component base mismatch")
    require(rtos["kernel"]["clock_word_link_va"] == 0x026E9E58
            and rtos["kernel"]["tasks"]["distinct_ids"] == 294
            and rtos["kernel"]["control_blocks"]["record_array_link_va"] == 0x02A48400
            and rtos["kernel"]["control_blocks"]["vendor_stride"] == 324, "snapshot layout mismatch")
    languages = rtos["resources_and_modules"]["osd"]["osdover"]
    require(len(languages["fdl_markers"]) == 7 and languages["languages"]["language_count"] == 29
            and languages["languages"]["ids_per_language"] == 12358, "language coverage mismatch")
    review = v24["static_analysis"]["program_symbols"]["review"]
    require(review["file_formats"]["size_choices"] == [9, 17]
            and review["file_formats"]["rgb_upper_clamp"] == 4032, "LUT constants mismatch")
    graphics = {row["name"]: row for table in review["graphics_tables"] for row in table["records"]}
    for table, (count, start) in zip(review["graphics_tables"], ((36, 0xCBEFF8), (7, 0xCC10F8)), strict=True):
        records = table["records"]
        require(len(records) == count and table["file_start"] == start and table["record_size"] == 8,
                "graphics table layout mismatch")
        raw = bytearray()
        for i, row in enumerate(records):
            require(row["record_offset"] == start + i * 8, "graphics record offset mismatch")
            raw.extend(struct.pack("<II", row["name_pointer"], row["thumb_pointer"]))
        require(sha(raw) == table["records_sha256"], "graphics record digest mismatch")
    require(ptp["postboot5_sha256"] == parts["postboot5"]["sha256"], "PTP segment fingerprint mismatch")
    operations = {f'ptp_{o["opcode"]:04X}': o for o in ptp["operations"]}
    advertised = {op for table in ptp["capability_tables"] for op in table["adjacent_extension_codes"]}
    require(advertised == {o["opcode"] for o in operations.values()} and len(advertised) == 7,
            "PTP capability/handler mismatch")
    default = ptp["default_9804"]
    require(default["opcode"] == 0x9804 and default["opcode"] not in advertised
            and default["opcode"] - default["compare_base"] == 0x100
            and default["opcode"] - default["compare_base"] not in default["compared_deltas"]
            and default["response"] == 0x2005, "PTP default branch mismatch")
    symbols = abi["symbols"]
    require(len(symbols) == len({row["name"] for row in symbols}) == 83, "ABI symbol coverage mismatch")
    require([s["name"] for s in symbols if s["binding"] == "v24:graphics"] == list(graphics),
            "graphics symbol order mismatch")

    for s in symbols:
        va, component, binding = s["va"], s["component"], s["binding"]
        require(va % 2 == 0 and s["thumb_pointer"] == va | 1
                and base[component] <= va <= base[component] + parts[component]["size"] - 8
                and re.fullmatch(r"[0-9a-f]{64}", s["entry_8b_sha256"]), "invalid Thumb reference")
        if binding == "v24:graphics":
            g = graphics[s["name"]]
            require((va, s["thumb_pointer"], va - base[component]) ==
                    (g["link_va"], g["thumb_pointer"], g["file_offset"]), "graphics reference mismatch")
        elif binding.startswith("rtos:") or binding.startswith("v24:"):
            source, path = binding.split(":", 1)
            value = at(rtos if source == "rtos" else v24, path)
            # Legacy code spans and entry offsets are component-relative.
            if component == "postboot1" or path.startswith(("kernel.instruction_evidence",
                                                            "media_abi.instruction_evidence",
                                                            "media_abi.monitor_lut",
                                                            "static_analysis")):
                value += base[component]
            require(va == value, f"{s['name']} registry address mismatch")
        elif binding == "ptp:handler":
            require(va == base[component] + operations[s["name"]]["handler_offset"], "PTP handler mismatch")
        elif binding == "ptp:default_case":
            require(va == base[component] + default["case_offset"], "PTP default address mismatch")
        else:
            require(binding == "P4-B", "unknown ABI evidence binding")

    header = (ROOT / "sdk/include/mc892_sdk.h").read_text(encoding="ascii")
    require(header.split("/* ABI rows begin */\n")[1].split("\n/* ABI rows end */")[0] == c_rows(symbols),
            "C ABI table mismatch")
    require(header.split("/* PTP rows begin */\n")[1].split("\n/* PTP rows end */")[0] == c_ptp_rows(ptp),
            "C PTP table mismatch")
    return {"member_sha256": MEMBER_SHA256, "registries": REGISTRIES.copy(), "symbols": len(symbols),
            "graphics": len(graphics), "partitions": len(parts), "rtos_components": len(rtos["verified_components"])}
