"""Storage-neutral runtime bridge test fixtures; shared by native consumers."""

from __future__ import annotations

from dataclasses import replace

from anc_canonical import JsonValue, canonical_digest

from ordivon_harness.core_contracts import HarnessBoundReference, HarnessRunContract
from ordivon_harness.execution_binding import (
    HarnessExecutionBinding,
)
from ordivon_harness.ordivon.loop import RunBudget
from ordivon_harness.ordivon.model import (
    AgentRunConclusion,
    AgentToolCall,
    AgentToolDefinition,
    AgentTurnResult,
    ScriptedTurnAdapter,
)
from ordivon_harness.ordivon.run_continuity import (
    EventSourcedRunContinuity,
)
from ordivon_harness.ordivon.runtime_bridge import (
    INDEPENDENT_SEARCH_TOOL_GRANT_DIGEST,
    INDEPENDENT_SEARCH_TOOL_SURFACE_DIGEST,
    HarnessRuntimeBridge,
)
from ordivon_harness.protocol import HarnessRecoveryConsequence
from ordivon_harness.run_state import HarnessRunState
from ordivon_harness.runtime_port import (
    HarnessRuntimeClientError,
    HarnessRuntimeErrorDetail,
    HarnessRuntimeToolRejected,
)

DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
DIGEST_C = "sha256:" + "c" * 64

PATCH_WORKSPACE_DEFINITION = AgentToolDefinition(
    name="patch_workspace",
    description="Apply one exact digest-bound Workspace Patch.",
    input_schema={
        "type": "object",
        "properties": {
            "files": {"type": "array", "minItems": 1},
            "maxDiffBytes": {"type": "integer", "minimum": 1},
        },
        "required": ["files"],
        "additionalProperties": False,
    },
)
PATCH_TOOL_SURFACE_DIGEST = canonical_digest(
    {
        "schemaVersion": 1,
        "kind": "ordivon.test-patch-tool-surface",
        "tools": [PATCH_WORKSPACE_DEFINITION.to_dict()],
    }
)
PATCH_TOOL_GRANT_DIGEST = canonical_digest(
    {
        "schemaVersion": 1,
        "kind": "ordivon.test-patch-tool-grant",
        "tools": ["patch_workspace"],
        "runtimeOperations": ["workspace.patch", "workspace.patch.get"],
        "workspaceMutationAllowed": True,
    }
)


class PatchGrant:
    allow_opaque_exec = False

    def allows_path(self, name: str, relative_path: str) -> bool:
        return name == "patch_workspace" and relative_path == "README.md"

    def execution_check(self, check_id: str):
        raise KeyError(check_id)


class WorkspaceChangeRuntimeBridge(HarnessRuntimeBridge):
    recovery_consequence = HarnessRecoveryConsequence.WORKSPACE_CHANGE_POSSIBLE


class FakePatchRuntime:
    def __init__(self, mode: str = "direct") -> None:
        self.mode = mode
        self.calls: list[tuple[str, dict[str, JsonValue]]] = []
        self.client_request_id: str | None = None
        self.patch_count = 0

    def call_tool(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        self.calls.append((name, arguments))
        if name == "workspace.patch":
            self.patch_count += 1
            request_id = arguments.get("clientRequestId")
            assert isinstance(request_id, str)
            self.client_request_id = request_id
            if self.mode.startswith("loss_"):
                raise HarnessRuntimeClientError("injected Patch response loss")
            if self.mode == "reject":
                raise HarnessRuntimeToolRejected(
                    name,
                    HarnessRuntimeErrorDetail(
                        code="revision_mismatch",
                        message="source digest changed",
                        commit_state="not_committed",
                        retryable=False,
                        field="files[0].expectedDigest",
                    ),
                )
            return {
                "operationId": "patch:test:direct",
                "clientRequestId": request_id,
                "requestDigest": DIGEST_A,
                "replayed": False,
                "patch": {"workspaceId": "ws", "files": []},
            }
        if name == "workspace.patch.get":
            request_id = arguments.get("clientRequestId")
            assert isinstance(request_id, str)
            state = self.mode.removeprefix("loss_")
            result: dict[str, JsonValue] = {
                "operationId": "patch:test:status",
                "clientRequestId": request_id,
                "requestDigest": DIGEST_A,
                "workspaceId": "ws",
                "state": state,
            }
            if state == "committed":
                result["patch"] = {"workspaceId": "ws", "files": []}
            return result
        raise AssertionError(f"unexpected Runtime tool: {name}")



class FixedClock:
    def __init__(self, value: int = 1_000) -> None:
        self.value = value

    def __call__(self) -> int:
        return self.value

    def advance(self, delta: int = 1) -> int:
        self.value += delta
        return self.value


class FakeRuntime:
    def __init__(self, mode: str = "direct") -> None:
        self.mode = mode
        self.calls: list[tuple[str, dict[str, JsonValue]]] = []
        self.workspace_exec_count = 0
        self.job_id = "job:p0-independent-search-001"
        self.client_request_id: str | None = None
        self.workspace_id: str | None = None
        self.recovery_observations_remaining = 0

    def terminal(self) -> dict[str, JsonValue]:
        assert self.client_request_id is not None
        recovery_required = self.recovery_observations_remaining > 0
        return {
            "schemaVersion": 1,
            "jobId": self.job_id,
            "clientRequestId": self.client_request_id,
            "status": "succeeded",
            "executionTerminal": True,
            "executionDisposition": "succeeded",
            "deliveryDisposition": (
                "reconciliation_required" if recovery_required else "committed"
            ),
            "recoveryRequired": recovery_required,
            "semanticCompletionEvaluated": False,
            "resultAvailable": True,
            "artifacts": [],
            "stdoutTail": (
                '{"type":"match","data":{"path":{"text":"src/demo.py"},'
                '"lines":{"text":"class HarnessExecutionBinding:\\n"},'
                '"line_number":12,"absolute_offset":180,'
                '"submatches":[{"start":6,"end":29}]}}\n'
            ),
            "stderrTail": "",
        }

    @staticmethod
    def assert_task_list_arguments(arguments: dict[str, JsonValue]) -> None:
        if set(arguments) - {"limit", "clientRequestId", "workspaceId", "cursor"}:
            raise AssertionError(f"task.list received unsupported fields: {arguments}")
        if arguments.get("limit") != 100:
            raise AssertionError("task.list limit differs")
        if not isinstance(arguments.get("clientRequestId"), str):
            raise AssertionError("task.list clientRequestId differs")
        if not isinstance(arguments.get("workspaceId"), str):
            raise AssertionError("task.list workspaceId differs")

    def call_tool(
        self,
        name: str,
        arguments: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        self.calls.append((name, arguments))
        if name == "workspace.exec":
            self.workspace_exec_count += 1
            request_id = arguments.get("clientRequestId")
            assert isinstance(request_id, str)
            self.client_request_id = request_id
            self.workspace_id = arguments["execution"]["workspaceId"]
            if self.mode == "loss":
                raise HarnessRuntimeClientError(
                    "injected transport response loss after Runtime admission"
                )
            if self.mode == "reject":
                raise HarnessRuntimeToolRejected(
                    name,
                    HarnessRuntimeErrorDetail(
                        code="invalid_argument",
                        message="scripted request rejection",
                        commit_state="not_committed",
                        retryable=False,
                        field="execution.args",
                    ),
                )
            return self.terminal()
        if name == "task.list":
            self.assert_task_list_arguments(arguments)
            request_id = arguments.get("clientRequestId")
            assert isinstance(request_id, str)
            if self.mode == "zero":
                jobs: list[JsonValue] = []
            elif self.mode == "multiple":
                jobs = [
                    {
                        "jobId": self.job_id,
                        "clientRequestId": request_id,
                        "workspaceId": self.workspace_id,
                        "status": "succeeded",
                    },
                    {
                        "jobId": "job:p0-independent-search-duplicate",
                        "clientRequestId": request_id,
                        "workspaceId": self.workspace_id,
                        "status": "succeeded",
                    },
                ]
            else:
                jobs = [
                    {
                        "jobId": self.job_id,
                        "clientRequestId": request_id,
                        "workspaceId": self.workspace_id,
                        "status": "succeeded",
                    }
                ]
            return {
                "schemaVersion": 1,
                "jobs": jobs,
                "nextCursor": None,
            }
        if name == "task.observe":
            if self.recovery_observations_remaining > 0:
                self.recovery_observations_remaining -= 1
            return self.terminal()
        raise AssertionError(f"unexpected Runtime tool: {name}")


def contract(suffix: str) -> HarnessRunContract:
    return HarnessRunContract(
        harness_run_id=f"harness-run:p0-runtime-{suffix}",
        harness_implementation_id="ordivon-harness@0.7.0-dev",
        caller_id="caller:p0-independent-runtime",
        caller_run_ref=f"trial:p0-runtime-{suffix}",
        objective_ref=HarnessBoundReference(
            f"objective:p0-runtime-{suffix}", "objective", DIGEST_A
        ),
        context_refs=(HarnessBoundReference(f"context:p0-runtime-{suffix}", "context", DIGEST_B),),
        provider_id="provider:scripted",
        adapter_id=ScriptedTurnAdapter.adapter_id,
        requested_model_id=ScriptedTurnAdapter.model_id,
        tool_catalog_digest=INDEPENDENT_SEARCH_TOOL_SURFACE_DIGEST,
        tool_grant_digest=INDEPENDENT_SEARCH_TOOL_GRANT_DIGEST,
        budget={
            "maxModelCalls": 3,
            "maxToolCalls": 2,
            "maxWallTimeMs": 10_000,
        },
        completion_contract={"mode": "record"},
        system_manifest_ref=HarnessBoundReference(
            f"system-manifest:p0-runtime-{suffix}",
            "system-manifest",
            DIGEST_C,
        ),
        created_at_ms=1_000,
    )


def patch_contract(suffix: str) -> HarnessRunContract:
    return replace(
        contract(suffix),
        tool_catalog_digest=PATCH_TOOL_SURFACE_DIGEST,
        tool_grant_digest=PATCH_TOOL_GRANT_DIGEST,
    )


def patch_call(suffix: str) -> AgentToolCall:
    return AgentToolCall(
        tool_call_id=f"tool-call:p0-runtime-{suffix}-patch",
        name="patch_workspace",
        arguments={
            "files": [
                {
                    "relativePath": "README.md",
                    "expectedDigest": DIGEST_A,
                    "edits": [
                        {
                            "range": {
                                "start": {"line": 1, "column": 0},
                                "end": {"line": 1, "column": 5},
                            },
                            "expectedText": "alpha",
                            "replacement": "omega",
                        }
                    ],
                }
            ],
            "maxDiffBytes": 4096,
        },
    )




def execution_binding(
    run_contract: HarnessRunContract,
    continuity: EventSourcedRunContinuity,
) -> HarnessExecutionBinding:
    binding = continuity.binding
    references = (
        dict(
            namespace="ordivon.harness",
            type="harness_run",
            id=run_contract.harness_run_id,
            generation=str(binding.assignment_generation),
            digest=binding.digest,
        ),
        dict(
            namespace="ordivon.harness",
            type="run_contract",
            id=f"harness-run-contract:{run_contract.digest[7:31]}",
            generation="1",
            digest=run_contract.digest,
        ),
        dict(
            namespace="ordivon.harness",
            type="tool_grant",
            id=f"tool-grant:{run_contract.tool_grant_digest[7:31]}",
            generation="1",
            digest=run_contract.tool_grant_digest,
        ),
    )
    return HarnessExecutionBinding(
        harness_run_id=run_contract.harness_run_id,
        workspace_ref=f"workspace:{run_contract.harness_run_id.removeprefix('harness-run:')}",
        runtime_references=references,
    )


def budget() -> RunBudget:
    return RunBudget(
        max_model_calls=3,
        max_tool_calls=2,
        max_observation_bytes=16_384,
        max_wall_time_ms=10_000,
        max_total_tokens=10_000,
        max_model_retries=1,
    )


def tool_turn(suffix: str) -> AgentTurnResult:
    return AgentTurnResult(
        model_call_id=f"model-call:p0-runtime-{suffix}-1",
        model_id=ScriptedTurnAdapter.model_id,
        content=None,
        tool_calls=(
            AgentToolCall(
                tool_call_id=f"tool-call:p0-runtime-{suffix}-search",
                name="search_workspace",
                arguments={
                    "query": "HarnessExecutionBinding",
                    "relativePath": "src",
                    "maxMatches": 20,
                },
            ),
        ),
        conclusion=None,
        usage={"inputTokens": 12, "outputTokens": 8},
        finish_reason="tool_calls",
        raw_response_digest=canonical_digest({"turn": suffix, "kind": "tool"}),
    )


def completed_turn(suffix: str) -> AgentTurnResult:
    return AgentTurnResult(
        model_call_id=f"model-call:p0-runtime-{suffix}-2",
        model_id=ScriptedTurnAdapter.model_id,
        content="located the execution binding",
        tool_calls=(),
        conclusion=AgentRunConclusion(
            status="candidate_completed",
            summary="Independent Runtime search completed.",
        ),
        usage={"inputTokens": 24, "outputTokens": 7},
        finish_reason="stop",
        raw_response_digest=canonical_digest({"turn": suffix, "kind": "completed"}),
    )


def bound_state() -> HarnessRunState:
    return HarnessRunState(
        messages=({"role": "user", "content": "search the workspace"},),
        observations=(),
        remaining_budget={
            "modelCalls": 3,
            "modelRetries": 1,
            "toolCalls": 2,
            "wallTimeMs": 10_000,
            "observationOnlyTurns": 3,
            "noProgressTurns": 3,
        },
        requested_model_id=ScriptedTurnAdapter.model_id,
        effective_model_id=None,
        active_elapsed_ms=0,
    )
