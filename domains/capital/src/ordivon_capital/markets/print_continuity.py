"""Evidence about first local receipts, independent of venue completeness and fills."""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal, TypedDict

from ordivon_capital.markets import usdm_prints as prints
from ordivon_capital.markets.equity_perp_product import require
from ordivon_capital.markets.usdm_public import valid_symbol

MAX_SECONDS = 300
MAX_POLLS = 256
MAX_ROWS = 100_000
State = Literal[
    "CONTIGUOUS",
    "UNINITIALIZED",
    "NO_ANCHOR",
    "OPEN_END",
    "POLL_BREAK",
    "EMPTY",
    "CLOCK_REGRESSION",
    "ID_GAP",
    "OUT_OF_ORDER",
    "BACKFILL",
    "HEAD_MISMATCH",
    "LIMIT",
    "STORAGE_ERROR",
]
HeadState = Literal["UNKNOWN", "OK", "PAUSED", "STALE", "POLL_UNHEALTHY", "CLOCK_REGRESSION"]


class Certificate(TypedDict):
    symbol: str
    basis: Literal["LOCAL_FIRST_RECEIPT"]
    startNs: str
    endNs: str
    state: State
    headState: HeadState
    lastPollNs: str | None
    lifetimeMissingIds: int | None
    anchorNs: str | None
    anchorId: int | None
    throughNs: str | None
    count: int | None
    firstId: int | None
    lastId: int | None
    polls: int
    maxPollGapNs: str | None
    resumed: int
    backfilled: int
    outOfOrder: int
    missingIds: int | None
    recoveredIds: int | None
    recovery: Literal["NONE", "RECOVERED", "UNAVAILABLE", "UNKNOWN"]
    venueCompleteness: Literal["UNKNOWN"]
    financialWrites: Literal[False]


def _certified(a: int, h: int, n: int, edges: bool, chain: bool, late: int, delayed: int) -> bool:
    return edges and chain and n > 0 and h == a + n and late == delayed == 0


def _inspect(db: sqlite3.Connection, result: Certificate, start: int, end: int) -> State:
    symbol = result["symbol"]
    head = db.execute("SELECT * FROM stream WHERE symbol=?", (symbol,)).fetchone()
    if head is None or not head["lastPollNs"]:
        return "UNINITIALIZED"
    poll = head["lastPollNs"]
    result["lastPollNs"] = str(poll)
    result["lifetimeMissingIds"] = head["lastId"] - head["firstId"] + 1 - head["count"]
    if result["lifetimeMissingIds"] < 0:
        return "HEAD_MISMATCH"
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='print_polls'").fetchone():
        return "NO_ANCHOR"
    metric = db.execute("SELECT paused FROM print_metrics WHERE symbol=?", (symbol,)).fetchone()
    now = prints.time.time_ns()
    if poll > now:
        result["headState"] = "CLOCK_REGRESSION"
        if end > now + 1:
            return "CLOCK_REGRESSION"
    elif metric and metric[0]:
        result["headState"] = "PAUSED"
    elif now - poll > prints.STALE * prints.N:
        result["headState"] = "STALE"
    elif metric is None or head["failures"] or head["state"] != "OK":
        result["headState"] = "POLL_UNHEALTHY"
    else:
        result["headState"] = "OK"
    anchor = db.execute(
        "SELECT * FROM print_polls WHERE symbol=? AND received<? ORDER BY received DESC LIMIT 1",
        (symbol, start),
    ).fetchone()
    if anchor is None:
        return "NO_ANCHOR"
    a = anchor["highId"]
    prior = anchor["received"]
    result.update(anchorNs=str(prior), anchorId=a)
    if not db.execute(
        "SELECT 1 FROM ticks WHERE symbol=? AND id=? AND received<?", (symbol, a, start)
    ).fetchone():
        return "HEAD_MISMATCH"
    # The first success on or after end-1 closes the right edge. Never include
    # its IDs if the success falls in the next half-open receipt window.
    rows = db.execute(
        "SELECT * FROM print_polls WHERE symbol=? AND received>=? ORDER BY received LIMIT ?",
        (symbol, start, MAX_POLLS + 1),
    )
    high = a
    expected = max_gap = 0
    chain = anchor["pageHigh"] == a
    closed = False
    for index, row in enumerate(rows):
        if index >= MAX_POLLS:
            return "LIMIT"
        t = row["received"]
        if (
            t > poll
            or row["highId"] < high
            or row["highId"] > head["lastId"]
            or (t == poll and row["highId"] != head["lastId"])
        ):
            return "HEAD_MISMATCH"
        max_gap = max(max_gap, t - prior)
        result["resumed"] += row["resumed"]
        chain &= (
            prior == row["prior"]
            and not row["resumed"]
            and not row["failed"]
            and row["pageHigh"] == row["highId"]
        )
        result["throughNs"] = str(t)
        if t < end:
            expected += row["added"]
            result["polls"] += 1
            high = row["highId"]
        prior = t
        if t >= end - 1:
            closed = True
            break
    result["maxPollGapNs"] = str(max_gap) if result["throughNs"] else None
    chain &= max_gap <= prints.STALE * prints.N
    if not closed:
        return "OPEN_END"
    if expected > MAX_ROWS:
        return "LIMIT"

    ticks = db.execute(
        """SELECT id,origin FROM ticks INDEXED BY ticks_by_receipt
           WHERE symbol=? AND received>=? AND received<? ORDER BY received,id LIMIT ?""",
        (symbol, start, end, MAX_ROWS + 1),
    )
    peak, count, n = a, 0, 0
    for i, origin in ticks:
        if origin not in ("POLL", "BACKFILL") or i < 0:
            return "HEAD_MISMATCH"
        if not count:
            result["firstId"] = i
        count += 1
        result["lastId"] = i
        result["backfilled"] += origin == "BACKFILL"
        result["outOfOrder"] += i <= peak
        peak = max(peak, i)
        n += i > a
    if count != expected or high != peak:
        return "HEAD_MISMATCH"
    result["count"] = count
    missing = high - a - n
    result["missingIds"] = missing
    if missing == 0:
        result.update(recovery="NONE", recoveredIds=0)
    else:
        # Only a later public page can supply the original, exact raw IDs.
        # Cap read work even for an enormous numeric jump or long downtime.
        # The anchor is the largest ID before start. Thus every additional
        # unique row in (a, high] beyond n has its first receipt at/after end.
        observed = db.execute(
            """SELECT count(*) FROM (SELECT 1 FROM ticks
               WHERE symbol=? AND id>? AND id<=? ORDER BY id LIMIT ?)""",
            (symbol, a, high, MAX_ROWS + 1),
        ).fetchone()[0]
        if observed <= MAX_ROWS:
            result["recoveredIds"] = observed - n
            result["recovery"] = "RECOVERED" if observed - n == missing else "UNAVAILABLE"
    if _certified(a, high, n, closed, chain, result["outOfOrder"], result["backfilled"]):
        return "CONTIGUOUS"
    if not chain:
        return "POLL_BREAK"
    if result["outOfOrder"]:
        return "OUT_OF_ORDER"
    if missing:
        return "ID_GAP"
    return "BACKFILL" if count else "EMPTY"


def query(root: Path, symbol: str, start_ns: int, end_ns: int) -> Certificate:
    require(valid_symbol(symbol), "INVALID_SYMBOL")
    require(
        type(start_ns) is int
        and type(end_ns) is int
        and 0 <= start_ns < end_ns < 2**63
        and end_ns - start_ns <= MAX_SECONDS * prints.N,
        "INVALID_WINDOW",
    )
    result = Certificate(
        symbol=symbol,
        basis="LOCAL_FIRST_RECEIPT",
        startNs=str(start_ns),
        endNs=str(end_ns),
        state="UNINITIALIZED",
        headState="UNKNOWN",
        lastPollNs=None,
        lifetimeMissingIds=None,
        anchorNs=None,
        anchorId=None,
        throughNs=None,
        count=None,
        firstId=None,
        lastId=None,
        polls=0,
        maxPollGapNs=None,
        resumed=0,
        backfilled=0,
        outOfOrder=0,
        missingIds=None,
        recoveredIds=None,
        recovery="UNKNOWN",
        venueCompleteness="UNKNOWN",
        financialWrites=False,
    )
    try:
        if (root / prints.DB).is_file():
            with closing(prints._ro(root)) as db:
                db.execute("BEGIN")
                result["state"] = _inspect(db, result, start_ns, end_ns)
    except OSError, sqlite3.Error, TypeError, OverflowError:
        result["state"] = "STORAGE_ERROR"
    return result
