from __future__ import annotations

import os
from contextlib import asynccontextmanager, nullcontext
from importlib.metadata import version as package_version
from typing import TYPE_CHECKING, Annotated, Any

import uvicorn
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.tools import Tool
from mcp.server.mcpserver.utilities.func_metadata import FuncMetadata
from mcp.types import ToolAnnotations
from pydantic import Field, StrictBool, StrictInt, ValidationError

from .capabilities.host.tools import register_host_tools
from .contracts import (
    EXECUTION_READS,
    ArtifactChunk,
    ArtifactId,
    CapabilityInquiryProjection,
    CapabilityProjection,
    CapabilitySearchProjection,
    ExecutionInspection,
    ExecutionObservation,
    ExecutionReceipt,
    ExecutionResolution,
    ReadArgumentQuery,
    ReadQuery,
    ReadReceiptQuery,
    ReadSelection,
    ReleaseOperation,
    RoutingOperation,
    RuntimeReleaseAdmission,
    RuntimeReleaseProjection,
    SystemDescription,
)
from .logic.execution_refs import (
    EXECUTION_REF,
    MAX_ARTIFACT_BYTES,
    MAX_WAIT_MS,
    GatewayError,
    parse_execution_ref,
    validate_artifact_cursor,
    validate_observation_wait,
)
from .security import (
    CapabilityAuthorizer,
    GatewayAuditMiddleware,
    TrustedCloudflareOperator,
    event_pilot_from_env,
    install_tool_security,
    require_release_access,
)
from .security import (
    access_verifier_from_env as _access_verifier_from_env,
)
from .security import (
    capability_authorizer_from_env as _capability_authorizer_from_env,
)
from .security import (
    qualify_gateway_operation_ref as _qualify_gateway_operation_ref,
)
from .security import (
    require_http_execution_identity as _require_http_execution_identity,
)
from .security import (
    trusted_operator_from_env as _trusted_operator_from_env,
)
from .security import (
    verified_execution_request_id as _verified_execution_request_id,
)
from .service import GatewayService, SkillOperation
from .transport.http import build_http_app
from .transport.owner_error_projection import owner_error_result as _owner_error_result
from .transport.upstream import McpOwnerCaller, OwnerCallError

NonBlankId = Annotated[str, Field(min_length=1, pattern=r"\S")]
OperationRef = Annotated[str, Field(pattern=EXECUTION_REF.pattern)]
# The existing range validators run after ingress identity but before any Owner I/O.
ObservationWait = Annotated[
    StrictInt, Field(json_schema_extra={"minimum": 0, "maximum": MAX_WAIT_MS})
]
ArtifactOffset = Annotated[StrictInt, Field(json_schema_extra={"minimum": 0})]
ArtifactSize = Annotated[
    StrictInt, Field(json_schema_extra={"minimum": 1, "maximum": MAX_ARTIFACT_BYTES})
]


if TYPE_CHECKING:
    from .transport.mcp_events import EventBridge


async def _owner_boundary(call) -> Any:
    try:
        return await call
    except OwnerCallError as exc:
        return _owner_error_result(exc)


class _WireArguments(FuncMetadata):
    def pre_parse_json(self, data: dict[str, Any]) -> dict[str, Any]:
        return data


def _closed_tool(fn, name: str, **options) -> Tool:
    # One SDK model for both tools/list and call. Do not drop unknown keys or
    # return the caller's values in validation errors.
    tool = Tool.from_function(fn, name=name, **options)
    tool.fn_metadata = _WireArguments.model_validate(tool.fn_metadata, from_attributes=True)
    model = tool.fn_metadata.arg_model
    model.model_config.update(extra="forbid", hide_input_in_errors=True)
    model.model_rebuild(force=True)
    tool.parameters = model.model_json_schema(by_alias=True)
    for prop in tool.parameters["properties"].values():
        if prop.get("type") == "string" and prop.get("default") is None:
            prop.pop("default", None)
    return tool


def _bound_tools(gateway: GatewayService, require_http_execution_identity: bool) -> list[Tool]:
    async def execution_submit(
        capability: str,
        requestId: NonBlankId,
        workspaceId: str,
        executable: str,
        args: list[str],
        cwdRelative: str = ".",
        context: str | dict[str, Any] | None = None,
        env: dict[str, str] | None = None,
        timeoutMs: int | None = None,
        stdoutLimitBytes: int | None = None,
        stderrLimitBytes: int | None = None,
        authorityReferences: list[dict[str, Any]] | None = None,
        budget: dict[str, Any] | None = None,
        includeRequestId: StrictBool = False,
        ctx: Context = None,
    ) -> ExecutionReceipt:
        """Submit one Runtime operation. Preserve capability and requestId for reattachment.

        Use capability.describe to discover current provider contexts.
        Omit context for the route default. Explicit strings pass through unchanged. For
        execution.linux and execution.harness, context is a provider-defined string
        (not an object); for execution.windows, context may be a provider-defined
        string or object. Optional budget is the native Runtime execution budget;
        Runtime validates provider support and scheduling constraints. A receipt
        is admission/observation, not business completion.
        """
        if require_http_execution_identity:
            _require_http_execution_identity(ctx)
        owner_request_id = _verified_execution_request_id(requestId, capability, ctx)
        submitted = await _owner_boundary(
            gateway.execution_submit(
                capability=capability,
                request_id=owner_request_id,
                workspace_id=workspaceId,
                executable=executable,
                args=args,
                cwd_relative=cwdRelative,
                context=context,
                env=env,
                timeout_ms=timeoutMs,
                stdout_limit_bytes=stdoutLimitBytes,
                stderr_limit_bytes=stderrLimitBytes,
                authority_references=authorityReferences,
                budget=budget,
            )
        )
        if includeRequestId and isinstance(submitted, ExecutionReceipt):
            return submitted.model_copy(update={"request_id": requestId})
        return submitted

    async def execution_resolve(
        capability: NonBlankId, requestId: NonBlankId, ctx: Context = None
    ) -> ExecutionResolution:
        """Recover the operation using the original requestId and capability.

        After uncertain delivery, resolve the exact original request before retry.
        A found operation is not proof of execution success; observe it separately.
        """
        if require_http_execution_identity:
            _require_http_execution_identity(ctx)
        owner_request_id = _verified_execution_request_id(requestId, capability, ctx)
        result = await _owner_boundary(
            gateway.execution_resolve(capability=capability, request_id=owner_request_id)
        )
        # The client never sees the downstream owner namespace. Reproject the
        # original public requestId only on the exact owner response type.
        if isinstance(result, ExecutionResolution) and owner_request_id != requestId:
            return result.model_copy(update={"request_id": requestId})
        return result

    async def execution_inspect(
        operationRef: OperationRef,
        requestId: NonBlankId = None,
        capability: NonBlankId = None,
        ctx: Context = None,
    ) -> ExecutionInspection:
        """Read an existing Runtime Job without reconciliation or dispatch."""
        if require_http_execution_identity:
            _require_http_execution_identity(ctx)
        try:
            binding = await _qualify_gateway_operation_ref(
                gateway, operationRef, capability, requestId, ctx
            )
            return await gateway.execution_inspect(
                operationRef,
                capability=capability,
                request_id=binding.request_id if binding else requestId,
                workspace_id=binding.workspace_id if binding else None,
            )
        except OwnerCallError as exc:
            return _owner_error_result(exc)

    async def execution_get(
        operationRef: OperationRef,
        eventLimit: StrictInt = 10,
        waitMs: ObservationWait = 0,
        includeRequestId: StrictBool = False,
        requestId: NonBlankId = None,
        capability: NonBlankId = None,
        ctx: Context = None,
    ) -> ExecutionObservation:
        """Reconcile an operation. The provider can advance work even with zero wait.

        For verified HTTP calls, supply operationRef, the original requestId and
        capability from submission under the same Principal. STDIO remains local.
        A terminal execution is not necessarily domain completion.
        """
        if require_http_execution_identity:
            _require_http_execution_identity(ctx)
        validate_observation_wait(waitMs)
        await _qualify_gateway_operation_ref(gateway, operationRef, capability, requestId, ctx)
        observed = await _owner_boundary(
            gateway.execution_get(
                operationRef, capability=capability, event_limit=eventLimit, wait_ms=waitMs
            )
        )
        if includeRequestId and isinstance(observed, ExecutionObservation):
            return observed.model_copy(update={"request_id": requestId})
        return observed

    async def artifact_read(
        operationRef: OperationRef,
        artifactId: ArtifactId,
        offset: ArtifactOffset = 0,
        maxBytes: ArtifactSize = MAX_ARTIFACT_BYTES,
        requestId: NonBlankId = None,
        capability: NonBlankId = None,
        ctx: Context = None,
    ) -> ArtifactChunk:
        """Read a retained Owner Artifact chunk by operationRef and artifactId.

        For verified HTTP calls, supply the original requestId and capability from
        submission under the same Principal. Check offsets, EOF and digest; an
        Artifact reference alone does not establish independent consumption.
        """
        # Artifact bytes have the same original execution owner as observe/cancel.
        # Reuse the trusted HTTP ingress identity fence before any owner read.
        if require_http_execution_identity:
            _require_http_execution_identity(ctx)
        validate_artifact_cursor(offset, maxBytes)
        await _qualify_gateway_operation_ref(gateway, operationRef, capability, requestId, ctx)
        return await _owner_boundary(
            gateway.artifact_read(
                operationRef, artifactId, capability=capability, offset=offset, max_bytes=maxBytes
            )
        )

    async def execution_cancel(
        operationRef: OperationRef,
        requestId: NonBlankId = None,
        capability: NonBlankId = None,
        ctx: Context = None,
    ) -> ExecutionReceipt:
        """Request cancellation of the existing operationRef; do not submit a new Job.

        For verified HTTP calls, supply the original requestId and capability from
        submission under the same Principal. A cancellation receipt is not proof
        that every physical effect has stopped.
        """
        if require_http_execution_identity:
            _require_http_execution_identity(ctx)
        await _qualify_gateway_operation_ref(gateway, operationRef, capability, requestId, ctx)
        return await _owner_boundary(gateway.execution_cancel(operationRef, capability=capability))

    async def capability_inquire(
        capability: str,
        verifyReadOnly: StrictBool = False,
        readQuery: ReadQuery | ReadArgumentQuery | ReadReceiptQuery | None = None,
    ) -> CapabilityInquiryProjection:
        """Optionally re-observe read-only Owner state, never issue a business effect."""
        projection = await gateway.capability_inquire(
            capability=capability, verify_read_only=verifyReadOnly
        )
        if readQuery is None:
            return projection

        def invalid_inputs(action: str, arguments: dict) -> tuple[str, ...]:
            # Validate independently of missing fields so one reply can repair both.
            invalid = set()
            try:
                observations[action].fn_metadata.validate_arguments(arguments)
            except ValidationError as exc:
                invalid.update(
                    e["loc"][0] for e in exc.errors(include_input=False) if e["type"] != "missing"
                )
            original = arguments.get("capability")
            if original is not None and "capability" not in invalid:
                try:
                    owner = gateway.execution_endpoint(original)
                    if action != "artifact.read" and original != projection.capability:
                        invalid.add("capability")
                    elif "operationRef" in arguments and "operationRef" not in invalid:
                        if parse_execution_ref(arguments["operationRef"])[0] != owner:
                            invalid.add("operationRef")
                except GatewayError:
                    invalid.add("capability")
            # The MCP ingress checks identity before ranges. Here only field
            # names are returned; no lookup or Owner operation is allowed.
            for key in ("waitMs", "offset", "maxBytes"):
                if key not in arguments or key in invalid:
                    continue
                try:
                    if key == "waitMs":
                        validate_observation_wait(arguments[key])
                    elif key == "offset":
                        validate_artifact_cursor(arguments[key], 1)
                    else:
                        validate_artifact_cursor(0, arguments[key])
                except GatewayError:
                    invalid.add(key)
            return tuple(sorted(invalid))

        return CapabilityInquiryProjection.model_validate(
            dict(projection)
            | {"readSelection": ReadSelection.select(projection, readQuery, invalid_inputs)}
        )

    observations = {}
    for name, fn in (
        ("execution.resolve", execution_resolve),
        ("execution.inspect", execution_inspect),
        ("execution.get", execution_get),
        ("artifact.read", artifact_read),
    ):
        operation = EXECUTION_READS[name]
        observations[name] = _closed_tool(
            fn,
            name,
            annotations=ToolAnnotations(read_only_hint=operation.effects == ("read",)),
            meta={"org.ordivon/operation": operation.model_dump(mode="json")},
        )
    return [
        *observations.values(),
        _closed_tool(execution_submit, "execution.submit"),
        _closed_tool(execution_cancel, "execution.cancel"),
        _closed_tool(capability_inquire, "capability.inquire"),
    ]


def build_server(
    service: GatewayService | None = None,
    *,
    capability_authorizer: CapabilityAuthorizer | None = None,
    protect_artifact_reads: bool = False,
    require_http_execution_identity: bool = False,
    trusted_operator: TrustedCloudflareOperator | None = None,
    events: EventBridge | None = None,
) -> MCPServer:
    gateway = service or GatewayService(McpOwnerCaller.from_env())

    @asynccontextmanager
    async def gateway_lifespan(_server):
        try:
            async with events.running() if events is not None else nullcontext():
                yield {}
        finally:
            close = getattr(gateway, "aclose", None)
            if callable(close):
                await close()

    events_only = events is not None and events.ingress is None
    server = MCPServer(
        "ordivon-gateway",
        version=package_version("ordivon-gateway"),
        lifespan=gateway_lifespan,
        tools=[] if events_only else _bound_tools(gateway, require_http_execution_identity),
    )
    server.middleware.append(GatewayAuditMiddleware())
    install_tool_security(
        server,
        capability_authorizer=capability_authorizer,
        protect_artifact_reads=protect_artifact_reads,
        require_http_execution_identity=require_http_execution_identity,
        trusted_operator=trusted_operator,
    )

    if events is not None:
        if not require_http_execution_identity or capability_authorizer is None:
            raise ValueError("MCP Events requires verified HTTP and delegated authorization")
        server.middleware.append(events.bind(capability_authorizer))
        if events_only:
            return server

    @server.tool(
        name="system.describe",
        annotations=ToolAnnotations(read_only_hint=True),
        meta={"org.ordivon/operation": RoutingOperation().model_dump(mode="json")},
    )
    def system_describe() -> SystemDescription:
        """List routing targets. Configured endpoints grant no execution rights."""
        return gateway.system_describe()

    @server.tool(name="capability.describe")
    async def capability_describe(capability: str | None = None) -> CapabilityProjection:
        return await gateway.capability_describe(capability)

    @server.tool(name="capability.search")
    async def capability_search(
        query: str,
        category: str | None = None,
        ownerId: str | None = None,
        limit: int = 10,
        includeUnavailable: bool = True,
    ) -> CapabilitySearchProjection:
        return await gateway.capability_search(
            query=query,
            category=category,
            owner_id=ownerId,
            limit=limit,
            include_unavailable=includeUnavailable,
        )

    @server.tool(name="skills.call")
    async def skills_call(operation: SkillOperation, arguments: dict[str, Any]) -> dict[str, Any]:
        """Read-only Skills owner access. Describe with {} to see current backend schemas;
        list/search/resolve/read forward their argument object unchanged. Skills are advisory,
        not execution authority. No other Owner or operation can be selected."""
        return await _owner_boundary(gateway.skills_call(operation, arguments))

    release_apply = ReleaseOperation(effects=("execute",))
    release_read = ReleaseOperation(effects=release_apply.readback.effects)

    @server.tool(
        name=release_apply.readback.originalTool,
        annotations=ToolAnnotations(read_only_hint=False),
        meta={"org.ordivon/operation": release_apply.model_dump(mode="json")},
    )
    async def runtime_release_apply(
        requestId: str,
        workspaceId: str,
        commit: str,
        candidateManifestDigest: str,
        expectedToolCount: int,
        ctx: Context = None,
    ) -> RuntimeReleaseAdmission:
        """Request a Linux Runtime release. Save the original requestId before calling.
        After response loss use runtime.release.get with that requestId and the same
        Gateway identity. Never substitute the native clientRequestId or resubmit to poll.
        """
        # Release admission policy belongs to Security; Runtime still owns the effect.
        require_release_access(
            ctx, require_http_execution_identity, capability_authorizer, trusted_operator
        )
        scoped = _verified_execution_request_id(requestId, release_apply.capability, ctx)
        return await _owner_boundary(
            gateway.runtime_release_apply(
                request_id=scoped,
                workspace_id=workspaceId,
                commit=commit,
                candidate_manifest_digest=candidateManifestDigest,
                expected_tool_count=expectedToolCount,
            )
        )

    @server.tool(
        name=release_read.readback.tool,
        annotations=ToolAnnotations(read_only_hint=True),
        meta={"org.ordivon/operation": release_read.model_dump(mode="json")},
    )
    async def runtime_release_get(requestId: str, ctx: Context = None) -> RuntimeReleaseProjection:
        """Read a Gateway release using the original runtime.release.apply requestId
        and the same Gateway identity. For a direct Runtime release use its native
        release.get. The native clientRequestId is not a Gateway lookup key.
        """
        _require_http_execution_identity(ctx)
        scoped = _verified_execution_request_id(requestId, release_read.capability, ctx)
        return await _owner_boundary(gateway.runtime_release_get(request_id=scoped))

    register_host_tools(server, gateway, _owner_boundary, _owner_error_result)

    return server


def _reject_retired_worker_database_config() -> None:
    """Reject the deleted SQLite worker config; Gateway delegates effects to owners."""
    if os.environ.get("ORDIVON_GATEWAY_EXTERNAL_WORKER_DB", "").strip():
        raise RuntimeError(
            "Gateway SQLite External Worker was retired; use PostgreSQL Owner Runtime."
        )


def main() -> None:
    _reject_retired_worker_database_config()
    transport = os.environ.get("ORDIVON_GATEWAY_TRANSPORT", "stdio")
    events = None
    if config := event_pilot_from_env():
        from .transport.mcp_events import EventBridge

        events = EventBridge(
            config.file,
            config.key,
            config.host,
            database=config.database,
            wake_owner=config.wake_owner,
            ingress=config.ingress,
            callback_proxy_socket=config.callback_proxy_socket,
        )
    pilot = config is not None and config.ingress is None
    gateway = GatewayService(McpOwnerCaller({}) if pilot else McpOwnerCaller.from_env())
    server = build_server(
        gateway,
        capability_authorizer=_capability_authorizer_from_env(),
        protect_artifact_reads=(transport == "streamable-http"),
        require_http_execution_identity=(transport == "streamable-http"),
        trusted_operator=_trusted_operator_from_env(),
        events=events,
    )
    if transport == "stdio":
        server.run()
        return
    if transport != "streamable-http":
        raise RuntimeError("ORDIVON_GATEWAY_TRANSPORT must be stdio or streamable-http")

    host = os.environ.get("ORDIVON_GATEWAY_HOST", "127.0.0.1")
    if host not in {"127.0.0.1", "::1", "localhost"}:
        raise RuntimeError("Gateway HTTP transport must remain loopback-bound")
    port = int(os.environ.get("ORDIVON_GATEWAY_PORT", "8899"))
    path = os.environ.get("ORDIVON_GATEWAY_PATH", "/mcp")
    if not path.startswith("/"):
        raise RuntimeError("ORDIVON_GATEWAY_PATH must start with /")

    public_origin = os.environ.get("ORDIVON_GATEWAY_PUBLIC_ORIGIN")
    access_verifier = _access_verifier_from_env()
    local_bearer_token_file = (
        config.bearer if pilot else os.environ.get("ORDIVON_GATEWAY_LOCAL_BEARER_TOKEN_FILE")
    )
    if local_bearer_token_file is not None:
        local_bearer_token_file = local_bearer_token_file.strip() or None
    app = build_http_app(
        server,
        host=host,
        path=path,
        public_origin=public_origin,
        access_verifier=access_verifier,
        local_bearer_token_file=local_bearer_token_file,
        event_pilot=pilot,
    )
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
