"""Isolated end-to-end pilot: native Job, MCP, disposable PG, TLS, restarted CLI."""

import asyncio
import base64
import hashlib
import hmac
import json
import re
import sys
import threading
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPSServer
from pathlib import Path

import httpx2
import psycopg
import pytest
from cryptography.fernet import Fernet
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import Request
from pydantic import TypeAdapter
from test_mcp_events import NAME, SECRET, SUB, TOPIC, UNSUB
from test_mcp_events_cli import pdp_files, private

from ordivon_gateway.logic.owner_protocol import OwnerCallError

# Test-only injection at the existing EventBridge.post seam. This reserved
# URL cannot resolve or be used as an actual private callback in production.
TEST_RECEIVER = """
import functools, os, runpy, ssl, sys
import httpx2
from ordivon_gateway.transport import mcp_events
async def receive(url, body, headers):
    assert url == 'https://receiver.example.invalid/events'
    tls = ssl.create_default_context(cafile=os.environ['REQUESTS_CA_BUNDLE'])
    async with httpx2.AsyncClient(verify=tls, trust_env=False) as client:
        resp = await client.post(os.environ['FIXTURE'],content=body,headers=headers)
        return resp.status_code, resp.content
mcp_events.EventBridge = functools.partial(mcp_events.EventBridge, post=receive)
runpy.run_path(sys.argv[1],run_name='__main__')
"""


@asynccontextmanager
async def pilot(config, cert, *, receiver=None):
    command = [str(Path(sys.executable).with_name("ordivon-gateway"))]
    env = {"REQUESTS_CA_BUNDLE": cert, **{"ORDIVON_GATEWAY_" + k: v for k, v in config.items()}}
    if receiver:
        env["FIXTURE"] = receiver
        command = [sys.executable, "-c", TEST_RECEIVER, *command]
    proc = await asyncio.create_subprocess_exec(
        *command,
        cwd=config["EVENTS_PILOT_DIR"],
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        async with asyncio.timeout(15):
            while True:
                line = await proc.stdout.readline()
                assert line, "pilot failed to start"
                if found := re.search(rb"Uvicorn running on (http://127\.0\.0\.1:\d+)", line):
                    url = found.group(1).decode() + "/mcp"
                    break
        async with httpx2.AsyncClient(trust_env=False) as http:
            assert (
                await http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "events/list"})
            ).status_code == 403
            http.headers["Authorization"] = "Bearer " + "L" * 32
            async with Client(
                streamable_http_client(url, http_client=http), mode="2026-07-28"
            ) as client:

                async def rpc(method, params):
                    return await client.session.send_request(
                        Request[dict, str](method=method, params=params), TypeAdapter(dict)
                    )

                assert (await rpc("events/list", {}))["events"][0]["name"] == NAME
                yield rpc
    finally:
        if proc.returncode is None:
            proc.terminate()
        output, _ = await asyncio.wait_for(proc.communicate(), 8)
        assert SECRET.encode() not in output and b"receiver.example.invalid" not in output


def _move_transport(source: str, destination: str, *, v2: bool) -> str:
    signatures = (
        f"wake_pilot_claim({'integer' if v2 else ''})",
        "wake_pilot_current(text,uuid)",
        "wake_pilot_finish(text,uuid,text)",
    )
    return "\n".join(
        f"ALTER FUNCTION {source}.{signature} SET SCHEMA {destination};" for signature in signatures
    )


async def verify_wake(
    gateway, root, source_root, psql, *, context: str, split_transport: bool = False
):
    psql(sqlfile=source_root / "runtime/sql/pg_wake_v1.sql")
    psql(sqlfile=source_root / "runtime/sql/pg_wake_pilot_v1.sql")

    async def submit(request):
        job = await gateway.execution_submit(
            capability="execution.linux",
            request_id=request,
            context=context,
            workspace_id="ws-gateway-native",
            executable="/usr/bin/false",
            args=[],
        )
        try:
            async with asyncio.timeout(25):
                while not (
                    seen := await gateway.execution_get(job.operation_ref, wait_ms=1000)
                ).terminal:
                    await asyncio.sleep(0.05)
        except OwnerCallError as error:
            # The exception message omits the structured Runtime result.
            # Keep only short, typed diagnostic codes; never print its payload.
            detail = error.error or {}
            observed = {
                key: value
                for key in ("code", "origin", "commitState", "retryClass")
                if isinstance(value := detail.get(key), str)
                and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", value)
            }
            print("NATIVE_WAKE_OWNER_ERROR", json.dumps(observed, sort_keys=True), flush=True)
            raise
        assert seen.execution_disposition == "failed" and seen.exit_code == 1
        return job.native_id

    from ordivon_gateway.transport.wake_transport import connect

    schema = "gateway_wake" if split_transport else "fresh"
    db_config = (str(root), 5432, "postgres", schema)
    psql("CREATE ROLE ordivon_gateway_wake LOGIN NOINHERIT")
    if split_transport:
        psql("CREATE SCHEMA gateway_wake; REVOKE ALL ON SCHEMA gateway_wake FROM PUBLIC")
        psql(_move_transport("fresh", schema, v2=False))
    psql(
        f"""GRANT USAGE ON SCHEMA {schema} TO ordivon_gateway_wake;
        GRANT EXECUTE ON FUNCTION {schema}.wake_pilot_claim(),
            {schema}.wake_pilot_current(text,uuid), {schema}.wake_pilot_finish(text,uuid,text)
            TO ordivon_gateway_wake"""
    )

    # Actual v2 worker preflight cannot run against the old claim ABI.
    with pytest.raises(psycopg.errors.UndefinedFunction):
        async with await connect(db_config):
            pytest.fail("v2 worker connected to v1 schema")

    # A native Job and old lease have no evidence of crossing the external send boundary.
    legacy = await submit("wake-legacy-unknown")
    assert psql(f"SELECT wake_observe('{TOPIC}',7,false)").strip() == "t"
    assert psql(f"SELECT wake_bind('linux-pg','{legacy}','{TOPIC}',7)").strip() == "t"
    assert psql(f"SELECT job_id FROM {schema}.wake_pilot_claim()").strip() == legacy
    psql("UPDATE wake_delivery SET lease_until=clock_timestamp()-interval '1 second'")
    old_lease = "SELECT event_id,lease_token::text,lease_until::text FROM wake_delivery"
    before = psql(old_lease)
    migration_path = source_root / "runtime/sql/pg_wake_v2.sql"
    if split_transport:
        # The bare migration expects its v1 wrappers in fresh. Prove a wrong
        # topology rolls back rather than leaving a partially upgraded table.
        migration = migration_path.read_text(encoding="utf-8")
        with psycopg.connect(
            host=str(root),
            port=5432,
            dbname="postgres",
            user="postgres",
            autocommit=True,
            options="-c search_path=fresh",
        ) as owner:
            with pytest.raises(psycopg.errors.UndefinedFunction) as wrong_topology:
                owner.execute(migration)
            assert wrong_topology.value.sqlstate == "42883"
            owner.execute("ROLLBACK")
        assert psql(old_lease) == before
        assert (
            psql("""SELECT count(*) FROM information_schema.columns
                WHERE table_schema='fresh' AND table_name='wake_delivery'
                  AND column_name='send_fence'""").strip()
            == "0"
        )
        assert (
            psql("SELECT to_regprocedure('gateway_wake.wake_pilot_claim()') IS NOT NULL").strip()
            == "t"
        )
        assert migration.count("\nBEGIN;\n") == 1 and migration.rstrip().endswith("COMMIT;")
        body = migration.replace("\nBEGIN;\n", "\n", 1).rsplit("COMMIT;", 1)[0]
        psql(
            "BEGIN;\n"
            + _move_transport(schema, "fresh", v2=False)
            + "\n"
            + body
            + "\n"
            + _move_transport("fresh", schema, v2=True)
            + "\nCOMMIT;"
        )
    else:
        psql(sqlfile=migration_path)
    psql(f"GRANT EXECUTE ON FUNCTION {schema}.wake_pilot_claim(integer) TO ordivon_gateway_wake")
    assert psql(old_lease) == before
    assert psql("SELECT send_fence FROM wake_delivery").strip() == "legacy_unknown"
    assert psql(f"SELECT count(*) FROM {schema}.wake_pilot_claim(2)").strip() == "0"
    assert psql(f"SELECT to_regprocedure('{schema}.wake_pilot_claim()') IS NULL").strip() == "t"
    async with await connect(db_config) as upgraded:
        # The old native ABI cannot bypass the send fence; the wrong new
        # protocol version also cannot claim a row.
        with pytest.raises(psycopg.errors.UndefinedFunction):
            await upgraded.execute("SELECT * FROM wake_pilot_claim()")
        wrong = await upgraded.execute("SELECT * FROM wake_pilot_claim(1)")
        assert await wrong.fetchone() is None
    print("LEGACY_LEASE_PRESERVED_MIXED_ABIS_REJECTED", schema)

    job = await submit("wake-first")
    assert psql(f"SELECT wake_observe('{TOPIC}',7,false)").strip() == "t"
    assert psql(f"SELECT wake_bind('linux-pg','{job}','{TOPIC}',7)").strip() == "t"
    event = psql(f"SELECT event_id FROM wake_outbox WHERE job_id='{job}'").strip()
    assert event.startswith(f"runtime/linux-pg/{job}/")
    print("NATIVE_JOB_TO_WAKE_OUTBOX", event)
    with psycopg.connect(
        host=str(root), port=5432, dbname="postgres", user="ordivon_gateway_wake", autocommit=True
    ) as limited:
        for sql in [
            "SELECT * FROM fresh.jobs",
            "SELECT * FROM fresh.wake_outbox",
            "SELECT * FROM fresh.wake_claim('wrong',1000)",
            "SELECT fresh.wake_settle('bad','bad',7,'bad')",
        ]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                limited.execute(sql)
    psql(f"CREATE FUNCTION {schema}.fixture_extra() RETURNS boolean LANGUAGE sql AS 'SELECT true'")
    with pytest.raises(ValueError, match="transport-only"):
        async with await connect(db_config):
            pytest.fail("transport role was over-authorized")
    psql(f"DROP FUNCTION {schema}.fixture_extra()")
    print("RESTRICTED_TRANSPORT_CANNOT_READ_JOBS_OR_SETTLE")
    tmp = root / "pilot"
    tmp.mkdir(mode=0o700)
    key = Fernet.generate_key()
    seen = []
    policies = []
    permit = True

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            obj = json.loads(body)
            status = 200
            if self.path == "/policy":
                assert self.headers["Authorization"] == "Bearer " + "P" * 32
                assert obj["subject"]["id"] == "principal:local-service:events-pilot"
                assert obj["resource"]["id"] == TOPIC
                action = obj["action"]["properties"]["gatewayTool"]
                policies.append(action)
                reply = {"decision": permit or action != "events/deliver"}
            else:
                assert self.path == "/events"
                event_id = self.headers["webhook-id"]
                timestamp = self.headers["webhook-timestamp"]
                signed = f"{event_id}.{timestamp}.".encode() + body
                digest = hmac.digest(b"a" * 32, signed, hashlib.sha256)
                assert (
                    self.headers["webhook-signature"] == "v1," + base64.b64encode(digest).decode()
                )
                assert self.headers["X-MCP-Subscription-Id"].startswith("sub_")
                if obj.get("type") == "verification":
                    reply = {"challenge": obj["challenge"]}
                else:
                    assert event_id == obj["eventId"] == event
                    assert set(obj) == {"eventId", "cursor", "name", "data", "timestamp"}
                    assert obj["data"] == {
                        "topicId": TOPIC,
                        "revision": 7,
                        "runtimeId": "linux-pg",
                        "jobId": job,
                        "eventSequence": int(event.rsplit("/", 1)[1]),
                        "status": "failed",
                    }
                    seen.append(body)
                    status = 204
                    if status == 204:
                        psql(
                            f"REVOKE EXECUTE ON FUNCTION {schema}.wake_pilot_finish(text,uuid,text) "
                            "FROM ordivon_gateway_wake"
                        )
                    reply = {}
            payload = json.dumps(reply).encode() if status != 204 else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            if self.path == "/policy":
                self.send_header("X-Request-ID", self.headers["X-Request-ID"])
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    async def until(predicate):
        async with asyncio.timeout(10):
            while not predicate():
                await asyncio.sleep(0.05)

    cert, private_key = pdp_files(tmp)
    with ThreadingHTTPSServer(("127.0.0.1", 0), Handler, certfile=cert, keyfile=private_key) as tls:
        task = threading.Thread(target=tls.serve_forever, daemon=True)
        task.start()
        base = f"https://127.0.0.1:{tls.server_port}"
        config = {
            "TRANSPORT": "streamable-http",
            "HOST": "127.0.0.1",
            "PORT": "0",
            "EVENTS_PILOT_BEARER_FILE": private(tmp / "local", b"L" * 32),
            "AUTHZEN_EVALUATION_ENDPOINT": base + "/policy",
            "AUTHZEN_BEARER_TOKEN_FILE": private(tmp / "pdp", b"P" * 32),
            "EVENTS_PILOT": "true",
            "EVENTS_PILOT_DIR": str(tmp),
            "EVENTS_PILOT_KEY_FILE": private(tmp / "pilot.key", key),
            "EVENTS_PILOT_CALLBACK_HOST": "receiver.example.invalid",
            "EVENTS_PILOT_PG_SOCKET": str(root),
            "EVENTS_PILOT_PG_PORT": "5432",
            "EVENTS_PILOT_PG_DATABASE": "postgres",
            "EVENTS_PILOT_PG_SCHEMA": schema,
        }
        url = {"url": "https://receiver.example.invalid/events"}

        def saved():
            data = Fernet(key).decrypt((tmp / "subscriptions.bin").read_bytes())
            return event in json.loads(data)["accepted"]

        try:
            # Lose the return path after signed 2xx. Keep the known evidence
            # in the encrypted cache, with no automatic lease release or POST.
            async with pilot(config, cert, receiver=base + "/events") as rpc:
                assert (
                    psql(f"SELECT count(*) FROM wake_delivery WHERE job_id='{job}'").strip() == "0"
                )
                await rpc("events/subscribe", SUB | {"delivery": SUB["delivery"] | url})
                await until(saved)
                assert len(seen) == 1
                assert policies.count("events/deliver") == 2
                assert (
                    psql(
                        f"SELECT accepted_at IS NULL AND pause_reason IS NULL AND send_fence='may_have_sent' FROM wake_delivery WHERE job_id='{job}'"
                    ).strip()
                    == "t"
                )
            print("SIGNED_204_LOST_PG_ACK_HAS_DURABLE_SEND_FENCE")
            psql(
                f"GRANT EXECUTE ON FUNCTION {schema}.wake_pilot_finish(text,uuid,text) "
                "TO ordivon_gateway_wake; UPDATE wake_delivery SET lease_until=clock_timestamp()-interval '1 second'"
            )
            async with pilot(config, cert) as rpc:
                await until(lambda: (tmp / "subscriptions.bin").exists())
                assert saved()
                assert (
                    psql(
                        f"SELECT accepted_at IS NULL AND delivery_gate='eligible' AND recovery_disposition='delivery_unreconciled' FROM wake_outbox WHERE job_id='{job}'"
                    ).strip()
                    == "t"
                )
                assert psql("SELECT count(*) FROM wake_receipts").strip() == "0"
                print("RESTART_POST_NOT_REPLAYED_ACK_EVIDENCE_RETAINED")
                permit = False
                denied = await submit("wake-denied")
                assert psql(f"SELECT wake_bind('linux-pg','{denied}','{TOPIC}',7)").strip() == "t"
                await until(
                    lambda: (
                        psql(
                            f"SELECT pause_reason FROM wake_delivery WHERE job_id='{denied}'"
                        ).strip()
                        == "denied"
                    )
                )
                await rpc("events/unsubscribe", UNSUB | {"delivery": UNSUB["delivery"] | url})
                assert not (tmp / "subscriptions.bin").exists()
                assert len(seen) == 1 and policies.count("events/deliver") == 3
            # A separate test business consumer (not a real Host action).
            for expected in ["applied", "duplicate"]:
                assert (
                    psql(f"SELECT wake_settle('{event}','{TOPIC}',7,'fixture:test')").strip()
                    == expected
                )
            assert psql("SELECT count(*) FROM wake_receipts").strip() == "1"
            assert psql("SELECT count(*) FROM attempts").strip() == "3"
            print("REVOKED_DELIVERY_PAUSED_UNSUBSCRIBED_ONE_ORIGINAL_ATTEMPT_ONE_FIXTURE_RECEIPT")
            stale = await submit("wake-stale")
            assert psql(f"SELECT wake_bind('linux-pg','{stale}','{TOPIC}',7)").strip() == "t"
            async with await connect(db_config) as limited:
                claim = await (
                    await limited.execute("SELECT * FROM wake_pilot_claim(2)")
                ).fetchone()
                assert claim["job_id"] == stale
                event_key = (claim["event_id"], claim["lease_token"])

                async def allowed():
                    query = await limited.execute(
                        "SELECT wake_pilot_current(%s,%s) AS ok", event_key
                    )
                    return (await query.fetchone())["ok"]

                assert await allowed()
                query = await limited.execute(
                    "SELECT wake_pilot_finish(%s,gen_random_uuid(),'accepted') AS ok",
                    (event_key[0],),
                )
                assert not (await query.fetchone())["ok"]
                assert psql(f"SELECT wake_observe('{TOPIC}',8,true)").strip() == "t"
                assert not await allowed()
            print("WRONG_TOKEN_AND_CLOSED_TOPIC_FENCED")

        finally:
            tls.shutdown()
            task.join()
