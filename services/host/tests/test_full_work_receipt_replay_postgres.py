"""Full-format replay must attest the requested commit without a historical snapshot row."""

from __future__ import annotations

import asyncio
import os
import sys
from uuid import uuid4

import psycopg
import pytest
from jsonschema import Draft202012Validator
from mcp import Client, StdioServerParameters
from psycopg.types.json import Jsonb

from ordivon_host_v2.references.actor_store import ActorReferenceStore
from ordivon_host_v2.work_inputs import ActorKind, ActorRefInput


def test_default_work_receipt_recovery_through_sdk(subtests):
    dsn = os.environ.get("ORDIVON_HOST_V2_TEST_DSN")
    if not dsn:
        pytest.skip("requires a disposable Host PG")
    key = uuid4().hex
    work, actor = f"work:replay:{key}", f"actor:replay:{key}"
    ActorReferenceStore(dsn).declare_actor(
        ActorRefInput(actor_ref=actor, actor_kind=ActorKind.AGENT), client_request_id=key
    )

    transport = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from ordivon_host_v2.mcp_server import main; main()"],
        env={"ORDIVON_HOST_V2_DSN": dsn, "ORDIVON_HOST_V2_TRANSPORT": "stdio"},
    )

    async def run():
        args = {"workRef": work, "actorRef": actor}

        def snapshot(n):
            return {"objective": "receipt", "frontier": str(n)}

        create = {**args, "workKind": "test", "initialSnapshot": snapshot(1)}
        commit = {**args, "expectedRevision": 1, "snapshot": snapshot(2)}
        async with Client(transport, raise_exceptions=True) as sender:
            await sender.call_tool("work.create", create)
            original = (await sender.call_tool("work.snapshot.commit", commit)).structured_content
            later = (
                await sender.call_tool(
                    "work.snapshot.commit",
                    {**commit, "expectedRevision": 2, "snapshot": snapshot(3)},
                )
            ).structured_content
        assert original["revision"] == 2 and later["revision"] == 3
        with psycopg.connect(dsn) as conn:
            receipt_id, request_digest = conn.execute(
                "SELECT client_request_id,request_digest FROM command_receipts WHERE operation='work.snapshot.commit' "
                "AND response->>'workRef'=%s AND response->>'revision'='2'",
                (work,),
            ).fetchone()
            # Full receipts are self-contained after lawful retention.
            conn.execute("DELETE FROM work_snapshots WHERE work_ref=%s AND revision=2", (work,))

        async with Client(transport, raise_exceptions=False) as reader:
            tool = next(
                t for t in (await reader.list_tools()).tools if t.name == "work.snapshot.commit"
            )
            wire = Draft202012Validator(tool.output_schema)
            assert wire.is_valid(original)
            replayed = await reader.call_tool("work.snapshot.commit", commit)
            assert not replayed.is_error and replayed.structured_content == {
                **original,
                "admission": "existing",
            }
            for name, (wrong, shape_valid) in {
                "different actual commit": (later, True),
                "changed payload, old digest": ({**original, "snapshot": later["snapshot"]}, True),
                "changed declared outcome": ({**original, "state": "completed"}, True),
                "required timestamp absent": (
                    {k: v for k, v in original.items() if k != "updatedAt"},
                    False,
                ),
            }.items():
                with subtests.test(case=name):
                    assert wire.is_valid(wrong) is shape_valid
                    with psycopg.connect(dsn) as conn:
                        outer = conn.execute(
                            "UPDATE command_receipts SET response=%s WHERE client_request_id=%s "
                            "RETURNING client_request_id,operation,request_digest",
                            (Jsonb(wrong), receipt_id),
                        ).fetchone()
                        assert outer == (receipt_id, "work.snapshot.commit", request_digest)
                    result = await reader.call_tool("work.snapshot.commit", commit)
                    assert result.is_error, "a mismatched full receipt is not a successful retry"
            with psycopg.connect(dsn) as conn:
                conn.execute(
                    "UPDATE command_receipts SET response=%s WHERE client_request_id=%s",
                    (Jsonb(original), receipt_id),
                )
            last = await reader.call_tool("work.snapshot.commit", commit)
            assert last.structured_content == {**original, "admission": "existing"}
            current = await reader.call_tool("work.get", {"workRef": work})
            assert current.structured_content["revision"] == 3

    try:
        asyncio.run(run())
    finally:
        with psycopg.connect(dsn) as conn:
            conn.execute(
                "DELETE FROM command_receipts WHERE client_request_id=%s OR response->>'workRef'=%s",
                (key, work),
            )
            conn.execute("DELETE FROM work_snapshots WHERE work_ref=%s", (work,))
            conn.execute("DELETE FROM works WHERE work_ref=%s", (work,))
            conn.execute("DELETE FROM actor_refs WHERE actor_ref=%s", (actor,))
