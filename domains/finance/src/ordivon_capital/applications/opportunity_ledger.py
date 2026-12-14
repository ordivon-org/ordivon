"""Transactional projections of frozen lab windows and distinct precommitted public IOC evidence."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
from decimal import localcontext

from psycopg import Connection
from psycopg.types.json import Jsonb

from ordivon_capital.applications import research_lab as lab
from ordivon_capital.research.ioc_journal import execution_ledger
from ordivon_capital.research.opportunity import Side, Window, components, page, total
from ordivon_capital.research.opportunity_execution import (
    Plan,
    evidence_trip,
    plan,
    validate_extension,
)
from ordivon_capital.research.opportunity_replay import reconstruct
from ordivon_capital.research.opportunity_resume import (
    RETRY_DELAY_MS,
    RETRY_REASONS,
    RETRY_WINDOW_MS,
    TAPE_FLUSH_MS,
    decision,
    ready_ms,
)
from ordivon_capital.research.perp_experiment import (
    DAY,
    HISTORY,
    TRAIN,
    VALID,
    digest,
    validate_panel,
)
from ordivon_capital.research.registration_protocol import identity as _id
from ordivon_capital.research.signal_admission import SignalProof, check_proof
from ordivon_capital.trading.usdm_protocol import require

DDL = """

CREATE TABLE IF NOT EXISTS public.research_flow_events (
 experiment text NOT NULL, seq int NOT NULL, receipt text NOT NULL UNIQUE, body jsonb NOT NULL,
 PRIMARY KEY (experiment,seq));
CREATE INDEX IF NOT EXISTS flow_control ON public.research_flow_events (experiment,seq DESC)
 WHERE body->>'kind' IN ('START','RESUME','PAUSE');
CREATE TABLE IF NOT EXISTS public.research_flow_labels (
 experiment text NOT NULL, ordinal int NOT NULL, receipt text NOT NULL UNIQUE, body jsonb NOT NULL,
 PRIMARY KEY (experiment,ordinal));
CREATE TABLE IF NOT EXISTS public.research_opportunities(
 experiment text NOT NULL, segment text NOT NULL, source_receipt text NOT NULL,
 ledger_digest text NOT NULL, body jsonb NOT NULL,
 PRIMARY KEY(experiment,segment,source_receipt));
CREATE TABLE IF NOT EXISTS public.research_ioc_events(
 experiment text NOT NULL, opportunity text NOT NULL, seq int NOT NULL, receipt text NOT NULL UNIQUE,
 body jsonb NOT NULL, PRIMARY KEY(opportunity,seq));
CREATE INDEX IF NOT EXISTS research_ioc_experiment_idx ON public.research_ioc_events(experiment,opportunity,seq);
"""


def _sources(db, experiment, expected=None):
    rows = lab.read_rows(db, experiment)
    require(expected is None or (rows and rows[-1][1] == expected), "STALE_RECEIPT")
    require(len(rows) >= 4, "TEST_REQUIRED")
    data = lab.payloads(rows)
    spec, snap = data[:2]
    cut = spec["cut"]
    require(
        digest(spec["contract"]) == spec["contractDigest"]
        and digest(snap["panel"]) == snap["snapshotDigest"],
        "CORRUPT_OPPORTUNITY_SOURCE",
    )
    lab.verify_decisions(rows)
    validate_panel(snap["panel"], cut - HISTORY * DAY, HISTORY)
    refs = {
        "validation": (2, cut - (HISTORY - TRAIN) * DAY, cut - (HISTORY - VALID) * DAY),
        "historicalOOS": (3, cut - (HISTORY - VALID) * DAY, cut),
    }
    forward = [i for i, p in enumerate(data) if i >= 5 and "forward" in p]
    if forward:
        refs["forwardPaper"] = (
            forward[-1],
            snap["paperStartMs"],
            snap["paperStartMs"] + lab.checkpoint(rows)["paperDays"] * DAY,
        )
    for i, start, end in refs.values():
        metrics = data[i]["metrics"]
        require(
            metrics["startMs"] == start and metrics["endMs"] + 1 == end,
            "OPPORTUNITY_PARTITION_CHANGED",
        )
    return rows, refs


def sync(db: Connection, experiment: str, expected: str | None = None) -> dict:
    with db.transaction():
        if expected is not None:
            _lock(db, experiment)
        rows, refs = _sources(db, experiment, expected)
        data = lab.payloads(rows)
        summary = {}
        for w, (i, _, _) in refs.items():
            panel = lab.forward_panel(data) if w == "forwardPaper" else data[1]["panel"]
            receipt = rows[i][1]
            metrics = data[i]["metrics"]
            groups = reconstruct(data[0], panel, metrics, data[2]["model"], receipt)
            doc = dict(
                experiment=experiment,
                window=w,
                sourceReceipt=receipt,
                snapshotDigest=digest(panel),
                origin="RECONSTRUCTED",
                fundingIncluded=True,
                tradeDigest=metrics["candidate"]["tradeDigest"],
                groups=groups,
            )
            h = digest(doc)
            db.execute(
                """INSERT INTO public.research_opportunities
                (experiment,segment,source_receipt,ledger_digest,body)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (experiment, w, receipt, h, Jsonb(doc)),
            )
            require(
                _projection(db, experiment, w, receipt)["ledgerDigest"] == h, "OPPORTUNITY_CONFLICT"
            )
            summary[w] = dict(
                sourceReceipt=receipt,
                ledgerDigest=h,
                groupCount=len(groups),
                tradeCount=sum(len(g["trades"]) for g in groups),
                netUSDT=total(groups)["netUSDT"],
            )
        return dict(
            experiment=experiment, receipt=rows[-1][1], windows=summary, financialWrites=False
        )


def _projection(db, eid, window, receipt):
    record = db.execute(
        """SELECT ledger_digest,body FROM public.research_opportunities
        WHERE experiment=%s AND segment=%s AND source_receipt=%s""",
        (eid, window, receipt),
    ).fetchone()
    require(record, "SYNC_OPPORTUNITIES_REQUIRED")
    h, doc = record
    require(
        digest(doc) == h
        and doc["sourceReceipt"] == receipt
        and doc["window"] == window
        and doc["experiment"] == eid,
        "CORRUPT_OPPORTUNITY_LEDGER",
    )
    return dict(**doc, ledgerDigest=h)


def query(
    db: Connection,
    experiment: str,
    window: Window | None = None,
    symbol: str | None = None,
    side: Side | None = None,
    limit: int = 10,
    offset: int = 0,
) -> dict:
    if window is None:
        has_lab, has_ioc = db.execute(
            """SELECT EXISTS (SELECT 1 FROM public.research_events WHERE experiment=%s),
                      EXISTS (SELECT 1 FROM public.research_ioc_events WHERE experiment=%s)""",
            (experiment, experiment),
        ).fetchone()
        require(has_lab or has_ioc, "UNKNOWN_EXPERIMENT")
        window = "historicalOOS" if has_lab else "executionPaper"
    if window == "executionPaper":
        doc = _execution_projection(db, experiment)
    else:
        rows, refs = _sources(db, experiment)
        require(window in refs, "UNAVAILABLE_WINDOW")
        doc = _projection(db, experiment, window, rows[refs[window][0]][1])
    groups = doc.pop("groups")
    result = page(groups, symbol, side, limit, offset)
    if window == "executionPaper" and result["distribution"]["groupCount"] == 0:
        result["distribution"]["netUSDT"] = None
    return dict(**doc, **result)


def _clock(db):
    return db.execute(
        "SELECT floor(extract(epoch FROM clock_timestamp())*1000)::bigint"
    ).fetchone()[0]


def _lock(db, oid):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (oid,))


def _event(db, oid, spec, timestamp, prior=None, evidence=None, *, signal_proof=None):
    seq = prior["sequence"] + 1 if prior else 0
    body = dict(
        experiment=spec["experiment"],
        opportunity=oid,
        sequence=seq,
        previous=prior["receipt"] if prior else None,
        state=evidence["state"] if evidence else "REGISTERED",
        spec=spec,
        readyMs=ready_ms(spec),
        registeredMs=prior["registeredMs"] if prior else timestamp,
        settledMs=timestamp if prior else None,
        evidence=evidence,
        financialWrites=False,
    )
    proof = prior.get("signalProof") if prior else signal_proof
    if proof is not None:
        check_proof(proof, spec)
        body["signalProof"] = proof
    receipt = digest(body)
    db.execute(
        """INSERT INTO public.research_ioc_events
        (experiment,opportunity,seq,receipt,body) VALUES(%s,%s,%s,%s,%s)""",
        (spec["experiment"], oid, seq, receipt, Jsonb(body)),
    )
    return dict(**body, receipt=receipt)


def _heads(db, *, eid=None, oid=None) -> list[dict]:
    records = db.execute(
        """SELECT experiment,opportunity,seq,receipt,body FROM public.research_ioc_events
          WHERE (%s::text IS NULL OR experiment=%s) AND (%s::text IS NULL OR opportunity=%s)
          ORDER BY opportunity,seq""",
        (eid, eid, oid, oid),
    )
    heads = {}
    for key, identifier, seq, receipt, body in records:
        prev = heads.get(identifier)
        spec = body["spec"]
        check_proof(body.get("signalProof"), spec)
        require(
            body["experiment"] == spec["experiment"] == key
            and _id(spec) == identifier == body["opportunity"]
            and body["financialWrites"] is False
            and seq == body["sequence"]
            and receipt == digest(body)
            and body["registeredMs"] < spec["entry_ms"],
            "CORRUPT_IOC_RECEIPT",
        )
        if not prev:
            require(
                seq == 0
                and body["previous"] is None
                and body["evidence"] is None
                and body["state"] == "REGISTERED"
                and body["settledMs"] is None,
                "MISSING_REGISTRATION",
            )
        else:
            require(
                prev["state"] in ("REGISTERED", "INCOMPLETE")
                and seq == prev["sequence"] + 1
                and body["previous"] == prev["receipt"]
                and body["registeredMs"] == prev["registeredMs"]
                and spec == prev["spec"]
                and body.get("signalProof") == prev.get("signalProof")
                and body["settledMs"] >= max(ready_ms(spec), prev["settledMs"] or 0)
                and body["state"] == body["evidence"]["state"],
                "ILLEGAL_IOC_TRANSITION",
            )
            evidence_trip(identifier, spec, body["evidence"])
            validate_extension(prev["evidence"], body["evidence"])
        heads[identifier] = dict(**body, receipt=receipt)
    return sorted(heads.values(), key=lambda row: (row["registeredMs"], row["opportunity"]))


def inspect_registration(db: Connection, opportunity: str) -> dict:
    rows = _heads(db, oid=opportunity)
    require(len(rows) == 1, "UNKNOWN_OPPORTUNITY")
    return rows[0]


def list_registrations(
    db: Connection, experiment: str | None = None, limit: int = 10, offset: int = 0
) -> dict:
    require(
        type(limit) is int and 1 <= limit <= 100 and type(offset) is int and offset >= 0,
        "INVALID_PAGE",
    )
    rows = _heads(db, eid=experiment)
    if experiment is None:
        rows.reverse()
    end = offset + limit
    return dict(
        experiment=experiment,
        entries=rows[offset:end],
        nextOffset=end if end < len(rows) else None,
        financialWrites=False,
    )


def register(
    db: Connection,
    experiment: str,
    symbol: str,
    side: Side,
    quantity: str,
    entry_ms: int,
    exit_ms: int,
    entry_limit: str,
    exit_limit: str,
    planned_risk_usdt: str,
    latency_ms: int = 0,
    depth_fraction: str = "1",
    max_gap_ms: int = 2000,
    *,
    admit: Callable[[Plan], None] | None = None,
    signal_proof: SignalProof | None = None,
) -> dict:
    spec = plan(
        experiment,
        symbol,
        side,
        quantity,
        entry_ms,
        exit_ms,
        entry_limit,
        exit_limit,
        planned_risk_usdt,
        latency_ms,
        depth_fraction,
        max_gap_ms,
    )
    oid = _id(spec)
    with db.transaction():
        if admit is not None:
            db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        _lock(db, oid)
        rows = _heads(db, oid=oid)
        if rows:
            require(
                spec == rows[0]["spec"]
                and (signal_proof is None or signal_proof == rows[0].get("signalProof")),
                "REGISTRATION_CONFLICT",
            )
            return rows[0]
        if signal_proof is not None:
            check_proof(signal_proof, spec)
            _lock(db, experiment)
            source = lab.read_rows(db, experiment)
            require(
                source
                and source[-1][1] == signal_proof["experimentReceipt"]
                and source[-1][2]["phase"] == "PAPER",
                "STALE_RECEIPT",
            )
        if admit:
            admit(spec)
        at = _clock(db)
        require(at < entry_ms, "PAST_DECISION")
        return _event(db, oid, spec, at, signal_proof=signal_proof)


def settle(db: Connection, opportunity: str, reader: Callable[[Plan], dict]) -> dict:
    with db.transaction():
        _lock(db, opportunity)
        prev = inspect_registration(db, opportunity)
        if prev["state"] not in ("REGISTERED", "INCOMPLETE"):
            return prev
        spec = prev["spec"]
        now = _clock(db)
        require(now >= ready_ms(spec), "WAIT_FOR_EXIT_WINDOW")
        if decision(prev, now)["nextAction"] in ("REVIEW_REMAINDER", "EXCLUDE_INTERVAL"):
            return prev
        evidence = reader(spec.copy())
        evidence_trip(opportunity, spec, evidence)
        validate_extension(prev["evidence"], evidence)
        if prev["evidence"] == evidence:
            return prev
        at = _clock(db)
        require(at >= max(ready_ms(spec), prev["settledMs"] or 0), "RESEARCH_CLOCK_REGRESSION")
        return _event(db, opportunity, spec, at, prev, evidence)


def _execution_projection(db, experiment):
    heads = _heads(db, eid=experiment)
    require(heads, "UNKNOWN_EXECUTION_EXPERIMENT")
    counts = Counter(row["state"] for row in heads)
    journal = execution_ledger(heads)
    receipt = digest([row["receipt"] for row in heads])
    with localcontext(prec=72):
        groups = components(
            [
                evidence_trip(r["opportunity"], r["spec"], r["evidence"])
                for r in heads
                if r["state"] == "CLOSED"
            ]
        )
    return dict(
        experiment=experiment,
        window="executionPaper",
        sourceReceipt=receipt,
        snapshotDigest=digest([row["evidence"]["tapeDigest"] for row in heads if row["evidence"]]),
        ledgerDigest=digest([receipt, groups]),
        origin="PRE_REGISTERED",
        fundingIncluded=False,
        executionOnly=True,
        slippageEmbeddedInFills=True,
        distributionScope="CLOSED_CONDITIONAL",
        groups=groups,
        executionCounts=dict(counts),
        executionTotal=len(heads),
        unresolved=journal["unresolvedCount"],
        executionLedger=journal,
    )


DUE_PAGE_SIZE = 32


def pending(
    db: Connection, now_ms: int, limit: int = DUE_PAGE_SIZE, *, after: str = ""
) -> list[str]:
    require(
        type(now_ms) is int and type(limit) is int and 0 < limit <= 256 and type(after) is str,
        "INVALID_DUE_QUERY",
    )
    rows = db.execute(
        """
        SELECT e.opportunity FROM public.research_ioc_events e
        CROSS JOIN LATERAL (
            SELECT (e.body->'spec'->>'exit_ms')::bigint + (e.body->'spec'->>'latency_ms')::bigint
                + (e.body->'spec'->>'max_gap_ms')::bigint + %(flush)s AS ready_ms
        ) due
        WHERE (e.seq=0 AND e.body->>'state'='REGISTERED'
           OR (e.body->>'state'='INCOMPLETE'
             AND (e.body->'evidence'->'reasons'->>0) = ANY(%(reasons)s::text[])
             AND (e.body->>'settledMs')::bigint + %(delay)s <= %(now)s
             AND due.ready_ms + %(window)s >= %(now)s))
        AND NOT EXISTS (SELECT 1 FROM public.research_ioc_events next
             WHERE next.opportunity=e.opportunity AND next.seq>e.seq)
        AND due.ready_ms <= %(now)s
        AND e.opportunity > %(after)s
        ORDER BY e.opportunity LIMIT %(limit)s
    """,
        dict(
            after=after,
            flush=TAPE_FLUSH_MS,
            reasons=list(RETRY_REASONS),
            delay=RETRY_DELAY_MS,
            window=RETRY_WINDOW_MS,
            now=now_ms,
            limit=limit,
        ),
    )
    return [r[0] for r in rows]


def due_work(db: Connection, cutoff_ms: int) -> Iterator[str]:
    # Immutable IDs advance even if settlement appends no event. A fixed cutoff
    # leaves newly maturing work for the scheduler's next deadline check.
    page = pending(db, cutoff_ms)
    while page:
        yield from page
        if len(page) < DUE_PAGE_SIZE:
            break
        page = pending(db, cutoff_ms, after=page[-1])
