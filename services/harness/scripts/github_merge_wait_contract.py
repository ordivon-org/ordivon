"""Pure identity and observation contract for bounded GitHub PR waits."""
from __future__ import annotations

import re
from dataclasses import dataclass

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
