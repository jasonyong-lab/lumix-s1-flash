"""Capture the active MC892 OSD frame and measure it against a fixed RGB background."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import socket
import struct
import sys
import tempfile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qemu.mc892_screen import BPP, DISPLAY, INPUT, MENU_KEYS, export_frame, rgb_row
from qemu.observe_mc892_boot import QMP
from s1_input_map import ADC_KEYS


def set_key(qmp, name, pressed):
    """Drive one physical ADC ladder via the input device's existing QOM callback."""
    bank, channel, down, up = ADC_KEYS[MENU_KEYS[name]]
    qmp.command("qom-set", path=INPUT, property="set_adc_sample",
                value={"bank": bank, "ch": channel, "value": down if pressed else up})


def frame_stats(rgb, background=None, threshold=8):
    """Count pixels whose largest RGB channel difference exceeds the threshold."""
    if not rgb or len(rgb) % 3 or not 0 <= threshold <= 255:
        raise ValueError("invalid RGB pixels or threshold")
    colors = Counter(struct.iter_unpack("3B", rgb))
    if background is None:
        background = min(colors, key=lambda color: (-colors[color], color))
    pixels = len(rgb) // 3
    non_background = sum(n for color, n in colors.items()
                         if max(abs(a - b) for a, b in zip(color, background, strict=True)) > threshold)
    return {"background_rgb": tuple(background), "threshold": threshold, "pixels": pixels,
            "non_background_pixels": non_background, "non_background_ratio": non_background / pixels,
            "rgb_sha256": hashlib.sha256(rgb).hexdigest()}


def capture_frame(qmp, path, background=None, *, threshold=8, fmt="rgba", repeat=False):
    """Read R5-F twice if requested, with every read in the same VM pause."""
    path = Path(path).resolve()
    if path.suffix.lower() != ".png" or fmt not in BPP:
        raise ValueError("expected a PNG path and a supported OSD source format")
    outputs = [path]
    if repeat:
        outputs.append(path.with_name(f"{path.stem}.repeat.png"))
    if any(output.exists() for output in outputs):
        raise FileExistsError("frame output already exists")
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        raw = [Path(tmp) / f"{i}.raw" for i in range(len(outputs))]
        running = qmp.command("query-status")["running"]
        if running:
            qmp.command("stop")
        try:
            state = qmp.command("qom-get", path=DISPLAY, property="display_state")
            active = state["active"]
            if not active:
                raise ValueError("no active R5-F display source")
            for capture in raw:
                qmp.command("qom-set", path=DISPLAY, property="auto_capture",
                            value={"format": fmt, "path": str(capture)})
        finally:
            if running:
                qmp.command("cont")
        width, height = active["width"], active["height"]
        bytes_per_frame = width * height * BPP[fmt]
        for capture, output in zip(raw, outputs, strict=True):
            if capture.stat().st_size != bytes_per_frame:
                raise ValueError("unexpected tightly packed OSD frame length")
            export_frame(capture, output, width, height, fmt, opaque=True)
        stats = frame_stats(rgb_row(raw[0].read_bytes(), fmt), background, threshold)
        stats.update({key: state[key] for key in
                      ("virtual_time_ns", "frame_number", "panel_field_number")})
        stats.update(pixel_format=fmt, png_pixel_format="rgb8", width=width, height=height,
                     active=active, png_path=str(path),
                     png_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        if repeat:
            repeat_sha256 = hashlib.sha256(outputs[1].read_bytes()).hexdigest()
            stats.update(repeat_png_path=str(outputs[1]), repeat_png_sha256=repeat_sha256,
                         same_frame_sha256_match=stats["png_sha256"] == repeat_sha256)
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--format", choices=BPP, default="rgba")
    parser.add_argument("--threshold", type=int, choices=range(256), default=8,
                        metavar="0..255")
    parser.add_argument("--background", type=int, nargs=3, choices=range(256),
                        metavar=("R", "G", "B"), help="modal RGB from the first capture")
    parser.add_argument("--repeat", action="store_true", help="read the same paused frame twice")
    parser.add_argument("png", type=Path)
    args = parser.parse_args()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(str(args.socket))
            with client.makefile("rwb") as stream:
                stats = capture_frame(QMP(stream), args.png, args.background,
                                      threshold=args.threshold, fmt=args.format, repeat=args.repeat)
        print(json.dumps(stats, indent=2))
        return int(args.repeat and not stats["same_frame_sha256_match"])
    except (KeyError, OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    sys.exit(main())
