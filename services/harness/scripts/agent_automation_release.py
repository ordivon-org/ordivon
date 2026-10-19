#!/usr/bin/env python3
"""Immutable source release + quiescent production activation for Agent Automation."""

from __future__ import annotations
import argparse
import fcntl
import hashlib
import io
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import tarfile
import tempfile
import re
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

SOURCE_REPO = Path("/root/projects/ordivon")
SOURCE_SUBTREE = Path("services/harness")
RELEASE_ROOT = Path("/opt/ordivon/agent-automation/releases")
CURRENT = Path("/opt/ordivon/agent-automation/current")
TEMPORAL = Path("/opt/ordivon/external/temporal-cli/1.8.3/temporal")
TEMPORAL_ADDRESS = "127.0.0.1:17233"
MCP_PY = Path("/root/.local/share/ordivon-workstation/agent-automation-mcp-v1/.venv/bin/python")
WORKER_PY = Path(
    "/root/.local/share/ordivon-workstation/temporal-agent-automation/.venv/bin/python"
)
BROWSER_SECURITY_PY = Path(
    "/root/.local/share/ordivon-workstation/conversation-relay-playwright-r4/.venv/bin/python"
)
SECURITY_ROOT = Path(
    os.environ.get("ORDIVON_SECURITY_ROOT", "/root/projects/ordivon/platform/security")
).resolve()
MCP_UNIT = "ordivon-agent-automation-mcp.service"
WORKER_UNIT = "ordivon-agent-temporal-worker.service"
SYSTEMD = Path("/etc/systemd/system")
CONFIG = Path("/etc/ordivon/agent-automation-browserless.json")
OPERATOR_CLI = Path("/root/tools/bin/agent-automation")
WINDOWS_USER_BROWSER_DRIVER = Path(
    "/mnt/c/ProgramData/Ordivon/chat-ingress/windows_user_browser_chatgpt.ps1"
)
WINDOWS_USER_BROWSER_RELEASE_DRIVER = Path("scripts/windows_user_browser_chatgpt.ps1")
WINDOWS_REAL_CHROME_BROWSER_HARNESS_CARRIER = Path(
    "/mnt/c/ProgramData/Ordivon/chat-ingress/windows_real_chrome_browser_harness_carrier.ps1"
)
WINDOWS_REAL_CHROME_BROWSER_HARNESS_RELEASE_CARRIER = Path(
    "scripts/windows_real_chrome_browser_harness_carrier.ps1"
)
MARKER = ".ordivon-agent-automation-release.json"
PROVIDER_POLICY_REL = Path("scripts/provider_boundary_diagnosis.py")
ADMISSION_ROOT = Path("/root/.local/state/ordivon-workstation/agent-automation/state")
ADMISSION_LOCK = ADMISSION_ROOT / "release-admission.lock"
ADMISSION_CLOSED = ADMISSION_ROOT / "release-admission.closed.json"
RELEASE_PATHS = (
    "config/agent-automation.toml",
    "config/agent-automation-mcp-requirements.txt",
    "config/agent-automation-temporal-requirements.txt",
    "config/browser-capability-routes.json",
    "config/browser-control-port.json",
    "containers/ordivon-browserless@.container",
    "schemas/agent-automation/campaign-spec-v2.schema.json",
    "scripts/agent_automation_browserless.py",
    "scripts/agent_automation_browserless_effects.py",
    "scripts/agent_automation_mcp.py",
    "scripts/agent_automation_mcp_deploy.py",
    "scripts/agent_automation_registry.py",
    "scripts/agent_automation_release.py",
    "scripts/browser_use_browserless.py",
    "scripts/browser_use_daemon_owner.py",
    "scripts/browser_capability_router.py",
    "scripts/browser_control_port.py",
    "scripts/browser_harness_windows_real_chrome.py",
    "scripts/browser_security_witness_source.py",
    "scripts/browser_security_pool_runner.py",
    "scripts/browser_security_browserless_canary.py",
    "scripts/browserless_image_promotion.py",
    "scripts/browserless_display_auth.py",
    "scripts/browserless_idle_reaper.py",
    "scripts/browserless_human_handoff.py",
    "scripts/browserless_human_interaction.py",
    "scripts/browserless_materialization_target.py",
    "scripts/browserless_podman_deploy.py",
    "scripts/browserless_substrate.py",
    "scripts/playwright_browserless_binding_reconcile.py",
    "scripts/playwright_browserless_chatgpt_submit.py",
    "scripts/playwright_browserless_conversation_output.py",
    "scripts/playwright_browserless_human_resume.py",
    "scripts/playwright_browserless_provider_preflight.py",
    "scripts/playwright_browserless_session_repair.py",
    "scripts/playwright_browserless_turn_once.py",
    "scripts/playwright_cft_chatgpt_resume.py",
    "scripts/provider_boundary_diagnosis.py",
    "scripts/temporal_agent_automation.py",
    "scripts/temporal_agent_automation_deploy.py",
    "scripts/temporal_agent_automation_launch.py",
    "scripts/temporal_agent_automation_worker.py",
    "scripts/campaign_materialization.py",
    "scripts/chatgpt_provider_gate.py",
    "scripts/chatgpt_provider_resource.py",
    "scripts/chatgpt_conversation_discovery.py",
    "scripts/cft_human_session.py",
    "scripts/cft_human_materialization.py",
    "scripts/cft_human_session_auth.py",
    "scripts/cft_human_session_deploy.py",
    "config/browserless-playwright-requirements.txt",
    "scripts/conversation_relay_carrier.py",
    "scripts/sqlite_conversation_materializer.py",
    "scripts/materialization_reconciliation_archive.py",
    "scripts/sqlite_conversation_binding.py",
    "scripts/sqlite_wake_turn_map.py",
    "scripts/standard_identifiers.py",
    "scripts/windows_user_browser_materialization_target.py",
    "scripts/windows_user_browser_chatgpt.ps1",
    "scripts/windows_real_chrome_browser_harness_carrier.ps1",
    "src/anc_canonical",
    "src/ordivon_harness/__init__.py",
    "src/ordivon_harness/version.py",
    "src/ordivon_harness/ordivon/__init__.py",
    "src/ordivon_harness/ordivon/tool_errors.py",
    "src/ordivon_harness/mcp_http_client.py",
    "src/ordivon_harness/gateway_execution_port.py",
    "src/ordivon_harness/user_browser_gateway.py",
    "systemd/ordivon-agent-automation-mcp.service",
    "systemd/ordivon-agent-temporal-worker.service",
    "systemd/ordivon-cft-human-session@.target",
    "systemd/ordivon-cft-human-display@.service",
    "systemd/ordivon-cft-human-browser@.service",
    "systemd/ordivon-cft-human-vnc@.service",
    "systemd/ordivon-cft-human-web@.service",
    "systemd/ordivon-browser-agent.target",
    "systemd/ordivon-browser-use-daemon@.service",
    "systemd/ordivon-browserless-display@.service",
    "systemd/ordivon-browserless-idle-reaper.service",
    "systemd/ordivon-browserless-idle-reaper.timer",
    "systemd/ordivon-browserless-human-vnc@.service",
    "systemd/ordivon-browserless-human-web@.service",
    "systemd/ordivon-browserless-operator-proxy@.service",
)
GATE_SCHEMA_VERSION = 2
WORKER_RUNTIME_VERSIONS = {
    "temporalio": "1.32.0",
    "rfc8785": "0.1.4",
    "mcp": "2.2.0",
    "httpx": "0.28.1",
}
PLAYWRIGHT_RUNTIME_VERSIONS = {
    "playwright": "1.63.0",
    "rfc8785": "0.1.4",
}


class ReleaseError(RuntimeError):
    pass


def run(
    argv: list[str], *, check: bool = True, timeout: float = 30, env: dict[str, str] | None = None
):
    return subprocess.run(
        argv, capture_output=True, text=True, check=check, timeout=timeout, env=env
    )


def _materialization_ledger_paths(state_root: Path = ADMISSION_ROOT) -> tuple[Path, Path]:
    root = Path(state_root)
    if not root.is_absolute():
        raise ReleaseError("Agent Automation state root must be absolute for ledger migration")
    return root / "birth-ledger.sqlite", root / "materialization-ledger.sqlite"


def _materialization_ledger_snapshot(path: Path) -> dict:
    if not path.is_file():
        raise ReleaseError(f"materialization ledger is missing: {path}")
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        integrity = db.execute("PRAGMA integrity_check").fetchone()
        if integrity is None or integrity[0] != "ok":
            raise ReleaseError(f"materialization ledger integrity check failed: {path}")
        columns = [row[1] for row in db.execute("PRAGMA table_info(requests)")]
        expected = [
            "request_id",
            "request_digest",
            "request_json",
            "standing",
            "provider_coordinate",
            "evidence_digest",
            "detail",
            "effect_generation",
            "created_at_ms",
            "updated_at_ms",
        ]
        if columns != expected:
            raise ReleaseError(
                f"materialization ledger requests schema mismatch: {path}; observed={columns}"
            )
        rows = [
            list(row)
            for row in db.execute(
                """
                SELECT request_id,request_digest,request_json,standing,provider_coordinate,
                       evidence_digest,detail,effect_generation,created_at_ms,updated_at_ms
                FROM requests ORDER BY request_id
                """
            )
        ]
    finally:
        db.close()
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return {
        "requestCount": len(rows),
        "semanticDigest": "sha256:" + hashlib.sha256(payload).hexdigest(),
    }


def _fsync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def prepare_materialization_ledger_migration(state_root: Path = ADMISSION_ROOT) -> dict:
    legacy, current = _materialization_ledger_paths(state_root)
    legacy_exists = legacy.is_file()
    current_exists = current.is_file()

    if not legacy_exists and not current_exists:
        return {
            "schemaVersion": 1,
            "standing": "NOT_REQUIRED",
            "legacyPath": str(legacy),
            "currentPath": str(current),
            "createdCurrent": False,
            "requestCount": 0,
            "semanticDigest": None,
        }

    if current_exists and not legacy_exists:
        snapshot = _materialization_ledger_snapshot(current)
        return {
            "schemaVersion": 1,
            "standing": "ALREADY_CURRENT",
            "legacyPath": str(legacy),
            "currentPath": str(current),
            "createdCurrent": False,
            **snapshot,
        }

    assert legacy_exists
    legacy_snapshot = _materialization_ledger_snapshot(legacy)

    if current_exists:
        current_snapshot = _materialization_ledger_snapshot(current)
        if current_snapshot != legacy_snapshot:
            raise ReleaseError(
                "legacy/current materialization ledgers diverge; refusing to choose an authority"
            )
        return {
            "schemaVersion": 1,
            "standing": "PREPARED_EXISTING",
            "legacyPath": str(legacy),
            "currentPath": str(current),
            "createdCurrent": False,
            **legacy_snapshot,
        }

    current.parent.mkdir(parents=True, exist_ok=True)
    staging = current.with_name(current.name + ".next")
    staging.unlink(missing_ok=True)
    source = sqlite3.connect(f"file:{legacy}?mode=ro", uri=True)
    destination = sqlite3.connect(staging)
    try:
        source.backup(destination)
        destination.execute("PRAGMA journal_mode=DELETE")
        destination.commit()
    finally:
        destination.close()
        source.close()
    os.chmod(staging, 0o600)
    if _materialization_ledger_snapshot(staging) != legacy_snapshot:
        staging.unlink(missing_ok=True)
        raise ReleaseError("materialization ledger copy verification failed")
    os.replace(staging, current)
    _fsync_directory(current.parent)
    return {
        "schemaVersion": 1,
        "standing": "PREPARED",
        "legacyPath": str(legacy),
        "currentPath": str(current),
        "createdCurrent": True,
        **legacy_snapshot,
    }


def rollback_materialization_ledger_migration(receipt: dict) -> None:
    if receipt.get("createdCurrent") is not True:
        return
    legacy = Path(receipt["legacyPath"])
    current = Path(receipt["currentPath"])
    if not legacy.is_file():
        raise ReleaseError(
            "cannot roll back materialization ledger migration: legacy authority missing"
        )
    for path in (
        current,
        current.with_name(current.name + "-wal"),
        current.with_name(current.name + "-shm"),
    ):
        path.unlink(missing_ok=True)
    _fsync_directory(current.parent)


def finalize_materialization_ledger_migration(receipt: dict) -> dict:
    legacy = Path(receipt["legacyPath"])
    current = Path(receipt["currentPath"])
    if receipt["standing"] == "NOT_REQUIRED":
        return {**receipt, "standing": "FINALIZED"}
    current_snapshot = _materialization_ledger_snapshot(current)
    expected = {
        "requestCount": receipt["requestCount"],
        "semanticDigest": receipt["semanticDigest"],
    }
    if current_snapshot != expected:
        raise ReleaseError(
            "current materialization ledger changed before release cutover finalized"
        )
    if legacy.is_file():
        legacy_snapshot = _materialization_ledger_snapshot(legacy)
        if legacy_snapshot != expected:
            raise ReleaseError(
                "legacy materialization ledger changed during closed-admission cutover"
            )
        for path in (
            legacy,
            legacy.with_name(legacy.name + "-wal"),
            legacy.with_name(legacy.name + "-shm"),
        ):
            path.unlink(missing_ok=True)
        _fsync_directory(legacy.parent)
    return {**receipt, "standing": "FINALIZED"}


def _materialization_state_paths(state_root: Path = ADMISSION_ROOT) -> tuple[Path, Path]:
    root = Path(state_root)
    if not root.is_absolute():
        raise ReleaseError("Agent Automation state root must be absolute for state migration")
    return root / "occurrences", root / "materializations"


def _state_tree_snapshot(path: Path) -> dict:
    root = Path(path)
    if not root.is_dir() or root.is_symlink():
        raise ReleaseError(f"state tree must be one real directory: {root}")
    rows: list[list[object]] = []
    file_count = 0
    byte_count = 0
    for entry in sorted(root.rglob("*"), key=lambda value: value.as_posix()):
        relative = entry.relative_to(root).as_posix()
        if entry.is_symlink():
            raise ReleaseError(f"state tree contains symlink: {entry}")
        if entry.is_dir():
            rows.append(["dir", relative])
            continue
        if not entry.is_file():
            raise ReleaseError(f"state tree contains unsupported entry: {entry}")
        raw = entry.read_bytes()
        file_count += 1
        byte_count += len(raw)
        rows.append(["file", relative, len(raw), "sha256:" + hashlib.sha256(raw).hexdigest()])
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return {
        "fileCount": file_count,
        "byteCount": byte_count,
        "treeDigest": "sha256:" + hashlib.sha256(payload).hexdigest(),
    }


def prepare_materialization_state_migration(state_root: Path = ADMISSION_ROOT) -> dict:
    legacy, current = _materialization_state_paths(state_root)
    legacy_exists = legacy.is_dir() and not legacy.is_symlink()
    current_exists = current.is_dir() and not current.is_symlink()
    if legacy.exists() and not legacy_exists:
        raise ReleaseError("legacy occurrence state path is not one real directory")
    if current.exists() and not current_exists:
        raise ReleaseError("materialization state path is not one real directory")
    if legacy_exists and current_exists:
        raise ReleaseError("legacy/current materialization state roots both exist")
    if not legacy_exists and not current_exists:
        return {
            "schemaVersion": 1,
            "standing": "NOT_REQUIRED",
            "legacyPath": str(legacy),
            "currentPath": str(current),
            "moved": False,
            "fileCount": 0,
            "byteCount": 0,
            "treeDigest": None,
        }
    if current_exists:
        snapshot = _state_tree_snapshot(current)
        return {
            "schemaVersion": 1,
            "standing": "ALREADY_CURRENT",
            "legacyPath": str(legacy),
            "currentPath": str(current),
            "moved": False,
            **snapshot,
        }

    snapshot = _state_tree_snapshot(legacy)
    os.replace(legacy, current)
    _fsync_directory(current.parent)
    if _state_tree_snapshot(current) != snapshot:
        os.replace(current, legacy)
        _fsync_directory(legacy.parent)
        raise ReleaseError("materialization state directory verification failed after rename")
    return {
        "schemaVersion": 1,
        "standing": "PREPARED",
        "legacyPath": str(legacy),
        "currentPath": str(current),
        "moved": True,
        **snapshot,
    }


def rollback_materialization_state_migration(receipt: dict) -> None:
    if receipt.get("moved") is not True:
        return
    legacy = Path(receipt["legacyPath"])
    current = Path(receipt["currentPath"])
    if legacy.exists() or not current.is_dir() or current.is_symlink():
        raise ReleaseError("cannot roll back materialization state migration safely")
    expected = {
        "fileCount": receipt["fileCount"],
        "byteCount": receipt["byteCount"],
        "treeDigest": receipt["treeDigest"],
    }
    if _state_tree_snapshot(current) != expected:
        raise ReleaseError("materialization state changed before rollback")
    os.replace(current, legacy)
    _fsync_directory(legacy.parent)
    if _state_tree_snapshot(legacy) != expected:
        raise ReleaseError("legacy state verification failed after rollback")


def finalize_materialization_state_migration(receipt: dict) -> dict:
    if receipt["standing"] == "NOT_REQUIRED":
        return {**receipt, "standing": "FINALIZED"}
    legacy = Path(receipt["legacyPath"])
    current = Path(receipt["currentPath"])
    if legacy.exists() or not current.is_dir() or current.is_symlink():
        raise ReleaseError("materialization state authority is not uniquely current")
    expected = {
        "fileCount": receipt["fileCount"],
        "byteCount": receipt["byteCount"],
        "treeDigest": receipt["treeDigest"],
    }
    if _state_tree_snapshot(current) != expected:
        raise ReleaseError("materialization state changed during closed-admission cutover")
    return {**receipt, "standing": "FINALIZED"}


def git_top_level(repo: Path) -> Path:
    proc = run(
        ["/usr/bin/git", "-C", str(repo), "rev-parse", "--show-toplevel"],
        timeout=20,
    )
    value = Path(proc.stdout.strip())
    try:
        return value.resolve(strict=True)
    except OSError as error:
        raise ReleaseError(f"Git top-level repository unavailable: {value}") from error


def release_source_subtree(repo: Path, commit: str) -> Path | None:
    """Return the Harness owner subtree present in this exact commit, if any."""
    repo = git_top_level(repo)
    probe = run(
        [
            "/usr/bin/git",
            "-C",
            str(repo),
            "cat-file",
            "-e",
            f"{commit}:{SOURCE_SUBTREE.as_posix()}",
        ],
        check=False,
        timeout=20,
    )
    return SOURCE_SUBTREE if probe.returncode == 0 else None


def exact_commit(repo: Path, revision: str) -> str:
    """Resolve a revision to the exact owner-scoped Harness commit identity.

    In the modular monorepo, unrelated sibling-owner commits do not mint new Harness releases.
    Standalone fixture repositories retain ordinary repository commit identity.
    """
    git_root = git_top_level(repo)
    p = run(
        ["/usr/bin/git", "-C", str(git_root), "rev-parse", "--verify", f"{revision}^{{commit}}"],
        timeout=20,
    )
    value = p.stdout.strip()
    if len(value) != 40 or any(c not in "0123456789abcdef" for c in value):
        raise ReleaseError("revision is not one exact Git commit")
    subtree = release_source_subtree(git_root, value)
    if subtree is None:
        return value
    owner = run(
        [
            "/usr/bin/git",
            "-C",
            str(git_root),
            "log",
            "-1",
            "--format=%H",
            value,
            "--",
            f":(top){subtree.as_posix()}",
        ],
        timeout=20,
    ).stdout.strip()
    if len(owner) != 40 or any(c not in "0123456789abcdef" for c in owner):
        raise ReleaseError("revision has no exact commit for the Harness owner subtree")
    return owner


def archive_bytes(repo: Path, commit: str, *, source_subtree: Path | None = None) -> bytes:
    repo = git_top_level(repo)
    subtree = release_source_subtree(repo, commit) if source_subtree is None else source_subtree
    paths = (
        tuple((subtree / path).as_posix() for path in RELEASE_PATHS)
        if subtree is not None
        else RELEASE_PATHS
    )
    p = subprocess.run(
        ["/usr/bin/git", "-C", str(repo), "archive", "--format=tar", commit, "--", *paths],
        capture_output=True,
        check=True,
        timeout=60,
    )
    return p.stdout


def sha(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def provider_policy_projection_from_bytes(raw: bytes, *, source_label: str) -> dict:
    namespace = {"__name__": "_ordivon_provider_policy_probe", "__file__": source_label}
    try:
        exec(compile(raw, source_label, "exec"), namespace)
        policy_fn = namespace.get("provider_boundary_policy")
        if not callable(policy_fn):
            raise ReleaseError("provider policy source lacks provider_boundary_policy()")
        value = policy_fn()
    except ReleaseError:
        raise
    except Exception as error:
        raise ReleaseError(f"provider policy source is not evaluable: {source_label}") from error
    if not isinstance(value, dict):
        raise ReleaseError("provider policy projection must be an object")
    version = value.get("policyVersion")
    if not isinstance(version, str) or not version:
        raise ReleaseError("provider policy projection lacks policyVersion")
    semantic = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return {"policyVersion": version, "semanticDigest": sha(semantic)}


def exact_source_provider_policy(repo: Path, commit: str) -> dict:
    git_root = git_top_level(repo)
    subtree = release_source_subtree(git_root, commit)
    source_path = (
        (subtree / PROVIDER_POLICY_REL).as_posix()
        if subtree is not None
        else PROVIDER_POLICY_REL.as_posix()
    )
    proc = subprocess.run(
        ["/usr/bin/git", "-C", str(git_root), "show", f"{commit}:{source_path}"],
        capture_output=True,
        check=False,
        timeout=20,
    )
    if proc.returncode != 0:
        raise ReleaseError("exact Git source lacks provider-boundary policy")
    return provider_policy_projection_from_bytes(
        proc.stdout, source_label=f"git:{commit}:{source_path}"
    )


def release_provider_policy(release: Path) -> dict:
    path = Path(release) / PROVIDER_POLICY_REL
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise ReleaseError(f"release lacks provider-boundary policy: {path}") from error
    return provider_policy_projection_from_bytes(raw, source_label=str(path))


def provider_policy_currentness(
    repo: Path, commit: str, candidate_release: Path, *, active_release: Path | None = None
) -> dict:
    source = exact_source_provider_policy(repo, commit)
    candidate = release_provider_policy(candidate_release)
    active = None
    if active_release is not None:
        try:
            active = release_provider_policy(Path(active_release))
        except ReleaseError:
            active = None
    return {
        "schemaVersion": 1,
        "kind": "ordivon.agent-automation-provider-policy-currentness",
        "candidateCommit": commit,
        "source": source,
        "candidateRelease": candidate,
        "candidateMatchesSource": candidate == source,
        "activeRelease": active,
        "activeMatchesSource": active == source if active is not None else False,
    }


def require_candidate_provider_policy_source_current(
    repo: Path, commit: str, candidate_release: Path
) -> dict:
    value = provider_policy_currentness(repo, commit, candidate_release)
    if not value["candidateMatchesSource"]:
        raise ReleaseError("candidate provider policy differs semantically from exact Git source")
    return value


def require_current_provider_policy_source_current(repo: Path, commit: str) -> dict:
    try:
        current = CURRENT.resolve(strict=True)
    except OSError as error:
        raise ReleaseError("current Agent Automation release is unavailable for provider-policy gate") from error
    value = provider_policy_currentness(repo, commit, current, active_release=current)
    if not value["candidateMatchesSource"] or not value["activeMatchesSource"]:
        raise ReleaseError("current provider policy differs semantically from exact Git source")
    return value


def marker(path: Path) -> dict | None:
    try:
        v = json.loads((path / MARKER).read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return v if isinstance(v, dict) else None


def materialize(repo: Path, commit: str, release_root: Path = RELEASE_ROOT) -> dict:
    repo = git_top_level(Path(repo))
    subtree = release_source_subtree(repo, commit)
    raw = archive_bytes(repo, commit, source_subtree=subtree)
    ad = sha(raw)
    target = release_root / commit
    expected = {
        "schemaVersion": 2,
        "commit": commit,
        "archiveDigest": ad,
        "sourceRepo": source_repo_identity(repo),
        "sourceSubtree": subtree.as_posix() if subtree is not None else None,
    }
    if target.exists():
        if marker(target) != expected:
            raise ReleaseError(f"existing release identity differs: {target}")
        return {
            "path": str(target),
            "commit": commit,
            "archiveDigest": ad,
            "disposition": "existing",
        }
    release_root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{commit[:12]}.", dir=release_root))
    try:
        payload = staging / "payload"
        payload.mkdir()
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tf:
            members = tf.getmembers()
            for m in members:
                p = PurePosixPath(m.name)
                if p.is_absolute() or ".." in p.parts or m.ischr() or m.isblk() or m.isfifo():
                    raise ReleaseError(f"unsafe archive member: {m.name}")
            tf.extractall(payload, members=members, filter="data")
        source_root = payload / subtree if subtree is not None else payload
        if not source_root.is_dir():
            raise ReleaseError("release archive lacks resolved Harness source root")
        for child in list(source_root.iterdir()):
            os.replace(child, staging / child.name)
        shutil.rmtree(payload)
        (staging / MARKER).write_text(json.dumps(expected, sort_keys=True) + "\n")
        for p in sorted(staging.rglob("*"), reverse=True):
            if p.is_symlink():
                continue
            mode = stat.S_IMODE(p.stat().st_mode)
            p.chmod(((mode & ~0o222) | 0o500) if p.is_dir() else (mode & ~0o222))
        staging.chmod(0o555)
        os.replace(staging, target)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return {
        "path": str(target),
        "commit": commit,
        "archiveDigest": ad,
        "disposition": "materialized",
    }


def sync_windows_user_browser_driver(
    release: Path, stage_path: Path = WINDOWS_USER_BROWSER_DRIVER
) -> dict:
    """Project the exact immutable release driver into the Windows active-user staging root."""
    source = Path(release) / WINDOWS_USER_BROWSER_RELEASE_DRIVER
    stage_path = Path(stage_path)
    if not source.is_file():
        raise ReleaseError(f"candidate lacks Windows user-browser driver: {source}")
    raw = source.read_bytes()
    source_digest = sha(raw)
    previous_digest = sha(stage_path.read_bytes()) if stage_path.is_file() else None
    stage_path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(stage_path, raw, 0o600)
    observed = sha(stage_path.read_bytes())
    if observed != source_digest:
        raise ReleaseError("Windows user-browser staged driver differs from active release")
    return {
        "schemaVersion": 1,
        "standing": "CURRENT",
        "sourcePath": str(source),
        "stagePath": str(stage_path),
        "sourceDigest": source_digest,
        "stageDigest": observed,
        "previousStageDigest": previous_digest,
    }


def sync_windows_real_chrome_browser_harness_carrier(
    release: Path,
    stage_path: Path = WINDOWS_REAL_CHROME_BROWSER_HARNESS_CARRIER,
) -> dict:
    """Project the exact Harness-owned persistent real-Chrome carrier into Windows."""
    source = Path(release) / WINDOWS_REAL_CHROME_BROWSER_HARNESS_RELEASE_CARRIER
    stage_path = Path(stage_path)
    if not source.is_file():
        raise ReleaseError(f"candidate lacks real-Chrome Browser Harness carrier: {source}")
    raw = source.read_bytes()
    source_digest = sha(raw)
    previous_digest = sha(stage_path.read_bytes()) if stage_path.is_file() else None
    stage_path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(stage_path, raw, 0o600)
    observed = sha(stage_path.read_bytes())
    if observed != source_digest:
        raise ReleaseError("real-Chrome Browser Harness staged carrier differs from active release")
    return {
        "schemaVersion": 1,
        "standing": "CURRENT",
        "sourcePath": str(source),
        "stagePath": str(stage_path),
        "sourceDigest": source_digest,
        "stageDigest": observed,
        "previousStageDigest": previous_digest,
    }


def current_temporal_task_queue() -> str:
    try:
        cfg = json.loads(CONFIG.read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise ReleaseError("Agent Automation runtime config is unavailable for drain scope") from e
    queue = cfg.get("temporalTaskQueue") if isinstance(cfg, dict) else None
    if not isinstance(queue, str) or re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", queue) is None:
        raise ReleaseError("Agent Automation temporalTaskQueue is unavailable or unsafe")
    return queue


def running_workflows() -> list[dict]:
    queue = current_temporal_task_queue()
    query = f'ExecutionStatus="Running" AND TaskQueue="{queue}"'
    p = run(
        [
            str(TEMPORAL),
            "workflow",
            "list",
            "--address",
            TEMPORAL_ADDRESS,
            "--namespace",
            "default",
            "--query",
            query,
            "--limit",
            "1000",
            "--output",
            "json",
        ],
        timeout=20,
    )
    try:
        v = json.loads(p.stdout)
    except json.JSONDecodeError as e:
        raise ReleaseError("Temporal Running observation is not JSON for production") from e
    if not isinstance(v, list):
        raise ReleaseError("Temporal Running observation is not a list for production")
    return [{**x, "temporalAddress": TEMPORAL_ADDRESS} for x in v if isinstance(x, dict)]


def active(unit: str) -> bool:
    return (
        run(
            ["/usr/bin/systemctl", "is-active", "--quiet", unit], check=False, timeout=10
        ).returncode
        == 0
    )


def current_release() -> dict | None:
    try:
        root = CURRENT.resolve(strict=True)
    except OSError:
        return None
    m = marker(root)
    return {**m, "path": str(root)} if m else None


def operator_carrier_available() -> bool:
    """Observe only the Workstation-owned stable carrier boundary.

    Harness must not duplicate or byte-compare Workstation carrier source. The carrier owns its
    own materialization/currentness; Harness requires only the stable executable handoff before
    cutting the immutable release that carrier delegates into.
    """
    try:
        return OPERATOR_CLI.is_file() and os.access(OPERATOR_CLI, os.X_OK)
    except OSError:
        return False


def require_operator_carrier_available() -> None:
    if not operator_carrier_available():
        raise ReleaseError(
            "Workstation-owned stable Agent Automation carrier is unavailable or not executable"
        )


def require_worker_runtime_importable(release: Path) -> None:
    scripts = release / "scripts"
    source = release / "src"
    code = (
        "import sys,json,importlib.metadata as m;"
        "sys.path.insert(0,sys.argv[1]);sys.path.insert(0,sys.argv[2]);"
        "import temporal_agent_automation,windows_user_browser_materialization_target;"
        "import ordivon_harness.mcp_http_client,ordivon_harness.gateway_execution_port,ordivon_harness.user_browser_gateway;"
        "names=['temporalio','rfc8785','mcp','httpx'];"
        "print(json.dumps({n:m.version(n) for n in names},sort_keys=True))"
    )
    p = run([str(WORKER_PY), "-c", code, str(scripts), str(source)], check=False, timeout=30)
    if p.returncode != 0:
        detail = (p.stderr or p.stdout or "").strip().replace("\n", " ")[-1200:]
        raise ReleaseError(
            f"candidate is not importable in the exact Temporal worker runtime: {detail or f'rc={p.returncode}'}"
        )
    try:
        versions = json.loads(p.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError) as error:
        raise ReleaseError(
            "Temporal worker runtime dependency versions are not observable"
        ) from error
    if versions != WORKER_RUNTIME_VERSIONS:
        raise ReleaseError(
            f"worker runtime dependency versions differ from release contract: {versions}"
        )


def require_mcp_runtime_importable(release: Path) -> None:
    scripts = release / "scripts"
    code = "import sys; sys.path.insert(0, sys.argv[1]); import agent_automation_registry, agent_automation_browserless"
    p = run([str(MCP_PY), "-c", code, str(scripts)], check=False, timeout=30)
    if p.returncode != 0:
        detail = (p.stderr or p.stdout or "").strip().replace("\n", " ")[-1200:]
        raise ReleaseError(
            f"candidate is not importable in the exact MCP control runtime: {detail or f'rc={p.returncode}'}"
        )


def require_playwright_runtime_importable(release: Path) -> None:
    scripts = release / "scripts"
    code = (
        "import sys,json,importlib.metadata as m;"
        "sys.path.insert(0,sys.argv[1]);"
        "import playwright_browserless_turn_once,playwright_browserless_conversation_output;"
        "names=['playwright','rfc8785'];"
        "print(json.dumps({n:m.version(n) for n in names},sort_keys=True))"
    )
    p = run([str(BROWSER_SECURITY_PY), "-c", code, str(scripts)], check=False, timeout=30)
    if p.returncode != 0:
        detail = (p.stderr or p.stdout or "").strip().replace("\n", " ")[-1200:]
        raise ReleaseError(
            f"candidate is not importable in the exact Playwright runtime: {detail or f'rc={p.returncode}'}"
        )
    try:
        versions = json.loads(p.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError) as error:
        raise ReleaseError("Playwright runtime dependency versions are not observable") from error
    if versions != PLAYWRIGHT_RUNTIME_VERSIONS:
        raise ReleaseError(
            f"Playwright runtime dependency versions differ from release contract: {versions}"
        )


def candidate_runtime_import_status(release: Path) -> dict:
    try:
        require_mcp_runtime_importable(release)
        require_worker_runtime_importable(release)
        require_playwright_runtime_importable(release)
    except ReleaseError as error:
        return {"ready": False, "detail": str(error)}
    return {"ready": True}


def plan(repo: Path, revision: str) -> dict:
    commit = exact_commit(repo, revision)
    release = RELEASE_ROOT / commit
    materialized = marker(release) is not None
    policy_currentness = None
    if materialized:
        try:
            active_release = CURRENT.resolve(strict=True)
        except OSError:
            active_release = None
        policy_currentness = provider_policy_currentness(
            repo, commit, release, active_release=active_release
        )
    return {
        "schemaVersion": 1,
        "kind": "ordivon.agent-automation-release-plan",
        "candidateCommit": commit,
        "candidateMaterialized": materialized,
        "candidateRuntimeImports": candidate_runtime_import_status(release)
        if materialized
        else {"ready": False, "detail": "candidate release is not materialized"},
        "providerPolicyCurrentness": policy_currentness,
        "currentRelease": current_release(),
        "runningWorkflowCount": len(running_workflows()),
        "mcpAdmissionActive": active(MCP_UNIT),
        "workerActive": active(WORKER_UNIT),
        "operatorCarrierAvailable": operator_carrier_available(),
        "operatorCli": str(OPERATOR_CLI),
        "developmentRoot": str(repo.resolve()),
        "productionRoot": str(CURRENT),
    }


def _browser_security_qualification_path(commit: str) -> Path:
    return ADMISSION_ROOT / "browser-security-qualifications" / f"{commit}.json"


def _persist_browser_security_qualification(commit: str, value: dict) -> None:
    write_atomic(
        _browser_security_qualification_path(commit),
        json.dumps(value, sort_keys=True).encode() + b"\n",
        0o600,
    )


_RELEASE_IRRELEVANT_ENVIRONMENT_PATHS = frozenset({"$.network.colo", "$.network.loc"})


_BROWSER_SECURITY_BEHAVIORAL_PREFIXES = (
    "services/harness/containers/ordivon-browserless",
    "services/harness/config/browserless-playwright-requirements.txt",
    "services/harness/scripts/browser_security_",
    "services/harness/scripts/browserless_",
    "services/harness/scripts/playwright_browserless_",
    "services/harness/scripts/browser_use_browserless.py",
    "services/harness/scripts/browser_use_daemon_owner.py",
    "services/harness/systemd/ordivon-browserless-",
)

# These files host both Browserless and Windows-user-browser plumbing. A release may skip the
# Browserless witness only when every changed line in them is narrowly confined to the declared
# Windows existing-browser policy. Any unrelated line makes the Browser Security gate mandatory.
_BROWSER_SECURITY_MIXED_PATHS = frozenset(
    {
        "services/harness/config/agent-automation.toml",
        "services/harness/scripts/agent_automation_browserless.py",
        "services/harness/scripts/agent_automation_browserless_effects.py",
        "services/harness/scripts/agent_automation_mcp_deploy.py",
    }
)
_WINDOWS_USER_BROWSER_POLICY_TOKENS = (
    "existing_browser_policy",
    "existingBrowserPolicy",
)


def _git_changed_paths(repo: Path, old_commit: str, new_commit: str) -> list[str]:
    proc = run(
        [
            "/usr/bin/git", "-C", str(repo), "diff", "--name-only",
            old_commit, new_commit, "--", "services/harness",
        ],
        timeout=20,
    )
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _mixed_path_has_non_user_browser_change(
    repo: Path, old_commit: str, new_commit: str, path: str
) -> bool:
    proc = run(
        [
            "/usr/bin/git", "-C", str(repo), "diff", "--unified=0",
            old_commit, new_commit, "--", path,
        ],
        timeout=20,
    )
    changed = []
    for line in proc.stdout.splitlines():
        if line.startswith(("+++", "---", "@@")):
            continue
        if line.startswith(("+", "-")):
            body = line[1:].strip()
            if body:
                changed.append(body)
    return any(
        not any(token in line for token in _WINDOWS_USER_BROWSER_POLICY_TOKENS)
        for line in changed
    )


def browser_security_release_scope(repo: Path, old_commit: str, new_commit: str) -> dict:
    changed_paths = _git_changed_paths(repo, old_commit, new_commit)
    relevant: list[str] = []
    mixed_user_browser_only: list[str] = []
    for path in changed_paths:
        if path.startswith("services/harness/tests/"):
            continue
        if path in {
            "services/harness/scripts/agent_automation_release.py",
            "services/harness/src/ordivon_harness/user_browser_gateway.py",
            "services/harness/scripts/windows_user_browser_chatgpt.ps1",
        }:
            continue
        if any(path.startswith(prefix) for prefix in _BROWSER_SECURITY_BEHAVIORAL_PREFIXES):
            relevant.append(path)
            continue
        if path in _BROWSER_SECURITY_MIXED_PATHS:
            if _mixed_path_has_non_user_browser_change(repo, old_commit, new_commit, path):
                relevant.append(path)
            else:
                mixed_user_browser_only.append(path)
    return {
        "baseCommit": old_commit,
        "candidateCommit": new_commit,
        "changedPaths": changed_paths,
        "browserSecurityRelevantPaths": sorted(relevant),
        "mixedUserBrowserOnlyPaths": sorted(mixed_user_browser_only),
        "required": bool(relevant),
    }


def require_browser_security_release_qualification_for_change(
    repo: Path, release: Path, commit: str
) -> dict:
    current = current_release()
    base_commit = current.get("commit") if isinstance(current, dict) else None
    if not isinstance(base_commit, str) or re.fullmatch(r"[0-9a-f]{40}", base_commit) is None:
        return require_browser_security_release_qualification(release, commit)
    scope = browser_security_release_scope(repo, base_commit, commit)
    if scope["required"]:
        result = require_browser_security_release_qualification(release, commit)
        return {**result, "scope": scope}
    value = {
        "schemaVersion": 1,
        "kind": "ordivon.agent-automation-browser-security-qualification",
        "standing": "PASS_NOT_APPLICABLE",
        "candidateCommit": commit,
        "baseCommit": base_commit,
        "providerChallengeVisited": False,
        "providerSendAttempted": False,
        "rootCauseEstablished": False,
        "verifierTarget": "browserless-behavioral-surface-change-relevance",
        "detail": "candidate does not change Browser Security-owned Browserless behavioral surfaces",
        "scope": scope,
    }
    _persist_browser_security_qualification(commit, value)
    return value


def _browser_security_release_relevance(classification: dict) -> tuple[bool, str]:
    """Bridge Browser Security observation to this release's preservation obligation.

    Browser Security still owns detection/classification. This release gate may exclude only
    the explicitly enumerated dynamic public network-location observations below, and only
    when every infrastructure/detector/challenge/currentness guard remains unchanged.
    """
    standing = classification.get("standing")
    if standing == "NO_OBSERVED_DRIFT":
        return True, "NO_OBSERVED_DRIFT"
    if standing != "GLOBAL_DRIFT":
        return False, str(standing or "UNKNOWN")
    if classification.get("sharedChangedFamilies") != ["CF06"]:
        return False, "GLOBAL_DRIFT_OUTSIDE_RELEASE_BRIDGE"
    if classification.get("carrierLocalChangedFamilies") not in ({}, None):
        return False, "CARRIER_LOCAL_DRIFT"
    if classification.get("sharedInfrastructureChanges") not in ([], None):
        return False, "INFRASTRUCTURE_DRIFT"
    if classification.get("carrierLocalInfrastructureChanges") not in ({}, None):
        return False, "CARRIER_LOCAL_INFRASTRUCTURE_DRIFT"
    if classification.get("detectorDriftCarriers") not in ([], None):
        return False, "DETECTOR_DRIFT"
    if classification.get("observationInvalidCarriers") not in ({}, None):
        return False, "OBSERVATION_INVALID"
    if classification.get("challengeStandingChangedCarriers") not in ([], None):
        return False, "CHALLENGE_STANDING_CHANGED"
    per_carrier = classification.get("perCarrier")
    if not isinstance(per_carrier, dict) or not per_carrier:
        return False, "GLOBAL_DRIFT_MISSING_PER_CARRIER_EVIDENCE"
    for row in per_carrier.values():
        if not isinstance(row, dict):
            return False, "GLOBAL_DRIFT_INVALID_PER_CARRIER_EVIDENCE"
        if row.get("challengeStandingChanged") is not False:
            return False, "CHALLENGE_STANDING_CHANGED"
        if row.get("detectorDrift") not in ([], None):
            return False, "DETECTOR_DRIFT"
        if row.get("invalidObservationDetectors") not in ([], None):
            return False, "OBSERVATION_INVALID"
        infra = row.get("infrastructureChanges") or {}
        if not isinstance(infra, dict) or any(value is True for value in infra.values()):
            return False, "INFRASTRUCTURE_DRIFT"
        changes = row.get("publicObservationChanges")
        if not isinstance(changes, list) or not changes:
            return False, "GLOBAL_DRIFT_MISSING_PUBLIC_OBSERVATION_CHANGE"
        for change in changes:
            if not isinstance(change, dict) or change.get("detectorId") != "cf06-cross-layer-consistency":
                return False, "GLOBAL_DRIFT_OUTSIDE_CF06"
            paths = change.get("changedPaths")
            if not isinstance(paths, list) or not paths:
                return False, "GLOBAL_DRIFT_MISSING_CHANGED_PATHS"
            if any(path not in _RELEASE_IRRELEVANT_ENVIRONMENT_PATHS for path in paths):
                return False, "GLOBAL_DRIFT_OUTSIDE_ENVIRONMENT_ALLOWLIST"
    return True, "ENVIRONMENTAL_PUBLIC_OBSERVATION_DRIFT_EXCLUDED"


def require_browser_security_release_qualification(release: Path, commit: str) -> dict:
    runner = release / "scripts" / "browser_security_pool_runner.py"
    witness = release / "scripts" / "browser_security_witness_source.py"
    if not runner.is_file() or not witness.is_file():
        value = {
            "schemaVersion": 1,
            "kind": "ordivon.agent-automation-browser-security-qualification",
            "standing": "HOLD",
            "candidateCommit": commit,
            "detail": "candidate lacks Browser Security qualification scripts",
        }
        _persist_browser_security_qualification(commit, value)
        raise ReleaseError(value["detail"])

    # Readiness-probe semantics: an explicit OBSERVATION_INVALID means the observer could not
    # establish a valid sample. Re-sample that acquisition failure only. Real drift is evidence,
    # not a transient probe failure, and therefore never gets retried away.
    failure_threshold = 3
    probe_standings: list[str] = []
    for attempt in range(1, failure_threshold + 1):
        run_id = f"release-{commit[:12]}-probe-{attempt}"
        proc = run(
            [
                str(BROWSER_SECURITY_PY),
                str(runner),
                "--run-id",
                run_id,
                "--security-root",
                str(SECURITY_ROOT),
            ],
            check=False,
            timeout=240,
        )
        if proc.returncode != 0:
            detail = (
                (proc.stderr or proc.stdout or f"rc={proc.returncode}")
                .strip()
                .replace("\n", " ")[-1600:]
            )
            value = {
                "schemaVersion": 1,
                "kind": "ordivon.agent-automation-browser-security-qualification",
                "standing": "HOLD",
                "candidateCommit": commit,
                "probeAttempts": attempt,
                "probeStandings": probe_standings,
                "detail": f"Browser Security pool runner failed: {detail}",
            }
            _persist_browser_security_qualification(commit, value)
            raise ReleaseError(value["detail"])
        try:
            pool = json.loads(proc.stdout)
        except json.JSONDecodeError as error:
            value = {
                "schemaVersion": 1,
                "kind": "ordivon.agent-automation-browser-security-qualification",
                "standing": "HOLD",
                "candidateCommit": commit,
                "probeAttempts": attempt,
                "probeStandings": probe_standings,
                "detail": "Browser Security pool runner returned non-JSON",
            }
            _persist_browser_security_qualification(commit, value)
            raise ReleaseError(value["detail"]) from error

        classification = pool.get("classification") if isinstance(pool, dict) else None
        valid = (
            isinstance(pool, dict)
            and pool.get("kind") == "ordivon.browser-security-pool-run"
            and pool.get("harnessRevision") == commit
            and isinstance(pool.get("securityRevision"), str)
            and re.fullmatch(r"[0-9a-f]{40}", pool["securityRevision"]) is not None
            and isinstance(pool.get("poolIndexSha256"), str)
            and re.fullmatch(r"sha256:[0-9a-f]{64}", pool["poolIndexSha256"]) is not None
            and pool.get("providerChallengeVisited") is False
            and pool.get("providerSendAttempted") is False
            and isinstance(classification, dict)
            and classification.get("rootCauseEstablished") is False
            and isinstance(classification.get("standing"), str)
        )
        if not valid:
            value = {
                "schemaVersion": 1,
                "kind": "ordivon.agent-automation-browser-security-qualification",
                "standing": "HOLD",
                "candidateCommit": commit,
                "probeAttempts": attempt,
                "probeStandings": probe_standings,
                "detail": "Browser Security pool receipt failed release-binding validation",
            }
            _persist_browser_security_qualification(commit, value)
            raise ReleaseError(value["detail"])

        drift = classification["standing"]
        probe_standings.append(drift)
        bridge_pass, bridge_basis = _browser_security_release_relevance(classification)
        value = {
            "schemaVersion": 1,
            "kind": "ordivon.agent-automation-browser-security-qualification",
            "standing": "PASS" if bridge_pass else "HOLD",
            "candidateCommit": commit,
            "securityRevision": pool["securityRevision"],
            "poolId": pool.get("poolId"),
            "poolIndexSha256": pool["poolIndexSha256"],
            "classificationStanding": drift,
            "carrierCount": len(pool.get("carrierEvidence") or []),
            "providerChallengeVisited": False,
            "providerSendAttempted": False,
            "rootCauseEstablished": False,
            "verifierTarget": "candidate-preservation-under-browser-security-observation",
            "bridgeBasis": bridge_basis,
            "probeAttempts": attempt,
            "probeStandings": list(probe_standings),
        }
        _persist_browser_security_qualification(commit, value)
        if bridge_pass:
            return value
        if drift != "OBSERVATION_INVALID":
            raise ReleaseError(f"Browser Security qualification HOLD: {drift} ({bridge_basis})")

    raise ReleaseError("Browser Security qualification HOLD: OBSERVATION_INVALID")


def atomic_link(target: Path, link: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp = link.with_name(link.name + ".next")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    os.replace(tmp, link)


def write_atomic(path: Path, raw: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".next")
    tmp.write_bytes(raw)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def restore_optional_file(path: Path, raw: bytes | None, mode: int) -> None:
    # A release rollback restores the exact pre-attempt file state, including absence.
    # Remove any abandoned atomic-write temporary before restoring/clearing the target.
    path.with_name(path.name + ".next").unlink(missing_ok=True)
    if raw is None:
        path.unlink(missing_ok=True)
    else:
        write_atomic(path, raw, mode)


def source_repo_identity(repo: Path | None = None) -> str:
    repo = SOURCE_REPO if repo is None else Path(repo)
    try:
        return str(git_top_level(repo))
    except (OSError, ReleaseError) as error:
        raise ReleaseError(f"Agent Automation source repository unavailable: {repo}") from error


def _close_admission(commit: str, repo: Path | None = None) -> None:
    repo = SOURCE_REPO if repo is None else Path(repo)
    ADMISSION_ROOT.mkdir(parents=True, exist_ok=True)
    write_atomic(
        ADMISSION_CLOSED,
        json.dumps(
            {
                "schemaVersion": GATE_SCHEMA_VERSION,
                "standing": "HOLD_CLOSED",
                "candidateCommit": commit,
                "sourceRepo": source_repo_identity(repo),
            },
            sort_keys=True,
        ).encode()
        + b"\n",
        0o600,
    )


def _existing_admission_gate() -> dict | None:
    if not ADMISSION_CLOSED.exists():
        return None
    try:
        row = json.loads(ADMISSION_CLOSED.read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise ReleaseError(
            "existing Agent Automation admission gate is unreadable or malformed; preserve HOLD and reconcile explicitly"
        ) from e
    if (
        not isinstance(row, dict)
        or row.get("standing") != "HOLD_CLOSED"
        or not isinstance(row.get("candidateCommit"), str)
    ):
        raise ReleaseError(
            "existing Agent Automation admission gate has an invalid contract; preserve HOLD and reconcile explicitly"
        )
    if row.get("schemaVersion") == 1 and set(row) == {
        "schemaVersion",
        "standing",
        "candidateCommit",
    }:
        return row
    if (
        row.get("schemaVersion") == GATE_SCHEMA_VERSION
        and set(row) == {"schemaVersion", "standing", "candidateCommit", "sourceRepo"}
        and isinstance(row.get("sourceRepo"), str)
        and row["sourceRepo"].startswith("/")
    ):
        return row
    raise ReleaseError(
        "existing Agent Automation admission gate has an invalid contract; preserve HOLD and reconcile explicitly"
    )


def _restore_admission_gate(was_closed: bool) -> None:
    if not was_closed:
        ADMISSION_CLOSED.unlink(missing_ok=True)
        ADMISSION_CLOSED.with_name(ADMISSION_CLOSED.name + ".next").unlink(missing_ok=True)


def candidate_fast_forwards_closed_gate(
    old_commit: str, new_commit: str, repo: Path | None = None
) -> bool:
    repo = SOURCE_REPO if repo is None else Path(repo)
    if old_commit == new_commit:
        return True
    p = run(
        ["/usr/bin/git", "-C", str(repo), "merge-base", "--is-ancestor", old_commit, new_commit],
        check=False,
        timeout=20,
    )
    return p.returncode == 0


@contextmanager
def release_admission_fence(commit: str, repo: Path | None = None):
    repo = SOURCE_REPO if repo is None else Path(repo)
    ADMISSION_ROOT.mkdir(parents=True, exist_ok=True)
    with ADMISSION_LOCK.open("a+") as handle:
        os.chmod(ADMISSION_LOCK, 0o600)
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        existing = _existing_admission_gate()
        was_closed = existing is not None
        if existing is not None and existing["candidateCommit"] != commit:
            old_commit = existing["candidateCommit"]
            if existing.get("schemaVersion") != GATE_SCHEMA_VERSION:
                raise ReleaseError(
                    f"legacy closed admission gate requires explicit reconciliation before owner migration: {old_commit}"
                )
            current_source = source_repo_identity(repo)
            if existing.get("sourceRepo") != current_source:
                raise ReleaseError(
                    f"closed admission gate belongs to another source repository: {existing.get('sourceRepo')}"
                )
            if not candidate_fast_forwards_closed_gate(old_commit, commit, repo):
                raise ReleaseError(
                    f"existing closed admission gate belongs to non-ancestor candidate: {old_commit}"
                )
            # Repair candidates may advance a still-closed gate only within the same exact source repository.
            _close_admission(commit, repo)
        if not was_closed:
            _close_admission(commit, repo)
        try:
            yield was_closed
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def activate(repo: Path, revision: str) -> dict:
    if os.geteuid() != 0:
        raise ReleaseError("root authority required")
    commit = exact_commit(repo, revision)
    rel = materialize(repo, commit)
    release = Path(rel["path"])
    provider_policy_precheck = require_candidate_provider_policy_source_current(
        repo, commit, release
    )
    require_operator_carrier_available()
    require_mcp_runtime_importable(release)
    require_worker_runtime_importable(release)
    require_playwright_runtime_importable(release)
    with release_admission_fence(commit, repo) as admission_was_closed:
        # Snapshot every rollback-relevant pre-state before the first service/file mutation. Early
        # failures (including quiescence observation or worker stop) must restore the same state.
        mcp_was = active(MCP_UNIT)
        worker_was = active(WORKER_UNIT)
        try:
            old_current = CURRENT.resolve(strict=True)
        except OSError:
            old_current = None
        old_config = CONFIG.read_bytes() if CONFIG.is_file() else None
        old_user_browser_driver = (
            WINDOWS_USER_BROWSER_DRIVER.read_bytes()
            if WINDOWS_USER_BROWSER_DRIVER.is_file()
            else None
        )
        old_real_chrome_browser_harness_carrier = (
            WINDOWS_REAL_CHROME_BROWSER_HARNESS_CARRIER.read_bytes()
            if WINDOWS_REAL_CHROME_BROWSER_HARNESS_CARRIER.is_file()
            else None
        )
        old_worker = (
            (SYSTEMD / WORKER_UNIT).read_bytes() if (SYSTEMD / WORKER_UNIT).is_file() else None
        )
        old_mcp = (SYSTEMD / MCP_UNIT).read_bytes() if (SYSTEMD / MCP_UNIT).is_file() else None
        switched = False
        try:
            if mcp_was:
                run(["/usr/bin/systemctl", "stop", MCP_UNIT], timeout=30)
            running = running_workflows()
            if running:
                # Keep the durable CLI gate closed after this process returns. The worker remains active so
                # already-admitted workflows can drain; a later activation re-enters the same closed gate.
                return {
                    "schemaVersion": 1,
                    "kind": "ordivon.agent-automation-release-activation",
                    "standing": "HOLD_DRAINING",
                    "candidateCommit": commit,
                    "runningWorkflowCount": len(running),
                    "mcpAdmissionClosed": True,
                    "cliAdmissionClosed": True,
                    "release": rel,
                }
            browser_security_qualification = require_browser_security_release_qualification_for_change(
                repo, release, commit
            )
            run(["/usr/bin/systemctl", "stop", WORKER_UNIT], timeout=30)
            ledger_migration = prepare_materialization_ledger_migration()
            state_migration = prepare_materialization_state_migration()
            atomic_link(release, CURRENT)
            switched = True
            provider_policy_postswitch = require_current_provider_policy_source_current(repo, commit)
            user_browser_driver = sync_windows_user_browser_driver(release)
            real_chrome_browser_harness_carrier = (
                sync_windows_real_chrome_browser_harness_carrier(release)
            )
            worker_source = release / "systemd" / WORKER_UNIT
            if not worker_source.is_file():
                raise ReleaseError("candidate lacks production worker unit")
            write_atomic(SYSTEMD / WORKER_UNIT, worker_source.read_bytes(), 0o644)
            run(["/usr/bin/systemctl", "daemon-reload"], timeout=20)
            run(["/usr/bin/systemctl", "start", WORKER_UNIT], timeout=30)
            env = dict(os.environ)
            env["ORDIVON_AGENT_AUTOMATION_SOURCE_ROOT"] = str(CURRENT)
            deploy = release / "scripts" / "agent_automation_mcp_deploy.py"
            p = run(
                [
                    "/root/.local/share/ordivon-workstation/agent-automation-mcp-v1/.venv/bin/python",
                    str(deploy),
                    "--apply",
                ],
                timeout=180,
                env=env,
            )
            receipt = json.loads(p.stdout.strip().splitlines()[-1])
            if running_workflows():
                raise ReleaseError("new Workflow appeared during closed-admission activation")
            if not active(WORKER_UNIT) or not active(MCP_UNIT):
                raise ReleaseError("production worker/MCP not active after activation")
            # Browserless network lifecycle is owned independently by Network v2; release activation
            # only opens CLI admission after source, worker, MCP, and the materialization ledger
            # authority passed currentness/health.
            state_migration = finalize_materialization_state_migration(state_migration)
            ledger_migration = finalize_materialization_ledger_migration(ledger_migration)
            ADMISSION_CLOSED.unlink(missing_ok=True)
            return {
                "schemaVersion": 1,
                "kind": "ordivon.agent-automation-release-activation",
                "standing": "ACTIVE",
                "candidateCommit": commit,
                "release": rel,
                "productionRoot": str(CURRENT.resolve()),
                "runningWorkflowCount": 0,
                "mcp": receipt,
                "browserSecurityQualification": browser_security_qualification,
                "providerPolicyPrecheck": provider_policy_precheck,
                "providerPolicyCurrentness": provider_policy_postswitch,
                "windowsUserBrowserDriverCurrentness": user_browser_driver,
                "windowsRealChromeBrowserHarnessCarrierCurrentness": real_chrome_browser_harness_carrier,
                "materializationLedgerMigration": ledger_migration,
                "materializationStateMigration": state_migration,
                "cliAdmissionClosed": False,
            }
        except Exception:
            run(["/usr/bin/systemctl", "stop", MCP_UNIT], check=False, timeout=20)
            run(["/usr/bin/systemctl", "stop", WORKER_UNIT], check=False, timeout=20)
            if "state_migration" in locals():
                rollback_materialization_state_migration(state_migration)
            if "ledger_migration" in locals():
                rollback_materialization_ledger_migration(ledger_migration)
            if switched:
                if old_current is None:
                    CURRENT.unlink(missing_ok=True)
                else:
                    atomic_link(old_current, CURRENT)
            restore_optional_file(CONFIG, old_config, 0o600)
            restore_optional_file(
                WINDOWS_USER_BROWSER_DRIVER, old_user_browser_driver, 0o600
            )
            restore_optional_file(
                WINDOWS_REAL_CHROME_BROWSER_HARNESS_CARRIER,
                old_real_chrome_browser_harness_carrier,
                0o600,
            )
            restore_optional_file(SYSTEMD / WORKER_UNIT, old_worker, 0o644)
            restore_optional_file(SYSTEMD / MCP_UNIT, old_mcp, 0o644)
            run(["/usr/bin/systemctl", "daemon-reload"], check=False, timeout=20)
            if worker_was:
                run(["/usr/bin/systemctl", "start", WORKER_UNIT], check=False, timeout=30)
            if mcp_was:
                run(["/usr/bin/systemctl", "start", MCP_UNIT], check=False, timeout=30)
            _restore_admission_gate(admission_was_closed)
            raise


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--repo", type=Path, default=SOURCE_REPO)
    p.add_argument("--revision", default="main")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--plan", action="store_true")
    g.add_argument("--materialize", action="store_true")
    g.add_argument("--activate", action="store_true")
    a = p.parse_args()
    try:
        v = (
            plan(a.repo, a.revision)
            if a.plan
            else (
                materialize(a.repo, exact_commit(a.repo, a.revision))
                if a.materialize
                else activate(a.repo, a.revision)
            )
        )
    except (ReleaseError, OSError, subprocess.SubprocessError, json.JSONDecodeError) as e:
        print(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "kind": "ordivon.agent-automation-release-error",
                    "standing": "HOLD",
                    "detail": str(e),
                },
                sort_keys=True,
            )
        )
        return 75
    print(json.dumps(v, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
