"""Boot stock NAND, run the two ARM plugins, and retain the evidence."""

import argparse
import json
from pathlib import Path
import struct
import subprocess
import time

from qemu.observe_mc892_boot import GuestRAM, QMP, RSP, _connect, sha256_file

from .build_plugin import HERE, build
from .qemu_loader import (DISPLAY, FRAME_ADDRESSES, HEIGHT, STRIDE, TICK, WIDTH,
                          NandGuard, load, unix_peer)

BUILD = Path("/home/user/github-project/lumix/s1/build")
DEFAULT_QEMU = BUILD / "mc892-phase6-final/obj/qemu-system-arm"
DEFAULT_NAND = BUILD / "e2e-logs/nand.img"


def command_line(qemu, *, nand=None, paused=False):
    argv = [str(qemu), "-M", "mc892", "-smp", "4", "-accel", "tcg,thread=single",
            "-nodefaults", "-display", "none", "-monitor", "none",
            "-qmp", "unix:qmp.sock,server=on,wait=off", "-gdb", "unix:gdb.sock,server=on,wait=off"]
    if nand is not None:
        argv += ["-bios", str(nand)]
    if paused:
        argv += ["-S"]
    return argv


def wait_display(process, work):
    with _connect(work / "qmp.sock", process) as peer, peer.makefile("rwb") as stream:
        qmp = QMP(stream)
        start = time.monotonic()
        while time.monotonic() - start < 50:
            state = qmp.command("qom-get", path=DISPLAY, property="display_state")
            dmp = state["dmp_raster"]
            active = state["active"] or {}
            target = dmp["last_target"]
            if (target in FRAME_ADDRESSES and target in (active.get("pa0"), active.get("pa1")) and
                    (active.get("width"), active.get("height"), active.get("stride")) == (WIDTH, HEIGHT, STRIDE)):
                return round(time.monotonic() - start, 3)
            if dmp["rendered_jobs"]:
                # Model the display timing inputs used by the phase-6 demo.
                qmp.command("qom-set", path=DISPLAY, property="lcd_sync",
                            value={"sys_active": True, "lcd_active": True})
                qmp.command("qom-set", path=DISPLAY, property="vd",
                            value={"intid": 232, "status27": True, "pair": True})
            time.sleep(0.1)
    raise RuntimeError("retail boot did not bind a live RGBA OSD layer within 50 seconds")


def sample_tick(work):
    with unix_peer(work / "qmp.sock") as peer, peer.makefile("rwb") as stream:
        qmp = QMP(stream)
        if not qmp.command("query-status")["running"]:
            raise RuntimeError("retail guest did not resume")
        qmp.command("stop")
        try:
            with unix_peer(work / "gdb.sock") as sock:
                rsp = RSP(sock)
                rsp.call("?")
                rsp.register_map()
                linux_pc = rsp.regs(4)[15]
                with rsp.physical_mode():
                    ram = GuestRAM(rsp, qmp)
                    tick, = struct.unpack("<I", ram.virtual(0, TICK, 4))
        finally:
            qmp.command("cont")
    return {"tick": tick, "cpu3_pc": linux_pc}


def demo(qemu, nand, work):
    qemu = Path(qemu).resolve(strict=True)
    proof = NandGuard(nand)
    work = Path(work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    variants = {"hud": "live_hud_overlay", "lut": "live_lut_probe"}
    binaries = work / "plugins"
    for name in variants.values():
        build(HERE / "plugins" / f"{name}.c", binaries)

    argv = command_line(qemu, nand=proof.path)
    with (work / "qemu.log").open("xb") as log:
        with subprocess.Popen(argv, cwd=work, stdin=subprocess.DEVNULL, stdout=log, stderr=log) as proc:
            try:
                screen_ready = wait_display(proc, work)
                reports = {}
                for kind, name in variants.items():
                    reports[kind] = load(binaries / f"{name}.mc892p", work / "qmp.sock", work / "gdb.sock",
                                         proof.path, work / kind, capture=kind == "hud")
                first = sample_tick(work)
                time.sleep(0.35)
                second = sample_tick(work)
                delta = (second["tick"] - first["tick"]) & 0xFFFFFFFF
                if not 0 < delta < 0x80000000:
                    raise RuntimeError("stock RTOS tick did not advance after both plugins")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
    after = proof.verify()
    hashes = {"path": str(proof.path), "sha256_before_boot": proof.before, "sha256_after_shutdown": after,
              "unchanged": after == proof.before}
    (work / "nand-sha256.json").write_text(json.dumps(hashes, indent=2) + "\n")
    report = {"qemu": str(qemu), "qemu_sha256": sha256_file(qemu), "argv": argv,
              "evidence": "QEMU_VERIFIED", "diagnostic": "DIAG_SHIM", "mode": "QEMU_RAM_LOADER",
              "hardware_verified": 0, "screen_ready_seconds": screen_ready,
              "after_plugins": {"before": first, "after": second, "tick_delta": delta},
              "nand": hashes, **reports}
    (work / "telemetry.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, default=DEFAULT_QEMU)
    parser.add_argument("--nand", type=Path, default=DEFAULT_NAND)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = demo(args.qemu, args.nand, args.out)
    print(json.dumps({"telemetry": str(args.out / "telemetry.json"),
                      "frame": report["hud"]["frame"], "nand": report["nand"],
                      "tick_delta": report["after_plugins"]["tick_delta"]}, indent=2))


if __name__ == "__main__":
    main()
