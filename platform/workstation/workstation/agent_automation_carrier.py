#!/usr/bin/env python3
"""Stable Workstation-native entrypoint for Agent Automation.

The installed /root/tools/bin copy is intentionally thin and Workstation-owned. Production
operations delegate to the exact immutable Agent Automation release. The operator surface always delegates to the exact immutable production release; development uses
source-native entrypoints instead. Admission fencing remains Workstation-stable across release cuts.
"""
from __future__ import annotations

import fcntl
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

DEFAULT_SOURCE_ROOT = Path("/opt/ordivon/agent-automation/current")
CONTROL_PYTHON = Path("/root/.local/share/ordivon-workstation/agent-automation-mcp-v1/.venv/bin/python")
ADMISSION_ROOT = Path("/root/.local/state/ordivon-workstation/agent-automation/state")
ADMISSION_LOCK = ADMISSION_ROOT / "release-admission.lock"
ADMISSION_CLOSED = ADMISSION_ROOT / "release-admission.closed.json"
PROVIDER_EFFECT_FREE_ACTIONS = frozenset({"census", "human-handoff", "provider-preflight", "doctor"})


def _action(argv: list[str]) -> str | None:
    index = 0
    while index < len(argv):
        value = argv[index]
        if value == "--config":
            index += 2
            continue
        if not value.startswith("-"):
            return value
        index += 1
    return None


def _requires_admission_fence(action: str | None) -> bool:
    # Fail closed: only actions explicitly proven free of provider-side effects may bypass the stable release fence.
# Some of these actions may still persist local observation metadata.
    return action not in PROVIDER_EFFECT_FREE_ACTIONS


@contextmanager
def _admission_read_lease(action: str | None):
    if action is None:
        yield
        return
    ADMISSION_ROOT.mkdir(parents=True, exist_ok=True)
    with ADMISSION_LOCK.open("a+") as handle:
        os.chmod(ADMISSION_LOCK, 0o600)
        fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
        try:
            if ADMISSION_CLOSED.exists():
                raise SystemExit(
                    "agent automation admission is HOLD_CLOSED for immutable release convergence; "
                    "observe/reconcile the release before admitting another provider-effect workflow"
                )
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def main() -> int:
    action = _action(sys.argv[1:])
    fenced_action = action if _requires_admission_fence(action) else None
    with _admission_read_lease(fenced_action):
        source_root = DEFAULT_SOURCE_ROOT.resolve()
        scripts = source_root / "scripts"
        facade = scripts / "agent_automation_browserless.py"
        if not facade.is_file():
            raise SystemExit(f"agent automation source facade unavailable: {facade}")
        if not CONTROL_PYTHON.is_file():
            raise SystemExit(f"agent automation control runtime unavailable: {CONTROL_PYTHON}")
        args = list(sys.argv[1:])
        if "--config" not in args:
            args[0:0] = ["--config", "/etc/ordivon/agent-automation-browserless.json"]
        # Keep this Workstation-stable parent alive for the full child process so its shared
        # admission flock cannot disappear across exec. The dependency-bearing facade runs in
        # the MCP control venv rather than inheriting whichever system Python invoked this tool.
        completed = subprocess.run([str(CONTROL_PYTHON), str(facade), *args], check=False)
        return int(completed.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
