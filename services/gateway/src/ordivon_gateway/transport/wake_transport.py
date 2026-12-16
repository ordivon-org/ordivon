"""One bounded transport consumer for the private Runtime SQL contract."""

import asyncio
import fcntl
import logging
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from psycopg import AsyncConnection, Error, OperationalError, errors
from psycopg.rows import dict_row

from .mcp_events import EventBridge, TransportUnavailable, deliver_claim
from .wake_owner_client import WakeOwnerClient, WakeOwnerEndpoint

_log = logging.getLogger(__name__)
type Database = tuple[str, int, str, str]
_UNQUALIFIED = (
    ValueError,
    errors.UndefinedFunction,
    errors.InsufficientPrivilege,
    errors.InvalidSchemaName,
)


async def _has_limited_role(db: AsyncConnection, schema: str) -> bool:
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
    return (await result.fetchone())["limited"] is True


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
        if not await _has_limited_role(db, schema):
            raise ValueError("pilot requires a transport-only role")
        return db
    except BaseException:
        await db.close()
        raise


async def dispatch(bridge: EventBridge, db: AsyncConnection | WakeOwnerClient) -> str:
    if isinstance(db, WakeOwnerClient):
        return await _dispatch(bridge, db.claim, db.current, db.finish)

    async def claim():
        return await (await db.execute("SELECT * FROM wake_pilot_claim(2)")).fetchone()

    async def current(binding):
        check = await db.execute("SELECT wake_pilot_current(%s,%s) AS ok", binding)
        return (await check.fetchone())["ok"] is True

    async def finish(binding, outcome: str) -> bool:
        result = await db.execute("SELECT wake_pilot_finish(%s,%s,%s) AS ok", (*binding, outcome))
        return (await result.fetchone())["ok"] is True

    return await _dispatch(bridge, claim, current, finish)


async def _dispatch(bridge: EventBridge, claim, check_current, finish) -> str:
    # Both native transport bindings share the one durable effect sequence.
    if not await bridge.subscribed():
        return "idle"
    row = await claim()
    if row is None:
        return "idle"
    binding = row["event_id"], row["lease_token"]

    async def current() -> bool:
        return await check_current(binding)

    async def begin_send() -> bool:
        return await finish(binding, "send_started")

    # Both claim and send fence are committed before the POST. Never keep a
    # transaction open across a webhook or PDP call, even on cancellation.
    async with asyncio.timeout(45):
        outcome = await deliver_claim(bridge, row, current, begin_send=begin_send)
    if outcome == "fenced":
        return outcome
    try:
        settled = await finish(binding, outcome)
    except (OperationalError, ConnectionError, TimeoutError) as error:
        sqlstate = error.sqlstate if isinstance(error, OperationalError) else None
        if outcome == "accepted" and (
            sqlstate is None or sqlstate.startswith("08") or sqlstate in ("57P01", "57P02", "57P03")
        ):
            # The callback ACK is known; a lost SQL reply says nothing about commit.
            # The caller still owns connection retirement and backoff.
            with suppress(Exception):
                _log.warning(
                    "wake transport: http_ack_observed settlement_reply_unknown connection_degraded"
                )
        raise
    if not settled:
        # A real callback ACK is still evidence even if the local lease or
        # Topic generation no longer admits recording it.
        return "transport_ack_unsettled" if outcome == "accepted" else "fenced"
    return outcome


async def _recheck_transport(db: AsyncConnection, schema: str) -> TransportUnavailable | None:
    # One existing qualification query on the captured connection. This
    # admission-time read neither acquires the Bridge lock nor claims a row.
    standing: TransportUnavailable = "unqualified"
    try:
        async with asyncio.timeout(3):
            if await _has_limited_role(db, schema):
                return None
    except _UNQUALIFIED:
        pass
    except Error, OSError, TimeoutError:
        standing = "unavailable"
    with suppress(Error, OSError, TimeoutError):
        await db.close()
    return standing


@asynccontextmanager
async def worker(bridge: EventBridge, config: Database | WakeOwnerEndpoint, directory: Path):
    """The MCP HTTP manager enters lifespan once; crash recovery belongs to PG."""
    lock = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        async def serve():
            db = None
            try:
                while True:
                    try:
                        if db is None or db.closed:
                            bridge.transport_degraded("unavailable")
                            if isinstance(db, WakeOwnerClient):
                                with suppress(Exception):
                                    await db.close()
                            db = None
                            if isinstance(config, WakeOwnerEndpoint):
                                db = await WakeOwnerClient.connect(config)
                                bridge.transport_qualified(db.recheck)
                            else:
                                db = await connect(config)

                                async def still_ready(qualified=db, schema=config[3]):
                                    return await _recheck_transport(qualified, schema)

                                bridge.transport_qualified(still_ready)
                            with suppress(Exception):
                                _log.info("wake transport readiness: ready")
                        result = await dispatch(bridge, db)
                    except Exception as error:
                        unqualified = db is None and isinstance(error, _UNQUALIFIED)
                        bridge.transport_degraded("unqualified" if unqualified else "unavailable")
                        # No raw URL, row, credentials, token or PG diagnostics.
                        with suppress(Exception):
                            _log.warning("wake transport unavailable: %s", type(error).__name__)
                        if db is not None:
                            with suppress(Error, OSError, TimeoutError):
                                await db.close()
                            db = None
                        await asyncio.sleep(5)
                    else:
                        if result != "idle":
                            _log.info("wake transport: %s", result)
                        await asyncio.sleep(1 if result == "idle" else 0.25)
            finally:
                bridge.transport_degraded("unavailable")
                if db is not None:
                    with suppress(Error, OSError, TimeoutError):
                        await db.close()

        async with asyncio.TaskGroup() as group:
            task = group.create_task(serve())
            try:
                yield
            finally:
                task.cancel()
    finally:
        os.close(lock)
