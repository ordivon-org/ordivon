from __future__ import annotations

import argparse
import ast
import fcntl
import hashlib
import json
import os
import re
import runpy
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import threading
import unittest
from contextlib import closing, contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch


REPO = Path(__file__).resolve().parents[2]


@contextmanager
def mcp_server(
    tool_names: list[str],
    close_callback=None,
    *,
    close_arguments_callback=None,
    workspace_get_result=None,
    modern: bool = True,
):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *args) -> None:
            return

        def send_json(
            self,
            request: dict[str, object],
            *,
            result: dict[str, object] | None = None,
            error: dict[str, object] | None = None,
            status: int = 200,
            session_id: str | None = None,
        ) -> None:
            response: dict[str, object] = {
                "jsonrpc": "2.0",
                "id": request.get("id"),
            }
            if error is not None:
                response["error"] = error
            else:
                response["result"] = result or {}
            body = json.dumps(response).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            if session_id is not None:
                self.send_header("Mcp-Session-Id", session_id)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(length))
            method = request.get("method")
            params = request.get("params")
            params = params if isinstance(params, dict) else {}
            if method == "server/discover":
                if not modern:
                    self.send_json(
                        request,
                        error={"code": -32601, "message": "Method not found"},
                        status=404,
                    )
                    return
                self.send_json(
                    request,
                    result={
                        "supportedVersions": [
                            "2026-07-28",
                            "2025-11-25",
                            "2025-06-18",
                        ],
                        "capabilities": {"tools": {}},
                        "instructions": "test Runtime",
                        "ttlMs": 0,
                        "cacheScope": "private",
                        "_meta": {
                            "io.modelcontextprotocol/serverInfo": {
                                "name": "test-runtime",
                                "version": "1",
                                "title": "Test Runtime",
                            },
                            "com.ordivon/runtime/toolCatalogDigest": ("sha256:" + "a" * 64),
                        },
                    },
                )
                return
            if method == "initialize":
                requested_version = params.get("protocolVersion")
                protocol_version = requested_version if isinstance(requested_version, str) else "2025-06-18"
                self.send_json(
                    request,
                    result={
                        "protocolVersion": protocol_version,
                        "capabilities": {"tools": {}},
                        "serverInfo": {
                            "name": "test-runtime",
                            "version": "1",
                        },
                    },
                    session_id="test-session",
                )
                return
            if method == "notifications/initialized":
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if not modern and self.headers.get("Mcp-Session-Id") != "test-session":
                self.send_json(
                    request,
                    error={"code": -32001, "message": "Missing session"},
                    status=400,
                )
                return
            if method == "tools/list":
                self.send_json(
                    request,
                    result={"tools": [{"name": name} for name in tool_names]},
                )
                return
            if method == "tools/call" and params.get("name") == "workspace.get":
                arguments = params.get("arguments")
                arguments = arguments if isinstance(arguments, dict) else {}
                workspace_id = str(arguments.get("workspaceId"))
                structured = dict(workspace_get_result or {})
                structured.setdefault("workspaceId", workspace_id)
                self.send_json(
                    request,
                    result={
                        "isError": False,
                        "structuredContent": structured,
                    },
                )
                return
            if method == "tools/call" and params.get("name") == "workspace.close":
                arguments = params.get("arguments")
                arguments = arguments if isinstance(arguments, dict) else {}
                workspace_id = str(arguments.get("workspaceId"))
                if close_callback is not None:
                    close_callback(workspace_id)
                if close_arguments_callback is not None:
                    close_arguments_callback(arguments)
                self.send_json(
                    request,
                    result={
                        "isError": False,
                        "structuredContent": {
                            "workspaceId": workspace_id,
                            "removed": True,
                            "closureDisposition": "removed",
                        },
                    },
                )
                return
            self.send_json(
                request,
                error={"code": -32601, "message": "Method not found"},
                status=404,
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def initialize_registry(database: Path, *, active_workspace: str | None = None) -> None:
    with closing(sqlite3.connect(database)) as connection:
        connection.executescript(
            """
            CREATE TABLE schema_migrations(version INTEGER);
            INSERT INTO schema_migrations VALUES (1);
            CREATE TABLE jobs(
              job_id TEXT,
              workspace_id TEXT,
              resolution TEXT,
              created_at_ms INTEGER
            );
            CREATE TABLE attempts(attempt_id TEXT,job_id TEXT,state TEXT);
            CREATE TABLE concurrency_reservations(attempt_id TEXT,state TEXT);
            """
        )
        if active_workspace is not None:
            connection.execute(
                "INSERT INTO jobs VALUES ('job-active', ?, NULL, 1)",
                (active_workspace,),
            )
            connection.execute("INSERT INTO attempts VALUES ('attempt-active','job-active','running')")
            connection.execute("INSERT INTO concurrency_reservations VALUES ('attempt-active','active')")
        connection.commit()


def initialize_git_repository(path: Path, *, remote: bool) -> str:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    # Disposable Git fixtures must not spawn asynchronous auto-gc/maintenance:
    # it can keep writing remote.git while TemporaryDirectory is removing it.
    for key, value in (("maintenance.auto", "false"), ("gc.auto", "0")):
        subprocess.run(["git", "-C", str(path), "config", key, value], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(path), "config", "user.email", "test@example.invalid"],
        check=True,
    )
    (path / "README.md").write_text("baseline\n", encoding="utf-8")
    (path / ".gitignore").write_text("target/\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "README.md", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "baseline"], check=True)
    subprocess.run(["git", "-C", str(path), "branch", "-M", "main"], check=True)
    if remote:
        remote_path = path.parent / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", str(remote_path)], check=True)
        for key, value in (("maintenance.auto", "false"), ("gc.auto", "0")):
            subprocess.run(["git", "-C", str(remote_path), "config", key, value], check=True)
        subprocess.run(
            ["git", "-C", str(path), "remote", "add", "origin", str(remote_path)],
            check=True,
        )
        subprocess.run(["git", "-C", str(path), "push", "-qu", "origin", "main"], check=True)
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        check=True,
        text=True,
        capture_output=True,
    ).stdout.strip()


def write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)




def fake_runtime_inspect(root: Path) -> Path:
    path = root / "ordivon-runtime-inspect"
    write_executable(
        path,
        """#!/usr/bin/env python3
import json
import sys

command = sys.argv[1]
if command == "registry":
    print(json.dumps({"migrationVersion": 1, "activeWorkspaces": []}))
elif command == "registry-workspace":
    workspace_id = sys.argv[sys.argv.index("--workspace-id") + 1]
    print(json.dumps({"workspace": {
        "workspaceId": workspace_id,
        "activeJobIds": [],
        "lastActivityMs": None,
    }}))
else:
    raise SystemExit(2)
""",
    )
    return path

def fake_runtime_inspect_with_active_jobs(root: Path) -> Path:
    path = root / "ordivon-runtime-inspect-live"
    write_executable(
        path,
        """#!/usr/bin/env python3
import json
import sqlite3
import sys

command = sys.argv[1]
database = sys.argv[sys.argv.index("--database") + 1]
with sqlite3.connect(database) as connection:
    migration = connection.execute(
        "SELECT COALESCE(MAX(version),0) FROM schema_migrations"
    ).fetchone()[0]
    active = [
        row[0]
        for row in connection.execute(
            "SELECT DISTINCT j.job_id "
            "FROM concurrency_reservations r "
            "JOIN attempts a ON a.attempt_id=r.attempt_id "
            "JOIN jobs j ON j.job_id=a.job_id "
            "WHERE r.state IN ('active','held_orphaned') "
            "ORDER BY j.job_id"
        )
    ]
    if command == "registry":
        attempt_id = (
            sys.argv[sys.argv.index("--attempt-id") + 1]
            if "--attempt-id" in sys.argv
            else None
        )
        resolved = None
        if attempt_id is not None:
            row = connection.execute(
                "SELECT job_id FROM attempts WHERE attempt_id=?",
                (attempt_id,),
            ).fetchone()
            resolved = row[0] if row else None
        print(json.dumps({
            "migrationVersion": migration,
            "activeJobIds": active,
            "activeWorkspaces": [],
            "resolvedAttemptJobId": resolved,
        }))
    else:
        raise SystemExit(2)
""",
    )
    return path


def add_release_operator_sources(path: Path, *, push: bool) -> str:
    scripts = path / "scripts"
    scripts.mkdir(exist_ok=True)
    names = (
        "ordivon-runtime-deploy",
        "ordivon-runtime-lifecycle",
        "ordivon-runtime-reclaim",
        "ordivon-runtime-pg-reclaim",
        "ordivon-runtime-cache",
        "ordivon-runtime-status",
        "ordivon-runtime-capacity-acceptance",
        "ordivon-runtime-pressure-control",
    )
    for name in names:
        write_executable(scripts / name, f"#!/bin/sh\nprintf '{name}-candidate\\n'\n")
    (scripts / "mcp_probe.py").write_text("PROBE_REVISION = 'candidate'\n", encoding="utf-8")
    (scripts / "mcp_probe.py").chmod(0o644)
    policy = path / "packaging" / "systemd" / "ordivon-runtime.env.example"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(
        "ORDIVON_DEFAULT_RUNTIME_MS=3600000\n"
        "ORDIVON_MAX_RUNTIME_MS=86400000\n"
        "ORDIVON_GLOBAL_MAX_CONCURRENCY=16\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(path), "add", "scripts", "packaging"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "release operator sources"], check=True)
    if push:
        subprocess.run(["git", "-C", str(path), "push", "-qu", "origin", "main"], check=True)
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        check=True,
        text=True,
        capture_output=True,
    ).stdout.strip()


def cargo_fixture_target_setup(root: Path) -> str:
    # Cargo test doubles must never turn a missing target into /release.
    # Bind writes to the caller's disposable test root, not the host CWD.
    fixture_root = shlex.quote(str(root.resolve()))
    return (
        f"fixture_root={fixture_root}\n"
        "target=''\n"
        "while [ $# -gt 0 ]; do\n"
        '  if [ "$1" = --target-dir ]; then\n'
        '    [ "$#" -ge 2 ] && [ -n "$2" ] || exit 64\n'
        '    [ -z "$target" ] || exit 64\n'
        '    target=$2; shift 2\n'
        "  else shift; fi\n"
        "done\n"
        'case "$target" in /*) ;; *) exit 64;; esac\n'
        'target=$(realpath -m -- "$target") || exit 64\n'
        'case "$target" in "$fixture_root"/*) ;; *) exit 64;; esac\n'
        'release=$(realpath -m -- "$target/release") || exit 64\n'
        'case "$release" in "$target"/release) ;; *) exit 64;; esac\n'
        'mkdir -p -- "$release" || exit 64\n'
    )


def fake_cargo_for_default_release(root: Path) -> Path:
    write_executable(
        root / "rustc",
        "#!/bin/sh\nprintf 'rustc 1.95.0 (test)\\nbinary: rustc\\nhost: x86_64-unknown-linux-gnu\\n'\n",
    )
    cargo = root / "cargo"
    binary_commands = "".join(
        f"printf '{name}-candidate\\n' > \"$target/release/{name}\"\nchmod 755 \"$target/release/{name}\"\n"
        for name in (
            "ordivon-runtime",
            "ordivon-runtime-runner",
            "ordivon-runtime-doctor",
            "ordivon-runtime-inspect",
            "ordivon-runtime-repair",
        )
    )
    write_executable(
        cargo,
        "#!/bin/sh\n"
        'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\\nrelease: 1.95.0\\n"; exit 0; fi\n'
        + cargo_fixture_target_setup(root)
        + binary_commands,
    )
    return cargo


def write_candidate_manifest(
    path: Path,
    candidate: Path,
    commit: str,
    names: tuple[str, ...],
    source_repo: Path,
) -> None:
    binaries = []
    for name in names:
        binary = candidate / name
        binaries.append(
            {
                "name": name,
                "kind": "binary",
                "mode": 0o755,
                "path": str(binary),
                "bytes": binary.stat().st_size,
                "digest": "sha256:" + hashlib.sha256(binary.read_bytes()).hexdigest(),
            }
        )
    path.write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "commit": commit,
                "sourceRepo": str(source_repo.resolve()),
                "sourceMaterialization": "detached_git_checkout",
                "candidateDir": str(candidate.resolve()),
                "builtAtMs": 1,
                "cargo": "/test/cargo",
                "toolchain": {
                    "cargo": {
                        "path": "/test/cargo",
                        "resolvedPath": "/test/cargo",
                        "digest": "sha256:" + "c" * 64,
                        "version": "cargo 1.95.0",
                        "details": [],
                    },
                    "rustc": {
                        "path": "/test/rustc",
                        "resolvedPath": "/test/rustc",
                        "digest": "sha256:" + "d" * 64,
                        "version": "rustc 1.95.0",
                        "details": ["host: x86_64-unknown-linux-gnu"],
                    },
                    "host": "x86_64-unknown-linux-gnu",
                },
                "artifacts": binaries,
                "binaries": binaries,
            }
        ),
        encoding="utf-8",
    )


def fake_systemctl(root: Path) -> Path:
    state = root / "service-state"
    state.write_text("active\n", encoding="utf-8")
    systemctl = root / "systemctl"
    write_executable(
        systemctl,
        "#!/bin/sh\n"
        f"state='{state}'\n"
        'case "$1" in\n'
        '  is-active) cat "$state" ;;\n'
        "  stop) printf 'inactive\\n' > \"$state\" ;;\n"
        "  start) printf 'active\\n' > \"$state\" ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n",
    )
    return systemctl


class DeployReclaimTests(unittest.TestCase):
    def test_cargo_fixture_accepts_only_disposable_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cargo = fake_cargo_for_default_release(root)
            target = root / "nested" / "target"
            result = subprocess.run(
                [str(cargo), "build", "--target-dir", str(target)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                (target / "release" / "ordivon-runtime").read_text(),
                "ordivon-runtime-candidate\n",
            )

    @unittest.skipUnless(shutil.which("bwrap"), "requires native mount isolation")
    def test_cargo_fixture_rejects_unbound_or_escaping_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            root = scratch / "fixture"
            root.mkdir()
            outside = scratch / "outside"
            outside.mkdir()
            cargo = fake_cargo_for_default_release(root)
            (root / "escape").symlink_to(outside, target_is_directory=True)
            (root / "target").mkdir()
            (root / "target" / "release").symlink_to(outside, target_is_directory=True)
            prefix = [
                "bwrap", "--ro-bind", "/", "/", "--bind", str(scratch),
                str(scratch), "--dev", "/dev", "--proc", "/proc", "--",
            ]
            probe = subprocess.run(prefix + ["/usr/bin/true"], capture_output=True)
            if probe.returncode:
                self.skipTest("native mount namespace unavailable")
            cases = [
                [], ["--target-dir"], ["--target-dir", ""],
                ["--target-dir", "relative"], ["--target-dir", "/"],
                ["--target-dir", str(outside)],
                ["--target-dir", str(root / "escape")],
                ["--target-dir", str(root / "target")],
                ["--target-dir", str(root / "one"), "--target-dir", str(root / "two")],
            ]
            for args in cases:
                with self.subTest(args=args):
                    result = subprocess.run(
                        prefix + [str(cargo), "build", *args],
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(result.returncode, 64, result.stderr)
                    self.assertEqual(list(outside.iterdir()), [])
                    self.assertFalse((root / "one").exists())
                    self.assertFalse((root / "two").exists())

    def test_installed_baseline_drift_exposes_exact_lossless_file_differences(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        classify = module["installed_baseline_drift"]
        receipt = {
            "runtime": ("sha256:" + "a" * 64, 0o755),
            "cache": ("sha256:" + "b" * 64, 0o755),
            "missing": ("sha256:" + "c" * 64, 0o755),
        }
        current = [
            {"name": "runtime", "present": True, "usable": True, "digest": "sha256:" + "a" * 64, "mode": 0o755},
            {"name": "cache", "present": True, "usable": True, "digest": "sha256:" + "d" * 64, "mode": 0o700},
            {"name": "missing", "present": False, "usable": False, "digest": None, "mode": None},
            {"name": "extra", "present": True, "usable": True, "digest": "sha256:" + "e" * 64, "mode": 0o755},
        ]
        drift = classify(receipt, current)
        self.assertEqual([item["name"] for item in drift], ["cache", "extra", "missing"])
        self.assertEqual(drift[0]["differenceFields"], ["digest", "mode"])
        self.assertEqual(drift[0]["expectedDigest"], "sha256:" + "b" * 64)
        self.assertEqual(drift[0]["observedDigest"], "sha256:" + "d" * 64)
        self.assertEqual(drift[1]["differenceFields"], ["unexpected"])
        self.assertEqual(drift[2]["differenceFields"], ["missing_or_nonregular"])
        self.assertEqual(classify(receipt, [
            {"name": name, "present": True, "usable": True, "digest": values[0], "mode": values[1]}
            for name, values in receipt.items()
        ]), [])

    def test_disposable_git_fixture_never_schedules_implicit_maintenance(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            initialize_git_repository(repo, remote=True)
            for candidate in (repo, Path(temporary) / "remote.git"):
                for key, expected in (("maintenance.auto", "false"), ("gc.auto", "0")):
                    observed = subprocess.run(
                        ["git", "-C", str(candidate), "config", "--get", key],
                        check=True,
                        text=True,
                        capture_output=True,
                    ).stdout.strip()
                    self.assertEqual(observed, expected)

    def test_exact_source_checkout_materializes_promisor_commit_beyond_local_head(self) -> None:
        """A partial local clone may advertise only an older local main."""
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            checkout_source = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))[
                "exact_source_checkout"
            ]
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bare = root / "bare.git"
            seed = root / "seed"
            source = root / "partial"
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
            subprocess.run(
                ["git", "-C", str(bare), "config", "uploadpack.allowFilter", "true"],
                check=True,
            )
            subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
            for key, value in (
                ("user.name", "Release Test"),
                ("user.email", "release-test@example.invalid"),
            ):
                subprocess.run(["git", "-C", str(seed), "config", key, value], check=True)
            owner_file = seed / "services/runtime/owner.txt"
            owner_file.parent.mkdir(parents=True)
            owner_file.write_text("old\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(seed), "commit", "-qm", "old"], check=True)
            subprocess.run(
                ["git", "-C", str(seed), "remote", "add", "origin", str(bare)], check=True
            )
            subprocess.run(
                ["git", "-C", str(seed), "push", "-q", "-u", "origin", "main"],
                check=True,
            )
            subprocess.run(
                [
                    "git", "-c", "protocol.file.allow=always", "clone", "-q",
                    "--filter=blob:none", "--depth=1", bare.as_uri(), str(source),
                ],
                check=True,
            )
            old_head = subprocess.check_output(
                ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
            ).strip()
            owner_file.write_text("intermediate-never-checked-out\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(seed), "commit", "-qm", "intermediate"], check=True)
            historical_blob = subprocess.check_output(
                ["git", "-C", str(seed), "rev-parse", "HEAD:services/runtime/owner.txt"],
                text=True,
            ).strip()
            owner_file.write_text("new\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(seed), "commit", "-qm", "new"], check=True)
            target = subprocess.check_output(
                ["git", "-C", str(seed), "rev-parse", "HEAD"], text=True
            ).strip()
            subprocess.run(
                ["git", "-C", str(seed), "push", "-q", "origin", "main"], check=True
            )
            subprocess.run(["git", "-C", str(source), "fetch", "-q", "origin"], check=True)
            self.assertNotEqual(old_head, target)
            self.assertEqual(
                subprocess.check_output(
                    ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
                ).strip(),
                old_head,
            )
            self.assertEqual(
                subprocess.check_output(
                    ["git", "-C", str(source), "config", "remote.origin.promisor"],
                    text=True,
                ).strip(),
                "true",
            )
            self.assertEqual(subprocess.check_output(
                ["git", "-C", str(source), "rev-parse", "--is-shallow-repository"],
                text=True,
            ).strip(), "true")
            with patch.dict(os.environ, {"GIT_NO_LAZY_FETCH": "1"}):
                with self.assertRaisesRegex(RuntimeError, "cannot materialize exact release source"):
                    with checkout_source(source / "services/runtime", target):
                        self.fail("missing required blob must not produce a checkout")
            # Materialize only the requested tree; unrelated historical blobs
            # remain promised. Release checkout must not negotiate full history.
            subprocess.run(
                ["git", "-C", str(source), "archive", "--format=tar", target],
                stdout=subprocess.DEVNULL, check=True,
            )
            offline = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
            missing = subprocess.run(
                ["git", "-C", str(source), "cat-file", "-e", historical_blob],
                env=offline, capture_output=True,
            )
            self.assertNotEqual(missing.returncode, 0)
            with patch.dict(os.environ, {"GIT_NO_LAZY_FETCH": "1"}):
                with checkout_source(source / "services/runtime", target) as materialized:
                    self.assertEqual(
                        (materialized / "owner.txt").read_text(encoding="utf-8"), "new\n"
                    )
                    self.assertEqual(
                        subprocess.check_output(
                            ["git", "-C", str(materialized), "rev-parse", "HEAD"], text=True,
                        ).strip(),
                        target,
                    )
            self.assertNotEqual(subprocess.run(
                ["git", "-C", str(source), "cat-file", "-e", historical_blob],
                env=offline, capture_output=True,
            ).returncode, 0)

    def test_release_source_owner_revision_ignores_sibling_monorepo_commits(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            owner = root / "services" / "runtime"
            owner.mkdir(parents=True)
            subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "main"], check=True)
            subprocess.run(
                ["git", "-C", str(root), "config", "user.email", "runtime@example.invalid"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(root), "config", "user.name", "Runtime Test"],
                check=True,
            )
            policy = owner / "packaging/systemd/ordivon-runtime.env.example"
            policy.parent.mkdir(parents=True)
            policy.write_text(
                "ORDIVON_DEFAULT_RUNTIME_MS=3600000\n"
                "ORDIVON_MAX_RUNTIME_MS=86400000\n",
                encoding="utf-8",
            )
            (owner / "owner.txt").write_text("runtime-owner\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "runtime owner"], check=True)
            owner_commit = subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
            ).strip()

            (root / "sibling.txt").write_text("gateway-only\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "sibling.txt"], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "sibling owner"], check=True)
            repo_head = subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
            ).strip()
            self.assertNotEqual(owner_commit, repo_head)

            git = Path(shutil.which("git") or "/usr/bin/git")
            git_root, owner_prefix = module["release_source_layout"](git, owner)
            self.assertEqual(git_root, root.resolve())
            self.assertEqual(owner_prefix, Path("services/runtime"))
            self.assertEqual(
                module["owner_revision"](git, owner, "HEAD"),
                owner_commit,
            )
            policy_state = module["committed_runtime_policy"](git, owner, owner_commit)
            self.assertEqual(policy_state["defaultRuntimeMs"], 3_600_000)
            self.assertEqual(policy_state["maxRuntimeMs"], 86_400_000)

            with module["exact_source_checkout"](owner, owner_commit) as materialized:
                self.assertEqual(materialized.relative_to(materialized.parents[1]), Path("services/runtime"))
                self.assertEqual(
                    (materialized / "owner.txt").read_text(encoding="utf-8"),
                    "runtime-owner\n",
                )
                self.assertFalse((materialized.parents[1] / "sibling.txt").exists())

    def test_reclaim_accepts_compact_open_record_identity_from_location(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace_id = "compact"
            record_path = root / "workspace-records" / f"{workspace_id}.json"
            record_path.parent.mkdir()
            record_path.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "sourceRepo": str(root / "source"),
                        "sourceRevision": "a" * 40,
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = module["classify_record"](
                record_path,
                root / "workspaces" / workspace_id,
                workspace_id,
                active_job_ids=["job-1"],
                measure_bytes=False,
            )
            self.assertEqual(result["classification"], "blocked_active")
            self.assertEqual(result["workspaceId"], workspace_id)

    def test_runtime_binds_before_background_maintenance_reconciliation(self) -> None:
        source = (REPO / "crates/ordivon-runtime-mcp/src/main.rs").read_text(encoding="utf-8")
        bind = source.index("tokio::net::TcpListener::bind(app.bind).await?")
        maintenance = source.index("runtime.reconcile_maintenance_batch(reconcile_batch_size)")
        self.assertLess(bind, maintenance)
        self.assertNotIn("reconcile_all()", source[:bind])

    def test_prepare_streams_build_diagnostics_before_child_exit(self) -> None:
        import selectors
        import shlex
        import time

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=False)
            commit = add_release_operator_sources(repo, push=False)
            cargo = fake_cargo_for_default_release(root)
            gate = root / "finish-build"
            # Keep the child alive until its parent observes the actual output.
            # The finite loop also prevents an orphan if the observation fails.
            write_executable(
                cargo,
                "#!/bin/sh\n"
                'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\\nrelease: 1.95.0\\n"; exit 0; fi\n'
                "printf 'native-build-stdout\\n'\n"
                "printf 'native-build-stderr\\n' >&2\n"
                f"gate={shlex.quote(str(gate))}\n"
                'i=0; while [ ! -f "$gate" ] && [ "$i" -lt 100 ]; do sleep 0.1; i=$((i+1)); done\n'
                "exit 37\n",
            )
            manifest = root / "candidate-manifest.json"
            process = subprocess.Popen(
                [
                    sys.executable, "scripts/ordivon-runtime-deploy", "prepare",
                    "--source-repo", str(repo), "--commit", commit,
                    "--candidate-dir", str(repo / "target/release"),
                    "--candidate-manifest", str(manifest), "--cargo", str(cargo),
                ],
                cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            observed = bytearray()
            try:
                assert process.stderr is not None
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stderr, selectors.EVENT_READ)
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        if not selector.select(max(0, deadline - time.monotonic())):
                            break
                        block = os.read(process.stderr.fileno(), 4096)
                        if not block:
                            break
                        observed.extend(block)
                        if all(marker in observed for marker in
                               (b"native-build-stdout", b"native-build-stderr")):
                            break
                self.assertIn(b"native-build-stdout", observed)
                self.assertIn(b"native-build-stderr", observed)
                self.assertIsNone(process.poll(), "build must still be running")
                self.assertFalse(manifest.exists())
            finally:
                gate.touch()
                stdout, stderr = process.communicate(timeout=15)
            self.assertNotEqual(process.returncode, 0)
            self.assertEqual(stdout, b"")
            self.assertIn(b"37", stderr)
            self.assertFalse(manifest.exists())

    def test_prepare_transfers_exclusive_private_artifacts_without_copy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=False)
            commit = add_release_operator_sources(repo, push=False)
            cargo = fake_cargo_for_default_release(root)
            with cargo.open("a") as stream:
                stream.write(
                    'stat -c "%d:%i" "$target/release/ordivon-runtime" > "'
                    + str(root / "staged-inode") + '"\n'
                )
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            completed = subprocess.run(
                [
                    sys.executable, "scripts/ordivon-runtime-deploy", "prepare",
                    "--source-repo", str(repo), "--commit", commit,
                    "--candidate-dir", str(candidate),
                    "--candidate-manifest", str(manifest), "--cargo", str(cargo),
                ],
                cwd=REPO, check=True, text=True, capture_output=True,
            )
            artifact = candidate / "ordivon-runtime"
            st = artifact.stat()
            self.assertEqual(f"{st.st_dev}:{st.st_ino}", (root / "staged-inode").read_text().strip())
            self.assertEqual(st.st_nlink, 1)
            report = json.loads(completed.stdout)
            record = next(item for item in report["artifacts"] if item["name"] == artifact.name)
            self.assertEqual(record["digest"], "sha256:" + hashlib.sha256(artifact.read_bytes()).hexdigest())
            self.assertEqual(list(candidate.parent.glob(".build-*")), [])

    def test_prepare_retires_private_cargo_aliases_before_publication(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=False)
            commit = add_release_operator_sources(repo, push=False)
            cargo = fake_cargo_for_default_release(root)
            with cargo.open("a") as stream:
                stream.write(
                    'mkdir -p "$target/release/deps"\n'
                    'ln "$target/release/ordivon-runtime" "$target/release/deps/runtime-hash"\n'
                    'stat -c "%d:%i" "$target/release/ordivon-runtime" > "'
                    + str(root / "staged-inode") + '"\n'
                    'ln "$target/release/ordivon-runtime-runner" "'
                    + str(root / "external-alias") + '"\n'
                )
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            completed = subprocess.run(
                [
                    sys.executable, "scripts/ordivon-runtime-deploy", "prepare",
                    "--source-repo", str(repo), "--commit", commit,
                    "--candidate-dir", str(candidate),
                    "--candidate-manifest", str(manifest), "--cargo", str(cargo),
                ],
                cwd=REPO, check=True, text=True, capture_output=True,
            )
            runtime = candidate / "ordivon-runtime"
            st = runtime.stat()
            self.assertEqual(f"{st.st_dev}:{st.st_ino}", (root / "staged-inode").read_text().strip())
            self.assertEqual(st.st_nlink, 1)
            runner = candidate / "ordivon-runtime-runner"
            alias = root / "external-alias"
            self.assertNotEqual(runner.stat().st_ino, alias.stat().st_ino)
            original = runner.read_bytes()
            alias.write_bytes(b"external mutation")
            self.assertEqual(runner.read_bytes(), original)
            records = json.loads(completed.stdout)["artifacts"]
            for record in records:
                self.assertEqual(record["digest"], "sha256:" + hashlib.sha256(
                    (candidate / record["name"]).read_bytes()).hexdigest())
            self.assertEqual(list(candidate.parent.glob(".build-*")), [])

    def test_private_artifact_publication_preserves_copy_fallbacks(self) -> None:
        import errno
        import stat

        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        publish = module["publish_private_artifact"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            destination = root / "destination"
            source.write_bytes(b"validated")
            source.chmod(0o755)
            alias = root / "external-alias"
            os.link(source, alias)
            publish(source, destination, mode=0o755)
            self.assertEqual(destination.read_bytes(), b"validated")
            self.assertNotEqual(destination.stat().st_ino, alias.stat().st_ino)
            alias.write_bytes(b"modified")
            self.assertEqual(destination.read_bytes(), b"validated")
            alias.unlink()
            source.write_bytes(b"cross-device")
            replace = os.replace

            def cross_device(src, dst):
                if src == source:
                    raise OSError(errno.EXDEV, "cross device")
                return replace(src, dst)

            with patch.object(os, "replace", side_effect=cross_device):
                publish(source, destination, mode=0o755)
            self.assertTrue(source.exists())
            self.assertEqual(destination.read_bytes(), b"cross-device")
            self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o755)
            source.chmod(0o644)
            with self.assertRaisesRegex(RuntimeError, "changed type or mode"):
                publish(source, destination, mode=0o755)
            self.assertEqual(destination.read_bytes(), b"cross-device")

    def test_default_prepare_binds_complete_release_artifact_set(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=False)
            commit = add_release_operator_sources(repo, push=False)
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            cargo = fake_cargo_for_default_release(root)
            completed = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(completed.stdout)
            self.assertEqual(report["schemaVersion"], 2)
            self.assertEqual(
                report["runtimePolicy"],
                {
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                    "globalMaxConcurrency": 16,
                },
            )
            artifacts = {item["name"]: item for item in report["artifacts"]}
            self.assertEqual(len(artifacts), 14)
            self.assertEqual(artifacts["ordivon-runtime-pg-reclaim"]["kind"], "operator")
            self.assertEqual(artifacts["ordivon-runtime-pg-reclaim"]["mode"], 0o755)
            self.assertEqual((candidate / "ordivon-runtime-pg-reclaim").read_bytes(), (repo / "scripts/ordivon-runtime-pg-reclaim").read_bytes())
            self.assertEqual(artifacts["mcp_probe.py"]["kind"], "support")
            self.assertEqual(artifacts["mcp_probe.py"]["mode"], 0o644)
            self.assertEqual(artifacts["ordivon-runtime-status"]["kind"], "operator")
            self.assertEqual(artifacts["ordivon-runtime-status"]["mode"], 0o755)
            self.assertEqual(artifacts["ordivon-runtime-pressure-control"]["kind"], "operator")
            self.assertEqual(artifacts["ordivon-runtime-pressure-control"]["mode"], 0o755)
            self.assertEqual(
                (candidate / "ordivon-runtime-status").read_bytes(),
                (repo / "scripts/ordivon-runtime-status").read_bytes(),
            )
            self.assertEqual(
                hashlib.sha256((candidate / "mcp_probe.py").read_bytes()).hexdigest(),
                hashlib.sha256((repo / "scripts/mcp_probe.py").read_bytes()).hexdigest(),
            )

    def test_default_prepare_supports_monorepo_owner_subdirectory_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "monorepo"
            initialize_git_repository(repo, remote=False)
            owner = repo / "services" / "runtime"
            owner.mkdir(parents=True)
            commit = add_release_operator_sources(owner, push=False)
            candidate = owner / "target" / "ordivon-release-candidates" / commit / "release"
            manifest = candidate / "ordivon-deployment-manifest.json"
            cargo = fake_cargo_for_default_release(root)

            completed = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(owner),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                ],
                cwd=REPO,
                text=True,
                capture_output=True,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            report = json.loads(completed.stdout)
            self.assertEqual(report["commit"], commit)
            self.assertEqual(report["sourceRepo"], str(owner.resolve()))
            self.assertEqual(report["sourceMaterialization"], "detached_git_checkout")
            self.assertEqual(
                report["runtimePolicy"],
                {
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                    "globalMaxConcurrency": 16,
                },
            )
            self.assertEqual(
                (candidate / "ordivon-runtime-status").read_bytes(),
                (owner / "scripts" / "ordivon-runtime-status").read_bytes(),
            )
            stored = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(stored["sourceRepo"], str(owner.resolve()))

    def test_nested_owner_required_ref_allows_unrelated_monorepo_churn(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "monorepo"
            initialize_git_repository(repo, remote=True)
            owner = repo / "services" / "runtime"
            owner.mkdir(parents=True)
            candidate_commit = add_release_operator_sources(owner, push=True)

            docs = repo / "docs"
            docs.mkdir()
            (docs / "gateway.md").write_text("unrelated owner churn\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "docs/gateway.md"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "gateway churn"], check=True)
            subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "main"], check=True)

            authority = module["required_ref_authority"](
                Path("/usr/bin/git"),
                owner,
                candidate_commit,
                "origin/main",
            )

            self.assertTrue(authority["authorized"])
            self.assertEqual(authority["mode"], "owner_tree")
            self.assertTrue(authority["candidateIsAncestor"])
            self.assertEqual(authority["candidateOwnerTree"], authority["requiredRefOwnerTree"])

    def test_nested_owner_required_ref_rejects_same_tree_without_ancestry(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "monorepo"
            baseline = initialize_git_repository(repo, remote=True)
            owner = repo / "services" / "runtime"
            owner.mkdir(parents=True)
            candidate_commit = add_release_operator_sources(owner, push=False)

            subprocess.run(["git", "-C", str(repo), "branch", "candidate", candidate_commit], check=True)
            subprocess.run(["git", "-C", str(repo), "checkout", "-q", "-B", "alternate", baseline], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "cherry-pick", candidate_commit],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "commit", "--amend", "-qm", "alternate release operator sources"],
                check=True,
            )
            required_commit = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "HEAD"],
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip()
            self.assertNotEqual(required_commit, candidate_commit)
            subprocess.run(
                ["git", "-C", str(repo), "push", "-q", "--force", "origin", "alternate:main"],
                check=True,
            )

            authority = module["required_ref_authority"](
                Path("/usr/bin/git"),
                repo / "services" / "runtime",
                candidate_commit,
                "origin/main",
            )

            self.assertFalse(authority["authorized"])
            self.assertEqual(authority["mode"], "owner_tree")
            self.assertFalse(authority["candidateIsAncestor"])
            self.assertEqual(authority["candidateOwnerTree"], authority["requiredRefOwnerTree"])

    def test_nested_owner_plan_accepts_unrelated_required_ref_churn(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "monorepo"
            initialize_git_repository(repo, remote=True)
            owner = repo / "services" / "runtime"
            owner.mkdir(parents=True)
            candidate_commit = add_release_operator_sources(owner, push=True)
            candidate = owner / "target" / "release"
            manifest = root / "candidate-manifest.json"
            cargo = root / "cargo"
            write_executable(
                root / "rustc",
                "#!/bin/sh\nprintf 'rustc 1.95.0 (test)\\nbinary: rustc\\nhost: x86_64-unknown-linux-gnu\\n'\n",
            )
            write_executable(
                cargo,
                "#!/bin/sh\n"
                'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\\nrelease: 1.95.0\\n"; exit 0; fi\n'
                + cargo_fixture_target_setup(root)
                + "printf 'candidate\\n' > \"$target/release/runtime\"\n"
                'chmod 755 "$target/release/runtime"\n',
            )
            prepared = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(owner),
                    "--commit",
                    candidate_commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            self.assertEqual(json.loads(prepared.stdout)["commit"], candidate_commit)

            docs = repo / "docs"
            docs.mkdir()
            (docs / "gateway.md").write_text("later gateway commit\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "docs/gateway.md"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "gateway later"], check=True)
            subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "main"], check=True)
            required_commit = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "origin/main"],
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip()

            install = root / "install"
            install.mkdir()
            write_executable(install / "runtime", "installed\n")
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect_with_active_jobs(root))
            planned = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo",
                    str(owner),
                    "--commit",
                    candidate_commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--binary",
                    "runtime",
                    "--require-ref",
                    "origin/main",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
                env=environment,
            )

            self.assertEqual(planned.returncode, 0, planned.stderr)
            plan = json.loads(planned.stdout)
            self.assertTrue(plan["eligible"])
            self.assertIsNone(plan["releaseAuthority"])
            self.assertEqual(plan["requiredRefCommit"], candidate_commit)
            self.assertEqual(plan["requiredRefRepositoryCommit"], required_commit)
            self.assertNotEqual(plan["requiredRefRepositoryCommit"], candidate_commit)
            authority = plan["requiredRefAuthority"]
            self.assertTrue(authority["authorized"])
            self.assertEqual(authority["mode"], "owner_tree")
            self.assertTrue(authority["candidateIsAncestor"])
            self.assertEqual(authority["candidateOwnerTree"], authority["requiredRefOwnerTree"])

    def test_nested_owner_required_ref_rejects_changed_owner_tree(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "monorepo"
            initialize_git_repository(repo, remote=True)
            owner = repo / "services" / "runtime"
            owner.mkdir(parents=True)
            candidate_commit = add_release_operator_sources(owner, push=True)

            (owner / "scripts" / "mcp_probe.py").write_text(
                "PROBE_REVISION = 'changed'\n",
                encoding="utf-8",
            )
            subprocess.run(
                ["git", "-C", str(repo), "add", "services/runtime/scripts/mcp_probe.py"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "runtime churn"], check=True)
            subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "main"], check=True)

            authority = module["required_ref_authority"](
                Path("/usr/bin/git"),
                owner,
                candidate_commit,
                "origin/main",
            )

            self.assertFalse(authority["authorized"])
            self.assertEqual(authority["mode"], "owner_tree")
            self.assertTrue(authority["candidateIsAncestor"])
            self.assertNotEqual(authority["candidateOwnerTree"], authority["requiredRefOwnerTree"])

    def test_standalone_required_ref_remains_exact_commit(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "runtime"
            initialize_git_repository(repo, remote=True)
            candidate_commit = add_release_operator_sources(repo, push=True)

            (repo / "UNRELATED.md").write_text("still part of standalone owner\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "UNRELATED.md"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "later standalone commit"], check=True)
            subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "main"], check=True)

            authority = module["required_ref_authority"](
                Path("/usr/bin/git"),
                repo,
                candidate_commit,
                "origin/main",
            )

            self.assertFalse(authority["authorized"])
            self.assertEqual(authority["mode"], "exact_commit")
            self.assertNotEqual(authority["requiredRefCommit"], candidate_commit)

    def test_committed_runtime_policy_resolves_monorepo_owner_prefix(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "monorepo"
            initialize_git_repository(repo, remote=False)
            owner = repo / "services" / "runtime"
            owner.mkdir(parents=True)
            commit = add_release_operator_sources(owner, push=False)

            policy = module["committed_runtime_policy"](
                Path("/usr/bin/git"),
                owner,
                commit,
            )

            self.assertEqual(
                policy,
                {
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                    "globalMaxConcurrency": 16,
                },
            )

    def test_default_apply_and_rollback_cover_operator_and_support_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=True)
            commit = add_release_operator_sources(repo, push=True)
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            cargo = fake_cargo_for_default_release(root)
            subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            install = root / "install"
            install.mkdir()
            release_names = [
                "ordivon-runtime",
                "ordivon-runtime-runner",
                "ordivon-runtime-doctor",
                "ordivon-runtime-inspect",
                "ordivon-runtime-repair",
                "ordivon-runtime-deploy",
                "ordivon-runtime-lifecycle",
                "ordivon-runtime-reclaim",
                "ordivon-runtime-pg-reclaim",
                "ordivon-runtime-cache",
                "ordivon-runtime-status",
                "ordivon-runtime-capacity-acceptance",
                "ordivon-runtime-pressure-control",
            ]
            previous_release_names = [
                name for name in release_names
                if name not in {"ordivon-runtime-pressure-control", "ordivon-runtime-pg-reclaim"}
            ]
            for name in previous_release_names:
                write_executable(install / name, f"old-{name}\n")
            (install / "mcp_probe.py").write_text("OLD_PROBE = True\n", encoding="utf-8")
            (install / "mcp_probe.py").chmod(0o644)
            prior_commit = "a" * 40
            prior_receipt = root / "receipts" / "prior"
            prior_receipt.mkdir(parents=True)
            prior_installed = []
            for name in [*previous_release_names, "mcp_probe.py"]:
                path = install / name
                prior_installed.append(
                    {
                        "name": name,
                        "kind": "support" if name == "mcp_probe.py" else (
                            "binary" if name in {
                                "ordivon-runtime",
                                "ordivon-runtime-runner",
                                "ordivon-runtime-doctor",
                                "ordivon-runtime-inspect",
                                "ordivon-runtime-repair",
                            } else "operator"
                        ),
                        "mode": path.stat().st_mode & 0o777,
                        "digest": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(),
                        "bytes": path.stat().st_size,
                        "path": str(path),
                    }
                )
            (prior_receipt / "result.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 2,
                        "status": "deployed",
                        "commit": prior_commit,
                        "finishedAtMs": 1,
                        "installed": prior_installed,
                    }
                ),
                encoding="utf-8",
            )
            database = root / "registry.sqlite3"
            initialize_registry(database)
            systemctl = fake_systemctl(root)
            with mcp_server(["workspace.get"]) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\n"
                    "ORDIVON_BEARER_TOKEN=test\n"
                    "UNRELATED_RELEASE_SETTING=preserve-me\n"
                    "ORDIVON_GLOBAL_MAX_CONCURRENCY=8\n"
                    f"ORDIVON_RELEASE_SOURCE_REPO={root / 'standalone-runtime'}\n"
                    "ORDIVON_RELEASE_REQUIRED_REF=origin/legacy\n"
                    "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                    encoding="utf-8",
                )
                deployed = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "apply",
                        "--source-repo",
                        str(repo),
                        "--commit",
                        commit,
                        "--confirm-commit",
                        commit,
                        "--candidate-dir",
                        str(candidate),
                        "--candidate-manifest",
                        str(manifest),
                        "--install-dir",
                        str(install),
                        "--database",
                        str(database),
                        "--env-file",
                        str(env_file),
                        "--receipt-root",
                        str(root / "receipts"),
                        "--systemctl",
                        str(systemctl),
                        "--git",
                        shutil.which("git") or "/usr/bin/git",
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--required-tool",
                        "workspace.get",
                        "--expected-tool-count",
                        "1",
                        "--wait-seconds",
                        "2",
                    ],
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(deployed.returncode, 0, deployed.stderr or deployed.stdout)
                result = json.loads(deployed.stdout)
                installed = {item["name"]: item for item in result["installed"]}
                self.assertEqual(len(installed), 14)
                self.assertEqual(installed["mcp_probe.py"]["mode"], 0o644)
                self.assertEqual((install / "mcp_probe.py").stat().st_mode & 0o777, 0o644)
                self.assertEqual(
                    (install / "ordivon-runtime-status").read_bytes(),
                    (repo / "scripts/ordivon-runtime-status").read_bytes(),
                )
                receipt = Path(result["receipt"])
                receipt_manifest = json.loads((receipt / "manifest.json").read_text())
                self.assertEqual(receipt_manifest["schemaVersion"], 2)
                self.assertEqual(len(receipt_manifest["artifacts"]), 14)
                previous_by_name = {
                    item["name"]: item for item in receipt_manifest["previous"]
                }
                self.assertFalse(previous_by_name["ordivon-runtime-pressure-control"]["present"])
                self.assertFalse(previous_by_name["ordivon-runtime-pg-reclaim"]["present"])
                self.assertIsNone(previous_by_name["ordivon-runtime-pressure-control"]["digest"])
                self.assertEqual(
                    receipt_manifest["runtimePolicy"]["previous"]["defaultRuntimeMs"],
                    None,
                )
                self.assertEqual(
                    receipt_manifest["runtimePolicy"]["previous"]["maxRuntimeMs"],
                    3_600_000,
                )
                self.assertEqual(
                    receipt_manifest["runtimePolicy"]["previous"]["globalMaxConcurrency"],
                    8,
                )
                self.assertEqual(
                    receipt_manifest["runtimePolicy"]["candidate"],
                    {
                        "schemaVersion": 1,
                        "defaultRuntimeMs": 3_600_000,
                        "maxRuntimeMs": 86_400_000,
                        "globalMaxConcurrency": 16,
                    },
                )
                self.assertEqual(
                    receipt_manifest["releaseAuthority"]["previous"],
                    {
                        "schemaVersion": 1,
                        "sourceRepo": str(root / "standalone-runtime"),
                        "requiredRef": "origin/legacy",
                    },
                )
                self.assertEqual(
                    receipt_manifest["releaseAuthority"]["candidate"],
                    {
                        "schemaVersion": 1,
                        "sourceRepo": str(repo.resolve()),
                        "requiredRef": "origin/main",
                    },
                )
                deployed_env = env_file.read_text(encoding="utf-8")
                self.assertIn("ORDIVON_DEFAULT_RUNTIME_MS=3600000\n", deployed_env)
                self.assertIn("ORDIVON_MAX_RUNTIME_MS=86400000\n", deployed_env)
                self.assertIn("ORDIVON_GLOBAL_MAX_CONCURRENCY=16\n", deployed_env)
                self.assertIn("ORDIVON_BEARER_TOKEN=test\n", deployed_env)
                self.assertIn("UNRELATED_RELEASE_SETTING=preserve-me\n", deployed_env)
                self.assertIn(f"ORDIVON_RELEASE_SOURCE_REPO={repo.resolve()}\n", deployed_env)
                self.assertIn("ORDIVON_RELEASE_REQUIRED_REF=origin/main\n", deployed_env)
                rolled_back = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "rollback",
                        "--receipt",
                        str(receipt),
                        "--confirm-receipt",
                        str(receipt),
                        "--install-dir",
                        str(install),
                        "--database",
                        str(database),
                        "--env-file",
                        str(env_file),
                        "--systemctl",
                        str(systemctl),
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--wait-seconds",
                        "2",
                    ],
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                )
            rollback = json.loads(rolled_back.stdout)
            self.assertEqual(rollback["status"], "restored_previous")
            self.assertEqual(rollback["commit"], prior_commit)
            self.assertTrue(rollback["commitKnown"])
            self.assertEqual(len(rollback["installed"]), 12)
            self.assertIn("ordivon-runtime-pressure-control", rollback["removedArtifacts"])
            self.assertFalse((install / "ordivon-runtime-pressure-control").exists())
            self.assertEqual((install / "ordivon-runtime-status").read_text(), "old-ordivon-runtime-status\n")
            self.assertEqual((install / "mcp_probe.py").read_text(), "OLD_PROBE = True\n")
            self.assertEqual((install / "mcp_probe.py").stat().st_mode & 0o777, 0o644)
            rolled_back_env = env_file.read_text(encoding="utf-8")
            self.assertNotIn("ORDIVON_DEFAULT_RUNTIME_MS=", rolled_back_env)
            self.assertIn("ORDIVON_MAX_RUNTIME_MS=3600000\n", rolled_back_env)
            self.assertIn("ORDIVON_GLOBAL_MAX_CONCURRENCY=8\n", rolled_back_env)
            self.assertIn("ORDIVON_BEARER_TOKEN=test\n", rolled_back_env)
            self.assertIn("UNRELATED_RELEASE_SETTING=preserve-me\n", rolled_back_env)
            self.assertIn(
                f"ORDIVON_RELEASE_SOURCE_REPO={root / 'standalone-runtime'}\n",
                rolled_back_env,
            )
            self.assertIn("ORDIVON_RELEASE_REQUIRED_REF=origin/legacy\n", rolled_back_env)

    def test_full_release_plan_rejects_missing_artifact_from_latest_receipted_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=True)
            commit = add_release_operator_sources(repo, push=True)
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            cargo = fake_cargo_for_default_release(root)
            subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            install = root / "install"
            install.mkdir()
            artifact_records = []
            manifest_value = json.loads(manifest.read_text(encoding="utf-8"))
            for artifact in manifest_value["artifacts"]:
                name = artifact["name"]
                mode = artifact["mode"]
                source = candidate / name
                target = install / name
                target.write_bytes(source.read_bytes())
                target.chmod(mode)
                artifact_records.append(
                    {
                        "name": name,
                        "kind": artifact["kind"],
                        "mode": mode,
                        "digest": "sha256:" + hashlib.sha256(target.read_bytes()).hexdigest(),
                        "bytes": target.stat().st_size,
                        "path": str(target),
                    }
                )
            receipt = root / "receipts" / "baseline"
            receipt.mkdir(parents=True)
            (receipt / "result.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 2,
                        "status": "deployed",
                        "commit": commit,
                        "finishedAtMs": 1,
                        "installed": artifact_records,
                    }
                ),
                encoding="utf-8",
            )
            (install / "ordivon-runtime-pressure-control").unlink()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(
                fake_runtime_inspect_with_active_jobs(root)
            )
            planned = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
                env=environment,
            )
            self.assertEqual(planned.returncode, 2, planned.stderr)
            plan = json.loads(planned.stdout)
            self.assertFalse(plan["eligible"])
            self.assertFalse(plan["installedBaseline"]["authorized"])
            self.assertEqual(
                [(entry["name"], entry["differenceFields"]) for entry in
                 plan["installedBaseline"]["artifactDrift"]],
                [("ordivon-runtime-pressure-control", ["missing_or_nonregular"])],
            )
            self.assertIn(
                "installed release artifacts do not match the latest deployment receipt",
                plan["blockers"],
            )

    def test_new_deployer_rolls_back_legacy_v1_binary_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            install = root / "install"
            install.mkdir()
            write_executable(install / "runtime", "current\n")
            receipt = root / "receipt"
            previous = receipt / "previous"
            previous.mkdir(parents=True)
            write_executable(previous / "runtime", "legacy-previous\n")
            previous_digest = "sha256:" + hashlib.sha256((previous / "runtime").read_bytes()).hexdigest()
            env_file = root / "runtime.env"
            database = root / "registry.sqlite3"
            initialize_registry(database)
            systemctl = fake_systemctl(root)
            with mcp_server(["workspace.get"]) as port:
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                (receipt / "manifest.json").write_text(
                    json.dumps(
                        {
                            "schemaVersion": 1,
                            "service": "ordivon-runtime.service",
                            "binaries": ["runtime"],
                            "installDir": str(install),
                            "envFile": str(env_file),
                            "previous": [
                                {
                                    "name": "runtime",
                                    "digest": previous_digest,
                                    "bytes": (previous / "runtime").stat().st_size,
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                completed = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "rollback",
                        "--receipt",
                        str(receipt),
                        "--confirm-receipt",
                        str(receipt),
                        "--install-dir",
                        str(install),
                        "--database",
                        str(database),
                        "--env-file",
                        str(env_file),
                        "--systemctl",
                        str(systemctl),
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--wait-seconds",
                        "2",
                    ],
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                )
            self.assertEqual(json.loads(completed.stdout)["status"], "restored_previous")
            self.assertEqual((install / "runtime").read_text(), "legacy-previous\n")
            self.assertEqual((install / "runtime").stat().st_mode & 0o777, 0o755)

    def test_deploy_admission_fence_is_exclusive_and_drain_waits_for_natural_release(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "registry.sqlite3"
            initialize_registry(database, active_workspace="busy")
            fence_path = module["admission_fence_path"](database)
            self.assertEqual(fence_path, root / "admission.lock")

            release_started = threading.Event()

            def release_job() -> None:
                release_started.set()
                time.sleep(0.15)
                with closing(sqlite3.connect(database)) as connection:
                    connection.execute("UPDATE jobs SET resolution='succeeded' WHERE job_id='job-active'")
                    connection.execute("UPDATE concurrency_reservations SET state='released' WHERE attempt_id='attempt-active'")
                    connection.commit()

            release = threading.Thread(target=release_job)
            started = time.monotonic()
            release.start()
            try:
                # Keep the bounded drain clock independent of scheduler delay
                # before the fixture writer has actually entered its thread.
                self.assertTrue(release_started.wait(timeout=5.0))
                fence = module["acquire_exclusive_admission_fence"](database)
                try:
                    self.assertEqual(module["wait_for_execution_drain"](database, 5.0), [])
                    competing = fence_path.open("a+")
                    try:
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(competing.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
                    finally:
                        competing.close()
                finally:
                    fence.close()
            finally:
                # Otherwise a failed assertion can delete TemporaryDirectory
                # before the writer opens its SQLite connection.
                release.join()
            self.assertGreaterEqual(time.monotonic() - started, 0.1)

    def test_deploy_drain_timeout_reports_remaining_jobs_without_mutation(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "registry.sqlite3"
            initialize_registry(database, active_workspace="busy")
            fence = module["acquire_exclusive_admission_fence"](database)
            try:
                remaining = module["wait_for_execution_drain"](database, 0.15)
            finally:
                fence.close()
            self.assertEqual(remaining, ["job-active"])

    def test_deploy_apply_drain_timeout_never_stages_under_install_dir(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = repo / "target" / "release"
            install = root / "install"
            candidate.mkdir(parents=True)
            install.mkdir()
            write_executable(candidate / "runtime", "new-runtime\n")
            write_executable(install / "runtime", "old-runtime\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), repo)
            database = root / "registry.sqlite3"
            initialize_registry(database, active_workspace="busy")
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            systemctl = fake_systemctl(root)
            before = {
                path.name: (
                    path.stat().st_dev,
                    path.stat().st_ino,
                    path.stat().st_mode & 0o777,
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                )
                for path in install.iterdir()
            }
            command = [
                sys.executable,
                "scripts/ordivon-runtime-deploy",
                "apply",
                "--source-repo", str(repo),
                "--commit", commit,
                "--confirm-commit", commit,
                "--candidate-dir", str(candidate),
                "--candidate-manifest", str(manifest),
                "--install-dir", str(install),
                "--database", str(database),
                "--env-file", str(env_file),
                "--receipt-root", str(root / "receipts"),
                "--systemctl", str(systemctl),
                "--git", shutil.which("git") or "/usr/bin/git",
                "--lock-file", str(root / "deploy.lock"),
                "--binary", "runtime",
                "--drain-seconds", "0.30",
                "--wait-seconds", "0.20",
            ]
            process = subprocess.Popen(
                command,
                cwd=REPO,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            observed_precommit_paths: set[str] = set()
            while process.poll() is None:
                observed_precommit_paths.update(
                    path.name
                    for path in install.iterdir()
                    if path.name.endswith(".next")
                    or ".next.tmp-" in path.name
                    or path.name.endswith(".previous")
                )
                time.sleep(0.005)
            stdout, stderr = process.communicate()
            self.assertEqual(process.returncode, 1, stdout)
            self.assertIn("not_committed", stderr)
            self.assertIn("deployment drain timed out", stderr)
            self.assertEqual(
                observed_precommit_paths,
                set(),
                "drain-only apply must not perturb install_dir before the zero-job cut",
            )
            after = {
                path.name: (
                    path.stat().st_dev,
                    path.stat().st_ino,
                    path.stat().st_mode & 0o777,
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                )
                for path in install.iterdir()
            }
            self.assertEqual(after, before)
            self.assertEqual((install / "runtime").read_text(), "old-runtime\n")
            self.assertEqual(subprocess.run(
                [str(systemctl), "is-active", "ordivon-runtime.service"],
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip(), "active")

    def test_full_release_plan_rejects_runtime_policy_not_from_exact_commit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=True)
            commit = add_release_operator_sources(repo, push=True)
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo", str(repo),
                    "--commit", commit,
                    "--candidate-dir", str(candidate),
                    "--candidate-manifest", str(manifest),
                    "--cargo", str(fake_cargo_for_default_release(root)),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            value = json.loads(manifest.read_text(encoding="utf-8"))
            value["runtimePolicy"]["maxRuntimeMs"] = 7_200_000
            manifest.write_text(json.dumps(value), encoding="utf-8")
            install = root / "install"
            install.mkdir()
            for item in value["artifacts"]:
                source = candidate / item["name"]
                destination = install / item["name"]
                shutil.copy2(source, destination)
                destination.chmod(item["mode"])
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\n"
                "ORDIVON_BEARER_TOKEN=test\n"
                "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo", str(repo),
                    "--commit", commit,
                    "--candidate-dir", str(candidate),
                    "--candidate-manifest", str(manifest),
                    "--install-dir", str(install),
                    "--database", str(database),
                    "--env-file", str(env_file),
                    "--receipt-root", str(root / "receipts"),
                    "--git", shutil.which("git") or "/usr/bin/git",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            plan = json.loads(result.stdout)
            self.assertFalse(plan["eligible"])
            self.assertIn(
                "candidate Runtime policy does not match exact source Commit",
                plan["blockers"],
            )

    def test_runtime_environment_update_transitions_release_authority_in_one_cas(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_file = root / "runtime.env"
            old_source = root / "standalone-runtime"
            new_source = root / "ordivon" / "services" / "runtime"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\n"
                "ORDIVON_BEARER_TOKEN=secret-not-owned-by-release\n"
                "UNRELATED=value\n"
                f"ORDIVON_RELEASE_SOURCE_REPO={old_source}\n"
                "ORDIVON_RELEASE_REQUIRED_REF=origin/legacy\n"
                "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                encoding="utf-8",
            )
            env_file.chmod(0o600)
            previous_policy = module["runtime_policy_state"](env_file)
            previous_authority = module["release_authority_state"](env_file)
            updated = module["atomic_update_runtime_environment"](
                env_file,
                runtime_policy={
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                },
                release_authority={
                    "schemaVersion": 1,
                    "sourceRepo": str(new_source),
                    "requiredRef": "origin/main",
                },
                expected_current_runtime_policy=previous_policy,
                expected_current_release_authority=previous_authority,
            )
            self.assertEqual(updated["runtimePolicy"]["maxRuntimeMs"], 86_400_000)
            self.assertEqual(updated["releaseAuthority"]["sourceRepo"], str(new_source))
            self.assertEqual(updated["releaseAuthority"]["requiredRef"], "origin/main")
            text = env_file.read_text(encoding="utf-8")
            self.assertIn(f"ORDIVON_RELEASE_SOURCE_REPO={new_source}\n", text)
            self.assertIn("ORDIVON_RELEASE_REQUIRED_REF=origin/main\n", text)
            self.assertIn("ORDIVON_BEARER_TOKEN=secret-not-owned-by-release\n", text)
            self.assertIn("UNRELATED=value\n", text)
            self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)

            with self.assertRaisesRegex(RuntimeError, "release authority changed before commit"):
                module["atomic_update_runtime_environment"](
                    env_file,
                    release_authority={
                        "schemaVersion": 1,
                        "sourceRepo": str(new_source),
                        "requiredRef": "origin/main",
                    },
                    expected_current_release_authority=previous_authority,
                )

            restored = module["atomic_update_runtime_environment"](
                env_file,
                runtime_policy=previous_policy,
                release_authority=previous_authority,
            )
            self.assertEqual(
                restored["releaseAuthority"]["sourceRepo"],
                str(old_source),
            )
            self.assertEqual(restored["releaseAuthority"]["requiredRef"], "origin/legacy")
            self.assertIsNone(restored["runtimePolicy"]["defaultRuntimeMs"])
            self.assertEqual(restored["runtimePolicy"]["maxRuntimeMs"], 3_600_000)

    def test_runtime_policy_update_owns_global_concurrency_and_preserves_legacy_receipts(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            env_file = Path(temporary) / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\n"
                "UNRELATED=preserve\n"
                "ORDIVON_GLOBAL_MAX_CONCURRENCY=8\n"
                "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                encoding="utf-8",
            )
            previous = module["runtime_policy_state"](env_file)
            self.assertEqual(previous["globalMaxConcurrency"], 8)

            updated = module["atomic_update_runtime_policy"](
                env_file,
                {
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                    "globalMaxConcurrency": 16,
                },
                expected_current=previous,
            )
            self.assertEqual(updated["globalMaxConcurrency"], 16)
            text = env_file.read_text(encoding="utf-8")
            self.assertIn("ORDIVON_GLOBAL_MAX_CONCURRENCY=16\n", text)
            self.assertIn("UNRELATED=preserve\n", text)

            legacy_candidate = {
                "schemaVersion": 1,
                "defaultRuntimeMs": 3_600_000,
                "maxRuntimeMs": 86_400_000,
            }
            module["atomic_update_runtime_policy"](
                env_file,
                legacy_candidate,
                expected_current=legacy_candidate,
            )
            self.assertIn(
                "ORDIVON_GLOBAL_MAX_CONCURRENCY=16\n",
                env_file.read_text(encoding="utf-8"),
            )

            restored = module["atomic_update_runtime_policy"](
                env_file,
                previous,
                expected_current=updated,
            )
            self.assertEqual(restored["globalMaxConcurrency"], 8)
            restored_text = env_file.read_text(encoding="utf-8")
            self.assertIn("ORDIVON_GLOBAL_MAX_CONCURRENCY=8\n", restored_text)
            self.assertIn("UNRELATED=preserve\n", restored_text)

            absent_env = Path(temporary) / "runtime-absent.env"
            absent_env.write_text(
                "ORDIVON_MAX_RUNTIME_MS=3600000\n"
                "UNRELATED=preserve\n",
                encoding="utf-8",
            )
            legacy_previous = module["runtime_policy_state"](absent_env)
            self.assertNotIn("globalMaxConcurrency", legacy_previous)
            explicit_previous = module["runtime_policy_state"](
                absent_env,
                track_optional_absence=True,
            )
            self.assertIn("globalMaxConcurrency", explicit_previous)
            self.assertIsNone(explicit_previous["globalMaxConcurrency"])

            absent_updated = module["atomic_update_runtime_policy"](
                absent_env,
                {
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                    "globalMaxConcurrency": 16,
                },
                expected_current=explicit_previous,
            )
            self.assertEqual(absent_updated["globalMaxConcurrency"], 16)
            absent_restored = module["atomic_update_runtime_policy"](
                absent_env,
                explicit_previous,
                expected_current=absent_updated,
            )
            self.assertNotIn("globalMaxConcurrency", absent_restored)
            self.assertNotIn(
                "ORDIVON_GLOBAL_MAX_CONCURRENCY=",
                absent_env.read_text(encoding="utf-8"),
            )
            self.assertIn("UNRELATED=preserve\n", absent_env.read_text(encoding="utf-8"))

    def test_runtime_policy_transaction_preimage_matches_optional_candidate_ownership(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            env_file = Path(temporary) / "runtime.env"
            env_file.write_text(
                "ORDIVON_DEFAULT_RUNTIME_MS=3600000\n"
                "ORDIVON_MAX_RUNTIME_MS=86400000\n"
                "ORDIVON_GLOBAL_MAX_CONCURRENCY=8\n"
                "UNRELATED=preserve\n",
                encoding="utf-8",
            )
            legacy_candidate = {
                "schemaVersion": 1,
                "defaultRuntimeMs": 3_600_000,
                "maxRuntimeMs": 86_400_000,
            }
            previous = module["runtime_policy_transaction_preimage"](
                env_file,
                legacy_candidate,
            )
            self.assertNotIn("globalMaxConcurrency", previous)

            module["atomic_update_runtime_policy"](
                env_file,
                legacy_candidate,
                expected_current=previous,
            )
            self.assertIn(
                "ORDIVON_GLOBAL_MAX_CONCURRENCY=8\n",
                env_file.read_text(encoding="utf-8"),
            )

            env_file.write_text(
                env_file.read_text(encoding="utf-8").replace(
                    "ORDIVON_GLOBAL_MAX_CONCURRENCY=8",
                    "ORDIVON_GLOBAL_MAX_CONCURRENCY=12",
                ),
                encoding="utf-8",
            )
            restored = module["atomic_update_runtime_policy"](
                env_file,
                previous,
                expected_current=legacy_candidate,
            )
            self.assertEqual(restored["globalMaxConcurrency"], 12)
            self.assertIn(
                "ORDIVON_GLOBAL_MAX_CONCURRENCY=12\n",
                env_file.read_text(encoding="utf-8"),
            )
            self.assertIn("UNRELATED=preserve\n", env_file.read_text(encoding="utf-8"))

            owned_candidate = {
                **legacy_candidate,
                "globalMaxConcurrency": 16,
            }
            owned_previous = module["runtime_policy_transaction_preimage"](
                env_file,
                owned_candidate,
            )
            self.assertEqual(owned_previous["globalMaxConcurrency"], 12)

    def test_runtime_policy_update_preserves_unrelated_env_and_detects_policy_drift(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            env_file = Path(temporary) / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\n"
                "ORDIVON_BEARER_TOKEN=secret-not-owned-by-release\n"
                "UNRELATED=value\n"
                "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                encoding="utf-8",
            )
            env_file.chmod(0o600)
            previous = module["runtime_policy_state"](env_file)
            updated = module["atomic_update_runtime_policy"](
                env_file,
                {
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                },
                expected_current=previous,
            )
            self.assertEqual(updated["defaultRuntimeMs"], 3_600_000)
            self.assertEqual(updated["maxRuntimeMs"], 86_400_000)
            text = env_file.read_text(encoding="utf-8")
            self.assertIn("ORDIVON_BEARER_TOKEN=secret-not-owned-by-release\n", text)
            self.assertIn("UNRELATED=value\n", text)
            self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)
            with self.assertRaisesRegex(RuntimeError, "changed before commit"):
                module["atomic_update_runtime_policy"](
                    env_file,
                    {
                        "schemaVersion": 1,
                        "defaultRuntimeMs": 3_600_000,
                        "maxRuntimeMs": 86_400_000,
                    },
                    expected_current=previous,
                )
            restored = module["atomic_update_runtime_policy"](env_file, previous)
            self.assertIsNone(restored["defaultRuntimeMs"])
            self.assertEqual(restored["maxRuntimeMs"], 3_600_000)
            restored_text = env_file.read_text(encoding="utf-8")
            self.assertNotIn("ORDIVON_DEFAULT_RUNTIME_MS=", restored_text)
            self.assertIn("ORDIVON_BEARER_TOKEN=secret-not-owned-by-release\n", restored_text)
            self.assertIn("UNRELATED=value\n", restored_text)

    def test_full_release_drain_timeout_leaves_runtime_policy_env_byte_identical(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=True)
            commit = add_release_operator_sources(repo, push=True)
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo", str(repo),
                    "--commit", commit,
                    "--candidate-dir", str(candidate),
                    "--candidate-manifest", str(manifest),
                    "--cargo", str(fake_cargo_for_default_release(root)),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            install = root / "install"
            install.mkdir()
            release_names = (
                "ordivon-runtime",
                "ordivon-runtime-runner",
                "ordivon-runtime-doctor",
                "ordivon-runtime-inspect",
                "ordivon-runtime-repair",
                "ordivon-runtime-deploy",
                "ordivon-runtime-lifecycle",
                "ordivon-runtime-reclaim",
                "ordivon-runtime-pg-reclaim",
                "ordivon-runtime-cache",
                "ordivon-runtime-status",
                "ordivon-runtime-capacity-acceptance",
                "ordivon-runtime-pressure-control",
            )
            for name in release_names:
                write_executable(install / name, f"old-{name}\n")
            (install / "mcp_probe.py").write_text("OLD_PROBE = True\n", encoding="utf-8")
            (install / "mcp_probe.py").chmod(0o644)
            database = root / "registry.sqlite3"
            initialize_registry(database, active_workspace="busy")
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\n"
                "ORDIVON_BEARER_TOKEN=secret\n"
                "UNRELATED=preserve\n"
                "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                encoding="utf-8",
            )
            before_env = env_file.read_bytes()
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "apply",
                    "--source-repo", str(repo),
                    "--commit", commit,
                    "--confirm-commit", commit,
                    "--candidate-dir", str(candidate),
                    "--candidate-manifest", str(manifest),
                    "--install-dir", str(install),
                    "--database", str(database),
                    "--env-file", str(env_file),
                    "--receipt-root", str(root / "receipts"),
                    "--systemctl", str(fake_systemctl(root)),
                    "--git", shutil.which("git") or "/usr/bin/git",
                    "--lock-file", str(root / "deploy.lock"),
                    "--drain-seconds", "0.15",
                    "--wait-seconds", "0.20",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("not_committed", result.stderr)
            self.assertIn("deployment drain timed out", result.stderr)
            self.assertEqual(env_file.read_bytes(), before_env)
            self.assertFalse(any(path.name.endswith(".next") for path in install.iterdir()))
            self.assertEqual((install / "ordivon-runtime").read_text(), "old-ordivon-runtime\n")

    def test_full_release_readiness_failure_rolls_back_binary_and_runtime_policy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=True)
            commit = add_release_operator_sources(repo, push=True)
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo", str(repo),
                    "--commit", commit,
                    "--candidate-dir", str(candidate),
                    "--candidate-manifest", str(manifest),
                    "--cargo", str(fake_cargo_for_default_release(root)),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            install = root / "install"
            install.mkdir()
            release_names = (
                "ordivon-runtime",
                "ordivon-runtime-runner",
                "ordivon-runtime-doctor",
                "ordivon-runtime-inspect",
                "ordivon-runtime-repair",
                "ordivon-runtime-deploy",
                "ordivon-runtime-lifecycle",
                "ordivon-runtime-reclaim",
                "ordivon-runtime-pg-reclaim",
                "ordivon-runtime-cache",
                "ordivon-runtime-status",
                "ordivon-runtime-capacity-acceptance",
                "ordivon-runtime-pressure-control",
            )
            for name in release_names:
                write_executable(install / name, f"old-{name}\n")
            (install / "mcp_probe.py").write_text("OLD_PROBE = True\n", encoding="utf-8")
            (install / "mcp_probe.py").chmod(0o644)
            database = root / "registry.sqlite3"
            initialize_registry(database)
            systemctl = fake_systemctl(root)
            with mcp_server(["workspace.get"]) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\n"
                    "ORDIVON_BEARER_TOKEN=secret\n"
                    "UNRELATED=preserve\n"
                    f"ORDIVON_RELEASE_SOURCE_REPO={root / 'standalone-runtime'}\n"
                    "ORDIVON_RELEASE_REQUIRED_REF=origin/legacy\n"
                    "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                    encoding="utf-8",
                )
                result = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "apply",
                        "--source-repo", str(repo),
                        "--commit", commit,
                        "--confirm-commit", commit,
                        "--candidate-dir", str(candidate),
                        "--candidate-manifest", str(manifest),
                        "--install-dir", str(install),
                        "--database", str(database),
                        "--env-file", str(env_file),
                        "--receipt-root", str(root / "receipts"),
                        "--systemctl", str(systemctl),
                        "--git", shutil.which("git") or "/usr/bin/git",
                        "--lock-file", str(root / "deploy.lock"),
                        "--required-tool", "workspace.get",
                        "--expected-tool-count", "2",
                        "--drain-seconds", "1",
                        "--wait-seconds", "0.25",
                    ],
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                )
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("rolled_back", result.stderr)
            self.assertEqual((install / "ordivon-runtime").read_text(), "old-ordivon-runtime\n")
            self.assertEqual((install / "mcp_probe.py").read_text(), "OLD_PROBE = True\n")
            env_text = env_file.read_text(encoding="utf-8")
            self.assertNotIn("ORDIVON_DEFAULT_RUNTIME_MS=", env_text)
            self.assertNotIn("ORDIVON_GLOBAL_MAX_CONCURRENCY=", env_text)
            self.assertIn("ORDIVON_MAX_RUNTIME_MS=3600000\n", env_text)
            self.assertIn("ORDIVON_BEARER_TOKEN=secret\n", env_text)
            self.assertIn("UNRELATED=preserve\n", env_text)
            self.assertIn(
                f"ORDIVON_RELEASE_SOURCE_REPO={root / 'standalone-runtime'}\n",
                env_text,
            )
            self.assertIn("ORDIVON_RELEASE_REQUIRED_REF=origin/legacy\n", env_text)

    def test_deploy_wait_policy_has_no_legacy_five_minute_ceiling(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        self.assertEqual(module["positive_float"]("301"), 301.0)
        self.assertEqual(module["positive_float"]("3600"), 3600.0)
        for invalid in ("0", "-1", "inf", "nan"):
            with self.assertRaises(Exception):
                module["positive_float"](invalid)

    def test_reclaim_inspector_timeout_is_bounded_and_hides_authority_paths(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        inspect = module["runtime_inspection"]
        with (
            patch.dict(inspect.__globals__, {
                "runtime_inspect_binary": lambda: Path("/usr/bin/true")
            }),
            patch.object(
                subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(
                    cmd=["inspector", "--database", "/secret/registry.sqlite3"],
                    timeout=15.0,
                ),
            ) as executed,
        ):
            with self.assertRaisesRegex(
                RuntimeError, "Runtime inspection exceeded 15s wall timeout"
            ) as failure:
                inspect(Path("/secret/registry.sqlite3"), 5000, "registry")
        self.assertNotIn("/secret/", str(failure.exception))
        self.assertEqual(executed.call_args.kwargs.get("timeout"), 15.0)

    def test_reclaim_apply_rejects_boolean_registry_activity_before_any_effect(self) -> None:
        # Historical local commit 35b7e06ffd40 exposed an owner safety oracle
        # missing from remote tests. The live provider already rejects bool,
        # so preserve only the consumer test, not the historical implementation.
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        globals_ = module["apply_reclaim"].__globals__
        candidate = {
            "workspaceId": "fake",
            "classification": "closable",
            "createdUnixMs": 1,
        }

        def forbidden_receipt(_root: Path) -> Path:
            raise AssertionError("invalid registry activity reached receipt creation")

        with tempfile.TemporaryDirectory() as temp:
            args = argparse.Namespace(
                confirm_policy="RECLAIM_ELIGIBLE_WORKSPACES",
                classifications=["closable"],
                workspace_ids=["fake"],
                minimum_age_hours=0.0,
                lock_file=Path(temp) / "lock",
                receipt_root=Path(temp) / "receipts",
                database=Path(temp) / "registry.sqlite3",
                busy_timeout_ms=1000,
            )
            for raw_last_activity in (True, False):
                with self.subTest(raw_last_activity=raw_last_activity):
                    replacements = {
                        "exclusive_lock": lambda _path: nullcontext(),
                        "inspect_workspaces": lambda *_args, **_kwargs: {
                            "candidates": [candidate]
                        },
                        "registry_workspace_projection": lambda *_args, **_kwargs: {
                            "workspace": {
                                "workspaceId": "fake",
                                "activeJobIds": [],
                                "lastActivityMs": raw_last_activity,
                            }
                        },
                        "reclaim_receipt": forbidden_receipt,
                    }
                    with patch.dict(globals_, replacements):
                        with self.assertRaisesRegex(RuntimeError, "invalid lastActivityMs"):
                            module["apply_reclaim"](args)
                    self.assertFalse((Path(temp) / "receipts").exists())

    def test_reclaim_inspection_rejects_duplicate_workspace_registry_identity(self) -> None:
        # A list->map projection must be injective: a later empty activeJobIds
        # cannot overwrite an earlier held Job and make deletion appear safe.
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        globals_ = module["inspect_workspaces"].__globals__
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            args = argparse.Namespace(
                workspace_root=root / "workspaces",
                runtime_store_root=root,
                database=root / "registry.sqlite3",
                busy_timeout_ms=1000,
                measure_bytes=False,
            )
            for first, second in (
                (["job-held"], []),
                ([], ["job-held"]),
            ):
                with self.subTest(first=first, second=second):
                    with patch.dict(globals_, {
                        "registry_projection": lambda *_a, **_k: {
                            "migrationVersion": 1,
                            "activeWorkspaces": [
                                {"workspaceId": "sensitive", "activeJobIds": first},
                                {"workspaceId": "sensitive", "activeJobIds": second},
                            ],
                        }
                    }):
                        with self.assertRaisesRegex(RuntimeError, "duplicate.*workspace"):
                            module["inspect_workspaces"](args)

    def test_reclaim_boolean_creation_time_cannot_authorize_workspace_close(self) -> None:
        # Python bool subclasses int, but true is not a timestamp. A malformed
        # record must never turn unknown age into permission for destructive close.
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        globals_ = module["apply_reclaim"].__globals__
        for creation in (True, False, -1, "-1", 1.0, None):
            with self.subTest(creation=creation), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                args = argparse.Namespace(
                    confirm_policy="RECLAIM_ELIGIBLE_WORKSPACES",
                    classifications=["closable"],
                    workspace_ids=["unproven"],
                    minimum_age_hours=24.0,
                    lock_file=root / "lock",
                    receipt_root=root / "receipts",
                    runtime_store_root=root,
                    database=root / "registry.sqlite3",
                    busy_timeout_ms=1000,
                    env_file=root / "runtime.env",
                    workspace_root=root / "workspaces",
                )
                calls = []
                candidate = {
                    "workspaceId": "unproven",
                    "classification": "closable",
                    "createdUnixMs": creation,
                    "workspaceHeadRevision": "a" * 40,
                }
                with patch.dict(globals_, {
                    "exclusive_lock": lambda _path: nullcontext(),
                    "inspect_workspaces": lambda *_a, **_k: {"candidates": [candidate], "summary": {}},
                    "registry_workspace_projection": lambda *_a, **_k: {
                        "workspace": {
                            "workspaceId": "unproven",
                            "activeJobIds": [],
                            "lastActivityMs": None,
                        },
                    },
                    "close_workspace": lambda *_a, **_k: calls.append("CLOSED") or {
                        "closureDisposition": "removed"
                    },
                    "reclaim_receipt": lambda _path: root / "receipts" / "current",
                }):
                    module["apply_reclaim"](args)
                assert calls == [], "boolean creation time wrongly admitted destructive close"
                plan = json.loads((root / "receipts" / "current" / "plan.json").read_text())
                assert plan["candidates"][0]["eligible"] is False
                assert plan["candidates"][0]["reason"] == "creation_time_unknown"

    def test_reclaim_registry_migration_version_rejects_boolean_alias(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        globals_ = module["registry_projection"].__globals__
        with patch.dict(globals_, {
            "runtime_inspection": lambda *_a, **_k: {
                "migrationVersion": True, "activeWorkspaces": []
            }
        }):
            with self.assertRaisesRegex(RuntimeError, "migrationVersion"):
                module["registry_projection"](Path("/not-accessed.db"), 1000)

    def test_reclaim_numeric_bounds_follow_sqlite_and_finite_policy_values(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        self.assertEqual(module["positive_timeout"]("60001"), 60_001)
        self.assertEqual(module["positive_timeout"]("2147483647"), 2_147_483_647)
        with self.assertRaises(Exception):
            module["positive_timeout"]("2147483648")
        self.assertEqual(module["nonnegative_float"]("87601"), 87_601.0)
        with self.assertRaises(Exception):
            module["nonnegative_float"]("nan")

    def test_reclaim_skips_terminal_tombstones_without_dropping_stale_or_unknown(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            records = root / "workspace-records"
            workspaces = root / "workspaces"
            records.mkdir()
            workspaces.mkdir()
            for name, state in (
                ("closed-gone", "closed"),
                ("closed-residual", "closed"),
                ("stale-open", "open"),
            ):
                (records / f"{name}.json").write_text(
                    json.dumps({
                        "schemaVersion": 1,
                        "workspaceId": name,
                        "state": state,
                    }),
                    encoding="utf-8",
                )
            (workspaces / "closed-residual").mkdir()
            (records / "closed-dangling.json").write_text(
                json.dumps({"schemaVersion": 1, "workspaceId": "closed-dangling", "state": "closed"}),
                encoding="utf-8",
            )
            (workspaces / "closed-dangling").symlink_to(root / "missing-workspace-carrier")
            (records / "broken.json").write_text("{not JSON", encoding="utf-8")
            (records / "symlink.json").symlink_to(records / "closed-gone.json")
            globals_ = module["inspect_workspaces"].__globals__
            original_registry = globals_["registry_projection"]
            original_sha = globals_["sha256_file"]
            sha_calls = []
            def tracked_sha(path):
                sha_calls.append(path.stem)
                return original_sha(path)
            globals_["registry_projection"] = lambda _db, _timeout: {
                "migrationVersion": 6, "activeWorkspaces": []
            }
            globals_["sha256_file"] = tracked_sha
            try:
                results = module["inspect_workspaces"](
                    argparse.Namespace(
                        database=root / "unused.sqlite3",
                        busy_timeout_ms=1000,
                        runtime_store_root=root,
                        workspace_root=None,
                        measure_bytes=False,
                    ),
                )
            finally:
                globals_["registry_projection"] = original_registry
                globals_["sha256_file"] = original_sha
            by_id = {c["workspaceId"]: c["classification"] for c in results["candidates"]}
            self.assertNotIn("closed-gone", by_id)
            self.assertNotIn("closed-gone", sha_calls)
            self.assertEqual(by_id["closed-residual"], "unknown")
            self.assertEqual(by_id["closed-dangling"], "unknown")
            self.assertEqual(by_id["stale-open"], "stale_record")
            self.assertEqual(by_id["broken"], "unknown")
            self.assertEqual(by_id["symlink"], "unknown")

    def test_reclaim_inspect_cli_accepts_bounded_workspace_selection(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        previous = sys.argv
        sys.argv = [
            "ordivon-runtime-reclaim",
            "inspect",
            "--database",
            "/tmp/registry.sqlite3",
            "--runtime-store-root",
            "/tmp/runtime",
            "--workspace-id",
            "ws-alpha",
            "--workspace-id",
            "ws-beta",
        ]
        try:
            args = module["parse_args"]()
        finally:
            sys.argv = previous
        self.assertEqual(args.command, "inspect")
        self.assertEqual(args.workspace_ids, ["ws-alpha", "ws-beta"])

    def test_reclaim_requested_selection_does_not_scan_unrelated_workspaces(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            selected = "selected-stale"
            (records / f"{selected}.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": selected,
                        "sourceRepo": "/source",
                        "sourceRevision": "a" * 40,
                        "workspacePath": str(workspaces / selected),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            unrelated = workspaces / "unrelated-orphan"
            unrelated.mkdir()
            (unrelated / "payload.txt").write_text("unrelated\n", encoding="utf-8")
            args = type(
                "Args",
                (),
                {
                    "database": database,
                    "busy_timeout_ms": 5_000,
                    "runtime_store_root": runtime,
                    "workspace_root": None,
                    "measure_bytes": False,
                },
            )()
            previous = os.environ.get("ORDIVON_RUNTIME_INSPECT")
            os.environ["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            try:
                report = module["inspect_workspaces"](
                    args,
                    selected_workspace_ids={selected},
                )
            finally:
                if previous is None:
                    os.environ.pop("ORDIVON_RUNTIME_INSPECT", None)
                else:
                    os.environ["ORDIVON_RUNTIME_INSPECT"] = previous
            self.assertEqual(report["selection"], "requested")
            self.assertEqual(report["summary"]["counts"], {"stale_record": 1})
            self.assertEqual(
                [item["workspaceId"] for item in report["candidates"]],
                [selected],
            )

    def test_reclaim_inspect_reports_orphan_directory_without_record(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            workspace = runtime / "workspaces/orphan"
            workspace.mkdir(parents=True)
            (workspace / "payload.txt").write_text("orphan\n", encoding="utf-8")
            database = root / "registry.sqlite3"
            initialize_registry(database)
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                    "--measure-bytes",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(result.stdout)
            self.assertEqual(report["summary"]["counts"], {"orphan_directory": 1})
            self.assertEqual(len(report["candidates"]), 1)
            orphan = report["candidates"][0]
            self.assertEqual(orphan["workspaceId"], "orphan")
            self.assertEqual(orphan["classification"], "orphan_directory")
            self.assertEqual(orphan["detail"], "physical Workspace has no identity record")
            self.assertGreater(orphan["estimatedBytes"], 0)

    def test_deploy_prepare_binds_binaries_to_exact_clean_commit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=False)
            candidate = root / "target/release"
            manifest = root / "candidate-manifest.json"
            cargo = root / "cargo"
            write_executable(
                root / "rustc",
                "#!/bin/sh\n"
                "printf 'rustc 1.95.0 (test)\nbinary: rustc\nhost: x86_64-unknown-linux-gnu\n'\n",
            )
            write_executable(
                cargo,
                "#!/bin/sh\n"
                'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\nrelease: 1.95.0\n"; exit 0; fi\n'
                + cargo_fixture_target_setup(root)
                + "printf '%s\\n' \"$RUSTC\" > \"$fixture_root/RUSTC_USED\"\n"
                "printf '%s\\n' \"${PATH%%:*}\" > \"$fixture_root/PATH_HEAD\"\n"
                "printf 'built-from-commit\\n' > \"$target/release/runtime\"\n"
                'mkdir -p "$target/release/deps"\n'
                'printf intermediate > "$target/release/deps/libunused.rlib"\n'
                'chmod 755 "$target/release/runtime"\n',
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(result.stdout)
            self.assertEqual(report["commit"], commit)
            self.assertEqual(report["binaries"][0]["name"], "runtime")
            self.assertEqual(report["toolchain"]["host"], "x86_64-unknown-linux-gnu")
            self.assertEqual((root / "RUSTC_USED").read_text().strip(), str(root / "rustc"))
            self.assertEqual((root / "PATH_HEAD").read_text().strip(), str(root))
            self.assertEqual({path.name for path in candidate.iterdir()}, {"runtime"})
            self.assertEqual({path.name for path in candidate.parent.iterdir()}, {"release"})
            stored = json.loads(manifest.read_text())
            self.assertEqual(stored["commit"], commit)
            self.assertEqual(stored["toolchain"]["cargo"]["version"], "cargo 1.95.0 (test)")

    def test_deploy_prepare_preserves_rustup_proxy_invocation_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=False)
            candidate = root / "target/release"
            manifest = root / "candidate-manifest.json"
            proxy = root / "rustup"
            write_executable(
                proxy,
                "#!/bin/sh\n"
                "tool=${0##*/}\n"
                'if [ "$tool" = rustc ]; then printf "rustc 1.95.0 (test)\\nbinary: rustc\\nhost: x86_64-unknown-linux-gnu\\n"; exit 0; fi\n'
                'if [ "$tool" = cargo ] && [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\\nrelease: 1.95.0\\n"; exit 0; fi\n'
                'if [ "$tool" != cargo ]; then exit 2; fi\n'
                + cargo_fixture_target_setup(root)
                + 'printf "%s\\n" "$RUSTC" > "$fixture_root/RUSTC_USED"\n'
                'printf "%s\\n" "$RUSTDOC" > "$fixture_root/RUSTDOC_USED"\n'
                'printf "built-from-proxy\\n" > "$target/release/runtime"\n'
                'chmod 755 "$target/release/runtime"\n',
            )
            cargo = root / "cargo"
            rustc = root / "rustc"
            rustdoc = root / "rustdoc"
            cargo.symlink_to(proxy)
            rustc.symlink_to(proxy)
            rustdoc.symlink_to(proxy)
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(result.stdout)
            self.assertEqual(report["toolchain"]["cargo"]["path"], str(cargo))
            self.assertEqual(report["toolchain"]["rustc"]["path"], str(rustc))
            self.assertEqual(report["toolchain"]["cargo"]["resolvedPath"], str(proxy.resolve()))
            self.assertEqual(report["toolchain"]["rustc"]["resolvedPath"], str(proxy.resolve()))
            self.assertEqual((root / "RUSTC_USED").read_text().strip(), str(rustc))
            self.assertEqual((root / "RUSTDOC_USED").read_text().strip(), str(rustdoc))

    def test_prepare_ignores_hidden_mutable_checkout_drift_and_builds_exact_commit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            (repo / ".gitignore").write_text("target/\n", encoding="utf-8")
            (repo / "SOURCE.txt").write_text("committed\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "baseline"], check=True)
            commit = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "HEAD"],
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip()
            subprocess.run(
                ["git", "-C", str(repo), "update-index", "--assume-unchanged", "SOURCE.txt"],
                check=True,
            )
            (repo / "SOURCE.txt").write_text("hidden-drift\n", encoding="utf-8")
            self.assertEqual(
                subprocess.run(
                    ["git", "-C", str(repo), "status", "--porcelain"],
                    check=True,
                    text=True,
                    capture_output=True,
                ).stdout,
                "",
            )
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            cargo = root / "cargo"
            write_executable(
                root / "rustc",
                "#!/bin/sh\nprintf 'rustc 1.95.0 (test)\\nbinary: rustc\\nhost: x86_64-unknown-linux-gnu\\n'\n",
            )
            write_executable(
                cargo,
                "#!/bin/sh\n"
                'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\\nrelease: 1.95.0\\n"; exit 0; fi\n'
                + cargo_fixture_target_setup(root)
                + 'cat SOURCE.txt > "$target/release/runtime"\n'
                'chmod 755 "$target/release/runtime"\n',
            )
            completed = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(completed.stdout)
            self.assertEqual(report["sourceMaterialization"], "detached_git_checkout")
            self.assertEqual((candidate / "runtime").read_text(), "committed\n")
            self.assertEqual(report["commit"], commit)

    def test_deploy_prepare_rejects_build_that_changes_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=False)
            candidate = root / "target/release"
            manifest = root / "candidate-manifest.json"
            candidate.mkdir(parents=True)
            write_executable(candidate / "runtime", "previous-candidate\n")
            cargo = root / "cargo"
            write_executable(
                root / "rustc",
                "#!/bin/sh\n"
                "printf 'rustc 1.95.0 (test)\nbinary: rustc\nhost: x86_64-unknown-linux-gnu\n'\n",
            )
            write_executable(
                cargo,
                "#!/bin/sh\n"
                'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\nrelease: 1.95.0\n"; exit 0; fi\n'
                + cargo_fixture_target_setup(root)
                + "printf 'built\n' > \"$target/release/runtime\"\n"
                'chmod 755 "$target/release/runtime"\n'
                "printf 'changed\n' > README.md\n",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("build changed the detached release source", result.stderr)
            self.assertFalse(manifest.exists())
            self.assertEqual((candidate / "runtime").read_text(), "previous-candidate\n")
            self.assertEqual({path.name for path in candidate.parent.iterdir()}, {"release"})

    def test_reclaim_missing_workspace_with_active_job_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            records.mkdir(parents=True)
            database = root / "registry.sqlite3"
            initialize_registry(database, active_workspace="stale-active")
            (records / "stale-active.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "stale-active",
                        "sourceRepo": "/source",
                        "sourceRevision": "a" * 40,
                        "workspacePath": str(runtime / "workspaces/stale-active"),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(result.stdout)
            self.assertEqual(report["candidates"][0]["classification"], "blocked_active")
            self.assertEqual(report["candidates"][0]["activeJobIds"], ["job-active"])

    def test_reclaim_clean_unique_commit_is_blocked_until_canonical_integration(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            baseline = initialize_git_repository(source, remote=False)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            workspace = workspaces / "unique"
            subprocess.run(
                ["git", "-C", str(source), "worktree", "add", "--detach", "-q", str(workspace), baseline],
                check=True,
            )
            subprocess.run(["git", "-C", str(workspace), "config", "user.name", "Test"], check=True)
            subprocess.run(
                ["git", "-C", str(workspace), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            (workspace / "UNIQUE.md").write_text("not integrated\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(workspace), "add", "UNIQUE.md"], check=True)
            subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "unique branch change"], check=True)
            database = root / "registry.sqlite3"
            initialize_registry(database)
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            (records / "unique.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "unique",
                        "sourceRepo": str(source),
                        "sourceRevision": baseline,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
                env=environment,
            )
            item = json.loads(result.stdout)["candidates"][0]
            self.assertEqual(item["classification"], "blocked_unintegrated")
            self.assertEqual(item["closureReason"], "UNINTEGRATED_GIT_COMMITS")
            self.assertEqual(
                item["workspaceHeadRevision"],
                subprocess.run(
                    ["git", "-C", str(workspace), "rev-parse", "HEAD"],
                    check=True,
                    text=True,
                    capture_output=True,
                ).stdout.strip(),
            )
            self.assertEqual(item["canonicalHeadRevision"], baseline)

    def test_reclaim_patch_equivalent_branch_is_semantically_closable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            baseline = initialize_git_repository(source, remote=False)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            workspace = workspaces / "equivalent"
            subprocess.run(
                ["git", "-C", str(source), "worktree", "add", "--detach", "-q", str(workspace), baseline],
                check=True,
            )
            for repo in (source, workspace):
                subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
                subprocess.run(
                    ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                    check=True,
                )
            (workspace / "README.md").write_text("equivalent change\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(workspace), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "workspace form"], check=True)
            (source / "README.md").write_text("equivalent change\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "canonical form"], check=True)
            canonical = subprocess.run(
                ["git", "-C", str(source), "rev-parse", "HEAD"],
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            (records / "equivalent.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "equivalent",
                        "sourceRepo": str(source),
                        "sourceRevision": baseline,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
                env=environment,
            )
            item = json.loads(result.stdout)["candidates"][0]
            self.assertEqual(item["classification"], "closable")
            self.assertEqual(item["closureReason"], "PATCH_EQUIVALENT_IN_CANONICAL")
            self.assertEqual(item["canonicalHeadRevision"], canonical)
            self.assertGreaterEqual(item["equivalentCommitCount"], 1)

    def test_reclaim_patch_equivalence_preserves_whitespace_semantics(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            baseline = initialize_git_repository(source, remote=False)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            workspace = workspaces / "whitespace"
            subprocess.run(
                ["git", "-C", str(source), "worktree", "add", "--detach", "-q", str(workspace), baseline],
                check=True,
            )
            for repo in (source, workspace):
                subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
                subprocess.run(
                    ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                    check=True,
                )
            (workspace / "README.md").write_text("alpha beta\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(workspace), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "workspace whitespace"], check=True)
            workspace_head = subprocess.run(
                ["git", "-C", str(workspace), "rev-parse", "HEAD"],
                check=True, text=True, capture_output=True,
            ).stdout.strip()
            (source / "README.md").write_text("alphabeta\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "canonical whitespace"], check=True)
            canonical = subprocess.run(
                ["git", "-C", str(source), "rev-parse", "HEAD"],
                check=True, text=True, capture_output=True,
            ).stdout.strip()

            # Git's ordinary patch-id equivalence intentionally ignores whitespace.
            cherry = subprocess.run(
                ["git", "-C", str(workspace), "cherry", canonical, workspace_head],
                check=True, text=True, capture_output=True,
            ).stdout.strip()
            self.assertTrue(cherry.startswith("- "), cherry)

            database = root / "registry.sqlite3"
            initialize_registry(database)
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            (records / "whitespace.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "whitespace",
                        "sourceRepo": str(source),
                        "sourceRevision": baseline,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
                env=environment,
            )
            item = json.loads(result.stdout)["candidates"][0]
            self.assertEqual(item["classification"], "blocked_unintegrated")
            self.assertEqual(item["closureReason"], "UNINTEGRATED_GIT_COMMITS")
            self.assertEqual(item["uniqueCommitCount"], 1)

    def test_reclaim_prefers_published_origin_main_over_local_head_drift(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            baseline = initialize_git_repository(source, remote=True)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            workspace = workspaces / "published-equivalent"
            subprocess.run(
                ["git", "-C", str(source), "worktree", "add", "--detach", "-q", str(workspace), baseline],
                check=True,
            )
            subprocess.run(["git", "-C", str(workspace), "config", "user.name", "Test"], check=True)
            subprocess.run(
                ["git", "-C", str(workspace), "config", "user.email", "test@example.invalid"],
                check=True,
            )

            (source / "README.md").write_text("published equivalent\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "canonical published form"], check=True)
            subprocess.run(["git", "-C", str(source), "push", "-q", "origin", "main"], check=True)
            canonical = subprocess.run(
                ["git", "-C", str(source), "rev-parse", "refs/remotes/origin/main"],
                check=True, text=True, capture_output=True,
            ).stdout.strip()

            (workspace / "README.md").write_text("published equivalent\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(workspace), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "workspace equivalent form"], check=True)

            subprocess.run(["git", "-C", str(source), "checkout", "--detach", "-q", baseline], check=True)
            (source / "LOCAL_ONLY.md").write_text("unpublished local drift\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "LOCAL_ONLY.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "unpublished local drift"], check=True)
            local_head = subprocess.run(
                ["git", "-C", str(source), "rev-parse", "HEAD"],
                check=True, text=True, capture_output=True,
            ).stdout.strip()
            self.assertNotEqual(local_head, canonical)

            database = root / "registry.sqlite3"
            initialize_registry(database)
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            (records / "published-equivalent.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "published-equivalent",
                        "sourceRepo": str(source),
                        "sourceRevision": baseline,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
                env=environment,
            )
            item = json.loads(result.stdout)["candidates"][0]
            self.assertEqual(item["classification"], "closable")
            self.assertEqual(item["closureReason"], "PATCH_EQUIVALENT_IN_CANONICAL")
            self.assertEqual(item["canonicalHeadRevision"], canonical)
            self.assertEqual(item["canonicalRef"], "origin/main")

    def test_reclaim_does_not_collapse_unique_merge_topology(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            baseline = initialize_git_repository(source, remote=False)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            workspace = workspaces / "merge-topology"
            subprocess.run(
                ["git", "-C", str(source), "worktree", "add", "--detach", "-q", str(workspace), baseline],
                check=True,
            )
            for repo in (source, workspace):
                subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
                subprocess.run(
                    ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                    check=True,
                )

            subprocess.run(["git", "-C", str(workspace), "checkout", "-qb", "workspace-main", baseline], check=True)
            (workspace / "A.md").write_text("A\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(workspace), "add", "A.md"], check=True)
            subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "workspace A"], check=True)
            subprocess.run(["git", "-C", str(workspace), "checkout", "-qb", "workspace-side", baseline], check=True)
            (workspace / "B.md").write_text("B\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(workspace), "add", "B.md"], check=True)
            subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "workspace B"], check=True)
            subprocess.run(["git", "-C", str(workspace), "checkout", "-q", "workspace-main"], check=True)
            subprocess.run(
                ["git", "-C", str(workspace), "merge", "--no-ff", "-qm", "workspace merge", "workspace-side"],
                check=True,
            )
            workspace_head = subprocess.run(
                ["git", "-C", str(workspace), "rev-parse", "HEAD"],
                check=True, text=True, capture_output=True,
            ).stdout.strip()

            (source / "A.md").write_text("A\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "A.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "canonical A"], check=True)
            (source / "B.md").write_text("B\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "B.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "canonical B"], check=True)
            canonical = subprocess.run(
                ["git", "-C", str(source), "rev-parse", "HEAD"],
                check=True, text=True, capture_output=True,
            ).stdout.strip()

            # Ordinary git cherry sees the non-merge patches as copied upstream.
            cherry_lines = subprocess.run(
                ["git", "-C", str(workspace), "cherry", canonical, workspace_head],
                check=True, text=True, capture_output=True,
            ).stdout.splitlines()
            self.assertTrue(cherry_lines)
            self.assertFalse([line for line in cherry_lines if line.startswith("+ ")], cherry_lines)

            database = root / "registry.sqlite3"
            initialize_registry(database)
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            (records / "merge-topology.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "merge-topology",
                        "sourceRepo": str(source),
                        "sourceRevision": baseline,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
                env=environment,
            )
            item = json.loads(result.stdout)["candidates"][0]
            self.assertEqual(item["classification"], "blocked_unintegrated")
            self.assertEqual(item["closureReason"], "UNINTEGRATED_MERGE_TOPOLOGY")
            self.assertEqual(item["uniqueMergeCommitCount"], 1)

    def test_reclaim_ancestor_head_is_semantically_closable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            baseline = initialize_git_repository(source, remote=False)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            workspace = workspaces / "ancestor"
            subprocess.run(
                ["git", "-C", str(source), "worktree", "add", "--detach", "-q", str(workspace), baseline],
                check=True,
            )
            (source / "CANONICAL.md").write_text("later\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "CANONICAL.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "advance canonical"], check=True)
            database = root / "registry.sqlite3"
            initialize_registry(database)
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            (records / "ancestor.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "ancestor",
                        "sourceRepo": str(source),
                        "sourceRevision": baseline,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
                env=environment,
            )
            item = json.loads(result.stdout)["candidates"][0]
            self.assertEqual(item["classification"], "closable")
            self.assertEqual(item["closureReason"], "HEAD_REACHABLE_FROM_CANONICAL")
            self.assertEqual(item["workspaceHeadRevision"], baseline)

    def test_reclaim_close_binds_current_source_digest_to_planned_head(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_file = root / "runtime.env"
            observed: list[dict[str, object]] = []
            planned_head = "a" * 40
            digest = "sha256:" + "b" * 64
            with mcp_server(
                ["workspace.get", "workspace.close"],
                close_arguments_callback=lambda arguments: observed.append(dict(arguments)),
                workspace_get_result={
                    "workspaceId": "closable",
                    "currentHeadRevision": planned_head,
                    "sourceStateDigest": digest,
                    "dirty": False,
                },
                modern=False,
            ) as port:
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                scripts_path = str(REPO / "scripts")
                sys.path.insert(0, scripts_path)
                try:
                    module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
                finally:
                    sys.path.remove(scripts_path)
                result = module["close_workspace"](
                    env_file,
                    "closable",
                    expected_head_revision=planned_head,
                )
            self.assertTrue(result["removed"])
            self.assertEqual(
                observed,
                [
                    {
                        "schemaVersion": 1,
                        "workspaceId": "closable",
                        "force": False,
                        "expectedSourceStateDigest": digest,
                    }
                ],
            )

    def test_reclaim_closed_tombstone_is_convergence_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            records = root / "workspace-records"
            records.mkdir()
            digest = "sha256:" + "f" * 64
            (records / "closed.json").write_text(
                json.dumps({"schemaVersion": 1, "state": "closed", "sourceStateDigest": digest}),
                encoding="utf-8",
            )
            scripts_path = str(REPO / "scripts")
            sys.path.insert(0, scripts_path)
            try:
                module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
            finally:
                sys.path.remove(scripts_path)
            tombstone = module["closed_workspace_tombstone"](root, "closed")
            self.assertIsNotNone(tombstone)
            self.assertEqual(tombstone["sourceStateDigest"], digest)
            self.assertIsNone(
                module["closed_workspace_tombstone"](
                    root,
                    "closed",
                    expected_source_state_digest="sha256:" + "0" * 64,
                )
            )
            self.assertEqual(
                module["closed_workspace_tombstone"](
                    root,
                    "closed",
                    expected_source_state_digest=digest,
                )["sourceStateDigest"],
                digest,
            )
            self.assertIsNone(module["closed_workspace_tombstone"](root, "missing"))

    def test_reclaim_close_reconciles_timeout_by_exact_tombstone_replay(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:8897\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            scripts_path = str(REPO / "scripts")
            sys.path.insert(0, scripts_path)
            try:
                module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
            finally:
                sys.path.remove(scripts_path)

            planned_head = "a" * 40
            digest = "sha256:" + "b" * 64
            calls = []

            class InitialClient:
                def call_tool(self, name, arguments):
                    calls.append(("initial", name, dict(arguments)))
                    if name == "workspace.get":
                        return {
                            "workspaceId": "closable",
                            "currentHeadRevision": planned_head,
                            "sourceStateDigest": digest,
                            "dirty": False,
                        }
                    if name == "workspace.close":
                        raise TimeoutError("timed out")
                    raise AssertionError(name)

            class ReconcileClient:
                def call_tool(self, name, arguments):
                    calls.append(("reconcile", name, dict(arguments)))
                    assert name == "workspace.close"
                    return {
                        "workspaceId": "closable",
                        "removed": False,
                        "closureDisposition": "already_closed",
                        "sourceStateDigest": digest,
                    }

            clients = iter((InitialClient(), ReconcileClient()))
            module["close_workspace"].__globals__["connect_compatible"] = (
                lambda *args, **kwargs: next(clients)
            )
            result = module["close_workspace"](
                env_file,
                "closable",
                expected_head_revision=planned_head,
            )
            self.assertEqual(result["closureDisposition"], "already_closed")
            self.assertTrue(result["deliveryReconciled"])
            self.assertEqual([entry[1] for entry in calls], ["workspace.get", "workspace.close", "workspace.close"])
            self.assertEqual(calls[1][2], calls[2][2])
            self.assertEqual(calls[2][2]["expectedSourceStateDigest"], digest)

    def test_reclaim_close_rejects_head_change_before_cas_close(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_file = root / "runtime.env"
            observed: list[dict[str, object]] = []
            with mcp_server(
                ["workspace.get", "workspace.close"],
                close_arguments_callback=lambda arguments: observed.append(dict(arguments)),
                workspace_get_result={
                    "workspaceId": "closable",
                    "currentHeadRevision": "c" * 40,
                    "sourceStateDigest": "sha256:" + "d" * 64,
                    "dirty": False,
                },
                modern=False,
            ) as port:
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                scripts_path = str(REPO / "scripts")
                sys.path.insert(0, scripts_path)
                try:
                    module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
                finally:
                    sys.path.remove(scripts_path)
                with self.assertRaisesRegex(RuntimeError, "HEAD changed after reclaim planning"):
                    module["close_workspace"](
                        env_file,
                        "closable",
                        expected_head_revision="a" * 40,
                    )
            self.assertEqual(observed, [])

    def test_reclaim_symlink_record_is_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            records.mkdir(parents=True)
            (runtime / "workspaces").mkdir()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            target = root / "outside.json"
            target.write_text("{}\n", encoding="utf-8")
            (records / "linked.json").symlink_to(target)
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(result.stdout)
            self.assertEqual(report["candidates"][0]["classification"], "unknown")
            self.assertIn("regular file", report["candidates"][0]["detail"])

    def test_reclaim_apply_receipts_stale_record_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            records.mkdir(parents=True)
            (runtime / "workspaces").mkdir()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            record = records / "stale.json"
            record.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "stale",
                        "sourceRepo": "/source",
                        "sourceRevision": "b" * 40,
                        "workspacePath": str(runtime / "workspaces/stale"),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "apply",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--lock-file",
                    str(root / "reclaim.lock"),
                    "--minimum-age-hours",
                    "0",
                    "--classification",
                    "stale_record",
                    "--workspace-id",
                    "stale",
                    "--confirm-policy",
                    "RECLAIM_ELIGIBLE_WORKSPACES",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(result.stdout)
            self.assertEqual(report["status"], "completed")
            self.assertFalse(record.exists())
            receipt = Path(report["receipt"])
            self.assertTrue((receipt / "records/stale.json").is_file())
            self.assertEqual(report["actions"][0]["action"], "record_deleted")

    def test_lifecycle_close_helper_uses_force_and_exact_source_digest(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-lifecycle"))
        close_once = module["close_workspace_once"]
        globals_ = close_once.__globals__
        original_client = globals_["runtime_client"]
        observed: list[dict[str, object]] = []
        expected_digest = "sha256:" + "d" * 64

        class FakeClient:
            def call_tool(self, name, arguments):
                self_outer.assertEqual(name, "workspace.close")
                observed.append(dict(arguments))
                return {"closureDisposition": "removed", "removed": True}

        self_outer = self
        try:
            globals_["runtime_client"] = lambda *_args, **_kwargs: FakeClient()
            result = close_once(
                Path("/unused"),
                "dirty-expired",
                force=True,
                expected_source_state_digest=expected_digest,
            )
        finally:
            globals_["runtime_client"] = original_client

        self.assertEqual(result["closureDisposition"], "removed")
        self.assertEqual(len(observed), 1)
        self.assertTrue(observed[0]["force"])
        self.assertEqual(
            observed[0]["expectedSourceStateDigest"], expected_digest
        )

    def test_reclaim_apply_uses_workspace_close_for_clean_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            workspace = workspaces / "closable"
            revision = initialize_git_repository(workspace, remote=False)
            record = records / "closable.json"
            record.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "closable",
                        "sourceRepo": str(workspace),
                        "sourceRevision": revision,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )

            def close_callback(workspace_id: str) -> None:
                self.assertEqual(workspace_id, "closable")
                shutil.rmtree(workspace)
                record.write_text(
                    json.dumps(
                        {
                            "schemaVersion": 1,
                            "workspaceId": workspace_id,
                            "state": "closed",
                        }
                    ),
                    encoding="utf-8",
                )

            source_digest = "sha256:" + "e" * 64
            with mcp_server(
                ["workspace.get", "workspace.close"],
                close_callback,
                workspace_get_result={
                    "workspaceId": "closable",
                    "currentHeadRevision": revision,
                    "sourceStateDigest": source_digest,
                    "dirty": False,
                },
                modern=False,
            ) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                environment = dict(os.environ)
                environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
                result = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-reclaim",
                        "apply",
                        "--database",
                        str(database),
                        "--runtime-store-root",
                        str(runtime),
                        "--env-file",
                        str(env_file),
                        "--receipt-root",
                        str(root / "receipts"),
                        "--lock-file",
                        str(root / "reclaim.lock"),
                        "--minimum-age-hours",
                        "0",
                        "--classification",
                        "closable",
                        "--workspace-id",
                        "closable",
                        "--confirm-policy",
                        "RECLAIM_ELIGIBLE_WORKSPACES",
                    ],
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                    env=environment,
                )
            report = json.loads(result.stdout)
            self.assertEqual(report["actions"][0]["action"], "workspace_closed")
            self.assertFalse(workspace.exists())

    def test_reclaim_apply_uses_recent_registry_activity_for_minimum_age(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            database = root / "registry.sqlite3"
            initialize_registry(database)

            workspace = workspaces / "recent-clean"
            revision = initialize_git_repository(workspace, remote=False)
            now_ms = int(time.time() * 1000)
            created_ms = now_ms - 30 * 60 * 60 * 1000
            recent_activity_ms = now_ms - 2 * 60 * 60 * 1000
            record = records / "recent-clean.json"
            record.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "recent-clean",
                        "sourceRepo": str(workspace),
                        "sourceRevision": revision,
                        "workspacePath": str(workspace),
                        "createdUnixMs": created_ms,
                    }
                ),
                encoding="utf-8",
            )

            inspect = root / "ordivon-runtime-inspect-recent"
            write_executable(
                inspect,
                f"""#!/usr/bin/env python3
import json
import sys

command = sys.argv[1]
if command == "registry":
    print(json.dumps({{"migrationVersion": 1, "activeWorkspaces": []}}))
elif command == "registry-workspace":
    workspace_id = sys.argv[sys.argv.index("--workspace-id") + 1]
    print(json.dumps({{"workspace": {{
        "workspaceId": workspace_id,
        "activeJobIds": [],
        "lastActivityMs": {recent_activity_ms}
    }}}}))
else:
    raise SystemExit(2)
""",
            )

            closed: list[str] = []

            def close_callback(workspace_id: str) -> None:
                closed.append(workspace_id)
                shutil.rmtree(workspace)
                record.write_text(
                    json.dumps(
                        {
                            "schemaVersion": 1,
                            "workspaceId": workspace_id,
                            "state": "closed",
                        }
                    ),
                    encoding="utf-8",
                )

            source_digest = "sha256:" + "f" * 64
            with mcp_server(
                ["workspace.get", "workspace.close"],
                close_callback,
                workspace_get_result={
                    "workspaceId": "recent-clean",
                    "currentHeadRevision": revision,
                    "sourceStateDigest": source_digest,
                    "dirty": False,
                },
                modern=False,
            ) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                environment = dict(os.environ)
                environment["ORDIVON_RUNTIME_INSPECT"] = str(inspect)
                result = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-reclaim",
                        "apply",
                        "--database",
                        str(database),
                        "--runtime-store-root",
                        str(runtime),
                        "--env-file",
                        str(env_file),
                        "--receipt-root",
                        str(root / "receipts"),
                        "--lock-file",
                        str(root / "reclaim.lock"),
                        "--minimum-age-hours",
                        "24",
                        "--classification",
                        "closable",
                        "--workspace-id",
                        "recent-clean",
                        "--confirm-policy",
                        "RECLAIM_ELIGIBLE_WORKSPACES",
                    ],
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                    env=environment,
                )

            report = json.loads(result.stdout)
            self.assertEqual(closed, [])
            self.assertEqual(report["actions"], [])
            plan = json.loads(
                (Path(report["receipt"]) / "plan.json").read_text(encoding="utf-8")
            )
            [candidate] = plan["candidates"]
            self.assertFalse(candidate["eligible"])
            self.assertEqual(candidate["reason"], "younger_than_minimum_age")
            self.assertEqual(candidate["lastActivityUnixMs"], recent_activity_ms)
            self.assertEqual(candidate["minimumAgeBasisUnixMs"], recent_activity_ms)
            self.assertTrue(workspace.is_dir())

            write_executable(
                inspect,
                """#!/usr/bin/env python3
import json
import sys

command = sys.argv[1]
if command == "registry":
    print(json.dumps({"migrationVersion": 1, "activeWorkspaces": []}))
elif command == "registry-workspace":
    workspace_id = sys.argv[sys.argv.index("--workspace-id") + 1]
    print(json.dumps({"workspace": {
        "workspaceId": workspace_id,
        "activeJobIds": [],
        "lastActivityMs": True,
    }}))
else:
    raise SystemExit(2)
""",
            )
            with mcp_server(
                ["workspace.get", "workspace.close"],
                close_callback,
                workspace_get_result={
                    "workspaceId": "recent-clean",
                    "currentHeadRevision": revision,
                    "sourceStateDigest": source_digest,
                    "dirty": False,
                },
                modern=False,
            ) as port:
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                malformed = subprocess.run(
                    result.args,
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                    env=environment,
                )

            self.assertNotEqual(malformed.returncode, 0)
            self.assertEqual(closed, [])
            self.assertTrue(workspace.is_dir())

    def test_prepare_and_plan_treat_local_head_as_diagnostic_not_release_authority(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            (repo / "LOCAL.md").write_text("later local commit\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "LOCAL.md"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "local later commit"], check=True)
            local_head = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "HEAD"],
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip()
            self.assertNotEqual(local_head, commit)
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            cargo = root / "cargo"
            write_executable(
                root / "rustc",
                "#!/bin/sh\nprintf 'rustc 1.95.0 (test)\\nbinary: rustc\\nhost: x86_64-unknown-linux-gnu\\n'\n",
            )
            write_executable(
                cargo,
                "#!/bin/sh\n"
                'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\\nrelease: 1.95.0\\n"; exit 0; fi\n'
                + cargo_fixture_target_setup(root)
                + "printf 'candidate\n' > \"$target/release/runtime\"\n"
                'chmod 755 "$target/release/runtime"\n',
            )
            prepared = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            self.assertEqual(json.loads(prepared.stdout)["commit"], commit)
            install = root / "install"
            install.mkdir()
            write_executable(install / "runtime", "installed\n")
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            planned = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(planned.returncode, 0, planned.stderr)
            plan = json.loads(planned.stdout)
            self.assertTrue(plan["eligible"])
            self.assertEqual(plan["sourceHead"], local_head)
            self.assertFalse(plan["sourceHeadMatchesCommit"])
            self.assertEqual(plan["requiredRefCommit"], commit)

    def test_deploy_plan_treats_mutable_checkout_dirt_as_diagnostic_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = root / "candidate"
            install = root / "install"
            candidate.mkdir()
            install.mkdir()
            write_executable(candidate / "runtime", "candidate\n")
            write_executable(install / "runtime", "installed\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), repo)
            (repo / "README.md").write_text("local-uncommitted-work\n", encoding="utf-8")
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            completed = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            plan = json.loads(completed.stdout)
            self.assertTrue(plan["eligible"])
            self.assertFalse(plan["sourceClean"])
            self.assertNotIn("source repository is dirty", plan["blockers"])

    def test_deploy_plan_rejects_candidate_manifest_source_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            other_repo = root / "other-repo"
            commit = initialize_git_repository(repo, remote=True)
            initialize_git_repository(other_repo, remote=False)
            candidate = root / "candidate"
            install = root / "install"
            candidate.mkdir()
            install.mkdir()
            write_executable(candidate / "runtime", "candidate\n")
            write_executable(install / "runtime", "old\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), other_repo)
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 2)
            plan = json.loads(result.stdout)
            self.assertIn(
                "candidate manifest source repository does not match source-repo",
                plan["blockers"],
            )

    def test_deploy_plan_rejects_candidate_manifest_digest_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = root / "external-candidate"
            install = root / "install"
            candidate.mkdir()
            install.mkdir()
            write_executable(candidate / "runtime", "manifest-version\n")
            write_executable(install / "runtime", "old\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), repo)
            write_executable(candidate / "runtime", "changed-after-manifest\n")
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 2)
            plan = json.loads(result.stdout)
            self.assertFalse(plan["eligible"])
            self.assertIn(
                "candidate release artifact does not match manifest: runtime",
                plan["blockers"],
            )

    def test_rollback_rejects_stale_receipt_before_current_backup_or_restore(self) -> None:
        """A valid old backup must not be a rollback for a newer release."""
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        rollback = module["rollback_deployment"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            install = root / "install"
            install.mkdir()
            installed = install / "runtime"
            write_executable(installed, "current-release\n")
            receipt_root = root / "receipts"
            old = receipt_root / "old"
            latest = receipt_root / "latest"
            (old / "previous").mkdir(parents=True)
            latest.mkdir(parents=True)
            prior = old / "previous/runtime"
            write_executable(prior, "historical-build\n")
            prior_digest = "sha256:" + hashlib.sha256(prior.read_bytes()).hexdigest()
            previous = {
                "name": "runtime", "kind": "binary", "present": True,
                "digest": prior_digest, "mode": 0o755,
            }
            env = root / "env"
            old_manifest = {
                "schemaVersion": module["SCHEMA_VERSION"],
                "installDir": str(install),
                "envFile": str(env),
                "service": "ordivon-runtime.service",
                "artifacts": [{"name": "runtime", "kind": "binary", "mode": 0o755}],
                "previous": [previous],
            }
            (old / "manifest.json").write_text(json.dumps(old_manifest), encoding="utf-8")
            for path, ts, sha in ((old, 100, "a"), (latest, 200, "b")):
                (path / "result.json").write_text(json.dumps({
                    "status": "deployed",
                    "commit": sha * 40,
                    "finishedAtMs": ts,
                    "installed": [{
                        "name": "runtime", "kind": "binary",
                        "digest": "sha256:" + sha * 64, "mode": 0o755,
                    }],
                }), encoding="utf-8")
            args = argparse.Namespace(
                receipt=old, confirm_receipt=old, install_dir=install,
                service="ordivon-runtime.service", env_file=env,
                database=root / "registry.sqlite3", lock_file=root / "lock",
                drain_seconds=0.5, systemctl=Path("/bin/true"), wait_seconds=1.0,
            )
            restore_calls = []
            def must_not_restore(*_args, **_kw):
                restore_calls.append("UNAUTHORIZED_RESTORE")
                raise AssertionError("stale receipt reached physical rollback")
            with patch.dict(rollback.__globals__, {
                "rollback_database": lambda _args: root / "registry.sqlite3",
                "exclusive_lock": lambda _path: nullcontext(),
                "fenced_execution_drain": lambda *_args, **_kw: nullcontext(),
                "restore_previous": must_not_restore,
            }):
                with self.assertRaisesRegex(RuntimeError, "not the current release"):
                    rollback(args)
            self.assertEqual(restore_calls, [])
            self.assertFalse(list(old.glob("rollback-current-*")))
            self.assertEqual(installed.read_text(), "current-release\n")
            # An unknown-Commit rollback by a different receipt still consumes
            # the release epoch even though it cannot be a known build baseline.
            other_rollback = receipt_root / "recovery"
            other_rollback.mkdir()
            (other_rollback / "rollback-result.json").write_text(json.dumps({
                "status": "restored_previous", "commit": None, "finishedAtMs": 300,
                "installed": [{
                    "name": "runtime", "digest": "sha256:" + "c" * 64,
                    "mode": 0o755,
                }],
            }), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "not the current release"):
                module["require_current_rollback_receipt"](latest)

    def test_deploy_apply_and_explicit_rollback_are_receipted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = repo / "target" / "release"
            install = root / "install"
            candidate.mkdir(parents=True)
            install.mkdir()
            for name in ("runtime", "runner"):
                write_executable(candidate / name, f"new-{name}\n")
                write_executable(install / name, f"old-{name}\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime", "runner"), repo)
            database = root / "registry.sqlite3"
            initialize_registry(database, active_workspace="draining")
            systemctl = fake_systemctl(root)

            def release_drain_job() -> None:
                time.sleep(0.2)
                with closing(sqlite3.connect(database)) as connection:
                    connection.execute("UPDATE jobs SET resolution='succeeded' WHERE job_id='job-active'")
                    connection.execute("UPDATE concurrency_reservations SET state='released' WHERE attempt_id='attempt-active'")
                    connection.commit()

            release = threading.Thread(target=release_drain_job)
            release.start()
            with mcp_server(["workspace.get", "workspace.execPlan"]) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                command = [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "apply",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--confirm-commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--systemctl",
                    str(systemctl),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--lock-file",
                    str(root / "deploy.lock"),
                    "--binary",
                    "runtime",
                    "--binary",
                    "runner",
                    "--required-tool",
                    "workspace.get",
                    "--required-tool",
                    "workspace.execPlan",
                    "--expected-tool-count",
                    "2",
                    "--wait-seconds",
                    "2",
                    "--drain-seconds",
                    "2",
                ]
                deployed = subprocess.run(
                    command,
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                )
                release.join(timeout=2)
                self.assertFalse(release.is_alive())
                deployment = json.loads(deployed.stdout)
                self.assertEqual(deployment["status"], "deployed")
                self.assertEqual(deployment["probe"]["lifecycle"], "modern")
                self.assertEqual(deployment["probe"]["protocolVersion"], "2026-07-28")
                self.assertIn("2026-07-28", deployment["probe"]["supportedVersions"])
                self.assertEqual(
                    deployment["probe"]["toolCatalogDigest"],
                    "sha256:" + "a" * 64,
                )
                self.assertEqual(deployment["probe"]["toolCount"], 2)
                self.assertEqual(deployment["candidatePrune"]["status"], "skipped")
                self.assertEqual((install / "runtime").read_text(), "new-runtime\n")
                self.assertEqual((install / "runtime.previous").read_text(), "old-runtime\n")
                receipt = Path(deployment["receipt"])
                # Recovery from the latest receipted release remains possible
                # even if an installed operator has unreceipted byte drift.
                write_executable(install / "runtime", "manual-drift-after-release\n")
                rolled_back = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "rollback",
                        "--receipt",
                        str(receipt),
                        "--confirm-receipt",
                        str(receipt),
                        "--install-dir",
                        str(install),
                        "--database",
                        str(database),
                        "--env-file",
                        str(env_file),
                        "--systemctl",
                        str(systemctl),
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--wait-seconds",
                        "2",
                    ],
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                )
                # A completed rollback without a known previous Commit
                # still consumes its receipt; it cannot run a second time.
                replay = subprocess.run(
                    rolled_back.args, cwd=REPO, check=False, text=True,
                    capture_output=True,
                )
                self.assertEqual(replay.returncode, 1, replay.stderr)
                self.assertIn("not the current release", replay.stderr)
            rollback = json.loads(rolled_back.stdout)
            self.assertEqual(rollback["status"], "restored_previous")
            self.assertEqual((install / "runtime").read_text(), "old-runtime\n")
            self.assertTrue(Path(rollback["currentBackup"]).is_dir())
            self.assertEqual(
                (Path(rollback["currentBackup"]) / "runtime").read_text(),
                "manual-drift-after-release\n",
            )

    def test_structured_deploy_effect_has_deterministic_receipt_and_exact_replay(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = repo / "target" / "release"
            install = root / "install"
            candidate.mkdir(parents=True)
            install.mkdir()
            for name in ("runtime", "runner"):
                write_executable(candidate / name, f"new-{name}\n")
                write_executable(install / name, f"old-{name}\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime", "runner"), repo)
            manifest_digest = "sha256:" + hashlib.sha256(manifest.read_bytes()).hexdigest()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            systemctl = fake_systemctl(root)
            effect_id = "e" * 64
            request_digest = "runtime-release-v1:sha256:" + "f" * 64

            with mcp_server(["workspace.get", "workspace.execPlan"]) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\n"
                    "ORDIVON_BEARER_TOKEN=test\n"
                    "ORDIVON_RELEASE_DRAIN_TIMEOUT_MS=2500\n",
                    encoding="utf-8",
                )
                command = [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "apply",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--confirm-commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--systemctl",
                    str(systemctl),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--lock-file",
                    str(root / "deploy.lock"),
                    "--binary",
                    "runtime",
                    "--binary",
                    "runner",
                    "--required-tool",
                    "workspace.get",
                    "--required-tool",
                    "workspace.execPlan",
                    "--expected-tool-count",
                    "2",
                    "--wait-seconds",
                    "2",
                    "--drain-seconds",
                    "2",
                    "--effect-id",
                    effect_id,
                    "--effect-request-digest",
                    request_digest,
                    "--candidate-manifest-digest",
                    manifest_digest,
                ]
                first = subprocess.run(
                    command, cwd=REPO, check=True, text=True, capture_output=True
                )
                first_result = json.loads(first.stdout)
                receipt = root / "receipts" / f"effect-{effect_id}"
                self.assertEqual(Path(first_result["receipt"]), receipt)
                self.assertFalse(first_result.get("replayed", False))
                self.assertEqual(first_result["releaseEffect"]["effectId"], effect_id)
                self.assertEqual(
                    json.loads((receipt / "effect-request.json").read_text()),
                    first_result["releaseEffect"],
                )
                applied_plan = json.loads((receipt / "plan.json").read_text())
                self.assertEqual(applied_plan["drainSeconds"], 2.5)
                self.assertEqual(
                    applied_plan["drainPolicySource"],
                    "ORDIVON_RELEASE_DRAIN_TIMEOUT_MS",
                )
                self.assertEqual(len(list((root / "receipts").iterdir())), 1)

                # Exact replay returns the historical effect receipt before consulting the
                # current installed world. It must not repeat physical replacement.
                write_executable(install / "runtime", "manual-after-effect\n")
                replayed = subprocess.run(
                    command, cwd=REPO, check=True, text=True, capture_output=True
                )
                replay_result = json.loads(replayed.stdout)
                self.assertTrue(replay_result["replayed"])
                self.assertEqual(Path(replay_result["receipt"]), receipt)
                self.assertEqual((install / "runtime").read_text(), "manual-after-effect\n")
                self.assertEqual(len(list((root / "receipts").iterdir())), 1)

                conflicting = command.copy()
                digest_index = conflicting.index("--effect-request-digest") + 1
                conflicting[digest_index] = "runtime-release-v1:sha256:" + "a" * 64
                conflict = subprocess.run(
                    conflicting, cwd=REPO, check=False, text=True, capture_output=True
                )
                self.assertEqual(conflict.returncode, 1)
                self.assertIn(
                    "effect-id is already bound to a different release request",
                    conflict.stderr,
                )

    def test_candidate_retention_recovers_old_manifest_filename_without_shadowing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            current, old = "c" * 40, "a" * 40
            for revision in (current, old):
                (root / "candidates" / revision / "release").mkdir(parents=True)
            release = root / "candidates" / old / "release"
            legacy = release / "manifest.json"
            normal = release / "ordivon-deployment-manifest.json"
            record = {"schemaVersion": 2, "commit": old, "candidateDir": str(release),
                      "sourceMaterialization": "detached_git_checkout"}
            legacy.write_text(json.dumps(record))
            receipts = root / "receipts"
            receipts.mkdir()
            command = [sys.executable, "scripts/ordivon-runtime-deploy",
                       "candidate-retention-inspect", "--candidate-dir",
                       str(root / "candidates" / current / "release"), "--commit", current,
                       "--receipt-root", str(receipts)]
            def observe():
                report = json.loads(subprocess.run(command, cwd=REPO, check=True,
                                                  capture_output=True, text=True).stdout)
                self.assertEqual(report["actions"], [])
                return next(x for x in report["subjects"] if x["name"] == old)
            subject = observe()
            self.assertEqual(subject["manifestDigest"],
                             "sha256:" + __import__("hashlib").sha256(legacy.read_bytes()).hexdigest())
            self.assertEqual(subject["manifestPaths"], [str(legacy)])
            self.assertEqual(subject["disposition"], "DEFERRED")
            normal.write_bytes(legacy.read_bytes())
            self.assertEqual(set(observe()["manifestPaths"]), {str(normal), str(legacy)})
            normal.write_text(json.dumps({**record, "other": 1}))
            subject = observe()
            self.assertIsNone(subject["manifestDigest"])
            self.assertIn("EXACT_MANIFEST_IDENTITY", subject["missingEvidence"])
            normal.unlink()
            normal.symlink_to(legacy)
            self.assertIsNone(observe()["manifestDigest"])
            normal.unlink()
            legacy.write_text(json.dumps({**record, "schemaVersion": 99}))
            self.assertIsNone(observe()["manifestDigest"])
            legacy.unlink()
            normal.write_text(json.dumps({**record, "schemaVersion": 99}))
            self.assertIsNone(observe()["manifestDigest"])
            normal.write_text(json.dumps({**record, "sourceMaterialization": "mutable_checkout"}))
            self.assertIsNone(observe()["manifestDigest"])
            normal.write_text(json.dumps(record))
            self.assertEqual(observe()["manifestPaths"], [str(normal)])

    def test_candidate_retention_deep_invalid_receipt_does_not_abort_census(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            current = "c" * 40
            release = root / "candidates" / current / "release"
            release.mkdir(parents=True)
            receipt = root / "receipts" / "deep"
            receipt.mkdir(parents=True)
            (receipt / "result.json").write_text("[" * 20000 + "0" + "]" * 20000)
            result = subprocess.run([
                sys.executable, "scripts/ordivon-runtime-deploy",
                "candidate-retention-inspect", "--candidate-dir", str(release),
                "--commit", current, "--receipt-root", str(root / "receipts"),
            ], cwd=REPO, check=True, capture_output=True, text=True)
            report = json.loads(result.stdout)
            self.assertEqual(report["historyStanding"], "UNKNOWN")
            self.assertEqual(report["historyIssues"]["invalid_receipt"], 1)
            self.assertEqual(report["actions"], [])

    def test_candidate_retention_opened_record_identity_matches_observed_path(self) -> None:
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record = root / "record.json"
            replacement = root / "replacement.json"
            record.write_text('{"status":"deployed"}')
            replacement.write_text('{"status":"deployed"}')
            scripts_path = str(REPO / "scripts")
            sys.path.insert(0, scripts_path)
            try:
                namespace = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
            finally:
                sys.path.remove(scripts_path)
            native_open = os.open
            def replace_at_open(path, flags, *args, **kwargs):
                if Path(path) == record:
                    os.replace(replacement, record)
                return native_open(path, flags, *args, **kwargs)
            with patch("os.open", side_effect=replace_at_open):
                with self.assertRaisesRegex(ValueError, "record_changed_before_read"):
                    namespace["read_retention_record"](record)
            self.assertTrue(record.is_file())

    def test_candidate_retention_ambiguous_record_cannot_protect_or_bind(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            current, other = "c" * 40, "a" * 40
            for revision in (current, other):
                (root / "candidates" / revision / "release").mkdir(parents=True)
            release = root / "candidates" / other / "release"
            manifest = release / "ordivon-deployment-manifest.json"
            manifest.write_text('{"commit":"wrong","commit":"' + other
                                + '","candidateDir":' + json.dumps(str(release)) + '}')
            for name, raw in (
                ("duplicate", '{"status":"not_committed","status":"deployed","commit":"'
                 + other + '","finishedAtMs":10}'),
                ("nonfinite", '{"status":"deployed","commit":"' + other
                 + '","finishedAtMs":11,"other":NaN}'),
            ):
                receipt = root / "receipts" / name
                receipt.mkdir(parents=True)
                (receipt / "result.json").write_text(raw)
            report = json.loads(subprocess.run([
                sys.executable, "scripts/ordivon-runtime-deploy",
                "candidate-retention-inspect", "--candidate-dir",
                str(root / "candidates" / current / "release"), "--commit", current,
                "--receipt-root", str(root / "receipts"),
            ], cwd=REPO, check=True, capture_output=True, text=True).stdout)
            subject = next(x for x in report["subjects"] if x["name"] == other)
            self.assertEqual(subject["disposition"], "DEFERRED")
            self.assertIsNone(subject["manifestDigest"])
            self.assertIn("EXACT_MANIFEST_IDENTITY", subject["missingEvidence"])
            self.assertEqual(report["historyStanding"], "UNKNOWN")
            self.assertEqual(report["historyIssues"]["invalid_receipt"], 2)
            self.assertEqual(report["actions"], [])

    def test_candidate_retention_history_corruption_is_reported_not_silenced(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            current, other = "c" * 40, "a" * 40
            for revision in (current, other):
                (root / "candidates" / revision / "release").mkdir(parents=True)
            receipt = root / "receipts" / "malformed"
            receipt.mkdir(parents=True)
            (receipt / "result.json").write_text("[]")
            foreign = root / "receipts" / "foreign"
            foreign.mkdir()
            (foreign / "result.json").write_text(json.dumps({
                "state": "INSTALLED_CURRENT", "sourceCommit": other,
                "sourceOwnerTree": "f" * 40, "mainPIDPreserved": True,
            }))
            command = [sys.executable, "scripts/ordivon-runtime-deploy",
                       "candidate-retention-inspect", "--candidate-dir",
                       str(root / "candidates" / current / "release"), "--commit", current,
                       "--receipt-root", str(root / "receipts")]
            result = subprocess.run(command, cwd=REPO, check=True, capture_output=True, text=True)
            report = json.loads(result.stdout)
            self.assertEqual(report["historyStanding"], "UNKNOWN")
            self.assertEqual(report["historyIssues"]["invalid_receipt"], 1)
            self.assertEqual(report["historyIssues"]["unclassified_receipt_schema"], 1)
            self.assertEqual(report["actions"], [])
            subject = next(item for item in report["subjects"] if item["name"] == other)
            self.assertIn("COMPLETE_RETENTION_HISTORY", subject["missingEvidence"])
            self.assertTrue((root / "candidates" / other).is_dir())

    def test_candidate_retention_inspection_exposes_gaps_without_authorizing_delete(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            candidates = root / "candidates"
            current, pending, unknown = "c" * 40, "a" * 40, "b" * 40
            for revision in (current, pending, unknown):
                release = candidates / revision / "release"
                release.mkdir(parents=True)
                (release / "runtime").write_bytes(revision.encode())
            pending_release = candidates / pending / "release"
            manifest = pending_release / "ordivon-deployment-manifest.json"
            manifest.write_text(json.dumps({"schemaVersion": 2, "commit": pending,
                                           "candidateDir": str(pending_release),
                                           "sourceMaterialization": "detached_git_checkout"}))
            os.link(pending_release / "runtime", pending_release / "runtime-copy")
            (candidates / unknown / "release" / "foreign").symlink_to(root)
            (candidates / "legacy-name").mkdir()
            receipts = root / "receipts"
            receipts.mkdir()
            command = [sys.executable, "scripts/ordivon-runtime-deploy",
                       "candidate-retention-inspect", "--candidate-dir",
                       str(candidates / current / "release"), "--commit", current,
                       "--receipt-root", str(receipts), "--limit", "10"]
            result = subprocess.run(command, cwd=REPO, check=True, capture_output=True, text=True)
            report = json.loads(result.stdout)
            by_name = {item["name"]: item for item in report["subjects"]}
            self.assertEqual(report["effect"], "none")
            self.assertEqual(report["actions"], [])
            self.assertEqual(by_name[pending]["disposition"], "DEFERRED")
            self.assertEqual(by_name[pending]["manifestDigest"], "sha256:" + __import__("hashlib").sha256(manifest.read_bytes()).hexdigest())
            self.assertIn("EXACT_CONSUMER_RELEASE", by_name[pending]["missingEvidence"])
            self.assertIn("INDEPENDENT_PRESERVATION", by_name[pending]["missingEvidence"])
            self.assertEqual(by_name[pending]["duplicateInodeEntries"], 1)
            self.assertEqual(by_name[unknown]["allocationStanding"], "UNKNOWN")
            self.assertEqual(by_name["legacy-name"]["disposition"], "UNKNOWN")
            self.assertEqual(by_name[current]["disposition"], "PROTECTED")
            self.assertTrue((pending_release / "runtime").is_file())
            command[-1] = "1"
            first = json.loads(subprocess.run(command, cwd=REPO, check=True, capture_output=True, text=True).stdout)
            self.assertEqual(len(first["subjects"]), 1)
            self.assertIsNotNone(first["nextAfter"])
            second = json.loads(subprocess.run(command + ["--after", first["nextAfter"]], cwd=REPO, check=True, capture_output=True, text=True).stdout)
            self.assertNotEqual(first["subjects"][0]["name"], second["subjects"][0]["name"])

    def test_candidate_prune_preserves_unqualified_unique_release_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            current = "c" * 40
            prior = "b" * 40
            pending = "a" * 40
            candidates = root / "candidates"
            for revision in (current, prior, pending):
                release = candidates / revision / "release"
                release.mkdir(parents=True)
                (release / "runtime").write_bytes(revision.encode())
            receipt_root = root / "deployments"
            receipt_root.mkdir()
            old = receipt_root / "old"
            old.mkdir()
            (old / "result.json").write_text(json.dumps({
                "status": "deployed", "commit": prior, "finishedAtMs": 10
            }))
            scripts_path = str(REPO / "scripts")
            sys.path.insert(0, scripts_path)
            try:
                namespace = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
            finally:
                sys.path.remove(scripts_path)
            result = namespace["prune_candidate_artifacts"](
                candidates / current / "release", receipt_root, current, keep=2,
            )
            self.assertTrue((candidates / pending / "release" / "runtime").is_file(),
                            "deployment chronology is not a release-consumer disposition")
            self.assertEqual((candidates / pending / "release" / "runtime").read_bytes(),
                             pending.encode())
            self.assertEqual(result["actions"], [])
            self.assertIn(pending, result["deferredCommits"])

    def test_candidate_prune_keeps_current_and_previous_deployments(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            candidate_root = root / "candidates"
            current = "c" * 40
            previous = "b" * 40
            obsolete = "a" * 40
            current_release = candidate_root / current / "release"
            current_release.mkdir(parents=True)
            (current_release / "runtime").write_text("current", encoding="utf-8")
            for commit in (previous, obsolete):
                release = candidate_root / commit / "release"
                release.mkdir(parents=True)
                (release / "runtime").write_text(commit, encoding="utf-8")
            (candidate_root / "notes").mkdir()
            deployments = root / "deployments"
            prior_receipt = deployments / "prior"
            prior_receipt.mkdir(parents=True)
            (prior_receipt / "result.json").write_text(
                json.dumps(
                    {
                        "status": "deployed",
                        "commit": previous,
                        "finishedAtMs": 10,
                    }
                ),
                encoding="utf-8",
            )
            scripts_path = str(REPO / "scripts")
            sys.path.insert(0, scripts_path)
            try:
                namespace = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
            finally:
                sys.path.remove(scripts_path)
            result = namespace["prune_candidate_artifacts"](
                current_release,
                deployments,
                current,
                keep=2,
            )
            self.assertEqual(result["status"], "deferred")
            self.assertTrue((candidate_root / current).is_dir())
            self.assertTrue((candidate_root / previous).is_dir())
            self.assertTrue((candidate_root / obsolete).exists())
            self.assertTrue((candidate_root / "notes").is_dir())
            self.assertEqual(result["preservedCommits"], [previous, current])
            self.assertEqual(result["deferredCommits"], [obsolete])
            self.assertEqual(result["actions"], [])
            self.assertEqual((candidate_root / obsolete / "release" / "runtime").read_text(),
                             obsolete)

    def test_explicit_rollback_rejects_tampered_previous_binary(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = repo / "target" / "release"
            install = root / "install"
            candidate.mkdir(parents=True)
            install.mkdir()
            write_executable(candidate / "runtime", "new\n")
            write_executable(install / "runtime", "old\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), repo)
            database = root / "registry.sqlite3"
            initialize_registry(database)
            systemctl = fake_systemctl(root)
            with mcp_server(["workspace.get"]) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                deployed = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "apply",
                        "--source-repo",
                        str(repo),
                        "--commit",
                        commit,
                        "--confirm-commit",
                        commit,
                        "--candidate-dir",
                        str(candidate),
                        "--candidate-manifest",
                        str(manifest),
                        "--install-dir",
                        str(install),
                        "--database",
                        str(database),
                        "--env-file",
                        str(env_file),
                        "--receipt-root",
                        str(root / "receipts"),
                        "--systemctl",
                        str(systemctl),
                        "--git",
                        shutil.which("git") or "/usr/bin/git",
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--binary",
                        "runtime",
                        "--required-tool",
                        "workspace.get",
                        "--expected-tool-count",
                        "1",
                        "--wait-seconds",
                        "2",
                    ],
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                )
                receipt = Path(json.loads(deployed.stdout)["receipt"])
                write_executable(receipt / "previous" / "runtime", "tampered\n")
                rollback = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "rollback",
                        "--receipt",
                        str(receipt),
                        "--confirm-receipt",
                        str(receipt),
                        "--install-dir",
                        str(install),
                        "--database",
                        str(database),
                        "--env-file",
                        str(env_file),
                        "--systemctl",
                        str(systemctl),
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--wait-seconds",
                        "2",
                    ],
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                )
            self.assertEqual(rollback.returncode, 1)
            self.assertIn("previous artifact digest does not match receipt", rollback.stderr)
            self.assertEqual((install / "runtime").read_text(), "new\n")

    def test_deploy_post_stop_job_race_restarts_original_without_commit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = repo / "target" / "release"
            install = root / "install"
            candidate.mkdir(parents=True)
            install.mkdir()
            write_executable(candidate / "runtime", "new\n")
            write_executable(install / "runtime", "old\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), repo)
            database = root / "registry.sqlite3"
            initialize_registry(database)
            state = root / "service-state"
            state.write_text("active\n", encoding="utf-8")
            systemctl = root / "systemctl"
            write_executable(
                systemctl,
                "#!/usr/bin/env python3\n"
                "import sqlite3, sys\n"
                "from pathlib import Path\n"
                f"state = Path({str(state)!r})\n"
                f"database = {str(database)!r}\n"
                "command = sys.argv[1]\n"
                "if command == 'is-active':\n"
                "    print(state.read_text().strip())\n"
                "elif command == 'stop':\n"
                "    state.write_text('inactive\\n')\n"
                "    with closing(sqlite3.connect(database)) as connection:\n"
                "        connection.execute(\"INSERT INTO jobs VALUES ('job-race','other',NULL,2)\")\n"
                "        connection.execute(\"INSERT INTO attempts VALUES ('attempt-race','job-race','running')\")\n"
                "        connection.execute(\"INSERT INTO concurrency_reservations VALUES ('attempt-race','active')\")\n"
                "        connection.commit()\n"
                "elif command == 'start':\n"
                "    state.write_text('active\\n')\n"
                "else:\n"
                "    raise SystemExit(1)\n",
            )
            with mcp_server(["workspace.get"]) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                result = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "apply",
                        "--source-repo",
                        str(repo),
                        "--commit",
                        commit,
                        "--confirm-commit",
                        commit,
                        "--candidate-dir",
                        str(candidate),
                        "--candidate-manifest",
                        str(manifest),
                        "--install-dir",
                        str(install),
                        "--database",
                        str(database),
                        "--env-file",
                        str(env_file),
                        "--receipt-root",
                        str(root / "receipts"),
                        "--systemctl",
                        str(systemctl),
                        "--git",
                        shutil.which("git") or "/usr/bin/git",
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--binary",
                        "runtime",
                        "--required-tool",
                        "workspace.get",
                        "--expected-tool-count",
                        "1",
                        "--wait-seconds",
                        "2",
                    ],
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                )
            self.assertEqual(result.returncode, 1)
            self.assertIn("not_committed", result.stderr)
            self.assertEqual((install / "runtime").read_text(), "old\n")
            self.assertEqual(state.read_text(), "active\n")
            self.assertFalse((install / "runtime.next").exists())
            receipts = list((root / "receipts").iterdir())
            self.assertEqual(len(receipts), 1)
            receipt_result = json.loads((receipts[0] / "result.json").read_text())
            self.assertEqual(receipt_result["status"], "not_committed")
            self.assertTrue(receipt_result["rollback"]["serviceActive"])

    def test_deploy_suppresses_automatic_binary_rollback_after_registry_schema_advance(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = repo / "target" / "release"
            install = root / "install"
            candidate.mkdir(parents=True)
            install.mkdir()
            write_executable(candidate / "runtime", "new\n")
            write_executable(install / "runtime", "old\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), repo)
            database = root / "registry.sqlite3"
            initialize_registry(database)

            state = root / "service-state"
            state.write_text("active\n", encoding="utf-8")
            systemctl = root / "systemctl"
            write_executable(
                systemctl,
                "#!/usr/bin/env python3\n"
                "import sqlite3, sys\n"
                "from pathlib import Path\n"
                f"state=Path({str(state)!r})\n"
                f"database=Path({str(database)!r})\n"
                "command=sys.argv[1]\n"
                "if command == 'is-active':\n"
                "    print(state.read_text().strip())\n"
                "elif command == 'stop':\n"
                "    state.write_text('inactive\\n')\n"
                "elif command == 'start':\n"
                "    state.write_text('active\\n')\n"
                "    with sqlite3.connect(database) as connection:\n"
                "        connection.execute('UPDATE schema_migrations SET version=2')\n"
                "        connection.commit()\n"
                "else:\n"
                "    raise SystemExit(1)\n",
            )

            inspect = fake_runtime_inspect_with_active_jobs(root)
            with mcp_server(["workspace.get"]) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\n"
                    "ORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                result = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "apply",
                        "--source-repo", str(repo),
                        "--commit", commit,
                        "--confirm-commit", commit,
                        "--candidate-dir", str(candidate),
                        "--candidate-manifest", str(manifest),
                        "--install-dir", str(install),
                        "--database", str(database),
                        "--env-file", str(env_file),
                        "--receipt-root", str(root / "receipts"),
                        "--systemctl", str(systemctl),
                        "--git", shutil.which("git") or "/usr/bin/git",
                        "--lock-file", str(root / "deploy.lock"),
                        "--binary", "runtime",
                        "--required-tool", "workspace.get",
                        "--expected-tool-count", "2",
                        "--wait-seconds", "0.25",
                    ],
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                    env={**os.environ, "ORDIVON_RUNTIME_INSPECT": str(inspect)},
                )

            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("reconciliation_required", result.stderr)
            self.assertEqual((install / "runtime").read_text(), "new\n")
            receipts = list((root / "receipts").iterdir())
            self.assertEqual(len(receipts), 1)
            receipt_result = json.loads((receipts[0] / "result.json").read_text())
            self.assertEqual(receipt_result["status"], "reconciliation_required")
            self.assertEqual(
                receipt_result["reconciliationIssue"],
                "REGISTRY_SCHEMA_ADVANCED_ROLLBACK_UNSAFE",
            )
            self.assertEqual(receipt_result["registryMigration"]["before"], 1)
            self.assertEqual(receipt_result["registryMigration"]["after"], 2)
            self.assertTrue(receipt_result["rollback"]["suppressed"])
            self.assertTrue(receipt_result["rollback"]["serviceActive"])

    def test_operations_tool_count_tracks_executable_e2e_catalog(self) -> None:
        source = ast.parse((REPO / "scripts/mcp_e2e.py").read_text(encoding="utf-8"))
        expected_tools = None
        for node in source.body:
            if not isinstance(node, ast.Assign):
                continue
            if not any(isinstance(target, ast.Name) and target.id == "EXPECTED_TOOLS" for target in node.targets):
                continue
            self.assertIsInstance(node.value, ast.Set)
            expected_tools = {
                element.value
                for element in node.value.elts
                if isinstance(element, ast.Constant) and isinstance(element.value, str)
            }
            break
        self.assertIsNotNone(expected_tools)
        count = len(expected_tools)
        operations = (REPO / "docs/operations.md").read_text(encoding="utf-8")
        documented_counts = {
            int(value)
            for value in re.findall(r"--expected-tool-count\s+(\d+)", operations)
        }
        self.assertEqual(documented_counts, {count})
        self.assertIn(f"expected {count}-Tool catalog", operations)

    def test_deploy_requires_modern_and_restores_legacy_previous_binary(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = repo / "target" / "release"
            install = root / "install"
            candidate.mkdir(parents=True)
            install.mkdir()
            write_executable(candidate / "runtime", "new\n")
            write_executable(install / "runtime", "old\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), repo)
            database = root / "registry.sqlite3"
            initialize_registry(database)
            systemctl = fake_systemctl(root)
            with mcp_server(["workspace.get"], modern=False) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                result = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "apply",
                        "--source-repo",
                        str(repo),
                        "--commit",
                        commit,
                        "--confirm-commit",
                        commit,
                        "--candidate-dir",
                        str(candidate),
                        "--candidate-manifest",
                        str(manifest),
                        "--install-dir",
                        str(install),
                        "--database",
                        str(database),
                        "--env-file",
                        str(env_file),
                        "--receipt-root",
                        str(root / "receipts"),
                        "--systemctl",
                        str(systemctl),
                        "--git",
                        shutil.which("git") or "/usr/bin/git",
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--binary",
                        "runtime",
                        "--expected-tool-count",
                        "1",
                        "--required-tool",
                        "workspace.get",
                        "--wait-seconds",
                        "0.5",
                    ],
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                )
            self.assertEqual(result.returncode, 1)
            self.assertIn("rolled_back", result.stderr)
            self.assertEqual((install / "runtime").read_text(), "old\n")
            receipts = list((root / "receipts").iterdir())
            self.assertEqual(len(receipts), 1)
            status = json.loads((receipts[0] / "result.json").read_text())["status"]
            self.assertEqual(status, "rolled_back")


    def test_deploy_readiness_default_is_sixty_seconds(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        self.assertEqual(module["DEFAULT_READINESS_WAIT_SECONDS"], 60.0)

    def test_deploy_readiness_tolerates_delayed_mcp_while_service_stays_active(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        attempts = {"probe": 0}
        function_globals = module["wait_for_service_mcp_ready"].__globals__
        function_globals["service_active"] = lambda _systemctl, _service: True

        def delayed_probe(*_args, **_kwargs):
            attempts["probe"] += 1
            if attempts["probe"] < 3:
                raise RuntimeError("connection refused")
            return {"lifecycle": "modern", "toolCount": 2}

        function_globals["probe_mcp"] = delayed_probe
        result = module["wait_for_service_mcp_ready"](
            Path("/usr/bin/true"),
            "ordivon-runtime.service",
            Path("/tmp/runtime.env"),
            expected_tool_count=2,
            required=("workspace.get",),
            wait_seconds=0.5,
            require_modern=True,
            allow_legacy_fallback=False,
        )
        self.assertEqual(result["lifecycle"], "modern")
        self.assertEqual(attempts["probe"], 3)

    def test_deploy_readiness_fails_early_if_service_dies_after_active(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        states = iter((True, True, False))
        function_globals = module["wait_for_service_mcp_ready"].__globals__
        function_globals["service_active"] = lambda _systemctl, _service: next(states, False)
        function_globals["probe_mcp"] = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("connection refused"))
        started = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, "service stopped before MCP readiness"):
            module["wait_for_service_mcp_ready"](
                Path("/usr/bin/true"),
                "ordivon-runtime.service",
                Path("/tmp/runtime.env"),
                expected_tool_count=2,
                required=("workspace.get",),
                wait_seconds=2.0,
                require_modern=True,
                allow_legacy_fallback=False,
            )
        self.assertLess(time.monotonic() - started, 0.5)

    def test_rollback_fence_refuses_to_cross_active_or_held_job(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "registry.sqlite3"
            initialize_registry(database, active_workspace="rollback-busy")
            with self.assertRaisesRegex(RuntimeError, "rollback drain timed out"):
                with module["fenced_execution_drain"](database, 0.05):
                    self.fail("rollback crossed an active Runtime Job")
            handle = module["acquire_exclusive_admission_fence"](database)
            handle.close()


if __name__ == "__main__":
    unittest.main()
