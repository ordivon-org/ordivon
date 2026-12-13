from __future__ import annotations

import re
from http.client import IncompleteRead
from urllib.error import URLError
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
        transport = exc.reason if isinstance(exc, URLError) else exc
        if isinstance(
            transport,
            (
                TimeoutError,
                ConnectionResetError,
                BrokenPipeError,
                IncompleteRead,
                ConnectionAbortedError,
            ),
        ):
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


def _lookup(
    client: RuntimeClient,
    ref: RequestRef,
    prior: SubmissionRef | None,
    page_bytes: int = 0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    listing = _call(client, "job.list", {**ref.as_dict(), "limit": 2})
    rows = listing.get("jobs")
    if not isinstance(rows, list) or "nextCursor" not in listing:
        raise ReattachmentError("job.list", "invalid", "page")
    if len(rows) > 1 or listing["nextCursor"] is not None:
        raise ReattachmentError("job.list", "ambiguous", "jobs")
    if not rows:
        raise ReattachmentError("job.list", "missing", "jobs")
    row = rows[0]
    _match("job.list", row, prior.as_dict() if prior else ref.as_dict())
    if not identity(row.get("jobId")) or not digest(row.get("operationDigest")):
        raise ReattachmentError("job.list", "invalid", "binding")
    if type(row.get("createdAtMs")) is not int or row["createdAtMs"] < 0:
        raise ReattachmentError("job.list", "invalid", "createdAtMs")
    if row.get("sourceRevision") is not None and not identity(row["sourceRevision"]):
        raise ReattachmentError("job.list", "invalid", "sourceRevision")
    args = {"jobId": row["jobId"], "eventLimit": 1}
    if prior:
        if not (
            row.get("executionTerminal") is True
            and row.get("resultAvailable") is True
            and row.get("deliveryDisposition") == "committed"
            and row.get("recoveryRequired") is False
        ):
            raise ReattachmentError("job.list", "unsettled", "delivery")
        args["artifactRead"] = {"kind": "stdout", "maxBytes": page_bytes}
    inspection = _call(client, "job.get", args)
    common = {
        **ref.as_dict(),
        "jobId": row["jobId"],
        "operationDigest": row["operationDigest"],
        "createdAtMs": row["createdAtMs"],
    }
    if "sourceRevision" in row:
        common["sourceRevision"] = row["sourceRevision"]
    elif isinstance(inspection.get("job"), dict) and "sourceRevision" in inspection["job"]:
        raise ReattachmentError("job.list", "missing", "sourceRevision")
    _match("job.get", inspection.get("job"), common)
    return row, inspection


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
            row, _ = _lookup(client, ref, None)
            raise ReattachmentError(
                "job.get", "request_only", "originalSubmission", candidate=row["jobId"]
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
    try:
        row, inspection = _lookup(client, prior.request, prior, page_bytes)
        return _bind(prior, row, inspection, page_bytes, byte_limit)
    except ReattachmentError as blocked:
        blocked.request = prior.request
        raise


def _bind(
    prior: SubmissionRef,
    row: dict[str, Any],
    inspection: dict[str, Any],
    page_bytes: int,
    byte_limit: int,
) -> BoundOutput:
    outcome = row.get("executionDisposition")
    exit_code = row.get("exitCode")
    if (
        outcome not in ("succeeded", "failed")
        or type(exit_code) is not int
        or (exit_code == 0) != (outcome == "succeeded")
    ):
        raise ReattachmentError("job.list", "conflict", "executionDisposition")
    attempt = row.get("attemptId")
    count = row.get("artifactCount")
    if not identity(attempt) or type(count) is not int or count < 1:
        raise ReattachmentError("job.list", "invalid", "attempt")
    _match(
        "job.list",
        row,
        {
            "status": outcome,
            "attemptState": outcome,
            "semanticCompletionEvaluated": False,
            "desiredState": "run",
            "artifactsAvailable": True,
        },
    )
    _match(
        "job.get",
        inspection["job"],
        {
            "resolution": outcome,
            "mechanicallyConverged": True,
            "semanticCompletionEvaluated": False,
            "desiredState": "run",
        },
    )
    _match("job.get", inspection, {"attemptsTruncated": False})
    attempts = inspection.get("attempts")
    if not isinstance(attempts, list) or not all(
        isinstance(a, dict) and identity(a.get("attemptId")) for a in attempts
    ):
        raise ReattachmentError("job.get", "invalid", "attempts")
    current = [a for a in attempts if a["attemptId"] == attempt]
    if len(current) != 1:
        raise ReattachmentError("job.get", "ambiguous" if current else "missing", "attemptId")
    _match(
        "job.get", current[0], {"state": outcome, "resultAvailable": True, "exitCode": exit_code}
    )
    inventory = inspection.get("artifacts")
    _match("job.get", inventory, {"count": count})
    if not isinstance(inventory.get("byKind"), dict):
        raise ReattachmentError("job.get", "invalid", "byKind")
    proposal = inspection.get("artifactRead")
    if not isinstance(proposal, dict):
        raise ReattachmentError("job.get", "missing", "artifactRead")
    kind = proposal.get("kind")
    if kind in ("pending", "missing", "ambiguous"):
        raise ReattachmentError(
            "job.get", "unsettled" if kind == "pending" else kind, "artifactRead"
        )
    _match("job.get", proposal, {"kind": "proposed", "name": "artifact.read", "attemptId": attempt})
    stdout_count = inventory["byKind"].get("stdout")
    if type(stdout_count) is not int or not 0 < stdout_count <= count:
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
    return BoundOutput(prior, attempt, args["artifactId"], args["expectedDigest"], size, outcome)
