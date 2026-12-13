"""Unsigned USD-M individual market trades. First local receipt is immutable per symbol and id."""

import json
import logging
import shutil
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
from decimal import InvalidOperation
from email.utils import parsedate_to_datetime
from pathlib import Path

from ordivon_capital.markets.equity_perp_paper_feed import AUTHORITY
from ordivon_capital.markets.equity_perp_product import number, require
from ordivon_capital.markets.paper_network_binding import load_public_binding
from ordivon_capital.markets.usdm_public import BINDING, DISK_RESERVE, SYMBOLS

N = 10**9
PERIOD = 5
STALE = 20
WEIGHT_FLOOR = 2000
DB = "prints.sqlite"
LOG = logging.getLogger(__name__)


def _space(root: Path) -> bool:
    return shutil.disk_usage(root).free > DISK_RESERVE + (16 << 20)


def _open(root: Path) -> sqlite3.Connection:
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
        """)
        with db:
            db.executemany(
                "INSERT OR IGNORE INTO stream(symbol) VALUES(?)", [(s,) for s in SYMBOLS]
            )
        return db
    except Exception:
        db.close()
        raise


def _ro(root: Path) -> sqlite3.Connection:
    uri = (root / DB).resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    return db


def status(root: Path) -> dict[str, dict]:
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
        )
        for s in sorted(SYMBOLS)
    }
    try:
        if (root / DB).exists():
            with closing(_ro(root)) as db:
                for r in db.execute("SELECT * FROM stream"):
                    d = dict(r)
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
        symbol in SYMBOLS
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
        s in SYMBOLS and isinstance(rows, list) and 0 < len(rows) <= 1000, "INVALID_RECENT_TRADES"
    )
    ticks = {}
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
    ids = sorted(ticks)
    with db:
        db.execute("BEGIN IMMEDIATE")
        st = db.execute("SELECT * FROM stream WHERE symbol=?", (s,)).fetchone()
        require(st["lastPollNs"] <= received, "CLOCK_REGRESSION")
        have = {
            row[0]: row[1]
            for row in db.execute(
                "SELECT id,body FROM ticks WHERE symbol=? AND id BETWEEN ? AND ?",
                (s, ids[0], ids[-1]),
            )
        }
        first = st["firstId"]
        high = st["lastId"]
        last_ms = st["lastTradeMs"]
        delayed = received - st["lastPollNs"] > STALE * N or st["failures"] > 0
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
            last_ms = json.loads(ticks[ids[-1]])["time"]
        high = high if high is not None else ids[-1]
        first = min(ids[0], first) if first is not None else ids[0]
        db.executemany("INSERT INTO ticks VALUES(?,?,?,?,?)", new)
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
            db.execute(
                "UPDATE stream SET state='WEIGHT_BACKOFF',nextPollNs=max(nextPollNs,?)",
                (received + 62 * N,),
            )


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
            db.execute(
                "UPDATE stream SET state=?,nextPollNs=max(nextPollNs,?)",
                (state, now + max(62, backoff) * N),
            )


def _retry_after(raw: str, default: int) -> int:
    if raw.isdigit() and len(raw) <= 9:
        return int(raw)
    try:
        return max(1, int(parsedate_to_datetime(raw).timestamp() - time.time()) + 1)
    except ValueError, TypeError, OverflowError:
        return default


def _fetch(s: str) -> tuple[int, dict[str, str], bytes]:
    require(s in SYMBOLS, "INVALID_SYMBOL")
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
            f"https://fapi.binance.com/fapi/v1/trades?symbol={s}&limit=1000",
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


def _poll(db: sqlite3.Connection, s: str, root: Path) -> None:
    weight = None
    try:
        started = time.time_ns()
        code, headers, body = _fetch(s)
        now = time.time_ns()
        if not _space(root):
            return
        raw = headers.get("x-mbx-used-weight-1m", "")
        if raw.isdigit() and len(raw) <= 9:
            weight = int(raw)
        if code in (418, 429):
            wait = _retry_after(headers.get("retry-after", ""), 120 if code == 429 else 900)
            _failure(db, s, "RATE_LIMITED" if code == 429 else "IP_BANNED", now, wait, weight)
        elif code != 200:
            _failure(db, s, "HTTP_" + str(code), now, weight=weight)
        else:
            _store(db, s, json.loads(body), now, weight, started=started)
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


def collect(root: Path, stop: threading.Event) -> None:
    """One staggered poll per symbol every five seconds. No catch-up bursts after a stall."""
    while not stop.is_set():
        try:
            root.mkdir(parents=True, exist_ok=True)
            if not _space(root):
                stop.wait(30)
                continue
            with closing(_open(root)) as db:
                while not stop.is_set() and _space(root):
                    symbol, due = db.execute(
                        "SELECT symbol,nextPollNs FROM stream ORDER BY nextPollNs,symbol LIMIT 1"
                    ).fetchone()
                    wait = (due - time.time_ns()) / N
                    if wait > 0:
                        stop.wait(min(wait, 30))
                        continue
                    started = time.monotonic()
                    _poll(db, symbol, root)
                    stop.wait(max(0, PERIOD / len(SYMBOLS) - (time.monotonic() - started)))
        except (OSError, sqlite3.Error) as exc:
            LOG.warning("USDM_PRINT_STORE_UNAVAILABLE %s", type(exc).__name__)
            stop.wait(10)
