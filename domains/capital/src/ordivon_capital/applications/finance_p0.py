"""Public high-frequency tape and research-only receipts. No broker imports or dispatch."""

import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from itertools import islice

import psycopg

from ordivon_capital.markets import usdm_prints as prints
from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.markets.equity_perp_product import require
from ordivon_capital.markets.usdm_public import DISK_RESERVE, parse_product, valid_symbol
from ordivon_capital.markets.usdm_universe import Policy, economics
from ordivon_capital.research.execution_realism import PaperOrder, replay_ioc
from ordivon_capital.research.opportunity_execution import plan

MS = 1000000


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def replay(spec, root=tape.ROOT):
    symbol = spec["symbol"]
    start, end = spec["entry_ms"] * MS, spec["exit_ms"] * MS
    latency = spec["latency_ms"] * MS
    gap = spec["max_gap_ms"] * MS
    require(time.time_ns() >= end + latency, "WAIT_FOR_EXIT_WINDOW")
    problem = None
    try:
        contract = tape.contract_at(root, symbol, start)
        final = tape.contract_at(root, symbol, end)
        if any(final[k] != contract[k] for k in ("instrument", "takerFee")):
            problem = "CONTRACT_CHANGED_DURING_REPLAY"
    except ValueError as exc:
        problem = str(exc)
        contract = {"digest": None, "feeObservedMs": None, "takerFee": "0", "instrument": {}}
    proof = hashlib.sha256(digest([spec, contract["digest"]]).encode())
    count = 0

    def frames():
        nonlocal count
        for row in tape.scan(
            root, symbol, "depth20@100ms", max(1, start - gap), end + latency + gap + 1
        ):
            data = row["data"]
            proof.update(bytes.fromhex(row["blockDigest"]))
            proof.update(str(row["received_ns"]).encode())
            count += 1
            yield dict(
                symbol=symbol,
                received_ns=row["received_ns"],
                event_ms=row["event_ms"],
                epoch=row["epoch"],
                update_id=row["update_id"],
                previous_update_id=data["pu"],
                bids=data["b"],
                asks=data["a"],
            )

    with closing(frames()) as stream:
        result = replay_ioc(
            () if problem else stream,
            symbol=symbol,
            leg=spec["side"],
            quantity=spec["quantity"],
            decision_ns=start,
            exit_ns=end,
            entry_limit=spec["entry_limit"],
            exit_limit=spec["exit_limit"],
            planned_risk_usdt=spec["planned_risk_usdt"],
            rules=contract["instrument"],
            taker_fee=contract["takerFee"],
            latency_ms=spec["latency_ms"],
            depth_fraction=spec["depth_fraction"],
            max_gap_ms=spec["max_gap_ms"],
        )
    if problem:
        result.update(state="INCOMPLETE", reasons=[problem])
    return dict(
        **result,
        tapeDigest=proof.hexdigest(),
        frameCount=count,
        contractDigest=contract["digest"],
        feeObservedMs=contract["feeObservedMs"],
    )


def read_tape(root, symbol, kind, start_ns, end_ns, limit=10, after_id=None):
    require(
        valid_symbol(symbol) and 0 < start_ns < end_ns < 2**63 and 1 <= limit <= 100,
        "INVALID_WINDOW",
    )
    if kind == "trade":
        records = prints.read(root, symbol, start_ns, end_ns, limit + 1, after_id)
        entries = [
            dict(receivedNs=str(r["received_ns"]), id=r["id"], tradeMs=r["time"], data=r)
            for r in records
        ]
    else:
        with closing(tape.scan(root, symbol, kind, start_ns, end_ns)) as raw:
            entries = [
                dict(
                    receivedNs=str(r["received_ns"]),
                    id=r["update_id"],
                    eventMs=r["event_ms"],
                    tradeMs=r["data"]["T"],
                    epoch=r["epoch"],
                    data=r["data"],
                    blockDigest=r["blockDigest"],
                )
                for r in islice(
                    (
                        v
                        for v in raw
                        if after_id is None
                        or v["received_ns"] > start_ns
                        or v["update_id"] > after_id
                    ),
                    limit + 1,
                )
            ]
    page = entries[:limit]
    more = len(entries) > limit
    return dict(
        symbol=symbol,
        kind=kind,
        entries=page,
        digest=digest(page),
        financialWrites=False,
        nextStartNs=page[-1]["receivedNs"] if more else None,
        nextAfterId=page[-1]["id"] if more else None,
    )


def owner_running(root):
    import fcntl

    try:
        with (root / "owner.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return False
    except BlockingIOError:
        return True
    except FileNotFoundError:
        return False


def tape_status(root):
    now = time.time_ns()
    snapshot = None
    selected = {}
    running = owner_running(root)
    blocks = [] if running else ["COLLECTOR_OFFLINE"]
    if not (root / "tape.sqlite").exists():
        result = dict(
            streams={},
            workers={},
            latestContractNs=None,
            tapeBytes=0,
            freeBytes=0,
            diskReserveBytes=DISK_RESERVE,
        )
        blocks.append("TAPE_UNINITIALIZED")
    else:
        result = tape.status(root, now)
        if not tape.capacity(root):
            blocks.append("DISK_RESERVE")
        with closing(tape.reader(root)) as db:
            snapshot = selection.latest(db, now // MS)
            selected = selection.active(db, snapshot, now // MS)
        result["streams"] = {
            k: v for k, v in result["streams"].items() if k.split("@")[0].upper() in selected
        }
        result["workers"] = {k: v for k, v in result["workers"].items() if ":" not in k}
    trade = prints.status(root, selected)
    if not snapshot or snapshot["state"] != "CURRENT":
        blocks.append("UNIVERSE_UNAVAILABLE")
    for symbol in sorted(selected):
        if trade[symbol]["state"] != "OK":
            blocks.append(symbol + ":" + trade[symbol]["state"])
        for suffix in tape.EVENTS:
            key = symbol.lower() + "@" + suffix
            state = result["streams"].get(key, {}).get("state", "MISSING")
            if state != "CURRENT":
                blocks.append(key + ":" + state)
    ns = result["latestContractNs"]
    if not ns or now - ns > 3600 * 10**9:
        blocks.append("CONTRACT_STALE")
    return dict(
        **result,
        nowNs=str(now),
        collectorRunning=running,
        trades=trade,
        selected=selected,
        screenState=snapshot["state"] if snapshot else "UNAVAILABLE",
        screenCounts=snapshot["counts"] if snapshot else None,
        issues=blocks,
        totalBytes=sum(p.stat().st_size for p in root.glob("*.sqlite*") if p.is_file()),
        financialWrites=False,
        tradePollSeconds=prints.PERIOD,
        depthCadenceMs=100,
    )


def reserve(root, spec):
    symbol = spec["symbol"]
    require(owner_running(root) and tape.capacity(root), "COLLECTOR_OFFLINE")
    with (
        closing(
            sqlite3.connect((root / "tape.sqlite").as_uri() + "?mode=rw", uri=True, timeout=4)
        ) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        now = time.time_ns()
        require(spec["entry_ms"] > now // MS, "PAST_DECISION")
        snapshot = selection.latest(db, now // MS)
        require(snapshot and snapshot["state"] == "CURRENT", "SCREEN_UNAVAILABLE")
        row = next((e for e in snapshot["products"] if e["symbol"] == symbol), None)
        require(row and row["eligible"], "EXCLUDED_BY_SCREEN")
        require(symbol in selection.active(db, snapshot, now // MS), "REQUEST_FOCUS_FIRST")
        depth = tape.status(root, now)["streams"].get(symbol.lower() + "@depth20@100ms")
        require(depth and depth["state"] == "CURRENT", "WAIT_FOR_FRESH_DEPTH")
        contract = tape.contract_at(root, symbol, now)
        require(contract["digest"] == snapshot["contractDigest"], "CONTRACT_CHANGED")
        product = parse_product(contract["instrument"])
        for key in ("entry_limit", "exit_limit"):
            PaperOrder(
                symbol, spec["side"], spec["quantity"], spec[key], key == "entry_limit"
            ).check(product)
        # The ranked snapshot may be several minutes old. Recheck both sides at admission.
        last = depth["received_ns"]
        with closing(tape.scan(root, symbol, "depth20@100ms", last, last + 1)) as frames:
            observed = next(
                (
                    x
                    for x in frames
                    if x["update_id"] == depth["update_id"] and x["epoch"] == depth["epoch"]
                ),
                None,
            )
        require(
            observed and observed["data"]["b"] and observed["data"]["a"], "MISSING_DECISION_BOOK"
        )
        book = observed["data"]
        checks = economics(
            product,
            dict(
                quoteVolume=row["quoteVolume"], count=row["tradeCount"], closeTime=row["tickerMs"]
            ),
            dict(
                bidPrice=book["b"][0][0],
                bidQty=book["b"][0][1],
                askPrice=book["a"][0][0],
                askQty=book["a"][0][1],
                time=book["E"],
            ),
            now // MS,
            Policy(**snapshot["policy"]),
        )
        require(not set(checks["reasons"]) - {"STALE_TICKER"}, "LIQUIDITY_CHANGED")
        end = spec["exit_ms"] + spec["latency_ms"] + spec["max_gap_ms"] + 3000
        db.execute(
            """INSERT INTO holds VALUES(?,?) ON CONFLICT(symbol) DO UPDATE SET
                      until_ms=max(until_ms,excluded.until_ms)""",
            (symbol, end),
        )


def universe(
    root, symbol=None, kind=None, eligible=None, active_only=False, at_ms=None, limit=20, offset=0
):
    now = time.time_ns()
    require(
        type(limit) is int and 1 <= limit <= 100 and type(offset) is int and offset >= 0,
        "INVALID_PAGE",
    )
    require(
        at_ms is None or (type(at_ms) is int and 0 < at_ms <= now // MS and not active_only),
        "INVALID_AS_OF",
    )
    with closing(tape.reader(root)) as db:
        db.execute("BEGIN")
        snap = selection.latest(db, now // MS, at_ms)
        require(snap, "NO_SCREEN")
        current = snap["state"] == "CURRENT"
        selected = selection.active(db, snap, now // MS) if at_ms is None else {}
        leases = selection.leases(db, now // MS) if at_ms is None else {}
    running = at_ms is None and owner_running(root)
    streams = tape.status(root, now)["streams"] if running else {}
    trades = prints.status(root, selected) if running else {}
    rows = []
    for r in snap.pop("products"):
        s = r["symbol"]
        if (
            (symbol and s != symbol)
            or (kind and r["kind"] != kind)
            or (eligible is not None and r["eligible"] != eligible)
            or (active_only and s not in selected)
        ):
            continue
        depth = streams.get(s.lower() + "@depth20@100ms", {}).get("state")
        if not current:
            action = "REFRESH" if at_ms is None else "HISTORICAL"
        elif not r["eligible"]:
            action = "EXCLUDED"
        elif not running:
            action = "COLLECTOR_OFFLINE"
        elif s not in selected:
            action = "REQUEST_FOCUS"
        elif depth != "CURRENT":
            action = "WAIT_FOR_DEPTH"
        else:
            action = "PAPER_IOC"
        rows.append(
            dict(
                **r,
                capture=selected.get(s),
                reservedUntilMs=leases.get(s),
                depthState=depth if s in selected else None,
                tradeState=trades.get(s, {}).get("state"),
                nextAction=action,
            )
        )
    end = offset + limit
    return dict(
        **snap,
        selected=selected,
        matched=len(rows),
        entries=rows[offset:end],
        nextOffset=end if end < len(rows) else None,
        financialWrites=False,
        scope="USDT_LINEAR_PAPER_IOC",
        liveAuthorization="NOT_EVALUATED",
    )


def safe_reason(exc):
    return (
        str(exc)
        if isinstance(exc, ValueError) and re.fullmatch("[A-Z0-9_]{2,100}", str(exc))
        else type(exc).__name__
    )


def sweep(db):
    from ordivon_capital.applications import opportunity_ledger as ledger
    from ordivon_capital.applications.research_lab import now_ms

    results = []
    due = db.execute("""SELECT DISTINCT e.experiment FROM public.research_events e
          WHERE (e.seq=3 OR (e.body->>'action'='OBSERVE_PAPER' AND e.body->'data' ? 'forward'))
          AND NOT EXISTS (SELECT 1 FROM public.research_events n WHERE n.experiment=e.experiment
            AND n.seq>e.seq AND n.body->>'action'='OBSERVE_PAPER')
          AND NOT EXISTS (SELECT 1 FROM public.research_opportunities o
            WHERE e.experiment=o.experiment AND e.receipt=o.source_receipt)""").fetchall()
    for oid in ledger.pending(db, now_ms()):
        try:
            row = ledger.settle(db, oid, replay)
            results.append(dict(opportunity=oid, state=row["state"], receipt=row["receipt"]))
        except Exception as exc:
            results.append(dict(opportunity=oid, error=safe_reason(exc)))
    for (eid,) in due:
        try:
            row = ledger.sync(db, eid)
            results.append(dict(experiment=eid, receipt=row["receipt"]))
        except Exception as exc:
            results.append(dict(experiment=eid, error=safe_reason(exc)))
    return dict(
        results=results, ok=not any("error" in row for row in results), financialWrites=False
    )


def execute(operation, p):
    if operation == "status":
        return tape_status(tape.ROOT)
    if operation == "universe":
        return universe(tape.ROOT, **p)
    if operation == "focus":
        return selection.focus(tape.ROOT, now=time.time_ns() // MS, **p)
    if operation == "read":
        args = dict(p)
        for k in ("start_ns", "end_ns"):
            args[k] = int(args[k])
        return read_tape(tape.ROOT, **args)
    if operation == "replay":
        params = {"max_gap_ms": 2000, "depth_fraction": "1", "latency_ms": 0, **p}
        params.setdefault("experiment", "0" * 64)
        return replay(plan(**params))
    from ordivon_capital.applications import opportunity_ledger as ledger

    with psycopg.connect(
        os.environ["ORDIVON_RESEARCH_DSN"], connect_timeout=3, autocommit=True
    ) as db:
        require(
            db.info.dbname == "ordivon_research" and db.info.user == "ordivon_research",
            "WRONG_STORE",
        )
        db.execute("SET lock_timeout='5s'")
        if operation == "initialize":
            db.execute(ledger.DDL)
            return dict(initialized=True)
        if operation == "sweep":
            return sweep(db)
        if operation == "settle":
            return ledger.settle(db, p["opportunity"], replay)
        ops = dict(
            sync=ledger.sync,
            query=ledger.query,
            list_registrations=ledger.list_registrations,
            inspect_registration=ledger.inspect_registration,
            register=lambda db, **params: ledger.register(
                db, **params, admit=lambda spec: reserve(tape.ROOT, spec)
            ),
        )
        require(operation in ops, "UNKNOWN_OPERATION")
        return ops[operation](db, **p)


if __name__ == "__main__":
    try:
        operation, params = ("sweep", {}) if sys.argv[1:] == ["--sweep"] else json.load(sys.stdin)
        answer = execute(operation, params)
        print(json.dumps(answer, allow_nan=False))
        if not answer.get("ok", True):
            raise SystemExit(1)
    except (
        ValueError,
        KeyError,
        TypeError,
        OverflowError,
        sqlite3.Error,
        psycopg.Error,
        OSError,
    ) as exc:
        print(json.dumps(dict(error=safe_reason(exc))))
        raise SystemExit(1) from None
