"""Exercise the existing Data source-to-spec qualification boundary."""
import sys
from pathlib import Path
from unittest import TestCase

DATA_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DATA_ROOT / "formal"))

from digest_source_refinement import qualify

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
                with self.assertRaisesRegex(ValueError, "digest quotient counterexample"):
                    qualify(source)

    def test_unqualified_syntax_cannot_be_mistaken_for_refinement(self):
        for comparison in ('declared == ""', "len(declared) == len(observed)", "True"):
            with self.subTest(comparison=comparison):
                source = HEADER + (
                    '    if declared is None or observed is None:\n        return "UNKNOWN"\n'
                    f'    return "VERIFIED" if {comparison} else "FALSIFIED"\n'
                )
                with self.assertRaisesRegex(ValueError, "unsupported equality fragment"):
                    qualify(source)
