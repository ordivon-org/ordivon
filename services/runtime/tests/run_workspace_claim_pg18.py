#!/usr/bin/env python3
"""Disposable PG18/19 physical Rust/Git contract test. Never touches installed DB.

Starts a private local Unix-socket PostgreSQL as the existing postgres OS user,
executes the ignored native Rust Workspace claim interleaving test, and shuts it
down. All temporary tables, roles, Workspaces, and Git repos are self-owned.
"""
from __future__ import annotations

import os
from pathlib import Path
import pwd
import re
import shutil
import socket
import subprocess
import tempfile


def command(args: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, check=True, env=env, text=True)


def as_postgres(args: list[str]) -> subprocess.CompletedProcess:
    return command(["/usr/bin/runuser", "-u", "postgres", "--", *args])


def main() -> int:
    pg_init = shutil.which("initdb")
    if not pg_init:
        raise RuntimeError("PostgreSQL initdb required; no installed database used")
    version = subprocess.check_output([pg_init, "--version"], text=True).strip()
    match = re.fullmatch(r"initdb \(PostgreSQL\) (18|19)\.\d+(?: .*)?", version)
    if match is None:
        raise RuntimeError(f"Require qualified disposable PG18 or PG19: {version}")
    major = match.group(1)
    # Use one selected binary directory; never mix an initdb from PG19 with
    # the host package's PG18 control program.
    pg_ctl = str(Path(pg_init).resolve().with_name("pg_ctl"))
    control_version = subprocess.check_output([pg_ctl, "--version"], text=True).strip()
    if control_version != version.replace("initdb ", "pg_ctl ", 1):
        raise RuntimeError("selected initdb and pg_ctl versions do not agree")
    label = f"PG{major}"
    postgres_user = pwd.getpwnam("postgres")
    root = Path(tempfile.mkdtemp(prefix=f"ordivon-workspace-claim-pg{major}-"))
    data, sock = root / "data", root / "sock"
    os.chown(root, postgres_user.pw_uid, postgres_user.pw_gid)
    sock.mkdir(mode=0o700)
    os.chown(sock, postgres_user.pw_uid, postgres_user.pw_gid)
    started = False
    try:
        as_postgres([
            pg_init, "-D", str(data), "--no-instructions",
            "--auth-local=trust", "--auth-host=trust", "--encoding=UTF8", "--locale=C",
        ])
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        as_postgres([
            pg_ctl, "-D", str(data), "-l", str(root / "postgres.log"),
            "-o", f"-c listen_addresses='' -c unix_socket_directories={sock} -p {port}",
            "-w", "start",
        ])
        started = True
        dsn = f"host={sock} port={port} dbname=postgres user=postgres"
        # A second ephemeral Database is deliberately NOT a shared PG
        # advisory lock domain. This first-party negative control must stay RED
        # for a design relying on the same numeric key across databases.
        try:
            import psycopg
        except ImportError:
            raise RuntimeError("psycopg is required by the existing PG Runtime tooling")
        with psycopg.connect(dsn, autocommit=True) as admin:
            actual, listen = admin.execute(
                "SELECT current_setting('server_version_num')::int, current_setting('listen_addresses')"
            ).fetchone()
            if actual // 10000 != int(major) or listen != "":
                raise RuntimeError("private server version or socket isolation mismatch")
            print(f"{label}_PRIVATE_SERVER={actual}", flush=True)
            admin.execute("CREATE DATABASE separate_harness_fixture")
        with psycopg.connect(dsn, autocommit=True) as pg:
            pg.execute("CREATE SCHEMA disposable_upgrade_fixture")
            pg.execute("SET search_path TO disposable_upgrade_fixture")
            sql = Path("services/runtime/crates/ordivon-runtime-core/sql/pg_workspace_claim_r1.sql").read_text()
            pg.execute(sql)
            cols = pg.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid='workspace_consumer_claims'::regclass "
                "AND attnum>0 AND NOT attisdropped"
            ).fetchall()
            assert "store_root" in {row[0] for row in cols}
            pg.execute("SET search_path TO public")
            pg.execute("DROP SCHEMA disposable_upgrade_fixture CASCADE")
        print(f"{label}_ADDITIVE_OPERATOR_MIGRATION_PASS", flush=True)
        with psycopg.connect(dsn) as runtime, psycopg.connect(
            f"host={sock} port={port} dbname=separate_harness_fixture user=postgres"
        ) as harness:
            key = 7812345678901234567
            runtime_lock = runtime.execute("SELECT pg_try_advisory_xact_lock(%s)", (key,)).fetchone()[0]
            harness_lock = harness.execute("SELECT pg_try_advisory_xact_lock(%s)", (key,)).fetchone()[0]
            assert runtime_lock and harness_lock, "two DBs must NOT be treated as one PG lock domain"
            runtime.rollback()
            harness.rollback()
        print(f"{label}_TWO_DATABASE_LOCK_NEGATIVE_CONTROL_PASS", flush=True)
        env = dict(os.environ)
        env["ORDIVON_PG_TEST_DSN"] = dsn
        env["RUST_BACKTRACE"] = "1"
        env.pop("PGPASSWORD", None)
        command([
            "cargo", "test", "--locked", "--manifest-path", "services/runtime/Cargo.toml",
            "-p", "ordivon-runtime-core", "--no-default-features",
            "--features", "postgres-registry-admission",
            "--lib", "claim_physical_pg_tests::runtime_owned_pin_prevents_close_and_rejects_postclose_birth",
            "--", "--ignored", "--nocapture",
        ], env=env)
        print(f"RUNTIME_NATIVE_{label}_GIT_CLAIM_PHYSICAL_PASS", flush=True)
        return 0
    finally:
        # A partially successful start may leave a postmaster even when
        # pg_ctl failed. Never erase the fixture if shutdown is uncertain.
        if started or (data / "postmaster.pid").exists():
            as_postgres([pg_ctl, "-D", str(data), "-m", "fast", "-w", "stop"])
        shutil.rmtree(root)


if __name__ == "__main__":
    raise SystemExit(main())
