from __future__ import annotations

import re
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypedDict, cast, get_args

LossMode = Literal["stop", "lookup"]
Tool = Literal["workspace.exec", "job.list", "job.get"]
Reason = Literal[
    "response_lost",
    "rejected",
    "invalid",
    "unavailable",
    "missing",
    "ambiguous",
    "conflict",
    "request_only",
    "unsettled",
    "truncated",
    "budget",
]


ErrorOrigin = Literal["mcp_adapter", "runtime_core", "workspace_executor"]
CommitState = Literal["not_started", "not_committed", "committed", "unknown"]
RetryClass = Literal[
    "never", "safe_same_request", "reconcile_first", "observe_then_reassess", "wait_then_retry"
]


class OwnerRecovery(TypedDict, total=False):
    kind: Literal["observed", "incomplete", "conflicting", "invalid"]
    origin: ErrorOrigin
    commitState: CommitState
    retryClass: RetryClass
    retryable: bool
    retryAfterMs: int
    operationBound: bool
    missing: list[str]
    invalid: list[str]


def _owner_recovery(native: dict[str, Any]) -> OwnerRecovery:
    result: dict[str, Any] = {"kind": "observed"}
    invalid = []
    missing = []
    for key, allowed in (
        ("commitState", get_args(CommitState)),
        ("origin", get_args(ErrorOrigin)),
        ("retryClass", get_args(RetryClass)),
        ("retryable", (True, False)),
    ):
        if key not in native:
            missing.append(key)
        elif type(native[key]) is not type(allowed[0]) or native[key] not in allowed:
            invalid.append(key)
        else:
            result[key] = native[key]
    if native.get("operationId") is not None:
        result["operationBound"] = True
    delay = native.get("retryAfterMs")
    if delay is not None:
        if type(delay) is int and 0 <= delay < 2**64:
            result["retryAfterMs"] = delay
        else:
            invalid.append("retryAfterMs")
    if missing:
        result["kind"] = "incomplete"
        result["missing"] = missing
    if invalid:
        result["kind"] = "invalid"
        result["invalid"] = invalid
    elif (
        result.get("operationBound") or result.get("commitState") in ("committed", "unknown")
    ) and result.get("retryClass") in ("safe_same_request", "wait_then_retry"):
        result["kind"] = "conflicting"
    return cast(OwnerRecovery, result)


class RuntimeClient(Protocol):
    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


def identity(value: object) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def digest(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"sha256:[0-9a-f]{64}", value))


@dataclass(frozen=True, slots=True)
class RequestRef:
    workspace_id: str
    client_request_id: str

    def __post_init__(self) -> None:
        if not identity(self.workspace_id) or not identity(self.client_request_id):
            raise ValueError("invalid request binding")

    def as_dict(self) -> dict[str, str]:
        return {"workspaceId": self.workspace_id, "clientRequestId": self.client_request_id}


@dataclass(frozen=True, slots=True)
class SubmissionRef:
    request: RequestRef
    job_id: str
    operation_digest: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.request, RequestRef)
            or not identity(self.job_id)
            or not digest(self.operation_digest)
        ):
            raise ValueError("invalid submission")

    def as_dict(self) -> dict[str, str]:
        return {
            **self.request.as_dict(),
            "jobId": self.job_id,
            "operationDigest": self.operation_digest,
        }

    @classmethod
    def parse(cls, raw: object) -> SubmissionRef:
        if not isinstance(raw, dict) or set(raw) != {
            "workspaceId",
            "clientRequestId",
            "jobId",
            "operationDigest",
        }:
            raise ValueError("invalid submission fields")
        return cls(
            RequestRef(raw["workspaceId"], raw["clientRequestId"]),
            raw["jobId"],
            raw["operationDigest"],
        )


@dataclass(frozen=True, slots=True)
class BoundOutput:
    submission: SubmissionRef
    attempt_id: str
    artifact_id: str
    expected_digest: str
    size: int
    outcome: Literal["succeeded", "failed"]
    created_at_ms: int
    source_revision: str | None
    exit_code: int
    workspace_source_digest: str | None


class ReattachmentError(RuntimeError):
    def __init__(
        self,
        tool: Tool,
        reason: Reason,
        field: str,
        *,
        code: str | None = None,
        candidate: str | None = None,
    ) -> None:
        super().__init__(tool, reason, field)
        self.tool, self.reason, self.field = tool, reason, field
        self.code = code
        self.recovery: OwnerRecovery | None = None
        self.candidate = candidate
        self.request: RequestRef | None = None
        self.submission: SubmissionRef | None = None
        self.inspection: dict[str, Any] | None = None
        self.owner = "ordivon-runtime"
        self.operation = "resume.stdout"

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "schemaVersion": 1,
            "kind": "ordivon.harness.reattachment-blocked",
            "owner": self.owner,
            "operation": self.operation,
            "tool": self.tool,
            "reason": self.reason,
            "field": self.field,
            "submissionReplayed": False,
            "semanticCompletionEvaluated": False,
            "nextChecks": [],
            "missing": [self.field] if self.reason in ("missing", "request_only") else [],
        }
        if self.request is not None:
            result["request"] = self.request.as_dict()
            if self.reason in ("missing", "unsettled", "response_lost") and self.field in (
                "jobs",
                "delivery",
                "response",
            ):
                result["nextChecks"] = [
                    {
                        "tool": "job.list",
                        "effect": "read",
                        "arguments": {**self.request.as_dict(), "limit": 2},
                    }
                ]
        if self.submission is not None:
            result["submission"] = self.submission.as_dict()
            result["nextChecks"] = []
            if self.reason in ("unsettled", "response_lost") and self.inspection is not None:
                result["nextChecks"] = [
                    {"tool": "job.get", "effect": "read", "arguments": self.inspection}
                ]
        if self.candidate is not None:
            result["candidateJobId"] = self.candidate
        if self.recovery:
            result["ownerRecovery"] = self.recovery
        if self.code:
            result["ownerCode"] = self.code
        return result


def _reject(tool: Tool, error: object, *, complete: bool = True) -> ReattachmentError:
    code = error.get("code") if isinstance(error, dict) else None
    if not isinstance(code, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,95}", code):
        return ReattachmentError(tool, "invalid", "error")
    rejected = ReattachmentError(tool, "rejected", "error", code=code)
    if complete and isinstance(error, dict):
        rejected.recovery = _owner_recovery(error)
    return rejected


def response_lost(exc: Exception) -> bool:
    if isinstance(exc, HTTPError) or hasattr(exc, "tool_name") or hasattr(exc, "error"):
        return False
    transport = exc.reason if isinstance(exc, URLError) else exc
    return isinstance(
        transport,
        (
            TimeoutError,
            ConnectionResetError,
            BrokenPipeError,
            IncompleteRead,
            ConnectionAbortedError,
        ),
    )


def _call(client: RuntimeClient, tool: Tool, args: dict[str, Any]) -> dict[str, Any]:
    try:
        reply = client.call_tool(tool, args)
    except (OSError, IncompleteRead, RuntimeError) as exc:
        if hasattr(exc, "tool_name") or hasattr(exc, "error"):
            if getattr(exc, "tool_name", None) != tool:
                raise ReattachmentError(tool, "conflict", "tool") from None
            raise _reject(
                tool,
                getattr(exc, "error", None),
                complete=getattr(exc, "error_envelope_complete", False) is True,
            ) from None
        if response_lost(exc):
            raise ReattachmentError(tool, "response_lost", "response") from None
        raise ReattachmentError(tool, "unavailable", "response") from None
    if not isinstance(reply, dict) or ("error" in reply and len(reply) != 1):
        raise ReattachmentError(tool, "invalid", "response")
    if "error" in reply:
        raise _reject(tool, reply["error"])
    return reply


def _match(tool: Tool, record: object, expected: dict[str, Any]) -> None:
    if not isinstance(record, dict):
        raise ReattachmentError(tool, "invalid", "record")
    for key, value in expected.items():
        if key not in record:
            raise ReattachmentError(tool, "missing", key)
        if type(record[key]) is not type(value) or record[key] != value:
            raise ReattachmentError(tool, "conflict", key)


def _candidate(client: RuntimeClient, ref: RequestRef) -> str:
    listing = _call(client, "job.list", {**ref.as_dict(), "limit": 2})
    rows = listing.get("jobs")
    if not isinstance(rows, list) or "nextCursor" not in listing:
        raise ReattachmentError("job.list", "invalid", "page")
    if len(rows) > 1 or listing["nextCursor"] is not None:
        raise ReattachmentError("job.list", "ambiguous", "jobs")
    if not rows:
        raise ReattachmentError("job.list", "missing", "jobs")
    row = rows[0]
    _match("job.list", row, ref.as_dict())
    if not identity(row.get("jobId")) or not digest(row.get("operationDigest")):
        raise ReattachmentError("job.list", "invalid", "binding")
    if type(row.get("createdAtMs")) is not int or row["createdAtMs"] < 0:
        raise ReattachmentError("job.list", "invalid", "createdAtMs")
    if row.get("sourceRevision") is not None and not identity(row["sourceRevision"]):
        raise ReattachmentError("job.list", "invalid", "sourceRevision")
    return row["jobId"]


def submit_once(
    client: RuntimeClient,
    args: dict[str, Any],
    *,
    owner: str,
    operation: str,
    on_response_loss: LossMode = "lookup",
) -> dict[str, Any]:
    if on_response_loss not in get_args(LossMode):
        raise ValueError("invalid response loss mode")
    ref = RequestRef(args["execution"]["workspaceId"], args["clientRequestId"])
    try:
        try:
            reply = _call(client, "workspace.exec", args)
        except ReattachmentError as error:
            if on_response_loss != "lookup" or error.reason != "response_lost":
                raise
            candidate = _candidate(client, ref)
            raise ReattachmentError(
                "job.list", "request_only", "originalSubmission", candidate=candidate
            ) from None
        _match("workspace.exec", reply, {k: v for k, v in ref.as_dict().items() if k in reply})
        if "operationDigest" in reply and (
            not digest(reply["operationDigest"]) or not identity(reply.get("jobId"))
        ):
            raise ReattachmentError("workspace.exec", "invalid", "binding")
        return reply
    except ReattachmentError as blocked:
        blocked.request, blocked.owner, blocked.operation = ref, owner, operation
        raise


def original(workspace: str, request: str, reply: dict[str, Any]) -> SubmissionRef | None:
    if "operationDigest" not in reply:
        return None
    return SubmissionRef(RequestRef(workspace, request), reply["jobId"], reply["operationDigest"])


def inspect_stdout(
    client: RuntimeClient,
    prior: SubmissionRef,
    page_bytes: int,
    byte_limit: int,
) -> BoundOutput:
    if not isinstance(prior, SubmissionRef):
        raise ValueError("original submission required")
    if type(page_bytes) is not int or not 4 <= page_bytes <= 4 * 1024 * 1024:
        raise ValueError("invalid artifactRead.maxBytes")
    if type(byte_limit) is not int or byte_limit < 1:
        raise ValueError("invalid artifact byte limit")
    args = {
        "jobId": prior.job_id,
        "eventLimit": 1,
        "artifactRead": {"kind": "stdout", "maxBytes": page_bytes},
    }
    try:
        inspection = _call(client, "job.get", args)
        return _bind(prior, inspection, page_bytes, byte_limit)
    except ReattachmentError as blocked:
        blocked.request = prior.request
        blocked.submission = prior
        blocked.inspection = args
        raise


def _bind(
    prior: SubmissionRef,
    inspection: dict[str, Any],
    page_bytes: int,
    byte_limit: int,
) -> BoundOutput:
    _match("job.get", inspection, {"schemaVersion": 2})
    job = inspection.get("job")
    _match(
        "job.get",
        job,
        {**prior.as_dict(), "desiredState": "run", "semanticCompletionEvaluated": False},
    )
    created = job.get("createdAtMs")
    revision = job.get("sourceRevision")
    source_digest = job.get("workspaceSourceDigest")
    if source_digest is not None and not digest(source_digest):
        raise ReattachmentError("job.get", "invalid", "workspaceSourceDigest")
    if type(created) is not int or created < 0:
        raise ReattachmentError("job.get", "invalid", "createdAtMs")
    if revision is not None and not identity(revision):
        raise ReattachmentError("job.get", "invalid", "sourceRevision")
    if type(job.get("mechanicallyConverged")) is not bool:
        raise ReattachmentError("job.get", "invalid", "mechanicallyConverged")
    if not job["mechanicallyConverged"] or job.get("resolution") is None:
        raise ReattachmentError("job.get", "unsettled", "delivery")
    outcome = job["resolution"]
    if outcome not in ("succeeded", "failed"):
        raise ReattachmentError("job.get", "unavailable", "resolution")
    # PG v2 always projects the qualified attempt. The flag concerns other attempts.
    if type(inspection.get("attemptsTruncated")) is not bool:
        raise ReattachmentError("job.get", "invalid", "attemptsTruncated")
    attempts = inspection.get("attempts")
    if not isinstance(attempts, list):
        raise ReattachmentError("job.get", "invalid", "attempts")
    if len(attempts) != 1:
        raise ReattachmentError("job.get", "ambiguous" if attempts else "missing", "attempts")
    current = attempts[0]
    _match("job.get", current, {"state": outcome, "reservationState": "released"})
    # PgSettlement.result_available() is exactly delivery() == Committed.
    if current.get("resultAvailable") is not True:
        raise ReattachmentError(
            "job.get",
            "unavailable" if current.get("resultAvailable") is False else "invalid",
            "resultAvailable",
        )
    attempt = current.get("attemptId")
    if not identity(attempt):
        raise ReattachmentError("job.get", "invalid", "attemptId")
    exit_code = current.get("exitCode")
    if type(exit_code) is not int or (exit_code == 0) != (outcome == "succeeded"):
        raise ReattachmentError("job.get", "conflict", "exitCode")
    inventory = inspection.get("artifacts")
    if not isinstance(inventory, dict) or not isinstance(inventory.get("byKind"), dict):
        raise ReattachmentError("job.get", "invalid", "artifacts")
    count, selected_count = inventory.get("count"), current.get("artifactCount")
    if (
        type(count) is not int
        or type(selected_count) is not int
        or not 1 <= selected_count <= count
    ):
        raise ReattachmentError("job.get", "invalid", "artifactCount")
    if not inspection["attemptsTruncated"] and selected_count != count:
        raise ReattachmentError("job.get", "conflict", "artifactCount")
    proposal = inspection.get("artifactRead")
    if not isinstance(proposal, dict):
        raise ReattachmentError("job.get", "missing", "artifactRead")
    kind = proposal.get("kind")
    if kind in ("pending", "missing", "ambiguous"):
        raise ReattachmentError(
            "job.get", "unsettled" if kind == "pending" else kind, "artifactRead"
        )
    _match("job.get", proposal, {"kind": "proposed", "name": "artifact.read", "attemptId": attempt})
    groups = inventory["byKind"]
    if any(type(n) is not int or n < 1 for n in groups.values()):
        raise ReattachmentError("job.get", "invalid", "byKind")
    if sum(groups.values()) != count:
        raise ReattachmentError("job.get", "conflict", "byKind")
    # proposed means one current stdout. Every additional stdout must fit in history.
    if not 1 <= groups.get("stdout", 0) <= 1 + count - selected_count:
        raise ReattachmentError("job.get", "conflict", "stdout")
    if proposal.get("truncated") is not False:
        raise ReattachmentError("job.get", "truncated", "truncated")
    size = proposal.get("retainedBytes")
    if type(size) is not int or size < 1 or size > byte_limit:
        raise ReattachmentError("job.get", "budget", "retainedBytes")
    args = proposal.get("arguments")
    expected = {"schemaVersion": 1, "jobId": prior.job_id, "offset": 0, "maxBytes": page_bytes}
    _match("job.get", args, expected)
    if (
        set(args) != set(expected) | {"artifactId", "expectedDigest"}
        or not identity(args["artifactId"])
        or not digest(args["expectedDigest"])
    ):
        raise ReattachmentError("job.get", "invalid", "arguments")
    return BoundOutput(
        prior,
        attempt,
        args["artifactId"],
        args["expectedDigest"],
        size,
        outcome,
        created,
        revision,
        exit_code,
        source_digest,
    )
