"""Public MCP presentation of Owner failures; no credential or policy authority.

Only qualified Host navigation, Runtime Artifact and submission error envelopes may
contribute bounded diagnostic fields to user-visible text. Other upstream
content remains opaque.
"""

from __future__ import annotations

from typing import Any

from mcp_types import CallToolResult, TextContent
from pydantic import TypeAdapter, ValidationError

from ..logic.host_reference_discovery import reference_hint
from ..logic.host_tool_contracts import HostMessageBytes
from ..logic.owner_protocol import OwnerCallError

_HOST_MESSAGE_BYTES = TypeAdapter(HostMessageBytes)


def _host_cursor_facts(exc: OwnerCallError) -> tuple[dict[str, Any], int, int] | None:
    if exc.owner_id not in {"host", "host.read"} or exc.tool_name != "topic.resume":
        return None
    error = exc.error
    if not isinstance(error, dict):
        return None
    if (
        error.get("kind") != "ordivon.host-domain-error"
        or type(error.get("schemaVersion")) is not int
        or error["schemaVersion"] != 1
        or error.get("code") != "CONFLICT"
        or error.get("reason") != "topic_resume_cursor_ahead"
        or error.get("resourceKind") != "topic"
        or error.get("retryable") is not False
    ):
        return None
    requested = error.get("requestedAfterSequence")
    observed = error.get("observedTopicHighSequence")
    if (
        type(requested) is not int
        or type(observed) is not int
        or not (0 <= observed < requested <= 2**63 - 1)
    ):
        return None
    return error, requested, observed


def _bound_host_cursor_action(
    exc: OwnerCallError, facts: tuple[dict[str, Any], int, int] | None
) -> dict[str, Any] | None:
    if facts is None or exc.topic_resume_request is None:
        return None
    error, requested, _ = facts
    topic, original_cursor, original_max_bytes = exc.topic_resume_request
    if (
        error.get("resourceRef") != topic
        or requested != original_cursor
        or error.get("evidenceBoundary") != "same-transaction-topic-message-horizon"
    ):
        return None
    action = error.get("nextAction")
    if (
        not isinstance(action, dict)
        or set(action) != {"action", "effect", "purpose", "advancesConsumption", "arguments"}
        or action["action"] != "topic.resume"
        or action["effect"] != "read"
        or action["purpose"] != "navigation_readback"
        or action["advancesConsumption"] is not False
    ):
        return None
    args = action["arguments"]
    if (
        not isinstance(args, dict)
        or set(args) != {"topicRef", "afterSequence", "limit", "maxBytes"}
        or args["topicRef"] != topic
        or type(args["limit"]) is not int
        or args["limit"] != 1
    ):
        return None
    cursor = args["afterSequence"]
    if (
        not isinstance(cursor, dict)
        or set(cursor) != {"topicRef", "afterSequence"}
        or cursor["topicRef"] != topic
        or type(cursor["afterSequence"]) is not int
        or cursor["afterSequence"] != 0
    ):
        return None
    try:
        if _HOST_MESSAGE_BYTES.validate_python(args["maxBytes"], strict=True) > original_max_bytes:
            return None
    except ValidationError:
        return None
    return action


def _host_cursor_recovery_text(
    facts: tuple[dict[str, Any], int, int] | None, action: dict[str, Any] | None
) -> str | None:
    """Render the structured read for new clients; legacy prose is never executable."""
    if facts is None:
        return None
    error, requested, observed = facts
    if action is not None:
        display = (
            "nextAction=topic.resume effect=read purpose=navigation_readback "
            "advancesConsumption=false boundCursor=0 limit=1"
        )
    elif "nextAction" not in error and error.get("suggestedAction") == (
        "reread-topic-horizon-and-check-cursor-domain"
    ):
        display = "suggestedAction=reread-topic-horizon-and-check-cursor-domain"
    else:
        return None
    return (
        "owner tool returned error: host/topic.resume; "
        "code=CONFLICT reason=topic_resume_cursor_ahead "
        f"requestedAfterSequence={requested} "
        f"observedTopicHighSequence={observed} "
        f"{display} retryable=false"
    )


def _runtime_artifact_recovery_text(exc: OwnerCallError) -> str | None:
    """Only project qualified Artifact reads; never interpret arbitrary error text."""
    if exc.owner_id != "runtime.linux" or exc.tool_name != "artifact.read":
        return None
    error = exc.error
    if not isinstance(error, dict) or (
        error.get("origin") != "runtime_core"
        or error.get("retryable") is not False
        or error.get("retryClass") != "never"
        or error.get("commitState") != "not_committed"
        or error.get("field") != "artifactId"
    ):
        return None
    code = error.get("code")
    if not isinstance(code, str):
        return None
    action = {
        "ARTIFACT_NOT_UTF8": "authorized-binary-owner-path",
        "ARTIFACT_NOT_FOUND": "reobserve-original-operation",
        "ARTIFACT_IDENTITY_CONFLICT": "stop-consumption",
    }.get(code)
    if action is None:
        return None
    return (
        "owner tool returned error: runtime.linux/artifact.read; "
        f"code={code} suggestedAction={action} retryable=false"
    )


def _runtime_admission_recovery_text(exc: OwnerCallError) -> str | None:
    """Expose the native temporary refusal, not authority to issue a new effect."""
    if (
        exc.owner_id not in {"runtime.linux", "runtime.windows", "runtime.harness"}
        or exc.tool_name != "workspace.exec"
    ):
        return None
    error = exc.error
    if not isinstance(error, dict) or (
        error.get("origin") != "runtime_core"
        or error.get("commitState") != "not_started"
        or error.get("retryClass") != "safe_same_request"
        or error.get("retryable") is not True
    ):
        return None
    code = error.get("code")
    if not isinstance(code, str) or code not in {
        "DEPLOYMENT_IN_PROGRESS",
        "REGISTRY_BUSY",
        "WORKSPACE_BUSY",
    }:
        return None
    delay = error.get("retryAfterMs")
    if "retryAfterMs" in error and (type(delay) is not int or not 0 <= delay <= 2**64 - 1):
        return None
    backoff = "" if delay is None else f" retryAfterMs={delay}"
    return (
        f"owner tool returned error: {exc.owner_id}/workspace.exec; "
        f"code={code} commitState=not_started retryClass=safe_same_request retryable=true"
        f"{backoff} suggestedAction=resolve-original-request-and-observe-blocker"
    )


def owner_error_result(exc: OwnerCallError) -> CallToolResult:
    """Preserve the wire envelope while emitting a qualified safe recovery summary."""
    error = (
        dict(exc.error)
        if exc.error is not None
        else {
            "code": "OWNER_CALL_FAILED",
            "message": str(exc),
            "origin": "gateway_adapter",
        }
    )
    hint = reference_hint(exc)
    if exc.owner_id in ("host", "host.read"):
        error.pop("discovery", None)
        if hint is not None and hint.tool is not None:
            error["discovery"] = hint.discovery()
        if error.get("code") == "NOT_FOUND":
            if hint is None:
                error.pop("suggestedAction", None)
            error.pop("nextAction", None)
    facts = _host_cursor_facts(exc)
    next_action = _bound_host_cursor_action(exc, facts)
    if exc.tool_name == "topic.resume":
        error.pop("nextAction", None)
    if next_action is not None:
        error["nextAction"] = next_action
    structured: dict[str, Any] = {"error": error}
    if exc.owner_id is not None:
        structured["gatewayOwnerId"] = exc.owner_id
    if exc.tool_name is not None:
        structured["gatewayOwnerTool"] = exc.tool_name
    submission_text = None
    if read := exc.submission_read:
        inputs = ["capability"]
        if read.tool == "execution.resolve":
            inputs.append("requestId")
        source = "explicit" if read.explicit_context else "route_default"
        structured["gatewayRecovery"] = {
            "tool": read.tool,
            "effect": "read",
            "contextSource": source,
            "originalInputs": inputs,
        }
        submission_text = (
            f"execution.submit code={error['code']} contextSource={source} retryClass=never "
            f"nextAction={read.tool} effect=read originalInputs={','.join(inputs)}"
        )
    message = (
        submission_text
        or (hint.display() if hint else None)
        or _host_cursor_recovery_text(facts, next_action)
        or _runtime_artifact_recovery_text(exc)
        or _runtime_admission_recovery_text(exc)
        or str(exc)
    )
    return CallToolResult(
        content=[TextContent(type="text", text=message)],
        structuredContent=structured,
        isError=True,
    )


# Previously imported from the Security façade; transport remains the owner.
_owner_error_result = owner_error_result
