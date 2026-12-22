"""Read-only MC892 V2.40 feature, lens FPGA and scheduler evidence."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
from zipfile import BadZipFile

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import inspect_container as upd
from s1_abi_probe import objdump_rows
import s1_assets_fpga_probe as assets
from s1_coproc_re import mcu_listing, parse_listing, startup_data, usb_payload, vector_table
import s1_eep_probe as eep
from s1_rootfs_inspector import SquashFS, _unpack_zimage, inflate
import s1_rtos_probe as rtos
import s1_updater_map as stock
import s1_video_tables as video


P = stock.PROGRAM_BASE
PB1 = video.SEGMENT_BASES["postboot1"]
PB3 = video.SEGMENT_BASES["postboot3"]
NAMES_400M = (0x2F, 0x33, 0x35, 0x3B, 0x3E, 0x41, 0x46, 0x49, 0x4C,
              0x84, 0x8A, 0x8C, 0x8F, 0x93, 0x96, 0x9B, 0x9E, 0xA1)
TRELLIS_REV = "9754ff473bfaa1e6edfaf57ce13bd447c76a88f6"
UNKNOWN = "UNKNOWN"
NOT_RUN = "NOT_RUN"


def require(value, reason):
    if not value:
        raise ValueError(reason)


def load_firmware(path):
    """Bind every top-level component to the pinned V2.40 member and descriptor digest."""
    image, crc = upd.load(Path(path))
    with image:
        digest = upd.sha256(image)
        require(digest == stock.MEMBER_SHA, "unexpected official UPD member")
        stock.header_report(image)
        parts, entries = {}, {}
        with upd.decoder(upd.read_key(stock.DEFAULT_KEY_FILE)) as decode:
            for index, (name, offset, size, p14, flag, expected, iv) in enumerate(stock.descriptor_table(image)):
                with image[offset:offset + size] as block:
                    data = decode(iv, block) if flag == 3 and size else bytes(block)
                require(upd.sha256(data) == expected.hex(), f"component {index} digest")
                require(name not in entries, f"duplicate component {index}")
                parts[name] = data
                entries[name] = {"index": index, "member_offset": offset, "p14": p14,
                                 "bytes": size, "flag": flag, "sha256": expected.hex(),
                                 "structure": assets.PART_FORMATS[index]}
    require(len(entries) == 53, "incomplete component census")
    return parts, entries, {"model": "MC892", "version": "2.40", "member_sha256": digest,
                            "outer_crc32": f"{crc:08x}", "verified_components": len(entries)}


def instructions(data, checks, *, base=0):
    """Decode named instruction starts, requiring both mnemonic and operands."""
    result = []
    for offset, op, args in checks:
        require(0 <= offset <= len(data) - 2, f"instruction bounds at {offset:#x}")
        rows = objdump_rows(data[offset:offset + 4], base + offset, True)
        require(rows and rows[0][0] == base + offset and rows[0][2:] == (op, args),
                f"instruction witness at {offset:#x}")
        result.append([offset, op, args])
    return result


def calls(data, edges, *, base=0):
    return instructions(data, ((site, op, hex(base + target)) for site, op, target in edges), base=base)


def runs(values):
    """Half-open runs of sorted distinct integer indices."""
    result = []
    for value in values:
        if result and result[-1][1] == value:
            result[-1][1] += 1
        else:
            result.append([value, value + 1])
    return result


def expand_frame(data, dictionary, width):
    """Independent bounded decoder for one byte-aligned B8 record."""
    require(len(dictionary) == 8 and width > 0 and data, "invalid compressed frame geometry")
    source = int.from_bytes(data, "big")
    remaining = 8 * len(data)

    def take(n):
        nonlocal remaining
        require(remaining >= n, "truncated compressed frame")
        remaining -= n
        return (source >> remaining) & ((1 << n) - 1)

    frame = bytearray(width)
    for index in range(width):
        if not take(1):
            continue
        if take(1):
            frame[index] = take(8)
        else:
            is_dictionary = take(1)
            symbol = take(3)
            frame[index] = dictionary[symbol] if is_dictionary else 1 << symbol
    require(remaining < 8 and not source & ((1 << remaining) - 1), "compressed frame padding")
    return bytes(frame)


def efb_details(data, offset, end):
    row = assets.efb_record(data, offset, end)
    row["inline_crc_bytes_observed"] = 0 if not row["flags"] & 0x80 else UNKNOWN
    row["bit4_observed"] = (row["flags"] >> 4) & 1
    if row["registers"] is not None:
        row["register_addresses"] = dict(zip(row["registers"], range(0x40, 0x45)))
        row["command_requests"] = [name for bit, name in enumerate(("WR", "RD", "STO", "STA"), 4)
                                   if row["registers"]["CMDR"] & (1 << bit)]
        row["txdr_on_wire"] = UNKNOWN
        row["i2c_master_clock_divisor"] = 4 * row["prescale"]
    return row


def tile_bits(frames, first_frame, first_bit, width, height):
    require(0 <= first_frame < first_frame + width <= len(frames)
            and 0 <= first_bit < first_bit + height <= 1560, "tile outside CRAM")
    mask = (1 << height) - 1
    return [(frames[index] >> first_bit) & mask for index in range(first_frame, first_frame + width)]


def bit_matrix(data, parsed):
    dictionary = bytes.fromhex(parsed["dictionary_on_wire"])[::-1]
    width, prefix = parsed["expanded_frame_bytes"], parsed["frame_prefix_padding_bytes"]
    decoded = [expand_frame(data[start:end], dictionary, width) for start, end in parsed["frames"]]
    require(all(not any(frame[:prefix]) for frame in decoded), "expanded frame prefix")
    require(upd.sha256(b"".join(decoded)) == parsed["expanded_sha256"], "independent frame digest")
    payload = [frame[prefix:] for frame in decoded]
    frames = [int.from_bytes(frame, "big") for frame in payload]
    frame_weights = [frame.bit_count() for frame in frames]
    columns = [0] * parsed["frame_payload_bits"]
    for frame in frames:
        while frame:
            lowest = frame & -frame
            columns[lowest.bit_length() - 1] += 1
            frame ^= lowest
    require(sum(frame_weights) == sum(columns), "matrix bit census differs by axis")
    return frames, {
        "shape": [len(frames), len(columns)], "expanded_bytes": len(frames) * width,
        "payload_sha256": upd.sha256(b"".join(payload)), "set_bits": sum(frame_weights),
        "nonzero_frames": sum(weight > 0 for weight in frame_weights),
        "nonzero_frame_ranges": runs(i for i, weight in enumerate(frame_weights) if weight),
        "nonzero_bit_columns": sum(weight > 0 for weight in columns),
        "nonzero_bit_column_ranges": runs(i for i, weight in enumerate(columns) if weight),
        "ones_by_frame": frame_weights, "ones_by_column": columns,
        "distinct_frames": len(set(frames)),
        "adjacent_nonidentical_frames": sum(a != b for a, b in zip(frames, frames[1:])),
        "coordinate_system": "frame order on wire; column 0 at the LSB of the last payload byte",
    }


def config_features(frames):
    # Selected LCMXO2-4000 tilegrid rectangles and CFG0/CFG1 bits, Project Trellis DB (CC0).
    regions = {}
    for index in range(4):
        bit = 155 + 48 * index
        for name, first, width in ((f"CFG{index}", 615, 6), (f"CIB_CFG{index}", 0, 29)):
            yes = [[i, j] for i, value in enumerate(tile_bits(frames, first, bit, width, 48))
                   for j in range(48) if value & 1 << j]
            regions[name] = {"first_frame": first, "first_bit": bit, "width": width,
                             "height": 48, "set_bits": len(yes), "local_set_coordinates": yes}
    cfg0 = {tuple(pair) for pair in regions["CFG0"]["local_set_coordinates"]}
    cfg1 = {tuple(pair) for pair in regions["CFG1"]["local_set_coordinates"]}
    # Coordinates transcribed from the pinned 4000 tilegrid and CIB_CFG1/2/3 bits.db.
    rows = tuple(range(29, 262, 29)) + tuple(range(319, 552, 29))
    kinds = {
        "PLC": (rows, range(59, 1452, 48), 29, 48),
        "PIC_T0": ((615,), (395, 443, 491, 539, 587, 635, 683, 827, 875, 923, 971, 1019,
                             1067, 1115, 1163, 1211, 1259, 1307), 6, 48),
        "PIC_B0": ((609,), (107, 155, 251, 299, 395, 443, 539, 587, 683, 827, 923, 971,
                             1067, 1115, 1211, 1259, 1355, 1403), 6, 48),
        "PIC_R1": (tuple(row for row in rows if row != 319), (1499,), 29, 59),
        "PIC_L1": (tuple(row for row in rows if row not in (29, 203, 319)), (0,), 29, 59),
    }
    counts = {}
    for kind, (first_frames, first_bits, width, height) in kinds.items():
        weights = [sum(word.bit_count() for word in tile_bits(frames, frame, bit, width, height))
                   for frame in first_frames for bit in first_bits]
        counts[kind] = {"tiles": len(weights), "nonzero_tiles": sum(weight > 0 for weight in weights),
                        "set_bits": sum(weights)}
    routes = []
    for region, source, sink, bits in (
        ("CIB_CFG1", "G_VSTX0200", "G_VSTX0200_B2T", ((1, 23), (2, 25))),
        ("CIB_CFG2", "BRANCH_HPBX0000", "JCLK1", ((27, 27), (27, 30))),
        ("CIB_CFG2", "H02W0501", "V00T0000", ((21, 18), (23, 16))),
        ("CIB_CFG2", "V00T0000", "JC4", ((13, 9), (13, 12))),
        ("CIB_CFG3", "V06N0303", "W1_H02W0501", ((11, 30), (12, 28))),
    ):
        set_bits = {tuple(pair) for pair in regions[region]["local_set_coordinates"]}
        routes.append({"region": region, "source": source, "sink": sink,
                       "required_set_bits": bits, "match": set(bits) <= set_bits})
    # Inverted INIT bits, LSB first, for SLICEA.K0 at the densest PLC tile R13C19.
    lut = tile_bits(frames, 348, 875, 29, 48)
    init_bits = [not (lut[frame] & 1 << bit) for bit in (12, 11, 9, 10, 8, 7, 5, 6) for frame in (27, 26)]
    return {"trellis_revision": TRELLIS_REV, "regions": regions,
            "tile_type_counts": counts, "routing_examples": routes,
            "lut_example": {"tile": "R13C19:PLC", "name": "SLICEA.K0.INIT",
                            "value": sum(bit << i for i, bit in enumerate(init_bits))},
            "gsr_configured": (5, 40) in cfg0, "donephase_index": int((5, 30) in cfg0) + 2 * ((5, 32) in cfg0),
            "i2c_port_enabled": (5, 38) in cfg1, "master_spi_port_bit": (5, 32) in cfg1,
            "slave_spi_port_enabled": (5, 36) in cfg1, "osch_mode_bit": (5, 14) in cfg1,
            "hard_ip": {"secondary_i2c_runtime": UNKNOWN, "wishbone_clock_hz": UNKNOWN,
                        "board_netlist": UNKNOWN}}


def fpga_report(data):
    parsed = assets.fpga(data)
    expected = (0x3B, 0xE2, 0x02, 0x22, 0x46, 0xB8, 0x72, 0xC2, 0x22, 0x5E)
    require(tuple(cmd["op"] for cmd in parsed["commands"]) == expected, "stock FPGA command sequence")
    commands = []
    public_tn1246 = {0xE2: "16.4", 0x46: "16.17", 0xC2: "16.29", 0x5E: "16.19"}
    for cmd in parsed["commands"]:
        commands.append({**cmd, "tn1246_section_or_table": public_tn1246.get(cmd["op"]),
                         "format_evidence": "EFB preload / TN1246 register map" if cmd["op"] == 0x72 else
                         "Project Trellis command framing"})
    frames, matrix = bit_matrix(data, parsed)
    offset = parsed["efb_configurations"][0]["offset"]
    efb = efb_details(data, offset, parsed["usercode_crc_span"][1])
    require(efb["end"] == parsed["commands"][7]["offset"], "EFB record boundary")
    return {"status": "OFFLINE_VERIFIED", "part": parsed["metadata"]["Part"],
            "device_id": parsed["device_id"], "ctrl0": parsed["ctrl0"],
            "ctrl0_bit30": {"observed": parsed["ctrl0"] >> 30 & 1, "vendor_meaning": UNKNOWN},
            "declared_length": parsed["declared_length"], "revision_word": parsed["revision_word"],
            "bitstream_range": parsed["bitstream"], "sync": parsed["sync"], "commands": commands,
            "usercode": parsed["usercode"],
            "compressed_frames_range": parsed["compressed_frames"], "frames_expanded_sha256": parsed["expanded_sha256"],
            "crc": {kind: {"value": parsed[f"{kind}_crc16"],
                           "spans": parsed["frame_crc_spans"] if kind == "frame" else [parsed[f"{kind}_crc_span"]]}
                    for kind in ("frame", "usercode", "metadata")},
            "matrix": matrix, "fabric": config_features(frames), "efb": efb,
            "explicit_flash_page_writes_in_stream": 0, "explicit_ufm_page_writes": 0,
            "explicit_feature_row_writes": 0, "explicit_ebr_data_blocks": 0,
            "board_test": NOT_RUN}


# Match recognized strings without printing adjacent bytes from the firmware.
SCHEDULER_NAMES = (
    "FreeRTOS V9.0.0", "FreeRTOS", "pxCurrentTCB", "vTaskStartScheduler", "xTaskCreate",
    "xTaskCreateStatic", "vTaskSwitchContext", "prvIdleTask", "vTaskDelay",
    "xQueueGenericCreate", "xPortPendSVHandler", "vPortSVCHandler", "xPortStartScheduler",
    "vPortStartFirstTask", "osKernelStart", "osThreadCreate", "DMW-XLR1", "ThreadX",
)
SCHEDULER_PATTERNS = {}
for encoding in ("ascii", "utf-16le"):
    SCHEDULER_PATTERNS[encoding] = {
        name: re.compile(re.escape(name.encode(encoding))) for name in SCHEDULER_NAMES
    }

PSP_READ = re.compile(rb"\xef\xf3\x09[\x80-\x8f]")
PSP_WRITE = re.compile(rb"[\x80-\x8f]\xf3\x09\x88")
# A32 SRSDB sp!, #SYS_MODE and RFEIA sp!, a Cortex-A port idiom.
A32_SAVE_RETURN = re.compile(rb"\x1f\x05\x6d\xf9")
A32_RESTORE_RETURN = re.compile(rb"\x00\x0a\xbd\xf8")


def signature_scan(data):
    def offsets(pattern, alignment):
        return [hit.start() for hit in pattern.finditer(data) if hit.start() % alignment == 0]

    strings = {}
    for encoding, patterns in SCHEDULER_PATTERNS.items():
        for name, pattern in patterns.items():
            found = offsets(pattern, 1)
            if found:
                strings.setdefault(name, {})[encoding] = found
    for encoding in SCHEDULER_PATTERNS:
        found = offsets(re.compile(re.escape("XLR\0".encode(encoding))), 1)
        if found:
            strings.setdefault("XLR_NUL", {})[encoding] = found
    reads, writes = offsets(PSP_READ, 2), offsets(PSP_WRITE, 2)
    pairs = [[read, write] for read in reads for write in writes if 4 <= write - read <= 128]
    a32_save = offsets(A32_SAVE_RETURN, 4)
    a32_restore = offsets(A32_RESTORE_RETURN, 4)
    return {"strings": strings, "thumb_psp_read": reads, "thumb_psp_write": writes,
            "thumb_psp_pairs_within_128": pairs, "arm_srsdb_sys": a32_save, "arm_rfeia_sp": a32_restore}


def filesystem_scan(fs):
    total_bytes = elf_files = files = 0
    candidates = {}
    nested = []
    for path, inode in fs.entries.items():
        if inode.kind != "file":
            continue
        data = fs.read_file(path)
        files += 1
        total_bytes += len(data)
        elf_files += data.startswith(b"\x7fELF")
        if data.startswith(b"\x1f\x8b\x08"):
            data = inflate(data, 32 << 20, gzip=True)
            nested.append({"path": path, "expanded_bytes": len(data)})
        scan = signature_scan(data)
        if any(scan.values()):
            candidates[path] = scan
    return {"regular_files": files, "elf_files": elf_files, "file_bytes_before_nested_inflate": total_bytes,
            "nested_gzip_files": nested, "candidates_by_file": candidates}


def usb_scheduler(section):
    data, base = usb_payload(section)
    rows, coverage = parse_listing(mcu_listing(data, base), data, base)
    vectors = vector_table(data, base)
    ram, startup = startup_data(data, base, rows)
    require(base == 0x08000C00 and startup["application_entry"] == 0x4AB0, "USBCHARGE launch")
    expected_vectors = {"SVC": 0xF600, "PendSV": 0xF5C2, "SysTick": 0x83DC}
    for vector in (vectors[11], vectors[14], vectors[15]):
        require(vector["value"] == (base + expected_vectors[vector["name"]] | 1), "USBCHARGE scheduler vector")
    edges = (
        (0x4D96, 0x3BA8), (0x3BAA, 0x9E34), (0x9E4C, 0x99D0), (0x9E62, 0xA93C),
        (0x3BE6, 0x99D0), (0xA95E, 0xF602), (0xF5DE, 0x9FE4), (0x83DE, 0x3E6A),
        (0x3E6C, 0xA1AC), (0x3E74, 0xA9A4), (0xA9AC, 0x9F2C),
        (0x99DC, 0xF3A4), (0x99E6, 0xF3A4),
    )
    checks = [
        (0xF5C2, "mrs", "r0, PSP"), (0xF5C8, "ldr", "r2, [r3, #0]"),
        (0xF5CA, "subs", "r0, #32"), (0xF5CC, "str", "r0, [r2, #0]"),
        (0xF5CE, "stmia", "r0!, {r4, r5, r6, r7}"), (0xF5D8, "stmia", "r0!, {r4, r5, r6, r7}"),
        (0xF5DC, "cpsid", "i"), (0xF5E2, "cpsie", "i"), (0xF5E8, "ldr", "r0, [r1, #0]"),
        (0xF5F6, "msr", "PSP, r0"), (0xF5FE, "bx", "r3"), (0xF600, "bx", "lr"),
        (0xF60A, "msr", "PSP, r0"), (0xF610, "msr", "CONTROL, r0"), (0xF622, "bx", "r3"),
        (0xA026, "ldr", "r2, [r2, #12]"), (0xA028, "str", "r2, [r0, #40]"),
        (0x99DA, "lsls", "r0, r2, #2"), (0x99E4, "movs", "r0, #84"),
        (0x9E44, "movs", "r2, #64"), (0x9E48, "add", "r1, pc, #36"),
        (0x4B08, "movs", "r7, #16"), (0x4B62, "lsls", "r1, r7, #25"),
        (0x4B70, "str", "r2, [r1, r3]"), (0x4B74, "cmp", "r0, #48"),
        (0x4B7C, "movs", "r2, #3"), (0x4B80, "str", "r2, [r0, #0]"),
        (0x9F3C, "str", "r7, [r4, #80]"), (0xA9B6, "lsls", "r0, r0, #21"),
        (0xA9BA, "str", "r0, [r1, #0]"),
    ]
    checks.extend((site, "bl", hex(base + target)) for site, target in edges)
    for offset, op, operands in checks:
        require(rows.get(offset, ())[:2] == (op, operands), f"USBCHARGE instruction at {offset:#x}")
    # Mnemonic sequences cross-checked against Panasonic's IAR ARM_CM0 portasm.s.
    port_sequences = (
        ("vSetMSP", 0xF5BC, 0xF5C2, "msr bx"),
        ("xPortPendSVHandler", 0xF5C2, 0xF600,
         "mrs ldr ldr subs str stmia mov mov mov mov stmia push cpsid bl cpsie pop "
         "ldr ldr adds ldmia mov mov mov mov msr subs ldmia bx"),
        ("vPortSVCHandler", 0xF600, 0xF602, "bx"),
        ("vPortStartFirstTask", 0xF602, 0xF624, "ldr ldr ldr adds msr movs msr isb pop mov pop pop cpsie bx"),
        ("ulSetInterruptMaskFromISR", 0xF624, 0xF62C, "mrs cpsid bx"),
        ("vClearInterruptMaskFromISR", 0xF62C, 0xF632, "msr bx"),
    )
    port_matches = {}
    for name, start, end, expected in port_sequences:
        actual = [rows[pc][0] for pc in range(start, end, 2) if pc in rows]
        require(actual == expected.split(), f"STM32Cube IAR port sequence at {start:#x}")
        port_matches[name] = {"range": [start, end], "mnemonics_matched": len(actual)}
    tcb_pointer = stock.thumb_literal(data, 0xF5C6)
    state = stock.thumb_literal(data, 0x9FE6)
    idle = stock.thumb_literal(data, 0x9E4A)
    require(tcb_pointer == stock.thumb_literal(data, 0xF602) == state + 40,
            "current TCB literal disagrees across scheduler and port")
    idle_name = ((0x9E48 + 4) & ~3) + 36
    require(data[idle_name:idle_name + 5] == b"IDLE\0" and idle & 1, "idle task arguments")
    remap_register = stock.thumb_literal(data, 0x4B78)
    require(stock.thumb_literal(data, 0x4B68) == base and remap_register == 0x40010000
            and stock.thumb_literal(data, 0xA9B8) == 0xE000ED04, "USBCHARGE vector remap or PendSV request")
    return {"status": "DISASM_VERIFIED", "link_base": base, "payload_part_offset": 16,
            "coverage": coverage, "reset_path": startup, "vectors": [vectors[i] for i in (11, 14, 15)],
            "vector_copy": {"source": base, "destination": 0x20000000, "words": 48,
                            "remap_register": remap_register, "mode": 3},
            "calls_payload_offsets": [list(edge) for edge in edges],
            "instructions_payload_offsets": [list(check) for check in checks],
            "panasonic_iar_port_matches": port_matches,
            "current_tcb_pointer": tcb_pointer, "ready_list_stride": 20,
            "idle_task": {"name_offset": idle_name, "entry_offset": (idle & ~1) - base,
                          "stack_words": 64, "tcb_bytes": 84},
            "identified_entries": {"osKernelStart": 0x3BA8, "osThreadCreate": 0x3BC8,
                                   "vTaskStartScheduler": 0x9E34, "xTaskCreate": 0x99D0,
                                   "xPortStartScheduler": 0xA93C, "vPortStartFirstTask": 0xF602,
                                   "vTaskSwitchContext": 0x9FE4, "xTaskGetSchedulerState": 0xA1AC,
                                   "xPortSysTickHandler": 0xA9A4, "xTaskIncrementTick": 0x9F2C,
                                   "prvIdleTask": (idle & ~1) - base},
            "ram_init_signature_scan": signature_scan(ram),
            "kernel": "FreeRTOS", "version": "V9.0.0",
            "version_basis": "Panasonic STM32Cube L0 source and IAR CM0 port correspondence",
            "device_execution": NOT_RUN}


def osdover_base(pb1):
    return min(stock.thumb_literal(pb1, site) for site in
               (0x196F0, 0x196FE, 0x1970C, 0x1971A, 0x19728, 0x19734, 0x19746))


def scheduler_report(parts, entries, filesystems):
    census = []
    for name, info in entries.items():
        row = {**info, "name": name, **signature_scan(parts[name]), "conclusion": "NO_MATCHED_SCHEDULER"}
        census.append(row)
    by_name = {row["name"]: row for row in census}
    for name, fs in filesystems.items():
        by_name[name]["expanded_filesystem"] = filesystem_scan(fs)
        by_name[name]["conclusion"] = "LINUX_USERSPACE"
    kernel, kernel_info = _unpack_zimage(parts["zimage"])
    by_name["zimage"]["expanded_linux"] = {**kernel_info, **signature_scan(kernel)}
    by_name["zimage"]["conclusion"] = "LINUX"
    usb = usb_scheduler(parts["usbcharge"])
    by_name["usbcharge"]["conclusion"] = "FREERTOS_SCHEDULER"
    pb1 = parts["postboot1"]
    language = rtos.language_tables(pb1, parts["osdover"], PB1, osdover_base(pb1))
    notice = rtos.freertos_context(pb1)
    require(len(notice["utf16_version_occurrences"]) == 1
            and notice["utf16_version_occurrences"][0]["preceding_xlr_label"], "XLR license text")
    by_name["postboot1"]["conclusion"] = "XLR_LICENSE_RESOURCE"
    by_name["osdover"]["conclusion"] = "XLR_LANGUAGE_INDEX"
    threadx = re.search(rb"ThreadX SMP/[^\x00\r\n]{1,100}", parts["program"])
    require(threadx and b"G5.6.1.5.1" in threadx[0], "ThreadX version banner")
    by_name["program"]["conclusion"] = "THREADX_SMP"
    by_name["program"]["threadx_banner_offset"] = threadx.start()
    by_name["program"]["threadx_instruction_evidence"] = instructions(parts["program"], (
        (0xEF4E2, "sub.w", "r4, r4, #324"),
        (0xEF590, "bl", "0x1240e0"),
        (0x12415A, "str", "r0, [r4, #0]"),
    ))
    for row in census:
        if not row["bytes"]:
            row["conclusion"] = "EMPTY"
        elif row["conclusion"] == "NO_MATCHED_SCHEDULER" and (
                row["thumb_psp_pairs_within_128"] or (row["arm_srsdb_sys"] and row["arm_rfeia_sp"])):
            row["conclusion"] = "ISA_ENCODING_CANDIDATE"
    return {"status": "DISASM_VERIFIED", "partitions_scanned": len(census), "partitions": census,
            "freertos_scheduler_partitions": ["usbcharge"], "usbcharge": usb,
            "license": {**language["xlr_license"], "evidence": notice["utf16_version_occurrences"],
                        "external_accessory_firmware": NOT_RUN},
            "negative_scope": "declared images and unpacked Linux files; bounded string and ISA fingerprint search",
            "undecoded_custom_isa_kernel_identity": UNKNOWN}


def activation_report(parts, entries):
    p = parts["program"]
    act = eep.act_consumers(parts, entries)
    areas = eep.area_transfers(p)
    _, markers = eep.marker_table(p)
    selection = eep.selection_report(p, parts, markers, areas)
    require(selection["act"]["valid_a_b"] == (True, True) and parts["eep_act_a"] == parts["eep_act_b"],
            "ACT release mirrors")
    require(all(selection["ow"]["valid_a_b"]) and parts["eep_ow_a"] == parts["eep_ow_b"], "OW release mirrors")
    card = video.card_io_evidence(p)["files"]
    path = calls(p, (
        (0x5349E0, "bl", 0x4E4DCC), (0x5349EA, "bl", 0x4CCC46),
        (0x534A26, "bl", 0x4CC98E), (0x51C3F2, "bl", 0x534956),
        (0x51C478, "bl", 0x380D12), (0x51C4AA, "bl", 0x37F3FC),
        (0x51C486, "bl", 0x48A1C6), (0x51C494, "bl", 0x380D36),
        (0x38BCBC, "bl", 0x489FDE), (0x48A024, "bl", 0x489DF6),
        (0x48A17C, "bl", 0x489DF6), (0x489E16, "bl", 0x489DA2), (0x489E24, "bl", 0x489DA2),
        (0x489DC2, "bl", 0x147968),
    ))
    checks = instructions(p, (
        (0x5349B6, "movs", "r2, #128"), (0x5349C8, "cmp", "r0, #128"),
        (0x5349EE, "cbz", "r0, 0x5349f6"), (0x534AD2, "str", "r0, [r6, #0]"),
        (0x51C466, "ldr", "r0, [sp, #0]"), (0x51C4B0, "beq.n", "0x51c486"),
        (0x48A1CA, "str", "r0, [r1, #12]"), (0x489DFA, "ldr", "r1, [r0, #12]"),
        (0x489E02, "ldrh.w", "r1, [r1, #510]"),
    ))
    state = stock.thumb_literal(p, 0x48A1C6)
    require(state == stock.thumb_literal(p, 0x489DF6) == selection["state_va"], "ACT dirty flag identity")
    return {"status": "DISASM_VERIFIED", "card_files": card,
            "card_to_work_page": {"call_sites": path[:8], "instructions": checks[:6],
                                  "issued_file_test": NOT_RUN},
            "deferred_commit": {"call_sites": path[8:], "instructions": checks[6:],
                                "state_base": state, "flag_offset": 12, "successful_media_write": NOT_RUN},
            "activation_mirrors": selection["act"], "ow_mirrors": selection["ow"],
            "marker": 0x1234,
            "working_page": act["working_va"], "read_pages": act["read_pages"],
            "program_reads": act["program_reads"], "program_or": act["program_or"],
            "postboot1_reads": act["postboot1_reads"],
            "consumers": act["program_consumer_examples"], "stock_predicates": act["stock_predicates"],
            "read_edge_counts": {k: v["count"] for k, v in act["direct_edges_by_program_offset"].items()}}


def region_report(parts):
    p = parts["program"]
    working = eep.area_transfers(p)["eep_ow_a"]["read_buffer"]
    fields = [stock.thumb_literal(p, 0x39B6B6), stock.thumb_literal(p, 0x39B6DA) + 2]
    offsets = [address - working for address in fields]
    require(offsets == [0x15C26, 0x15C28], "destination fields outside OW model")
    values = {name: [struct.unpack_from("<H", parts[name], off)[0] for off in offsets]
              for name in ("eep_ow_a", "eep_ow_b")}
    embedded = [struct.unpack_from("<H", p, address - P)[0] for address in fields]
    require(values["eep_ow_a"] == values["eep_ow_b"] == embedded, "destination template copies differ")
    calls_found = calls(p, (
        (0x1481AC, "bl", 0x39B6B6), (0x1481B2, "bl", 0x39B6E2),
        (0x148258, "bl", 0x148246), (0x14825E, "bl", 0x39B6B6), (0x148266, "bl", 0x39B6E2),
        (0xF4804, "bl", 0x1482A0), (0xF480A, "bl", 0x148256), (0xF4810, "bl", 0x1481A8),
        (0xF4818, "bl", 0x39B72A), (0x3B46DA, "bl", 0x39B742), (0x3B4732, "bl", 0x39B742),
    ))
    checks = instructions(p, (
        (0x39B6B8, "ldrh", "r0, [r0, #0]"), (0x39B6DE, "ldrh", "r0, [r0, #0]"),
        (0x39B6D0, "cmp", "r0, #21"), (0x39B6D4, "movw", "r0, #265"),
        (0x39B6E8, "sub.w", "r1, r0, #256"), (0x39B6EC, "subs", "r1, #29"),
        (0x39B6F0, "movw", "r0, #256"), (0x39B72C, "stmia", "r3!, {r0, r1, r2}"),
        (0x39B744, "ldr", "r0, [r0, #0]"),
        (0x148204, "tbb", "[pc, r0]"), (0x148220, "tbb", "[pc, r0]"),
        (0xF47F8, "ubfx", "r0, r0, #4, #1"), (0xF47FC, "strh.w", "r0, [r5, #76]"),
        (0x148248, "ldrh.w", "r0, [r0, #76]"),
        (0x148262, "cmp", "r0, #1"), (0x14827C, "beq.n", "0x14829c"),
    ))
    switch_true = [0x102, 0x105, 0x107, 0x108, 0x114]
    for start, first, count in ((0x148208, 0x109, 11), (0x148224, 0x117, 27)):
        targets = [start + 2 * value for value in p[start:start + count]]
        require(set(targets) == {0x148240, 0x148242}, "region jump table destinations")
        switch_true.extend(first + index for index, addr in enumerate(targets) if addr == 0x148240)
    model_state = stock.thumb_literal(p, 0x148246)
    require(stock.thumb_literal(p, 0xF472C) == model_state, "boot strap state base")
    cache = stock.thumb_literal(p, 0x39B742)
    require(cache == stock.thumb_literal(p, 0x39B72A), "body gate cache base")
    return {"status": "DISASM_VERIFIED", "ow_working_base": working, "addresses": fields,
            "page": offsets[0] // eep.PAGE, "offsets": offsets,
            "stock_templates": values, "region_code_normalizations": {0x15: 0x109, 0x11D: 0x100},
            "sales_country_names": UNKNOWN, "region_class_1_codes_if_word26_nonzero": sorted(switch_true),
            "body_strap": {"register": stock.thumb_literal(p, 0xF47F2) + 24, "bit": 4,
                           "cached_halfword_address": model_state + 76},
            "boot_predicate_cache": {"base": cache, "entries": [0x1481A8, 0x148256, 0x1482A0]},
            "program_calls": calls_found, "program_instructions": checks}


def english_license_features(parts):
    pb1, osd = parts["postboot1"], parts["osdover"]
    base = osdover_base(pb1)
    site = 0xE292E + 2 * pb1[0xE292F]
    if site == 0xE29F2:
        site = 0xE291A
    table = stock.thumb_literal(pb1, site + 2) - base
    evidence = {}
    for ident, prefix in ((1759, "System Frequency"), (1817, "NTSC region"), (1818, "PAL region"),
                          (3377, "Photo Style: V-Log"), (3381, "V-Log"), (3383, "V-Log View Assist"),
                          (3425, "HDMI RAW Data Output\nRec Quality: 6K/5.9K/5.4K/C4K"),
                          (3426, "HDMI RAW Data Output")):
        ptr = stock.word(osd, table + 4 * ident)
        require(osd.startswith(prefix.encode("utf-16le"), ptr - base), f"English resource ID {ident}")
        evidence[ident] = {"osdover_offset": ptr - base, "prefix": prefix}
    return evidence


def video_report(parts, rootfs):
    p, pb1, pb3 = (parts[name] for name in ("program", "postboot1", "postboot3"))
    xml = rootfs.read_file(video.MENU_PATH)
    parsed = video.parse_program(p)
    menu = video.menu_data(xml)
    resources = video.postboot_resources(pb1, pb3)
    all_i = video.all_i_evidence(parsed, resources, menu)
    require(tuple(all_i["ui_qids"]) == tuple(all_i["direct_qids"]) == NAMES_400M,
            "ALL-I physical and UI dispatch disagree")
    all_i.update(video.verify_all_i_paths(parsed, all_i, p))
    templates = parsed["templates"]
    union = set().union(*(set(group["qids"]) for group in templates.values()))
    fallback = {}
    for site in (0x3B475E, 0x3B4762, 0x3B4766):
        offset = stock.thumb_literal(p, site) - P
        fallback[site] = {"offset": offset, "qids": video.halfwords(p, offset)}
    require(len(union) == 57 and len(menu["quality_values"]) == 56, "menu scope")
    require(not any(set(group["qids"]) & set(NAMES_400M) for group in fallback.values())
            and not all_i["in_templates"] and not all_i["xml_values"], "400M leaked into a stock list")
    require(len(all_i["named_profiles"]) == 12, "400M encoder labels")
    selection = instructions(p, (
        (0x3B46DA, "bl", "0x39b742"), (0x3B46DE, "cmp", "r0, #1"),
        (0x3B46E4, "beq.n", "0x3b46fc"), (0x3B46EA, "cmp", "r0, #1"),
        (0x3B4712, "ldrh.w", "r1, [r0, r5, lsl #1]"),
        (0x3B472E, "cmp", "r0, #1"), (0x3B4732, "bl", "0x39b742"),
        (0x3B4792, "bl", "0x3b4566"), (0x37D3F4, "bl", "0x3b4566"),
        (0x37D3FC, "bl", "0x3b471e"), (0x4A4786, "bic.w", "r6, r1, #32768"),
    ))
    choice_literals = {name: stock.thumb_literal(p, site) - P for name, site in
                       (("ntsc", 0x3B46EE), ("mixed", 0x3B46F8), ("other_clock", 0x3B46FC), ("pal", 0x3B4700))}
    require(choice_literals == {name: value["offset"] for name, value in templates.items()}, "template pools")
    capabilities = video.capability_evidence(parts, xml)
    grid = parsed["raster_geometry"]
    output = video.hdmi_raw_modes(grid, pb1)
    open_gate = parsed["dispatch"][0xCF]
    require(open_gate["format_ids"] == [673] and set(open_gate["templates"]) == {"ntsc", "mixed"},
            "Open Gate dispatch")
    fmt = next(row for row in parsed["formats"] if row["id"] == 673)
    profile = parsed["encoder_profiles"][fmt["profile_indices"][0]]
    require((profile["coded_width"], profile["coded_height"], profile["cadence"]) == (5952, 3968, "24000/1001"),
            "Open Gate coded dimensions or clock")
    media = video.media_text_evidence(pb3, parsed)
    dur = video.duration_evidence(parts, parsed)
    checked = video.audit_anchors(parts)
    counts = {clock: dict(Counter(row[clock] for row in dur["mode3_default_base"]))
              for clock in ("clock_zero", "clock_nonzero")}
    duration_instructions = instructions(pb3, (
        (0x78A6, "bl", hex(PB3 + 0x9972)), (0x78AC, "bl", hex(P + 0x4268F6)),
        (0x78B4, "cmp.w", "r4, #1800"), (0x78BA, "movw", "r4, #1799"),
    ), base=PB3)
    b1_other = instructions(pb1, (
        (0x2821C, "ldrb.w", "r3, [sl, #14]"), (0x28226, "cmp", "r0, #37"),
        (0x28256, "movw", "r1, #2700"), (0x28262, "movw", "r1, #900"),
        (0x28268, "movw", "r1, #1800"), (0x2826C, "strh", "r1, [r0, #0]"),
        (0x2826E, "strb.w", "r2, [sl, #14]"), (0x28288, "vdiv.f32", "s2, s1, s0"),
    ))
    ui_labels = instructions(pb1, (
        (0x108304, "movw", "r2, #3383"), (0x126B94, "movw", "r1, #3426"), (0x106798, "movw", "r5, #5933"),
    ))
    return {"status": "DISASM_VERIFIED", "template_union": len(union), "templates": templates,
            "template_selection": {"instructions": selection, "stock_template_offsets": choice_literals,
                                   "fallback_auxiliary_lists": fallback},
            "remote_xml_distinct_qualities": len(menu["quality_values"]), "all_i": all_i,
            "features": {"english_resource_ids": english_license_features(parts), "postboot1_ui_label_instructions": ui_labels,
                         "open_gate_5952x3968": {**open_gate, "format": fmt, "profile": profile},
                         "hdmi_raw": output,
                         "hdmi_raw_request": capabilities["video_io_diagnostics"]["raw_type"],
                         "vlog_metadata": media["metadata_texts"]["V-Log"],
                         "exact_license_word_binding": UNKNOWN, "hardware": NOT_RUN},
            "duration": {**dur, "mode3_histograms": counts, "wrapper_instructions": duration_instructions,
                         "program_wrapper": calls(p, ((0x4268F8, "bl", 0x148256),)),
                         "postboot1_context_field": stock.thumb_literal(pb1, 0x2822A) + 68,
                         "postboot1_instructions": b1_other, "b1_to_b3_dataflow": UNKNOWN,
                         "thermal_notification": {"string_offset": p.index(b"NOTIFY_OVERHEAT\0"),
                                                  "property_table_offset": 0xB0AE30},
                         "thermal_effective_stop": NOT_RUN},
            "legacy_anchor_count": len(checked)}


def lens_checksum(data, initial=0):
    return (sum(data) + initial) & 0xFF


def lens_rx_frame(words):
    """Reassemble the 16 host bytes from the nine LE16 MMIO reads at P+236502."""
    require(len(words) == 9 and all(0 <= word <= 0xFFFF for word in words), "lens RX needs nine halfwords")
    return bytes(byte for left, right in zip(words, words[1:]) for byte in (left & 0xFF, right >> 8))


def lens_report(p, fpga):
    driver = assets.lens_driver(p, stock.thumb_literal(p, 0x28D6E2), fpga["declared_length"])
    base = driver["window_base"]
    setup_calls = calls(p, (
        (0x28CEE4, "bl", 0x46C278), (0x28CEFA, "bl", 0x46C208),
        (0x28CF34, "bl", 0x236422), (0x46C270, "bl", 0x46C12A),
        (0x46C166, "bl", 0x46C38E), (0x46C174, "bl", 0x46C376),
        (0x46C384 + 4, "bl", 0x26659A), (0x46C39C + 4, "bl", 0x26659A),
        (0x2661FC, "bl", 0x16ACE0), (0x28D7B4, "bl", 0x46C284),
        (0x46C2CE, "bl", 0x46C376), (0x46C2DA, "bl", 0x4877B4),
    ))
    registers = instructions(p, (
        (0x46C162, "movs", "r1, #20"), (0x46C178, "ldrb.w", "r0, [sp, #22]"),
        (0x46C17C, "lsrs", "r0, r0, #4"), (0x46C17E, "lsls", "r0, r0, #31"),
        (0x46C180, "bne.n", "0x46c16a"), (0x46C1EA, "ldrb.w", "r0, [sp, #22]"),
        (0x46C1EE, "mvns", "r0, r0"), (0x46C1F0, "lsls", "r0, r0, #30"),
        (0x23632E, "bfi", "r2, r0, #6, #1"), (0x236312, "bfi", "r2, r0, #2, #1"),
        (0x23642E, "ldrh", "r0, [r0, #0]"), (0x236430, "and.w", "r0, r0, #15"),
        (0x23648E, "bfi", "r2, r0, #13, #1"), (0x23649C, "bic.w", "r1, r1, #32"),
        (0x2364A4, "orr.w", "r1, r1, #32"), (0x236520, "ldrb", "r3, [r1, #0]"),
        (0x236526, "ldrb", "r3, [r1, #3]"), (0x23653C, "movs", "r0, #0"),
        (0x236550, "uxtb", "r0, r0"), (0x236588, "movs", "r0, #105"),
        (0x33878A, "uxtb", "r2, r2"), (0x338794, "cmp", "r0, r2"),
        (0x3387BA, "subs", "r1, r1, #1"), (0x33940A, "adds", "r1, #8"),
    ))
    runtime = calls(p, (
        (0x339366, "bl", 0x1D0612), (0x339376, "bl", 0x1D7046), (0x33937C, "bl", 0x33872A),
        (0x1D704A, "bl", 0x23630C), (0x1D704E, "bl", 0x236476), (0x1D7060, "bl", 0x2364B2),
        (0x1D706A, "bl", 0x2363AA), (0x337D1C, "bl", 0x236536), (0x337D26, "bl", 0x2364D8),
        (0x33875C, "bl", 0x23656C), (0x3387A2, "bl", 0x236502), (0x33880A, "bl", 0x236502),
    ))
    table = stock.thumb_literal(p, 0x339402) - P
    handlers = {}
    for event, target in struct.iter_unpack("<II", p[table:table + 8 * 16]):
        if event == 0xFF:
            break
        require(event not in handlers and (target == 0 or P <= (target & ~1) < P + len(p)),
                "lens event handler table")
        handlers[event] = (target & ~1) - P if target else None
    else:
        raise ValueError("unterminated lens event table")
    require(handlers[2] == 0x339374, "lens receive event")
    rx_short = stock.thumb_literal(p, 0x23656C) - 12 - base
    tx_short = stock.thumb_literal(p, 0x236584) + 6 - base
    require((rx_short, tx_short) == (0x0C, 0x1E), "lens short frame windows")
    flash_commands = {}
    for name, site, delta, expected in (
        ("enable_offline", 0x46C20E, -7, "c60800"), ("erase_cfg", 0x46C232, -4, "0e040000"),
        ("check_busy", 0x46C0FA, 0, "f0000000"), ("init_cfg_address", 0x46C13C, 8, "46000000"),
        ("program_cfg_page", 0x46C14C, 12, "70000000"), ("read_status", 0x46C16A, 4, "3c000000"),
        ("program_done", 0x46C1CA, 16, "5e000000"), ("refresh", 0x46C1F6, -10, "790000"),
        ("enable_transparent_for_readback", 0x46C28A, -16, "740800"),
        ("read_cfg_page", 0x46C2C4, 24, "73000001"), ("disable", 0x46C254, -13, "260000"),
        ("noop", 0x46C25E, 20, "ffffffff"), ("read_usercode", 0x46C326, 28, "c0000000"),
        ("read_idcode", 0x46C342, 32, "e0000000"),
    ):
        address = stock.thumb_literal(p, site) + delta - P
        raw = p[address:address + len(expected) // 2].hex()
        require(raw == expected, f"lens configuration constant {name}")
        flash_commands[name] = {"program_reference": site, "program_data_offset": address, "bytes": raw}
    pages, remainder = divmod(fpga["declared_length"], driver["chunk_bytes"])
    require(not remainder, "stock FPGA image has a partial CFG page")
    return {"status": "DISASM_VERIFIED", "driver": driver, "configuration_calls": setup_calls,
            "cfg_flash_commands": flash_commands,
            "configuration_bus": {"address_7bit": driver["address_byte"] >> 1,
                                  "full_chunk_transaction_bytes": 4 + driver["chunk_bytes"],
                                  "cfg_pages_from_declared_size": pages,
                                  "status_reply_byte_index": 2, "busy_mask": 0x10,
                                  "status_be32_busy_bit": 12, "status_be32_required_set_bits_after_done": [8, 9],
                                  "flash_readback": NOT_RUN},
            "runtime_calls": runtime, "register_instructions": registers,
            "event_table_program_offset": table, "handlers_program_offsets": handlers,
            "runtime_interface": {
                "ready_state_offset": 0, "ready_state_mask": 15, "event_states_tested": [7, 9],
                "control_halfword": 0x2A, "control_aux_halfword": 0x2C,
                "long_rx": {"offset": driver["receive"]["offset"], "words": 9, "bytes": 16,
                            "unpack": "low byte of word i, high byte of word i+1"},
                "long_tx": {"offset": driver["transmit"]["offset"], "bytes": 16,
                            "checksum_bytes": 15, "checksum_seed": 0},
                "short_rx": {"offset": rx_short, "words": 5},
                "short_tx": {"offset": tx_short, "words": 5, "checksum_bytes": 9, "checksum_seed": 0x69},
                "bulk_rx_sum": {"call_path": 0x33872A, "compares_last_byte": True},
                "runtime_i2c_peer": UNKNOWN, "mount_wire_protocol": UNKNOWN, "capture": NOT_RUN}}


def analyze(firmware=None):
    parts, entries, source = load_firmware(firmware or stock.default_firmware())
    filesystems = {name: SquashFS(parts[name]) for name in ("rootfs1", "rootfs2")}
    fpga = fpga_report(parts["lns_fpga"])
    return {"source": source,
            "feature_gates": {"activation": activation_report(parts, entries), "region": region_report(parts),
                              "video": video_report(parts, filesystems["rootfs1"])},
            "fpga": fpga, "lens": lens_report(parts["program"], fpga),
            "scheduler_census": scheduler_report(parts, entries, filesystems)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firmware", type=Path, default=None, help="official V2.40 ZIP or UPD member")
    parser.add_argument("--json", action="store_true", help="indent the JSON report")
    args = parser.parse_args(argv)
    try:
        result = analyze(args.firmware)
    except (ValueError, OSError, BadZipFile, subprocess.SubprocessError) as error:
        # The CLI never reflects input paths, arbitrary exception data or a tool's stderr.
        print(f"MC892 analysis failed ({type(error).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.json else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
