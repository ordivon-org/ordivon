#!/usr/bin/env python3
"""Read-only update candidate discovery using installed native package tools.

This is not an upgrader: never invoke pacman -Syu, mise upgrade, podman
auto-update without --dry-run, nix flake update, or winget upgrade --all.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


def run_probe(command: list[str], *, cwd: str, timeout: int) -> dict[str, Any]:
    if shutil.which(command[0]) is None:
        return {"state": "missing", "items": [], "reason": "executable_not_found"}
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"state": "unknown", "items": [], "reason": "probe_timeout"}
    except OSError:
        return {"state": "unknown", "items": [], "reason": "probe_os_error"}
    return {"returncode": result.returncode, "stdout": result.stdout}


def normalize_arch(result: dict[str, Any]) -> dict[str, Any]:
    if "state" in result:
        return result
    code = result["returncode"]
    if code == 2:
        return {"state": "current", "items": []}
    if code != 0:
        return {"state": "unknown", "items": [], "reason": "checkupdates_exit_nonzero"}
    rows = []
    for line in result["stdout"].splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[-2] == "->":
            rows.append({"package": fields[0], "current": fields[-3], "latest": fields[-1]})
    if result["stdout"].strip() and not rows:
        return {"state": "unknown", "items": [], "reason": "checkupdates_unrecognized_output"}
    return {"state": "updates_available" if rows else "current", "items": rows}


def normalize_mise(result: dict[str, Any]) -> dict[str, Any]:
    if "state" in result:
        return result
    if result["returncode"] != 0:
        return {"state": "unknown", "items": [], "reason": "mise_outdated_exit_nonzero"}
    try:
        parsed = json.loads(result["stdout"])
        if not isinstance(parsed, dict):
            raise ValueError("unexpected type")
        rows = []
        for name, info in parsed.items():
            if not isinstance(info, dict):
                raise ValueError("bad tool entry")
            rows.append(
                {
                    "tool": name,
                    "current": str(info.get("current") or ""),
                    "latest": str(info.get("latest") or ""),
                    "requested": str(info.get("requested") or ""),
                }
            )
    except json.JSONDecodeError, ValueError, TypeError:
        return {"state": "unknown", "items": [], "reason": "mise_unrecognized_json"}
    return {"state": "updates_available" if rows else "current", "items": rows}


def normalize_podman(result: dict[str, Any]) -> dict[str, Any]:
    if "state" in result:
        return result
    if result["returncode"] != 0:
        return {"state": "unknown", "items": [], "reason": "podman_dry_run_failed"}
    try:
        payload = json.loads(result["stdout"]) if result["stdout"].strip() else []
        if not isinstance(payload, list):
            raise ValueError("expected list")
        rows = []
        for item in payload:
            if not isinstance(item, dict):
                raise ValueError("expected object")
            rows.append(
                {
                    "image": str(item.get("image") or item.get("Image") or ""),
                    "unit": str(item.get("unit") or item.get("Unit") or ""),
                    "status": str(item.get("updated") or item.get("Updated") or ""),
                }
            )
    except ValueError, json.JSONDecodeError:
        return {"state": "unknown", "items": [], "reason": "podman_unrecognized_json"}
    # Empty means no eligible auto-update containers, not every image is current.
    if not rows:
        return {"state": "no_eligible_containers", "items": []}
    return {"state": "candidates_inspected", "items": rows}


def collect(cwd: str, probe=run_probe) -> dict[str, Any]:
    checks = {
        "arch": normalize_arch(probe(["checkupdates", "--nocolor"], cwd=cwd, timeout=70)),
        "mise": normalize_mise(probe(["mise", "outdated", "--json"], cwd=cwd, timeout=75)),
        "podman": normalize_podman(
            probe(["podman", "auto-update", "--dry-run", "--format", "json"], cwd=cwd, timeout=75)
        ),
    }
    return {
        "schemaVersion": 1,
        "kind": "ordivon.workstation.update-candidates",
        "generatedAt": dt.datetime.now(dt.UTC).isoformat(),
        "source": "native-read-only-probes",
        "checks": checks,
        "effects": {"packagesUpgraded": 0, "containersRestarted": 0, "deploymentChanged": False},
    }


def store(report: dict[str, Any], output: Path) -> None:
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".update-candidates-", dir=output.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, output)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cwd", default="/root/projects/ordivon")
    parser.add_argument("--output", type=Path, help="Atomic local JSON evidence file")
    args = parser.parse_args(argv)
    report = collect(args.cwd)
    if args.output is None:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        store(report, args.output)
        print("Update candidate report written:", args.output)
        print(
            "Probe states:",
            ", ".join(f"{key}={check['state']}" for key, check in report["checks"].items()),
        )
    # A failed probe is UNKNOWN, not "no updates"; the JSON always preserves it.
    return 0


if __name__ == "__main__":
    sys.exit(main())
