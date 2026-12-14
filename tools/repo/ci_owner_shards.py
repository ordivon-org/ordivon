#!/usr/bin/env python3
"""GitHub Actions runner-shard projection over already admitted Owner queue tasks.

This does NOT select, add, downgrade, or delete an Owner verification.
It partitions the existing canonical directed-consumer closure for isolated
GitHub runners, each of which executes actual native mise tasks.
"""

from __future__ import annotations

import argparse
import json
import tomllib
from collections import Counter
from pathlib import Path

import affected_owners

MAX_SHARDS = 4

# Measured GitHub Actions 42452651529, 2026-11-08. These are placement
# hints only, not admission, status, proof, or consumer correctness data.
# Unknown and newly registered Owner tasks use the same conservative weight.
HISTORICAL_SECONDS = {
    "runtime:verify": 285,
    "game:verify": 238,
    "finance:verify": 89,
    "harness:queue": 79,
    "host:queue": 54,
    "composition:verify": 29,
    "network:ci": 21,
}
DEFAULT_SECONDS = 12


def root_delegates() -> dict[str, str]:
    """Unambiguous single-target root wrappers, without any other behavior."""
    with (Path(__file__).resolve().parents[2] / "mise.toml").open("rb") as stream:
        declared = tomllib.load(stream)["tasks"]
    delegates = {}
    for name, row in declared.items():
        match row:
            case {"depends": [str(target)]} if len(row) == 1 and target.startswith("//"):
                delegates[name] = target
    counts = Counter(delegates.values())
    return {name: target for name, target in delegates.items() if counts[target] == 1}


def placement_seconds(tasks: list[str]) -> dict[str, int]:
    weights = {task: HISTORICAL_SECONDS.get(task, DEFAULT_SECONDS) for task in tasks}
    if any(task.startswith("//") for task in tasks):
        for name, target in root_delegates().items():
            if target in weights and name in HISTORICAL_SECONDS and target not in HISTORICAL_SECONDS:
                weights[target] = HISTORICAL_SECONDS[name]
    return weights


def validate_current(tasks: list[str]) -> None:
    if not isinstance(tasks, list) or not all(isinstance(task, str) for task in tasks):
        raise ValueError("invalid selected verification task")
    canonical = {project.queue_task for project in affected_owners.projects_for_tasks(tasks)}
    if set(tasks) - canonical - {"formal:verify"}:
        raise ValueError("unknown selected verification task")


def shard_queue(
    tasks: list[str],
    count: int = MAX_SHARDS,
    *,
    task_weights: dict[str, int] | None = None,
) -> dict[str, object]:
    validate_current(tasks)
    return partition(tasks, count, task_weights=task_weights)


def partition(
    tasks: list[str], count: int, *, task_weights: dict[str, int] | None,
) -> dict[str, object]:
    """LPT arithmetic only. Callers qualify current tasks or archived labels."""
    if not 1 <= count <= MAX_SHARDS:
        raise ValueError("invalid CI shard count")
    if len(tasks) != len(set(tasks)):
        raise ValueError("duplicate selected Owner verification task")
    # Formal is already executed by the source-qualified dedicated step in
    # the root preflight job: it must never silently run a second time.
    owners = [task for task in tasks if task != "formal:verify"]
    # The production caller continues to use the historical placement hints.
    # An explicit scenario is complete and exact; never impute missing costs.
    if task_weights is None:
        weights = placement_seconds(owners)
    else:
        if (
            not isinstance(task_weights, dict)
            or set(task_weights) != set(owners)
            or any(type(v) is not int or v <= 0 for v in task_weights.values())
        ):
            raise ValueError("explicit task weights must exactly cover selected Owners with positive integers")
        weights = task_weights
    # Classic Longest Processing Time (LPT) greedy bin packing: the few
    # measured slow owners start independently, while light owners fill
    # lower-load runners. This changes placement ONLY, not task selection.
    lanes: list[list[str]] = [[] for _ in range(count)]
    loads = [0] * count
    for task in sorted(
        owners,
        key=lambda candidate: (
            -weights[candidate],
            candidate,
        ),
    ):
        index = min(range(count), key=lambda lane: (loads[lane], lane))
        lanes[index].append(task)
        loads[index] += weights[task]
    included = [
        {"shard": index, "tasks": lane} for index, lane in enumerate(lanes) if lane
    ]
    # Always run an empty, successful sentinel when no owner is selected,
    # so the stable root-verification aggregate never disappears.
    if not included:
        included = [{"shard": 0, "tasks": []}]
    output = [task for row in included for task in row["tasks"]]
    if len(output) != len(owners) or set(output) != set(owners):
        raise ValueError("CI matrix does not preserve the selected task set")
    return {"include": included}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tasks_file", type=Path)
    args = parser.parse_args()
    items = args.tasks_file.read_text(encoding="utf-8").splitlines()
    if items == [""]:
        items = []
    print(json.dumps(shard_queue(items), separators=(",", ":"), sort_keys=True))


if __name__ == "__main__":
    main()
