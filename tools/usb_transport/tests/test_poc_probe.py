from __future__ import annotations

import json
import struct
import subprocess
import sys

import pytest

from tools.usb_transport import poc_probe_cli
from tools.usb_transport.lut_wire import (
    LUT_WIRE_MAGIC, PTP_OP_DIAG_MEM, PTP_OP_LUT_STATUS, PTP_OP_LUT_STREAM, UINT32_MAX,
)
from tools.usb_transport.poc_probe_cli import ZeroDataProbeClient
from tools.usb_transport.poc_probe_mock import MockZeroDataProbeBackend
from tools.usb_transport.ptp_transport import (
    PTP_RC_INVALID_PARAMETER, PTP_RC_OK, ContainerType, PTPProtocolError,
    PTPResponseError, PTPTransport,
)


@pytest.fixture
def backend():
    device = MockZeroDataProbeBackend(read_fragment_size=7)
    device.g_state.upload_hits = 17
    device.g_captured_orig_words[:] = range(729)
    device.g_captured_orig_words[1] = (0x2345 << 18) | (42 << 12) | (17 << 6) | 7
    device.g_captured_orig_words[2] = 0x01020304
    device.g_captured_orig_words[-1] = UINT32_MAX
    return device


@pytest.fixture
def mock_cli(monkeypatch, backend):
    monkeypatch.setattr(poc_probe_cli, "MockZeroDataProbeBackend", lambda **kwargs: backend)
    return poc_probe_cli.main


def operation_params(backend, opcode):
    return [command.params for command in backend.command_log if command.code == opcode]


def test_status_and_framing(backend):
    backend.g_state.poc_mode = 2
    with PTPTransport(backend) as transport:
        status = ZeroDataProbeClient(transport).status()
        assert status == poc_probe_cli.ProbeStatus(
            LUT_WIRE_MAGIC, 17, 2, backend.STATE_ADDR, backend.CAPTURED_ADDR,
        )
        result = transport.execute(PTP_OP_LUT_STATUS)
    assert result.data is None
    assert result.response.kind == ContainerType.RESPONSE
    assert result.response.code == PTP_RC_OK
    assert result.response.encode() == struct.pack(
        "<IHHI5I", 32, 3, 0x2001, 2, 0x54554C31, 17, 2,
        backend.STATE_ADDR, backend.CAPTURED_ADDR,
    )
    assert operation_params(backend, PTP_OP_LUT_STATUS) == [(), ()]


def test_status_bad_magic_exits(mock_cli, backend, capsys):
    backend.g_state.magic = 0
    assert mock_cli(["--mock", "status", "--json"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "status magic 0x00000000, expected 0x54554C31" in output.err
    assert backend.closed


def test_mode_switches_and_invalid_mode(backend):
    with PTPTransport(backend) as transport:
        client = ZeroDataProbeClient(transport)
        for mode in range(5):
            assert client.set_mode(mode) == (mode, 17)
            assert backend.g_state.poc_mode == mode
        with pytest.raises(ValueError, match="0..4"):
            client.set_mode(5)
        with pytest.raises(PTPResponseError) as rejected:
            transport.execute(PTP_OP_LUT_STREAM, (5,))
        assert rejected.value.response_code == 0x201D
        assert client.status().poc_mode == 4
    assert operation_params(backend, PTP_OP_LUT_STREAM) == [(mode,) for mode in range(6)]


@pytest.mark.parametrize(("word_count", "offsets"), [
    (1, [0]), (2, [0]), (3, [0]), (4, [0]), (5, [0, 1]), (10, [0, 4, 6]),
    (729, [*range(0, 728, 4), 725]),
])
def test_peek_windows_at_capture_boundary(backend, word_count, offsets):
    start_index = 729 - max(word_count, 4)
    address = backend.CAPTURED_ADDR + 4 * start_index
    with PTPTransport(backend) as transport:
        words = ZeroDataProbeClient(transport).peek(address, word_count)
    assert words == backend.g_captured_orig_words[start_index:start_index + word_count]
    reads = operation_params(backend, PTP_OP_DIAG_MEM)
    assert reads == [(address + 4 * offset, 0, 0) for offset in offsets]
    assert reads[-1][0] + 16 == backend.CAPTURED_ADDR + 2916


def test_peek_state_layout(backend):
    state = backend.g_state
    state.poc_mode = 3
    state.last_slot_mode, state.last_total_words, state.last_orig_word0 = 11, 729, 0x01020304
    state.last_bank_counts = tuple(range(1, 9))
    with PTPTransport(backend) as transport:
        words = ZeroDataProbeClient(transport).peek(backend.STATE_ADDR, 10)
    assert words == [0x54554C31, 3, 17, 11, 729, 0x01020304,
                     0x00020001, 0x00040003, 0x00060005, 0x00080007]


@pytest.mark.parametrize("offset", [-4, 2, 2916 - 12, 2916])
def test_invalid_peek_preserves_device_error(backend, offset):
    address = backend.CAPTURED_ADDR + offset
    with PTPTransport(backend) as transport:
        client = ZeroDataProbeClient(transport)
        with pytest.raises(PTPProtocolError, match="0x201D.*unaligned.*allowlist.*write") as rejected:
            client.peek(address, 4)
        assert isinstance(rejected.value.__cause__, PTPResponseError)
        assert rejected.value.__cause__.response_code == PTP_RC_INVALID_PARAMETER
        assert client.status().upload_hits == 17


@pytest.mark.parametrize("direction", [1, UINT32_MAX])
def test_diagnostic_writes_are_rejected(backend, direction):
    before = backend.g_captured_orig_words.copy()
    with PTPTransport(backend) as transport:
        with pytest.raises(PTPResponseError) as rejected:
            transport.execute(PTP_OP_DIAG_MEM, (backend.CAPTURED_ADDR, direction, 0xFFFFFFFF))
        assert rejected.value.response_code == 0x201D
    assert backend.g_captured_orig_words == before


def test_peek_binary_and_hexdump(mock_cli, backend, tmp_path, capsys):
    output = tmp_path / "read.bin"
    assert mock_cli(["--mock", "peek", "--addr", f"{backend.CAPTURED_ADDR:x}",
                     "--words", "5", "--out-bin", str(output)]) == 0
    assert output.read_bytes() == struct.pack("<5I", *backend.g_captured_orig_words[:5])
    rows = capsys.readouterr().out.splitlines()
    assert rows[0].startswith(f"0x{backend.CAPTURED_ADDR:08X}: 00000000 ")
    assert rows[1] == f"0x{backend.CAPTURED_ADDR + 16:08X}: 00000004"


def test_dump_captured_json(mock_cli, backend, tmp_path):
    backend.g_state.poc_mode = 3
    output = tmp_path / "captured.json"
    assert mock_cli(["--mock", "dump-captured-lut", "--out-json", str(output)]) == 0
    record = json.loads(output.read_text())
    assert record["magic"] == 0x54554C31
    assert record["upload_hits"] == 17 and record["poc_mode"] == 3
    assert record["captured_lut_addr"] == backend.CAPTURED_ADDR
    assert record["state_addr"] == backend.STATE_ADDR
    assert record["word_count"] == 729 and record["nonzero_word_count"] == 728
    assert record["words_u32"] == backend.g_captured_orig_words
    assert len(record["unpacked"]) == 729
    assert record["unpacked"][1] == {"c0": 7, "c1": 17, "c2": 42, "hi14": 0x2345}
    assert record["unpacked"][-1] == {"c0": 63, "c1": 63, "c2": 63, "hi14": 0x3FFF}
    assert record["channel_stats"] == {f"c{i}": {"min": 0, "max": 63} for i in range(3)}
    reads = operation_params(backend, PTP_OP_DIAG_MEM)
    assert len(reads) == 183 and reads[-1] == (backend.CAPTURED_ADDR + 725 * 4, 0, 0)


@pytest.mark.parametrize("activate", [False, True])
def test_push_custom_words(mock_cli, backend, tmp_path, activate):
    backend.g_state.poc_mode = 2
    words = backend.g_captured_orig_words.copy()
    path = tmp_path / "custom.json"
    path.write_text(json.dumps(words if activate else {"words_u32": words}))
    args = ["--mock", "push-custom-words", "--in-json", str(path)]
    if activate:
        args.append("--activate")
    assert mock_cli(args) == 0
    assert backend.g_custom_lut_words == words
    assert backend.g_state.poc_mode == (4 if activate else 2)
    expected = [(0x100, index, word) for index, word in enumerate(words)]
    if activate:
        expected.append((4,))
    assert operation_params(backend, PTP_OP_LUT_STREAM) == expected


@pytest.mark.parametrize("document", [[0] * 728, [0] * 730, {}, [0] * 728 + [True],
                                     [0] * 728 + [-1], [0] * 728 + [UINT32_MAX + 1]])
def test_invalid_custom_input_sends_nothing(mock_cli, backend, tmp_path, capsys, document):
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(document))
    assert mock_cli(["--mock", "push-custom-words", "--in-json", str(path), "--activate"]) == 1
    assert "error: " in capsys.readouterr().err
    assert backend.command_log == []


def test_missing_status_parameters(backend, monkeypatch):
    reply = backend._reply

    def truncated_status(command, *args, **kwargs):
        if command.code == PTP_OP_LUT_STATUS:
            kwargs["params"] = kwargs["params"][:-1]
        reply(command, *args, **kwargs)

    monkeypatch.setattr(backend, "_reply", truncated_status)
    with PTPTransport(backend) as transport:
        with pytest.raises(PTPProtocolError, match="expected 5"):
            ZeroDataProbeClient(transport).status()


@pytest.mark.parametrize("mode_command", [False, True])
def test_bad_echo_stops_operation(backend, monkeypatch, mode_command):
    reply = backend._reply

    def bad_echo(command, *args, **kwargs):
        if command.code == PTP_OP_LUT_STREAM:
            index_or_mode, value = kwargs["params"]
            kwargs["params"] = (index_or_mode + 1, value)
        reply(command, *args, **kwargs)

    monkeypatch.setattr(backend, "_reply", bad_echo)
    with PTPTransport(backend) as transport:
        client = ZeroDataProbeClient(transport)
        if mode_command:
            with pytest.raises(PTPProtocolError, match="mode echo"):
                client.set_mode(2)
        else:
            with pytest.raises(PTPProtocolError, match="custom word echo"):
                client.push_custom_words([1] * 729, activate=True)
            assert operation_params(backend, PTP_OP_LUT_STREAM) == [(0x100, 0, 1)]
            assert backend.g_state.poc_mode == 0


def test_cli_usb_ids(monkeypatch, backend, capsys):
    ids = []

    def open_backend(vid, pid):
        ids.append((vid, pid))
        return backend

    monkeypatch.setattr(poc_probe_cli, "PyUSBBackend", open_backend)
    assert poc_probe_cli.main(["--vid", "0x1234", "--pid", "0x5678", "status"]) == 0
    assert ids == [(0x1234, 0x5678)]
    assert "magic: 0x54554c31" in capsys.readouterr().out


def test_cli_entry_point_all_commands(tmp_path):
    def run(*args, legacy=False):
        opcodes = ["--legacy-session-opcodes"] if legacy else []
        result = subprocess.run(
            [sys.executable, "-B", poc_probe_cli.__file__, "--mock", *opcodes, *args],
            capture_output=True, text=True, check=True, timeout=10,
        )
        assert result.stderr == ""
        return result.stdout

    status = json.loads(run("status", "--json", legacy=True))
    assert status["magic"] == 0x54554C31
    assert "poc_mode=3" in run("set-mode", "3")
    raw = tmp_path / "peek.bin"
    run("peek", "--addr", hex(status["captured_lut_addr"]), "--words", "10", "--out-bin", str(raw))
    assert raw.read_bytes() == bytes(40)
    captured = tmp_path / "capture.json"
    run("dump-captured-lut", "--out-json", str(captured))
    assert json.loads(captured.read_text())["words_u32"] == [0] * 729
    assert run("push-custom-words", "--in-json", str(captured)).strip() == "wrote 729 custom words"
    assert "activated mode 4" in run("push-custom-words", "--in-json", str(captured), "--activate")
