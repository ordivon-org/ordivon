#!/usr/bin/env python3
"""Install and verify the production Agent Automation Temporal worker."""

from __future__ import annotations
import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Literal, TypedDict

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_SERVER = "temporal.service"
WORKER = "ordivon-agent-temporal-worker.service"
SYSTEMD = Path("/etc/systemd/system")
CONFIG = Path("/etc/ordivon/agent-automation-browserless.json")
VENV_PY = Path(
    "/root/.local/share/ordivon-workstation/temporal-agent-automation/py315-sqlite354-r20-httpx2-release/bin/python"
)
UV = Path("/usr/bin/uv")
REQUIREMENTS = ROOT / "config" / "agent-automation-temporal-requirements.txt"
TEMPORAL = Path("/opt/ordivon/external/temporal-cli/1.8.3/temporal")
TEMPORAL_SHA = "76aea8d71fafe2d39c1104bef3ce86c1600d9adbff79953d102f60e535ae1413"
PRODUCTION_ADDRESS = "127.0.0.1:17233"
RUNTIME_PACKAGES = ("temporalio", "rfc8785", "mcp", "httpx2", "psycopg")
RUNTIME_ENVIRONMENT = {"pythonVersion": "3.15.1", "sqliteVersion": "3.54.0"}


def expected_runtime_versions(requirements: Path | None = None) -> dict[str, str]:
    """Derive package versions from the one frozen installation input."""
    requirements = REQUIREMENTS if requirements is None else requirements
    if requirements.is_symlink() or not requirements.is_file():
        raise RuntimeError("Temporal exact dependency freeze is unavailable")
    versions: dict[str, str] = {}
    for raw in requirements.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, version = line.partition("==")
        if (
            not sep
            or name not in RUNTIME_PACKAGES
            or name in versions
            or not version
            or any(c.isspace() for c in line)
            or any(c in version for c in "<>=!~;#")
        ):
            raise RuntimeError("Temporal exact dependency freeze contains invalid requirement")
        versions[name] = version
    if set(versions) != set(RUNTIME_PACKAGES):
        raise RuntimeError("Temporal exact dependency freeze differs from runtime consumers")
    return {**versions, **RUNTIME_ENVIRONMENT}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def active(unit: str) -> bool:
    return (
        subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", unit], check=False).returncode
        == 0
    )


def cluster_health(address: str) -> bool:
    return (
        subprocess.run(
            [str(TEMPORAL), "operator", "cluster", "health", "--address", address],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=15,
        ).returncode
        == 0
    )


def runtime_version_probe() -> str:
    """One native import and metadata observation for both deployment gates."""
    return (
        "import importlib,importlib.metadata as m,json,sqlite3,sys;"
        f"names={list(RUNTIME_PACKAGES)!r};"
        "[importlib.import_module(n) for n in names];"
        "v={n:m.version(n) for n in names};"
        "v.update({'pythonVersion':sys.version.split()[0],'sqliteVersion':sqlite3.sqlite_version});"
        "print(json.dumps(v,sort_keys=True))"
    )


def runtime_versions() -> dict[str, str] | None:
    if not VENV_PY.is_file():
        return None
    code = runtime_version_probe()
    proc = subprocess.run(
        [str(VENV_PY), "-c", code],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if proc.returncode != 0:
        return None
    try:
        value = json.loads(proc.stdout.strip())
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def provision_runtime_dependencies() -> None:
    if not UV.is_file() or not REQUIREMENTS.is_file() or not VENV_PY.is_file():
        raise RuntimeError("Temporal worker dependency provisioning inputs are unavailable")
    subprocess.run(
        [str(UV), "pip", "install", "--python", str(VENV_PY), "-r", str(REQUIREMENTS)],
        check=True,
        timeout=180,
    )


class BoundWorkerRuntime(TypedDict):
    kind: Literal["bound"]
    pid: int
    invocationId: str
    interpreter: str


class MismatchedWorkerRuntime(TypedDict):
    kind: Literal["mismatch"]
    pid: int
    invocationId: str
    interpreter: str
    executableMatches: bool


class UnobservedWorkerRuntime(TypedDict):
    kind: Literal["unobserved"]
    reason: Literal["manager_unavailable", "inactive", "process_unavailable", "invocation_changed"]


WorkerRuntimeBinding = BoundWorkerRuntime | MismatchedWorkerRuntime | UnobservedWorkerRuntime


def worker_invocation() -> tuple[int, str] | None:
    try:
        observed = subprocess.run(
            ["/usr/bin/systemctl", "show", "--property=MainPID",
             "--property=InvocationID", WORKER],
            capture_output=True, text=True, check=False, timeout=10,
        )
        if observed.returncode:
            return None
        fields = dict(line.split("=", 1) for line in observed.stdout.splitlines())
        pid = int(fields["MainPID"])
        invocation = fields["InvocationID"]
        if pid < 0 or (pid and not invocation):
            return None
        return pid, invocation
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return None


def worker_runtime_binding() -> WorkerRuntimeBinding:
    # The interpreter installed at VENV_PY is not necessarily the running
    # systemd Worker. Observe the actual invocation and both process identities.
    first = worker_invocation()
    if first is None:
        return {"kind": "unobserved", "reason": "manager_unavailable"}
    pid, invocation = first
    if not pid:
        return {"kind": "unobserved", "reason": "inactive"}
    proc = Path("/proc") / str(pid)
    try:
        with (proc / "cmdline").open("rb") as stream:
            argv0, separator, _ = stream.read(4096).partition(b"\0")
        if not separator or not argv0:
            return {"kind": "unobserved", "reason": "process_unavailable"}
        interpreter = os.fsdecode(argv0)
        executable_matches = (proc / "exe").samefile(VENV_PY)
    except OSError:
        return {"kind": "unobserved", "reason": "process_unavailable"}
    if worker_invocation() != first:
        return {"kind": "unobserved", "reason": "invocation_changed"}
    identity = {"pid": pid, "invocationId": invocation, "interpreter": interpreter}
    if interpreter == str(VENV_PY) and executable_matches:
        return {"kind": "bound", **identity}
    return {"kind": "mismatch", **identity, "executableMatches": executable_matches}


def config_address() -> str | None:
    try:
        value = json.loads(CONFIG.read_text())
    except OSError, json.JSONDecodeError:
        return None
    address = value.get("temporalAddress") if isinstance(value, dict) else None
    return address if isinstance(address, str) else None


def plan() -> dict:
    source = ROOT / "systemd" / WORKER
    installed = SYSTEMD / WORKER
    observed_versions = runtime_versions()
    return {
        "schemaVersion": 1,
        "kind": "ordivon.temporal-agent-production-deployment-plan",
        "temporalBinaryValid": TEMPORAL.is_file() and sha(TEMPORAL) == TEMPORAL_SHA,
        "temporalSdkPresent": VENV_PY.is_file(),
        "runtimeVersions": observed_versions,
        "runtimeVersionsExact": observed_versions == expected_runtime_versions(),
        "browserlessConfigPresent": CONFIG.is_file(),
        "admissionAddress": config_address(),
        "productionCluster": {
            "address": PRODUCTION_ADDRESS,
            "healthy": cluster_health(PRODUCTION_ADDRESS),
        },
        "serverActive": active(PRODUCTION_SERVER),
        "worker": {
            "unit": WORKER,
            "installed": installed.is_file()
            and source.is_file()
            and installed.read_bytes() == source.read_bytes(),
            "active": active(WORKER),
            "runtimeBinding": worker_runtime_binding(),
        },
    }


def apply() -> dict:
    current = plan()
    if not current["temporalBinaryValid"]:
        raise RuntimeError("Temporal CLI exact binary is unavailable")
    if not current["temporalSdkPresent"]:
        raise RuntimeError("Temporal SDK venv is unavailable")
    if current["worker"]["active"] and current["worker"].get("runtimeBinding", {}).get("kind") != "bound":
        raise RuntimeError(
            "active Temporal worker uses another interpreter; require quiescent release activation"
        )
    # Never mutate importable packages under a currently polling Worker.
    # Stop and drain via the existing release admission fence first; otherwise
    # an in-place pip install can corrupt the live process and its recovery.
    if not current["runtimeVersionsExact"]:
        if current["worker"]["active"]:
            raise RuntimeError(
                "active Temporal worker uses older dependencies; require quiescent "
                "release activation before provisioning its runtime"
            )
        # A matching environment is already the desired state: never run pip
        # against the importable packages of a live worker just to verify it.
        provision_runtime_dependencies()
        current = plan()
    if not current["runtimeVersionsExact"]:
        raise RuntimeError(
            f"Temporal worker runtime versions differ from contract: {current['runtimeVersions']}"
        )
    if not current["browserlessConfigPresent"]:
        raise RuntimeError("Browserless config must be prepared first")
    if current["admissionAddress"] != PRODUCTION_ADDRESS:
        raise RuntimeError(f"Browserless config must point admissions at {PRODUCTION_ADDRESS}")
    if not current["productionCluster"]["healthy"] or not current["serverActive"]:
        raise RuntimeError("production Temporal cluster is unavailable")
    SYSTEMD.mkdir(parents=True, exist_ok=True)
    src = ROOT / "systemd" / WORKER
    dst = SYSTEMD / WORKER
    dst.write_bytes(src.read_bytes())
    os.chmod(dst, 0o644)
    subprocess.run(["/usr/bin/systemctl", "daemon-reload"], check=True)
    subprocess.run(["/usr/bin/systemctl", "enable", WORKER], check=True)
    subprocess.run(["/usr/bin/systemctl", "restart", WORKER], check=True)
    result = plan()
    if not result["worker"]["installed"] or not result["worker"]["active"]:
        raise RuntimeError("production Agent Automation Temporal worker did not converge")
    if result["worker"]["runtimeBinding"]["kind"] != "bound":
        raise RuntimeError("production Temporal worker interpreter differs from the candidate")
    return result


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    r = apply() if a.apply else plan()
    print(json.dumps(r, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
