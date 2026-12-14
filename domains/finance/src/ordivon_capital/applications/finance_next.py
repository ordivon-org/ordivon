"""Read projections only. Calls describe existing capabilities and never dispatch them."""

import hashlib
import json
import time
from collections import Counter
from contextlib import closing
from decimal import Decimal, localcontext

from ordivon_capital.applications.usdm_readiness import DEPTH, MS, Market
from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.markets.equity_perp_product import require
from ordivon_capital.markets.usdm_coverage import coverage
from ordivon_capital.research.opportunity_execution import plan
from ordivon_capital.research.opportunity_resume import decision
from ordivon_capital.research.registration_protocol import binding


def follow(goal, **fields):
    return dict(tool="finance_next", args=dict(query=dict(goal=goal, **fields)), effect="READ")


def describe(view, previous):
    s = view.snapshot

    def eligible(snap):
        return {r["symbol"] for r in snap["products"] if r["eligible"]}

    new = eligible(s)
    old = eligible(previous) if previous else None
    return dict(
        observedMs=s["observedMs"],
        expiresMs=s["expiresMs"],
        digest=s["snapshotDigest"],
        state=s["state"],
        policy=s["policy"],
        total=s["counts"]["total"],
        eligible=len(new),
        valid=s["counts"]["valid"],
        reservedUntilMs=view.leases,
        previousMs=previous["observedMs"] if previous else None,
        entered=len(new - old) if previous else None,
        exited=len(old - new) if previous else None,
    )


def overview(view, previous, seconds, pending=0):
    ready = []
    depth = []
    ticks = []
    blocked = {}
    focus = []
    for r in view.snapshot["products"]:
        symbol = r["symbol"]
        if symbol not in view.selected:
            if len(focus) < 3 and view.check(r).action == "REQUEST_FOCUS":
                focus.append(symbol)
            continue
        book = view.depth(symbol)
        if book and book["state"] == "CURRENT" and book["received_ns"] <= view.now:
            depth.append(symbol)
        checked = view.check(r)
        if checked.action == "PAPER_IOC":
            ready.append(symbol)
        else:
            blocked.setdefault("paper", {})[symbol] = checked.reasons
        state = (
            coverage(view.root, symbol, seconds, time.time_ns())["state"]
            if view.running
            else "COLLECTOR_OFFLINE"
        )
        if state == "CONTIGUOUS":
            ticks.append(symbol)
        else:
            blocked.setdefault("trades", {})[symbol] = state
    calls = [follow("RECOVER")]
    if pending:
        calls.append(follow("EFFECTS"))
    if ready:
        calls.append(follow("PAPER_IOC", symbol=ready[0]))
    if depth:
        calls.append(follow("DEPTH", symbol=depth[0]))
    if ticks:
        calls.append(follow("TRADES", symbol=ticks[0], seconds=seconds))
    if focus:
        calls.append(follow("DEPTH", symbol=focus[0]))
    return dict(
        goal="OVERVIEW",
        screen=describe(view, previous),
        collectorRunning=view.running,
        pendingCapture=pending,
        selected=view.selected,
        paperCandidates=ready,
        depthReady=depth,
        contiguousLocalTrades=ticks,
        seconds=seconds,
        blocked=blocked,
        canRequestFocus=focus,
        calls=calls,
        previous=dict(
            tool="finance_universe",
            effect="READ",
            args=dict(eligible=True, at_ms=previous["observedMs"]),
        )
        if previous
        else None,
        compare=dict(
            tool="finance_universe",
            effect="READ",
            args=dict(eligible=True, at_ms=view.snapshot["observedMs"]),
        ),
    )


def tape_call(symbol, kind, start, end):
    return dict(
        tool="finance_tape_read",
        effect="READ",
        args=dict(symbol=symbol, kind=kind, start_ns=str(start), end_ns=str(end), limit=10),
    )


def route(view, query):
    goal = query["goal"]
    symbol = query["symbol"]
    row = next((r for r in view.snapshot["products"] if r["symbol"] == symbol), None)
    result = dict(
        goal=goal,
        symbol=symbol,
        screenDigest=view.snapshot["snapshotDigest"],
        state="BLOCKED",
        reasons=[],
        call=None,
    )
    if not row:
        return result | dict(reasons=["UNKNOWN_SYMBOL"])
    if not view.running:
        return result | dict(reasons=["COLLECTOR_OFFLINE"])
    spec = None
    terms = query.get("terms")
    if terms is not None:
        try:
            require(goal == "PAPER_IOC", "INVALID_GOAL")
            require(terms["entry_ms"] > view.now // MS, "PAST_DECISION")
            spec = plan(symbol=symbol, **terms)
        except ValueError as exc:
            code = str(exc)
            return result | dict(
                reasons=[code if code.isidentifier() and code.isupper() else "INVALID_TERMS"]
            )
    if symbol not in view.selected:
        checked = view.check(row, spec)
        if checked.action == "REQUEST_FOCUS":
            return result | dict(
                state="FOCUS_REQUIRED",
                reasons=checked.reasons,
                call=dict(
                    tool="finance_universe_focus",
                    args=dict(symbol=symbol, minutes=30),
                    effect="PUBLIC_CAPTURE",
                ),
            )
        return result | dict(reasons=checked.reasons)
    if goal == "TRADES":
        c = coverage(view.root, symbol, query.get("seconds", 30), time.time_ns())
        if c["state"] != "CONTIGUOUS":
            return result | dict(reasons=[c["state"]], window=c)
        return result | dict(
            state="READY", window=c, call=tape_call(symbol, "trade", c["startNs"], c["endNs"])
        )

    book = view.depth(symbol)
    if goal == "DEPTH":
        if not book or book["state"] != "CURRENT" or book["received_ns"] > view.now:
            return result | dict(
                reasons=[book["state"] if book and book["state"] != "CURRENT" else "WAIT_FOR_DEPTH"]
            )
        n = book["received_ns"]
        return result | dict(
            state="READY", epoch=book["epoch"], call=tape_call(symbol, DEPTH, n, n + 1)
        )
    require(goal == "PAPER_IOC", "INVALID_GOAL")
    checked = view.check(row, spec)
    if checked.action != "PAPER_IOC":
        return result | dict(reasons=checked.reasons)
    result["quote"] = {
        k: checked.quote[k]
        for k in ("tickerMs", "quoteMs", "bid", "ask", "minQuantity", "ticketUSDT", "tick", "step")
    }
    result["quote"]["minimumTicketUSDT"] = result["quote"].pop("ticketUSDT")
    if spec is None:
        return result | dict(state="NEEDS_TERMS")
    if spec["entry_ms"] <= time.time_ns() // MS:
        result.pop("quote")
        return result | dict(reasons=["PAST_DECISION"])
    with localcontext(prec=48):
        entry = format(Decimal(spec["entry_limit"]) * Decimal(spec["quantity"]), "f")
    key = binding(spec)
    return result | dict(
        operation=dict(
            opportunity=key["opportunity"],
            specDigest=key["spec_digest"],
            inspect=follow("EFFECTS", opportunity=key["opportunity"]),
        ),
        state="PREVIEW",
        requestedEntryNotionalUSDT=entry,
        call=dict(
            tool="finance_opportunity_register",
            effect="CAPTURE_AND_RESEARCH_PG",
            effects=["PUBLIC_CAPTURE", "RESEARCH_PG"],
            args=spec,
        ),
    )


def market(root, query, running):
    if not (root / "tape.sqlite").exists():
        return dict(goal="UNAVAILABLE", reason="TAPE_UNINITIALIZED")
    with closing(tape.reader(root)) as db:
        db.execute("BEGIN")
        now = time.time_ns()
        view = Market.load(root, db, now, running)
        if query["goal"] == "OVERVIEW":
            previous = selection.latest(db, now // MS, view.snapshot["observedMs"] - 1)
            pending = db.execute(
                "SELECT count(*) FROM capture_claims WHERE phase='PENDING'"
            ).fetchone()[0]
    if query["goal"] == "OVERVIEW":
        return overview(view, previous, query.get("seconds", 30), pending)
    return route(view, query)


def recovery(db, query):
    from ordivon_capital.applications import opportunity_ledger as ledger
    from ordivon_capital.applications.registration_claims import observations

    eid, oid = query.get("experiment"), query.get("opportunity")
    rows = ledger._heads(db, eid=eid, oid=oid)
    now = ledger._clock(db)
    entries, legacy = observations(tape.ROOT, rows, now, eid=eid, oid=oid)
    if (oid or eid) and not entries:
        return dict(goal="UNAVAILABLE", reason="NO_REGISTRATIONS")
    stats = dict(counts=dict(Counter(e["state"] for e in entries)), legacyActive=legacy)
    if query["goal"] == "EFFECTS":
        return effects_page(query, now, entries, stats)
    result = resume(rows, now, query)
    if result["goal"] == "RECOVER":
        result["capture"] = stats | dict(
            inspect=follow(
                "EFFECTS", **{k: v for k, v in query.items() if k in ("experiment", "opportunity")}
            )
        )
    return result


def effects_page(query, now, entries, stats):
    filters = {k: v for k, v in query.items() if k not in ("revision", "offset")}
    revision = hashlib.sha256(
        json.dumps([filters, entries, stats], sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    offset = query.get("offset", 0)
    if (offset or query.get("revision")) and query.get("revision") != revision:
        return dict(goal="UNAVAILABLE", reason="REVISION_CHANGED", restart=follow(**filters))
    end = offset + query.get("limit", 10)
    return dict(
        goal="EFFECTS",
        revision=revision,
        nowMs=now,
        total=len(entries),
        entries=entries[offset:end],
        **stats,
        automaticRetryAdmissible=False,
        nextPage=follow(**filters, offset=end, revision=revision) if end < len(entries) else None,
    )


def resume(rows, now, query):
    projected = [(r, decision(r, now)) for r in reversed(rows)]
    key = [
        query.get("experiment"),
        query.get("opportunity"),
        query.get("pending_only", False),
        [(r["receipt"], d["nextAction"]) for r, d in projected],
    ]
    revision = hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()
    offset = query.get("offset", 0)
    limit = query.get("limit", 5)
    if (offset or query.get("revision")) and query.get("revision") != revision:
        return dict(
            goal="UNAVAILABLE",
            reason="REVISION_CHANGED",
            restart=follow(
                "RECOVER",
                **{k: v for k, v in query.items() if k not in {"goal", "revision", "offset"}},
            ),
        )
    counts = Counter()
    entries = []
    matched = 0
    for row, d in projected:
        action = d["nextAction"]
        counts[action] += 1
        if query.get("pending_only", False) and action in ("COMPLETE", "EXCLUDE_INTERVAL"):
            continue
        matched += 1
        if not offset < matched <= offset + limit:
            continue
        oid = row["opportunity"]
        settle = action == "READY_TO_SETTLE"
        entries.append(
            dict(
                **d,
                symbol=row["spec"]["symbol"],
                state=row["state"],
                reason=next(iter((row["evidence"] or {}).get("reasons", [])), None),
                call=dict(
                    tool="finance_opportunity_settle" if settle else "finance_opportunity_status",
                    effect="RESEARCH_PG" if settle else "READ",
                    args=dict(opportunity=oid),
                ),
            )
        )
    end = offset + limit
    more = query | dict(offset=end, revision=revision)
    return dict(
        goal="RECOVER",
        revision=revision,
        nowMs=now,
        counts=dict(counts),
        total=len(rows),
        entries=entries,
        matched=matched,
        nextPage=follow(**more) if end < matched else None,
    )
