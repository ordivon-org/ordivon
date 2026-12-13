"""Transactional observation snapshots and bounded public subscription leases."""

import hashlib
import json
import sqlite3
import zlib
from contextlib import closing

from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.markets.equity_perp_product import require
from ordivon_capital.markets.usdm_public import valid_symbol
from ordivon_capital.markets.usdm_universe import select

DDL = """
CREATE TABLE IF NOT EXISTS screens(ns INTEGER PRIMARY KEY,digest TEXT NOT NULL,payload BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS focus(symbol TEXT PRIMARY KEY,until_ms INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS holds(symbol TEXT PRIMARY KEY,until_ms INTEGER NOT NULL);
"""


def publish(db, ns: int, snapshot: dict, records: dict):
    require(
        ns // 1000000 == snapshot["observedMs"]
        and set(records) == {r["symbol"] for r in snapshot["products"] if r["productValid"]},
        "SCREEN_BINDING",
    )
    contract = tape.contract_record(ns, records)
    payload = zlib.compress(
        json.dumps(
            dict(**snapshot, contractDigest=contract[1]), sort_keys=True, separators=(",", ":")
        ).encode(),
        3,
    )
    with db:
        db.execute("BEGIN IMMEDIATE")
        require(
            ns > db.execute("SELECT coalesce(max(ns),0) FROM contracts").fetchone()[0],
            "CLOCK_REGRESSION",
        )
        db.execute("INSERT INTO contracts VALUES(?,?,?)", contract)
        db.execute(
            "INSERT INTO screens VALUES(?,?,?)", (ns, hashlib.sha256(payload).hexdigest(), payload)
        )


def latest(db, now: int, at_ms=None):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='screens'").fetchone():
        return None
    row = db.execute(
        "SELECT ns,digest,payload FROM screens WHERE ns<=? ORDER BY ns DESC LIMIT 1",
        (2**63 - 1 if at_ms is None else at_ms * 1000000 + 999999,),
    ).fetchone()
    if not row:
        return None
    ns, key, data = row
    require(hashlib.sha256(data).hexdigest() == key, "SCREEN_CORRUPT")
    s = json.loads(zlib.decompress(data))
    require(s["observedMs"] == ns // 1000000, "SCREEN_TIME")
    s["snapshotDigest"] = key
    s["state"] = (
        "HISTORICAL"
        if at_ms is not None
        else "CURRENT"
        if s["observedMs"] <= now < s["expiresMs"]
        else "STALE"
    )
    return s


def leases(db, now):
    return dict(
        db.execute(
            """SELECT symbol,max(until_ms) FROM
        (SELECT * FROM focus UNION ALL SELECT * FROM holds) WHERE until_ms>? GROUP BY symbol""",
            (now,),
        )
    )


def active(db, s, now):
    return select(s, leases(db, now), now) if s else {}


def focus(root, symbol, minutes, now):
    require(valid_symbol(symbol) and type(minutes) is int and 0 <= minutes <= 360, "INVALID_FOCUS")
    with (
        closing(
            sqlite3.connect((root / "tape.sqlite").as_uri() + "?mode=rw", uri=True, timeout=4)
        ) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        s = latest(db, now)
        require(s and s["state"] == "CURRENT", "SCREEN_UNAVAILABLE")
        row = next((r for r in s["products"] if r["symbol"] == symbol), None)
        require(row is not None, "UNKNOWN_SYMBOL")
        ends = leases(db, now)
        current = select(s, ends, now)

        def result(state):
            return dict(
                state=state,
                symbol=symbol,
                untilMs=ends.get(symbol),
                reasons=row["reasons"],
                selected=current,
                financialWrites=False,
            )

        if minutes:
            if not row["eligible"]:
                return result("EXCLUDED")
            proposed = ends | {symbol: max(ends.get(symbol, 0), now + minutes * 60000)}
            try:
                current = select(s, proposed, now)
            except ValueError:
                return result("CAPACITY")
            ends = proposed
            db.execute("INSERT OR REPLACE INTO focus VALUES (?,?)", (symbol, ends[symbol]))
            return result("REQUESTED")
        db.execute("DELETE FROM focus WHERE symbol=?", (symbol,))
        ends = leases(db, now)
        current = select(s, ends, now)
        return result("RELEASED")
