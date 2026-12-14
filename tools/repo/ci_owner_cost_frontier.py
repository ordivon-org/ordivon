#!/usr/bin/env python3
"""Read-only cost scenarios over the native LPT sharder.

No scheduling effects, task selection, evidence promotion, or automatic
historical-weight replacement. Costs are explicit integer milliseconds.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import affected_owners
from ci_owner_shards import MAX_SHARDS, partition, root_tasks, validate_current
from ci_owner_task_observation import _unique_object


def dominates(left: dict, right: dict) -> bool:
    a, b = left["modeledLatencyMs"], left["modeledTotalMs"]
    c, d = right["modeledLatencyMs"], right["modeledTotalMs"]
    return a <= c and b <= d and (a < c or b < d)


def cost_frontier(
    tasks: list[str], task_milliseconds: dict[str, int], fixed_milliseconds: int,
) -> dict:
    """Enumerate nondominated *LPT candidates*, not all optimal partitions.

    Assumes identical runners, constant per-active-lane overhead, zero
    queue wait, additive task costs, and no inter-task cache interaction.
    An empty Owner selection has no active lane; its matrix sentinel is
    preserved for representation compatibility, not counted as execution.
    """
    if not isinstance(tasks, list) or not all(isinstance(task, str) for task in tasks):
        raise ValueError("tasks must be a list of strings")
    if type(fixed_milliseconds) is not int or fixed_milliseconds < 0:
        raise ValueError("fixed overhead must be a nonnegative integer")
    if not isinstance(task_milliseconds, dict):
        raise ValueError("explicit task costs required")
    # Resolve retired root labels for identity checks only. Keep the observed
    # labels, explicit costs and tie order in the historical scenario.
    labels = {t for t in tasks if not t.startswith("//")} - {"formal:verify"}
    declared = root_tasks() if labels else {}
    delegates = affected_owners.root_delegates(declared)
    for name, row in declared.items():
        if not isinstance(row, dict) or "alias" not in row:
            continue
        aliases = row["alias"]
        if isinstance(aliases, str):
            aliases = [aliases]
        if not isinstance(aliases, list) or not all(isinstance(a, str) for a in aliases):
            raise ValueError("invalid root Mise aliases")
        for alias in aliases:
            if alias in labels:
                if alias in declared or alias in delegates:
                    raise ValueError("ambiguous measured verification task")
                delegates[alias] = name
    current = [delegates.get(t, t) if t in labels else t for t in tasks]
    validate_current(current)
    if len(current) != len(set(current)):
        raise ValueError("duplicate measured verification task")
    baseline = partition(tasks, 1, task_weights=task_milliseconds)
    n = sum(len(row["tasks"]) for row in baseline["include"])
    rows = []
    for cap in range(1, max(1, min(n, MAX_SHARDS)) + 1):
        matrix = baseline if cap == 1 else partition(tasks, cap, task_weights=task_milliseconds)
        work = [sum(task_milliseconds[t] for t in row["tasks"])
                for row in matrix["include"] if row["tasks"]]
        rows.append({
            "cap": cap,
            "activeLanes": len(work),
            "laneWorkMs": work,
            "modeledLatencyMs": max(work) + fixed_milliseconds if work else 0,
            "modeledTotalMs": sum(work) + len(work) * fixed_milliseconds,
            "matrix": matrix,
        })
    return {
        "scope": "ADVISORY_LPT_SCENARIO_NOT_DISPATCH",
        "assumptions": [
            "homogeneous-runners", "constant-fixed-overhead", "zero-queue-wait",
            "additive-task-cost", "no-inter-task-cache-interaction",
            "formal-excluded",
        ],
        "taskMilliseconds": dict(sorted(task_milliseconds.items())),
        "fixedMilliseconds": fixed_milliseconds,
        "candidates": rows,
        "frontierCaps": [row["cap"] for row in rows
                         if not any(dominates(other, row) for other in rows)],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", type=Path)
    args = parser.parse_args()
    with args.scenario.open(encoding="utf-8") as stream:
        scenario = json.load(stream, object_pairs_hook=_unique_object)
    if not isinstance(scenario, dict) or set(scenario) != {
        "tasks", "taskMilliseconds", "fixedMilliseconds"
    }:
        raise ValueError("scenario must explicitly declare tasks, costs and overhead")
    print(json.dumps(cost_frontier(
        scenario["tasks"], scenario["taskMilliseconds"], scenario["fixedMilliseconds"]
    ), sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
