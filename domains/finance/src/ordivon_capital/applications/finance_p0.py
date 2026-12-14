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
from pathlib import Path

import psycopg

from ordivon_capital.applications import registration_claims as claims
from ordivon_capital.applications.usdm_readiness import Market
from ordivon_capital.markets import usdm_prints as prints
from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.markets.equity_perp_product import require
from ordivon_capital.markets.usdm_cache import Cache
from ordivon_capital.markets.usdm_public import DISK_RESERVE, valid_symbol
from ordivon_capital.markets.usdm_universe import capture_budget
from ordivon_capital.research.execution_realism import replay_ioc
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
    except ValueError as exc:
        problem = str(exc)
        contract = {"digest": None, "feeObservedMs": None, "takerFee": "0", "instrument": {}}
    proof = hashlib.sha256(digest([spec, contract["digest"]]).encode())
    count = 0

    def confirm_exit() -> None:
        final = tape.contract_at(root, symbol, end)
        require(
            all(final[k] == contract[k] for k in ("instrument", "takerFee")),
            "CONTRACT_CHANGED_DURING_REPLAY",
        )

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
                trade_ms=data.get("T") or 0,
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
            confirm_exit=confirm_exit,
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
    budget = capture_budget(snapshot, selected) if snapshot else None
    trade = prints.status(root, budget["restTrades"]) if budget else {}
    if not snapshot or snapshot["state"] != "CURRENT":
        blocks.append("UNIVERSE_UNAVAILABLE")
    for symbol in sorted(selected):
        if symbol in trade and trade[symbol]["state"] != "OK":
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
        capture=budget,
        selected=selected,
        screenState=snapshot["state"] if snapshot else "UNAVAILABLE",
        screenCounts=snapshot["counts"] if snapshot else None,
        issues=blocks,
        totalBytes=sum(p.stat().st_size for p in root.glob("*.sqlite*") if p.is_file()),
        financialWrites=False,
        tradePollSeconds=prints.PERIOD,
        depthCadenceMs=100,
    )


def reserve(root, spec, screen=None):
    symbol = spec["symbol"]
    require(owner_running(root), "COLLECTOR_OFFLINE")
    with (
        closing(Cache.TAPE_UPDATE.connect(root)) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        now = time.time_ns()
        require(spec["entry_ms"] > now // MS, "PAST_DECISION")
        view = Market.load(root, db, now, True)
        row = next((r for r in view.snapshot["products"] if r["symbol"] == symbol), None)
        require(row, "EXCLUDED_BY_SCREEN")
        require(not screen or view.snapshot["snapshotDigest"] == screen, "FLOW_SCREEN_CHANGED")
        checked = view.check(row, spec)
        if checked.action != "PAPER_IOC":
            raise ValueError(checked.reasons[0])
        claims.prepare(db, spec)


def register(db, root, *, signal_proof=None, flow_receipt=None, **spec):
    from ordivon_capital.applications import opportunity_ledger as ledger

    claims.require_independent(db)
    prepared = None

    def admit(plan):
        nonlocal prepared
        from ordivon_capital.applications.flow_store import check_registration

        screen = check_registration(db, plan, flow_receipt)
        reserve(root, plan, screen)
        prepared = plan

    try:
        row = ledger.register(db, **spec, admit=admit, signal_proof=signal_proof)
    except Exception:
        if prepared:
            # A lost PG acknowledgement is not proof of rollback.
            try:
                oid = ledger._id(prepared)
                recovery = claims.reconcile(db, root, oid)
                if recovery in {"CONFIRM", "RETAIN"}:
                    # Acknowledgement may have been lost after the commit. Never resubmit.
                    heads = ledger._heads(db, oid=oid)
                    if (
                        heads
                        and heads[0]["spec"] == prepared
                        and (signal_proof is None or heads[0].get("signalProof") == signal_proof)
                    ):
                        return heads[0]
            except Exception as failure:
                raise ValueError("REGISTRATION_UNRESOLVED_CHECK_EFFECTS") from failure
            require(recovery != "REVIEW", "REGISTRATION_EFFECT_CONFLICT")
        raise
    try:
        state = claims.reconcile(db, root, row["opportunity"])
    except Exception as failure:
        raise ValueError("REGISTRATION_UNRESOLVED_CHECK_EFFECTS") from failure
    require(state != "REVIEW", "REGISTRATION_EFFECT_CONFLICT")
    return row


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
        view = Market.load(root, db, now, at_ms is None and owner_running(root), at_ms)
        snap, selected, leases = view.snapshot, view.selected, view.leases
    trades = {}
    if view.running:
        budget = capture_budget(snap, selected)
        trades = prints.status(root, budget["restTrades"])
        trades.update({s: {"state": "WS_ONLY"} for s in budget["websocketOnly"]})
    rows = []
    for r in snap["products"]:
        s = r["symbol"]
        if (
            (symbol and s != symbol)
            or (kind and r["kind"] != kind)
            or (eligible is not None and r["eligible"] != eligible)
            or (active_only and s not in selected)
        ):
            continue
        depth = (view.depth(s) or {}).get("state")
        check = view.check(r)
        rows.append(
            dict(
                **r,
                capture=selected.get(s),
                reservedUntilMs=leases.get(s),
                depthState=depth if s in selected else None,
                tradeState=trades.get(s, {}).get("state"),
                nextAction=check.action,
                blockers=list(check.reasons),
            )
        )
    end = offset + limit
    return dict(
        **{k: v for k, v in snap.items() if k != "products"},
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

    results = claims.reconcile_pending(db, tape.ROOT)
    due = db.execute("""SELECT DISTINCT e.experiment FROM public.research_events e
          WHERE (e.seq=3 OR (e.body->>'action'='OBSERVE_PAPER' AND e.body->'data' ? 'forward'))
          AND NOT EXISTS (SELECT 1 FROM public.research_events n WHERE n.experiment=e.experiment
            AND n.seq>e.seq AND n.body->>'action'='OBSERVE_PAPER')
          AND NOT EXISTS (SELECT 1 FROM public.research_opportunities o
            WHERE e.experiment=o.experiment AND e.receipt=o.source_receipt)""").fetchall()
    for oid in ledger.due_work(db, ledger._clock(db)):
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
    from ordivon_capital.applications import flow_loop

    results.extend(flow_loop.scheduled(db, tape.ROOT))
    return dict(
        results=results, ok=not any("error" in row for row in results), financialWrites=False
    )


def execute(operation, p):
    if operation in {"next_market", "next_recovery", "flow_holdout"}:
        from ordivon_capital.applications.finance_next import market, recovery

        if operation == "next_market":
            return market(tape.ROOT, p, owner_running(tape.ROOT))
        with psycopg.connect(
            os.environ["ORDIVON_RESEARCH_DSN"],
            connect_timeout=3,
            autocommit=True,
            options="-c default_transaction_read_only=on -c statement_timeout=5000",
        ) as db:
            require(
                db.info.dbname == "ordivon_research" and db.info.user == "ordivon_research",
                "WRONG_STORE",
            )
            if operation == "flow_holdout":
                from ordivon_capital.applications.flow_holdout import logged

                return logged(db, **p)
            return recovery(db, p)
    if operation == "status":
        return tape_status(tape.ROOT)
    if operation == "universe":
        return universe(tape.ROOT, **p)
    if operation == "focus":
        return selection.focus(tape.ROOT, now=time.time_ns() // MS, **p)
    if operation in {"read", "print_continuity"}:
        args = dict(p)
        for k in ("start_ns", "end_ns"):
            args[k] = int(args[k])
        if operation == "print_continuity":
            from ordivon_capital.markets import print_continuity

            return print_continuity.query(tape.ROOT, **args)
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
            from ordivon_capital.applications import flow_exit

            db.execute(ledger.DDL)
            db.execute(flow_exit.DDL)
            from ordivon_capital.applications import flow_scheduler

            db.execute(flow_scheduler.DDL)
            return dict(initialized=True)
        if operation == "flow_exit":
            from ordivon_capital.applications import flow_exit

            return flow_exit.execute(db, tape.ROOT, p)
        if operation == "sweep":
            return sweep(db)
        if operation in {"flow", "flow_apply"}:
            from ordivon_capital.applications import flow_loop

            revision = (Path(__file__).resolve().parents[3] / "REVISION").read_text().strip()
            fn = flow_loop.query if operation == "flow" else flow_loop.apply
            return fn(db, tape.ROOT, p, revision)
        if operation in {"signal", "signal_register"}:
            from ordivon_capital.applications import signal_bridge

            revision = (Path(__file__).resolve().parents[3] / "REVISION").read_text().strip()
            fn = signal_bridge.preview if operation == "signal" else signal_bridge.commit
            return fn(db, tape.ROOT, p, revision)
        if operation == "register":
            require("signal_proof" not in p, "SIGNAL_ENTRY_REQUIRED")
            require("flow_receipt" not in p, "FLOW_ENTRY_REQUIRED")
        if operation == "settle":
            return ledger.settle(db, p["opportunity"], replay)
        ops = dict(
            sync=ledger.sync,
            query=ledger.query,
            list_registrations=ledger.list_registrations,
            inspect_registration=ledger.inspect_registration,
            register=lambda db, **params: register(db, tape.ROOT, **params),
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
