import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from artifact_verification.claim_coverage import assess_required_statuses


def test_distinct_non_acceptance_reasons_are_not_erased():
    cases = (
        ([], {}, (), "NO_REQUIREMENTS"),
        (["x"], {}, (), "REQUIRED_EVIDENCE_MISSING"),
        (["x"], {"x": "NOT_EVALUATED"}, (), "REQUIRED_CHECKS_NOT_EVALUATED"),
        (["x", "y"], {"y": "NOT_EVALUATED"}, (), "REQUIRED_EVIDENCE_MISSING_AND_NOT_EVALUATED"),
        (["x"], {"x": "PASS"}, ("witness mismatch",), "EVIDENCE_REJECTED"),
        (["x"], {"x": "bogus"}, (), "EVIDENCE_REJECTED"),
        (["x"], {"x": "FAIL"}, (), "FAIL"),
        (["x"], {"x": "PASS"}, (), "PASS"),
    )
    actual = []
    for required, observed, issues, expected in cases:
        result = assess_required_statuses(required, observed, issues=issues)
        actual.append((result["verificationStatus"], result["complete"]))
    assert actual == [(expected, expected == "PASS") for _, _, _, expected in cases]
