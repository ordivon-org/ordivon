from __future__ import annotations

import unittest
from fractions import Fraction
from itertools import product

from hypothesis import example, given, settings
from hypothesis import strategies as st

from ordivon_studio.models import _validator
from ordivon_studio.timed_text import (
    CueIntervalCollapsed,
    DeliveryIssueCode,
    export_srt,
    export_webvtt,
    validate_timed_text_delivery,
)

DOCUMENT = {
    "language": "en",
    "timeBase": {"ticksPerSecond": 1000},
    "cues": [
        {
            "id": "cue-1",
            "startTick": 0,
            "endTick": 1250,
            "text": "First",
            "status": "locked",
            "kind": "dialogue",
        },
        {
            "id": "cue-2",
            "startTick": 1500,
            "endTick": 3000,
            "text": "Second",
            "status": "locked",
            "kind": "caption",
        },
    ],
}


class TimedTextTests(unittest.TestCase):
    def test_native_schema_and_exporter_have_distinct_obligations(self) -> None:
        validator = _validator("timed-text.schema.json")
        document = {"schemaVersion": 1, "id": "timed-text-consumer", **DOCUMENT}
        self.assertTrue(validator.is_valid(document))
        self.assertIn("00:00:00.000 --> 00:00:01.250", export_webvtt(document))
        self.assertIn("00:00:01,500 --> 00:00:03,000", export_srt(document))

        boolean_tick = {**document, "timeBase": {"ticksPerSecond": True}}
        self.assertFalse(validator.is_valid(boolean_tick))
        duplicate_id = {**document, "cues": [document["cues"][0], document["cues"][0]]}
        self.assertTrue(validator.is_valid(duplicate_id))
        for invalid in (boolean_tick, duplicate_id):
            for export in (export_webvtt, export_srt):
                with self.subTest(invalid=invalid, export=export.__name__):
                    with self.assertRaises(ValueError):
                        export(invalid)

    def test_exports_webvtt(self) -> None:
        result = export_webvtt(DOCUMENT)
        self.assertIn("WEBVTT", result)
        self.assertIn("00:00:00.000 --> 00:00:01.250", result)
        self.assertIn("cue-2", result)

    def test_exports_srt(self) -> None:
        result = export_srt(DOCUMENT)
        self.assertIn("00:00:01,500 --> 00:00:03,000", result)
        self.assertIn("2\n", result)

    def test_rejects_duplicate_ids(self) -> None:
        document = {"timeBase": {"ticksPerSecond": 1000}, "cues": [DOCUMENT["cues"][0], DOCUMENT["cues"][0]]}
        with self.assertRaises(ValueError):
            export_webvtt(document)

    def test_tick_boolean_aliases_are_rejected_by_all_public_consumers(self) -> None:
        # JSON Schema rejects booleans as integers, but direct Python callers
        # bypass the schema and must not silently reinterpret True as tick 1.
        for field in ("base", "start", "end"):
            document = {
                **DOCUMENT,
                "timeBase": dict(DOCUMENT["timeBase"]),
                "cues": [dict(cue) for cue in DOCUMENT["cues"]],
            }
            if field == "base":
                document["timeBase"]["ticksPerSecond"] = True
            elif field == "start":
                document["cues"][0]["startTick"] = False
            else:
                document["cues"][0]["endTick"] = True
            with self.subTest(field=field):
                for consumer in (
                    export_webvtt,
                    export_srt,
                ):
                    with self.assertRaises(ValueError):
                        consumer(document)
                with self.assertRaises(ValueError):
                    validate_timed_text_delivery(document, media_duration_seconds="3.000")

    def test_millisecond_rounding_matches_independent_integer_oracle(self) -> None:
        # Bounded implementation-refinement witness for exactly the modeled
        # quotient/remainder and ties-even decision, not a universal Python proof.
        from ordivon_studio.timed_text import _milliseconds

        rates = (1, 24, 25, 30, 1000, 2000, 1001, 10_000, 48_000)
        ticks = tuple(range(0, 90)) + (1_000_001, 10**16 + 3)
        for rate in rates:
            for tick in ticks:
                quotient, remainder = divmod(tick * 1000, rate)
                if 2 * remainder < rate:
                    expected = quotient
                elif 2 * remainder > rate:
                    expected = quotient + 1
                else:
                    expected = quotient + (quotient % 2)
                self.assertEqual(_milliseconds(tick, rate), expected, (tick, rate))

    @settings(max_examples=300, derandomize=True, database=None)
    @given(
        rate=st.integers(1, 100_000),
        start=st.integers(0, 10**16),
        length=st.integers(1, 100_000),
        scale=st.integers(1, 100),
    )
    @example(rate=10_000, start=1, length=1, scale=2)
    @example(rate=10_000, start=10, length=10, scale=3)
    @example(rate=48_000, start=1, length=1, scale=2)
    @example(rate=48_000, start=0, length=48, scale=7)
    @example(rate=2000, start=1, length=2, scale=5)
    def test_delivery_precision_and_tick_rescaling(
        self, rate: int, start: int, length: int, scale: int
    ) -> None:
        end = start + length
        expected = []
        for tick in (start, end):
            q, r = divmod(tick * 1000, rate)
            expected.append(q + int(2 * r > rate or (2 * r == rate and q % 2 == 1)))
        renderable = expected[0] < expected[1]
        rendered = []
        for factor in (1, scale):
            document = {
                "language": "en",
                "timeBase": {"ticksPerSecond": rate * factor},
                "cues": [{
                    "id": "cue", "startTick": start * factor, "endTick": end * factor,
                    "text": "A", "status": "locked", "kind": "caption",
                }],
            }
            result = validate_timed_text_delivery(
                document, media_duration_seconds=str(Fraction(end, rate))
            )
            self.assertEqual(result["ok"], renderable)
            if not renderable:
                self.assertEqual([issue["code"] for issue in result["issues"]],
                                 [DeliveryIssueCode.COLLAPSED_INTERVAL])
            for encoder in (export_srt, export_webvtt):
                if not renderable:
                    with self.assertRaises(CueIntervalCollapsed):
                        encoder(document)
                    continue
                output = encoder(document)
                interval = next(line for line in output.splitlines() if " --> " in line)
                observed = []
                for timestamp in interval.replace(",", ".").split(" --> "):
                    hours, minutes, seconds = timestamp.split(":")
                    observed.append((int(hours) * 3600 + int(minutes) * 60) * 1000
                                    + int(Fraction(seconds) * 1000))
                self.assertEqual(observed, expected)
                rendered.append(output)
        if renderable:
            self.assertEqual(rendered[:2], rendered[2:])

    def test_delivery_validation_binds_locked_cues_to_media_duration(self) -> None:
        result = validate_timed_text_delivery(DOCUMENT, media_duration_seconds="3.000")
        self.assertTrue(result["ok"])
        self.assertEqual(result["lastCueEndTick"], 3000)
        self.assertEqual(result["mediaDurationTicks"], "3000")
        self.assertEqual(result["semanticCaptionCoverage"], "not-evaluated")

    def test_delivery_issue_product_matches_independent_predicates(self) -> None:
        for collapsed, overrun, empty, unlocked, wrong_kind, lock, text, kind in product(
            (False, True), repeat=8
        ):
            document = {
                "language": "en",
                "timeBase": {"ticksPerSecond": 10000},
                "cues": [
                    {"id": "good", "startTick": 0, "endTick": 10,
                     "text": "A", "status": "locked", "kind": "caption"},
                    {"id": "subject", "startTick": 20, "endTick": 21 if collapsed else 30,
                     "text": " " if empty else "B",
                     "status": "provisional" if unlocked else "locked",
                     "kind": "chapter" if wrong_kind else "caption"},
                ],
            }
            expected = [
                code for condition, code in (
                    (collapsed, DeliveryIssueCode.COLLAPSED_INTERVAL),
                    (overrun, DeliveryIssueCode.AFTER_MEDIA_DURATION),
                    (empty and text, DeliveryIssueCode.EMPTY_TEXT),
                    (unlocked and lock, DeliveryIssueCode.NOT_LOCKED),
                    (wrong_kind and kind, DeliveryIssueCode.DISALLOWED_KIND),
                ) if condition
            ]
            result = validate_timed_text_delivery(
                document, media_duration_seconds="0.0015" if overrun else "1",
                require_locked=lock, require_nonempty_text=text,
                allowed_kinds=("caption", "dialogue") if kind else (),
            )
            with self.subTest(expected=expected):
                self.assertEqual(result["ok"], not expected)
                self.assertEqual(
                    [(issue["cueId"], issue["code"]) for issue in result["issues"]],
                    [("subject", code) for code in expected],
                )
                self.assertEqual(result["errors"],
                                 [issue["message"] for issue in result["issues"]])


if __name__ == "__main__":
    unittest.main()
