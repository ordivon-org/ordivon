from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ordivon_studio.qc import measure_loudness, validate_loudness, validate_video_probe

GOOD_VIDEO = {
    "codec_type": "video",
    "codec_name": "h264",
    "width": 1920,
    "height": 1080,
    "pix_fmt": "yuv420p",
    "avg_frame_rate": "30/1",
    "color_space": "bt709",
    "color_transfer": "bt709",
    "color_primaries": "bt709",
    "color_range": "tv",
}
GOOD_AUDIO = {
    "codec_type": "audio",
    "codec_name": "aac",
    "sample_rate": "48000",
    "channels": 1,
    "channel_layout": "mono",
}
GOOD_PROBE = {"streams": [GOOD_VIDEO]}
GOOD_AV_PROBE = {"streams": [GOOD_VIDEO, GOOD_AUDIO]}


class VideoQcTests(unittest.TestCase):
    def test_video_probe_profile_contract_matrix(self) -> None:
        video_profile = dict(
            width=1920, height=1080, frame_rate="30/1", codec="h264",
            pixel_format="yuv420p", color_space="bt709", color_range="tv",
            expect_audio=False,
        )
        audio_profile = dict(
            expect_audio=True, audio_stream_count=1, audio_codec="aac",
            audio_sample_rate=48000, audio_channels=1, audio_channel_layout="mono",
        )
        wrong_audio = {"streams": [
            GOOD_VIDEO,
            {**GOOD_AUDIO, "sample_rate": "44100", "channels": 2, "channel_layout": "stereo"},
        ]}
        wrong_color = {"streams": [
            {**GOOD_VIDEO, "pix_fmt": "yuvj420p", "color_space": "bt470bg"},
            {"codec_type": "audio", "codec_name": "aac"},
        ]}
        for name, probe, overrides, expected_errors in (
            ("motion", GOOD_PROBE, {}, ()),
            ("bound_audio", GOOD_AV_PROBE, audio_profile, ()),
            ("wrong_audio", wrong_audio, audio_profile, ("sample_rate", "channels", "channel_layout")),
            ("wrong_color_audio", wrong_color, {}, ("pix_fmt", "color_space", "no audio")),
            ("contradictory_profile", GOOD_PROBE, {"audio_sample_rate": 48000},
             ("require expect_audio=True",)),
        ):
            with self.subTest(profile=name):
                errors = validate_video_probe(probe, **(video_profile | overrides))
                if expected_errors:
                    for field in expected_errors:
                        self.assertTrue(any(field in error for error in errors), errors)
                else:
                    self.assertEqual(errors, [])


class LoudnessQcTests(unittest.TestCase):
    def test_nonfinite_delivery_profile_cannot_be_accepted(self) -> None:
        measurement = {"integratedLoudnessLufs": -20.0, "truePeakDbtp": -2.0}
        for name, limits in {
            "target_nan": {"target_lufs": float("nan")},
            "tolerance_nan": {"target_lufs": -23.0, "tolerance_lu": float("nan")},
            "tolerance_inf": {"target_lufs": -23.0, "tolerance_lu": float("inf")},
            "peak_nan": {"max_true_peak_dbtp": float("nan")},
            "peak_inf": {"max_true_peak_dbtp": float("inf")},
        }.items():
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "finite"):
                    validate_loudness(measurement, **limits)

    def test_profile_target_is_explicit_not_global(self) -> None:
        measurement = {
            "integratedLoudnessLufs": -20.5,
            "truePeakDbtp": -2.2,
            "loudnessRangeLu": 3.0,
            "thresholdLufs": -30.5,
        }
        self.assertEqual(
            validate_loudness(
                measurement,
                target_lufs=-20.0,
                tolerance_lu=1.0,
                max_true_peak_dbtp=-1.0,
            ),
            [],
        )
        errors = validate_loudness(
            measurement,
            target_lufs=-23.0,
            tolerance_lu=1.0,
            max_true_peak_dbtp=-3.0,
        )
        self.assertTrue(any("integrated loudness" in error for error in errors))
        self.assertTrue(any("true peak" in error for error in errors))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is required for real loudness measurement")
    def test_real_ffmpeg_loudness_measurement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tone.wav"
            result = subprocess.run(
                [
                    shutil.which("ffmpeg") or "/usr/bin/ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=1000:sample_rate=48000:duration=2",
                    "-c:a",
                    "pcm_s24le",
                    str(path),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            measurement = measure_loudness(path, shutil.which("ffmpeg") or "/usr/bin/ffmpeg")
            self.assertTrue(measurement["integratedLoudnessLufs"] < 0)
            self.assertTrue(measurement["truePeakDbtp"] <= 0)


if __name__ == "__main__":
    unittest.main()
