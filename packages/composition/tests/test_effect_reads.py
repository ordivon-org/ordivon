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


INSPECTION = {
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


@pytest.mark.parametrize("node", ["linux", "windows", "harness"])
def test_resolution_inspection_join(node):
    # Exact join of request, resolution and inspection, independent of visibility or progress.
    owner = "runtime." + node
    capability = "execution." + node
    op = f"ordivon-exec:v1:{owner}:one"
    other = f"ordivon-exec:v1:{owner}:two"
    for pin, workspace, inspected, converged, visible in product(
        [None, op, other],
        [None, "task", "other"],
        [op, other],
        [True, False],
        [[], [RESOLVE, INSPECT]],
    ):
        req = dict(REQUEST, capability=capability, visibleActions=visible)
        if pin is not None:
            req["operationRef"] = pin
        resolved = dict(
            RESOLUTION,
            capability=capability,
            owner_id=owner,
            operation_ref=op,
            workspace_id=workspace,
        )
        shot = dict(
            INSPECTION,
            owner_id=owner,
            operation_ref=inspected,
            native_id=inspected.split(":")[-1],
            mechanically_converged=converged,
        )
        result = project_execution_reads(req, shot, resolved_by=resolved)
        if len({op, inspected, pin} - {None}) != 1:
            expected = ("conflict", "operation_ref")
        elif workspace is None:
            expected = ("unbound", "workspace_id")
        elif workspace != shot["workspace_id"]:
            expected = ("conflict", "workspace_id")
        else:
            expected = ("snapshot_supplied", None)
            assert result == project_execution_reads(dict(req, operationRef=op), shot)
        assert (result["standing"], result["blockedOn"]) == expected
        assert result["actions"] == [] and result["recommendedNextRead"] is None
        assert result["effects"] == ["read"]
        assert all(
            result[key] is False
            for key in (
                "authorityGranted",
                "automaticRetryAdmissible",
                "providerEffectEstablished",
                "currentnessEstablished",
                "domainAcceptanceEstablished",
            )
        )


def test_join_preserves_unresolved_and_rejects_conflicting_identities():
    for outcome in ["absent", "ambiguous"]:
        unresolved = dict(RESOLUTION, resolution=outcome, operation_ref=None, native_id=None)
        result = project_execution_reads(PIN, INSPECTION, resolved_by=unresolved)
        assert result["standing"] == outcome and not result["actions"]
    for record in (RESOLUTION, INSPECTION):
        for field, mismatch in {
            "request_id": "different",
            "capability": "execution.windows",
            "owner_id": "runtime.windows",
            "native_id": "other",
        }.items():
            altered = {**record, field: mismatch}
            resolution = altered if record is RESOLUTION else RESOLUTION
            snapshot = altered if record is INSPECTION else INSPECTION
            result = project_execution_reads(REQUEST, snapshot, resolved_by=resolution)
            assert result["standing"] == "conflict" and not result["actions"]
    for patch in [
        {"workspace_id": []},
        {"workspace_id": " "},
        {"schema_version": True},
        {"native_id": "bad:id"},
    ]:
        with pytest.raises(CircuitContractError):
            project_execution_reads(REQUEST, INSPECTION, resolved_by={**RESOLUTION, **patch})
        with pytest.raises(CircuitContractError):
            project_execution_reads(REQUEST, {**INSPECTION, **patch}, resolved_by=RESOLUTION)
    for invalid in [
        None,
        RECEIPT,
        RESOLUTION,
        dict(INSPECTION, semantic_completion_evaluated=True),
    ]:
        with pytest.raises(CircuitContractError):
            project_execution_reads(REQUEST, invalid, resolved_by=RESOLUTION)
    with pytest.raises(CircuitContractError):
        project_execution_reads(REQUEST, INSPECTION, resolved_by=RECEIPT)


def test_resolved_by_cli(tmp_path, monkeypatch, capsys):
    request, receipt, snapshot = (tmp_path / x for x in ["original", "resolution", "inspection"])
    request.write_text(json.dumps(dict(REQUEST, visibleActions=[])))
    snapshot.write_text(json.dumps(INSPECTION))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ordivon-effect-frontier",
            "--reads",
            str(request),
            str(snapshot),
            "--resolved-by",
            str(receipt),
        ],
    )
    for resolution, expected in [
        (RESOLUTION, "unbound"),
        (dict(RESOLUTION, workspace_id="task"), "snapshot_supplied"),
        (dict(RESOLUTION, workspace_id="unrelated"), "conflict"),
    ]:
        receipt.write_text(json.dumps(resolution))
        assert main() == 0
        result = json.loads(capsys.readouterr().out)
        assert result["standing"] == expected and result["actions"] == []
    receipt.write_text(json.dumps(RECEIPT))
    with pytest.raises(SystemExit) as exc:
        main()
    assert json.loads(exc.value.code)["error"] == "invalid_read_input"
    assert not capsys.readouterr().out
    for mode in [["--reads-schema"], ["--expected-operation-ref", OP, str(snapshot), str(request)]]:
        monkeypatch.setattr(
            sys, "argv", ["ordivon-effect-frontier", *mode, "--resolved-by", str(receipt)]
        )
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 2 and not capsys.readouterr().out
    defs = read_request_schema()["$defs"]
    for key, sample in [("resolvedBy", RESOLUTION), ("inspection", INSPECTION)]:
        validator = Draft202012Validator(defs[key])
        validator.validate(sample)
        assert not validator.is_valid(RECEIPT)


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
    inspection = INSPECTION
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


def test_read_inputs_are_linear_and_bound_to_exact_bytes(tmp_path, monkeypatch, capsys):
    import io
    from types import SimpleNamespace

    monkeypatch.chdir(tmp_path)
    documents = [REQUEST, INSPECTION, dict(RESOLUTION, workspace_id="task")]
    old = {"capability": "execution.windows", "requestId": "old"}
    (tmp_path / "-").write_text(json.dumps(old))
    for i, doc in enumerate(documents):
        (tmp_path / str(i)).write_text(json.dumps(doc))

    def invoke(args, stream):
        monkeypatch.setattr(sys, "argv", ["frontier", "--reads", *args])
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=stream))
        return main()

    for mask in product([False, True], repeat=3):
        locations = ["-" if flag else str(i) for i, flag in enumerate(mask)]
        argv = [*locations[:2], "--resolved-by", locations[2]]
        stream = io.BytesIO(json.dumps(documents[mask.index(True)] if any(mask) else {}).encode())
        if sum(mask) > 1:
            with pytest.raises(SystemExit) as exc:
                invoke(argv, stream)
            assert exc.value.code == 2 and stream.tell() == 0
            assert not capsys.readouterr().out
        else:
            assert invoke(argv, stream) == 0
            assert json.loads(capsys.readouterr().out) == project_execution_reads(
                REQUEST, INSPECTION, resolved_by=documents[2]
            )
            assert bool(stream.tell()) == any(mask)

    assert invoke(["./-"], io.BytesIO(b"{}")) == 0
    assert json.loads(capsys.readouterr().out) == project_execution_reads(old)
    for bad in [b"", b"\xff", b'{"requestId":"duplicate",' + json.dumps(REQUEST).encode()[1:]]:
        with pytest.raises(SystemExit) as exc:
            invoke(["-"], io.BytesIO(bad))
        assert json.loads(exc.value.code)["error"] == "invalid_read_input"


@pytest.mark.parametrize(
    "flags",
    [
        ["--reads", "-", "--reads", "old"],
        ["--reads", "old", "--reads", "-"],
        ["--reads", "-", "a", "--resolved-by", "b", "--resolved-by", "c"],
        *[
            ["a", "b", "--expected-operation-ref", OP, flag, "x", flag, "y"]
            for flag in [
                "--expected-operation-ref",
                "--previous-observation",
                "--goal-alternatives",
            ]
        ],
    ],
)
def test_duplicate_binding_is_rejected_before_reading(flags, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["frontier", *flags])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
