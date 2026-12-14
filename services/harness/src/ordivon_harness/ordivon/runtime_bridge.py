from __future__ import annotations

import copy
import json

from anc_canonical import JsonValue, canonical_digest, validate_json_value

from ..agent_tool_observation import (
    HarnessArtifactReference,
    HarnessToolObservation,
)
from ..core_contracts import HarnessRunContract
from ..execution_binding import HarnessExecutionBinding
from ..protocol import (
    HarnessRecoveryConsequence,
    HarnessToolStepIntent,
    HarnessToolStepReceipt,
    HarnessToolStepStatus,
)
from ..run_state import HarnessRunState
from ..runtime_port import (
    HarnessRuntimeClient,
    HarnessRuntimeClientError,
    HarnessRuntimeToolRejected,
    HarnessWorkspaceAdmissionUnavailable,
    WorkspaceBoundEffectAdmission,
)
from .control import ExecutionControl
from .model import AgentToolCall, AgentToolDefinition
from .run_store_port import HarnessRunContinuityStore
from .runtime_lowering import RuntimeToolGrantView, lower_runtime_tool
from .agent_bridge import HarnessAgentBridge
from .tool_errors import ToolBridgeError, ToolBridgeErrorKind

SEARCH_WORKSPACE_DEFINITION = AgentToolDefinition(
    name="search_workspace",
    description=(
        "Search UTF-8 workspace text with bounded ripgrep JSON output. Submit one scalar "
        "query for the existing deep-search path, or 1..8 independent queries to share one "
        "physical observation Job while retaining per-query result/evidence identity. "
        "This operation is observation-only."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 1},
            "queries": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "minItems": 1,
                "maxItems": 8,
            },
            "relativePath": {"type": "string", "default": "."},
            "maxMatches": {
                "type": "integer",
                "minimum": 1,
                "maximum": 200,
                "default": 50,
            },
            "maxMatchesPerQuery": {
                "type": "integer",
                "minimum": 1,
                "maximum": 25,
                "default": 25,
            },
        },
        "oneOf": [
            {
                "required": ["query"],
                "not": {"required": ["queries"]},
            },
            {
                "required": ["queries"],
                "not": {"required": ["query"]},
            },
        ],
        "additionalProperties": False,
    },
)
INDEPENDENT_SEARCH_TOOL_SURFACE: dict[str, JsonValue] = {
    "schemaVersion": 1,
    "kind": "ordivon.independent-search-tool-surface",
    "tools": [SEARCH_WORKSPACE_DEFINITION.to_dict()],
}
INDEPENDENT_SEARCH_TOOL_SURFACE_DIGEST = canonical_digest(INDEPENDENT_SEARCH_TOOL_SURFACE)
INDEPENDENT_SEARCH_TOOL_GRANT: dict[str, JsonValue] = {
    "schemaVersion": 1,
    "kind": "ordivon.independent-search-tool-grant",
    "tools": ["search_workspace"],
    "runtimeOperations": ["workspace.exec"],
    "workspaceMutationAllowed": False,
}
INDEPENDENT_SEARCH_TOOL_GRANT_DIGEST = canonical_digest(INDEPENDENT_SEARCH_TOOL_GRANT)

_RUNTIME_DELIVERY_DISPOSITIONS = frozenset(
    {"in_progress", "committed", "reconciliation_required", "unknown"}
)
# Exact Runtime JobResolution states: four conclusive outcomes plus two
# uncertain outcomes form a disjoint sum at the Runtime/Harness boundary.
# These names are the Runtime-owned public JobResolution wire contract.
_RUNTIME_COMMITTED_RESOLUTIONS = frozenset({"succeeded", "failed", "timed_out", "cancelled"})
_RUNTIME_UNCERTAIN_RESOLUTIONS = frozenset({"lost", "orphaned"})
_RUNTIME_JOB_RESOLUTIONS = _RUNTIME_COMMITTED_RESOLUTIONS | _RUNTIME_UNCERTAIN_RESOLUTIONS


def _find_runtime_jobs_by_client_request(
    runtime: HarnessRuntimeClient,
    client_request_id: str,
    workspace_id: str,
    *,
    max_pages: int = 100,
) -> list[dict[str, JsonValue]]:
    if not client_request_id or client_request_id != client_request_id.strip():
        raise ValueError("Runtime clientRequestId is required and trimmed")
    if not workspace_id or workspace_id != workspace_id.strip():
        raise ValueError("Runtime Workspace identity is required and trimmed")
    if max_pages < 1:
        raise ValueError("Runtime Job lookup page limit must be positive")
    cursor: dict[str, JsonValue] | None = None
    seen_cursors: set[str] = set()
    matches: list[dict[str, JsonValue]] = []
    for _ in range(max_pages):
        arguments: dict[str, JsonValue] = {
            "limit": 100,
            "clientRequestId": client_request_id,
            "workspaceId": workspace_id,
        }
        if cursor is not None:
            arguments["cursor"] = cursor
        page = runtime.call_tool("task.list", arguments)
        validate_json_value(page)
        jobs = page.get("jobs")
        if not isinstance(jobs, list):
            raise HarnessRuntimeClientError("task.list omitted jobs")
        for item in jobs:
            if not isinstance(item, dict):
                raise HarnessRuntimeClientError("task.list returned a non-object Job")
            job = dict(item)
            if job.get("clientRequestId") != client_request_id:
                raise HarnessRuntimeClientError(
                    "filtered task.list returned another clientRequestId"
                )
            if job.get("workspaceId") != workspace_id:
                raise HarnessRuntimeClientError(
                    "filtered task.list returned a Job from another Workspace"
                )
            matches.append(job)
        next_cursor = page.get("nextCursor")
        if next_cursor is None:
            return matches
        if not isinstance(next_cursor, dict):
            raise HarnessRuntimeClientError("task.list returned an invalid cursor")
        # RuntimeJobListCursor is an exact Rust wire type:
        # {createdAtMs: u64, jobId: String} with denied unknown fields.
        # In Python bool is an int subclass; type() is required to avoid
        # admitting a forged boolean timestamp during lost-response recovery.
        timestamp = next_cursor.get("createdAtMs")
        job_id = next_cursor.get("jobId")
        if (
            set(next_cursor) != {"createdAtMs", "jobId"}
            or type(timestamp) is not int
            or not 0 <= timestamp <= 2**64 - 1
            or not isinstance(job_id, str)
            or not job_id
            or job_id != job_id.strip()
        ):
            raise HarnessRuntimeClientError("task.list cursor fields are invalid")
        typed: dict[str, JsonValue] = {"createdAtMs": timestamp, "jobId": job_id}
        digest = canonical_digest(typed)
        if digest in seen_cursors:
            raise HarnessRuntimeClientError("task.list repeated a pagination cursor")
        seen_cursors.add(digest)
        cursor = typed
    raise HarnessRuntimeClientError("task.list pagination exceeded the Harness bound")


def _require_exact_owner_effect_handoff(
    intent: HarnessToolStepIntent,
    fence,
    original_request: dict[str, JsonValue],
    owner_request: dict[str, JsonValue],
) -> None:
    """Qualify actual physical send bytes against the committed Tool Intent.

    The sole allowed post-Journal transformation for workspace.exec is
    appending precisely ONE source-authenticated DispatchFence reference.
    This does NOT create Runtime admission or prove that an external effect
    happened; the Owner remains the physical idempotency/receipt authority.
    """

    def reject() -> None:
        # Do not leak private executable arguments or identity evidence.
        raise ToolBridgeError(
            "Runtime Owner handoff differs from persisted Tool Intent/Fence",
            kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
        )

    try:
        validate_json_value(original_request)
        validate_json_value(owner_request)
        if (
            intent.runtime_operation != fence.runtime_operation
            or intent.harness_run_id != fence.harness_run_id
            or intent.digest != fence.intent_digest
            or intent.client_request_id != fence.client_request_id
            or (
                intent.runtime_operation in {"workspace.exec", "workspace.patch"}
                and (
                    original_request.get("clientRequestId") != intent.client_request_id
                    or owner_request.get("clientRequestId") != intent.client_request_id
                )
            )
            or canonical_digest(original_request) != intent.runtime_arguments_digest
        ):
            reject()

        if intent.runtime_operation != "workspace.exec":
            if canonical_digest(owner_request) != intent.runtime_arguments_digest:
                reject()
            return

        original_execution = original_request.get("execution")
        actual_execution = owner_request.get("execution")
        if not isinstance(original_execution, dict) or not isinstance(actual_execution, dict):
            reject()
        previous_refs = original_execution.get("foreignReferences")
        owner_refs = actual_execution.get("foreignReferences")
        if (
            not isinstance(previous_refs, list)
            or not isinstance(owner_refs, list)
            or any(not isinstance(item, dict) for item in previous_refs)
            or any(item.get("type") == "dispatch_fence" for item in previous_refs)
            or len(owner_refs) != len(previous_refs) + 1
            or owner_refs[:-1] != previous_refs
        ):
            reject()
        expected_fence_ref = {
            "namespace": fence.authority_namespace,
            "type": fence.authority_type,
            "id": fence.fence_id,
            "generation": str(fence.authority_generation),
            "digest": fence.digest,
        }
        if owner_refs[-1] != expected_fence_ref:
            reject()
        without_fence = dict(owner_request)
        without_fence["execution"] = {
            **actual_execution,
            "foreignReferences": previous_refs,
        }
        if canonical_digest(without_fence) != intent.runtime_arguments_digest:
            reject()
    except (TypeError, ValueError, KeyError) as error:
        raise ToolBridgeError(
            "Runtime Owner handoff has invalid canonical JSON or missing identity",
            kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
        ) from error


def _runtime_error_value(error: BaseException) -> dict[str, JsonValue]:
    if isinstance(error, HarnessRuntimeToolRejected):
        return {
            "type": type(error).__name__,
            "operation": error.operation,
            **error.detail.to_dict(),
            "safeToCorrect": error.detail.commit_state in {"not_started", "not_committed"},
        }
    return {
        "type": type(error).__name__,
        "message": str(error)[:2_048],
        "safeToCorrect": False,
    }


def _runtime_delivery_state(payload: dict[str, JsonValue]) -> str:
    """Return the safe Harness observation action from exact Runtime semantics.

    Runtime ``status`` is a compatibility summary and cannot decide whether physical
    execution has mechanically converged.  In particular, a succeeded resolution may
    still carry ``deliveryDisposition=reconciliation_required``.
    """

    execution_terminal = payload.get("executionTerminal")
    execution_disposition = payload.get("executionDisposition")
    delivery_disposition = payload.get("deliveryDisposition")
    recovery_required = payload.get("recoveryRequired")
    result_available = payload.get("resultAvailable")
    semantic_completion_evaluated = payload.get("semanticCompletionEvaluated")

    if not isinstance(execution_terminal, bool):
        raise HarnessRuntimeClientError("Runtime observation omitted executionTerminal")
    if execution_disposition is not None and (
        not isinstance(execution_disposition, str)
        or execution_disposition not in _RUNTIME_JOB_RESOLUTIONS
    ):
        raise HarnessRuntimeClientError("Runtime executionDisposition is invalid")
    if (
        not isinstance(delivery_disposition, str)
        or delivery_disposition not in _RUNTIME_DELIVERY_DISPOSITIONS
    ):
        raise HarnessRuntimeClientError("Runtime deliveryDisposition is invalid")
    if (
        delivery_disposition == "committed"
        and execution_disposition in _RUNTIME_UNCERTAIN_RESOLUTIONS
    ):
        raise HarnessRuntimeClientError(
            "Runtime committed executionDisposition contradicts uncertain resolution"
        )
    if not isinstance(recovery_required, bool):
        raise HarnessRuntimeClientError("Runtime observation omitted recoveryRequired")
    if not isinstance(result_available, bool):
        raise HarnessRuntimeClientError("Runtime observation omitted resultAvailable")
    if semantic_completion_evaluated is not False:
        raise HarnessRuntimeClientError("Runtime must not claim Harness/domain semantic completion")

    if recovery_required or delivery_disposition == "reconciliation_required":
        return "reconcile"
    if delivery_disposition == "unknown":
        # Native PG cancellation can commit a LOST control result with only
        # native-stop evidence, no Runner result.json and resultAvailable=False.
        # This is still an uncertain physical outcome, never an observed Tool
        # success. Older Runtime variants may retain a separate lost receipt.
        if not execution_terminal or execution_disposition != "lost":
            raise HarnessRuntimeClientError("Runtime unknown delivery projection is inconsistent")
        return "unknown"
    if delivery_disposition == "in_progress":
        if execution_terminal or execution_disposition is not None or result_available:
            raise HarnessRuntimeClientError("Runtime in-progress projection is inconsistent")
        return "reconcile"
    if not execution_terminal or execution_disposition is None or not result_available:
        raise HarnessRuntimeClientError("Runtime committed terminal projection is incomplete")
    return "terminal"


class HarnessRuntimeBridge(HarnessAgentBridge):
    """Independent Provider + Runtime bridge with explicit recovery consequence.

    The default surface remains observation-only. Domain-owned subclasses may strengthen
    the consequence when their exact Runtime call can execute a process or commit owner
    state; lowering/reconciliation semantics remain unchanged.
    """

    recovery_consequence = HarnessRecoveryConsequence.OBSERVATION_ONLY

    def __init__(
        self,
        contract: HarnessRunContract,
        run_store: HarnessRunContinuityStore,
        execution_binding: HarnessExecutionBinding,
        runtime: HarnessRuntimeClient,
        *,
        provider_source=None,
        provider_holder_id: str | None = None,
        tool_definitions: tuple[AgentToolDefinition, ...] | None = None,
        tool_surface_digest: str | None = None,
        tool_grant_digest: str | None = None,
        tool_grant: RuntimeToolGrantView | None = None,
        workspace_admission: WorkspaceBoundEffectAdmission | None = None,
        require_workspace_admission: bool = False,
    ) -> None:
        self._tool_definitions = tool_definitions or (SEARCH_WORKSPACE_DEFINITION,)
        self._tool_surface_digest = tool_surface_digest or INDEPENDENT_SEARCH_TOOL_SURFACE_DIGEST
        self._tool_grant_digest = tool_grant_digest or INDEPENDENT_SEARCH_TOOL_GRANT_DIGEST
        self._tool_grant = tool_grant
        self._workspace_admission = workspace_admission
        self._workspace_admission_required = require_workspace_admission
        super().__init__(
            contract,
            run_store,
            provider_source=provider_source,
            provider_holder_id=provider_holder_id,
            expected_tool_catalog_digest=self._tool_surface_digest,
            expected_tool_grant_digest=self._tool_grant_digest,
        )
        if execution_binding.harness_run_id != contract.harness_run_id:
            raise ValueError("Harness Execution Binding differs from the independent Run binding")
        if contract.tool_catalog_digest != self._tool_surface_digest:
            raise ValueError("Harness Run Contract Tool catalog differs")
        if contract.tool_grant_digest != self._tool_grant_digest:
            raise ValueError("Harness Run Contract Tool Grant differs")
        references = execution_binding.runtime_references
        if not references:
            raise ValueError("independent Runtime execution requires foreign references")
        if any(reference["namespace"] != "ordivon.harness" for reference in references):
            raise ValueError(
                "independent Runtime execution may reference only ordivon.harness authority"
            )
        run_refs = [reference for reference in references if reference["type"] == "harness_run"]
        if len(run_refs) != 1 or run_refs[0]["id"] != contract.harness_run_id:
            raise ValueError("Harness Execution Binding Run reference differs")
        contract_refs = [
            reference for reference in references if reference["type"] == "run_contract"
        ]
        if len(contract_refs) != 1 or contract_refs[0].get("digest") != contract.digest:
            raise ValueError("Harness Execution Binding Contract reference differs")
        grant_refs = [reference for reference in references if reference["type"] == "tool_grant"]
        if len(grant_refs) != 1 or grant_refs[0].get("digest") != self._tool_grant_digest:
            raise ValueError("Harness Execution Binding Tool Grant reference differs")
        self.execution_binding = execution_binding
        self.runtime = runtime
        self._seen_tool_call_ids: set[str] = set()

    def definitions(self) -> tuple[AgentToolDefinition, ...]:
        return self._tool_definitions

    def validate_runtime_catalog(self) -> None:
        if self.contract.tool_catalog_digest != self._tool_surface_digest:
            raise ToolBridgeError(
                "independent Runtime Tool catalog drifted",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )

    def require_workspace_turn_ready(self, *, turn_id: str | None = None) -> None:
        """Source-consumer hook for the caller before any possibly PAUSED model Turn.

        The injected Port must obtain current Runtime-owner evidence, not accept
        a caller-crafted Boolean/foreign reference as proof. No Port means the
        current installation cannot certify same-Workspace resume, even though
        legacy Source callers may still execute until owner cutover.
        """
        if turn_id is not None and (
            not isinstance(turn_id, str) or not turn_id or turn_id != turn_id.strip()
        ):
            raise ValueError("Workspace admission turn_id must be non-empty and trimmed")
        if self._workspace_admission is None:
            raise HarnessWorkspaceAdmissionUnavailable(
                "Runtime PG HELD/Issuer admission is not installed for this Workspace Run"
            )
        try:
            result = self._workspace_admission.require_turn_ready(
                run_ref=self.contract.harness_run_id,
                workspace_id=self.execution_binding.workspace_ref,
                tool_grant_digest=self.contract.tool_grant_digest,
                turn_id=turn_id,
            )
        except HarnessWorkspaceAdmissionUnavailable:
            raise
        except Exception as error:
            # A readback transport failure is UNKNOWN/NO_PROVIDER, not a
            # model-correctable argument problem or synthetic HELD evidence.
            raise HarnessWorkspaceAdmissionUnavailable(
                f"Runtime Workspace turn qualification unavailable: {type(error).__name__}"
            ) from error
        if result is not None:
            raise HarnessWorkspaceAdmissionUnavailable(
                "Workspace admission Port must authenticate in its owner boundary, not return a caller token"
            )

    def bind_run_state(
        self,
        *,
        messages: tuple[dict[str, JsonValue], ...],
        observations: tuple[HarnessToolObservation, ...],
        remaining_budget: dict[str, JsonValue],
        requested_model_id: str,
        effective_model_id: str | None,
        active_elapsed_ms: int | None = None,
        seen_model_call_ids: tuple[str, ...] = (),
        seen_tool_call_ids: tuple[str, ...] = (),
        provider_usage: tuple[dict[str, JsonValue], ...] = (),
        effective_model_ids: tuple[str, ...] = (),
    ) -> None:
        self.run_store.bind_state(
            HarnessRunState(
                messages=messages,
                observations=tuple(item.to_dict() for item in observations),
                remaining_budget=remaining_budget,
                requested_model_id=requested_model_id,
                effective_model_id=effective_model_id,
                active_elapsed_ms=active_elapsed_ms,
                seen_model_call_ids=seen_model_call_ids,
                seen_tool_call_ids=seen_tool_call_ids,
                provider_usage=provider_usage,
                effective_model_ids=effective_model_ids,
            )
        )

    def restore_seen_tool_calls(self, tool_call_ids: tuple[str, ...]) -> None:
        if len(tool_call_ids) != len(set(tool_call_ids)):
            raise ValueError("restored Tool Call identities must be unique")
        self._seen_tool_call_ids = set(tool_call_ids)

    def restore_current_attempt_tool_exchanges(
        self,
        observations: tuple[HarnessToolObservation, ...],
    ) -> tuple[dict[str, JsonValue], ...]:
        restorer = getattr(
            self.run_store,
            "load_current_attempt_tool_exchange_messages",
            None,
        )
        if not callable(restorer):
            raise ToolBridgeError(
                "Runtime continuity store cannot reconstruct current-attempt Tool exchanges",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        return restorer(observations)

    def execute(
        self,
        call: AgentToolCall,
        *,
        step_id: str,
    ) -> HarnessToolObservation:
        turn_token = canonical_digest(
            {"harnessRunId": self.contract.harness_run_id, "stepId": step_id}
        )[7:31]
        return self._execute(
            call,
            step_id=step_id,
            turn_id=f"turn:independent-runtime:{turn_token}",
            control=None,
        )

    def execute_with_control(
        self,
        call: AgentToolCall,
        *,
        step_id: str,
        turn_id: str,
        control: ExecutionControl,
    ) -> HarnessToolObservation:
        return self._execute(
            call,
            step_id=step_id,
            turn_id=turn_id,
            control=control,
        )

    def current_tool_step_intent(self) -> HarnessToolStepIntent:
        return self.run_store.load_current_tool_step().intent

    def reconcile_current_tool_step(
        self,
        *,
        control: ExecutionControl,
    ) -> HarnessToolObservation:
        current = self.run_store.load_current_tool_step()
        if (
            current.receipt is not None
            and current.receipt.terminal
            and current.receipt.status is not HarnessToolStepStatus.UNKNOWN
        ):
            if current.observation is None:
                raise ToolBridgeError(
                    "terminal Tool Observation content was not retained by the Privacy policy; "
                    "caller-authorized Tool content rehydration is required",
                    kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
                )
            return HarnessToolObservation.from_dict(current.observation)
        if control.stop_requested:
            raise ToolBridgeError(
                "execution control stopped before Tool reconciliation",
                kind=ToolBridgeErrorKind.CONTROL_STOPPED,
            )
        if current.intent.runtime_operation == "workspace.exec":
            observation = self._reconcile_by_client_request(
                tool_call_id=current.intent.tool_call_id,
                tool_name=current.intent.tool_name,
                client_request_id=current.intent.client_request_id,
                query=None,
                queries=None,
                relative_path=None,
                control=control,
            )
        elif current.intent.runtime_operation == "workspace.patch":
            observation = self._reconcile_workspace_patch(
                tool_call_id=current.intent.tool_call_id,
                tool_name=current.intent.tool_name,
                client_request_id=current.intent.client_request_id,
            )
        else:
            observation = self._unknown_observation(
                current.intent.tool_call_id,
                current.intent.tool_name,
                reason=(
                    "synchronous observation response was lost; the read is not blindly "
                    "redispatched during recovery"
                ),
                client_request_id=current.intent.client_request_id,
                query=None,
                relative_path=None,
                reconciled=True,
            )
        return self._record_owner_reconciliation(current, observation)

    def reconcile_current_tool_step_with_call(
        self,
        call: AgentToolCall,
        *,
        control: ExecutionControl,
    ) -> HarnessToolObservation:
        """Reconcile an active durable Tool Step with its exact recovered Tool Call.

        The Run loop reconstructs this Call from retained assistant messages and already
        verifies it against the durable Intent. Passing it here restores logical search
        metadata without widening Runtime identity or persisting a second arguments copy.
        """
        current = self.run_store.load_current_tool_step()
        if (
            call.tool_call_id != current.intent.tool_call_id
            or call.name != current.intent.tool_name
            or call.digest != current.intent.tool_call_digest
        ):
            raise ToolBridgeError(
                "recovered Tool Call differs from active durable Intent",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        if (
            current.receipt is not None
            and current.receipt.terminal
            and current.receipt.status is not HarnessToolStepStatus.UNKNOWN
        ):
            if current.observation is None:
                raise ToolBridgeError(
                    "terminal Tool Observation content was not retained by the Privacy policy; "
                    "caller-authorized Tool content rehydration is required",
                    kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
                )
            return HarnessToolObservation.from_dict(current.observation)
        if control.stop_requested:
            raise ToolBridgeError(
                "execution control stopped before Tool reconciliation",
                kind=ToolBridgeErrorKind.CONTROL_STOPPED,
            )
        if current.intent.runtime_operation == "workspace.patch":
            observation = self._reconcile_workspace_patch(
                tool_call_id=current.intent.tool_call_id,
                tool_name=current.intent.tool_name,
                client_request_id=current.intent.client_request_id,
            )
            return self._record_owner_reconciliation(current, observation)
        if current.intent.runtime_operation != "workspace.exec":
            return self.reconcile_current_tool_step(control=control)

        query = call.arguments.get("query") if call.name == "search_workspace" else None
        raw_queries = call.arguments.get("queries") if call.name == "search_workspace" else None
        queries = (
            tuple(raw_queries)
            if isinstance(raw_queries, list) and all(isinstance(item, str) for item in raw_queries)
            else None
        )
        relative_path = call.arguments.get("relativePath", ".")
        if (
            not isinstance(relative_path, str)
            or (query is not None and not isinstance(query, str))
            or (raw_queries is not None and queries is None)
        ):
            raise ToolBridgeError(
                "recovered Tool Call arguments are invalid",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        observation = self._reconcile_by_client_request(
            tool_call_id=current.intent.tool_call_id,
            tool_name=current.intent.tool_name,
            client_request_id=current.intent.client_request_id,
            query=query,
            queries=queries,
            relative_path=relative_path,
            control=control,
        )
        return self._record_owner_reconciliation(current, observation)

    def _lower_runtime_tool_call(
        self,
        call: AgentToolCall,
        *,
        step_id: str,
    ) -> tuple[str, dict[str, JsonValue], str | None]:
        """Lower one admitted model Tool without assigning domain semantics to Runtime.

        The default independent bridge uses the generic Harness ACI lowering. A
        domain-owned semantic bridge may override this hook to compile one of its
        already-admitted semantic operations into an exact Runtime request while
        retaining the same durable Tool-step and response-loss machinery.
        """
        return lower_runtime_tool(
            call,
            step_id=step_id,
            execution_binding=self.execution_binding,
            tool_grant=self._tool_grant,
            known_job_ids=frozenset(),
            known_artifacts=frozenset(),
        )

    def _execute(
        self,
        call: AgentToolCall,
        *,
        step_id: str,
        turn_id: str,
        control: ExecutionControl | None,
    ) -> HarnessToolObservation:
        # Bind one validated Tool Call to authorization, durable intent and effect.
        call = AgentToolCall.from_dict(copy.deepcopy(call.to_dict()))
        allowed = {definition.name for definition in self._tool_definitions}
        if call.name not in allowed:
            raise ToolBridgeError(
                f"independent Runtime surface does not expose {call.name}",
                kind=ToolBridgeErrorKind.MODEL_CORRECTABLE,
            )
        if call.tool_call_id in self._seen_tool_call_ids:
            raise ToolBridgeError(
                f"duplicate Tool Call identity: {call.tool_call_id}",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        if control is not None and control.stop_requested:
            raise ToolBridgeError(
                "execution control stopped before Tool preparation",
                kind=ToolBridgeErrorKind.CONTROL_STOPPED,
            )
        operation, request, external_request_id = self._lower_runtime_tool_call(
            call,
            step_id=step_id,
        )
        if operation not in {"workspace.exec", "workspace.read", "workspace.patch"}:
            raise ToolBridgeError(
                f"independent Runtime Tool lowered to unsupported operation {operation}",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        if (
            operation == "workspace.patch"
            and self.recovery_consequence != HarnessRecoveryConsequence.WORKSPACE_CHANGE_POSSIBLE
        ):
            raise ToolBridgeError(
                "workspace.patch requires WORKSPACE_CHANGE_POSSIBLE recovery consequence",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        client_request_id = external_request_id or (
            "request:harness-observation:"
            + canonical_digest(
                {
                    "harnessRunId": self.contract.harness_run_id,
                    "stepId": step_id,
                    "toolCallDigest": call.digest,
                    "runtimeOperation": operation,
                }
            )[7:39]
        )
        binding = self.run_store.binding
        durable_turn_id = self._durable_turn_id(turn_id, step_id)
        intent = HarnessToolStepIntent(
            intent_id=(
                "harness-tool-step-intent:"
                f"{self.contract.harness_run_id.removeprefix('harness-run:')}:"
                f"{call.digest[7:31]}"
            ),
            harness_run_id=self.contract.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id=durable_turn_id,
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            tool_call_digest=call.digest,
            runtime_operation=operation,
            runtime_arguments_digest=canonical_digest(request),
            client_request_id=client_request_id,
            recovery_consequence=self.recovery_consequence,
            created_at_ms=self.run_store.clock_ms(),
        )
        self.run_store.prepare_tool_step(
            intent,
            original_request=request if operation == "workspace.exec" else None,
        )
        current = self.run_store.load_current_tool_step()
        if current.intent != intent or current.fence is None:
            raise ToolBridgeError(
                "independent Tool preparation omitted its durable Fence",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        self.run_store.assert_dispatch_fence_current(current.fence)
        dispatch_request = (
            self._with_dispatch_fence(request, current.fence)
            if operation == "workspace.exec"
            else request
        )
        # The Run revision/Fence alone is NOT a proof that the exact frozen
        # physical request survived lowering and adapter composition.
        # Compare the real Owner-bound bytes before any possible effect.
        _require_exact_owner_effect_handoff(
            current.intent, current.fence, request, dispatch_request
        )
        query = call.arguments.get("query") if call.name == "search_workspace" else None
        raw_queries = call.arguments.get("queries") if call.name == "search_workspace" else None
        queries = (
            tuple(raw_queries)
            if isinstance(raw_queries, list) and all(isinstance(item, str) for item in raw_queries)
            else None
        )
        relative_path = call.arguments.get("relativePath", ".")
        if (
            not isinstance(relative_path, str)
            or (query is not None and not isinstance(query, str))
            or (raw_queries is not None and queries is None)
        ):
            raise ToolBridgeError(
                f"{call.name} arguments differ from the lowered request",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        if control is not None and control.stop_requested:
            observation = HarnessToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status="rejected",
                structured_content={
                    "type": "ExecutionControlStopped",
                    "safeToCorrect": True,
                    "clientRequestId": client_request_id,
                },
            )
            return self._record_observation(intent, observation)
        try:
            # These checks consume one injected Runtime-owner Port. The same
            # Port is reused by Gateway and built-in adapters; no second
            # authorization service or Harness PG Writer is introduced.
            if self._workspace_admission_required and self._workspace_admission is None:
                raise HarnessWorkspaceAdmissionUnavailable(
                    "Runtime Workspace effect admission is unavailable"
                )
            if self._workspace_admission is not None:
                try:
                    confirmed = self._workspace_admission.require_effect_ready(
                        run_ref=self.contract.harness_run_id,
                        workspace_id=self.execution_binding.workspace_ref,
                        tool_grant_digest=self.contract.tool_grant_digest,
                        runtime_operation=operation,
                        client_request_id=client_request_id,
                    )
                except HarnessWorkspaceAdmissionUnavailable:
                    raise
                except Exception as error:
                    # This query happens BEFORE the native Tool request.
                    # Unknown holder readback must not become a lookup for a
                    # possibly non-existent Runtime Job, nor a blind retry.
                    raise HarnessWorkspaceAdmissionUnavailable(
                        f"Runtime Workspace effect qualification unavailable: {type(error).__name__}"
                    ) from error
                if confirmed is not None:
                    raise HarnessWorkspaceAdmissionUnavailable(
                        "Workspace effect Port returned an unqualified caller token"
                    )
                # The PG Fence can change while a Remote Owner readback runs.
                # This second Source check is still not a Native spawn fence.
                self.run_store.assert_dispatch_fence_current(current.fence)
            payload = self.runtime.call_tool(operation, dispatch_request)
            validate_json_value(payload)
            if operation == "workspace.exec":
                observation = self._terminal_observation(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.name,
                    payload=payload,
                    query=query,
                    queries=queries,
                    relative_path=relative_path,
                    reconciled=False,
                    control=control,
                )
            elif operation == "workspace.patch":
                observation = self._observation_from_payload(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.name,
                    payload=payload,
                    query=None,
                    relative_path=None,
                    reconciled=False,
                )
            else:
                expected_digest = None
                resolver = getattr(self._tool_grant, "expected_digest", None)
                if callable(resolver):
                    expected_digest = resolver(call.name, relative_path)
                observed_digest = payload.get("digest")
                if expected_digest is not None and observed_digest != expected_digest:
                    observation = HarnessToolObservation(
                        tool_call_id=call.tool_call_id,
                        tool_name=call.name,
                        status="rejected",
                        structured_content={
                            "type": "SourceFenceMismatch",
                            "safeToCorrect": False,
                            "relativePath": relative_path,
                            "expectedDigest": expected_digest,
                            "observedDigest": observed_digest,
                        },
                    )
                else:
                    observation = self._observation_from_payload(
                        tool_call_id=call.tool_call_id,
                        tool_name=call.name,
                        payload=payload,
                        query=None,
                        relative_path=relative_path,
                        reconciled=False,
                    )
        except HarnessWorkspaceAdmissionUnavailable as error:
            # This Port refused before any Owner call. Never misclassify it as
            # an ambiguous Runtime submission or consult unrelated Job IDs.
            observation = HarnessToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status="rejected",
                structured_content={
                    "type": "WorkspaceAdmissionUnavailable",
                    "safeToCorrect": False,
                    "physicalDispatch": False,
                    "commitState": "not_started",
                    "clientRequestId": client_request_id,
                    "reason": str(error)[:512],
                },
            )
        except HarnessRuntimeToolRejected as error:
            if error.detail.commit_state in {"not_started", "not_committed"}:
                observation = HarnessToolObservation(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.name,
                    status="rejected",
                    structured_content={
                        **_runtime_error_value(error),
                        "clientRequestId": client_request_id,
                        "query": query,
                        "relativePath": relative_path,
                    },
                )
            elif operation == "workspace.exec":
                observation = self._reconcile_by_client_request(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.name,
                    client_request_id=client_request_id,
                    query=query,
                    queries=queries,
                    relative_path=relative_path,
                    control=control,
                )
            elif operation == "workspace.patch":
                observation = self._reconcile_workspace_patch(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.name,
                    client_request_id=client_request_id,
                )
            else:
                observation = self._unknown_observation(
                    call.tool_call_id,
                    call.name,
                    reason=f"synchronous read response failed: {error}",
                    client_request_id=client_request_id,
                    query=None,
                    relative_path=relative_path,
                    reconciled=True,
                )
        except HarnessRuntimeClientError as error:
            if operation == "workspace.exec":
                observation = self._reconcile_by_client_request(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.name,
                    client_request_id=client_request_id,
                    query=query,
                    queries=queries,
                    relative_path=relative_path,
                    control=control,
                )
            elif operation == "workspace.patch":
                observation = self._reconcile_workspace_patch(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.name,
                    client_request_id=client_request_id,
                )
            else:
                observation = self._unknown_observation(
                    call.tool_call_id,
                    call.name,
                    reason=f"synchronous read response failed: {error}",
                    client_request_id=client_request_id,
                    query=None,
                    relative_path=relative_path,
                    reconciled=True,
                )
        return self._record_observation(intent, observation)

    def _control_stop_observation(
        self,
        *,
        tool_call_id: str,
        tool_name: str,
        runtime_job_ref: str,
        query: str | None,
        relative_path: str | None,
        reconciled: bool,
    ) -> HarnessToolObservation | None:
        """Optional owner-specific cooperative cancellation hook.

        The generic Runtime bridge remains fail-closed and returns UNKNOWN on control
        stop. Bridges with an explicit owner cancellation contract may override this
        hook and return a durable cancel-requested/cancelled observation.
        """
        _ = (
            tool_call_id,
            tool_name,
            runtime_job_ref,
            query,
            relative_path,
            reconciled,
        )
        return None

    def _terminal_observation(
        self,
        *,
        tool_call_id: str,
        tool_name: str,
        payload: dict[str, JsonValue],
        query: str | None,
        relative_path: str | None,
        reconciled: bool,
        control: ExecutionControl | None,
        queries: tuple[str, ...] | None = None,
    ) -> HarnessToolObservation:
        current = dict(payload)
        # Classify every reply, including the last permitted read, before pausing.
        for reads_left in range(20, -1, -1):
            try:
                delivery_state = _runtime_delivery_state(current)
            except HarnessRuntimeClientError as error:
                return self._unknown_observation(
                    tool_call_id,
                    tool_name,
                    reason=f"Runtime observation semantics invalid: {error}",
                    client_request_id=None,
                    query=query,
                    relative_path=relative_path,
                    reconciled=reconciled,
                    runtime_job_ref=(
                        current.get("jobId") if isinstance(current.get("jobId"), str) else None
                    ),
                )
            if delivery_state == "terminal":
                if queries is not None and current.get("stdoutTruncated") is True:
                    return self._unknown_observation(
                        tool_call_id,
                        tool_name,
                        reason="batch search stdout was truncated before complete framing",
                        client_request_id=None,
                        query=None,
                        relative_path=relative_path,
                        reconciled=reconciled,
                        runtime_job_ref=(
                            current.get("jobId") if isinstance(current.get("jobId"), str) else None
                        ),
                    )
                try:
                    return self._observation_from_payload(
                        tool_call_id=tool_call_id,
                        tool_name=tool_name,
                        payload=(
                            {**current, "_harnessSearchQueries": list(queries)}
                            if queries is not None
                            else current
                        ),
                        query=query,
                        relative_path=relative_path,
                        reconciled=reconciled,
                    )
                except HarnessRuntimeClientError as error:
                    if queries is None:
                        raise
                    return self._unknown_observation(
                        tool_call_id,
                        tool_name,
                        reason=f"batch search observation framing is invalid: {error}",
                        client_request_id=None,
                        query=None,
                        relative_path=relative_path,
                        reconciled=reconciled,
                        runtime_job_ref=(
                            current.get("jobId") if isinstance(current.get("jobId"), str) else None
                        ),
                    )
            if delivery_state == "unknown":
                return self._unknown_observation(
                    tool_call_id,
                    tool_name,
                    reason="Runtime terminal delivery is unknown",
                    client_request_id=None,
                    query=query,
                    relative_path=relative_path,
                    reconciled=reconciled,
                    runtime_job_ref=(
                        current.get("jobId") if isinstance(current.get("jobId"), str) else None
                    ),
                )
            if reads_left == 0:
                break
            job_id = current.get("jobId")
            if not isinstance(job_id, str):
                return self._unknown_observation(
                    tool_call_id,
                    tool_name,
                    reason="Runtime response was non-terminal and omitted jobId",
                    client_request_id=None,
                    query=query,
                    relative_path=relative_path,
                    reconciled=reconciled,
                )
            if control is not None and control.stop_requested:
                controlled = self._control_stop_observation(
                    tool_call_id=tool_call_id,
                    tool_name=tool_name,
                    runtime_job_ref=job_id,
                    query=query,
                    relative_path=relative_path,
                    reconciled=reconciled,
                )
                if controlled is not None:
                    return controlled
                return self._unknown_observation(
                    tool_call_id,
                    tool_name,
                    reason="execution control stopped before Runtime became terminal",
                    client_request_id=None,
                    query=query,
                    relative_path=relative_path,
                    reconciled=reconciled,
                    runtime_job_ref=job_id,
                )
            wait_ms = 30_000 if control is None else min(30_000, control.remaining_ms)
            try:
                current = self.runtime.call_tool(
                    "task.observe",
                    {
                        "schemaVersion": 1,
                        "jobId": job_id,
                        "waitMs": max(0, wait_ms),
                        "stdoutTailBytes": 65_536,
                        "stderrTailBytes": 65_536,
                    },
                )
                validate_json_value(current)
                if current.get("jobId") != job_id:
                    raise HarnessRuntimeClientError(
                        "task.observe returned another Job identity"
                    )
            except HarnessRuntimeClientError as error:
                return self._unknown_observation(
                    tool_call_id,
                    tool_name,
                    reason=f"Runtime observation failed: {type(error).__name__}: {error}",
                    client_request_id=None,
                    query=query,
                    relative_path=relative_path,
                    reconciled=True,
                    runtime_job_ref=job_id,
                )
        return self._unknown_observation(
            tool_call_id,
            tool_name,
            reason="Runtime remained non-terminal after the bounded observation loop",
            client_request_id=None,
            query=query,
            relative_path=relative_path,
            reconciled=True,
            runtime_job_ref=(
                current.get("jobId") if isinstance(current.get("jobId"), str) else None
            ),
        )

    def _reconcile_by_client_request(
        self,
        *,
        tool_call_id: str,
        tool_name: str,
        client_request_id: str,
        query: str | None,
        relative_path: str | None,
        control: ExecutionControl | None,
        queries: tuple[str, ...] | None = None,
    ) -> HarnessToolObservation:
        try:
            matches = _find_runtime_jobs_by_client_request(
                self.runtime,
                client_request_id,
                self.execution_binding.workspace_ref,
            )
        except HarnessRuntimeClientError as error:
            return self._unknown_observation(
                tool_call_id,
                tool_name,
                reason=f"Runtime Job lookup failed: {type(error).__name__}: {error}",
                client_request_id=client_request_id,
                query=query,
                relative_path=relative_path,
                reconciled=True,
            )
        if len(matches) != 1:
            return self._unknown_observation(
                tool_call_id,
                tool_name,
                reason=(
                    "Runtime response loss did not reconcile to exactly one Job; "
                    f"matches={len(matches)}"
                ),
                client_request_id=client_request_id,
                query=query,
                relative_path=relative_path,
                reconciled=True,
            )
        job_id = matches[0].get("jobId")
        if not isinstance(job_id, str):
            return self._unknown_observation(
                tool_call_id,
                tool_name,
                reason="reconciled Runtime Job omitted jobId",
                client_request_id=client_request_id,
                query=query,
                relative_path=relative_path,
                reconciled=True,
            )
        try:
            payload = self.runtime.call_tool(
                "task.observe",
                {
                    "schemaVersion": 1,
                    "jobId": job_id,
                    "waitMs": (
                        30_000 if control is None else max(0, min(30_000, control.remaining_ms))
                    ),
                    "stdoutTailBytes": 65_536,
                    "stderrTailBytes": 65_536,
                },
            )
            validate_json_value(payload)
            if payload.get("jobId") != job_id:
                raise HarnessRuntimeClientError(
                    "task.observe returned another Job identity during reconciliation"
                )
        except HarnessRuntimeClientError as error:
            return self._unknown_observation(
                tool_call_id,
                tool_name,
                reason=f"reconciled Runtime Job could not be observed: {error}",
                client_request_id=client_request_id,
                query=query,
                relative_path=relative_path,
                reconciled=True,
                runtime_job_ref=job_id,
            )
        return self._terminal_observation(
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            payload=payload,
            query=query,
            queries=queries,
            relative_path=relative_path,
            reconciled=True,
            control=control,
        )

    def _reconcile_workspace_patch(
        self,
        *,
        tool_call_id: str,
        tool_name: str,
        client_request_id: str,
    ) -> HarnessToolObservation:
        """Reconcile one exact Runtime Patch receipt without redispatching mutation."""

        try:
            payload = self.runtime.call_tool(
                "workspace.patch.get",
                {
                    "schemaVersion": 1,
                    "clientRequestId": client_request_id,
                },
            )
            validate_json_value(payload)
        except HarnessRuntimeToolRejected as error:
            safe = error.detail.commit_state in {"not_started", "not_committed"}
            if safe:
                return HarnessToolObservation(
                    tool_call_id=tool_call_id,
                    tool_name=tool_name,
                    status="rejected",
                    structured_content={
                        **_runtime_error_value(error),
                        "clientRequestId": client_request_id,
                        "reconciledBy": "workspace.patch.get",
                    },
                    reconciled=True,
                )
            return self._unknown_observation(
                tool_call_id,
                tool_name,
                reason=f"Workspace Patch reconciliation failed: {error}",
                client_request_id=client_request_id,
                query=None,
                relative_path=None,
                reconciled=True,
            )
        except HarnessRuntimeClientError as error:
            return self._unknown_observation(
                tool_call_id,
                tool_name,
                reason=f"Workspace Patch reconciliation failed: {error}",
                client_request_id=client_request_id,
                query=None,
                relative_path=None,
                reconciled=True,
            )

        if payload.get("clientRequestId") != client_request_id:
            raise ToolBridgeError(
                "workspace.patch.get returned another clientRequestId",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        state = payload.get("state")
        if state == "committed":
            if not isinstance(payload.get("patch"), dict):
                raise ToolBridgeError(
                    "committed workspace.patch.get omitted patch result",
                    kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
                )
            return self._observation_from_payload(
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                payload=payload,
                query=None,
                relative_path=None,
                reconciled=True,
            )
        if state == "prepared":
            return HarnessToolObservation(
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                status="rejected",
                structured_content={
                    **dict(payload),
                    "safeToCorrect": True,
                    "reconciledBy": "workspace.patch.get",
                },
                reconciled=True,
            )
        if state == "unknown":
            return self._unknown_observation(
                tool_call_id,
                tool_name,
                reason="Runtime Workspace Patch physical state is unknown",
                client_request_id=client_request_id,
                query=None,
                relative_path=None,
                reconciled=True,
            )
        raise ToolBridgeError(
            "workspace.patch.get returned an unsupported state",
            kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
        )

    def _record_owner_reconciliation(
        self, current, observation: HarnessToolObservation
    ) -> HarnessToolObservation:
        """Use the existing Runtime Owner observation; never re-dispatch.

        An unchanged UNKNOWN is not new evidence and must not generate an
        infinite Receipt chain. Private observations are never invented from
        their hashes. A determinate owner status can reconcile the exact
        historical UNKNOWN without changing Runtime clientRequestId.
        """
        if (
            current.receipt is not None
            and current.receipt.status is HarnessToolStepStatus.UNKNOWN
            and observation.status == "unknown"
        ):
            if current.observation is not None:
                return HarnessToolObservation.from_dict(current.observation)
            return observation
        return self._record_observation(
            current.intent,
            observation,
            previous_receipt=current.receipt,
        )

    def _record_observation(
        self,
        intent: HarnessToolStepIntent,
        observation: HarnessToolObservation,
        *,
        previous_receipt=None,
    ) -> HarnessToolObservation:
        status = {
            "observed": HarnessToolStepStatus.OBSERVED,
            "rejected": HarnessToolStepStatus.REJECTED,
            "unknown": HarnessToolStepStatus.UNKNOWN,
            "cancel-requested": HarnessToolStepStatus.CANCEL_REQUESTED,
            "cancelled": HarnessToolStepStatus.CANCELLED,
        }[observation.status]
        receipt_token = canonical_digest(
            {
                "intentDigest": intent.digest,
                "observationDigest": observation.digest,
                "previousReceiptDigest": (
                    None if previous_receipt is None else previous_receipt.digest
                ),
            }
        )[7:31]
        receipt = HarnessToolStepReceipt(
            receipt_id=f"harness-tool-step-receipt:{receipt_token}",
            intent_digest=intent.digest,
            harness_run_id=self.contract.harness_run_id,
            tool_call_id=intent.tool_call_id,
            status=status,
            runtime_job_ref=observation.runtime_job_ref,
            observation_digest=observation.digest,
            reconciled=observation.reconciled,
            created_at_ms=self.run_store.clock_ms(),
            previous_receipt_digest=(None if previous_receipt is None else previous_receipt.digest),
        )
        self.run_store.record_tool_step_receipt(
            receipt,
            observation.to_dict(),
        )
        retained_snapshot = self.run_store.load_current_snapshot()
        self._provider_source = self.run_store.snapshot_provider_source(retained_snapshot)
        self._seen_tool_call_ids.add(intent.tool_call_id)
        return observation

    def _durable_turn_id(self, turn_id: str, step_id: str) -> str:
        if turn_id.startswith("turn:"):
            return turn_id
        token = canonical_digest(
            {
                "harnessRunId": self.contract.harness_run_id,
                "displayTurnId": turn_id,
                "stepId": step_id,
            }
        )[7:39]
        return f"turn:{token}"

    @staticmethod
    def _with_dispatch_fence(
        arguments: dict[str, JsonValue],
        fence,
    ) -> dict[str, JsonValue]:
        execution = arguments.get("execution")
        if not isinstance(execution, dict):
            raise ToolBridgeError(
                "Runtime execution request omitted execution object",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        existing = execution.get("foreignReferences")
        if not isinstance(existing, list):
            raise ToolBridgeError(
                "Runtime execution request omitted foreign references",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        references = [dict(item) for item in existing if isinstance(item, dict)]
        references.append(
            {
                "namespace": fence.authority_namespace,
                "type": fence.authority_type,
                "id": fence.fence_id,
                "generation": str(fence.authority_generation),
                "digest": fence.digest,
            }
        )
        request = dict(arguments)
        request["execution"] = {
            **execution,
            "foreignReferences": references,
        }
        validate_json_value(request)
        return request

    @classmethod
    def _observation_from_payload(
        cls,
        *,
        tool_call_id: str,
        tool_name: str,
        payload: dict[str, JsonValue],
        query: str | None,
        relative_path: str | None,
        reconciled: bool,
    ) -> HarnessToolObservation:
        status_value = payload.get("status")
        observation_status = "cancelled" if status_value == "cancelled" else "observed"
        structured = dict(payload)
        raw_queries = structured.pop("_harnessSearchQueries", None)
        queries = (
            tuple(raw_queries)
            if isinstance(raw_queries, list) and all(isinstance(item, str) for item in raw_queries)
            else None
        )
        if query is not None:
            structured["query"] = query
        if queries is not None:
            structured["queries"] = list(queries)
        if relative_path is not None:
            structured["relativePath"] = relative_path
        if tool_name == "search_workspace":
            cls._normalize_search(structured, queries=queries)
        job_id = payload.get("jobId")
        return HarnessToolObservation(
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            status=observation_status,
            structured_content=structured,
            runtime_job_ref=(job_id if isinstance(job_id, str) else None),
            artifact_refs=cls._extract_artifacts(payload),
            reconciled=reconciled,
        )

    @staticmethod
    def _unknown_observation(
        tool_call_id: str,
        tool_name: str,
        *,
        reason: str,
        client_request_id: str | None,
        query: str | None,
        relative_path: str | None,
        reconciled: bool,
        runtime_job_ref: str | None = None,
    ) -> HarnessToolObservation:
        content: dict[str, JsonValue] = {
            "reason": reason[:2_048],
            "clientRequestId": client_request_id,
            "query": query,
            "relativePath": relative_path,
            "safeToCorrect": False,
        }
        return HarnessToolObservation(
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            status="unknown",
            structured_content=content,
            runtime_job_ref=runtime_job_ref,
            reconciled=reconciled,
        )

    @staticmethod
    def _extract_artifacts(
        payload: dict[str, JsonValue],
    ) -> tuple[HarnessArtifactReference, ...]:
        raw = payload.get("artifacts")
        if not isinstance(raw, list):
            return ()
        retained: dict[str, HarnessArtifactReference] = {}
        for item in raw:
            if not isinstance(item, dict):
                continue
            artifact_id = item.get("artifactId")
            kind = item.get("kind")
            digest = item.get("digest")
            if not all(isinstance(value, str) for value in (artifact_id, kind, digest)):
                continue
            try:
                reference = HarnessArtifactReference(
                    ref=artifact_id,
                    kind=kind,
                    digest=digest,
                )
            except ValueError:
                continue
            retained[reference.ref] = reference
        return tuple(retained[key] for key in sorted(retained))

    @staticmethod
    def _normalize_search(
        structured: dict[str, JsonValue], *, queries: tuple[str, ...] | None = None
    ) -> None:
        stdout = structured.get("stdoutTail")

        def normalized_matches(lines: list[str], limit: int) -> list[dict[str, JsonValue]]:
            matches: list[dict[str, JsonValue]] = []
            for raw_line in lines:
                try:
                    event = json.loads(raw_line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict) or event.get("type") != "match":
                    continue
                data = event.get("data")
                if not isinstance(data, dict):
                    continue
                path = data.get("path")
                line_value = data.get("lines")
                line_number = data.get("line_number")
                absolute_offset = data.get("absolute_offset")
                submatches = data.get("submatches")
                path_text = path.get("text") if isinstance(path, dict) else None
                line_text = line_value.get("text") if isinstance(line_value, dict) else None
                if (
                    not isinstance(path_text, str)
                    or type(line_number) is not int
                    or type(absolute_offset) is not int
                    or not isinstance(submatches, list)
                ):
                    continue
                for submatch in submatches:
                    if not isinstance(submatch, dict):
                        continue
                    match_start = submatch.get("start")
                    match_end = submatch.get("end")
                    if type(match_start) is not int or type(match_end) is not int:
                        continue
                    matches.append(
                        {
                            "relativePath": path_text,
                            "lineNumber": line_number,
                            "column": match_start + 1,
                            "byteOffset": absolute_offset + match_start,
                            "matchBytes": match_end - match_start,
                            "lineText": (
                                None if not isinstance(line_text, str) else line_text[:2_048]
                            ),
                        }
                    )
                    if len(matches) >= limit:
                        return matches
            return matches

        if queries is None:
            lines = stdout.splitlines() if isinstance(stdout, str) else []
            matches = normalized_matches(lines, 200)
            structured["matches"] = matches
            structured["matchCount"] = len(matches)
            structured["locationSemantics"] = (
                "Use match.byteOffset as a read slice offset; lineNumber and column "
                "are one-based display locations."
            )
            return

        if not isinstance(stdout, str):
            raise HarnessRuntimeClientError("batch search Runtime result omitted stdoutTail")
        prefix_marker = "@@ORDIVON_SEARCH_BATCH:"
        frames: list[list[str]] = [[] for _ in queries]
        result_codes: list[int | None] = [None for _ in queries]
        active: int | None = None
        expected_begin = 0
        for line in stdout.splitlines():
            if line.startswith(prefix_marker + "BEGIN\t"):
                try:
                    index = int(line.split("\t", 1)[1])
                except (ValueError, IndexError) as error:
                    raise HarnessRuntimeClientError(
                        "batch search begin marker is invalid"
                    ) from error
                if active is not None or index != expected_begin or index >= len(queries):
                    raise HarnessRuntimeClientError("batch search begin sequence differs")
                active = index
                continue
            if line.startswith(prefix_marker + "END\t"):
                parts = line.split("\t")
                if len(parts) != 3:
                    raise HarnessRuntimeClientError("batch search end marker is invalid")
                try:
                    index = int(parts[1])
                    result_code = int(parts[2])
                except ValueError as error:
                    raise HarnessRuntimeClientError("batch search end marker is invalid") from error
                if active != index or index != expected_begin or result_code < 0:
                    raise HarnessRuntimeClientError("batch search end sequence differs")
                result_codes[index] = result_code
                active = None
                expected_begin += 1
                continue
            if active is not None:
                frames[active].append(line)
        if (
            active is not None
            or expected_begin != len(queries)
            or any(code is None for code in result_codes)
        ):
            raise HarnessRuntimeClientError("batch search framing is incomplete")

        query_results: list[dict[str, JsonValue]] = []
        flattened: list[dict[str, JsonValue]] = []
        stderr = structured.get("stderrTail")
        error_summary = stderr[:2_048] if isinstance(stderr, str) and stderr else None
        for index, query_value in enumerate(queries):
            code = result_codes[index]
            assert code is not None
            matches = normalized_matches(frames[index], 25)
            status = "matched" if code == 0 else "no_hits" if code == 1 else "error"
            result: dict[str, JsonValue] = {
                "query": query_value,
                "queryIndex": index,
                "status": status,
                "exitCode": code,
                "matches": matches,
                "matchCount": len(matches),
            }
            if status == "error" and error_summary is not None:
                result["errorSummary"] = error_summary
            query_results.append(result)
            for match in matches:
                flattened.append({**match, "query": query_value, "queryIndex": index})
        structured["queryResults"] = query_results
        structured["matches"] = flattened
        structured["matchCount"] = len(flattened)
        structured["batchSearch"] = True
        structured["locationSemantics"] = (
            "Use each queryResult match.byteOffset as a read slice offset; lineNumber and "
            "column are one-based display locations. queryResults preserve independent "
            "query evidence while one Runtime Job carries the physical observation."
        )
