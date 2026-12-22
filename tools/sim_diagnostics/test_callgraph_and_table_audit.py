"""Synthetic fixtures for the offline byte and disassembly audits."""

from __future__ import annotations

from struct import pack, pack_into

import pytest

from callgraph_and_table_audit import (
    dump_u16_capability_array,
    extract_mmio_and_color_anchors,
    find_callers_and_ptr_refs,
)
from ram_xref_indexer import Window


def test_direct_calls_and_alignment():
    data = bytearray(32)
    pack_into("<HH", data, 0, 0xf000, 0xf806)  # BL 0x1010.
    pack_into("<HH", data, 6, 0xf000, 0xe804)  # BLX with aligned PC.
    pack_into("<HH", data, 12, 0xf000, 0xe801)  # Reserved BLX low bit.
    pack_into("<HH", data, 16, 0xf7ff, 0xfff8)  # Backward BL 0x1004.
    pack_into("<HH", data, 21, 0xf000, 0xf800)  # Unaligned data.
    pack_into("<HH", data, 28, 0xf000, 0xb800)  # B.W, outside BL/BLX mask.
    calls = find_callers_and_ptr_refs(data, 0x1000, [0x1004, 0x1013, 0x1018])["direct_calls"]
    assert [(row["pc"], row["kind"], row["target"], row["matched_entries"]) for row in calls] == [
        ("0x1000", "bl", "0x1010", ["0x1012"]),
        ("0x1006", "blx", "0x1010", ["0x1012"]),
        ("0x1010", "bl", "0x1004", ["0x1004"]),
    ]


@pytest.mark.parametrize(("second", "target"), [(0xd800, 0x801004), (0xf000, 0x401004)])
def test_direct_calls_distinguish_j1_and_j2(second, target):
    calls = find_callers_and_ptr_refs(pack("<HH", 0xf000, second), 0x1000, [target])
    assert calls["direct_calls"][0]["target"] == hex(target)


def test_pointers_and_bounded_neighborhoods():
    words = list(range(17))
    words[0], words[8], words[-1] = 0x12345678, 0x12345679, 0x12345678
    rows = find_callers_and_ptr_refs(pack("<17I", *words), 0x2000, [0x12345678])["pointer_refs"]
    assert [row["offset"] for row in rows] == ["0x0", "0x20", "0x40"]
    assert rows[0]["before"] == rows[-1]["after"] == []
    assert rows[1]["before"] == [hex(word) for word in words[:8]]
    assert rows[1]["after"] == [hex(word) for word in words[9:]]
    assert find_callers_and_ptr_refs(b"\x00" + pack("<I", words[8]), 0x2000, [words[8]])["pointer_refs"] == []
    aligned = find_callers_and_ptr_refs(b"\x00" + pack("<I", words[8]), 0x2003, [words[8]])
    assert aligned["pointer_refs"][0]["address"] == "0x2004"


@pytest.mark.parametrize("sentinel", [0, 0xffff])
def test_capabilities_with_sentinel(sentinel):
    data = pack("<6H", 0xabcd, 0x1001, 0x9102, 0x2001, sentinel, 0x1002)
    result = dump_u16_capability_array(data, 0x1000, 0x1002)
    assert result["opcodes"] == ["0x1001", "0x9102", "0x2001"]
    assert result["count"] == 3 and result["other_count"] == 1
    assert result["0x1xxx"] == {"count": 1, "opcodes": ["0x1001"]}
    assert result["0x9xxx"] == {"count": 1, "opcodes": ["0x9102"]}
    assert result["terminator"] == {"address": "0x1008", "value": f"0x{sentinel:04x}"}


def test_capabilities_bounds():
    data = pack("<H", 0x1001) * 257
    result = dump_u16_capability_array(data, 0, 0)
    assert (result["count"], result["stop_reason"], result["terminator"]) == (256, "limit", None)
    assert dump_u16_capability_array(data, 0, 512)["stop_reason"] == "window_end"
    with pytest.raises(ValueError):
        dump_u16_capability_array(data, 0, 1)
    with pytest.raises(ValueError):
        dump_u16_capability_array(data, 0, 514)


def test_mmio_literal_pool_and_negative_displacement():
    data = pack("<III", 0x40007800, 0x26ce100, 0x40007800)
    disassembly = """\
    1000:  4801       ldr r0, [pc, #4] @ (0x1008)
    1002:  4900       ldr r1, [pc, #0] @ (0x1004)
    100a:  f85f 200c  ldr.w r2, [pc, #-0xc] @ (0x1000)
    1020:  4800       ldr r0, [pc]
    1022:  6800       ldr r0, [r0]
    """
    result = extract_mmio_and_color_anchors(disassembly, [Window("ram", 0x1000, data)])
    assert [row["value"] for row in result["literal_loads"]] == [
        "0x40007800", "0x26ce100", "0x40007800", None,
    ]
    assert result["mmio_candidates"] == ["0x40007800"]


def test_color_adr_literal_and_exclusions():
    code = pack("<HHII", 0xa003, 0x4801, 0, 0x2002) + b"\0" * 4
    rtos = Window("rtos", 0x1000, code + b"cOlOrMaTrIx\0HDMI Gamma\0Vivid\0GammaResolution\0")
    sram = Window("sram", 0x2000, b"% 3D_LUT\0junk\xffYCC Matrix\0")
    linux = Window("linux", 0x80000000, b"PhotoStyle\0")
    result = extract_mmio_and_color_anchors("", [rtos, sram, linux], color_windows=iter([rtos, sram]))
    assert result["excluded_display_strings"] == 2
    matrix, vivid, lut, ycc = result["strings"]
    assert matrix["matches"][0]["keyword"] == "ColorMatrix"
    assert matrix["refs"][0]["insn_addr"] == "0x1000"
    assert matrix["refs"][0]["kind"] == "adr_t16"
    assert vivid["refs"] == []
    assert lut["refs"] == [{"window": "rtos", "insn_addr": "0x1002", "kind": "ldr_literal_t16",
                            "target_addr": "0x2002", "pool_addr": "0x1008"}]
    assert ycc["text"] == "YCC Matrix"
