"""Physical rehearsal; no callback, receiver, or remote user provides a Job selector."""

import asyncio
import json
import os
import subprocess
from dataclasses import astuple, dataclass, replace

import psycopg
import pytest
from test_mcp_events import TOPIC

from ordivon_gateway.transport.wake_transport import connect


@dataclass(frozen=True)
class Watch:
    principal: str
    workspace: str
    request: str
    revision: int


async def verify_producer(gateway, caller, root, source_root, psql, *, context: str):
    psql(sqlfile=source_root / "runtime/sql/pg_wake_v1.sql")
    psql(sqlfile=source_root / "runtime/sql/pg_wake_pilot_v1.sql")
    psql(sqlfile=source_root / "runtime/sql/pg_wake_v2.sql")
    psql("CREATE DATABASE wake_host")
    psql(
        "CREATE ROLE wake_reader LOGIN; CREATE ROLE ordivon_gateway_wake LOGIN;"
        "GRANT USAGE ON SCHEMA fresh TO ordivon_gateway_wake;"
        "GRANT EXECUTE ON FUNCTION wake_pilot_claim(integer),wake_pilot_current(text,uuid),"
        "wake_pilot_finish(text,uuid,text) TO ordivon_gateway_wake"
    )

    def host(action, evidence=None):
        return subprocess.check_output(
            [
                os.environ["ORDIVON_GATEWAY_PG_E2E_HOST_PYTHON"],
                "-I",
                str(source_root / "host/tests/wake_host.py"),
                str(root),
                TOPIC,
                action,
            ],
            cwd=source_root / "host",
            env={},
            text=True,
            input=json.dumps(evidence),
            timeout=30,
        )

    host("prepare")
    with psycopg.connect(host=str(root), port=5432, dbname="wake_host", user="postgres") as db:
        db.execute(
            "GRANT SELECT ON actor_refs, subscriptions, work_snapshots, work_relations, topics,"
            "messages, message_relations, participations, coordination_intents, swf_change_clock "
            "TO wake_reader"
        )
    with psycopg.connect(
        host=str(root), port=5432, dbname="wake_host", user="wake_reader"
    ) as reader:
        assert not reader.execute("SELECT has_table_privilege('topics','UPDATE')").fetchone()[0]
    revision, state = json.loads(host("observe"))
    assert state == "open" and type(revision) is int and revision > 0
    with psycopg.connect(host=str(root), port=5432, dbname="wake_host", user="wake_reader") as db:
        assert (
            db.execute("SELECT value FROM swf_change_clock WHERE singleton").fetchone()[0]
            > revision
        )
        assert (
            db.execute(
                "SELECT change_sequence FROM topics WHERE topic_ref=%s", (TOPIC,)
            ).fetchone()[0]
            == revision
        )
    watch = Watch("pg-consumer", "ws-gateway-native", "wake-isolated-original", revision)

    async def submit(request):
        await gateway.execution_submit(
            capability="execution.linux",
            request_id=request,
            context=context,
            workspace_id=watch.workspace,
            executable="/usr/bin/false",
            args=[],
        )  # The operator never receives the original Job response.

    await submit("wake-unwatched")
    await submit(watch.request)

    async def readback(scope: Watch, *, fixture_receipt=None):
        resolved = await gateway.execution_resolve(
            capability="execution.linux", request_id=scope.request
        )
        assert resolved.resolution == "found" and resolved.owner_id == "runtime.linux"
        assert resolved.workspace_id == scope.workspace and resolved.request_id == scope.request
        job = (
            await caller.call_tool(
                resolved.owner_id,
                "job.get",
                {"schemaVersion": 1, "jobId": resolved.native_id, "eventLimit": 1},
            )
        )["job"]
        assert job["jobId"] == resolved.native_id and job["clientRequestId"] == scope.request
        assert job["workspaceId"] == scope.workspace
        host_observation = (
            await asyncio.to_thread(host, "observe")
            if fixture_receipt is None
            else await asyncio.to_thread(host, "observe-fixture-receipt", fixture_receipt)
        )
        return job, json.loads(host_observation)

    statement = "SELECT wake_pilot_register(%s,%s,%s,%s,%s,%s,%s,%s,%s)"

    def register(scope, current, *, rollback=False, owner_job, topic=TOPIC):
        with psycopg.connect(
            host=str(root),
            port=5432,
            dbname="postgres",
            user="postgres",
            options="-c search_path=fresh,pg_temp",
            autocommit=True,
        ) as db:
            with db.transaction(force_rollback=rollback):
                return db.execute(
                    statement,
                    (
                        *astuple(scope),
                        owner_job["jobId"],
                        owner_job["operationDigest"],
                        topic,
                        *current,
                    ),
                ).fetchone()[0]

    async def recover(scope: Watch, *, fixture_receipt=None):
        # Restart input: only the pre-authorized original scope. Rebuild every
        # other field from authenticated Owners, never from callback contents.
        evidence, topic = await readback(scope, fixture_receipt=fixture_receipt)
        return await asyncio.to_thread(register, scope, topic, owner_job=evidence)

    job, observed = await readback(watch)
    assert observed == [revision, "open"]
    for other in [
        replace(watch, principal="wrong"),
        replace(watch, workspace="wrong"),
        replace(watch, request="wake-unwatched"),
    ]:
        assert register(other, observed, owner_job=job) == "rejected"
    assert register(replace(watch, revision=revision + 1), observed, owner_job=job) == "rejected"
    assert register(watch, [revision, "missing"], owner_job=job) == "rejected"
    for key in ["jobId", "operationDigest"]:
        assert register(watch, observed, owner_job=job | {key: "wrong"}) == "rejected"
    assert register(watch, observed, owner_job=job, topic="topic:other") == "rejected"
    assert register(watch, observed, owner_job=job, rollback=True) == "bound"
    assert psql("SELECT count(*) FROM wake_topics").strip() == "0"
    assert psql("SELECT count(*) FROM wake_watch").strip() == "0"
    outcomes = await asyncio.gather(recover(watch), recover(watch))
    assert sorted(outcomes) == ["bound", "duplicate"]
    assert psql("SELECT count(*) FROM wake_watch").strip() == "1"
    assert await recover(watch) == "duplicate"
    print("NATIVE_HOST_REVISION", revision, "ROLLBACK_RECOVERY_DUPLICATE_NO_REDISPATCH")
    async with asyncio.timeout(25):
        while not psql("SELECT event_id FROM wake_outbox").strip():
            await asyncio.sleep(0.1)
    assert psql("SELECT job_id FROM wake_outbox").strip() == job["jobId"]
    assert psql("SELECT count(*) FROM attempts").strip() == "2"
    async with await connect((str(root), 5432, "postgres", "fresh")) as transport:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await transport.execute(
                statement, (*astuple(watch), job["jobId"], job["operationDigest"], TOPIC, *observed)
            )
        row = await (await transport.execute("SELECT * FROM wake_pilot_claim(2)")).fetchone()
        assert (
            row["job_id"] == job["jobId"]
            and row["revision"] == revision
            and row["status"] == "failed"
        )
        key = row["event_id"], row["lease_token"]

        async def current():
            return (
                await (
                    await transport.execute("SELECT wake_pilot_current(%s,%s) AS ok", key)
                ).fetchone()
            )["ok"]

        assert await current()
        print("AUTONOMOUS_PG_TERMINAL_TO_TRANSPORT", row["event_id"])
        for action in ["closed", "open"]:
            host(action)
            latest = json.loads(host("observe"))
            assert latest[0] > revision and latest[1] == action
            assert await recover(watch) == "fenced"
            assert not await current()
            assert psql("SELECT revision FROM wake_topics").strip() == str(latest[0])
            assert register(watch, observed, owner_job=job) == "fenced"
            assert not await current()
        assert (
            psql("SELECT delivery_gate::text FROM wake_outbox").strip()
            == "projected_generation_changed"
        )
        assert psql("SELECT count(*) FROM wake_receipts").strip() == "0"
        print("OWNER_CLOSE_REOPEN_AND_OLD_OBSERVATION_FENCED_TRANSPORT_CANNOT_REGISTER")

    # New, explicitly scoped request AFTER reopening. The independent test
    # operator records a fixed finding. Neither transport nor its receiver
    # has the ability to post, supply a request or mark anything settled.
    fresh = replace(watch, request="wake-owner-receipt", revision=latest[0])
    await submit(fresh.request)
    assert await recover(fresh) == "bound"
    async with asyncio.timeout(25):
        while not (
            event := psql("SELECT event_id FROM wake_outbox WHERE delivery_gate='eligible'").strip()
        ):
            await asyncio.sleep(0.1)
    fresh_job, readback_topic = await readback(fresh)
    assert readback_topic == [fresh.revision, "open"]
    assert fresh_job["resolution"] == "failed" and event.startswith(
        f"runtime/linux-pg/{fresh_job['jobId']}/"
    )
    evidence = [event, fresh.revision]
    assert json.loads(host("verify", evidence)) is None
    host("owner-record", evidence)  # return path intentionally discarded
    assert json.loads(host("verify", [row["event_id"], fresh.revision])) is None
    assert json.loads(host("verify", [event, watch.revision])) is None
    assert psql("SELECT count(*) FROM wake_receipts").strip() == "0"
    for expected in ["applied", "duplicate"]:
        receipt = json.loads(host("verify", evidence))
        assert receipt.startswith("message:gateway:attention-system:isolated-wake:")
        # This explicit fixture-only ground truth already holds a synthetic
        # immutable receipt; no production-style standing source does.
        assert await recover(fresh, fixture_receipt=evidence) == "duplicate"
        with psycopg.connect(host=str(root), port=5432, dbname="postgres", user="postgres") as db:
            assert (
                db.execute(
                    "SELECT fresh.wake_settle(%s,%s,%s,%s)", (event, TOPIC, fresh.revision, receipt)
                ).fetchone()[0]
                == expected
            )
    with psycopg.connect(host=str(root), port=5432, dbname="wake_host", user="wake_reader") as db:
        assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 1
    assert psql("SELECT count(*) FROM wake_receipts").strip() == "1"
    assert psql("SELECT count(*) FROM attempts").strip() == "3"
    assert psql("SELECT count(*) FROM job_events WHERE event_type='DISPATCH_ISSUED'").strip() == "3"
    print("ISOLATED_HOST_ONE_FINDING_LOST_ACK_DIGEST_READBACK_ONE_RECEIPT", event)
