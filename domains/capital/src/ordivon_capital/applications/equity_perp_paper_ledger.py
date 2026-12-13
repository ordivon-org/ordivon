"""Equity-perpetual Paper event reducer and PostgreSQL recovery."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from decimal import Decimal as D

import psycopg

from ordivon_capital.accounting.postgres_ledger import PostgresAccountingLedger
from ordivon_capital.applications.equity_perp_paper_product import (
    SEED,
    FeeSchedule,
    Plan,
    RunConfig,
    minor,
)
from ordivon_capital.applications.paper_execution_journal import (
    Journal,
    verified_balance,
    verified_rows,
)
from ordivon_capital.applications.paper_hourly_history import latest_complete_close, replay_policy
from ordivon_capital.applications.paper_order_reservation import PaperReservations, verify_budget
from ordivon_capital.markets.equity_perp_product import Funding, number, require

FUNDING_TIME_TOLERANCE_MS = 60_000


@dataclass(frozen=True)
class Position:
    opened: int
    lots: int


@dataclass(frozen=True)
class State:
    origin: int
    funding_due: int
    cash: int = SEED
    lots: int = 0
    entry: D = D(0)
    fees: int = 0
    funding: int = 0
    realized: int = 0
    fills: tuple[Position, ...] = ()
    settled_rates: int = 0
    last_rate: int = 0
    pending: Plan | None = None
    canceled_lots: int = 0
    fee_schedule: FeeSchedule | None = None

    def exposure_minor(self, config: RunConfig) -> int:
        return minor(abs(self.lots) * number(config.lot) * self.entry)

    def active_config(self, config: RunConfig) -> RunConfig:
        return config.with_fees(self.fee_schedule) if self.fee_schedule else config

    @property
    def last_fill(self) -> int:
        return self.fills[-1].opened if self.fills else 0

    def recovery(self) -> dict:
        return {
            "cash_minor": self.cash,
            "lots": self.lots,
            "average_entry": str(self.entry),
            "fees_minor": self.fees,
            "funding_minor": self.funding,
            "realized_minor": self.realized,
            "fills": len(self.fills),
            "settled_rates": self.settled_rates,
            "last_funding_ms": self.last_rate or None,
            "next_funding_ms": self.funding_due,
            "pending": self.pending is not None,
            "maker_fee": self.fee_schedule.maker if self.fee_schedule else None,
            "taker_fee": self.fee_schedule.taker if self.fee_schedule else None,
            "fees_observed_at_ms": self.fee_schedule.observed_at_ms if self.fee_schedule else None,
        }


def seed(config: RunConfig, now: int, due: int) -> dict:
    require(
        type(now) is int and type(due) is int and 0 < now < due, "invalid initial funding schedule"
    )
    return {
        "kind": "seed",
        "config": asdict(config),
        "origin": now,
        "funding_due": due,
        "cash_minor": SEED,
    }


def settle_trade(state: State, config: RunConfig, fill: dict) -> tuple[State, int]:
    plan = state.pending
    require(plan is not None and fill == plan.expected_fill(config), "native fill mismatch")
    qty, price = number(fill["quantity"]), number(fill["price"])
    fee = fill["fee_minor"]
    count = plan.requested_lots - fill.get("canceled_lots", 0)
    lots = state.lots + plan.side * count
    if plan.side == plan.position_side:
        entry = (state.entry * abs(state.lots) + price * count) / abs(lots)
        realized = 0
    else:
        require(count <= abs(state.lots), "reversal must flatten first")
        realized = minor(plan.position_side * (price - state.entry) * qty)
        entry = state.entry if lots else D(0)
    delta = realized - fee
    return replace(
        state,
        cash=state.cash + delta,
        lots=lots,
        entry=entry,
        pending=None,
        canceled_lots=state.canceled_lots + fill.get("canceled_lots", 0),
        fees=state.fees + fee,
        realized=state.realized + realized,
        fills=(*state.fills, Position(plan.book.ts, lots)),
    ), delta


def transition(config: RunConfig, state: State, event: str, doc: dict) -> tuple[State, int]:
    kind = doc["kind"]
    if kind == "fee_schedule":
        schedule = FeeSchedule(**doc["schedule"])
        previous = state.fee_schedule or config.fee_schedule
        require(
            state.pending is None
            and schedule.observed_at_ms is not None
            and event == f"fee-schedule:{schedule.observed_at_ms}"
            and schedule.observed_at_ms > (previous.observed_at_ms or 0)
            and doc["source"] == "BINANCE_USDM_COMMISSION_RATE",
            "unverified or retrograde Paper commission schedule",
        )
        return replace(state, fee_schedule=schedule), 0
    config = state.active_config(config)
    if kind == "intent":
        plan = Plan.parse(doc["plan"])
        require(
            state.pending is None and event == f"intent:{len(state.fills) + 1}",
            "unexpected or duplicate intent",
        )
        require(
            max(state.last_fill, state.origin) < plan.book.ts < state.funding_due
            and latest_complete_close(plan.book.ts) == plan.close,
            "intent outside settled strategy interval",
        )
        require(
            plan
            == Plan.towards(
                config, state.lots, plan.close, plan.target, plan.book, plan.mark, plan.rules
            ),
            "intent moves away from target",
        )
        fill = plan.expected_fill(config)
        if plan.side == plan.position_side:
            qty, mark = number(config.lot), number(plan.mark)
            # One-times margin, marked unrealized P&L, and sufficient cash for the new fee.
            equity = state.cash + minor((mark - state.entry) * qty * state.lots)
            require(
                equity
                >= minor(mark * qty * (abs(state.lots) + plan.requested_lots)) + fill["fee_minor"],
                "insufficient virtual margin",
            )
        return replace(state, pending=plan), 0

    if kind == "fill":
        require(event == f"fill:intent:{len(state.fills) + 1}", "fill sequence mismatch")
        return settle_trade(state, config, doc["observed"])

    require(state.pending is None, "settle the pending intent before changing funding")
    if kind == "funding":
        funding = Funding(**doc["settlement"])
        require(
            event == f"funding:{funding.ts}" and funding.ts > max(state.origin, state.last_rate),
            "duplicate or retrograde funding",
        )
        if state.last_rate < state.funding_due - FUNDING_TIME_TOLERANCE_MS:
            require(
                abs(funding.ts - state.funding_due) < FUNDING_TIME_TOLERANCE_MS,
                "missing first scheduled funding settlement",
            )
        # Settlement uses the position held before the provider's funding timestamp.
        lots = next((p.lots for p in reversed(state.fills) if p.opened < funding.ts), 0)
        amount = -minor(number(config.lot) * lots * number(funding.mark) * number(funding.rate))
        require(doc["lots"] == lots, "funding exposure mismatch")
        return replace(
            state,
            cash=state.cash + amount,
            funding=state.funding + amount,
            last_rate=funding.ts,
            settled_rates=state.settled_rates + 1,
        ), amount

    if kind == "funding_schedule":
        due, observed = doc["due"], doc["observed"]
        require(
            type(due) is int
            and type(observed) is int
            and event == f"funding-schedule:{due}"
            and state.origin < observed < due
            and due != state.funding_due
            and due > state.last_rate,
            "invalid replacement funding schedule",
        )
        require(
            due < state.funding_due
            or state.last_rate >= state.funding_due - FUNDING_TIME_TOLERANCE_MS,
            "cannot advance an unconfirmed funding schedule",
        )
        return replace(state, funding_due=due), 0
    raise ValueError("unknown Paper execution event")


def replay(config: RunConfig, rows: list, cash: int, signal_targets: dict[int, int]) -> State:
    require(bool(rows), "missing Paper seed")
    first = json.loads(rows[0][3])
    seed_config = RunConfig(**first["config"])
    require(config.stream_contract == seed_config.stream_contract, "Paper run identity changed")
    expected_seed = seed(seed_config, first["origin"], first["funding_due"])
    # Legacy seed records omit the optional fee metadata fields.
    expected_seed["config"] = first["config"]
    require(
        rows[0][1] == "seed" and rows[0][4] == SEED and first == expected_seed,
        "invalid Paper config/seed",
    )
    state = State(first["origin"], first["funding_due"], fee_schedule=seed_config.fee_schedule)
    for _, event, _, body, stored_delta in rows[1:]:
        doc = json.loads(body)
        if doc["kind"] == "intent":
            plan = doc["plan"]
            require(
                signal_targets.get(plan["close"]) == plan["target"],
                "execution intent lacks a committed signal",
            )
        state, delta = transition(config, state, event, doc)
        require(delta == stored_delta, "execution receipt cash effect mismatch")
    require(state.cash == cash, "Paper wallet disagrees with event replay")
    return state


class Execution:
    def __init__(self, journal: Journal, config: RunConfig):
        self.journal, self.config = journal, config
        self.budget = PaperReservations(journal.ledger) if config.signed else None
        if self.budget:
            self.budget.initialize_budget()

    def load(
        self, signal_targets: dict[int, int], *, now: int | None = None, due: int | None = None
    ) -> State:
        if self.journal.cursor is None:
            require(
                now is not None and due is not None, "bootstrap requires a public funding schedule"
            )
            self.journal.append("seed", seed(self.config, now, due), SEED)
        rows = self.journal.rows()
        state = replay(self.config, rows, self.journal.balance(), signal_targets)
        if self.budget:
            with psycopg.connect(self.journal.dsn) as db:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                verify_budget(db, self.config, state, rows)
        return state

    def commit(self, state: State, event: str, doc: dict) -> State:
        updated, delta = transition(self.config, state, event, doc)
        effect = self.budget.effect(self.config, state, updated, doc) if self.budget else None
        self.journal.append(event, doc, delta, account_effect=effect)
        return updated


def readback(dsn: str, config: RunConfig) -> dict:
    """Replay and reconcile both journal streams inside a single read-only snapshot."""
    ledger = PostgresAccountingLedger
    with psycopg.connect(
        dsn, options="-c default_transaction_read_only=on", connect_timeout=4
    ) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        db.execute("SET LOCAL statement_timeout = '5s'")
        policy_key, exec_key = config.stream + ":policy", config.stream + ":execution"
        p, e = (ledger._paper_event_cursor(db, k) for k in (policy_key, exec_key))
        if e is None:
            return {"stream": config.stream, "status": "UNINITIALIZED"}
        signals = verified_rows(db, policy_key, p)
        policy = replay_policy(signals, signed=config.signed)
        targets = {
            row["close_ms"]: row["state"]["target"]
            for _, _, _, raw, _ in signals
            for row in [json.loads(raw)]
        }
        accounts = [
            ledger._account_in_transaction(db, a) for a in ledger.paper_account_ids(exec_key)
        ]
        rows = verified_rows(db, exec_key, e)
        state = replay(config, rows, verified_balance(*accounts), targets)
        return {
            "stream": config.stream,
            "symbol": config.symbol,
            "status": "VERIFIED",
            "shared_budget": verify_budget(db, config, state, rows) if config.signed else None,
            "exposure_minor": state.exposure_minor(config),
            "fill_times_ms": [f.opened for f in state.fills],
            "execution_cursor": e,
            "policy_cursor": p,
            "target": policy.target,
            "target_lots": policy.target * config.clip_lots,
            "canceled_lots": state.canceled_lots,
            "resume": "MATCH_FROZEN_PAPER_INTENT"
            if state.pending
            else "CHECK_FUNDING_THEN_SYNC_BARS",
            **state.recovery(),
        }
