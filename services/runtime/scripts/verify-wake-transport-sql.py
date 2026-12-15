#!/usr/bin/env python3
"""Exercise the native wake v1→v2 SQL only, on an already-owned disposable PG18.7."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

RUNTIME = Path(__file__).resolve().parents[1]
HOSTED = Path("/var/tmp/ordivon-runtime-ci-pg")
TOPIC = "topic:gateway:attention"
REVS = (7, 9)
V1 = (
    RUNTIME / "crates/ordivon-runtime-core/sql/pg_fresh_epoch.sql",
    RUNTIME / "sql/pg_wake_v1.sql",
    RUNTIME / "sql/pg_wake_pilot_v1.sql",
)
V2 = RUNTIME / "sql/pg_wake_v2.sql"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def socket_directory():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--hosted", action="store_true")
    mode.add_argument("--local-disposable", type=Path)
    args = parser.parse_args()
    if args.hosted:
        require(
            os.getenv("GITHUB_ACTIONS") == "true"
            and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.getenv("RUNTIME_PG_SOCKET") == str(HOSTED),
            "hosted Runtime disposable PG fixture was not explicitly provided",
        )
        path = HOSTED
    else:
        path = args.local_disposable
        require(
            path.parent == Path("/var/tmp") and re.fullmatch(r"ordivon-wake-sql-gate[.][A-Za-z0-9]+", path.name),
            "local replay requires a separately owned /var/tmp/ordivon-wake-sql-gate.* PG cluster",
        )
    require(path.resolve(strict=True) == path, "fixture socket directory must be canonical")
    require((path / ".s.PGSQL.5432").is_socket(), "fixture Unix-domain socket absent")
    return path, args.hosted


class Psql:
    def __init__(self, path):
        psql = shutil.which("psql")
        require(psql is not None, "native psql unavailable")
        self.args = [
            psql,
            "-X",
            "-w",
            "-qAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-v",
            "VERBOSITY=verbose",
            "-h",
            str(path),
            "-p",
            "5432",
            "-U",
            "postgres",
            "-d",
            "postgres",
        ]
        self.schema = None

    def run(self, sql=None, *, file=None, expected_error=None):
        require((sql is None) != (file is None), "one SQL input required")
        env = {"LC_ALL": "C", "PGCONNECT_TIMEOUT": "4"}
        path = self.schema or "pg_catalog"
        env["PGOPTIONS"] = f"-c search_path={path},pg_temp -c statement_timeout=15000"
        command = self.args + ["-f", str(file) if file is not None else "-"]
        proc = subprocess.run(
            command,
            check=False,
            input=sql,
            text=True,
            env=env,
            capture_output=True,
            timeout=25,
        )
        if expected_error is None:
            require(
                proc.returncode == 0,
                f"native psql failed ({proc.returncode}): {proc.stderr.strip()}",
            )
        else:
            code, evidence = expected_error
            require(
                proc.returncode == 3 and code in proc.stderr and evidence in proc.stderr,
                f"unexpected red: {proc.returncode}: {proc.stderr.strip()}",
            )
        return proc.stdout.strip()

    def exact(self, sql, expected, label):
        observed = self.run(sql)
        require(observed == expected, f"{label}: expected {expected!r}, got {observed!r}")


def seed(db, label, stamp):
    # Fixture rows only; no claim that a Runtime process submitted or ran them.
    db.run(f"""
        INSERT INTO jobs (job_id, principal, client_request_id, request_digest,
            operation_digest, workspace_id, workspace_snapshot_json, execution_plan_json,
            execution_plan_digest, created_at_ms, desired_state, resolution)
        VALUES ('job-{label}', 'isolated-test', 'request-{label}', 'fixture', 'op-{label}',
            'isolated', '{{}}', '{{}}', 'fixture', {stamp}, 'run', 'failed');
        INSERT INTO attempts (attempt_id, job_id, attempt_number, state, termination_intent,
            launch_token_digest, bundle_path, unit_name, created_at_ms, finished_at_ms, result_digest)
        VALUES ('attempt-{label}', 'job-{label}', 1, 'failed', 'none', 'fixture',
            'fixture', 'fixture-{label}', {stamp}, {stamp}, 'fixture');
        INSERT INTO job_events (event_id, job_id, attempt_id, event_sequence, event_type,
            origin, new_state, reason_code, detail_json, detail_digest, observed_at_ms)
        VALUES ('terminal-{label}', 'job-{label}', 'attempt-{label}', 8, 'JOB_TERMINAL',
            'SYSTEM_DERIVED', 'failed', 'PROCESS_EXIT_NONZERO', '{{"resolution":"failed"}}',
            'sha256:' || encode(sha256(convert_to('{{"resolution":"failed"}}','UTF8')),'hex'), {stamp});
        INSERT INTO idempotency_keys (principal,client_request_id,operation_digest,job_id,created_at_ms)
        VALUES ('isolated-test','request-{label}','op-{label}','job-{label}',{stamp});
    """)
    db.exact(
        f"""SELECT wake_pilot_register('isolated-test','isolated','request-{label}',{REVS[0]},
            'job-{label}','op-{label}','{TOPIC}',{REVS[0]},'open');""",
        "bound",
        f"original v1 binding {label}",
    )


def snapshot(db):
    return json.loads(
        db.run("""
        SELECT jsonb_build_object(
            'delivery', (SELECT to_jsonb(d) - 'send_fence' FROM wake_delivery d WHERE job_id='job-legacy'),
            'mirrored', (SELECT to_jsonb(r) FROM wake_receipts r WHERE job_id='job-mirror'),
            'watches', (SELECT jsonb_agg(to_jsonb(w) ORDER BY w.job_id) FROM wake_watch w),
            'native', (SELECT jsonb_agg(to_jsonb(e) ORDER BY e.event_id) FROM job_events e));
    """)
    )


def wrappers(source, target, *, upgraded=False):
    return "".join(
        f"ALTER FUNCTION {source}.{signature} SET SCHEMA {target};\n"
        for signature in (
            "wake_pilot_claim(integer)" if upgraded else "wake_pilot_claim()",
            "wake_pilot_current(text,uuid)",
            "wake_pilot_finish(text,uuid,text)",
        )
    )


def qualify(db, core, wire):
    for path in V1:
        db.run(file=path)
    seed(db, "legacy", 1000)
    db.exact("SELECT count(*) FROM wake_pilot_claim();", "1", "v1 legacy claim")
    db.run("UPDATE wake_delivery SET lease_until=clock_timestamp()-interval '1 second';")
    seed(db, "mirror", 2000)
    db.exact(
        f"SELECT wake_settle('runtime/linux-pg/job-mirror/8','{TOPIC}',7,'receipt:isolated');",
        "applied",
        "v1 history",
    )
    seed(db, "fresh", 3000)
    before = snapshot(db)
    require(
        bool(before["delivery"]["lease_token"]) and before["mirrored"]["outcome"] == "applied",
        "v1 predecessor fixture unpopulated",
    )
    db.run(
        "SELECT * FROM wake_pilot_claim(2);",
        expected_error=("42883", "wake_pilot_claim"),
    )
    db.run(wrappers(core, wire))

    # Actual upstream migration is expected to ROLLBACK if the three live v1
    # API wrappers are in the separate transport schema. Do not strand half-v2.
    db.run(file=V2, expected_error=("42883", "wake_pilot_claim()"))
    require(snapshot(db) == before, "failed migration changed live v1 fixture rows")
    db.exact(
        f"SELECT to_regprocedure('{wire}.wake_pilot_claim()') IS NOT NULL,"
        "to_regtype('wake_delivery_gate') IS NULL,"
        "NOT EXISTS (SELECT FROM pg_attribute WHERE attrelid='wake_delivery'::regclass "
        "AND attname='send_fence' AND NOT attisdropped);",
        "t|t|t",
        "bare migration fully rolled back",
    )

    # Reuse exact migration body and its one transaction. Move wrapper OIDs in
    # and back out only inside that transaction; no grants are created.
    source = V2.read_text(encoding="utf-8")
    framing = re.fullmatch(r"(.*?^BEGIN;\n)(.*)(^COMMIT;\n?)", source, re.MULTILINE | re.DOTALL)
    require(framing is not None, "v2 transaction envelope changed")
    start, body, commit = framing.groups()
    require(
        not re.search(r"^(BEGIN|COMMIT|ROLLBACK);\s*$", body, re.MULTILINE),
        "nested v2 framing",
    )
    db.run(start + wrappers(wire, core) + body + wrappers(core, wire, upgraded=True) + commit)
    require(
        snapshot(db) == before,
        "qualified upgrade changed v1 rows or exact lease identity",
    )

    db.run(
        f"SELECT * FROM {wire}.wake_pilot_claim();",
        expected_error=("42883", "wake_pilot_claim"),
    )
    db.exact(f"SELECT count(*) FROM {wire}.wake_pilot_claim(1);", "0", "wrong v2 version")
    db.exact(
        "SELECT o.delivery_gate, o.recovery_disposition, d.send_fence "
        "FROM wake_outbox o JOIN wake_delivery d USING (event_id) WHERE o.job_id='job-legacy';",
        "eligible|recovery_evidence_missing|legacy_unknown",
        "legacy ambiguity preserved",
    )
    db.exact(
        "SELECT delivery_gate,recovery_disposition,receipt_mirror_outcome FROM wake_outbox WHERE job_id='job-mirror';",
        "receipt_mirrored|receipt_mirror_only|applied",
        "legacy mirror remains history only",
    )
    db.exact(
        f"SELECT job_id FROM {wire}.wake_pilot_claim(2);",
        "job-fresh",
        "only new job may claim",
    )
    call = f"{wire}.wake_pilot_finish(event_id,lease_token,{{}}) FROM wake_delivery WHERE job_id='job-fresh';"
    db.exact("SELECT " + call.format("'accepted'"), "f", "accept rejected without mark")
    db.exact("SELECT " + call.format("'send_started'"), "t", "mark committed")
    db.exact(
        "SELECT recovery_disposition FROM wake_outbox WHERE job_id='job-fresh';",
        "delivery_unreconciled",
        "no ACK is distinct from missing legacy evidence",
    )
    db.run("UPDATE wake_delivery SET lease_until=clock_timestamp()-interval '1 second';")
    db.exact(
        f"SELECT count(*) FROM {wire}.wake_pilot_claim(2);",
        "0",
        "no redelivery after mark",
    )
    db.exact(
        f"SELECT wake_observe('{TOPIC}',{REVS[1]},false);",
        "t",
        "topic re-open projection",
    )
    db.exact(
        "SELECT DISTINCT delivery_gate,projected_topic_revision FROM wake_outbox;",
        f"projected_generation_changed|{REVS[1]}",
        "old event is not current Host authority",
    )
    db.exact(
        f"""SELECT count(*), count(*) FILTER (WHERE EXISTS
            (SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) e
                  WHERE e.grantee=0 AND e.privilege_type='EXECUTE'))
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE (n.nspname='{wire}' AND p.proname IN
            ('wake_pilot_claim','wake_pilot_current','wake_pilot_finish'))
           OR (n.nspname='{core}' AND p.proname IN
            ('wake_projection_current','wake_pilot_register','wake_settle','wake_claim'));""",
        "7|0",
        "exact wrappers and private helpers remain unavailable to PUBLIC",
    )


def main():
    socket, hosted = socket_directory()
    db = Psql(socket)
    db.exact(
        """SELECT current_setting('server_version_num'), inet_server_addr() IS NULL,
                  current_setting('listen_addresses')='', session_user, current_database();""",
        "180007|t|t|postgres|postgres",
        "expected PostgreSQL 18.7 disposable fixture identity",
    )
    if not hosted:
        db.exact(
            "SHOW data_directory;",
            str(socket / "data"),
            "local fixture physical data root",
        )
    suffix = uuid4().hex
    core = "wake_ci_core_" + suffix
    wire = "wake_ci_transport_" + suffix
    db.run(f"BEGIN; CREATE SCHEMA {core}; CREATE SCHEMA {wire}; COMMIT;")
    try:
        db.schema = core
        qualify(db, core, wire)
    finally:
        db.schema = None
        db.run(f"DROP SCHEMA {wire}, {core} CASCADE;")
        db.exact(
            f"SELECT count(*) FROM pg_namespace WHERE nspname IN ('{core}','{wire}');",
            "0",
            "created schemas were removed",
        )
    print(
        "WAKE_TRANSPORT_SQL_UPGRADE_OK postgres=18.7 v1_mismatch=42883 rollback=clean "
        "v1_lease=preserved v1_mirror=preserved v2_mark=required expired_marked=not_reclaimed "
        "generation_projection=fenced public_execute=0 scopes_cleaned=2 boundary=SQL_ONLY"
    )


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.TimeoutExpired, ValueError) as exc:
        sys.exit(f"WAKE_TRANSPORT_SQL_UPGRADE_FAILED: {exc}")
