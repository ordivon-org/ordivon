"""Per-operation public capture claims; PG is authoritative for registration."""

import sqlite3
from contextlib import closing

from psycopg.pq import TransactionStatus

from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.markets.equity_perp_product import require
from ordivon_capital.research.registration_protocol import (
    Action,
    Knowledge,
    Phase,
    binding,
    knowledge,
    transition,
)


def require_independent(db):
    require(
        db.autocommit and db.info.transaction_status == TransactionStatus.IDLE,
        "INDEPENDENT_TRANSACTION_REQUIRED",
    )


def prepare(db, spec):
    key = binding(spec)
    db.execute(
        """INSERT INTO capture_claims
        (opportunity,experiment,spec_digest,symbol,until_ms,phase)
        VALUES(:opportunity,:experiment,:spec_digest,:symbol,:until_ms,'PENDING')
        ON CONFLICT(opportunity) DO NOTHING""",
        key,
    )
    existing = lookup(db, key["opportunity"])
    require(
        existing["phase"] == "PENDING" and all(existing[k] == v for k, v in key.items()),
        "REGISTRATION_CONFLICT",
    )


def lookup(db, oid):
    with closing(db.cursor()) as c:
        c.row_factory = sqlite3.Row
        row = c.execute("SELECT * FROM capture_claims WHERE opportunity=?", (oid,)).fetchone()
        return dict(row) if row else None


def reconcile(db, root, oid):
    from ordivon_capital.applications import opportunity_ledger as ledger

    require_independent(db)
    # Match registration lock order. The SELECT must get a snapshot after acquiring the PG fence.
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        ledger._lock(db, oid)
        rows = ledger._heads(db, oid=oid)
        head = rows[0] if rows else None
        now = ledger._clock(db)
        with (
            closing(
                sqlite3.connect((root / "tape.sqlite").as_uri() + "?mode=rw", uri=True, timeout=4)
            ) as local,
            local,
        ):
            local.execute("BEGIN IMMEDIATE")
            claim = lookup(local, oid)
            if not claim and head and binding(head["spec"])["until_ms"] <= now:
                return "EXPIRED"
            phase = Phase[claim["phase"]] if claim else Phase.MISSING
            evidence = knowledge(head, claim, fenced=True)
            action = transition(evidence, phase, fenced=True)
            if action in (Action.CONFIRM, Action.COMPENSATE):
                edit = (
                    "UPDATE capture_claims SET phase='CONFIRMED'"
                    if action is Action.CONFIRM
                    else "DELETE FROM capture_claims"
                )
                changed = local.execute(
                    edit
                    + " WHERE opportunity=:opportunity AND spec_digest=:spec_digest AND phase='PENDING'",
                    claim,
                )
                require(changed.rowcount == 1, "CLAIM_CHANGED")
            return action.name


def reconcile_pending(db, root):
    with closing(tape.reader(root)) as local:
        pending = local.execute(
            "SELECT opportunity FROM capture_claims WHERE phase='PENDING' ORDER BY opportunity"
        ).fetchall()
    results = []
    for (oid,) in pending:
        try:
            decision = reconcile(db, root, oid)
            if decision == "REVIEW":
                results.append(dict(opportunity=oid, error="REGISTRATION_EFFECT_CONFLICT"))
            else:
                results.append(dict(opportunity=oid, claim=decision))
        except Exception as exc:
            results.append(dict(opportunity=oid, error=type(exc).__name__))
    return results


def observations(root, heads, now, *, eid=None, oid=None):
    # No advisory lock on a read-only query: PG absence is always UNOBSERVED.
    from ordivon_capital.research.registration_protocol import effect_witness

    with closing(tape.reader(root)) as local:
        local.row_factory = sqlite3.Row
        local.execute("BEGIN")
        legacy = local.execute("SELECT count(*) FROM holds WHERE until_ms>?", (now,)).fetchone()[0]
        claims = {
            r["opportunity"]: dict(r)
            for r in local.execute(
                "SELECT * FROM capture_claims WHERE (? IS NULL OR experiment=?) AND (? IS NULL OR opportunity=?)",
                (eid, eid, oid, oid),
            )
        }
    pg = {row["opportunity"]: row for row in heads}
    entries = []
    for key in sorted(pg.keys() | claims.keys()):
        head = pg.get(key)
        claim = claims.get(key)
        evidence = knowledge(head, claim, fenced=False)
        facts = binding(head["spec"]) if head else claim
        phase = Phase[claim["phase"]] if claim else Phase.MISSING
        if evidence is Knowledge.CONFLICTING or (not head and phase is Phase.CONFIRMED):
            state = "CONFLICTING"
        elif phase is Phase.PENDING:
            state = "CONFIRM_REQUIRED" if head else "PENDING_RECHECK"
        elif facts["until_ms"] <= now:
            state = "EXPIRED"
        elif not claim:
            state = "MISSING_CAPTURE"
        else:
            state = "CONFIRMED"
        action = "NONE"
        if state in ("CONFLICTING", "MISSING_CAPTURE"):
            action = "REVIEW_BINDING"
        if state in ("PENDING_RECHECK", "CONFIRM_REQUIRED"):
            action = "WAIT_FOR_SWEEP"
        row = dict(
            opportunity=key,
            specDigest=facts["spec_digest"],
            symbol=facts["symbol"],
            untilMs=facts["until_ms"],
            phase=phase.name,
            ledger="UNOBSERVED" if evidence is Knowledge.UNKNOWN else evidence.name,
            state=state,
            nextAction=action,
            receipt=head["receipt"] if head else None,
        )
        if oid:
            row["witness"] = effect_witness(head, claim)
        entries.append(row)
    entries.sort(key=lambda e: e["nextAction"] == "NONE")
    return entries, legacy
