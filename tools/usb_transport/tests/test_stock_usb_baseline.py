"""Offline DeviceInfo and response-only USB baseline tests."""

from __future__ import annotations

import json
import struct

import pytest

from tools.usb_transport import stock_usb_baseline as baseline
from tools.usb_transport.ptp_transport import ContainerType, PTPContainer, PTPProtocolError


STANDARD = tuple(range(0x1001, 0x100B))
COMMON_TAIL = (0x1014, 0x1015, 0x1016, 0x101B)
EXPECTED_ARRAYS = {
    "array_a": STANDARD + (0x100C, 0x100D) + COMMON_TAIL,
    "array_b": STANDARD + (0x100B, 0x100F, 0x1010) + COMMON_TAIL + (0x9801, 0x9802, 0x9803, 0x9805),
    "array_c": STANDARD + (0x100B, 0x100F) + COMMON_TAIL + (0x9102, 0x9103, 0x9104),
}


def ptp_string(value: str) -> bytes:
    encoded = value.encode("utf-16le") + b"\0\0"
    return bytes([len(encoded) // 2]) + encoded


def ptp_array(*values: int) -> bytes:
    return struct.pack(f"<I{len(values)}H", len(values), *values)


def device_info(operations: tuple[int, ...]) -> bytes:
    return b"".join((
        struct.pack("<HIH", 100, 6, 100), ptp_string("扩展🧪"), b"\x00\x00",
        ptp_array(*operations), ptp_array(0x4002, 0x4006), ptp_array(0x5001),
        ptp_array(), ptp_array(0x3801), ptp_string("松下"), ptp_string("DC-S1"),
        ptp_string("2.40"), b"\x00",
    ))


class WireMock(baseline.MockStockUSBBackend):
    def __init__(self, payload: bytes, code: int, params: tuple[int, ...]):
        super().__init__(read_fragment_size=7)
        self.payload = payload
        self.code = code
        self.params = params
        self.outgoing = []

    def write_bulk(self, data: bytes, timeout_ms: int) -> None:
        self.outgoing.append(PTPContainer.decode(data))
        super().write_bulk(data, timeout_ms)

    def _handle_operation(self, command: PTPContainer) -> None:
        if command.code == 0x1001:
            self._reply(command, data=self.payload)
        elif command.code == 0x9F01 and self.code != 0x2005:
            self._reply(command, self.code, params=self.params)
        else:
            super()._handle_operation(command)


def run(backend: WireMock) -> dict:
    return baseline.run_baseline(backend, vid=0x04DA, pid=0x2374, mock=True)


@pytest.mark.parametrize("name,expected", EXPECTED_ARRAYS.items())
def test_device_info_and_exact_comparison(name, expected):
    payload = device_info(expected)
    assert baseline.parse_device_info(payload) == baseline.DeviceInfo("松下", "DC-S1", "2.40", expected)
    record = run(WireMock(payload, 0x2005, ()))
    assert [int(code, 16) for code in record["operations_supported"]] == list(expected)
    assert [int(code, 16) for code in record["operations_1xxx"]] == [code for code in expected if code < 0x2000]
    assert [int(code, 16) for code in record["operations_9xxx"]] == [code for code in expected if code >= 0x9000]
    for array, comparison in record["capability_comparison"].items():
        observed = set(expected)
        reference = set(EXPECTED_ARRAYS[array])
        assert comparison["exact_match"] is (array == name)
        assert {int(code, 16) for code in comparison["matched"]} == observed & reference
        assert {int(code, 16) for code in comparison["missing"]} == reference - observed
        assert {int(code, 16) for code in comparison["extra"]} == observed - reference


@pytest.mark.parametrize("code,params,default_reached,resident_active", [
    (0x2005, (), True, False),
    (0x2001, (0x54554C31, 0, 0, 0, 0), False, True),
    (0x2001, (), False, False),
    (0x2001, (0x12345678, 0x54554C31), False, False),
    (0x201D, (0x54554C31,), False, False),
])
def test_response_predicates_and_exact_read_only_wire_sequence(code, params, default_reached, resident_active):
    backend = WireMock(device_info(EXPECTED_ARRAYS["array_a"]), code, params)
    record = run(backend)
    assert record["dispatch_default_reached"] is default_reached
    assert record["resident_probe_active"] is resident_active
    assert int(record["probe_response_code"], 16) == code
    assert record["probe_p0"] == (f"0x{params[0]:08x}" if params else None)
    assert record["session_closed"] is True and backend.closed and backend.session_id is None
    assert record["sent_opcodes"] == [f"0x{frame.code:04x}" for frame in backend.outgoing]
    assert [(frame.kind, frame.code, frame.transaction_id, frame.params) for frame in backend.outgoing] == [
        (ContainerType.COMMAND, 0x1002, 0, (1,)),
        (ContainerType.COMMAND, 0x1001, 1, ()),
        (ContainerType.COMMAND, 0x9F01, 2, ()),
        (ContainerType.COMMAND, 0x1003, 3, ()),
    ]


def test_nonstandard_operation_is_preserved():
    operations = EXPECTED_ARRAYS["array_a"] + (0xA123,)
    record = run(WireMock(device_info(operations), 0x2005, ()))
    assert record["operations_supported"][-1] == "0xa123"
    assert record["capability_comparison"]["array_a"]["extra"] == ["0xa123"]


@pytest.mark.parametrize("payload,field", [
    (b"\0" * 11 + b"\xff" * 4, "OperationsSupported"),
    (b"\0" * 8 + b"\x01\x01\x01", "missing its UTF-16LE NUL"),
    (b"\0" * 8 + b"\x02\x00\xd8\x00\x00", "invalid UTF-16LE"),
    (device_info(())[:-1], "SerialNumber"),
    (device_info(()) + b"\0", "trailing"),
])
def test_malformed_device_info_closes_without_status_query(payload, field):
    backend = WireMock(payload, 0x2005, ())
    with pytest.raises(PTPProtocolError, match=field):
        run(backend)
    assert [frame.code for frame in backend.outgoing] == [0x1002, 0x1001, 0x1003]
    assert backend.closed and backend.session_id is None


def test_mock_cli_defaults_and_summary(capsys):
    assert baseline.main(["--mock"]) == 0
    output = capsys.readouterr().out
    assert "USB 0x04da:0x2374 (mock=True)" in output
    assert "Manufacturer 'Panasonic', Model 'DC-S1', DeviceVersion '2.40'" in output
    assert "dispatch_default_reached=True" in output


def test_mock_cli_report_and_pid_override(tmp_path):
    path = tmp_path / "baseline.json"
    assert baseline.main(["--mock", "--pid", "0x2382", "--out-json", str(path)]) == 0
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["pid"] == "0x2382" and report["mock"] is True
    assert report["capability_comparison"]["array_a"]["exact_match"] is True
    assert report["dispatch_default_reached"] is True and report["session_closed"] is True


def test_rejected_close_does_not_write_success_report(monkeypatch, tmp_path, capsys):
    class RejectClose(WireMock):
        def _reply(self, command, code=0x2001, data=None, *, params=()):
            if command.code == 0x1003:
                code = 0x2002
            super()._reply(command, code, data, params=params)

    backend = RejectClose(device_info(EXPECTED_ARRAYS["array_a"]), 0x2005, ())
    monkeypatch.setattr(baseline, "MockStockUSBBackend", lambda: backend)
    path = tmp_path / "baseline.json"
    assert baseline.main(["--mock", "--out-json", str(path)]) == 1
    assert [frame.code for frame in backend.outgoing] == [0x1002, 0x1001, 0x9F01, 0x1003]
    assert backend.closed and not path.exists()
    assert "0x1003" in capsys.readouterr().err
