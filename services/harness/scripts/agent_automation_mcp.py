#!/usr/bin/env python3
"""Authenticated loopback MCP facade for Ordivon Agent Automation."""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

DEFAULT_SOURCE_ROOT = Path(__file__).resolve().parents[1]
ROOT = Path(
    os.environ.get("ORDIVON_AGENT_AUTOMATION_SOURCE_ROOT", str(DEFAULT_SOURCE_ROOT))
).resolve()
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_automation_browserless import (  # noqa: E402
    BrowserlessAutomationAmbiguous,
    BrowserlessAutomationConfig,
    BrowserlessAutomationConflict,
    BrowserlessAutomationHold,
    BrowserlessAutomationService,
    _read_json,
    _user_browser_carrier_lease,
)
from agent_automation_registry import AgentAutomationRegistryError, CampaignRegistry  # noqa: E402
import browser_capability_router as browser_router  # noqa: E402
import browser_control_port as browser_control  # noqa: E402
from sqlite_wake_turn_map import SQLiteWakeTurnMap  # noqa: E402
from standard_identifiers import UUID7_PATTERN  # noqa: E402
from ordivon_harness.mcp_http_client import LoopbackMcpEndpoint, OfficialMcpClient  # noqa: E402

DEFAULT_BIND = "127.0.0.1"
DEFAULT_PORT = 8896
DEFAULT_TOKEN_FILE = Path("/etc/ordivon/agent-automation-mcp.token")
DEFAULT_CONFIG_FILE = Path("/etc/ordivon/agent-automation-browserless.json")
DEFAULT_BODY_LIMIT = 1_048_576
DEFAULT_GATEWAY_URL = "http://127.0.0.1:8899/mcp"
GATEWAY_BEARER_ENV = "ORDIVON_AGENT_GATEWAY_BEARER_TOKEN_FILE"


class RoleCardInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agentId: str = Field(min_length=1, max_length=128)
    roleCard: str = Field(min_length=1, max_length=16384)


class AttachmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stagingRelativePath: str = Field(min_length=1, max_length=1024)
    digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    mediaType: str = Field(min_length=3, max_length=256)
    presentationName: str = Field(min_length=1, max_length=255)


class WorkBindingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workRef: str = Field(min_length=1, max_length=1024)
    workRevision: int = Field(ge=1)
    workSnapshotDigest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class CampaignSpecInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    campaignId: str = Field(min_length=1, max_length=512)
    sharedPrompt: str = Field(min_length=1, max_length=32768)
    roster: list[RoleCardInput] = Field(min_length=1, max_length=256)
    sharedAttachments: list[AttachmentInput] = Field(default_factory=list, max_length=4)
    workBinding: WorkBindingInput | None = None


class ConversationMarkerProofInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sessionId: str = Field(pattern=UUID7_PATTERN)
    markerDigest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")



class BrowserRouteReadinessStateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ready: bool
    standing: str = Field(min_length=1, max_length=128)


class BrowserRouteReadinessReceiptInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schemaVersion: int = Field(default=1, ge=1, le=1)
    kind: str = Field(
        default="ordivon.browser-route-readiness-receipt",
        pattern=r"^ordivon\.browser-route-readiness-receipt$",
    )
    routeId: str = Field(min_length=1, max_length=128)
    observerAuthority: str = Field(min_length=1, max_length=128)
    readiness: BrowserRouteReadinessStateInput
    browserEffectAttempted: bool = False
    providerEffectAttempted: bool = False


class BrowserRoutePlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: str = Field(min_length=1, max_length=256)
    providerFlow: str = Field(min_length=1, max_length=128)
    requiredFeatures: list[str] = Field(default_factory=list, max_length=64)
    preferredFeatures: list[str] = Field(default_factory=list, max_length=64)
    explicitRouteId: str | None = Field(default=None, max_length=128)
    readinessReceipts: list[BrowserRouteReadinessReceiptInput] = Field(
        default_factory=list, max_length=32
    )


@dataclass(frozen=True, slots=True)
class McpSettings:
    config_file: Path
    token_file: Path = DEFAULT_TOKEN_FILE
    bind_host: str = DEFAULT_BIND
    port: int = DEFAULT_PORT
    body_limit_bytes: int = DEFAULT_BODY_LIMIT
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        if not self.config_file.is_absolute() or not self.token_file.is_absolute():
            raise ValueError("MCP config/token paths must be absolute")
        if self.bind_host not in {"127.0.0.1", "::1"}:
            raise ValueError("Agent Automation MCP must bind literal loopback only")
        if type(self.port) is not int or not (1 <= self.port <= 65535):
            raise ValueError("MCP port must be in [1,65535]")
        if type(self.body_limit_bytes) is not int or self.body_limit_bytes < 1:
            raise ValueError("MCP body limit must be positive")
        if self.log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("invalid MCP log level")

    @property
    def endpoint(self) -> str:
        host = f"[{self.bind_host}]" if ":" in self.bind_host else self.bind_host
        return f"http://{host}:{self.port}/mcp"


def _read_token(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("Agent Automation MCP token must be one regular non-symlink file")
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise RuntimeError(
            "Agent Automation MCP token file must have no group/other permission bits"
        )
    value = path.read_text(encoding="utf-8").strip()
    if len(value) < 32 or any(ch.isspace() for ch in value):
        raise RuntimeError(
            "Agent Automation MCP token must be at least 32 non-whitespace characters"
        )
    return value


async def _drain(receive, *, max_bytes: int) -> bool:
    total = 0
    while True:
        message = await receive()
        if message.get("type") == "http.disconnect":
            return True
        if message.get("type") != "http.request":
            continue
        body = message.get("body", b"")
        if not isinstance(body, bytes):
            return False
        total += len(body)
        if total > max_bytes:
            return False
        if message.get("more_body") is not True:
            return True


_HTTP_PROBLEM_TITLES = {
    401: "Unauthorized",
    413: "Content Too Large",
}


def _http_problem_value(status: int, detail: str) -> dict[str, Any]:
    title = _HTTP_PROBLEM_TITLES.get(status)
    if title is None:
        raise ValueError(f"unsupported HTTP problem status {status}")
    return {
        "type": "about:blank",
        "title": title,
        "status": status,
        "detail": detail[:1000],
    }


async def _http_problem(send, status: int, detail: str, *, authenticate: bool = False) -> None:
    raw = json.dumps(_http_problem_value(status, detail), separators=(",", ":")).encode()
    headers = [
        (b"content-type", b"application/problem+json"),
        (b"content-length", str(len(raw)).encode()),
    ]
    if authenticate:
        headers.append((b"www-authenticate", b"Bearer"))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": raw})


class BearerAuthApp:
    def __init__(self, app, token: str, *, body_limit_bytes: int) -> None:
        self.app = app
        self.expected = f"Bearer {token}".encode()
        self.body_limit_bytes = body_limit_bytes

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        authorization = b""
        for name, value in scope.get("headers", []):
            if name.lower() == b"authorization":
                authorization = value
                break
        if not hmac.compare_digest(authorization, self.expected):
            if not await _drain(receive, max_bytes=self.body_limit_bytes):
                return await _http_problem(send, 413, "Request body exceeds the configured limit.")
            return await _http_problem(
                send, 401, "A valid Bearer credential is required.", authenticate=True
            )
        return await self.app(scope, receive, send)


def _result(value: dict[str, Any], *, error: bool = False) -> CallToolResult:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return CallToolResult(
        content=[TextContent(type="text", text=raw)], structuredContent=value, isError=error
    )


def _tool_error(detail: str, *, effect_commit_state: str | None = None) -> CallToolResult:
    detail = detail[:1000]
    value: dict[str, Any] = {"detail": detail}
    # The only extension retained beyond MCP's tool-error mechanism: standards cannot infer
    # whether an external provider effect may already exist after admission/response loss.
    if effect_commit_state is not None:
        if effect_commit_state != "unknown":
            raise ValueError("effectCommitState extension only admits unknown")
        value["effectCommitState"] = effect_commit_state
    return CallToolResult(
        content=[TextContent(type="text", text=detail)],
        structuredContent=value,
        isError=True,
    )


async def _invoke(fn, *args, **kwargs) -> CallToolResult:
    try:
        value = await asyncio.to_thread(fn, *args, **kwargs)
        return _result(value)
    except BrowserlessAutomationAmbiguous as error:
        return _tool_error(str(error), effect_commit_state="unknown")
    except BrowserlessAutomationHold as error:
        return _tool_error(str(error))
    except (BrowserlessAutomationConflict, AgentAutomationRegistryError, ValueError) as error:
        return _tool_error(str(error))
    except Exception as error:
        # No traceback or hidden implementation detail on the Agent-facing surface. Since a
        # service function can fail after durable Temporal admission, conservatively fence retry.
        return _tool_error(
            f"{type(error).__name__}: operation failed", effect_commit_state="unknown"
        )



def _conversation_turn_output(
    service: BrowserlessAutomationService,
    spec_path: Path,
    campaign_ref: str,
    agent_id: str,
    wake_intent_id: str,
) -> dict[str, Any]:
    """Compose existing user-browser primitives into one exact-turn read."""
    if service.config.materialization_carrier != "windows-user-browser":
        raise BrowserlessAutomationHold(
            "conversation.turnOutput current production surface requires windows-user-browser carrier"
        )
    mapping = SQLiteWakeTurnMap(service.config.turn_ledger).get(wake_intent_id)
    if mapping is None:
        raise BrowserlessAutomationHold("conversation turn has no durable wake mapping")
    if mapping.get("campaignRef") != campaign_ref or mapping.get("agentId") != agent_id:
        raise BrowserlessAutomationConflict(
            "conversation turn wake identity changed campaign or agent"
        )
    turn_request_id = mapping.get("turnRequestId")
    prompt_digest = mapping.get("promptDigest")
    if not isinstance(turn_request_id, str) or not isinstance(prompt_digest, str):
        raise BrowserlessAutomationConflict("conversation turn wake mapping is incomplete")

    spec = service.load_spec(spec_path)
    request = service._materialization(spec, agent_id)
    census = service.census(spec_path)
    row = next(item for item in census["materializations"] if item["agentId"] == agent_id)
    if row.get("materializationStanding") != "bound" or not row.get("providerResource"):
        raise BrowserlessAutomationHold(
            "conversation turn output requires one provider-bound materialization"
        )
    target_resource = str(row["providerResource"])

    turn_effect = service._turn_effect_row(turn_request_id)
    if turn_effect is not None:
        if turn_effect.get("promptDigest") != prompt_digest:
            raise BrowserlessAutomationConflict(
                "conversation turn effect prompt digest differs from wake mapping"
            )
        if turn_effect.get("targetCoordinate") != target_resource:
            raise BrowserlessAutomationConflict(
                "conversation turn effect target differs from current provider binding"
            )

    with _user_browser_carrier_lease(service.config, blocking=True):
        observation = service._user_browser_controller().observe_output(
            effect_id=request.request_id,
            request_digest=request.request_digest,
            prompt_digest=prompt_digest,
            target_resource=target_resource,
        )
    return {
        "schemaVersion": 1,
        "kind": "ordivon.conversation-turn-output-observation",
        "campaignRef": campaign_ref,
        "agentId": agent_id,
        "wakeIntentId": wake_intent_id,
        "turnRequestId": turn_request_id,
        "effectId": request.request_id,
        "providerResource": target_resource,
        "observation": observation,
    }



def _browser_route_plan(request: BrowserRoutePlanInput | dict[str, Any]) -> dict[str, Any]:
    if isinstance(request, dict):
        request = BrowserRoutePlanInput.model_validate(request)
    value = request.model_dump()
    receipts = value.pop("readinessReceipts")
    value["schemaVersion"] = 1
    return browser_router.plan_route_with_receipts(value, receipts)


def _browser_route_readiness(route_id: str) -> dict[str, Any]:
    if not route_id or route_id != route_id.strip() or len(route_id) > 128:
        raise ValueError("routeId must be non-empty trimmed text up to 128 characters")
    policy = browser_router.load_policy()
    route = next((row for row in policy["routes"] if row["routeId"] == route_id), None)
    if route is None:
        raise ValueError(f"unknown browser route: {route_id}")
    readiness = browser_router.probe_route(route, set())
    return {
        "schemaVersion": 1,
        "kind": "ordivon.browser-route-readiness",
        "routeId": route["routeId"],
        "providerFlow": route["providerFlow"],
        "executor": route["executor"],
        "substrate": route["substrate"],
        "provides": list(route["provides"]),
        "readiness": dict(readiness),
        "policyDigest": policy["policyDigest"],
        "browserEffectAttempted": False,
        "providerEffectAttempted": False,
    }



def _browser_control_check(route_id: str, operation: str) -> dict[str, Any]:
    if not route_id or route_id != route_id.strip() or len(route_id) > 128:
        raise ValueError("routeId must be non-empty trimmed text up to 128 characters")
    if not operation or operation != operation.strip() or len(operation) > 160:
        raise ValueError("operation must be non-empty trimmed text up to 160 characters")
    return browser_control.check_route_binding(route_id, operation=operation)

def build_server(settings: McpSettings) -> MCPServer:
    # Validate once at startup, but never retain mutable provider/network binding for the
    # lifetime of the MCP process. Every tool call re-enters the current config authority.
    BrowserlessAutomationConfig.from_dict(_read_json(settings.config_file))

    def current_config() -> BrowserlessAutomationConfig:
        return BrowserlessAutomationConfig.from_dict(_read_json(settings.config_file))

    def current_work(work_ref: str) -> dict[str, Any]:
        # Use the existing local Gateway/Host work.get, not a second Work mirror.
        bearer_path = os.environ.get(GATEWAY_BEARER_ENV, "").strip()
        if not bearer_path:
            raise BrowserlessAutomationHold("Work-bound NEW progress requires existing Gateway credential")
        client = OfficialMcpClient(
            LoopbackMcpEndpoint(DEFAULT_GATEWAY_URL),
            bearer_token_file=Path(bearer_path),
        )
        is_error, result = client.call_tool("work.get", {"workRef": work_ref})
        if is_error:
            raise BrowserlessAutomationHold("Host work.get cannot confirm the current Work")
        return result

    def current_service() -> BrowserlessAutomationService:
        return BrowserlessAutomationService(current_config(), work_currentness=current_work)

    def current_registry() -> CampaignRegistry:
        return CampaignRegistry(current_config().state_root)

    server = MCPServer(
        name="ordivon-agent-automation-mcp",
        title="Ordivon Agent Automation",
        description="Temporal-controlled, Browserless-backed campaign materialization and continuation facade.",
        instructions=(
            "Use direct campaigns immediately without Host Work. When the caller explicitly supplies workBinding, verify current Work through existing Host work.get only for NEW progress; stale Work never blocks observation of an existing same effect. "
            "campaign.launch and materialization.reconcile admit deterministic Temporal workflows; Browserless owns browser lifecycle. "
            "AUTH_REQUIRED/CHALLENGE_GATED first use authorized session continuity repair when the active-user source is configured; repair is probe-first, no-SEND, and only a final READY preflight may continue materialization. If no usable authorized session state exists, AUTH_REQUIRED may still become HUMAN_REQUIRED. "
            "An admitted user task already defines the scope for its routine ChatGPT turns. Do not create a second per-turn approval workflow; reuse the existing provider-effect identity and terminal-turn readback. High-impact or unrelated actions still require a task-specific user instruction. "
            "The SQLite effect fence remains authoritative at ChatGPT SEND, so UNKNOWN/ambiguous never authorizes blind resend. "
            "Use provider.preflight for one explicit read-only endpoint admission observation."
        ),
        version="1",
        log_level=settings.log_level,
    )


    @server.tool(
        name="browser.route.plan",
        title="Plan browser route",
        description=(
            "Select one Browser Capability Router route from explicit feature requirements. "
            "Optional typed readiness receipts may come from an external owner-native observer "
            "such as Windows Runtime active_user. Planning is read-only and never dispatches "
            "browser/runtime work or grants BrowserControl/ProviderEffect authority."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
    )
    async def browser_route_plan(request: BrowserRoutePlanInput) -> CallToolResult:
        return await _invoke(_browser_route_plan, request)

    @server.tool(
        name="browser.route.readiness",
        title="Read browser route readiness",
        description=(
            "Observe one exact Browser Capability Router route and return its current typed "
            "readiness receipt. This is discovery-only: it never launches a browser, starts a "
            "browser daemon, navigates, clicks, types, sends, or grants browser/effect authority."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
    )
    async def browser_route_readiness(routeId: str) -> CallToolResult:
        return await _invoke(_browser_route_readiness, routeId)


    @server.tool(
        name="browser.control.check",
        title="Check browser control qualification",
        description=(
            "Project BrowserControlPort support and independent qualification for one exact route "
            "and operation. This tool is read-only: it never executes browser/runtime work and "
            "never grants BrowserControlAuthority or ProviderEffectAuthority."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
    )
    async def browser_control_check(routeId: str, operation: str) -> CallToolResult:
        return await _invoke(_browser_control_check, routeId, operation)

    @server.tool(
        name="automation.doctor",
        title="Qualify Agent Automation",
        description="Read current Browserless substrate and provider-effect ledger health without provider effects.",
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
    )
    async def automation_doctor() -> CallToolResult:
        return await _invoke(current_service().doctor)

    @server.tool(
        name="campaign.register",
        title="Register direct campaign spec",
        description="Freeze Direct or explicitly Work-bound CampaignSpec into immutable local registry bytes. No provider effect. Work-bound currentness is checked only when NEW progress is admitted.",
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
    )
    async def campaign_register(spec: CampaignSpecInput) -> CallToolResult:
        return await _invoke(current_registry().register, spec.model_dump(exclude_none=True))

    @server.tool(
        name="campaign.inspect",
        title="Inspect registered campaign",
        description="Read one exact registered campaignRef identity without provider effects.",
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
    )
    async def campaign_inspect(campaignRef: str) -> CallToolResult:
        return await _invoke(current_registry().inspect, campaignRef)

    @server.tool(
        name="campaign.launch",
        title="Launch registered campaign",
        description="Materialize all missing materializations of one registered campaignRef. READY proceeds normally; AUTH_REQUIRED may enter a durable CfT HUMAN_REQUIRED handoff without filling the composer or crossing SEND, while CHALLENGE_GATED remains a pre-effect HOLD. Existing effects remain idempotent and ambiguous states never blind-resend.",
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True
        ),
    )
    async def campaign_launch(campaignRef: str) -> CallToolResult:
        try:
            path = current_registry().resolve(campaignRef)
        except Exception as error:
            return _tool_error(str(error))
        return await _invoke(current_service().launch_campaign, path)

    @server.tool(
        name="campaign.census",
        title="Read campaign materialization census",
        description="Read exact provider-effect materialization standing for one registered campaignRef. No provider effect.",
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
    )
    async def campaign_census(campaignRef: str) -> CallToolResult:
        try:
            path = current_registry().resolve(campaignRef)
        except Exception as error:
            return _tool_error(str(error))
        return await _invoke(current_service().census, path)

    @server.tool(
        name="materialization.reconcile",
        title="Reconcile materialization",
        description="Converge one exact materialization toward its materialization target. Unrecorded materializations start the stable Temporal workflow; ambiguous materializations reconcile the same durable effect identity; blind provider resend is never authorized.",
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True
        ),
    )
    async def materialization_reconcile(campaignRef: str, agentId: str) -> CallToolResult:
        try:
            path = current_registry().resolve(campaignRef)
        except Exception as error:
            return _tool_error(str(error))
        return await _invoke(current_service().launch_reconcile, path, agentId)

    @server.tool(
        name="materialization.humanHandoff",
        title="Open human provider verification",
        description="Read the operator URL for one current HUMAN_REQUIRED provider-admission session. New AUTH_REQUIRED handoffs use a durable systemd-owned CfT session; legacy Browserless handoffs are read only for pre-cutover recovery. This never fills the composer, clicks a provider challenge, or crosses SEND.",
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
    )
    async def materialization_human_handoff(campaignRef: str, agentId: str) -> CallToolResult:
        try:
            path = current_registry().resolve(campaignRef)
        except Exception as error:
            return _tool_error(str(error))
        return await _invoke(current_service().human_handoff_info, path, agentId)

    @server.tool(
        name="materialization.humanResume",
        title="Resume after human provider verification",
        description="Resume the same durable HUMAN_REQUIRED materialization workflow after verified human provider admission. The handoff digest is sent as an exact Temporal update to the same provider-effect identity; no second workflow or fresh materialization effect is minted.",
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True
        ),
    )
    async def materialization_human_resume(campaignRef: str, agentId: str) -> CallToolResult:
        try:
            path = current_registry().resolve(campaignRef)
        except Exception as error:
            return _tool_error(str(error))
        return await _invoke(current_service().launch_human_resume, path, agentId)

    @server.tool(
        name="conversation.adopt",
        title="Adopt existing provider conversation",
        description="Bind one already-existing provider conversation to a registered campaign role after an exact read-only marker proof. Adoption performs zero provider SEND, fails closed on zero/multiple matches, and persists only the exact binding evidence.",
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True
        ),
    )
    async def conversation_adopt(
        campaignRef: str,
        agentId: str,
        adoptionRequestId: str,
        markerProof: ConversationMarkerProofInput,
    ) -> CallToolResult:
        try:
            path = current_registry().resolve(campaignRef)
        except Exception as error:
            return _tool_error(str(error))
        return await _invoke(
            current_service().adopt_conversation,
            path,
            campaignRef,
            agentId,
            adoption_request_id=adoptionRequestId,
            marker_proof=markerProof.model_dump(exclude_none=True),
        )

    @server.tool(
        name="conversation.affinity",
        title="Read preferred conversation affinity",
        description="Read the current continue-first conversation placement for one campaign role. Existing adopted affinity is preferred; stale affinity is held rather than silently materializing a duplicate conversation. No provider effect.",
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
    )
    async def conversation_affinity(campaignRef: str, agentId: str) -> CallToolResult:
        try:
            path = current_registry().resolve(campaignRef)
        except Exception as error:
            return _tool_error(str(error))
        return await _invoke(
            current_service().conversation_affinity, path, campaignRef, agentId
        )

    @server.tool(
        name="conversation.wake",
        title="Wake role with continue-first placement",
        description="Map one stable wakeIntentId to one UUIDv7 turnRequestId, continue the preferred existing conversation when available, or admit materialization fallback without sending the wake prompt. Exact replay converges on the same turn identity.",
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True
        ),
    )
    async def conversation_wake(
        campaignRef: str, agentId: str, wakeIntentId: str, prompt: str
    ) -> CallToolResult:
        try:
            path = current_registry().resolve(campaignRef)
        except Exception as error:
            return _tool_error(str(error))
        return await _invoke(
            current_service().launch_wake,
            path,
            campaignRef,
            agentId,
            wake_intent_id=wakeIntentId,
            prompt=prompt,
        )

    @server.tool(
        name="conversation.continue",
        title="Continue provider conversation",
        description="Send exactly one continuation turn to the same provider-bound conversation. The routed Browserless endpoint must pass read-only READY preflight before Temporal admission; turnRequestId is an RFC 9562 UUIDv7 and provider SEND remains fenced by the turn ledger.",
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True
        ),
    )
    async def conversation_continue(
        campaignRef: str,
        agentId: str,
        turnRequestId: Annotated[str, Field(pattern=UUID7_PATTERN)],
        prompt: str,
    ) -> CallToolResult:
        try:
            path = current_registry().resolve(campaignRef)
        except Exception as error:
            return _tool_error(str(error))
        return await _invoke(
            current_service().launch_continue,
            path,
            agentId,
            prompt=prompt,
            turn_request_id=turnRequestId,
            campaign_ref=campaignRef,
        )

    @server.tool(
        name="conversation.output",
        title="Observe completed assistant output",
        description="Read one completed marked assistant response from the exact provider-bound conversation for a campaign role. This is read-only and never fills the composer, clicks SEND, or creates a continuation turn.",
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True
        ),
    )
    async def conversation_output(campaignRef: str, agentId: str) -> CallToolResult:
        try:
            path = current_registry().resolve(campaignRef)
        except Exception as error:
            return _tool_error(str(error))
        return await _invoke(current_service().conversation_output, path, agentId)

    @server.tool(
        name="conversation.turnOutput",
        title="Observe exact continuation turn output",
        description="Read the assistant output for one exact wakeIntentId using its durable wake-to-turn mapping and turn-unique output markers. Read-only; never fills the composer or sends.",
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True
        ),
    )
    async def conversation_turn_output(
        campaignRef: str, agentId: str, wakeIntentId: str
    ) -> CallToolResult:
        try:
            path = current_registry().resolve(campaignRef)
        except Exception as error:
            return _tool_error(str(error))
        return await _invoke(
            _conversation_turn_output,
            current_service(),
            path,
            campaignRef,
            agentId,
            wakeIntentId,
        )

    @server.tool(
        name="conversation.release",
        title="Release completed user-browser carrier",
        description="Release the exact Windows user-browser carrier only after the bound conversation shows the completed output marker. This performs no provider SEND and does not modify conversation content.",
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True
        ),
    )
    async def conversation_release(campaignRef: str, agentId: str) -> CallToolResult:
        try:
            path = current_registry().resolve(campaignRef)
        except Exception as error:
            return _tool_error(str(error))
        return await _invoke(current_service().conversation_release, path, agentId)

    @server.tool(
        name="sessionContinuity.repair",
        title="Repair Browserless session continuity",
        description="Use the configured authorized active-user session source to probe and, only when effective, apply private session state to one Browserless carrier. Raw credential state never crosses the MCP surface; this operation never fills a composer or crosses SEND and finishes with a fresh provider preflight.",
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True
        ),
    )
    async def session_continuity_repair(endpointId: str) -> CallToolResult:
        return await _invoke(current_service().session_continuity_repair, endpointId)

    @server.tool(
        name="provider.preflight",
        title="Read one provider admission state",
        description="Observe one explicit Browserless endpoint without filling, clicking or sending. This never rotates across profiles and never authorizes bypass of provider challenges.",
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True
        ),
    )
    async def provider_preflight(endpointId: str) -> CallToolResult:
        return await _invoke(current_service().provider_preflight, endpointId)

    return server


def _transport_security() -> TransportSecuritySettings:
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
        allowed_origins=[
            "http://127.0.0.1:*",
            "http://localhost:*",
            "http://[::1]:*",
        ],
    )


def build_app(settings: McpSettings, token: str):
    server = build_server(settings)
    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        max_request_body_size=settings.body_limit_bytes,
        transport_security=_transport_security(),
        host=settings.bind_host,
    )
    return BearerAuthApp(app, token, body_limit_bytes=settings.body_limit_bytes)


def run(settings: McpSettings) -> None:
    token = _read_token(settings.token_file)
    # Validate config/service construction before opening a listener.
    build_server(settings)
    app = build_app(settings, token)
    import uvicorn

    uvicorn.run(
        app,
        host=settings.bind_host,
        port=settings.port,
        log_level=settings.log_level.lower(),
        access_log=False,
    )


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG_FILE)
    p.add_argument("--token-file", type=Path, default=DEFAULT_TOKEN_FILE)
    p.add_argument("--bind", default=DEFAULT_BIND)
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--body-limit-bytes", type=int, default=DEFAULT_BODY_LIMIT)
    p.add_argument("--log-level", default="INFO")
    p.add_argument("--check", action="store_true")
    return p


def main() -> int:
    a = _parser().parse_args()
    settings = McpSettings(
        config_file=a.config.resolve(),
        token_file=a.token_file.resolve(),
        bind_host=a.bind,
        port=a.port,
        body_limit_bytes=a.body_limit_bytes,
        log_level=a.log_level.upper(),
    )
    _read_token(settings.token_file)
    server = build_server(settings)
    if a.check:
        tools = server._tool_manager.list_tools()
        value = {
            "schemaVersion": 1,
            "kind": "ordivon.agent-automation-mcp-check",
            "status": "ok",
            "endpoint": settings.endpoint,
            "configFile": str(settings.config_file),
            "tokenFile": str(settings.token_file),
            "toolNames": sorted(tool.name for tool in tools),
            "toolCount": len(tools),
        }
        print(json.dumps(value, sort_keys=True))
        return 0
    run(settings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
