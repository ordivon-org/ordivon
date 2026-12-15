"""Runtime submission outcomes. Only an explicit pre-admission fence permits replay."""

from __future__ import annotations

from typing import NamedTuple

from .owner_protocol import OwnerCallError, SubmissionRead
from .routing import CapabilityRoute

MAX_FENCE_RETRIES = 3


class SameRequestRetry(NamedTuple):
    delay_ms: int


def submission_outcome(
    route: CapabilityRoute, failure: OwnerCallError, *, explicit_context: bool
) -> SameRequestRetry | SubmissionRead | None:
    """A same-request delay in ms, a caller-directed read, or a terminal error."""
    error = failure.error
    if (
        route.owner_tool != "workspace.exec"
        or route.owner_id not in {"runtime.linux", "runtime.harness"}
        or failure.owner_id != route.owner_id
        or failure.tool_name != route.owner_tool
        or not isinstance(error, dict)
        or error.get("origin") != "runtime_core"
    ):
        return None

    delay = error.get("retryAfterMs")
    code = error.get("code")
    if (
        code == "DEPLOYMENT_IN_PROGRESS"
        and error.get("commitState") == "not_started"
        and error.get("retryClass") == "safe_same_request"
        and error.get("retryable") is True
        and type(delay) is int
        and 1 <= delay <= 1000
    ):
        return SameRequestRetry(delay)

    if (
        route.capability != "execution.linux"
        or route.owner_id != "runtime.linux"
        or error.get("commitState") != "not_committed"
        or error.get("retryClass") != "never"
        or error.get("retryable") is not False
    ):
        return None
    if code == "AUTHORIZATION_DENIED" and error.get("field") == "execution.executionProfile":
        return SubmissionRead("capability.describe", explicit_context)
    if code == "IDEMPOTENCY_CONFLICT" and "field" not in error:
        return SubmissionRead("execution.resolve", explicit_context)
    return None
