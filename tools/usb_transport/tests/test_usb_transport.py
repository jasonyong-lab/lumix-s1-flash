import json
import struct
import subprocess
import sys
from dataclasses import replace
from zlib import crc32

import pytest

from tools.usb_transport import lut_live_cli
from tools.usb_transport.lut_client import LUTClient, LUTVerificationError
from tools.usb_transport.lut_wire import (
    DIAG_READ, DIAG_WRITE, LUT_FLAG_BYPASS, LUT_FLAG_COMMIT_NOW, LUT_FLAG_ENABLE,
    LUT_WIRE_MAGIC, PTP_OP_DIAG_MEM, PTP_OP_LUT_STATUS, PTP_OP_LUT_STREAM,
    UINT32_MAX, LUTStatus, LUTWireError,
)
from tools.usb_transport.ptp_transport import (
    LEGACY_SESSION_OPCODES, PTP_RC_GENERAL_ERROR, PTP_RC_INVALID_PARAMETER,
    PTP_RC_OK, SESSION_OPCODES, ContainerType, MockPTPDeviceBackend,
    PTPContainer, PTPProtocolError, PTPResponseError, PTPTimeoutError,
    PTPTransport,
)


@pytest.fixture
def binlut():
    body = bytes(range(256)) * 115 + bytes(38)
    assert len(body) == 17 ** 3 * 6
    header = bytes.fromhex("31 4c 55 54 01 00 11 02")
    return header + struct.pack("<III12s", len(body), crc32(body), 0, bytes(12)) + body


def test_container_known_bytes():
    command = PTPContainer(ContainerType.COMMAND, 0x1001, 0, b"\x2a\x00\x00\x00")
    expected = bytes.fromhex("10 00 00 00 01 00 01 10 00 00 00 00 2a 00 00 00")
    assert command.encode() == expected
    assert PTPContainer.decode(expected) == command
    assert PTPContainer.decode(expected).params == (42,)


@pytest.mark.parametrize("frame", [
    bytes(11),
    struct.pack("<IHHI", 11, 2, 0x9F01, 0),
    struct.pack("<IHHI", 100, 2, 0x9F01, 0),
    struct.pack("<IHHI", 12, 4, 0x9F01, 0),
    struct.pack("<IHHI", 13, 1, 0x9F01, 0) + b"x",
    struct.pack("<IHHI", 36, 3, 0x2001, 0) + bytes(24),
])
def test_malformed_containers(frame):
    with pytest.raises(PTPProtocolError):
        PTPContainer.decode(frame)


@pytest.mark.parametrize("opcodes", [SESSION_OPCODES, LEGACY_SESSION_OPCODES])
def test_session_ids_and_command_sequence(opcodes):
    backend = MockPTPDeviceBackend(session_opcodes=opcodes)
    transport = PTPTransport(backend, session_opcodes=opcodes)
    with pytest.raises(PTPProtocolError, match="open a"):
        transport.execute(PTP_OP_LUT_STATUS, expect_data=True)
    transport.open_session(42)
    with pytest.raises(PTPProtocolError, match="already open"):
        transport.open_session()
    assert backend.session_id == transport.session_id == 42
    client = LUTClient(transport)
    client.status()
    client.status()
    transport.close_session()
    transport.open_session(71)
    client.status()
    transport.close()
    transport.close()

    open_code, close_code = opcodes
    assert [(c.code, c.transaction_id, c.params) for c in backend.command_log] == [
        (open_code, 0, (42,)), (0x9F01, 1, ()), (0x9F01, 2, ()), (close_code, 3, ()),
        (open_code, 0, (71,)), (0x9F01, 1, ()), (close_code, 2, ()),
    ]
    assert backend.closed and backend.session_id is None and transport.session_id is None


@pytest.mark.parametrize("fragment_size", [1, 7, 12, 23, 64, 16_384])
def test_status_with_fragmented_and_coalesced_reads(fragment_size):
    backend = MockPTPDeviceBackend(read_fragment_size=fragment_size)
    backend.status = replace(
        backend.status, active_profile_id=7, active_lut_crc=0xDEADBEEF, commit_counter=9,
        reload_counter=5, strength_permille=731, state_flags=1,
        target_buf_addr=0x1234ABCD, reserved=bytes(range(36)),
    )
    with PTPTransport(backend) as transport:
        assert LUTClient(transport).status() == backend.status
    assert backend.status.encode() == bytes.fromhex(
        "31 4c 55 54 07 00 00 00 ef be ad de 09 00 00 00 05 00 00 00 "
        "db 02 01 00 cd ab 34 12"
    ) + bytes(range(36))


@pytest.mark.parametrize("data", [
    bytes(63), bytes(65), bytes(64),
    struct.pack("<I", LUT_WIRE_MAGIC) + bytes(16) + struct.pack("<H", 1001) + bytes(42),
])
def test_invalid_status(data):
    with pytest.raises(LUTWireError):
        LUTStatus.decode(data)


def test_push_with_fragmented_data_out_and_bypass(binlut):
    class FragmentedMock(MockPTPDeviceBackend):
        def write_bulk(self, data, timeout_ms):
            for offset in range(0, len(data), 481):
                super().write_bulk(data[offset:offset + 481], timeout_ms)

        def _finish_data_out(self, command, payload):
            assert payload == (b"" if command.params[2] & LUT_FLAG_BYPASS else binlut)
            super()._finish_data_out(command, payload)

    backend = FragmentedMock(read_fragment_size=11)
    with PTPTransport(backend) as transport:
        client = LUTClient(transport)
        status = client.push(binlut, profile_mask=0x80000001, strength_permille=555)
        assert status.active_lut_crc == crc32(binlut[32:])
        assert status.commit_counter == 1
        assert status.strength_permille == 555
        status = client.bypass(profile_mask=0x80000001)
        assert status.active_lut_crc == crc32(binlut[32:])
        assert status.state_flags == LUT_FLAG_BYPASS
        assert status.commit_counter == 2
    assert [c.params for c in backend.command_log if c.code == 0x9F02] == [
        (0x80000001, 555, LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW),
        (0x80000001, 0, LUT_FLAG_BYPASS | LUT_FLAG_COMMIT_NOW),
    ]


def test_local_crc_validation_and_device_crc_response(binlut):
    invalid = binlut[:-1] + b"\xff"
    backend = MockPTPDeviceBackend()
    with PTPTransport(backend) as transport:
        client = LUTClient(transport)
        with pytest.raises(LUTWireError, match="CRC mismatch"):
            client.push(invalid)
        assert len(backend.command_log) == 1
        with pytest.raises(PTPResponseError) as error:
            transport.execute(PTP_OP_LUT_STREAM, (1, 1000, 3), data_out=invalid)
        assert error.value.response_code == PTP_RC_GENERAL_ERROR
        assert error.value.opcode == PTP_OP_LUT_STREAM
        assert error.value.transaction_id == 1
        assert client.status().commit_counter == 0
        assert client.status().active_lut_crc == 0
        assert client.push(binlut).commit_counter == 1


@pytest.mark.parametrize("kwargs", [
    {"strength_permille": -1}, {"strength_permille": 1001}, {"profile_mask": -1},
    {"profile_mask": 1 << 32}, {"flags": LUT_FLAG_ENABLE},
    {"flags": LUT_FLAG_COMMIT_NOW | LUT_FLAG_BYPASS}, {"flags": 0x82},
])
def test_invalid_stream_params_are_rejected_locally(binlut, kwargs):
    backend = MockPTPDeviceBackend()
    with PTPTransport(backend) as transport:
        with pytest.raises(ValueError):
            LUTClient(transport).push(binlut, **kwargs)
        assert len(backend.command_log) == 1


@pytest.mark.parametrize(("change", "message"), [
    ({"active_lut_crc": 0xABCDEF}, "active LUT CRC"),
    ({"commit_counter": 17}, "counter did not advance"),
    ({"commit_counter": 16}, "counter did not advance"),
])
def test_readback_mismatch_is_an_error(binlut, change, message):
    class InconsistentMock(MockPTPDeviceBackend):
        def _finish_data_out(self, command, data):
            super()._finish_data_out(command, data)
            self.status = replace(self.status, **change)

    backend = InconsistentMock()
    backend.status = replace(backend.status, commit_counter=17)
    with PTPTransport(backend) as transport:
        with pytest.raises(LUTVerificationError, match=message):
            LUTClient(transport).push(binlut)


def test_commit_counter_wrap(binlut):
    backend = MockPTPDeviceBackend()
    backend.status = replace(backend.status, commit_counter=UINT32_MAX)
    with PTPTransport(backend) as transport:
        assert LUTClient(transport).push(binlut).commit_counter == 0


def test_bulk_read_retries_mid_frame_and_skips_usb_zlp():
    class IntermittentMock(MockPTPDeviceBackend):
        started = False
        read_count = 0

        def read_bulk(self, size, timeout_ms):
            if self.started:
                self.read_count += 1
                if self.read_count == 1:
                    return b""
                if self.read_count in (3, 4):
                    raise PTPTimeoutError("fragment delay")
            return super().read_bulk(size, timeout_ms)

    backend = IntermittentMock(read_fragment_size=7)
    backend.read_timeouts = 2
    with PTPTransport(backend, read_retries=2) as transport:
        backend.started = True
        assert LUTClient(transport).status().magic == LUT_WIRE_MAGIC
    assert [cmd.code for cmd in backend.command_log] == [0x1002, 0x9F01, 0x1003]


def test_lost_commit_response_never_replays_push(binlut):
    class LostResponseMock(MockPTPDeviceBackend):
        def _finish_data_out(self, command, data):
            super()._finish_data_out(command, data)
            self.read_timeouts = 3

    backend = LostResponseMock()
    with PTPTransport(backend, read_retries=2) as transport:
        client = LUTClient(transport)
        with pytest.raises(PTPTimeoutError):
            client.push(binlut)
        with pytest.raises(PTPProtocolError, match="reconnect"):
            client.status()
    assert backend.status.commit_counter == 1
    assert [cmd.code for cmd in backend.command_log] == [0x1002, 0x9F01, 0x9F02]
    assert backend.closed


def test_write_timeout_is_not_retried():
    class WriteTimeoutMock(MockPTPDeviceBackend):
        def write_bulk(self, data, timeout_ms):
            super().write_bulk(data, timeout_ms)
            raise PTPTimeoutError("ambiguous write")

    backend = WriteTimeoutMock()
    with pytest.raises(PTPTimeoutError), PTPTransport(backend):
        pytest.fail("open should fail")
    assert len(backend.command_log) == 1
    assert backend.closed


@pytest.mark.parametrize("fault", ["missing-data", "wrong-data-tid", "wrong-data-opcode", "wrong-response-tid"])
def test_bad_reply_rejected(fault):
    class BadReplyMock(MockPTPDeviceBackend):
        def _reply(self, command, code=PTP_RC_OK, data=None):
            if command.code != PTP_OP_LUT_STATUS:
                super()._reply(command, code, data)
                return
            if fault != "missing-data":
                opcode = command.code + (fault == "wrong-data-opcode")
                tid = command.transaction_id + (fault == "wrong-data-tid")
                self._outgoing.extend(PTPContainer(ContainerType.DATA, opcode, tid, data).encode())
            tid = command.transaction_id + (fault == "wrong-response-tid")
            self._outgoing.extend(PTPContainer(ContainerType.RESPONSE, code, tid).encode())

    with PTPTransport(BadReplyMock()) as transport:
        with pytest.raises(PTPProtocolError):
            LUTClient(transport).status()


def test_response_error_preserves_vendor_code_and_params(binlut):
    class DeviceCRCRejectMock(MockPTPDeviceBackend):
        def _finish_data_out(self, command, data):
            self._outgoing.extend(
                PTPContainer(
                    ContainerType.RESPONSE, 0xA123, command.transaction_id,
                    struct.pack("<II", 0xDEADBEEF, 0xBADF00D),
                ).encode()
            )

    backend = DeviceCRCRejectMock()
    with PTPTransport(backend) as transport:
        with pytest.raises(PTPResponseError, match="0xa123") as error:
            LUTClient(transport).push(binlut)
        assert error.value.params == (0xDEADBEEF, 0xBADF00D)
        assert backend.status.commit_counter == 0
    assert [cmd.code for cmd in backend.command_log] == [0x1002, 0x9F01, 0x9F02, 0x1003]


def test_diag_read_write_across_pages():
    backend = MockPTPDeviceBackend(diag_base=0x10000, read_fragment_size=199)
    address = 0x10FF0
    data = bytes(range(251)) * 39
    with PTPTransport(backend) as transport:
        client = LUTClient(transport)
        client.diag_write(address, data)
        assert client.diag_read(address, len(data)) == data
        assert client.diag_read(address, 0) == b""
        client.diag_write(address, b"")
    expected = [(address, 16), (0x11000, 4096), (0x12000, 4096), (0x13000, len(data) - 8208)]
    assert [c.params for c in backend.command_log if c.code == PTP_OP_DIAG_MEM] == [
        (addr, size, direction) for direction in (DIAG_WRITE, DIAG_READ) for addr, size in expected
    ]


def test_diag_bounds_and_device_denial():
    backend = MockPTPDeviceBackend(diag_base=0xFFFFF000, diag_size=4096)
    with PTPTransport(backend) as transport:
        client = LUTClient(transport)
        client.diag_write(UINT32_MAX, b"\x99")
        assert client.diag_read(UINT32_MAX, 1) == b"\x99"
        with pytest.raises(ValueError, match="uint32"):
            client.diag_write(UINT32_MAX, b"AB")
        with pytest.raises(ValueError, match="uint32"):
            client.diag_read(-1, 1)
        with pytest.raises(PTPResponseError) as error:
            client.diag_read(0x1000, 1)
        assert error.value.response_code == PTP_RC_INVALID_PARAMETER
        assert client.diag_read(UINT32_MAX, 1) == b"\x99"


def test_short_diag_payload():
    class ShortDiagMock(MockPTPDeviceBackend):
        def _reply(self, command, code=PTP_RC_OK, data=None):
            if command.code == PTP_OP_DIAG_MEM and data is not None:
                data = data[:-1]
            super()._reply(command, code, data)

    with PTPTransport(ShortDiagMock()) as transport:
        with pytest.raises(LUTWireError, match="0x00001000 returned 9/10"):
            LUTClient(transport).diag_read(0x1000, 10)


def test_latency_distribution():
    elapsed_ms = [20, 1, 100, 7, 2] + [3] * 15
    timestamps = iter(value for ms in elapsed_ms for value in (0, ms * 1_000_000))
    calls = []
    result = lut_live_cli.measure_latency(lambda: calls.append(None), 20, clock_ns=lambda: next(timestamps))
    assert len(calls) == result.samples == 20
    assert (result.min_ms, result.median_ms, result.p95_ms, result.max_ms) == (1, 3, 20, 100)
    assert result.mean_ms == pytest.approx(sum(elapsed_ms) / 20)
    assert not result.passed


@pytest.mark.parametrize(("duration_ns", "passed"), [
    (99_999_999, True), (100_000_000, False), (100_000_001, False),
])
def test_latency_strict_100_ms_gate(duration_ns, passed):
    ticks = iter((0, duration_ns))
    assert lut_live_cli.measure_latency(lambda: None, 1, clock_ns=lambda: next(ticks)).passed is passed


def test_cli_commands(tmp_path, capsys, binlut):
    path = tmp_path / "sample.binlut"
    path.write_bytes(binlut)

    assert lut_live_cli.main(["--mock", "status"]) == 0
    assert json.loads(capsys.readouterr().out)["commit_counter"] == 0
    assert lut_live_cli.main(["--mock", "--legacy-session-opcodes", "status"]) == 0
    assert json.loads(capsys.readouterr().out)["commit_counter"] == 0
    assert lut_live_cli.main(["--mock", "push", str(path), "--strength-permille", "0"]) == 0
    assert json.loads(capsys.readouterr().out)["active_lut_crc"] == crc32(binlut[32:])
    assert lut_live_cli.main(["--mock", "bypass"]) == 0
    assert json.loads(capsys.readouterr().out)["state_flags"] == LUT_FLAG_BYPASS

    output = tmp_path / "dump.bin"
    assert lut_live_cli.main(["--mock", "diag-dump", "0xff0", "4112", "-o", str(output)]) == 0
    assert output.read_bytes() == bytes(4112)


def test_cli_script_entry_point():
    result = subprocess.run(
        [sys.executable, "-B", lut_live_cli.__file__, "--mock", "status"],
        capture_output=True, text=True, check=True, timeout=10,
    )
    assert json.loads(result.stdout)["magic"] == LUT_WIRE_MAGIC


@pytest.mark.parametrize("upload", [False, True])
def test_cli_benchmark_modes(tmp_path, capsys, monkeypatch, binlut, upload):
    path = tmp_path / "sample.binlut"
    path.write_bytes(binlut)
    ticks = iter((0, 10_000_000, 20_000_000, 119_000_000))
    measure = lut_live_cli.measure_latency
    monkeypatch.setattr(lut_live_cli, "measure_latency",
                        lambda operation, count: measure(operation, count, clock_ns=lambda: next(ticks)))
    args = ["--mock", "benchmark", "--iterations", "2"]
    if upload:
        args.append(str(path))
    assert lut_live_cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["operation"] == ("lut_push_with_verification" if upload else "status")
    assert result["samples"] == 2 and result["max_ms"] == 99 and result["passed"]
    assert result["backend"] == "mock"


def test_cli_latency_failure_exit_and_usb_id_overrides(capsys, monkeypatch):
    ids = []

    def backend(vid, pid):
        ids.append((vid, pid))
        return MockPTPDeviceBackend()

    ticks = iter((0, 100_000_000))
    measure = lut_live_cli.measure_latency
    monkeypatch.setattr(lut_live_cli, "PyUSBBackend", backend)
    monkeypatch.setattr(lut_live_cli, "measure_latency",
                        lambda operation, count: measure(operation, count, clock_ns=lambda: next(ticks)))
    assert lut_live_cli.main(["status"]) == 0
    capsys.readouterr()
    assert lut_live_cli.main([
        "--vid", "0x1234", "--pid", "0x5678", "benchmark", "--iterations", "1",
    ]) == 2
    assert not json.loads(capsys.readouterr().out)["passed"]
    assert ids == [(0x04DA, 0x2374), (0x1234, 0x5678)]
