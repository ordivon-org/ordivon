"""Agent cold re-entry: combine one Attention delta page with Topic cursor coordinates."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

import psycopg

from .attention_delta_queries import AttentionDeltaQueries
from .attention_reentry import project_reentry, reentry_topic_refs
from .collection_pagination import (
    COLLECTION_MAX_ITEMS,
    DEFAULT_COLLECTION_MAX_BYTES,
    validate_max_bytes,
)
from .errors import InvalidArgumentError
from .postgres_bounds import HOST_WIRE_INT_MAX
from .references.actor_refs import ActorReferenceLookup
from .topic_cursor_records import list_topic_cursors_in_tx


class AttentionReentryQueries:
    """Compose Delta and Topic cursors inside one owned read-only snapshot."""

    def __init__(
        self,
        connect: Callable[[], AbstractContextManager[psycopg.Connection[dict[str, Any]]]],
    ) -> None:
        self._connect = connect
        self._delta = AttentionDeltaQueries(connect)

    def reentry(
        self,
        actor_ref: str,
        *,
        after_sequence: int | None = None,
        limit: int = 100,
        max_bytes: int = DEFAULT_COLLECTION_MAX_BYTES,
    ) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= COLLECTION_MAX_ITEMS:
            raise InvalidArgumentError("limit must be in [1,500]")
        validate_max_bytes(max_bytes)
        if after_sequence is not None and (
            type(after_sequence) is not int or not 0 <= after_sequence <= HOST_WIRE_INT_MAX
        ):
            raise InvalidArgumentError("after_sequence must be non-negative integer within JSON safe integer range")
        # Cursor, events, and topic resume cursors come from one MVCC snapshot.
        with self._connect() as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            ActorReferenceLookup._require_actor(conn, actor_ref)
            if after_sequence is None:
                row = conn.execute(
                    "SELECT cursor FROM attention_cursors WHERE actor_ref=%s", (actor_ref,)
                ).fetchone()
                after_sequence = 0 if row is None else int(row["cursor"])

            # The delta SQL is an expensive multi-source query. Its bounded
            # event page is already ordered. Trimming a prefix for the re-entry
            # response budget must not re-run that query or change snapshots.
            delta = self._delta._delta_in_tx(
                conn, actor_ref, after_sequence=after_sequence,
                limit=limit, max_bytes=max_bytes,
            )
            topic_refs = reentry_topic_refs(delta["events"])
            cursors = list_topic_cursors_in_tx(
                conn, actor_ref=actor_ref, topic_refs=topic_refs
            )
            return project_reentry(
                delta,
                actor_ref=actor_ref,
                after_sequence=after_sequence,
                cursors=cursors,
                max_bytes=max_bytes,
            )
