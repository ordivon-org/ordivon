#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import sys
import time
from collections.abc import Generator
from dataclasses import dataclass, replace
from http.client import IncompleteRead
from pathlib import Path
from typing import Any, ClassVar, Literal, TypedDict, get_args

from runtime_reattachment import (
    BoundOutput, LossMode, OwnerRecovery, ReattachmentError, RuntimeClient, SubmissionRef,
    _owner_recovery,
    identity as _valid_identity, inspect_stdout, original, submit_once,
)

REVISION = "finance-readonly-observation-v2"


@dataclass(frozen=True, slots=True)
class OwnerCall:
    owner: str
    operation: str
    runtime_job_id: str
    runtime_attempt_id: str | None
    runtime_status: str
    envelope: dict[str, Any]
    stdout: StdoutRef | None = None
    submission: SubmissionRef | None = None


_OWNER_STDOUT_LIMIT_BYTES = 3_000_000
_ARTIFACT_READ_MAX_BYTES = 1_048_576


PageMode = Literal["discover", "selection", "bound", "manifest_only"]
PageSource = Literal["discover", "selection", "bound", "not_needed"]


@dataclass(frozen=True, slots=True)
class PagePolicy:
    mode: PageMode = "discover"
    page_bytes: int = _ARTIFACT_READ_MAX_BYTES
    max_pages: int = 64
    max_retries: int = 0
    max_retry_wait_ms: int = 0

    def __post_init__(self) -> None:
        if type(self.mode) is not str or self.mode not in get_args(PageMode):
            raise ValueError("invalid stdout mode")
        if type(self.page_bytes) is not int or not 4 <= self.page_bytes <= _ARTIFACT_READ_MAX_BYTES:
            raise ValueError("invalid stdout page size")
        if type(self.max_pages) is not int or self.max_pages < 1:
            raise ValueError("invalid stdout page count")
        for value in (self.max_retries, self.max_retry_wait_ms):
            if type(value) is not int or value < 0:
                raise ValueError("invalid stdout retry budget")

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> PagePolicy:
        return cls(**{
            name: value for name, value in (
                ("mode", args.stdout_mode),
                ("page_bytes", args.stdout_page_bytes),
                ("max_pages", args.stdout_max_pages),
                ("max_retries", args.stdout_max_retries),
                ("max_retry_wait_ms", args.stdout_max_retry_wait_ms),
            ) if value is not None
        })


EvidenceFailure = Literal[
    "INVALID", "UNSETTLED", "UNAVAILABLE", "MISMATCH", "MISSING", "AMBIGUOUS",
    "RETENTION_BOUND", "OVERRUN", "REJECTED", "BUDGET",
]


ReadDecision = Literal[
    "stop", "obtain_evidence", "refine", "reconcile", "reassess", "defer", "budget_exhausted", "repeat_read"
]


@dataclass(frozen=True, slots=True)
class ReadRetry:
    tool: Literal["runtime.describe", "artifact.read"]
    offset: int | None
    code: str
    delay_ms: int

    def as_dict(self) -> dict[str, Any]:
        return {"tool": self.tool, "offset": self.offset, "code": self.code, "delayMs": self.delay_ms}


def _read_decision(
    code: str, facts: OwnerRecovery, *, remaining: int, wait_ms: int
) -> ReadDecision:
    if code in ("AUTHORIZATION_DENIED", "ACCESS_DENIED", "INVALID_REQUEST"):
        return "stop"
    retry = facts.get("retryClass")
    state = facts.get("commitState")
    if facts.get("operationBound") or state in ("committed", "unknown") or retry == "reconcile_first":
        return "reconcile"
    if facts["kind"] == "incomplete":
        return "obtain_evidence"
    if facts["kind"] != "observed" or facts["origin"] != "runtime_core":
        return "stop"
    if retry == "observe_then_reassess":
        return "reassess"
    if facts["retryable"] is not True:
        return "stop"
    if retry == "wait_then_retry":
        return "defer"
    if retry != "safe_same_request" or (code, state) not in (
        ("REGISTRY_BUSY", "not_started"), ("IO_ERROR", "not_committed"),
    ):
        return "stop"
    if remaining <= 0:
        return "budget_exhausted"
    if facts.get("retryAfterMs", 0) > wait_ms:
        return "defer"
    return "repeat_read"


class StdoutEvidenceError(RuntimeError):
    def __init__(self, owner: str, operation: str, field: str, reason: EvidenceFailure):
        self.owner = owner
        self.operation = operation
        self.field = field
        self.reason = reason
        self.submission: SubmissionRef | None = None
        self.manifest: dict[str, str] | None = None
        self.inspection_job_id: str | None = None
        self.owner_code: str | None = None
        self.recovery: OwnerRecovery | None = None
        self.decision: ReadDecision
        match reason:
            case "MISSING":
                self.decision = "obtain_evidence"
            case "UNSETTLED":
                self.decision = "reassess"
            case "AMBIGUOUS":
                self.decision = "refine"
            case "BUDGET":
                self.decision = "budget_exhausted"
            case _:
                self.decision = "stop"
        self.retries: tuple[ReadRetry, ...] = ()
        self.missing: tuple[str, ...] = ()
        self.discovery: DescribePage | None = None
        self.expected_page: ReadPage | None = None
        self.artifact: StdoutRef | None = None
        super().__init__(f"{owner} {operation} stdout {field}: {reason}")

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "kind": "ordivon.harness.stdout-evidence-error",
            "owner": self.owner,
            "operation": self.operation,
            "field": self.field,
            "reason": self.reason,
            "readDecision": self.decision,
            "readRetries": [retry.as_dict() for retry in self.retries],
        }
        if self.submission:
            result["submission"] = self.submission.as_dict()
        if self.owner_code:
            result["ownerCode"] = self.owner_code
        if self.recovery:
            result["ownerRecovery"] = self.recovery
        if self.missing:
            result["missing"] = list(self.missing)
        if self.discovery:
            result.update(scope="discovery", binding=self.discovery.ref.binding(),
                          query=self.discovery.arguments())
        elif self.expected_page:
            result.update(scope="page", expectedPage=self.expected_page.as_dict())
        elif self.artifact:
            result.update(scope="artifact", binding=self.artifact.binding())
        elif self.manifest:
            result.update(scope="manifest", binding=self.manifest)
        elif self.inspection_job_id:
            result["scope"] = "job"
            result["nextChecks"] = [
                {"tool": "job.get", "arguments": {"jobId": self.inspection_job_id}}
            ]
        return result


class ArtifactRequest(TypedDict):
    jobId: str
    artifactId: str
    offset: int
    maxBytes: int


class PinnedRequest(ArtifactRequest):
    schemaVersion: int
    expectedDigest: str


class ArtifactPage(TypedDict):
    jobId: str
    artifactId: str
    offset: int
    nextOffset: int
    eof: bool
    digest: str
    content: str


@dataclass(frozen=True, slots=True)
class StdoutRef:
    job_id: str
    attempt_id: str
    artifact_id: str
    digest: str
    size: int
    source: Literal["manifest_tail", "artifact_pages"]
    selection: PageSource
    page_bytes: int
    retries: tuple[ReadRetry, ...] = ()

    request_keys: ClassVar[frozenset[str]] = ArtifactRequest.__required_keys__

    def evidence(self) -> dict[str, Any]:
        return {
            "kind": self.source, "selection": self.selection, "artifactId": self.artifact_id,
            "digest": self.digest, "retainedBytes": self.size,
            "readRetries": [retry.as_dict() for retry in self.retries],
        }

    def binding(self) -> dict[str, str | int]:
        return {
            "jobId": self.job_id,
            "attemptId": self.attempt_id,
            "artifactId": self.artifact_id,
            "digest": self.digest,
            "retainedBytes": self.size,
        }

    def request(self, offset: int) -> ArtifactRequest:
        if self.source != "artifact_pages" or type(offset) is not int or not 0 <= offset < self.size:
            raise ValueError("invalid stdout cursor")
        return {
            "jobId": self.job_id,
            "artifactId": self.artifact_id,
            "offset": offset,
            "maxBytes": min(self.page_bytes, self.size - offset),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class PinnedStdout(StdoutRef):
    outcome: Literal["succeeded", "failed"]
    request_keys: ClassVar[frozenset[str]] = PinnedRequest.__required_keys__

    def request(self, offset: int) -> PinnedRequest:
        return {**StdoutRef.request(self, offset), "schemaVersion": 1, "expectedDigest": self.digest}


@dataclass(frozen=True, slots=True)
class DescribePage:
    tool: ClassVar[Literal["runtime.describe"]] = "runtime.describe"
    ref: StdoutRef
    retry: ReadRetry | None = None

    def arguments(self) -> dict[str, list[str] | str]:
        return {
            **({"projection": "selection"} if self.ref.selection == "selection" else {}),
            "effectBudget": ["read"],
            "requiredEffects": ["read"],
            "availableInputKeys": sorted(self.ref.request_keys),
            "requiredSuccessKeys": sorted(ArtifactPage.__required_keys__),
        }


@dataclass(frozen=True, slots=True)
class ReadPage:
    tool: ClassVar[Literal["artifact.read"]] = "artifact.read"
    ref: StdoutRef
    offset: int
    retry: ReadRetry | None = None

    def arguments(self) -> ArtifactRequest:
        return self.ref.request(self.offset)

    def as_dict(self) -> dict[str, Any]:
        args = self.arguments()
        return {
            "tool": self.tool,
            "arguments": args,
            "attemptId": self.ref.attempt_id,
            "digest": self.ref.digest,
            "retainedBytes": self.ref.size,
            "discovery": DescribePage(self.ref).arguments(),
        }


@dataclass(frozen=True, slots=True)
class VerifiedStdout:
    ref: StdoutRef
    text: str


@dataclass(frozen=True, slots=True)
class StdoutGoal:
    owner: str
    operation: str
    policy: PagePolicy = PagePolicy()

    def require(self, ok: bool, field: str, reason: EvidenceFailure = "INVALID") -> None:
        if not ok:
            raise StdoutEvidenceError(self.owner, self.operation, field, reason)

    def identity(self, row: dict[str, Any], field: str) -> str:
        value = row.get(field)
        self.require(_valid_identity(value), field)
        return value

    def encoded(self, value: Any, field: str) -> bytes:
        self.require(isinstance(value, str), field)
        try:
            return value.encode("utf-8")
        except UnicodeEncodeError:
            raise StdoutEvidenceError(self.owner, self.operation, field, "INVALID") from None

    def terminal_attempt(self, result: dict[str, Any]) -> tuple[str, str]:
        require = self.require
        require(result.get("semanticCompletionEvaluated") is False, "semanticCompletionEvaluated")
        require(result.get("recoveryRequired") is False, "recoveryRequired", "UNSETTLED")
        require(result.get("executionTerminal") is True, "executionTerminal", "UNSETTLED")
        require(result.get("deliveryDisposition") == "committed", "deliveryDisposition", "UNSETTLED")
        require(result.get("resultAvailable") is True, "resultAvailable", "UNAVAILABLE")
        status = result.get("executionDisposition")
        require(status in ("succeeded", "failed"), "executionDisposition")
        require(result.get("attemptState") == status, "attemptState", "MISMATCH")
        require(result.get("status") == status, "status", "MISMATCH")
        exit_code = result.get("exitCode")
        require(type(exit_code) is int and (exit_code == 0) == (status == "succeeded"), "exitCode")
        job = self.identity(result, "jobId")
        attempt = self.identity(result, "attemptId")
        return job, attempt

    def plan(self, result: dict[str, Any]) -> tuple[StdoutRef, bytes]:
        require = self.require
        job, attempt = self.terminal_attempt(result)
        absent = tuple(k for k in ("artifactsAvailable", "artifacts") if k not in result)
        if absent:
            error = StdoutEvidenceError(self.owner, self.operation, absent[0], "MISSING")
            error.manifest = {"jobId": job, "attemptId": attempt}
            error.missing = absent
            raise error
        artifacts = result.get("artifacts")
        require(result.get("artifactsAvailable") is True, "artifactsAvailable", "UNAVAILABLE")
        require(isinstance(artifacts, list) and bool(artifacts), "artifacts", "MISSING")
        count = result.get("artifactInventoryCount")
        require(type(count) is int and count == len(artifacts), "artifactInventoryCount", "MISMATCH")
        require(all(isinstance(a, dict) for a in artifacts), "artifacts")
        outputs = [
            a for a in artifacts
            if a.get("kind") == "stdout" and a.get("attemptId") == attempt
        ]
        require(len(outputs) == 1, "artifacts", "AMBIGUOUS" if outputs else "MISSING")
        artifact = outputs[0]
        artifact_id = self.identity(artifact, "artifactId")
        require(sum(a.get("artifactId") == artifact_id for a in artifacts) == 1, "artifactId", "AMBIGUOUS")
        require(result.get("stdoutTruncated", False) is False, "stdoutTruncated", "RETENTION_BOUND")
        require(artifact.get("truncated") is False, "truncated", "RETENTION_BOUND")
        dropped = artifact.get("droppedBytes", 0)
        require(type(dropped) is int and dropped == 0, "droppedBytes", "RETENTION_BOUND")
        size = artifact.get("retainedBytes")
        require(type(size) is int and 0 < size <= _OWNER_STDOUT_LIMIT_BYTES, "retainedBytes")
        digest = artifact.get("digest")
        require(isinstance(digest, str) and bool(re.fullmatch(r"sha256:[0-9a-f]{64}", digest)), "digest")
        available = result.get("stdoutAvailableBytes", size)
        require(type(available) is int and available == size, "stdoutAvailableBytes", "MISMATCH")
        end = result.get("stdoutNextOffset", size)
        require(type(end) is int and 0 <= end <= size, "stdoutNextOffset")
        require(result.get("stdoutEof", end == size) is (end == size), "stdoutEof", "MISMATCH")
        start = result.get("stdoutOffset", 0)
        require(type(start) is int and 0 <= start <= end, "stdoutOffset")
        # PG emits a lossy UTF-8 window. A suffix can re-encode to the size of the full file.
        tail = b""
        if start == 0 and end == size:
            tail = self.encoded(result.get("stdoutTail", ""), "stdoutTail")
        require(len(tail) <= size, "stdoutTail", "OVERRUN")
        selection: PageSource = "not_needed"
        if len(tail) < size:
            if self.policy.mode == "manifest_only" or size > self.policy.page_bytes * self.policy.max_pages:
                raise StdoutEvidenceError(self.owner, self.operation, "artifact.read", "BUDGET")
            selection = self.policy.mode
        ref = StdoutRef(
            job, attempt, artifact_id, digest, size,
            "manifest_tail" if len(tail) == size else "artifact_pages",
            selection, self.policy.page_bytes,
        )
        return ref, tail if ref.source == "manifest_tail" else b""

    def _check_response(self, page: dict[str, Any], field: str) -> None:
        self.require(isinstance(page, dict), field)
        if "error" in page:
            native = page["error"]
            self.require(len(page) == 1 and isinstance(native, dict), "error")
            code = native.get("code")
            self.require(isinstance(code, str) and bool(re.fullmatch(r"[A-Z][A-Z0-9_]{0,95}", code)),
                         "error.code")
            rejection = StdoutEvidenceError(self.owner, self.operation, "error", "REJECTED")
            rejection.owner_code = code
            rejection.recovery = _owner_recovery(native)
            raise rejection

    def _select(self, reply: dict[str, Any]) -> None:
        if self.policy.mode == "selection":
            for key in ("inputKeySelection", "effectCeiling"):
                self.require(key in reply, key, "MISSING")
        ceiling = reply.get("effectCeiling")
        if ceiling is not None:
            self.require(
                isinstance(ceiling, list) and all(_valid_identity(x) for x in ceiling)
                and len(set(ceiling)) == len(ceiling) and "read" in ceiling,
                "effectCeiling", "MISMATCH",
            )
        self.require("effectMatches" in reply, "effectMatches", "MISSING")
        rows = reply["effectMatches"]
        self.require(isinstance(rows, list), "effectMatches")
        self.require(bool(rows), "effectMatches", "UNAVAILABLE")
        self.require(len(rows) == 1, "effectMatches", "AMBIGUOUS")
        row = rows[0]
        self.require(isinstance(row, dict), "effectMatches")
        # Never execute a name or arguments supplied by the selector.
        self.require(row.get("tool") == ReadPage.tool, "tool", "MISMATCH")
        if "inputKeySelection" in reply:
            self.require(
                reply["inputKeySelection"] == {"kind": "unique_key_match", "tool": ReadPage.tool},
                "inputKeySelection", "MISMATCH",
            )
        self.require(row.get("effects") == ["read"], "effects", "MISMATCH")
        self.require(row.get("missingInputs") == [], "missingInputs", "MISMATCH")
        keys = row.get("requiredInputs")
        self.require(isinstance(keys, list) and all(isinstance(k, str) for k in keys),
                     "requiredInputs")
        self.require(sorted(keys) == sorted(ArtifactRequest.__required_keys__),
                     "requiredInputs", "MISMATCH")

    def _page_bytes(self, action: ReadPage, page: dict[str, Any]) -> bytes:
        ref = action.ref
        expected = {
            "jobId": ref.job_id, "artifactId": ref.artifact_id,
            "digest": ref.digest, "offset": action.offset,
        }
        # A partial reply can already contradict the request.
        missing = tuple(sorted(ArtifactPage.__required_keys__.difference(page)))
        for key, value in expected.items():
            if key in page and (type(page[key]) is not type(value) or page[key] != value):
                conflict = StdoutEvidenceError(self.owner, self.operation, key, "MISMATCH")
                conflict.missing = missing
                raise conflict
        if missing:
            error = StdoutEvidenceError(self.owner, self.operation, missing[0], "MISSING")
            error.missing = missing
            raise error
        offset = action.offset
        chunk = self.encoded(page["content"], "content")
        self.require(bool(chunk), "content")
        self.require(len(chunk) <= action.arguments()["maxBytes"], "content", "OVERRUN")
        end = page["nextOffset"]
        self.require(type(end) is int and end == offset + len(chunk), "nextOffset", "MISMATCH")
        self.require(page["eof"] is (end == ref.size), "eof", "MISMATCH")
        return chunk

    def actions(
        self, result: dict[str, Any] | BoundOutput
    ) -> Generator[DescribePage | ReadPage | VerifiedStdout, dict[str, Any], None]:
        retries: list[ReadRetry] = []
        try:
            yield from self._materialize(result, retries)
        except StdoutEvidenceError as error:
            error.retries = tuple(retries)
            raise

    def _materialize(
        self, result: dict[str, Any] | BoundOutput, retries: list[ReadRetry]
    ) -> Generator[DescribePage | ReadPage | VerifiedStdout, dict[str, Any], None]:
        wait_left = self.policy.max_retry_wait_ms

        def exchange(
            action: DescribePage | ReadPage,
        ) -> Generator[DescribePage | ReadPage, dict[str, Any], dict[str, Any]]:
            nonlocal wait_left
            field = "page" if isinstance(action, ReadPage) else action.tool
            while True:
                reply = yield action
                try:
                    self._check_response(reply, field)
                except StdoutEvidenceError as error:
                    if not error.owner_code or not error.recovery:
                        raise
                    error.decision = _read_decision(
                        error.owner_code, error.recovery,
                        remaining=self.policy.max_retries - len(retries), wait_ms=wait_left,
                    )
                    if error.decision != "repeat_read":
                        raise
                    retry = ReadRetry(
                        action.tool, action.offset if isinstance(action, ReadPage) else None,
                        error.owner_code, error.recovery.get("retryAfterMs", 0),
                    )
                    wait_left -= retry.delay_ms
                    retries.append(retry)
                    action = replace(action, retry=retry)
                else:
                    return reply

        if isinstance(result, BoundOutput):
            if self.policy.mode == "manifest_only" or result.size > self.policy.page_bytes * self.policy.max_pages:
                raise StdoutEvidenceError(self.owner, self.operation, "artifact.read", "BUDGET")
            ref = PinnedStdout(
                result.submission.job_id, result.attempt_id, result.artifact_id,
                result.expected_digest, result.size, "artifact_pages", self.policy.mode,
                self.policy.page_bytes, outcome=result.outcome,
            )
            prefix = b""
        else:
            try:
                ref, prefix = self.plan(result)
            except StdoutEvidenceError as error:
                job = result.get("jobId")
                if error.reason in ("UNSETTLED", "UNAVAILABLE") and _valid_identity(job):
                    error.inspection_job_id = job
                raise
        if ref.selection in ("discover", "selection"):
            selection = DescribePage(ref)
            try:
                reply = yield from exchange(selection)
                self._select(reply)
            except StdoutEvidenceError as error:
                error.discovery = selection
                raise
            del reply
        data = bytearray(prefix)
        pages = 0
        while len(data) < ref.size:
            if pages >= self.policy.max_pages:
                exhausted = StdoutEvidenceError(self.owner, self.operation, "artifact.read", "BUDGET")
                exhausted.artifact = ref
                raise exhausted
            pages += 1
            action = ReadPage(ref, len(data))
            try:
                page = yield from exchange(action)
                data.extend(self._page_bytes(action, page))
            except StdoutEvidenceError as error:
                error.expected_page = action
                raise
        # A bad aggregate digest does not identify a particular bad page.
        try:
            observed = "sha256:" + hashlib.sha256(data).hexdigest()
            self.require(observed == ref.digest, "digest", "MISMATCH")
            self.require(bool(data.strip()), "content")
        except StdoutEvidenceError as error:
            error.artifact = ref
            raise
        yield VerifiedStdout(replace(ref, retries=tuple(retries)), data.decode("utf-8"))


def _complete_owner_stdout(
    client: RuntimeClient,
    result: dict[str, Any] | BoundOutput,
    *,
    owner: str,
    operation: str,
    policy: PagePolicy = PagePolicy(),
) -> VerifiedStdout:
    steps = StdoutGoal(owner, operation, policy).actions(result)
    step = next(steps)
    while isinstance(step, (DescribePage, ReadPage)):
        if step.retry and step.retry.delay_ms:
            time.sleep(step.retry.delay_ms / 1000)
        try:
            page = client.call_tool(step.tool, dict(step.arguments()))
        except (OSError, RuntimeError, IncompleteRead) as cause:
            native = getattr(cause, "error", None)
            if getattr(cause, "tool_name", None) != step.tool or not isinstance(native, dict):
                try:
                    step = steps.throw(StdoutEvidenceError(owner, operation, step.tool, "UNAVAILABLE"))
                except StdoutEvidenceError as error:
                    raise error from None
                continue
            # Older adapters retained the code but lost mixed-envelope evidence.
            if getattr(cause, "error_envelope_complete", False) is not True:
                native = {"code": native.get("code")}
            page = {"error": native}
        step = steps.send(page)
    return step


def resume_stdout(client: RuntimeClient, submission: SubmissionRef, policy: PagePolicy = PagePolicy()) -> VerifiedStdout:
    if policy.mode == "manifest_only":
        raise ReattachmentError("job.get", "budget", "artifactRead")
    output = inspect_stdout(
        client, submission, policy.page_bytes,
        min(_OWNER_STDOUT_LIMIT_BYTES, policy.page_bytes * policy.max_pages),
    )
    try:
        return _complete_owner_stdout(client, output, owner="ordivon-runtime", operation="resume.stdout", policy=policy)
    except StdoutEvidenceError as error:
        error.submission = submission
        raise


def _unique_fields(entries: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(entries)
    if len(obj) != len(entries):
        raise ValueError("duplicate submission field")
    return obj


def resume_cli(args: argparse.Namespace, policy: PagePolicy) -> int:
    try:
        if len(args.resume_stdout) > 8192:
            raise ValueError("oversized submission")
        submission = SubmissionRef.parse(json.loads(args.resume_stdout, object_pairs_hook=_unique_fields))
    except (ValueError, RecursionError):
        print(json.dumps({"kind": "ordivon.harness.invalid-submission", "field": "submission"}), file=sys.stderr)
        return 2
    client = _runtime_client(Path(args.runtime_scripts), Path(args.runtime_environment_file), args.runtime_endpoint)
    try:
        checked = resume_stdout(client, submission, policy)
    except (ReattachmentError, StdoutEvidenceError) as error:
        print(json.dumps(error.as_dict(), sort_keys=True), file=sys.stderr)
        return 2
    if not isinstance(checked.ref, PinnedStdout):
        raise RuntimeError("unbound stdout")
    print(json.dumps({
        "schemaVersion": 1, "kind": "ordivon.harness.verified-stdout",
        "submission": submission.as_dict(), "attemptId": checked.ref.attempt_id,
        "executionDisposition": checked.ref.outcome, "stdoutEvidence": checked.ref.evidence(),
        "submissionReplayed": False, "semanticCompletionEvaluated": False,
    }, sort_keys=True))
    return 0


def _domain_exec(
    client: RuntimeClient,
    *,
    owner: str,
    workspace_id: str,
    script: str,
    operation: str,
    arguments: dict[str, Any],
    client_request_id: str,
    env: dict[str, str] | None = None,
    page_policy: PagePolicy = PagePolicy(),
    on_response_loss: LossMode = "lookup",
) -> OwnerCall:
    result = submit_once(
        client,
        {
            "clientRequestId": client_request_id,
            "execution": {
                "workspaceId": workspace_id,
                "cwdRelative": ".",
                "executable": "/usr/bin/node",
                "args": [
                    script,
                    "call",
                    "--operation",
                    operation,
                    "--arguments-json",
                    json.dumps(arguments, sort_keys=True, separators=(",", ":")),
                ],
                "env": dict(env or {}),
                "timeoutMs": 30000,
                "stdoutLimitBytes": _OWNER_STDOUT_LIMIT_BYTES,
                "stderrLimitBytes": 16384,
            },
            "waitMs": 30000,
            "stdoutTailBytes": 65536,
            "stderrTailBytes": 16384,
        },
        owner=owner, operation=operation, on_response_loss=on_response_loss,
    )
    submission = original(workspace_id, client_request_id, result)
    try:
        stdout = _complete_owner_stdout(client, result, owner=owner, operation=operation, policy=page_policy)
    except StdoutEvidenceError as error:
        error.submission = submission
        raise
    try:
        envelope = json.loads(stdout.text)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{owner} {operation} emitted non-JSON owner stdout") from error
    if not isinstance(envelope, dict):
        raise TypeError(f"{owner} {operation} owner envelope must be an object")
    if result["status"] == "failed" and envelope.get("ok") is not False:
        raise StdoutEvidenceError(owner, operation, "status", "MISMATCH")
    if envelope.get("operation") != operation:
        raise RuntimeError(f"{owner} {operation} owner envelope differs")
    return OwnerCall(
        owner=owner,
        operation=operation,
        runtime_job_id=stdout.ref.job_id,
        runtime_attempt_id=stdout.ref.attempt_id,
        runtime_status=result["status"],
        envelope=envelope,
        stdout=stdout.ref,
        submission=submission,
    )


def _finance_env(state_root: str, app_python: str | None) -> dict[str, str]:
    root = Path(state_root)
    env = {
        "ORDIVON_FINANCE_STATE_ROOT": str(root),
        "ORDIVON_FINANCE_STATE_DB": str(root / "control" / "finance.db"),
    }
    if app_python is not None:
        env["ORDIVON_FINANCE_APP_PYTHON"] = app_python
    return env


def _prepare_finance_project_environment(
    client: RuntimeClient,
    *,
    finance_workspace_id: str,
    client_request_id: str,
    on_response_loss: LossMode = "lookup",
) -> dict[str, Any]:
    """Realize the Finance Python lockfile from the already-local uv cache only.

    This is deterministic application plumbing for the current context/observe
    composition path, not a full-repository dependency install, an Agent Tool,
    or package-acquisition authority. `--locked --offline` fails closed instead
    of consulting the network or rewriting the lockfile.
    """
    result = submit_once(
        client,
        {
            "clientRequestId": client_request_id,
            "execution": {
                "workspaceId": finance_workspace_id,
                "cwdRelative": ".",
                "executable": "/bin/bash",
                "args": [
                    "-c",
                    'set -euo pipefail; selected=$(mise which uv); '
                    '[[ "$selected" = /* && -x "$selected" ]] || exit 69; '
                    'exec "$selected" sync --locked --offline',
                ],
                "env": {
                    "MISE_OFFLINE": "1",
                    "MISE_AUTO_INSTALL": "false",
                    "UV_OFFLINE": "1",
                },
                "timeoutMs": 30000,
                "stdoutLimitBytes": 65536,
                "stderrLimitBytes": 65536,
            },
            "waitMs": 30000,
            "stdoutTailBytes": 16384,
            "stderrTailBytes": 16384,
        },
        owner="ordivon-finance", operation="finance.project.prepare", on_response_loss=on_response_loss,
    )
    submission = original(finance_workspace_id, client_request_id, result)
    goal = StdoutGoal("ordivon-finance", "finance.project.prepare")
    try:
        job, attempt = goal.terminal_attempt(result)
        goal.require(result["status"] == "succeeded", "status", "REJECTED")
    except StdoutEvidenceError as error:
        error.submission = submission
        raise
    return {
        **({"submission": submission.as_dict()} if submission else {}),
        "schemaVersion": 1,
        "kind": "ordivon.first-interface.project-environment-preparation",
        "owner": "ordivon-finance",
        "workspaceId": finance_workspace_id,
        "mode": "finance-python-lock-offline",
        "provider": "mise:selected-owner-uv",
        "args": ["sync", "--locked", "--offline"],
        "runtimeJobId": job,
        "runtimeAttemptId": attempt,
        "networkAcquisitionAllowed": False,
        "lockfileMutationAllowed": False,
        "agentToolAuthorityGranted": False,
    }

def _owner_error_code(call: OwnerCall) -> str | None:
    if call.envelope.get("ok") is not False:
        return None
    if call.owner == "ordivon-finance":
        if (
            call.envelope.get("kind") != "ordivon.finance.runtime-domain-error"
            or call.envelope.get("externalFinancialWriteAttempted") is not False
        ):
            raise RuntimeError("Finance owner error violated its fail-closed contract")
    error = call.envelope.get("error")
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    return str(code) if isinstance(code, str) and code else None


def _validate_finance_observation(call: OwnerCall) -> None:
    if call.owner != "ordivon-finance" or call.operation != "finance.observe":
        raise RuntimeError("Finance observation owner/operation binding differs")
    if (
        type(call.envelope.get("schemaVersion")) is not int
        or call.envelope.get("schemaVersion") != 1
        or call.envelope.get("kind") != "ordivon.finance.runtime-domain-result"
        or call.envelope.get("domain") != "finance"
        or call.envelope.get("operation") != "finance.observe"
        or call.envelope.get("ok") is not True
    ):
        raise RuntimeError("Finance observation owner envelope differs")
    effect = call.envelope.get("effectContract")
    if not isinstance(effect, dict):
        raise TypeError("Finance observation omitted effect contract")
    for key, value in {
        "schemaVersion": 1,
        "kind": "ordivon.semantic-effect-contract",
        "owner": "ordivon-finance",
        "effectClass": "CANONICAL_OBSERVATION",
        "credentialAccess": "read",
        "environmentMutation": False,
        "externalWorldRead": True,
        "externalFinancialWrite": False,
        "financialSubmission": False,
        "authorityMutation": False,
    }.items():
        if type(effect.get(key)) is not type(value) or effect[key] != value:
            raise RuntimeError(f"Finance observation violated {key}={value!r}")


def run_finance_readonly_observation(
    client: RuntimeClient,
    *,
    finance_workspace_id: str,
    finance_state_root: str,
    finance_app_python: str | None,
    request_prefix: str,
    page_policy: PagePolicy = PagePolicy(),
    on_response_loss: LossMode = "lookup",
    initial_finance_envelope: dict[str, Any] | None = None,
    initial_finance_runtime_job_id: str | None = None,
) -> dict[str, Any]:
    calls: list[OwnerCall] = []
    env = _finance_env(finance_state_root, finance_app_python)

    if initial_finance_envelope is None:
        finance = _domain_exec(
            client,
            owner="ordivon-finance",
            workspace_id=finance_workspace_id,
            script="scripts/finance-domain.mjs",
            operation="finance.observe",
            arguments={},
            client_request_id=f"{request_prefix}-finance-observe",
            env=env,
            page_policy=page_policy,
            on_response_loss=on_response_loss,
        )
    else:
        if initial_finance_runtime_job_id is None:
            raise ValueError("captured Finance standing requires its Runtime Job identity")
        finance = OwnerCall(
            owner="ordivon-finance",
            operation="finance.observe",
            runtime_job_id=initial_finance_runtime_job_id,
            runtime_attempt_id=None,
            runtime_status="captured",
            envelope=dict(initial_finance_envelope),
        )
    calls.append(finance)
    error_code = _owner_error_code(finance)
    if error_code is None:
        _validate_finance_observation(finance)
        return _receipt("completed", calls, finance)
    if error_code == "EGRESS_NOT_CURRENT":
        # Network currentness is Finance-owned. The former Workstation scoped-egress
        # observation could not repair this condition and is deliberately not consulted.
        return _receipt("blocked_network_authority", calls, finance)
    return _receipt("blocked_owner_error", calls, finance)


def _receipt(
    status: str,
    calls: list[OwnerCall],
    terminal: OwnerCall,
) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "kind": "ordivon.finance-readonly-observation-receipt",
        "revision": REVISION,
        "status": status,
        "ownerCalls": [
            {
                **({"submission": call.submission.as_dict()} if call.submission else {}),
                "owner": call.owner,
                "operation": call.operation,
                "runtimeJobId": call.runtime_job_id,
                "runtimeAttemptId": call.runtime_attempt_id,
                "runtimeStatus": call.runtime_status,
                "stdoutEvidence": (
                    call.stdout.evidence() if call.stdout else {"kind": "captured"}
                ),
                "ownerOk": call.envelope.get("ok"),
                "ownerErrorCode": _owner_error_code(call),
            }
            for call in calls
        ],
        "terminalOwner": terminal.owner,
        "terminalOperation": terminal.operation,
        "invariants": {
            "environmentMutationAttempted": False,
            "externalFinancialWriteAttempted": False,
            "runtimeSemanticCompletionClaimed": False,
            "workstationNetworkAuthorityConsulted": False,
        },
    }


def _runtime_client(runtime_scripts: Path, environment_file: Path, endpoint: str) -> RuntimeClient:
    probe = runtime_scripts / "mcp_probe.py"
    spec = importlib.util.spec_from_file_location("ordivon_runtime_mcp_probe", probe)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load Runtime MCP client from {probe}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    environment = module.load_environment_file(environment_file)
    token = module.load_bearer_token(environment)
    return module.connect_compatible(
        endpoint,
        token,
        client_name="ordivon-first-interface-finance-readonly-observation",
        timeout=10.0,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--finance-workspace")
    parser.add_argument("--finance-state-root")
    parser.add_argument(
        "--finance-app-python",
        help="expert override for an already-admitted Finance interpreter; default prepares and uses the exact Finance Workspace .venv",
    )
    intent = parser.add_mutually_exclusive_group(required=True)
    intent.add_argument("--request-prefix")
    intent.add_argument("--resume-stdout")
    parser.add_argument("--on-response-loss", choices=("lookup", "stop"), default="lookup")
    parser.add_argument("--initial-finance-envelope", type=Path)
    parser.add_argument("--initial-finance-runtime-job-id")
    parser.add_argument("--runtime-endpoint", default="http://127.0.0.1:8897/mcp")
    parser.add_argument(
        "--runtime-environment-file", default="/etc/ordivon/ordivon-runtime.env"
    )
    parser.add_argument(
        "--runtime-scripts", default="/usr/local/libexec/ordivon"
    )
    parser.add_argument("--stdout-mode", choices=get_args(PageMode))
    parser.add_argument("--stdout-page-bytes", type=int)
    parser.add_argument("--stdout-max-pages", type=int)
    parser.add_argument("--stdout-max-retries", type=int)
    parser.add_argument("--stdout-max-retry-wait-ms", type=int)
    args = parser.parse_args()
    try:
        policy = PagePolicy.from_args(args)
    except ValueError as error:
        parser.error(str(error))
    if args.resume_stdout is not None:
        return resume_cli(args, policy)
    if not (args.finance_workspace and args.finance_state_root):
        parser.error("missing application binding")
    client = _runtime_client(
        Path(args.runtime_scripts), Path(args.runtime_environment_file), args.runtime_endpoint
    )
    initial_finance_envelope = None
    if args.initial_finance_envelope is not None:
        initial_finance_envelope = json.loads(
            args.initial_finance_envelope.read_text(encoding="utf-8")
        )
        if not isinstance(initial_finance_envelope, dict):
            raise TypeError("captured Finance standing must be one JSON object")
    project_environment = None
    if args.finance_app_python is None:
        project_environment = _prepare_finance_project_environment(
            client,
            finance_workspace_id=args.finance_workspace,
            client_request_id=f"{args.request_prefix}-finance-project-environment",
            on_response_loss=args.on_response_loss,
        )
    receipt = run_finance_readonly_observation(
        client,
        finance_workspace_id=args.finance_workspace,
        finance_state_root=args.finance_state_root,
        finance_app_python=args.finance_app_python,
        request_prefix=args.request_prefix,
        page_policy=policy,
        on_response_loss=args.on_response_loss,
        initial_finance_envelope=initial_finance_envelope,
        initial_finance_runtime_job_id=args.initial_finance_runtime_job_id,
    )
    if project_environment is not None:
        receipt["projectEnvironmentPreparation"] = project_environment
    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0 if receipt["status"] == "completed" else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ReattachmentError, StdoutEvidenceError) as error:
        print(json.dumps(error.as_dict(), sort_keys=True), file=sys.stderr)
        raise SystemExit(2) from None
