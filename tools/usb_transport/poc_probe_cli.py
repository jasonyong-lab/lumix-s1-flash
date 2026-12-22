"""LUMIX S1 zero-data-phase PoC diagnostics over USB PTP."""

from __future__ import annotations

import argparse
import json
import struct
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "tools.usb_transport"

from .lut_wire import (
    LUT_WIRE_MAGIC, PTP_OP_DIAG_MEM, PTP_OP_LUT_STATUS, PTP_OP_LUT_STREAM, UINT32_MAX,
)
from .poc_probe_mock import MockZeroDataProbeBackend
from .ptp_transport import (
    DEFAULT_PID, DEFAULT_VID, LEGACY_SESSION_OPCODES, PTP_RC_INVALID_PARAMETER,
    SESSION_OPCODES, PTPError, PTPProtocolError, PTPResponseError, PTPTransport, PyUSBBackend,
)

WORD_COUNT = 729
MODES = range(5)
WRITE_CUSTOM_WORD = 0x100


@dataclass(frozen=True)
class ProbeStatus:
    magic: int
    upload_hits: int
    poc_mode: int
    state_addr: int
    captured_lut_addr: int


def _validate_custom_words(words: object) -> None:
    if not isinstance(words, (list, tuple)) or len(words) != WORD_COUNT:
        raise ValueError(f"expected exactly {WORD_COUNT} custom words")
    for index, word in enumerate(words):
        if type(word) is not int or not 0 <= word <= UINT32_MAX:
            raise ValueError(f"custom word {index} must be a uint32 integer")


class ZeroDataProbeClient:
    def __init__(self, transport: PTPTransport):
        self.transport = transport

    def _execute(
        self, opcode: int, params: tuple[int, ...], response_count: int,
    ) -> tuple[int, ...]:
        response = self.transport.execute(opcode, params).response
        values = response.params
        if len(values) != response_count:
            raise PTPProtocolError(
                f"0x{opcode:04X} returned {len(values)} parameters, expected {response_count}"
            )
        return values

    def status(self) -> ProbeStatus:
        status = ProbeStatus(*self._execute(PTP_OP_LUT_STATUS, (), 5))
        if status.magic != LUT_WIRE_MAGIC:
            raise PTPProtocolError(
                f"status magic 0x{status.magic:08X}, expected 0x{LUT_WIRE_MAGIC:08X}"
            )
        if status.poc_mode not in MODES:
            raise PTPProtocolError(f"invalid status mode {status.poc_mode}")
        return status

    def set_mode(self, mode: int) -> tuple[int, int]:
        if type(mode) is not int or mode not in MODES:
            raise ValueError("mode must be an integer in 0..4")
        echoed_mode, upload_hits = self._execute(PTP_OP_LUT_STREAM, (mode,), 2)
        if echoed_mode != mode:
            raise PTPProtocolError(f"mode echo {echoed_mode} differs from requested {mode}")
        return echoed_mode, upload_hits

    def write_custom_word(self, index: int, word: int) -> None:
        if type(index) is not int or not 0 <= index < WORD_COUNT:
            raise ValueError(f"custom word index must be in 0..{WORD_COUNT - 1}")
        if type(word) is not int or not 0 <= word <= UINT32_MAX:
            raise ValueError("custom word must be a uint32 integer")
        echo = self._execute(PTP_OP_LUT_STREAM, (WRITE_CUSTOM_WORD, index, word), 2)
        if echo != (index, word):
            raise PTPProtocolError(
                f"custom word echo {echo} differs from ({index}, 0x{word:08X})"
            )

    def _peek_four(self, address: int) -> tuple[int, ...]:
        try:
            return self._execute(PTP_OP_DIAG_MEM, (address, 0, 0), 4)
        except PTPResponseError as exc:
            if exc.response_code != PTP_RC_INVALID_PARAMETER:
                raise
            raise PTPProtocolError(
                f"peek at 0x{address:08X} rejected (0x201D): unaligned address, "
                "read outside the allowlist, or prohibited write"
            ) from exc

    def peek(self, address: int, word_count: int) -> list[int]:
        if type(address) is not int or not 0 <= address <= UINT32_MAX:
            raise ValueError("address must be a uint32 integer")
        if type(word_count) is not int or word_count <= 0:
            raise ValueError("word count must be a positive integer")
        if address + 4 * word_count - 1 > UINT32_MAX:
            raise ValueError("requested word range exceeds uint32 address space")

        words = []
        with self.transport.lock:
            if word_count < 4:
                return list(self._peek_four(address)[:word_count])
            full_blocks, remainder = divmod(word_count, 4)
            for block in range(full_blocks):
                words.extend(self._peek_four(address + 16 * block))
            if remainder:
                # End the final four-word window exactly at the requested boundary.
                tail = self._peek_four(address + 4 * (word_count - 4))
                words.extend(tail[-remainder:])
        return words

    def dump_captured_lut(self) -> dict:
        with self.transport.lock:
            status = self.status()
            words = self.peek(status.captured_lut_addr, WORD_COUNT)
        unpacked = [
            {"c0": word & 0x3F, "c1": (word >> 6) & 0x3F,
             "c2": (word >> 12) & 0x3F, "hi14": (word >> 18) & 0x3FFF}
            for word in words
        ]
        channel_stats = {}
        for channel in ("c0", "c1", "c2"):
            values = [entry[channel] for entry in unpacked]
            channel_stats[channel] = {"min": min(values), "max": max(values)}
        return {
            **asdict(status),
            "word_count": WORD_COUNT,
            "nonzero_word_count": sum(word != 0 for word in words),
            "channel_stats": channel_stats,
            "words_u32": words,
            "unpacked": unpacked,
        }

    def push_custom_words(self, words: list[int] | tuple[int, ...], *, activate: bool = False) -> None:
        _validate_custom_words(words)
        with self.transport.lock:
            for index, word in enumerate(words):
                self.write_custom_word(index, word)
            if activate:
                self.set_mode(4)


def _usb_id(value: str) -> int:
    number = int(value, 0)
    if not 0 <= number <= 0xFFFF:
        raise argparse.ArgumentTypeError("USB ID must be a uint16 integer")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vid", type=_usb_id, default=DEFAULT_VID)
    parser.add_argument("--pid", type=_usb_id, default=DEFAULT_PID)
    parser.add_argument("--legacy-session-opcodes", action="store_true")
    parser.add_argument("--mock", action="store_true", help="use the in-process PoC device")
    commands = parser.add_subparsers(dest="command", required=True)
    status = commands.add_parser("status")
    status.add_argument("--json", action="store_true")
    mode = commands.add_parser("set-mode")
    mode.add_argument("mode", type=int, choices=MODES)
    peek = commands.add_parser("peek")
    peek.add_argument("--addr", type=lambda value: int(value, 16), required=True)
    peek.add_argument("--words", type=int, required=True)
    peek.add_argument("--out-bin", type=Path)
    dump = commands.add_parser("dump-captured-lut")
    dump.add_argument("--out-json", type=Path, required=True)
    push = commands.add_parser("push-custom-words")
    push.add_argument("--in-json", type=Path, required=True)
    push.add_argument("--activate", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    session_opcodes = LEGACY_SESSION_OPCODES if args.legacy_session_opcodes else SESSION_OPCODES
    try:
        if args.command == "push-custom-words":
            document = json.loads(args.in_json.read_text(encoding="utf-8"))
            custom_words = document.get("words_u32") if isinstance(document, dict) else document
            _validate_custom_words(custom_words)

        if args.mock:
            backend = MockZeroDataProbeBackend(session_opcodes=session_opcodes)
        else:
            backend = PyUSBBackend(args.vid, args.pid)
        with PTPTransport(backend, session_opcodes=session_opcodes) as transport:
            client = ZeroDataProbeClient(transport)
            if args.command == "status":
                record = asdict(client.status())
                if args.json:
                    print(json.dumps(record))
                else:
                    for name, value in record.items():
                        print(f"{name}: {value:#010x}" if name == "magic" or name.endswith("_addr")
                              else f"{name}: {value}")
            elif args.command == "set-mode":
                mode, hits = client.set_mode(args.mode)
                print(f"poc_mode={mode} upload_hits={hits}")
            elif args.command == "peek":
                words = client.peek(args.addr, args.words)
                if args.out_bin is not None:
                    args.out_bin.write_bytes(struct.pack(f"<{len(words)}I", *words))
                for offset in range(0, len(words), 4):
                    row = " ".join(f"{word:08X}" for word in words[offset:offset + 4])
                    print(f"0x{args.addr + 4 * offset:08X}: {row}")
            elif args.command == "dump-captured-lut":
                record = client.dump_captured_lut()
                args.out_json.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            else:
                client.push_custom_words(custom_words, activate=args.activate)
                activated = " and activated mode 4" if args.activate else ""
                print(f"wrote {WORD_COUNT} custom words{activated}")
    except (OSError, PTPError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
