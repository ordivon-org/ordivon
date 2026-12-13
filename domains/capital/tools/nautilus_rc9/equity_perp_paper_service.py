"""Continuous, public-only Binance equity-perpetual Paper runner."""

from __future__ import annotations

import argparse
import json
import os
import signal
import time
from dataclasses import asdict
from pathlib import Path
from threading import Event

import psycopg
from equity_perp_native_fill import match

from ordivon_capital.accounting.postgres_ledger import PostgresAccountingLedger
from ordivon_capital.applications.equity_perp_paper_ledger import (
    FUNDING_TIME_TOLERANCE_MS,
    Execution,
    readback,
)
from ordivon_capital.applications.equity_perp_paper_product import Plan, RunConfig, require
from ordivon_capital.applications.equity_perp_paper_signal import SignalHistory
from ordivon_capital.applications.paper_execution_journal import Journal, lock_key
from ordivon_capital.applications.paper_hourly_history import latest_complete_close
from ordivon_capital.applications.paper_order_reservation import BudgetExceeded
from ordivon_capital.markets.equity_perp_paper_feed import (
    BinancePerpPublic,
    PublicReadTimeout,
    StaleQuote,
)


def report(config, event, **fields):
    print(event, json.dumps({"symbol": config.symbol, **fields}, sort_keys=True), flush=True)


class Session:
    def __init__(self, dsn, config, source, lock, matcher=match):
        self.config, self.source, self.matcher = config, source, matcher
        self.ledger = PostgresAccountingLedger(dsn, paper_events=True)
        owner = (lock, lock_key(config.stream))
        self.signal = SignalHistory(
            Journal(dsn, config.stream + ":policy", self.ledger, owner=owner), signed=config.signed
        )
        self.execution = Execution(
            Journal(dsn, config.stream + ":execution", self.ledger, owner=owner), config
        )
        bootstrap = {}
        if self.execution.journal.cursor is None:
            mark = source.mark()
            bootstrap = {"now": mark.time, "due": mark.next_funding}
        self.state = self.execution.load(self.signal.targets, **bootstrap)
        if self.state.pending is not None:
            self.fill()
            report(config, "PERP_PENDING_RECOVERED", **self.state.recovery())
        if self.state.fee_schedule != config.fee_schedule:
            schedule = config.fee_schedule
            require(
                schedule.observed_at_ms is not None
                and schedule.observed_at_ms <= time.time_ns() // 1_000_000,
                "new Paper fee schedule requires completed provider evidence",
            )
            self.commit(
                f"fee-schedule:{schedule.observed_at_ms}",
                {
                    "kind": "fee_schedule",
                    "schedule": asdict(schedule),
                    "source": "BINANCE_USDM_COMMISSION_RATE",
                },
            )
            report(config, "PERP_PAPER_FEE_SCHEDULE", **asdict(schedule))
        self.rules = None
        self.rules_checked = float("-inf")
        report(config, "PERP_PAPER_RECOVERED", **self.state.recovery())

    def commit(self, identity, document):
        self.state = self.execution.commit(self.state, identity, document)

    def fill(self):
        observed = self.matcher(self.state.active_config(self.config), self.state.pending)
        self.commit(
            f"fill:intent:{len(self.state.fills) + 1}", {"kind": "fill", "observed": observed}
        )
        report(self.config, "PERP_PAPER_FILL", **observed, **self.state.recovery())

    def funding_schedule(self, mark):
        state = self.state
        if mark.next_funding == state.funding_due and mark.time < state.funding_due:
            return True
        if mark.next_funding < state.funding_due:
            self.commit(
                f"funding-schedule:{mark.next_funding}",
                {
                    "kind": "funding_schedule",
                    "due": mark.next_funding,
                    "observed": mark.time,
                },
            )
            return True

        rates = self.source.funding(max(state.origin, state.last_rate) + 1, mark.time)
        if state.last_rate < state.funding_due - FUNDING_TIME_TOLERANCE_MS and (
            not rates or abs(rates[0].ts - state.funding_due) >= FUNDING_TIME_TOLERANCE_MS
        ):
            return False
        for row in rates:
            lots = next((p.lots for p in reversed(self.state.fills) if p.opened < row.ts), 0)
            before = self.state.funding
            self.commit(
                f"funding:{row.ts}", {"kind": "funding", "settlement": asdict(row), "lots": lots}
            )
            report(
                self.config,
                "PERP_PAPER_FUNDING",
                funding_time=row.ts,
                rate=row.rate,
                mark=row.mark,
                charged_lots=lots,
                delta_minor=self.state.funding - before,
                **self.state.recovery(),
            )
        if mark.next_funding > self.state.funding_due:
            self.commit(
                f"funding-schedule:{mark.next_funding}",
                {
                    "kind": "funding_schedule",
                    "due": mark.next_funding,
                    "observed": mark.time,
                },
            )
        return mark.time < self.state.funding_due

    def tick(self):
        try:
            return self._tick()
        except PublicReadTimeout:
            return {"phase": "WAITING_FOR_PUBLIC_DATA", "reason": "PUBLIC_READ_TIMEOUT"}

    def _tick(self):
        mark = self.source.mark()
        if not self.funding_schedule(mark):
            return {"phase": "FUNDING_WAIT", "mark": mark.price}
        signal = self.signal
        if signal.state.last_close_ms != latest_complete_close(mark.time):
            signal.advance(mark.time, self.source.bars)
        now = time.monotonic()
        if now - self.rules_checked >= 60:
            self.rules = self.source.rules()
            self.rules_checked = now
        try:
            book = self.source.book()
        except StaleQuote:
            return {
                "phase": "WAITING_FOR_FRESH_BOOK",
                "target": signal.state.target,
                "policy_close": signal.state.last_close_ms,
            }
        if book.ts >= self.state.funding_due:
            return {"phase": "FUNDING_WAIT", "mark": mark.price}
        if latest_complete_close(book.ts) != signal.state.last_close_ms:
            return {"phase": "WAITING_FOR_CLOSED_BAR", "quote_ms": book.ts}

        target = signal.state.target
        fields = {
            "phase": "READY",
            "target": target,
            "quote_ms": book.ts,
            "mark": mark.price,
            "bid": book.bid,
            "ask": book.ask,
            "policy_close": signal.state.last_close_ms,
        }
        if self.state.lots != target * self.config.clip_lots and book.ts > max(
            self.state.last_fill, self.state.origin
        ):
            plan = Plan.towards(
                self.config,
                self.state.lots,
                signal.state.last_close_ms,
                target,
                book,
                mark.price,
                self.rules,
            )
            try:
                plan.expected_fill(self.state.active_config(self.config))
            except ValueError as exc:
                return {**fields, "phase": "ORDER_DEFERRED", "reason": str(exc)}
            try:
                self.commit(
                    f"intent:{len(self.state.fills) + 1}",
                    {"kind": "intent", "plan": plan.document()},
                )
            except BudgetExceeded:
                return {**fields, "phase": "ACCOUNT_LIMIT_REACHED"}
            self.fill()
        return fields


def run(dsn, config, source, stop, *, interval=5):
    with psycopg.connect(dsn, autocommit=True) as owner:
        require(
            owner.execute("SELECT pg_try_advisory_lock(%s)", (lock_key(config.stream),)).fetchone()[
                0
            ],
            "Paper stream already owned",
        )
        session = Session(dsn, config, source, owner)
        last_log = float("-inf")
        previous = None
        while not stop.is_set():
            market = session.tick()
            if market["phase"] != previous or time.monotonic() - last_log >= 30:
                report(config, "PERP_PAPER_OBSERVATION", **market, **session.state.recovery())
                previous, last_log = market["phase"], time.monotonic()
            stop.wait(interval)
        report(config, "PERP_PAPER_STOPPED", **session.state.recovery())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument(
        "--binding", type=Path, default=Path("/etc/ordivon-capital-paper/public-binding.json")
    )
    parser.add_argument("--readback", action="store_true")
    args = parser.parse_args()
    config = RunConfig.load(args.config)
    dsn = os.environ["ORDIVON_CAPITAL_PAPER_PG_DSN"]
    if args.readback:
        print(json.dumps(readback(dsn, config), ensure_ascii=False))
        return
    require(config.signed, "legacy Paper streams are recovery-only")
    cfg = psycopg.conninfo.conninfo_to_dict(dsn)
    require(
        cfg.get("host") == "127.0.0.1"
        and cfg.get("dbname") == "ordivon_paper"
        and cfg.get("user") == "ordivon_capital_paper",
        "dedicated Paper database required",
    )
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    run(dsn, config, BinancePerpPublic(config.symbol, args.binding), stop)


if __name__ == "__main__":
    main()
