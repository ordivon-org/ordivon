from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from runtime_test_git_fixtures import write_executable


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
