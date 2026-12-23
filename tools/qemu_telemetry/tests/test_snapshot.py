import json
import socket
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from qemu.mc892_usb_host import QMPError
from tools.qemu_telemetry import qmp_snapshot
from tools.qemu_telemetry.qmp_snapshot import capture_snapshots


@pytest.mark.parametrize("failure", [None, "error", "truncated", "wrong_id"])
def test_qmp_snapshot_sequence_and_atomic_publication(tmp_path, monkeypatch, failure):
    monkeypatch.chdir(tmp_path)
    history = []
    output = tmp_path / "output with spaces"
    expected = [bytes((value,)) * 12 for value in (10, 20, 10)]

    def serve(listener):
        with listener.accept()[0] as client, client.makefile("rwb") as handle:
            def send(message):
                handle.write((json.dumps(message) + "\r\n").encode())
                handle.flush()

            send({"QMP": {"version": {}, "capabilities": []}})
            greeting = json.loads(handle.readline())
            assert greeting["execute"] == "qmp_capabilities"
            send({"return": {}, "id": greeting["id"]})
            for index, payload in enumerate(expected):
                request = json.loads(handle.readline())
                assert request["execute"] == "pmemsave"
                args = request["arguments"]
                assert (args["val"], args["size"]) == (0x81000000, 12)
                assert not output.exists()
                path = Path(args["filename"])
                assert path.name == f"state_{'abc'[index]}.bin"
                assert path.is_absolute()
                history.append(("save", path.name))
                send({"event": "DEVICE_DELETED", "data": {}})
                if index == 1 and failure == "error":
                    send({"error": {"desc": "mock monitor rejected request"}, "id": request["id"]})
                    break
                path.write_bytes(payload[:-1] if index == 1 and failure == "truncated" else payload)
                send({"return": {}, "id": request["id"] + (index == 1 and failure == "wrong_id")})
                if index == 1 and failure:
                    break

    def capture():
        return capture_snapshots(
            address_arg, output, address=0x81000000, size=12,
            apply_profile=lambda profile: history.append(("apply", profile)),
            wait_for_steady=lambda profile: history.append(("steady", profile)),
            timeout=3,
        )

    unix = hasattr(socket, "AF_UNIX")
    with socket.socket(socket.AF_UNIX if unix else socket.AF_INET) as listener:
        listener.settimeout(3)
        listener.bind("qmp.sock" if unix else ("127.0.0.1", 0))
        address_arg = "qmp.sock" if unix else f"tcp:127.0.0.1:{listener.getsockname()[1]}"
        listener.listen()
        with ThreadPoolExecutor(max_workers=1) as executor:
            server = executor.submit(serve, listener)
            if not failure:
                paths = capture()
                assert [path.read_bytes() for path in paths] == expected
                with pytest.raises(FileExistsError):
                    capture()
            else:
                errors = {
                    "error": (QMPError, "mock monitor rejected request"),
                    "truncated": (ValueError, "QMP dump size"),
                    "wrong_id": (QMPError, "unexpected QMP reply ID"),
                }
                error_type, message = errors[failure]
                with pytest.raises(error_type, match=message):
                    capture()
                assert not output.exists()
            server.result(timeout=3)
    assert history == [
        ("apply", "A"), ("steady", "A"), ("save", "state_a.bin"),
        ("apply", "B"), ("steady", "B"), ("save", "state_b.bin"),
        ("apply", "A"), ("steady", "A"),
    ] + ([] if failure else [("save", "state_c.bin")])
    assert not list(tmp_path.glob(".qmp-snapshot-*"))


@pytest.mark.parametrize("steady", ["--wait-ready", "--settle-seconds"])
def test_capture_cli_uses_selected_steady_check(monkeypatch, capsys, steady):
    effects = []

    def run(command, *, check, timeout, stdout):
        assert check and timeout == 9
        assert stdout is not None
        effects.append(tuple(command))

    def capture(sock, output, *, address, size, apply_profile, wait_for_steady, timeout):
        assert (str(sock), str(output), address, size, timeout) == ("qmp.sock", "snaps", 0x400, 12, 9)
        apply_profile("A")
        wait_for_steady("A")
        return [output / f"state_{state}.bin" for state in "abc"]

    monkeypatch.setattr(qmp_snapshot.subprocess, "run", run)
    monkeypatch.setattr(qmp_snapshot.time, "sleep", lambda seconds: effects.append(seconds))
    monkeypatch.setattr(qmp_snapshot, "capture_snapshots", capture)
    value = "./ready" if steady == "--wait-ready" else "0.25"
    qmp_snapshot.main([
        "capture", "--socket", "qmp.sock", "--address", "0x400", "--size", "12",
        "--output-dir", "snaps", "--apply-profile", "./switch", steady, value, "--timeout", "9",
    ])
    assert effects == [("./switch", "A"), ("./ready", "A") if steady == "--wait-ready" else 0.25]
    assert json.loads(capsys.readouterr().out) == [f"snaps/state_{state}.bin" for state in "abc"]
