"""Capture A/B/A physical-memory snapshots or analyze three existing dumps."""

import argparse
import json
import math
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from qemu.mc892_usb_host import QMP, QMPError

from .tristate_diff import add_offline_arguments, print_offline

STATES = (("A", "state_a.bin"), ("B", "state_b.bin"), ("A", "state_c.bin"))


def capture_snapshots(
    qmp_socket: str | Path,
    output_dir: str | Path,
    *,
    address: int,
    size: int,
    apply_profile: Callable[[str], None],
    wait_for_steady: Callable[[str], None],
    timeout: float = 30,
):
    """Publish all three dumps together after the caller applies and settles each state."""
    if address < 0 or not 0 < size < 2**63 or address + size > 2**63:
        raise ValueError("address and size must fit a nonempty QMP physical range")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("QMP timeout must be finite and positive")
    output = Path(output_dir).resolve()
    if output.exists():
        raise FileExistsError(f"snapshot destination already exists: {output}")

    with tempfile.TemporaryDirectory(prefix=".qmp-snapshot-", dir=output.parent) as directory:
        staging = Path(directory) / "snapshots"
        staging.mkdir()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.settimeout(timeout)
            peer.connect(str(qmp_socket))
            with peer.makefile("rwb") as stream:
                qmp = QMP(stream)
                for profile, filename in STATES:
                    try:
                        apply_profile(profile)
                        wait_for_steady(profile)
                        path = staging / filename
                        qmp.command("pmemsave", val=address, size=size, filename=str(path))
                        if path.stat().st_size != size:
                            raise ValueError(f"{filename}: QMP dump size differs from {size}")
                    except Exception as error:
                        if profile == "B":
                            try:
                                apply_profile("A")
                                wait_for_steady("A")
                            except Exception as restore_error:
                                raise QMPError(f"A recovery after B failed: {restore_error}") from error
                        raise
        if output.exists():
            raise FileExistsError(f"snapshot destination already exists: {output}")
        staging.rename(output)
    return tuple(output / filename for _, filename in STATES)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="mode", required=True)
    offline = subparsers.add_parser("offline", help="analyze three existing files")
    add_offline_arguments(offline)

    capture = subparsers.add_parser("capture", help="save three snapshots over a UNIX QMP socket")
    capture.add_argument("--socket", type=Path, required=True)
    capture.add_argument("--address", type=lambda value: int(value, 0), required=True)
    capture.add_argument("--size", type=lambda value: int(value, 0), required=True)
    capture.add_argument("--output-dir", type=Path, required=True)
    capture.add_argument("--apply-profile", required=True, help="path to executable accepting A or B")
    steady = capture.add_mutually_exclusive_group(required=True)
    steady.add_argument("--wait-ready", help="executable accepting A or B and exiting once steady")
    steady.add_argument("--settle-seconds", type=float, help="fixed wait after each profile switch")
    capture.add_argument("--timeout", type=float, default=30, help="QMP and per-command timeout")
    args = parser.parse_args(argv)

    try:
        if args.mode == "offline":
            print_offline(args)
            return
        if args.settle_seconds is not None and (
            not math.isfinite(args.settle_seconds) or args.settle_seconds < 0
        ):
            raise ValueError("settle time must be finite and nonnegative")

        def apply_profile(profile):
            subprocess.run([args.apply_profile, profile], check=True, timeout=args.timeout, stdout=sys.stderr)

        def wait_for_steady(profile):
            if args.wait_ready:
                subprocess.run([args.wait_ready, profile], check=True, timeout=args.timeout, stdout=sys.stderr)
            else:
                time.sleep(args.settle_seconds)

        paths = capture_snapshots(
            args.socket, args.output_dir, address=args.address, size=args.size,
            apply_profile=apply_profile, wait_for_steady=wait_for_steady, timeout=args.timeout,
        )
        print(json.dumps([str(path) for path in paths], indent=2))
    except (EOFError, OSError, QMPError, ValueError, subprocess.SubprocessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
