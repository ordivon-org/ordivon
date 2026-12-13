"""Consume the Finance owner's pure public cross-store witness cases."""

import json
import subprocess
import sys
from pathlib import Path

from ordivon_composition import project_operation

VERIFIER = (
    Path(__file__).resolve().parents[3] / "domains/capital/scripts/verify-registration-model.py"
)
PROTOCOL = (
    Path(__file__).resolve().parents[3]
    / "domains/capital/src/ordivon_capital/research/registration_protocol.py"
)
OP = "finance:ioc:e765d38cba13e8ad0f42b57ab5fb1d8af094dc14aaf135f491e4366242802fe1"


def test_registration_does_not_discharge_a_missing_or_conflicting_capture():
    execution = subprocess.run(
        [sys.executable, "-S", "-B", str(VERIFIER), "--witness-cases"],
        cwd=VERIFIER.parent.parent,
        env={"PYTHONPATH": str(PROTOCOL.parents[2])},
        capture_output=True,
        text=True,
        check=True,
    )
    cases = json.loads(execution.stdout)
    expected = {
        "interrupted": ("MISSING", 2),
        "receiptOnly": ("MISSING", 1),
        "preConfirmation": ("MISSING", 1),
        "mismatch": ("CONFLICTING", 1),
        "complete": ("MATCHED", 0),
    }
    assert set(cases) == set(expected)
    for name, (standing, count) in expected.items():
        case = cases[name]
        assert case["effects"] == cases["complete"]["effects"]
        assert set(case["goalRefs"]) == {
            f"effect:{OP}:{role}" for role in ("registration", "capture")
        }
        projection = project_operation(
            operation_ref=case["operationRef"],
            expected_operation_ref=OP,
            effects=case["effects"],
            observed=case["observed"],
            goal_refs=case["goalRefs"][:1],
        )
        assert projection["proposalStanding"] == standing
        assert len(projection["availableActions"]) == count
        assert all(a["effect"] == "READ" for a in projection["availableActions"])
        assert not projection["domainAcceptanceEstablished"]
        assert not projection["automaticRetryAdmissible"]
