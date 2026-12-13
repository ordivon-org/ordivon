"""Goal-relative manifest decisions consumed without parsing prose or proof IDs."""

import copy
import json
import subprocess
import sys

import pytest
from verification_fixtures import _binding_set, _digest, _manifest, _two_gate_manifest

from ordivon_composition.cognitive_circuit_r1 import CircuitContractError
from ordivon_composition.verification_obligation_r1 import (
    action_view,
    compile_verification_obligations,
    select_manifest_gate_impacts,
)

GATE = "gate:candidate-contract"
A = "proof:gate:gate:candidate-contract"
B = "proof:gate:gate:unrelated-property"


def test_manifest_cli_exposes_exact_trigger_alongside_incomplete_readset(tmp_path):
    before = _two_gate_manifest()
    after = copy.deepcopy(before)
    after["gateRequirements"][0]["guarantee"] = "Revised guarantee"
    paths = []
    for n, data in enumerate([before, after, {"alternatives": [[A]]}]):
        path = tmp_path / f"{n}.json"
        path.write_text(json.dumps(data))
        paths.append(str(path))
    cmd = [
        sys.executable,
        "-m",
        "ordivon_composition.verification_obligation_r1",
        "impact-manifests",
        *paths[:2],
        "--goal-alternatives",
        paths[2],
    ]
    proc = subprocess.run([*cmd, "--actions-only"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    view = json.loads(proc.stdout)
    nav = view["goalNavigation"]
    assert set(nav["gateWitnesses"]) == {A}
    witness = nav["gateWitnesses"][A]
    gate = next(
        x for x in compile_verification_obligations(after)["obligations"] if x["gateId"] == GATE
    )
    assert witness == {
        "gateId": GATE,
        "directGateChange": "EDITED",
        "bindingStanding": "NOT_COMPARED",
        "standing": "RECHECK_REQUIRED",
        "changedDependencyRefs": ["source:gate:gate:candidate-contract"],
        **{k: gate[k] for k in ("obligationDigest", "supportScope", "verifierOwnerId")},
    }
    assert {(x["nextAction"], tuple(x["refs"])) for x in nav["commonActions"]} == {
        ("QUALIFY_DEPENDENCY_READSET", (A,)),
        ("RECHECK_OBLIGATIONS", (A,)),
    }
    assert not view["proofReuseAdmissible"] and not nav["proofAcceptanceEstablished"]
    assert not nav["executionAuthorityGranted"] and not nav["domainAcceptanceEstablished"]
    assert "selection" not in view
    full = json.loads(subprocess.check_output(cmd))
    assert view == action_view(full)
    base = select_manifest_gate_impacts(previous_manifest=before, current_manifest=after)
    assert {k: v for k, v in full.items() if k != "goalNavigation"} == base


def test_verifier_drift_does_not_alias_a_different_change_with_the_same_recheck():
    manifest = _manifest()
    old = _binding_set(compile_verification_obligations(manifest), native=True)
    views = []
    for label in ("tool-a", "tool-b"):
        new = copy.deepcopy(old)
        new["bindings"][0]["verifierRef"]["digest"] = _digest(label)
        report = select_manifest_gate_impacts(
            previous_manifest=manifest,
            current_manifest=manifest,
            previous_binding_set=old,
            current_binding_set=new,
            goal_alternatives=[[A]],
        )
        compact = action_view(report)
        assert compact["goalNavigation"]["gateWitnesses"][A]["changedDependencyRefs"] == [
            "binding:verifier:gate:candidate-contract"
        ]
        assert compact["verifierBindingComparisonQualification"] == "CALLER_AUTHORED_BINDINGS_ONLY"
        views.append(compact)
    x, y = views
    assert x["selectionBasisDigest"] == y["selectionBasisDigest"]
    assert x["previousVerifierResolutionDigest"] == y["previousVerifierResolutionDigest"]
    assert x["currentVerifierResolutionDigest"] != y["currentVerifierResolutionDigest"]


def test_retirement_stays_visible_without_certifying_or_selecting_a_removed_gate():
    before, after = _two_gate_manifest(), _manifest()
    view = action_view(
        select_manifest_gate_impacts(
            previous_manifest=before, current_manifest=after, goal_alternatives=[[A]]
        )
    )
    assert view["removedGateIds"] == ["gate:unrelated-property"]
    assert view["previousObligationSetDigest"] != view["currentObligationSetDigest"]
    with pytest.raises(CircuitContractError):
        select_manifest_gate_impacts(
            previous_manifest=before, current_manifest=after, goal_alternatives=[[A], [B]]
        )


@pytest.mark.parametrize("mask", range(8))
def test_goal_explanations_reconstruct_full_frontier_under_simultaneous_changes(mask):
    before = _two_gate_manifest()
    after = copy.deepcopy(before)
    if mask & 1:
        after["gateRequirements"][0]["guarantee"] += " Changed."
    if mask & 2:
        after["unresolvedAssumptions"].append("Global change")
    if mask & 4:
        after["gateRequirements"].reverse()
    report = select_manifest_gate_impacts(
        previous_manifest=before, current_manifest=after, goal_alternatives=[[A, B], [B], [A], [A]]
    )
    nav = action_view(report)["goalNavigation"]
    assert nav["subsumedGoalSets"] == [[A, B]]
    assert [branch["goalRefs"] for branch in nav["alternatives"]] == [[A], [B]]
    for branch in nav["alternatives"]:
        (ref,) = branch["goalRefs"]
        w = nav["gateWitnesses"][ref]
        assert w["directGateChange"] == ("EDITED" if mask & 1 and ref == A else "UNCHANGED")
        expected = []
        if mask & 2:
            expected = ["source:manifest-shared", "source:gate:" + w["gateId"]]
        elif mask & 1 and ref == A:
            expected = ["source:gate:gate:candidate-contract"]
        assert w["changedDependencyRefs"] == sorted(expected)
        assert w["standing"] == ("RECHECK_REQUIRED" if expected else "UNKNOWN")
        actions = nav["commonActions"] + branch["additionalActions"]
        assert {r for act in actions for r in act["refs"]} == {ref}
        assert {act["kind"] for act in actions} == (
            {"DEPENDENCY_READSET_INCOMPLETE", "RECHECK_REQUIRED"}
            if expected
            else {"DEPENDENCY_READSET_INCOMPLETE"}
        )


def test_goal_filter_cannot_hide_a_mismatched_binding_outside_the_goal():
    manifest = _two_gate_manifest()
    bindings = _binding_set(compile_verification_obligations(manifest), native=True)
    altered = copy.deepcopy(bindings)
    altered["bindings"][0]["verifierOwnerId"] = "unrelated"
    with pytest.raises(CircuitContractError, match="owner mismatch"):
        select_manifest_gate_impacts(
            previous_manifest=manifest,
            current_manifest=manifest,
            previous_binding_set=bindings,
            current_binding_set=altered,
            goal_alternatives=[[B]],
        )


def test_only_surviving_alternatives_contribute_witnesses():
    before = _two_gate_manifest()
    after = copy.deepcopy(before)
    after["gateRequirements"][1]["guarantee"] += " Independent change"
    result = select_manifest_gate_impacts(
        previous_manifest=before, current_manifest=after, goal_alternatives=[[A], [A, B]]
    )
    nav = action_view(result)["goalNavigation"]
    assert nav["subsumedGoalSets"] == [[A, B]]
    assert list(nav["gateWitnesses"]) == [A]
    assert "gate:unrelated-property" in result["changedLocalGateIds"]


def test_declared_binding_and_missing_binding_do_not_share_a_recheck_explanation():
    manifest = _manifest()
    present = _binding_set(compile_verification_obligations(manifest), native=True)
    empty = dict(present, bindings=[])

    def change(old, new):
        return action_view(
            select_manifest_gate_impacts(
                previous_manifest=manifest,
                current_manifest=manifest,
                previous_binding_set=old,
                current_binding_set=new,
                goal_alternatives=[[A]],
            )
        )["goalNavigation"]["gateWitnesses"][A]

    added = change(empty, present)
    removed = change(present, empty)
    assert added["changedDependencyRefs"] == removed["changedDependencyRefs"]
    assert added["bindingStanding"] == "CALLER_BOUND"
    assert removed["bindingStanding"] == "MISSING_REQUIRED"
    assert change(empty, empty)["bindingStanding"] == "MISSING_REQUIRED"


def test_new_optional_gate_keeps_absent_optional_binding_distinct():
    old = _manifest()
    new = copy.deepcopy(old)
    gate = copy.deepcopy(old["gateRequirements"][0])
    gate.update(id="gate:new", required=False)
    new["gateRequirements"].append(gate)
    ref = "proof:gate:gate:new"

    def empty(m):
        return dict(_binding_set(compile_verification_obligations(m), native=True), bindings=[])

    result = select_manifest_gate_impacts(
        previous_manifest=old,
        current_manifest=new,
        previous_binding_set=empty(old),
        current_binding_set=empty(new),
        goal_alternatives=[[ref]],
    )
    view = action_view(result)
    w = view["goalNavigation"]["gateWitnesses"][ref]
    assert w["directGateChange"] == "ADDED"
    assert w["bindingStanding"] == "UNBOUND_OPTIONAL"
    assert view["addedGateIds"] == ["gate:new"]


def test_all_three_gate_queries_preserve_availability_and_exact_actions():
    """Check the finite hypotheses of ManifestGoal.lean on one real three-gate profile."""
    from itertools import combinations

    from test_gate_source_index import admission_profiles

    before = next(
        m for m in admission_profiles() if m["circuitId"] == "circuit:admission-interactive-r1"
    )
    after = copy.deepcopy(before)
    changed = next(r for r in after["gateRequirements"] if r["id"] == "gate:gateway-owner-boundary")
    changed["guarantee"] += " Compare this guarantee."
    universe = (
        "proof:gate:gate:authn-authz-separation",
        "proof:gate:gate:gateway-owner-boundary",
        "proof:gate:gate:provider-gateway-identity",
    )
    gates = dict(
        zip(
            universe,
            (
                "gate:authn-authz-separation",
                "gate:gateway-owner-boundary",
                "gate:provider-gateway-identity",
            ),
            strict=True,
        )
    )
    options = [frozenset(s) for k in range(1, 4) for s in combinations(universe, k)]

    def atoms(actions):
        return {(a["kind"], a["nextAction"], r) for a in actions for r in a["refs"]}

    def feasible(groups):
        return {env for env in [frozenset(), *options] if any(g <= env for g in groups)}

    for size in range(1, len(options) + 1):
        for groups in combinations(options, size):
            result = select_manifest_gate_impacts(
                previous_manifest=before,
                current_manifest=after,
                goal_alternatives=[sorted(group) for group in groups],
            )
            assert (
                select_manifest_gate_impacts(
                    previous_manifest=before,
                    current_manifest=after,
                    gate_alternatives=[[gates[g] for g in sorted(group)] for group in groups],
                )
                == result
            )
            nav = action_view(result)["goalNavigation"]
            kept = [frozenset(row["goalRefs"]) for row in nav["alternatives"]]
            assert set(kept) <= set(groups) and feasible(kept) == feasible(groups)
            assert all(not (x <= y or y <= x) for x, y in combinations(kept, 2))
            assert set(nav["gateWitnesses"]) == set.union(set(), *kept)
            common = atoms(nav["commonActions"])
            for row in nav["alternatives"]:
                expected = {
                    ("DEPENDENCY_READSET_INCOMPLETE", "QUALIFY_DEPENDENCY_READSET", r)
                    for r in row["goalRefs"]
                }
                if universe[1] in row["goalRefs"]:
                    expected.add(("RECHECK_REQUIRED", "RECHECK_OBLIGATIONS", universe[1]))
                extra = atoms(row["additionalActions"])
                assert not (common & extra)
                assert common | extra == expected


def test_native_gate_groups_reuse_validated_manifest_inputs_and_identical_cli_view(
    tmp_path, monkeypatch, capsys
):
    from ordivon_composition.verification_obligation_r1 import main

    before = _two_gate_manifest()
    after = copy.deepcopy(before)
    other = "gate:unrelated-property"
    after["gateRequirements"][0]["guarantee"] += " New guarantee."
    for name, value in (
        ("before", before),
        ("after", after),
        ("goals", {"alternatives": [[A], [B], [A, B]]}),
    ):
        (tmp_path / name).write_text(json.dumps(value))
    base = [
        "ordivon-verification-obligations",
        "impact-manifests",
        str(tmp_path / "before"),
        str(tmp_path / "after"),
    ]

    def call(*args):
        monkeypatch.setattr(sys, "argv", [*base, *args])
        assert main() == 0
        return json.loads(capsys.readouterr().out)

    for mode in ([], ["--actions-only"]):
        expected = call("--goal-alternatives", str(tmp_path / "goals"), *mode)
        got = call("--gate", GATE, other, "--gate", GATE, "--gate", other, *mode)
        assert got == expected
        assert got["goalNavigation"]["subsumedGoalSets"] == [[A, B]]
    with pytest.raises(SystemExit):
        call("--gate", GATE, "--goal-alternatives", str(tmp_path / "goals"))


@pytest.mark.parametrize(
    "invalid",
    [
        [],
        [[]],
        ["gate:candidate-contract"],
        [[True]],
        [[GATE, {}]],
        [[A]],
        [[GATE], ["gate:unrelated-property"]],
    ],
)
def test_gate_groups_reject_unbound_even_inside_a_dominated_branch(invalid):
    with pytest.raises(CircuitContractError):
        select_manifest_gate_impacts(
            previous_manifest=_two_gate_manifest(),
            current_manifest=_manifest(),
            gate_alternatives=invalid,
        )


def test_gate_names_cannot_be_misread_as_proof_references():
    previous = _two_gate_manifest()
    previous["gateRequirements"][1]["id"] = A
    with pytest.raises(CircuitContractError):
        select_manifest_gate_impacts(
            previous_manifest=previous,
            current_manifest=previous,
            gate_alternatives=[[A]],
            goal_alternatives=[[A]],
        )
    result = select_manifest_gate_impacts(
        previous_manifest=previous, current_manifest=previous, gate_alternatives=[[A]]
    )
    (witness,) = result["goalNavigation"]["gateWitnesses"].values()
    assert witness["gateId"] == A
