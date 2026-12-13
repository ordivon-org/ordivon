"""Unsigned USD-M individual market trades. First local receipt is immutable per symbol and id."""

import hashlib
import json
import logging
import shutil
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor
from concurrent.futures import wait as wait_jobs
from contextlib import closing
from decimal import InvalidOperation
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal, TypedDict
from urllib.parse import urlencode

from ordivon_capital.markets.equity_perp_paper_feed import AUTHORITY
from ordivon_capital.markets.equity_perp_product import number, require
from ordivon_capital.markets.paper_network_binding import load_public_binding
from ordivon_capital.markets.usdm_public import BINDING, DISK_RESERVE, SYMBOLS, valid_symbol

N = 10**9
REQUEST_INTERVAL_NS = N // 2
PERIOD = 5
STALE = 20
WEIGHT_FLOOR = 2000
DB = "prints.sqlite"
LOG = logging.getLogger(__name__)


class PollDiagnostics(TypedDict):
    lastPollIntervalMs: int | None
    crossPageGapCount: int
    lastCrossPageFirstId: int | None
    lastCrossPageLastId: int | None
    lastCrossPageKind: Literal["RESUMED", "FULL_PAGE", "SHORT_PAGE"] | None
    lastPageInternalMissingIds: int
    resumeCount: int
    lastPageResumed: bool


def _empty_diagnostics() -> PollDiagnostics:
    return PollDiagnostics(
        lastPollIntervalMs=None,
        crossPageGapCount=0,
        lastCrossPageFirstId=None,
        lastCrossPageLastId=None,
        lastCrossPageKind=None,
        lastPageInternalMissingIds=0,
        resumeCount=0,
        lastPageResumed=False,
    )


def _space(root: Path) -> bool:
    return shutil.disk_usage(root).free > DISK_RESERVE + (16 << 20)


def _open(root: Path, symbols: Iterable[str] = SYMBOLS) -> sqlite3.Connection:
    db = sqlite3.connect(root / DB, timeout=2)
    db.row_factory = sqlite3.Row
    try:
        db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS ticks(
          symbol TEXT NOT NULL,id INTEGER NOT NULL,received INTEGER NOT NULL,
          origin TEXT NOT NULL,body TEXT NOT NULL,PRIMARY KEY(symbol,id)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS ticks_by_receipt ON ticks(symbol,received,id);
        CREATE TABLE IF NOT EXISTS stream(
          symbol TEXT PRIMARY KEY,firstId INTEGER,lastId INTEGER,lastTradeMs INTEGER,
          count INTEGER NOT NULL DEFAULT 0,backfillCount INTEGER NOT NULL DEFAULT 0,
          lastPollNs INTEGER NOT NULL DEFAULT 0,nextPollNs INTEGER NOT NULL DEFAULT 0,
          weight1m INTEGER,failures INTEGER NOT NULL DEFAULT 0,state TEXT NOT NULL DEFAULT 'STARTING'
        );
        CREATE TABLE IF NOT EXISTS print_metrics(
            symbol TEXT PRIMARY KEY,paused INTEGER NOT NULL DEFAULT 0,
            lastPollIntervalMs INTEGER,crossPageGapCount INTEGER NOT NULL DEFAULT 0,
            lastCrossPageFirstId INTEGER,lastCrossPageLastId INTEGER,lastCrossPageKind TEXT,
            lastPageInternalMissingIds INTEGER NOT NULL DEFAULT 0,
            resumeCount INTEGER NOT NULL DEFAULT 0,lastPageResumed INTEGER NOT NULL DEFAULT 0
        );
        INSERT OR IGNORE INTO print_metrics(symbol) SELECT symbol FROM stream;
        CREATE TABLE IF NOT EXISTS print_polls(
            symbol TEXT NOT NULL,received INTEGER NOT NULL,prior INTEGER NOT NULL,
            highId INTEGER NOT NULL,pageHigh INTEGER NOT NULL,added INTEGER NOT NULL,
            resumed INTEGER NOT NULL,failed INTEGER NOT NULL,
            PRIMARY KEY(symbol,received)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS poll_gate(
            gate INTEGER PRIMARY KEY CHECK (gate=1),
            nextRequestNs INTEGER NOT NULL, blockUntilNs INTEGER NOT NULL, reason TEXT NOT NULL
        );
        """)
        with db:
            # Carry a pre-upgrade provider hold to symbols not present at startup.
            db.execute(
                """INSERT OR IGNORE INTO poll_gate
                SELECT 1,0,nextPollNs,state FROM stream WHERE state IN
                    ('IP_BANNED','RATE_LIMITED','WEIGHT_BACKOFF') OR weight1m>=?
                ORDER BY nextPollNs DESC LIMIT 1""",
                (WEIGHT_FLOOR,),
            )
            db.execute("INSERT OR IGNORE INTO poll_gate VALUES(1,0,0,'STARTING')")
            _subscribe(db, symbols)
        return db
    except Exception:
        db.close()
        raise


def _subscribe(db: sqlite3.Connection, symbols: Iterable[str]) -> None:
    names = frozenset(symbols)
    require(all(valid_symbol(s) for s in names), "INVALID_SYMBOL")
    now = time.time_ns()
    db.executemany(
        """INSERT OR IGNORE INTO stream(symbol,nextPollNs,state)
        SELECT ?,blockUntilNs,CASE WHEN blockUntilNs>? THEN reason ELSE 'STARTING' END
        FROM poll_gate WHERE gate=1""",
        ((s, now) for s in names),
    )
    db.executemany("INSERT OR IGNORE INTO print_metrics(symbol) VALUES(?)", ((s,) for s in names))


def _ro(root: Path) -> sqlite3.Connection:
    uri = (root / DB).resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    return db


def status(root: Path, symbols: Iterable[str] | None = None) -> dict[str, dict]:
    exists = (root / DB).exists()
    names = frozenset(symbols) if symbols is not None else (() if exists else SYMBOLS)
    require(all(valid_symbol(s) for s in names), "INVALID_SYMBOL")
    out = {
        s: dict(
            count=0,
            backfillCount=0,
            lastId=None,
            firstId=None,
            lastPollNs=0,
            lastTradeMs=None,
            gaps=0,
            nextPollNs=0,
            weight1m=None,
            failures=0,
            state="UNINITIALIZED",
            **_empty_diagnostics(),
        )
        for s in sorted(names)
    }
    try:
        if exists:
            with closing(_ro(root)) as db:
                db.execute("BEGIN")
                has_metrics = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='print_metrics'"
                ).fetchone()
                rows = db.execute(
                    "SELECT * FROM stream LEFT JOIN print_metrics USING(symbol)"
                    if has_metrics
                    else "SELECT * FROM stream"
                )
                for r in rows:
                    if symbols is not None and r["symbol"] not in out:
                        continue
                    d = {**_empty_diagnostics(), **dict(r)}
                    d.pop("paused", None)
                    d["lastPageResumed"] = bool(d["lastPageResumed"])
                    out[d.pop("symbol")] = d
                    d["gaps"] = d["lastId"] - d["firstId"] + 1 - d["count"] if d["count"] else 0
                    now = time.time_ns()
                    if d["lastPollNs"] > now:
                        d["state"] = "CLOCK_REGRESSION"
                    elif d["state"] == "OK":
                        if d["gaps"]:
                            d["state"] = "ID_GAP"
                        elif now - d["lastPollNs"] > STALE * N:
                            d["state"] = "STALE"
                    elif d["nextPollNs"] and now > d["nextPollNs"] + STALE * N:
                        d["state"] = "STALE"
        if root.exists() and not _space(root):
            for d in out.values():
                d["state"] = "DISK_RESERVE"
    except OSError, sqlite3.Error:
        for d in out.values():
            d["state"] = "STORAGE_ERROR"
    return out


def read(
    root: Path, symbol: str, start_ns: int, end_ns: int, limit: int, after_id: int | None = None
) -> list[dict]:
    require(
        valid_symbol(symbol)
        and all(type(v) is int for v in (start_ns, end_ns, limit))
        and 0 <= start_ns < end_ns <= 2**63 - 1
        and 1 <= limit <= 10000
        and (after_id is None or type(after_id) is int and 0 <= after_id < 2**63),
        "INVALID_WINDOW",
    )
    if not (root / DB).exists():
        return []
    with closing(_ro(root)) as db:
        rows = db.execute(
            """SELECT received,origin,body FROM ticks
            WHERE symbol=? AND received>=? AND received<? AND (received>? OR id>?) ORDER BY received,id LIMIT ?""",
            (symbol, start_ns, end_ns, start_ns, -1 if after_id is None else after_id, limit),
        )
        return [
            dict(
                json.loads(r["body"]), symbol=symbol, received_ns=r["received"], origin=r["origin"]
            )
            for r in rows
        ]


def _diagnose(
    db: sqlite3.Connection, previous: sqlite3.Row, received: int, ids: list[int] | None = None
) -> bool:
    """Record ID discontinuities, not inferred missing fills. None reuses the identical page."""
    s = previous["symbol"]
    prior = previous["lastPollNs"]
    interval = (received - prior) // 1_000_000 if prior else None
    paused = db.execute("SELECT paused FROM print_metrics WHERE symbol=?", (s,)).fetchone()[0]
    resumed = bool(paused and prior)
    first = last = kind = internal = None
    if ids:
        internal = ids[-1] - ids[0] + 1 - len(ids)
        high = previous["lastId"]
        if high is not None and ids[0] > high + 1:
            first, last = high + 1, ids[0] - 1
            kind = "RESUMED" if resumed else "FULL_PAGE" if len(ids) == 1000 else "SHORT_PAGE"
    db.execute(
        """UPDATE print_metrics SET paused=0,
        lastPollIntervalMs=?,lastPageResumed=?,resumeCount=resumeCount+?,
        lastPageInternalMissingIds=coalesce(?,lastPageInternalMissingIds),
        crossPageGapCount=crossPageGapCount+?,
        lastCrossPageFirstId=coalesce(?,lastCrossPageFirstId),
        lastCrossPageLastId=coalesce(?,lastCrossPageLastId),
        lastCrossPageKind=coalesce(?,lastCrossPageKind) WHERE symbol=?""",
        (interval, resumed, resumed, internal, kind is not None, first, last, kind, s),
    )
    return resumed


def _record_poll(
    db: sqlite3.Connection,
    previous: sqlite3.Row,
    received: int,
    high: int,
    page_high: int,
    added: int,
    resumed: bool,
) -> None:
    # Keep the heartbeat even for identical pages. A timestamp collision cannot
    # establish ordering, so retain all additions and invalidate the interval.
    db.execute(
        """INSERT INTO print_polls VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(symbol,received) DO UPDATE SET
        highId=excluded.highId,pageHigh=excluded.pageHigh,
        added=added+excluded.added,resumed=max(resumed,excluded.resumed),failed=1""",
        (
            previous["symbol"],
            received,
            previous["lastPollNs"],
            high,
            page_high,
            added,
            resumed,
            previous["failures"] > 0,
        ),
    )


def _store(
    db: sqlite3.Connection,
    s: str,
    rows: list[dict],
    received: int,
    weight: int | None,
    *,
    started: int | None = None,
) -> None:
    require(
        valid_symbol(s) and isinstance(rows, list) and 0 < len(rows) <= 1000,
        "INVALID_RECENT_TRADES",
    )
    ticks = {}
    times = {}
    for r in rows:
        i = r["id"]
        require(
            type(i) is int
            and 0 <= i < 2**63
            and type(r["time"]) is int
            and 0 < r["time"] < 2**63
            and number(r["price"]) > 0
            and number(r["qty"]) > 0
            and number(r["quoteQty"]) >= 0
            and type(r["isBuyerMaker"]) is bool
            and type(r.get("isRPITrade", False)) is bool,
            "INVALID_TRADE",
        )
        body = json.dumps(r, sort_keys=True, separators=(",", ":"), allow_nan=False)
        require(ticks.setdefault(i, body) == body, "ID_CONFLICT")
        times[i] = r["time"]
    ids = sorted(ticks)
    with db:
        db.execute("BEGIN IMMEDIATE")
        st = db.execute("SELECT * FROM stream WHERE symbol=?", (s,)).fetchone()
        require(st is not None, "UNREGISTERED_SYMBOL")
        require(0 < received and st["lastPollNs"] <= received, "CLOCK_REGRESSION")
        have = {
            row[0]: row[1]
            for row in db.execute(
                f"SELECT id,body FROM ticks WHERE symbol=? AND id IN ({','.join('?' for _ in ids)})",
                (s, *ids),
            )
        }
        first = st["firstId"]
        high = st["lastId"]
        last_ms = st["lastTradeMs"]
        resumed = _diagnose(db, st, received, ids)
        delayed = resumed or received - st["lastPollNs"] > STALE * N or st["failures"] > 0
        new = []
        for i in ids:
            if i in have:
                require(have[i] == ticks[i], "ID_CONFLICT")
                continue
            if high is None:
                origin = "BOOTSTRAP"
            elif delayed or i <= high or i > high + 1:
                # Mark the whole suffix after any forward gap as catch-up.
                delayed = delayed or i > high + 1
                origin = "BACKFILL"
            else:
                origin = "POLL"
            new.append((s, i, received, origin, ticks[i]))
            if high is not None:
                high = max(i, high)
        if st["lastId"] is None or ids[-1] > st["lastId"]:
            last_ms = times[ids[-1]]
        high = high if high is not None else ids[-1]
        first = min(ids[0], first) if first is not None else ids[0]
        db.executemany("INSERT INTO ticks VALUES(?,?,?,?,?)", new)
        _record_poll(db, st, received, high, ids[-1], len(new), resumed)
        db.execute(
            """UPDATE stream SET firstId=?,lastId=?,lastTradeMs=?,count=count+?,backfillCount=backfillCount+?,
            lastPollNs=?,nextPollNs=?,weight1m=?,failures=0,state='OK' WHERE symbol=?""",
            (
                first,
                high,
                last_ms,
                len(new),
                sum(r[3] != "POLL" for r in new),
                received,
                max(received, (received if started is None else started) + PERIOD * N),
                weight,
                s,
            ),
        )
        if weight is not None and weight >= WEIGHT_FLOOR:
            _hold(db, "WEIGHT_BACKOFF", received + 62 * N)


def _hold(db: sqlite3.Connection, reason: str, until: int) -> None:
    db.execute(
        """UPDATE poll_gate SET reason=?,blockUntilNs=?
        WHERE gate=1 AND blockUntilNs<=?""",
        (reason, until, until),
    )
    db.execute("""UPDATE stream SET state=(SELECT reason FROM poll_gate WHERE gate=1),
        nextPollNs=max(nextPollNs,(SELECT blockUntilNs FROM poll_gate WHERE gate=1))""")


def _failure(
    db: sqlite3.Connection, s: str, state: str, now: int, wait: int = 0, weight: int | None = None
) -> None:
    with db:
        n = db.execute("SELECT failures FROM stream WHERE symbol=?", (s,)).fetchone()[0]
        backoff = max(wait, min(60, PERIOD * 2 ** min(n, 4)))
        db.execute(
            """UPDATE stream SET state=?,failures=failures+1,nextPollNs=max(nextPollNs,?),weight1m=coalesce(?,weight1m)
           WHERE symbol=?""",
            (state, now + backoff * N, weight, s),
        )
        if state in ("RATE_LIMITED", "IP_BANNED") or (
            weight is not None and weight >= WEIGHT_FLOOR
        ):
            reason = state if state in ("RATE_LIMITED", "IP_BANNED") else "WEIGHT_BACKOFF"
            _hold(db, reason, now + max(62, backoff) * N)


def _retry_after(raw: str, default: int) -> int:
    if raw.isdigit() and len(raw) <= 9:
        return int(raw)
    try:
        return max(1, int(parsedate_to_datetime(raw).timestamp() - time.time()) + 1)
    except ValueError, TypeError, OverflowError:
        return default


def _fetch(s: str) -> tuple[int, dict[str, str], bytes]:
    require(valid_symbol(s), "INVALID_SYMBOL")
    proxy = load_public_binding(BINDING, (AUTHORITY,))["authorities"][AUTHORITY[0]]["proxy"]
    resp = subprocess.run(
        [
            "/usr/bin/curl",
            "-q",
            "-sS",
            "--compressed",
            "--noproxy",
            "",
            "--proxy",
            proxy,
            "--connect-timeout",
            "3",
            "--max-time",
            "6",
            "--max-filesize",
            "2000000",
            "--suppress-connect-headers",
            "-D",
            "-",
            "https://fapi.binance.com/fapi/v1/trades?" + urlencode({"symbol": s, "limit": 1000}),
        ],
        check=True,
        timeout=8,
        capture_output=True,
        env={},
    )
    headers, body = resp.stdout.split(b"\r\n\r\n", 1)
    lines = headers.decode("latin1").splitlines()
    code = int(lines[0].split()[1])
    parsed = {
        k.lower(): v.strip() for line in lines[1:] if ":" in line for k, v in [line.split(":", 1)]
    }
    return code, parsed, body


def _poll(
    db: sqlite3.Connection,
    s: str,
    root: Path,
    seen: dict[str, tuple[bytes, int, int]] | None = None,
) -> None:
    weight = None
    try:
        started = time.time_ns()
        code, headers, body = _fetch(s)
        now = time.time_ns()
        raw = headers.get("x-mbx-used-weight-1m", "")
        if raw.isdigit() and len(raw) <= 9:
            weight = int(raw)
        if code in (418, 429):
            wait = _retry_after(headers.get("retry-after", ""), 120 if code == 429 else 900)
            _failure(db, s, "RATE_LIMITED" if code == 429 else "IP_BANNED", now, wait, weight)
        elif code != 200:
            _failure(db, s, "HTTP_" + str(code), now, weight=weight)
        elif not _space(root):
            if weight is not None and weight >= WEIGHT_FLOOR:
                with db:
                    _hold(db, "WEIGHT_BACKOFF", now + 62 * N)
            return
        else:
            key = hashlib.sha256(body).digest()
            cached = seen.get(s) if seen is not None else None
            if cached is not None and cached[0] == key:
                # The same validated immutable response only changes the heartbeat.
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    previous = db.execute("SELECT * FROM stream WHERE symbol=?", (s,)).fetchone()
                    # Another writer may have changed this symbol since our
                    # cached page. Replay in that case to revalidate overlap.
                    if previous["lastPollNs"] != cached[1]:
                        db.rollback()
                        _store(db, s, json.loads(body), now, weight, started=started)
                        seen[s] = (key, now, cached[2])
                        return
                    resumed = _diagnose(db, previous, now)
                    _record_poll(db, previous, now, previous["lastId"], cached[2], 0, resumed)
                    updated = db.execute(
                        """UPDATE stream SET lastPollNs=?,nextPollNs=?,
                        weight1m=?,failures=0,state='OK' WHERE symbol=? AND lastPollNs<=?""",
                        (now, max(now, started + PERIOD * N), weight, s, now),
                    )
                    require(updated.rowcount == 1, "CLOCK_REGRESSION")
                    if weight is not None and weight >= WEIGHT_FLOOR:
                        _hold(db, "WEIGHT_BACKOFF", now + 62 * N)
                seen[s] = (key, now, cached[2])
            else:
                page = json.loads(body)
                _store(db, s, page, now, weight, started=started)
                if seen is not None:
                    seen[s] = (key, now, max(r["id"] for r in page))
    except OSError, subprocess.SubprocessError:
        _failure(db, s, "TRANSPORT_ERROR", time.time_ns())
    except RuntimeError:
        _failure(db, s, "PUBLIC_BINDING_INVALID", time.time_ns())
    except (
        KeyError,
        AttributeError,
        ValueError,
        TypeError,
        IndexError,
        OverflowError,
        InvalidOperation,
    ) as exc:
        reason = str(exc) if str(exc) in ("ID_CONFLICT", "CLOCK_REGRESSION") else "INVALID_RESPONSE"
        _failure(db, s, reason, time.time_ns(), weight=weight)


def _reserve(db: sqlite3.Connection, names: frozenset[str]) -> tuple[str | None, float]:
    if not names:
        return None, 1.0
    with db:
        db.execute("BEGIN IMMEDIATE")
        symbol, due = db.execute(
            f"""SELECT symbol,nextPollNs FROM stream
            WHERE symbol IN ({",".join("?" for _ in names)})
            ORDER BY nextPollNs,symbol LIMIT 1""",
            tuple(names),
        ).fetchone()
        gate = db.execute(
            "SELECT max(nextRequestNs,blockUntilNs) FROM poll_gate WHERE gate=1"
        ).fetchone()[0]
        now = time.time_ns()
        wait = max(due, gate) - now
        if wait > 0:
            return None, min(1.0, wait / N)
        # Reserve both clocks before sending. Restart cannot create a burst.
        db.execute(
            "UPDATE poll_gate SET nextRequestNs=? WHERE gate=1", (now + REQUEST_INTERVAL_NS,)
        )
        db.execute("UPDATE stream SET nextPollNs=? WHERE symbol=?", (now + PERIOD * N, symbol))
        return symbol, 0.0


def _work(root, symbol, seen):
    with closing(sqlite3.connect(root / DB, timeout=3)) as worker:
        worker.row_factory = sqlite3.Row
        worker.execute("PRAGMA synchronous=FULL")
        _poll(worker, symbol, root, seen)
        # A concurrent request may have received a ban while this request was in flight.
        with worker:
            worker.execute(
                """UPDATE stream SET state=(SELECT reason FROM poll_gate WHERE gate=1),
                nextPollNs=max(nextPollNs,(SELECT blockUntilNs FROM poll_gate WHERE gate=1))
                WHERE symbol=? AND (SELECT blockUntilNs FROM poll_gate WHERE gate=1)>?""",
                (symbol, time.time_ns()),
            )


def collect(
    root: Path, stop: threading.Event, active: Callable[[], frozenset[str]], parallelism: int = 1
) -> None:
    """One durable reservation clock shared across outstanding network requests."""
    require(1 <= parallelism <= 3, "INVALID_PARALLELISM")
    while not stop.is_set():
        try:
            root.mkdir(parents=True, exist_ok=True)
            if not _space(root):
                stop.wait(30)
                continue
            with closing(_open(root, ())) as db, ThreadPoolExecutor(parallelism) as pool:
                outstanding = {}
                names = frozenset(
                    r[0] for r in db.execute("SELECT symbol FROM print_metrics WHERE paused=0")
                )
                seen = {}
                while not stop.is_set() and _space(root):
                    current = frozenset(active())
                    for s, future in list(outstanding.items()):
                        if future.done():
                            future.result()
                            del outstanding[s]
                    if outstanding and (current != names or len(outstanding) >= parallelism):
                        wait_jobs(
                            list(outstanding.values()), timeout=0.25, return_when=FIRST_COMPLETED
                        )
                        continue
                    if current != names:
                        with db:
                            db.executemany(
                                "UPDATE print_metrics SET paused=1 WHERE symbol=?",
                                ((s,) for s in names - current),
                            )
                            _subscribe(db, current - names)
                        seen = {s: key for s, key in seen.items() if s in current}
                        names = current
                    symbol, wait = _reserve(db, names.difference(outstanding))
                    if symbol is None:
                        stop.wait(wait)
                        continue
                    started = time.monotonic()
                    if parallelism == 1:
                        _poll(db, symbol, root, seen)
                    else:
                        outstanding[symbol] = pool.submit(_work, root, symbol, seen)
                    stop.wait(max(0, REQUEST_INTERVAL_NS / N - (time.monotonic() - started)))
                for future in outstanding.values():
                    future.result()
        except (OSError, sqlite3.Error) as exc:
            LOG.warning("USDM_PRINT_STORE_UNAVAILABLE %s", type(exc).__name__)
            stop.wait(10)
