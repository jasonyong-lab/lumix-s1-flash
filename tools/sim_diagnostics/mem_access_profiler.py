"""Collect ARM memory watchpoint samples from a QEMU GDB stub."""

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


TEMP_DIR = Path(tempfile.gettempdir()) / "sim_diag"
GDB_CANDIDATES = ("gdb-multiarch", "arm-none-eabi-gdb", "gdb")
MODES = ("watch", "rwatch", "awatch")
SAMPLE_START = re.compile(
    r"===SAMPLE_START=== target=(0x[0-9a-fA-F]+) mode=(watch|rwatch|awatch) sample=(\d+)"
)
SAMPLE_END = "===SAMPLE_END==="
REGISTER = re.compile(r"^\s*(pc|lr|sp|cpsr|r[0-3])\s+(0x[0-9a-fA-F]+)(?:\s|$)")
STACK_FRAME = re.compile(r"^\s*#\d+\s")


def build_gdb_script(target: str, addresses: list, mode: str, max_hits: int) -> str:
    lines = [
        "set pagination off",
        "set confirm off",
        "set architecture arm",
        f"target remote {target}",
        "set $sim_diag_hits = 0",
    ]
    for address in addresses:
        lines.extend([
            f"{mode} *(unsigned int*){address:#x}",
            "commands",
            "  silent",
            "  set $sim_diag_hits = $sim_diag_hits + 1",
            f'  printf "===SAMPLE_START=== target={address:#x} mode={mode} '
            'sample=%d\\n", $sim_diag_hits',
            "  info registers pc lr sp cpsr r0 r1 r2 r3",
            "  x/4i $pc",
            "  bt 8",
            f'  printf "{SAMPLE_END}\\n"',
            f"  if $sim_diag_hits >= {max_hits}",
            "    detach",
            "    quit",
            "  end",
            "  continue",
            "end",
        ])
    lines.append("continue")
    return "\n".join(lines) + "\n"


def parse_samples(log: str) -> list:
    samples = []
    sample = None
    for line in log.splitlines():
        start = SAMPLE_START.fullmatch(line.strip())
        if start:
            target, mode, number = start.groups()
            sample = {
                "target": hex(int(target, 16)), "mode": mode, "sample": int(number),
                "registers": {}, "backtrace": [],
            }
        elif sample is not None:
            registers = sample["registers"]
            if line.strip() == SAMPLE_END:
                if "pc" in registers and "cpsr" in registers:
                    sample["thumb_mode"] = bool(int(registers["cpsr"], 16) & 0x20)
                    samples.append(sample)
                sample = None
            else:
                register = REGISTER.match(line)
                if register:
                    name, value = register.groups()
                    registers[name] = hex(int(value, 16))
                elif STACK_FRAME.match(line):
                    sample["backtrace"].append(line.strip())
    return samples


def summarize_samples(samples: list) -> dict:
    counts = Counter(sample["registers"]["pc"] for sample in samples)
    top_pcs = [
        {"pc": pc, "hits": hits}
        for pc, hits in sorted(counts.items(), key=lambda entry: (-entry[1], int(entry[0], 16)))
    ]
    return {"hit_count": len(samples), "samples": samples, "top_pcs": top_pcs}


def run_gdb(gdb: str, script: str, timeout: float) -> tuple:
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="ascii", dir=TEMP_DIR, prefix="profile-", suffix=".gdb",
        delete=False,
    ) as commands:
        try:
            commands.write(script)
            commands.close()
            return _run_script(gdb, commands.name, timeout)
        finally:
            commands.close()
            Path(commands.name).unlink(missing_ok=True)


def _run_script(gdb, path, timeout):
    try:
        process = subprocess.run(
            [gdb, "--nx", "--batch", "-x", path],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
        )
        return process.stdout, process.returncode, False
    except subprocess.TimeoutExpired as exc:
        return exc.output or b"", None, True
    except OSError as exc:
        return f"{exc}\n".encode("utf-8", errors="replace"), None, False


def parse_address(value: str) -> int:
    if re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]{1,8}", value):
        return int(value, 16)
    raise argparse.ArgumentTypeError("expected an unsigned 32-bit hexadecimal address")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gdb")
    parser.add_argument("--target", default="127.0.0.1:1234")
    parser.add_argument("--addr", action="append", type=parse_address, required=True)
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--max-hits", type=int, default=8)
    parser.add_argument("--timeout", type=float, default=45)
    parser.add_argument("--out-log", required=True, type=Path)
    parser.add_argument("--out-json", required=True, type=Path)
    args = parser.parse_args(argv)
    if len(args.addr) > 4:
        parser.error("--addr accepts at most four addresses")
    if args.max_hits < 1 or not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--max-hits and --timeout must be positive and finite")
    target = re.fullmatch(r"[a-zA-Z0-9_.:%\[\]-]+:([0-9]{1,5})", args.target)
    if not target or not 1 <= int(target[1]) <= 65535:
        parser.error("--target must be a TCP host:port")

    gdb = args.gdb
    if not gdb:
        gdb = next((path for name in GDB_CANDIDATES if (path := shutil.which(name))), None)
    if gdb:
        script = build_gdb_script(args.target, args.addr, args.mode, args.max_hits)
        log, returncode, timed_out = run_gdb(gdb, script, args.timeout)
    else:
        log, returncode, timed_out = b"No supported GDB executable found\n", None, False

    args.out_log.write_bytes(log)
    report = summarize_samples(parse_samples(log.decode("utf-8", errors="replace")))
    report.update({"gdb_returncode": returncode, "timed_out": timed_out})
    args.out_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0 if report["hit_count"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
