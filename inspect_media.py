"""Report container and stream metadata using ffprobe and compare specified expectations."""

import argparse
from fractions import Fraction
import json
from pathlib import Path
import re
import subprocess

from shooting_modes import AREAS, REGIONS, SYSTEMS, VERSIONS, query_modes


CARD_CODECS = {"MOV HEVC": "hevc", "MP4 HEVC": "hevc", "MOV AVC": "h264",
               "MP4 AVC": "h264", "AVCHD AVC": "h264"}
NTSC_RATES = {"24": Fraction(24000, 1001), "30": Fraction(30000, 1001), "60": Fraction(60000, 1001)}
CHROMA_SAMPLING = {(1, 1): "4:2:0", (1, 0): "4:2:2"}


def select_mode(parser, args):
    if args.s1_mode is None:
        if any(value is not None for value in (args.s1_fps, args.s1_area, args.s1_tb)):
            parser.error("--s1-fps, --s1-area and --s1-tb require --s1-mode")
        return None
    if not args.s1_mode:
        parser.error("--s1-mode requires a nonempty mode ID")
    try:
        matches = query_modes(firmware=args.firmware, sfu2=args.sfu2, region=args.region,
                              system=args.system, mode=args.s1_mode, fps=args.s1_fps, area=args.s1_area)["modes"]
    except ValueError as error:
        parser.error(str(error))
    if not matches:
        parser.error(f"--s1-mode {args.s1_mode!r}: no documented mode matches the firmware, SFU2 and recording conditions")
    if len(matches) != 1:
        parser.error(f"--s1-mode {args.s1_mode!r} is ambiguous; refine the recording conditions")
    mode = matches[0]
    if mode["path"] != "card" and not args.allow_external_mode:
        parser.error(f"--s1-mode {args.s1_mode!r} uses external path {mode['path']!r}; the recorder determines "
                     "the container and codec. Use --allow-external-mode to check only size and frame rate by default")
    if len(mode["fps"]) != 1:
        rates = ", ".join(rate["capture"] for rate in mode["fps"])
        parser.error(f"--s1-mode {args.s1_mode!r} matches multiple capture rates ({rates}); specify --s1-fps")
    return mode


def pixel_format_checks(primary, formats, mode):
    pix_fmt = primary.get("pix_fmt")
    descriptor = next((fmt for fmt in formats if fmt["name"] == pix_fmt), {})
    components = descriptor.get("components", [])
    chroma = (descriptor.get("log2_chroma_w"), descriptor.get("log2_chroma_h"))
    sampling = CHROMA_SAMPLING.get(chroma)
    # HEVC can omit bits_per_raw_sample even when the decoded pixel format is known.
    bits = primary.get("bits_per_raw_sample")
    if bits is None and components:
        bits = str(components[0]["bit_depth"])
    if mode["sampling"] != sampling:
        yield dict(field="pix_fmt", expected=mode["sampling"], actual=pix_fmt)
    if mode["bits"] != bits:
        yield dict(field="bits_per_raw_sample", expected=mode["bits"], actual=bits)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("file", type=Path)
    p.add_argument("--expect-size", help="primary video, e.g. 3840x2160")
    p.add_argument("--expect-fps", help="average file frame rate, e.g. 30000/1001")
    p.add_argument("--expect-codec", help="primary video codec name as reported by ffprobe")
    p.add_argument("--expect-transfer", help="primary video transfer tag, e.g. bt709")
    p.add_argument("--expect-audio", help="required audio codec on at least one track")
    p.add_argument("--expect-timecode", help="required start-timecode tag")
    p.add_argument("--s1-mode", help="exact DC-S1 mode ID from the table")
    p.add_argument("--firmware", choices=VERSIONS, default="2.4")
    p.add_argument("--sfu2", action="store_true", help="body already has DMW-SFU2 activated")
    p.add_argument("--region", choices=REGIONS, default="NA")
    p.add_argument("--system", choices=SYSTEMS)
    p.add_argument("--s1-fps", help="nominal capture fps, e.g. 24 or 180")
    p.add_argument("--s1-area", choices=AREAS)
    p.add_argument("--s1-tb", choices=("exact", "ntsc"),
                   help="use integer rates for nominal 24/30/60 (default: exact), or use 1000/1001 rates")
    p.add_argument("--allow-external-mode", action="store_true",
                   help="allow recorder files; derive only size and frame rate from the mode")
    a = p.parse_args()
    if a.expect_size and not re.fullmatch(r"[1-9][0-9]*x[1-9][0-9]*", a.expect_size):
        p.error("expect-size must be WIDTHxHEIGHT")
    try:
        fps = Fraction(a.expect_fps) if a.expect_fps else None
        if fps is not None and fps <= 0:
            p.error("expected fps must be positive")
    except (ValueError, ZeroDivisionError):
        p.error("expected fps must be a positive rate or fraction")
    mode = select_mode(p, a)
    expected_mode = None
    card_mode = mode is not None and mode["path"] == "card"
    size, codec = a.expect_size, a.expect_codec
    if mode is not None:
        rate, = mode["fps"]
        capture, output = rate["capture"], rate["output"]
        expected_mode = dict(id=mode["id"], path=mode["path"], capture_fps=capture, output_fps=output,
                             area=a.s1_area or mode["area"], sampling=mode["sampling"],
                             bits=mode["bits"], mbps=mode["mbps"])
        if capture != output:
            expected_mode["note"] = f"Silent high-speed recording: captures {capture} fps, plays at {output} fps"
        if size is None:
            size = mode["resolution"].replace("×", "x")
        if codec is None and card_mode:
            codec = CARD_CODECS[mode["codec"]]
        if fps is None:
            if output == "23.98":
                fps = NTSC_RATES["24"]
            elif a.s1_tb == "ntsc" and output in NTSC_RATES:
                fps = NTSC_RATES[output]
            else:
                fps = Fraction(output)
    probe = ["ffprobe", "-v", "error", "-show_streams", "-show_format"]
    if card_mode:
        probe.append("-show_pixel_formats")
    try:
        run = subprocess.run([*probe, "-of", "json", str(a.file.resolve())], capture_output=True, check=True)
        metadata = json.loads(run.stdout)
    except subprocess.CalledProcessError as error:
        p.exit(1, error.stderr.decode(errors="replace"))
    except (OSError, ValueError) as error:
        p.exit(1, f"{error}\n")
    streams, fmt = metadata["streams"], metadata["format"]
    videos = [s for s in streams if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")]
    audios = [s for s in streams if s["codec_type"] == "audio"]
    video_fields = ("index", "codec_name", "width", "height", "avg_frame_rate", "r_frame_rate",
                    "pix_fmt", "bits_per_raw_sample", "color_range", "color_space", "color_transfer",
                    "color_primaries", "bit_rate")
    audio_fields = ("index", "codec_name", "channels", "channel_layout", "sample_rate", "bits_per_sample")
    codes = sorted({v for s in [fmt, *streams] for k, v in s.get("tags", {}).items() if k.lower() == "timecode"})
    primary = videos[0] if videos else {}
    actual_fps = primary.get("avg_frame_rate")
    issues = []
    comparisons = [
        ("size", size, f"{primary.get('width')}x{primary.get('height')}" if videos else None),
        ("codec", codec, primary.get("codec_name")),
        ("transfer", a.expect_transfer, primary.get("color_transfer")),
    ]
    for field, expected, actual in comparisons:
        if expected is not None and expected != actual:
            issues.append(dict(field=field, expected=expected, actual=actual))
    if fps is not None:
        observed_fps = Fraction(actual_fps) if actual_fps and actual_fps != "0/0" else None
        if observed_fps != fps:
            issue = dict(field="avg_frame_rate", expected=str(fps), actual=actual_fps)
            if expected_mode and {fps, observed_fps} == {24, NTSC_RATES["24"]}:
                issue["hint"] = "24 fps and 24000/1001 fps (23.98) are distinct frame rates"
            issues.append(issue)
    if card_mode:
        issues.extend(pixel_format_checks(primary, metadata["pixel_formats"], mode))
    codecs = [s.get("codec_name") for s in audios]
    if a.expect_audio and a.expect_audio not in codecs:
        issues.append(dict(field="audio_codec", expected=a.expect_audio, actual=codecs))
    if a.expect_timecode and a.expect_timecode not in codes:
        issues.append(dict(field="timecode", expected=a.expect_timecode, actual=codes))
    result = dict(file=a.file.name, format=fmt.get("format_name"), duration_s=fmt.get("duration"),
                  video=[{k: s.get(k) for k in video_fields} for s in videos],
                  audio=[{k: s.get(k) for k in audio_fields} for s in audios], timecodes=codes,
                  mismatches=issues)
    if expected_mode is not None:
        result["expected_mode"] = expected_mode
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if issues:
        p.exit(1, f"{len(issues)} metadata mismatch(es)\n")


if __name__ == "__main__":
    main()
