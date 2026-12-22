"""End-to-end tests for pulse measurements and fixed-rate capture budgets."""

import json
import math
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import wave


ROOT = Path(__file__).resolve().parent


class CliTests(unittest.TestCase):
    def cli(self, script, *args, code=0):
        run = subprocess.run([sys.executable, "-B", ROOT / script, *args], text=True,
                             capture_output=True, timeout=20)
        self.assertEqual(run.returncode, code, (run.stdout, run.stderr))
        self.assertNotIn("Traceback", run.stderr)
        if code:
            self.assertEqual(run.stdout, "")
            self.assertTrue(run.stderr)
            return None
        self.assertEqual(run.stderr, "")
        return json.loads(run.stdout)


class AudioTests(CliTests):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def audio(self, *args, code=0):
        return self.cli("audio_sync.py", *args, code=code)

    def ffmpeg(self, *args):
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args], check=True, timeout=20)

    def test_wav_pulse_and_exact_clipping(self):
        wav = self.directory / "pulse.wav"
        demo = self.audio("demo-pulse", wav)
        self.assertEqual(demo["status"], "SIMULATED")
        self.assertEqual(demo["channel_delay_ms"], 25)
        self.assertEqual(demo["impulse_times_ms"], {"left": 100, "right": 125})

        with wave.open(str(wav), "rb") as fixture:
            self.assertEqual((fixture.getframerate(), fixture.getnchannels(), fixture.getsampwidth()),
                             (48000, 2, 2))
            fixture.setpos(4800)
            self.assertEqual(struct.unpack("<hhhh", fixture.readframes(2)), (32767, 0, -32767, 0))
        other = self.directory / "repeat.wav"
        self.audio("demo-pulse", other)
        self.assertEqual(wav.read_bytes(), other.read_bytes())

        result = self.audio("analyze", wav, "--simulated", "--video-flash-ms", "90")
        self.assertEqual(result["status"], "SIMULATED")
        self.assertEqual(result["channel_delay_ms"], 25)
        self.assertEqual(result["av_offset_ms"], 10)
        left, right = (result["channels"][key] for key in ("left", "right"))
        self.assertEqual((left["impulse_time_ms"], right["impulse_time_ms"]), (100, 125))
        self.assertEqual((left["clipped_samples"], right["clipped_samples"]), (2, 0))
        self.assertEqual(left["clipped_fraction"], 2 / result["sample_frames"])
        self.assertEqual(right["clipped_fraction"], 0)
        self.assertAlmostEqual(left["peak_dbfs"], 20 * math.log10(32767 / 32768))
        right_rms = math.sqrt((24000**2 + 16000**2) / result["sample_frames"])
        self.assertAlmostEqual(right["rms_dbfs"], 20 * math.log10(right_rms / 32768))

    def test_clip_selection_and_sample_quantization(self):
        wav = self.directory / "pulse.wav"
        for channel, delay, frames, clips in [("right", "300.126", 14406, (0, 2)),
                                               ("none", "0", 0, (0, 0))]:
            with self.subTest(channel=channel):
                self.audio("demo-pulse", wav, "--clip-ch", channel, "--delay-ms", delay)
                result = self.audio("analyze", wav)
                self.assertEqual(result["status"], "OFFLINE_VERIFIED")
                self.assertEqual(result["channel_delay_ms"], frames * 1000 / 48000)
                self.assertEqual(tuple(c["clipped_samples"] for c in result["channels"].values()), clips)

    def test_mov_with_video_preserves_both_pcm_channels(self):
        wav, mov = (self.directory / name for name in ("pulse.wav", "pulse.mov"))
        self.audio("demo-pulse", wav, "--delay-ms", "12.5", "--clip-ch", "right")
        self.ffmpeg("-f", "lavfi", "-i", "color=size=32x32:rate=25:duration=0.4",
                    "-i", wav, "-map", "0:v", "-map", "1:a", "-c:v", "mpeg4", "-c:a", "pcm_s16le", mov)
        raw = self.audio("analyze", wav, "--video-flash-ms", "110")
        wrapped = self.audio("analyze", mov, "--video-flash-ms", "110")
        self.assertEqual(wrapped, raw)
        self.assertEqual(wrapped["channel_delay_ms"], 12.5)
        self.assertEqual(wrapped["channels"]["right"]["clipped_samples"], 2)
        self.assertEqual(wrapped["av_offset_ms"], -10)

    def test_offset_audio_track_in_mp4_uses_media_timeline(self):
        wav, mp4 = (self.directory / name for name in ("pulse.wav", "offset.mp4"))
        self.audio("demo-pulse", wav)
        self.ffmpeg("-f", "lavfi", "-i", "color=size=32x32:rate=25:duration=0.5",
                    "-itsoffset", "0.15", "-i", wav, "-map", "0:v", "-map", "1:a",
                    "-c:v", "mpeg4", "-c:a", "alac", mp4)
        result = self.audio("analyze", mp4, "--video-flash-ms", "200")
        self.assertEqual(result["channels"]["left"]["impulse_time_ms"], 100)
        self.assertEqual(result["channel_delay_ms"], 25)
        self.assertEqual(result["av_offset_ms"], 50)

    def test_native_pcm_silence_and_negative_rail(self):
        wav = self.directory / "pcm24.wav"
        with wave.open(str(wav), "wb") as fixture:
            fixture.setparams((2, 3, 96000, 0, "NONE", "not compressed"))
            fixture.writeframes(b"".join(value.to_bytes(3, "little", signed=True)
                                          for value in (0, 0, -(2**23), 0, 2**23 - 1, 0)))
        result = self.audio("analyze", wav)
        self.assertEqual(result["sample_rate_hz"], 96000)
        self.assertEqual(result["channels"]["left"]["peak_dbfs"], 0)
        self.assertEqual(result["channels"]["left"]["clipped_samples"], 2)
        self.assertIsNone(result["channels"]["right"]["rms_dbfs"])
        self.assertIsNone(result["channels"]["right"]["impulse_time_ms"])
        self.assertIsNone(result["channel_delay_ms"])

    def test_media_errors_exit_one(self):
        wav, mov, corrupt = (self.directory / name for name in ("pulse.wav", "silent.mov", "broken.mp4"))
        self.audio("analyze", wav, code=1)
        self.audio("demo-pulse", wav)
        wav.write_bytes(wav.read_bytes()[:-4])
        self.audio("analyze", wav, code=1)
        self.ffmpeg("-f", "lavfi", "-i", "color=size=32x32:rate=25:duration=0.1", "-c:v", "mpeg4", mov)
        self.audio("analyze", mov, code=1)
        corrupt.write_bytes(b"not a media container")
        self.audio("analyze", corrupt, code=1)

    def test_bad_audio_arguments_exit_two(self):
        wav = self.directory / "pulse.wav"
        for flag, value in [("--delay-ms", "nan"), ("--delay-ms", "-1"), ("--clip-ch", "both")]:
            with self.subTest(flag=flag, value=value):
                self.audio("demo-pulse", wav, flag, value, code=2)
        self.audio("analyze", wav, "--video-flash-ms", "inf", code=2)
        self.assertFalse(wav.exists())


class BudgetTests(CliTests):
    def budget(self, *args, code=0):
        return self.cli("capture_budget.py", *args, code=code)

    def test_burst_fills_buffer_then_slows_and_drains(self):
        result = self.budget("burst", "--fps", "10", "--frame-mb", "10", "--buffer-mb", "30",
                             "--card-write-mbs", "50", "--shots", "8")
        self.assertEqual(result["status"], "SIMULATED")
        self.assertEqual(result["shots"], 8)
        self.assertEqual(result["full_speed_shots"], 5)
        self.assertEqual(result["full_speed_time_s"], 0.5)
        self.assertEqual(result["steady_fps"], 5)
        self.assertEqual(result["duration_s"], 1.1)
        self.assertTrue(result["buffer_filled"])
        self.assertEqual(result["peak_buffer_mb"], 30)
        self.assertEqual(result["drain_time_s"], 0.6)
        self.assertEqual(result["total_write_mb"], 80)
        self.assertEqual(result["total_write_mib"], 80_000_000 / 2**20)

    def test_burst_ends_before_buffer_is_full(self):
        result = self.budget("burst", "--fps", "10", "--raw-mb", "8", "--jpeg-mb", "2",
                             "--buffer-frames", "3", "--card-write-mbs", "50", "--shots", "3")
        self.assertEqual(result["full_speed_shots"], 3)
        self.assertFalse(result["buffer_filled"])
        self.assertEqual(result["peak_buffer_mb"], 20)
        self.assertEqual(result["drain_time_s"], 0.4)

    def test_burst_duration_accounts_for_writing_after_last_frame(self):
        base = ("burst", "--fps", "10", "--frame-mb", "10", "--buffer-mb", "30")
        result = self.budget(*base, "--card-write-mbs", "50", "--duration-s", "1.02")
        self.assertEqual((result["shots"], result["full_speed_shots"], result["pending_buffer_mb"]), (7, 5, 24))
        self.assertEqual(result["drain_time_s"], 0.48)
        result = self.budget(*base, "--card-write-mbs", "100", "--duration-s", "0.39")
        self.assertEqual((result["shots"], result["full_speed_shots"], result["steady_fps"]), (3, 3, 10))
        self.assertEqual(result["peak_buffer_mb"], 10)
        self.assertEqual(result["drain_time_s"], 0.01)

    def test_manual_record_payload_and_overhead(self):
        result = self.budget("record", "--video-mbps", "200", "--duration-s", "60",
                             "--card-free-gb", "1", "--battery-wh", "72", "--power-w", "12")
        self.assertEqual(result["status"], "SIMULATED")
        self.assertEqual(result["video_payload_bytes"], 1_500_000_000)
        self.assertEqual(result["video_payload_gb"], 1.5)
        self.assertEqual(result["video_payload_gib"], 1_500_000_000 / 2**30)
        self.assertEqual(result["estimated_total_bytes"], 1_541_750_400)
        self.assertEqual(result["space_limit_s"], 1_000_000_000 / 25_695_840)
        self.assertEqual(result["battery_limit_s"], 21600)
        self.assertIsNone(result["clip_limit_s"])
        self.assertEqual(result["bottleneck"], "space")
        self.assertEqual((result["thermal_status"], result["vbr_status"]), ("NOT_RUN", "NOT_RUN"))

    def test_mode_record_clip_limits_and_override(self):
        result = self.budget("record", "--s1-mode", "mov-6k", "--firmware", "2.0", "--sfu2",
                             "--region", "NA", "--system", "NTSC", "--s1-fps", "24", "--s1-area", "FULL",
                             "--duration-s", "1200", "--card-free-gb", "128", "--battery-wh", "72", "--power-w", "12")
        self.assertEqual(result["video_mbps"], 200)
        self.assertEqual(result["clip_limit_s"], 900)
        self.assertEqual(result["max_continuous_s"], 900)
        self.assertEqual(result["clip_limit_source"], "shooting_modes.py:reason")
        self.assertEqual(result["bottleneck"], "clip_limit")
        base = ("record", "--s1-mode", "mp4-4k-fast", "--region", "EU", "--system", "PAL",
                "--s1-area", "APS-C", "--s1-fps", "50", "--duration-s", "60")
        self.assertEqual(self.budget(*base)["clip_limit_s"], 1799)
        override = self.budget(*base, "--clip-limit-s", "120")
        self.assertEqual((override["clip_limit_s"], override["clip_limit_source"]), (120, "argument"))

    def test_mode_misses_and_bad_budget_arguments(self):
        self.budget("record", "--s1-mode", "mov-6k", "--duration-s", "60", code=1)
        self.budget("record", "--s1-mode", "mov-6k", "--sfu2", "--s1-area", "APS-C", "--duration-s", "60", code=1)
        self.budget("record", "--s1-mode", "mov-6k", "--firmware", "oops", "--duration-s", "60", code=2)
        self.budget("record", "--s1-mode", "mov-6k", "--s1-fps", "-1", "--duration-s", "60", code=2)
        self.budget("burst", "--fps", "10", "--raw-mb", "8", "--buffer-frames", "3", "--card-write-mbs", "50",
                    "--shots", "1", code=2)
        self.budget("burst", "--fps", "10", "--frame-mb", "10", "--buffer-frames", "3", "--card-write-mbs", "0",
                    "--shots", "1", code=2)
        for flag, value in [("--duration-s", "inf"), ("--audio-kbps", "-1"), ("--overhead-pct", "nan"),
                            ("--card-free-gb", "-2"), ("--clip-limit-s", "0"), ("--battery-wh", "1")]:
            with self.subTest(flag=flag, value=value):
                self.budget("record", "--video-mbps", "200", "--duration-s", "60", flag, value, code=2)


if __name__ == "__main__":
    unittest.main()
