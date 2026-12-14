"""Window-local continuity of received trade IDs. Venue completeness is unknown."""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal, TypedDict

from ordivon_capital.markets.equity_perp_product import require
from ordivon_capital.markets.usdm_prints import DB, STALE, N, _ro
from ordivon_capital.markets.usdm_public import valid_symbol

CoverageState = Literal[
    "CONTIGUOUS",
    "UNINITIALIZED",
    "STORAGE_ERROR",
    "CLOCK_REGRESSION",
    "POLL_UNHEALTHY",
    "STALE",
    "POLL_BREAK",
    "RECEIPT_GAP",
    "NO_ANCHOR",
    "EMPTY",
    "BOOTSTRAP",
    "BACKFILL",
    "OUT_OF_ORDER",
    "ID_GAP",
    "HEAD_MISMATCH",
]


class Coverage(TypedDict):
    state: CoverageState
    startNs: str
    endNs: str
    count: int
    missingIds: int
    bootstrapped: int
    backfilled: int
    outOfOrder: int
    firstId: int | None
    lastId: int | None
    anchorId: int | None
    maxReceiptGapMs: int | None
    venueCompleteness: Literal["UNKNOWN"]


def _empty(state: CoverageState) -> Coverage:
    return Coverage(
        state=state,
        startNs="0",
        endNs="0",
        count=0,
        missingIds=0,
        bootstrapped=0,
        backfilled=0,
        outOfOrder=0,
        firstId=None,
        lastId=None,
        anchorId=None,
        maxReceiptGapMs=None,
        venueCompleteness="UNKNOWN",
    )


def _window(db: sqlite3.Connection, symbol: str, seconds: int, now_ns: int) -> Coverage:
    head = db.execute("SELECT * FROM stream WHERE symbol=?", (symbol,)).fetchone()
    if head is None or not head["lastPollNs"]:
        return _empty("UNINITIALIZED")
    poll = head["lastPollNs"]
    if type(poll) is not int or not 0 < poll < 2**63 - 1:
        return _empty("HEAD_MISMATCH")
    if poll > now_ns:
        return _empty("CLOCK_REGRESSION")
    end = poll + 1
    start = max(0, end - seconds * N)
    result = _empty("UNINITIALIZED")
    result.update(startNs=str(start), endNs=str(end))
    metric = db.execute("SELECT * FROM print_metrics WHERE symbol=?", (symbol,)).fetchone()
    prior = db.execute(
        """SELECT received FROM ticks INDEXED BY ticks_by_receipt
        WHERE symbol=? AND received<? ORDER BY received DESC,id DESC LIMIT 1""",
        (symbol, start),
    ).fetchone()
    latest = db.execute(
        """SELECT received FROM ticks INDEXED BY ticks_by_receipt
        WHERE symbol=? ORDER BY received DESC,id DESC LIMIT 1""",
        (symbol,),
    ).fetchone()
    if not latest or latest[0] > poll:
        result["state"] = "HEAD_MISMATCH"
        return result
    rows = db.execute(
        """SELECT received,id,origin FROM ticks INDEXED BY ticks_by_receipt
        WHERE symbol=? AND received>=? AND received<? ORDER BY received,id""",
        (symbol, start, end),
    )
    ids = []
    last_ns = prior[0] if prior is not None else None
    max_gap = 0
    invalid = False
    for received, i, origin in rows:
        if type(i) is not int or i < 0 or type(received) is not int or received <= 0:
            return _empty("STORAGE_ERROR")
        if last_ns is not None:
            max_gap = max(max_gap, received - last_ns)
        last_ns = received
        result["bootstrapped"] += origin == "BOOTSTRAP"
        result["backfilled"] += origin == "BACKFILL"
        invalid |= origin not in ("BOOTSTRAP", "BACKFILL", "POLL")
        ids.append(i)
    if last_ns is not None:
        max_gap = max(max_gap, poll - last_ns)
        result["maxReceiptGapMs"] = max_gap // 1_000_000
    result["count"] = len(ids)

    # A late backfill can be the latest pre-window receipt yet below its high-water ID.
    # The largest pre-window ID must be among the largest len(ids)+1 IDs for this symbol.
    anchor = None
    if prior is not None:
        anchor = db.execute(
            """SELECT max(id) FROM (
            SELECT id,received FROM ticks WHERE symbol=? ORDER BY id DESC LIMIT ?
            ) WHERE received<?""",
            (symbol, len(ids) + 1, start),
        ).fetchone()[0]
        result["anchorId"] = anchor
    if ids:
        result.update(firstId=ids[0], lastId=ids[-1])
        base = anchor if anchor is not None else min(ids) - 1
        result["outOfOrder"] = sum(i <= j for i, j in zip(ids[1:], ids)) + int(ids[0] <= base)
        result["missingIds"] = max(0, max(ids) - base) - sum(i > base for i in ids)

    state: CoverageState
    if now_ns - poll > STALE * N:
        state = "STALE"
    elif metric is None or metric["paused"] or head["failures"] or head["state"] != "OK" or invalid:
        state = "POLL_UNHEALTHY"
    elif result["bootstrapped"]:
        state = "BOOTSTRAP"
    elif anchor is None:
        state = "NO_ANCHOR"
    elif not ids:
        state = "EMPTY"
    elif result["outOfOrder"]:
        state = "OUT_OF_ORDER"
    elif result["missingIds"]:
        state = "ID_GAP"
    elif result["backfilled"]:
        state = "BACKFILL"
    elif ids[-1] != head["lastId"]:
        state = "HEAD_MISMATCH"
    elif metric["lastPageResumed"] or (metric["lastPollIntervalMs"] or 0) > STALE * 1000:
        state = "POLL_BREAK"
    elif max_gap > STALE * N:
        state = "RECEIPT_GAP"
    else:
        state = "CONTIGUOUS"
    result["state"] = state
    return result


def coverage(root: Path, symbol: str, seconds: int, now_ns: int) -> Coverage:
    """Check the half-open receipt window ending one nanosecond after the last good poll."""
    require(valid_symbol(symbol), "INVALID_SYMBOL")
    require(
        type(seconds) is int and 1 <= seconds <= 300 and type(now_ns) is int and 0 < now_ns < 2**63,
        "INVALID_WINDOW",
    )
    try:
        if not (root / DB).is_file():
            return _empty("UNINITIALIZED")
        with closing(_ro(root)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            return _window(db, symbol, seconds, now_ns)
    except sqlite3.Error, OSError, TypeError, OverflowError:
        return _empty("STORAGE_ERROR")
