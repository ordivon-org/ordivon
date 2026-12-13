"""Durable local receipt tape of public USD-M streams. One writer per archive."""

import hashlib
import json
import shutil
import sqlite3
import time
import zlib
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from ordivon_capital.markets.equity_perp_product import number, require
from ordivon_capital.markets.usdm_public import DISK_RESERVE, parse_product, valid_symbol

CHANNELS = {"public": ["depth20@100ms", "depth@100ms", "bookTicker"], "market": ["aggTrade"]}
EVENTS = {
    "depth20@100ms": "depthUpdate",
    "depth@100ms": "depthUpdate",
    "bookTicker": "bookTicker",
    "aggTrade": "aggTrade",
}
ROOT = Path("/var/lib/ordivon-capital-tape")
DDL = """
CREATE TABLE IF NOT EXISTS blocks(
 seq INTEGER PRIMARY KEY, source TEXT NOT NULL, epoch TEXT NOT NULL,
 first_ns INTEGER NOT NULL, last_ns INTEGER NOT NULL, events INTEGER NOT NULL,
 digest TEXT NOT NULL UNIQUE, payload BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS time_lookup ON blocks(source,last_ns);
CREATE INDEX IF NOT EXISTS time_span ON blocks(last_ns-first_ns);
CREATE TABLE IF NOT EXISTS streams(
 name TEXT PRIMARY KEY, events INTEGER, first_ns INTEGER, received_ns INTEGER,
 event_ms INTEGER, epoch TEXT, update_id INTEGER, gaps INTEGER, reconnects INTEGER);
CREATE TABLE IF NOT EXISTS delivery(
 name TEXT PRIMARY KEY, observed INTEGER, max_lag_ms INTEGER,
 over_2s INTEGER, clock_ahead INTEGER, last_late_ns INTEGER);
CREATE TABLE IF NOT EXISTS checkpoints(source TEXT PRIMARY KEY,seq INTEGER);
CREATE TABLE IF NOT EXISTS contracts(ns INTEGER PRIMARY KEY, digest TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS health(source TEXT PRIMARY KEY, state TEXT, at_ns INTEGER, detail TEXT);
"""


def writer(root: Path) -> sqlite3.Connection:
    db = sqlite3.connect(root / "tape.sqlite", timeout=5)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.executescript(DDL)
    with db:
        db.execute("BEGIN IMMEDIATE")
        # One-time bootstrap for archives created before delivery telemetry was enabled.
        if (
            db.execute("SELECT 1 FROM streams LIMIT 1").fetchone()
            and not db.execute("SELECT 1 FROM delivery LIMIT 1").fetchone()
        ):
            db.execute("DELETE FROM streams")
            db.execute("DELETE FROM checkpoints")
        for source in CHANNELS:
            db.execute("INSERT OR IGNORE INTO checkpoints VALUES(?,0)", (source,))
            for seq, epoch, digest, body, first, last, count in db.execute(
                """SELECT seq,epoch,digest,payload,first_ns,last_ns,events FROM blocks NOT INDEXED WHERE source=?
             AND seq>(SELECT seq FROM checkpoints WHERE source=?) ORDER BY seq""",
                (source, source),
            ):
                index(
                    db, seq, source, epoch, decode(source, epoch, digest, body, first, last, count)
                )
    return db


def commit(db, source, epoch, rows):
    if rows:
        payload = zlib.compress(
            json.dumps([source, epoch, rows], separators=(",", ":")).encode(), 3
        )
        with db:
            record = db.execute(
                "INSERT INTO blocks VALUES(NULL,?,?,?,?,?,?,?)",
                (
                    source,
                    epoch,
                    min(x[0] for x in rows),
                    max(x[0] for x in rows),
                    len(rows),
                    hashlib.sha256(payload).hexdigest(),
                    payload,
                ),
            )
            index(db, record.lastrowid, source, epoch, rows)
        rows.clear()


def health(db, source, state, detail=""):
    with db:
        db.execute(
            "INSERT OR REPLACE INTO health VALUES(?,?,?,?)", (source, state, time.time_ns(), detail)
        )


def capacity(root):
    return shutil.disk_usage(root).free > DISK_RESERVE


def identity(source: str, packet: dict) -> tuple[str, str, dict, int]:
    row = packet["data"]
    symbol, kind = packet["stream"].split("@", 1)
    require(
        symbol == row["s"].lower()
        and valid_symbol(row["s"])
        and kind in CHANNELS[source]
        and row["e"] == EVENTS[kind],
        "STREAM_MISMATCH",
    )
    uid = row["a"] if kind == "aggTrade" else row["u"]
    require(type(uid) is int and uid > 0 and type(row["E"]) is int and row["E"] > 0, "BAD_EVENT")
    if kind.startswith("depth"):
        require(0 <= row["pu"] < row["U"] <= uid, "BAD_DEPTH_IDS")
    return packet["stream"], kind, row, uid


def decode(source, epoch, digest, payload, first, last, count):
    require(hashlib.sha256(payload).hexdigest() == digest, "TAPE_CORRUPT")
    key, session, rows = json.loads(zlib.decompress(payload))
    require(source == key and epoch == session, "TAPE_IDENTITY")
    require(
        isinstance(rows, list)
        and len(rows) == count > 0
        and all(
            isinstance(r, list) and len(r) == 3 and type(r[0]) is int and r[0] > 0 for r in rows
        )
        and first == min(r[0] for r in rows)
        and last == max(r[0] for r in rows),
        "TAPE_ENVELOPE_MISMATCH",
    )
    return rows


def index(db, seq, source, epoch, rows):
    groups = defaultdict(list)
    for ns, _, packet in rows:
        name, kind, row, uid = identity(source, packet)
        groups[name].append((ns, kind, row, uid, packet.get("_epoch", epoch)))
    for name, changes in groups.items():
        lag = [(ns // 1000000 - row["E"], ns) for ns, _, row, _, _ in changes]
        db.execute(
            """INSERT INTO delivery VALUES(?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET
                       observed=observed+excluded.observed,max_lag_ms=max(max_lag_ms,excluded.max_lag_ms),
                       over_2s=over_2s+excluded.over_2s,clock_ahead=clock_ahead+excluded.clock_ahead,
                       last_late_ns=max(last_late_ns,excluded.last_late_ns)""",
            (
                name,
                len(lag),
                max(v for v, _ in lag),
                sum(v > 2000 for v, _ in lag),
                sum(v < 0 for v, _ in lag),
                max((ns for v, ns in lag if v > 2000), default=0),
            ),
        )
        prior = db.execute(
            "SELECT events,first_ns,received_ns,epoch,update_id,gaps,reconnects FROM streams WHERE name=?",
            (name,),
        ).fetchone()
        total, first, last, session, previous, gaps, resumes = prior or (
            0,
            changes[0][0],
            0,
            changes[0][4],
            0,
            0,
            0,
        )
        for ns, kind, row, uid, epoch in changes:
            if session != epoch:
                resumes += 1
            elif previous and (
                ns <= last
                or uid <= previous
                or (kind.startswith("depth") and row["pu"] != previous)
                or (kind == "aggTrade" and uid != previous + 1)
            ):
                gaps += 1
            last, session, previous = ns, epoch, uid
        db.execute(
            "INSERT OR REPLACE INTO streams VALUES(?,?,?,?,?,?,?,?,?)",
            (name, total + len(changes), first, last, row["E"], epoch, uid, gaps, resumes),
        )
    db.execute("UPDATE checkpoints SET seq=? WHERE source=?", (seq, source))


def reader(root: Path):
    db = sqlite3.connect((root / "tape.sqlite").as_uri() + "?mode=ro", uri=True, timeout=3)
    db.execute("PRAGMA query_only=ON")
    return db


def scan(root: Path, symbol: str, kind: str, start_ns: int, end_ns: int):
    require(valid_symbol(symbol) and kind in EVENTS and 0 < start_ns < end_ns, "INVALID_WINDOW")
    source = "market" if kind == "aggTrade" else "public"
    name = symbol.lower() + "@" + kind
    with closing(reader(root)) as db:
        cursor = db.execute(
            """SELECT seq,epoch,digest,payload,first_ns,last_ns,events FROM blocks
           INDEXED BY time_lookup WHERE source=? AND last_ns>=? AND first_ns<? AND last_ns<?+(SELECT MAX(last_ns-first_ns) FROM blocks) ORDER BY last_ns,seq""",
            (source, start_ns, end_ns, end_ns),
        )
        for seq, epoch, digest, payload, first, last, count in cursor:
            for ns, mono, packet in decode(source, epoch, digest, payload, first, last, count):
                if packet["stream"] == name and start_ns <= ns < end_ns:
                    _, _, row, uid = identity(source, packet)
                    yield dict(
                        symbol=symbol,
                        kind=kind,
                        epoch=packet.get("_epoch", epoch),
                        block=seq,
                        blockDigest=digest,
                        received_ns=ns,
                        monotonic_ns=mono,
                        event_ms=row["E"],
                        update_id=uid,
                        data=row,
                    )


def contract_record(received_ns: int, records: dict):
    require(records, "CONTRACT_SCOPE")
    for symbol, row in records.items():
        require(
            parse_product(row["instrument"]).symbol == symbol
            and 0 <= number(row["takerFee"]) < 1
            and 0 < row["feeObservedMs"] <= received_ns // 1000000,
            "CONTRACT_BINDING",
        )
    body = json.dumps(records, separators=(",", ":"), sort_keys=True)
    digest = hashlib.sha256(body.encode()).hexdigest()
    return received_ns, digest, zlib.compress(body.encode(), 3)


def archive_contracts(db, received_ns: int, records: dict):
    with db:
        db.execute("INSERT INTO contracts VALUES(?,?,?)", contract_record(received_ns, records))


def contract_snapshot(root, at_ns):
    with closing(reader(root)) as db:
        row = db.execute(
            "SELECT ns,digest,payload FROM contracts WHERE ns<=? ORDER BY ns DESC LIMIT 1", (at_ns,)
        ).fetchone()
    require(row, "NO_POINT_IN_TIME_CONTRACT")
    ns, digest, body = row
    if isinstance(body, bytes):
        try:
            body = zlib.decompress(body).decode()
        except (zlib.error, UnicodeError) as exc:
            raise ValueError("CONTRACT_CORRUPT") from exc
    require(hashlib.sha256(body.encode()).hexdigest() == digest, "CONTRACT_CORRUPT")
    require(at_ns - ns <= 3600 * 10**9, "CONTRACT_STALE")
    return ns, digest, json.loads(body)


def contract_at(root, symbol, at_ns):
    ns, digest, records = contract_snapshot(root, at_ns)
    require(symbol in records, "NO_POINT_IN_TIME_CONTRACT")
    return dict(receivedNs=ns, digest=digest, **records[symbol])


def status(root: Path, at_ns: int):
    with closing(reader(root)) as db:
        return status_at(db, root, at_ns)


def status_at(connection, root, at_ns):
    streams = {}
    delivery = {}
    with closing(connection.cursor()) as db:
        db.row_factory = sqlite3.Row
        workers = {r["source"]: dict(r) for r in db.execute("SELECT * FROM health")}
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name='delivery'").fetchone():
            delivery = {r["name"]: dict(r) for r in db.execute("SELECT * FROM delivery")}
        for r in db.execute("SELECT * FROM streams"):
            name = r["name"]
            family = "market" if name.endswith("@aggTrade") else "public"
            state = workers.get(family, {}).get("state", "UNKNOWN")
            if state == "RECEIVING":
                key = family + ":" + name.split("@", 1)[0].upper()
                owner = workers.get(key, workers[family])
                if owner["detail"] != r["epoch"] or owner["at_ns"] < workers[family]["at_ns"]:
                    state = "WARMING"
                elif at_ns - r["received_ns"] > (300 if family == "market" else 15) * 10**9:
                    state = "QUIET"
                else:
                    state = "CURRENT"
            lag = r["received_ns"] // 1000000 - r["event_ms"]
            if state == "CURRENT" and not 0 <= lag <= 2000:
                state = "DELIVERY_LAG" if lag > 2000 else "CLOCK_SKEW"
            streams[name] = dict(**dict(r), state=state, lastLagMs=lag, delivery=delivery.get(name))
        latest = db.execute("SELECT MAX(ns) FROM contracts").fetchone()[0]
        size = (
            db.execute("PRAGMA page_count").fetchone()[0]
            * db.execute("PRAGMA page_size").fetchone()[0]
        )
    return dict(
        streams=streams,
        workers=workers,
        latestContractNs=latest,
        tapeBytes=size,
        freeBytes=shutil.disk_usage(root).free,
        diskReserveBytes=DISK_RESERVE,
    )
