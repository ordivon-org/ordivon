"""One bounded transport consumer for the private Runtime SQL contract."""

import asyncio
import fcntl
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from psycopg import AsyncConnection, Error
from psycopg.rows import dict_row

from .mcp_events import EventBridge, deliver_claim

_log = logging.getLogger(__name__)
type Database = tuple[str, int, str, str]


async def connect(config: Database):
    socket, port, name, schema = config
    db = await AsyncConnection.connect(
        host=socket,
        port=port,
        dbname=name,
        user="ordivon_gateway_wake",
        autocommit=True,
        connect_timeout=3,
        row_factory=dict_row,
        options=f"-c search_path={schema},pg_temp -c statement_timeout=3000",
    )
    try:
        result = await db.execute(
            """
          SELECT current_schema()=%s AND inet_server_addr() IS NULL
            AND NOT has_schema_privilege(current_schema(),'CREATE')
            AND NOT EXISTS (
                SELECT FROM pg_class c
                WHERE c.relnamespace=current_schema()::regnamespace
                  AND c.relkind IN ('r','v','m','p','f')
                  AND (has_table_privilege(c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                     OR has_any_column_privilege(c.oid,'SELECT,INSERT,UPDATE,REFERENCES')))
            AND NOT EXISTS (
                SELECT FROM pg_proc p
                WHERE p.pronamespace=current_schema()::regnamespace
                  AND p.oid NOT IN ('wake_pilot_claim(integer)'::regprocedure,
                                    'wake_pilot_current(text,uuid)'::regprocedure,
                                    'wake_pilot_finish(text,uuid,text)'::regprocedure)
                  AND has_function_privilege(p.oid,'EXECUTE'))
            AND has_function_privilege('wake_pilot_claim(integer)','EXECUTE')
            AND has_function_privilege('wake_pilot_current(text,uuid)','EXECUTE')
            AND has_function_privilege('wake_pilot_finish(text,uuid,text)','EXECUTE')
            AS limited
        """,
            (schema,),
        )
        if not (await result.fetchone())["limited"]:
            raise ValueError("pilot requires a transport-only role")
        return db
    except BaseException:
        await db.close()
        raise


async def dispatch(bridge: EventBridge, db: AsyncConnection) -> str:
    # No consumer means no claim, no lease consumption and no permanent pause.
    if not await bridge.subscribed():
        return "idle"
    row = await (await db.execute("SELECT * FROM wake_pilot_claim(2)")).fetchone()
    if row is None:
        return "idle"
    binding = row["event_id"], row["lease_token"]

    async def current():
        check = await db.execute("SELECT wake_pilot_current(%s,%s) AS ok", binding)
        return (await check.fetchone())["ok"] is True

    async def finish(outcome: str) -> bool:
        result = await db.execute("SELECT wake_pilot_finish(%s,%s,%s) AS ok", (*binding, outcome))
        return (await result.fetchone())["ok"] is True

    async def begin_send() -> bool:
        return await finish("send_started")

    # Both claim and send fence are committed before the POST. Never keep a
    # transaction open across a webhook or PDP call, even on cancellation.
    async with asyncio.timeout(45):
        outcome = await deliver_claim(bridge, row, current, begin_send=begin_send)
    if outcome == "fenced":
        return outcome
    if not await finish(outcome):
        # A real callback ACK is still evidence even if the local lease or
        # Topic generation no longer admits recording it.
        return "transport_ack_unsettled" if outcome == "accepted" else "fenced"
    return outcome


@asynccontextmanager
async def worker(bridge: EventBridge, config: Database, directory: Path):
    """The MCP HTTP manager enters lifespan once; crash recovery belongs to PG."""
    lock = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            initial = await connect(config)
        except Error, OSError, ValueError, TimeoutError:
            raise RuntimeError("Cannot qualify isolated wake transport") from None

        async def serve():
            db = initial
            try:
                while True:
                    try:
                        if db.closed:
                            db = await connect(config)
                        result = await dispatch(bridge, db)
                    except Exception as error:
                        # No raw URL, row, credentials, token or PG diagnostics.
                        _log.warning("wake transport unavailable: %s", type(error).__name__)
                        await db.close()
                        await asyncio.sleep(5)
                    else:
                        if result != "idle":
                            _log.info("wake transport: %s", result)
                        await asyncio.sleep(1 if result == "idle" else 0.25)
            finally:
                await db.close()

        async with asyncio.TaskGroup() as group:
            task = group.create_task(serve())
            try:
                yield
            finally:
                task.cancel()
                await initial.close()
    finally:
        os.close(lock)
