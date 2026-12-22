import pytest

from tools.qemu_telemetry.trace_analyzer import analyze_trace, main, parse_trace, render_report


def qemu_line(address, *, tick=None, pc=None, cpu=0, region=0x1234, op="write"):
    prefix = "" if tick is None else f"835@1712345678.{tick:06d}:"
    annotation = "" if pc is None else f' pc={pc:#x} stack="loader;main|loop"'
    return (
        f"{prefix}memory_region_ops_{op} cpu {cpu} mr {region:#x} "
        f"addr {address:#x} value 0x3311 size 4 name 'lut port'{annotation}\n"
    )


def test_qemu_bursts_positive_and_negative_controls(tmp_path):
    lines = []
    for i in range(735):
        tick = i * 100
        lines.append(qemu_line(0x100 + i * 4, tick=tick, pc=0x8120 if i < 729 else 0x8150))
        if i < 728:  # One below the count threshold, interleaved with CPU 0.
            lines.append(qemu_line(0x8100, tick=tick, cpu=1, pc=0x9999))
        lines.append(qemu_line(0x10000 + i * 4, tick=i * 200, cpu=2))
        lines.append(qemu_line(0x20000 + i * 4, tick=tick, cpu=3, region=1 + i % 2))
        lines.append(qemu_line(0x30000 + i * 8, tick=tick, cpu=4))
    lines += [qemu_line(0x500, op="read") for _ in range(729)]
    lines += ["bad line\n", "memory_region_ops_write cpu 0 malformed\n"]

    bursts = analyze_trace(lines)
    assert {(burst.lane, burst.start, burst.count) for burst in bursts} == {
        ("cpu=0", 0x100, 735), ("cpu=0", 0x500, 729),
    }
    timed, untimed = bursts
    assert timed.end == 0x100 + 735 * 4
    assert timed.pcs == {0x8120: 729, 0x8150: 6}
    assert timed.stacks == {("loader", "main|loop"): 735}
    assert untimed.first_ns is None
    assert untimed.pcs == {None: 729}
    assert untimed.operations == {"read": 729}
    assert untimed.stacks == {(): 729}

    source = tmp_path / "trace.log"
    report = tmp_path / "isp-lut-map.md"
    source.write_text("".join(lines), encoding="utf-8")
    main([str(source), "--output", str(report)])
    rendered = report.read_text(encoding="utf-8")
    assert rendered == render_report(bursts)
    assert "`0x8120` | 729" in rendered
    assert "main&#124;loop" in rendered
    assert "历时 未记录" in rendered and "MemoryRegion offset" in rendered


def test_rolling_window_recovers_dense_suffix_and_deduplicates_overlap():
    # 729 events fit initially. The next event temporarily breaks the rolling
    # threshold, but its successor makes another qualifying overlapping window.
    lines = [qemu_line(0x800, tick=i * 100) for i in range(729)]
    lines.extend(qemu_line(0x800, tick=tick) for tick in (100150, 100190, 100200))
    bursts = analyze_trace(lines)
    assert len(bursts) == 1
    assert bursts[0].count == 732
    assert bursts[0].last_ns - bursts[0].first_ns == 100200000

    # A long slow prefix must not anchor the window and hide a dense suffix.
    lines = [qemu_line(0x800, tick=i * 1000) for i in range(101)]
    lines.extend(qemu_line(0x800, tick=101000 + i * 100) for i in range(729))
    bursts = analyze_trace(lines)
    assert len(bursts) == 1 and bursts[0].count < len(lines)
    assert bursts[0].count >= 729


def test_native_gdb_watchpoints_and_stack_frequency():
    def event(i):
        pc = 0x8044 if i % 2 == 0 else 0x8048
        return [
            "Thread 2 \"qemu\" hit Hardware access (read/write) watchpoint 3: "
            "*(volatile uint32_t *)0x80000400\n",
            "Value = 18\n",
            f"0x{pc:x} in copy ()\n",
            "(gdb) bt\n",
            f"#0  0x{pc:x} in copy ()\n",
            "#1  0x9180 in change_profile ()\n",
            "(gdb) continue\n",
        ]

    lines = [line for i in range(729) for line in event(i)]
    accesses = list(parse_trace(lines))
    assert len(accesses) == 729
    assert (
        accesses[0].lane, accesses[0].operation, accesses[0].size,
        accesses[0].address, accesses[0].pc,
    ) == ("2", "access", 4, 0x80000400, 0x8044)
    actual, = analyze_trace(lines)
    assert actual.pcs == {0x8044: 365, 0x8048: 364}
    assert actual.stacks == {
        ("0x8044 in copy ()", "0x9180 in change_profile ()"): 365,
        ("0x8048 in copy ()", "0x9180 in change_profile ()"): 364,
    }
    assert actual.end == 0x80000404
    assert not analyze_trace(lines[:-7])


def test_tagged_gdb_and_invalid_threshold():
    tagged = (
        'watchpoint op=write addr=0x1234 size=2 pc=0x678 thread=3 ts=1.25 '
        'space=physical region=RAM stack="lut_load;main"\n'
    )
    unresolved = "Hardware watchpoint 7: image_buffer\n"
    access, = parse_trace([unresolved, tagged])
    assert (access.address_space, access.region, access.time_ns) == ("physical", "RAM", 1250000000)
    assert access.stack == ("lut_load", "main")
    with pytest.raises(ValueError, match="729"):
        analyze_trace([], min_accesses=728)
