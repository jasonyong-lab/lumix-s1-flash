"""Run a trusted .mc892p in a local MC892 QEMU debug session."""

import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import socket
import struct
import tempfile

from qemu.mc892_screen import DISPLAY, export_frame
from qemu.observe_mc892_boot import GuestRAM, NAND_SHA256, QMP, RSP, _stop_signal, _thread_number

from .build_plugin import (CAP_HUD, CAP_LUT, CAP_VIDEO, MAX_FOOTPRINT, RESULT_SIZE,
                           RESULT_STRUCT, RING_CAPACITY, read_image, validate_image)
from .short_mmu import ShortMMU

SCRATCH = 0x17FE0000
SCRATCH_BYTES = 0x20000
SCRATCH_ALIAS = SCRATCH + 0x80000000
CONTEXT = SCRATCH + MAX_FOOTPRINT
RESULT = CONTEXT + 0x40
RETURN = CONTEXT + 0x800
STATE = SCRATCH + 0x9000
STATE_SIZE = 0x14000
STACK_GUARD = STATE + STATE_SIZE
STACK_TOP = SCRATCH + SCRATCH_BYTES - 16
GUARD = bytes([0xA5]) * 256
FRAME = 0x08CBE800
FRAME_ADDRESSES = (FRAME, 0x09411800)
WIDTH, HEIGHT, STRIDE = 1024, 682, 6400
FRAME_SPAN = STRIDE * (HEIGHT - 1) + 4 * WIDTH
TICK = 0x026E9E58
TASKS = 0x02A48400
TASK_INDEX = 0x02A5FBE4
TIMEOUT = 5
CORE = struct.Struct("<17I")

RECORDS = {
    1: ("tasks", "tick live ready non_dormant"),
    2: ("mode", "state flags slot_count reserved"),
    3: ("hud", "active pixels width height"),
    4: ("avio_reader", "thumb_pointer first_halfword second_halfword matches"),
    5: ("lut_slots", "slot0 slot1 slot2 slot3"),
    6: ("video_row", "qid format_id bitrate_bps checks"),
    7: ("video_total", "matched total reserved0 reserved1"),
}


class NandGuard:
    def __init__(self, nand):
        self.path = Path(nand).resolve(strict=True)
        self.identity = None
        self.before = self.verify()

    def verify(self):
        def identity():
            stat = self.path.stat()
            return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

        first = identity()
        with self.path.open("rb") as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
        if identity() != first or (self.identity is not None and first != self.identity):
            raise ValueError("NAND file identity changed during the run")
        if sha != NAND_SHA256:
            raise ValueError(f"retail NAND SHA-256 mismatch ({sha})")
        self.identity = first
        return sha


@contextmanager
def unix_peer(path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(TIMEOUT)
        peer.connect(str(path))
        yield peer


def peer_pid(peer):
    pid, _, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if pid <= 0:
        raise ValueError("debug socket peer must be visible in the local PID namespace")
    return pid


def check_machine(qmp, pid, nand):
    proc = Path(f"/proc/{pid}")
    args = (proc / "cmdline").read_bytes().rstrip(b"\0").decode().split("\0")
    if args.count("-bios") != 1 or args.index("-bios") + 1 == len(args):
        raise ValueError("QEMU peer must specify one retail -bios path")
    bios = proc / "cwd" / args[args.index("-bios") + 1]
    if bios.resolve(strict=True) != nand.path:
        raise ValueError("QEMU -bios and the checked NAND path differ")
    objects = qmp.command("qom-list", path="/")
    if not any(obj["name"] == "machine" and obj["type"] == "child<mc892-machine>" for obj in objects):
        raise ValueError("QMP machine is not mc892")


def physical_write(rsp, address, data, low, high):
    if not data or not low <= address < address + len(data) <= high:
        raise ValueError("physical write outside its bounded RAM window")
    for offset in range(0, len(data), 1024):
        block = data[offset:offset + 1024]
        rsp.ok(f"M{address + offset:x},{len(block):x}:{block.hex()}")


def decode_result(raw, r0):
    if len(raw) != RESULT_SIZE:
        raise ValueError("short plugin result")
    magic, size, status, total = struct.unpack_from("<4I", raw)
    if (magic, size, status) != (RESULT_STRUCT, RESULT_SIZE, r0):
        raise ValueError("plugin result commit, ABI or return code mismatch")
    events = []
    for sequence in range(max(0, total - RING_CAPACITY), total):
        marker, kind, *values = struct.unpack_from("<6I", raw, 16 + 24 * (sequence % RING_CAPACITY))
        if marker != sequence or kind == 0:
            raise ValueError("invalid telemetry ring sequence or record kind")
        label = RECORDS.get(kind)
        record = {"sequence": sequence, "kind": kind}
        if label:
            name, fields = label
            record.update(type=name, **dict(zip(fields.split(), values, strict=True)))
        else:
            record.update(data=values)
        events.append(record)
    return {"status": status, "written": total, "overwritten": max(0, total - RING_CAPACITY),
            "records": events}


class CpuWindow:
    def __init__(self, rsp, qmp):
        self.rsp, self.qmp = rsp, qmp
        self.memory = GuestRAM(rsp, qmp)
        self.unsafe = False
        self.frame_address = FRAME
        if qmp.command("query-status")["running"]:
            raise ValueError("MC892 must be paused before inspecting registers")
        self.rsp.call("?")
        self.registers = rsp.register_map()
        self.cores = tuple(sorted(x["cpu-index"] for x in qmp.command("query-cpus-fast")))
        threads = []
        reply = rsp.call("qfThreadInfo")
        while reply.startswith("m") and len(threads) < 4:
            threads.extend(int(part, 16) for part in reply[1:].split(","))
            reply = rsp.call("qsThreadInfo")
        if self.cores != (0, 1, 2, 3) or sorted(threads) != [1, 2, 3, 4] or reply != "l":
            raise ValueError("expected the four local MC892 ARM debugger threads")
        self.before = {cpu: self.core(cpu) for cpu in self.cores}
        cpsr = self.before[0][-1]
        self.bank, mode = qmp.cpu_mode(0)
        if self.bank not in ("S", "NS") or mode not in (0x13, 0x1F) or mode != cpsr & 31 or cpsr & (1 << 9):
            raise ValueError("CPU0 must be in little-endian SVC or SYS mode")
        self.cp15 = self.read_mmu()
        if not self.cp15["SCTLR"] & (1 << 13):
            vectors = self.read_reg(self.cp_reg("VBAR")) & ~31
        else:
            vectors = 0xFFFF0000
        self.vectors = {vectors + offset: name for offset, name in
                        ((4, "undefined"), (8, "svc"), (12, "prefetch_abort"), (16, "data_abort"),
                         (24, "irq"), (28, "fiq"))}
        self.fault_regs = tuple(self.cp_reg(name) for name in ("DFSR", "IFSR", "DFAR", "IFAR"))
        self.faults = self.read_group(self.fault_regs)
        self.fpu_regs = tuple(entries[0] for name, entries in self.registers.items()
                              if name in ("fpscr", "fpexc") or re.fullmatch(r"d(?:[0-9]|[12][0-9]|3[01])", name))
        if len(self.fpu_regs) < 33:
            raise ValueError("incomplete Cortex-A7 VFP register map")
        self.fpu = self.read_group(self.fpu_regs)

    def core(self, cpu):
        self.rsp.ok(f"Hg{cpu + 1:x}")
        raw = bytes.fromhex(self.rsp.call("g"))
        if len(raw) != CORE.size:
            raise ValueError("unexpected AArch32 core register packet")
        return CORE.unpack(raw)

    def set_core0(self, values):
        self.rsp.ok("Hg1")
        self.rsp.ok("G" + CORE.pack(*values).hex())
        if self.core(0) != tuple(values):
            raise RuntimeError("CPU0 register write did not round-trip")

    def cp_reg(self, name):
        choices = self.registers.get(name + "_S") if self.bank == "S" else None
        entries = choices or self.registers.get(name, [])
        if len(entries) != 1:
            raise ValueError(f"missing or ambiguous CPU0 {name} register")
        return entries[0]

    def read_reg(self, entry):
        index, bits = entry
        data = bytes.fromhex(self.rsp.call(f"p{index:x}"))
        if len(data) != bits // 8:
            raise ValueError("short debug register read")
        return int.from_bytes(data, "little")

    def read_group(self, entries):
        self.rsp.ok("Hg1")
        return tuple(self.read_reg(entry) for entry in entries)

    def read_mmu(self):
        items = self.rsp.cp15(self.registers, 0, self.bank)
        names = ("SCTLR", "TTBR0", "TTBR1", "TTBCR", "DACR")
        if any(items[name]["status"] != "read" for name in names):
            raise ValueError("incomplete live CPU0 CP15 state")
        return {name: items[name]["value"] for name in names}

    def preflight(self, caps):
        def translate(va):
            return self.qmp.translate(0, va)

        regions = [("mode", 0x028EFC98, 4), ("mode_flags", 0x026D21FC, 4), ("tick", TICK, 4)]
        if caps & CAP_HUD:
            regions += [("tcbs", TASKS, 294 * 324), ("tcb_index", TASK_INDEX, 294 * 4)]
        if caps & (CAP_LUT | CAP_VIDEO):
            regions += [("avio_entry", 0x0056C58E, 4), ("lut_slot_table", 0x026CE0FC, 16),
                        ("video_ui", 0x026D3464, 217 * 40), ("video_dispatch", 0x005D47CC, 222 * 4),
                        ("video_formats", 0x00B75D5C, 216 * 60), ("encoders", 0x007A5F50, 284 * 116)]
        with self.rsp.physical_mode():
            table = ShortMMU(self.cp15, self.memory.physical)
            scratch = table.require_ram(SCRATCH, SCRATCH_BYTES, translate, write=True, execute=True)
            other = {name: table.require_ram(va, size, translate) for name, va, size in regions}
            if caps & CAP_HUD:
                other["framebuffer"] = table.require_ram(self.frame_address, FRAME_SPAN, translate, write=True)
            old = self.memory.physical(SCRATCH, SCRATCH_BYTES)
            occupied = any(base <= va < base + SCRATCH_BYTES
                           for regs in self.before.values() for va in (regs[13], regs[15])
                           for base in (SCRATCH, SCRATCH_ALIAS))
            if any(old) or occupied:
                raise ValueError("candidate scratch is in use at this pause")
        return old, {"bank": self.bank, "cp15": self.cp15, "scratch": scratch, "reads": other,
                     "scratch_was_zero": True, "scratch_sha256_before": hashlib.sha256(old).hexdigest()}

    def write(self, va, data):
        with self.rsp.physical_mode():
            physical_write(self.rsp, va, data, SCRATCH, SCRATCH + SCRATCH_BYTES)

    @contextmanager
    def breakpoints(self):
        installed = []
        try:
            for pc, size in [(RETURN, 2), *((pc, 4) for pc in self.vectors)]:
                self.rsp.ok(f"Z1,{pc:x},{size:x}")
                installed.append((pc, size))
            yield
        finally:
            for pc, size in reversed(installed):
                self.rsp.ok(f"z1,{pc:x},{size:x}")

    def invoke(self, header, flags):
        frame = (self.frame_address, WIDTH, HEIGHT, STRIDE) if header.caps & CAP_HUD else (0, 0, 0, 0)
        self.write(CONTEXT, struct.pack("<9I", 36, 0x0240, flags, *frame, STATE, STATE_SIZE))
        self.write(RESULT, bytes(RESULT_SIZE))
        registers = list(self.before[0])
        registers[0:2] = CONTEXT, RESULT
        registers[13:16] = STACK_TOP, RETURN | 1, SCRATCH + (header.entry_offset & ~1)
        # AAPCS entry in the same privileged register bank with I/F/A masked,
        # Thumb selected and interrupted Thumb IT/J state cleared for the call.
        registers[-1] = (registers[-1] & ~0x0700FC20) | 0x1E0
        with self.breakpoints():
            self.unsafe = True
            self.set_core0(registers)
            try:
                stop = self.rsp.call("vCont;c:1")
            except TimeoutError as exc:
                self.qmp.command("stop")
                self.rsp.recv()  # Drain the stop packet before attempting rollback.
                raise RuntimeError("Cortex-A7 plugin did not return within the execution deadline") from exc
            after = self.core(0)
            if after[15] in self.vectors:
                raise RuntimeError(f"plugin reached the {self.vectors[after[15]]} vector")
            if (_stop_signal(stop) != 5 or _thread_number(stop) != 1 or after[15] != RETURN or
                    after[13] != STACK_TOP or (after[-1] & 0x1FF) != (registers[-1] & 0x1FF)):
                raise RuntimeError("plugin did not return at the expected Thumb PC/SP/CPSR")
            if (self.read_mmu() != self.cp15 or self.read_group(self.fault_regs) != self.faults or
                    self.read_group(self.fpu_regs) != self.fpu):
                raise RuntimeError("plugin changed MMU, fault or VFP register state")
            self.set_core0(self.before[0])
        self.unsafe = False
        with self.rsp.physical_mode():
            if self.memory.physical(STACK_GUARD, len(GUARD)) != GUARD:
                self.unsafe = True
                raise RuntimeError("plugin stack overflowed its guard")
            telemetry = decode_result(self.memory.physical(RESULT, RESULT_SIZE), after[0])
        return {**telemetry, "entry_pc": registers[15], "return_pc": after[15],
                "entry_cpsr": registers[-1], "return_cpsr": after[-1], "stop": stop,
                "data_aborts": 0, "prefetch_aborts": 0}

    def rollback(self, old):
        # A failed run is left paused. If it changed CPSR mode, switch back
        # before restoring the original bank's SP and LR.
        self.rsp.ok("Qqemu.PhyMemMode:0")
        if self.core(0) != self.before[0]:
            cpsr, = self.registers["cpsr"]
            self.rsp.ok(f"P{cpsr[0]:x}=" + struct.pack("<I", self.before[0][-1]).hex())
            self.set_core0(self.before[0])
        if self.read_group(self.fpu_regs) != self.fpu:
            for (number, bits), value in zip(self.fpu_regs, self.fpu, strict=True):
                self.rsp.ok(f"P{number:x}=" + value.to_bytes(bits // 8, "little").hex())
        self.write(SCRATCH, old)
        with self.rsp.physical_mode():
            saved = self.memory.physical(SCRATCH, SCRATCH_BYTES)
        if (saved != old or any(self.core(cpu) != self.before[cpu] for cpu in self.cores) or
                self.read_group(self.fpu_regs) != self.fpu or self.read_mmu() != self.cp15):
            self.unsafe = True
            raise RuntimeError("CPU register or scratch restoration did not round-trip")
        return {"scratch_sha256_after": hashlib.sha256(saved).hexdigest(), "scratch_restored": True,
                "core_registers_restored": list(self.cores), "core_registers_each": CORE.size // 4,
                "cpu0_vfp_registers_restored": len(self.fpu),
                "cpu0_fault_registers_unchanged": self.read_group(self.fault_regs) == self.faults,
                "cpu0_register_sha256": hashlib.sha256(CORE.pack(*self.before[0])).hexdigest()}

    def display(self):
        state = self.qmp.command("qom-get", path=DISPLAY, property="display_state")
        layer = state.get("active") or {}
        layout = tuple(layer.get(name) for name in ("width", "height", "stride"))
        dmp = state.get("dmp_raster", {})
        target = dmp.get("last_target")
        if (layout != (WIDTH, HEIGHT, STRIDE) or layer.get("layer") != 6 or
                target not in FRAME_ADDRESSES or target not in (layer.get("pa0"), layer.get("pa1")) or
                not dmp.get("rendered_jobs")):
            raise ValueError("the expected live V2.40 RGBA framebuffer is not active")
        self.frame_address = target
        return {"framebuffer": target, "active": layer, "dmp_raster": dmp}

    def frame(self, path):
        self.qmp.command("qom-set", path=DISPLAY, property="capture", value={
            "address": self.frame_address, "width": WIDTH, "height": HEIGHT, "stride": STRIDE,
            "format": "rgba", "path": str(path)})
        raw = path.read_bytes()
        if len(raw) != WIDTH * HEIGHT * 4:
            raise RuntimeError("truncated OSD capture")
        return raw


def run_paused(cpu, image, output, *, capture=False, keep_hud=False, check_display=True):
    header = validate_image(image)
    hud = bool(header.caps & CAP_HUD)
    if (capture or keep_hud) and not hud:
        raise ValueError("HUD flags require an OSD-capable plugin")
    display = cpu.display() if hud and check_display else None
    old, mmu = cpu.preflight(header.caps)
    result = {"mode": "QEMU_RAM_LOADER", "firmware_id": "MC892_V240", "cpu": "Cortex-A7",
              "plugin_sha256": hashlib.sha256(image).hexdigest(), "mmu": mmu, "display": display}
    with tempfile.TemporaryDirectory(prefix="frames-", dir=output) as directory:
        directory = Path(directory)
        raw = {name: directory / f"{name}.rgba" for name in ("before", "after", "restored")}
        before = cpu.frame(raw["before"]) if hud else None
        try:
            cpu.write(SCRATCH, image + bytes(header.bss_size))
            cpu.write(RETURN, b"\xfe\xe7")  # Thumb self-loop if the debugger loses its breakpoint.
            cpu.write(STACK_GUARD, GUARD)
            result["entry"] = cpu.invoke(header, 1 if hud else 0)
            if result["entry"]["status"]:
                raise RuntimeError(f"plugin returned status {result['entry']['status']}: {result['entry']['records']}")
            if hud:
                after = cpu.frame(raw["after"])
                changed = sum(a != b for (a,), (b,) in zip(struct.iter_unpack("<I", before),
                                                            struct.iter_unpack("<I", after), strict=True))
                result["frame"] = {"changed_pixels": changed, "total_pixels": WIDTH * HEIGHT,
                                   "before_sha256": hashlib.sha256(before).hexdigest(),
                                   "after_sha256": hashlib.sha256(after).hexdigest()}
                if not changed:
                    raise RuntimeError("HUD did not change the active framebuffer")
                if not keep_hud:
                    result["toggle"] = cpu.invoke(header, 3)
                    restored = cpu.frame(raw["restored"])
                    if result["toggle"]["status"] or restored != before:
                        raise RuntimeError("guest HUD toggle failed to restore the original OSD")
                    result["frame"]["restored_sha256"] = hashlib.sha256(restored).hexdigest()
                if capture:
                    names = ("before", "after") if keep_hud else ("before", "after", "restored")
                    for name in names:
                        export_frame(raw[name], output / f"{name}.png", WIDTH, HEIGHT)
        except BaseException:
            cpu.unsafe = True
            if hud and not cpu.qmp.command("query-status")["running"]:
                # Recover only the visible row bytes, preserving stride padding.
                with cpu.rsp.physical_mode():
                    va = cpu.frame_address
                    for y in range(HEIGHT):
                        start = y * WIDTH * 4
                        row = before[start:start + WIDTH * 4]
                        physical_write(cpu.rsp, va + y * STRIDE, row, va, va + FRAME_SPAN)
            raise
        finally:
            call_unsafe = cpu.unsafe
            cpu.unsafe = True
            if cpu.qmp.command("query-status")["running"]:
                cpu.qmp.command("stop")
                raise RuntimeError("guest resumed unexpectedly during the plugin transaction")
            result["restore"] = cpu.rollback(old)
            cpu.unsafe = call_unsafe
    return result


def load(plugin, qmp_path, gdb_path, nand_path, output, *, capture=False, keep_hud=False):
    image, header = read_image(plugin)
    if (capture or keep_hud) and not header.caps & CAP_HUD:
        raise ValueError("HUD flags require an OSD-capable plugin")
    nand = NandGuard(nand_path)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    with unix_peer(qmp_path) as monitor, monitor.makefile("rwb") as stream:
        qmp = QMP(stream)
        pid = peer_pid(monitor)
        check_machine(qmp, pid, nand)
        running = qmp.command("query-status")["running"]
        if running:
            qmp.command("stop")
        cpu = None
        try:
            with unix_peer(gdb_path) as debug:
                if peer_pid(debug) != pid:
                    raise ValueError("GDB and QMP sockets refer to different QEMU processes")
                cpu = CpuWindow(RSP(debug), qmp)
                report = run_paused(cpu, image, output, capture=capture, keep_hud=keep_hud)
        finally:
            after = nand.verify()
            if running and (cpu is None or not cpu.unsafe):
                qmp.command("cont")
        report["guest_running_after"] = qmp.command("query-status")["running"]
        if report["guest_running_after"] != running:
            raise RuntimeError("guest run state did not restore")
    report.update(evidence="QEMU_VERIFIED", diagnostic="DIAG_SHIM", hardware_verified=0,
                  nand={"path": str(nand.path), "sha256_before": nand.before, "sha256_after": after,
                        "unchanged": nand.before == after}, qemu_pid=pid)
    (output / "telemetry.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path)
    for label in ("qmp", "gdb", "nand", "out"):
        parser.add_argument(f"--{label}", required=True, type=Path)
    parser.add_argument("--capture", action="store_true", help="save before, after and restored OSD PNGs")
    parser.add_argument("--keep-hud", action="store_true", help="leave pixels drawn when QEMU resumes")
    args = parser.parse_args(argv)
    try:
        report = load(args.plugin, args.qmp, args.gdb, args.nand, args.out,
                      capture=args.capture, keep_hud=args.keep_hud)
        print(json.dumps(report, indent=2))
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
