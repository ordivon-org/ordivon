"""Paper sweep driver. Notifications invalidate a snapshot, never authorize work."""

import json
import os
from pathlib import Path
from time import monotonic

import psycopg
from psycopg import Connection

from ordivon_capital.applications import finance_p0, flow_learning, flow_store
from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.research.adaptive_paper import Residual
from ordivon_capital.research.flow_wake import Reason, Schedule, delay_ms, first
from ordivon_capital.research.opportunity_resume import RETRY_DELAY_MS, decision
from ordivon_capital.trading.usdm_protocol import require

DDL = """
CREATE OR REPLACE FUNCTION public.research_paper_wake() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  PERFORM pg_catalog.pg_notify('ordivon_paper_wake', '');
  RETURN NULL;
END
$$;
""" + "".join(
    f"""
CREATE OR REPLACE TRIGGER research_paper_wake AFTER INSERT ON public.{journal}
FOR EACH STATEMENT EXECUTE FUNCTION public.research_paper_wake();
"""
    for journal in (
        "research_flow_events",
        "research_ioc_events",
        "research_flow_exit_events",
        "research_flow_labels",
    )
)


def ioc_at(head: dict, now: int, start: int | None, attempted: frozenset[str]) -> int | None:
    status = decision(head, now)
    at = status["retryAtMs"]
    until = status["retryUntilMs"]
    # A replay with identical evidence appends nothing. Defer only the exact
    # receipt attempted by this sweep, never an unvisited batch or new head.
    if (
        at is not None
        and until is not None
        and start is not None
        and at <= start
        and head["receipt"] in attempted
    ):
        return min(start + RETRY_DELAY_MS, until + 1)
    return at


def schedule(
    run: flow_store.Run,
    heads: list[dict],
    labels: dict,
    residuals: list[Residual],
    now: int,
    revision: str,
    start: int | None = None,
    attempted: frozenset[str] = frozenset(),
) -> Schedule:
    deadlines: dict[Reason, int] = {}

    def add(reason: Reason, at: int) -> None:
        deadlines[reason] = min(at, deadlines.get(reason, at))

    # The IOC ledger remains independently settleable across pause or upgrade.
    for head in heads:
        at = ioc_at(head, now, start, attempted)
        if at is not None:
            add("IOC_SETTLEMENT" if head["state"] == "REGISTERED" else "IOC_RETRY", at)
    if run.enabled and run.revision == revision:
        if not deadlines and run.rounds < run.config["cycles"]:
            add("ROUND", run.last["nextMs"] if run.last else run.stamp)
        for at in flow_learning.pending(run, labels).values():
            add("SHADOW_REPLAY", at)
        for row in residuals:
            if row["nextAction"] == "PLAN":
                add("RESIDUAL", now)
            elif row["nextAction"] == "SETTLE" or (
                row["state"] == "WAIT" and run.config.get("adaptive", {}).get("reduceAttempts", 0)
            ):
                add("RESIDUAL", row["readyMs"])
    due = min(deadlines.values(), default=None)
    return Schedule(
        observedMs=now,
        readyMs=due,
        reasons=sorted(key for key, at in deadlines.items() if at == due),
        overdueMs=None if due is None else max(0, now - due),
    )


def deadline(
    db: Connection,
    root: Path,
    revision: str,
    start: int | None = None,
    attempted: frozenset[str] = frozenset(),
) -> int | None:
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        now = ledger._clock(db)
        due = None
        # Include standalone registrations, without folding closed journals.
        for head, receipt in db.execute("""
            SELECT e.body, e.receipt FROM public.research_ioc_events e
            WHERE e.body->>'state' IN ('REGISTERED','INCOMPLETE')
            AND NOT EXISTS (SELECT 1 FROM public.research_ioc_events n
                 WHERE n.opportunity=e.opportunity AND n.seq>e.seq)
        """):
            due = first(due, ioc_at(head | {"receipt": receipt}, now, start, attempted))
        for eid, state in flow_store.runs(db).items():
            if state == "PAUSE":
                continue
            try:
                run = flow_store.load(db, eid)
                if run.revision != revision:
                    continue
                heads = run.heads(db)
                labels = flow_learning.read(db, run)
                residuals = flow_learning.residuals(db, root, run, heads, now, revision)
                view = schedule(run, heads, labels, residuals, now, revision, start, attempted)
                at = view["readyMs"]
                # PLAN has no stored timestamp. Treat an immediately actionable
                # PLAN left behind after a sweep like any other overdue row.
                if start is not None and at == now and "RESIDUAL" in view["reasons"]:
                    at = start
                due = first(due, at)
            except (ValueError, KeyError, TypeError) as exc:
                # A bad flow must not starve unrelated deadlines.
                print(json.dumps(dict(flow=eid, error=finance_p0.safe_reason(exc))), flush=True)
        return due


def listen(db: Connection) -> bool:
    require(db.autocommit, "INDEPENDENT_TRANSACTION_REQUIRED")
    if not db.execute(
        "SELECT pg_try_advisory_lock(hashtextextended('ordivon_paper_wake',0))"
    ).fetchone()[0]:
        return False
    # Commit LISTEN before startup replay so concurrent registrations cannot
    # fall between the first snapshot and the first blocking wait.
    db.execute("LISTEN ordivon_paper_wake")
    return True


def wait(db: Connection, timeout_ms: int) -> bool:
    until = monotonic() + timeout_ms / 1000
    while (left := until - monotonic()) > 0:
        batch = list(db.notifies(timeout=left, stop_after=1))
        if any(msg.pid != db.info.backend_pid for msg in batch):
            return True
    return False


def serve(db: Connection, revision: str) -> None:
    if not listen(db):
        return
    while True:
        start = ledger._clock(db)
        result = finance_p0.sweep(db)
        if not result["ok"]:
            print(json.dumps(result), flush=True)
        attempted = frozenset(
            row["receipt"]
            for row in result["results"]
            if "opportunity" in row and row.get("state") == "INCOMPLETE"
        )
        due = deadline(db, tape.ROOT, revision, start, attempted)
        wait(db, delay_ms(start, ledger._clock(db), due))


def main() -> None:
    revision = (Path(__file__).resolve().parents[3] / "REVISION").read_text().strip()
    with psycopg.connect(
        os.environ["ORDIVON_RESEARCH_DSN"],
        connect_timeout=3,
        autocommit=True,
        application_name="ordivon_paper_wake",
        options="-c lock_timeout=5000 -c statement_timeout=60000",
    ) as db:
        require(
            db.info.dbname == "ordivon_research" and db.info.user == "ordivon_research",
            "WRONG_STORE",
        )
        serve(db, revision)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(json.dumps(dict(error=finance_p0.safe_reason(error))), flush=True)
        raise SystemExit(1) from None
