from __future__ import annotations

import json
import sys
from itertools import product

import pytest
from jsonschema import Draft202012Validator
from test_effect_reconciliation_r1 import gateway_observation

from ordivon_composition.effect_reconciliation_r1 import (
    main,
    project_execution_reads,
    read_request_schema,
)
from ordivon_composition.json_evidence import CircuitContractError

INSPECT, RESOLVE = "execution.inspect", "execution.resolve"
REQUEST = {"capability": "execution.linux", "requestId": "req-1"}
OP = "ordivon-exec:v1:runtime.linux:one"
PIN = {**REQUEST, "operationRef": OP}
RECEIPT = {
    "schema_version": 1,
    "kind": "ordivon.gateway-execution-receipt",
    "capability": REQUEST["capability"],
    "owner_id": "runtime.linux",
    "native_id": "one",
    "operation_ref": OP,
    "state": "accepted",
    "terminal": False,
    "delivery_disposition": "in_progress",
}
RESOLUTION = {
    "schema_version": 1,
    "kind": "ordivon.gateway-execution-resolution",
    "request_id": "req-1",
    "capability": REQUEST["capability"],
    "owner_id": "runtime.linux",
    "resolution": "found",
    "operation_ref": OP,
    "native_id": "one",
}


@pytest.mark.parametrize("node", ["linux", "windows", "harness"])
def test_exact_read_relation(node):
    # Independent relational oracle for Reattachment.inspect_iff and resolve_iff.
    cap, owner = f"execution.{node}", f"runtime.{node}"
    base = dict(REQUEST, capability=cap)
    ops = [f"ordivon-exec:v1:{owner}:{i}" for i in ("one", "two")]
    for pin, source, linked, visible in product(
        [None, *ops], [None, *ops], [False, True], [[], [RESOLVE], [INSPECT], [RESOLVE, INSPECT]]
    ):
        request = dict(base, visibleActions=[*visible, "execution.get"])
        if pin:
            request["operationRef"] = pin
        receipt = None
        if source:
            receipt = dict(
                RECEIPT,
                capability=cap,
                owner_id=owner,
                native_id=source.split(":")[-1],
                operation_ref=source,
            )
            if linked:
                receipt["request_id"] = base["requestId"]
        value = project_execution_reads(request, receipt)
        allowed = []
        for op in ops:
            if (op == pin and source in (op, None)) or (not pin and source == op and linked):
                allowed.append({"name": INSPECT, "arguments": dict(base, operationRef=op)})
        if not pin and not (linked and source):
            allowed.append({"name": RESOLVE, "arguments": base})
        offered = [row for row in allowed if row["name"] in visible]
        if allowed and not offered:
            assert value["blockedOn"] == allowed[0]["name"]
        assert value["actions"] == offered
        assert value["standing"] == ("proposed" if offered else "hidden" if allowed else "conflict")
        assert value["effects"] == ["read"]
        assert all(
            value[k] is False
            for k in (
                "authorityGranted",
                "automaticRetryAdmissible",
                "providerEffectEstablished",
                "currentnessEstablished",
                "domainAcceptanceEstablished",
            )
        )


def test_loss_resolution_inspection_stops_without_dispatch():
    start = project_execution_reads(REQUEST)
    assert start["actions"] == [{"name": RESOLVE, "arguments": REQUEST}]
    found = project_execution_reads(REQUEST, RESOLUTION)
    assert found["actions"] == [{"name": INSPECT, "arguments": PIN}]
    assert found == project_execution_reads(PIN, RECEIPT)
    inspection = {
        "kind": "ordivon.gateway-execution-inspection",
        "schema_version": 1,
        "owner_id": "runtime.linux",
        "native_id": "one",
        "operation_ref": OP,
        "workspace_id": "task",
        "generated_at_ms": 0,
        "desired_state": "run",
        "mechanically_converged": False,
        "semantic_completion_evaluated": False,
        "attempts": [],
        "attempts_truncated": False,
        "artifact_count": 0,
    }
    after = project_execution_reads(found["actions"][0]["arguments"], inspection)
    assert after["standing"] == "snapshot_supplied" and after["actions"] == []
    assert project_execution_reads(REQUEST, inspection)["actions"] == start["actions"]
    for outcome in ["absent", "ambiguous"]:
        result = project_execution_reads(
            REQUEST, dict(RESOLUTION, resolution=outcome, operation_ref=None, native_id=None)
        )
        assert result["standing"] == outcome and not result["actions"]


def test_recovery_recommendation_cannot_turn_inspection_into_dispatch():
    obs = {**gateway_observation(), **RECEIPT, "kind": "ordivon.gateway-execution-observation"}
    r = project_execution_reads(PIN, obs)
    assert r["recommendedNextRead"] == "RECONCILE_ORIGINAL_OPERATION"
    assert r["actions"] == [{"name": INSPECT, "arguments": PIN}]
    assert project_execution_reads(REQUEST, obs)["recommendedNextRead"] is None
    assert not project_execution_reads(dict(PIN, visibleActions=["execution.get"]), obs)["actions"]


@pytest.mark.parametrize(
    "change",
    [
        {"request_id": "other"},
        {"capability": "execution.windows"},
        {"owner_id": "runtime.windows"},
        {"native_id": "other"},
        {"operation_ref": OP + "-other"},
    ],
)
def test_conflicting_source_never_offers_a_call(change):
    row = project_execution_reads(PIN, {**RECEIPT, **change})
    assert row["standing"] == "conflict" and row["actions"] == []
    assert row["blockedOn"] in {"owner_id", "operation_ref", "request_id", "capability"}


@pytest.mark.parametrize(
    "patch",
    [
        {"requestId": True},
        {"requestId": " "},
        {"requestId": "x\n"},
        {"requestId": None},
        {"capability": "execution.other"},
        {"operationRef": "ordivon-exec:v1:runtime.windows:one"},
        {"visibleActions": "execution.inspect"},
        {"effectBudget": ["mayDispatch"]},
        {"operationRef": OP + ":"},
        {"operationRef": OP + "\n"},
        {"operationRef": OP + " "},
    ],
)
def test_invalid_coordinates(patch):
    with pytest.raises(CircuitContractError):
        project_execution_reads({**PIN, **patch})


@pytest.mark.parametrize(
    "patch",
    [
        {"schema_version": True},
        {"kind": "other"},
        {"terminal": 1},
        {"native_id": []},
        {"request_id": []},
        {"state": ""},
        {"delivery_disposition": "invented"},
    ],
)
def test_malformed_evidence(patch):
    with pytest.raises(CircuitContractError):
        project_execution_reads(PIN, {**RECEIPT, **patch})


def test_schema_cli_and_negative_controls(tmp_path, monkeypatch, capsys):
    def invoke(*argv):
        monkeypatch.setattr(sys, "argv", ["ordivon-effect-frontier", *map(str, argv)])
        return main()

    assert invoke("--reads-schema") == 0
    schema = json.loads(capsys.readouterr().out)
    assert schema == read_request_schema()
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(PIN)
    req, obs = tmp_path / "request", tmp_path / "receipt"
    req.write_text(json.dumps(PIN))
    obs.write_text(json.dumps(RECEIPT))
    assert invoke("--reads", req, obs) == 0
    value = json.loads(capsys.readouterr().out)
    assert value == project_execution_reads(PIN, RECEIPT)
    assert invoke("--reads", req) == 0
    assert json.loads(capsys.readouterr().out) == value
    for extra in [
        ["--actions-only"],
        ["--expected-operation-ref", OP],
        [req],
        ["--reads-schema"],
        ["--previous-observation", obs],
        ["--goal-alternatives", obs],
    ]:
        with pytest.raises(SystemExit):
            invoke("--reads", req, obs, *extra)
        assert not capsys.readouterr().out
    req.write_text('{"requestId":"a","requestId":"b","capability":"execution.linux"}')
    with pytest.raises(SystemExit):
        invoke("--reads", req)
    assert not capsys.readouterr().out
