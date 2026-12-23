"""Generate a stereo pulse fixture or measure levels, clipping and pulse timing."""

import argparse
from array import array
from fractions import Fraction
import json
import math
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryFile
import wave


DEMO_RATE = 48_000
DEMO_LEFT = DEMO_RATE // 10
BLOCK_FRAMES = 16_384


def nonnegative_ms(text):
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError("expected a finite, nonnegative time in ms")
    return value


def generate_demo(path, delay_frames, clip_channel):
    right = DEMO_LEFT + delay_frames
    frame_count = right + DEMO_RATE // 10
    pulse = (24_000, -16_000)
    saturated = (32_767, -32_767)
    left_pulse = saturated if clip_channel == "left" else pulse
    right_pulse = saturated if clip_channel == "right" else pulse
    events = {DEMO_LEFT + i: [sample, 0] for i, sample in enumerate(left_pulse)}
    for i, sample in enumerate(right_pulse):
        events.setdefault(right + i, [0, 0])[1] = sample

    with wave.open(str(path), "wb") as wav:
        wav.setparams((2, 2, DEMO_RATE, frame_count, "NONE", "not compressed"))
        for index in range(0, frame_count, BLOCK_FRAMES):
            frames = min(BLOCK_FRAMES, frame_count - index)
            data = bytearray(frames * 4)
            for event, samples in events.items():
                if index <= event < index + frames:
                    struct.pack_into("<hh", data, (event - index) * 4, *samples)
            wav.writeframesraw(data)

    return dict(status="SIMULATED", file=str(path), sample_rate_hz=DEMO_RATE,
                channel_delay_ms=delay_frames * 1000 / DEMO_RATE,
                impulse_times_ms={"left": DEMO_LEFT * 1000 / DEMO_RATE,
                                  "right": right * 1000 / DEMO_RATE}, clip_channel=clip_channel)


def pcm_samples(data, width):
    if width == 1:
        return [sample - 128 for sample in data]
    if width == 3:
        return [int.from_bytes(data[i:i + 3], "little", signed=True) for i in range(0, len(data), 3)]
    samples = array("h" if width == 2 else "i")
    samples.frombytes(data)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def dbfs(amplitude, full_scale):
    return 20 * math.log10(amplitude / full_scale) if amplitude else None


def measure(wav, *, streamed=False):
    count, rate, width = wav.getnchannels(), wav.getframerate(), wav.getsampwidth()
    if width not in (1, 2, 3, 4) or count < 1 or rate < 1:
        raise ValueError("expected integer PCM audio with a valid sample rate and channel count")
    full_scale = 1 << (width * 8 - 1)
    rail = full_scale - 1
    peaks, squares, clipped = [0] * count, [0] * count, [0] * count
    impulses = [None] * count
    frames = 0
    while data := wav.readframes(BLOCK_FRAMES):
        if len(data) % (count * width):
            raise ValueError("audio ends with an incomplete PCM frame")
        samples = pcm_samples(data, width)
        for channel in range(count):
            peak, square_sum, clips = peaks[channel], squares[channel], clipped[channel]
            for i, sample in enumerate(samples[channel::count], start=frames):
                magnitude = abs(sample)
                # Both signed rails count as clipping and tie for impulse timing.
                if magnitude > peak:
                    if peak < rail:
                        impulses[channel] = i
                    peak = magnitude
                square_sum += sample * sample
                clips += magnitude >= rail
            peaks[channel], squares[channel], clipped[channel] = peak, square_sum, clips
        frames += len(samples) // count

    if not frames or (not streamed and frames != wav.getnframes()):
        raise ValueError("audio is empty or its PCM data is truncated")

    channels = {}
    for i in range(count):
        name = ("left", "right")[i] if i < 2 else f"channel_{i + 1}"
        impulse_ms = None if impulses[i] is None else impulses[i] * 1000 / rate
        channels[name] = dict(peak_dbfs=dbfs(peaks[i], full_scale),
                              rms_dbfs=dbfs(math.sqrt(squares[i] / frames), full_scale),
                              clipped_samples=clipped[i], clipped_fraction=clipped[i] / frames,
                              impulse_time_ms=impulse_ms)
    delay = None
    if count >= 2 and impulses[0] is not None and impulses[1] is not None:
        delay = (impulses[1] - impulses[0]) * 1000 / rate
    return dict(sample_rate_hz=rate, sample_frames=frames, channels=channels, channel_delay_ms=delay)


class _WavePipe:
    """Expose only read: Windows pipe handles can falsely report seekable()."""
    def __init__(self, pipe):
        self.read = pipe.read


def analyze(path):
    if path.suffix.lower() == ".wav":
        with wave.open(str(path), "rb") as wav:
            return measure(wav)
    if path.suffix.lower() not in {".mov", ".mp4"}:
        raise ValueError("expected a WAV, MOV or MP4 file")

    # A streaming WAV header carries the original sample rate and channel count.
    command = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path.resolve()),
               "-map", "0:a:0", "-c:a", "pcm_s16le", "-f", "wav", "pipe:1"]
    with TemporaryFile() as stderr, subprocess.Popen(command, stdout=subprocess.PIPE, stderr=stderr) as run:
        problem = None
        try:
            with wave.open(_WavePipe(run.stdout), "rb") as wav:
                result = measure(wav, streamed=True)
        except (EOFError, ValueError, wave.Error) as error:
            problem = error
            run.stdout.close()
        if run.wait():
            stderr.seek(0)
            message = stderr.read().decode(errors="replace").strip()
            raise ValueError(message or "ffmpeg could not decode an audio track")
        if problem is not None:
            raise problem
        return result


def audio_start_ms(path):
    if path.suffix.lower() == ".wav":
        return 0.0
    command = ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
               "stream=start_time:format=start_time", "-of", "json", str(path.resolve())]
    run = subprocess.run(command, capture_output=True, text=True)
    if run.returncode:
        raise ValueError(run.stderr.strip() or "ffprobe could not read media timestamps")
    try:
        metadata = json.loads(run.stdout)
        stream_start = Fraction(metadata["streams"][0]["start_time"])
        media_start = Fraction(metadata["format"]["start_time"])
    except (IndexError, KeyError, TypeError, ValueError) as error:
        raise ValueError("audio track or media start timestamp unavailable") from error
    return float((stream_start - media_start) * 1000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo-pulse", help="generate a stereo 48 kHz 16-bit PCM WAV")
    demo.add_argument("out", type=Path, metavar="OUT.wav")
    demo.add_argument("--delay-ms", type=nonnegative_ms, default=25.0)
    demo.add_argument("--clip-ch", choices=("left", "right", "none"), default="left")
    check = commands.add_parser("analyze", help="measure integer PCM WAV or the first audio track in MOV/MP4")
    check.add_argument("media", type=Path, metavar="MEDIA")
    check.add_argument("--video-flash-ms", type=nonnegative_ms,
                       help="flash time from media start; offset is left audio minus flash")
    check.add_argument("--simulated", action="store_true")
    args = parser.parse_args()

    try:
        if args.command == "demo-pulse":
            max_delay_frames = ((2**32 - 1 - 36) // 4) - 2 * DEMO_LEFT
            if args.delay_ms > max_delay_frames * 1000 / DEMO_RATE:
                demo.error("--delay-ms exceeds the WAV size limit")
            result = generate_demo(args.out, round(args.delay_ms * DEMO_RATE / 1000), args.clip_ch)
        else:
            result = analyze(args.media)
            result["status"] = "SIMULATED" if args.simulated else "OFFLINE_VERIFIED"
            if args.video_flash_ms is not None:
                left = result["channels"]["left"]["impulse_time_ms"]
                start = audio_start_ms(args.media)
                result["av_offset_ms"] = None if left is None else left + start - args.video_flash_ms
    except (EOFError, OSError, ValueError, wave.Error) as error:
        parser.exit(1, f"{parser.prog}: {error or 'incomplete WAV header'}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
