"""Independent full-scan oracle for source-only sparse Gate readsets."""

import copy
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ordivon_composition.cognitive_circuit_r1 import canonical_digest, compile_manifest
from ordivon_composition.verification_impact import (
    _compare_validated_gate_source_scopes,
    _GateSourceIndex,
    compare_gate_source_scopes,
)


def scalar_scope(manifest, gate_id):
    gate = next(row for row in manifest["gateRequirements"] if row["id"] == gate_id)
    included = {gate["producerStageId"], gate["consumerStageId"]}
    # Independent fixed point over complete stage table.
    while True:
        expanded = included | {
            parent
            for stage in manifest["stages"]
            if stage["id"] in included
            for parent in stage["dependsOn"]
        }
        if expanded == included:
            break
        included = expanded
    stages = sorted(
        (row for row in manifest["stages"] if row["id"] in included), key=lambda row: row["id"]
    )
    scoped = {
        key: manifest[key]
        for key in ("schemaVersion", "kind", "circuitId", "objectiveRef", "nonClaims")
    }
    scoped["unresolvedAssumptions"] = sorted(manifest["unresolvedAssumptions"])
    scoped["stages"] = stages
    for table in ("methodBindings", "capabilityBindings"):
        ids = {ref for stage in stages for ref in stage[table]}
        scoped[table] = sorted(
            (row for row in manifest[table] if row["id"] in ids), key=lambda row: row["id"]
        )
    scoped["incomingEdges"] = sorted(
        (edge for edge in manifest["edges"] if edge["to"]["stageId"] in included),
        key=lambda row: row["id"],
    )
    scoped["upstreamGates"] = sorted(
        (row for row in manifest["gateRequirements"] if row["consumerStageId"] in included),
        key=lambda row: row["id"],
    )
    return canonical_digest(scoped)


def admission_profiles():
    root = Path(__file__).resolve().parents[1] / "profiles/admission"
    return [json.loads(p.read_text()) for p in sorted(root.glob("*-circuit-r1.json"))]


def independent_branches(n):
    result = copy.deepcopy(admission_profiles()[0])
    template = copy.deepcopy(result)
    for field in ("stages", "edges", "gateRequirements"):
        result[field] = []
    for i in range(n):

        def ref(x):
            return f"{x}-{i}"

        for stage in template["stages"]:
            row = copy.deepcopy(stage)
            row["id"] = ref(row["id"])
            row["dependsOn"] = [ref(x) for x in row["dependsOn"]]
            result["stages"].append(row)
        for edge in template["edges"]:
            row = copy.deepcopy(edge)
            row["id"] = ref(row["id"])
            for direction in ("from", "to"):
                row[direction]["stageId"] = ref(row[direction]["stageId"])
            result["edges"].append(row)
        for gate in template["gateRequirements"]:
            row = copy.deepcopy(gate)
            for field in ("id", "producerStageId", "consumerStageId"):
                row[field] = ref(row[field])
            result["gateRequirements"].append(row)
    return result


@pytest.mark.parametrize("manifest", admission_profiles(), ids=lambda x: x["circuitId"])
def test_native_profile_scope_digests(manifest):
    compile_manifest(manifest)
    index = _GateSourceIndex(manifest)
    for gate in manifest["gateRequirements"]:
        assert index.digest(gate["id"]) == scalar_scope(manifest, gate["id"])


@pytest.mark.parametrize("change", ["stage", "add", "remove", "binding", "reorder"])
@settings(max_examples=30, deadline=None)
@given(branches=st.integers(min_value=1, max_value=5), data=st.data())
def test_indexed_delta_matches_scan_on_reordered_sparse_graph(change, branches, data):
    old = independent_branches(branches)
    new = copy.deepcopy(old)
    # Keep all mutation families reachable independently of the graph size.
    if change == "stage":
        data.draw(st.sampled_from(new["stages"]))["responsibility"] += " Changed."
    elif change == "add":
        gate = copy.deepcopy(data.draw(st.sampled_from(new["gateRequirements"])))
        gate["id"] += "-extra"
        new["gateRequirements"].append(gate)
    elif change == "remove":
        index = data.draw(st.integers(min_value=0, max_value=len(new["gateRequirements"]) - 1))
        new["gateRequirements"].pop(index)
    elif change == "binding":
        data.draw(st.sampled_from(new["capabilityBindings"]))["truthBoundary"] += " Changed."
    for key in ("stages", "edges", "gateRequirements", "methodBindings", "capabilityBindings"):
        new[key] = list(data.draw(st.permutations(new[key])))

    old_ids = {row["id"] for row in old["gateRequirements"]}
    new_ids = {row["id"] for row in new["gateRequirements"]}
    common = old_ids & new_ids
    for manifest in (old, new):
        compile_manifest(manifest)
        index = _GateSourceIndex(manifest)
        for gate in manifest["gateRequirements"]:
            assert index.digest(gate["id"]) == scalar_scope(manifest, gate["id"])

    changed = {gate for gate in common if scalar_scope(old, gate) != scalar_scope(new, gate)}
    observed = compare_gate_source_scopes(old, new)
    assert observed["changedGateIds"] == sorted(changed)
    assert observed["unchangedGateIds"] == sorted(common - changed)
    assert observed["addedGateIds"] == sorted(new_ids - old_ids)
    assert observed["removedGateIds"] == sorted(old_ids - new_ids)
    assert observed["proofReuseAdmissible"] is False
    reverse = compare_gate_source_scopes(new, old)
    assert reverse["changedGateIds"] == observed["changedGateIds"]
    assert reverse["unchangedGateIds"] == observed["unchangedGateIds"]
    assert reverse["addedGateIds"] == observed["removedGateIds"]
    assert reverse["removedGateIds"] == observed["addedGateIds"]
    assert reverse["proofReuseAdmissible"] is False
    if change == "reorder":
        assert not changed
        assert old_ids == new_ids


@pytest.mark.parametrize("manifest", admission_profiles(), ids=lambda x: x["circuitId"])
def test_identical_validated_source_elides_scope_recomputation(manifest):
    current = copy.deepcopy(manifest)
    with patch.object(
        _GateSourceIndex,
        "digest",
        autospec=True,
        side_effect=AssertionError(
            "identical validated cuts must not recompute local Gate digests"
        ),
    ):
        result = compare_gate_source_scopes(manifest, current)
    assert result["changedGateIds"] == []
    assert result["unchangedGateIds"] == sorted(g["id"] for g in manifest["gateRequirements"])
    assert result["addedGateIds"] == result["removedGateIds"] == []
    assert result["proofReuseAdmissible"] is False


def test_equal_manifest_digest_is_not_a_source_equivalence_proof():
    old = independent_branches(2)
    new = copy.deepcopy(old)
    new["stages"][-1]["responsibility"] += " Independent source change."
    old_digest = compile_manifest(old)["manifestDigest"]
    compile_manifest(new)
    # Simulate digest alias at the private comparison seam; both inputs
    # remain independently validated and source bytes remain different.
    actual = _compare_validated_gate_source_scopes(old, new, old_digest, old_digest)
    expected = sorted(
        g["id"]
        for g in old["gateRequirements"]
        if scalar_scope(old, g["id"]) != scalar_scope(new, g["id"])
    )
    assert expected
    assert actual["changedGateIds"] == expected
    assert actual["proofReuseAdmissible"] is False


@pytest.mark.parametrize(
    "change", ["stage", "gate-add", "gate-remove", "edge-identity", "reorder", "binding"]
)
def test_sparse_consumer_relative_comparison(change):
    old = independent_branches(4)
    new = copy.deepcopy(old)
    if change == "stage":
        new["stages"][-1]["responsibility"] += " R2 local."
    elif change == "gate-add":
        gate = copy.deepcopy(new["gateRequirements"][-1])
        gate["id"] += "-extra"
        new["gateRequirements"].append(gate)
    elif change == "gate-remove":
        new["gateRequirements"].pop(0)
    elif change == "binding":
        new["capabilityBindings"][0]["truthBoundary"] += " Changed."
    elif change == "edge-identity":
        new["edges"][0]["id"] += "-holdout"
    else:
        for field in (
            "stages",
            "edges",
            "gateRequirements",
            "methodBindings",
            "capabilityBindings",
        ):
            new[field].reverse()
    common = {g["id"] for g in old["gateRequirements"]} & {g["id"] for g in new["gateRequirements"]}
    expected = sorted(k for k in common if scalar_scope(old, k) != scalar_scope(new, k))
    original = _GateSourceIndex.digest
    with patch.object(_GateSourceIndex, "digest", autospec=True, side_effect=original) as digests:
        actual = compare_gate_source_scopes(old, new)
    assert actual["changedGateIds"] == expected
    assert actual["proofReuseAdmissible"] is False
    if change != "binding":
        assert digests.call_count < 2 * len(common)
    assert compare_gate_source_scopes(new, old)["changedGateIds"] == expected
