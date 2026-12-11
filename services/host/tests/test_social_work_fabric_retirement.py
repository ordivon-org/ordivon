"""Observe migration recovery boundaries and the current native catalog."""
from __future__ import annotations

import os
from pathlib import Path

import psycopg
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from mcp import Client

from ordivon_host_v2.mcp_server import build_server
from ordivon_host_v2.service import REQUIRED_SCHEMA_VERSION

ROOT = Path(__file__).parents[1]
RETIRED_TABLES = frozenset({"board_messages", "task_events", "checkpoints", "tasks", "news_publications"})
CURRENT_TABLES = frozenset({
    "actor_refs", "works", "work_snapshots", "work_relations",
    "spaces", "topics", "messages", "coordination_intents",
})


def test_historical_retirement_recovery_is_not_an_active_downgrade() -> None:
    # These are retained historical recovery facts, not active schema pins.
    migrations = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini")))
    for revision in ("0009", "0011"):
        migration = migrations.get_revision(revision)
        with pytest.raises(RuntimeError):
            migration.module.downgrade()


def test_current_host_surface_excludes_retired_tools() -> None:
    import asyncio

    async def observe():
        async with Client(build_server("postgresql://unused.invalid")) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert not any(name.startswith(("task.", "board.", "news.")) for name in names)
            assert {"work.create", "space.create", "topic.create", "message.post"} <= names

    asyncio.run(observe())


DSN = os.environ.get("ORDIVON_HOST_V2_TEST_DSN")


@pytest.mark.skipif(not DSN, reason="requires native disposable PostgreSQL")
@pytest.mark.usefixtures("host_test_db_ready")
def test_current_native_schema_has_no_retired_dependency() -> None:
    # Observe the current physical catalog, never a historical SQL spelling.
    # This test is read-only on the ordinary isolated Host qualification DB.
    assert DSN is not None
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT schema_version FROM host_v2_schema").fetchone() == (
            REQUIRED_SCHEMA_VERSION,
        )
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            f"{REQUIRED_SCHEMA_VERSION:04d}",
        )
        tables = {
            name for (name,) in conn.execute(
                "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname='public' AND c.relkind IN ('r','p')"
            )
        }
        assert CURRENT_TABLES <= tables
        assert RETIRED_TABLES.isdisjoint(tables)
        edges = set(conn.execute(
            "SELECT s.relname,t.relname FROM pg_constraint k "
            "JOIN pg_class s ON s.oid=k.conrelid JOIN pg_class t ON t.oid=k.confrelid "
            "JOIN pg_namespace n ON n.oid=s.relnamespace "
            "WHERE k.contype='f' AND n.nspname='public'"
        ))
        assert not any(target in RETIRED_TABLES for source, target in edges if source in CURRENT_TABLES)
        assert {("work_snapshots", "works"), ("topics", "spaces"), ("messages", "topics")} <= edges
