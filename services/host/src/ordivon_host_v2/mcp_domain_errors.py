from __future__ import annotations

import json
from functools import wraps
from typing import Literal, TypedDict

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent
from psycopg.errors import CheckViolation, SequenceGeneratorLimitExceeded
from psycopg_pool import PoolTimeout, TooManyRequests
from pydantic import ValidationError

from .collection_pagination import MIN_MESSAGE_COLLECTION_MAX_BYTES
from .errors import (
    ActorRefNotFound,
    ConflictError,
    InvalidArgumentError,
    WorkNotFound,
    WorkRevisionUnavailable,
    WorkSnapshotPreconditionFailed,
)
from .social_errors import MessageNotFound, SpaceNotFound, TopicNotFound, TopicResumeCursorAhead
from .wire_common import AttentionContinuation, HostMessageCollectionBytes, TopicContinuation


class _CursorMismatch(InvalidArgumentError):
    pass


def bound_sequence(
    cursor: int | AttentionContinuation | TopicContinuation,
    key: Literal["actorRef", "topicRef"],
    ref: str,
) -> int:
    if not isinstance(cursor, dict):
        return cursor
    if cursor.get(key) != ref:
        raise _CursorMismatch(key)
    return cursor["afterSequence"]


class _ReferenceDiscovery(TypedDict, closed=True):
    tool: Literal["space.list", "topic.list", "message.search"]
    effect: Literal["read"]
    requiredInputs: list[Literal["spaceRef", "query"]]


def _reference_discovery(
    error: SpaceNotFound | TopicNotFound | MessageNotFound,
) -> tuple[Literal["space", "topic", "message"], _ReferenceDiscovery]:
    if isinstance(error, SpaceNotFound):
        return "space", {"tool": "space.list", "effect": "read", "requiredInputs": []}
    if isinstance(error, TopicNotFound):
        return "topic", {"tool": "topic.list", "effect": "read", "requiredInputs": ["spaceRef"]}
    return "message", {"tool": "message.search", "effect": "read", "requiredInputs": ["query"]}


class _TopicResumeReadArguments(TypedDict, closed=True):
    topicRef: str
    afterSequence: TopicContinuation
    limit: Literal[1]
    maxBytes: HostMessageCollectionBytes


class _TopicResumeReadAction(TypedDict, closed=True):
    action: Literal["topic.resume"]
    effect: Literal["read"]
    purpose: Literal["navigation_readback"]
    advancesConsumption: Literal[False]
    arguments: _TopicResumeReadArguments


def _topic_resume_restart(topic_ref: str) -> _TopicResumeReadAction:
    return {
        "action": "topic.resume",
        "effect": "read",
        "purpose": "navigation_readback",
        "advancesConsumption": False,
        "arguments": {
            "topicRef": topic_ref,
            "afterSequence": {"topicRef": topic_ref, "afterSequence": 0},
            "limit": 1,
            "maxBytes": MIN_MESSAGE_COLLECTION_MAX_BYTES,
        },
    }


def _domain_error_payload(exc: Exception) -> dict[str, object]:
    payload: dict[str, object] = {
        "schemaVersion": 1,
        "kind": "ordivon.host-domain-error",
        "retryable": False,
    }
    if isinstance(exc, WorkNotFound):
        payload.update(
            code="NOT_FOUND",
            resourceKind="work",
            resourceRef=str(exc),
            suggestedAction="discover-before-create",
        )
    elif isinstance(exc, ActorRefNotFound):
        payload.update(
            code="NOT_FOUND",
            resourceKind="actor",
            resourceRef=str(exc),
            suggestedAction="verify-actor-reference",
        )
    elif isinstance(exc, (SpaceNotFound, TopicNotFound, MessageNotFound)):
        kind, discovery = _reference_discovery(exc)
        payload.update(
            code="NOT_FOUND",
            resourceKind=kind,
            resourceRef=str(exc),
            suggestedAction="discover-reference",
            discovery=discovery,
        )
    elif isinstance(exc, WorkSnapshotPreconditionFailed):
        action = {
            "expected_revision_ahead": "wait-for-work-revision-and-revalidate",
            "expected_revision_stale": "reread-current-work-and-reconcile",
            "work_terminal": "stop-new-work-snapshot-commits",
        }[exc.reason]
        payload.update(
            code="CONFLICT",
            detail=str(exc),
            operation="work.snapshot.commit",
            reason=exc.reason,
            resourceKind="work",
            resourceRef=exc.work_ref,
            expectedRevision=exc.expected_revision,
            observedCurrentRevision=exc.current_revision,
            observedWorkState=exc.work_state,
            requestDigest=exc.request_digest,
            evidenceBoundary="same-transaction-host-work-precondition",
            suggestedAction=action,
        )
    elif isinstance(exc, WorkRevisionUnavailable):
        # CONFLICT and its original detail text remain compatible. Reason,
        # exact observed Work revision and differentiated recovery action
        # come from one PG transaction, not guessed history or foreign effects.
        action = {
            "revision_ahead_of_current": "reread-current-work-before-waiting-for-revision",
            "historical_snapshot_absent": "inspect-retention-and-archive-before-recovery",
            "current_snapshot_missing": "stop-current-work-consumption-and-check-host-integrity",
        }[exc.reason]
        payload.update(
            code="CONFLICT",
            detail=str(exc),
            reason=exc.reason,
            resourceKind="work",
            resourceRef=exc.work_ref,
            requestedRevision=exc.requested_revision,
            observedCurrentRevision=exc.current_revision,
            evidenceBoundary="same-transaction-host-work-and-snapshot-read",
            suggestedAction=action,
        )
    elif isinstance(exc, TopicResumeCursorAhead):
        # Keep the established CONFLICT family. Unlike a successful empty
        # Topic page, this observation disproves the supplied cursor's
        # membership in this Topic's present committed horizon.
        payload.update(
            code="CONFLICT",
            detail=str(exc),
            reason="topic_resume_cursor_ahead",
            resourceKind="topic",
            resourceRef=exc.topic_ref,
            requestedAfterSequence=exc.after_sequence,
            observedTopicHighSequence=exc.topic_high,
            evidenceBoundary="same-transaction-topic-message-horizon",
            nextAction=_topic_resume_restart(exc.topic_ref),
            # Plain display only, for already-installed clients.
            suggestedAction="reread-topic-horizon-and-check-cursor-domain",
        )
    elif isinstance(exc, ConflictError):
        payload.update(
            code="CONFLICT",
            detail=str(exc),
            suggestedAction="reread-current-state-and-reconcile",
        )
    elif isinstance(exc, PoolTimeout):
        # Psycopg raises before a pooled connection is checked out. An Agent
        # can retry after bounded backoff without claiming an effect committed
        # or leaking the internal pool/DSN details.
        payload.update(
            code="DEADLINE_EXCEEDED",
            retryable=True,
            suggestedAction="retry-with-bounded-backoff",
        )
    elif isinstance(exc, TooManyRequests):
        payload.update(
            code="RESOURCE_EXHAUSTED",
            retryable=True,
            suggestedAction="retry-with-bounded-backoff",
        )
    elif isinstance(exc, ValidationError):
        payload.update(
            code="INVALID_ARGUMENT",
            issues=exc.errors(include_url=False, include_input=False),
            suggestedAction="correct-request",
        )
    elif isinstance(exc, InvalidArgumentError):
        payload.update(
            code="INVALID_ARGUMENT",
            detail=str(exc),
            suggestedAction="correct-request",
        )
    else:  # pragma: no cover - caller catches only the explicit domain set below.
        raise TypeError(f"unsupported domain error type: {type(exc).__name__}")
    return payload


def _project_domain_errors(func):
    """Map expected Host-domain rejection to MCP ToolError without hiding crashes."""

    @wraps(func)
    def wrapped(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except _CursorMismatch as exc:
            error = {
                "schemaVersion": 1, "kind": "ordivon.host-domain-error",
                "code": "INVALID_ARGUMENT", "reason": "cursor_scope_mismatch",
                "field": str(exc), "retryable": False,
            }
            return CallToolResult(
                is_error=True,
                structured_content={"error": error},
                content=[TextContent(type="text", text=json.dumps(error, sort_keys=True))],
            )
        except TopicResumeCursorAhead as exc:
            error = _domain_error_payload(exc)
            legacy = json.dumps(error, sort_keys=True, separators=(",", ":"))
            return CallToolResult(
                is_error=True,
                structured_content={"error": error},
                content=[
                    TextContent(type="text", text=f"Error executing tool topic.resume: {legacy}")
                ],
            )
        except (CheckViolation, SequenceGeneratorLimitExceeded) as exc:
            # Do not turn unrelated SQL constraint failures into capacity errors.
            if isinstance(exc, CheckViolation) and (
                exc.diag.table_name != "swf_change_clock"
                or exc.diag.constraint_name != "swf_exact_change_clock"
            ):
                raise
            payload = {
                "schemaVersion": 1,
                "kind": "ordivon.host-domain-error",
                "code": "RESOURCE_EXHAUSTED",
                "retryable": False,
                "reason": "generated_coordinate_exhausted",
                "suggestedAction": "migrate-coordinate-wire-version",
            }
            raise ToolError(json.dumps(payload, sort_keys=True, separators=(",", ":"))) from None
        except (
            WorkNotFound,
            ActorRefNotFound,
            SpaceNotFound,
            TopicNotFound,
            MessageNotFound,
            ConflictError,
            PoolTimeout,
            TooManyRequests,
            ValidationError,
            InvalidArgumentError,
        ) as exc:
            raise ToolError(
                json.dumps(_domain_error_payload(exc), sort_keys=True, separators=(",", ":"))
            ) from None

    return wrapped
