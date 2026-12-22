from __future__ import annotations

from struct import pack

import pytest

from mmio_and_ptp_audit import (
    census_mmio_region,
    dump_fixed_record_table,
    find_dispatcher_users,
    trace_capability_array_users,
)
from ram_xref_indexer import Window


def test_mmio_census_requires_reachable_literal_load_and_finds_store_loop(tmp_path):
    base = 0x1000
    data = pack("<8H2I", 0xb510, 0x4803, 0x2811, 0x6001, 0xd1fd, 0xbd10,
                0x4801, 0, 0x7c051e00, 0x7c060100)
    result = census_mmio_region([Window("program", base, data)], scratch_dir=tmp_path)
    assert result["aligned_pool_count"] == 2
    assert result["blocks"][0]["block"] == 0x7c050000
    assert result["blocks"][0]["unique_register_offsets"] == [0x1e00]
    assert result["blocks"][0]["code_window_counts"] == {"program": 1}
    assert [row["insn_addr"] for row in result["references"]] == [0x1002]
    assert [row["insn_addr"] for row in result["unverified_encodings"]] == [0x100c]
    assert result["upload_candidates"][0]["back_edges_with_store"] == [
        {"branch_pc": 0x1008, "target_pc": 0x1006, "store_pcs": [0x1006]}
    ]


def test_mmio_census_combines_distinct_pcs_with_shared_external_pool(tmp_path):
    data = pack("<4H", 0xb510, 0x4801, 0x4900, 0xbd10)
    pool = Window("read_only", 0x1008, pack("<I", 0x7c000004))
    result = census_mmio_region([Window("postboot1", 0x1000, data)], literal_windows=[pool],
                                scratch_dir=tmp_path)
    assert result["blocks"][0]["ref_pc_count"] == 2
    assert result["blocks"][0]["unique_register_offset_count"] == 1
    assert result["blocks"][0]["code_pc_ranges"] == {"postboot1": [0x1002, 0x1004]}


def test_mmio_census_excludes_unaligned_words_and_upper_bound(tmp_path):
    words = b"x" + pack("<I", 0x7c123450) + b"xyz" + pack("<I", 0x7d000000)
    result = census_mmio_region([Window("program", 0x1000, words)], scratch_dir=tmp_path)
    assert result["aligned_pool_count"] == 0
    assert result["blocks"] == []


def test_capability_refs_include_header_adr_and_pointer_backed_ldr():
    data = pack("<4H2I", 0xa003, 0x4901, 0x4770, 0, 0x1020, 0x1014) + bytes(32)
    row, = trace_capability_array_users(data, 0x1000, [0x1020])
    assert [(ref["insn_addr"], ref["target_addr"]) for ref in row["instruction_refs"]] == [
        (0x1000, 0x1010), (0x1002, 0x1020)
    ]
    assert row["aligned_pointer_refs"] == [
        {"pointer_addr": 0x100c, "target_addr": 0x1014},
        {"pointer_addr": 0x1008, "target_addr": 0x1020},
    ]


def test_record_dump_preserves_words_and_resolves_ascii_across_windows():
    records = Window("table", 0x1000, pack("<4I", 3, 0x2000, 42, 0x2008))
    text = Window("text", 0x2000, b"Sample\0x\xffbad\0")
    result = dump_fixed_record_table([records, text], 0x1000, 2, 8)
    assert result["records"] == [
        {"index": 0, "address": 0x1000, "words": [3, 0x2000],
         "strings": [{"field_offset": 4, "addr": 0x2000, "ascii": "Sample"}]},
        {"index": 1, "address": 0x1008, "words": [42, 0x2008], "strings": []},
    ]


@pytest.mark.parametrize("address,count,stride", [
    (0x1000, 2, 8), (0x1001, 1, 8), (0x1000, 1, 6), (0x1000, -1, 8),
])
def test_invalid_record_tables(address, count, stride):
    with pytest.raises(ValueError):
        dump_fixed_record_table([Window("table", 0x1000, bytes(8))], address, count, stride)


def test_dispatcher_users_exclude_neighboring_bl_targets():
    data = pack("<6H", 0xf000, 0xf806, 0xf000, 0xf805, 0x4800, 0x4770)
    data += pack("<I", 0x1011)
    result = find_dispatcher_users(data, 0x1000, 0x1010)
    assert [row["pc"] for row in result["direct_calls"]] == ["0x1000"]
    assert [row["address"] for row in result["pointer_refs"]] == ["0x100c"]
    assert result["pointer_instruction_refs"][0]["insn_addr"] == 0x1008


def test_dispatcher_users_record_thumb_tails():
    data = pack("<4H", 0xf000, 0xb806, 0xe004, 0xe003)
    result = find_dispatcher_users(data, 0x1000, 0x1010)
    assert result["unconditional_branch_encodings"] == [
        {"pc": "0x1000", "target": "0x1010", "kind": "b.w"},
        {"pc": "0x1004", "target": "0x1010", "kind": "b.n"},
        {"pc": "0x1006", "target": "0x1010", "kind": "b.n"},
    ]


def test_capability_trace_uses_observed_array_length():
    data = pack("<4H2I", 0x4901, 0x4a02, 0x4770, 0, 0x1024, 0x1028) + bytes(48)
    row, = trace_capability_array_users(data, 0x1000, [0x1020], array_sizes={0x1020: 8})
    assert row["scan_end_exclusive"] == 0x1028
    assert [ref["target_addr"] for ref in row["instruction_refs"]] == [0x1024]
    assert row["aligned_pointer_refs"] == [{"pointer_addr": 0x1008, "target_addr": 0x1024}]


def test_mmio_census_accepts_supplied_leaf_entry(tmp_path):
    data = pack("<4HI", 0x4801, 0x6800, 0x4770, 0, 0x7c050010)
    result = census_mmio_region([Window("program", 0x1000, data)], leaf_entries=[0x1000],
                                scratch_dir=tmp_path)
    assert [row["insn_addr"] for row in result["references"]] == [0x1000]


def test_mmio_census_excludes_load_on_path_without_recovered_return(tmp_path):
    data = pack("<6HI", 0xb510, 0xb100, 0xbd10, 0x4801, 0xe7fe, 0, 0x7c050010)
    result = census_mmio_region([Window("program", 0x1000, data)], scratch_dir=tmp_path)
    assert result["blocks"] == []
    assert result["unverified_encodings"][0]["assessment"] == "local_flow_without_recovered_return"


def test_mmio_census_does_not_call_jump_to_earlier_epilogue_a_loop(tmp_path):
    data = pack("<8HI", 0xb510, 0x4803, 0xe000, 0xbd10, 0x2111, 0x6001, 0xe7fb, 0,
                0x7c050010)
    result = census_mmio_region([Window("program", 0x1000, data)], scratch_dir=tmp_path)
    candidate, = result["upload_candidates"]
    assert candidate["store_pcs"] == [0x100a]
    assert candidate["back_edges_with_store"] == []
