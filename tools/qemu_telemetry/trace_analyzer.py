"""Find bursts of contiguous QEMU/GDB accesses and write an ISP LUT map."""

import argparse
import math
import re
from collections import Counter, deque
from dataclasses import dataclass, field
from html import escape
from itertools import islice
from pathlib import Path
from string import Template

HEX = r"0[xX][0-9a-fA-F]+"
QEMU = re.compile(
    rf"^\s*(?:(?P<tid>\d+)@(?P<time>\d+\.\d+):\s*)?"
    rf"memory_region_ops_(?P<op>read|write)\s+cpu\s+(?P<cpu>-?\d+)\s+"
    rf"mr\s+(?P<region>{HEX}|\(nil\))\s+addr\s+(?P<addr>{HEX})\s+"
    rf"value\s+{HEX}\s+size\s+(?P<size>\d+)\s+name\s+'(?P<name>[^']*)'(?P<extra>.*)$"
)
GDB_HEADER = re.compile(
    r"^\s*(?:\(gdb\)\s*)?(?:Thread (?P<thread>[\d.]+) .*? hit )?"
    r"(?:[Tt]emporary |[Hh]ardware )?(?:(?P<mode>read|access \(read/write\)) )?"
    r"(?:[Ww]atchpoint)\s+\d+[\s:]+(?P<expr>.*)$"
)
GDB_TAGGED = re.compile(r"^\s*(?:\(gdb\)\s*)?watchpoint\s+(?=\w+=)", re.I)
GDB_RESUME = re.compile(
    r"^\s*\(gdb\)\s*(?:c|continue|r|run|s|step|si|stepi|n|next|ni|nexti|finish|"
    r"until|advance|jump|signal|detach|kill|quit|q)\b"
)
FRAME = re.compile(r"^\s*#(?P<index>\d+)\s+(?P<frame>.*\S)")
STOP_PC = re.compile(rf"^\s*(?P<pc>{HEX})\s+in\b")
FIELD_VALUE = re.compile(r'\b(\w+)=(?:"([^"]*)"|([^\s]+))')
TYPE_SIZES = {
    "char": 1, "unsigned char": 1, "short": 2, "unsigned short": 2,
    "int": 4, "unsigned int": 4, "long long": 8, "unsigned long long": 8,
}


@dataclass(frozen=True)
class Access:
    source: str
    lane: str
    region: str
    address_space: str
    address: int
    size: int | None
    operation: str
    time_ns: int | None
    pc: int | None
    stack: tuple[str, ...]

    @property
    def end(self):
        # Without an operand width the addressed byte is the observed lower bound.
        return self.address + (self.size or 1)


def _fields(text):
    return {key: quoted or bare or "" for key, quoted, bare in FIELD_VALUE.findall(text)}


def _pc(text):
    return int(text, 16) if text and re.fullmatch(HEX, text) else None


def _time_ns(text):
    if text is None or not re.fullmatch(r"\d+(?:\.\d+)?", text):
        return None
    seconds, _, fraction = text.partition(".")
    return int(seconds) * 10**9 + int(fraction[:9].ljust(9, "0"))


def _stack(text):
    return tuple(frame.strip() for frame in text.split(";") if frame.strip())


def _operand_size(expression):
    typed = re.search(r"\(\s*(?:volatile\s+)?([\w ]+?)\s*\*\s*\)", expression)
    if typed:
        name = typed[1].strip()
        bits = re.fullmatch(r"u?int(8|16|32|64)_t", name)
        return int(bits[1]) // 8 if bits else TYPE_SIZES.get(name)
    return None


def _size(text):
    if text and text.isdecimal() and int(text) > 0:
        return int(text)
    return None


def parse_trace(lines):
    """Yield native QEMU log events and GDB watchpoints with available metadata."""
    pending = None
    frames = {}
    for line in lines:
        raw = QEMU.match(line)
        tagged = GDB_TAGGED.match(line)
        watch = GDB_HEADER.match(line)
        if pending is not None and (raw or tagged or watch or GDB_RESUME.match(line)):
            if frames:
                pending["stack"] = tuple(frames[index] for index in sorted(frames))
            yield Access(**pending)
            pending = None
            frames = {}
        if raw:
            width = _size(raw["size"])
            if width:
                fields = _fields(raw["extra"])
                lane = f"cpu={raw['cpu']}"
                if raw["cpu"] == "-1" and raw["tid"] is not None:
                    lane += f" tid={raw['tid']}"
                yield Access(
                    "qemu", lane, f"{raw['name']} ({raw['region']})",
                    "MemoryRegion offset", int(raw["addr"], 16), width, raw["op"],
                    _time_ns(raw["time"] or fields.get("ts")),
                    _pc(fields.get("pc")), _stack(fields.get("stack", "")),
                )
        elif tagged or watch:
            expression = watch["expr"] if watch else line[tagged.end():]
            fields = _fields(expression)
            address = _pc(fields.get("addr"))
            if address is None and watch:
                literal = re.search(HEX, expression)
                address = int(literal[0], 16) if literal else None
            if address is None:
                continue
            mode = {"read": "read", "access (read/write)": "access"}
            operation = fields.get("op", mode.get(watch["mode"], "write") if watch else "access")
            if operation not in {"read", "write", "access"}:
                continue
            space = fields.get("space", "GDB address")
            pending = {
                "source": "gdb", "lane": fields.get("thread", (watch["thread"] if watch else None) or "default"),
                "region": fields.get("region", space), "address_space": space,
                "address": address, "size": _size(fields.get("size")) or _operand_size(expression),
                "operation": operation, "time_ns": _time_ns(fields.get("ts")),
                "pc": _pc(fields.get("pc")), "stack": _stack(fields.get("stack", "")),
            }
        elif pending is not None:
            frame = FRAME.match(line)
            stopped = STOP_PC.match(line)
            if frame:
                index = int(frame["index"])
                frames[index] = frame["frame"]
                if index == 0 and pending["pc"] is None:
                    pending["pc"] = _pc(frame["frame"].split()[0])
            elif stopped and pending["pc"] is None:
                pending["pc"] = int(stopped["pc"], 16)
    if pending is not None:
        if frames:
            pending["stack"] = tuple(frames[index] for index in sorted(frames))
        yield Access(**pending)


@dataclass
class Burst:
    source: str
    lane: str
    region: str
    address_space: str
    start: int
    end: int
    first_ns: int | None
    last_ns: int | None
    operations: Counter = field(default_factory=Counter)
    pcs: Counter = field(default_factory=Counter)
    stacks: Counter = field(default_factory=Counter)
    unknown_width: int = 0

    def add(self, event):
        self.start = min(self.start, event.address)
        self.end = max(self.end, event.end)
        self.last_ns = event.time_ns
        self.operations[event.operation] += 1
        self.pcs[event.pc] += 1
        self.stacks[event.stack] += 1
        self.unknown_width += event.size is None

    @property
    def count(self):
        return self.operations.total()


@dataclass
class Lane:
    last: Access | None = None
    recent: deque = field(default_factory=deque)
    burst: Burst | None = None
    serial: int = 0
    last_qualified: int = 0


def _consecutive(previous, event):
    if previous is None:
        return False
    if (previous.region, previous.address_space) != (event.region, event.address_space):
        return False
    if (previous.time_ns is None) != (event.time_ns is None):
        return False
    if previous.time_ns is not None and previous.time_ns > event.time_ns:
        return False
    return previous.address <= event.end and event.address <= previous.end


def analyze_trace(lines, *, min_accesses=729, window_seconds=0.1):
    """Return dense runs per CPU/thread, including explicitly untimed runs."""
    if min_accesses < 729 or not math.isfinite(window_seconds) or window_seconds <= 0:
        raise ValueError("min_accesses must be at least 729 and the window must be finite and positive")
    window_ns = round(window_seconds * 10**9)
    lanes = {}
    bursts = []
    for event in parse_trace(lines):
        lane = lanes.setdefault((event.source, event.lane), Lane())
        if not _consecutive(lane.last, event):
            if lane.burst:
                bursts.append(lane.burst)
            lane.burst = None
            lane.recent.clear()
        lane.last = event
        lane.serial += 1
        if event.time_ns is not None:
            while lane.recent and event.time_ns - lane.recent[0].time_ns > window_ns:
                lane.recent.popleft()
        lane.recent.append(event)
        if len(lane.recent) < min_accesses:
            continue
        new_count = lane.serial - lane.last_qualified
        if lane.burst and new_count > min_accesses:
            bursts.append(lane.burst)
            lane.burst = None
        if lane.burst is None:
            first = lane.recent[0]
            lane.burst = Burst(
                first.source, first.lane, first.region, first.address_space,
                first.address, first.end, first.time_ns, first.time_ns,
            )
            new_count = min_accesses
        if new_count == 1:
            lane.burst.add(event)
        else:
            for entry in islice(lane.recent, min_accesses - new_count, None):
                lane.burst.add(entry)
        lane.last_qualified = lane.serial
        lane.recent.popleft()
    bursts.extend(lane.burst for lane in lanes.values() if lane.burst)
    return sorted(bursts, key=lambda burst: (-burst.count, burst.source, burst.lane, burst.start))


def _cell(value):
    return escape(str(value), quote=False).replace("|", "&#124;").replace("\n", " ").replace("`", "&#96;")


def render_report(bursts, *, min_accesses=729, window_seconds=0.1):
    template = Template(Path(__file__).with_name("isp-lut-map.md").read_text(encoding="utf-8"))
    sections = []
    for index, burst in enumerate(bursts, 1):
        duration = (
            "未记录"
            if burst.first_ns is None else f"{(burst.last_ns - burst.first_ns) / 10**9:.9g} 秒"
        )
        operations = "，".join(f"{op} {count}" for op, count in burst.operations.most_common())
        section = [
            f"### {index}. `0x{burst.start:x}` 至 `0x{burst.end:x}`",
            "",
            f"{_cell(burst.source)} · {_cell(burst.lane)} · {_cell(burst.region)} · "
            f"{_cell(burst.address_space)}。结束地址为开区间。",
            "",
            f"访问 {burst.count} 次（{operations}），历时 {duration}。"
            f"宽度未记录 {burst.unknown_width} 次。",
            "",
            "| PC | 次数 |", "| --- | ---: |",
        ]
        for pc, count in burst.pcs.most_common():
            label = "未记录" if pc is None else f"`0x{pc:x}`"
            section.append(f"| {label} | {count} |")
        section.extend(("", "| 调用栈 | 次数 |", "| --- | ---: |"))
        for stack, count in burst.stacks.most_common():
            label = " → ".join(_cell(frame) for frame in stack) if stack else "未记录"
            section.append(f"| {label} | {count} |")
        sections.append("\n".join(section))
    return template.substitute(
        min_accesses=min_accesses, window_seconds=f"{window_seconds:g}", burst_count=len(sections),
        details="\n\n".join(sections) if sections else "未找到达到阈值的连续访问。",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--output", type=Path, default=Path("isp-lut-map.md"))
    parser.add_argument("--min-accesses", type=int, default=729)
    parser.add_argument("--window-seconds", type=float, default=0.1)
    args = parser.parse_args(argv)
    try:
        with args.trace.open(encoding="utf-8", errors="replace") as source:
            bursts = analyze_trace(source, min_accesses=args.min_accesses, window_seconds=args.window_seconds)
        report = render_report(bursts, min_accesses=args.min_accesses, window_seconds=args.window_seconds)
        template = Path(__file__).with_name("isp-lut-map.md").resolve()
        if args.output.resolve() in (args.trace.resolve(), template):
            raise ValueError("report path overlaps the input log or the report template")
        args.output.write_text(report, encoding="utf-8")
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
