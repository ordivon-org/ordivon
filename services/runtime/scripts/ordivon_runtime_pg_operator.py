"""Operator-only PostgreSQL Runtime release execution.

Reuse the mature Runtime deployer's immutable candidate, atomically installed
artifacts, systemd readiness, lock, receipt and rollback primitives. The
registry and dispatch fence here are PostgreSQL-native, never SQLite.

This module is NOT an ordinary MCP or workspace.exec Tool. The independently
privileged host operator runs it with its own PostgreSQL role and systemd rights.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
import re
import runpy
import stat
import subprocess
import sys
import tempfile
import time
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

# This implementation is also a direct executable module, not only an import
# from the bundled wrapper/dispatcher. Never write unqualified local pyc.
if __name__ == "__main__":
    sys.dont_write_bytecode = True

from mcp_probe import McpClient

_RELEASE_SCRIPT = Path(__file__).with_name("ordivon-runtime-deploy")
# This is the same import strategy used by Runtime's existing deployment
# semantics tests. Keep the one mature implementation of physical primitives.
# The original CLI already uses mcp_probe as an adjacent helper.
sys.path.insert(0, str(_RELEASE_SCRIPT.parent))
try:
    DEPLOY = runpy.run_path(str(_RELEASE_SCRIPT), run_name="ordivon_runtime_deploy_library")
finally:
    sys.path.remove(str(_RELEASE_SCRIPT.parent))

SCHEMA = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,62}$")
DIGEST = re.compile(r"^sha256:[a-f0-9]{64}$")
COMMIT = re.compile(r"^[a-f0-9]{40}$")
EFFECT = re.compile(r"^[a-f0-9]{64}$")
REQUEST_DIGEST = re.compile(r"^runtime-release-v1:sha256:[a-f0-9]{64}$")
ADMISSION_LOCK = 79245017
DISPATCH_EVENT = "RELEASE_OPERATOR_DISPATCH_ISSUED"


class PreDispatchNoPhysicalEffect(RuntimeError):
    """Deterministic read-only preflight rejection before dispatch ownership."""


def canonical_json(value: Any) -> str:
    """Matches serde_json's ordered ASCII record encoding for this contract."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def digest(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


_REQUIRED_NATIVE_RELEASE_BINARIES = frozenset({
    "ordivon-runtime-pg", "ordivon-runtime-runner",
})


_WINDOWS_RELEASE_BINARIES = frozenset({
    "ordivon-runtime-pg.exe", "ordivon-windows-pg-job-launcher.exe",
    "ordivon-windows-privileged-broker.exe",
})
_WINDOWS_OPERATOR = "packaging/windows/activate-ordivon-runtime-pg-service.ps1"
_WINDOWS_PROVENANCE = "packaging/windows/windows-pg-release-provenance.ps1"
_WINDOWS_PACKAGE_FILES = _WINDOWS_RELEASE_BINARIES | {
    _WINDOWS_OPERATOR, _WINDOWS_PROVENANCE,
    "packaging/windows/materialize-ordivon-runtime-service.ps1",
    "scripts/windows-native-runtime-pg-acceptance.ps1",
}


def native_windows() -> bool:
    return os.name == "nt"


def require_complete_native_release(args: argparse.Namespace) -> None:
    """One native PG release owns both executable consumers at every entry."""
    binaries = getattr(args, "binaries", None)
    expected = _WINDOWS_RELEASE_BINARIES if native_windows() else _REQUIRED_NATIVE_RELEASE_BINARIES
    if (
        not isinstance(binaries, list)
        or len(binaries) != len(expected)
        or not all(isinstance(name, str) for name in binaries)
        or set(binaries) != expected
    ):
        raise RuntimeError("complete native PG and Runner release binaries required")


def qualify(value: str, expression: re.Pattern[str], name: str) -> str:
    if not expression.fullmatch(value):
        raise RuntimeError(f"invalid {name}")
    return value


def pg_connection(dsn: str, schema: str) -> psycopg.Connection:
    qualify(schema, SCHEMA, "PostgreSQL schema")
    if schema.lower() in {"public", "information_schema"} or schema.startswith("pg_"):
        raise RuntimeError("unsafe PostgreSQL schema")
    conn = psycopg.connect(dsn, autocommit=True, row_factory=dict_row)
    conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
    actual = conn.execute("SELECT current_schema() AS name").fetchone()
    if actual is None or actual["name"] != schema:
        conn.close()
        raise RuntimeError("PostgreSQL schema authority mismatch")
    return conn


def qualified_physical_pg_epoch(conn: psycopg.Connection, source: str) -> None:
    # A source-qualified row can survive PostgreSQL PITR onto another WAL
    # timeline. Bind the physical cluster/timeline exactly as the mature
    # PgAdmissionStore::require_pg_writer_epoch does before any host effect.
    physical = conn.execute(
        "SELECT (SELECT system_identifier::text FROM pg_control_system()) AS system_id,"
        " (SELECT timeline_id FROM pg_control_checkpoint()) AS timeline,"
        " (SELECT left(pg_walfile_name(pg_current_wal_lsn()),8)) AS wal_timeline"
    ).fetchone()
    if physical is None or physical["timeline"] < 1 or (
        physical["wal_timeline"] != f'{physical["timeline"]:08X}'
    ):
        raise RuntimeError("PostgreSQL WAL timeline not qualified for release")
    expected_epoch = hashlib.sha256(
        ("ordivon-pg-writer-epoch-v1\0" + source + "\0" +
         str(physical["system_id"]) + "\0" +
         str(physical["timeline"])).encode("utf-8")
    ).hexdigest()
    epoch = conn.execute(
        "SELECT state,source_sha256,promotion_allowed FROM _stage_control "
        "WHERE id='epoch'"
    ).fetchone()
    if (epoch is None or epoch["state"] != "QUALIFIED_EPOCH" or
        epoch["source_sha256"] != expected_epoch or
        not epoch["promotion_allowed"]):
        raise RuntimeError("physical PostgreSQL writer epoch is not operator-qualified")

def qualified_operator(conn: psycopg.Connection, source: str, *, lock: bool) -> None:
    """Operator qualification belongs to PostgreSQL + its privileged role."""
    clause = " FOR UPDATE" if lock else ""
    rows = conn.execute(
        "SELECT id,state,source_sha256,promotion_allowed FROM _stage_control "
        "WHERE id IN ('source','release') ORDER BY id" + clause
    ).fetchall()
    authority = {row["id"]: row for row in rows}
    writer, releaser = authority.get("source"), authority.get("release")
    if (
        writer is None or releaser is None
        or writer["state"] != "QUALIFIED_WRITER"
        or releaser["state"] != "QUALIFIED_RELEASE"
        or not writer["promotion_allowed"]
        or not releaser["promotion_allowed"]
        or writer["source_sha256"] != source
        or releaser["source_sha256"] != source
    ):
        raise RuntimeError("operator-owned PostgreSQL Release qualification absent")
    qualified_physical_pg_epoch(conn,source)
    # Application role may SELECT/lock stage-control but cannot qualify itself.
    allowed = conn.execute(
        "SELECT has_column_privilege(current_user,"
        "  current_schema() || '._stage_control','promotion_allowed','UPDATE') AS allowed"
    ).fetchone()
    if allowed is None or not allowed["allowed"]:
        raise RuntimeError("PostgreSQL role lacks independently granted operator authority")


def original_release_identity(row: dict[str, Any]) -> dict[str, Any]:
    request = {
        "schemaVersion": 1,
        "principal": row["principal"],
        "workspaceId": row["workspace_id"],
        "commit": row["commit_revision"],
        "candidateManifestDigest": row["candidate_manifest_digest"],
        "expectedToolCount": row["expected_tool_count"],
    }
    request_digest = "runtime-release-v1:" + digest(canonical_json(request).encode("utf-8"))
    effect = hashlib.sha256(
        ("runtime-release-effect-v1\0" + row["principal"] + "\0"
         + row["client_request_id"]).encode("utf-8")
    ).hexdigest()
    binding = {
        "contract": "runtime_release_v1",
        "effectId": effect,
        "requestDigest": request_digest,
        "workspaceId": row["workspace_id"],
        "commit": row["commit_revision"],
        "candidateManifestDigest": row["candidate_manifest_digest"],
        "expectedToolCount": row["expected_tool_count"],
        "receiptPath": row["receipt_path"],
    }
    snapshot = json.loads(row["workspace_snapshot_json"])
    if (
        row["contract"] != "runtime_release_v1"
        or row["effect_id"] != effect
        or row["request_digest"] != request_digest
        or row["side_request_digest"] != request_digest
        or row["side_workspace_id"] != row["workspace_id"]
        or row["binding_digest"] != digest(canonical_json(binding).encode("utf-8"))
        or snapshot.get("runtimeReleaseEffectDigest") != row["binding_digest"]
        or row["execution_plan_digest"] != digest(row["execution_plan_json"].encode("utf-8"))
        or row["desired_state"] != "run"
        or row["attempt_number"] != 1
        or (row["resolution"] is None and
            (row["attempt_state"] != "accepted" or row["reservation_state"] != "active"))
        or (row["resolution"] is not None and
            (row["attempt_state"] != row["resolution"] or
             row["reservation_state"] != "released" or
             row["attempt_result_digest"] is None))
    ):
        raise RuntimeError("Release effect/Job binding is incoherent or not in accepted state")
    return binding


_EFFECT_SELECT = """
SELECT j.job_id,j.principal,j.client_request_id,j.workspace_id,
 j.request_digest,j.workspace_snapshot_json,j.execution_plan_json,
 j.execution_plan_digest,j.desired_state,j.resolution,
 a.attempt_id,a.attempt_number,a.state AS attempt_state,
 a.result_digest AS attempt_result_digest,
 c.state AS reservation_state,
 r.effect_id,r.contract,r.request_digest AS side_request_digest,
 r.workspace_id AS side_workspace_id,r.commit_revision,r.candidate_manifest_digest,
 r.expected_tool_count,r.receipt_path,r.binding_digest
FROM jobs j
JOIN attempts a ON a.attempt_id=COALESCE(j.current_attempt_id,
    (SELECT last.attempt_id FROM attempts last
     WHERE last.job_id=j.job_id ORDER BY last.attempt_number DESC LIMIT 1))
    AND a.job_id=j.job_id
JOIN concurrency_reservations c ON c.attempt_id=a.attempt_id
JOIN job_runtime_release_effects r ON r.job_id=j.job_id
WHERE j.principal=%s AND j.client_request_id=%s
"""


def inspect_effect(
    conn: psycopg.Connection, *,
    principal: str, client_request_id: str, effect_id: str,
    commit: str, candidate_manifest_digest: str,
    receipt_root: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    row = conn.execute(_EFFECT_SELECT, (principal, client_request_id)).fetchone()
    if row is None:
        raise RuntimeError("no independently committed principal-owned ReleaseEffect")
    bound = original_release_identity(row)
    if (
        bound["effectId"] != effect_id or bound["commit"] != commit
        or bound["candidateManifestDigest"] != candidate_manifest_digest
    ):
        raise RuntimeError("ReleaseEffect intent does not match committed PostgreSQL identity")
    expected_path = (receipt_root / f"effect-{effect_id}").absolute()
    if Path(row["receipt_path"]) != expected_path:
        raise RuntimeError("ReleaseEffect receipt path differs from operator-owned root")
    return row, bound


def systemd_property(args: argparse.Namespace, name: str) -> str:
    """Read the effective systemd Unit, including its *last* drop-in override."""
    if name not in {"ExecStart", "MainPID", "EnvironmentFiles", "ActiveState",
                    "SubState", "UnitFileState", "KillMode", "Type", "User", "Unit"}:
        raise RuntimeError("unsupported systemd process witness")
    try:
        command = subprocess.run(
            [str(args.systemctl), "show", "--no-pager", "--value",
             f"--property={name}", args.service],
            capture_output=True, text=True, check=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(
            f"RECONCILIATION_REQUIRED: systemd {name} is not observable"
        ) from error
    value = command.stdout.strip()
    if not value or len(value) > 4096:
        raise RuntimeError(f"RECONCILIATION_REQUIRED: invalid systemd {name} witness")
    return value


def qualified_service_executable_path(args: argparse.Namespace) -> Path:
    """The actual systemd ExecStart MUST name the same installed native PG binary.

    Installing bytes at installDir without checking effective ExecStart can
    'succeed' while a later systemd drop-in still boots a different immutable
    candidate. Tool catalog equality is not process image identity.
    """
    effective = systemd_property(args, "ExecStart")
    paths = re.findall(r"(?:^|\{)\s*path=([^;{}\n]+?)\s*;", effective)
    if len(paths) != 1:
        raise RuntimeError(
            "PG release preflight rejected: systemd ExecStart is not one native executable"
        )
    path = Path(paths[0].strip())
    expected = args.install_dir / "ordivon-runtime-pg"
    if not path.is_absolute() or path != expected:
        raise RuntimeError(
            "PG release preflight rejected: effective systemd ExecStart "
            "does not consume the Operator's installed PG binary"
        )
    return expected


def expected_runner_path(args: argparse.Namespace) -> Path:
    # A PG release never has a valid MainPID without its native Runner.
    # The actual Runner binding still comes from effective systemd, not a
    # caller-authored manifest or an optional binary list.
    require_complete_native_release(args)
    return args.install_dir / "ordivon-runtime-runner"


def effective_systemd_runner_binding(args: argparse.Namespace) -> str | None:
    """Get the final Runner assignment from systemd's effective EnvironmentFiles.

    EnvironmentFiles are loaded in Unit precedence order, including late
    drop-ins that silently supersede the base envFile. Reuse the mature
    environment parser and refuse ambiguous/non-regular source files.
    """
    files = systemd_property(args, "EnvironmentFiles").splitlines()
    if not files or len(files) > 32:
        raise RuntimeError("unqualified effective systemd EnvironmentFiles")
    paths: list[Path] = []
    runner = None
    for entry in files:
        match = re.fullmatch(
            r"(/[^()\r\n]{1,2048}) \(ignore_errors=(yes|no)\)", entry.strip(),
        )
        if match is None:
            raise RuntimeError("unsupported effective systemd EnvironmentFile")
        path = Path(match[1])
        paths.append(path)
        if not path.exists() and match[2] == "yes":
            continue
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("non-regular effective systemd EnvironmentFile")
        values = DEPLOY["load_environment_file"](path)
        if "ORDIVON_PG_RUNNER" in values:
            runner = values["ORDIVON_PG_RUNNER"]
    if args.env_file not in paths:
        raise RuntimeError("operator EnvironmentFile is not consumed by systemd")
    return runner


def qualified_runner_binding(args: argparse.Namespace) -> None:
    expected = expected_runner_path(args)
    # The declared base file is not authority: a later systemd drop-in can
    # override this value. Compare the effective ordered Unit environment.
    try:
        if (
            DEPLOY["load_environment_file"](args.env_file).get("ORDIVON_PG_RUNNER")
            != str(expected)
            or effective_systemd_runner_binding(args) != str(expected)
        ):
            raise RuntimeError("configured/effective Runner mismatch")
    except (OSError, UnicodeError, RuntimeError, ValueError) as error:
        raise RuntimeError(
            "PG release preflight rejected: effective systemd Runner "
            "does not consume the installed native Runner"
        ) from error


def verified_live_service_executable(args: argparse.Namespace) -> dict[str, Any]:
    """Bind the running systemd MainPID's executable inode+bytes to installDir.

    This is independent of a working network MCP catalog. Reading the live
    /proc/<MainPID>/exe descriptor detects an old deleted inode retained after
    replacement, as well as a different active path or digest.
    """
    try:
        expected = qualified_service_executable_path(args)
        text_pid = systemd_property(args, "MainPID")
        if not re.fullmatch(r"[1-9][0-9]{0,9}", text_pid):
            raise RuntimeError("invalid service MainPID")
        pid = int(text_pid)
        proc = Path(f"/proc/{pid}/exe")
        live_path = os.readlink(proc)
        if live_path != str(expected):
            raise RuntimeError("active process image path differs from installed artifact")
        with proc.open("rb") as active:
            live_hash = hashlib.file_digest(active, "sha256").hexdigest()
        candidate_hash = DEPLOY["sha256"](expected)
        if candidate_hash != f"sha256:{live_hash}":
            raise RuntimeError("active executable bytes differ from installed candidate")
        if systemd_property(args, "MainPID") != text_pid:
            raise RuntimeError("systemd MainPID changed during active image attestation")
    except (OSError, ValueError, UnicodeError, RuntimeError) as error:
        raise RuntimeError(
            "RECONCILIATION_REQUIRED: live systemd process does not consume installed Runtime"
        ) from error
    image = {
        "path": live_path,
        "digest": candidate_hash,
        "mainPid": pid,
        "witness": "systemd_MainPID_proc_exe",
    }
    return image


def release_artifact_identity(records: object) -> dict[str, tuple[str, int, int, str]]:
    """Exact path-independent identity; duplicate records never collapse into a set."""
    if not isinstance(records, list):
        raise RuntimeError("release artifact inventory is not a list")
    result = {}
    for entry in records:
        if not isinstance(entry, dict):
            raise RuntimeError("invalid release artifact record")
        name, kind = entry.get("name"), entry.get("kind")
        mode, size, checksum = entry.get("mode"), entry.get("bytes"), entry.get("digest")
        if (not isinstance(name, str) or not name or name in result
                or not isinstance(kind, str) or type(mode) is not int
                or type(size) is not int or size < 0
                or not isinstance(checksum, str) or not DIGEST.fullmatch(checksum)):
            raise RuntimeError("invalid or duplicate release artifact identity")
        result[name] = (kind, mode, size, checksum)
    return result


def committed_candidate_identity(
    args: argparse.Namespace, manifest_digest: str,
) -> dict[str, tuple[str, int, int, str]]:
    """Derive expected bytes from the same manifest buffer whose digest is approved."""
    raw = args.candidate_manifest.read_bytes()
    if digest(raw) != manifest_digest:
        raise RuntimeError("committed candidate manifest digest changed")
    manifest = json.loads(raw)
    identity = release_artifact_identity(manifest.get("artifacts"))
    specs = DEPLOY["release_artifact_specs"](args)
    if set(identity) != {str(spec["name"]) for spec in specs}:
        raise RuntimeError("committed candidate artifact inventory changed")
    for spec in specs:
        kind, mode, _, _ = identity[str(spec["name"])]
        if kind != spec["kind"] or mode != int(spec["mode"]):
            raise RuntimeError("committed candidate artifact profile changed")
    return identity


CACHE_PRESSURE_SERVICE = "ordivon-runtime-pg-cache-pressure.service"
CACHE_PRESSURE_TIMER = "ordivon-runtime-pg-cache-pressure.timer"
CACHE_PRESSURE_LOCK = Path("/run/ordivon-pg-cache-pressure.lock")
CACHE_PRESSURE_PYTHON = "/opt/ordivon/runtime-cache-pressure/current/.venv/bin/python"
CACHE_PRESSURE_POLICY = "/opt/ordivon/runtime-cache-pressure/current/policy.json"
CACHE_PRESSURE_STATE = "/var/lib/ordivon/pg-candidate/cache-pressure-observation.json"

# First installation can create only the fixed existing cache-pressure
# profile's support files. Both native binaries and other release profiles
# still require an installed preimage.
CACHE_PRESSURE_FIRST_INSTALL_ARTIFACTS = frozenset({
    "ordivon-runtime-pg-buildcache-evict", "ordivon-runtime-pg-cache-pressure",
    "ordivon-runtime-pressure-control", "mcp_probe.py",
    "ordivon_runtime_pg_operator.py", "ordivon-runtime-deploy",
})


def first_install_artifacts(args: argparse.Namespace) -> frozenset[str]:
    if getattr(args, "include_pg_cache_pressure", False) is True:
        return CACHE_PRESSURE_FIRST_INSTALL_ARTIFACTS
    return frozenset()


def observe_artifact_preimage(
    root: Path, spec: dict[str, Any], allowed_absent: frozenset[str],
) -> dict[str, Any]:
    name = str(spec["name"])
    path = root / name
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        if name in allowed_absent and spec["kind"] != "binary":
            return {"name": name, "kind": spec["kind"], "present": False}
        raise RuntimeError(f"installed Runtime artifact missing/unsafe: {name}") from None
    if not stat.S_ISREG(metadata.st_mode):
        raise RuntimeError(f"installed Runtime artifact missing/unsafe: {name}")
    return {**DEPLOY["artifact_description"](path, spec, enforce_mode=False), "present": True}


def sync_release_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)




def qualified_cache_pressure_binding(args: argparse.Namespace) -> None:
    """Only an already-bound and quiesced existing consumer may be replaced.

    Never migrate live service paths or disable/enable a timer implicitly in
    the legacy payload installer. The independent outer release owner must
    preserve the original unit/timer preimage and restore it after health.
    """
    if not getattr(args, "include_pg_cache_pressure", False):
        return
    service = argparse.Namespace(**vars(args))
    service.service = CACHE_PRESSURE_SERVICE
    timer = argparse.Namespace(**vars(args))
    timer.service = CACHE_PRESSURE_TIMER
    python = CACHE_PRESSURE_PYTHON
    expected = [
        python, "-B", str(args.install_dir / "ordivon-runtime-pg-cache-pressure"),
        "--policy-file", CACHE_PRESSURE_POLICY,
        "--state-file", CACHE_PRESSURE_STATE,
        "--lock-file", str(CACHE_PRESSURE_LOCK), "--apply",
    ]
    effective = systemd_property(service, "ExecStart")
    # No shell, wrapper, multiple ExecStart commands or alternate lock path.
    paths = re.findall(r"(?:^|\{)\s*path=([^;{}\n]+?)\s*;", effective)
    argv = re.findall(r"(?:^|;)\s*argv\[\]=([^;{}\n]+?)\s*;", effective)
    if paths != [python] or argv != [" ".join(expected)]:
        raise RuntimeError("PG cache pressure consumer is not bound to the same installed payload")
    for unit, prop, wanted in (
        (timer, "Unit", CACHE_PRESSURE_SERVICE),
        (timer, "UnitFileState", "disabled"),
        (timer, "ActiveState", "inactive"),
        (service, "ActiveState", "inactive"),
        (service, "SubState", "dead"),
        (service, "MainPID", "0"),
        (service, "KillMode", "control-group"),
        (service, "Type", "oneshot"),
        (service, "User", "root"),
    ):
        if systemd_property(unit, prop) != wanted:
            raise RuntimeError("PG cache pressure consumer is not persistently quiesced")
    if systemd_property(timer, "UnitFileState") != "disabled" or systemd_property(timer, "ActiveState") != "inactive":
        raise RuntimeError("PG cache pressure timer changed during observation")


# The four native packages already have separate physical owners. Only the
# selected payload and optional reclaimer are part of a Runtime ReleaseEffect.
NATIVE_PAYLOAD = "ordivon-runtime-pg-payload"
NATIVE_RECLAIMER = "ordivon-runtime-pg-reclaimer"
NATIVE_INSTALL = Path("/usr/local/libexec/ordivon")


def native_package_files(name: str) -> set[Path]:
    paths = {Path("/usr/share/licenses") / name / "LICENSE"}
    if name == NATIVE_PAYLOAD:
        paths.update(NATIVE_INSTALL / n for n in (
            "ordivon-runtime-pg", "ordivon-runtime-runner", "mcp_probe.py",
        ))
        paths.add(Path("/usr/share/doc") / name / "input-identity.json")
    elif name == NATIVE_RECLAIMER:
        paths.add(NATIVE_INSTALL / "ordivon-runtime-pg-reclaim")
    else:
        raise RuntimeError("unknown native Runtime package")
    return paths


def native_archive(record: dict[str, Any], name: str) -> tuple[Path, str, dict[Path, tuple[int, str]]]:
    """Use native package identity and exact regular-file content, not filename."""
    if set(record) != {"path", "digest"} or not isinstance(record["path"], str):
        raise RuntimeError("invalid native package commitment")
    path = Path(record["path"])
    if not path.is_absolute() or path.resolve() != path or not path.is_file():
        raise RuntimeError("native package archive must be an exact absolute regular file")
    for parent in (path, *path.parents):
        metadata = parent.stat()
        if metadata.st_uid != 0 or metadata.st_mode & 0o022:
            raise RuntimeError("native package archive is not independently root-owned")
    if DEPLOY["sha256"](path) != record["digest"]:
        raise RuntimeError("native package archive digest changed")
    package = DEPLOY["run"](["/usr/bin/pacman", "-Qp", "--", str(path)]).stdout.split()
    if len(package) != 2 or package[0] != name:
        raise RuntimeError("native package name differs from release owner")
    files = native_package_files(name)
    dirs = {parent for p in files for parent in p.parents} - {Path("/")}
    observed: dict[Path, tuple[int, str]] = {}
    with tarfile.open(path) as archive:
        seen = set()
        for member in archive:
            if member.name in seen:
                raise RuntimeError("duplicate native package member")
            seen.add(member.name)
            if member.name in {".PKGINFO", ".BUILDINFO", ".MTREE"} and member.isfile():
                if member.name == ".PKGINFO":
                    metadata = archive.extractfile(member).read().decode()
                    if any(line.startswith(("conflict = ", "replaces = ", "provides = ", "backup = "))
                           for line in metadata.splitlines()):
                        raise RuntimeError("native package changes unrelated package authority")
                continue
            key = Path("/") / member.name
            if member.isdir() and key in dirs and member.uid == member.gid == 0 and member.mode == 0o755:
                continue
            allowed_modes = ({0o755} if key.name in {"ordivon-runtime-pg", "ordivon-runtime-runner"}
                             else {0o750, 0o755} if key.name == "ordivon-runtime-pg-reclaim"
                             else {0o644})
            if (not member.isfile() or key not in files or member.uid != 0 or member.gid != 0
                    or member.mode not in allowed_modes):
                raise RuntimeError("unexpected native package member")
            digest = hashlib.file_digest(archive.extractfile(member), "sha256").hexdigest()
            observed[key] = (member.mode, "sha256:" + digest)
    if DEPLOY["sha256"](path) != record["digest"]:
        raise RuntimeError("native package archive changed during observation")
    if set(observed) != files:
        raise RuntimeError("incomplete native package file inventory")
    return path, package[1], observed


def native_file_identity(path: Path) -> tuple[int, str]:
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("native package file missing or unsafe")
    metadata = path.stat()
    if metadata.st_uid != 0 or metadata.st_gid != 0:
        raise RuntimeError("native package file ownership differs")
    return stat.S_IMODE(metadata.st_mode), DEPLOY["sha256"](path)


def native_package_support(
    args: argparse.Namespace, manifest: dict[str, Any], item: dict[str, Any],
) -> dict[str, Any] | None:
    """The helper source is a Git commitment, not an ALPM transaction field."""
    if not isinstance(item, dict):
        raise RuntimeError("invalid native package release record")
    fields = {"name", "previous", "candidate"}
    if set(item) == fields:
        return None
    if set(item) != fields | {"support"} or item["name"] != NATIVE_PAYLOAD:
        raise RuntimeError("invalid native package release record")
    if manifest.get("commit") != args.commit:
        raise RuntimeError("native support source commit differs")
    support = DEPLOY["committed_operator_source"](
        args.git, args.source_repo, args.commit, "mcp_probe.py", 0o644,
    )
    if item["support"] != support:
        raise RuntimeError("native support differs from committed Git source")
    return support


def verify_native_package_receipt(
    args: argparse.Namespace, manifest: dict[str, Any], package_plan: object,
) -> None:
    """Reconcile existing receipts without changing their bytes or replaying ALPM."""
    records = manifest["nativePackages"]
    if (not isinstance(records, list) or not records or not isinstance(package_plan, list)
            or len(records) != len(package_plan)):
        raise RuntimeError("RECONCILIATION_REQUIRED: native package receipt differs")
    for record, item in zip(records, package_plan, strict=True):
        support = native_package_support(args, manifest, record)
        if (not isinstance(item, dict)
                or set(item) != {"name", "previous", "candidate", "oldVersion", "newVersion"}
                or any(item[key] != record[key] for key in ("name", "previous", "candidate"))):
            raise RuntimeError("RECONCILIATION_REQUIRED: native package receipt differs")
        _, version, files = native_archive(item["candidate"], item["name"])
        if version != item["newVersion"]:
            raise RuntimeError("RECONCILIATION_REQUIRED: native package receipt version differs")
        if support is not None and files.get(NATIVE_INSTALL / support["name"]) != (0o644, support["sourceSha256"]):
            raise RuntimeError("RECONCILIATION_REQUIRED: native package support differs from committed source")
        verify_native_package_install(item["name"], version, files)


def native_package_plan(args: argparse.Namespace, expected: dict[str, tuple[str, int, int, str]]) -> list[dict[str, Any]]:
    """Return exact archive transactions, or the still-unmanaged legacy path."""
    owners = {name: DEPLOY["installed_package_owner"](args.install_dir / name) for name in expected}
    manifest_bytes = args.candidate_manifest.read_bytes()
    if "sha256:" + hashlib.sha256(manifest_bytes).hexdigest() != args.candidate_manifest_digest:
        raise RuntimeError("native package manifest differs from committed release")
    manifest = DEPLOY["decode_release_record"](manifest_bytes)
    records = manifest.get("nativePackages")
    if not any(owners.values()) and records is None:
        return []
    supported = {"ordivon-runtime-pg": NATIVE_PAYLOAD, "ordivon-runtime-runner": NATIVE_PAYLOAD}
    if "ordivon-runtime-pg-reclaim" in expected:
        supported["ordivon-runtime-pg-reclaim"] = NATIVE_RECLAIMER
    if args.install_dir != NATIVE_INSTALL or owners != supported:
        raise RuntimeError("mixed or unsupported native package ownership")
    if not isinstance(records, list) or len(records) != len(set(owners.values())):
        raise RuntimeError("package-owned release requires exact native package commitments")
    plan = []
    seen = set()
    for item in records:
        support = native_package_support(args, manifest, item)
        name = item["name"]
        if name not in owners.values() or name in seen:
            raise RuntimeError("duplicate or unrelated native package")
        seen.add(name)
        old_path, old_version, old_files = native_archive(item["previous"], name)
        new_path, new_version, new_files = native_archive(item["candidate"], name)
        if DEPLOY["run"](["/usr/bin/pacman", "-Q", name]).stdout.split() != [name, old_version]:
            raise RuntimeError("native package installed version changed")
        if int(DEPLOY["run"](["/usr/bin/vercmp", new_version, old_version]).stdout) <= 0:
            raise RuntimeError("native release must advance the installed package version")
        for path, previous in old_files.items():
            if DEPLOY["installed_package_owner"](path) != name or native_file_identity(path) != previous:
                raise RuntimeError("native package preimage differs from installed files")
            if path.parent == args.install_dir:
                if path.name in expected:
                    _, mode, _, checksum = expected[path.name]
                    if new_files[path] != (mode, checksum):
                        raise RuntimeError("native package differs from committed candidate")
                elif support is not None and path.name == support["name"]:
                    if new_files[path] != (0o644, support["sourceSha256"]):
                        raise RuntimeError("native package support differs from committed source")
                elif new_files[path] != previous:
                    raise RuntimeError("native package changes an unselected consumer")
        plan.append({"name": name, "previous": item["previous"], "candidate": item["candidate"],
                     "oldVersion": old_version, "newVersion": new_version})
    return plan


def apply_native_packages(plan: list[dict[str, Any]], *, previous: bool = False) -> None:
    """Native ALPM owns installation and rollback; never rewrite its files."""
    selection = "previous" if previous else "candidate"
    versions = "oldVersion" if previous else "newVersion"
    paths = []
    selected = []
    for item in plan:
        name = item["name"]
        _, old_version, old_files = native_archive(item["previous"], name)
        _, new_version, new_files = native_archive(item["candidate"], name)
        installed = DEPLOY["run"](["/usr/bin/pacman", "-Q", name]).stdout.split()
        allowed_versions = {old_version, new_version} if previous else {old_version}
        if len(installed) != 2 or installed[0] != name or installed[1] not in allowed_versions:
            raise RuntimeError("unqualified native package cutover version")
        for path, identity in old_files.items():
            allowed = {identity, new_files[path]} if previous else {identity}
            if DEPLOY["installed_package_owner"](path) != name or native_file_identity(path) not in allowed:
                raise RuntimeError("unqualified native package cutover file")
        path = Path(item[selection]["path"])
        version, files = (old_version, old_files) if previous else (new_version, new_files)
        if version != item[versions] or DEPLOY["sha256"](path) != item[selection]["digest"]:
            raise RuntimeError("native package differs from qualified plan")
        paths.append(str(path))
        selected.append((name, version, files))
    DEPLOY["run"](["/usr/bin/pacman", "-U", "--noconfirm", "--", *paths])
    for name, version, files in selected:
        verify_native_package_install(name, version, files)


def verify_native_package_install(name: str, version: str, files: dict[Path, tuple[int, str]]) -> None:
    if DEPLOY["run"](["/usr/bin/pacman", "-Q", name]).stdout.split() != [name, version]:
        raise RuntimeError("native package transaction version differs")
    for path, identity in files.items():
        if DEPLOY["installed_package_owner"](path) != name or native_file_identity(path) != identity:
            raise RuntimeError("native package installed bytes or ownership differ")


# Operator provisioned, never selected by the ReleaseEffect or candidate.
RUNTIME_TRUSTED_ROOT = Path("/etc/ordivon/ordivon-runtime-pg-release-trusted-root.jsonl")
RUNTIME_PROVENANCE = Path("/var/lib/ordivon/runtime-pg-release-attestations")


def read_operator_material(path: Path) -> bytes:
    if (not path.is_absolute() or path.resolve() != path or not path.is_file()
            or path.stat().st_nlink != 1):
        raise RuntimeError("inexact operator material")
    for item in (path, *path.parents):
        metadata = item.stat()
        if metadata.st_uid != 0 or metadata.st_mode & 0o022:
            raise RuntimeError("unmanaged operator material")
    return path.read_bytes()


def verify_package_attestations(args: argparse.Namespace, commitment: str) -> None:
    """Verify the original manifest and PG pair before dispatch, never during downtime."""
    stage = "committed release projection"
    try:
        raw = args.candidate_manifest.read_bytes()
        if digest(raw) != commitment:
            raise RuntimeError("changed release commitment")
        manifest = DEPLOY["decode_release_record"](raw)
        # Reconstruct from local Git + exact tag, not a caller-supplied signer.
        DEPLOY["require_attested_projection"](args, manifest)
        proof = manifest["releaseProvenance"]
        records = release_artifact_identity(manifest["artifacts"])
        if set(records) != _REQUIRED_NATIVE_RELEASE_BINARIES:
            raise RuntimeError("expected the exact PG pair")
        expected = {name: row[3] for name, row in records.items()}
        expected["candidate-manifest.json"] = proof["manifestDigest"]
        with tempfile.TemporaryDirectory(prefix="ordivon-release-offline-") as private:
            home = Path(private)
            env = {"PATH": "/usr/bin:/bin", "HOME": private,
                   "GH_CONFIG_DIR": private, "GH_NO_UPDATE_NOTIFIER": "1"}
            stage = "operator trusted root"
            anchor = home / "trusted_root.jsonl"
            anchor.write_bytes(read_operator_material(RUNTIME_TRUSTED_ROOT))
            subjects = DEPLOY["attested_subjects"](args)
            if len(subjects) != len(expected) or {p.name for p in subjects} != set(expected):
                raise RuntimeError("incomplete protected release witnesses")
            for subject in subjects:
                stage = f"{subject.name} content"
                snapshot = home / subject.name
                snapshot.write_bytes(subject.read_bytes())
                checksum = DEPLOY["sha256"](snapshot)
                if checksum != expected[subject.name]:
                    raise RuntimeError("changed protected release subject")
                stage = f"{subject.name} operator bundle"
                bundle = home / (checksum + ".jsonl")
                bundle.write_bytes(read_operator_material(RUNTIME_PROVENANCE / bundle.name))
                stage = f"{subject.name} signature"
                result = subprocess.run([
                    *DEPLOY["release_attestation_command"](snapshot, proof),
                    "--bundle", str(bundle), "--custom-trusted-root", str(anchor),
                ], cwd=home, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, timeout=15, check=False)
                if result.returncode:
                    raise RuntimeError("release signature unverified")
            stage = "post-verification release identity"
            if (DEPLOY["sha256"](args.candidate_manifest) != commitment
                    or any(DEPLOY["sha256"](p) != expected[p.name] for p in DEPLOY["attested_subjects"](args))):
                raise RuntimeError("protected release changed during verification")
    except (OSError, RuntimeError, KeyError, TypeError, ValueError, subprocess.TimeoutExpired) as error:
        raise PreDispatchNoPhysicalEffect(
            f"PG release preflight rejected: offline verification failed at {stage}"
        ) from error


def pre_dispatch_preflight(args: argparse.Namespace, effect: dict[str, Any]) -> None:
    _, summary = physical_preflight(args, effect)
    if summary["nativePackages"]:
        verify_package_attestations(args, effect["candidateManifestDigest"])


def physical_preflight(args: argparse.Namespace, effect: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    require_complete_native_release(args)
    # Full candidate manifest/ref/installed binary checks are the SAME
    # release primitives that the existing Runtime installer uses.
    specs = list(DEPLOY["release_artifact_specs"](args))
    candidate = DEPLOY["candidate_artifacts"](args)
    summary, blockers = DEPLOY["validate_candidate_manifest"](args, candidate)
    authorisation = DEPLOY["required_ref_authority"](
        args.git, args.source_repo, args.commit, args.require_ref,
    )
    if not authorisation["authorized"]:
        blockers.append("candidate is not authorized by required source ref")
    if effect["candidateManifestDigest"] != DEPLOY["sha256"](args.candidate_manifest):
        blockers.append("effect references different candidate manifest bytes")
    if effect["expectedToolCount"] != args.expected_tool_count:
        blockers.append("operator expectedToolCount differs from committed release")
    if args.confirm_commit != args.commit:
        blockers.append("operator confirm-commit does not match committed source")
    for spec in specs:
        try:
            observe_artifact_preimage(args.install_dir, spec, first_install_artifacts(args))
        except (OSError, RuntimeError) as error:
            blockers.append(str(error))
    try:
        summary["nativePackages"] = native_package_plan(args, release_artifact_identity(candidate))
    except (OSError, RuntimeError, ValueError, TypeError, tarfile.TarError) as error:
        blockers.append(str(error))
    if blockers:
        # Candidate/source/installed-byte qualification is complete and read-only.
        # Do not let an already-proven NO-GO be shadowed by later service probes.
        raise PreDispatchNoPhysicalEffect(
            "PG release preflight rejected: " + "; ".join(blockers)
        )
    # A configured Unit can be healthy and expose the same MCP catalog while
    # executing a *different* binary from a last-wins systemd drop-in.
    # These live service probes remain ordinary fail-closed reconciliation
    # boundaries in this P0 repair; do not silently broaden zero-effect policy.
    qualified_service_executable_path(args)
    qualified_runner_binding(args)
    qualified_cache_pressure_binding(args)
    return specs, summary


def effect_request(args: argparse.Namespace, bound: dict[str, Any]) -> dict[str, Any]:
    return {
        "contract": "runtime_release_v1",
        "effectId": bound["effectId"],
        "requestDigest": bound["requestDigest"],
        "commit": bound["commit"],
        "candidateManifestDigest": bound["candidateManifestDigest"],
        "expectedToolCount": bound["expectedToolCount"],
        "sourceRepo": str(args.source_repo.absolute()),
        "candidateDir": str(args.candidate_dir.absolute()),
        "candidateManifest": str(args.candidate_manifest.absolute()),
        "installDir": str(args.install_dir.absolute()),
        "envFile": str(args.env_file.absolute()),
        "receiptRoot": str(args.receipt_root.absolute()),
        "service": args.service,
        "requiredRef": args.require_ref,
        "requiredTools": list(args.required_tools),
        "releaseArtifacts": [
            {"name": x["name"], "kind": x["kind"], "mode": x["mode"]}
            for x in DEPLOY["release_artifact_specs"](args)
        ],
    }


def dispatch_claim(
    conn: psycopg.Connection, args: argparse.Namespace,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One durable operator dispatch generation, before any host mutation.

    Repeated invocation is rejected even after an unknown COMMIT; the caller
    must inspect the exact PG row + existing receipt, not redispatch.
    """
    conn.isolation_level = psycopg.IsolationLevel.SERIALIZABLE
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ADMISSION_LOCK,))
        qualified_operator(conn, args.source_sha256, lock=True)
        row, bound = inspect_effect(
            conn, principal=args.principal, client_request_id=args.client_request_id,
            effect_id=args.effect_id, commit=args.commit,
            candidate_manifest_digest=args.candidate_manifest_digest,
            receipt_root=args.receipt_root,
        )
        if row["resolution"] is not None:
            raise RuntimeError("ReleaseEffect already terminal; dispatch must not replay")
        existing = conn.execute(
            "SELECT event_sequence FROM job_events WHERE job_id=%s "
            "AND event_type=%s",
            (row["job_id"], DISPATCH_EVENT),
        ).fetchone()
        if existing is not None:
            raise RuntimeError("RECONCILIATION_REQUIRED: operator dispatch was already committed")
        # Source-qualified PG admission serializes on this lock as well.
        # Replay with the same clientRequestId never passes this guard twice.
        observed_ms = int(time.time() * 1000)
        detail = canonical_json({
            "effectId": bound["effectId"],
            "requestDigest": bound["requestDigest"],
            "commit": bound["commit"],
        })
        next_seq = conn.execute(
            "SELECT COALESCE(MAX(event_sequence),0)+1 AS next FROM job_events WHERE job_id=%s",
            (row["job_id"],),
        ).fetchone()["next"]
        event_id = "event-" + os.urandom(16).hex()
        conn.execute(
            "INSERT INTO job_events(event_id,job_id,attempt_id,event_sequence,"
            "event_type,origin,previous_state,new_state,reason_code,detail_json,"
            "detail_digest,observed_at_ms) "
            "VALUES(%s,%s,%s,%s,%s,'OPERATOR_DERIVED',NULL,NULL,"
            "'RELEASE_OPERATOR_DISPATCH_COMMITTED',%s,%s,%s)",
            (event_id,row["job_id"],row["attempt_id"],next_seq,DISPATCH_EVENT,
             detail,digest(detail.encode()),observed_ms),
        )
    # DB COMMIT acknowledgment is the boundary. A failed/ambiguous COMMIT
    # above is never followed by host installation.
    return row, bound


def active_executions(conn: psycopg.Connection, release_job_id: str) -> list[str]:
    rows = conn.execute(
        # Resolved orphans can retain a reservation; use the same consumer
        # predicate as PG Workspace retirement, including all Attempts.
        "SELECT j.job_id FROM jobs j WHERE j.job_id <> %s AND ("
        "j.resolution IS NULL OR EXISTS (SELECT 1 FROM attempts a "
        "JOIN concurrency_reservations r ON r.attempt_id=a.attempt_id "
        "WHERE a.job_id=j.job_id AND r.state IN ('active','held_orphaned'))) "
        "ORDER BY j.created_at_ms, j.job_id LIMIT 64", (release_job_id,),
    ).fetchall()
    return [row["job_id"] for row in rows]


def pg_mcp_readiness(
    args: argparse.Namespace, *, previous_image: bool = False,
    probe_wait_seconds: float | None = None,
) -> dict[str, Any]:
    """Use PG-native MCP and provider evidence for new or restored binaries.

    A rollback may restore an older, valid tool catalog: the *new* candidate
    tool count is not a requirement for the original installed preimage.
    """
    require_complete_native_release(args)
    environment = DEPLOY["load_environment_file"](args.env_file)
    bind = environment.get("ORDIVON_PG_BIND")
    token = environment.get("ORDIVON_PG_TOKEN")
    if not bind or not token or len(token) < 32:
        raise RuntimeError("native PG MCP bind/token missing from operator service")
    if not DEPLOY["service_active"](args.systemctl,args.service):
        raise RuntimeError("qualified PG Runtime service is not active")
    wait_seconds = args.wait_seconds if probe_wait_seconds is None else probe_wait_seconds
    probe = DEPLOY["probe_catalog"](
        f"http://{bind}/mcp",
        token,
        client_name="ordivon-runtime-pg-operator",
        expected_tool_count=None if previous_image else args.expected_tool_count,
        required_tools=() if previous_image else tuple(args.required_tools),
        wait_seconds=wait_seconds,
        require_modern=True,
        allow_legacy_fallback=False,
    )
    if previous_image and (
        not isinstance(probe, dict)
        or type(probe.get("toolCount")) is not int
        or probe["toolCount"] < 1
    ):
        raise RuntimeError("restored PG MCP catalog has no qualified tools")
    # Catalog/HTTP readiness proves a service responds, not which image or
    # actual Runner its execution provider consumes. Use existing OS and
    # authenticated native Runtime consumers, not a second config parser.
    image = verified_live_service_executable(args)
    runner = expected_runner_path(args)
    try:
        described = McpClient(
            f"http://{bind}/mcp", token,
            "ordivon-runtime-pg-operator-runner-witness",
            timeout=min(15.0, max(0.05, wait_seconds)),
        ).call_tool("runtime.describe", {"schemaVersion": 1})
        targets = described.get("targets")
        if not isinstance(targets, list) or len(targets) != 1:
            raise RuntimeError("native Runner target projection is incomplete")
        provider = targets[0].get("executionProvider")
        if (
            targets[0].get("target") != "local_linux"
            or not isinstance(provider, dict)
            or provider.get("contract") != "local_linux_runner_v1"
            or provider.get("executableDigest") != DEPLOY["sha256"](runner)
        ):
            raise RuntimeError("native Runner provider digest differs from installed Runner")
        image["runnerDigest"] = provider["executableDigest"]
        image["runnerWitness"] = "authenticated_runtime_describe"
    except (OSError, RuntimeError, ValueError, TypeError) as error:
        raise RuntimeError(
            "RECONCILIATION_REQUIRED: actual Runtime Runner does not match installed candidate"
        ) from error
    return {**probe, "activeRuntimeImage": image}


def require_release_preimage(
    root: Path, specs: list[dict[str, Any]], baseline: list[dict[str, Any]],
    allowed_absent: frozenset[str] = frozenset(),
) -> None:
    """Re-observe exact present bytes/modes AND proven absent paths."""
    try:
        records = {item["name"]: item for item in baseline}
        if len(records) != len(baseline) or set(records) != {str(x["name"]) for x in specs}:
            raise RuntimeError("incomplete or duplicate release preimage")
        for spec in specs:
            name = str(spec["name"])
            expected = records[name]
            if expected["kind"] != spec["kind"] or type(expected.get("present")) is not bool:
                raise RuntimeError("invalid release preimage")
            observed = observe_artifact_preimage(root, spec, allowed_absent)
            if observed["present"] != expected["present"]:
                raise RuntimeError("release artifact presence changed")
            if observed["present"]:
                if release_artifact_identity([observed]) != release_artifact_identity([expected]):
                    raise RuntimeError("release artifact bytes or mode changed")
            elif expected != observed:
                raise RuntimeError("invalid absent artifact preimage")
    except (OSError, RuntimeError, KeyError, TypeError) as error:
        raise RuntimeError("release preimage cannot be qualified") from error


def require_known_cutover(
    root: Path, specs: list[dict[str, Any]], baseline: list[dict[str, Any]],
    expected: dict[str, tuple[str, int, int, str]], allowed_absent: frozenset[str],
) -> None:
    """Rollback only the exact old/new generation, not unknown new content."""
    records = {item["name"]: item for item in baseline}
    for spec in specs:
        name = str(spec["name"])
        current = observe_artifact_preimage(root, spec, allowed_absent)
        original = records[name]
        if not current["present"]:
            if original["present"]:
                raise RuntimeError("previously installed artifact disappeared during cutover")
            continue
        actual = release_artifact_identity([current])[name]
        if actual != expected[name] and (
            not original["present"] or actual != release_artifact_identity([original])[name]
        ):
            raise RuntimeError("unqualified artifact appeared during cutover")


@contextmanager
def release_cutover_fence(
    conn: psycopg.Connection, args: argparse.Namespace, release_job_id: str,
):
    """The existing PG drain and cutover transaction, independent of the OS.

    The physical consumer must perform its entire cutover within this scope.
    A yielded epoch is a live transaction observation, not a reusable grant.
    No host action is admitted by the unlocked drain observation alone.
    """
    # Terminal writers need the source row to complete existing Jobs. Do not
    # hold the admission lock or source row while waiting for them to settle.
    conn.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
    deadline = time.monotonic() + args.drain_seconds
    while True:
        active = active_executions(conn, release_job_id)
        if not active:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("PG execution drain timed out: " + ", ".join(active))
        time.sleep(0.1)
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ADMISSION_LOCK,))
        qualified_operator(conn, args.source_sha256, lock=True)
        epoch = conn.execute(
            "SELECT source_sha256 FROM _stage_control WHERE id='epoch'"
        ).fetchone()
        if active_executions(conn, release_job_id):
            raise RuntimeError("new PG Job appeared before release cutover")
        yield epoch["source_sha256"] if epoch else None


def windows_regular_file(path: Path) -> Path:
    if not path.is_absolute():
        raise RuntimeError("Windows operator requires absolute local inputs")
    # Check actual filesystem topology, including Windows junctions.
    for part in (path, *path.parents):
        info = part.lstat()
        if part.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
            raise RuntimeError("Windows release input crosses a reparse point")
    if not path.is_file():
        raise RuntimeError("Windows release input is not a regular file")
    return path


def windows_read_json(path: Path) -> tuple[dict[str, Any], bytes]:
    with windows_regular_file(path).open("rb") as stream:
        raw = stream.read(1_048_577)
    if len(raw) > 1_048_576:
        raise RuntimeError("Windows release record exceeds its bounded size")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise RuntimeError("Windows release record must be an object")
    return value, raw


def windows_profile(args: argparse.Namespace) -> dict[str, Any]:
    # The independently installed operator owns this effect-specific profile,
    # as it owns its PG DSN. It is not an MCP argument or a Job-supplied flag.
    raw = os.environ.get("ORDIVON_PG_RELEASE_WINDOWS_PROFILE")
    if not raw:
        raise RuntimeError("independent Windows release operator profile unavailable")
    profile, _ = windows_read_json(Path(raw))
    strings = {
        "effectId", "commit", "candidateManifestDigest", "service", "account",
        "nodeId", "sourceRef", "gh", "ghSha256", "archive", "archiveSha256",
        "operatorScript", "previousBinary", "previousBinarySha256",
        "previousLauncher", "previousLauncherSha256", "previousEnvironmentSha256",
        "previousImagePath", "previousStartMode", "candidateEnvironment",
        "candidateEnvironmentSha256",
    }
    numbers = {"previousPid", "previousStartTicks"}
    if (
        set(profile) != strings | numbers | {"schemaVersion"}
        or type(profile["schemaVersion"]) is not int or profile["schemaVersion"] != 1
        or any(not isinstance(profile[k], str) or not profile[k] or "\x00" in profile[k]
               for k in strings)
        or any(type(profile[k]) is not int or profile[k] <= 0 for k in numbers)
        or profile["effectId"] != args.effect_id or profile["commit"] != args.commit
        or profile["candidateManifestDigest"] != args.candidate_manifest_digest
        or profile["service"] != args.service
        or not re.fullmatch(r"Ordivon[A-Za-z0-9_.-]{1,80}", args.service)
        or profile["account"].casefold() != ("NT SERVICE\\" + args.service).casefold()
        or profile["previousStartMode"] != "Manual"
        or profile["sourceRef"] != args.require_ref
        or not re.fullmatch(r"refs/tags/runtime-v[0-9]+\.[0-9]+\.[0-9]+", profile["sourceRef"])
        or args.confirm_commit != args.commit
    ):
        raise RuntimeError("Windows release profile does not match the admitted manual-service contract")
    for key in ("ghSha256", "archiveSha256", "previousBinarySha256",
                "previousLauncherSha256", "previousEnvironmentSha256",
                "candidateEnvironmentSha256"):
        qualify(profile[key], DIGEST, key)
    for key in ("gh", "archive", "operatorScript", "previousBinary",
                "previousLauncher", "candidateEnvironment"):
        windows_regular_file(Path(profile[key]))
    windows_regular_file(args.env_file)
    return profile


def windows_package_proof(
    args: argparse.Namespace, profile: dict[str, Any], *, attest: bool,
) -> dict[str, Any]:
    manifest, raw = windows_read_json(args.candidate_manifest)
    if (
        digest(raw) != args.candidate_manifest_digest
        or manifest.get("kind") != "ordivon.windows-pg-release"
        or manifest.get("schemaVersion") != 1
        or manifest.get("source", {}).get("commit") != args.commit
        or manifest.get("build", {}).get("target") != "x86_64-pc-windows-msvc"
    ):
        raise RuntimeError("Windows package differs from the admitted candidate")
    records = manifest.get("files")
    if not isinstance(records, list) or len(records) != len(_WINDOWS_PACKAGE_FILES):
        raise RuntimeError("Windows package inventory is incomplete")
    members = {r["path"]: r for r in records}
    if set(members) != _WINDOWS_PACKAGE_FILES:
        raise RuntimeError("Windows package inventory differs")
    archive = windows_regular_file(Path(profile["archive"]))
    if DEPLOY["sha256"](archive) != profile["archiveSha256"]:
        raise RuntimeError("Windows release archive changed")
    if attest:
        gh = windows_regular_file(Path(profile["gh"]))
        if DEPLOY["sha256"](gh) != profile["ghSha256"]:
            raise RuntimeError("installed attestation verifier changed")
        # Use the existing signed protected-tag release producer, not an
        # isolated Actions artifact or an asserted provenance boolean.
        tag = subprocess.run(
            [str(windows_regular_file(args.git)), "-C", str(args.source_repo),
             "rev-parse", "--verify", profile["sourceRef"] + "^{commit}"],
            check=True, capture_output=True, text=True, timeout=20,
        ).stdout.strip()
        if tag != args.commit:
            raise RuntimeError("Windows release tag differs from exact admitted commit")
        verified = subprocess.run(
            [str(gh), "attestation", "verify", str(archive),
             "--repo", "ordivon-org/ordivon",
             "--signer-workflow", "ordivon-org/ordivon/.github/workflows/runtime-release.yml",
             "--source-digest", args.commit, "--source-ref", profile["sourceRef"]],
            capture_output=True, timeout=120, check=False,
        )
        if verified.returncode != 0 or DEPLOY["sha256"](archive) != profile["archiveSha256"]:
            raise RuntimeError("Windows protected-tag attestation did not verify")
    with zipfile.ZipFile(archive) as package:
        names = package.namelist()
        if len(names) != len(_WINDOWS_PACKAGE_FILES) + 1 or set(names) != _WINDOWS_PACKAGE_FILES | {"manifest.json"}:
            raise RuntimeError("Windows release archive inventory differs")
        if package.getinfo("manifest.json").file_size != len(raw) or package.read("manifest.json") != raw:
            raise RuntimeError("Windows archive manifest differs from admitted bytes")
        for name, item in members.items():
            sha = item.get("sha256")
            size = item.get("size")
            if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha) or type(size) is not int or size < 1:
                raise RuntimeError("invalid Windows manifest member commitment")
            staged = windows_regular_file(args.candidate_dir / name)
            if staged.stat().st_size != size or DEPLOY["sha256"](staged) != "sha256:" + sha:
                raise RuntimeError("Windows staged package member differs")
            if package.getinfo(name).file_size != size:
                raise RuntimeError("Windows archive member size differs")
            with package.open(name) as member:
                if hashlib.file_digest(member, "sha256").hexdigest() != sha:
                    raise RuntimeError("Windows archive member commitment differs")
    # The separately installed operator must match the signed source payload.
    script = windows_regular_file(Path(profile["operatorScript"]))
    helper = windows_regular_file(script.with_name(Path(_WINDOWS_PROVENANCE).name))
    for path, name in ((script, _WINDOWS_OPERATOR), (helper, _WINDOWS_PROVENANCE)):
        if DEPLOY["sha256"](path) != "sha256:" + members[name]["sha256"]:
            raise RuntimeError("trusted installed SCM operator differs from signed release")
    staged_manifest = windows_regular_file(args.candidate_dir / "manifest.json")
    if DEPLOY["sha256"](staged_manifest) != args.candidate_manifest_digest:
        raise RuntimeError("Windows staged manifest differs")
    if DEPLOY["sha256"](archive) != profile["archiveSha256"]:
        raise RuntimeError("Windows archive changed during package verification")
    return members


def windows_powershell() -> str:
    root = os.environ.get("SystemRoot")
    if not native_windows() or not root:
        raise RuntimeError("native Windows operator execution required")
    return str(windows_regular_file(Path(root) / "System32/WindowsPowerShell/v1.0/powershell.exe"))


def windows_scm_update(
    args: argparse.Namespace, profile: dict[str, Any], members: dict[str, Any],
    receipt: Path, *, apply: bool, conn: psycopg.Connection | None = None,
    release_job_id: str | None = None,
) -> dict[str, Any]:
    if apply:
        # Mechanical SCM flags do not grant authority even to a direct
        # invocation of this helper. Bind the actual live transaction.
        if conn is None or conn.info.transaction_status != psycopg.pq.TransactionStatus.INTRANS:
            raise RuntimeError("Windows physical entry requires a live PG cutover transaction")
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ADMISSION_LOCK,))
        qualified_operator(conn, args.source_sha256, lock=True)
        row, bound = inspect_effect(
            conn, principal=args.principal, client_request_id=args.client_request_id,
            effect_id=args.effect_id, commit=args.commit,
            candidate_manifest_digest=args.candidate_manifest_digest, receipt_root=args.receipt_root,
        )
        require_windows_effect_platform(row)
        if row["job_id"] != release_job_id or row["resolution"] is not None or active_executions(conn, row["job_id"]):
            raise RuntimeError("Windows physical entry lacks the exact drained ReleaseEffect")
        # A separate PostgreSQL session must observe the committed dispatch,
        # not merely an uncommitted event inserted by this transaction.
        with pg_connection(args.pg_dsn, args.pg_schema) as observer:
            observed, observed_bound = inspect_effect(
                observer, principal=args.principal, client_request_id=args.client_request_id,
                effect_id=args.effect_id, commit=args.commit,
                candidate_manifest_digest=args.candidate_manifest_digest, receipt_root=args.receipt_root,
            )
            issued = observer.execute(
                "SELECT count(*) AS n FROM job_events WHERE job_id=%s AND event_type=%s",
                (row["job_id"], DISPATCH_EVENT),
            ).fetchone()["n"]
            if observed["job_id"] != row["job_id"] or observed_bound != bound or issued != 1:
                raise RuntimeError("Windows physical entry lacks independently committed dispatch")
    runtime = args.candidate_dir / "ordivon-runtime-pg.exe"
    launcher = args.candidate_dir / "ordivon-windows-pg-job-launcher.exe"
    env = Path(profile["candidateEnvironment"])
    image = f'"{runtime}" --windows-service --env-file "{env}"'
    params = {
        "Direction": "UpdatePg", "LegacyService": args.service, "PgService": args.service,
        "LegacyImagePath": profile["previousImagePath"], "PgImagePath": image,
        "LegacyAccount": profile["account"], "PgAccount": profile["account"],
        "LegacyStartMode": "Manual", "PgStartMode": "Manual",
        "ExpectedWriterPid": profile["previousPid"],
        "ExpectedWriterStartTimeUtcTicks": profile["previousStartTicks"],
        "LegacyBinary": profile["previousBinary"],
        "ExpectedLegacySha256": profile["previousBinarySha256"][7:],
        "PreviousPgEnvironment": args.env_file,
        "ExpectedPreviousEnvironmentSha256": profile["previousEnvironmentSha256"][7:],
        "PreviousPgLauncher": profile["previousLauncher"],
        "ExpectedPreviousLauncherSha256": profile["previousLauncherSha256"][7:],
        "PgBinary": runtime, "ExpectedPgSha256": members[runtime.name]["sha256"],
        "PgLauncher": launcher, "ExpectedLauncherSha256": members[launcher.name]["sha256"],
        "PgEnvironment": env,
        "ExpectedEnvironmentSha256": profile["candidateEnvironmentSha256"][7:],
        "PackageRoot": args.candidate_dir, "PgReleaseManifest": args.candidate_dir / "manifest.json",
        "ExpectedReleaseManifestSha256": args.candidate_manifest_digest[7:],
        "ExpectedSourceCommit": args.commit, "ReceiptDirectory": receipt,
    }
    command = [windows_powershell(), "-NoProfile", "-NonInteractive", "-File",
               str(Path(profile["operatorScript"]))]
    for key, value in params.items():
        command.extend(("-" + key, str(value)))
    # These are mechanical compatibility arguments derived ONLY by the
    # live PostgreSQL operator after its independent dispatch/drain fence.
    # They are never loaded from a request or from the operator profile.
    if apply:
        command.extend(("-Apply", "-IngressQuiesced", "-OriginalConsumerQualified",
                        "-OriginalWriterDrained"))
    result = subprocess.run(command, capture_output=True, check=False, timeout=180)
    if result.returncode != 0:
        raise RuntimeError("trusted native SCM operator refused or failed; reconcile physical receipt")
    observed = json.loads(result.stdout.decode("utf-8-sig"))
    if not isinstance(observed, dict) or observed.get("fullCutoverAccepted") is not False:
        raise RuntimeError("SCM physical projection is invalid")
    if apply:
        native, _ = windows_read_json(receipt / "scm-observed.json")
        if native != observed or native.get("scmTransitionObserved") is not True:
            raise RuntimeError("native SCM response differs from durable physical observation")
    elif observed.get("effect") is not False:
        raise RuntimeError("SCM preflight did not prove a read-only preview")
    return observed


def windows_mcp_credentials(env_file: Path) -> tuple[str, str]:
    env = DEPLOY["load_environment_file"](env_file)
    bind = env.get("ORDIVON_PG_BIND")
    token = env.get("ORDIVON_PG_TOKEN")
    if not token:
        token = DEPLOY["load_bearer_token"](env)
    if not bind or len(token) < 32:
        raise RuntimeError("Windows native PG MCP credential unavailable")
    return f"http://{bind}/mcp", token


def windows_live_readback(
    args: argparse.Namespace, profile: dict[str, Any], members: dict[str, Any],
    *, previous: bool,
) -> dict[str, Any]:
    runtime = Path(profile["previousBinary"]) if previous else args.candidate_dir / "ordivon-runtime-pg.exe"
    launcher = Path(profile["previousLauncher"]) if previous else args.candidate_dir / "ordivon-windows-pg-job-launcher.exe"
    env_file = args.env_file if previous else Path(profile["candidateEnvironment"])
    runtime_hash = profile["previousBinarySha256"] if previous else "sha256:" + members[runtime.name]["sha256"]
    launcher_hash = profile["previousLauncherSha256"] if previous else "sha256:" + members[launcher.name]["sha256"]
    env_hash = profile["previousEnvironmentSha256"] if previous else profile["candidateEnvironmentSha256"]
    image = profile["previousImagePath"] if previous else f'"{runtime}" --windows-service --env-file "{env_file}"'
    # Built-in read-only SCM/process observation; no execution-policy override.
    query = (
        "$ErrorActionPreference='Stop';$n=$env:ORDIVON_PG_OBSERVE_SERVICE;"
        "$s=Get-CimInstance Win32_Service -Filter ('Name='+[char]39+$n+[char]39);"
        "$p=Get-CimInstance Win32_Process -Filter ('ProcessId='+$s.ProcessId);"
        "$q=Get-Process -Id $s.ProcessId -ErrorAction Stop;"
        "$g=Get-Service -Name $n -ErrorAction Stop;"
        "$again=Get-CimInstance Win32_Service -Filter ('Name='+[char]39+$n+[char]39);"
        "if($s.ProcessId -ne $again.ProcessId -or $s.State -ne $again.State){throw 'SCM drift'};"
        "[ordered]@{service=$s.Name;state=$s.State;mode=[string]$g.StartType;"
        "account=$s.StartName;image=$s.PathName;pid=$s.ProcessId;actualImage=$p.ExecutablePath;"
        "startTicks=$q.StartTime.ToUniversalTime().Ticks}|ConvertTo-Json -Compress"
    )
    native = subprocess.run(
        [windows_powershell(), "-NoProfile", "-NonInteractive", "-Command", query],
        env={**os.environ, "ORDIVON_PG_OBSERVE_SERVICE": args.service},
        capture_output=True, check=True, timeout=20,
    )
    seen = json.loads(native.stdout.decode("utf-8-sig"))
    if (
        seen.get("service") != args.service or seen.get("state") != "Running"
        or seen.get("mode") != "Manual" or seen.get("account", "").casefold() != profile["account"].casefold()
        or seen.get("image") != image or not seen.get("actualImage")
        or os.path.normcase(seen["actualImage"]) != os.path.normcase(str(runtime))
        or type(seen.get("pid")) is not int or seen["pid"] <= 0
        or type(seen.get("startTicks")) is not int or seen["startTicks"] <= 0
        or (previous and (seen["pid"] != profile["previousPid"] or seen["startTicks"] != profile["previousStartTicks"]))
        or any(DEPLOY["sha256"](windows_regular_file(path)) != expected
               for path, expected in ((runtime, runtime_hash), (launcher, launcher_hash), (env_file, env_hash)))
    ):
        raise RuntimeError("independent live SCM image or configuration differs")
    endpoint, token = windows_mcp_credentials(env_file)
    probe = DEPLOY["probe_catalog"](
        endpoint, token, client_name="ordivon-runtime-pg-windows-operator",
        expected_tool_count=None if previous else args.expected_tool_count,
        required_tools=() if previous else tuple(args.required_tools),
        wait_seconds=args.wait_seconds, require_modern=True, allow_legacy_fallback=False,
    )
    described = McpClient(endpoint, token, "ordivon-runtime-pg-windows-provider").call_tool(
        "runtime.describe", {"schemaVersion": 1},
    )
    node = described.get("node", {})
    targets = described.get("targets", [])
    if (node.get("native") is not True or node.get("platform") != "windows"
        or node.get("nodeId") != profile["nodeId"] or len(targets) != 1
        or targets[0].get("target") != "windows_native" or targets[0].get("available") is not True
        or targets[0].get("executionProvider", {}).get("contract") != "windows_native_launcher_v1"
        or targets[0].get("executionProvider", {}).get("executableDigest") != launcher_hash
        or not isinstance(probe.get("toolCatalogDigest"), str) or not DIGEST.fullmatch(probe["toolCatalogDigest"])
        or type(probe.get("toolCount")) is not int or probe["toolCount"] < 1
        or (not previous and probe["toolCount"] != args.expected_tool_count)):
        raise RuntimeError("authenticated native Windows Runtime consumer differs")
    # Never report the earlier catalog if the process changed during the probe.
    again = subprocess.run(
        [windows_powershell(), "-NoProfile", "-NonInteractive", "-Command", query],
        env={**os.environ, "ORDIVON_PG_OBSERVE_SERVICE": args.service},
        capture_output=True, check=True, timeout=20,
    )
    if (json.loads(again.stdout.decode("utf-8-sig")) != seen
        or any(DEPLOY["sha256"](windows_regular_file(path)) != expected
               for path, expected in ((runtime, runtime_hash), (launcher, launcher_hash), (env_file, env_hash)))):
        raise RuntimeError("Windows SCM process changed during independent readback")
    return {**probe, "activeRuntimeImage": {**seen, "digest": runtime_hash, "runnerDigest": launcher_hash}}


def windows_effect_request(args: argparse.Namespace, bound: dict[str, Any],
                           profile: dict[str, Any]) -> dict[str, Any]:
    # Identity is still the original PG ReleaseEffect. No second dispatch ID.
    return {
        "contract": "runtime_release_v1", "effectId": bound["effectId"],
        "requestDigest": bound["requestDigest"], "commit": bound["commit"],
        "candidateManifestDigest": bound["candidateManifestDigest"],
        "expectedToolCount": bound["expectedToolCount"], "platform": "windows_native",
        "service": args.service, "candidateDir": str(args.candidate_dir),
        "candidateEnvironment": profile["candidateEnvironment"],
        "candidateEnvironmentSha256": profile["candidateEnvironmentSha256"],
        "archiveSha256": profile["archiveSha256"], "sourceRef": profile["sourceRef"],
        "operatorProfileDigest": digest(canonical_json(profile).encode("utf-8")),
    }


def windows_physical_receipt(args: argparse.Namespace, profile: dict[str, Any],
                             probe: dict[str, Any]) -> dict[str, str]:
    receipt = args.receipt_root / f"effect-{args.effect_id}"
    pre, pre_bytes = windows_read_json(receipt / "scm-preimage.json")
    native, raw = windows_read_json(receipt / "scm-observed.json")
    live = probe["activeRuntimeImage"]
    prior = {
        "schemaVersion": 1, "kind": "ordivon.windows-pg-same-service-preimage",
        "service": args.service, "image": profile["previousImagePath"],
        "account": profile["account"], "mode": "Manual", "pid": profile["previousPid"],
        "startTimeUtcTicks": profile["previousStartTicks"],
        "runtimeSha256": profile["previousBinarySha256"][7:],
        "launcherSha256": profile["previousLauncherSha256"][7:],
        "environmentSha256": profile["previousEnvironmentSha256"][7:],
        "candidateImage": live["image"], "candidateManifestSha256": args.candidate_manifest_digest[7:],
        "sourceCommitClaim": args.commit,
    }
    if any(pre.get(k) != v for k, v in prior.items()):
        raise RuntimeError("SCM preimage differs from exact operator plan")
    current = {
        "schemaVersion": 1, "kind": "ordivon.windows-pg-same-service-transition",
        "service": args.service, "account": live["account"], "image": live["image"],
        "mode": "Manual", "pid": live["pid"], "originalMode": "Manual",
        "manifestSha256": args.candidate_manifest_digest[7:],
        "scmTransitionObserved": True, "fullCutoverAccepted": False,
        "consumerQualificationEvaluated": False, "ingressReopened": False,
    }
    if native != current or live["startTicks"] == profile["previousStartTicks"]:
        raise RuntimeError("SCM transition does not match independent process witness")
    return {"windowsScmPreimageDigest": digest(pre_bytes), "windowsScmObservationDigest": digest(raw)}


def require_windows_effect_platform(row: dict[str, Any]) -> None:
    plan = json.loads(row["execution_plan_json"])
    if plan.get("executionTarget") != "windows_native":
        raise RuntimeError("committed ReleaseEffect is not Windows-native")


def verify_windows_deployed_receipt(
    args: argparse.Namespace, request: dict[str, Any], result: dict[str, Any],
) -> None:
    profile = windows_profile(args)
    members = windows_package_proof(args, profile, attest=True)
    if request != windows_effect_request(args, request, profile):
        raise RuntimeError("Windows release profile differs from committed receipt")
    live = windows_live_readback(args, profile, members, previous=False)
    recorded = result.get("probe", {})
    physical = windows_physical_receipt(args, profile, live)
    if (
        result.get("serviceActive") is not True
        or result.get("installed") != members
        or live["toolCount"] != args.expected_tool_count
        or live["toolCatalogDigest"] != recorded.get("toolCatalogDigest")
        or live["activeRuntimeImage"] != recorded.get("activeRuntimeImage")
        or any(result.get(k) != v for k, v in physical.items())
    ):
        raise RuntimeError("Windows receipt cannot be independently settled")


def apply_windows_release(args: argparse.Namespace) -> dict[str, Any]:
    # Broker coordination and restoration of Automatic/DelayedAutomatic mode
    # are deliberately not implied by the qualified Manual/no-Broker slice.
    profile = windows_profile(args)
    with pg_connection(args.pg_dsn, args.pg_schema) as conn:
        qualified_operator(conn, args.source_sha256, lock=False)
        row, bound = inspect_effect(
            conn, principal=args.principal, client_request_id=args.client_request_id,
            effect_id=args.effect_id, commit=args.commit,
            candidate_manifest_digest=args.candidate_manifest_digest, receipt_root=args.receipt_root,
        )
        require_windows_effect_platform(row)
        if bound["expectedToolCount"] != args.expected_tool_count:
            raise RuntimeError("Windows Tool count differs from committed ReleaseEffect")
        request = windows_effect_request(args, bound, profile)
        receipt = args.receipt_root / f"effect-{args.effect_id}"
        if receipt.exists():
            final = finalize_receipted_release(conn, args, request)
            verified_release_consumer(args, final)
            return final
        # Every signed/package/preimage check precedes durable dispatch.
        members = windows_package_proof(args, profile, attest=True)
        windows_scm_update(args, profile, members, args.receipt_root, apply=False)
        windows_live_readback(args, profile, members, previous=True)
        claimed, claimed_bound = dispatch_claim(conn, args)
        require_windows_effect_platform(claimed)
        if claimed["job_id"] != row["job_id"] or claimed_bound != bound:
            raise RuntimeError("Windows dispatch changed the admitted effect identity")
        receipt.mkdir(parents=True, exist_ok=False)
        DEPLOY["write_json_atomic"](receipt / "effect-request.json", request)
        try:
            with release_cutover_fence(conn, args, row["job_id"]) as source_epoch:
                if windows_profile(args) != profile or windows_package_proof(args, profile, attest=False) != members:
                    raise RuntimeError("Windows operator inputs changed after dispatch")
                windows_live_readback(args, profile, members, previous=True)
                windows_scm_update(args, profile, members, receipt, apply=True,
                                   conn=conn, release_job_id=row["job_id"])
                probe = windows_live_readback(args, profile, members, previous=False)
                physical = windows_physical_receipt(args, profile, probe)
                result = {
                    "schemaVersion": 2, "status": "deployed", "commit": args.commit,
                    "serviceActive": True, "probe": probe, "installed": members, **physical,
                    "pgSourceEpoch": source_epoch, "receipt": str(receipt),
                    "releaseEffect": request, "finishedAtMs": int(time.time() * 1000),
                }
                DEPLOY["write_json_atomic"](receipt / "result.json", result)
        except Exception:
            # An uncertain SCM response is never a failed terminal Job, a
            # rollback authorization or a reason to dispatch a second time.
            # The existing PG dispatch keeps ordinary admission fenced.
            if not (receipt / "result.json").exists():
                DEPLOY["write_json_atomic"](receipt / "result.json", {
                    "schemaVersion": 2, "status": "reconciliation_required",
                    "commit": args.commit, "releaseEffect": request,
                    "reconciliationIssue": "WINDOWS_NATIVE_CUTOVER_UNSETTLED",
                })
            raise RuntimeError("Windows release requires independent reconciliation") from None
        final = finalize_receipted_release(conn, args, request)
        verified_release_consumer(args, final)
        return {k: v for k, v in final.items() if k != "replayed"}


def operator_fenced_install(
    conn: psycopg.Connection,
    args: argparse.Namespace,
    row: dict[str, Any],
    bound: dict[str, Any],
    request: dict[str, Any],
) -> dict[str, Any]:
    """One immutable physical install under PG admission and OS locks."""
    specs, candidate_summary = physical_preflight(args, bound)
    expected = committed_candidate_identity(args, bound["candidateManifestDigest"])
    package_plan = candidate_summary["nativePackages"]
    receipt = args.receipt_root / f"effect-{args.effect_id}"
    previous = receipt / "previous"
    previous.mkdir(parents=True, exist_ok=False)
    allowed_absent = first_install_artifacts(args)
    baseline: list[dict[str, Any]] = []
    for spec in specs:
        name = str(spec["name"])
        record = observe_artifact_preimage(args.install_dir, spec, allowed_absent)
        if record["present"]:
            DEPLOY["atomic_copy"](args.install_dir / name, previous / name, mode=record["mode"])
        baseline.append(record)
    require_release_preimage(previous, specs, baseline, allowed_absent)
    sync_release_directory(previous)
    DEPLOY["write_json_atomic"](receipt / "manifest.json", {
        "schemaVersion": 2,
        "commit": args.commit,
        "service": args.service,
        "installDir": str(args.install_dir),
        "envFile": str(args.env_file),
        "previous": baseline,
        "candidate": candidate_summary,
        "releaseEffect": request,
        "nativePackages": package_plan,
    })
    sync_release_directory(receipt)
    sync_release_directory(receipt.parent)
    replaced = False
    stop_requested = False
    stopped = False
    source_epoch = None
    try:
        with release_cutover_fence(conn, args, row["job_id"]) as source_epoch:
            require_release_preimage(args.install_dir, specs, baseline, allowed_absent)
            # The stop can take effect before the command returns or raises.
            stop_requested = True
            DEPLOY["run"]([str(args.systemctl), "stop", args.service])
            stopped = True
            if active_executions(conn, row["job_id"]):
                raise RuntimeError("new PG Job found after service stop")
            # The same immutable manifest/ref and installed preimage must still
            # hold at the physical cutover point.
            _, current_candidate = physical_preflight(args, bound)
            if package_plan:
                if current_candidate["nativePackages"] != package_plan:
                    raise RuntimeError("native package plan changed at cutover")
                replaced = True
                apply_native_packages(package_plan)
            else:
                DEPLOY["require_unmanaged_artifacts"](args.install_dir, list(expected))
                for spec in specs:
                    name = str(spec["name"])
                    DEPLOY["atomic_copy"](
                        args.candidate_dir / name,
                        args.install_dir / f"{name}.next",
                        mode=int(spec["mode"]),
                    )
                staged = [
                    DEPLOY["artifact_description"](
                        args.install_dir / (str(spec["name"]) + ".next"), spec,
                    )
                    for spec in specs
                ]
                if release_artifact_identity(staged) != expected:
                    raise RuntimeError("staged artifacts differ from committed candidate manifest")
                require_release_preimage(args.install_dir, specs, baseline, allowed_absent)
                # Once the first rename is attempted, a partial physical cutover
                # is possible. The rollback path must cover failures *inside*
                # this loop, not only failures after the last rename.
                replaced = True
                for spec in specs:
                    name = str(spec["name"])
                    os.replace(args.install_dir / f"{name}.next", args.install_dir / name)
            sync_release_directory(args.install_dir)
            DEPLOY["run"]([str(args.systemctl), "start", args.service])
            probe = pg_mcp_readiness(args)
            installed = [
                DEPLOY["artifact_description"](args.install_dir / str(spec["name"]), spec)
                for spec in specs
            ]
            if release_artifact_identity(installed) != expected:
                raise RuntimeError("installed artifacts differ from immutable candidate")
            result = {
                "schemaVersion": 2,
                "status": "deployed",
                "commit": args.commit,
                "finishedAtMs": int(time.time() * 1000),
                "serviceActive": True,
                "probe": probe,
                "installed": installed,
                "receipt": str(receipt),
                "releaseEffect": request,
                "pgSourceEpoch": source_epoch,
                "nativePackages": package_plan,
            }
            DEPLOY["write_json_atomic"](receipt / "result.json", result)
            sync_release_directory(receipt)
            return result
    except BaseException as failure:
        if not package_plan:
            for spec in specs:
                (args.install_dir / (str(spec["name"]) + ".next")).unlink(missing_ok=True)
        status = "not_committed"
        rollback = None
        if replaced:
            # A closed/failed PG connection is not proof of an unchanged
            # Registry epoch. Never roll back the binary across unknown PG truth.
            try:
                current = conn.execute(
                    "SELECT source_sha256 FROM _stage_control WHERE id='epoch'"
                ).fetchone()
                if not current or current["source_sha256"] != source_epoch:
                    raise RuntimeError("PG epoch changed; binary rollback unsafe")
                require_release_preimage(previous, specs, baseline, allowed_absent)
                require_known_cutover(args.install_dir, specs, baseline, expected, allowed_absent)
                if package_plan:
                    DEPLOY["run"]([str(args.systemctl), "stop", args.service])
                    apply_native_packages(package_plan, previous=True)
                    DEPLOY["run"]([str(args.systemctl), "start", args.service])
                    rollback = {"serviceActive": True, "probe": pg_mcp_readiness(args, previous_image=True)}
                else:
                    rollback = DEPLOY["restore_previous"](
                        previous, args.install_dir, baseline, args.systemctl,
                        args.service,args.env_file,args.wait_seconds,
                        readiness_probe=lambda slice_seconds: pg_mcp_readiness(
                            args, previous_image=True, probe_wait_seconds=slice_seconds,
                        ),
                    )
                require_release_preimage(args.install_dir, specs, baseline, allowed_absent)
                sync_release_directory(args.install_dir)
                status = "rolled_back"
            except Exception as restore_failure:
                status = "reconciliation_required"
                rollback = {"error":str(restore_failure),"suppressed":True}
        elif stopped:
            try:
                require_release_preimage(args.install_dir, specs, baseline, allowed_absent)
                DEPLOY["run"]([str(args.systemctl),"start",args.service])
                probe = pg_mcp_readiness(args, previous_image=True)
                require_release_preimage(args.install_dir, specs, baseline, allowed_absent)
                rollback = {"serviceActive": True, "probe": probe}
            except Exception as resume_error:
                status = "reconciliation_required"
                rollback = {"error":str(resume_error),"suppressed":True}
        elif stop_requested:
            # A failed response does not establish whether systemd stopped the
            # service. Preserve the effect identity for independent reconciliation.
            status = "reconciliation_required"
            rollback = {"error": "systemd stop outcome unknown", "suppressed": True}
        result = {
            "schemaVersion":2,"status":status,"commit":args.commit,
            "finishedAtMs":int(time.time()*1000),
            "deploymentError":str(failure),
            "rollback":rollback,
            "receipt":str(receipt),
            "releaseEffect":request,
            "pgSourceEpoch":source_epoch,
        }
        DEPLOY["write_json_atomic"](receipt / "result.json", result)
        sync_release_directory(receipt)
        raise RuntimeError(f"PG release {status}: {failure}") from failure


def expected_release_dispatch_count(result: dict[str, Any]) -> int:
    """Only a proven pre-dispatch not-committed receipt may have zero dispatches."""
    if (
        result.get("status") == "not_committed"
        and result.get("preDispatchNoPhysicalEffect") is True
    ):
        return 0
    return 1


def write_pre_dispatch_no_go_receipt(
    args: argparse.Namespace,
    request: dict[str, Any],
    failure: PreDispatchNoPhysicalEffect,
) -> dict[str, Any]:
    """Persist one auditable zero-effect result before any dispatch/host mutation."""
    receipt = args.receipt_root / f"effect-{args.effect_id}"
    result = {
        "schemaVersion": 2,
        "status": "not_committed",
        "commit": args.commit,
        "finishedAtMs": int(time.time() * 1000),
        "deploymentError": str(failure),
        "preDispatchNoPhysicalEffect": True,
        "receipt": str(receipt),
        "releaseEffect": request,
        "pgSourceEpoch": None,
    }
    # Reuse the existing atomic JSON writer; publish the complete directory,
    # never an authoritative half-receipt. The existing operator lock owns
    # this publication. Sync the directory before and after the rename.
    receipt.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".pre-dispatch-", dir=receipt.parent) as temporary:
        staged = Path(temporary) / "receipt"
        staged.mkdir()
        DEPLOY["write_json_atomic"](staged / "effect-request.json", request)
        DEPLOY["write_json_atomic"](staged / "result.json", result)
        fd = os.open(staged, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        if receipt.exists() or receipt.is_symlink():
            raise RuntimeError("RECONCILIATION_REQUIRED: release receipt already exists")
        staged.rename(receipt)
        fd = os.open(receipt.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return result


def finalize_receipted_release(
    conn: psycopg.Connection,
    args: argparse.Namespace,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Reconcile an existing terminal installer receipt, never rerun an install."""
    require_complete_native_release(args)
    receipt_dir = args.receipt_root / f"effect-{args.effect_id}"
    snapshot = DEPLOY["structured_release_result_snapshot"](receipt_dir, request)
    if snapshot is None:
        raise RuntimeError("RECONCILIATION_REQUIRED: operator receipt is missing")
    result, receipt_bytes = snapshot
    # The Runtime reader is still the independent receipt verifier. We
    # serialize ONLY the authenticated operator's committed effect outcome.
    status = result.get("status")
    if status == "deployed":
        if native_windows():
            verify_windows_deployed_receipt(args, request, result)
        else:
            # External result.json is not a PostgreSQL commit witness by itself.
            # Re-observe the installed bytes and live MCP catalog BEFORE turning
            # accepted release Job into succeeded. This is a read-only physical
            # check and never repeats installation or systemd mutations.
            probe = result.get("probe")
            if (
                result.get("serviceActive") is not True
                or not isinstance(probe,dict)
                or probe.get("toolCount") != args.expected_tool_count
                or not isinstance(probe.get("toolCatalogDigest"),str)
                or not DIGEST.fullmatch(probe["toolCatalogDigest"])
            ):
                raise RuntimeError("RECONCILIATION_REQUIRED: no qualified deployed MCP receipt")
            expected = committed_candidate_identity(args, request["candidateManifestDigest"])
            attested = release_artifact_identity(result.get("installed"))
            actual = release_artifact_identity([
                DEPLOY["artifact_description"](
                    args.install_dir / spec["name"], spec,
                )
                for spec in DEPLOY["release_artifact_specs"](args)
            ])
            if expected != attested or expected != actual:
                raise RuntimeError("RECONCILIATION_REQUIRED: installed bytes or receipt differ from candidate")
            manifest_bytes = args.candidate_manifest.read_bytes()
            if digest(manifest_bytes) != request["candidateManifestDigest"]:
                raise RuntimeError("RECONCILIATION_REQUIRED: package manifest identity changed")
            manifest = DEPLOY["decode_release_record"](manifest_bytes)
            if "nativePackages" in manifest:
                verify_native_package_receipt(args, manifest, result.get("nativePackages"))
            live=pg_mcp_readiness(args)
            if (
                live.get("toolCount") != args.expected_tool_count
                or live.get("toolCatalogDigest") != probe["toolCatalogDigest"]
            ):
                raise RuntimeError("RECONCILIATION_REQUIRED: live PG MCP catalog differs from receipt")
        terminal = "succeeded"
    elif status in {"not_committed", "rolled_back"} and not native_windows():
        terminal = "failed"
    else:
        raise RuntimeError(
            "RECONCILIATION_REQUIRED: unsafe/unknown installer result cannot release PG reservation"
        )
    # Commit the bytes that were actually parsed and qualified, not a second
    # independently chosen result. The operator lock serializes our writers;
    # a detected out-of-band mutation is reconciliation, never a new receipt.
    result_digest = digest(receipt_bytes)
    observed = int(time.time() * 1000)
    conn.isolation_level = psycopg.IsolationLevel.SERIALIZABLE
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ADMISSION_LOCK,))
        row, bound = inspect_effect(
            conn,principal=args.principal,client_request_id=args.client_request_id,
            effect_id=args.effect_id,commit=args.commit,
            candidate_manifest_digest=args.candidate_manifest_digest,
            receipt_root=args.receipt_root,
        )
        if native_windows():
            require_windows_effect_platform(row)
            epoch = conn.execute(
                "SELECT source_sha256 FROM _stage_control WHERE id='epoch'"
            ).fetchone()
            if not epoch or result.get("pgSourceEpoch") != epoch["source_sha256"]:
                raise RuntimeError("Windows physical receipt belongs to a different PG epoch")
        current = DEPLOY["structured_release_result_snapshot"](receipt_dir, request)
        if current is None or current[1] != receipt_bytes:
            raise RuntimeError("RECONCILIATION_REQUIRED: operator receipt changed before settlement")
        issued = conn.execute(
            "SELECT count(*) AS n FROM job_events WHERE job_id=%s AND event_type=%s",
            (row["job_id"], DISPATCH_EVENT),
        ).fetchone()["n"]
        expected_dispatches = expected_release_dispatch_count(result)
        if issued != expected_dispatches:
            if expected_dispatches == 0:
                raise RuntimeError(
                    "pre-dispatch not-committed receipt conflicts with operator dispatch evidence"
                )
            raise RuntimeError("no independently committed operator dispatch evidence")
        if row["resolution"] is not None:
            # Recover a lost response from the exact immutable operator receipt.
            # No physical installation, new PG event or second terminal update.
            if (row["resolution"] != terminal or
                row["attempt_result_digest"] != result_digest):
                raise RuntimeError("RECONCILIATION_REQUIRED: terminal Job conflicts with receipt")
            return {**result, "replayed":True, "pgTerminal":terminal,
                    "resultDigest":result_digest}
        qualified_operator(conn,args.source_sha256,lock=True)
        changed = conn.execute(
            "UPDATE attempts SET state=%s,result_digest=%s,finished_at_ms=%s,"
            "row_version=row_version+1 WHERE attempt_id=%s AND state='accepted'",
            (terminal,result_digest,observed,row["attempt_id"]),
        ).rowcount
        if changed != 1:
            raise RuntimeError("release Attempt no longer accepted")
        release_reason = (
            "RELEASE_EFFECT_PRE_DISPATCH_NOT_COMMITTED"
            if expected_dispatches == 0
            else "RELEASE_EFFECT_RECEIPTED"
        )
        conn.execute(
            "UPDATE concurrency_reservations SET state='released',"
            "released_at_ms=%s,state_observed_at_ms=%s,"
            "release_reason=%s "
            "WHERE attempt_id=%s AND state='active'",
            (observed,observed,release_reason,row["attempt_id"]),
        )
        changed = conn.execute(
            "UPDATE jobs SET resolution=%s,current_attempt_id=NULL,"
            "row_version=row_version+1 WHERE job_id=%s AND resolution IS NULL",
            (terminal,row["job_id"]),
        ).rowcount
        if changed != 1:
            raise RuntimeError("release Job already terminal or superseded")
        first = conn.execute(
            "SELECT COALESCE(MAX(event_sequence),0)+1 AS seq FROM job_events WHERE job_id=%s",
            (row["job_id"],)
        ).fetchone()["seq"]
        events = [
            ("RELEASE_EFFECT_RECEIPTED","OPERATOR_OBSERVED", {
                "resultDigest":result_digest,
                "receiptDigest":result_digest,
                "effectId":bound["effectId"],
                "requestDigest":bound["requestDigest"],
                "preDispatchNoPhysicalEffect": expected_dispatches == 0,
            }),
            ("JOB_TERMINAL","SYSTEM_DERIVED",{"resolution":terminal}),
        ]
        for idx,(event,origin,detail) in enumerate(events):
            encoded = canonical_json(detail)
            conn.execute(
                "INSERT INTO job_events(event_id,job_id,attempt_id,event_sequence,"
                "event_type,origin,previous_state,new_state,reason_code,detail_json,"
                "detail_digest,observed_at_ms) "
                "VALUES(%s,%s,%s,%s,%s,%s,'accepted',%s,"
                "'RELEASE_EFFECT_RECEIPTED',%s,%s,%s)",
                ("event-"+os.urandom(16).hex(),row["job_id"],row["attempt_id"],
                 first+idx,event,origin,terminal,encoded,digest(encoded.encode()),observed),
            )
    return {**result,"replayed":True,"pgTerminal":terminal,"resultDigest":result_digest}


def verified_release_consumer(
    args: argparse.Namespace, result: dict[str, Any],
) -> None:
    """Reuse the existing authenticated Rust release.get standing for a terminal effect.

    The Operator owns physical installation and PostgreSQL commit; it does not
    own another independent terminal-event verifier. Only the current native
    MCP projection has already checked the lifecycle, terminal event digests,
    immutable receipt, and owner-bound Attempt in one qualified PG readback.
    A lost reply or corrupted PG event must be inconclusive, not an optimistic
    report of a previously committed systemd effect.
    """
    require_complete_native_release(args)
    terminal = result.get("pgTerminal")
    status = result.get("status")
    expected = {
        "deployed": ("succeeded", "deployed"),
        "not_committed": ("failed", "not_committed"),
        "rolled_back": ("failed", "rolled_back"),
    }.get(status)
    if expected is None or terminal != expected[0]:
        raise RuntimeError("RECONCILIATION_REQUIRED: unqualified release terminal standing")
    if native_windows():
        endpoint, token = windows_mcp_credentials(Path(windows_profile(args)["candidateEnvironment"]))
    else:
        environment = DEPLOY["load_environment_file"](args.env_file)
        bind = environment.get("ORDIVON_PG_BIND")
        token = environment.get("ORDIVON_PG_TOKEN")
        if not bind or not token or len(token) < 32:
            raise RuntimeError("RECONCILIATION_REQUIRED: native PG MCP credential missing")
        endpoint = f"http://{bind}/mcp"
    try:
        client = McpClient(
            endpoint, token, "ordivon-runtime-pg-operator-standing",
            timeout=min(15.0, max(1.0, args.wait_seconds)),
        )
        projection = client.call_tool(
            "release.get", {"clientRequestId": args.client_request_id},
        )
    except Exception as error:
        # Do not return a false successful replay if Rust's verified PG
        # terminal journal readback or the actual consumer endpoint is down.
        raise RuntimeError(
            "RECONCILIATION_REQUIRED: canonical release.get did not verify the effect"
        ) from error
    receipt = args.receipt_root / f"effect-{args.effect_id}" / "result.json"
    try:
        receipt_digest = digest(receipt.read_bytes())
    except OSError as error:
        raise RuntimeError(
            "RECONCILIATION_REQUIRED: operator receipt changed during readback"
        ) from error
    settled_digest = result.get("resultDigest")
    if not isinstance(settled_digest, str) or not DIGEST.fullmatch(settled_digest) or receipt_digest != settled_digest:
        raise RuntimeError("RECONCILIATION_REQUIRED: current receipt differs from settled result")
    required = {
        "effectId": args.effect_id,
        "clientRequestId": args.client_request_id,
        "commit": args.commit,
        "candidateManifestDigest": args.candidate_manifest_digest,
        "expectedToolCount": args.expected_tool_count,
        "effectDisposition": expected[1],
        "executionDisposition": terminal,
        "receiptDigest": settled_digest,
        "effectTerminal": True,
        "executionTerminal": True,
        "receiptAvailable": True,
        "recoveryRequired": False,
        "semanticCompletionEvaluated": False,
    }
    if any(projection.get(name) != value for name, value in required.items()):
        raise RuntimeError(
            "RECONCILIATION_REQUIRED: canonical release.get disagrees with operator receipt"
        )
    if status == "deployed" and (
        projection.get("deployedToolCount") != args.expected_tool_count
    ):
        raise RuntimeError(
            "RECONCILIATION_REQUIRED: verified release Tool count mismatch"
        )


def operator_approved_systemd_services() -> frozenset[str]:
    """Host-operator-owned authority, never a caller-supplied CLI allowlist."""
    raw = os.environ.get("ORDIVON_PG_RELEASE_ALLOWED_SERVICES_JSON")
    if raw is None:
        raise RuntimeError("independent operator service qualification unavailable")
    try:
        value = json.loads(raw)
    except ValueError as error:
        raise RuntimeError("invalid operator systemd service allowlist") from error
    if (
        not isinstance(value,list)
        or not value
        or len(value)>20
        or not all(isinstance(item,str)
                   and re.fullmatch(r"ordivon-[a-zA-Z0-9-]+\.service",item)
                   for item in value)
        or len(value)!=len(set(value))
    ):
        raise RuntimeError("invalid qualified systemd service allowlist")
    return frozenset(value)


def apply_release(args: argparse.Namespace) -> dict[str, Any]:
    require_complete_native_release(args)
    for name in ("drain_seconds", "wait_seconds"):
        value = getattr(args, name, None)
        if type(value) not in (int, float):
            raise RuntimeError(f"{name} must be a finite positive number")
        try:
            DEPLOY["positive_float"](str(value))
        except (ValueError, OverflowError, argparse.ArgumentTypeError) as error:
            raise RuntimeError(f"{name} must be a finite positive number") from error
    qualify(args.effect_id,EFFECT,"effectId")
    qualify(args.commit,COMMIT,"commit")
    qualify(args.candidate_manifest_digest,DIGEST,"candidateManifestDigest")
    qualify(args.source_sha256,re.compile(r"^[a-f0-9]{64}$"),"sourceSHA")
    if args.expected_tool_count < 1 or args.expected_tool_count > 1000:
        raise RuntimeError("invalid qualified Tool count")
    if native_windows():
        if not args.receipt_root.is_absolute() or not args.receipt_root.is_dir() or args.receipt_root.is_symlink():
            raise RuntimeError("independent Windows receipt root unavailable")
        return apply_windows_release(args)
    if args.service not in operator_approved_systemd_services():
        raise RuntimeError("systemd service is not independently operator-approved")
    if not args.receipt_root.is_absolute() or not args.install_dir.is_absolute():
        raise RuntimeError("operator paths must be absolute")
    if args.receipt_root.is_symlink() or args.install_dir.is_symlink():
        raise RuntimeError("operator release roots cannot be symlinks")
    pressure_lock = (DEPLOY["exclusive_lock"](CACHE_PRESSURE_LOCK)
                     if getattr(args, "include_pg_cache_pressure", False) else nullcontext())
    with DEPLOY["exclusive_lock"](args.lock_file), pressure_lock:
        with pg_connection(args.pg_dsn,args.pg_schema) as conn:
            qualified_physical_pg_epoch(conn,args.source_sha256)
            row, bound = inspect_effect(
                conn,principal=args.principal,client_request_id=args.client_request_id,
                effect_id=args.effect_id,commit=args.commit,
                candidate_manifest_digest=args.candidate_manifest_digest,
                receipt_root=args.receipt_root,
            )
            request = effect_request(args,bound)
            receipt = args.receipt_root / f"effect-{args.effect_id}"
            if receipt.exists():
                # Reconcile durable PG metadata once, then require the SAME
                # authenticated terminal standing read by release.get.
                # No binary restart or new effect is performed on this path.
                final = finalize_receipted_release(conn,args,request)
                verified_release_consumer(args, final)
                return final
            qualified_operator(conn,args.source_sha256,lock=False)
            try:
                pre_dispatch_preflight(args, bound)
            except PreDispatchNoPhysicalEffect as failure:
                # Preflight is read-only and dispatch has not been claimed. Persist
                # a normal not_committed receipt against this SAME ReleaseEffect,
                # then reuse the existing PG terminalization/readback path. Any
                # dispatch evidence makes finalize_receipted_release fail closed.
                already_dispatched = conn.execute(
                    "SELECT 1 FROM job_events WHERE job_id=%s AND event_type=%s",
                    (row["job_id"], DISPATCH_EVENT),
                ).fetchone()
                if already_dispatched is not None:
                    raise RuntimeError(
                        "RECONCILIATION_REQUIRED: operator dispatch was already committed"
                    ) from failure
                write_pre_dispatch_no_go_receipt(args,request,failure)
                final = finalize_receipted_release(conn,args,request)
                verified_release_consumer(args, final)
                return final
            dispatch_claim(conn,args)
            # No exceptions or retries across an uncertain dispatch COMMIT.
            receipt.mkdir(parents=True,exist_ok=False)
            DEPLOY["write_json_atomic"](receipt / "effect-request.json",request)
            try:
                operator_fenced_install(conn,args,row,bound,request)
            except RuntimeError:
                if (receipt / "result.json").is_file():
                    try:
                        finalize_receipted_release(conn,args,request)
                    except Exception:
                        # Preserve the originally committed release identity
                        # and its receipt for an explicit reconcile attempt.
                        pass
                raise
            # Physical systemd receipt precedes PG terminal commit, and only
            # the canonical native release.get consumer can certify Standing.
            final = finalize_receipted_release(conn,args,request)
            # Return the exact projection settled and checked above, not the
            # earlier in-memory installer result. This is the initial delivery.
            delivered = {key: value for key, value in final.items() if key != "replayed"}
            verified_release_consumer(args, delivered)
            return delivered


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ordivon-runtime-pg-operator",
        description="Independent PostgreSQL-qualified Runtime release operator. NOT an MCP Tool.",
    )
    parser.add_argument("action",choices=("inspect","apply"))
    parser.add_argument("--pg-schema",required=True)
    parser.add_argument("--source-sha256",required=True)
    parser.add_argument("--principal",required=True)
    parser.add_argument("--client-request-id",required=True)
    parser.add_argument("--effect-id",required=True)
    parser.add_argument("--commit",required=True)
    parser.add_argument("--confirm-commit",required=True)
    parser.add_argument("--candidate-manifest-digest",required=True)
    parser.add_argument("--expected-tool-count",type=int,required=True)
    parser.add_argument("--source-repo",type=Path,required=True)
    parser.add_argument("--candidate-dir",type=Path,required=True)
    parser.add_argument("--candidate-manifest",type=Path,required=True)
    parser.add_argument("--install-dir",type=Path,required=True)
    parser.add_argument("--receipt-root",type=Path,required=True)
    parser.add_argument("--env-file",type=Path,required=True)
    parser.add_argument("--service",required=True)
    parser.add_argument("--required-tool",action="append",dest="required_tools",default=[])
    parser.add_argument("--binary",action="append",dest="binaries",required=True)
    parser.add_argument("--include-pg-reclaimer",action="store_true")
    parser.add_argument("--include-pg-buildcache-evictor",action="store_true")
    parser.add_argument("--include-pg-cache-pressure",action="store_true")
    parser.add_argument("--require-ref",default="origin/main")
    parser.add_argument("--drain-seconds",type=DEPLOY["positive_float"],default=30.0)
    parser.add_argument("--wait-seconds",type=DEPLOY["positive_float"],default=60.0)
    parser.add_argument("--lock-file",type=Path,required=True)
    parser.add_argument("--systemctl",type=Path,default=Path("/usr/bin/systemctl"))
    parser.add_argument("--git",type=Path,default=Path("/usr/bin/git"))
    args = parser.parse_args()
    # PG service credentials must belong to the qualified operator's
    # environment; never pass secrets from the caller's release request.
    args.pg_dsn = os.environ.get("ORDIVON_PG_RELEASE_OPERATOR_DSN","")
    if not args.pg_dsn:
        parser.error("independent ORDIVON_PG_RELEASE_OPERATOR_DSN required")
    args.source_repo = args.source_repo.absolute()
    args.candidate_dir = args.candidate_dir.absolute()
    args.candidate_manifest = args.candidate_manifest.absolute()
    args.install_dir = args.install_dir.absolute()
    args.receipt_root = args.receipt_root.absolute()
    args.env_file = args.env_file.absolute()
    args.lock_file = args.lock_file.absolute()
    return args


def main() -> int:
    args = arguments()
    require_complete_native_release(args)
    if args.action=="inspect":
        with pg_connection(args.pg_dsn,args.pg_schema) as conn:
            qualified_operator(conn,args.source_sha256,lock=False)
            _row,bound = inspect_effect(
                conn,principal=args.principal,client_request_id=args.client_request_id,
                effect_id=args.effect_id,commit=args.commit,
                candidate_manifest_digest=args.candidate_manifest_digest,
                receipt_root=args.receipt_root,
            )
            if native_windows():
                profile = windows_profile(args)
                members = windows_package_proof(args, profile, attest=True)
                windows_scm_update(args, profile, members, args.receipt_root, apply=False)
                windows_live_readback(args, profile, members, previous=True)
            else:
                pre_dispatch_preflight(args, bound)
            print(json.dumps({"qualified":True,"effectId":args.effect_id,"commit":args.commit}))
            return 0
    result=apply_release(args)
    print(json.dumps(result,sort_keys=True))
    return 0


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"PG runtime release operator: {exc}",file=sys.stderr)
        raise SystemExit(1)
