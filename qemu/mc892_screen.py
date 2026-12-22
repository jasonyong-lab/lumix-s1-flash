"""Capture and decode MC892 frames and control peripherals over QMP."""

import argparse
import json
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import zlib

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'research' / 'probes'))

from s1_input_map import (
    ADC_CHANNELS as CHANNELS, ADC_KEYS, DRIVE_ADC, DRIVE_DIAL_SAMPLES,
    GPIO_PADS as PADS, MODE_DIAL_SAMPLES, PAD_KEYS, SELECTOR_ADC,
)

DISPLAY = "/machine/mc892-osd"
INPUT = "/machine/mc892-sd-input"
# Caller-selected byte orders for raw 32-bit input, independent of DMP enums.
RGBA_ORDERS = {"rgba": (0, 1, 2, 3), "bgra": (2, 1, 0, 3),
               "argb": (1, 2, 3, 0), "abgr": (3, 2, 1, 0)}
BPP = {"rgba": 4, "rgb565": 2, "yuyv": 2}
FRAME_BPP = BPP | dict.fromkeys(RGBA_ORDERS, 4)
MENU_KEYS = {"menu-set": "center", "previous-page": "up", "next-page": "down"}


def layout(width, height, fmt, stride):
    if fmt not in FRAME_BPP or not (0 < width <= 0xFFFFFFFF and 0 < height <= 0xFFFFFFFF):
        raise ValueError("invalid pixel format or dimensions")
    if fmt == "yuyv" and width % 2:
        raise ValueError("YUYV422 requires even width")
    row = width * FRAME_BPP[fmt]
    pitch = stride or row
    if not row <= pitch <= 0xFFFFFFFF or row * height > 128 * 1024**2:
        raise ValueError("invalid stride or frame exceeds 128 MiB")
    return row, pitch


def reorder_rgba(raw, fmt, channels):
    out = bytearray(len(raw) // 4 * channels)
    for dest, src in enumerate(RGBA_ORDERS[fmt][:channels]):
        out[dest::channels] = raw[src::4]
    return out


def rgb_row(raw, fmt):
    if fmt in RGBA_ORDERS:
        return reorder_rgba(raw, fmt, 3)
    out = bytearray()
    if fmt == "rgb565":
        for (pixel,) in struct.iter_unpack("<H", raw):
            r, g, b = pixel >> 11, (pixel >> 5) & 63, pixel & 31
            out.extend(((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)))
    else:
        for y0, u, y1, v in struct.iter_unpack("4B", raw):
            d, e = u - 128, v - 128
            for y in (y0, y1):
                c = 298 * (y - 16)
                components = (c + 409 * e, c - 100 * d - 208 * e, c + 516 * d)
                out.extend(max(0, min(255, (n + 128) >> 8)) for n in components)
    return out


def png_chunk(stream, kind, data):
    stream.write(struct.pack(">I", len(data)))
    stream.write(kind)
    stream.write(data)
    stream.write(struct.pack(">I", zlib.crc32(data, zlib.crc32(kind))))


def export_frame(source, target, width=1664, height=1200, fmt="rgba", stride=0, *, opaque=False):
    source, target = Path(source), Path(target)
    row, pitch = layout(width, height, fmt, stride)
    ext = target.suffix.lower()
    if ext not in (".png", ".ppm"):
        raise ValueError("output extension must be .png or .ppm")
    if target.exists() and source.samefile(target):
        raise ValueError("source and output refer to the same file")
    with source.open("rb") as src:
        size = os.fstat(src.fileno()).st_size
        if not (height - 1) * pitch + row <= size <= height * pitch:
            raise ValueError("input length does not match dimensions and stride")
        temp = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
        try:
            with temp as dst:
                if ext == ".png":
                    dst.write(b"\x89PNG\r\n\x1a\n")
                    color = 6 if fmt in RGBA_ORDERS and not opaque else 2
                    png_chunk(dst, b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color, 0, 0, 0))
                    compressor = zlib.compressobj()
                else:
                    dst.write(f"P6\n{width} {height}\n255\n".encode("ascii"))
                for y in range(height):
                    if pitch != row:
                        src.seek(y * pitch)
                    data = src.read(row)
                    if len(data) != row:
                        raise ValueError("short frame row")
                    if ext == ".ppm" or opaque or fmt not in RGBA_ORDERS:
                        data = rgb_row(data, fmt)
                    elif fmt != "rgba":
                        data = reorder_rgba(data, fmt, 4)
                    if ext == ".ppm":
                        dst.write(data)
                    else:
                        chunk = compressor.compress(b"\0" + data)
                        if chunk:
                            png_chunk(dst, b"IDAT", chunk)
                if ext == ".png":
                    png_chunk(dst, b"IDAT", compressor.flush())
                    png_chunk(dst, b"IEND", b"")
            os.replace(temp.name, target)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def control_request(args):
    cmd = args.command
    if cmd in ("display-state", "dmp-raster-state"):
        return {"execute": "qom-get", "id": "mc892-1",
                "arguments": {"path": DISPLAY, "property": cmd.replace("-", "_")}}
    device, prop = INPUT, cmd
    if cmd == "key":
        pressed = args.state == "down"
        if args.pad in ADC_KEYS:
            if args.active_high:
                raise ValueError("--active-high is only valid for GPIO keys")
            bank, channel, down, up = ADC_KEYS[args.pad]
            prop = "set_adc_sample"
            value = {"bank": bank, "ch": channel, "value": down if pressed else up}
        else:
            pad, active_high = PAD_KEYS.get(args.pad, (args.pad, False))
            value = {"pad": pad, "pressed": pressed, "active_high": active_high or args.active_high}
    elif cmd == "pad":
        prop, value = "set_pad_level", {"addr": args.address, "level": args.level}
    elif cmd == "adc":
        if args.ch not in CHANNELS[args.bank]:
            raise ValueError("channel outside selected ADC bank")
        prop, value = "set_adc_sample", {"bank": args.bank, "ch": args.ch, "value": args.sample}
    elif cmd == "dial":
        value = {"sample": args.sample}
    elif cmd == "selector":
        bank, channel = SELECTOR_ADC
        prop, value = "set_adc_sample", {"bank": bank, "ch": channel, "value": args.sample}
    elif cmd == "drive-dial":
        bank, channel = DRIVE_ADC
        prop = "set_adc_sample"
        value = {"bank": bank, "ch": channel, "value": DRIVE_DIAL_SAMPLES[args.position]}
    elif cmd == "mode-dial":
        primary, secondary = MODE_DIAL_SAMPLES[args.position]
        prop, value = "mode_dial", {"primary": primary, "secondary": secondary}
    elif cmd == "sd":
        prop, value = "sd_card", {"present": args.state == "insert"}
        if args.image:
            if not value["present"]:
                raise ValueError("an image path is valid only with sd insert")
            value.update(path=str(Path(args.image).resolve()), writable=args.rw)
        elif args.rw:
            raise ValueError("--rw requires an explicit image path")
    elif cmd == "vd":
        device = DISPLAY
        if args.intid == "232+233":
            value = {"intid": 232, "status27": args.status27, "pair": True}
        else:
            value = {"intid": args.intid, "status27": args.status27}
    elif cmd == "lcd-sync":
        device, prop = DISPLAY, "lcd_sync"
        value = {"sys_active": args.sys_active, "lcd_active": args.lcd_active}
    elif cmd == "grab":
        device = DISPLAY
        value = {"format": args.format, "path": str(Path(args.output).resolve())}
        if args.address == "auto":
            if any(n is not None for n in (args.width, args.height, args.stride)):
                raise ValueError("auto capture takes width, height and stride from R5-F")
            prop = "auto_capture"
            if args.slot is not None:
                value["slot"] = args.slot
        else:
            if args.slot is not None:
                raise ValueError("--slot requires grab auto")
            width = 1664 if args.width is None else args.width
            height = 1200 if args.height is None else args.height
            stride = 0 if args.stride is None else args.stride
            row, pitch = layout(width, height, args.format, stride)
            if not 0 <= args.address <= 2**64 - (height - 1) * pitch - row:
                raise ValueError("guest frame address out of range")
            prop = "capture"
            value.update(address=args.address, width=width, height=height, stride=stride)
    else:
        raise ValueError("unknown control")
    return {"execute": "qom-set", "id": "mc892-1",
            "arguments": {"path": device, "property": prop, "value": value}}


def qmp_read(stream, reply_limit=65536):
    line = stream.readline(reply_limit + 1)
    if not line or len(line) > reply_limit or not line.endswith(b"\n"):
        raise ValueError("short or oversized QMP message")
    obj = json.loads(line)
    if not isinstance(obj, dict):
        raise ValueError("invalid QMP message")
    return obj


def qmp_exchange(stream, request, reply_limit=65536):
    stream.write(json.dumps(request).encode() + b"\r\n")
    stream.flush()
    while True:
        reply = qmp_read(stream, reply_limit)
        if "event" in reply:
            continue
        if reply.get("id") != request["id"]:
            raise ValueError("mismatched QMP reply id")
        if "error" in reply:
            raise ValueError(f"QMP rejected request: {reply['error']}")
        if "return" not in reply:
            raise ValueError("missing QMP return")
        return reply


def send_control(address, request, *, reply_limit=65536):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(5)
        peer.connect(os.fspath(address))
        with peer.makefile("rwb") as stream:
            if "QMP" not in qmp_read(stream):
                raise ValueError("missing QMP greeting")
            qmp_exchange(stream, {"execute": "qmp_capabilities", "id": "mc892-0"})
            return qmp_exchange(stream, request, reply_limit)


def integer(text):
    return int(text, 0)


def key_pad(text):
    name = text.lower().replace("_", "-").removeprefix("key-")
    name = MENU_KEYS.get(name, name)
    return name if name in ADC_KEYS or name in PAD_KEYS else integer(text)


def sample(text):
    value = integer(text)
    if not 0 <= value <= 1023:
        raise argparse.ArgumentTypeError("ADC sample must be in 0..1023")
    return value


def frame_options(p, *, grab=False):
    p.add_argument("--width", type=int, default=None if grab else 1664)
    p.add_argument("--height", type=int, default=None if grab else 1200)
    p.add_argument("--stride", type=integer, default=None if grab else 0, help="source pitch in bytes")
    formats = BPP if grab else FRAME_BPP
    p.add_argument("--format", type=lambda s: "yuyv" if s.lower() == "yuv" else s.lower(),
                   choices=formats, default="rgba",
                   help=("bytes per pixel for guest capture" if grab else
                         "interpret raw bytes using the caller-selected format and channel order"))


def parser_for_commands():
    parser = argparse.ArgumentParser(description=__doc__)
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument("--socket", metavar="QMP_SOCKET")
    transport.add_argument("--mock", action="store_true", help="emit the offline QMP exchange")
    commands = parser.add_subparsers(dest="command", required=True)
    frame = commands.add_parser("frame", help="decode a raw frame to PNG or PPM")
    frame.add_argument("input")
    frame.add_argument("output")
    frame_options(frame)
    grab = commands.add_parser("grab", help="capture guest RAM to a tightly packed raw file")
    grab.add_argument("address", type=lambda s: s if s == "auto" else integer(s), metavar="PA|auto")
    grab.add_argument("output")
    grab.add_argument("--slot", type=int, choices=(0, 1), help="R5-F source slot for auto capture")
    frame_options(grab, grab=True)
    commands.add_parser("display-state", help="read observed R5-F and DMP registers and counters")
    commands.add_parser("dmp-raster-state", help="read DMP rasterization counters")
    key = commands.add_parser("key")
    key.add_argument("pad", type=key_pad, choices=(*range(len(PADS)), *ADC_KEYS, *PAD_KEYS))
    key.add_argument("state", choices=("down", "up"))
    key.add_argument("--active-high", action="store_true")
    pad = commands.add_parser("pad")
    pad.add_argument("address", type=integer, choices=(*PADS, 0x7F082804))
    pad.add_argument("level", type=int, choices=(0, 1))
    adc = commands.add_parser("adc")
    adc.add_argument("bank", type=int, choices=range(3))
    adc.add_argument("ch", type=int)
    adc.add_argument("sample", type=sample)
    commands.add_parser("dial", help="legacy raw ADC0 ch6 sample").add_argument("sample", type=sample)
    commands.add_parser("selector", help="raw sample for ADC0 ch9").add_argument("sample", type=sample)
    commands.add_parser("drive-dial").add_argument("position", choices=DRIVE_DIAL_SAMPLES)
    commands.add_parser("mode-dial").add_argument("position", type=str.lower, choices=MODE_DIAL_SAMPLES)
    sd = commands.add_parser("sd")
    sd.add_argument("state", choices=("insert", "eject"))
    sd.add_argument("image", nargs="?")
    sd.add_argument("--rw", action="store_true")
    vd = commands.add_parser("vd", help="deliver a single LCD VD or the 232+233 pair")
    vd.add_argument("intid", type=lambda s: s if s == "232+233" else int(s),
                    choices=(230, 232, 233, "232+233"), default=232, nargs="?")
    vd.add_argument("--status27", action="store_true")
    sync = commands.add_parser("lcd-sync", help="drive LCD sync status and pulse INTID 196")
    sync.add_argument("--sys-active", action="store_true", help="set system status bit 0")
    sync.add_argument("--lcd-active", action="store_true", help="set LCD status bit 28")
    return parser


def main(argv=None):
    parser = parser_for_commands()
    args = parser.parse_args(argv)
    try:
        if args.command == "frame":
            export_frame(args.input, args.output, args.width, args.height, args.format, args.stride)
            return
        request = control_request(args)
        if args.mock:
            result = {"mock": True, "request": request, "reply": {"return": {}, "id": request["id"]}}
        elif args.socket:
            result = send_control(args.socket, request)
        else:
            raise ValueError("select --socket PATH or --mock")
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
