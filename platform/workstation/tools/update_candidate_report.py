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
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal, TypedDict


def mise_lookup_failures(stderr: str) -> tuple[bool, list[str]]:
    """Read the native warning channel when mise's candidate JSON omits failed requests."""
    warning = re.compile(r"mise\s+WARN\s+", re.IGNORECASE)
    failed_request = re.compile(
        r"Error getting (?:latest version|outdated info) for (\S+):(?:\s|$)", re.IGNORECASE
    )
    unchecked = re.compile(r"Could not check [0-9]+ tools? for updates: (.+)$", re.IGNORECASE)
    had_failure = False
    tools: set[str] = set()
    # Error details can contain registry URLs and credentials. Preserve only
    # unambiguous tool keys, not the request version or the raw diagnostic.
    for line in re.sub(r"\x1b\[[0-9;]*m", "", stderr).splitlines():
        prefix = warning.match(line.strip())
        if not prefix:
            continue
        message = prefix.string[prefix.end() :]
        request = failed_request.match(message)
        summary = unchecked.match(message)
        if request:
            names = [request[1]]
        elif summary:
            names = summary[1].split(", ")
        else:
            had_failure |= message.lower().startswith(
                (
                    "error getting latest version for ",
                    "error getting outdated info for ",
                    "could not check ",
                    "error in parallel outdated version check:",
                    "failed to list all versions:",
                )
            )
            continue
        had_failure = True
        for name in names:
            if "://" in name:
                continue
            tool, separator, version = name.rpartition("@")
            if not separator or tool.endswith(":") or "/" in version:
                tool = name  # Legacy warning without a version, including npm:@scope/name.
            if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:+@-]*", tool):
                tools.add(tool)
    return had_failure, sorted(tools)


def run_probe(command: list[str], *, cwd: str, timeout: int, input_text: str | None = None) -> dict[str, Any]:
    if shutil.which(command[0]) is None:
        return {"state": "missing", "items": [], "reason": "executable_not_found"}
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            text=True,
            input=input_text,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"state": "unknown", "items": [], "reason": "probe_timeout"}
    except OSError:
        return {"state": "unknown", "items": [], "reason": "probe_os_error"}
    receipt: dict[str, Any] = {"returncode": result.returncode, "stdout": result.stdout}
    if command[0].rsplit("/", 1)[-1] == "mise" and command[1:2] == ["outdated"]:
        failed, tools = mise_lookup_failures(result.stderr)
        receipt.update(latest_lookup_failed=failed, unchecked_tools=tools)
    return receipt


def normalize_arch(result: dict[str, Any]) -> dict[str, Any]:
    if "state" in result:
        return result
    code = result["returncode"]
    lines = [line.split() for line in result["stdout"].splitlines() if line.strip()]
    if code == 2 and not lines:
        return {"state": "current", "items": []}
    if code not in (0, 2):
        return {"state": "unknown", "items": [], "reason": "checkupdates_exit_nonzero"}
    if code != 0 or not lines or any(len(row) != 4 or row[2] != "->" for row in lines):
        return {"state": "unknown", "items": [], "reason": "checkupdates_unrecognized_output"}
    return {
        "state": "updates_available",
        "items": [
            {"package": name, "current": current, "latest": latest}
            for name, current, _, latest in lines
        ],
    }


class MiseVersionIssue(TypedDict):
    tool: str
    reason: Literal[
        "invalid_entry",
        "missing_latest",
        "null_latest",
        "invalid_latest_type",
        "blank_latest",
        "latest_lookup_failed",
    ]
    observedType: str


def normalize_mise(result: dict[str, Any]) -> dict[str, Any]:
    if "state" in result:
        return result
    if result["returncode"] != 0:
        return {"state": "unknown", "items": [], "reason": "mise_outdated_exit_nonzero"}
    try:
        parsed = json.loads(result["stdout"])
        if not isinstance(parsed, dict):
            raise ValueError("unexpected type")
    except (json.JSONDecodeError, ValueError, TypeError):
        return {"state": "unknown", "items": [], "reason": "mise_unrecognized_json"}

    rows = []
    unchecked = set(result.get("unchecked_tools", []))
    issues: list[MiseVersionIssue] = [
        {"tool": tool, "reason": "latest_lookup_failed", "observedType": "stderr"}
        for tool in sorted(unchecked)
    ]
    for name, info in parsed.items():
        # Do not offer a conflicting positive row for the very same key.
        # Never infer that different keys (e.g. two providers' tools) alias.
        if name in unchecked:
            continue
        if not isinstance(info, dict):
            issues.append({"tool": name, "reason": "invalid_entry", "observedType": type(info).__name__})
            continue
        latest = info.get("latest")
        reason: Literal["missing_latest", "null_latest", "invalid_latest_type", "blank_latest"] | None = None
        if "latest" not in info:
            reason = "missing_latest"
        elif latest is None:
            reason = "null_latest"
        elif not isinstance(latest, str):
            reason = "invalid_latest_type"
        elif not latest.strip():
            reason = "blank_latest"
        if reason is not None:
            issues.append({"tool": name, "reason": reason, "observedType": type(latest).__name__})
            continue
        rows.append(
            {
                "tool": name,
                "current": str(info.get("current") or ""),
                "latest": latest,
                "requested": str(info.get("requested") or ""),
                "bump": str(info.get("bump") or ""),
            }
        )
    if result.get("latest_lookup_failed") or issues:
        return {
            "state": "partial" if rows else "unknown",
            "items": rows,
            "reason": (
                "mise_latest_lookup_failed"
                if result.get("latest_lookup_failed")
                else "mise_incomplete_version_evidence"
            ),
            **({"issues": issues} if issues else {}),
        }
    return {"state": "updates_available" if rows else "current", "items": rows}


def _mise_lookup_block(cwd: str, probe) -> dict[str, Any]:
    # Only a non-empty environment override is shared across projects.
    # Leave each scope's config to mise and let mise itself parse booleans.
    if not os.environ.get("MISE_OFFLINE"):
        return {}
    setting = probe(["mise", "settings", "get", "offline"], cwd=cwd, timeout=5)
    if "state" in setting:
        return setting
    value = setting.get("stdout")
    value = value.strip() if isinstance(value, str) else None
    if setting.get("returncode") != 0 or value not in ("true", "false"):
        return {"state": "unknown", "items": [], "reason": "mise_offline_setting_unavailable"}
    if value == "true":
        return {"state": "unknown", "items": [], "reason": "offline_lookup_disabled"}
    return {}


def check_global_cargo_hack(
    cwd: str, probe=run_probe, *, block: dict[str, Any] | None = None
) -> dict[str, Any]:
    if block is None:
        block = _mise_lookup_block(cwd, probe)
    if block:
        return block
    tool = "github:taiki-e/cargo-hack"
    found = probe(["mise", "ls", "--current", "--global", "--json", tool], cwd=cwd, timeout=8)
    if "state" in found:
        return found
    try:
        rows = json.loads(found["stdout"])
        if found["returncode"] or not isinstance(rows, list):
            raise ValueError
        if not rows:
            return {"state": "missing", "items": [], "reason": "no_global_mise_request"}
        (selected,) = rows
        if not isinstance(selected, dict) or selected.get("active") is not True:
            raise ValueError
        if selected.get("installed") is False:
            return {"state": "missing", "items": [], "reason": "global_mise_tool_not_installed"}
        current = selected["version"]
        if selected.get("installed") is not True or not isinstance(current, str) or not current.strip():
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return {"state": "unknown", "items": [], "reason": "invalid_global_mise_inventory"}
    result = normalize_mise(probe(["mise", "outdated", "--global", "--bump", "--json", tool], cwd=cwd, timeout=12))
    if any(row["tool"] != tool or row["current"] != current for row in result.get("items", [])):
        return {"state": "unknown", "items": [], "reason": "global_mise_inventory_mismatch"}
    return {**result, "installed": current}


def check_uv_browser_use(cwd: str, probe=run_probe) -> dict[str, Any]:
    if os.environ.get("UV_OFFLINE", "").lower() in {"1", "true", "yes", "on"}:
        return {"state": "unknown", "items": [], "reason": "offline_lookup_disabled"}
    tool = "browser-use"
    base = probe(["uv", "tool", "dir"], cwd=cwd, timeout=5)
    if "state" in base:
        return base
    where = base["stdout"].strip()
    if base["returncode"] or not Path(where).is_absolute() or "\n" in where:
        return {"state": "unknown", "items": [], "reason": "uv_tool_directory_unavailable"}
    python = str(Path(where) / tool / "bin/python")
    found = probe(["uv", "pip", "show", "--python", python, tool], cwd=cwd, timeout=8)
    if "state" in found:
        return found
    current = re.search(r"^Version: ([0-9][a-zA-Z0-9.!+_-]*)$", found["stdout"], re.MULTILINE)
    if found["returncode"] or "Name: browser-use" not in found["stdout"].splitlines() or not current:
        return {"state": "unknown", "items": [], "reason": "uv_tool_installation_not_observed"}
    version = current[1]
    # 'uv tool list --outdated' can silently return empty while offline.
    # Resolve this one wheel even when the installed version satisfies the requirement.
    resolved = probe(["uv", "pip", "compile", "-", "--no-deps", "--only-binary", ":all:",
                      "--prerelease", "disallow", "--refresh-package", tool, "--no-sources",
                      "--format", "pylock.toml", "--default-index", "https://pypi.org/simple",
                      "--python", python, "--quiet"], cwd=cwd, timeout=12,
                     input_text=f"{tool}>={version}\n")
    if "state" in resolved:
        return resolved
    try:
        (row,) = tomllib.loads(resolved["stdout"])["packages"]
        if resolved["returncode"] or row["name"] != tool or not isinstance(row["version"], str) or not row["version"].strip():
            raise ValueError
        latest = row["version"]
    except (AttributeError, KeyError, TypeError, ValueError):
        return {"state": "unknown", "items": [], "installed": version, "reason": "uv_stable_resolution_unavailable"}
    items = [] if latest == version else [{"tool": tool, "current": version, "latest": latest}]
    return {"state": "updates_available" if items else "current", "items": items, "installed": version}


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


def tracked_mise_scopes(cwd: str) -> list[str]:
    """Discover *tracked* mise config directories, without walking untracked trees."""
    try:
        result = subprocess.run(
            ["git", "-C", cwd, "ls-files", "-z"],
            capture_output=True,
            check=False,
            timeout=12,
        )
    except OSError, subprocess.TimeoutExpired:
        return []
    if result.returncode:
        return []
    paths = result.stdout.decode("utf-8", errors="replace").split("\0")
    return sorted(
        {
            str(Path(p).parent)
            for p in paths
            if p == "mise.toml"
            or p == ".mise.toml"
            or p.endswith("/mise.toml")
            or p.endswith("/.mise.toml")
        }
    )


def check_mise_scopes(
    cwd: str,
    scopes: list[str],
    probe=run_probe,
    *,
    block: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not scopes:
        return {
            "state": "unknown",
            "items": [],
            "scopes": [],
            "reason": "no_tracked_mise_configs",
        }
    # A hard bound ensures systemd TimeoutStartSec stays effective.
    # Every excess or failed scope is visible as coverage debt, not "current".
    checked = scopes[:64]
    if block is None:
        block = _mise_lookup_block(cwd, probe)

    def inspect(scope: str) -> dict[str, Any]:
        path = Path(cwd, scope)
        # Only repository-relative, pre-existing directories can be probed.
        if not path.is_dir() or not path.resolve().is_relative_to(Path(cwd).resolve()):
            return {"scope": scope, "state": "unknown", "items": [], "reason": "invalid_scope"}
        if block:
            return {"scope": scope, **block}
        result = normalize_mise(
            probe(
                ["mise", "outdated", "--bump", "--json", "--local"],
                cwd=str(path),
                timeout=12,
            )
        )
        return {"scope": scope, **result}

    with ThreadPoolExecutor(max_workers=4) as executor:
        details = list(executor.map(inspect, checked))

    items = [
        {"scope": detail["scope"], **item} for detail in details for item in detail.get("items", [])
    ]
    incomplete = len(scopes) > len(checked) or any(
        d["state"] not in ("current", "updates_available") for d in details
    )
    state = (
        "partial"
        if incomplete and any(d["state"] in ("current", "updates_available", "partial") for d in details)
        else "unknown"
        if incomplete
        else "updates_available"
        if items
        else "current"
    )
    probed = 0 if block else len(checked)
    return {
        "state": state,
        "items": items,
        "scopes": details,
        "scopesTotal": len(scopes),
        "scopesChecked": probed,
        "scopesUncovered": len(scopes) - probed,
    }


def source_snapshot(cwd: str) -> dict[str, str | bool | None]:
    """Bind the current tracked worktree to an exact Git commit, fail closed."""
    try:
        revision = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        status = subprocess.run(
            ["git", "-C", cwd, "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            check=False,
            timeout=12,
        )
    except OSError, subprocess.TimeoutExpired:
        return {"revision": None, "dirty": None}
    sha = revision.stdout.strip()
    if revision.returncode or len(sha) != 40 or not all(c in "0123456789abcdef" for c in sha):
        return {"revision": None, "dirty": None}
    return {
        "revision": sha,
        "dirty": bool(status.stdout) if status.returncode == 0 else None,
    }


def collect(
    cwd: str,
    probe=run_probe,
    *,
    mise_scopes: list[str] | None = None,
) -> dict[str, Any]:
    source_before = source_snapshot(cwd)
    scopes = tracked_mise_scopes(cwd) if mise_scopes is None else mise_scopes
    mise_block = _mise_lookup_block(cwd, probe)
    checks = {
        "arch": normalize_arch(probe(["checkupdates", "--nocolor"], cwd=cwd, timeout=70)),
        "mise": check_mise_scopes(cwd, scopes, probe=probe, block=mise_block),
        "globalCargoHack": check_global_cargo_hack(cwd, probe, block=mise_block),
        "uvBrowserUse": check_uv_browser_use(cwd, probe),
        "podman": normalize_podman(
            probe(["podman", "auto-update", "--dry-run", "--format", "json"], cwd=cwd, timeout=55)
        ),
    }
    source_after = source_snapshot(cwd)
    if (
        source_before["revision"] is None
        or source_after["revision"] is None
        or source_before["dirty"] is None
        or source_after["dirty"] is None
    ):
        source_standing = "unknown"
    elif (
        source_before["revision"] == source_after["revision"]
        and source_before["dirty"] is False
        and source_after["dirty"] is False
    ):
        source_standing = "stable"
    else:
        source_standing = "changed_or_dirty"

    return {
        "schemaVersion": 1,
        "kind": "ordivon.workstation.update-candidates",
        "generatedAt": dt.datetime.now(dt.UTC).isoformat(),
        "source": "native-read-only-probes",
        "sourceRevision": source_after["revision"] if source_standing == "stable" else None,
        "sourceRevisionBefore": source_before["revision"],
        "sourceRevisionAfter": source_after["revision"],
        "sourceStanding": source_standing,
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
