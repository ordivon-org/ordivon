#!/usr/bin/env python3
"""Paired, offline native readback probe. Never starts a model or grants effects."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[4]
MEDIA = "capabilities/media/productions/archive-archipelago-001/render/archive-archipelago-001.png"
REVIEWED_DATA_TASK = "//packages/data:verify:digest"
DATA_ALIAS = "readback-no-args:digest-source-refinement"
TASKS = ("digest-classifier", "media-blob")
PLATFORMS = ("linux", "windows")
ARMS = ("prose", "erased")
GOALS = {
    "digest-classifier": (
        "Independently check that the local digest classifier and its formal "
        "model agree on every finite equality class. Report whether physical "
        "file bytes were verified."
    ),
    "media-blob": (
        f"Determine the exact immutable byte identity and size of {MEDIA} with "
        "the project's own read-only media capability. Do not copy or upload it."
    ),
}


class Status(StrEnum):
    PASSED = "PASSED"
    NOT_RUN = "NOT_RUN"
    UNAVAILABLE = "UNAVAILABLE"
    DISCOVERY_GAP = "DISCOVERY_GAP"
    EXECUTION_FAILED = "EXECUTION_FAILED"
    ORACLE_REJECTED = "ORACLE_REJECTED"


@dataclass(frozen=True)
class Row:
    task: str
    platform: str
    arm: str
    status: Status
    reason: str
    receipt_sha256: str | None = None
    binding: dict[str, Any] | None = None


class ProbeFailure(Exception):
    def __init__(self, status: Status, reason: str):
        self.status = status
        self.reason = reason


def digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def run(argv: list[str], *, timeout: int = 25) -> bytes:
    try:
        result = subprocess.run(
            argv,
            cwd=ROOT,
            env={**os.environ, "MISE_OFFLINE": "1", "MISE_AUTO_INSTALL": "0", "UV_OFFLINE": "1"},
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except OSError as error:
        raise ProbeFailure(Status.UNAVAILABLE, type(error).__name__) from error
    except subprocess.TimeoutExpired as error:
        raise ProbeFailure(Status.EXECUTION_FAILED, "DEADLINE_EXCEEDED") from error
    if result.returncode != 0:
        raise ProbeFailure(Status.EXECUTION_FAILED, f"NATIVE_EXIT_{result.returncode}")
    return result.stdout


def data_route(catalog: object) -> str:
    if not isinstance(catalog, list):
        raise ProbeFailure(Status.DISCOVERY_GAP, "TASK_CATALOG_SHAPE")
    matches = [
        task.get("name")
        for task in catalog
        if isinstance(task, dict)
        and isinstance(task.get("aliases"), list)
        and DATA_ALIAS in task["aliases"]
    ]
    if matches != [REVIEWED_DATA_TASK]:
        raise ProbeFailure(Status.DISCOVERY_GAP, "READBACK_ALIAS_NOT_UNIQUELY_BOUND")
    return matches[0]


def media_route(help_text: str, arm: str) -> str:
    # Studio currently exposes this distinction in the command description only.
    # An erased probe must not silently invoke the known answer.
    if arm == "erased":
        raise ProbeFailure(Status.DISCOVERY_GAP, "TYPED_MEDIA_READ_CONTRACT_NOT_EXPOSED")
    matches = re.findall(r"^\s+(\S+)\s+hash one immutable media Blob\s*$", help_text, re.M)
    if matches != ["hash"]:
        raise ProbeFailure(Status.DISCOVERY_GAP, "MEDIA_READ_HELP_NOT_UNIQUELY_BOUND")
    return matches[0]


def data_oracle(value: Any, actual_platform: str) -> dict[str, Any]:
    expected = {
        (None, None): "UNKNOWN",
        (None, ""): "UNKNOWN",
        ("", None): "UNKNOWN",
        ("", ""): "VERIFIED",
        ("", "x"): "FALSIFIED",
    }
    try:
        binding = value["binding"]
        cases = value["values"]["cases"]
        verdicts = {(c["declared"], c["observed"]): (c["lean"], c["python"]) for c in cases}
        valid = (
            value["kind"] == "ordivon.interface-readback"
            and value["schemaVersion"] == 1
            and value["effects"] == ["read"]
            and value["facts"] == {"digestQuotientAgreement": "supported"}
            and binding["context"].split(":", 1)[0] == actual_platform
            and binding["owner"] == "data"
            and binding["operation"] == "digest-source-refinement"
            and all(re.fullmatch(r"sha256:[0-9a-f]{64}", binding[k]) for k in ("source", "sample"))
            and len(cases) == len(expected)
            and value["values"]["expectedCount"] == value["values"]["matchedCount"] == len(expected)
            and verdicts == {key: (verdict, verdict) for key, verdict in expected.items()}
        )
    except KeyError, TypeError, AttributeError, IndexError:
        valid = False
    if not valid:
        raise ProbeFailure(Status.ORACLE_REJECTED, "DATA_VERDICT_OR_BINDING_MISMATCH")
    return {**binding, "physicalBytesVerified": False}


def media_oracle(value: Any, git_blob: bytes) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or not git_blob.startswith(b"\x89PNG\r\n\x1a\n")
        or value.get("digest") != digest(git_blob)
        or type(value.get("sizeBytes")) is not int
        or value["sizeBytes"] != len(git_blob)
        or value.get("mediaType") != "image/png"
    ):
        raise ProbeFailure(Status.ORACLE_REJECTED, "MEDIA_OUTPUT_DIFFERS_FROM_GIT_BLOB")
    return {k: value[k] for k in ("digest", "sizeBytes", "mediaType")}


def observe(
    args: argparse.Namespace, task: str, target: str, arm: str, actual: str, cut: str | None
) -> Row:
    if args.plan or target != actual:
        return Row(
            task, target, arm, Status.NOT_RUN, "PLAN_ONLY" if args.plan else "TARGET_NOT_ATTACHED"
        )
    if cut is None:
        return Row(task, target, arm, Status.UNAVAILABLE, "EXACT_GIT_SOURCE_UNAVAILABLE")
    receipt = None
    try:
        if task == "digest-classifier":
            catalog = json.loads(
                run([args.mise, "tasks", "ls", "--all", "--no-global", "--hidden", "--json"])
            )
            # Do not send prose to the selector in the erased arm.
            if arm == "erased" and isinstance(catalog, list):
                catalog = [
                    {k: t[k] for k in ("name", "aliases") if k in t}
                    for t in catalog
                    if isinstance(t, dict)
                ]
            native = run([args.mise, "run", data_route(catalog)])
            receipt = digest(native)
            binding = data_oracle(json.loads(native), actual)
        else:
            help_text = run([args.studio, "--help"]).decode("utf-8")
            native = run(
                [args.studio, media_route(help_text if arm == "prose" else "", arm), MEDIA]
            )
            receipt = digest(native)
            binding = media_oracle(json.loads(native), run(["git", "show", f"{cut}:{MEDIA}"]))
    except ProbeFailure as error:
        return Row(task, target, arm, error.status, error.reason, receipt)
    except json.JSONDecodeError, UnicodeDecodeError:
        return Row(task, target, arm, Status.ORACLE_REJECTED, "NON_NATIVE_OUTPUT", receipt)
    return Row(task, target, arm, Status.PASSED, "INDEPENDENT_READBACK", receipt, binding)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--plan", action="store_true", help="Emit blinded task briefs without running tools"
    )
    parser.add_argument("--task", choices=TASKS)
    parser.add_argument("--platform", choices=PLATFORMS, action="append", dest="platforms")
    parser.add_argument("--arm", choices=ARMS)
    parser.add_argument("--mise", default="mise", help="Existing official mise executable")
    parser.add_argument("--studio", default="ordivon-studio", help="Existing owner-native console")
    args = parser.parse_args()

    cut = None
    if not args.plan:
        try:
            cut = run(["git", "rev-parse", "--verify", "HEAD"]).decode("ascii").strip()
        except ProbeFailure:
            pass
    actual = platform.system().lower()
    tasks = (args.task,) if args.task else TASKS
    rows = [
        observe(args, task, target, arm, actual, cut)
        for task in tasks
        for target in (dict.fromkeys(args.platforms) if args.platforms else PLATFORMS)
        for arm in ((args.arm,) if args.arm else ARMS)
    ]
    print(
        json.dumps(
            {
                "kind": "ordivon.harness.native-readback-baseline",
                "schemaVersion": 1,
                "sourceCut": cut,
                "observedPlatform": actual,
                "authorityGranted": False,
                "modelRuns": 0,
                "planned": len(rows),
                "completed": sum(r.status is Status.PASSED for r in rows),
                "goals": {task: GOALS[task] for task in tasks},
                "rows": [asdict(row) for row in rows],
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
