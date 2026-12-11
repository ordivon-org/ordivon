"""Read-only PR observation with durable Temporal timers, not a Runtime Job lease."""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, is_cancelled_exception

GITHUB_MERGE_WAIT_WORKFLOW = "ordivon.github.merge-wait"
GITHUB_PR_OBSERVE_ACTIVITY = "ordivon.github.pr-observe"
_SHA = r"[0-9a-f]{40}"
_ACTIVITY_BUDGET_SECONDS = 25


@dataclass(frozen=True)
class GitHubMergeWaitInput:
    repository: str
    number: int
    head_sha: str
    timeout_seconds: int = 3600
    interval_seconds: int = 30

    def __post_init__(self) -> None:
        if self.repository != "ordivon-org/ordivon":
            raise ValueError("PR observation is restricted to the Ordivon repository")
        if type(self.number) is not int or self.number <= 0 or not re.fullmatch(_SHA, self.head_sha):
            raise ValueError("exact PR number and head SHA required")
        if (type(self.timeout_seconds) is not int or type(self.interval_seconds) is not int
            or not _ACTIVITY_BUDGET_SECONDS <= self.timeout_seconds <= 86400 or not 1 <= self.interval_seconds <= 600
            or self.timeout_seconds > 512 * self.interval_seconds):
            raise ValueError("invalid bounded wait")


def qualify_observation(value: GitHubMergeWaitInput, raw: dict) -> dict:
    if not isinstance(raw, dict) or raw.get("number") != value.number:
        raise ValueError("unqualified PR identity")
    if raw.get("url") != f"https://github.com/{value.repository}/pull/{value.number}":
        raise ValueError("unqualified PR repository")
    head = raw.get("headRefOid")
    if not isinstance(head, str) or not re.fullmatch(_SHA, head):
        raise ValueError("missing exact observed head")
    state = raw.get("state")
    if state not in {"OPEN", "MERGED", "CLOSED"}:
        raise ValueError("unqualified PR standing")
    result = {"repository": value.repository, "number": value.number,
              "expectedHead": value.head_sha, "observedHead": head, "providerState": state}
    if head != value.head_sha:
        return {**result, "standing": "HEAD_CHANGED"}
    if state == "MERGED":
        merge = raw.get("mergeCommit")
        oid = merge.get("oid") if isinstance(merge, dict) else None
        if not isinstance(oid, str) or not re.fullmatch(_SHA, oid):
            raise ValueError("merged PR lacks merge commit")
        return {**result, "standing": "MERGED", "mergeCommit": oid}
    return {**result, "standing": state}


@activity.defn(name=GITHUB_PR_OBSERVE_ACTIVITY)
def observe_github_pr(value: GitHubMergeWaitInput) -> dict:
    # The installed GitHub CLI owns provider authentication and PR semantics.
    # No writes, shell interpolation, or unbounded subprocess waiting.
    proc = subprocess.run(
        ["gh", "pr", "view", str(value.number), "--repo", value.repository,
         "--json", "number,url,headRefOid,state,mergeCommit"],
        capture_output=True, text=True, check=True, timeout=15,
        env={**os.environ, "GH_PROMPT_DISABLED": "1"},
    )
    return qualify_observation(value, json.loads(proc.stdout))


@workflow.defn(name=GITHUB_MERGE_WAIT_WORKFLOW)
class GitHubMergeWaitWorkflow:
    @workflow.run
    async def run(self, value: GitHubMergeWaitInput) -> dict:
        deadline = workflow.now() + timedelta(seconds=value.timeout_seconds)
        count = 0
        last = None
        while count < 512 and workflow.now() < deadline:
            remaining = (deadline - workflow.now()).total_seconds()
            if remaining < _ACTIVITY_BUDGET_SECONDS:
                # Do not start a probe whose physical timeout cannot fit.
                if remaining > 0:
                    await workflow.sleep(remaining)
                break
            # Schedule-to-close bounds all activity attempts, including queue wait.
            try:
                last = await workflow.execute_activity(
                    GITHUB_PR_OBSERVE_ACTIVITY, value, result_type=dict,
                    start_to_close_timeout=timedelta(seconds=20),
                    schedule_to_close_timeout=timedelta(seconds=_ACTIVITY_BUDGET_SECONDS),
                    # Native Temporal retries transient read-only failures within
                    # the SAME schedule-to-close budget. Backoff holds no Activity
                    # executor or Runtime Job; malformed identity is not retried.
                    retry_policy=RetryPolicy(
                        initial_interval=timedelta(seconds=1),
                        maximum_interval=timedelta(seconds=4),
                        maximum_attempts=3,
                        non_retryable_error_types=[
                            "ValueError", "TypeError", "JSONDecodeError",
                            "FileNotFoundError", "PermissionError",
                        ],
                    ),
                )
            except ActivityError as error:
                if is_cancelled_exception(error):
                    raise
                # A provider failure is not evidence of an open or merged PR.
                # Propagate cancellation; never transform it into a successful wait.
                return {"standing": "OBSERVATION_UNAVAILABLE", "observations": count,
                        "repository": value.repository, "number": value.number,
                        "expectedHead": value.head_sha, "lastObservation": last}
            count += 1
            if last["standing"] != "OPEN":
                return {**last, "observations": count}
            remaining = (deadline - workflow.now()).total_seconds()
            if remaining > 0:
                # Durable timer: no Activity thread, physical Job or Workspace held.
                await workflow.sleep(min(value.interval_seconds, remaining))
        return {"standing": "WAIT_EXPIRED" if workflow.now() >= deadline else "OBSERVATION_BUDGET_EXHAUSTED",
                "observations": count, "repository": value.repository, "number": value.number,
                "expectedHead": value.head_sha, "lastObservation": last}
