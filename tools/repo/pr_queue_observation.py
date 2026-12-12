#!/usr/bin/env python3
"""Observe one GitHub PR and, optionally, one named merge-group check. No writes."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Literal, TypedDict

from evidence_github_checks import CheckObservationError, observe_check_once
from github_workflow_observation import GitHubWorkflowReader, instant

REPO = "ordivon-org/ordivon"
OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
QUERY = """query($owner:String!, $repo:String!, $n:Int!) {
  repository(owner:$owner,name:$repo) { nameWithOwner pullRequest(number:$n) {
    number state isDraft baseRefName headRefOid mergeStateStatus isMergeQueueEnabled
    autoMergeRequest { enabledAt } isInMergeQueue
    mergeQueueEntry { id state position enqueuedAt headCommit { oid } baseCommit { oid } }
    mergeCommit { oid }
  } }
}"""


class Unobserved(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Target:
    repo: str
    number: int
    base: str
    expected_head: str | None = None


class Absent(TypedDict):
    standing: Literal["ABSENT_AT_READ"]


class Present(TypedDict):
    standing: Literal["PRESENT"]
    id: str
    providerState: str
    position: int
    enqueuedAt: str
    baseOid: str | None
    groupHeadOid: str | None


class Reader(GitHubWorkflowReader):
    def read_pr(self, target: Target) -> dict:
        owner, repo = target.repo.split("/")
        return self._api_json("graphql", "-f", f"query={QUERY}", "-f", f"owner={owner}",
                              "-f", f"repo={repo}", "-F", f"n={target.number}")


def fields(value: Any, names: str) -> dict:
    if not isinstance(value, dict) or not set(names.split()) <= value.keys():
        raise Unobserved("INCOMPLETE_FIELDS")
    return value


def text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Unobserved("INVALID_PROVIDER_VALUE")
    return value


def oid(value: Any) -> str:
    if not OID.fullmatch(text(value)):
        raise Unobserved("INVALID_COMMIT_OID")
    return value


def commit(node: Any) -> str | None:
    return None if node is None else oid(fields(node, "oid")["oid"])


def timestamp(value: Any) -> str:
    if instant(value) is None:
        raise Unobserved("INVALID_TIMESTAMP")
    return value


def membership(pr: dict) -> Absent | Present:
    active, entry = pr["isInMergeQueue"], pr["mergeQueueEntry"]
    if type(active) is not bool or active != (entry is not None):
        raise Unobserved("INCONSISTENT_MEMBERSHIP")
    if not active:
        return {"standing": "ABSENT_AT_READ"}
    if pr["state"] != "OPEN" or not pr["isMergeQueueEnabled"]:
        raise Unobserved("INCONSISTENT_MEMBERSHIP")
    e = fields(entry, "id state position enqueuedAt headCommit baseCommit")
    if type(e["position"]) is not int or e["position"] < 0:
        raise Unobserved("INVALID_QUEUE_POSITION")
    return {"standing": "PRESENT", "id": text(e["id"]), "providerState": text(e["state"]),
            "position": e["position"], "enqueuedAt": timestamp(e["enqueuedAt"]),
            "baseOid": commit(e["baseCommit"]), "groupHeadOid": commit(e["headCommit"])}


def project(target: Target, body: dict) -> dict:
    if not isinstance(body, dict) or ("errors" in body and body["errors"] != []):
        raise Unobserved("GRAPHQL_ERRORS")
    repo = fields(fields(body, "data")["data"], "repository")["repository"]
    repo = fields(repo, "nameWithOwner pullRequest")
    if repo["pullRequest"] is None:
        raise Unobserved("PR_NOT_VISIBLE")
    pr = fields(repo["pullRequest"], "number state isDraft baseRefName headRefOid mergeStateStatus "
                "isMergeQueueEnabled autoMergeRequest isInMergeQueue mergeQueueEntry mergeCommit")
    if (repo["nameWithOwner"] != target.repo or type(pr["number"]) is not int
            or pr["number"] != target.number or pr["baseRefName"] != target.base):
        raise Unobserved("TARGET_MISMATCH")
    head = oid(pr["headRefOid"])
    if target.expected_head is not None and target.expected_head != head:
        raise Unobserved("HEAD_MOVED")
    if (pr["state"] not in ("OPEN", "MERGED", "CLOSED") or type(pr["isDraft"]) is not bool
            or type(pr["isMergeQueueEnabled"]) is not bool):
        raise Unobserved("INVALID_PROVIDER_VALUE")
    auto = pr["autoMergeRequest"]
    enabled_at = None if auto is None else timestamp(fields(auto, "enabledAt")["enabledAt"])
    merged_oid = commit(pr["mergeCommit"]) if pr["state"] == "MERGED" else None
    if pr["state"] == "MERGED" and merged_oid is None:
        raise Unobserved("MERGE_OID_NOT_OBSERVED")
    return {"state": pr["state"], "headOid": head, "base": pr["baseRefName"], "draft": pr["isDraft"],
            "mergeStateStatus": text(pr["mergeStateStatus"]), "queueEnabled": pr["isMergeQueueEnabled"],
            "autoMergeEnabledAt": enabled_at, "queue": membership(pr), "mergedOid": merged_oid}


def group_key(pr: dict) -> tuple:
    q = pr["queue"]
    return (pr["headOid"], pr["base"], pr["state"], q.get("id"), q.get("enqueuedAt"), q.get("baseOid"), q.get("groupHeadOid"))


def group_check(reader: Reader, target: Target, first: dict, run: int) -> dict:
    q = first["queue"]
    if q["standing"] != "PRESENT":
        return {"standing": "NO_CURRENT_ENTRY"}
    sha = q["groupHeadOid"]
    if sha is None:
        return {"standing": "GROUP_HEAD_NOT_OBSERVED"}
    check = observe_check_once(reader, target.repo, sha, "root-verification", workflow_run_id=run)
    if check is None:
        return {"standing": "NAMED_CHECK_NOT_OBSERVED"}
    if (check["headSha"] != sha or check["workflowEvent"] != "merge_group"
            or check["workflowPath"] != ".github/workflows/ci.yml" or check["workflowRunId"] != run
            or check["checkName"] != "root-verification" or type(check["workflowRunAttempt"]) is not int
            or check["workflowRunAttempt"] < 1):
        return {"standing": "CHECK_SCOPE_MISMATCH"}
    last = project(target, reader.read_pr(target))
    if group_key(first) != group_key(last):
        return {"standing": "GROUP_CHANGED_DURING_READ", "readback": last}
    return {"standing": "OBSERVED", "scope": "NAMED_JOB_ONLY_NOT_ALL_RULES", "evidence": check}


def failure(exc: Exception) -> str:
    if isinstance(exc, (Unobserved, CheckObservationError)):
        return exc.reason
    if isinstance(exc, subprocess.TimeoutExpired):
        return "PROVIDER_TIMEOUT"
    if isinstance(exc, (OSError, subprocess.CalledProcessError)):
        return "PROVIDER_CALL_FAILED"
    return "INVALID_PROVIDER_RESPONSE"


READ_ERRORS = (ValueError, subprocess.SubprocessError, OSError, KeyError, TypeError)


def observe(reader: Reader, target: Target, run: int | None = None) -> dict:
    out = {"target": asdict(target), "readStartedAt": datetime.now(timezone.utc).isoformat(),
           "observationAtomic": False, "groupCheck": {"standing": "NOT_REQUESTED" if run is None else "PR_NOT_OBSERVED"}}
    try:
        first = out["pr"] = project(target, reader.read_pr(target))
    except READ_ERRORS as exc:
        out["reason"] = failure(exc)
    else:
        if run is not None:
            try:
                out["groupCheck"] = group_check(reader, target, first, run)
            except READ_ERRORS as exc:
                out["groupCheck"] = {"standing": "UNOBSERVED", "reason": failure(exc)}
    out["readFinishedAt"] = datetime.now(timezone.utc).isoformat()
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", type=int)
    parser.add_argument("--base", default="main")
    parser.add_argument("--expect-head", help="pin the PR source OID (never the queue-group OID)")
    parser.add_argument("--group-run-id", type=int, help="qualify only root-verification on this exact group run")
    args = parser.parse_args()
    if (args.pr < 1 or not args.base or (args.expect_head is not None and not OID.fullmatch(args.expect_head))
            or (args.group_run_id is not None and args.group_run_id < 1)):
        parser.error("expected a positive PR/run, nonempty base, and a full hexadecimal expected head")
    out = observe(Reader(REPO), Target(REPO, args.pr, args.base, args.expect_head), args.group_run_id)
    print(json.dumps(out, indent=2))
    return 0 if "pr" in out and out["groupCheck"]["standing"] in {"NOT_REQUESTED", "OBSERVED"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
