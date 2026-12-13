from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, cast, get_args, runtime_checkable

from anc_canonical import JsonValue


@runtime_checkable
class HarnessRuntimeClient(Protocol):
    def call_tool(
        self,
        name: str,
        arguments: dict[str, JsonValue],
    ) -> dict[str, JsonValue]: ...


class HarnessRuntimeClientError(RuntimeError):
    """Transport or protocol failure with unknown physical Runtime outcome."""


RuntimeCommitState = Literal["not_started", "not_committed", "committed", "unknown"]
RuntimeRetryClass = Literal[
    "never", "safe_same_request", "reconcile_first", "observe_then_reassess", "wait_then_retry",
]


@dataclass(frozen=True, slots=True)
class HarnessRuntimeErrorDetail:
    code: str
    message: str
    commit_state: RuntimeCommitState
    retryable: bool = False
    field: str | None = None
    retry_class: RuntimeRetryClass | None = None
    retry_after_ms: int | None = None

    def __post_init__(self) -> None:
        if not self.code or self.code != self.code.strip():
            raise ValueError("Runtime error code must be non-empty and trimmed")
        if not self.message or self.message != self.message.strip():
            raise ValueError("Runtime error message must be non-empty and trimmed")
        if self.commit_state not in get_args(RuntimeCommitState):
            raise ValueError("Runtime commit state is unsupported")
        if type(self.retryable) is not bool:
            raise ValueError("Runtime retryable must be boolean")
        if self.field is not None and (not self.field or self.field != self.field.strip()):
            raise ValueError("Runtime error field must be trimmed")
        if self.retry_class is not None and self.retry_class not in get_args(RuntimeRetryClass):
            raise ValueError("Runtime retry class is unsupported")
        if self.retry_after_ms is not None and (
            type(self.retry_after_ms) is not int or not 0 <= self.retry_after_ms < 2**64
        ):
            raise ValueError("Runtime retry backoff must be a u64")

    @classmethod
    def from_owner_wire(cls, error: object) -> HarnessRuntimeErrorDetail | None:
        if not isinstance(error, dict) or error.get("origin") != "runtime_core":
            return None
        code, message = error.get("code"), error.get("message")
        commit, retry = error.get("commitState"), error.get("retryClass")
        retryable = error.get("retryable")
        field, backoff = error.get("field"), error.get("retryAfterMs")
        if (
            not isinstance(code, str)
            or not isinstance(message, str)
            or commit not in get_args(RuntimeCommitState)
            or retry not in get_args(RuntimeRetryClass)
            or type(retryable) is not bool
            or ("field" in error and not isinstance(field, str))
            or ("retryAfterMs" in error and type(backoff) is not int)
        ):
            return None
        try:
            return cls(
                code=code,
                message=message.strip(),
                commit_state=cast(RuntimeCommitState, commit),
                retryable=retryable,
                field=field,
                retry_class=cast(RuntimeRetryClass, retry),
                retry_after_ms=backoff,
            )
        except ValueError:
            return None

    def to_dict(self) -> dict[str, JsonValue]:
        value: dict[str, JsonValue] = {
            "code": self.code,
            "message": self.message,
            "commitState": self.commit_state,
            "retryable": self.retryable,
            "field": self.field,
        }
        if self.retry_class is not None:
            value["retryClass"] = self.retry_class
        if self.retry_after_ms is not None:
            value["retryAfterMs"] = self.retry_after_ms
        return value


class HarnessRuntimeToolRejected(HarnessRuntimeClientError):
    def __init__(
        self,
        operation: str,
        detail: HarnessRuntimeErrorDetail,
    ) -> None:
        super().__init__(f"{operation} rejected [{detail.code}]: {detail.message}")
        self.operation = operation
        self.detail = detail


class HarnessWorkspaceAdmissionUnavailable(HarnessRuntimeClientError):
    """Workspace-bound Run has no current Runtime-owned HELD/issuer qualification.

    This is an infrastructure/authority uncertainty, never a model-correctable
    Tool argument error. Caller must not invoke Provider or new physical Effect.
    """


@runtime_checkable
class WorkspaceBoundEffectAdmission(Protocol):
    """Trusted issuer-backed consumer of the Runtime PG Workspace Claim.

    A caller-supplied RunRef or a local Boolean cannot authenticate HELD.
    Implementations MUST use the original claim key and the Runtime Owner
    qualified reserve/get and current-issuer evidence. Any missing/UNKNOWN,
    revoked, or identity-mismatched evidence raises the exception above.
    No long PostgreSQL transaction may span an Agent model Turn.

    This is a Port contract, not a new Store or a claim that Runtime has
    deployed the required native issuer/claim endpoint.
    """

    def require_turn_ready(
        self,
        *,
        run_ref: str,
        workspace_id: str,
        tool_grant_digest: str,
        turn_id: str | None = None,
    ) -> None: ...

    def require_effect_ready(
        self,
        *,
        run_ref: str,
        workspace_id: str,
        tool_grant_digest: str,
        runtime_operation: str,
        client_request_id: str,
    ) -> None: ...
