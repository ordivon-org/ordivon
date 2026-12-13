"""Exercise the same Paper session and native matcher through real PostgreSQL crashes."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import psycopg
from equity_perp_paper_service import Session

from ordivon_capital.applications.equity_perp_paper_ledger import readback
from ordivon_capital.applications.equity_perp_paper_product import (
    SEED,
    RunConfig,
    minor,
)
from ordivon_capital.applications.paper_execution_journal import lock_key
from ordivon_capital.markets import equity_perp_paper_feed as feed
from ordivon_capital.markets.equity_perp_paper_feed import Mark
from ordivon_capital.markets.equity_perp_product import Book, Funding, Rules, number
from ordivon_capital.research.paper_hourly_policy import HOUR_MS

NOW = 1_800_000_010_000
FIRST = NOW + 60_000
SECOND = NOW + 180_000
THIRD = NOW + 2 * HOUR_MS


class Fixture:
    stage = 0
    history_available = True

    def __init__(self, symbol, nonce, signed=False):
        self.signed = signed
        self.symbol, self.nonce = symbol, nonce

    def mark(self):
        t = [NOW, FIRST + 5_000, SECOND + 5_000, NOW + HOUR_MS][self.stage]
        due = [FIRST, SECOND, THIRD, THIRD][self.stage]
        if self.signed:
            return Mark(t, "630" if self.stage == 3 else "600", due)
        return Mark(t, "90" if self.stage == 3 else "100", due)

    def rules(self):
        return Rules(
            self.symbol, self.symbol.removesuffix("USDT"), ".01", ".01", ".01", ".01", "10", "5"
        )

    def book(self):
        self.nonce += 1
        if self.signed:
            return Book(
                self.mark().time + self.nonce,
                "629.99" if self.stage == 3 else "600.00",
                "630.00" if self.stage == 3 else "600.01",
                "0.01" if self.nonce == 1 else "5.00",
                "5.00",
            )
        return Book(
            self.mark().time + self.nonce,
            "90.00" if self.stage == 3 else "99.99",
            "90.01" if self.stage == 3 else "100.00",
            "5.00",
            "5.00",
        )

    def bars(self, start, end, limit):
        def price(t):
            if self.signed:
                return str(
                    630 if t >= NOW // HOUR_MS * HOUR_MS else 599 + NOW // HOUR_MS - t // HOUR_MS
                )
            return "90" if t >= NOW // HOUR_MS * HOUR_MS else str(100 + (t // HOUR_MS) % 1000)

        return [
            [
                t,
                "0",
                "0",
                "0",
                price(t),
                "0",
                t + HOUR_MS - 1,
            ]
            for t in range(start, end + 1, HOUR_MS)
        ][:limit]

    def funding(self, start, end):
        price = "600" if self.signed else "100"
        rates = (Funding(FIRST + 2, "0.001", price), Funding(SECOND + 1, "-0.0005", price))
        return [row for row in rates if self.history_available and start <= row.ts <= end]


def die(*_):
    os.kill(os.getpid(), signal.SIGKILL)


def child(dsn, config, mode):
    fixture = Fixture(config.symbol, 0 if mode == "intent" else 50, config.signed)
    if mode in {"resume", "verify"}:
        fixture.stage = 1 if mode == "resume" else 3
    with psycopg.connect(dsn, autocommit=True) as lock:
        assert lock.execute(
            "SELECT pg_try_advisory_lock(%s)", (lock_key(config.stream),)
        ).fetchone()[0]
        kw = {"matcher": die} if mode == "intent" else {}
        session = Session(dsn, config, fixture, lock, **kw)
        if mode == "intent":
            public = feed.BinancePerpPublic(config.symbol, Path("fixture"))
            stub = {"authorities": {feed.AUTHORITY[0]: {"proxy": "fixture"}}}
            for error in (
                subprocess.CalledProcessError(28, ["curl"]),
                subprocess.TimeoutExpired(["curl"], 14),
            ):
                with (
                    patch.object(fixture, "book", public.book),
                    patch.object(feed, "load_public_binding", return_value=stub),
                    patch.object(subprocess, "run", side_effect=error) as request,
                ):
                    assert session.tick() == {
                        "phase": "WAITING_FOR_PUBLIC_DATA",
                        "reason": "PUBLIC_READ_TIMEOUT",
                    }
                    assert request.call_count == 1
                    assert not session.state.pending and not session.state.fills
            with (
                patch.object(fixture, "book", public.book),
                patch.object(feed, "load_public_binding", return_value=stub),
                patch.object(
                    subprocess, "run", side_effect=subprocess.CalledProcessError(22, ["curl"])
                ),
            ):
                try:
                    session.tick()
                except subprocess.CalledProcessError as exc:
                    assert exc.returncode == 22
                else:
                    raise AssertionError("non-timeout failure was masked")
            session.tick()
            raise AssertionError("expected crash before native fill")
        if mode == "funding":
            session.tick()
            assert session.state.lots == (-1 - config.clip_lots if config.signed else 2)
            fixture.stage, fixture.history_available = 1, False
            assert session.tick()["phase"] == "FUNDING_WAIT"
            fixture.history_available = True
            original = session.commit

            def injected(identity, document):
                original(identity, document)
                if document["kind"] == "funding":
                    die()

            session.commit = injected
            session.tick()
            raise AssertionError("expected crash after funding commit")
        if mode == "resume":
            session.tick()
            fixture.stage = 2
            session.tick()
            fixture.stage = 3
            session.tick()
            session.tick()
        if mode == "verify":
            session.tick()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--child", choices=["intent", "funding", "resume", "verify"])
    args = parser.parse_args()
    dsn = os.environ["PAPER_TEST_DSN"]
    if psycopg.conninfo.conninfo_to_dict(dsn).get("dbname") == "ordivon_paper":
        raise ValueError("disposable PostgreSQL required")
    config = RunConfig.load(args.config)
    if args.child:
        child(dsn, config, args.child)
        return

    states = {}
    for mode in ("intent", "funding", "resume", "verify"):
        proc = subprocess.run(
            [sys.executable, __file__, "--config", str(args.config), "--child", mode],
            timeout=45,
            check=False,
        )
        assert proc.returncode == (-signal.SIGKILL if mode in {"intent", "funding"} else 0), mode
        states[mode] = readback(dsn, config)
    assert states["intent"]["pending"] and states["intent"]["fills"] == 0
    cut = states["funding"]
    lots = -1 - config.clip_lots if config.signed else 2
    quantity = number(config.lot) * 2 * config.clip_lots
    entry, exit_price = (600, 630) if config.signed else (100, 90)
    first = -minor(lots * number(config.lot) * entry * number("0.001"))
    assert cut["lots"] == lots and cut["settled_rates"] == 1 and cut["funding_minor"] == first
    assert cut["canceled_lots"] == config.clip_lots - 1
    final = states["resume"]
    assert final == states["verify"]
    if config.signed:
        frozen = states["intent"]["shared_budget"]
        pending = minor(config.clip_lots * number(config.lot) * entry)
        assert frozen["pending_minor"] == pending and frozen["used_minor"] == 0
        assert cut["shared_budget"]["pending_minor"] == 0
        assert (
            cut["shared_budget"]["used_minor"]
            == cut["exposure_minor"]
            == minor(abs(lots) * number(config.lot) * entry)
        )
        assert final["shared_budget"]["available_minor"] == SEED
        assert final["shared_budget"]["pending_minor"] == final["shared_budget"]["used_minor"] == 0
    assert final["status"] == "VERIFIED" and final["lots"] == 0
    opening = [1, config.clip_lots]
    if config.clip_lots > 1:
        opening.append(config.clip_lots - 1)
    closing = [config.clip_lots] * 2
    assert final["fills"] == len(opening) + len(closing)
    assert final["canceled_lots"] == config.clip_lots - 1 and not final["pending"]
    expected_fees = sum(
        minor(number(config.lot) * n * price * number(config.taker_fee))
        for price, clips in ((entry, opening), (exit_price, closing))
        for n in clips
    )
    second = minor(quantity * entry * number("0.0005")) * (-1 if config.signed else 1)
    assert final["fees_minor"] == expected_fees and final["funding_minor"] == first + second
    assert final["settled_rates"] == 2 and final["realized_minor"] == minor(
        quantity * (30 if config.signed else 10) * -1
    )
    assert (
        final["cash_minor"]
        == SEED + final["realized_minor"] + final["funding_minor"] - expected_fees
    )
    print("PERP_PAPER_FAULT_PASS", json.dumps(states, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
