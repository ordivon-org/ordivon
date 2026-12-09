#!/usr/bin/env python3
"""Read-only GitHub Merge Queue observation projection.

GitHub remains queue/run authority. This module may collect provider data and
normalize it, but it owns no durable queue state, diagnosis policy, scheduler,
or control loop.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from github_workflow_observation import GitHubWorkflowReader, instant, run_identity, seconds, summary

PR_FROM_QUEUE_BRANCH = re.compile(r"(?:^|/)pr-(\d+)-")
REQUIRED_WORKFLOW_PATH = ".github/workflows/ci.yml"


def _is_required_run(run: dict[str, Any]) -> bool:
    return run.get("path") == REQUIRED_WORKFLOW_PATH and run.get("event") == "merge_group"


@dataclass(frozen=True)
class ProviderSnapshot:
    repository: str
    pulls: list[dict[str, Any]]
    timelines: dict[str, list[dict[str, Any]]]
    merge_group_runs: list[dict[str, Any]]
    jobs: dict[str, list[dict[str, Any]]]


class Gh(GitHubWorkflowReader):
    def paginated_list(self, endpoint: str) -> list[dict[str, Any]]:
        cmd = [
            "gh",
            "api",
            "-H",
            "Accept: application/vnd.github+json",
            "--paginate",
            "--slurp",
            endpoint,
        ]
        pages = json.loads(
            subprocess.run(cmd, check=True, text=True, capture_output=True).stdout
        )
        return [item for page in pages for item in page]

    def collect(self, limit: int) -> ProviderSnapshot:
        if not 1 <= limit <= 100:
            raise ValueError("queue observation limit must be between 1 and 100")
        owner, repo = self.repo.split("/", 1)
        pulls = self.api(
            f"repos/{owner}/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page={limit}"
        )
        merged = [p for p in pulls if p.get("merged_at")]
        timelines: dict[str, list[dict[str, Any]]] = {}
        for pr in merged:
            number = str(pr["number"])
            timelines[number] = self.paginated_list(
                f"repos/{owner}/{repo}/issues/{number}/timeline?per_page=100"
            )

        # Native workflow scoping avoids mixing CodeQL and Required CI
        # runs from the same merge group, or fetching their unrelated jobs.
        runs_payload = self.api(
            f"repos/{owner}/{repo}/actions/workflows/ci.yml/runs?event=merge_group&per_page=100"
        )
        runs = runs_payload["workflow_runs"]
        if not all(_is_required_run(run) for run in runs):
            raise ValueError("provider returned an unqualified required workflow run")
        # Only jobs attributable to the bounded merged-PR sample are consumed.
        merged_numbers = {pr["number"] for pr in merged}
        runs = [run for run in runs if _run_pr(run) in merged_numbers]
        jobs: dict[str, list[dict[str, Any]]] = {}
        for run in runs:
            run_id, attempt = run_identity(run)
            if str(run_id) in jobs:
                raise ValueError("duplicate required workflow run")
            jobs[str(run_id)] = self.collect_attempt_jobs(run_id, attempt)
        return ProviderSnapshot(self.repo, merged, timelines, runs, jobs)


def _run_pr(run: dict[str, Any]) -> int | None:
    match = PR_FROM_QUEUE_BRANCH.search(run.get("head_branch") or "")
    return int(match.group(1)) if match else None


def _required_job(run: dict[str, Any], jobs: list[dict[str, Any]]) -> dict[str, Any] | None:
    attempt = run.get("run_attempt")
    if type(attempt) is not int or attempt < 1:
        return None
    matches = [
        job for job in jobs
        if job.get("name") == "root-verification"
        and job.get("run_id") == run["id"]
        and job.get("run_attempt") == attempt
    ]
    return matches[0] if len(matches) == 1 else None


def normalize(snapshot: ProviderSnapshot) -> dict[str, Any]:
    """Translate provider-shaped fields into canonical queue episodes.

    This is the provider boundary. Diagnosis and control are intentionally absent.
    """
    runs_by_pr: dict[int, list[dict[str, Any]]] = defaultdict(list)
    excluded = 0
    for run in snapshot.merge_group_runs:
        if not _is_required_run(run):
            excluded += 1
            continue
        pr = _run_pr(run)
        if pr is not None:
            runs_by_pr[pr].append(run)

    episodes: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []
    for pr in snapshot.pulls:
        number = int(pr["number"])
        timeline = snapshot.timelines.get(str(number), [])
        enqueues = sorted(
            event["created_at"]
            for event in timeline
            if event.get("event") == "added_to_merge_queue" and event.get("created_at")
        )
        removals = sorted(
            event["created_at"]
            for event in timeline
            if event.get("event") == "removed_from_merge_queue" and event.get("created_at")
        )
        transitions.extend(
            {"pr": number, "at": value, "delta": 1, "event": "ENQUEUED"}
            for value in enqueues
        )
        transitions.extend(
            {"pr": number, "at": value, "delta": -1, "event": "DEQUEUED"}
            for value in removals
        )

        normalized_runs: list[dict[str, Any]] = []
        for run in sorted(runs_by_pr.get(number, []), key=lambda row: row.get("created_at") or ""):
            jobs = snapshot.jobs.get(str(run["id"]), [])
            required = _required_job(run, jobs)
            normalized_runs.append(
                {
                    "runId": run.get("id"),
                    "runAttempt": run.get("run_attempt"),
                    "sha": run.get("head_sha"),
                    "createdAt": run.get("created_at"),
                    "status": run.get("status"),
                    "conclusion": run.get("conclusion"),
                    "requiredVerification": None
                    if required is None
                    else {
                        "jobId": required.get("id"),
                        "createdAt": required.get("created_at"),
                        "startedAt": required.get("started_at"),
                        "completedAt": required.get("completed_at"),
                        "status": required.get("status"),
                        "conclusion": required.get("conclusion"),
                    },
                }
            )

        head = pr.get("head") or {}
        episodes.append(
            {
                "schemaVersion": 1,
                "kind": "ordivon.queue-episode",
                "provider": "github",
                "repository": snapshot.repository,
                "pr": number,
                "prHeadSha": head.get("sha"),
                "enqueueTimes": enqueues,
                "removalTimes": removals,
                "mergedAt": pr.get("merged_at"),
                "mergeGroupRuns": normalized_runs,
            }
        )

    return {
        "schemaVersion": 1,
        "kind": "ordivon.queue-observation-set",
        "provider": "github",
        "repository": snapshot.repository,
        "excludedUnqualifiedWorkflowRuns": excluded,
        "episodes": sorted(episodes, key=lambda row: row["pr"]),
        "queueTransitions": sorted(
            transitions, key=lambda row: (row["at"], -row["delta"], row["pr"])
        ),
    }


def episode_metrics(normalized: dict[str, Any]) -> list[dict[str, Any]]:
    observations: list[dict[str, Any]] = []
    for episode in normalized["episodes"]:
        runs = episode["mergeGroupRuns"]
        primary = runs[-1] if runs else None
        required = primary.get("requiredVerification") if primary else None
        enqueue = episode["enqueueTimes"][0] if episode["enqueueTimes"] else None
        dequeue = episode["removalTimes"][-1] if episode["removalTimes"] else None
        merged = episode.get("mergedAt")
        run_created = primary.get("createdAt") if primary else None
        observations.append(
            {
                "pr": episode["pr"],
                "prHeadSha": episode.get("prHeadSha"),
                "enqueueAt": enqueue,
                "mergeGroupCreatedAt": run_created,
                "mergedAt": merged,
                "queueDispatchSeconds": seconds(enqueue, run_created),
                "queueResidenceSeconds": seconds(enqueue, dequeue or merged),
                "endToEndQueueSeconds": seconds(enqueue, merged),
                "mergeGroupRuns": len(runs),
                "requeues": max(0, len(episode["enqueueTimes"]) - 1),
                "mergeGroupConclusion": primary.get("conclusion") if primary else None,
                "mergeGroupRunId": primary.get("runId") if primary else None,
                "mergeGroupSha": primary.get("sha") if primary else None,
                "runnerWaitSeconds": seconds(
                    required.get("createdAt") if required else None,
                    required.get("startedAt") if required else None,
                ),
                "verificationSeconds": seconds(
                    required.get("startedAt") if required else None,
                    required.get("completedAt") if required else None,
                ),
                "postVerificationMergeSeconds": seconds(
                    required.get("completedAt") if required else None,
                    merged,
                ),
            }
        )
    return observations


def _attributed_episodes(observations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in observations if row["enqueueAt"] and row["mergeGroupRunId"]]


def extract_metrics(normalized: dict[str, Any]) -> dict[str, Any]:
    """Pure metric extraction from canonical observations."""
    return _aggregate_metrics(normalized, _attributed_episodes(episode_metrics(normalized)))


def _observed_peak_floor(transitions: list[dict[str, Any]]) -> int:
    # Compare instants, not equal-timestamp sort order. An unmatched observation
    # witnesses one PR at that instant, not its membership at later instants.
    by_pr = defaultdict(list)
    for row in transitions:
        by_pr[row["pr"]].append((instant(row["at"]), row["delta"]))
    bounds = defaultdict(lambda: [0, 0])  # departures, arrivals of qualified spans
    for rows in by_pr.values():
        if any(at is None for at, _ in rows):
            continue
        start = None
        for at, delta in sorted(rows, key=lambda event: (event[0], -event[1])):
            counts = bounds[at]  # retain even a point witness without a closed span
            if delta == 1:
                start = at
            elif start is not None:
                if start < at:
                    bounds[start][1] += 1
                    counts[0] += 1
                start = None
    depth = peak = 0
    for _, (leaves, joins) in sorted(bounds.items()):
        depth -= leaves
        peak = max(peak, depth + max(1, joins))
        depth += joins
    return peak


def _aggregate_metrics(
    normalized: dict[str, Any], complete: list[dict[str, Any]],
) -> dict[str, Any]:
    all_runs = [
        run
        for episode in normalized["episodes"]
        for run in episode["mergeGroupRuns"]
    ]
    unsuccessful = [
        run for run in all_runs if run.get("conclusion") not in (None, "", "success")
    ]
    unsuccessful_execution_seconds = 0.0
    for run in unsuccessful:
        required = run.get("requiredVerification")
        if required:
            value = seconds(required.get("startedAt"), required.get("completedAt"))
            if value is not None:
                unsuccessful_execution_seconds += value

    return {
        "queueDispatchSeconds": summary(row["queueDispatchSeconds"] for row in complete),
        "queueResidenceSeconds": summary(row["queueResidenceSeconds"] for row in complete),
        "endToEndQueueSeconds": summary(row["endToEndQueueSeconds"] for row in complete),
        "runnerWaitSeconds": summary(row["runnerWaitSeconds"] for row in complete),
        "verificationSeconds": summary(row["verificationSeconds"] for row in complete),
        "postVerificationMergeSeconds": summary(
            row["postVerificationMergeSeconds"] for row in complete
        ),
        "observedPeakQueueDepthLowerBound": _observed_peak_floor(normalized["queueTransitions"]),
        "requeues": sum(row["requeues"] for row in complete),
        "unsuccessfulMergeGroupRuns": len(unsuccessful),
        "unsuccessfulMergeGroupExecutionSeconds": round(
            unsuccessful_execution_seconds, 3
        ),
        "mergeGroupConclusionCounts": dict(
            sorted(Counter((run.get("conclusion") or "unknown") for run in all_runs).items())
        ),
    }


def project(normalized: dict[str, Any]) -> dict[str, Any]:
    observations = episode_metrics(normalized)
    complete = _attributed_episodes(observations)
    return {
        "schemaVersion": 2,
        "kind": "ordivon.queue-observation-projection",
        "authority": {
            "queue": "GitHub Merge Queue",
            "runs": "GitHub Actions",
            "projection": "tools/repo/queue_telemetry.py",
            "durableLocalQueueState": False,
            "diagnosisAuthority": False,
            "controlAuthority": False,
        },
        "coverage": {
            "repository": normalized["repository"],
            "mergedPullRequestsFetched": len(normalized["episodes"]),
            "queueAttributedPullRequests": len(complete),
            "mergeGroupRunsFetched": sum(
                len(episode["mergeGroupRuns"]) for episode in normalized["episodes"]
            ),
            "historicalDepthIsLowerBound": True,
            "requiredWorkflowPath": REQUIRED_WORKFLOW_PATH,
            "verificationDurationScope": "NAMED_JOB_ONLY_NOT_ALL_WORKFLOW_JOBS",
            "historyCoverage": "BOUNDED_NONATOMIC_PROVIDER_SAMPLE",
            "mergeGroupRunScope": "OBSERVED_REQUIRED_WORKFLOW_ONLY_NOT_ALL_QUEUE_CHECKS",
            "excludedUnqualifiedWorkflowRuns": normalized.get("excludedUnqualifiedWorkflowRuns", 0),
        },
        "episodes": normalized["episodes"],
        "episodeMetrics": observations,
        "metrics": _aggregate_metrics(normalized, complete),
    }


def analyze(snapshot: ProviderSnapshot) -> dict[str, Any]:
    return project(normalize(snapshot))


def snapshot_from_json(data: dict[str, Any]) -> ProviderSnapshot:
    return ProviderSnapshot(
        repository=data["repository"],
        pulls=data["pulls"],
        timelines=data["timelines"],
        merge_group_runs=data["merge_group_runs"],
        jobs=data["jobs"],
    )


def snapshot_to_json(snapshot: ProviderSnapshot) -> dict[str, Any]:
    return {
        "repository": snapshot.repository,
        "pulls": snapshot.pulls,
        "timelines": snapshot.timelines,
        "merge_group_runs": snapshot.merge_group_runs,
        "jobs": snapshot.jobs,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default="ordivon-org/ordivon")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--input", type=Path, help="analyze a saved provider snapshot")
    parser.add_argument("--snapshot-output", type=Path, help="save raw provider projection")
    parser.add_argument("--normalized-output", type=Path, help="save normalized observation set")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    if args.input:
        snapshot = snapshot_from_json(json.loads(args.input.read_text()))
    else:
        snapshot = Gh(args.repo).collect(args.limit)
    if args.snapshot_output:
        args.snapshot_output.write_text(
            json.dumps(snapshot_to_json(snapshot), indent=2) + "\n"
        )
    normalized = normalize(snapshot)
    if args.normalized_output:
        args.normalized_output.write_text(json.dumps(normalized, indent=2) + "\n")
    result = project(normalized)
    rendered = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.write_text(rendered)
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
