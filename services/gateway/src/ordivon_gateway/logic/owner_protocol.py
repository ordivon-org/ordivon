from __future__ import annotations

from typing import Any, Literal, NamedTuple, Protocol

from .execution_refs import GatewayError


class SubmissionRead(NamedTuple):
    tool: Literal["capability.describe", "execution.resolve"]
    explicit_context: bool


class OwnerCallError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        owner_id: str | None = None,
        tool_name: str | None = None,
        error: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.owner_id = owner_id
        self.tool_name = tool_name
        self.error = dict(error) if error is not None else None
        # Populated only by the actual continuity adapter; never decoded from Owner payload.
        self.host_references: frozenset[tuple[str, str]] = frozenset()
        self.submission_read: SubmissionRead | None = None
        self.topic_resume_request: tuple[str, int, int] | None = None


class OwnerToolCaller(Protocol):
    """Minimal natural-Owner MCP port; transport lives in upstream.py."""

    async def call_tool(
        self, owner_id: str, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]: ...

    async def list_tools(self, owner_id: str) -> list[dict[str, Any]]: ...

    def is_configured(self, owner_id: str) -> bool: ...


class TransportConfiguration(NamedTuple):
    observed: bool | None
    error: str | None

    @property
    def configured(self) -> bool:
        return self.observed is True


def transport_configuration(caller: OwnerToolCaller, endpoint: str) -> TransportConfiguration:
    """A missing or malformed configuration observation is not positive evidence."""
    probe = getattr(caller, "is_configured", None)
    value = probe(endpoint) if callable(probe) else None
    if type(value) is not bool:
        return TransportConfiguration(None, "transport configuration is unobserved")
    if value:
        return TransportConfiguration(True, None)
    explain = getattr(caller, "configuration_error", None)
    error = explain(endpoint) if callable(explain) else None
    return TransportConfiguration(False, str(error) if error else None)


def _required_str(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise GatewayError(f"owner response omitted {key}")
    return value


def _required_bool(payload: dict[str, Any], key: str) -> bool:
    """Runtime is the physical state owner; reject non-JSON-boolean terminality."""
    value = payload.get(key)
    if type(value) is not bool:
        raise GatewayError(f"Runtime owner response requires boolean {key}")
    return value


def _owner_receipt_state(response: dict[str, Any]) -> str:
    """Project Runtime's Job status; validate distinct Attempt state independently.

    The Runtime producer explicitly calls status a compatibility summary:
    accepted/starting -> queued and running/stopping/recovering -> working.
    attemptState is the native Attempt lifecycle state, never a status alias.
    """
    for field in ("status", "attemptState"):
        if field in response:
            value = response[field]
            if not isinstance(value, str) or not value:
                raise GatewayError(f"Runtime owner response requires string {field}")
    return response.get("status", response.get("attemptState", "unknown"))


def _owner_optional_disposition(response: dict[str, Any], field: str) -> str | None:
    """One typed Owner wire rule for optional execution evidence."""
    if field not in (
        "deliveryDisposition",
        "executionDisposition",
        "attemptId",
        "attemptState",
        "terminationIntent",
        "executionReasonCode",
    ):
        raise ValueError("unsupported Runtime execution evidence field")
    value = response.get(field)
    if value is not None and (not isinstance(value, str) or not value):
        raise GatewayError(f"Runtime owner response requires string {field}")
    return value
