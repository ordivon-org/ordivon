"""Exercise the existing Data source-to-spec qualification boundary."""
import json
import sys
from itertools import permutations
from pathlib import Path
from unittest import TestCase

DATA_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DATA_ROOT / "formal"))

from digest_source_refinement import ObservationError, parse_model_verdicts, qualify

SOURCE = DATA_ROOT / "src/ordivon_data/verification.py"
HEADER = """from __future__ import annotations
from typing import Literal
DigestVerdict = Literal["UNKNOWN", "VERIFIED", "FALSIFIED"]
def digest_verdict(declared: str | None, observed: str | None) -> DigestVerdict:
"""


class DigestSourceRefinementTests(TestCase):
    def test_current_native_classifier_and_equivalent_refinement(self):
        qualify(SOURCE.read_text(encoding="utf-8"))
        qualify(HEADER + """    if declared is None:
        return "UNKNOWN"
    if observed is None:
        return "UNKNOWN"
    return "VERIFIED" if declared == observed else "FALSIFIED"
""")

    def test_semantic_mutations_inside_fragment_are_rejected(self):
        for missing, comparison, mismatch in (
            ("VERIFIED", "declared == observed", "FALSIFIED"),
            ("UNKNOWN", "not declared == observed", "FALSIFIED"),
            ("UNKNOWN", "declared == observed", "UNKNOWN"),
        ):
            with self.subTest(missing=missing, comparison=comparison, mismatch=mismatch):
                source = HEADER + (
                    f'    if declared is None or observed is None:\n        return "{missing}"\n'
                    f'    return "VERIFIED" if {comparison} else "{mismatch}"\n'
                )
                with self.assertRaises(ObservationError) as failure:
                    qualify(source)
                self.assertEqual(failure.exception.reason, "python_disagreement")
                self.assertNotEqual(
                    failure.exception.details["expected"], failure.exception.details["python"]
                )

    def test_unqualified_syntax_cannot_be_mistaken_for_refinement(self):
        for comparison in ('declared == ""', "len(declared) == len(observed)", "True"):
            with self.subTest(comparison=comparison):
                source = HEADER + (
                    '    if declared is None or observed is None:\n        return "UNKNOWN"\n'
                    f'    return "VERIFIED" if {comparison} else "FALSIFIED"\n'
                )
                with self.assertRaisesRegex(ValueError, "unsupported equality fragment"):
                    qualify(source)


# Hand-labelled representatives, independent of probe generation.
ROWS = (
    (None, None, "UNKNOWN"),
    (None, "", "UNKNOWN"),
    ("", None, "UNKNOWN"),
    ("", "", "VERIFIED"),
    ("", "x", "FALSIFIED"),
)


class LeanReceiptTests(TestCase):
    @staticmethod
    def replay(rows):
        lines = [
            "native proof diagnostic",
            *("DIGEST_QUOTIENT:" + json.dumps(r) for r in rows),
        ]
        return parse_model_verdicts("\n".join(lines))

    def test_all_wire_orders_recover_the_exact_inputs(self):
        expected = {(a, b): v for a, b, v in ROWS}
        for ordered in permutations(ROWS):
            self.assertEqual(self.replay(ordered), expected)

    def test_count_is_not_coverage(self):
        for i, row in enumerate(ROWS):
            rest = ROWS[:i] + ROWS[i + 1 :]
            with self.assertRaisesRegex(ValueError, "missing_input"):
                self.replay(rest)
            for replacement in rest:
                with self.assertRaisesRegex(ValueError, "duplicate_input"):
                    self.replay((*rest, replacement))
            wrong = (*row[:2], "VERIFIED" if row[2] == "UNKNOWN" else "UNKNOWN")
            with self.assertRaisesRegex(ValueError, "conflicting_input"):
                self.replay((*ROWS, wrong))

    def test_non_observations_cannot_complete_the_model(self):
        for row in (
            None,
            (),
            {},
            ([], None, "UNKNOWN"),
            (None, None, []),
            ("x", "", "FALSIFIED"),
            (None, None, "PASS"),
        ):
            with self.assertRaisesRegex(ValueError, "invalid_observation|unexpected_input"):
                self.replay((*ROWS, row))
        with self.assertRaisesRegex(ValueError, "invalid_observation"):
            parse_model_verdicts("DIGEST_QUOTIENT:UNKNOWN")
