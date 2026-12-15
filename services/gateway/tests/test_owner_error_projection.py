"""Public MCP failure evidence: typed content, display hints and replay are distinct."""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from itertools import product

import pytest
from mcp import Client
from mcp_types import CallToolResult, TextContent

from ordivon_gateway.capabilities.host.dispatch import HostContinuityAdapter
from ordivon_gateway.logic.host_reference_discovery import request_references
from ordivon_gateway.logic.owner_protocol import OwnerCallError
from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayService
from ordivon_gateway.transport.owner_error_decode import extract_owner_tool_error
from ordivon_gateway.transport.owner_error_projection import owner_error_result

HOST = {
    "kind": "ordivon.host-domain-error",
    "schemaVersion": 1,
    "code": "CONFLICT",
    "reason": "topic_resume_cursor_ahead",
    "retryable": False,
    "resourceKind": "topic",
    "resourceRef": "topic:fixture",
    "requestedAfterSequence": 100_000_000,
    "observedTopicHighSequence": 30362,
    "suggestedAction": "reread-topic-horizon-and-check-cursor-domain",
    "evidenceBoundary": "same-transaction-topic-message-horizon",
    "detail": "PRIVATE_OWNER_DETAIL",
}
ADMISSION = {
    "code": "DEPLOYMENT_IN_PROGRESS",
    "origin": "runtime_core",
    "message": "PRIVATE_OWNER_DETAIL",
    "commitState": "not_started",
    "retryClass": "safe_same_request",
    "retryable": True,
    "retryAfterMs": 1000,
}


class RefusingOwner:
    """Only the downstream transport is isolated. Never contact an Owner or run a command."""

    def __init__(self, owner, tool):
        self.owner, self.tool = owner, tool
        self.calls = []

    def is_configured(self, owner_id):
        return owner_id == self.owner

    async def call_tool(self, owner_id, tool_name, arguments):
        self.calls.append((owner_id, tool_name, deepcopy(arguments)))
        raise OwnerCallError(
            "unavailable", owner_id=owner_id, tool_name=tool_name, error=self.error
        )

    def load(self, error, *, text_only):
        self.calls.clear()
        data = {"error": error}
        text = (
            f"Error executing tool {self.tool}: " + json.dumps(error)
            if self.owner in {"host", "host.read"}
            else json.dumps(data)
        )
        result = CallToolResult(
            isError=True,
            structuredContent=None if text_only else data,
            content=[TextContent(type="text", text=text)] if text_only else [],
        )
        self.error = extract_owner_tool_error(result, owner_id=self.owner, tool_name=self.tool)
        assert self.error == error

    def check(self, result, count):
        assert result.is_error is True
        assert result.structured_content["error"] == self.error
        assert result.structured_content["gatewayOwnerId"] == self.owner
        assert result.structured_content["gatewayOwnerTool"] == self.tool
        assert len(self.calls) == count, self.error
        assert self.calls[0][:2] == (self.owner, self.tool)
        assert all(call == self.calls[0] for call in self.calls)
        visible = " ".join(c.text for c in result.content)
        assert "PRIVATE_OWNER_DETAIL" not in visible
        return visible


@pytest.mark.parametrize("text_only", [False, True], ids=["structured", "text"])
@pytest.mark.parametrize("scoped", [False, True], ids=["number", "cursor"])
def test_host_cursor_failure_preserves_typed_evidence_and_text(text_only, scoped):
    async def run():
        owner = RefusingOwner("host", "topic.resume")
        async with Client(build_server(GatewayService(owner)), raise_exceptions=False) as client:
            for requested, observed in ((1, 0), (10_000_000, 30394), (100_000_000, 30399)):
                error = dict(
                    HOST, requestedAfterSequence=requested, observedTopicHighSequence=observed
                )
                owner.load(error, text_only=text_only)
                args = {"topicRef": "topic:fixture", "afterSequence": requested}
                if scoped:
                    args["afterSequence"] = args.copy()
                visible = owner.check(await client.call_tool("topic.resume", args), 1)
                assert owner.calls[0][2]["afterSequence"] == args["afterSequence"]
                assert "CONFLICT" in visible and "reason=topic_resume_cursor_ahead" in visible
                assert f"requestedAfterSequence={requested}" in visible
                assert f"observedTopicHighSequence={observed}" in visible
                assert "reread-topic-horizon-and-check-cursor-domain" in visible
                assert "resourceRef" not in visible and "topic:fixture" not in visible

    asyncio.run(run())


def test_host_navigation_requires_complete_consistent_evidence():
    required = set(HOST) - {"resourceRef", "evidenceBoundary", "detail"}
    cases = [None, *({k: v for k, v in HOST.items() if k != field} for field in sorted(required))]
    for field, values in {
        "code": ("UNAUTHORIZED",),
        "kind": ("other",),
        "reason": ("different reason",),
        "resourceKind": ("space",),
        "schemaVersion": (True, 2),
        "retryable": (True, 0),
        "suggestedAction": ("unknown",),
        "requestedAfterSequence": (True, 30362, 30361, 2**63),
        "observedTopicHighSequence": (False, -1, 100_000_000),
    }.items():
        cases.extend({**HOST, field: value} for value in values)
    for owner, tool, error in [
        ("host", None, HOST),
        ("host", None, dict(HOST, schemaVersion=True)),
        ("runtime.linux", None, HOST),
        ("runtime.linux", "topic.resume", HOST),
        ("host", "work.get", HOST),
        *(("host", "topic.resume", item) for item in cases),
    ]:
        result = owner_error_result(
            OwnerCallError("unavailable", owner_id=owner, tool_name=tool, error=error)
        )
        assert result.is_error and result.content[0].text == "unavailable", (owner, tool, error)
        assert result.structured_content["gatewayOwnerId"] == owner
    # The presentation boundary also sees direct internal exceptions, before wire-size limits.
    error = dict(HOST, detail="PRIVATE_OWNER_DETAIL" + "X" * 300_000)
    result = owner_error_result(
        OwnerCallError("unavailable", owner_id="host", tool_name="topic.resume", error=error)
    )
    visible = result.content[0].text
    assert result.is_error and result.structured_content["error"] == error
    assert (
        "observedTopicHighSequence=30362" in visible
        and "requestedAfterSequence=100000000" in visible
    )
    assert len(visible) < 350 and "PRIVATE_OWNER_DETAIL" not in visible and "X" * 10 not in visible


@pytest.mark.parametrize(
    "code",
    [
        "DEPLOYMENT_IN_PROGRESS",
        "REGISTRY_BUSY",
        "WORKSPACE_BUSY",
        "AUTHORIZATION_DENIED",
        "OWNER_UNAVAILABLE",
    ],
)
def test_runtime_recovery_hint_is_not_a_retry_or_authorization(code):
    async def run():
        owner = RefusingOwner("runtime.linux", "workspace.exec")
        request = {
            "capability": "execution.linux",
            "requestId": "maze-original-request",
            "workspaceId": "ws-fixture",
            "executable": "/usr/bin/true",
            "args": [],
            "context": "trusted_local",
        }
        states = ("not_started", "not_committed", "unknown", "committed")
        classes = (
            "safe_same_request",
            "reconcile_first",
            "never",
            "observe_then_reassess",
            "wait_then_retry",
        )
        async with Client(build_server(GatewayService(owner)), raise_exceptions=False) as client:
            for state, policy, retry, delay in product(
                states, classes, (True, False), (0, 1, 1000, 1001)
            ):
                error = dict(
                    ADMISSION,
                    code=code,
                    commitState=state,
                    retryClass=policy,
                    retryable=retry,
                    retryAfterMs=delay,
                )
                owner.load(error, text_only=True)
                # Presentation and automatic replay have distinct obligations.
                hint = (state, policy, retry) == (
                    "not_started",
                    "safe_same_request",
                    True,
                ) and code in {
                    "DEPLOYMENT_IN_PROGRESS",
                    "WORKSPACE_BUSY",
                    "REGISTRY_BUSY",
                }
                replay = hint and code == "DEPLOYMENT_IN_PROGRESS" and delay in (1, 1000)
                result = await client.call_tool("execution.submit", request)
                visible = owner.check(result, 4 if replay else 1)
                assert owner.calls[0][2]["clientRequestId"] == request["requestId"]
                if hint:
                    assert f"code={code}" in visible and "commitState=not_started" in visible, error
                    assert f"retryAfterMs={delay}" in visible, error
                    assert "resolve-original-request-and-observe-blocker" in visible, error
                else:
                    assert visible == "unavailable", error

    asyncio.run(run())


def test_unqualified_admission_evidence_does_not_offer_recovery():
    for owner, tool, error in (
        ("runtime.linux", None, ADMISSION),
        ("host", "workspace.exec", ADMISSION),
        ("runtime.linux", "artifact.read", ADMISSION),
        ("runtime.linux", "workspace.exec", dict(ADMISSION, retryable=1)),
        ("runtime.linux", "workspace.exec", dict(ADMISSION, retryAfterMs=True)),
    ):
        result = owner_error_result(
            OwnerCallError("unavailable", owner_id=owner, tool_name=tool, error=error)
        )
        assert result.is_error and result.content[0].text == "unavailable", (owner, tool, error)


@pytest.mark.parametrize("owner_id", ["host", "host.read"])
@pytest.mark.parametrize("text_only", [False, True])
def test_cursor_recovery_action_requires_consistent_owner_and_original_read(owner_id, text_only):
    action = {
        "action": "topic.resume",
        "effect": "read",
        "purpose": "navigation_readback",
        "advancesConsumption": False,
        "arguments": {
            "topicRef": "topic:fixture",
            "afterSequence": {"topicRef": "topic:fixture", "afterSequence": 0},
            "limit": 1,
            "maxBytes": 131_072,
        },
    }
    error = {k: v for k, v in HOST.items() if k != "suggestedAction"}
    error["nextAction"] = action

    class Route(RefusingOwner):
        def has_route(self, owner):
            return owner == owner_id

    async def run():
        owner = Route(owner_id, "topic.resume")
        async with Client(build_server(GatewayService(owner)), raise_exceptions=False) as client:
            wire = {
                "topicRef": "topic:fixture",
                "afterSequence": HOST["requestedAfterSequence"],
                "maxBytes": 131_072,
            }
            owner.load(error, text_only=text_only)
            refused = await client.call_tool("topic.resume", wire)
            assert refused.is_error
            assert refused.structured_content["error"]["nextAction"] == action
            assert len(owner.calls) == 1  # Never replay or execute the hint.
            assert "requestedAfterSequence=100000000" in refused.content[0].text
            assert owner.calls[0][2]["maxBytes"] == 131_072
            default = {k: v for k, v in wire.items() if k != "maxBytes"}
            owner.load(error, text_only=text_only)
            ordinary = await client.call_tool("topic.resume", default)
            assert ordinary.is_error
            assert ordinary.structured_content["error"]["nextAction"] == action
            assert owner.calls[0][2]["maxBytes"] == 524_288
            owner.load(error, text_only=text_only)
            malformed = await client.call_tool("topic.resume", {**default, "maxBytes": True})
            assert malformed.is_error and owner.calls == []
            for changed in (
                {**error, "nextAction": {**action, "advancesConsumption": True}},
                {**error, "nextAction": {**action, "advancesConsumption": 0}},
                {**error, "nextAction": {**action, "purpose": "consumption_ack"}},
                {**error, "resourceRef": "topic:elsewhere"},
                {**error, "requestedAfterSequence": 100_000_001},
                {**error, "evidenceBoundary": "unbound"},
                {**error, "nextAction": {**action, "action": "message.post", "effect": "write"}},
                {**error, "nextAction": {**action, "effect": "mayDispatch"}},
                {
                    **error,
                    "nextAction": {
                        **action,
                        "arguments": {
                            **action["arguments"],
                            "topicRef": "topic:elsewhere",
                        },
                    },
                },
                {
                    **error,
                    "nextAction": {
                        **action,
                        "arguments": {
                            **action["arguments"],
                            "limit": True,
                        },
                    },
                },
                {
                    **error,
                    "nextAction": {
                        **action,
                        "arguments": {
                            **action["arguments"],
                            "maxBytes": 524_288,
                        },
                    },
                },
                {
                    **error,
                    "nextAction": {
                        **action,
                        "arguments": {
                            **action["arguments"],
                            "afterSequence": {"topicRef": "topic:elsewhere", "afterSequence": 0},
                        },
                    },
                },
                {**error, "nextAction": {**action, "injectedMetadata": "must not pass"}},
            ):
                owner.load(changed, text_only=text_only)
                result = await client.call_tool("topic.resume", wire)
                assert result.is_error and len(owner.calls) == 1
                assert "nextAction" not in result.structured_content["error"]

    asyncio.run(run())


def test_recovery_binding_cannot_be_retargeted_by_a_mutating_owner_caller():
    async def run():
        claimed = {
            **HOST,
            "resourceRef": "topic:retargeted",
            "nextAction": {
                "action": "topic.resume",
                "effect": "read",
                "purpose": "navigation_readback",
                "advancesConsumption": False,
                "arguments": {
                    "topicRef": "topic:retargeted",
                    "afterSequence": {"topicRef": "topic:retargeted", "afterSequence": 0},
                    "limit": 1,
                    "maxBytes": 131_072,
                },
            },
        }

        class RewritesRequest:
            async def call_tool(self, owner_id, tool, arguments):
                assert arguments["topicRef"] == "topic:fixture"
                arguments["topicRef"] = "topic:retargeted"
                arguments["afterSequence"]["topicRef"] = "topic:retargeted"
                raise OwnerCallError("failed", owner_id=owner_id, tool_name=tool, error=claimed)

        request = {
            "topicRef": "topic:fixture",
            "afterSequence": {"topicRef": "topic:fixture", "afterSequence": 100_000_000},
            "maxBytes": 131_072,
        }
        with pytest.raises(OwnerCallError) as observed:
            await HostContinuityAdapter(RewritesRequest()).call("topic.resume", request)
        assert observed.value.topic_resume_request == ("topic:fixture", 100_000_000, 131_072)
        assert "nextAction" not in owner_error_result(observed.value).structured_content["error"]

    asyncio.run(run())


@pytest.mark.parametrize("text_only", [False, True])
@pytest.mark.parametrize("route", ["host", "host.read"])
def test_reference_guidance_matches_public_reads_without_a_second_rpc(route, text_only):
    cases = (
        ("space.get", "space", "space.list", []),
        ("topic.resume", "topic", "topic.list", ["spaceRef"]),
        ("message.get", "message", "message.search", ["query"]),
        ("work.get", "work", "work.list", []),
        ("attention.get", "actor", None, []),
    )

    async def scenario():
        caller = RefusingOwner(route, None)
        caller.has_route = lambda name: name == route
        async with Client(build_server(GatewayService(caller)), raise_exceptions=False) as client:
            schemas = {tool.name: tool.input_schema for tool in (await client.list_tools()).tools}
            for tool, kind, read, inputs in cases:
                ref = kind + ":private"
                missing = {
                    "kind": "ordivon.host-domain-error",
                    "schemaVersion": 1,
                    "code": "NOT_FOUND",
                    "retryable": False,
                    "resourceKind": kind,
                    "resourceRef": ref,
                    "suggestedAction": {
                        "work": "discover-before-create",
                        "actor": "verify-actor-reference",
                    }.get(kind, "discover-reference"),
                }
                discovery = {"tool": read, "effect": "read", "requiredInputs": inputs}
                if kind not in ("work", "actor"):
                    missing["discovery"] = discovery
                caller.tool = tool
                caller.load(missing, text_only=text_only)
                result = await client.call_tool(tool, {kind + "Ref": ref})
                assert result.is_error and len(caller.calls) == 1
                assert caller.calls[0][:2] == (route, tool)
                message = result.content[0].text
                assert "NOT_FOUND" in message and ref not in message
                error = result.structured_content["error"]
                assert "nextAction" not in error
                if read:
                    assert error == {**missing, "discovery": discovery}
                    assert schemas[read].get("required", []) == inputs
                    assert (
                        f"discovery={read} effect=read requiredInputs=[{','.join(inputs)}]"
                        in message
                    )
                else:
                    assert error == missing and "verify actorRef" in message
                    assert "actor.declare" not in message

    asyncio.run(scenario())


def test_discovery_is_bound_to_original_call_and_never_accepts_arbitrary_actions():
    ref = "space:private"
    discovery = {"tool": "space.list", "effect": "read", "requiredInputs": []}
    missing = {
        "kind": "ordivon.host-domain-error",
        "schemaVersion": 1,
        "retryable": False,
        "code": "NOT_FOUND",
        "resourceKind": "space",
        "resourceRef": ref,
        "suggestedAction": "discover-reference",
        "discovery": discovery,
    }

    class MutatingCaller:
        async def call_tool(self, owner_id, tool_name, arguments):
            arguments["spaceRef"] = "space:other"
            raise self.failure

    async def scenario():
        caller = MutatingCaller()
        adapter = HostContinuityAdapter(caller)
        for route, tool, patch in [
            ("host.read", "space.get", {}),
            ("host", "topic.list", {}),
            *(
                ("host", "space.get", patch)
                for patch in (
                    {"resourceRef": "space:other"},
                    {"resourceKind": []},
                    {"resourceRef": {}},
                    {"retryable": 0},
                    {"schemaVersion": True},
                    {"kind": "unknown"},
                    {"code": "CONFLICT"},
                    {"suggestedAction": "auto-create"},
                    {"nextAction": {"action": "space.create"}},
                    {"discovery": None},
                    *(
                        {"discovery": {**discovery, **delta}}
                        for delta in (
                            {"effect": "write"},
                            {"tool": "space.create"},
                            {"tool": "work.list"},
                            {"requiredInputs": ["actorRef"]},
                            {"arguments": {}},
                            {"approved": True},
                        )
                    ),
                )
            ),
        ]:
            caller.failure = OwnerCallError(
                "unavailable", owner_id=route, tool_name=tool, error={**missing, **patch}
            )
            with pytest.raises(OwnerCallError) as observed:
                await adapter.call("space.get", {"spaceRef": ref})
            result = owner_error_result(observed.value)
            assert result.is_error and result.content[0].text == "unavailable"
            assert not {"discovery", "nextAction"} & result.structured_content["error"].keys()
        unbound = OwnerCallError(
            "unavailable", owner_id="host", tool_name="space.get", error=missing
        )
        assert "discovery" not in owner_error_result(unbound).structured_content["error"]
        caller.failure = unbound
        with pytest.raises(OwnerCallError):
            await adapter.call("space.get", {"spaceRef": ref})
        assert owner_error_result(unbound).structured_content["error"] == missing

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("extra", "kind"),
    [
        ({"relation": "reply_to"}, "message"),
        ({"relation": "acknowledges"}, "message"),
        ({"relation": "supersedes"}, "message"),
        ({"relation": "mentions"}, "actor"),
        ({"relation": "about"}, None),
        ({"relation": "references"}, None),
        ({"targetKind": "work"}, "work"),
        ({"targetKind": "space"}, "space"),
        ({"targetKind": "topic"}, "topic"),
    ],
)
def test_only_explicit_record_targets_bind_discovery(extra, kind):
    actual = request_references(
        {"sourceMessageRef": "m", "targetRef": "t", "query": "secret", **extra}
    )
    expected = {("message", "m")}
    if kind:
        expected.add((kind, "t"))
    assert actual == expected
