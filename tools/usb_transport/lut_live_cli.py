"""Command-line access to the LUMIX LUT PTP extension."""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter_ns

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "tools.usb_transport"

from .lut_client import DEFAULT_PUSH_FLAGS, LUTClient
from .lut_wire import UINT32_MAX, LUTStatus
from .ptp_transport import (
    DEFAULT_PID, DEFAULT_VID, LEGACY_SESSION_OPCODES, SESSION_OPCODES,
    MockPTPDeviceBackend, PTPError, PTPTransport, PyUSBBackend,
)

LATENCY_LIMIT_MS = 100.0


@dataclass(frozen=True)
class LatencyStats:
    samples: int
    min_ms: float
    mean_ms: float
    median_ms: float
    p95_ms: float
    max_ms: float
    limit_ms: float
    passed: bool


def measure_latency(
    operation: Callable[[], object], iterations: int, *, clock_ns: Callable[[], int] = perf_counter_ns,
) -> LatencyStats:
    if iterations <= 0:
        raise ValueError("iterations must be positive")
    durations = []
    for _ in range(iterations):
        start = clock_ns()
        operation()
        durations.append((clock_ns() - start) / 1_000_000)
    durations.sort()
    return LatencyStats(
        iterations, durations[0], statistics.fmean(durations), statistics.median(durations),
        durations[math.ceil(0.95 * iterations) - 1], durations[-1],
        LATENCY_LIMIT_MS, durations[-1] < LATENCY_LIMIT_MS,
    )


def _bounded_int(label: str, minimum: int, maximum: int):
    def parse(value: str) -> int:
        try:
            number = int(value, 0)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"{label} must be an integer") from exc
        if not minimum <= number <= maximum:
            raise argparse.ArgumentTypeError(f"{label} must be in {minimum}..{maximum}")
        return number

    return parse


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    usb_id = _bounded_int("USB ID", 0, 0xFFFF)
    uint32 = _bounded_int("value", 0, UINT32_MAX)
    positive = _bounded_int("value", 1, UINT32_MAX)
    parser.add_argument("--vid", type=usb_id, default=DEFAULT_VID)
    parser.add_argument("--pid", type=usb_id, default=DEFAULT_PID)
    parser.add_argument("--mock", action="store_true", help="use the in-process loopback device")
    parser.add_argument(
        "--legacy-session-opcodes", action="store_true",
        help="use the nonstandard 0x1001/0x1002 session pair instead of 0x1002/0x1003",
    )
    parser.add_argument("--timeout-ms", type=positive, default=1000, help="USB I/O timeout")
    parser.add_argument("--read-retries", type=uint32, default=2, help="retries for a bulk read timeout")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("status", help="read current LUT status")
    push = subcommands.add_parser("push", help="upload and verify a .binlut")
    push.add_argument("file", type=Path)
    bypass = subcommands.add_parser("bypass", help="commit LUT bypass")
    dump = subcommands.add_parser("diag-dump", help="read the device's diagnostic window")
    dump.add_argument("address", type=uint32)
    dump.add_argument("length", type=uint32)
    dump.add_argument("-o", "--output", type=Path, help="write raw bytes to a file (default: stdout)")
    benchmark = subcommands.add_parser("benchmark", help="measure verified LUT push or status latency")
    benchmark.add_argument("file", type=Path, nargs="?", help="upload this .binlut on each iteration")
    benchmark.add_argument("--iterations", type=positive, default=10)
    for subcommand in (push, bypass, benchmark):
        subcommand.add_argument("--profile-mask", type=uint32, default=1)
    for subcommand in (push, benchmark):
        subcommand.add_argument("--strength-permille", type=_bounded_int("strength", 0, 1000), default=1000)
        subcommand.add_argument("--flags", type=uint32, default=DEFAULT_PUSH_FLAGS)
    return parser


def _print_status(status: LUTStatus) -> None:
    record = asdict(status)
    record["reserved"] = status.reserved.hex()
    print(json.dumps(record))


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    session_opcodes = LEGACY_SESSION_OPCODES if args.legacy_session_opcodes else SESSION_OPCODES
    try:
        path = getattr(args, "file", None)
        binlut = path.read_bytes() if path is not None else None
        if args.mock:
            backend = MockPTPDeviceBackend(session_opcodes=session_opcodes)
        else:
            backend = PyUSBBackend(args.vid, args.pid)

        with PTPTransport(
            backend, timeout_ms=args.timeout_ms, read_retries=args.read_retries,
            session_opcodes=session_opcodes,
        ) as transport:
            client = LUTClient(transport)

            def push() -> LUTStatus:
                return client.push(
                    binlut, profile_mask=args.profile_mask,
                    strength_permille=args.strength_permille, flags=args.flags,
                )

            if args.command == "status":
                status = client.status()
            elif args.command == "push":
                status = push()
            elif args.command == "bypass":
                status = client.bypass(profile_mask=args.profile_mask)
            elif args.command == "diag-dump":
                data = client.diag_read(args.address, args.length)
            else:
                stats = measure_latency(push if binlut is not None else client.status, args.iterations)

        if args.command == "diag-dump":
            if args.output is None:
                sys.stdout.buffer.write(data)
            else:
                args.output.write_bytes(data)
        elif args.command == "benchmark":
            print(json.dumps({
                "backend": "mock" if args.mock else "usb",
                "operation": "lut_push_with_verification" if binlut is not None else "status",
                **asdict(stats),
            }))
            return 0 if stats.passed else 2
        else:
            _print_status(status)
        return 0
    except (OSError, PTPError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
