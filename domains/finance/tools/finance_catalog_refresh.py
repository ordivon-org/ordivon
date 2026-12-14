"""Scheduled Finance catalog refresh job. No query-facing interfaces."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from finance_catalog_model import ROUTES, Source
from finance_catalog_source import FetchError, fetch_source
from finance_catalog_state import (
    Partition,
    Snapshot,
    begin,
    catalog_health,
    due,
    finish,
    source_statuses,
)
from finance_catalog_store import catalog_path, publish, read_snapshot, writer_lock


def tick(path: Path, *, fetch=fetch_source, clock=lambda: datetime.now(UTC)) -> Snapshot:
    with writer_lock(path):
        snapshot, storage = read_snapshot(path)
        if storage == "UNREADABLE":
            raise RuntimeError("catalog state is unreadable")
        if storage == "CORRUPT":
            print(json.dumps({"event": "CATALOG_REBUILD", "previous_storage": storage}), flush=True)
        now = clock()
        if snapshot.provider_gate_until is not None:
            if now < snapshot.provider_gate_until:
                return snapshot
            snapshot.provider_gate_until = None
        pending = [s for s in ROUTES if due(snapshot.partitions.get(s, Partition()), now)]
        if not pending:
            return snapshot
        for source in pending:
            snapshot.partitions[source] = begin(snapshot.partitions.get(source, Partition()), now)
        publish(path, snapshot)

        def load(source: Source) -> Partition:
            part = snapshot.partitions[source]
            try:
                data, admission = fetch(source)
            except FetchError as exc:
                return finish(
                    part,
                    clock(),
                    exc.admission,
                    problem=exc.problem,
                    http_status=exc.http_status,
                    retry_after_seconds=exc.retry_after_seconds,
                )
            return finish(part, clock(), admission, data=data, http_status=200)

        with ThreadPoolExecutor(max_workers=len(pending)) as executor:
            completed = list(executor.map(load, pending))
        snapshot.partitions.update(zip(pending, completed, strict=True))
        snapshot.provider_gate_until = max(
            (part.next_due_at for part in completed if part.last_problem == "RATE_LIMIT"),
            default=None,
        )
        publish(path, snapshot)
        return snapshot


if __name__ == "__main__":
    snapshot = tick(catalog_path())
    sources = source_statuses(snapshot, datetime.now(UTC))
    print(
        json.dumps(
            {
                "event": "CATALOG_TICK",
                "health": catalog_health(sources),
                "sources": [status.model_dump(mode="json") for status in sources],
            }
        ),
        flush=True,
    )
