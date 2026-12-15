"""Shared Harness/Gateway effect contract test fixtures."""

from __future__ import annotations
from anc_canonical import canonical_digest
from ordivon_harness.agent_plugin import AgentPluginMcpComponent
from ordivon_harness.core_contracts import (
    HarnessBoundReference,
    HarnessPrivacyPolicy,
    HarnessRunContract,
)
from ordivon_harness.ordivon.control import CancellationToken
from ordivon_harness.ordivon.model import (
    AgentRunConclusion,
    AgentToolCall,
    AgentTurnResult,
    ScriptedTurnAdapter,
)
from ordivon_harness.plugin_gateway_effect import (
    PluginGatewayExecutionBridgeFactory,
    PluginGatewayExecutionGrant,
)
from ordivon_harness.runtime_port import (
    HarnessWorkspaceAdmissionUnavailable,
)


class FixedClock:
    def __init__(self) -> None:
        self.value = 20_000

    def __call__(self) -> int:
        self.value += 1
        return self.value

def _digest(label: str) -> str:
    return canonical_digest({"harness-plugin-h2": label})

class GatewayExecutionFixture:
    def __init__(
        self,
        *,
        response_loss: bool = False,
        pre_dispatch_probe=None,
        cancellation: CancellationToken | None = None,
    ) -> None:
        self.response_loss = response_loss
        self.pre_dispatch_probe = pre_dispatch_probe
        self.cancellation = cancellation
        self.calls: list[tuple[str, dict]] = []
        self.operation_ref = "ordivon-exec:v1:runtime.linux:job-h2"
        self.native_id = "job-h2"

    def list_tools(self):
        def tool(name: str):
            return {
                "name": name,
                "description": name,
                "inputSchema": {"type": "object", "additionalProperties": True},
                "outputSchema": {"type": "object"},
            }

        return tuple(
            tool(name)
            for name in (
                "execution.submit",
                "execution.resolve",
                "execution.get",
                "execution.cancel",
            )
        )

    def call_tool(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        if name == "execution.submit":
            if self.pre_dispatch_probe is not None:
                self.pre_dispatch_probe(arguments)
            if self.cancellation is not None:
                self.cancellation.cancel()
            if self.response_loss:
                self.response_loss = False
                raise RuntimeError("simulated response loss after owner admission")
            return False, {
                "schema_version": 1,
                "kind": "ordivon.gateway-execution-receipt",
                "operation_ref": self.operation_ref,
                "capability": "execution.linux",
                "owner_id": "runtime.linux",
                "native_id": self.native_id,
                "state": "working",
                "terminal": False,
                "delivery_disposition": "in_progress",
            }
        if name == "execution.resolve":
            return False, {
                "schema_version": 1,
                "kind": "ordivon.gateway-execution-resolution",
                "request_id": arguments["requestId"],
                "capability": "execution.linux",
                "owner_id": "runtime.linux",
                "resolution": "found",
                "operation_ref": self.operation_ref,
                "native_id": self.native_id,
                "workspace_id": "ws-plugin-h2",
            }
        if name == "execution.cancel":
            return False, {
                "schema_version": 1,
                "kind": "ordivon.gateway-execution-receipt",
                "operation_ref": self.operation_ref,
                "capability": "execution.linux",
                "owner_id": "runtime.linux",
                "native_id": self.native_id,
                "state": "cancelling",
                "terminal": False,
                "delivery_disposition": "in_progress",
            }
        if name == "execution.get":
            return False, {
                "schema_version": 1,
                "kind": "ordivon.gateway-execution-observation",
                "operation_ref": self.operation_ref,
                "capability": "execution.linux",
                "owner_id": "runtime.linux",
                "native_id": self.native_id,
                "state": "succeeded",
                "terminal": True,
                "delivery_disposition": "committed",
                "execution_disposition": "succeeded",
                "exit_code": 0,
                "recovery_required": False,
                "artifacts_available": False,
                "artifact_ids": [],
                "artifact_count": 0,
                "artifact_projection_complete": True,
            }
        raise AssertionError(f"unexpected Gateway Tool: {name}")

def _factory(client: GatewayExecutionFixture) -> PluginGatewayExecutionBridgeFactory:
    return PluginGatewayExecutionBridgeFactory(
        AgentPluginMcpComponent(
            name="ordivon-gateway",
            transport="streamable-http",
            url="https://gateway-mcp.ordivon.com/mcp",
        ),
        client,
        PluginGatewayExecutionGrant(
            capability="execution.linux",
            workspace_id="ws-plugin-h2",
            executable_allowlist=("/usr/bin/rg",),
            env_allowlist=("ORDIVON_TEST",),
            max_timeout_ms=10_000,
        ),
    )

def _contract(factory: PluginGatewayExecutionBridgeFactory) -> HarnessRunContract:
    return HarnessRunContract(
        harness_run_id="harness-run:plugin-h2",
        harness_implementation_id="ordivon-harness@plugin-h2",
        caller_id="caller:plugin-h2",
        caller_run_ref="trial:plugin-h2",
        objective_ref=HarnessBoundReference(
            "objective:plugin-h2", "objective", _digest("objective")
        ),
        context_refs=(HarnessBoundReference("context:plugin-h2", "context", _digest("context")),),
        provider_id="provider:scripted",
        adapter_id=ScriptedTurnAdapter.adapter_id,
        requested_model_id=ScriptedTurnAdapter.model_id,
        tool_catalog_digest=factory.catalog_digest,
        tool_grant_digest=factory.grant_digest,
        budget={
            "maxModelCalls": 2,
            "maxToolCalls": 1,
            "maxObservationBytes": 65_536,
            "maxWallTimeMs": 30_000,
            "maxTotalTokens": 4_096,
            "maxModelRetries": 0,
            "maxToolCorrections": 1,
            "maxConclusionCorrections": 1,
            "maxObservationOnlyTurns": 2,
            "maxNoProgressTurns": 2,
        },
        completion_contract={"mode": "record"},
        system_manifest_ref=HarnessBoundReference(
            "manifest:plugin-h2", "system-manifest", _digest("manifest")
        ),
        created_at_ms=20_000,
        privacy=HarnessPrivacyPolicy(
            content_policy="bounded-private-content",
            allow_model_content=True,
            allow_tool_content=True,
        ),
    )

def _adapter(timeout_ms: int | None = 5_000) -> ScriptedTurnAdapter:
    arguments = {
        "executable": "/usr/bin/rg",
        "args": ["needle", "."],
        "cwdRelative": ".",
        "env": {"ORDIVON_TEST": "1"},
    }
    if timeout_ms is not None:
        arguments["timeoutMs"] = timeout_ms
    return ScriptedTurnAdapter(
        (
            AgentTurnResult(
                model_call_id="model-call:plugin-h2-tool",
                model_id=ScriptedTurnAdapter.model_id,
                content="execute",
                tool_calls=(
                    AgentToolCall(
                        tool_call_id="tool-call:plugin-h2",
                        name="execution_submit",
                        arguments=arguments,
                    ),
                ),
                conclusion=None,
                usage={"inputTokens": 1, "outputTokens": 1},
                finish_reason="tool_calls",
                raw_response_digest=_digest("tool-turn"),
            ),
            AgentTurnResult(
                model_call_id="model-call:plugin-h2-done",
                model_id=ScriptedTurnAdapter.model_id,
                content="done",
                tool_calls=(),
                conclusion=AgentRunConclusion(
                    status="candidate_completed",
                    summary="Gateway execution observed.",
                ),
                usage={"inputTokens": 1, "outputTokens": 1},
                finish_reason="stop",
                raw_response_digest=_digest("done-turn"),
            ),
        )
    )

class GatewayTextArtifacts(GatewayExecutionFixture):
    """Existing Gateway execution+artifact ports in one bounded test client."""

    stdout = "A中文B🙂C\n"

    def __init__(self, *, tamper: str | None = None):
        super().__init__()
        self.tamper = tamper

    def list_tools(self):
        return (
            *super().list_tools(),
            {
                "name": "artifact.read",
                "description": "Read exact Owner Artifact bytes",
                "inputSchema": {"type": "object"},
                "outputSchema": {"type": "object"},
            },
        )

    def call_tool(self, name, arguments):
        if name == "artifact.read":
            self.calls.append((name, dict(arguments)))
            assert arguments["maxBytes"] == 4096
            assert arguments["requestId"]
            assert arguments["capability"] == "execution.linux"
            assert arguments["operationRef"] == self.operation_ref
            assert arguments["offset"] == 0
            artifact_id = arguments["artifactId"]
            assert artifact_id in {"attempt-h2.stdout", "attempt-h2.stderr"}
            content = self.stdout if artifact_id.endswith(".stdout") else ""
            payload = {
                "operation_ref": self.operation_ref,
                "owner_id": "runtime.linux",
                "native_id": self.native_id,
                "artifact_id": artifact_id,
                "offset": 0,
                "next_offset": len(content.encode("utf-8")),
                "eof": True,
                "content": content,
                "digest": "sha256:" + "a" * 64,
            }
            if self.tamper == "wrong_job":
                payload["native_id"] = "job-unrelated"
            if self.tamper == "wrong_operation":
                payload["operation_ref"] = "ordivon-exec:v1:runtime.linux:job-unrelated"
            if self.tamper == "wrong_route":
                payload["capability"] = "execution.harness"
            if self.tamper == "wrong_owner":
                payload["owner_id"] = "runtime.windows"
            if self.tamper == "zero_progress" and artifact_id.endswith(".stdout"):
                payload.update(next_offset=0, eof=False, content="")
            return False, payload
        is_error, payload = super().call_tool(name, arguments)
        if name == "execution.get":
            payload = dict(payload)
            payload["artifact_ids"] = ["attempt-h2.stdout", "attempt-h2.stderr"]
            payload["artifact_count"] = 2
        return is_error, payload

class _SourceOnlyWorkspaceAdmission:
    def __init__(self, *, deny_turn: bool = False, deny_effect: bool = False) -> None:
        self.deny_turn = deny_turn
        self.deny_effect = deny_effect
        self.turns: list[dict[str, str]] = []
        self.effects: list[dict[str, str]] = []

    def require_turn_ready(self, **kwargs) -> None:
        self.turns.append(kwargs)
        if self.deny_turn:
            raise HarnessWorkspaceAdmissionUnavailable("no qualified RuntimePG HELD claim")

    def require_effect_ready(self, **kwargs) -> None:
        self.effects.append(kwargs)
        if self.deny_effect:
            raise HarnessWorkspaceAdmissionUnavailable("original Runtime issuer claim revoked")

def _effect_request_for_claim_contract() -> dict:
    return {
        "clientRequestId": "request:harness-r8-b-source-only",
        "execution": {
            "workspaceId": "ws-plugin-h2",
            "executable": "/usr/bin/rg",
            "args": [],
            "foreignReferences": [],
        },
    }
