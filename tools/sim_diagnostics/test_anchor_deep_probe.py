"""Synthetic cases for the offline RAM anchor probe."""

from __future__ import annotations

import json
import struct

import pytest

from anchor_deep_probe import (
    Window,
    dump_anchor_neighborhood,
    expand_protocol_table,
    main,
    scan_movw_movt_and_range_refs,
    scan_nearby_lut_constants,
)


def thumb_mov(immediate, reg, top=False):
    first = (0xf2c0 if top else 0xf240) | (immediate >> 12) | ((immediate & 0x800) >> 1)
    second = ((immediate & 0x700) << 4) | (reg << 8) | (immediate & 0xff)
    return struct.pack("<HH", first, second)


def arm_mov(immediate, reg, top=False):
    opcode = 0xe3400000 if top else 0xe3000000
    return struct.pack("<I", opcode | ((immediate & 0xf000) << 4) | (reg << 12)
                       | (immediate & 0xfff))


def test_table_expands_both_ways_across_one_bad_slot():
    data = bytearray(12 * 11)
    for index, opcode, handler in [(0, 0x1000, 0x1201), (3, 0x9001, 0x1201),
                                   (5, 0x1008, 0x5001), (6, 0xffff, 0x1200),
                                   (7, 0x9002, 0x120f), (9, 0x9009, 0x1210)]:
        struct.pack_into("<III", data, 12 * index, opcode, handler, 0xfedcba98)
    table = expand_protocol_table(Window("table", 0x1000, bytes(data)), 0x103c,
                                  [(0x1200, 0x1210)], [(0x5000, 0x5002)])
    assert (table["table_start"], table["table_end"], table["entry_count"]) == ("0x1024", "0x1060", 4)
    assert table["skipped_slots"] == ["0x1030"]
    assert table["opcode_counts"] == {"0x1xxx": 1, "0x9xxx": 2, "other": 1}
    assert table["entries_0x1xxx"] == [
        {"slot_addr": "0x103c", "opcode": "0x1008", "handler_ptr": "0x5001", "field8_u32": "0xfedcba98"}
    ]
    assert (table["handler_ptr_min"], table["handler_ptr_max"]) == ("0x1200", "0x5001")


def test_table_stops_at_partial_slot_and_caps_vendor_preview():
    data = b"".join(struct.pack("<III", 0x9000 + i, 0x8001, i) for i in range(32)) + b"\xff" * 11
    table = expand_protocol_table(Window("table", 0, data), 0, [(0x8000, 0x8001)])
    assert table["entry_count"] == 32
    assert table["table_end"] == hex(32 * 12)
    assert len(table["first_30_0x9xxx"]) == 30
    assert table["first_30_0x9xxx"][-1]["opcode"] == "0x901d"
    with pytest.raises(ValueError, match="invalid protocol anchor"):
        expand_protocol_table(Window("table", 0, data), 32 * 12, [(0x8000, 0x8001)])


def test_string_boundaries_and_printable_suffix():
    window = Window("ram", 0x900, b"\x00\xfeprefixPhotoStyle\x00ViewAssist\x00")
    photo, view = dump_anchor_neighborhood([window], [0x908, 0x912])
    assert photo["candidate_cstr_addrs"] == ["0x901", "0x902"]
    assert photo["candidates"][1]["text"] == "prefixPhotoStyle"
    assert photo["candidates"][1]["boundary"] == "printable_suffix"
    assert photo["context_bytes_hex"].startswith("fe 70")
    assert view["terminating_nul"] == "0x912"
    assert view["candidate_cstr_addrs"] == []
    view, = dump_anchor_neighborhood([window], [0x914])
    assert view["candidates"][0]["text"] == "ViewAssist"
    assert view["candidate_cstr_addrs"] == ["0x913"]
    assert photo["hex_ascii"][0].startswith("00000900  00 fe 70")


def test_string_radius_includes_boundary_and_marks_truncation():
    data = b"\0" + b"A" * 256 + b"B" * 255 + b"\0"
    window = Window("ram", 0x1000, data)
    complete, truncated = dump_anchor_neighborhood([window], [0x1100, 0x1101])
    assert complete["preceding_nul"] == "0x1000"
    assert complete["terminating_nul"] == "0x1200"
    assert complete["candidate_cstr_addrs"] == ["0x1001"]
    assert truncated["preceding_nul"] is None
    assert truncated["candidates"][0]["boundary"] == "printable_suffix"
    assert truncated["dump_end_exclusive"] == "0x1201"


@pytest.mark.parametrize("encode,kind,alignment", [
    (thumb_mov, "thumb2_movw_movt", 2), (arm_mov, "arm32_movw_movt", 4),
])
@pytest.mark.parametrize("reverse", [False, True])
def test_mov_pair_both_orders_at_32_bytes(encode, kind, alignment, reverse):
    lo, hi = encode(0xabcd, 5), encode(0x9ef0, 5, top=True)
    first, last = (hi, lo) if reverse else (lo, hi)
    base = 0x1000 + alignment
    window = Window("code", base, first + b"\0" * 28 + last)
    assert scan_movw_movt_and_range_refs(window, [(0x9ef0abcd, 0x9ef0abce)]) == [{
        "kind": kind, "ref_addr": hex(base), "value": "0x9ef0abcd", "rd": 5,
        "movw_addr": hex(base + (32 if reverse else 0)),
        "movt_addr": hex(base + (0 if reverse else 32)),
    }]


@pytest.mark.parametrize("encode", [thumb_mov, arm_mov])
def test_mov_pair_excludes_distant_and_different_registers(encode):
    lo = encode(0x0234, 5)
    high = encode(0x1000, 5, top=True)
    mismatch = encode(0x1000, 6, top=True)
    window = Window("code", 0, lo + mismatch + b"\0" * 28 + high)
    assert scan_movw_movt_and_range_refs(window, [(0x10000234, 0x10000235)]) == []


def test_thumb_mov_rejects_invalid_second_halfword():
    data = struct.pack("<HH", 0xf240, 0x8501) + thumb_mov(0x1234, 5, top=True)
    assert scan_movw_movt_and_range_refs(Window("code", 0, data), [(0x12340001, 0x12340002)]) == []


def test_pool_respects_physical_alignment_and_half_open_range():
    data = b"X" + struct.pack("<III", 0x1000, 0x100f, 0x1010) + b"Y" + struct.pack("<I", 0x1001)
    assert scan_movw_movt_and_range_refs(Window("code", 3, data), [(0x1000, 0x1010)]) == [
        {"ref_addr": "0x4", "kind": "word", "value": "0x1000"},
        {"ref_addr": "0x8", "kind": "word", "value": "0x100f"},
    ]


def test_lut_census_literals_movw_modified_and_pair():
    data = (struct.pack("<II", 215622, 4913) + thumb_mov(35937, 1)
            + struct.pack("<HH", 0xf04f, 0x0111) + thumb_mov(0x4a46, 2)
            + thumb_mov(3, 2, top=True) + struct.pack("<H", 29478))
    census = scan_nearby_lut_constants(Window("code", 0x1000, data), 0x1008)
    assert census["matches"]["215622"] == [
        {"kind": "u32", "addr": "0x1000"}, {"kind": "thumb2_movw_movt", "addr": "0x1010"}
    ]
    assert census["matches"]["4913"] == [
        {"kind": "u16", "addr": "0x1004"}, {"kind": "u32", "addr": "0x1004"}
    ]
    assert census["matches"]["35937"] == [{"kind": "thumb2_movw", "addr": "0x1008"}]
    assert census["matches"]["17"] == [{"kind": "thumb2_modified_imm", "addr": "0x100c"}]
    assert census["matches"]["29478"] == [{"kind": "u16", "addr": "0x1018"}]
    assert census["counts"]["33"] == 0


def test_cli_combines_snapshot_prior_addresses_and_code_ranges(tmp_path):
    snapshot = tmp_path / "ram.bin"
    manifest, prior = tmp_path / "windows.json", tmp_path / "prior.json"
    output, summary = tmp_path / "report.json", tmp_path / "summary.md"
    data = bytearray(400)
    struct.pack_into("<III", data, 0, 0x1001, 0x1101, 0)
    struct.pack_into("<II", data, 32, 0x1000, 0x1080)
    data[128:132] = b".VLT"
    data[256:266] = b"PhotoStyle"
    snapshot.write_bytes(data)
    manifest.write_text(json.dumps([{"name": "rtos_low", "base_addr": "0x1000",
                                     "size": len(data), "path": str(snapshot)}]))
    prior.write_text(json.dumps({
        "va_ranges": [{"offset": "0x8000", "pa_start": "0x1000", "pa_end": "0x1200"}],
        "window_counts": {"rtos_low": {"rejected_matches": [
            {"keyword": "PhotoStyle", "addr": "0x1100"}, {"keyword": "other", "addr": "0x1010"}
        ]}},
    }))
    assert main(["--windows", str(manifest), "--prior-report", str(prior),
                 "--protocol-anchor", "0x1000", "--string-anchor", "0x1080",
                 "--code-range", "program:0x1000:0x1190", "--out-json", str(output),
                 "--summary", str(summary)]) == 0
    report = json.loads(output.read_text())
    table = report["protocol_table"]
    assert table["handler_range_checks"]["program"]["in_range"] == 1
    assert table["target_vas"] == ["0x1000", "0x9000"]
    assert table["refs"][0]["ref_addr"] == "0x1020"
    vlt, photo = report["anchor_neighborhoods"]
    assert vlt["refs"][0]["code_windows"] == ["rtos_low", "program"]
    assert photo["candidate_cstr_addrs"] == ["0x1100"]
    assert '".VLT"' in summary.read_text()
    assert "PhotoStyle" in summary.read_text()
