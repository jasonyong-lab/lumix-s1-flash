"""Exercise the RAM indexer with synthetic images and explicit addresses."""

from __future__ import annotations

import json
import struct

import pytest

from ram_xref_indexer import (
    Window,
    filter_high_conf_tables_and_cache,
    find_pointer_xrefs,
    index_cstrings,
    main,
)


def test_cstring_start_suffix_overlap_and_case():
    data = b"\0cfg:path.VLT ViewAssist=1 L.MONOCHROME\0lut_3d_size 3D_LUT\0"
    rows, stats = index_cstrings([Window("cfg", 0x1000, data)], ignore_case=True)
    assert [(row["cstr_addr"], row["string"]) for row in rows] == [
        ("0x1001", "cfg:path.VLT ViewAssist=1 L.MONOCHROME"),
        (hex(0x1000 + data.index(b"lut_3d_size")), "lut_3d_size 3D_LUT"),
    ]
    assert [hit["keyword"] for hit in rows[0]["matches"]] == [
        ".VLT", "ViewAssist", "L.MONOCHROME", "MONOCHROME",
    ]
    assert stats["cfg"] == {"cstrings": 2, "keyword_hits": 6, "rejected_keyword_hits": 0,
                            "rejected_matches": []}
    exact, _ = index_cstrings([Window("cfg", 0x1000, data)])
    assert exact[1]["matches"] == [{"keyword": "3D_LUT", "addr": hex(0x1000 + data.index(b"3D_LUT"))}]


def test_cstring_requires_visible_content_with_known_bounds():
    data = (b"\0" + b"a" * 64 + b"VLOG\0" + b"a" * 65 + b"VLOG\0"
            + b"\xffVLOG\0VLOG\x01\0VLOG")
    rows, stats = index_cstrings([Window("cfg", 0x1000, data)])
    assert [row["cstr_addr"] for row in rows] == ["0x1001"]
    assert stats["cfg"]["cstrings"] == 1
    assert stats["cfg"]["keyword_hits"] == 5
    assert stats["cfg"]["rejected_keyword_hits"] == 4
    assert [row["reason"] for row in stats["cfg"]["rejected_matches"]] == [
        "no_start_delimiter", "nonprintable", "nonprintable", "no_end_delimiter",
    ]


def test_pointer_exact_alignment_cross_window_and_context():
    strings, _ = index_cstrings([Window("cfg", 0x1000, b"\0PhotoStyle\0")])
    refs = bytearray(96)
    struct.pack_into("<I", refs, 1, 0x1001)
    struct.pack_into("<III", refs, 36, 0x1001, 0x2001, 0x3001)
    struct.pack_into("<I", refs, 92, 0x1001)
    result, = find_pointer_xrefs(
        [Window("refs", 0x4000, bytes(refs))], strings, [-0x2000, 0x1000, 0x1000],
        [(0x2000, 0x2000, 0x3000)],
    )
    assert result["pointer_values"] == ["0x1001", "0x2001"]
    assert [(row["window"], row["ref_addr"], row["pointer_value"]) for row in result["refs"]] == [
        ("refs", "0x4024", "0x1001"), ("refs", "0x4028", "0x2001"), ("refs", "0x405c", "0x1001"),
    ]
    center = result["refs"][0]
    assert center["context_addr"] == "0x4004" and len(center["context_u32"]) == 17
    assert center["context_u32"][8:10] == ["0x00001001", "0x00002001"]
    assert len(result["refs"][-1]["context_u32"]) == 9


def test_pointer_high_physical_address_requires_explicit_range():
    high = Window("high", 0x1F0000000, b"PhotoStyle\0")
    refs = Window("refs", 0x1000, struct.pack("<I", 0x20000000))
    strings, _ = index_cstrings([high])
    assert find_pointer_xrefs([refs], strings)[0]["pointer_values"] == []
    ranges = [(-0x1D0000000, high.base, high.base + len(high.data))]
    alias, = find_pointer_xrefs([refs], strings, va_ranges=ranges)
    assert alias["pointer_values"] == ["0x20000000"]
    assert alias["refs"][0]["ref_addr"] == "0x1000"


@pytest.mark.parametrize("stride,field", [(8, 4), (12, 8), (16, 8)])
def test_protocol_table_distinct_codes_thumb_and_sparse_slots(stride, field):
    data = bytearray(16 * stride + 32)
    for slot, code, pointer in zip((0, 1, 4, 15), (1, 4, 7, 8), (0x8000, 0x8003, 0x8010, 0x801F)):
        offset = 2 + stride * slot
        struct.pack_into("<H", data, offset, 0x1000 + code)
        struct.pack_into("<I", data, offset + field, pointer)
    windows = [Window("routes", 0x1000, bytes(data)), Window("code", 0x8000, bytes(32))]
    tables, _ = filter_high_conf_tables_and_cache(windows)
    row, = [row for row in tables if (row["stride"], row["pointer_field"]) == (stride, field)]
    assert row["table_addr"] == row["span_start_addr"] == "0x1002"
    assert row["hit_count"] == row["distinct_opcode_count"] == 4
    assert row["slots"][-1]["code_pointer"] == "0x801f"
    assert row["preview_u32"] == [f"0x{word:08x}" for word, in struct.iter_unpack("<I", data[2:130])]


@pytest.mark.parametrize("slots,codes,pointers", [
    ((0, 1, 2, 3), (1, 1, 1, 1), (0x8000,) * 4),
    ((0, 1, 2, 3), (1, 2, 3, 4), (0x8000, 0x8000, 0x8000, 0x8100)),
    ((0, 1, 2, 3), (1, 2, 3, 4), (0x8000, 0x8000, 0x8000, 0x8002)),
    ((0, 1, 2, 16), (1, 2, 3, 4), (0x8000,) * 4),
])
def test_protocol_rejects_invalid_code_pointers_duplicates_and_wide_span(slots, codes, pointers):
    data = bytearray(20 * 8)
    for slot, code, pointer in zip(slots, codes, pointers):
        struct.pack_into("<II", data, slot * 8, 0x1000 + code, pointer)
    windows = [Window("routes", 0x1000, bytes(data)), Window("code", 0x8000, bytes(32))]
    tables, _ = filter_high_conf_tables_and_cache(windows)
    assert tables == []


def test_cache_same_isa_dsb_and_inclusive_distance():
    data = bytearray(320)
    struct.pack_into("<I", data, 0, 0xF57FF04F)
    struct.pack_into("<I", data, 64, 0xEE071F3A)
    struct.pack_into("<I", data, 68, 0xEE079F3E)
    struct.pack_into("<HH", data, 150, 0xEE07, 0x2F3E)
    struct.pack_into("<HH", data, 214, 0xF3BF, 0x8F4F)
    struct.pack_into("<HH", data, 280, 0xEE07, 0x2F3A)
    struct.pack_into("<I", data, 284, 0xF57FF04F)
    _, rows = filter_high_conf_tables_and_cache([Window("code", 0x8000, bytes(data))])
    assert [(row["address"], row["mnemonic"], row["dsb_addrs"]) for row in rows if row["high_confidence"]] == [
        ("0x8040", "DCCMVAC", ["0x8000"]), ("0x8096", "DCCIMVAC", ["0x80d6"]),
    ]
    assert any(row["address"] == "0x8044" and not row["high_confidence"] for row in rows)
    assert any(row["address"] == "0x8118" and not row["high_confidence"] for row in rows)


def test_cli_manifest_alias_and_summary(tmp_path):
    window = tmp_path / "ram.bin"
    data = bytearray(128)
    data[:10] = b"\0x.vlt\0\0\0\0"
    struct.pack_into("<II", data, 16, 0x101001, 0x201001)
    window.write_bytes(data)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([
        {"name": "ram", "path": str(window), "base_addr": "0x1000", "size": len(data)},
    ]))
    report, summary = tmp_path / "report.json", tmp_path / "summary.md"
    args = ["--windows", str(manifest), "--out-json", str(report), "--summary", str(summary),
            "--va-offset", "0x100000", "--va-range", "0x200000:0x1000:0x1080"]
    assert main(args) == 0
    row, = json.loads(report.read_text())["strings"]
    assert row["pointer_values"] == ["0x1001", "0x101001", "0x201001"]
    assert [ref["ref_addr"] for ref in row["refs"]] == ["0x1010", "0x1014"]
    assert '`0x1001` (ram) `"x.vlt"` → `0x1010` (ram)、`0x1014` (ram)' in summary.read_text()
    with window.open("ab") as stream:
        stream.write(b"\0")
    with pytest.raises(SystemExit, match="2"):
        main(args)
