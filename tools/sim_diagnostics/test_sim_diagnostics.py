"""Synthetic tests for the three simulation diagnostic CLIs."""

import json
from pathlib import Path
import struct
import subprocess

import pytest

import binary_layout_audit as layout
import mem_access_profiler as profiler
import verify_telemetry_report as telemetry


def test_cache_sync_encodings_and_alignment():
    image = bytearray(63)
    struct.pack_into("<I", image, 0, 0xEE071F3A)
    struct.pack_into("<I", image, 8, 0xEE07BF3E)
    struct.pack_into("<HH", image, 14, 0xEE07, 0x4F3A)
    struct.pack_into("<HH", image, 22, 0xEE07, 0xCF3E)
    struct.pack_into("<I", image, 30, 0xEE072F3A)
    struct.pack_into("<HH", image, 35, 0xEE07, 0x2F3E)
    struct.pack_into("<I", image, 44, 0xEE063F3A)
    struct.pack_into("<HH", image, 50, 0xEE07, 0x5F3B)
    struct.pack_into("<H", image, 60, 0xEE07)

    hits = layout.audit_cache_sync_ops(bytes(image), base_addr=0x8000)
    assert hits == [
        {"offset": 0, "address": 0x8000, "isa": "ARM32", "mnemonic": "DCCMVAC", "rt": 1},
        {"offset": 8, "address": 0x8008, "isa": "ARM32", "mnemonic": "DCCIMVAC", "rt": 11},
        {"offset": 14, "address": 0x800E, "isa": "Thumb-2", "mnemonic": "DCCMVAC", "rt": 4},
        {"offset": 22, "address": 0x8016, "isa": "Thumb-2", "mnemonic": "DCCIMVAC", "rt": 12},
    ]


def test_cache_sync_keeps_overlapping_arm_and_thumb_encodings():
    image = struct.pack("<II", 0xEE071F3A, 0xEE07BF3E)
    hits = layout.audit_cache_sync_ops(image)
    assert [(hit["offset"], hit["isa"], hit["rt"]) for hit in hits] == [
        (0, "ARM32", 1), (2, "Thumb-2", 11), (4, "ARM32", 11),
    ]


def test_protocol_table_stride_eight_and_preview():
    image = bytearray(140)
    for index, opcode in enumerate(range(0x1001, 0x1006)):
        struct.pack_into("<II", image, 6 + 8 * index, 0xABCD0000 | opcode, 0x44332211 + index)
    struct.pack_into("<I", image, 6 + 128, 0xDEADBEEF)

    hits = [hit for hit in layout.index_protocol_tables(bytes(image)) if hit["stride"] == 8]
    assert [(hit["offset"], hit["opcodes"]) for hit in hits] == [
        (6, ["0x1001", "0x1002", "0x1003", "0x1004", "0x1005"]),
    ]
    preview = hits[0]["preview_u32"]
    assert preview[:4] == ["0xabcd1001", "0x44332211", "0xabcd1002", "0x44332212"]
    assert len(preview) == 32
    assert "0xdeadbeef" not in preview


def test_protocol_preview_stops_at_last_full_word():
    image = struct.pack("<HHH", 0x1003, 0x1001, 0x1004) + b"\xff"
    assert layout.index_protocol_tables(image) == [{
        "offset": 0, "stride": 2, "opcodes": ["0x1003", "0x1001", "0x1004"],
        "preview_u32": ["0x10011003"],
    }]
    assert layout.index_protocol_tables(b"\xff" + image) == []


def test_profile_context_and_match_limit():
    image = b"ignored\x00cfg:LUT_3D_SIZE=33\xffafter\x00file.vlt\x00file.VLT\x00" + b"VLOG\0" * 25
    labels = layout.index_profile_labels(image)
    assert labels["LUT_3D_SIZE"] == [{
        "offset": image.index(b"LUT_3D_SIZE"), "context_before": "cfg:", "context_after": "=33",
    }]
    assert labels[".vlt"] == [{
        "offset": image.index(b".vlt"), "context_before": "file", "context_after": "",
    }]
    assert len(labels[".VLT"]) == 1
    assert len(labels["VLOG"]) == 20
    assert labels["Cinelike"] == []


def test_static_audit_cli(tmp_path):
    image = tmp_path / "synthetic.bin"
    output = tmp_path / "layout.json"
    image.write_bytes(struct.pack("<I", 0xEE075F3A))
    assert layout.main(["--image", str(image), "--base-addr", "0x1000", "--out-json", str(output)]) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["base_addr"] == 0x1000
    assert report["image_size"] == 4
    assert report["cache_sync_ops"][0]["address"] == 0x1000


@pytest.mark.parametrize("mode", ["watch", "rwatch", "awatch"])
def test_gdb_script(mode):
    script = profiler.build_gdb_script("127.0.0.1:1234", [0x400, 0x800], mode, 8)
    assert script.splitlines()[:5] == [
        "set pagination off", "set confirm off", "set architecture arm",
        "target remote 127.0.0.1:1234", "set $sim_diag_hits = 0",
    ]
    for address in ("0x400", "0x800"):
        assert f"{mode} *(unsigned int*){address}\ncommands\n  silent\n" in script
        assert f'printf "===SAMPLE_START=== target={address} mode={mode} sample=%d\\n"' in script
    assert script.count("set $sim_diag_hits = $sim_diag_hits + 1") == 2
    assert script.count("info registers pc lr sp cpsr r0 r1 r2 r3\n  x/4i $pc\n  bt 8") == 2
    assert script.count('printf "===SAMPLE_END===\\n"\n  if $sim_diag_hits >= 8\n'
                        "    detach\n    quit\n  end\n  continue\nend") == 2
    assert script.endswith("end\ncontinue\n")


def sample_log(number, pc="0x0800", cpsr="0x60000030", address="0x400"):
    return (
        f"===SAMPLE_START=== target={address} mode=awatch sample={number}\n"
        f"pc             {pc}    <entry>\n"
        "lr             0x1234    4660\n"
        "sp             0x4000    16384\n"
        f"cpsr           {cpsr}    1610612784\n"
        "r0             0x11      17\n"
        "r1             0x22      34\n"
        "r2             0x33      51\n"
        "r3             0x44      68\n"
        f"=> {pc}:    nop\n"
        f"#0  {pc} in entry ()\n#1  0x00001234 in ?? ()\n"
        "===SAMPLE_END===\n"
    )


def test_sample_parsing_and_hotspot_aggregation():
    log = ("Remote debugging using 127.0.0.1:1234\n" + sample_log(1)
           + sample_log(2, "0xA00", "0x60000010", "0x800") + sample_log(3, "0x800")
           + sample_log(4, "0x700") + sample_log(5).split("===SAMPLE_END===")[0])
    samples = profiler.parse_samples(log)
    assert [sample["sample"] for sample in samples] == [1, 2, 3, 4]
    assert [sample["thumb_mode"] for sample in samples] == [True, False, True, True]
    assert samples[1]["target"] == "0x800"
    assert samples[1]["mode"] == "awatch"
    assert samples[0]["registers"] == {
        "pc": "0x800", "lr": "0x1234", "sp": "0x4000", "cpsr": "0x60000030",
        "r0": "0x11", "r1": "0x22", "r2": "0x33", "r3": "0x44",
    }
    assert samples[0]["backtrace"] == ["#0  0x0800 in entry ()", "#1  0x00001234 in ?? ()"]
    summary = profiler.summarize_samples(samples)
    assert summary["hit_count"] == 4
    assert summary["top_pcs"] == [
        {"pc": "0x800", "hits": 2}, {"pc": "0x700", "hits": 1}, {"pc": "0xa00", "hits": 1},
    ]


@pytest.mark.parametrize("timed_out,hit,returncode", [(False, True, 0), (True, True, None),
                                                   (True, False, None), (False, False, 1)])
def test_profiler_cli_preserves_full_log(tmp_path, monkeypatch, timed_out, hit, returncode):
    out_log = tmp_path / "gdb.log"
    out_json = tmp_path / "hotspots.json"
    log = (sample_log(1).encode("ascii") if hit else b"") + b"GDB diagnostic\xff\n"
    script_paths = []

    def fake_run(command, *, stdout, stderr, timeout):
        assert command[:4] == ["synthetic-gdb", "--nx", "--batch", "-x"]
        assert stdout == subprocess.PIPE and stderr == subprocess.STDOUT
        assert timeout == 1.5
        script_path = Path(command[4])
        script_paths.append(script_path)
        assert script_path.parent == profiler.TEMP_DIR
        assert "awatch *(unsigned int*)0x400\n" in script_path.read_text(encoding="ascii")
        if timed_out:
            raise subprocess.TimeoutExpired(command, timeout, output=log)
        return subprocess.CompletedProcess(command, returncode, stdout=log)

    monkeypatch.setattr(profiler.subprocess, "run", fake_run)
    args = ["--gdb", "synthetic-gdb", "--addr", "0x400", "--mode", "awatch", "--timeout", "1.5",
            "--out-log", str(out_log), "--out-json", str(out_json)]
    assert profiler.main(args) == (0 if hit else 2)
    assert len(script_paths) == 1 and not script_paths[0].exists()
    assert out_log.read_bytes() == log
    report = json.loads(out_json.read_text(encoding="utf-8"))
    assert report["timed_out"] is timed_out
    assert report["gdb_returncode"] == returncode
    assert report["hit_count"] == int(hit)


@pytest.fixture
def telemetry_fields():
    return {
        "IMAGE_LOAD_BASE": "0x0000", "LUT_GRID_SIZE": "33", "LUT_PIXEL_FMT": "RGB16",
        "LUT_AXIS_ORDER": "RGB", "LUT_BUFFER_ADDR": "0x8000", "WRITER_HOTSPOT_PC": "0x1000",
        "READER_HOTSPOT_PC": "UNRESOLVED", "CACHE_SYNC_SITE": "0x2000",
        "PROTOCOL_TABLE_OFFSET": "0x3AbC", "BUFFER_SHARING_MODE": "SHARED_PIPELINE",
    }


def report_markdown(fields):
    return "# Synthetic telemetry\n\n" + "\n".join(f"- `{key}`: `{value}`" for key, value in fields.items())


@pytest.mark.parametrize("sharing_mode", ["SHARED_PIPELINE", "RELOAD_VERIFIED"])
def test_telemetry_pass(telemetry_fields, sharing_mode):
    telemetry_fields["BUFFER_SHARING_MODE"] = sharing_mode
    report = telemetry.verify_report(report_markdown(telemetry_fields))
    assert report["status"] == "PASS"
    assert report["fields"] == telemetry_fields


def test_telemetry_partial(telemetry_fields):
    telemetry_fields.update({"WRITER_HOTSPOT_PC": "UNRESOLVED", "BUFFER_SHARING_MODE": "UNRESOLVED"})
    report = telemetry.verify_report(report_markdown(telemetry_fields))
    assert report["status"] == "PARTIAL"
    assert report["unresolved_core_keys"] == ["WRITER_HOTSPOT_PC", "BUFFER_SHARING_MODE"]


def test_telemetry_blocked(telemetry_fields):
    telemetry_fields.pop("LUT_AXIS_ORDER")
    telemetry_fields.update({"CACHE_SYNC_SITE": "0xQ1", "BUFFER_SHARING_MODE": "UNRECOGNIZED",
                             "WRITER_HOTSPOT_PC": "UNRESOLVED"})
    markdown = report_markdown(telemetry_fields) + "\n- `LUT_GRID_SIZE`: `17`\n"
    report = telemetry.verify_report(markdown)
    assert report["status"] == "BLOCKED"
    assert report["missing_keys"] == ["LUT_AXIS_ORDER"]
    assert set(report["invalid_fields"]) == {"CACHE_SYNC_SITE", "BUFFER_SHARING_MODE", "LUT_GRID_SIZE"}


def test_telemetry_cli_exports_json(tmp_path, monkeypatch, telemetry_fields):
    report_path = tmp_path / "telemetry.md"
    report_path.write_text(report_markdown(telemetry_fields), encoding="utf-8")
    assert telemetry.GATE_PATH == Path("/tmp/sim_diag/gate-telemetry.json")
    output = tmp_path / "gate-telemetry.json"
    monkeypatch.setattr(telemetry, "GATE_PATH", output)
    assert telemetry.main(["--report", str(report_path)]) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["report_path"] == str(report_path)

    assert telemetry.main(["--report", str(tmp_path / "missing.md")]) == 2
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["status"] == "BLOCKED"
    assert set(report["missing_keys"]) == telemetry_fields.keys()
    assert report["read_error"]
