"""Boot only our serial.S guest on the generic virt board and check its exit."""

import argparse
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(HERE.parent))
from qemu.s1_hle_runner import find_qemu

MARKER = b"S1LAB_ARM_VIRT_OK\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=5, help="guest timeout in seconds")
    limit = parser.parse_args().timeout
    if not math.isfinite(limit) or limit <= 0:
        parser.error("timeout must be finite and positive")
    try:
        qemu = find_qemu()
        with TemporaryDirectory(prefix="arm-virt-") as td:
            obj, elf = Path(td) / "serial.o", Path(td) / "serial.elf"
            subprocess.run(["arm-none-eabi-as", "-mcpu=cortex-a15", "-o", obj, HERE / "serial.S"], check=True)
            subprocess.run(["arm-none-eabi-ld", "-Ttext=0x40010000", "-e", "_start", "-o", elf, obj], check=True)
            run = subprocess.run([
                qemu, "-machine", "virt-11.1", "-cpu", "cortex-a15", "-accel", "tcg",
                "-smp", "1", "-m", "128M", "-nodefaults", "-nic", "none", "-display", "none",
                "-monitor", "none", "-serial", "stdio", "-semihosting-config", "enable=on,target=native",
                "-kernel", elf,
            ], stdin=subprocess.DEVNULL, capture_output=True, timeout=limit)
    except subprocess.TimeoutExpired:
        parser.exit(124, f"QEMU timeout after {limit:g} s\n")
    except (OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
    if run.returncode or run.stdout != MARKER:
        sys.stderr.buffer.write(run.stderr)
        parser.exit(1, f"QEMU exit {run.returncode}, unexpected serial output {run.stdout!r}\n")
    sys.stdout.buffer.write(run.stdout)


if __name__ == "__main__":
    main()
