"""The installed discovery endpoint describes the actual non-authoritative output."""

import copy
import json
import subprocess
import sys

import pytest
from jsonschema import Draft202012Validator
from verification_fixtures import _two_gate_manifest

from ordivon_composition.verification_obligation_r1 import (
    action_view,
    select_manifest_gate_impacts,
)

GATE = "gate:candidate-contract"
OTHER = "gate:unrelated-property"
MODULE = "ordivon_composition.verification_obligation_r1"


@pytest.fixture
def result():
    before = _two_gate_manifest()
    after = copy.deepcopy(before)
    after["gateRequirements"][0]["guarantee"] += " changed"
    return select_manifest_gate_impacts(
        previous_manifest=before,
        current_manifest=after,
        gate_alternatives=[[GATE], [OTHER]],
    )


@pytest.fixture(scope="module")
def validator():
    schema = json.loads(
        subprocess.check_output([sys.executable, "-m", MODULE, "manifest-goal-schema"])
    )
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def test_discovery_contract_matches_actual_full_and_compact(result, validator):
    full = result["goalNavigation"]
    compact = action_view(result)["goalNavigation"]
    validator.validate(full)
    validator.validate(compact)
    assert "changeEvidence" in full
    assert "changeEvidence" not in compact


@pytest.mark.parametrize(
    "field",
    [
        "executionAuthorityGranted",
        "domainAcceptanceEstablished",
        "proofAcceptanceEstablished",
    ],
)
def test_output_never_claims_acceptance_or_authority(result, validator, field):
    full = result["goalNavigation"]
    full[field] = True
    assert not validator.is_valid(full)


@pytest.mark.parametrize(
    "fault",
    [
        "unknown_field",
        "missing_witness_field",
        "unknown_standing",
        "unknown_action",
        "wrong_cause_action",
        "missing_digest",
        "wrong_change_kind",
        "no_pointer",
        "mixed_alternatives",
        "evidence_on_compact",
    ],
)
def test_malformed_structured_results_rejected(result, validator, fault):
    full = result["goalNavigation"]
    row = next(iter(full["changeEvidence"].values()))[0]
    witness = next(iter(full["gateWitnesses"].values()))
    action = next(
        action
        for branch in full["alternatives"]
        for action in branch["additionalActions"]
        if action["kind"] == "DEPENDENCY_READSET_INCOMPLETE"
    )
    if fault == "unknown_field":
        full["extra"] = True
    elif fault == "missing_witness_field":
        witness.pop("obligationDigest")
    elif fault == "unknown_standing":
        witness["standing"] = "PASS"
    elif fault == "unknown_action":
        action["nextAction"] = "UNRECOGNIZED"
    elif fault == "wrong_cause_action":
        action["nextAction"] = "RECHECK_OBLIGATIONS"
    elif fault == "missing_digest":
        row["previousDigest"] = None
    elif fault == "wrong_change_kind":
        row["change"] = "LEFT_SCOPE"
    elif fault == "no_pointer":
        row["fieldPointers"] = []
    elif fault == "mixed_alternatives":
        full["alternatives"][0] = action_view(result)["goalNavigation"]["alternatives"][0]
    else:
        compact = action_view(result)["goalNavigation"]
        compact["changeEvidence"] = full["changeEvidence"]
        full = compact
    assert not validator.is_valid(full)


def test_enter_and_leave_scope_forms_are_valid(result, validator):
    row = next(iter(result["goalNavigation"]["changeEvidence"].values()))[0]
    for kind, missing in [("ENTERED_SCOPE", "previousDigest"), ("LEFT_SCOPE", "currentDigest")]:
        nav = copy.deepcopy(result["goalNavigation"])
        change = next(iter(nav["changeEvidence"].values()))[0]
        change.update(change=kind, fieldPointers=[])
        change[missing] = None
        assert validator.is_valid(nav)
        change[missing] = row[missing]
        assert not validator.is_valid(nav)
