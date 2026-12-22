import json
import random
import struct

import pytest

from tools.qemu_telemetry.grid_scanner import main as grid_main, scan_image
from tools.qemu_telemetry.qmp_snapshot import main as snapshot_main
from tools.qemu_telemetry.tristate_diff import compare_dumps

BASE = 0x81000000


def table(size, *, row=None, rows=None, packed=False, axis_channels=(0, 1, 2), bias=0):
    row = row or size
    rows = rows or size
    width = 4 if packed else 6
    data = bytearray(b"\xfa" * (row * rows * size * width))
    for z in range(size):
        for y in range(size):
            for x in range(size):
                rgb = [0, 0, 0]
                for channel, value in zip(
                    axis_channels, (7 * x + 20, 395 - 9 * y, 11 * z + 27)
                ):
                    rgb[channel] = value + bias
                offset = ((z * rows + y) * row + x) * width
                if packed:
                    struct.pack_into("<I", data, offset, rgb[0] | rgb[1] << 10 | rgb[2] << 20)
                else:
                    struct.pack_into("<3H", data, offset, *rgb)
    return data


def dump_paths(tmp_path, a, b, c):
    paths = [tmp_path / f"state_{state}.bin" for state in "abc"]
    for path, data in zip(paths, (a, b, c)):
        path.write_bytes(data)
    return paths


def test_grid_scan_ground_truth_and_decoys(tmp_path, capsys):
    random_data = random.Random(40).randbytes
    image = bytearray(random_data(665))
    expected = set()
    for edge, row, rows, packed, axes in (
        (17, 17, 17, False, (0, 1, 2)),
        (33, 33, 33, False, (2, 0, 1)),
        (9, 9, 9, False, (1, 2, 0)),
        (17, 18, 18, False, (1, 0, 2)),
        (17, 32, 17, True, (2, 1, 0)),
        (9, 32, 32, False, (0, 2, 1)),
        (33, 33, 33, True, (0, 1, 2)),
        (33, 64, 33, True, (2, 0, 1)),
    ):
        length = ((edge - 1) * (row * rows + row) + edge) * (4 if packed else 6)
        expected.add((len(image), edge, row, row * rows, packed, axes, length))
        image += table(edge, row=row, rows=rows, packed=packed, axis_channels=axes)
        image += random_data(631)

    corrupt = table(17)
    corrupt[6 * (8 * 17 * 17 + 8 * 17 + 8)] ^= 127
    image += corrupt
    corrupt_padded = table(17, row=18, rows=18)
    corrupt_padded[6 * (8 * 18 * 18 + 8 * 18 + 8)] ^= 127
    image += corrupt_padded
    image += b"\0" * (33**3 * 6)
    image += b"".join(struct.pack("<3H", index, index, index) for index in range(33**3))
    image += table(17, packed=True)[:-4]  # A truncated lattice at EOF.
    path = tmp_path / "image.bin"
    path.write_bytes(image)
    found = list(scan_image(path, base_address=BASE))
    detected = {
        (grid.offset, grid.grid_size, grid.row_stride_nodes, grid.plane_stride_nodes,
         grid.pixel_format == "rgb10le", grid.axis_channels, grid.length)
        for grid in found
    }
    assert detected == expected
    assert len(found) == len(expected)
    assert all(grid.address == BASE + grid.offset for grid in found)
    assert {grid.axis_directions for grid in found} == {(1, -1, 1)}
    grid_main([str(path), "--base", hex(BASE)])
    assert len(json.loads(capsys.readouterr().out)) == len(expected)


@pytest.mark.parametrize("length", [0, 25, 9**3 * 4])
def test_grid_short_or_constant(tmp_path, length):
    path = tmp_path / "blank.bin"
    path.write_bytes(bytes(length))
    assert list(scan_image(path)) == []


def test_tristate_exact_runs_chunk_boundaries_and_noise(tmp_path):
    a = bytearray(600 * 1024)
    b = a.copy()
    c = a.copy()
    b[31:37] = b"\x01\x03" * 3
    b[60:16460] = b"\x80" * 16400
    b[16611:575611] = b"\xc3" * 559000
    b[575700:580000] = b"\x12" * 4300
    c[575700:580000] = b"\x13" * 4300
    b[-2:] = b"\x0a\x0b"
    paths = dump_paths(tmp_path, a, b, c)
    result = compare_dumps(
        *paths, base_address=BASE, chunk_size=32, min_length=1, classify_luts=False
    )
    groups = result["groups"]
    assert [(item["offset"], item["length"]) for items in groups.values() for item in items] == [
        (60, 16400), (16611, 559000), (31, 6), (len(a) - 2, 2),
    ]
    run = groups["below_16_kib"][0]
    assert run["address"] == BASE + 31
    assert run["xor_histogram"] == {1: 3, 3: 3}
    assert run["entropy_bits_per_byte"] == 1
    assert len(compare_dumps(*paths, classify_luts=False)["groups"]["below_16_kib"]) == 0


def test_offline_candidate_priority_and_dynamic_rejection(tmp_path, capsys):
    a, b, c = (bytearray(b"\xfe" * 137) for _ in range(3))
    expected = {}
    for edge, case in ((9, "both"), (17, "a_only"), (33, "both"),
                       (17, "dynamic"), (17, "unchanged"), (17, "decoy")):
        original = table(edge)
        switched = table(edge, bias=11)
        if case == "a_only":
            switched[6 * (8 * 17 * 17 + 8 * 17 + 8)] ^= 127
        if case == "decoy":
            original[6 * (8 * 17 * 17 + 8 * 17 + 8)] ^= 127
            switched[6 * (8 * 17 * 17 + 8 * 17 + 8)] ^= 127
        if case == "unchanged":
            switched = original
        restored = original if case != "dynamic" else table(edge, bias=5)
        if case in ("both", "a_only"):
            expected[len(a)] = (edge, ["A", "B"] if case == "both" else ["A"])
        for image, payload in zip((a, b, c), (original, switched, restored)):
            image += payload + b"\x00" * 57

    paths = dump_paths(tmp_path, a, b, c)
    snapshot_main(["offline", *map(str, paths), "--base", hex(BASE), "--chunk-size", "197"])
    result = json.loads(capsys.readouterr().out)
    candidates = result["lut_candidates"]
    assert [candidate["grid_size"] for candidate in candidates] == [33, 17, 9]
    assert {
        candidate["offset"]: (candidate["grid_size"], candidate["grid_states"])
        for candidate in candidates
    } == expected
    assert [candidate["preferred"] for candidate in candidates] == [True, True, False]
    for candidate in candidates:
        offset = candidate["offset"]
        end = offset + candidate["length"]
        assert candidate["address"] == BASE + offset
        assert 0 < candidate["entropy_bits_per_byte"] <= 8
        changed = sum(old != new for old, new in zip(a[offset:end], b[offset:end]))
        assert sum(candidate["xor_histogram"].values()) == candidate["changed_bytes"] == changed


def test_reject_unequal_dumps(tmp_path):
    with pytest.raises(ValueError, match="same byte length"):
        compare_dumps(*dump_paths(tmp_path, b"a", b"bb", b"c"))
