"""A retained gate's changed refs identify concrete scoped inputs, never proof results."""

import copy

import pytest
from test_gate_source_index import admission_profiles
from verification_fixtures import _binding_set, _digest, _manifest, _two_gate_manifest

from ordivon_composition import CircuitContractError, canonical_digest
from ordivon_composition.verification_obligation_r1 import (
    action_view,
    compile_verification_obligations,
    select_manifest_gate_impacts,
)

TARGET = "gate:gateway-owner-boundary"
GATE = "gate:candidate-contract"


def explain(old, new, *alternatives, **kwargs):
    result = select_manifest_gate_impacts(
        previous_manifest=old,
        current_manifest=new,
        gate_alternatives=list(alternatives),
        **kwargs,
    )
    nav = result["goalNavigation"]
    changes = nav["changeEvidence"]
    assert set(changes) == {
        ref for w in nav["gateWitnesses"].values() for ref in w["changedDependencyRefs"]
    }
    for rows in changes.values():
        assert rows and all(row["previousDigest"] != row["currentDigest"] for row in rows)
    compact = action_view(result)["goalNavigation"]
    assert "changeEvidence" not in compact
    assert compact["executionAuthorityGranted"] is compact["proofAcceptanceEstablished"] is False
    return changes


def interactive():
    return next(
        m for m in admission_profiles() if m["circuitId"] == "circuit:admission-interactive-r1"
    )


def test_changed_premises_have_exact_locations_without_copying_caller_text():
    old = interactive()
    new = copy.deepcopy(old)
    new["gateRequirements"][0]["guarantee"] += " caller-provided claim"
    new["stages"][0]["responsibility"] += " upstream edit"
    new["capabilityBindings"][0]["truthBoundary"] += " revised boundary"
    new["edges"][0]["contractRef"] += "-updated"
    changes = explain(old, new, [TARGET])
    rows = changes["source:gate:" + TARGET]
    assert {(r["section"], r["id"], tuple(r["fieldPointers"])) for r in rows} == {
        ("gateRequirements", "gate:provider-gateway-identity", ("/guarantee",)),
        ("stages", "stage:transport", ("/responsibility",)),
        ("capabilityBindings", "capability:network-route", ("/truthBoundary",)),
        ("edges", "edge:transport-authn", ("/contractRef",)),
    }
    for r in rows:
        assert r["change"] == "EDITED"
        assert r["previousDigest"] == canonical_digest(old[r["section"]][0])
        assert r["currentDigest"] == canonical_digest(new[r["section"]][0])
    for name in ("stages", "edges", "capabilityBindings", "gateRequirements"):
        new[name].reverse()
    assert explain(old, new, [TARGET]) == changes


def test_same_object_can_leave_the_scope_and_reenter_without_being_deleted():
    old = interactive()
    new = copy.deepcopy(old)
    # The capability itself stays in the manifest.
    new["stages"][0]["capabilityBindings"] = []
    for a, b, kind in ((old, new, "LEFT_SCOPE"), (new, old, "ENTERED_SCOPE")):
        rows = explain(a, b, [TARGET])["source:gate:" + TARGET]
        assert len(rows) == 2
        (row,) = [r for r in rows if r["section"] == "capabilityBindings"]
        assert row["change"] == kind and row["fieldPointers"] == []
        assert row["id"] == "capability:network-route"
        assert (row["previousDigest"] is None) == (kind == "ENTERED_SCOPE")
        assert (row["currentDigest"] is None) == (kind == "LEFT_SCOPE")


def test_shared_and_scoped_assumption_order_have_distinct_normalizations():
    old = interactive()
    new = copy.deepcopy(old)
    new["unresolvedAssumptions"].reverse()
    evidence = explain(old, new, [TARGET])
    assert list(evidence) == ["source:manifest-shared"]
    (row,) = evidence["source:manifest-shared"]
    assert row["section"] == "manifest" and row["fieldPointers"] == ["/unresolvedAssumptions"]
    new["objectiveRef"]["digest"] = _digest("changed")
    shared = explain(old, new, [TARGET])
    assert shared["source:gate:" + TARGET][0]["fieldPointers"] == ["/objectiveRef/digest"]
    assert shared["source:manifest-shared"][0]["fieldPointers"] == [
        "/objectiveRef/digest",
        "/unresolvedAssumptions",
    ]


def test_dominated_unrelated_changes_are_absent_and_new_gate_is_local():
    old = _manifest()
    new = _two_gate_manifest()
    other = "gate:unrelated-property"
    assert explain(old, new, [GATE], [GATE, other]) == {}
    changes = explain(old, new, [other])
    (row,) = changes["source:gate:" + other]
    assert row["change"] == "ENTERED_SCOPE" and row["id"] == other
    assert row["previousDigest"] is None
    assert row["currentDigest"] == canonical_digest(new["gateRequirements"][1])


def test_binding_identity_is_compared_only_after_exact_rebinding():
    old = _manifest()
    new = copy.deepcopy(old)
    new["gateRequirements"][0]["guarantee"] += " Updated"
    before = _binding_set(compile_verification_obligations(old), native=True)
    after = _binding_set(compile_verification_obligations(new), native=True)

    def bound(current):
        return explain(old, new, [GATE], previous_binding_set=before, current_binding_set=current)

    with pytest.raises(CircuitContractError):
        bound(before)
    assert set(bound(after)) == {"source:gate:" + GATE}
    after["bindings"][0]["verifierRef"]["digest"] = _digest("updated-verifier")
    (row,) = bound(after)["binding:verifier:" + GATE]
    assert row["section"] == "verifierIdentity"
    assert row["fieldPointers"] == ["/verifierRef/digest"]
    after["bindings"].clear()
    (row,) = bound(after)["binding:verifier:" + GATE]
    assert row["change"] == "LEFT_SCOPE" and row["currentDigest"] is None
