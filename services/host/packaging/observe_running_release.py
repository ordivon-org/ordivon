#!/usr/bin/env python3
"""Host release observation and explicitly bound native effect consumption."""

from __future__ import annotations

import argparse
import asyncio
import base64
import csv
import fcntl
import hashlib
import http.client
import importlib.metadata as metadata
import io
import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from mcp import Client
from verify_release import native_tool_contract_digest, verify_service_entrypoint
from verify_release_source import verify as verify_source

PREFIX = Path("/opt/ordivon/host-v2")
UNITS = ("ordivon-host-v2.service", "ordivon-host-v2-protected.service")
SHA = re.compile(r"[0-9a-f]{40}")
PROPERTIES = (
    "ActiveState", "SubState", "MainPID", "InvocationID", "ExecMainStartTimestampMonotonic", "Job"
)


def command(*args: str) -> str:
    return subprocess.run(
        args, check=True, text=True, capture_output=True, timeout=5
    ).stdout.strip()


def physical_snapshot() -> dict[str, Any]:
    pointer = PREFIX / "current"
    release = pointer.resolve(strict=True)
    if release.parent != PREFIX / "releases" or not SHA.fullmatch(release.name):
        raise ValueError("unrecognized release path")
    link = pointer.lstat()
    generations = []
    for unit in UNITS:
        fields = dict(
            line.split("=", 1) for line in command(
                "/usr/bin/systemctl", "show", unit,
                *("--property=" + key for key in PROPERTIES),
            ).splitlines()
        )
        if fields["ActiveState"] != "active" or fields["SubState"] != "running":
            raise ValueError("unit not running")
        pid = int(fields["MainPID"])
        if pid <= 0 or not re.fullmatch(r"[0-9a-f]{32}", fields["InvocationID"]):
            raise ValueError("native process generation unobservable")
        if int(fields["ExecMainStartTimestampMonotonic"]) <= 0:
            raise ValueError("native start time unobservable")
        if fields["Job"]:
            raise ValueError("native systemd job pending")
        process_release = (Path("/proc") / str(pid) / "cwd").resolve(strict=True)
        if process_release.parent != PREFIX / "releases" or not SHA.fullmatch(process_release.name):
            raise ValueError("process release unobservable")
        generations.append({"unit": unit, "release": process_release.name, **fields})
    return {
        "release": release.name,
        "pointer": [link.st_dev, link.st_ino, link.st_ctime_ns],
        "bootId": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "generations": generations,
    }


def snapshot() -> dict[str, Any]:
    result = physical_snapshot()
    if any(g["release"] != result["release"] for g in result["generations"]):
        raise ValueError("process source differs from current pointer")
    return result


def host_trees(repo: Path, *commits: str) -> dict[str, str]:
    """Resolve exact commit/tree pairs in one native Git read, without a cache."""
    unique = tuple(dict.fromkeys(commits))
    if not unique or not all(SHA.fullmatch(commit) for commit in unique):
        raise ValueError("full commit required")
    queries = "".join(f"{commit}^{{commit}}\n{commit}:services/host\n" for commit in unique)
    rows = subprocess.run(
        ["/usr/bin/git", "-C", str(repo), "cat-file", "--batch-check=%(objectname) %(objecttype)"],
        input=queries, check=True, text=True, capture_output=True, timeout=5,
    ).stdout.splitlines()
    if len(rows) != 2 * len(unique):
        raise ValueError("Git observation count differs")
    result = {}
    for i, commit in enumerate(unique):
        if rows[2 * i] != f"{commit} commit":
            raise ValueError("unresolved commit")
        tree, sep, kind = rows[2 * i + 1].partition(" ")
        if not sep or kind != "tree" or not SHA.fullmatch(tree):
            raise ValueError("unresolved Host tree")
        result[commit] = tree
    return result


def host_tree(repo: Path, commit: str) -> str:
    return host_trees(repo, commit)[commit]


async def local_contract() -> dict[str, Any]:
    async with Client(
        "http://127.0.0.1:8898/mcp", raise_exceptions=True, read_timeout_seconds=5
    ) as client:
        tools = await client.list_tools()
        status = await client.call_tool("host.status", {"detail": "integrity"})
        if status.is_error or not status.structured_content["doctor"]["healthy"]:
            raise ValueError("Host integrity not proven")
        return {
            "version": client.server_info.version if client.server_info else None,
            "toolCount": len(tools.tools),
            "digest": native_tool_contract_digest(tools.tools),
            "schema": status.structured_content["authority"]["journalSchema"],
        }


def protected_denial() -> bool:
    # Probe the existing protection boundary without credentials.
    conn = http.client.HTTPConnection("127.0.0.1", 19008, timeout=3)
    try:
        conn.request("POST", "/mcp", json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                       "clientInfo": {"name": "host-release-observer", "version": "1"}},
        }), {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
        return conn.getresponse().status in (401, 403)
    finally:
        conn.close()


async def observe(repo: Path, desired: str) -> dict[str, Any]:
    try:
        before = snapshot()
        trees = host_trees(repo, desired, before["release"])
        target_tree, live_tree = trees[desired], trees[before["release"]]
        manifest = json.loads(
            (PREFIX / "releases" / before["release"] / "mcp-surface.json").read_text()
        )
        contract = await local_contract()
        if (
            contract["version"] != manifest["packageVersion"]
            or contract["digest"] != manifest["contractDigest"]
            or contract["toolCount"] != len(manifest["tools"])
            or not protected_denial()
        ):
            raise ValueError("live protocol or protection boundary not established")
        if before != snapshot():
            raise ValueError("physical generation changed during observation")
        return {
            "status": "SOURCE_CURRENT" if target_tree == live_tree else "SOURCE_DRIFT",
            "desiredCommit": desired, "desiredHostTree": target_tree,
            "observedHostTree": live_tree, "physical": before, "localContract": contract,
            "protectedAnonymousDenied": True,
            "artifactQualification": "NOT_EVALUATED",
            "authenticatedExternalConsumer": "NOT_EVALUATED",
            "authorization": "NOT_EVALUATED",
        }
    except Exception as exc:
        # No authority inference or mutation from an unobservable result.
        return {"status": "UNKNOWN", "reason": type(exc).__name__}


async def next_effect(repo: Path, desired: str, previous: str) -> dict[str, Any]:
    """Observe a single next effect. Never treats a plan as authorization.

    The operator must independently qualify the target and execute its native
    installer/systemd effect through a durable Runtime Job. Unknown means only
    observe; do not retry a previously admitted effect from this projection.
    """
    try:
        if desired == previous or not SHA.fullmatch(previous):
            raise ValueError("distinct full previous release required")
        tree = host_trees(repo, desired, previous)[desired]
        before = physical_snapshot()
        pointer = before["release"]
        writer, reader = before["generations"]
        w, r = writer["release"], reader["release"]
        if {pointer, w, r} - {desired, previous}:
            raise ValueError("unqualified release in physical state")
        if pointer == previous:
            if (w, r) != (previous, previous):
                raise ValueError("pointer and process order inconsistent")
            action = "PREPARE_OR_ACTIVATE"
        elif r == previous:
            if w != previous:
                raise ValueError("writer ahead of reader")
            action = "RESTART_READER"
        elif not protected_denial():
            action = "OBSERVE_ONLY"
        elif w == previous:
            action = "RESTART_WRITER"
        else:
            live = await observe(repo, desired)
            action = "NOOP" if live["status"] == "SOURCE_CURRENT" else "OBSERVE_ONLY"
        if before != physical_snapshot():
            raise ValueError("generation changed during planning")
        return {
            "status": "OBSERVED", "nextEffect": action, "desiredCommit": desired,
            "desiredHostTree": tree, "physical": before,
            "artifactQualification": "NOT_EVALUATED",
            "authorization": "NOT_EVALUATED",
            "externalConsumer": "NOT_EVALUATED",
        }
    except Exception as exc:
        return {"status": "UNKNOWN", "nextEffect": "OBSERVE_ONLY", "reason": type(exc).__name__}


def unrecorded_environment(root: Path, recorded: set[str]) -> dict[str, Any]:
    """Include non-RECORD file bytes and link topology; never follow directory links."""
    rows = []
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            rows.append((relative, "symlink", os.readlink(path)))
        elif path.is_file():
            if relative not in recorded:
                rows.append((relative, "file", hashlib.sha256(path.read_bytes()).hexdigest()))
        elif not path.is_dir():
            raise ValueError("unobservable environment entry")
    return {
        "entryCount": len(rows),
        "digest": hashlib.sha256(
            json.dumps(sorted(rows), separators=(",", ":")).encode()
        ).hexdigest(),
    }


def installed_record_observation(uv: Path) -> dict[str, Any]:
    """Read current environment bytes; not retrospective build provenance."""
    root = Path(sys.prefix).resolve(strict=True)
    release = root.parent
    if root.name != ".venv" or release.parent != PREFIX / "releases":
        raise ValueError("must use installed release Python")
    rows = []
    names = set()
    unbound = 0
    for dist in metadata.distributions():
        name = dist.metadata["Name"]
        if name in names:
            raise ValueError("duplicate distribution")
        names.add(name)
        records = dist.read_text("RECORD")
        if not records:
            raise ValueError("missing distribution RECORD")
        for relative, digest, size in csv.reader(io.StringIO(records)):
            file = dist.locate_file(relative).resolve(strict=True)
            path = file.relative_to(root).as_posix()
            data = file.read_bytes()
            if digest:
                algorithm, expected = digest.split("=", 1)
                actual = base64.urlsafe_b64encode(
                    hashlib.new(algorithm, data).digest()
                ).decode().rstrip("=")
                if actual != expected or len(data) != int(size):
                    raise ValueError("installed RECORD mismatch")
            else:
                unbound += 1
            rows.append((name, dist.version, path, hashlib.sha256(data).hexdigest()))
    host = metadata.distribution("ordivon-host-v2")
    direct = json.loads(host.read_text("direct_url.json") or "{}")
    if direct.get("dir_info", {}).get("editable") is not False:
        raise ValueError("non-editable mode not proven")
    files = ("pyproject.toml", "uv.lock", "mise.toml", ".python-version")
    inputs = {name: hashlib.sha256((release / name).read_bytes()).hexdigest() for name in files}
    return {
        "release": release.name,
        "observedPython": platform.python_version(),
        "observedPythonSha256": hashlib.sha256(Path(sys.executable).resolve().read_bytes()).hexdigest(),
        "observedUv": command(str(uv.resolve(strict=True)), "--version"),
        "observedUvSha256": hashlib.sha256(uv.resolve(strict=True).read_bytes()).hexdigest(),
        "platform": platform.platform(), "installMode": "non-editable",
        "inputFiles": inputs, "distributionCount": len(names),
        "recordedFiles": len(rows), "unhashedRecordEntries": unbound,
        "recordedFileDigest": hashlib.sha256(json.dumps(sorted(rows), separators=(",", ":")).encode()).hexdigest(),
        "hostWheelMetadata": host.read_text("WHEEL"),
        "qualification": "NOT_EVALUATED",
        "buildTimeProvenance": "NOT_EVALUATED",
        "unrecordedFiles": unrecorded_environment(root, {row[2] for row in rows}),
    }


def artifact_observation_digest(artifact: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(artifact, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def effect_request_id(
    desired: str, previous: str, tree: str, artifact: str, effect: str,
) -> str:
    """Canonical Runtime admission key for one effect, not a new authorization."""
    if not all(SHA.fullmatch(value) for value in (desired, previous, tree)):
        raise ValueError("exact Git identities required")
    if not re.fullmatch(r"[0-9a-f]{64}", artifact):
        raise ValueError("exact artifact digest required")
    if effect not in ("RESTART_READER", "RESTART_WRITER", "NOOP"):
        raise ValueError("unsupported effect")
    body = json.dumps([desired, previous, tree, artifact, effect], separators=(",", ":"))
    return "host-release-effect-v1:" + hashlib.sha256(body.encode()).hexdigest()


async def resume_activated(
    repo: Path, desired: str, previous: str, expected_tree: str,
    expected_artifact: str, uv: Path, *, expected_effect: str = "NOOP",
    request_id: str | None = None,
) -> dict[str, Any]:
    """Consume one already-authorized activated release step using native privileges.

    Caller supplies independently approved source and artifact identities. The
    existing installer owns pointer publication. Never auto-admit a new target,
    grant privileges, or retry an ambiguous systemd dispatch.
    """
    submitted = None
    try:
        if host_tree(repo, desired) != expected_tree:
            raise ValueError("target tree differs")
        lock = PREFIX / ".release-install.lock"
        with os.fdopen(os.open(lock, os.O_RDWR | os.O_NOFOLLOW), "r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            first = await next_effect(repo, desired, previous)
            if first["status"] != "OBSERVED" or first["nextEffect"] == "OBSERVE_ONLY":
                return first
            if first["nextEffect"] == "PREPARE_OR_ACTIVATE":
                return {**first, "execution": "NATIVE_INSTALLER_REQUIRED"}
            artifact = installed_record_observation(uv)
            if artifact["release"] != desired or artifact_observation_digest(artifact) != expected_artifact:
                raise ValueError("target installed observation differs from qualification input")
            verify_source(repo, desired, PREFIX / "releases" / desired)
            verify_service_entrypoint(PREFIX / "releases" / desired / ".venv")
            plan = await next_effect(repo, desired, previous)
            if first != plan:
                raise ValueError("state changed before effect")
            if plan["nextEffect"] == "NOOP":
                return {**plan, "execution": "NOOP", "observedArtifactDigest": expected_artifact}
            if plan["nextEffect"] != expected_effect:
                return {**plan, "execution": "EFFECT_NOT_ADMITTED"}
            # The authenticated caller must admit exactly this key through Runtime,
            # and reconcile that Job before any further submission. This local
            # check is not evidence of admission or a grant of authority.
            key = effect_request_id(desired, previous, expected_tree, expected_artifact, expected_effect)
            if request_id != key:
                return {**plan, "execution": "EFFECT_NOT_ADMITTED"}
            unit = {"RESTART_READER": UNITS[1], "RESTART_WRITER": UNITS[0]}[expected_effect]
            # Record intent in durable caller stderr before the native effect.
            submitted = plan["nextEffect"]
            print(json.dumps({"effectIntent": submitted, "requestId": key, "physical": plan["physical"]}), flush=True, file=sys.stderr)
            try:
                command("/usr/bin/systemctl", "restart", "--no-block", unit)
            except (OSError, subprocess.SubprocessError):
                # A command error does not prove that the effect did not occur.
                pass
            for _ in range(20):
                now = await next_effect(repo, desired, previous)
                if now["status"] == "OBSERVED":
                    old = next(g for g in plan["physical"]["generations"] if g["unit"] == unit)
                    new = next(g for g in now["physical"]["generations"] if g["unit"] == unit)
                    if new["release"] == desired and new["InvocationID"] != old["InvocationID"]:
                        return {**now, "execution": "EFFECT_OBSERVED", "submittedEffect": submitted}
                await asyncio.sleep(0.5)
            return {"status": "UNKNOWN", "nextEffect": "OBSERVE_ONLY", "submittedEffect": submitted}
    except Exception as exc:
        return {"status": "UNKNOWN", "nextEffect": "OBSERVE_ONLY",
                "submittedEffect": submitted, "reason": type(exc).__name__}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--desired-commit", required=True)
    parser.add_argument("--previous-release")
    parser.add_argument("--artifact-uv", type=Path)
    parser.add_argument("--resume-activated", action="store_true")
    parser.add_argument("--expected-host-tree")
    parser.add_argument("--expected-artifact-observation")
    parser.add_argument("--expected-effect", choices=("NOOP", "RESTART_READER", "RESTART_WRITER"), default="NOOP")
    parser.add_argument("--effect-request-id")
    args = parser.parse_args()
    if args.resume_activated:
        if not all((args.previous_release, args.expected_host_tree,
                    args.expected_artifact_observation, args.artifact_uv)):
            parser.error("resume requires previous release and independent source/artifact inputs")
        result = asyncio.run(resume_activated(
            args.repo, args.desired_commit, args.previous_release, args.expected_host_tree,
            args.expected_artifact_observation, args.artifact_uv,
            expected_effect=args.expected_effect, request_id=args.effect_request_id,
        ))
    elif args.previous_release:
        result = asyncio.run(next_effect(args.repo, args.desired_commit, args.previous_release))
    else:
        result = asyncio.run(observe(args.repo, args.desired_commit))
    if args.artifact_uv and not args.resume_activated:
        try:
            result["artifactObservation"] = installed_record_observation(args.artifact_uv)
            result["artifactObservationDigest"] = artifact_observation_digest(result["artifactObservation"])
            if "physical" in result and result["physical"] != physical_snapshot():
                raise ValueError("generation changed during artifact observation")
        except Exception as exc:
            result["artifactObservation"] = {"status": "UNKNOWN", "reason": type(exc).__name__}
            result["status"] = "UNKNOWN"
            if "nextEffect" in result:
                result["nextEffect"] = "OBSERVE_ONLY"
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in ("SOURCE_CURRENT", "OBSERVED") else 3


if __name__ == "__main__":
    raise SystemExit(main())
