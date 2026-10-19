import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_standard_linux_reference_is_historical_until_current_source_is_requalified():
    matrix = json.loads((ROOT / "evidence" / "capability-matrix.json").read_text())
    ref = matrix["standardLinux"]

    assert ref["standing"] == "HISTORICAL_REFERENCE_PASS_REQUALIFICATION_REQUIRED"
    assert ref["historicalStanding"] == "STANDARD_LINUX_REFERENCE_GRADUATED"
    assert ref["evidence"] == "evidence/reference-linux-20260912.json"
    assert ref["currentness"]["standing"] == "UNBOUND_HISTORICAL_EVIDENCE"
    assert ref["currentness"]["requalifyWith"] == "task reference:linux:accept"
    assert "capabilities" not in ref
    assert ref["historicalCapabilities"]["tcNetem"] == "PASS"


def test_historical_reference_evidence_does_not_claim_current_source_binding():
    evidence = json.loads((ROOT / "evidence" / "reference-linux-20260912.json").read_text())
    assert evidence["standing"] == "STANDARD_LINUX_REFERENCE_GRADUATED"
    assert "sourceFingerprint" not in evidence["authority"]
