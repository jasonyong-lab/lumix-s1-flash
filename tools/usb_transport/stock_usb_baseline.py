"""Read the stock LUMIX S1 DeviceInfo and issue one response-only status query."""

from __future__ import annotations

import argparse
import json
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "tools.usb_transport"

from .lut_wire import LUT_WIRE_MAGIC, PTP_OP_LUT_STATUS
from .ptp_transport import (
    DEFAULT_PID, DEFAULT_VID, PTP_RC_OK, PTP_RC_OPERATION_NOT_SUPPORTED,
    SESSION_OPCODES, MockPTPDeviceBackend, PTPContainer, PTPError, PTPProtocolError,
    PTPResponseError, PTPTransport, PyUSBBackend, TransportBackend,
)

GET_DEVICE_INFO = 0x1001

# Phase 0 task F, postboot5 snapshot VAs in docs/sim-pipeline-telemetry.md.
# Include operation codes only. The trailing zeros in B and C are table sentinels.
ARRAY_A = frozenset({  # 0x1c96280
    0x1001, 0x1002, 0x1003, 0x1004, 0x1005, 0x1006, 0x1007, 0x1008,
    0x1009, 0x100A, 0x100C, 0x100D, 0x1014, 0x1015, 0x1016, 0x101B,
})
ARRAY_B = frozenset({  # 0x1c962ac
    0x1001, 0x1002, 0x1003, 0x1004, 0x1005, 0x1006, 0x1007, 0x1008,
    0x1009, 0x100A, 0x100B, 0x100F, 0x1010, 0x1014, 0x1015, 0x1016,
    0x101B, 0x9801, 0x9802, 0x9803, 0x9805,
})
ARRAY_C = frozenset({  # 0x1c96350
    0x1001, 0x1002, 0x1003, 0x1004, 0x1005, 0x1006, 0x1007, 0x1008,
    0x1009, 0x100A, 0x100B, 0x100F, 0x1014, 0x1015, 0x1016, 0x101B,
    0x9102, 0x9103, 0x9104,
})
REFERENCE_ARRAYS = {"array_a": ARRAY_A, "array_b": ARRAY_B, "array_c": ARRAY_C}


@dataclass(frozen=True)
class DeviceInfo:
    manufacturer: str
    model: str
    device_version: str
    operations_supported: tuple[int, ...]


def parse_device_info(payload: bytes) -> DeviceInfo:
    """Decode the packed ISO 15740 DeviceInfo dataset."""
    offset = 0

    def take(length: int, field: str) -> bytes:
        nonlocal offset
        end = offset + length
        if end > len(payload):
            raise PTPProtocolError(f"truncated DeviceInfo {field} at byte {offset}")
        value = payload[offset:end]
        offset = end
        return value

    def take_string(field: str) -> str:
        units = take(1, field)[0]
        if units == 0:
            return ""
        # The one-byte count includes the terminating UTF-16LE NUL code unit.
        value = take(units * 2, field)
        if not value.endswith(b"\x00\x00"):
            raise PTPProtocolError(f"DeviceInfo {field} is missing its UTF-16LE NUL")
        try:
            return value[:-2].decode("utf-16le")
        except UnicodeDecodeError as exc:
            raise PTPProtocolError(f"invalid UTF-16LE in DeviceInfo {field}") from exc

    def take_array(field: str) -> bytes:
        count, = struct.unpack("<I", take(4, field))
        return take(count * 2, field)

    take(8, "StandardVersion/VendorExtensionID/VendorExtensionVersion")
    take_string("VendorExtensionDesc")
    take(2, "FunctionalMode")
    operation_data = take_array("OperationsSupported")
    operations = tuple(code for (code,) in struct.iter_unpack("<H", operation_data))
    for field in ("EventsSupported", "DevicePropertiesSupported", "CaptureFormats", "ImageFormats"):
        take_array(field)
    manufacturer = take_string("Manufacturer")
    model = take_string("Model")
    version = take_string("DeviceVersion")
    take_string("SerialNumber")
    if offset != len(payload):
        raise PTPProtocolError(f"unexpected trailing DeviceInfo bytes at byte {offset}")
    return DeviceInfo(manufacturer, model, version, operations)


class MockStockUSBBackend(MockPTPDeviceBackend):
    """Return synthetic DeviceInfo and the stock unsupported-operation response."""

    def _handle_operation(self, command: PTPContainer) -> None:
        if command.code == GET_DEVICE_INFO and not command.params:
            operations = struct.pack(f"<I{len(ARRAY_A)}H", len(ARRAY_A), *sorted(ARRAY_A))
            identity = b""
            for value in ("Panasonic", "DC-S1", "2.40"):
                encoded = value.encode("utf-16le") + b"\x00\x00"
                identity += bytes((len(encoded) // 2,)) + encoded
            payload = struct.pack("<HIHBH", 100, 0, 0, 0, 0)
            self._reply(command, data=payload + operations + bytes(16) + identity + b"\x00")
        else:
            self._reply(command, PTP_RC_OPERATION_NOT_SUPPORTED)


def _hex_codes(codes: Iterable[int]) -> list[str]:
    return [f"0x{code:04x}" for code in codes]


def run_baseline(backend: TransportBackend, *, vid: int, pid: int, mock: bool) -> dict:
    with PTPTransport(backend) as transport:
        result = transport.execute(GET_DEVICE_INFO, expect_data=True)
        assert result.data is not None  # Required by expect_data on a successful response.
        info = parse_device_info(result.data)
        try:
            response = transport.execute(PTP_OP_LUT_STATUS).response
            response_code, params = response.code, response.params
        except PTPResponseError as exc:
            response_code, params = exc.response_code, exc.params

    observed = set(info.operations_supported)
    first_param = params[0] if params else None
    return {
        "vid": f"0x{vid:04x}",
        "pid": f"0x{pid:04x}",
        "mock": mock,
        "manufacturer": info.manufacturer,
        "model": info.model,
        "device_version": info.device_version,
        "operations_supported": _hex_codes(info.operations_supported),
        "operations_1xxx": _hex_codes(code for code in sorted(observed) if code >> 12 == 1),
        "operations_9xxx": _hex_codes(code for code in sorted(observed) if code >> 12 == 9),
        "capability_comparison": {
            name: {
                "exact_match": observed == reference,
                "matched": _hex_codes(sorted(observed & reference)),
                "missing": _hex_codes(sorted(reference - observed)),
                "extra": _hex_codes(sorted(observed - reference)),
            }
            for name, reference in REFERENCE_ARRAYS.items()
        },
        "probe_response_code": f"0x{response_code:04x}",
        "probe_p0": None if first_param is None else f"0x{first_param:08x}",
        "dispatch_default_reached": response_code == PTP_RC_OPERATION_NOT_SUPPORTED,
        "resident_probe_active": response_code == PTP_RC_OK and first_param == LUT_WIRE_MAGIC,
        "sent_opcodes": _hex_codes((
            SESSION_OPCODES[0], GET_DEVICE_INFO, PTP_OP_LUT_STATUS, SESSION_OPCODES[1],
        )),
        "session_closed": True,
    }


def _parse_pid(value: str) -> int:
    try:
        pid = int(value, 0)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("PID must be a decimal or 0x-prefixed integer") from exc
    if not 0 <= pid <= 0xFFFF:
        raise argparse.ArgumentTypeError("PID must fit in a uint16")
    return pid


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mock", action="store_true", help="use a synthetic stock PTP responder")
    parser.add_argument("--pid", type=_parse_pid, default=DEFAULT_PID, help="default: 0x2374")
    parser.add_argument("--out-json", type=Path, help="save the completed baseline as JSON")
    args = parser.parse_args(argv)
    try:
        backend = (
            MockStockUSBBackend() if args.mock else
            PyUSBBackend(DEFAULT_VID, args.pid, preserve_usb_settings=True)
        )
        record = run_baseline(backend, vid=DEFAULT_VID, pid=args.pid, mock=args.mock)
        if args.out_json is not None:
            args.out_json.write_text(
                json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
            )
    except (PTPError, OSError) as exc:
        print(f"USB baseline failed: {exc}", file=sys.stderr)
        return 1

    print(f"USB {record['vid']}:{record['pid']} (mock={record['mock']})")
    print(f"Manufacturer {record['manufacturer']!r}, Model {record['model']!r}, "
          f"DeviceVersion {record['device_version']!r}")
    for key in ("operations_supported", "operations_1xxx", "operations_9xxx"):
        print(f"{key}: {' '.join(record[key]) or '(none)'}")
    for name, comparison in record["capability_comparison"].items():
        print(f"{name}: exact_match={comparison['exact_match']}, "
              f"matched={len(comparison['matched'])}, "
              f"missing={', '.join(comparison['missing']) or '(none)'}, "
              f"extra={', '.join(comparison['extra']) or '(none)'}")
    print(f"0x9f01 response={record['probe_response_code']} P0={record['probe_p0']} "
          f"dispatch_default_reached={record['dispatch_default_reached']} "
          f"resident_probe_active={record['resident_probe_active']} "
          f"session_closed={record['session_closed']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
