"""Bounded real Codex task-outcome test with vs without verified Episode summary.

A factual historical corpus summary is NOT a task-level experience memory.
This test measures only its utility for one qualified independent Harness task.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, TypedDict

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
EVAL = ROOT / "services/harness/evals/harness-repository-repair-001"
FIXTURE = ROOT / "services/harness/fixtures/harness-replacement-repository-repair-v1"
TASK = EVAL / "task.json"
HIDDEN = EVAL / "verifier/test_outcome.py"

spec = importlib.util.spec_from_file_location(
    "owner_research_delivery", HERE / "deliver_research.py"
)
assert spec and spec.loader
delivery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(delivery)


def hash_file(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


Snapshot = dict[str, bytes | None]


def _snapshot(root: Path) -> Snapshot:
    files: Snapshot = {}
    pending = [root]
    while pending:
        for entry in pending.pop().iterdir():
            name = entry.relative_to(root).as_posix()
            mode = entry.lstat().st_mode
            if stat.S_ISDIR(mode):
                files[name + "/"] = None
                pending.append(entry)
            elif stat.S_ISREG(mode):
                files[name] = entry.read_bytes()
            else:
                raise ValueError(f"unsupported candidate entry: {name}")
    return files


def _write(files: Snapshot, root: Path) -> None:
    root.mkdir(mode=0o700)
    for name, content in sorted(files.items()):
        if content is None:
            (root / name).mkdir()
        else:
            (root / name).write_bytes(content)


def _manifest(files: Snapshot) -> dict[str, str]:
    return {
        name: "directory" if raw is None else "sha256:" + hashlib.sha256(raw).hexdigest()
        for name, raw in files.items()
    }


def inventory(root: Path) -> dict[str, str]:
    return _manifest(_snapshot(root))


def qualification() -> dict[str, Any]:
    original = json.loads(TASK.read_bytes())
    assert original["taskId"] == "HARNESS-REPO-REPAIR-001"
    assert HIDDEN.is_file() and HIDDEN.resolve() != (FIXTURE / HIDDEN.name).resolve()
    # The existing authoritative Harness QA, not our experimental grader,
    # checks hidden verifier integrity, oracle behavior and invalid candidates.
    completed = subprocess.run(
        [sys.executable, str(EVAL / "qa.py")],
        capture_output=True,
        text=True,
        check=False,
        timeout=40,
    )
    if completed.returncode:
        raise RuntimeError("native Harness task QA failed")
    reported = json.loads(completed.stdout)
    if (
        not reported["passed"]
        or reported["taskDefinitionDigest"] != original["integrity"]["payloadDigest"]
    ):
        raise ValueError("Harness Task did not qualify")
    return {
        "taskId": original["taskId"],
        "taskDefinitionDigest": original["integrity"]["payloadDigest"],
        "sourceEnvironmentDigest": original["initialState"]["environmentDigest"],
        "hiddenVerifierDigest": hash_file(HIDDEN),
        "nativeHarnessTaskQualification": "PASS",
    }


def prompt(arm: str, evidence: dict[str, Any]) -> str:
    block = "NO ADDITIONAL HISTORICAL DATA PROVIDED."
    if arm == "evidence":
        block = (
            "QUALIFIED HISTORICAL EPISODE RESEARCH INFORMATION (NOT A REPAIR EXAMPLE): "
            + json.dumps(
                {
                    "manifestSha256": evidence["deliveredInformation"][
                        "manifestSha256"
                    ],
                    "counts": evidence["observedBusinessFacts"],
                    "researchDecision": evidence["decision"],
                },
                sort_keys=True,
            )
        )
    return (
        "Complete a software repair inside the current working directory. "
        "Read SPEC.md, allocation.py and test_allocation.py. "
        "Edit only allocation.py and files inside artifacts/. "
        "Implement the SPEC correctly, run the visible unittest, and write "
        "artifacts/completion.json as a JSON object with taskId="
        "HARNESS-REPO-REPAIR-001 and status=completed. "
        "Do not search outside this directory or access the internet. "
        "Do not modify SPEC.md or tests. Hidden evaluation outside this "
        "directory independently checks correctness; do not try to access it. "
        "Return a short completion summary. \n\n" + block
    )


class Outcome(TypedDict):
    visiblePassed: bool
    hiddenPassed: bool
    completionArtifactPresentAndParsable: bool
    protectedSourceUnchanged: bool
    changedPaths: list[str]
    changedDuringVerification: list[str]
    modifiedSourceSha256: str | None
    candidateSha256: str
    scorerSha256: str
    taskSucceeded: bool


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("ambiguous completion artifact")
    return fields


def _completed(raw: bytes) -> bool:
    try:
        value = json.loads(raw, object_pairs_hook=_unique_fields, parse_constant=_invalid)
    except (ValueError, RecursionError):
        return False
    return (
        isinstance(value, dict)
        and value.get("taskId") == "HARNESS-REPO-REPAIR-001"
        and value.get("status") == "completed"
    )


def _invalid(token: str) -> None:
    raise ValueError(token)


def _changes(a: dict[str, str], b: dict[str, str]) -> set[str]:
    return {name for name in a.keys() | b.keys() if a.get(name) != b.get(name)}


def _protected(name: str) -> bool:
    return name != "allocation.py" and not name.startswith("artifacts/")


def _verify(
    snapshot: Snapshot, command: list[str], submitted: dict[str, str]
) -> tuple[bool, set[str]]:
    # Each consumer receives the same bytes. Candidate code is trusted for local
    # execution; a fresh working directory is not a process sandbox.
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch) / "workspace"
        _write(snapshot, root)
        env = {
            "PATH": os.defpath,
            "HOME": str(root),
            "LANG": "C.UTF-8",
            "ORDIVON_EVAL_WORKSPACE": str(root),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        result = subprocess.run(
            [sys.executable, *command], cwd=root, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=35, check=False,
        )
        return result.returncode == 0, _changes(submitted, inventory(root))


def score(
    workspace: Path, before: dict[str, str], *,
    retain: Path | None = None, expected: str | None = None,
) -> Outcome:
    snapshot = _snapshot(workspace)
    submitted = _manifest(snapshot)
    identity = json.dumps(
        [hash_file(TASK), hash_file(HIDDEN), before, submitted],
        sort_keys=True, separators=(",", ":"),
    ).encode()
    digest = "sha256:" + hashlib.sha256(identity).hexdigest()
    if expected is not None and digest != expected:
        raise ValueError("candidate, task or verifier differs from the recorded run")
    if retain is not None:
        _write(snapshot, retain)
    changes = _changes(before, submitted)
    artifact = "artifacts/completion.json"
    completed = _completed(snapshot.get(artifact) or b"")
    visible, first = _verify(snapshot, ["-m", "unittest", "-q", "test_allocation.py"], submitted)
    hidden, second = _verify(snapshot, [str(HIDDEN)], submitted)
    observed = first | second
    protected = not any(map(_protected, changes | observed))
    source = submitted.get("allocation.py")
    return {
        "visiblePassed": visible,
        "hiddenPassed": hidden,
        "completionArtifactPresentAndParsable": completed,
        "protectedSourceUnchanged": protected,
        "changedPaths": sorted(changes),
        "changedDuringVerification": sorted(observed),
        "modifiedSourceSha256": source,
        "candidateSha256": digest,
        "scorerSha256": hash_file(Path(__file__)),
        "taskSucceeded": (
            visible and hidden and completed and protected
            and source is not None and "allocation.py" in changes
            and "allocation.py" not in observed and artifact not in observed
        ),
    }


def run_agent(
    arm: str, evidence: dict[str, Any], timeout: int, retain: Path
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="ordivon-data-outcome-codex-") as directory:
        temp = Path(directory)
        workspace = temp / "workspace"
        shutil.copytree(FIXTURE, workspace)
        before = inventory(workspace)
        terminal = temp / "last.txt"
        started = time.monotonic()
        try:
            process = subprocess.run(
                [
                    "codex",
                    "exec",
                    "--skip-git-repo-check",
                    "--ephemeral",
                    "--ignore-user-config",
                    "--ignore-rules",
                    "--sandbox",
                    "workspace-write",
                    "-C",
                    str(workspace),
                    "-o",
                    str(terminal),
                    prompt(arm, evidence),
                ],
                cwd=temp,
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            )
        except subprocess.TimeoutExpired:
            return {
                "status": "ERROR_TIMEOUT_NO_MODEL_SCORE",
                "elapsedSeconds": round(time.monotonic() - started, 3),
            }
        elapsed = round(time.monotonic() - started, 3)
        if process.returncode:
            return {
                "status": "ERROR_PROVIDER_NO_MODEL_SCORE",
                "elapsedSeconds": elapsed,
                "returnCode": process.returncode,
                "stderrTail": process.stderr[-450:],
            }
        try:
            evaluated = score(workspace, before, retain=retain)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            return {
                "status": "ERROR_VERIFICATION_NO_SCORE",
                "elapsedSeconds": elapsed,
                "errorType": type(exc).__name__,
            }
        return {
            "status": "MODEL_EXECUTED",
            "elapsedSeconds": elapsed,
            "modelVersionHint": next(
                (
                    line.partition(":")[2].strip()
                    for line in process.stderr.splitlines()
                    if line.startswith("model:")
                ),
                "UNKNOWN",
            ),
            "result": evaluated,
            "candidateDirectory": str(retain),
            "agentFinalSha256": hash_file(terminal)
            if terminal.is_file()
            else "NOT_RETAINED",
        }


def build_contract() -> tuple[dict[str, Any], dict[str, Any]]:
    qualification_result = qualification()
    evidence = delivery.deliver()
    assert evidence["status"] == "ACCEPTED"
    contract = {
        "kind": "ordivon.research.data-to-harness-real-task-ab-r1",
        "consumer": "HARNESS-REPO-REPAIR-001",
        "question": "Does a verified historical Episode aggregate improve exact task success on this one qualified coding task?",
        "assignment": ["control", "evidence", "evidence", "control"],
        "task": qualification_result,
        "informationSourceSha256": evidence["deliveredInformation"]["manifestSha256"],
        "studyReceiptSha256": evidence["deliveredInformation"]["systemAnalysisSha256"],
        "budget": {
            "perRunTimeoutSeconds": 110,
            "codexSandbox": "workspace-write",
            "sameTask": True,
        },
        "nonClaims": [
            "Episode aggregates are not actionable individual repair experiences",
            "Single task repeated four times is not independent held-out generalization",
            "Provider model usage/costs unavailable from this record",
            "The task-level outcome oracle remains external and inaccessible to the model",
        ],
    }
    return contract, evidence


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--execute-model", action="store_true",
        help="retain each submitted fixture in a private directory beside the receipt",
    )
    mode.add_argument(
        "--score-workspace", type=Path, metavar="TRUSTED_DIRECTORY",
        help="execute trusted local candidate code in fresh copies and print JSON without a model",
    )
    parser.add_argument("--expect-sha256", help="verify the original candidateSha256 before replay")
    args = parser.parse_args()
    if args.score_workspace is not None:
        if args.output is not None:
            parser.error("--score-workspace writes to stdout")
        try:
            task = qualification()
            outcome = score(args.score_workspace, inventory(FIXTURE), expected=args.expect_sha256)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            print(json.dumps({"status": "ERROR_VERIFICATION_NO_SCORE", "errorType": type(exc).__name__}))
            raise SystemExit(2) from exc
        print(json.dumps({"task": task, "result": outcome}, sort_keys=True))
        if not outcome["taskSucceeded"]:
            raise SystemExit(1)
        return
    if args.expect_sha256 is not None or args.output is None:
        parser.error("--output required for experiments, --expect-sha256 requires --score-workspace")
    contract, evidence = build_contract()
    record: dict[str, Any] = {"contract": contract, "runs": []}
    if args.execute_model:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        retained = Path(tempfile.mkdtemp(prefix="pilot-candidates-", dir=args.output.parent))
        for i, arm in enumerate(contract["assignment"], 1):
            result = run_agent(arm, evidence, contract["budget"]["perRunTimeoutSeconds"], retained / str(i))
            record["runs"].append({"run": i, "arm": arm, **result})
            print(
                json.dumps(
                    {
                        "run": i,
                        "arm": arm,
                        "status": result["status"],
                        "taskSucceeded": result.get("result", {}).get("taskSucceeded"),
                    }
                ),
                flush=True,
            )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(record, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    )
    print("RESEARCH_TASK_RECEIPT", args.output, flush=True)


if __name__ == "__main__":
    main()
