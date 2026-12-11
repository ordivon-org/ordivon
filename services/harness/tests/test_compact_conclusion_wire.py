"""Provider wire omission must conserve normalized completion semantics."""
from __future__ import annotations

from itertools import product

import pytest
from anc_canonical import canonical_bytes
from jsonschema import Draft202012Validator
from ordivon_harness.ordivon.deepseek import DeepSeekSettings, DeepSeekTurnAdapter
from ordivon_harness.ordivon.deepseek_protocol import _conclusion_tool, _parse_conclusion
from tests.deepseek_turn_fixtures import SequenceTransport, response
from tests.test_deepseek_truncated_conclusion import request
from tests.test_structured_pause_result_absence import CONTRACT
from ordivon_harness.completion import structured_completion_conclusion_validator

FIELDS = ("artifact_refs", "evidence_refs", "unresolved_unknowns")


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("present", list(product((False, True), repeat=3)))
def test_empty_reference_omission_preserves_canonical_result(structured, present):
    contract = CONTRACT if structured else None
    base = {"status": "candidate_completed"}
    if structured:
        base["result"] = {"choice": "observe", "rationale": "verified"}
    else:
        base["summary"] = "verified"
    expanded = {**base, **{name: [] for name in FIELDS}}
    compact = {**base, **{name: [] for name, keep in zip(FIELDS, present) if keep}}
    schema = _conclusion_tool(CONTRACT["resultSchema"] if structured else None)["function"]["parameters"]
    assert Draft202012Validator(schema).is_valid(compact)
    assert _parse_conclusion(compact, completion_contract=contract).to_dict() == (
        _parse_conclusion(expanded, completion_contract=contract).to_dict()
    )


@pytest.mark.parametrize("bad", [
    {"status": "candidate_completed"},
    {"status": "candidate_completed", "summary": "done", "artifact_refs": None},
    {"status": "candidate_completed", "summary": "done", "evidence_refs": "not-an-array"},
    {"status": "candidate_completed", "summary": "done", "unresolved_unknowns": [42]},
    {"status": "candidate_completed", "summary": "done", "invented_field": True},
])
def test_compact_plain_does_not_relax_nonempty_field_or_shape_validation(bad):
    schema = _conclusion_tool()["function"]["parameters"]
    assert not Draft202012Validator(schema).is_valid(bad)
    with pytest.raises((TypeError, ValueError, KeyError)):
        _parse_conclusion(bad)


def test_structured_resultless_pause_keeps_positive_unknown_obligation():
    compact = {"status": "needs_input", "unresolved_unknowns": ["production receipt absent"]}
    schema = _conclusion_tool(CONTRACT["resultSchema"])["function"]["parameters"]
    v = Draft202012Validator(schema)
    assert v.is_valid(compact)
    c = _parse_conclusion(compact, completion_contract=CONTRACT)
    assert c.structured_result is None
    assert c.unresolved_unknowns == ("production receipt absent",)
    structured_completion_conclusion_validator(CONTRACT)(c)
    for bad in ({"status": "needs_input"}, {"status": "needs_input", "unresolved_unknowns": []},
                {"status": "candidate_completed", "unresolved_unknowns": ["absent"]}):
        assert not v.is_valid(bad)
        with pytest.raises((TypeError, ValueError, KeyError)):
            _parse_conclusion(bad, completion_contract=CONTRACT)


def test_actual_adapter_consumes_compact_wire_without_losing_nonempty_evidence():
    compact = {
        "status": "candidate_completed",
        "summary": "Verified and delivered.",
        "artifact_refs": ["delivery/families.json", "delivery/receipts.json"],
        "evidence_refs": ["inspect_candidates", "verify_candidate:beta", "publish_candidate:beta"],
    }
    expanded = {**compact, "unresolved_unknowns": []}
    transport = SequenceTransport([
        response(("call:compact", "submit_run_conclusion", compact)),
    ])
    adapter = DeepSeekTurnAdapter(
        DeepSeekSettings(api_key="k" * 40, max_output_tokens=128), transport=transport,
    )
    result = adapter.invoke(request())
    assert result.conclusion == _parse_conclusion(expanded)
    assert result.conclusion.artifact_refs == tuple(compact["artifact_refs"])
    assert result.conclusion.evidence_refs == tuple(compact["evidence_refs"])
    assert result.conclusion.unresolved_unknowns == ()
    assert len(transport.requests) == 1
    assert transport.requests[0]["max_tokens"] == 128
    assert len(canonical_bytes(compact)) < len(canonical_bytes(expanded))
