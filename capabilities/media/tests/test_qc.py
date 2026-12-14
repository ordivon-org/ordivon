from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from itertools import product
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
        video_changes = {
            "codec_name": "other", "width": 1280, "height": 720,
            "pix_fmt": "yuvj420p", "color_space": "bt470bg",
            "color_transfer": "bt470bg", "color_primaries": "bt470bg",
            "color_range": "pc", "avg_frame_rate": "25/1",
        }
        audio_changes = {
            "codec_name": "other", "sample_rate": "44100",
            "channels": 2, "channel_layout": "stereo",
        }
        def verify(video, audio, profile):
            return validate_video_probe(
                {"streams": [video] + ([] if audio is None else [audio])}, **profile
            )

        unexpected_audio = verify(GOOD_VIDEO, GOOD_AUDIO, video_profile)
        self.assertEqual(len(unexpected_audio), 1)

        # Fieldwise independence: each altered field alone violates exactly
        # one obligation; simultaneous changes must equal their union.
        for good, changes, profile, is_video in (
            (GOOD_VIDEO, video_changes, video_profile, True),
            (GOOD_AUDIO, audio_changes, video_profile | audio_profile, False),
        ):
            singles = {}
            for field, bad in changes.items():
                mutated = good | {field: bad}
                observed = verify(mutated, None, profile) if is_video else verify(GOOD_VIDEO, mutated, profile)
                self.assertEqual(len(observed), 1, field)
                singles[field] = observed[0]
            self.assertEqual(len(set(singles.values())), len(singles))
            for mask in product((False, True), repeat=len(changes)):
                selected = {field: bad for (field, bad), enabled in zip(changes.items(), mask, strict=True) if enabled}
                mutated = good | selected
                observed = verify(mutated, None, profile) if is_video else verify(GOOD_VIDEO, mutated, profile)
                expected = [singles[field] for field in selected]
                self.assertCountEqual(observed, expected)
                if is_video:
                    self.assertCountEqual(
                        verify(mutated, GOOD_AUDIO, profile), expected + unexpected_audio
                    )
        self.assertEqual(verify(GOOD_VIDEO, GOOD_AUDIO, video_profile | audio_profile), [])
        self.assertEqual(len(verify(GOOD_VIDEO, None, video_profile | {"audio_sample_rate": 48000})), 1)
        self.assertEqual(len(verify(GOOD_VIDEO, None, video_profile | audio_profile)), 3)


class LoudnessQcTests(unittest.TestCase):
    def test_invalid_profile_partition_is_rejected(self) -> None:
        measurement = {"integratedLoudnessLufs": -20.0, "truePeakDbtp": -2.0}
        for field, invalid in (
            (field, value)
            for field in ("target_lufs", "tolerance_lu", "max_true_peak_dbtp")
            for value in (float("nan"), float("inf"), -float("inf"))
        ):
            with self.subTest(field=field, invalid=invalid):
                with self.assertRaises(ValueError):
                    validate_loudness(measurement, **{field: invalid})
        with self.assertRaises(ValueError):
            validate_loudness(measurement, tolerance_lu=-1)

    def test_selected_loudness_predicates_factor_over_measurements(self) -> None:
        integrated_values = (-25., -24., -23., -22., -21., None,
                             float("nan"), float("inf"), -float("inf"))
        peak_values = (-3., -2., -1., None, float("nan"), float("inf"), -float("inf"))
        for integrated, peak, target_selected, peak_selected, tolerance in product(
            integrated_values, peak_values, (False, True), (False, True), (0., 1., 2.)
        ):
            measurement = {}
            if integrated is not None:
                measurement["integratedLoudnessLufs"] = integrated
            if peak is not None:
                measurement["truePeakDbtp"] = peak
            # Independent interval predicates on exactly representable integer-valued
            # binary64 inputs; NaN and infinities are outside these finite intervals.
            integrated_ok = integrated is not None and -23. - tolerance <= integrated <= -23. + tolerance
            peak_ok = peak is not None and peak != -float("inf") and peak <= -2.
            target = -23. if target_selected else None
            limit = -2. if peak_selected else None
            left = validate_loudness(measurement, target_lufs=target, tolerance_lu=tolerance)
            right = validate_loudness(measurement, max_true_peak_dbtp=limit, tolerance_lu=tolerance)
            combined = validate_loudness(
                measurement, target_lufs=target, tolerance_lu=tolerance,
                max_true_peak_dbtp=limit,
            )
            with self.subTest(integrated=integrated, peak=peak, target=target, limit=limit, tolerance=tolerance):
                self.assertEqual(len(left), int(target_selected and not integrated_ok))
                self.assertEqual(len(right), int(peak_selected and not peak_ok))
                self.assertEqual(combined, left + right)

    def test_loudness_profile_translation_invariance(self) -> None:
        # A common translation is exact for these binary fractions.
        for offset, deviation, peak_delta in product(
            (-32., -3., 0., 12.), (-2., -1., 0., 0.5, 1., 2.), (-1., 0., 1.)
        ):
            measurement = {"integratedLoudnessLufs": -20. + offset + deviation,
                           "truePeakDbtp": -2. + offset + peak_delta}
            expected = int(abs(deviation) > 1.) + int(peak_delta > 0.)
            self.assertEqual(
                len(validate_loudness(measurement, target_lufs=-20. + offset,
                                      tolerance_lu=1., max_true_peak_dbtp=-2. + offset)),
                expected,
            )

        # Keep the original cross-profile case without any message-substring oracle.
        measurement = {"integratedLoudnessLufs": -20.5, "truePeakDbtp": -2.2,
                       "loudnessRangeLu": 3.0, "thresholdLufs": -30.5}
        for target, limit, expected in ((-20., -1., 0), (-23., -3., 2)):
            self.assertEqual(
                len(validate_loudness(measurement, target_lufs=target,
                                      tolerance_lu=1., max_true_peak_dbtp=limit)),
                expected,
            )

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
