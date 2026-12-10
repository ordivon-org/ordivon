"""Isolated real-PostgreSQL Harness test schema, never a production DB selector."""

from __future__ import annotations

from contextlib import contextmanager
import os
import json
from pathlib import Path
import unittest
import uuid

import psycopg
from psycopg import sql

from ordivon_harness.postgres_store import PostgresHarnessStore
from ordivon_harness.agent_run import HarnessAgentRun


@contextmanager
def isolated_harness_schema():
    dsn = os.environ.get("HARNESS_PG_TEST_DSN")
    if not dsn:
        raise unittest.SkipTest("HARNESS_PG_TEST_DSN real PostgreSQL test authority is absent")
    # These unique test schemas are created from scratch and destroyed at teardown.
    schema = "hpg_test_" + uuid.uuid4().hex[:20]
    with PostgresHarnessStore(dsn, schema=schema, initialize=True):
        pass
    try:
        yield dsn, schema
    finally:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def logical_schema_sentinel_hits(dsn, schema, sentinels, *, positive_run_id):
    """Inspect committed rows and decoded bytea in an isolated test schema.

    Not a WAL, backup, or physical remanence audit. A real CAS row must be
    found, so a wrong or empty schema cannot silently pass the privacy check.
    """
    hits = []
    cas_positive_control = False
    with psycopg.connect(dsn) as conn:
        tables = conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = %s AND table_type = 'BASE TABLE'",
            (schema,),
        ).fetchall()
        for (table,) in tables:
            rows = conn.execute(
                sql.SQL("SELECT * FROM {}.{}").format(
                    sql.Identifier(schema), sql.Identifier(table)
                )
            ).fetchall()
            for row in rows:
                for value in row:
                    if isinstance(value, (bytes, memoryview)):
                        payload = bytes(value)
                        if table == "objects" and positive_run_id.encode() in payload:
                            cas_positive_control = True
                    elif isinstance(value, str):
                        payload = value.encode()
                    elif isinstance(value, (dict, list)):
                        payload = json.dumps(value, ensure_ascii=False).encode()
                    else:
                        continue
                    for sentinel in sentinels:
                        if sentinel.encode() in payload:
                            hits.append((table, sentinel))
    if not cas_positive_control:
        raise AssertionError("isolated Harness CAS positive control not observed")
    return hits


class PostgresAgentRunCase:
    """Test-only adaptation of historical root-shaped cases to the PG public API."""

    def set_up_pg(self) -> None:
        manager = isolated_harness_schema()
        self.pg_dsn, self.pg_schema = manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)
        self.native_workspace_claims = FakeNativeWorkspaceClaimRegistry()

    def create_pg(self, _historical_root: Path, contract, adapter_factory, **options):
        options.setdefault("workspace_claim_client", self.native_workspace_claims)
        return HarnessAgentRun.create(
            self.pg_dsn, self.pg_schema, contract, adapter_factory, **options
        )

    def open_pg(self, _historical_root: Path, harness_run_id, adapter_factory, **options):
        options.setdefault("workspace_claim_client", self.native_workspace_claims)
        return HarnessAgentRun.open(
            self.pg_dsn, self.pg_schema, harness_run_id, adapter_factory, **options
        )


class FakeNativeWorkspaceClaimClient:
    """Unit-test-only native tool double. NOT an authority or production fallback.

    Existing Gateway composition tests need a separate Workspace physical-pin
    transport now that unprotected Run birth correctly fails closed.
    """

    def __init__(self):
        self._claim = None

    def call_tool(self, name, args):
        from anc_canonical import canonical_digest

        if name == "workspace.get":
            return False, {
                "workspaceId": args["workspaceId"],
                "sourceStateDigest": canonical_digest({"testNative": args["workspaceId"]}),
            }
        if name == "workspace.claim.get":
            if self._claim is None:
                return True, {"error": {"code": "WORKSPACE_NOT_FOUND",
                                        "commitState": "not_committed"}}
            return False, dict(self._claim)
        if name == "workspace.claim.reserve":
            if self._claim is None:
                self._claim = {
                    "schemaVersion": 1,
                    "claimId": "wclaim-test-double",
                    "workspaceId": args["workspaceId"],
                    "runRef": args["runRef"],
                    "clientRequestId": args["clientRequestId"],
                    "storeRoot": "/test/native-workspace-store",
                    "sourceStateDigestAtReserve": args["expectedSourceStateDigest"],
                    "state": "held",
                }
            return False, dict(self._claim)
        if name == "workspace.claim.release":
            if self._claim is None:
                raise AssertionError("native claim absent")
            self._claim["state"] = "released"
            return False, dict(self._claim)
        raise AssertionError(f"unexpected native workspace claim call: {name}")


class FakeNativeWorkspaceClaimRegistry:
    """One fake Runtime registry per consumer test, with separate Run keys."""

    def __init__(self):
        self._claims = {}

    def call_tool(self, name, args):
        if name == "workspace.get":
            return FakeNativeWorkspaceClaimClient().call_tool(name, args)
        key = args["clientRequestId"]
        if name == "workspace.claim.reserve":
            self._claims.setdefault(key, FakeNativeWorkspaceClaimClient())
        if key not in self._claims:
            return FakeNativeWorkspaceClaimClient().call_tool(name, args)
        return self._claims[key].call_tool(name, args)


@unittest.skipUnless(os.environ.get("HARNESS_PG_TEST_DSN"), "real PG DSN not supplied")
class PostgresHarnessStoreCase(unittest.TestCase):
    def bind_run(self, run):
        from ordivon_harness.ordivon.run_continuity import EventSourcedRunContinuity
        from tests.run_fixtures import MutableClock, provider_state

        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(provider_state())
        return clock, continuity

    def setUp(self) -> None:
        self.dsn = os.environ["HARNESS_PG_TEST_DSN"]
        self.schema = "hpg_" + uuid.uuid4().hex[:18]
        self.store = PostgresHarnessStore(self.dsn, schema=self.schema, initialize=True)
        self.addCleanup(self._cleanup_db)

    def _cleanup_db(self) -> None:
        self.store.close()
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema)))
