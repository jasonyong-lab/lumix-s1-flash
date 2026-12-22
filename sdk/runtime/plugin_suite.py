"""Build, verify and run the V2.40 Thumb-2 suite on a stock MC892 QEMU boot."""

import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
import subprocess
import time

from qemu.observe_mc892_boot import QMP, RSP, sha256_file
import s1_plugin_hooks_re as stock

from . import build_plugin as builder, demo, qemu_loader as loader
from .short_mmu import ShortMMU

PLUGINS = {
    "live_hud_overlay": builder.CAP_HUD,
    "live_lut_probe": builder.CAP_LUT | builder.CAP_VIDEO,
    "live_frame_hud": builder.CAP_HUD,
    "live_cap_audit": builder.CAP_LUT | builder.CAP_VIDEO,
}
HOOKS_SHA256 = "d087d014a754abe74e7419650f299114e57ef83e9d27ac39f15b1868e0f917a0"
QEMU_SHA256 = "794a7f1ea5e5b648fb108e34b5a4259002247728a2e803c3e185e517b36038f1"
ASPECTS = ("2.39:1", "16:9", "4:3")
TEMPLATES = ("ntsc", "mixed", "other_clock", "pal")
RECORDS = {
    8: ("frame_guides", "left top width height"),
    9: ("frame_status", "mode tick battery_adc stack_saved_sp_free_bytes"),
    10: ("frame_luma", "samples sum bright zebra_marks"),
    11: ("frame_boundary", "pre_swap_callback egl_display egl_surface framebuffer"),
    12: ("audit_video", "ui_rows_matched ui_rows_total source_qid selected_qid"),
    13: ("audit_video_gate", "clock_selector mode mode_substate variant"),
    14: ("audit_video_fallback", "force variant_byte conditional_flag template_400m_hits"),
    15: ("audit_duration", "calculated_seconds effective_seconds budget_units accumulated_ticks"),
    16: ("audit_duration_context", "recorder_pointer clock_state boot_hardware_flag region_setting"),
    17: ("audit_thermal", "property_va fnv1a_12 bytes reserved"),
    18: ("audit_lut", "parser_thumb_pointer parser_error pending_flags descriptor_points"),
    19: ("audit_lut_slot", "slot pointer header address_or_header_match"),
    20: ("audit_lut_bank", "bank count pointer expected_count"),
    21: ("audit_swap", "pre_swap_callback egl_display egl_surface queue_head_word"),
    22: ("audit_scanout", "pending_scanout frame_counter_or_busy egl_thumb_pointer dmp_submit_thumb_pointer"),
}
# Anchors from the power and updater analyses, verified against the same stock
# component used for the registry prologues. No power/updater command is sent.
SAFETY_CODE = {
    "battery_adc_reader": (0x002ED2EA, 8),
    "power_shutdown_edge": (0x00384C76, 8),
    "updater_entry": (0x003BCF6E, 8),
    "updater_signature_verification_call": (0x005916FA, 4),
    "updater_payload_submit_call": (0x003CDA12, 4),
    "updater_terminal_request": (0x003872AC, 8),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return sha256(data).hexdigest()


def write_json(path, data):
    with path.open("x") as stream:
        json.dump(data, stream, indent=2)
        stream.write("\n")


def read_registry():
    raw = stock.REGISTRY.read_bytes()
    require(digest(raw) == HOOKS_SHA256, "hooks_v24.json does not match the pinned registry")
    registry = json.loads(raw)
    require(registry["schema"] == 1 and registry["target"] == {
        "model": "MC892", "version_bcd": "0240", "member_sha256": stock.stock.MEMBER_SHA,
    }, "unexpected MC892 firmware target")
    require(registry["safety_invariants"] == stock.SAFETY, "unexpected stock safety contract")
    return registry


def hooks(registry):
    return {f"{surface}.{name}": hook for surface, capability in registry["capabilities"].items()
            for name, hook in capability["hooks"].items()}


def audit_regions(registry):
    """All additional RAM ranges observed by the suite, with registry provenance."""
    caps = registry["capabilities"]
    video, duration, lut, osd = (caps[name] for name in
                                 ("all_i_400m", "record_duration", "lut_view_assist", "osd_hud"))
    ranges = {f"{name}.{key}": (row["va"], row["bytes"])
              for name, cap in (("video", video), ("duration", duration), ("osd", osd))
              for key, row in cap["ram_state"].items() if isinstance(row, dict) and "va" in row}
    ranges.update({f"video.ui.{r['qid']}": (r["ram_va"], 40) for r in video["ui_attribute_rows"]})
    for name in TEMPLATES:
        template = video["tables"]["stock_const_link_va"][name]
        ranges[f"video.template.{name}"] = (template["value"], 2 * (len(template["qids"]) + 1))
    for slot in lut["parser"]["buffer_slots"]:
        ident = slot["lut_id"]
        ranges[f"lut.pointer.{ident}"] = slot["va"], slot["bytes"]
        ranges[f"lut.buffer.{ident}"] = slot["buffer_va"], lut["parser"]["buffer_used_bytes"]
    upload = lut["upload"]
    ranges.update({
        "duration.region_setting": (duration["ram_state"]["region_halfwords"]["setting_va"], 2),
        "thermal.property": (duration["thermal_property"]["record_va"], 12),
        "thermal.name": (duration["thermal_property"]["name_va"], len("NOTIFY_OVERHEAT") + 1),
        "lut.parser_error": (lut["parser"]["error_halfword_va"], 2),
        "lut.pending": (upload["pending_flags_va"], 4),
        "lut.descriptors": (upload["descriptor_va"], 64),
        "osd.callback": (osd["frame_boundary"]["ram_callback"]["va"], 4),
    })
    return ranges


def verify_firmware(registry, firmware, key_file):
    parts = stock.load_parts(firmware, key_file, tuple(stock.BASES))
    for name, code in parts.items():
        if name != "program":
            stock.stock.load_header(code, stock.BASES[name])
        require(registry["components"][name] == {
            "link_base": stock.BASES[name], "size": len(code), "sha256": digest(code),
        }, f"{name}: registry component header or digest mismatch")
    evidence = {}
    with stock.Thumb() as thumb:
        image = stock.Image(parts, thumb)
        for name, hook in hooks(registry).items():
            va = hook["va"]
            require(va % 2 == 0 and hook["thumb_pointer"] == va | 1 and
                    hook["evidence"] == stock.DISASM, f"{name}: invalid Thumb entry")
            require(image.locate(va, 8) == (hook["component"], hook["offset"]),
                    f"{name}: link address mismatch")
            entry = image.read(va, 8)
            require(thumb.decode(entry, va, count=1) and digest(entry) == hook["entry_8b_sha256"],
                    f"{name}: Thumb prologue digest mismatch")
            evidence[name] = {"va": va, "bytes": 8, "sha256": digest(entry)}
        safety = dict(SAFETY_CODE)
        safety.update({name: address for name, address in audit_regions(registry).items()
                       if name.startswith(("thermal.", "video.template."))})
        for name, (va, length) in safety.items():
            evidence[name] = {"va": va, "bytes": length, "sha256": digest(image.read(va, length))}
        thermal_va = safety["thermal.property"][0]
        name_va, length = safety["thermal.name"]
        require(image.read(name_va, length) == b"NOTIFY_OVERHEAT\0" and
                all(abs(thermal_va - va) >= 12 for key, (va, _) in audit_regions(registry).items()
                    if key.startswith("duration.")), "thermal property overlaps recorder state")
    return {"evidence": "DISASM_VERIFIED", "registry_sha256": HOOKS_SHA256,
            "target": registry["target"], "components": registry["components"], "anchors": evidence,
            "hook_count": len(hooks(registry))}


def build_suite(out):
    return {name: builder.build(builder.HERE / "plugins" / f"{name}.c", out) for name in PLUGINS}


def verified_images(out):
    images = {}
    for name, caps in PLUGINS.items():
        image, header = builder.read_image(out / f"{name}.mc892p")
        metadata = json.loads((out / f"{name}.json").read_text())
        require(header.caps == caps and header.entry_offset == builder.HEADER.size | 1 and
                all(metadata.get(key) == value for key, value in asdict(header).items()),
                f"{name}: incorrect V2.40 plugin header")
        for suffix in ("mc892p", "elf", "map"):
            path = out / f"{name}.{suffix}"
            size, checksum = (len(image), digest(image)) if suffix == "mc892p" else (
                path.stat().st_size, sha256_file(path))
            require(metadata["files"][suffix] == {"name": path.name, "size": size, "sha256": checksum},
                    f"{name}: {suffix} manifest SHA-256 mismatch")
        images[name] = image
    return images


def frame_flags(aspect, zebra_threshold, battery):
    require(zebra_threshold is None or 0 <= zebra_threshold <= 255, "expected 8-bit zebra threshold")
    require(battery is None or 0 <= battery <= 1023, "expected 10-bit battery ADC")
    return (ASPECTS.index(aspect) << 2) | (
        0 if zebra_threshold is None else (zebra_threshold << 5) | 16
    ) | (0 if battery is None else (battery << 14) | (1 << 13))


class SuiteWindow(loader.CpuWindow):
    def __init__(self, rsp, qmp):
        super().__init__(rsp, qmp)
        self.flags = 0
        self.raw_reports = []

    def invoke(self, header, flags):
        result = super().invoke(header, flags | self.flags)
        with self.rsp.physical_mode():
            self.raw_reports.append(self.memory.physical(loader.RESULT, builder.RESULT_SIZE))
        for record in result["records"]:
            if record["kind"] in RECORDS:
                name, fields = RECORDS[record["kind"]]
                record.update(type=name, **dict(zip(fields.split(), record.pop("data"), strict=True)))
        return result


def snapshot(cpu, ranges, *, check_mapping=False):
    with cpu.rsp.physical_mode():
        if check_mapping:
            table = ShortMMU(cpu.cp15, cpu.memory.physical)
            for va, length in sorted(set(ranges.values())):
                table.require_ram(va, length, lambda address: cpu.qmp.translate(0, address))
        return {name: cpu.memory.physical(va, length) for name, (va, length) in ranges.items()}


def fnv1a(data):
    value = 2166136261
    for byte in data:
        value = ((value ^ byte) * 16777619) & 0xffffffff
    return value


def check_live_anchors(state, anchors):
    for name, anchor in anchors.items():
        require(digest(state[name]) == anchor["sha256"], f"live stock anchor mismatch: {name}")


def check_unchanged(before, after):
    require(before.keys() == after.keys(), "protected range coverage changed")
    for name, data in before.items():
        require(data == after[name], f"plugin changed protected state: {name}")


def check_audit(records, state, registry):
    observed = {}
    for row in records:
        fields = RECORDS[row["kind"]][1].split()
        observed.setdefault(row["type"], []).append(tuple(row[field] for field in fields))

    def word(key, offset=0, size=4):
        return int.from_bytes(state[key][offset:offset + size], "little")

    caps = registry["capabilities"]
    video, lut, osd, duration = (caps[key] for key in
                                 ("all_i_400m", "lut_view_assist", "osd_hud", "record_duration"))
    qids = video["qids"]
    clock = word("video.clock_selector")
    variant = word("video.menu_variant_byte", size=1)
    template = TEMPLATES[clock if clock in (1, 2) else 3 if variant == 1 else 0]
    menu = tuple(qid for qid, in struct.iter_unpack("<H", state[f"video.template.{template}"]))
    rows_match = sum(word(f"video.ui.{qid}") == qid and word(f"video.ui.{qid}", 20) == 400 for qid in qids)
    slots = []
    for row in lut["parser"]["buffer_slots"]:
        slot = row["lut_id"]
        pointer = word(f"lut.pointer.{slot}")
        address_match = pointer == row["buffer_va"]
        header = word(f"lut.buffer.{slot}") if address_match else 0
        slots.append((slot, pointer, header, 1 + (header == 0x0001beef) if address_match else 0))
    banks = [(bank, word("lut.descriptors", 8 * bank, 2), word("lut.descriptors", 8 * bank + 4), count)
             for bank, count in enumerate(lut["upload"]["bank_counts"])]
    expected = {
        "audit_video": [(rows_match, len(qids), word("video.source_qid_halfword", size=2),
                         word("video.selected_qid_copy", size=2))],
        "audit_video_gate": [(clock, word("video.mode_byte", size=1),
                              word("video.mode_substate", size=1), variant)],
        "audit_video_fallback": [(word("video.fallback_force_byte", size=1),
                                  word("video.fallback_variant_byte", size=1),
                                  word("video.conditional_flag", size=1), sum(qid in menu for qid in qids))],
        "audit_duration": [tuple(word(f"duration.{key}") for key in
                                 ("calculated_limit_seconds", "paired_effective_seconds",
                                  "effective_budget_units", "accumulated_ticks"))],
        "audit_duration_context": [(word("duration.record_ctx"), word("duration.clock_state"),
                                     word("duration.boot_hardware_flag", size=2),
                                     word("duration.region_setting", size=2))],
        "audit_thermal": [(duration["thermal_property"]["record_va"], fnv1a(state["thermal.property"]), 12, 0)],
        "audit_lut": [(lut["hooks"]["AVIO_ReadLUTFile"]["thumb_pointer"], word("lut.parser_error", size=2),
                       word("lut.pending"), sum(bank[1] for bank in banks))],
        "audit_lut_slot": slots,
        "audit_lut_bank": banks,
        "audit_swap": [(word("osd.callback"), word("osd.render_state"), word("osd.render_state", 12),
                        word("osd.queue"))],
        "audit_scanout": [(word("osd.pending_scanout"), word("osd.frame_counter_or_busy_word"),
                           osd["hooks"]["eglSwapBuffers"]["thumb_pointer"],
                           osd["hooks"]["dmp_dual_submit"]["thumb_pointer"])],
    }
    for name, rows in expected.items():
        require(observed.get(name) == rows, f"guest audit disagrees with retained RAM snapshot: {name}")
    require(observed.keys() == expected.keys(), "unexpected guest audit field group")
    return sum(map(len, expected.values()))


def run_plugins(cpu, images, registry, verification, out, aspect, zebra_threshold):
    anchors = verification["anchors"]
    ranges = {**audit_regions(registry), **{name: (entry["va"], entry["bytes"])
                                           for name, entry in anchors.items()}}
    initial = snapshot(cpu, ranges, check_mapping=True)
    check_live_anchors(initial, anchors)
    adc = cpu.qmp.command("qom-get", path="/machine", property="battery-adc")
    power = cpu.qmp.command("qom-get", path="/machine", property="power-off")
    reports = {}
    active = cpu.display()
    for name, image in images.items():
        directory = out / name
        directory.mkdir()
        cpu.raw_reports.clear()
        cpu.flags = frame_flags(aspect, zebra_threshold, adc) if name == "live_frame_hud" else 0
        report = loader.run_paused(cpu, image, directory, capture=bool(PLUGINS[name] & builder.CAP_HUD))
        check_unchanged(initial, snapshot(cpu, ranges))
        report["protected_ranges_unchanged"] = len(ranges)
        calls = tuple(key for key in ("entry", "toggle") if key in report)
        for call, raw in zip(calls, cpu.raw_reports, strict=True):
            path = directory / f"{call}.mrt1"
            path.write_bytes(raw)
            report[call]["binary_report"] = {"path": str(path.relative_to(out)), "sha256": digest(raw)}
        reports[name] = report

    frame = reports["live_frame_hud"]
    frame_records = {r["type"]: r for r in frame["entry"]["records"]}
    callback, = struct.unpack("<I", initial["osd.callback"])
    boundary = frame_records["frame_boundary"]
    require(boundary["pre_swap_callback"] == callback and
            boundary["framebuffer"] == active["framebuffer"], "HUD used an unexpected frame boundary")
    require(frame_records["frame_status"]["battery_adc"] == adc, "HUD battery ADC disagrees with model")
    frame.update(aspect=aspect, zebra_threshold=zebra_threshold, battery_source="QEMU_BATTERY_ADC_INPUT",
                 frame_source="LIVE_DMP_SCANOUT", native_pre_swap_callback_execution="NOT_RUN")
    audit = reports["live_cap_audit"]
    audit["records_confirmed_against_live_ram"] = check_audit(audit["entry"]["records"], initial, registry)
    require(cpu.qmp.command("qom-get", path="/machine", property="battery-adc") == adc and
            cpu.qmp.command("qom-get", path="/machine", property="power-off") == power,
            "board power inputs changed during the plugin window")
    safety = {"ranges": {name: {"va": ranges[name][0], "bytes": len(data), "sha256": digest(data)}
                         for name, data in initial.items()},
              "preserved": registry["safety_invariants"]["preserve"],
              "nand_guest_write_interface": "READ_ONLY_MODEL",
              "thermal_record_disjoint_and_unchanged": True, "thermal_stop_priority": "NOT_RUN",
              "battery_adc_input_unchanged": True, "power_off_input_unchanged": True,
              "thermal_power_updater_paths_exercised": "NOT_RUN"}
    return reports, safety


def abort_counts(path):
    counts = {kind: [0] * 4 for kind in ("Data Abort", "Prefetch Abort")}
    pattern = re.compile(r"Taking exception \d+ \[(Data Abort|Prefetch Abort)\] on CPU ([0-3])")
    with path.open(errors="replace") as stream:
        for line in stream:
            match = pattern.search(line)
            if match:
                counts[match[1]][int(match[2])] += 1
    return {kind.lower().replace(" ", "_"): {"by_cpu": per_cpu, "rtos_cpu0_to_cpu2": sum(per_cpu[:3]),
                                             "cpu3_linux_or_boot": per_cpu[3]}
            for kind, per_cpu in counts.items()}


def run_when_ready(proc, qmp, images, registry, verification, out, aspect, zebra_threshold):
    recorder = {name: anchor for name, anchor in verification["anchors"].items()
                if name.startswith("record_duration.")}
    ranges = {name: (entry["va"], entry["bytes"]) for name, entry in recorder.items()}
    start = time.monotonic()
    while time.monotonic() - start < 20:
        qmp.command("stop")
        bank, mode = qmp.cpu_mode(0)
        if bank not in ("S", "NS") or mode not in (0x13, 0x1f):
            # An asynchronous pause may land inside a stock interrupt handler.
            qmp.command("cont")
            time.sleep(0.1)
            continue
        with loader.unix_peer(out / "gdb.sock") as debug:
            require(loader.peer_pid(debug) == proc.pid, "GDB peer PID mismatch")
            cpu = SuiteWindow(RSP(debug), qmp)
            actual = snapshot(cpu, ranges, check_mapping=True)
            pending = [name for name, value in actual.items() if not any(value)]
            check_live_anchors(actual, {name: anchor for name, anchor in recorder.items()
                                        if name not in pending})
            if not pending:
                reports, safety = run_plugins(cpu, images, registry, verification, out,
                                              aspect, zebra_threshold)
                return reports, safety, round(time.monotonic() - start, 3)
        qmp.command("cont")
        time.sleep(0.4)
    raise RuntimeError("stock boot did not populate the six postboot3 recorder prologues")


def run(qemu, nand, out, firmware, key_file, aspect, zebra_threshold):
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    require(not any(out.iterdir()), "expected a new or empty evidence directory")
    qemu = qemu.resolve(strict=True)
    qemu_sha = sha256_file(qemu)
    require(qemu_sha == QEMU_SHA256, "expected the verified phase-6 read-only NAND QEMU binary")
    proof = loader.NandGuard(nand)
    registry = read_registry()
    verification = verify_firmware(registry, firmware, key_file)
    write_json(out / "firmware-verification.json", verification)
    binaries = out / "plugins"
    build_suite(binaries)
    images = verified_images(binaries)
    argv = demo.command_line(qemu, nand=proof.path) + ["-d", "int", "-D", "exceptions.log"]
    report = {"evidence": "NOT_RUN", "mode": "QEMU_RAM_LOADER", "hardware_verified": 0,
              "qemu_sha256": qemu_sha, "argv": argv, "firmware_verification": verification}
    try:
        with (out / "qemu.log").open("xb") as log:
            with subprocess.Popen(argv, cwd=out, stdin=subprocess.DEVNULL, stdout=log, stderr=log) as proc:
                try:
                    report["screen_ready_seconds"] = demo.wait_display(proc, out)
                    with loader.unix_peer(out / "qmp.sock") as peer, peer.makefile("rwb") as stream:
                        qmp = QMP(stream)
                        require(loader.peer_pid(peer) == proc.pid, "QMP peer PID mismatch")
                        loader.check_machine(qmp, proc.pid, proof)
                        report["plugins"], report["safety"], report["recorder_and_suite_seconds"] = run_when_ready(
                            proc, qmp, images, registry, verification, out, aspect, zebra_threshold)
                        report["nand_before_resume"] = proof.verify()
                        qmp.command("cont")
                    first = demo.sample_tick(out)
                    time.sleep(0.35)
                    second = demo.sample_tick(out)
                    delta = (second["tick"] - first["tick"]) & 0xffffffff
                    require(0 < delta < 0x80000000, "stock RTOS tick did not advance")
                    report["rtos_resumed"] = {"first": first, "second": second, "tick_delta": delta}
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=5)
        report["exceptions"] = abort_counts(out / "exceptions.log")
        require(report["exceptions"]["data_abort"]["rtos_cpu0_to_cpu2"] == 0,
                "RTOS Data Abort found in board exception trace")
        report["evidence"] = "QEMU_VERIFIED"
    except (OSError, RuntimeError, ValueError) as exc:
        report.update(evidence="FAILED", error=str(exc))
        raise
    finally:
        after = proof.verify()
        hashes = {"path": str(proof.path), "sha256_before": proof.before, "sha256_after": after,
                  "unchanged": after == proof.before}
        write_json(out / "nand-sha256.json", hashes)
        report["nand"] = hashes
        write_json(out / "telemetry.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    build = sub.add_parser("build", help="build all four freestanding plugins")
    build.add_argument("--out", required=True, type=Path)
    verify = sub.add_parser("verify", help="verify built images and original firmware in memory")
    verify.add_argument("--plugins", required=True, type=Path)
    live = sub.add_parser("run", help="boot read-only retail NAND and execute all four plugins")
    live.add_argument("--out", required=True, type=Path, help="new evidence directory")
    live.add_argument("--qemu", type=Path, default=demo.DEFAULT_QEMU)
    live.add_argument("--nand", type=Path, default=demo.DEFAULT_NAND)
    live.add_argument("--aspect", choices=ASPECTS, default=ASPECTS[0])
    live.add_argument("--zebra-threshold", type=int, choices=range(256), metavar="0..255")
    for operation in (verify, live):
        operation.add_argument("--firmware", type=Path)
        operation.add_argument("--key-file", type=Path, default=stock.video.KEY)
    args = parser.parse_args(argv)
    try:
        if args.action == "build":
            result = build_suite(args.out)
        else:
            firmware = args.firmware if args.firmware else stock.video.default_archive()
            if args.action == "verify":
                images = verified_images(args.plugins)
                result = verify_firmware(read_registry(), firmware, args.key_file)
                result["plugins"] = {name: digest(image) for name, image in images.items()}
            else:
                report = run(args.qemu, args.nand, args.out, firmware, args.key_file,
                             args.aspect, args.zebra_threshold)
                result = {"evidence": report["evidence"], "telemetry": str(args.out / "telemetry.json"),
                          "nand": report["nand"], "exceptions": report["exceptions"]}
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
