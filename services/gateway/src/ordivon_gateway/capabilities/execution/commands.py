from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any

from ...contracts import (
    ExecutionReceipt,
)
from ...logic.execution_refs import GatewayError
from ...logic.execution_refs import format_execution_ref as _execution_ref
from ...logic.owner_protocol import (
    OwnerCallError,
    OwnerToolCaller,
    _owner_optional_disposition,
    _owner_receipt_state,
    _required_bool,
    _required_str,
)
from ...logic.routing import CapabilityRoute, Routes, bind_operation, execution_route
from ...logic.submission import MAX_FENCE_RETRIES, SameRequestRetry, submission_outcome


class ExecutionCommandMethods:
    """Gateway owner delegation; authoritative Job and Artifact data stay upstream."""

    _caller: OwnerToolCaller
    _routes: Routes

    def __init__(self, caller: OwnerToolCaller, routes: Routes) -> None:
        self._caller = caller
        self._routes = routes

    async def _submit_with_pre_admission_retry(
        self, route: CapabilityRoute, payload: dict[str, Any], *, explicit_context: bool
    ) -> dict[str, Any]:
        assert route.owner_tool is not None
        frozen = deepcopy(payload)
        for attempt in range(MAX_FENCE_RETRIES + 1):
            try:
                return await self._caller.call_tool(
                    route.owner_id, route.owner_tool, deepcopy(frozen)
                )
            except OwnerCallError as error:
                outcome = submission_outcome(route, error, explicit_context=explicit_context)
                if not isinstance(outcome, SameRequestRetry):
                    error.submission_read = outcome
                    raise
                if attempt == MAX_FENCE_RETRIES:
                    raise
                await asyncio.sleep(outcome.delay_ms / 1000)
        raise AssertionError("bounded retry must return or raise")

    async def execution_submit(
        self,
        *,
        capability: str,
        request_id: str,
        workspace_id: str,
        executable: str,
        args: list[str],
        cwd_relative: str = ".",
        context: str | dict[str, Any] | None = None,
        env: dict[str, str] | None = None,
        timeout_ms: int | None = None,
        stdout_limit_bytes: int | None = None,
        stderr_limit_bytes: int | None = None,
        authority_references: list[dict[str, Any]] | None = None,
        budget: dict[str, Any] | None = None,
    ) -> ExecutionReceipt:
        route = execution_route(self._routes, capability)
        if not request_id or not workspace_id or not executable:
            raise GatewayError("requestId, workspaceId, and executable are required")

        execution: dict[str, Any] = {
            "workspaceId": workspace_id,
            "executable": executable,
            "args": list(args),
            "cwdRelative": cwd_relative,
            "executionTarget": route.execution_target,
        }
        if route.owner_id in {"runtime.linux", "runtime.harness"}:
            if isinstance(context, dict):
                raise GatewayError(f"{capability} context must be a provider-defined string")
            execution["executionProfile"] = route.default_context if context is None else context
        elif route.owner_id == "runtime.windows":
            execution["executionProfile"] = "trusted_local"
            if context is None:
                execution["windowsAuthority"] = route.default_context
            elif isinstance(context, str):
                # Compatibility only: Gateway does not interpret legacy authority values.
                execution["windowsAuthority"] = context
            else:
                # Structured Windows authority is opaque provider-owned data. Gateway only
                # lowers the generic northbound envelope into Runtime's owner field.
                execution["windowsContext"] = dict(context)
        else:
            raise GatewayError(f"unsupported execution owner: {route.owner_id}")
        if env is not None:
            if not all(
                isinstance(key, str) and key and isinstance(value, str)
                for key, value in env.items()
            ):
                raise GatewayError("env must map non-empty string names to string values")
            execution["env"] = dict(env)
        if timeout_ms is not None:
            execution["timeoutMs"] = timeout_ms
        # Native Runtime already owns the actual allowed output-size bound.
        # Gateway must not silently change the caller's frozen physical
        # request to Runtime's wider defaults when the issuer specified caps.
        for field, value in (
            ("stdoutLimitBytes", stdout_limit_bytes),
            ("stderrLimitBytes", stderr_limit_bytes),
        ):
            if value is not None:
                if type(value) is not int or not 1 <= value <= 2**64 - 1:
                    raise GatewayError(f"{field} must be a positive JSON integer within u64")
                execution[field] = value
        if authority_references is not None:
            if any(not isinstance(item, dict) for item in authority_references):
                raise GatewayError("authorityReferences must contain objects")
            execution["foreignReferences"] = [dict(item) for item in authority_references]

        if budget is not None:
            if not isinstance(budget, dict):
                raise GatewayError("budget must be a native Runtime object")
            # Runtime owns the resource and lease contract; never widen the
            # frozen caller proposal or invent a different default.
            execution["budget"] = budget

        payload = {
            "schemaVersion": 1,
            "clientRequestId": request_id,
            "execution": execution,
            "waitMs": 0,
            "stdoutTailBytes": 4096,
            "stderrTailBytes": 4096,
        }
        result = await self._submit_with_pre_admission_retry(
            route, payload, explicit_context=context is not None
        )
        native_id = _required_str(result, "jobId")
        return ExecutionReceipt(
            operation_ref=_execution_ref(route.owner_id, native_id),
            capability=capability,
            owner_id=route.owner_id,
            native_id=native_id,
            state=_owner_receipt_state(result),
            terminal=_required_bool(result, "executionTerminal"),
            delivery_disposition=_owner_optional_disposition(result, "deliveryDisposition"),
        )

    async def execution_cancel(
        self, operation_ref: str, *, capability: str | None = None
    ) -> ExecutionReceipt:
        route, native_id = bind_operation(self._routes, operation_ref, capability)
        owner_id = route.owner_id
        result = await self._caller.call_tool(
            owner_id,
            "job.cancel",
            {"schemaVersion": 1, "jobId": native_id},
        )
        observed_native_id = _required_str(result, "jobId")
        if observed_native_id != native_id:
            raise GatewayError("Runtime job.cancel returned mismatched job identity")
        return ExecutionReceipt(
            operation_ref=operation_ref,
            capability=route.capability,
            owner_id=owner_id,
            native_id=observed_native_id,
            state=_owner_receipt_state(result),
            terminal=_required_bool(result, "executionTerminal"),
            delivery_disposition=_owner_optional_disposition(result, "deliveryDisposition"),
        )
