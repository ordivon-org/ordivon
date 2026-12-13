import re
import sqlite3
from contextlib import closing
from pathlib import Path

from psycopg import Connection
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.research import flow_exit as model
from ordivon_capital.research.flow_exit import MS, Report
from ordivon_capital.research.signal_admission import permits
from ordivon_capital.trading.usdm_protocol import require

DDL = """
CREATE TABLE IF NOT EXISTS public.research_flow_exit_events(
 experiment text NOT NULL, opportunity text NOT NULL, seq int NOT NULL,
 source text NOT NULL REFERENCES public.research_ioc_events(receipt),
 receipt text NOT NULL UNIQUE, body jsonb NOT NULL,
 PRIMARY KEY(opportunity,seq),
 CHECK(seq>=0 AND body->>'action'=CASE WHEN seq%2=0 THEN 'PLAN' ELSE 'SETTLE' END));
CREATE INDEX IF NOT EXISTS research_flow_exit_experiment_idx
 ON public.research_flow_exit_events(experiment,opportunity,seq);
"""


def _read(db, eid, oid):
    records = db.execute(
        """SELECT experiment,opportunity,seq,source,receipt,body
      FROM public.research_flow_exit_events WHERE experiment=%s AND (%s::text IS NULL OR opportunity=%s)
      ORDER BY opportunity,seq""",
        (eid, oid, oid),
    )
    events = {}
    for key, address, index, source, receipt, body in records:
        require(
            (key, address, index, source, receipt)
            == tuple(
                body[k] for k in ("experiment", "opportunity", "sequence", "source", "receipt")
            ),
            "EXIT_COLUMN_CONFLICT",
        )
        events.setdefault(address, []).append(body)
    return events


def _capture_ready(db, symbol, now):
    s = selection.latest(db, now)
    require(s and s["state"] == "CURRENT", "SCREEN_UNAVAILABLE")
    require(
        any(row["symbol"] == symbol and row["productValid"] for row in s["products"]),
        "EXIT_PRODUCT_UNAVAILABLE",
    )
    require(selection.can_reserve(s, selection.leases(db, now), symbol, now), "FOCUS_CAPACITY")
    return s


def _preflight(root, head, r, now):
    if r["state"] != "READY":
        return r
    symbol = r["original"]["symbol"]
    try:
        model.propose(head, r, now, tape.contract_at(root, symbol, now * MS))
        with closing(tape.reader(root)) as db:
            _capture_ready(db, symbol, now)
    except (ValueError, sqlite3.Error, OSError) as exc:
        code = str(exc)
        r.update(
            state="BLOCKED",
            call=None,
            reasons=[
                code if code.isidentifier() and code.isupper() else "EXIT_CAPTURE_UNAVAILABLE"
            ],
        )
    return r


def _focus(root, symbol, now, until):
    with (
        closing(
            sqlite3.connect((root / "tape.sqlite").as_uri() + "?mode=rw", uri=True, timeout=4)
        ) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        s = _capture_ready(db, symbol, now)
        db.execute(
            """INSERT INTO focus VALUES(?,?) ON CONFLICT(symbol)
                      DO UPDATE SET until_ms=max(until_ms,excluded.until_ms)""",
            (symbol, until),
        )
        require(symbol in selection.active(db, s, now), "EXIT_CAPTURE_UNAVAILABLE")


def _settle(root, r, now):
    p = r["plan"]
    symbol = r["original"]["symbol"]
    start = (p["decisionMs"] - p["maxGapMs"]) * MS
    end = (p["decisionMs"] + p["latencyMs"] + p["maxGapMs"]) * MS
    try:
        contract = tape.contract_at(root, symbol, p["decisionMs"] * MS)
        latest = tape.contract_at(root, symbol, end)
        require(
            all(contract[k] == latest[k] for k in ("instrument", "takerFee")),
            "EXIT_CONTRACT_CHANGED",
        )
        rows = []
        for row in tape.scan(root, symbol, "depth20@100ms", start, end + 1):
            data = row["data"]
            rows.append(
                dict(
                    symbol=symbol,
                    received_ns=row["received_ns"],
                    event_ms=row["event_ms"],
                    trade_ms=data.get("T") or 0,
                    epoch=row["epoch"],
                    update_id=row["update_id"],
                    previous_update_id=data["pu"],
                    bids=data["b"],
                    asks=data["a"],
                )
            )
    except ValueError as exc:
        return model.complete(
            r, now, [], None, str(exc) if str(exc).isidentifier() else "EXIT_TAPE_UNAVAILABLE"
        )
    return model.complete(r, now, rows, contract)


def _apply(db, root, p, head, r, now):
    action = p["action"]
    effects = p["allowedEffects"]
    permits(effects)
    require(
        action in ("PLAN", "SETTLE")
        and r["call"]
        and model.accepts(
            model.STATES.index(r["state"]),
            action == "PLAN",
            r["receipt"] == p["expected"],
            "RESEARCH_PG" in effects,
            "PUBLIC_CAPTURE" in effects,
        )
        and set(effects) == set(r["call"]["effects"]),
        "EXIT_STALE_OR_NOT_AUTHORIZED",
    )
    if action == "PLAN":
        symbol = r["original"]["symbol"]
        contract = tape.contract_at(root, symbol, now * MS)
        event = model.propose(head, r, now, contract)
        _focus(root, symbol, now, event["plan"]["readyMs"])
    else:
        event = _settle(root, r, now)
    db.execute(
        """INSERT INTO public.research_flow_exit_events
      (experiment,opportunity,seq,source,receipt,body) VALUES(%s,%s,%s,%s,%s,%s)""",
        (
            r["experiment"],
            r["opportunity"],
            r["eventCount"],
            event["source"],
            event["receipt"],
            Jsonb(event),
        ),
    )
    if action == "PLAN":
        terms = event["plan"]
        require(
            now <= ledger._clock(db) < terms["decisionMs"] - terms["maxGapMs"], "EXIT_PLAN_EXPIRED"
        )
    return event


def execute(db: Connection, root: Path, p: dict) -> Report:
    eid = p.get("experiment")
    oid = p.get("opportunity")
    write = "action" in p
    require(
        isinstance(eid, str)
        and re.fullmatch("[a-f0-9]{64}", eid)
        and (
            (not write and oid is None)
            or (isinstance(oid, str) and re.fullmatch("[a-f0-9]{64}", oid))
        )
        and (
            set(p) == model.Commit.__required_keys__
            if write
            else set(p) <= model.Query.__required_keys__
        ),
        "INVALID_EXIT_REQUEST",
    )
    idle = db.info.transaction_status == TransactionStatus.IDLE
    require(not write or idle, "INDEPENDENT_TRANSACTION_REQUIRED")
    with db.transaction():
        if write:
            db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            ledger._lock(db, oid)
        elif idle:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        heads = ledger._heads(db, eid=eid, oid=oid)
        require(heads or oid is None, "UNKNOWN_EXIT_SOURCE")
        events = _read(db, eid, oid)
        now = ledger._clock(db)
        selected = model.empty(eid, oid)
        priority = {"EMPTY": 0, "COMPENSATED": 1, "BLOCKED": 2, "READY": 3, "WAIT": 4, "DUE": 5}
        for head in heads:
            chain = events.pop(head["opportunity"], [])
            if not chain and head["state"] not in ("OPEN", "INCOMPLETE"):
                continue
            view = _preflight(root, head, model.project(head, chain, now), now)
            if write:
                chain.append(_apply(db, root, p, head, view, now))
                at = ledger._clock(db)
                return _preflight(root, head, model.project(head, chain, at), at)
            if priority[view["state"]] > priority[selected["state"]]:
                selected = view
        require(not write and not events, "EXIT_SOURCE_CONFLICT")
        return selected
