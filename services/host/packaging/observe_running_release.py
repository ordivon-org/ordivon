#!/usr/bin/env python3
"""Read-only Host source convergence witness; never grants deployment authority."""

from __future__ import annotations

import argparse
import asyncio
import http.client
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from mcp import Client
from verify_release import native_tool_contract_digest

PREFIX = Path("/opt/ordivon/host-v2")
UNITS = ("ordivon-host-v2.service", "ordivon-host-v2-protected.service")
SHA = re.compile(r"[0-9a-f]{40}")
PROPERTIES = (
    "ActiveState", "SubState", "MainPID", "InvocationID", "ExecMainStartTimestampMonotonic"
)


def command(*args: str) -> str:
    return subprocess.run(
        args, check=True, text=True, capture_output=True, timeout=5
    ).stdout.strip()


def snapshot() -> dict[str, Any]:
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
        if (Path("/proc") / str(pid) / "cwd").resolve(strict=True) != release:
            raise ValueError("process source differs from current pointer")
        generations.append({"unit": unit, **fields})
    return {
        "release": release.name,
        "pointer": [link.st_dev, link.st_ino, link.st_ctime_ns],
        "bootId": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "generations": generations,
    }


def host_tree(repo: Path, commit: str) -> str:
    if not SHA.fullmatch(commit):
        raise ValueError("full commit required")
    resolved = command("/usr/bin/git", "-C", str(repo), "rev-parse", "--verify", commit + "^{commit}")
    if resolved != commit:
        raise ValueError("unresolved commit")
    return command("/usr/bin/git", "-C", str(repo), "rev-parse", commit + ":services/host")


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
        target_tree = host_tree(repo, desired)
        before = snapshot()
        live_tree = host_tree(repo, before["release"])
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--desired-commit", required=True)
    args = parser.parse_args()
    result = asyncio.run(observe(args.repo, args.desired_commit))
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "SOURCE_CURRENT" else 3


if __name__ == "__main__":
    raise SystemExit(main())
