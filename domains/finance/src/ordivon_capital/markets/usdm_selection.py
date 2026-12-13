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
CREATE TABLE IF NOT EXISTS capture_claims(
 opportunity TEXT PRIMARY KEY, experiment TEXT NOT NULL,spec_digest TEXT NOT NULL,
 symbol TEXT NOT NULL,until_ms INTEGER NOT NULL,
 phase TEXT NOT NULL CHECK(phase IN ('PENDING','CONFIRMED')));
CREATE INDEX IF NOT EXISTS claims_active ON capture_claims(until_ms,symbol);
CREATE INDEX IF NOT EXISTS claims_pending ON capture_claims(phase,opportunity);
CREATE VIEW IF NOT EXISTS experiment_holds AS
 SELECT symbol,until_ms FROM holds UNION ALL SELECT symbol,until_ms FROM capture_claims;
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
        (SELECT * FROM focus UNION ALL SELECT * FROM experiment_holds) WHERE until_ms>? GROUP BY symbol""",
            (now,),
        )
    )


def can_reserve(snapshot: dict, leases: dict[str, int], symbol: str, now: int) -> bool:
    """Count returning contracts too. A ranked stream may use a vacancy without owning it."""
    policy = snapshot["policy"]
    claims = set(policy["continuity"])
    claims.update(s for s, end in leases.items() if end > now)
    return len(claims | {symbol}) <= policy["slots"]


def active(db, s, now):
    if not s:
        return {}
    ends = leases(db, now)
    policy = s["policy"]
    continuity = policy["continuity"]
    slots = policy["slots"]
    if len(set(continuity) | ends.keys()) > slots:
        # Old leases or a smaller policy may exceed capacity. Keep valid experiments first,
        # in order of settlement, without deleting any unexpired claims.
        valid = {row["symbol"] for row in s["products"] if row["productValid"]}
        holds = db.execute(
            "SELECT symbol FROM experiment_holds WHERE until_ms>? GROUP BY symbol ORDER BY max(until_ms),symbol",
            (now,),
        )
        priority = [symbol for (symbol,) in holds] + continuity + sorted(ends)
        kept = list(dict.fromkeys(sym for sym in priority if sym in valid))[:slots]
        s = s | {"policy": policy | {"continuity": [sym for sym in continuity if sym in kept]}}
        ends = {sym: ends[sym] for sym in kept if sym in ends}
    return select(s, ends, now)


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
        if minutes == 0:
            # A suspended or delisted instrument must still be releasable during an outage.
            db.execute("DELETE FROM focus WHERE symbol=?", (symbol,))
            state = "RELEASED"
            reasons = []
        else:
            require(s and s["state"] == "CURRENT", "SCREEN_UNAVAILABLE")
            row = next((r for r in s["products"] if r["symbol"] == symbol), None)
            require(row is not None, "UNKNOWN_SYMBOL")
            if not row["eligible"]:
                state, reasons = "EXCLUDED", row["reasons"]
            elif not can_reserve(s, leases(db, now), symbol, now):
                state, reasons = "CAPACITY", ["FOCUS_CAPACITY"]
            else:
                db.execute(
                    """INSERT INTO focus VALUES(?,?) ON CONFLICT(symbol)
                       DO UPDATE SET until_ms=max(until_ms,excluded.until_ms)""",
                    (symbol, now + minutes * 60_000),
                )
                state, reasons = "REQUESTED", []
        return dict(
            state=state,
            symbol=symbol,
            untilMs=leases(db, now).get(symbol),
            reasons=reasons,
            selected=active(db, s, now),
            financialWrites=False,
        )
