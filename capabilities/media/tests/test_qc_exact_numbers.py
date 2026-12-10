"""Exact mechanical numeric semantics independent of native spelling."""
from __future__ import annotations

import unittest

from hypothesis import example, given, settings
from hypothesis import strategies as st
from test_qc import GOOD_AUDIO, GOOD_VIDEO

from ordivon_studio.qc import validate_video_probe
from ordivon_studio.qc_numeric import rates_equal


class ExactQcNumbersTests(unittest.TestCase):
    @settings(max_examples=300, derandomize=True, database=None)
    @given(
        numerator=st.integers(1, 10**18),
        denominator=st.integers(1, 10**18),
        scale=st.integers(1, 10**18),
        other_numerator=st.integers(1, 10**18),
        other_denominator=st.integers(1, 10**18),
    )
    @example(numerator=30000, denominator=1001, scale=1,
             other_numerator=30, other_denominator=1)
    @example(numerator=30000, denominator=1001, scale=2,
             other_numerator=30000, other_denominator=1001)
    @example(numerator=30000, denominator=1001, scale=17,
             other_numerator=30000, other_denominator=1001)
    @example(numerator=30000, denominator=1001, scale=100000000000000003,
             other_numerator=30000, other_denominator=1001)
    def test_rational_scale_metamorphism(
        self, numerator, denominator, scale, other_numerator, other_denominator
    ):
        original = f"{numerator}/{denominator}"
        equivalent = f"{numerator * scale}/{denominator * scale}"
        adjacent = f"{numerator * scale + 1}/{denominator * scale}"
        other = f"{other_numerator}/{other_denominator}"
        expected = numerator * other_denominator == other_numerator * denominator
        self.assertTrue(rates_equal(original, equivalent))
        self.assertTrue(rates_equal(equivalent, original))
        self.assertFalse(rates_equal(original, adjacent))
        self.assertFalse(rates_equal(adjacent, original))
        self.assertEqual(rates_equal(original, other), expected)
        self.assertEqual(rates_equal(other, equivalent), expected)

    def test_invalid_rate_representation(self):
        for invalid in (None, True, 30, "0/0", "30/0", "-30/1", "30.0", "", "3e1/1"):
            self.assertFalse(rates_equal(invalid, "30/1"))
            self.assertFalse(rates_equal("30/1", invalid))

    def test_public_qc_never_truncates_audio_integer_or_accepts_boolean_width(self):
        options = dict(width=1920, height=1080, frame_rate="60/2", codec="h264",
                       pixel_format="yuv420p", color_space="bt709", color_range="tv",
                       expect_audio=True, audio_sample_rate=48000, audio_channels=1)
        for field, invalid in (("sample_rate", 48000.9), ("channels", 1.9),
                               ("channels", True), ("sample_rate", "48000.0")):
            with self.subTest(field=field, invalid=invalid):
                errors = validate_video_probe({"streams": [GOOD_VIDEO, {**GOOD_AUDIO, field: invalid}]}, **options)
                self.assertTrue(any(field in error for error in errors), errors)
        self.assertEqual(validate_video_probe({"streams": [GOOD_VIDEO, GOOD_AUDIO]}, **options), [])
        options["width"] = 1
        self.assertTrue(validate_video_probe({"streams": [{**GOOD_VIDEO, "width": True}, GOOD_AUDIO]}, **options))
