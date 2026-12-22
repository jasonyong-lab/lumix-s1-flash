from __future__ import annotations

from struct import pack, pack_into

import pytest

import pc_rel_tracer as tracer
from ram_xref_indexer import Window


@pytest.mark.parametrize(
    "halfwords, offset, kind, target, pool",
    [
        ((0xa002,), 2, "adr_t16", 0x200c, None),
        ((0xf60f, 0x3204), 0, "adr_add_t32", 0x2b08, None),
        ((0xf6af, 0x7e44), 2, "adr_sub_t32", 0x10c0, None),
        ((0x4a04,), 2, "ldr_literal_t16", 0x4501, 0x2014),
        ((0xf8df, 0x300b), 0, "ldr_literal_t32", 0x4501, 0x200f),
        ((0xf85f, 0x200c), 16, "ldr_literal_t32", 0x4501, 0x2008),
    ],
)
def test_thumb_pcrel_encodings(halfwords, offset, kind, target, pool):
    data = bytearray(32)
    pack_into("<" + "H" * len(halfwords), data, offset, *halfwords)
    expected = {"insn_addr": 0x2000 + offset, "kind": kind, "target_addr": target}
    if pool is not None:
        pack_into("<I", data, pool - 0x2000, target)
        expected["pool_addr"] = pool
    assert tracer.scan_thumb_pcrel_refs(data, 0x2000, [target]) == [expected]


def test_scan_halfword_alignment_overlap_and_exclusive_targets():
    # The second halfword of the first instruction is independently a T16 ADR candidate.
    data = pack("<5H", 0xf8df, 0xa000, 0xa000, 0x00a0, 0xf85f)
    assert tracer.scan_thumb_pcrel_refs(data, 0x1000, [(0x1004, 0x1008)]) == [
        {"insn_addr": 0x1002, "kind": "adr_t16", "target_addr": 0x1004},
    ]
    assert [row["insn_addr"] for row in tracer.scan_thumb_pcrel_refs(
        data, 0x1000, [(0x1005, 0x1007), (0x1004, 0x1006), 0x1008],
    )] == [0x1002, 0x1004]
    assert tracer.scan_thumb_pcrel_refs(b"\x00\x00\xa0", 0x1001, [0x1004])[0]["insn_addr"] == 0x1002


def test_reject_invalid_adr_and_unavailable_literal():
    data = pack("<4H", 0xf20f, 0x8002, 0x48ff, 0xf85f)
    assert tracer.scan_thumb_pcrel_refs(data, 0, [6, 0]) == []
    with pytest.raises(ValueError, match="range"):
        tracer.scan_thumb_pcrel_refs(data, 0, [(8, 8)])


def test_literal_pool_can_be_in_another_window():
    refs = tracer.scan_thumb_pcrel_refs(
        pack("<H", 0x4802), 0x1000, {0x8120},
        literal_windows=[Window("pool", 0x100c, pack("<I", 0x8120))],
    )
    assert refs == [{"insn_addr": 0x1000, "kind": "ldr_literal_t16",
                     "target_addr": 0x8120, "pool_addr": 0x100c}]


def test_table_counts_raw_slots_and_runs():
    data = b"".join(pack("<H2xII", opcode, 0x8001, index)
                    for index, opcode in enumerate((0x1001, 0x1002, 0x0053, 0x1005, 0xffff)))
    audit = tracer.dump_protocol_table_sample(data, 0x1000, 0x1000, 0x103c, 0x100c)
    assert audit["slot_count"] == 5
    assert len(audit["opcode_high_nibble"]) == 16
    assert audit["opcode_high_nibble"]["0x0xxx"] == 1
    assert audit["opcode_high_nibble"]["0x1xxx"] == 3
    assert audit["opcode_high_nibble"]["0xFxxx"] == 1
    assert audit["increasing_run_length_counts"] == {1: 3, 2: 1}
    assert audit["longest_run_length"] == 2
    assert audit["samples"]["0x100c"][1] == {
        "index": 1, "slot_addr": "0x1018", "opcode_hex": "0x0053",
        "handler_ptr_hex": "0x00008001", "field8_hex": "0x00000002",
    }
    with pytest.raises(ValueError, match="aligned"):
        tracer.dump_protocol_table_sample(data, 0x1000, 0x1000, 0x103c, 0x1002)


def test_objdump_function_slice_resolves_calls_and_ascii(tmp_path):
    data = (pack("<8H", 0xb510, 0xa003, 0xf000, 0xf804, 0x4798, 0xbd10, 0xbf00, 0xbf00)
            + b"VLT\x00")
    summary = tracer.slice_thumb_function(data, 0x1000, 0x1002, tmp_path)
    assert summary["entry_candidate"] == "0x1000"
    assert summary["exit_candidate"] == "0x100a"
    assert summary["anchor_decoded"]
    assert summary["direct_calls"] == [{"insn_addr": "0x1004", "kind": "bl", "target_addr": "0x1010"}]
    assert summary["pcrel_refs"] == [{
        "insn_addr": "0x1002", "kind": "adr_t16", "target_addr": "0x1010",
        "pool_addr": None, "ascii": "VLT",
    }]
    assert "100a:" in summary["slice_disassembly"]
    assert "100c:" not in summary["slice_disassembly"]


def test_objdump_wide_restore_and_direct_blx(tmp_path):
    data = pack("<9H", 0xe92d, 0x4100, 0xf000, 0xe804, 0xe8bd, 0x8100, 0xbf00, 0xbf00, 0xbf00)
    summary = tracer.slice_thumb_function(data, 0x1000, 0x1004, tmp_path)
    assert summary["entry_candidate"] == "0x1000"
    assert summary["exit_candidate"] == "0x1008"
    assert summary["direct_calls"] == [{"insn_addr": "0x1004", "kind": "blx", "target_addr": "0x1010"}]


def test_leaf_and_missing_function_boundaries(tmp_path):
    data = pack("<4H", 0xb508, 0xbd08, 0xbf00, 0x4770)
    summary = tracer.slice_thumb_function(data, 0x1000, 0x1004, tmp_path)
    assert summary["exit_candidate"] == "0x1006"
    truncated = tracer.slice_thumb_function(pack("<H", 0xbf00), 0x3000, 0x3000, tmp_path)
    assert truncated["entry_candidate"] is None
    assert truncated["exit_candidate"] is None
    with pytest.raises(ValueError, match="anchor"):
        tracer.slice_thumb_function(data, 0x1000, 0x1001, tmp_path)


def test_single_register_prologue_and_epilogue(tmp_path):
    data = pack("<3H", 0xb500, 0xbf00, 0xbd00)
    summary = tracer.slice_thumb_function(data, 0x1000, 0x1002, tmp_path)
    assert summary["entry_candidate"] == "0x1000"
    assert summary["exit_candidate"] == "0x1004"


def test_variadic_prologue_and_stack_load_return(tmp_path):
    data = pack("<6H", 0xb40f, 0xb51c, 0xbc1c, 0xf85d, 0xfb14, 0x0000)
    summary = tracer.slice_thumb_function(data, 0x1000, 0x1000, tmp_path)
    assert summary["entry_candidate"] == "0x1000"
    assert summary["exit_candidate"] == "0x1006"


def test_post_return_block_rejoins_epilogue(tmp_path):
    data = pack("<8H", 0xb510, 0x2800, 0xd001, 0xbd10, 0x2000, 0xe7fc, 0xb510, 0xbd10)
    summary = tracer.slice_thumb_function(data, 0x1000, 0x1002, tmp_path)
    assert summary["exit_candidate"] == "0x1006"
    assert summary["last_instruction"] == "0x100a"


def test_wide_restore_after_discarded_argument_beats_data_prologue(tmp_path):
    data = pack("<9H", 0xe92d, 0x41f1, 0xe000, 0xb522, 0xbf00, 0xb001, 0xe8bd, 0x81f0, 0xb510)
    summary = tracer.slice_thumb_function(data, 0x1000, 0x1008, tmp_path)
    assert summary["entry_candidate"] == "0x1000"
    assert summary["exit_candidate"] == "0x100c"


def test_complete_cstrings_and_boundaries():
    data = b"\0PTP session\0\xff\\file.vLt\0\0AVIO_ViewAssist\r\n\0\xffPTP\xff\0OpenSession"
    rows = list(tracer._index_keyword_strings([Window("test", 0x1000, data)]).values())
    assert {row["string"]: row["start_boundary"] for row in rows} == {
        "PTP session": "nul", "\\file.vLt": "printable_suffix", "AVIO_ViewAssist\r\n": "nul",
    }
    view = next(row for row in rows if row["string"].startswith("AVIO"))
    assert {match["keyword"] for match in view["matches"]} == {"ViewAssist", "AVIO_ViewAssist"}
