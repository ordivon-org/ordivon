#!/usr/bin/env python3
"""Read-only structural preflight for eventual Legacy provider retirement.

This command does not delete, disable, restart, or otherwise mutate Network state.
It answers only whether current source/runtime still depends on Legacy rollback
activation paths. Soak, cold-boot acceptance, and the final retirement decision
remain separate gates.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Iterable

LEGACY_UNITS = (
    "network-v2-browserless-wireguard.service",
    "network-v2-browserless-dns.service",
    "network-v2-browserless-provider-carrier.service",
    "network-v2-browserless-legacy-provider.target",
)
LEGACY_MARKERS = LEGACY_UNITS + (
    "browserless-provider-switch",
    "m4-owned-restore-legacy",
)
ROLLBACK_TASK_PREFIXES = (
    "consumer:browserless:provider-carrier:",
    "capability:gluetun:",
)
ACTIVATION = re.compile(r"\bsystemctl\s+(?:start|stop|restart|enable|disable)\b")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def add(blockers: list[dict[str, str]], code: str, path: str, detail: str) -> None:
    blockers.append({"code": code, "path": path, "detail": detail})


def current_consumer_files(root: Path) -> Iterable[Path]:
    consumers = root / "consumers"
    if not consumers.is_dir():
        return
    for consumer in consumers.iterdir():
        if not consumer.is_dir() or consumer.name == "browserless":
            continue
        systemd = consumer / "systemd"
        if systemd.is_dir():
            for path in systemd.rglob("*"):
                if path.is_file() and path.suffix in {".service", ".target", ".socket"}:
                    yield path
        ready = consumer / "ready.sh"
        if ready.is_file():
            yield ready
        acceptance = consumer / "acceptance"
        if acceptance.is_dir():
            for path in acceptance.rglob("*"):
                if path.is_file() and path.suffix in {".sh", ".py", ".json"}:
                    yield path


def task_blocks(taskfile: str) -> list[tuple[str, str]]:
    lines = taskfile.splitlines()
    starts: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        if line.startswith("  ") and not line.startswith("    ") and line.endswith(":"):
            starts.append((index, line[2:-1]))
    blocks: list[tuple[str, str]] = []
    for pos, (start, name) in enumerate(starts):
        end = starts[pos + 1][0] if pos + 1 < len(starts) else len(lines)
        blocks.append((name, "\n".join(lines[start:end])))
    return blocks


def source_preflight(root: Path) -> tuple[list[dict[str, str]], list[str]]:
    blockers: list[dict[str, str]] = []
    cleanup: set[str] = set()

    registry_path = root / "providers" / "surfshark" / "config" / "carrier-realizations.json"
    try:
        registry = json.loads(read(registry_path))
        realizations = {item.get("realizationId"): item for item in registry.get("realizations", [])}
        legacy = realizations.get("legacy-wireguard-r1", {})
        active = realizations.get("gluetun-v3.41.3-r1", {})
        valid = (
            registry.get("activeRealizationId") == "gluetun-v3.41.3-r1"
            and registry.get("rollbackRealizationIds") == ["legacy-wireguard-r1"]
            and registry.get("candidateRealizationIds") == []
            and legacy.get("standing") == "rollback"
            and active.get("standing") == "active"
        )
        if not valid:
            add(blockers, "realization-registry-not-retirement-ready",
                str(registry_path.relative_to(root)),
                "expected Gluetun active, Legacy rollback-only, and no candidate realization")
    except Exception as exc:
        add(blockers, "realization-registry-unreadable",
            str(registry_path.relative_to(root)), str(exc))

    target_path = root / "consumers" / "browserless" / "systemd" / "network-v2-browserless.target"
    try:
        target = read(target_path)
        leaked = [token for token in LEGACY_UNITS if token in target]
        if leaked:
            add(blockers, "compatibility-target-selects-legacy-provider",
                str(target_path.relative_to(root)), ",".join(leaked))
    except Exception as exc:
        add(blockers, "compatibility-target-unreadable",
            str(target_path.relative_to(root)), str(exc))

    for path in current_consumer_files(root):
        try:
            text = read(path)
        except Exception as exc:
            add(blockers, "current-consumer-file-unreadable",
                str(path.relative_to(root)), str(exc))
            continue
        refs = [token for token in LEGACY_UNITS if token in text]
        if refs:
            add(blockers, "current-consumer-legacy-dependency",
                str(path.relative_to(root)), ",".join(refs))

    task_path = root / "Taskfile.yml"
    try:
        task = read(task_path)
        for name, block in task_blocks(task):
            refs = [token for token in LEGACY_MARKERS if token in block]
            if "consumer:browserless:provider-carrier:" in block:
                refs.append("consumer:browserless:provider-carrier:*")
            if refs:
                cleanup.add(f"Taskfile.yml::{name}")
            if ACTIVATION.search(block):
                activated = [token for token in LEGACY_UNITS if token in block]
                if activated and not name.startswith(ROLLBACK_TASK_PREFIXES):
                    add(blockers, "current-task-legacy-activation",
                        f"Taskfile.yml::{name}", ",".join(activated))
    except Exception as exc:
        add(blockers, "taskfile-unreadable", "Taskfile.yml", str(exc))

    # These files are expected retirement cleanup surfaces, not current blockers.
    for relative in (
        "consumers/browserless/provider-switch.sh",
        "consumers/browserless/systemd/network-v2-browserless-wireguard.service",
        "consumers/browserless/systemd/network-v2-browserless-dns.service",
        "consumers/browserless/systemd/network-v2-browserless-provider-carrier.service",
        "capabilities/gluetun/m4-source/network-v2-browserless-legacy-provider.target",
        "capabilities/gluetun/m4-source/m4-owned-restore-legacy",
        "capabilities/gluetun/m4-source/network-v2-gluetun-legacy-restore.service",
    ):
        if (root / relative).exists():
            cleanup.add(relative)

    return blockers, sorted(cleanup)


def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False, timeout=30)


def live_preflight() -> list[dict[str, str]]:
    blockers: list[dict[str, str]] = []
    marker = Path("/etc/network-v2/gluetun/m4-owned-mode.selected")
    if not marker.exists():
        add(blockers, "live-owned-mode-selector-absent", str(marker), "Gluetun owned mode is not durably selected")

    for unit in (
        "network-v2-gluetun-owned.target",
        "network-v2-gluetun-owned.service",
        "network-v2-gluetun-owned-adapter.service",
    ):
        result = run(["/usr/bin/systemctl", "is-active", unit])
        if result.stdout.strip() != "active":
            add(blockers, "live-gluetun-unit-not-active", unit, result.stdout.strip() or result.stderr.strip() or f"rc={result.returncode}")

    for unit in LEGACY_UNITS[:3]:
        result = run(["/usr/bin/systemctl", "is-active", unit])
        if result.stdout.strip() == "active":
            add(blockers, "live-legacy-unit-active", unit, "Legacy rollback unit is active")

    legacy_target = run(["/usr/bin/systemctl", "is-enabled", "network-v2-browserless-legacy-provider.target"])
    if legacy_target.stdout.strip() == "enabled":
        add(blockers, "live-legacy-target-enabled",
            "network-v2-browserless-legacy-provider.target", "rollback target must remain disabled")

    ready = Path("/usr/local/libexec/network-v2/browserless-provider-carrier-ready")
    if not ready.is_file():
        add(blockers, "live-readiness-command-missing", str(ready), "mechanism-neutral readiness command missing")
    else:
        result = run([str(ready)])
        try:
            payload = json.loads(result.stdout.strip())
        except Exception:
            payload = {}
        if result.returncode != 0 or payload.get("standing") != "READY" or payload.get("mechanism") != "gluetun":
            add(blockers, "live-provider-not-gluetun-ready", str(ready),
                result.stdout.strip() or result.stderr.strip() or f"rc={result.returncode}")

    return blockers


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--source-only", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()

    source_blockers, cleanup = source_preflight(root)
    live_blockers: list[dict[str, str]] = [] if args.source_only else live_preflight()
    blockers = source_blockers + live_blockers

    if source_blockers:
        standing = "HOLD_DEPENDENCY"
    elif live_blockers:
        standing = "HOLD_LIVE_STATE"
    else:
        standing = "STRUCTURALLY_READY"

    payload = {
        "schemaVersion": 1,
        "kind": "ordivon.network-v2.legacy-retirement-preflight",
        "standing": standing,
        "sourceStanding": "READY" if not source_blockers else "HOLD",
        "liveStanding": "NOT_CHECKED" if args.source_only else ("READY" if not live_blockers else "HOLD"),
        "blockers": blockers,
        "cleanupRefs": cleanup,
        "nonClaims": [
            "does-not-delete-or-disable-anything",
            "does-not-authorize-retirement",
            "does-not-prove-soak",
            "does-not-prove-cold-boot",
            "does-not-refresh-generic-capability-evidence",
        ],
    }
    print(json.dumps(payload, separators=(",", ":"), sort_keys=True))
    return 0 if not blockers else 3


if __name__ == "__main__":
    sys.exit(main())
