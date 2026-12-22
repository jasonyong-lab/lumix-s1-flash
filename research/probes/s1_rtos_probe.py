"""Read-only static evidence for stock MC892 V2.40. Requires Linux and GNU ARM objdump."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import struct
from zipfile import BadZipFile
import zlib

from inspect_container import ContainerError, sha256
from qemu.s1_hle_runner import load_sample
from s1_abi_probe import objdump_rows, physical_banks
from s1_coproc_re import direct_edges, scatter_source, checked_operands, word_offsets
from s1_rootfs_inspector import SquashFS, elf_metadata
from s1_video_tables import read_with_tool
import s1_updater_map as stock


BASE = stock.PROGRAM_BASE
PARTS = ("loader3", "program", *stock.POSTBOOT, "osdover", "osddata", "dtb", "eep_fix", "rootfs1")
REGISTRY = Path(__file__).resolve().parents[2] / "registry/mc892_rtos_abi.json"
BOOT_START, BOOT_END = 0xE013C, 0xEA50C
CRE_TSK = 0xEF5B0
SOUND_ROW = struct.Struct("<8I")
MASK = 0xFFFFFFFF
require = stock.require
C7_HIGH = re.compile(b"\x07[" + bytes(range(14, 256, 16)) + b"]")
BOUNDARY_PAIR = struct.Struct("<QQ")
DOMAIN_CORE = 0x38740C
DOMAIN_WRAPPERS = dict(zip(("2→3", "3→2", "2→1", "1→2", "3→1", "1→3"), range(0x387472, 0x38749B, 8)))
DOMAIN_EXPANSION = (
    0x390974, 0x3B51A0, 0x3B51CC, 0x3B51E4, 0x3C8E34, 0x3C8E40, 0x3D4FA2, 0x3D4FC4, 0x3D55B4,
    0x4CB110, 0x4CB118, 0x4CB11C, 0x4CB898, 0x4CB8C2, 0x4CB8EA, 0x4CB91C, 0x4CB94E, 0x4CB980,
    0x4CB9B2, 0x4CB9E4, 0x4CB9FA, 0x4CBA10, 0x4CBA28, 0x5D636C, 0x5D6370,
    0xFFAD74, 0xFFAD78, 0xFFAD90, 0x145E218, 0x145E21C, 0x145E220, 0x14E38F8, 0x15FA844, 0x15FA848,
)
DOMAIN_KINDS = ("B.n", "B.w", "BL", "BLX", "CBZ/CBNZ")


def bounds(data, start, end):
    require(0 <= start <= end <= len(data), "evidence span outside component")
    return data[start:end]


def load_stock(firmware, key_file):
    # load_sample checks the complete member before decoding just the requested parts.
    # It delegates all key handling and decryption to inspect_container.
    meta, entries, parts, payload = load_sample(firmware, key_file, PARTS)
    payload.release()
    return meta, entries, parts


def occurrences(data, token):
    require(bool(token), "empty pattern")
    return [m.start() for m in re.finditer(b"(?=" + re.escape(token) + b")", data)]


def window_lookup(rows, address, source_column, destination_column):
    """Replay the four-column software lookup. Status 3 leaves the input in the output."""
    require(len(rows) == 4 and all(len(row) == 4 and all(0 <= v <= MASK for v in row) for row in rows),
            "invalid window table")
    require(0 <= address <= MASK and source_column in (1, 2, 3)
            and destination_column in (1, 2, 3), "invalid window lookup")
    for row in rows:
        size, source, target = row[0], row[source_column], row[destination_column]
        if size and source != 0xDEAD and target != 0xDEAD:
            if source <= address <= ((source + size - 1) & MASK):
                return (target + address - source) & MASK, 2 if address & 63 else 0
    return address, 3


def initial_word(program, copy, address):
    start, size = copy["destination"], copy["size"]
    require(copy["operation"] == "copy" and start <= address <= start + size - 4,
            "word outside initialized data")
    return stock.word(program, copy["r0"] - BASE + address - start)


def homogeneous_bytes(data, link_base):
    """Commit to every maximal 00/FF run, including one-byte runs, in each byte class."""
    require(0 <= link_base <= MASK and link_base + len(data) <= MASK + 1, "invalid 32-bit link interval")
    result = {}
    for value in (0, 255):
        pattern = re.compile(re.escape(bytes([value])) + b"+")
        digest = hashlib.sha256()
        bins = [0] * 4  # [1,16), [16,256), [256,4096), [4096,infinity)
        total = 0
        for match in pattern.finditer(data):
            lo, hi = match.span()
            length = hi - lo
            bins[(length >= 16) + (length >= 256) + (length >= 4096)] += 1
            total += length
            digest.update(BOUNDARY_PAIR.pack(link_base + lo, link_base + hi))
        result[f"{value:02X}"] = {"run_count": sum(bins), "byte_count": total,
                                  "counts_by_length": bins, "boundary_sha256": digest.hexdigest()}
    return {"link_interval": [link_base, link_base + len(data)], "runs": result}


def data_field_fill(data, lo, hi, link_base):
    """Exact byte ranges clipped to a previously identified, occupied data structure."""
    field = bounds(data, lo, hi)
    return {f"{value:02X}": [[link_base + lo + m.start(), link_base + lo + m.end()]
                             for m in re.finditer(re.escape(bytes([value])) + b"+", field)]
            for value in (0, 255)}


def cache_c7_census(data):
    """Count MCR/MCR2 p15,0,Rt,c7,CRm,opc2 using the A32 and T32 halfword orders."""
    groups = {mode: {form: Counter() for form in ("MCR", "MCR2")} for mode in ("A32", "T32")}
    pc_operands = Counter()
    for match in C7_HIGH.finditer(data):
        pos = match.start()
        condition = data[pos+1] >> 4
        for mode in groups:
            if mode == "A32":
                if pos % 4 != 2:
                    continue
                other = pos - 2
            else:
                if pos % 2 or condition < 14 or pos + 4 > len(data):
                    continue
                other = pos + 2
            low, = struct.unpack_from("<H", data, other)
            if low & 0x0F10 != 0x0F10:
                continue
            form = "MCR2" if condition == 15 else "MCR"
            groups[mode][form][(low & 15, low >> 5 & 7)] += 1
            pc_operands[mode, form] += int(low >> 12 == 15)
    return {mode: {form: {"candidates": counts.total(), "rt_15": pc_operands[mode, form],
                          "by_crm_opc2": [[crm, op2, n] for (crm, op2), n in sorted(counts.items())]}
                   for form, counts in forms.items()} for mode, forms in groups.items()}


def loader_startup_data(loader):
    def literal(pc, register):
        op = stock.word(loader, pc)
        require((op & 0xFFFFF000) == (0xE59F0000 | register << 12), "unexpected loader data-bound load")
        return stock.word(loader, pc + 8 + (op & 0xFFF))

    zero = [literal(0x114, 1), literal(0x118, 2)]
    dest = [literal(0x154, 1), literal(0x158, 2)]
    source = literal(0x164, 3)
    require(0 <= source <= len(loader) - (dest[1]-dest[0]) and dest[0] < dest[1] == zero[0] < zero[1],
            "loader copy and zero bounds disagree")
    return {"copy_source": [source, source + dest[1]-dest[0]], "copy_destination": dest,
            "zero_destination": zero,
            "loop_evidence": review(loader, 0x114, 0x19C, (
                (0x124, "mov", "r3, #0"), (0x134, "str", "r3, [r1], #4"),
                (0x14C, "strb", "r3, [r1], #1"), (0x174, "ldr", "r4, [r3], #4"),
                (0x178, "str", "r4, [r1], #4"), (0x194, "strb", "r4, [r1], #1")),
                thumb=False, component="loader3")}


def memory_report(parts, entries):
    program = parts["program"]
    handoff = stock.arm_pc_literal(parts["loader3"], 0x3E0)
    require(handoff == BASE + 4 and stock.arm_pc_literal(program, 0) == BASE + 0x5A2CD0,
            "loader entry or program exception target mismatch")
    arch = stock.program_architecture(program, entries["program"]["member_offset"])
    spans = []
    for index, row in enumerate(arch["scatter"]):
        start, size = row["destination"], row["size"]
        spans.append({"row": index, "operation": row["operation"], "argument_r0": row["r0"],
                      "destination": [start, start + size], "bytes": size})
    modules = {}
    for name, desc in zip(stock.POSTBOOT, arch["overlays"], strict=True):
        size = len(parts[name])
        header = stock.load_header(parts[name], desc[2])
        binding = stock.verify_postboot_binding(header, size, desc, arch)
        _, _, dest, dest_end, source, source_end = header["words"]
        require(source_end-source == dest_end-dest and desc[2] <= source <= source_end <= desc[2]+size,
                "LOAD copy ends or linked source extent disagree")
        modules[name] = {"link_interval": [desc[2], desc[2] + size], "header_words": header["words"],
                         **binding}
    window_rows = [list(row) for row in arch["window_rows"]]
    translations = []
    for addr, source, target in ((BASE, 2, 1), (0x80130000, 1, 2), (0xC0000000, 1, 3), (BASE, 2, 3)):
        mapped, status = window_lookup(window_rows, addr, source, target)
        translations.append({"address": addr, "from_column": source, "to_column": target,
                             "output": mapped, "return_code": status})
    counts = {"program": arch["cp15_encoding_counts"]}
    for name in ("loader3", *stock.POSTBOOT):
        counts[name] = stock.scan_cp15(parts[name])
    loader = parts["loader3"]
    require(stock.arm_pc_literal(loader, 0x23C) == 0x330, "loader3 self-transfer link address mismatch")
    initial = loader_startup_data(loader)
    window = stock.word(program, 0x2574AC) - BASE
    result = {
        "program_link_base": BASE, "normal_entry_link_va": handoff,
        "loader3": stock.boot_l1(parts["loader3"]), "cp15_encoding_counts": counts,
        "runtime_ttbr": "UNKNOWN", "scatter_table_program_offsets": [0xFC, 0x15C],
        "scatter": spans, "modules": modules,
        "scatter_copy": review(program, 0xC4, 0xDE, (
            (0xC8, "ldmiacs", "r0!, {r3, r4, r5, r6}"), (0xCA, "stmiacs", "r1!, {r3, r4, r5, r6}"))),
        "scatter_zero": review(program, 0xE0, 0xFC, (
            (0xE0, "movs", "r3, #0"), (0xEC, "stmiacs", "r1!, {r3, r4, r5, r6}"))),
        "window_table_program_offset": window,
        "loader3_initial_data": initial,
        "homogeneous_image_bytes": {
            "length_bin_lower_bounds": [1, 16, 256, 4096],
            "boundary_digest_input": "per value, ordered maximal [link_start, link_end) pairs as two LE uint64",
            "loader3": homogeneous_bytes(loader, 0), "program": homogeneous_bytes(program, BASE),
            "occupied_data_field_runs": {
                "loader3_copy_source": data_field_fill(loader, *initial["copy_source"], 0),
                "program_scatter": data_field_fill(program, 0xFC, 0x15C, BASE),
                "program_window_table": data_field_fill(program, window, window + 64, BASE)}},
        "cache_c7_encoding_census": {name: cache_c7_census(parts[name]) for name in ("loader3", "program")},
        "window_columns": ["length", "domain_1", "domain_2", "domain_3"],
        "window_rows": window_rows, "software_lookup_examples": translations,
        "window_lookup": review(program, 0x25740C, 0x257472, (
            (0x257410, "ldr.w", "lr, [pc, #152]"), (0x257418, "movw", "ip, #57005"),
            (0x25741C, "str", "r0, [r2, #0]"), (0x257420, "add.w", "r7, lr, r2, lsl #4"),
            (0x257424, "ldr.w", "r4, [r7, r1, lsl #2]"), (0x25742A, "ldr.w", "r7, [r7, r3, lsl #2]"),
            (0x257456, "lsls", "r0, r5, #26"), (0x25745A, "str.w", "r2, [r8]"),
            (0x257460, "movs", "r6, #2"), (0x257464, "movs", "r6, #0"), (0x25746A, "cmp", "r2, #4"))),
        "load_consumer": review(program, 0x1C19BC, 0x1C1A26, (
            (0x1C19C0, "add.w", "r4, r1, r0, lsl #4"), (0x1C19D6, "lsrs", "r2, r0, #11"),
            (0x1C19DE, "bl", "0x147b8c"), (0x1C19EC, "cmp", "r0, r1"),
            (0x1C19F8, "bl", "0x39b898"), (0x1C1A08, "stmia", "r4!, {r1}"),
            (0x1C1A1E, "ldmia", "r4!, {r1}"), (0x1C1A20, "stmia", "r0!, {r1}"))),
        "linux_dtb": physical_banks(parts["dtb"]),
        "runtime_page_permissions": "UNKNOWN",
    }
    return result, arch


def address_domain_edges(parts, bases, targets, excluded=()):
    """Scan edges into reviewed Thumb entries, using the target instruction state."""
    result = {}
    for name, base in bases.items():
        result[name] = [(site, dest, isa, kind) for site, dest, isa, kind in direct_edges(parts[name], base, targets)
                        if (isa == "A32") == (kind == "BLX")
                        and kind in DOMAIN_KINDS and site not in excluded]
    return result


def domain_edge_digest(edges):
    rows = sorted((site, dest, int(isa != "A32"), DOMAIN_KINDS.index(kind))
                  for values in edges.values() for site, dest, isa, kind in values)
    return sha256(b"".join(struct.pack("<IIBB", *row) for row in rows))


def l1_attribute_ranges(loader):
    # memory_report already checks all loop encodings via boot_l1.
    attributes = {t: [None] * 4096 for t in stock.L1_BASES}
    for offset in range(0x4E4, 0x11A4, 48):
        va, count, step, base, attr = (stock.init_operand(loader, offset+4*i, reg)
                                      for i, reg in enumerate((3, 5, 6, 2, 4)))
        first = va // step
        attributes[base][first:first+count+1] = [attr] * (count+1)
    first, *others = attributes.values()
    require(all(row == first for row in others), "loader address attributes differ across L1 tables")
    runs = []
    for index, value in enumerate(first):
        if not runs or runs[-1][2] != value:
            runs.append([index*stock.SECTION, (index+1)*stock.SECTION, value])
        else:
            runs[-1][1] += stock.SECTION
    return runs


def shared_driver_report(rootfs, program, rows):
    fs = SquashFS(rootfs)
    results = []
    drivers = (
        ("cpu_iccdrv", 0x37A4A0, 0x138, 0x394, -4,
         ((0x118, 0xE59F5274), (0x128, 0xE5150004), (0x134, 0xE285500C)),
         (0x37A4AA, "strb", "r1, [r2, #4]")),
        ("cpu_icsmdrv", 0x37A5AC, 0xE0, 0x260, 8,
         ((8, 0xE59F8250), (0xB8, 0xE02A849A), (0xC8, 0xE59A7008), (0xDC, 0xE1A00007)),
         (0x37A5C6, "str", "r4, [r2, #0]")),
    )
    for module, site, call, pool, delta, operands, writer in drivers:
        path = f"/lib/modules/3.18.18/extra/{module}.ko"
        data = fs.read_file(path)
        sections = {s["name"]: s for s in elf_metadata(data)["sections"]}
        initial = sections[".init.text"]["offset"]
        data_section = sections[".data"]
        text = read_with_tool(data, ["arm-none-eabi-objdump", "-dr", "-j", ".init.text", "{image}"]).decode("ascii")
        require(bool(re.search(rf"(?m)^\s*{call:x}: R_ARM_CALL\s+__arm_ioremap\b", text)),
                "Linux shared mapping lacks ioremap relocation")
        require(bool(re.search(rf"(?m)^\s*{pool:x}: R_ARM_ABS32\s+\.data\s*$", text)),
                "Linux shared mapping lacks the descriptor relocation")
        require(all(stock.word(data, initial+off) == value for off, value in operands),
                "Linux shared mapping argument path differs")
        pos = stock.word(data, initial+pool)+delta
        require(0 <= pos <= data_section["size"]-8, "Linux shared mapping descriptor outside .data")
        linux_address, length = struct.unpack_from("<II", data, data_section["offset"]+pos)
        address = stock.thumb_literal(program, site-BASE)
        require(address == linux_address, "shared mapping addresses differ")
        offset, op, args = writer
        rtos_checks = checked_operands(program, offset-BASE, offset-BASE+2, [(offset-BASE, op, args)])
        translated, status = window_lookup(rows, address, 3, 1)
        results.append({"module": path, "init_text_call_offset": call,
                        "ioremap_file_offset": initial+call, "address": address, "mapping_bytes": length,
                        "data_section_offset": pos, "descriptor_relocation_init_offset": pool,
                        "argument_instruction_offsets": [off for off, _ in operands],
                        "rtos_literal_site_va": site, "file_word_offsets": list(word_offsets(data, address)),
                        "rtos_writer_checks": rtos_checks, "domain": 3,
                        "domain_1_projection": translated, "lookup_status": status})
    return results


def domain_report(parts, memory):
    program = parts["program"]
    modules = memory["modules"]
    bases = {"program": BASE, **{name: mod["link_interval"][0] for name, mod in modules.items()}}
    targets = {DOMAIN_CORE, *DOMAIN_WRAPPERS.values(), *DOMAIN_EXPANSION}
    edges = address_domain_edges(parts, bases, targets, excluded=(0x4CB57E,))
    primitive = targets - set(DOMAIN_EXPANSION)
    core_edges = [[site, dest, isa, kind] for site, dest, isa, kind in edges["program"] if dest in primitive]
    pointer_hits = {n: sum(len(list(word_offsets(parts[n], t+bit))) for t in targets for bit in (0, 1))
                    for n in bases}
    table = memory["window_table_program_offset"]
    rows = memory["window_rows"]
    attributes = l1_attribute_ranges(parts["loader3"])
    load = []
    for name, mod in modules.items():
        words = mod["header_words"]
        arguments = [words[2], words[3], words[1]]
        results = [window_lookup(rows, value, 2, 3) for value in arguments]
        load.append({"component": name, "arguments": arguments,
                     "results": [{"address": address, "status": status} for address, status in results]})

    def route(sites):
        checked = []
        for site, target in sites:
            component = next(n for n, base in bases.items() if base <= site < base+len(parts[n]))
            offset = site-bases[component]
            data = parts[component]
            decoded = objdump_rows(data[offset:offset+4], site, True)
            op, args = decoded[0][2:]
            require(op in ("bl", "blx", "b.w", "b.n") and int(args, 16) == target,
                    f"unexpected address consumer edge at {site:#x}")
            checked.append({"component": component, "site_va": site, "target_va": target, "kind": op})
        return checked

    dma_encode = checked_operands(program, 0x323966-BASE, 0x323974-BASE, [
        (0x323968-BASE, "movs", "r2, #188"), (0x32396A-BASE, "strb", "r2, [r3, #0]"),
        (0x32396E-BASE, "ldrb", "r2, [r0, #4]"), (0x323970-BASE, "strb", "r2, [r3, #1]")])
    descriptor_reads = [
        checked_operands(program, site-BASE, site-BASE+2,
                         [(site-BASE, "ldr", f"r1, [r4, #{field}]")])[0]
        for site, field in ((0x324E9E, 8), (0x324EC8, 12))]
    dma_registers = checked_operands(program, 0x324E8E-BASE, 0x324EC8-BASE, [
        (0x324E8E-BASE, "movs", "r7, #0"), (0x324E9C-BASE, "str", "r7, [sp, #80]"),
        (0x324EB4-BASE, "mov.w", "ip, #2"), (0x324EC4-BASE, "str.w", "ip, [sp, #80]")])
    dsb = checked_operands(program, 0x5B76EC-BASE, 0x5B76F0-BASE, [(0x5B76EC-BASE, "dsb", "sy")])
    return {
        "table_offset": table, "table_sha256": sha256(program[table:table+64]),
        "views": {
            "1": {"name": "内存资源描述符视图", "vendor_physical_bus_name": "UNKNOWN"},
            "2": {"name": "CPU 缓存视图", "loader_attribute": 0x15C06,
                  "cache_path": route([(0x48E58E, 0x4CB9E4), (0x48E594, 0x5B7672)])},
            "3": {"name": "CPU 非缓存/共享视图", "loader_attribute": 0x11C02,
                  "dsb_path": route([(0x48E59C, 0x4CB9FA), (0x48E5A4, 0x5B76EC)]), "dsb": dsb}},
        "loader_l1_attribute_ranges": attributes,
        "core": DOMAIN_CORE, "wrapper_by_direction": DOMAIN_WRAPPERS, "core_wrapper_edges": core_edges,
        "expansion_target_vas": sorted(targets), "edge_count": sum(map(len, edges.values())),
        "edge_counts_by_component": {n: len(v) for n, v in edges.items()},
        "edge_sha256": domain_edge_digest(edges),
        "edge_digest_order": "sorted <IIBB site, target, A32/Thumb=0/1, B.n/B.w/BL/BLX/CBZ-CBNZ=0/1/2/3/4",
        "excluded": [{"site_va": 0x4CB57E, "reason": "A32 NOP second halfword"},
                     {"site_va": 0x2554B8, "reason": "A32 BL preserves ARM state for a Thumb target"}],
        "absolute_pointer_candidates_by_component": pointer_hits, "dynamic_indirect_targets": "UNKNOWN",
        "consumers": {
            "pl330": {
                "choose_cpu_view": route([(0x4CB398, 0x33C098), (0x4CB3A4, 0x33C098), (0x4CB3B4, 0x34457C)]),
                "normalize_resource_view": route([(0x2A1574, 0x4CB9B2), (0x2A1586, 0x4CB9B2)]),
                "reenter_cpu_view": route([(0x33C09A, 0x4CB980), (0x4CB988, 0x38749A), (0x4CB996, 0x38748A)]),
                "second_submit": route([(0x2A15C8, 0x34457C)]),
                "backend_submit": route([(0x3445C0, 0x324C56)]),
                "request_reads": descriptor_reads, "register_selectors": dma_registers, "dmamov": dma_encode,
                "backend_encoder_edges": route([(0x324EAC, 0x323966), (0x324ED6, 0x323966)]),
                "commands": [{"register": "SAR", "request_word_offset": 8, "prefix": [0xBC, 0]},
                             {"register": "DAR", "request_word_offset": 12, "prefix": [0xBC, 2]}]},
            "image": route([(0xF6B786, 0x3B51CC), (0xF6B7A8, 0x42CEB6), (0xF6B7CA, 0x3B51E4)]),
            "image_clear_va": 0xF6B798, "fdl_address_conversion": route([(0xF694DE, 0x4CB91C)]),
            "coprocessor_buffer_bounds_va": [0x277BA8, 0x277BB2], "coprocessor_sram_view": "UNKNOWN",
            "load": {"calls": route([(x, 0x4CB898) for x in (0x2F19F8, 0x2F1A00, 0x2F1A18)]),
                     "modules": load},
            "linux_rtos_shared": shared_driver_report(parts["rootfs1"], program, rows),
        },
    }


def key_thresholds(fix, base=0x19000):
    data = bounds(fix, base, base+0x32)
    values = struct.unpack_from("<9H", data, 0x20)
    thresholds = []
    for group in range(2):
        start, step, adjust = values[6*group:6*group+3]
        direction = 2*group-1
        for previous_direction in (0, 1):
            origin = (start-direction*previous_direction*(adjust+1)) & 0xFFFF
            line = [(3+4*(255*((origin+direction*j*step) & 0xFFFF)//1800)+values[3]) & 0xFFFF
                    for j in range(6)]
            if group == 0:
                line = line[::-1]
                line[0] = 0
            else:
                line[-1] = 1023
            thresholds.append(line)
    return thresholds


def key_sample(thresholds, sample, previous, output, key_codes):
    """Replay the ADC comparator, including the preserved byte on a range miss."""
    require(0 <= sample <= 1023 and 0 <= previous <= 1023 and 0 <= output <= 255,
            "invalid key sample")
    if 300 < sample < 528:
        return 0, 0
    low = sample <= 300
    row = int(sample > previous) if low else 2+int(sample < previous)
    codes = key_codes[::-1] if low else key_codes
    for lower, upper, code in zip(thresholds[row], thresholds[row][1:], codes):
        if lower <= sample < upper:
            output = code
            break
    return (0x00800000 if low else 0x01000000), output


def key_report(parts, arch):
    program = parts["program"]
    state = 0x026D725C
    backing = scatter_source(arch["scatter"], state, 0x86)
    require(backing and backing["source_va"] is not None, "key state lacks scatter backing")
    offset = backing["source_va"]-BASE
    thresholds = key_thresholds(parts["eep_fix"])
    pads_raw = bounds(program, 0xC10840-BASE, 0xC10840-BASE+232*8)
    pads = [list(row) for row in struct.iter_unpack("<II", pads_raw)]
    codes = list(program[0xC74574-BASE:0xC74574-BASE+5])
    tbb = 0x224DFC
    checked_operands(program, tbb-BASE, tbb-BASE+4, [(tbb-BASE, "tbb", "[pc, r0]")])
    table = bounds(program, tbb+4-BASE, tbb+4-BASE+19)
    targets = [tbb+4+2*b for b in table]
    ch3 = []
    for condition, jump, pointer in ((0x224E68, 0x224EA4, False), (0x224E6C, 0x224E92, False),
                                     (0x224E70, 0x224E98, False), (0x224E74, 0x224E7A, False),
                                     (0x224E62, 0x224E9E, False), (0x224E7E, 0x224EA8, True),
                                     (0x224E82, 0x224EAC, True), (0x224E86, 0x224E8C, False)):
        _, _, op, args = objdump_rows(program[condition-BASE:condition-BASE+2], condition, True)[0]
        _, _, op2, args2 = objdump_rows(program[jump-BASE:jump-BASE+4], jump, True)[0]
        require(op == "cmp" and args.startswith("r1, #") and op2 == "b.w", "unexpected Channel 3 dispatch")
        ch3.append({"code": int(args[5:]), "target_va": int(args2, 16), "passes_pointer": pointer,
                    "scalar_payload_offset": None if pointer else 3})
    ch4_address = stock.thumb_literal(program, 0x2E303C-BASE)
    ch4 = bounds(program, ch4_address-BASE, ch4_address-BASE+19*8)
    ch4_checks = checked_operands(program, 0x2E3028-BASE, 0x2E3060-BASE, [
        (0x2E3028-BASE, "cmp", "r0, #44"), (0x2E302C-BASE, "cmp", "r0, #255"),
        (0x2E303E-BASE, "ldrb.w", "r3, [r2, r1, lsl #3]"), (0x2E304A-BASE, "ldr", "r0, [r0, #4]"),
        (0x2E3056-BASE, "cmp", "r1, #19"), (0x2E305C-BASE, "b.w", "0x1b360e")])
    ui_checks = checked_operands(program, 0x224E24-BASE, 0x224E34-BASE, [
        (0x224E26-BASE, "bl", "0xf4e60"), (0x224E2E-BASE, "bl", "0x1b3024")])
    pad_checks = checked_operands(program, 0x2E2A2A-BASE, 0x2E2A38-BASE, [
        (0x2E2A30-BASE, "ldrh", "r0, [r0, #0]"), (0x2E2A34-BASE, "ubfx", "r0, r0, #4, #1")])
    return {"state_va": state, "state_initial_program_offset": offset, "previous_sample_offset": 0x84,
            "initial_previous_sample": struct.unpack_from("<H", program, offset+0x84)[0],
            "thresholds": {"eep_fix_offset": 0x19000, "ram_va": 0x02A6ACF2, "rows": thresholds,
                           "sha256_le16": sha256(struct.pack("<24H", *(x for line in thresholds for x in line))),
                           "builder_vas": [0x2E2D0E, 0x2E18D4]},
            "adc_comparator": {"function_va": 0x2E3448, "callsite_va": 0x2E2AD4, "argument_address": 0x02A6ACD6,
                               "scan_record_activation_field": 19, "scan_record_active_values": [9, 10, 11],
                               "output_offset": 31, "downstream_va": 0x2E1D98, "codes_high_order": codes},
            "pads": {"table_va": 0xC10840, "rows": pads, "sha256": sha256(pads_raw),
                     "used_index": 139, "register_value": stock.thumb_literal(program, 0x2E2A2A-BASE),
                     "bit": 4, "scan_record_field": 0x28, "read_va": 0x2E2A30, "checks": pad_checks},
            "ui_task": {"entry_va": 0x22464A, "route_vas": [0x224900, 0x224C6C, 0x224DE8],
                        "tbb_va": tbb, "first_message": 0x18001, "target_vas": targets,
                        "table_sha256": sha256(table), "dispatch_checks": ui_checks},
            "channel_3": {"message": 0x18003, "receiver_va": targets[2], "dispatch_va": 0x224E60,
                          "selector_payload_offset": 1, "routes": ch3},
            "channel_4": {"message": 0x18004, "receiver_va": targets[3], "handler_va": 0x2E3024,
                          "sender_va": 0x553B94, "mask_table_va": ch4_address, "mask_table_sha256": sha256(ch4),
                          "checks": ch4_checks,
                          "mask_rows": [list(row) for row in struct.iter_unpack("<II", ch4)],
                          "clear_code": 0xFF, "one_shot_code": 0x2C, "publisher_va": 0x2E360E},
            "physical_key_labels": "UNKNOWN", "resistor_calibration": "NOT_RUN"}


def review(data, start, end, checks, *, thumb=True, component="program"):
    """Check offset, decoded opcode and operands. Offsets and direct branches are component-relative."""
    raw = bounds(data, start, end)
    decoded = {pc: (op, args) for pc, _, op, args in objdump_rows(raw, start, thumb)}
    marked = []
    for pc, op, args in checks:
        require(decoded.get(pc) == (op, args), f"instruction mismatch at component offset {pc:#x}")
        marked.append({"offset": pc, "instruction": (op + " " + args).strip()})
    return {"status": "DISASM_VERIFIED", "component": component, "isa": "T32" if thumb else "A32",
            "span": [start, end], "sha256": sha256(raw), "instructions": marked}


def thumb_bl_sites(program, target):
    """Count aligned Thumb BL encodings to the task constructor, including mixed code/data."""
    extra = []
    for match in re.finditer(b"[\xf0-\xf7]", program[1::2]):
        pos = 2 * match.start()
        if pos + 4 > len(program):
            continue
        first, second = struct.unpack_from("<HH", program, pos)
        if second & 0xD000 != 0xD000:
            continue
        sign = first >> 10 & 1
        i1, i2 = 1 ^ (second >> 13 & 1) ^ sign, 1 ^ (second >> 11 & 1) ^ sign
        displacement = -(sign << 24) + (i1 << 23) + (i2 << 22) + ((first & 1023) << 12) + ((second & 2047) << 1)
        if pos + 4 + displacement == target:
            extra.append(pos)
    return extra


def boot_path(program, start, end):
    """Follow the initializer's success edges, checking every skipped failure branch."""
    def decode_from(pos, limit):
        return {pc: (n, op, args) for pc, n, op, args in
                objdump_rows(bounds(program, pos, limit), pos, True)}

    code = decode_from(start, end)
    pc = start
    previous = None
    while pc < end:
        if pc not in code:  # an embedded literal island desynchronized a linear Thumb listing
            code.update(decode_from(pc, min(pc + 1024, end)))
        require(pc in code, "missing instruction in initializer")
        width, op, args = code[pc]
        yield pc, op, args
        following = pc + width
        if op in ("cbz", "beq.n"):
            tests_zero = args.startswith("r0, ") if op == "cbz" else previous == ("cmp", "r0, #0")
            require(tests_zero and
                    code.get(following) == (2, "b.n", hex(following)), "unexpected initializer failure edge")
            target = int(args.split(", ")[-1], 16)
            # Some successes jump over the self-loop and a literal pool.
            require(target >= following + 2, "unexpected initializer success edge")
            following = target
        elif op in ("b.n", "b.w"):
            following = int(args, 16)
        elif op in ("ldmia.w", "pop") and "pc" in args:
            require(following == end, "early initializer return")
            return
        require(pc < following < end, "initializer fell through or jumped outside its body")
        previous = op, args
        pc = following
    raise ContainerError("missing initializer return")


def operand_value(token, registers):
    if token.startswith("#"):
        return int(token[1:], 0)
    require(token in registers, f"unresolved initializer register {token}")
    return registers[token]


def task_configs(program, trace):
    """Track constants and frame stores. Other callees clobber volatile registers per AAPCS."""
    frame_bytes = 148
    registers = {"sp": frame_bytes}
    stack = {}
    records = []
    call_counts = Counter()
    for pc, op, args in trace:
        dest, _, rest = args.partition(", ")
        if op in ("mov", "movs", "mov.w", "movw"):
            registers[dest] = operand_value(rest, registers)
        elif op in ("adds", "add", "subs", "sub", "lsls"):
            operands = rest.split(", ")
            left = operand_value(dest if len(operands) == 1 else operands[0], registers)
            right = operand_value(operands[-1], registers)
            if op in ("adds", "add"):
                value = left + right
            elif op == "lsls":
                value = left << right
            else:
                value = left - right
            registers[dest] = value & MASK
        elif op in ("ldr", "ldr.w"):
            lit = re.fullmatch(r"\[pc, #([0-9]+)\]", rest)
            require(lit, "unexpected initializer memory read")
            registers[dest] = stock.word(program, ((pc + 4) & ~3) + int(lit[1]))
        elif op in ("str", "str.w", "strd", "stmia", "stmia.w"):
            if op.startswith("stmia"):
                addr = operand_value(dest.rstrip("!"), registers)
                require(rest.startswith("{") and rest.endswith("}"), "invalid register list")
                sources = rest[1:-1].split(", ")
                if dest.endswith("!"):
                    registers[dest[:-1]] = addr + 4 * len(sources)
            else:
                sources, _, mem = args.partition(", [sp")
                sources = sources.split(", ")
                imm = re.fullmatch(r"(?:, #(\d+))?\]", mem)
                require(imm, "unexpected initializer store")
                addr = registers["sp"] + int(imm[1] or 0)
            require(addr % 4 == 0 and 0 <= addr <= frame_bytes - 4 * len(sources), "store outside initializer frame")
            for index, reg in enumerate(sources):
                stack[addr + 4 * index] = operand_value(reg, registers)
        elif op == "bl":
            target = int(args, 16)
            call_counts[target] += 1
            if target == CRE_TSK:
                cfg = operand_value("r1", registers)
                require(all(cfg + i in stack for i in range(0, 24, 4)), "incomplete task configuration")
                records.append((pc, operand_value("r0", registers), [stack[cfg+i] for i in range(0, 24, 4)]))
            for reg in ("r0", "r1", "r2", "r3", "ip", "lr"):
                registers.pop(reg, None)
        elif op in ("cbz", "beq.n"):
            # boot_path has verified that this edge establishes r0 == 0.
            registers["r0"] = 0
        elif op == "stmdb":
            require(args == "sp!, {r4, r5, r6, r7, r8, r9, sl, fp, lr}", "unexpected entry frame")
        elif op == "cmp":
            require(args == "r0, #0", "unexpected initializer comparison")
        elif op not in ("b.n", "b.w", "ldmia.w", "pop"):
            raise ContainerError(f"unexpected initializer instruction {op} at {pc:#x}")
    return records, call_counts


def configured_stacks(records):
    """Group the fifth configuration word by byte size, once per numbered task."""
    groups = defaultdict(list)
    sizes = []
    ids = set()
    for _, task, cfg in records:
        require(len(cfg) == 6 and task > 0 and task not in ids and cfg[4] > 0,
                "invalid stack configuration or duplicate task")
        ids.add(task)
        groups[cfg[4]].append(task)
        sizes.append(cfg[4])
    require(sizes, "empty task stack census")
    sizes.sort()
    lo, hi = sizes[(len(sizes)-1)//2], sizes[len(sizes)//2]
    middle = (lo+hi)/2 if (lo+hi) % 2 else (lo+hi)//2
    return {"configured_tasks": len(sizes), "minimum_bytes": sizes[0], "middle_pair_bytes": [lo, hi],
            "median_bytes": middle, "maximum_bytes": sizes[-1], "sum_configured_bytes": sum(sizes),
            "by_size": [{"bytes": size, "count": len(group), "task_ids": sorted(group)}
                        for size, group in sorted(groups.items())]}


def thumb_task_body(program, start, end):
    """Recover the task's own control flow. Calls have a fall-through edge and return through the saved LR."""
    code = {pc: (width, op, arg) for pc, width, op, arg in
            objdump_rows(bounds(program, start, end), start, True)}
    conditional = {"cbz", "cbnz", "beq", "bne", "bcs", "bcc", "bhs", "blo", "bge", "bgt",
                   "ble", "blt", "bhi", "bls", "bmi", "bpl", "bvs", "bvc"}
    pending = [start]
    seen = {}
    while pending:
        pc = pending.pop()
        if pc in seen:
            continue
        require(pc in code, "task branch outside decoded body")
        width, op, arg = seen[pc] = code[pc]
        kind = op.partition(".")[0]
        if (op == "pop" and "pc}" in arg) or (op == "bx" and arg == "lr"):
            continue
        if kind == "b" or kind in conditional:
            pending.append(int(arg.rsplit(" ", 1)[-1], 16))
            if kind == "b":
                continue
        require(kind not in ("tbb", "tbh", "bx") and not arg.startswith("pc,") and "pc}" not in arg,
                "unresolved control flow in task body")
        pending.append(pc + width)
    return seen


def first_task_report(program, cfg):
    pointer, size = cfg[2], cfg[4]
    require(pointer & 1 and pointer == stock.thumb_literal(program, 0xE0146), "unexpected ID 1 entry")
    offset = (pointer & ~1) - BASE
    # The single reachable epilogue restores the entry's saved registers at +0x2d0.
    end = offset + 0x2D2
    body = thumb_task_body(program, offset, end)
    require(body[offset][1:] == ("push", "{r4, r5, r6, r7, lr}") and end-2 in body and
            body[end-2][1:] == ("pop", "{r4, r5, r6, r7, pc}"), "unexpected ID 1 frame")
    calls = [arg for _, op, arg in body.values() if op in ("bl", "blx")]
    direct = [int(arg, 16) for arg in calls if arg.startswith("0x")]
    compares = {imm: [pc for pc, (_, op, arg) in body.items() if (op, arg) == ("cmp", f"r0, #{imm}")]
                for imm in (3, 4)}
    require(all(len(sites) == 1 for sites in compares.values()), "ID 1 comparison count changed")
    three, four = compares[3][0], compares[4][0]
    require(body[three-6][1:] == ("ldrh", "r0, [r5, #54]") and body[three-4][1:] == ("cmp", "r0, #2")
            and body[three-2][1] == "beq.n" and body[four-4][1:] == ("and.w", "r0, r0, #5")
            and body[four-8][1] == "bl", "ID 1 comparison data sources changed")
    return {"id": 1, "generated_name": "uiTSK001", "component": "program", "isa": "T32",
            "entry_offset": offset, "entry_link_va": BASE+offset, "configured_stack_bytes": size,
            "frame_sha256": sha256(program[offset:end]), "reachable_instructions": len(body),
            "reachable_instruction_bytes": sum(item[0] for item in body.values()), "direct_call_sites": len(direct),
            "distinct_direct_callees": len(set(direct)), "indirect_call_sites": len(calls)-len(direct),
            "direct_sta_tsk_calls": direct.count(0x169C80),
            "comparison_input": {"3": "loaded halfword also tested against 2",
                                 "4": "return value from a direct call masked with 5"},
            "key_value_service_mode_or_channel_dispatch": "UNKNOWN",
            "scope": "reachable instructions in the ID 1 task body; callees are not expanded"}


def task_catalog(parts, arch, modules):
    program = parts["program"]
    trace = list(boot_path(program, BOOT_START, BOOT_END))
    records, counts = task_configs(program, trace)
    require([site for site, _, _ in records] == thumb_bl_sites(program, CRE_TSK),
            "initializer calls and complete program BL census differ")
    capacity = initial_word(program, arch["scatter"][0], stock.thumb_literal(program, 0xEF5BA))
    ranges = {"program": [BASE, BASE + len(program)], **{k: v["link_interval"] for k, v in modules.items()}}
    groups = defaultdict(list)
    ids = set()
    for _, task, (attributes, _, pointer, priority, size, stack_ptr) in records:
        require(1 <= task <= capacity and task not in ids, "invalid or repeated task ID")
        require(attributes <= 3 and 1 <= priority <= 511 and size >= 200, "invalid static task configuration")
        va = pointer & ~1
        owners = [name for name, (lo, hi) in ranges.items() if lo <= va < hi]
        require(len(owners) == 1 and (pointer & 1 or va % 4 == 0), "unclassified static task entry")
        groups[(owners[0], pointer)].append(task)
        ids.add(task)
    by_module = {}
    for name in ranges:
        entries = {ptr: ids for (owner, ptr), ids in groups.items() if owner == name}
        for ptr in entries:
            va = ptr & ~1
            offset = va - ranges[name][0]
            op = objdump_rows(bounds(parts[name], offset, offset + 4), va, bool(ptr & 1))[0]
            require(op[0] == va and op[2] and not op[2].startswith(".") and "undefined" not in op[3].lower(),
                    "undecodable application entry")
        by_module[name] = {"task_ids": sorted(i for g in entries.values() for i in g),
                           "distinct_entries": len(entries), "decoded_entry_starts": len(entries)}
    cfg_blob = b"".join(struct.pack("<8I", site, tid, *cfg) for site, tid, cfg in records)
    require(1 in ids, "task 1 is missing from the initializer")
    cfg1 = next(cfg for _, tid, cfg in records if tid == 1)
    return {
        "scope": "static_success_path", "initializer_span": [BOOT_START, BOOT_END],
        "instructions_on_path": len(trace), "config_digest_le32_site_id_and_six_words": sha256(cfg_blob),
        "success_edges_establishing_zero": sum(op in ("cbz", "beq.n") for _, op, _ in trace),
        "capacity": capacity, "direct_create_sites": len(records), "distinct_ids": len(ids),
        "distinct_entries": len(groups), "thumb_entries": sum(bool(v & 1) for _, v in groups),
        "capacity_slots_absent_from_initializer": sorted(set(range(1, capacity+1)) - ids),
        "by_linked_component": by_module, "with_stack_supplied": sum(bool(r[2][5]) for r in records),
        "static_stack_sizes": configured_stacks(records), "task_1": first_task_report(program, cfg1),
        "create_with_autostart_bit": sum(bool(r[2][0] & 2) for r in records),
        "other_named_constructors": {k: counts[target] for k, target in (
            ("uiALM", 0xEF1AA), ("uiCYC", 0xEF2FA), ("uiMPL", 0xEF41C), ("uiMPF", 0x16272E))},
        "runtime_active_count": "UNKNOWN",
    }


def kernel_report(parts, arch, modules):
    p = parts["program"]
    names = ("tx_thread_create", "_tx_thread_create", "_txe_thread_create", "tx_application_define",
             "_tx_thread_created_count", "_tx_thread_created_ptr", "tx_thread_info_get")
    version = re.search(rb"ThreadX SMP/[^\0\r\n]{1,100}", p)
    require(version, "missing SMP identification")
    # Report both the suggested spellings and the alternate upstream IDs. These are LE words.
    tokens = ("THRD", "TIMR", "ATIM", "QUEU", "EVNT", "DVDN", "SEMA", "MUTX", "MUTE", "BYTE", "BLOC")
    magic = {t: {"value": int.from_bytes(t.encode("ascii"), "big"),
                 "aligned_literal_count": sum(i % 4 == 0 for i in occurrences(p, t[::-1].encode()))}
             for t in tokens}
    literals = {k: stock.thumb_literal(p, at) for k, at in (
        ("thread", 0x124158), ("timer", 0x55E49E), ("queue", 0x133EF0))}
    require(list(literals.values()) == [magic[t]["value"] for t in ("THRD", "ATIM", "QUEU")],
            "object initializer/literal mismatch")
    code = {}

    def witness(name, start, end, *checks, thumb=True):
        code[name] = review(p, start, end, checks, thumb=thumb)

    witness("numbered_name", 0x1FFC98, 0x1FFCE2,
            (0x1FFCA2, "cmp", "r3, #9"), (0x1FFCB0, "movs", "r1, #100"),
            (0x1FFCB6, "movs", "r3, #10"), (0x1FFCC0, "adds", "r1, #48"),
            (0x1FFCD6, "strb", "r4, [r0, #1]"), (0x1FFCDA, "strb", "r1, [r0, #2]"),
            (0x1FFCDE, "strb", "r1, [r0, #3]"))
    witness("create_checked", CRE_TSK, 0xEF686,
            (0xEF5D6, "ldr", "r0, [r4, #8]"), (0xEF5DC, "cmp", "r0, #200"),
            (0xEF5E4, "cmp.w", "r0, #510"), (0xEF654, "bl", "0xef4c8"))
    witness("uiTSK_init", 0xEF4C8, 0xEF5B0,
            (0xEF4E2, "sub.w", "r4, r4, #324"), (0xEF4EE, "str.w", "r7, [r4, #192]"),
            (0xEF4F2, "bl", "0x1ffc98"), (0xEF56C, "str.w", "r4, [r0, #-4]"),
            (0xEF590, "bl", "0x1240e0"), (0xEF5A0, "bl", "0x1ffdda"))
    witness("thread_create_core", 0x1240E0, 0x1241CE,
            (0x1240FE, "movs", "r1, #192"), (0x124108, "str", "r6, [r4, #20]"),
            (0x12410C, "str", "r0, [r4, #40]"), (0x124146, "strd", "sl, fp, [r4, #68]"),
            (0x12415A, "str", "r0, [r4, #0]"), (0x124160, "str", "r3, [r1, #0]"),
            (0x124174, "strd", "r0, r1, [r4, #140]"), (0x1241C0, "str.w", "r4, [r4, #144]"))
    witness("task_entry_adapter", 0x20958C, 0x2095A4,
            (0x209592, "adds", "r4, #216"), (0x20959C, "ldr", "r0, [r4, #16]"),
            (0x20959E, "ldr.w", "r1, [r4], #-216"), (0x2095A2, "blx", "r1"))
    witness("sta_tsk_semantics", 0x169C80, 0x169CFE,
            (0x169C86, "mov", "r6, r1"), (0x169CBA, "bl", "0x1ffd0a"), (0x169CC6, "cmp", "r0, #16"),
            (0x169CD2, "strd", "r6, r0, [r4, #232]"), (0x169CDE, "bl", "0x169d04"),
            (0x169CE4, "bl", "0x19e2f0"))
    witness("dly_tsk_semantics", 0x39BAB4, 0x39BB4E,
            (0x39BAB8, "mov", "r7, r0"), (0x39BB10, "str.w", "r1, [r4, #256]"),
            (0x39BB1E, "adds", "r7, r7, #1"), (0x39BB20, "str", "r7, [r4, #76]"),
            (0x39BB32, "bl", "0x234f48"))
    witness("tslp_tsk_semantics", 0x4A12B0, 0x4A1344,
            (0x4A12E8, "ldr.w", "r0, [r4, #248]"), (0x4A12F0, "str.w", "r0, [r4, #248]"),
            (0x4A12FA, "cbz", "r6, 0x4a1318"), (0x4A1334, "str.w", "r1, [r4, #256]"),
            (0x4A133E, "beq.n", "0x4a1362"), (0x4A1342, "str", "r6, [r4, #76]"))
    witness("wup_tsk_semantics", 0x407D8C, 0x407E3A,
            (0x407DCC, "bl", "0x1ffdca"), (0x407DD0, "cmp", "r0, #1"), (0x407DD8, "cmp", "r0, #255"),
            (0x407DDE, "str.w", "r0, [r4, #248]"), (0x407E18, "bl", "0x3f954c"))
    witness("system_queue_and_thread", 0x22E368, 0x22E3B6,
            (0x22E37E, "bl", "0x124908"), (0x22E3A0, "bl", "0x1240e0"))
    witness("queue_create_core", 0x133EB4, 0x133F20,
            (0x133EC4, "movs", "r1, #60"), (0x133ECA, "lsls", "r1, r6, #2"),
            (0x133ECC, "udiv", "r0, r8, r1"), (0x133EF2, "str", "r0, [r4, #0]"))
    witness("queue_receive", 0x124590, 0x1245D4,
            (0x1245A8, "ldr", "r0, [r4, #32]"), (0x1245AE, "ldmia", "r0!, {r2}"),
            (0x1245B0, "stmia", "r7!, {r2}"), (0x1245C6, "str", "r0, [r4, #32]"),
            (0x1245D2, "str", "r0, [r4, #16]"))
    witness("queue_send", 0x124738, 0x124798,
            (0x12473E, "mov", "r6, r1"), (0x124780, "ldmia", "r6!, {r3}"),
            (0x124786, "stmia", "r0!, {r3}"), (0x12478E, "str", "r0, [r4, #20]"),
            (0x124794, "str", "r0, [r4, #16]"))
    witness("event_init", 0x24A760, 0x24A786,
            (0x24A772, "str", "r1, [r2, #8]"), (0x24A77E, "str.w", "r2, [r0, #-4]"))
    witness("event_set", 0x3CDA58, 0x3CDA88,
            (0x3CDA70, "ldr.w", "r2, [r0, #-4]"), (0x3CDA7E, "orrs", "r0, r4"),
            (0x3CDA80, "str", "r0, [r2, #8]"))
    witness("event_wait_modes", 0x3CDC64, 0x3CDCC8,
            (0x3CDCA8, "bics.w", "r0, r7, r0"), (0x3CDCB2, "tst", "r0, r7"),
            (0x3CDCB8, "str.w", "r1, [r9]"))
    require(stock.thumb_literal(p, 0x24A778) == stock.thumb_literal(p, 0x3CDA6A),
            "event set and initialization reference different object arrays")
    witness("timer_create", 0x55E470, 0x55E4DE,
            (0x55E482, "movs", "r1, #48"), (0x55E492, "strd", "r7, r6, [r4, #16]"),
            (0x55E4A0, "str", "r0, [r4, #0]"))
    witness("byte_pool_allocation", 0x1FFDDA, 0x1FFDF8,
            (0x1FFDE2, "movs", "r3, #0"), (0x1FFDE4, "mov", "r2, r0"),
            (0x1FFDEA, "bl", "0x477a5c"), (0x1FFDF4, "ldr", "r0, [sp, #0]"))
    witness("byte_pool_initialize", 0x55E3E8, 0x55E41C,
            (0x55E3F4, "movs", "r1, #52"), (0x55E3FA, "bic.w", "r0, r7, #3"),
            (0x55E3FE, "sub.w", "r1, r0, #8"), (0x55E402, "strd", "r5, r0, [r4, #24]"))
    object_inits = {}
    for label, begin, prefix, call, lower, stride in (
            ("uiALM", 0xEF15A, 0xEF172, 0xEF1A2, 0x55E470, 72),
            ("uiCYC", 0xEF284, 0xEF2A0, 0xEF2F2, 0x55E470, 92),
            ("uiMPL", 0xEF3B4, 0xEF3D2, 0xEF3F2, 0x55E3E8, 84),
            ("uiMPF", 0x1626AC, 0x1626C8, 0x1626FA, 0x10FF3C, 84),
            ("uiTSK", 0xEF4C8, 0xEF4EA, 0xEF590, 0x1240E0, 324)):
        require(text_operand(p, prefix, label.encode()) > prefix, "object label mismatch")
        marks = [(prefix + (8 if label == "uiTSK" else 4), "bl", "0x1ffc98"), (call, "bl", hex(lower))]
        object_inits[label] = {"stride": stride, "init_chain": review(p, begin, call+4, marks)}
    witness("irq_context_save", 0x5A2EE0, 0x5A2F00,
            (0x5A2EE4, "mrs", "r0, SPSR"), (0x5A2EE8, "sub", "lr, lr, #4"),
            (0x5A2EF0, "mrc", "15, 0, sl, cr0, cr0, {5}"), (0x5A2EF4, "and", "sl, sl, #3"), thumb=False)
    witness("irq_entry", 0x5A2CD0, 0x5A2CF8, (0x5A2CD0, "b", "0x5a2ee0"), (0x5A2CD8, "vmrs", "r0, fpscr"),
            (0x5A2CE0, "vpush", "{d16-d31}"), (0x5A2CE8, "bl", "0x595054"), thumb=False)
    witness("tick_core0", 0x595C6C, 0x595D28,
            (0x595C6C, "mrc", "15, 0, r0, cr0, cr0, {5}"), (0x595C74, "cmp", "r0, #0"),
            (0x595C9C, "ldr", "r1, [pc, #136]"), (0x595CA4, "add", "r0, r0, #1"),
            (0x595CA8, "str", "r0, [r1]"), (0x595D00, "blx", "0x174890"), thumb=False)
    tick_counter = stock.word(p, 0x595C9C + 8 + 136)
    require(tick_counter == stock.thumb_literal(p, 0x173DBE), "tick writer and clock reader disagree")
    require(text_operand(p, 0x22E37C, b"uiSYSQ") and text_operand(p, 0x22E39E, b"uiSYST"),
            "system queue/thread name operand mismatch")
    tcb_array = stock.thumb_literal(p, 0xEF4D0)
    task_index = stock.thumb_literal(p, 0xEF564)
    require(stock.thumb_literal(p, 0xEF566) == BASE + 0x20958C + 1, "unexpected entry adapter")
    result = {"version_ascii": version[0].decode("ascii"), "version_offset": version.start(),
              "symbol_spellings": {n: {e: p.count(n.encode(e)) for e in ("ascii", "utf-16-le")} for n in names},
              "object_ids": magic, "initializer_id_literals": literals, "object_initializers": object_inits,
              "clock_writer_reader_same_word": True, "clock_word_link_va": tick_counter,
              "tick_frequency_hz": "UNKNOWN", "instruction_evidence": code,
              "control_blocks": {"vendor_stride": 324, "kernel_prefix_size": 192,
                                 "record_array_link_va": tcb_array, "slot_index_link_va": task_index,
                                 "id_at": 192, "generated_name_at": 196, "six_config_words_at": 208,
                                 "application_entry_at": 216, "start_argument_at": 232, "state_at": 236,
                                 "queued_wakeups_at": 248, "wait_reason_at": 256,
                                 "created_next_prev_at": [140, 144]},
              "tasks": task_catalog(parts, arch, modules),
              "channel_3_4_key_dispatch": "UNKNOWN"}
    return result


def t16_adr(data, offset):
    word, = struct.unpack("<H", bounds(data, offset, offset + 2))
    require(offset % 2 == 0 and word & 0xF800 == 0xA000, "expected aligned Thumb ADR")
    return ((offset + 4) & ~3) + 4 * (word & 255)


def text_operand(data, offset, expected):
    addr = t16_adr(data, offset)
    require(data.startswith(expected + b"\0", addr), f"diagnostic string mismatch at {offset:#x}")
    return addr


def freertos_context(data):
    enc = "utf-16-le"
    heading = "FreeRTOS V9.0.0"
    banner = (heading + " - Copyright (C) 2016").encode(enc)
    locations = occurrences(data, heading.encode(enc))
    passages = []
    for off in locations:
        excerpt = data[off:off+1024]
        passages.append({"offset": off, "even_offset": off % 2 == 0,
                         "copyright_in_same_heading": excerpt.startswith(banner),
                         "publisher_in_passage": "Real Time Engineers Ltd.".encode(enc) in excerpt,
                         "license_url_in_passage": "www.FreeRTOS.org".encode(enc) in excerpt,
                         "preceding_xlr_label": data[max(0, off-8):off] == "XLR\0".encode(enc)})
    return {"utf16_version_occurrences": passages, "ascii_version_count": data.count(heading.encode()),
            "kernel_name_counts": {n: {e: data.count(n.encode(e)) for e in ("ascii", enc)}
                                   for n in ("vTaskStartScheduler", "xTaskCreate", "vTaskDelay", "xQueueGenericCreate")},
            "scheduler_execution": "UNKNOWN", "kernel_call_chain": "UNKNOWN"}


def sound_table(data, offset, count, link_base):
    require(count > 0, "empty sound table")
    raw = bounds(data, offset, offset + SOUND_ROW.size * count)
    sizes = []
    for index, (ident, primary, _, _, _, length, _, _) in enumerate(SOUND_ROW.iter_unpack(raw)):
        require(ident == index and length > 0, "invalid sound ID or length")
        require(link_base <= primary and primary + length <= link_base + len(data), "sound data outside image")
        sizes.append(length)
    return {"table_offset": offset, "record_bytes": SOUND_ROW.size, "count": count,
            "ids": [0, count-1], "lengths": sizes, "table_sha256": sha256(raw)}


def media_abi(parts, modules):
    p, pb1, pb3 = (parts[n] for n in ("program", "postboot1", "postboot3"))
    observations = {}

    def mark(name, lo, hi, *items):
        observations[name] = review(p, lo, hi, items)

    mark("fs_parse_path", 0x477F1C, 0x477F86, (0x477F2E, "cmp", "r2, #58"), (0x477F34, "cmp", "r2, #92"),
         (0x477F60, "cmp", "r2, #25"), (0x477F6A, "adds", "r0, r0, #2"), (0x477F78, "str", "r7, [r6, #0]"))
    mark("fs_open_dispatch", 0x5482E0, 0x548348, (0x5482F2, "ldrh.w", "r0, [r0, #3828]"),
         (0x5482F6, "cmp", "r0, #7"), (0x5482FA, "cmp", "r0, #16"),
         (0x548308, "bl", "0x5480d8"), (0x548344, "bl", "0x54742a"))
    mark("fat_short_name", 0x3987EC, 0x39888C,
         (0x3987F8, "movw", "r6, #41986"), (0x398834, "cmp", "r5, #46"),
         (0x39887C, "cmp", "r4, #8"), (0x398880, "cmp", "r3, #4"), (0x398884, "mov", "r0, r6"))
    mark("open_short_name_caller", 0x5481DC, 0x5481F4, (0x5481EC, "bl", "0x3987ec"))
    mark("open_mode_7", 0x548036, 0x5480C2, (0x548056, "movw", "r0, #41987"),
         (0x5480AA, "lsls", "r3, r2, #31"), (0x5480AE, "tst.w", "r2, #3328"), (0x5480B2, "bne.n", "0x5480c0"))
    mark("open_mode_16", 0x5473A4, 0x5473F6, (0x5473A6, "movw", "r2, #41987"),
         (0x5473E8, "lsls", "r3, r1, #31"), (0x5473EC, "tst.w", "r1, #3328"), (0x5473F2, "mov", "r0, r2"))
    mark("stock_file_transaction", 0x53E568, 0x53E614, (0x53E57A, "bl", "0x477f1c"),
         (0x53E59E, "bl", "0x548274"), (0x53E5B6, "bl", "0x548274"), (0x53E5C8, "bl", "0x553114"),
         (0x53E5DA, "bl", "0x561abc"), (0x53E5E4, "cmp", "r0, r1"),
         (0x53E5EE, "bl", "0x54e8e2"), (0x53E608, "bl", "0x54e8e2"))
    mark("seek_backend", 0x552B9E, 0x552BB0, (0x552BA0, "cmp", "r4, #1"), (0x552BA6, "cmp", "r4, #2"),
         (0x552BAA, "cmp", "r4, #4"))
    mark("read_transfer_dispatch", 0x54588C, 0x5458D8, (0x545890, "cmp", "r0, #7"),
         (0x545894, "cmp", "r0, #16"), (0x5458C0, "bl", "0x545330"), (0x5458D4, "bl", "0x544dca"))
    mark("read_io_to_caller", 0x544D62, 0x544DC6, (0x544D68, "mov", "r6, r2"),
         (0x544D6C, "mov", "r5, r3"), (0x544D9E, "bl", "0x56c0e0"),
         (0x544DBA, "add.w", "r1, r5, r8"), (0x544DC0, "mov", "r0, r6"), (0x544DC2, "bl", "0x544cf4"))
    mark("read_copy", 0x544CF4, 0x544CF8, (0x544CF4, "b.w", "0x39b4a4"))
    mark("read_copy_interworking", 0x39B4A4, 0x39B4A6, (0x39B4A4, "bx", "pc"))
    observations["read_copy_direction"] = review(p, 0x39B4A8, 0x39B4CC, (
        (0x39B4B8, "ldrb", "r3, [r1], #1"), (0x39B4C8, "strb", "r3, [r0], #1")), thumb=False)
    for name, at, target in (("read_branch_7", 0x54553C, 0x544D62), ("read_branch_16", 0x545046, 0x544D62),
                             ("write_backend", 0x561BCC, 0x561990), ("write_transfer", 0x561A68, 0x5616DA),
                             ("write_partial", 0x561790, 0x561472), ("write_full_blocks", 0x5617C0, 0x5615D0)):
        mark(name, at, at + 4, (at, "bl", hex(target)))
    mark("write_caller_to_io", 0x56162E, 0x56165A, (0x56162E, "ldr", "r0, [sp, #20]"),
         (0x561630, "add.w", "r1, sl, r4, lsl #17"), (0x561634, "mov.w", "r2, #131072"),
         (0x561638, "bl", "0x39ac0a"), (0x561656, "bl", "0x39a8e0"))
    mark("write_copy_direction", 0x39AC0A, 0x39AC2A, (0x39AC1C, "ldrb.w", "r4, [r1], #1"),
         (0x39AC22, "strb.w", "r4, [r0], #1"))
    mark("write_staging_selection", 0x5615D0, 0x5615F4, (0x5615D6, "mov", "sl, r1"),
         (0x5615F0, "adds", "r0, #64"), (0x5615F2, "str", "r0, [sp, #20]"))
    mark("mkdir_normal_dispatch", 0x56384E, 0x56386C, (0x563852, "bl", "0x563598"), (0x563866, "bl", "0x563150"))
    mark("mkdir_fat_backend", 0x56366A, 0x563676, (0x563672, "bl", "0x5634e0"))
    mark("mkdir_dot_entries", 0x563500, 0x563552, (0x563506, "movs", "r2, #11"),
         (0x563510, "mov.w", "r8, #16"), (0x563518, "strb.w", "r8, [r4, #11]"),
         (0x56353E, "adds", "r4, #32"), (0x56354E, "strb.w", "r8, [r4, #11]"))
    for at, expected in ((0x55BDF8, b"FAT32   "), (0x55C76A, b"EXFAT   "),
                         (0x56350A, b".          "), (0x563544, b"..         ")):
        pos = t16_adr(p, at)
        require(bounds(p, pos, pos+len(expected)) == expected, "wrong filesystem literal")
    mark("lut_parse_store", 0x43C684, 0x43C69E, (0x43C688, "movw", "r1, #48879"),
         (0x43C68E, "ldr.w", "r0, [r0, r5, lsl #2]"), (0x43C692, "strh", "r1, [r0, #0]"),
         (0x43C696, "strh", "r1, [r0, #2]"))
    mark("lut_dimensions", 0x43C644, 0x43C658, (0x43C646, "cmp", "r3, #17"), (0x43C64A, "cmp", "r3, #9"))
    mark("lut_even_coordinates", 0x43C6A8, 0x43C6D8, (0x43C6A8, "cmp", "r0, #17"),
         (0x43C6AC, "orr.w", "r0, r5, r7"), (0x43C6B0, "orrs", "r0, r6"), (0x43C6B2, "lsls", "r0, r0, #31"))
    mark("view_assist_set", 0x43C8D8, 0x43C906, (0x43C8EE, "cbz", "r4, 0x43c8f4"),
         (0x43C8F0, "cmp", "r4, #1"), (0x43C902, "b.n", "0x43c3ae"))
    mark("view_assist_gate", 0x37494E, 0x3749C0, (0x37496C, "bl", "0x391fc8"),
         (0x374972, "bne.n", "0x374986"), (0x37497A, "bl", "0x43c8d8"),
         (0x3749A6, "bl", "0x391fc8"), (0x3749AC, "bne.n", "0x3749be"), (0x3749B2, "bl", "0x43c8d8"))
    mark("view_assist_style_selection", 0x374B48, 0x374B7A, (0x374B48, "ldr", "r0, [r4, #76]"),
         (0x374B56, "ldrh.w", "r0, [r4, #952]"), (0x374B5A, "cmp", "r0, #13"),
         (0x374B5C, "beq.n", "0x374bc6"), (0x374B5E, "ldr.w", "r0, [r4, #920]"),
         (0x374B62, "cmp", "r0, #11"), (0x374B64, "beq.n", "0x374bc6"), (0x374B6A, "bl", "0x2e1ee0"))
    mark("sound_play", 0x19849E, 0x1984BA, (0x1984AA, "add", "r1, pc, #76"),
         (0x1984B0, "mov", "r1, r4"), (0x1984B2, "mov", "r0, r5"), (0x1984B8, "b.n", "0x19840c"))
    mark("sound_index", 0x19AA38, 0x19AA4A, (0x19AA38, "cmp", "r0, #27"),
         (0x19AA3A, "bcc.n", "0x19aa40"), (0x19AA42, "add.w", "r0, r1, r0, lsl #5"),
         (0x19AA46, "ldr", "r0, [r0, #28]"))
    mark("sound_get_data", 0x19AA0E, 0x19AA2A, (0x19AA14, "add.w", "r0, r0, r5, lsl #5"),
         (0x19AA1C, "ldr", "r1, [r1, #4]"), (0x19AA20, "ldr", "r0, [r0, #20]"))
    mark("sound_second_bound", 0x19A9FE, 0x19AA0E, (0x19A9FE, "cmp", "r5, #27"),
         (0x19AA00, "bcc.n", "0x19aa0e"))
    require(stock.thumb_literal(p, 0x19AA0E) == stock.thumb_literal(p, 0x19AA40), "sound table references differ")
    sound = sound_table(p, stock.thumb_literal(p, 0x19AA40) - BASE, p[0x19AA38], BASE)
    diagnostics = {name: text_operand(p, site, text.encode() + b"\r\n") for name, site, text in (
        ("sound", 0x1984AA, "AUDIO_PlaySound(id:%d vol:%d)"),
        ("lut_parser", 0x43C59E, "AVIO_ReadLUTFile(id:%d addr:%x size:%ld)"),
        ("view_assist", 0x43C8E4, "AVIO_ViewAssistSet(output:%d type:%d id:%d)"),
        ("lut_getter", 0x43C912, "avio_get_lut(output:%d id:%d)"))}
    require(stock.thumb_literal(p, 0x43C686)-20 == stock.thumb_literal(p, 0x43C908), "LUT slot table mismatch")
    observations["fdl_identify"] = review(pb1, 0x343FA, 0x3443C, (
        (0x34406, "movs", "r2, #8"), (0x3440A, "bl", "0x3e820"), (0x34410, "beq.n", "0x34438")), component="postboot1")
    observations["font_descriptor_init"] = review(pb1, 0x194D0, 0x194F0, (
        (0x194D6, "str", "r0, [r5, #0]"), (0x194DA, "str", "r0, [r5, #4]"),
        (0x194E2, "str", "r0, [r5, #8]")), component="postboot1")
    observations["font_consumers"] = review(pb1, 0x1953C, 0x19578, (
        (0x19546, "bl", "0x348f4"), (0x1955C, "bl", "0x2e222"), (0x19562, "str", "r0, [r6, #4]"),
        (0x19572, "bl", "0x2e222"), (0x19576, "str", "r0, [r6, #8]")), component="postboot1")
    require(stock.thumb_literal(pb1, 0x194C8) == stock.thumb_literal(pb1, 0x19898),
            "font initializer and glyph consumer context mismatch")
    observations["font_context_reader"] = review(pb1, 0x19898, 0x198C8, (
        (0x198AC, "ldr", "r0, [r6, #0]"), (0x198C4, "ldr", "r0, [r6, #4]"),
        (0x198C6, "str", "r0, [sp, #16]")), component="postboot1")
    observations["font_text_submit"] = review(pb1, 0x199C6, 0x19A16, (
        (0x199D0, "mov.w", "r2, #1"), (0x199DA, "ldr", "r0, [sp, #16]"), (0x199DC, "bl", "0x2f34e"),
        (0x199FC, "bl", "0x192b4"), (0x19A12, "bl", "0x2f34e")), component="postboot1")
    observations["font_glyph_iteration"] = review(pb1, 0x2F424, 0x2F438, (
        (0x2F426, "ldrh.w", "r1, [r0, r5, lsl #1]"), (0x2F42E, "blx", "ip"),
        (0x2F430, "adds", "r5, r5, #1"), (0x2F434, "cmp", "r5, r0"),
        (0x2F436, "blt.n", "0x2f3e0")), component="postboot1")
    base1 = modules["postboot1"]["link_interval"][0]
    font = stock.thumb_literal(pb1, 0x194D2) - base1
    require(pb1.startswith(b"FDL Font\0", font), "font descriptor does not select an FDL resource")
    observations["jpu_start"] = review(pb3, 0x111CA0, 0x111DBC, (
        (0x111D14, "ldr", "r3, [pc, #160]"), (0x111D70, "bl", "0x111448"),
        (0x111D7C, "bl", "0x111bd0"), (0x111DAC, "bl", "0x147e40")), thumb=False, component="postboot3")
    observations["jpu_prepare"] = review(pb3, 0x111BD0, 0x111C9C, (
        (0x111BF4, "ldr", "r3, [pc, #160]"), (0x111C6C, "bl", "0x1111f4"),
        (0x111C78, "bl", "0x147f88")), thumb=False, component="postboot3")
    observations["jpu_driver"] = review(pb3, 0x147E40, 0x147E74, (
        (0x147E4C, "bl", "0x147994"), (0x147E64, "bl", "0x147cdc"),
        (0x147E6C, "bl", "0x1471f8")), thumb=False, component="postboot3")
    observations["jpu_register_store"] = review(pb3, 0x147994, 0x1479A8, (
        (0x147994, "movw", "r3, #32767"), (0x147998, "movt", "r3, #31765"),
        (0x1479A0, "str", "r2, [r3, #-4043]")), thumb=False, component="postboot3")
    base3 = modules["postboot3"]["link_interval"][0]
    for at, expected in ((0x111D14, b"virtual VCL_ER VclJpuControlEnc::Start("),
                         (0x111BF4, b"VCL_ER VclJpuControlEnc::prepareJpu(")):
        literal = stock.word(pb3, at + 8 + 160) - base3
        require(0 <= literal < len(pb3) and pb3.startswith(expected, literal), "JPU diagnostic pointer mismatch")
    return {"instruction_evidence": observations, "diagnostic_offsets_in_program": diagnostics,
            "sound": sound, "font": {"signature_literal": text_operand(pb1, 0x34408, b"FDL Font"),
                                     "embedded_header": font, "descriptor_length": stock.thumb_literal(pb1, 0x194D8),
                                     "text_submit": 0x2F34E, "glyph_to_openvg_call_chain": "UNKNOWN"},
            "fs_dispatch": {"open": 0x548274, "parse_path": 0x477F1C, "mkdir": 0x563792,
                            "seek": 0x553114, "close": 0x54E8E2,
                            "read": 0x545820, "write": 0x561ABC},
            "monitor_lut": {"reader": 0x43C58E, "output_set": 0x43C8D8, "get": 0x43C906,
                            "slot_table_link_va": stock.thumb_literal(p, 0x43C908),
                            "gate_value_to_named_style": "UNKNOWN"}}


def linked_call(parts, modules, component, offset, thumb, destination):
    """Resolve a single reviewed normal cross-component call using the caller's link VA."""
    origin = modules[component]["link_interval"][0]
    row = objdump_rows(bounds(parts[component], offset, offset + 4), origin + offset, thumb)
    require(len(row) == 1 and row[0][1] == 4 and row[0][2] in ("bl", "blx"), "expected a direct call")
    address = int(row[0][3], 16)
    require(BASE <= address < BASE + len(parts["program"]) and address - BASE == destination,
            "unexpected cross-component call target")
    return {"from": component, "to": "program", "isa": "T32" if thumb else "A32", "kind": row[0][2],
            "call_offset": offset, "target_component_offset": destination}


def language_tables(pb1, osd, pb_base, resource_base):
    switch = review(pb1, 0xE290C, 0xE292E, (
        (0xE2926, "cmp", "r5, #29"), (0xE292A, "tbb", "[pc, r5]")), component="postboot1")
    copy = review(pb1, 0xE29F2, 0xE2A10, (
        (0xE29F2, "mov.w", "r2, #262144"), (0xE29FC, "bl", "0xff327b8c"),
        (0xE2A04, "mov.w", "r2, #102400"), (0xE2A08, "bl", "0xff327b8c")), component="postboot1")
    readers = {
        "language_index": review(pb1, 0xE2B08, 0xE2B0E, ((0xE2B0A, "ldrb", "r0, [r0, #0]"),), component="postboot1"),
        "code_unit": review(pb1, 0xE2B0E, 0xE2B40, (
            (0xE2B0E, "movw", "r2, #12357"), (0xE2B22, "ldr.w", "r0, [r3, r0, lsl #2]"),
            (0xE2B26, "cmp.w", "r0, #251658240"), (0xE2B3A, "ldrh.w", "r0, [r0, r1, lsl #1]")), component="postboot1"),
        "string_pointer": review(pb1, 0xE2B40, 0xE2B6E, (
            (0xE2B40, "movw", "r1, #12357"), (0xE2B54, "ldr.w", "r0, [r2, r0, lsl #2]"),
            (0xE2B58, "cmp.w", "r0, #251658240"), (0xE2B66, "subs", "r0, r0, r1"),
            (0xE2B6A, "add", "r0, r1")), component="postboot1"),
    }
    count = 12358
    pools, tables, external, local = [], [], 0, 0
    outside_copy = []
    notices = occurrences(pb1, "FreeRTOS V9.0.0".encode("utf-16-le"))
    require(len(notices) == 1 and pb1[notices[0]-8:notices[0]] == "XLR\0".encode("utf-16-le"),
            "unexpected XLR notice text")
    checked_notices = 0
    branches = bounds(pb1, 0xE292E, 0xE292E + 29)
    for language, arm in enumerate(branches):
        site = 0xE292E + 2 * arm
        if site == 0xE29F2:
            site = 0xE291A  # default pair loaded before TBB
        text_va = stock.thumb_literal(pb1, site)
        index_va = stock.thumb_literal(pb1, site + 2)
        start = index_va - resource_base
        raw = bounds(osd, start, start + 4 * count)
        if struct.unpack_from("<2I", raw, 5762*4) == (pb_base+notices[0]-8, pb_base+notices[0]):
            checked_notices += 1
        require(resource_base <= text_va <= resource_base + len(osd) - 0x40000, "language text source outside resource")
        tables.append(start)
        pools.append(text_va-resource_base)
        for ident, (ptr,) in enumerate(struct.iter_unpack("<I", raw)):
            require(ptr % 2 == 0, "unaligned UTF-16 pointer")
            if resource_base <= ptr < resource_base + len(osd):
                external += 1
                if not text_va <= ptr < text_va + 0x40000:
                    outside_copy.append({"language": language, "id": ident, "resource_offset": ptr-resource_base})
            else:
                require(pb_base <= ptr < pb_base + len(pb1), "unknown string pointer domain")
                local += 1
    require(sorted(tables) == [min(tables) + 4 * count * i for i in range(29)], "language table spacing mismatch")
    require(checked_notices == len(tables), "missing XLR/FreeRTOS text binding")
    english = []
    for ident, label in ((16, "Image Stabilizer"), (2127, "Online Manual"), (2392, "Read LUT File")):
        offset = stock.word(osd, tables[1] + 4 * ident) - resource_base
        text = (label + "\0").encode("utf-16-le")
        require(bounds(osd, offset, offset + len(text)) == text, "English table ID/string mismatch")
        english.append({"id": ident, "resource_offset": offset, "text": label})
    return {"language_count": len(tables), "ids_per_language": count, "entries": external + local,
            "index_region": [min(tables), max(tables) + 4 * count],
            "postboot1_pointers": local, "osdover_pointers": external,
            "osdover_pointers_outside_selected_text_copy": len(outside_copy), "outside_text_copy_entries": outside_copy,
            "xlr_license": {"heading_id": 5762, "version_copyright_id": 5763,
                            "language_tables_with_both": checked_notices, "notice_postboot1_offset": notices[0]},
            "text_table_pairs_verified": len(set(zip(pools, tables))), "english_examples": english,
            "text_stage": [stock.thumb_literal(pb1, 0xE29F8), 0x40000],
            "index_stage": [stock.thumb_literal(pb1, 0xE2A00), 0x19000],
            "switch": switch, "copies": copy, "readers": readers}


def resource_report(parts, entries, arch, modules):
    p = parts["program"]
    resources = {}
    for name, pos in (("osdover", 0xB4E620), ("osddata", 0xB4E628)):
        address, size = struct.unpack("<2I", bounds(p, pos, pos + 8))
        relative = entries[name]["p14"] - entries["postboot1"]["p14"]
        require(address == arch["overlays"][0][0] + relative and size == len(parts[name]),
                "resource descriptor address or size mismatch")
        resources[name] = {"program_descriptor_offset": pos, "logical_storage_range": [address, address+size],
                           "fdl_markers": occurrences(parts[name], b"FDL Font\0"),
                           "whole_component_resident_ram": "UNKNOWN"}
    require(stock.thumb_literal(p, 0x28D89A) == resources["osdover"]["logical_storage_range"][0]
            and text_operand(p, 0x28D8A0, b"FDL Font") == 0x28DB10, "resource validation operands mismatch")
    pb1 = parts["postboot1"]
    markers = resources["osdover"]["fdl_markers"]
    sources = [stock.thumb_literal(pb1, i) for i in
               (0x196F0, 0x196FE, 0x1970C, 0x1971A, 0x19728, 0x19734, 0x19746)]
    resource_base = min(sources)
    require(sorted(v-resource_base for v in sources) == markers, "font source pointers and seven headers disagree")
    delta = stock.thumb_literal(pb1, 0x19748)
    require(resource_base + delta == resources["osdover"]["logical_storage_range"][0]
            and stock.thumb_literal(pb1, 0xE29F6) == delta, "font/language storage addresses disagree")
    resources["osdover"]["resource_pointer_base"] = resource_base
    resources["osdover"]["languages"] = language_tables(pb1, parts["osdover"], modules["postboot1"]["link_interval"][0],
                                                      resource_base)
    input_address = stock.thumb_literal(pb1, 0x194D4)
    converted, status = window_lookup(arch["window_rows"], input_address, 1, 2)
    graphics_entry = stock.word(p, 0xCC111C) & ~1
    name_offset = stock.word(p, 0xCC1118) - BASE
    require(p.startswith(b"vgDrawPathDataDMP\0", name_offset), "OpenVG path name mismatch")
    cross = [linked_call(parts, modules, "postboot1", 0x194DE, True, 0x39B91C),
             linked_call(parts, modules, "postboot1", 0x25E56, True, graphics_entry-BASE),
             linked_call(parts, modules, "postboot1", 0xE29FC, True, 0x147B8C),
             linked_call(parts, modules, "postboot1", 0xE2A08, True, 0x147B8C),
             linked_call(parts, modules, "postboot3", 0x111D54, False, 0x59FAD0)]
    # For interworking forms we record counts only. An absolute transfer is not an ELF import table.
    veneers = {}
    form = bytes.fromhex("7847c04604f01fe5")  # Thumb BX PC / padding; ARM LDR PC,[PC,#-4]
    for name in ("postboot1", "postboot3", "postboot5"):
        b = parts[name]
        words = [stock.word(b, i + 8) for i in occurrences(b, form) if i % 4 == 0 and i + 12 <= len(b)]
        veneers[name] = {"aligned_complete_literal_forms": len(words),
                         "targets_in_program_link_range": sum(BASE <= (v & ~1) < BASE + len(p) for v in words)}
    return {"osd": resources, "font_work_buffer": {"address_operand": input_address,
            "as_domain_2": converted, "status_domain_1_to_2": status},
            "ordinary_calls": cross, "interworking_encoding_census": veneers,
            "named_dynamic_import_table": "UNKNOWN"}


def analyze(firmware=None, key_file=stock.DEFAULT_KEY_FILE):
    meta, entries, parts = load_stock(firmware or stock.default_firmware(), key_file)
    memory, arch = memory_report(parts, entries)
    modules = memory["modules"]
    return {"schema": "mc892.rtos_abi.v1", "target": meta, "verified_components": entries,
            "coordinates": {"instruction_offsets": "byte offsets from decrypted component start",
                            "intervals": "half-open byte ranges", "link_va": "component link base plus offset",
                            "ordinary_calls": "resolved using caller link VA; disassembly spans use component origin zero"},
            "memory": memory, "kernel": kernel_report(parts, arch, modules),
            "postboot1_freertos": freertos_context(parts["postboot1"]),
            "media_abi": media_abi(parts, modules),
            "resources_and_modules": resource_report(parts, entries, arch, modules),
            "address_domains": domain_report(parts, memory),
            "key_channels": key_report(parts, arch),
            "runtime_evidence": {"hardware_trace": "NOT_RUN", "guest_execution_this_probe": "NOT_RUN",
                                 "minimum_free_stack": "UNKNOWN", "warm_restart_retention": "UNKNOWN",
                                 "cross_core_cache_coherence": "UNKNOWN", "resident_postboot_set": "UNKNOWN"}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firmware", type=Path)
    parser.add_argument("--key-file", type=Path, default=stock.DEFAULT_KEY_FILE)
    parser.add_argument("--verify", action="store_true", help="recompute and compare the complete committed registry")
    args = parser.parse_args(argv)
    try:
        report = analyze(args.firmware, args.key_file)
        if args.verify:
            require(json.loads(REGISTRY.read_text(encoding="utf-8")) == report, "RTOS registry differs from stock evidence")
            print(f"OFFLINE_VERIFIED {report['target']['model']} {report['target']['bcd']} "
                  f"{len(report['verified_components'])} components, {report['kernel']['tasks']['distinct_ids']} task IDs")
        else:
            print(json.dumps(report, ensure_ascii=False, indent=2))
    except (OSError, ValueError, BadZipFile, zlib.error, EOFError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
