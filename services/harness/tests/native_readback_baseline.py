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
from collections.abc import Callable
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[3]
MEDIA = "capabilities/media/productions/archive-archipelago-001/render/archive-archipelago-001.png"
MEDIA_PRODUCTION = "archive-archipelago-001"
MEDIA_OUTPUT = "archive-archipelago-png"
MEDIA_CARRIER = "render/archive-archipelago-001.png"
MEDIA_SURFACE = "capabilities/media/scripts/studio-agent-surface.py"
MEDIA_ROOT = Path(MEDIA_SURFACE).parent.parent.as_posix()
REVIEWED_MEDIA_ACTION = "studio_production_context"
DATA_MANIFEST = "packages/data/mise.toml"
REVIEWED_DATA_TASK = f"//{Path(DATA_MANIFEST).parent.as_posix()}:verify:digest"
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


def advertised_read_route(
    records: object,
    *,
    arm: str,
    matches: Callable[[dict[str, Any]], bool],
    reviewed_name: str,
    failure_reason: str,
) -> str:
    """Select one native declaration; names and discovery never grant execution."""
    if not isinstance(records, list):
        raise ProbeFailure(Status.DISCOVERY_GAP, failure_reason)
    # Do not pass native shell bodies, aliases for managing effects, or task-help
    # content to the erased selector. Both sources retain their typed identity.
    exposed = {"name", "aliases", "inputSchema", "source"}
    if arm == "prose":
        exposed.add("description")
    selected = []
    for entry in records:
        if not isinstance(entry, dict):
            raise ProbeFailure(Status.DISCOVERY_GAP, failure_reason)
        view = {field: entry[field] for field in exposed & entry.keys()}
        if matches(view):
            selected.append(view.get("name"))
    if selected != [reviewed_name]:
        raise ProbeFailure(Status.DISCOVERY_GAP, failure_reason)
    return selected[0]


def data_route(catalog: object, arm: str = "erased") -> str:
    return advertised_read_route(
        catalog,
        arm=arm,
        matches=lambda item: (
            isinstance(item.get("aliases"), list)
            and DATA_ALIAS in item["aliases"]
            and isinstance(item.get("source"), str)
            and Path(item["source"]).resolve() == (ROOT / DATA_MANIFEST).resolve()
        ),
        reviewed_name=REVIEWED_DATA_TASK,
        failure_reason="READBACK_ALIAS_NOT_UNIQUELY_BOUND",
    )


def _production_reader(tool: dict[str, Any]) -> bool:
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict):
        return False
    properties = schema.get("properties")
    production_id = properties.get("productionId") if isinstance(properties, dict) else None
    return (
        isinstance(production_id, dict)
        and production_id.get("type") == "string"
        and schema.get("type") == "object"
        and schema.get("required") == ["productionId"]
        and schema.get("additionalProperties") is False
    )


def media_route(catalog: Any, arm: str = "erased") -> str:
    if (
        not isinstance(catalog, dict)
        or catalog.get("kind") != "ordivon.studio-agent-tool-surface"
        or catalog.get("domainId") != "domain:ordivon-studio"
    ):
        raise ProbeFailure(Status.DISCOVERY_GAP, "MEDIA_AGENT_SURFACE_SHAPE")
    return advertised_read_route(
        catalog.get("tools"),
        arm=arm,
        matches=_production_reader,
        reviewed_name=REVIEWED_MEDIA_ACTION,
        failure_reason="MEDIA_OUTPUT_READER_NOT_UNIQUELY_BOUND",
    )


def media_observation(result: Any, expected_path: Path) -> dict[str, Any]:
    try:
        byte_identity = result["outputByteIdentity"]
        matches = [r for r in byte_identity["observations"] if r["outputId"] == MEDIA_OUTPUT]
        if len(matches) != 1:
            raise ValueError("ambiguous or missing Output")
        row = matches[0]
        blob = row["observedBlob"]
        if (
            result["kind"] != "ordivon.studio.production-context"
            or result["schemaVersion"] != 1
            or result["production"]["id"] != MEDIA_PRODUCTION
            or byte_identity["publicationAuthorization"] != "not-evaluated"
            or row["outputCarrier"] != MEDIA_CARRIER
            or row["sourceSelection"] != "declared-local-output-carrier"
            or row["relation"] != "MATCHES_DECLARED_DIGEST"
            or not Path(row["selectedPath"]).is_absolute()
            or Path(row["selectedPath"]).resolve() != expected_path.resolve()
            or row["expectedBlobDigest"] != blob["digest"]
        ):
            raise ValueError("mismatched Output")
    except (KeyError, TypeError, ValueError, OSError) as error:
        raise ProbeFailure(
            Status.ORACLE_REJECTED, "MEDIA_OUTPUT_ID_CARRIER_OR_CHECKOUT_MISMATCH"
        ) from error
    return blob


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
            native = run([args.mise, "run", data_route(catalog, arm)])
            receipt = digest(native)
            binding = data_oracle(json.loads(native), actual)
        else:
            catalog = json.loads(run([args.studio_python, "-I", "-B", MEDIA_SURFACE]))
            run(["git", "diff", "--quiet", cut, "--", MEDIA_ROOT])
            native = run(
                [
                    args.studio_python,
                    "-I",
                    "-B",
                    MEDIA_SURFACE,
                    media_route(catalog, arm),
                    "--arguments",
                    json.dumps({"productionId": MEDIA_PRODUCTION}),
                ]
            )
            receipt = digest(native)
            run(["git", "diff", "--quiet", cut, "--", MEDIA_ROOT])
            binding = media_oracle(
                media_observation(json.loads(native), ROOT / MEDIA),
                run(["git", "show", f"{cut}:{MEDIA}"]),
            )
            binding.update(productionId=MEDIA_PRODUCTION, outputId=MEDIA_OUTPUT, sourceCut=cut)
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
    studio_venv_python = (
        ROOT / MEDIA_ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    parser.add_argument(
        "--studio-python",
        default=str(studio_venv_python),
        help="Python from the existing Studio locked environment; not automatically installed",
    )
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
