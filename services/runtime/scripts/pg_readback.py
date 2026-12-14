"""Project an existing PostgreSQL job.get or workspace.get receipt. No transport."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


def unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("duplicate field")
    return result


def require(valid):
    if not valid:
        raise ValueError("invalid native evidence")


def text(value):
    require(isinstance(value, str) and value and value.strip() == value and value.isprintable())
    return value


def status(flag):
    require(type(flag) is bool)
    return "supported" if flag else "refuted"


def sha(value):
    require(re.fullmatch(r"sha256:[a-f0-9]{64}", text(value)))
    return value


def names(value):
    require(isinstance(value, list) and len(value) == len({text(x) for x in value}))
    return value


def created_at(row):
    created = row["createdAtMs"]
    require(type(created) is int and created >= 0)
    return created


def job_readback(row, target):
    require(type(row["schemaVersion"]) is int and row["schemaVersion"] == 2)
    require(type(row["migrationVersion"]) is int and row["migrationVersion"] == 0)
    require(type(row["generatedAtMs"]) is int and row["generatedAtMs"] >= 0)
    job = row["job"]
    require(text(job["jobId"]) == target and job["semanticCompletionEvaluated"] is False)
    resolution = job.get("resolution")
    require(resolution in (None, "succeeded", "failed", "timed_out", "cancelled", "lost", "orphaned"))
    source = job.get("workspaceSourceDigest")
    if source is not None:
        sha(source)
    require(isinstance(row["attempts"], list))
    attempts = names([item["attemptId"] for item in row["attempts"]])
    values = {
        "generatedAtMs": row["generatedAtMs"],
        "createdAtMs": created_at(job),
        "workspaceId": text(job["workspaceId"]),
        "clientRequestId": text(job["clientRequestId"]),
        "workspaceSourceDigest": source,
        "resolution": resolution,
        "attemptIds": attempts,
    }
    facts = {
        "mechanicallyConverged": status(job["mechanicallyConverged"]),
        "attemptsTruncated": status(row["attemptsTruncated"]),
        "workspaceSourceObserved": "supported" if source else "unknown",
        "domainAccepted": "unsupported",
        "claimReleased": "unsupported",
    }
    return text(job["sourceRevision"]), sha(job["operationDigest"]), facts, values


def proposal_activity(binding, row, source_key):
    require(binding["workspaceId"] == row["workspaceId"])
    require(binding[source_key] == row["sourceStateDigest"])
    fence = binding["age24Fence"]
    require(isinstance(fence, dict) and fence.keys() <= {"createdMs", "activityGeneration", "lastCreatedMs"})
    created, generation, last = fence.get("createdMs"), fence.get("activityGeneration"), fence.get("lastCreatedMs")
    require(type(created) is int and created == row["createdAtMs"] and 0 <= created < 2**128)
    require(type(generation) is int and 0 <= generation < 2**63)
    require((generation == 0) == (last is None))
    require(last is None or (type(last) is int and 0 <= last < 2**63))
    return dict(createdMs=created, activityGeneration=generation, lastCreatedMs=last)


def project_close_proposal(row, facts, values):
    """Preserve the native advisory decision, never its callable arguments."""
    proposal = row["closeProposal"]
    require(isinstance(proposal, dict) and "closeObservation" in row)
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", row["workspaceId"]))
    kind = proposal.get("kind")
    clear = not row["dirty"] and row["closeObservation"]["kind"] == "recheck_at_close"
    if kind != "not_visible":
        require((kind == "blocked") != clear)
    if kind == "requires_consumer_release":
        require(proposal.keys() == {"kind", "binding"})
        binding = proposal["binding"]
        require(isinstance(binding, dict) and binding.keys() == {"workspaceId", "sourceStateDigest", "age24Fence"})
        values["age24Fence"] = proposal_activity(binding, row, "sourceStateDigest")
    elif kind == "proposed":
        require(proposal.keys() == {"kind", "name", "arguments"} and proposal["name"] == "workspace.close")
        args = proposal["arguments"]
        require(
            isinstance(args, dict)
            and args.keys()
            == {"workspaceId", "schemaVersion", "force", "consumerReleased", "expectedSourceStateDigest", "age24Fence"}
        )
        require(type(args["schemaVersion"]) is int and args["schemaVersion"] == 1)
        require(args["force"] is False and args["consumerReleased"] is True)
        values["age24Fence"] = proposal_activity(args, row, "expectedSourceStateDigest")
    else:
        require(proposal.keys() == {"kind"} and kind in ("not_visible", "blocked", "stale_binding"))
    values["closeProposalKind"] = kind

    # Only a proposal witnessed both release and a binding comparison.
    def gate(tag):
        return status(kind == tag) if kind in (tag, "proposed") else "unsupported"

    facts.update(
        closeActionVisible=status(kind != "not_visible"),
        closeProposalBlocked=status(kind == "blocked") if kind != "not_visible" else "unsupported",
        closeBindingStale=gate("stale_binding"),
        consumerReleaseRequired=gate("requires_consumer_release"),
        closeProposed=status(kind == "proposed"),
        closeActivityObserved=status("age24Fence" in values),
    )


def workspace_readback(row, target, platform):
    require(text(row["workspaceId"]) == target)
    jobs = names(row["activeJobIds"])
    values = {
        "activeJobIds": jobs,
        "sourceRevision": text(row["sourceRevision"]),
        "createdAtMs": created_at(row),
        "sourceRepo": text(row["sourceRepo"]),
        "headMode": text(row["headMode"]),
    }
    facts = {
        "dirty": status(row["dirty"]),
        "activeJobs": status(bool(jobs)),
        "blockersObserved": "unsupported",
        "recheckAtClose": "unsupported",
        "closeAuthorized": "unsupported",
    }
    fields = {"closeObservation", "closeBlockedPaths", "deferredCloseChecks"}
    if fields.intersection(row):
        require(fields <= row.keys())
        pending = names(row["deferredCloseChecks"])
        expected = {"dependent_workspaces", "retirement_policy", "source_preservation"}
        if platform == "linux":
            expected.add("systemd_consumers")
        require(set(pending) == expected)
        paths = row["closeBlockedPaths"]
        require(isinstance(paths, list) and len(paths) <= 20 and all(isinstance(p, str) and p for p in paths))
        observation = row["closeObservation"]
        if observation == {"kind": "recheck_at_close"}:
            require(not paths and not jobs)
            blocked = False
        else:
            require(set(observation) == {"kind", "blockers", "pathsTruncated"})
            require(observation["kind"] == "blocked")
            reasons = set(names(observation["blockers"]))
            file_reasons = {"ignored_paths", "tracked_paths", "untracked_paths"}
            require(reasons and reasons <= file_reasons | {"held_claim", "protected_job"})
            require(("protected_job" in reasons) == bool(jobs))
            require(bool(file_reasons & reasons) == bool(paths))
            require(type(observation["pathsTruncated"]) is bool)
            require(not observation["pathsTruncated"] or len(paths) == 20)
            blocked = True
        facts.update(blockersObserved=status(blocked), recheckAtClose=status(not blocked))
        values.update({k: row[k] for k in fields})
    if "closeProposal" in row:
        project_close_proposal(row, facts, values)
    return sha(row["sourceStateDigest"]), text(row["currentHeadRevision"]), facts, values


def project(operation, target, row, *, platform, capture):
    require(isinstance(row, dict) and "error" not in row)
    require(platform in {"linux", "windows"})
    require(operation in {"job.get", "workspace.get"})
    source, context, facts, values = (
        job_readback(row, text(target)) if operation == "job.get" else workspace_readback(row, text(target), platform)
    )
    values["captureRef"] = text(capture)
    binding = dict(
        owner="runtime",
        operation="postgres." + platform + "." + operation,
        subject=target,
        source=source,
        context=context,
    )
    result = dict(
        kind="ordivon.interface-readback",
        schemaVersion=1,
        binding=binding,
        effects=["read"],
        facts=facts,
        values=values,
    )
    binding["sample"] = digest(result)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["job.get", "workspace.get"])
    parser.add_argument("subject")
    parser.add_argument("receipt", help="UTF-8 JSON path or - for stdin")
    parser.add_argument("--platform", choices=["linux", "windows"], required=True, action="append")
    parser.add_argument("--capture", required=True, action="append")
    args = parser.parse_args()
    try:
        require(len(args.platform) == len(args.capture) == 1)
        raw = sys.stdin.buffer.read() if args.receipt == "-" else Path(args.receipt).read_bytes()
        row = json.loads(raw.decode(), object_pairs_hook=unique)
        digest(row)  # Validate finite numbers and UTF-8 even in fields omitted by the projection.
        result = project(args.operation, args.subject, row, platform=args.platform[0], capture=args.capture[0])
    except ValueError, KeyError, TypeError, OSError, RecursionError:
        print(json.dumps({"error": "INVALID_PG_READBACK"}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
