from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass

from anc_canonical import JsonValue, canonical_digest, validate_json_value

from .agent_plugin import AgentPluginMcpComponent
from .agent_tool_observation import HarnessToolObservation
from .core_contracts import HarnessRunContract
from .execution_binding import HarnessExecutionBinding
from .ordivon.model import AgentToolCall, AgentToolDefinition
from .ordivon.run_store_port import HarnessRunContinuityStore
from .ordivon.runtime_bridge import HarnessRuntimeBridge
from .ordivon.runtime_lowering import DEFAULT_RUNTIME_EXEC_OUTPUT_LIMIT_BYTES
from .ordivon.tool_errors import ToolBridgeError, ToolBridgeErrorKind
from .plugin_mcp import HarnessMcpClient
from .protocol import HarnessRecoveryConsequence
from .runtime_port import (
    HarnessRuntimeClientError,
    HarnessWorkspaceAdmissionUnavailable,
    WorkspaceBoundEffectAdmission,
)


@dataclass(frozen=True, slots=True)
class PluginGatewayExecutionGrant:
    capability: str
    workspace_id: str
    executable_allowlist: tuple[str, ...]
    context: str | None = None
    env_allowlist: tuple[str, ...] = ()
    max_timeout_ms: int = 300_000

    def __post_init__(self) -> None:
        if (
            not self.capability.startswith("execution.")
            or self.capability != self.capability.strip()
        ):
            raise ValueError("Gateway execution capability must be one trimmed execution.* name")
        if not self.workspace_id or self.workspace_id != self.workspace_id.strip():
            raise ValueError("Gateway execution workspace must be non-empty and trimmed")
        if (
            not self.executable_allowlist
            or len(self.executable_allowlist) != len(set(self.executable_allowlist))
            or tuple(sorted(self.executable_allowlist)) != self.executable_allowlist
            or any(not item or item != item.strip() for item in self.executable_allowlist)
        ):
            raise ValueError(
                "Gateway executable allowlist must be non-empty, unique, sorted, and trimmed"
            )
        if (
            len(self.env_allowlist) != len(set(self.env_allowlist))
            or tuple(sorted(self.env_allowlist)) != self.env_allowlist
            or any(not item or item != item.strip() for item in self.env_allowlist)
        ):
            raise ValueError("Gateway environment allowlist must be unique, sorted, and trimmed")
        if self.context is not None and (not self.context or self.context != self.context.strip()):
            raise ValueError("Gateway execution context must be trimmed")
        if type(self.max_timeout_ms) is not int or not 1 <= self.max_timeout_ms <= 900_000:
            raise ValueError("Gateway execution timeout bound must be between 1 and 900000 ms")

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schemaVersion": 1,
            "kind": "ordivon.plugin-gateway-execution-grant",
            "capability": self.capability,
            "workspaceId": self.workspace_id,
            "executableAllowlist": list(self.executable_allowlist),
            "context": self.context,
            "envAllowlist": list(self.env_allowlist),
            "maxTimeoutMs": self.max_timeout_ms,
            "authorityBoundary": (
                "caller-selected fixed target and allow-by-exception process authority; "
                "the model cannot choose capability, workspace, context, credentials, or request identity"
            ),
        }


def _model_execution_definition(grant: PluginGatewayExecutionGrant) -> AgentToolDefinition:
    return AgentToolDefinition(
        # DeepSeek/OpenAI function names cannot contain ".". This is the
        # single model-facing alias; the remote MCP operation remains
        # exactly "execution.submit" in GatewayMcpRuntimeAdapter.
        name="execution_submit",
        description=(
            "Run one caller-authorized process through the Ordivon Gateway. "
            "Capability, workspace, context, request identity, and authority references are fixed by the Host."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "executable": {"type": "string", "enum": list(grant.executable_allowlist)},
                "args": {"type": "array", "items": {"type": "string"}},
                "cwdRelative": {"type": "string"},
                "env": {
                    "type": "object",
                    "propertyNames": {"enum": list(grant.env_allowlist)},
                    "additionalProperties": {"type": "string"},
                },
                "timeoutMs": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": grant.max_timeout_ms,
                    # The upstream AgentToolCall canonical JSON port deliberately
                    # rejects floating-point spellings, even values such as 1.0
                    # that JSON Schema considers integers. Disclose this narrower
                    # representation contract without claiming Schema equivalence.
                    "description": (
                        "Use a canonical JSON integer token (for example 1000, not 1000.0). "
                        "Omit the property to use the caller-granted limit; null is invalid."
                    ),
                },
            },
            "required": ["executable", "args"],
            "additionalProperties": False,
        },
    )


def _tool_digest(raw: dict[str, JsonValue]) -> str:
    value = {
        "name": raw.get("name"),
        "description": raw.get("description"),
        "inputSchema": raw.get("inputSchema"),
        "outputSchema": raw.get("outputSchema"),
    }
    validate_json_value(value)
    return canonical_digest(value)


def _forward_granted_timeout(grant: int, requested: int | None) -> int:
    """Native local transition-contract timeout projection, admitted under caller grant.

    pre: 1 <= grant <= 900000
    pre: requested is None or (1 <= requested <= grant)
    post: __return__ == (grant if requested is None else requested)
    post: 1 <= __return__ <= grant

    Source symbolic checking covers this pure projection. Authority admission,
    Gateway forwarding, Runtime effects and installed currentness are separate.
    """
    return grant if requested is None else requested


def _required_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise HarnessRuntimeClientError(f"Gateway {label} is missing")
    return value


def _gateway_field(payload: dict[str, JsonValue], snake: str, camel: str) -> JsonValue | None:
    # A single source observation must not express two contradictory facts
    # merely by including both valid wire spellings. All four Gateway
    # execution endpoints share this one decoder; no extra state/authority.
    if snake in payload and camel in payload:
        primary, secondary = payload[snake], payload[camel]
        # JSON boolean and integer tokens never mean the same thing:
        # Python's False == 0 / True == 1 cannot stand in as wire identity.
        if type(primary) is not type(secondary) or primary != secondary:
            raise HarnessRuntimeClientError(
                f"Gateway {snake}/{camel} has conflicting source aliases"
            )
    if snake in payload:
        return payload[snake]
    return payload.get(camel)


_GATEWAY_DELIVERY_DISPOSITIONS = frozenset(
    {"committed", "reconciliation_required", "unknown", "in_progress"}
)
# Only these physical Runtime outcomes can support a committed result. Lost or
# orphaned are distinct UNKNOWN states; the Gateway cannot turn them into a
# successful Tool observation by asserting artifact_projection_complete.
_GATEWAY_CONCLUSIVE_EXECUTION_RESOLUTIONS = frozenset(
    {"succeeded", "failed", "timed_out", "cancelled"}
)


def _gateway_delivery_disposition(
    payload: dict[str, JsonValue], *, allow_missing: bool = False
) -> str:
    """Read a source-owned delivery enum without a raw TypeError or fallback.

    Gateway's nonterminal submit receipt has an optional disposition, for
    which the established source default is in_progress. Terminal observation
    requires a real Owner delivery value; malformed presence is never absence.
    """
    value = _gateway_field(payload, "delivery_disposition", "deliveryDisposition")
    if value is None and allow_missing:
        return "in_progress"
    if not isinstance(value, str) or value not in _GATEWAY_DELIVERY_DISPOSITIONS:
        raise HarnessRuntimeClientError("Gateway deliveryDisposition is missing or invalid")
    return value


class GatewayMcpRuntimeAdapter:
    """Translate the Gateway public execution projection into the existing Runtime port.

    This adapter deliberately preserves Runtime as the physical execution owner. Gateway
    adds routing and a recovery lookup, while Harness retains durable intent/fence/receipt
    authority.
    """

    def __init__(
        self,
        component: AgentPluginMcpComponent,
        client: HarnessMcpClient,
        grant: PluginGatewayExecutionGrant,
        *,
        artifact_read_enabled: bool = False,
        workspace_admission: WorkspaceBoundEffectAdmission | None = None,
        require_workspace_admission: bool = False,
        run_ref: str | None = None,
        grant_digest: str | None = None,
    ) -> None:
        self.component = component
        self.client = client
        self._original_effect_client = client
        self.grant = grant
        # Only the caller's existing privacy consent + source-discovered
        # Gateway artifact.read enable text previews for the next model turn.
        self._artifact_read_enabled = artifact_read_enabled
        self._workspace_admission = workspace_admission
        self._workspace_admission_required = require_workspace_admission
        self._original_workspace_admission = workspace_admission
        self._original_workspace_admission_required = require_workspace_admission
        self._run_ref = run_ref
        self._grant_digest = grant_digest
        if workspace_admission is not None and (not run_ref or not grant_digest):
            raise ValueError("Gateway admission Port requires frozen Run and Tool Grant identities")
        self._operation_refs: dict[str, str] = {}
        self._operation_requests: dict[str, str] = {}
        # Local-only exact physical request fingerprint, never an authority
        # store. Original PG ToolIntent remains the durable identity source.
        self._operation_request_digests: dict[str, str] = {}

    def _verify_owner_job_identity(
        self,
        payload: dict[str, JsonValue],
        native_id: str,
        operation_ref: str,
    ) -> None:
        """One exact wire Job identity before ANY consumer binding or effect standing.

        The Gateway protocol owns the execution-ref representation. The
        Harness is its consumer: a valid-looking operationRef cannot claim
        another Runtime Job, execution capability or physical Owner. This
        proves source consistency, not authenticated Owner delivery.
        """
        owner = "runtime." + self.grant.capability.removeprefix("execution.")
        expected = f"ordivon-exec:v1:{owner}:{native_id}"
        if (
            payload.get("capability") != self.grant.capability
            or _gateway_field(payload, "owner_id", "ownerId") != owner
            or _gateway_field(payload, "operation_ref", "operationRef") != operation_ref
            or operation_ref != expected
        ):
            raise HarnessRuntimeClientError(
                "Gateway operation identity binding conflicts with capability, Owner, or Job reference"
            )

    def _retain_operation_binding(
        self, native_id: str, operation_ref: str, request_id: str
    ) -> None:
        """Fail closed on a contradictory Gateway receipt or recovery.

        The two existing ephemeral maps are the only local state. An accepted
        transition must preserve (nativeId, operationRef, clientRequestId)
        identity across late replies, retries, observation and cancellation.
        This is a local cache invariant, not a durable Gateway/Runtime proof.
        """
        previous_ref = self._operation_refs.get(native_id)
        previous_request = self._operation_requests.get(native_id)
        if (
            (previous_ref is not None and previous_ref != operation_ref)
            or (previous_request is not None and previous_request != request_id)
            or any(
                key != native_id and value == request_id
                for key, value in self._operation_requests.items()
            )
            or any(
                key != native_id and value == operation_ref
                for key, value in self._operation_refs.items()
            )
        ):
            raise HarnessRuntimeClientError(
                "Gateway execution identity binding conflicts with prior evidence"
            )
        # No writes may happen before all contradictions have been excluded.
        self._operation_refs[native_id] = operation_ref
        self._operation_requests[native_id] = request_id

    def _require_original_effect_source(self) -> None:
        # A frozen Factory is not sufficient if its effectful Adapter is
        # rebound after Bridge creation. Verify the original caller and Native
        # admission source before every external effect, including recovery.
        if (
            self.client is not self._original_effect_client
            or self._workspace_admission is not self._original_workspace_admission
            or self._workspace_admission_required is not self._original_workspace_admission_required
        ):
            raise HarnessRuntimeClientError(
                "Gateway Adapter effect client or Native admission drifted after Run birth"
            )

    def _call(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        self._require_original_effect_source()
        try:
            is_error, payload = self.client.call_tool(name, arguments)
        except Exception as exc:
            raise HarnessRuntimeClientError(
                f"Gateway MCP {name} transport/protocol failure: {type(exc).__name__}: {exc}"
            ) from exc
        if is_error:
            raise HarnessRuntimeClientError(f"Gateway MCP {name} returned an error result")
        validate_json_value(payload)
        return payload

    def call_tool(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        self._require_original_effect_source()
        if name == "workspace.exec":
            return self._submit(arguments)
        if name == "task.list":
            return self._resolve(arguments)
        if name == "task.observe":
            return self._observe(arguments)
        raise HarnessRuntimeClientError(f"Gateway adapter does not expose Runtime operation {name}")

    def _submit(self, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        request_id = _required_text(arguments.get("clientRequestId"), "clientRequestId")
        execution = arguments.get("execution")
        if not isinstance(execution, dict):
            raise HarnessRuntimeClientError("Gateway execution lowering omitted execution")
        if execution.get("workspaceId") != self.grant.workspace_id:
            raise HarnessRuntimeClientError(
                "Gateway execution lowering changed workspace authority"
            )
        # The immutable Harness source Intent cannot be physically lowered
        # through a Gateway API that omits any of its materialized fields.
        # Reject unmatched future Runtime capabilities BEFORE owner dispatch
        # instead of silently weakening budget, prerequisites, context, steps.
        allowed_execution = {
            "workspaceId",
            "executable",
            "args",
            "cwdRelative",
            "foreignReferences",
            "env",
            "timeoutMs",
            "stdoutLimitBytes",
            "stderrLimitBytes",
        }
        unsupported = set(execution) - allowed_execution
        if unsupported:
            raise HarnessRuntimeClientError(
                "Gateway cannot faithfully lower frozen Runtime execution fields: "
                f"{sorted(unsupported)}"
            )
        foreign = execution.get("foreignReferences")
        if not isinstance(foreign, list) or any(not isinstance(item, dict) for item in foreign):
            raise HarnessRuntimeClientError(
                "Gateway execution lowering omitted authority references"
            )
        gateway_args: dict[str, JsonValue] = {
            "capability": self.grant.capability,
            "requestId": request_id,
            "workspaceId": self.grant.workspace_id,
            "executable": _required_text(execution.get("executable"), "executable"),
            "args": execution.get("args", []),
            "cwdRelative": execution.get("cwdRelative", "."),
            "authorityReferences": foreign,
        }
        if self.grant.context is not None:
            gateway_args["context"] = self.grant.context
        if "env" in execution:
            gateway_args["env"] = execution["env"]
        # Validate the materialized output ceilings BEFORE the final, already
        # qualified timeout projection -> physical Owner dispatch frame.
        # All output validation remains fail-closed, and this does not move
        # any physical effect ahead of Source Intent checks.
        for field in ("stdoutLimitBytes", "stderrLimitBytes"):
            if field in execution:
                value = execution[field]
                if type(value) is not int or not 1 <= value <= 2**64 - 1:
                    raise HarnessRuntimeClientError(
                        f"Gateway execution lowering has invalid {field} u64 bound"
                    )
                gateway_args[field] = value
        physical_request_digest = canonical_digest(arguments)
        # Replaying a *locally bound* physical request is an Owner readback,
        # never a second execution.submit. The verified Gateway may derive a
        # different native request key after the caller's ingress Principal
        # changes, even when the public clientRequestId stays identical.
        # Reject absent/conflicting original Job evidence before any new send.
        bound_jobs = [
            native_id
            for native_id, original_request in self._operation_requests.items()
            if original_request == request_id
        ]
        if bound_jobs:
            # A readback via Gateway execution.get can reconcile and in a
            # Legacy Runtime may dispatch an already Accepted native Job.
            # Preserve the same strict native effect gate on this path too.
            # The original exact Formal final-dispatch frame stays untouched.
            replay_port = self._workspace_admission
            if self._workspace_admission_required and replay_port is None:
                raise HarnessWorkspaceAdmissionUnavailable(
                    "Gateway bound replay requires a certified Runtime Workspace Claim"
                )
            if replay_port is not None:
                try:
                    replay_evidence = replay_port.require_effect_ready(
                        run_ref=_required_text(self._run_ref, "bound Harness Run"),
                        workspace_id=self.grant.workspace_id,
                        tool_grant_digest=_required_text(self._grant_digest, "bound Tool Grant"),
                        runtime_operation="workspace.exec",
                        client_request_id=request_id,
                    )
                except HarnessWorkspaceAdmissionUnavailable:
                    raise
                except Exception as error:
                    raise HarnessWorkspaceAdmissionUnavailable(
                        f"Gateway replay Workspace qualification unavailable: {type(error).__name__}"
                    ) from error
                if replay_evidence is not None:
                    raise HarnessWorkspaceAdmissionUnavailable(
                        "Gateway replay Port returned an unauthenticated caller token"
                    )
            if len(bound_jobs) != 1:
                raise HarnessRuntimeClientError(
                    "Gateway existing request has ambiguous local physical Job bindings"
                )
            original_native_id = bound_jobs[0]
            # Replacing a repeated submit with readback must NOT discard
            # native idempotency-key conflict detection. Different executable,
            # args, timeout or Owner references under one request ID are not
            # the same physical effect, even if a prior Job exists.
            if self._operation_request_digests.get(original_native_id) != physical_request_digest:
                raise HarnessRuntimeClientError(
                    "Gateway bound original physical request bytes differ or cannot be proven"
                )
            recovered = self._resolve(
                {
                    "clientRequestId": request_id,
                    "workspaceId": self.grant.workspace_id,
                }
            )
            matches = recovered["jobs"]
            if len(matches) != 1 or matches[0]["jobId"] != original_native_id:
                raise HarnessRuntimeClientError(
                    "Gateway original bound Job is absent under current verified Principal"
                )
            operation_ref = _required_text(
                self._operation_refs.get(original_native_id), "existing operationRef"
            )
            return self._observe_operation(operation_ref, original_native_id, wait_ms=0)


        if "timeoutMs" in execution:
            gateway_args["timeoutMs"] = execution["timeoutMs"]

        # The final public Gateway boundary consumes the SAME trusted Runtime
        # Claim Port as the built-in Bridge. This checks lifetime/issuer only;
        # durable ToolIntent/Fence identity is separately verified upstream.
        if self._workspace_admission_required and self._workspace_admission is None:
            raise HarnessWorkspaceAdmissionUnavailable(
                "Gateway execution requires a certified Runtime Workspace Claim"
            )
        if self._workspace_admission is not None:
            try:
                admitted = self._workspace_admission.require_effect_ready(
                    run_ref=_required_text(self._run_ref, "bound Harness Run"),
                    workspace_id=self.grant.workspace_id,
                    tool_grant_digest=_required_text(self._grant_digest, "bound Tool Grant"),
                    runtime_operation="workspace.exec",
                    client_request_id=request_id,
                )
            except HarnessWorkspaceAdmissionUnavailable:
                raise
            except Exception as error:
                # No Gateway send has occurred. Distinguish holder readback
                # failure from an ambiguous post-submit Runtime response.
                raise HarnessWorkspaceAdmissionUnavailable(
                    f"Gateway Workspace qualification unavailable: {type(error).__name__}"
                ) from error
            if admitted is not None:
                raise HarnessWorkspaceAdmissionUnavailable(
                    "Gateway Workspace Port returned an unauthenticated caller token"
                )
        receipt = self._call("execution.submit", gateway_args)
        operation_ref = _required_text(
            _gateway_field(receipt, "operation_ref", "operationRef"), "operationRef"
        )
        native_id = _required_text(_gateway_field(receipt, "native_id", "nativeId"), "nativeId")
        terminal = _gateway_field(receipt, "terminal", "terminal")
        if not isinstance(terminal, bool):
            raise HarnessRuntimeClientError("Gateway execution receipt omitted terminal")
        # Validate all source-owned fields before retaining a Job identity;
        # a forged Owner or malformed delivery must not poison recovery.
        self._verify_owner_job_identity(receipt, native_id, operation_ref)
        state = _required_text(receipt.get("state"), "state")
        delivery = _gateway_delivery_disposition(receipt, allow_missing=True)
        self._retain_operation_binding(native_id, operation_ref, request_id)
        self._operation_request_digests[native_id] = physical_request_digest
        if terminal:
            return self._observe_operation(operation_ref, native_id, wait_ms=0)
        return {
            "jobId": native_id,
            "status": state,
            "executionTerminal": False,
            "executionDisposition": None,
            "deliveryDisposition": delivery,
            "recoveryRequired": False,
            "resultAvailable": False,
            "semanticCompletionEvaluated": False,
            "artifactsAvailable": False,
            "artifacts": [],
        }

    def _resolve(self, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        request_id = _required_text(arguments.get("clientRequestId"), "clientRequestId")
        if arguments.get("workspaceId") != self.grant.workspace_id:
            raise HarnessRuntimeClientError("Gateway resolution changed granted Workspace identity")
        resolution = self._call(
            "execution.resolve",
            {"capability": self.grant.capability, "requestId": request_id},
        )
        # Gateway's own exact identity must be checked before projecting one
        # Runtime-compatible task.list row from the original Harness grant.
        if _gateway_field(resolution, "request_id", "requestId") != request_id:
            raise HarnessRuntimeClientError("Gateway execution resolution changed request identity")
        if resolution.get("capability") != self.grant.capability:
            raise HarnessRuntimeClientError(
                "Gateway execution resolution changed capability identity"
            )
        state = _required_text(resolution.get("resolution"), "resolution")
        if state == "absent":
            return {"jobs": [], "nextCursor": None}
        if state != "found":
            raise HarnessRuntimeClientError(f"Gateway execution resolution is {state}")
        native_id = _required_text(_gateway_field(resolution, "native_id", "nativeId"), "nativeId")
        operation_ref = _required_text(
            _gateway_field(resolution, "operation_ref", "operationRef"), "operationRef"
        )
        # Trust the resolved owner's observed Workspace, not the caller's
        # current grant alone. If that evidence is absent, recovery is UNKNOWN.
        workspace_id = _required_text(
            _gateway_field(resolution, "workspace_id", "workspaceId"), "workspaceId"
        )
        if workspace_id != self.grant.workspace_id:
            raise HarnessRuntimeClientError(
                "Gateway recovery returned a Job in a different workspace"
            )
        self._verify_owner_job_identity(resolution, native_id, operation_ref)
        self._retain_operation_binding(native_id, operation_ref, request_id)
        return {
            "jobs": [
                {
                    "jobId": native_id,
                    "clientRequestId": request_id,
                    "workspaceId": workspace_id,
                }
            ],
            "nextCursor": None,
        }

    def cancel_job(self, native_id: str) -> tuple[str, dict[str, JsonValue]]:
        operation_ref = self._operation_refs.get(native_id)
        if operation_ref is None:
            raise HarnessRuntimeClientError(
                "Gateway operationRef is unknown; reconcile before cancellation"
            )
        request_id = _required_text(
            self._operation_requests.get(native_id), "original clientRequestId"
        )
        receipt = self._call(
            "execution.cancel",
            {
                "operationRef": operation_ref,
                "requestId": request_id,
                "capability": self.grant.capability,
            },
        )
        if (
            _required_text(_gateway_field(receipt, "native_id", "nativeId"), "nativeId")
            != native_id
        ):
            raise HarnessRuntimeClientError(
                "Gateway cancellation changed native execution identity"
            )
        self._verify_owner_job_identity(receipt, native_id, operation_ref)
        # Source Gateway ExecutionReceipt.delivery_disposition is optional
        # for a cancellation acknowledgement; malformed presence is not.
        _gateway_delivery_disposition(receipt, allow_missing=True)
        terminal = _gateway_field(receipt, "terminal", "terminal")
        if not isinstance(terminal, bool):
            raise HarnessRuntimeClientError("Gateway cancellation receipt omitted terminal")
        state = _required_text(receipt.get("state"), "state")
        if terminal and state != "cancelled":
            return "terminal", self._observe_operation(operation_ref, native_id, wait_ms=0)
        return ("cancelled" if terminal else "cancel-requested"), {
            "operationRef": operation_ref,
            "jobId": native_id,
            "state": state,
            "terminal": terminal,
            "cancellationAcknowledged": True,
        }

    def _observe(self, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        native_id = _required_text(arguments.get("jobId"), "jobId")
        operation_ref = self._operation_refs.get(native_id)
        if operation_ref is None:
            raise HarnessRuntimeClientError(
                "Gateway operationRef is unknown; reconcile by clientRequestId first"
            )
        wait_ms = arguments.get("waitMs", 0)
        if type(wait_ms) is not int:
            raise HarnessRuntimeClientError("Gateway waitMs must be integer")
        return self._observe_operation(
            operation_ref, native_id, wait_ms=max(0, min(wait_ms, 30_000))
        )

    def _observe_operation(
        self, operation_ref: str, native_id: str, *, wait_ms: int
    ) -> dict[str, JsonValue]:
        request_id = _required_text(
            self._operation_requests.get(native_id), "original clientRequestId"
        )
        observed = self._call(
            "execution.get",
            {
                "operationRef": operation_ref,
                "eventLimit": 10,
                "waitMs": wait_ms,
                "requestId": request_id,
                "capability": self.grant.capability,
            },
        )
        if (
            _required_text(
                _gateway_field(observed, "operation_ref", "operationRef"), "operationRef"
            )
            != operation_ref
        ):
            raise HarnessRuntimeClientError("Gateway observation changed operation identity")
        if (
            _required_text(_gateway_field(observed, "native_id", "nativeId"), "nativeId")
            != native_id
        ):
            raise HarnessRuntimeClientError("Gateway observation changed native execution identity")
        self._verify_owner_job_identity(observed, native_id, operation_ref)
        terminal = _gateway_field(observed, "terminal", "terminal")
        if not isinstance(terminal, bool):
            raise HarnessRuntimeClientError("Gateway observation omitted terminal")
        # A terminal Job alone cannot establish that the observation belongs
        # to this Agent's granted Workspace. Reuse the existing Gateway
        # execution.resolve / Runtime job.list source-owned identity witness;
        # do NOT change Gateway's frozen MCP public schema or invent a lease.
        binding_confirmed = True
        if terminal:
            qualified = self._resolve(
                {
                    "clientRequestId": request_id,
                    "workspaceId": self.grant.workspace_id,
                }
            )
            matches = qualified["jobs"]
            binding_confirmed = bool(matches)
            if matches and matches[0]["jobId"] != native_id:
                raise HarnessRuntimeClientError(
                    "Gateway terminal observation conflicts with Runtime request/Workspace identity"
                )
        delivery = _gateway_delivery_disposition(observed)
        if terminal and not binding_confirmed:
            delivery = "reconciliation_required"
        disposition = _gateway_field(observed, "execution_disposition", "executionDisposition")
        if disposition is not None and not isinstance(disposition, str):
            raise HarnessRuntimeClientError("Gateway executionDisposition is invalid")
        # Native Runtime projects terminal status and executionDisposition
        # from one committed JobResolution. A mixed-version/stale Gateway
        # observation cannot certify the physical result merely by claiming
        # artifact inventory completeness; reject it before artifact.read.
        owner_state = _required_text(observed.get("state"), "state")
        if terminal and disposition is not None and owner_state != disposition:
            raise HarnessRuntimeClientError(
                "Gateway terminal state conflicts with executionDisposition"
            )
        if terminal and delivery == "committed" and disposition == "succeeded":
            success_exit = _gateway_field(observed, "exit_code", "exitCode")
            if type(success_exit) is not int or success_exit != 0:
                raise HarnessRuntimeClientError(
                    "Gateway succeeded execution lacks verified zero exitCode"
                )
        if terminal and delivery == "committed" and (
            disposition not in _GATEWAY_CONCLUSIVE_EXECUTION_RESOLUTIONS
        ):
            # The Owner's terminal status, committed delivery, and listed
            # Artifact IDs cannot certify an absent or uncertain Runner result.
            # UNKNOWN must not become resultAvailable or trigger artifact.read.
            raise HarnessRuntimeClientError(
                "Gateway committed executionDisposition lacks conclusive Runner evidence"
            )
        recovery = _gateway_field(observed, "recovery_required", "recoveryRequired")
        if terminal and recovery is None:
            raise HarnessRuntimeClientError("Gateway terminal observation omitted recoveryRequired")
        if recovery is None:
            recovery = False
        if not isinstance(recovery, bool):
            raise HarnessRuntimeClientError("Gateway recoveryRequired is invalid")
        if terminal and not binding_confirmed:
            recovery = True
        artifact_ids = _gateway_field(observed, "artifact_ids", "artifactIds")
        inventory_present = artifact_ids is not None
        if artifact_ids is None:
            artifact_ids = []
        if not isinstance(artifact_ids, list) or any(
            not isinstance(item, str) or not item.strip() for item in artifact_ids
        ):
            raise HarnessRuntimeClientError("Gateway artifactIds are invalid")
        if len(artifact_ids) != len(set(artifact_ids)):
            # One repeated ID cannot account for multiple durable Artifacts,
            # even if a mixed-version Gateway claims a complete projection.
            raise HarnessRuntimeClientError("Gateway artifactIds contain duplicate identities")

        projection_complete = _gateway_field(
            observed, "artifact_projection_complete", "artifactProjectionComplete"
        )
        artifact_count = _gateway_field(observed, "artifact_count", "artifactCount")
        if artifact_count is not None and (type(artifact_count) is not int or artifact_count < 0):
            raise HarnessRuntimeClientError("Gateway artifactCount is invalid")
        if terminal and delivery == "committed" and not recovery:
            if artifact_count is None:
                # A claimed complete inventory without the Owner's total
                # cannot establish exact identity coverage or ResultAvailable.
                raise HarnessRuntimeClientError(
                    "Gateway committed artifactCount is missing"
                )
            if type(projection_complete) is not bool:
                raise HarnessRuntimeClientError(
                    "Gateway artifact projection completeness is missing or invalid"
                )
            if not projection_complete:
                # Physical completion and committed delivery are not sufficient
                # until the exact consumer-visible artifact set is projected.
                delivery = "reconciliation_required"
                recovery = True
            elif not inventory_present:
                raise HarnessRuntimeClientError(
                    "Gateway complete artifactIds must be an explicit list"
                )
            elif artifact_count != len(artifact_ids):
                raise HarnessRuntimeClientError(
                    "Gateway artifact count differs from exact artifact identities"
                )
        # Gateway's artifact_projection_complete proves the *listed artifact
        # identities*, not existence of an original Runner execution_result.
        # In particular LOST + unknown + native_stop_evidence is NOT an
        # available Runner result. Do not synthesize one from an unknown
        # delivery label; the original native Owner remains the readback path.
        result_available = (
            terminal
            and not recovery
            and delivery == "committed"
            and projection_complete is True
        )
        response: dict[str, JsonValue] = {
            "jobId": native_id,
            "status": _required_text(observed.get("state"), "state"),
            "executionTerminal": terminal,
            "executionDisposition": disposition,
            "deliveryDisposition": delivery,
            "recoveryRequired": recovery,
            "resultAvailable": result_available,
            "semanticCompletionEvaluated": False,
            "exitCode": _gateway_field(observed, "exit_code", "exitCode"),
            "artifactsAvailable": bool(artifact_ids),
            "artifacts": [{"artifactId": item} for item in artifact_ids],
            # The installed Gateway certifies exact IDs, not each Owner
            # artifact kind/digest. A verified stdout prefix is not a full
            # ArtifactReference or independent durable-delivery receipt.
            "artifactMetadataStatus": (
                "unqualified_ids_only"
                if artifact_ids
                else ("qualified_empty" if result_available else "unavailable")
            ),
        }
        # Reuse existing Gateway artifact.read and the original bounded Tool
        # observation. Never fetch bytes for LOST/UNKNOWN or unqualified Jobs.
        if self._artifact_read_enabled and result_available:
            previews: dict[str, JsonValue] = {}
            for stream in ("stdout", "stderr"):
                matches = [
                    artifact_id
                    for artifact_id in artifact_ids
                    if artifact_id.endswith(f".{stream}")
                ]
                if len(matches) > 1:
                    raise HarnessRuntimeClientError(
                        f"Gateway returned multiple {stream} Artifact identities"
                    )
                if not matches:
                    continue
                artifact_id = matches[0]
                artifact = self._call(
                    "artifact.read",
                    {
                        "operationRef": operation_ref,
                        "artifactId": artifact_id,
                        "offset": 0,
                        "maxBytes": 4096,
                        "requestId": request_id,
                        "capability": self.grant.capability,
                    },
                )
                text = artifact.get("content")
                offset = artifact.get("offset")
                next_offset = _gateway_field(artifact, "next_offset", "nextOffset")
                eof = artifact.get("eof")
                digest = artifact.get("digest")
                if (
                    _gateway_field(artifact, "native_id", "nativeId") != native_id
                    or _gateway_field(artifact, "operation_ref", "operationRef") != operation_ref
                    or _gateway_field(artifact, "owner_id", "ownerId")
                    != "runtime." + self.grant.capability.removeprefix("execution.")
                    or _gateway_field(artifact, "artifact_id", "artifactId") != artifact_id
                    or type(offset) is not int
                    or offset != 0
                    or type(next_offset) is not int
                    or type(eof) is not bool
                    or not isinstance(text, str)
                    or not isinstance(digest, str)
                    or not digest.startswith("sha256:")
                    or not 0 <= next_offset <= 4096
                    or next_offset != len(text.encode("utf-8"))
                    or (not eof and next_offset == 0)
                ):
                    raise HarnessRuntimeClientError(
                        f"Gateway {stream} Artifact read lacks a progressing Owner byte window"
                    )
                previews[stream] = {
                    "artifactId": artifact_id,
                    "text": text,
                    "eof": eof,
                    "nextOffset": next_offset,
                    "truncated": not eof,
                    "digest": digest,
                }
            if previews:
                response["outputPreviews"] = previews
        return response


class PluginGatewayExecutionBridge(HarnessRuntimeBridge):
    recovery_consequence = HarnessRecoveryConsequence.PROCESS_OR_EXTERNAL_EFFECT_POSSIBLE

    def __init__(
        self,
        contract: HarnessRunContract,
        run_store: HarnessRunContinuityStore,
        execution_binding: HarnessExecutionBinding,
        runtime: GatewayMcpRuntimeAdapter,
        *,
        grant: PluginGatewayExecutionGrant,
        definition: AgentToolDefinition,
        catalog_digest: str,
        grant_digest: str,
        remote_tool_digests: dict[str, str],
        provider_source=None,
        workspace_admission: WorkspaceBoundEffectAdmission | None = None,
        require_workspace_admission: bool = False,
    ) -> None:
        self.gateway_grant = grant
        self.gateway_client = runtime.client
        self.gateway_remote_tool_digests = dict(remote_tool_digests)
        super().__init__(
            contract,
            run_store,
            execution_binding,
            runtime,
            provider_source=provider_source,
            tool_definitions=(definition,),
            tool_surface_digest=catalog_digest,
            tool_grant_digest=grant_digest,
            workspace_admission=workspace_admission,
            require_workspace_admission=require_workspace_admission,
        )

    @property
    def grant_digest(self) -> str:
        return self._tool_grant_digest

    def validate_runtime_catalog(self) -> None:
        current: dict[str, str] = {}
        for raw in self.gateway_client.list_tools():
            name = raw.get("name")
            if name in self.gateway_remote_tool_digests:
                if name in current:
                    raise ToolBridgeError(
                        f"Gateway MCP returned duplicate required Tool: {name}",
                        kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
                    )
                current[str(name)] = _tool_digest(raw)
        if current != self.gateway_remote_tool_digests:
            raise ToolBridgeError(
                "Gateway MCP execution/recovery catalog drifted after Run admission",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )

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
        _ = (query, relative_path)
        try:
            status, payload = self.runtime.cancel_job(runtime_job_ref)
        except HarnessRuntimeClientError as exc:
            return self._unknown_observation(
                tool_call_id,
                tool_name,
                reason=f"Gateway cooperative cancellation could not be acknowledged: {exc}",
                client_request_id=None,
                query=None,
                relative_path=None,
                runtime_job_ref=runtime_job_ref,
                reconciled=True,
            )
        if status == "terminal":
            return self._observation_from_payload(
                tool_call_id,
                tool_name,
                payload,
                query=None,
                relative_path=None,
                reconciled=True,
            )
        return HarnessToolObservation(
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            status=status,
            structured_content=payload,
            runtime_job_ref=runtime_job_ref,
            artifact_refs=(),
            reconciled=reconciled,
        )

    def _lower_runtime_tool_call(
        self, call: AgentToolCall, *, step_id: str
    ) -> tuple[str, dict[str, JsonValue], str | None]:
        if call.name != "execution_submit":
            raise ToolBridgeError(
                f"Gateway execution bridge does not expose {call.name}",
                kind=ToolBridgeErrorKind.MODEL_CORRECTABLE,
            )
        if call.argument_error is not None:
            raise ToolBridgeError(
                f"Gateway execution arguments are invalid: {call.argument_error}",
                kind=ToolBridgeErrorKind.MODEL_CORRECTABLE,
            )
        allowed = {"executable", "args", "cwdRelative", "env", "timeoutMs"}
        unknown = set(call.arguments) - allowed
        if unknown:
            raise ToolBridgeError(
                f"Gateway execution arguments contain unsupported fields: {sorted(unknown)}",
                kind=ToolBridgeErrorKind.MODEL_CORRECTABLE,
            )
        executable = call.arguments.get("executable")
        args = call.arguments.get("args")
        cwd = call.arguments.get("cwdRelative", ".")
        env = call.arguments.get("env")
        timeout = call.arguments.get("timeoutMs")
        if executable not in self.gateway_grant.executable_allowlist:
            raise ToolBridgeError(
                "Gateway executable is outside the caller grant",
                kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
            )
        if not isinstance(args, list) or any(not isinstance(item, str) for item in args):
            raise ToolBridgeError(
                "Gateway args must be strings", kind=ToolBridgeErrorKind.MODEL_CORRECTABLE
            )
        if not isinstance(cwd, str) or not cwd or cwd.startswith("/") or ".." in cwd.split("/"):
            raise ToolBridgeError(
                "Gateway cwdRelative must stay inside the bound workspace",
                kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
            )
        if env is not None:
            if not isinstance(env, dict) or any(
                not isinstance(key, str) or not isinstance(value, str) for key, value in env.items()
            ):
                raise ToolBridgeError(
                    "Gateway env must be a string map",
                    kind=ToolBridgeErrorKind.MODEL_CORRECTABLE,
                )
            if set(env) - set(self.gateway_grant.env_allowlist):
                raise ToolBridgeError(
                    "Gateway environment variable is outside the caller grant",
                    kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
                )
        if "timeoutMs" in call.arguments and (
            type(timeout) is not int or timeout < 1 or timeout > self.gateway_grant.max_timeout_ms
        ):
            raise ToolBridgeError(
                "Gateway timeout exceeds the caller grant",
                kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
            )

        # The Run-level MCP catalog preflight only validates a snapshot.
        # Reject a changed Gateway execution/recovery ToolSpec here, before
        # Harness persists any effect intent or dispatches the Runtime call.
        # Recovery of a previously committed ToolStep bypasses lowering and
        # uses the original durable intent and owner reconciliation instead.
        try:
            self.validate_runtime_catalog()
        except ToolBridgeError:
            raise
        except Exception as exc:
            # This failed BEFORE writing a ToolStep intent or invoking the
            # owner. Preserve a typed non-model-correctable protocol failure,
            # not an unstructured Harness crash or a post-dispatch retry.
            raise ToolBridgeError(
                f"Gateway MCP Tool catalog could not be verified: {type(exc).__name__}: {exc}",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            ) from exc

        issuer_bound = self.gateway_grant.capability == "execution.harness"
        # The issuer guards the exact journaled request. Keep the existing
        # ordinary Gateway idempotency namespace for already published Runs.
        request_prefix = "request:harness:" if issuer_bound else "request:harness-gateway:"
        request_id = (
            request_prefix
            + canonical_digest(
                {
                    "harnessRunId": self.contract.harness_run_id,
                    "stepId": step_id,
                    "toolCallDigest": call.digest,
                    "toolGrantDigest": self.contract.tool_grant_digest,
                }
            )[7:39]
        )
        execution: dict[str, JsonValue] = {
            "workspaceId": self.gateway_grant.workspace_id,
            "executable": executable,
            "args": list(args),
            "cwdRelative": cwd,
            "stdoutLimitBytes": DEFAULT_RUNTIME_EXEC_OUTPUT_LIMIT_BYTES,
            "stderrLimitBytes": DEFAULT_RUNTIME_EXEC_OUTPUT_LIMIT_BYTES,
            "foreignReferences": [dict(item) for item in self.execution_binding.runtime_references],
        }
        if env is not None or issuer_bound:
            # Native Runtime's issuer checks a canonical plan with an env
            # object even when the Tool did not supply any variables.
            execution["env"] = dict(env) if env is not None else {}
        # Runtime's omitted-timeout default is owned by Runtime and may be
        # wider than this Harness caller's grant. Preserve the explicit
        # capability bound even when the model leaves timeoutMs unspecified.
        execution["timeoutMs"] = _forward_granted_timeout(
            self.gateway_grant.max_timeout_ms, timeout
        )
        return (
            "workspace.exec",
            {
                "schemaVersion": 1,
                "clientRequestId": request_id,
                "execution": execution,
            },
            request_id,
        )


class PluginGatewayExecutionBridgeFactory:
    _REQUIRED_REMOTE_TOOLS = (
        "execution.cancel",
        "execution.get",
        "execution.resolve",
        "execution.submit",
    )
    _OPTIONAL_REMOTE_TOOLS = ("artifact.read",)

    def __init__(
        self,
        component: AgentPluginMcpComponent,
        client: HarnessMcpClient,
        grant: PluginGatewayExecutionGrant,
        *,
        workspace_admission: WorkspaceBoundEffectAdmission | None = None,
        require_workspace_admission: bool = False,
    ) -> None:
        self.component = component
        self.client = client
        self.execution_grant = grant
        self._workspace_admission = workspace_admission
        self._workspace_admission_required = require_workspace_admission
        # Grant/Catalog digests describe model authority, not the MCP caller
        # identity or native effect-qualification Port selected for this Run.
        # Save constructor provenance: this local identity is no NativeIssuer.
        self._original_client = client
        self._original_workspace_admission = workspace_admission
        self._original_workspace_admission_required = require_workspace_admission
        remote: dict[str, dict[str, JsonValue]] = {}
        for raw in client.list_tools():
            name = raw.get("name")
            if isinstance(name, str) and name in (
                *self._REQUIRED_REMOTE_TOOLS,
                *self._OPTIONAL_REMOTE_TOOLS,
            ):
                if name in remote:
                    raise ToolBridgeError(
                        f"Gateway MCP returned duplicate required Tool: {name}",
                        kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
                    )
                remote[name] = raw
        missing = sorted(set(self._REQUIRED_REMOTE_TOOLS) - set(remote))
        if missing:
            raise ToolBridgeError(
                f"Gateway MCP omitted execution recovery Tools: {missing}",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        self._remote_tool_digests = {
            name: _tool_digest(raw) for name, raw in sorted(remote.items())
        }
        self._definition = _model_execution_definition(grant)
        self.catalog_digest = self._current_catalog_digest()
        self.grant_digest = self._current_grant_digest()

    def _current_catalog_digest(
        self,
        *,
        component: AgentPluginMcpComponent | None = None,
        definition: AgentToolDefinition | None = None,
        remote_tool_digests: dict[str, str] | None = None,
    ) -> str:
        """Reconstruct the existing ToolSurface from one captured source view."""
        current_component = self.component if component is None else component
        current_definition = self._definition if definition is None else definition
        remote = self._remote_tool_digests if remote_tool_digests is None else remote_tool_digests
        surface: dict[str, JsonValue] = {
            "schemaVersion": 1,
            "kind": "ordivon.plugin-gateway-execution-tool-surface",
            "component": current_component.to_dict(),
            "modelTools": [current_definition.to_dict()],
            "remoteRecoveryToolDigests": dict(remote),
        }
        return canonical_digest(surface)

    def _current_grant_digest(
        self,
        *,
        component: AgentPluginMcpComponent | None = None,
        grant: PluginGatewayExecutionGrant | None = None,
        remote_tool_digests: dict[str, str] | None = None,
    ) -> str:
        """Reconstruct existing ToolGrant without inventing a second RunRoot."""
        current_component = self.component if component is None else component
        current_grant = self.execution_grant if grant is None else grant
        remote = self._remote_tool_digests if remote_tool_digests is None else remote_tool_digests
        if not isinstance(current_grant, PluginGatewayExecutionGrant):
            raise ToolBridgeError(
                "Gateway factory frozen Tool Grant type drifted",
                kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
            )
        grant_value: dict[str, JsonValue] = {
            "schemaVersion": 1,
            "kind": "ordivon.plugin-gateway-execution-tool-grant",
            "component": current_component.to_dict(),
            "grant": current_grant.to_dict(),
            "modelTools": ["execution.submit"],
            "recoveryTools": ["execution.resolve", "execution.get"],
            "controlTools": ["execution.cancel"],
        }
        if "artifact.read" in remote:
            grant_value["outputTools"] = ["artifact.read"]
        return canonical_digest(grant_value)

    def build(
        self,
        contract: HarnessRunContract,
        continuity: HarnessRunContinuityStore,
        *,
        provider_source=None,
    ) -> PluginGatewayExecutionBridge:
        # One SOURCE snapshot before admission; all descendants consume
        # these captured values, never mutable Factory attributes again.
        # Grant and Component are frozen dataclasses, but the Tool definition
        # contains a mutable nested schema and remote digests are a dict.
        component = self.component
        client = self.client
        grant = self.execution_grant
        definition = deepcopy(self._definition)
        remote_tool_digests = dict(self._remote_tool_digests)
        workspace_admission = self._workspace_admission
        require_workspace_admission = self._workspace_admission_required
        frozen_grant_digest = self.grant_digest
        frozen_catalog_digest = self.catalog_digest
        if (
            client is not self._original_client
            or workspace_admission is not self._original_workspace_admission
            or require_workspace_admission is not self._original_workspace_admission_required
        ):
            raise ToolBridgeError(
                "Gateway Factory effect client or Native admission policy drifted from original source",
                kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
            )
        if (
            self._current_grant_digest(
                component=component, grant=grant, remote_tool_digests=remote_tool_digests
            ) != frozen_grant_digest
            or self._current_catalog_digest(
                component=component, definition=definition,
                remote_tool_digests=remote_tool_digests,
            ) != frozen_catalog_digest
            or contract.tool_grant_digest != frozen_grant_digest
            or contract.tool_catalog_digest != frozen_catalog_digest
        ):
            raise ToolBridgeError(
                "Gateway factory frozen Tool Grant or catalog drifted from Original Run",
                kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
            )
        references: tuple[dict[str, JsonValue], ...] = (
            {
                "namespace": "ordivon.harness",
                "type": "harness_run",
                "id": contract.harness_run_id,
            },
            {
                "namespace": "ordivon.harness",
                "type": "run_contract",
                "id": contract.harness_run_id,
                "digest": contract.digest,
            },
            {
                "namespace": "ordivon.harness",
                "type": "tool_grant",
                "id": "plugin-gateway-execution",
                "digest": frozen_grant_digest,
            },
        )
        binding = HarnessExecutionBinding(
            harness_run_id=contract.harness_run_id,
            workspace_ref=grant.workspace_id,
            runtime_references=references,
        )
        runtime = GatewayMcpRuntimeAdapter(
            component,
            client,
            grant,
            artifact_read_enabled=(
                "artifact.read" in remote_tool_digests
                and contract.privacy.allow_tool_content
            ),
            workspace_admission=workspace_admission,
            require_workspace_admission=require_workspace_admission,
            run_ref=contract.harness_run_id,
            grant_digest=frozen_grant_digest,
        )
        return PluginGatewayExecutionBridge(
            contract,
            continuity,
            binding,
            runtime,
            grant=grant,
            definition=definition,
            catalog_digest=frozen_catalog_digest,
            grant_digest=frozen_grant_digest,
            remote_tool_digests=remote_tool_digests,
            provider_source=provider_source,
            workspace_admission=workspace_admission,
            require_workspace_admission=require_workspace_admission,
        )


__all__ = [
    "GatewayMcpRuntimeAdapter",
    "PluginGatewayExecutionBridge",
    "PluginGatewayExecutionBridgeFactory",
    "PluginGatewayExecutionGrant",
]
