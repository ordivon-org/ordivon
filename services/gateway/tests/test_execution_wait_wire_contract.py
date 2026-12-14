"""Preserve strict observation wait semantics across the native SDK."""

from __future__ import annotations

import asyncio

import pytest
from mcp import Client

from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayService


class _ObservationOwner:
    def __init__(self):
        self.calls = []

    def is_configured(self, owner_id):
        return owner_id == "runtime.linux"

    async def call_tool(self, owner_id, tool_name, arguments):
        self.calls.append((owner_id, tool_name, arguments))
        assert owner_id == "runtime.linux" and tool_name == "job.observe"
        return {
            "jobId": arguments["jobId"],
            "status": "starting",
            "attemptState": "starting",
            "executionTerminal": False,
            "deliveryDisposition": "reconciliation_required",
            "executionDisposition": None,
            "recoveryRequired": True,
            "artifactsAvailable": False,
            "resultAvailable": False,
        }


@pytest.mark.parametrize("value", [True, False, "1", 1.0, 1.5, -1, 30_001])
def test_execution_get_native_wire_rejects_invalid_wait(value):
    owner = _ObservationOwner()

    async def run():
        async with Client(build_server(GatewayService(owner)), raise_exceptions=False) as client:
            result = await client.call_tool(
                "execution.get",
                {"operationRef": "ordivon-exec:v1:runtime.linux:job-fixture", "waitMs": value},
            )
            assert result.is_error

    asyncio.run(run())
    assert owner.calls == []


@pytest.mark.parametrize("value", [0, 1, 30_000])
def test_execution_get_native_wire_preserves_valid_wait(value):
    owner = _ObservationOwner()

    async def run():
        async with Client(build_server(GatewayService(owner)), raise_exceptions=False) as client:
            result = await client.call_tool(
                "execution.get",
                {"operationRef": "ordivon-exec:v1:runtime.linux:job-fixture", "waitMs": value},
            )
            assert not result.is_error
            record = result.structured_content
            assert record["delivery_disposition"] == "reconciliation_required"
            assert record["recovery_required"] is True

    asyncio.run(run())
    assert len(owner.calls) == 1
    assert owner.calls[0][2]["waitMs"] == value


def _inspection():
    return {
        "schemaVersion": 2,
        "generatedAtMs": 42,
        "job": {
            "jobId": "job-fixture",
            "workspaceId": "ws-one",
            "clientRequestId": "private-owner-request",
            "desiredState": "run",
            "mechanicallyConverged": False,
            "semanticCompletionEvaluated": False,
        },
        "attempts": [
            {
                "attemptId": "attempt-one",
                "state": "accepted",
                "resultAvailable": False,
                "reservationState": "held",
            }
        ],
        "attemptsTruncated": False,
        "artifacts": {"count": 0},
    }


@pytest.mark.parametrize("owner_id", ["runtime.linux", "runtime.harness", "runtime.windows"])
def test_effect_selection_without_prose(owner_id):
    from unittest.mock import AsyncMock

    owner = _ObservationOwner()
    owner.call_tool = AsyncMock(return_value=_inspection())
    ref = f"ordivon-exec:v1:{owner_id}:job-fixture"

    async def run():
        async with Client(build_server(GatewayService(owner)), raise_exceptions=False) as client:
            candidates = [
                t.name
                for t in (await client.list_tools()).tools
                if t.annotations
                and t.annotations.read_only_hint is True
                and t.input_schema.get("required") == ["operationRef"]
                and (t.output_schema or {}).get("properties", {}).get("kind", {}).get("const")
                == "ordivon.gateway-execution-inspection"
            ]
            assert candidates == ["execution.inspect"]
            result = await client.call_tool(candidates[0], {"operationRef": ref})
            assert not result.is_error
            data = result.structured_content
            assert data["operation_ref"] == ref and data["owner_id"] == owner_id
            assert data["native_id"] == "job-fixture" and data["workspace_id"] == "ws-one"
            assert data.get("resolution") is None and data["mechanically_converged"] is False
            assert data["attempts"][0]["state"] == "accepted"
            assert data["semantic_completion_evaluated"] is False
            assert data["artifact_count"] == 0
            assert "private-owner-request" not in str(data)
            assert {"terminal", "delivery_disposition", "artifact_ids"}.isdisjoint(data)

    asyncio.run(run())
    owner.call_tool.assert_awaited_once_with(
        owner_id, "job.get", {"schemaVersion": 1, "jobId": "job-fixture", "eventLimit": 1}
    )


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p["job"].update(jobId="job-other"),
        lambda p: p["job"].update(mechanicallyConverged=1),
        lambda p: p["job"].pop("semanticCompletionEvaluated"),
        lambda p: p["job"].update(semanticCompletionEvaluated=True),
        lambda p: p["job"].update(semanticCompletionEvaluated=0),
        lambda p: p["artifacts"].update(count=False),
        lambda p: p["attempts"][0].update(exitCode=True),
        lambda p: p["attempts"].extend(p["attempts"]),
        lambda p: p.pop("attemptsTruncated"),
        lambda p: p.update(schemaVersion=1),
    ],
)
def test_malformed_inspection_does_not_reconcile(change):
    from unittest.mock import AsyncMock

    payload = _inspection()
    change(payload)
    owner = _ObservationOwner()
    owner.call_tool = AsyncMock(return_value=payload)

    async def run():
        async with Client(build_server(GatewayService(owner)), raise_exceptions=False) as client:
            result = await client.call_tool(
                "execution.inspect", {"operationRef": "ordivon-exec:v1:runtime.linux:job-fixture"}
            )
            assert result.is_error
            error = result.structured_content["error"]
            assert error["origin"] == "gateway_adapter"
            assert error["code"] in {
                "INSPECTION_IDENTITY_MISMATCH",
                "UNSUPPORTED_INSPECTION_SCHEMA",
                "INVALID_INSPECTION_EVIDENCE",
                "DUPLICATE_INSPECTION_ATTEMPT",
            }

    asyncio.run(run())
    assert [c.args[1] for c in owner.call_tool.await_args_list] == ["job.get"]


@pytest.mark.parametrize("available", [True, False, None])
def test_inquiry_preserves_bound_inspection_across_admission_changes(available):
    class Owner(_ObservationOwner):
        async def call_tool(self, owner_id, tool_name, arguments):
            self.calls.append((owner_id, tool_name, arguments))
            if tool_name == "runtime.describe":
                if available is None:
                    raise TimeoutError
                return {
                    "schemaVersion": 1,
                    "node": {"nodeId": "linux"},
                    "targets": [
                        {"target": "local_linux", "configured": True, "available": available}
                    ],
                }
            assert tool_name == "job.get"
            return _inspection()

    owner = Owner()

    async def run():
        async with Client(build_server(GatewayService(owner)), raise_exceptions=True) as client:
            reply = await client.call_tool("capability.inquire", {"capability": "execution.linux"})
            data = reply.structured_content
            assert (
                data["readiness_state"]
                == {True: "ready", False: "not_ready", None: "unknown"}[available]
            )
            checks = data["inquiry"]["next_checks"]
            assert any(c["action"] == "workspace.exec" for c in checks) is (available is True)
            choices = [
                c
                for c in checks
                if c["owner_id"] == data["owner_id"]
                and c["predicate"] == "owner.job_snapshot_observed"
                and c["effect"] == "read_only"
            ]
            assert len(choices) == 1
            choice = choices[0]
            assert choice["probe"] is None and choice["request"] is None
            tools = {t.name: t for t in (await client.list_tools()).tools}
            tool = tools[choice["action"]]
            assert tool.meta["org.ordivon/operation"]["effects"] == ["read"]
            known = {"operationRef": "ordivon-exec:v1:runtime.linux:job-fixture"}
            assert set(tool.input_schema["required"]) <= known.keys()
            result = await client.call_tool(tool.name, known)
            assert result.structured_content["operation_ref"] == known["operationRef"]
            assert result.structured_content["semantic_completion_evaluated"] is False

    asyncio.run(run())
    assert [name for _, name, _ in owner.calls] == ["runtime.describe", "job.get"]


def test_read_selection_checks_argument_values_without_dispatch_or_echo():
    class Owner(_ObservationOwner):
        async def call_tool(self, owner_id, tool_name, arguments):
            self.calls.append((owner_id, tool_name, arguments))
            assert tool_name == "runtime.describe"
            return {
                "schemaVersion": 1,
                "node": {"nodeId": "linux"},
                "targets": [{"target": "local_linux", "configured": True, "available": True}],
            }

    async def run():
        owner = Owner()
        async with Client(build_server(GatewayService(owner)), raise_exceptions=True) as client:

            async def choose(cap, goal, arguments, visible, effects=("read",)):
                result = await client.call_tool(
                    "capability.inquire",
                    {
                        "capability": cap,
                        "readQuery": {
                            "predicate": goal,
                            "visibleActions": visible,
                            "effectBudget": list(effects),
                            "arguments": arguments,
                        },
                    },
                )
                assert not result.is_error
                assert "private-request" not in str(result.structured_content)
                return result.structured_content["readSelection"]

            cap = "execution.linux"
            goal = "owner.job_snapshot_observed"
            known = {
                "capability": cap,
                "requestId": "private-request",
                "operationRef": "ordivon-exec:v1:runtime.linux:job-fixture",
            }
            read = ["execution.inspect"]
            chosen = await choose(cap, goal, known, read)
            assert chosen["matches"] == read and chosen["scope"] == "verified_http_arguments_only"
            for patch, field in [
                ({"requestId": " "}, "requestId"),
                ({"operationRef": "ordivon-exec:v1:runtime.windows:job-fixture"}, "operationRef"),
                ({"capability": "execution.windows"}, "capability"),
                ({"offset": 1}, "offset"),
            ]:
                rejected = await choose(cap, goal, known | patch, read)
                assert (
                    rejected["standing"] == "blocked"
                    and field in rejected["blocked"][0]["invalidInputs"]
                )
            partial = await choose(cap, goal, {"capability": "execution.windows"}, read)
            assert set(partial["blocked"][0]["missingInputs"]) == {"requestId", "operationRef"}
            assert partial["blocked"][0]["invalidInputs"] == ["capability"]
            bounds = await choose(
                "artifact.runtime",
                "artifact.bytes_retrievable",
                known | {"offset": -1, "maxBytes": 0},
                ["artifact.read"],
            )
            assert set(bounds["blocked"][0]["invalidInputs"]) == {"offset", "maxBytes"}
            assert bounds["blocked"][0]["missingInputs"] == ["artifactId"]
            missing = await choose(cap, goal, {"capability": cap}, read)
            assert set(missing["blocked"][0]["missingInputs"]) == {"requestId", "operationRef"}
            absent = await choose(cap, goal, known, [])
            assert absent["blocked"][0]["visibility"] == "absent"
            for patch in (
                {"maxBytes": 0},
                {"offset": -1},
                {"artifactId": " "},
                {"offset": True},
                {"capability": "artifact.runtime"},
            ):
                selection = await choose(
                    "artifact.runtime",
                    "artifact.bytes_retrievable",
                    known | {"artifactId": "out"} | patch,
                    ["artifact.read"],
                )
                assert (
                    selection["standing"] == "blocked" and selection["blocked"][0]["invalidInputs"]
                )
            page = await choose(
                "artifact.runtime",
                "artifact.bytes_retrievable",
                known | {"artifactId": "out", "maxBytes": 1},
                ["artifact.read"],
            )
            assert page["matches"] == ["artifact.read"]
            get = await choose(cap, "owner.physical_job_spawned", known, ["execution.get"])
            assert (
                get["standing"] == "blocked" and "reconcile" in get["blocked"][0]["excessEffects"]
            )
            assert owner.calls and all(c[1] == "runtime.describe" for c in owner.calls)

    asyncio.run(run())


def test_selection_rejects_impossible_result_partitions():
    from jsonschema import Draft202012Validator
    from pydantic import ValidationError

    from ordivon_gateway.contracts import ReadSelection

    schema = Draft202012Validator(ReadSelection.model_json_schema())
    read = "execution.inspect"
    denied = {"action": read, "visibility": "absent", "missingInputs": [], "excessEffects": []}
    for standing, matches, blocked in [
        ("unique", [], []),
        ("unique", [read, "execution.resolve"], []),
        ("blocked", [read], [denied]),
        ("route_changed", [read], []),
        ("unique", ["workspace.exec"], []),
        ("unique", [read], [denied]),
        ("ambiguous", [read, read], []),
        ("no_match", [], [denied]),
        ("blocked", [], [denied, denied]),
    ]:
        body = {"standing": standing, "matches": matches, "blocked": blocked}
        assert not schema.is_valid(body)
        with pytest.raises(ValidationError):
            ReadSelection.model_validate(body)


def test_read_proposal_rejects_unknown_keys_without_echo_or_owner_io():
    async def run():
        owner = _ObservationOwner()
        async with Client(build_server(GatewayService(owner)), raise_exceptions=False) as client:
            query = {
                "visibleActions": [],
                "arguments": {"unknown": "private-canary"},
                "effectBudget": ["read"],
            }
            text = '{"visibleActions":[],"effectBudget":[],"availableInputKeys":[]}'
            for patch in (
                {"readQuery": text},
                {"readQuery": "null"},
                {"readQuery": "{}"},
                {"read_query": query},
                {"readQuery": query},
                {"verifyReadOnly": "true"},
            ):
                result = await client.call_tool(
                    "capability.inquire", {"capability": "execution.linux"} | patch
                )
                assert result.is_error and "private-canary" not in str(result.content)
            assert not owner.calls

    asyncio.run(run())


def test_artifact_proposal_needs_complete_consistent_unambiguous_inventory():
    class Status:
        async def call_tool(self, owner_id, tool_name, arguments):
            assert tool_name == "runtime.describe"
            return {"schemaVersion": 1, "node": {"nodeId": owner_id}, "targets": []}

    async def run():
        async with Client(build_server(GatewayService(Status())), raise_exceptions=False) as client:
            q = {
                "visibleActions": ["artifact.read"],
                "predicate": "artifact.bytes_retrievable",
                "effectBudget": ["read"],
            }
            receipt = {
                "kind": "ordivon.gateway-execution-observation",
                "schema_version": 1,
                "capability": "execution.linux",
                "request_id": "original",
                "owner_id": "runtime.linux",
                "operation_ref": "ordivon-exec:v1:runtime.linux:job-one",
                "native_id": "job-one",
                "state": "succeeded",
                "terminal": True,
                "artifact_ids": ["one"],
                "artifact_count": 1,
                "artifacts_available": True,
                "artifact_projection_complete": True,
            }

            async def choose(src, **patch):
                output = await client.call_tool(
                    "capability.inquire",
                    {"capability": "artifact.runtime", "readQuery": q | {"receipt": src} | patch},
                )
                assert not output.is_error
                return output.structured_content["readSelection"]

            auto = await choose(receipt)
            args = {
                "capability": "execution.linux",
                "requestId": "original",
                "operationRef": receipt["operation_ref"],
                "artifactId": "one",
            }
            assert auto["proposal"] == {"name": "artifact.read", "arguments": args}
            many = receipt | {"artifact_ids": ["two", "one"], "artifact_count": 2}
            assert (await choose(many, artifactId="one"))["proposal"] == auto["proposal"]
            for src, issue in [
                (many, "ambiguous"),
                (
                    receipt
                    | {"artifact_count": 0, "artifact_ids": [], "artifacts_available": False},
                    "empty",
                ),
                (many | {"artifact_ids": ["one", "one"]}, "incomplete"),
                (receipt | {"artifact_count": 2}, "incomplete"),
                (receipt | {"artifact_projection_complete": False}, "incomplete"),
            ]:
                result = await choose(src)
                assert result["standing"] == "blocked" and not result.get("proposal")
                assert result["blocked"][0]["bindingIssue"] == issue
            assert (await choose(many, artifactId="foreign"))["blocked"][0]["invalidInputs"] == [
                "artifactId"
            ]
            for bad_id in ["界" * 85 + "xx", "a\nb"]:
                invalid = await choose(receipt | {"artifact_ids": [bad_id]})
                assert invalid["blocked"][0]["invalidInputs"] == ["artifactId"]
                explicit = await client.call_tool(
                    "capability.inquire",
                    {
                        "capability": "artifact.runtime",
                        "readQuery": q | {"arguments": args | {"artifactId": bad_id}},
                    },
                )
                assert explicit.structured_content["readSelection"]["standing"] == "blocked"
            assert (await choose(receipt | {"artifact_ids": ["界" * 85 + "x"]}))[
                "standing"
            ] == "unique"
            for bad in [
                receipt | {"schema_version": True},
                receipt | {"terminal": "false"},
                receipt | {"kind": "unknown"},
                {k: v for k, v in receipt.items() if k != "kind"},
                {k: v for k, v in receipt.items() if k != "schema_version"},
            ]:
                rejected = await client.call_tool(
                    "capability.inquire",
                    {"capability": "artifact.runtime", "readQuery": q | {"receipt": bad}},
                )
                assert rejected.is_error

    asyncio.run(run())


@pytest.mark.parametrize("name", ["artifact.read", "execution.inspect"])
def test_unique_receipt_proposal_preserves_subject_and_cannot_disappear(name):
    from jsonschema import Draft202012Validator
    from pydantic import ValidationError

    from ordivon_gateway.contracts import ReadSelection

    args = {
        "requestId": "req",
        "capability": "execution.linux",
        "operationRef": "ordivon-exec:v1:runtime.linux:job-a",
    }
    if name == "artifact.read":
        args["artifactId"] = "stdout"
    proposal = {"name": name, "arguments": args}
    selection = {
        "standing": "unique",
        "scope": "receipt_arguments_only",
        "matches": [name],
        "blocked": [],
    }
    schema = Draft202012Validator(ReadSelection.model_json_schema())
    schema.validate(selection | {"proposal": proposal})
    ReadSelection.model_validate(selection | {"proposal": proposal})
    for patch in [
        {},
        {"proposal": None},
        {"proposal": proposal, "scope": "verified_http_arguments_only"},
        *[
            {"proposal": proposal | {"arguments": args | change}}
            for change in (
                {"operationRef": "ordivon-exec:v1:runtime.windows:job-a"},
                {"capability": "execution.harness"},
                {"capability": "artifact.runtime"},
            )
        ],
    ]:
        assert not schema.is_valid(selection | patch)
        with pytest.raises(ValidationError):
            ReadSelection.model_validate(selection | patch)
