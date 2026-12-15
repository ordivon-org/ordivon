"""Static evidence shapes never grant a tool invocation or publication."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[3]
PROFILE = ROOT / "profiles/research"
SCHEMA = PROFILE / "research-evidence-r2.schema.json"
READS = ("none", "read_only")
WRITES = (
    "local_mutation",
    "external_mutation",
    "publication_submission",
    "other_separately_authorized",
)
BOUNDARY = {"policyRef": "policy:publish-v1", "enforcementPointRef": "adapter:submit"}


@pytest.fixture(scope="module")
def validator():
    schema = json.loads(SCHEMA.read_bytes())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def packet(effect):
    return {
        "packetKind": "research-tool-qualification-packet",
        "schemaVersion": "r2",
        "observationCut": "source:1",
        "qualifiedProblemClass": "reference management",
        "qualifiedOperation": "export",
        "canonicalToolId": "tool:fixture",
        "currentnessEvidenceRef": "evidence:tool-generation",
        "interfaceRef": "interface:export",
        "effectClass": effect,
        "invocationSurface": "fixture/export",
        "evidenceRefs": ["evidence:replay"],
        "positiveControlRefs": ["test:known"],
        "negativeControlRefs": ["test:unavailable"],
        "nonClaims": ["No permission to invoke the tool"],
        "standing": "QUALIFIED_IN_SCOPE",
    }


@pytest.mark.parametrize("effect", READS + WRITES)
def test_qualification_depends_on_effect_and_explicit_evidence(validator, effect):
    record = packet(effect)
    assert validator.is_valid(record) == (effect in READS)
    bound = dict(record, effectBoundary=BOUNDARY)
    assert validator.is_valid(bound) == (effect in WRITES)
    good = bound if effect in WRITES else record
    for key in good:
        assert not validator.is_valid({k: v for k, v in good.items() if k != key}), key
    for key in (
        "ownerRef",
        "executionOwnerRef",
        "effectAuthorizationOwnerRef",
        "ownerCurrentnessEvidenceRef",
        "authorized",
        "approval",
        "jobId",
    ):
        assert not validator.is_valid({**good, key: "agent:x"})
    assert not validator.is_valid(dict(good, holdReasons=["uncertain"]))
    for key in (
        "evidenceRefs",
        "positiveControlRefs",
        "negativeControlRefs",
        "nonClaims",
    ):
        for value in ([], [" "], ["x", "x"]):
            assert not validator.is_valid({**good, key: value})


@pytest.mark.parametrize("effect", READS + WRITES)
def test_hold_can_report_missing_evidence_for_every_operation(validator, effect):
    folder = PROFILE / "tool-qualification"
    old = json.loads((folder / "examples/worktrunk-workspace-r1.json").read_bytes())
    Draft202012Validator(
        json.loads((folder / "tool-qualification-packet-r1.schema.json").read_bytes())
    ).validate(old)
    assert old["standing"] == "HOLD"
    assert not validator.is_valid(old)
    hold = {
        k: v
        for k, v in old.items()
        if k
        not in (
            "ownerRef",
            "evidenceRefs",
            "positiveControlRefs",
            "negativeControlRefs",
        )
    }
    hold.update(schemaVersion="r2", effectClass=effect)
    validator.validate(hold)
    assert not validator.is_valid(dict(hold, holdReasons=[]))
    assert not validator.is_valid(dict(hold, standing="QUALIFIED_IN_SCOPE"))


@pytest.mark.parametrize(
    "kind",
    ["Probe", "Normalize", "Extract", "Verify", "Compare", "Package", "Effect Adapter"],
)
def test_static_component_has_no_live_execution_state(validator, kind):
    component = {
        "componentKind": "research-mechanical-component",
        "schemaVersion": "r2",
        "componentId": "component:x",
        "mechanicalKind": kind,
        "truthRole": "static-mechanical-definition",
        "inputRefs": ["schema:in"],
        "outputRefs": ["schema:out"],
        "nonClaims": ["No live availability assertion"],
    }
    assert validator.is_valid(component) == (kind != "Effect Adapter")
    adapter = dict(
        component, effectBoundary=BOUNDARY, replaySemantics="read back before retry"
    )
    assert validator.is_valid(adapter) == (kind == "Effect Adapter")
    good = adapter if kind == "Effect Adapter" else component
    for key in (
        "ownerRef",
        "effectAuthorizationOwnerRef",
        "available",
        "authorized",
        "jobId",
    ):
        assert not validator.is_valid({**good, key: "agent:x"})
    if kind != "Effect Adapter":
        return
    assert not validator.is_valid(dict(adapter, replaySemantics=" "))
    for bad in (
        "owner:x",
        {},
        {"ownerRef": "agent:x"},
        {"policyRef": "p"},
        {"enforcementPointRef": "adapter"},
        dict(BOUNDARY, policyRef=" "),
        dict(BOUNDARY, authorized=True),
    ):
        assert not validator.is_valid(dict(adapter, effectBoundary=bad))
        assert not validator.is_valid(
            dict(packet("external_mutation"), effectBoundary=bad)
        )
