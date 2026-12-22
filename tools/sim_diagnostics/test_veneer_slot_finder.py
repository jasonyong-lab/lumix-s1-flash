"""Tests for the static veneer screening and Thumb encoding."""

from __future__ import annotations

import pytest

from veneer_slot_finder import (
    TTBR0, U32, encode_thumb_bl, encode_veneer, find_slots, inspect_gap,
    padding_runs, reference_counts, section_attributes,
)


def test_fill_run_alignment_and_minimum_size():
    fill = bytes.fromhex("00 bf c0 46 00 ff ff 00 ff ff 00 00 c0 46 00 bf 00 00")
    data = b"\x70\x47" + fill + b"\xff\xb5" + bytes(14)
    assert list(padding_runs(data, 0, len(data))) == [(2, 4, 20)]
    assert list(padding_runs(data[:18] + b"\xff\xb5", 0, 20)) == []


@pytest.mark.parametrize(("site", "slot", "machine_code"), [
    (0x1000, 0x1004, "00 f0 00 f8"),
    (0x1002, 0x1008, "00 f0 01 f8"),
    (0x1004, 0x1000, "ff f7 fc ff"),
    (0x1000, 0xF01004, "00 f3 00 d0"),
])
def test_thumb_bl(site, slot, machine_code):
    assert encode_thumb_bl(site, slot) == bytes.fromhex(machine_code)


def test_veneer_and_invalid_addresses():
    assert encode_veneer(0x1000) == bytes.fromhex("df f8 00 f0 01 10 00 20")
    with pytest.raises(ValueError):
        encode_veneer(0x1002)
    with pytest.raises(ValueError):
        encode_veneer(0x1000, 0x20001000)
    for site, slot in ((0x1001, 0x1004), (0x1000, 0x1006), (0x1000, 0x1001004)):
        with pytest.raises(ValueError):
            encode_thumb_bl(site, slot)


def test_references_include_slot_interior_and_zero_valued_pool():
    data = bytearray(128)
    data[0:6] = bytes.fromhex("0f 48 10 a0 1e e0")  # pool 0x40, ADR 0x44, B 0x44
    U32.pack_into(data, 16, 0x4F)
    U32.pack_into(data, 20, 0x50)  # outside [0x40, 0x50)
    U32.pack_into(data, 24, 0xE59F0020)  # LDR A32 from 0x40
    data[29:33] = (0x43).to_bytes(4, "little")  # unaligned
    assert reference_counts(bytes(data), [0x40, 0x60]) == {
        0x40: {"pointer": 1, "pc_relative": 4},
        0x60: {"pointer": 0, "pc_relative": 0},
    }


def test_gap_requires_decoded_return_and_next_entry(tmp_path):
    body = bytearray(bytes.fromhex("08 20") * 88)
    body[62:64] = bytes.fromhex("70 47")  # bx lr
    body[64:80] = bytes(16)
    body[80:82] = bytes.fromhex("10 b5")  # push {r4, lr}
    result = inspect_gap(body, (64, 64, 80), tmp_path)
    assert result["boundary_status"] == "STATIC_PADDING"
    assert "bx" in result["before_32"][-1]
    assert "push" in result["after_32"][0]
    body[80:82] = bytes.fromhex("f2 e7")  # b.n into the preceding code
    result = inspect_gap(body, (64, 64, 80), tmp_path)
    assert result["boundary_status"] == "UNRESOLVED"
    assert result["local_branch_into_or_loop_across_run"]


def test_only_documented_homogeneous_tail_qualifies(tmp_path):
    data = bytearray(b"\x08\x20" * 0x1000 + bytes(0x3000))
    arguments = ("fixture", 0x100, 0x80, 0x5000, 0x1000, 0x2000, tmp_path)
    report = find_slots(data, *arguments)
    assert [row["address"] for row in report["rows"]] == ["0x2040", "0x3040", "0x4040"]
    assert all(row["boundary_kind"] == "linked_segment_tail" for row in report["rows"])
    data[-2:] = b"\x08\x20"
    assert find_slots(data, *arguments)["rows"] == []


def test_short_descriptor_permissions_and_mapping():
    data = bytearray(TTBR0[-1] + 20)
    for table, word in zip(TTBR0, (0x00415C06, 0x00415C16, 0x0041DC06)):
        U32.pack_into(data, table + 16, word)
    rows = section_attributes(data, 0x00401100)
    assert [row["identity_section"] for row in rows] == [True, True, True]
    assert [row["descriptor_privileged_writable"] for row in rows] == [True, True, False]
    assert [row["descriptor_privileged_executable"] for row in rows] == [True, False, True]
