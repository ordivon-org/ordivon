"""Exercise the same Paper session and native matcher through real PostgreSQL crashes."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import psycopg
from equity_perp_paper_service import Session

from ordivon_capital.applications.equity_perp_paper_ledger import readback
from ordivon_capital.applications.equity_perp_paper_product import (
    SEED,
    Book,
    Funding,
    Rules,
    RunConfig,
    minor,
    number,
)
from ordivon_capital.applications.paper_execution_journal import lock_key
from ordivon_capital.markets.equity_perp_paper_feed import Mark
from ordivon_capital.research.paper_hourly_policy import HOUR_MS

NOW = 1_800_000_010_000
FIRST = NOW + 60_000
SECOND = NOW + 180_000
THIRD = NOW + 2 * HOUR_MS


class Fixture:
    stage = 0
    history_available = True

    def __init__(self, symbol, nonce):
        self.symbol, self.nonce = symbol, nonce

    def mark(self):
        t = [NOW, FIRST + 5_000, SECOND + 5_000, NOW + HOUR_MS][self.stage]
        due = [FIRST, SECOND, THIRD, THIRD][self.stage]
        return Mark(t, "90" if self.stage == 3 else "100", due)

    def rules(self):
        return Rules(
            self.symbol, self.symbol.removesuffix("USDT"), ".01", ".01", ".01", ".01", "10", "5"
        )

    def book(self):
        self.nonce += 1
        return Book(
            self.mark().time + self.nonce,
            "90.00" if self.stage == 3 else "99.99",
            "90.01" if self.stage == 3 else "100.00",
            "5.00",
            "5.00",
        )

    def bars(self, start, end, limit):
        return [
            [
                t,
                "0",
                "0",
                "0",
                "90" if t >= NOW // HOUR_MS * HOUR_MS else str(100 + (t // HOUR_MS) % 1000),
                "0",
                t + HOUR_MS - 1,
            ]
            for t in range(start, end + 1, HOUR_MS)
        ][:limit]

    def funding(self, start, end):
        rates = (Funding(FIRST + 2, "0.001", "100"), Funding(SECOND + 1, "-0.0005", "100"))
        return [row for row in rates if self.history_available and start <= row.ts <= end]


def die(*_):
    os.kill(os.getpid(), signal.SIGKILL)


def child(dsn, config, mode):
    fixture = Fixture(config.symbol, 0 if mode == "intent" else 50)
    if mode in {"resume", "verify"}:
        fixture.stage = 1 if mode == "resume" else 3
    with psycopg.connect(dsn, autocommit=True) as lock:
        assert lock.execute(
            "SELECT pg_try_advisory_lock(%s)", (lock_key(config.stream),)
        ).fetchone()[0]
        kw = {"matcher": die} if mode == "intent" else {}
        session = Session(dsn, config, fixture, lock, **kw)
        if mode == "intent":
            session.tick()
            raise AssertionError("expected crash before native fill")
        if mode == "funding":
            session.tick()
            assert session.state.lots == 2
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
    assert cut["lots"] == 2 and cut["settled_rates"] == 1 and cut["funding_minor"] == -5_000_000
    final = states["resume"]
    assert final == states["verify"]
    assert final["status"] == "VERIFIED" and final["fills"] == 4 and final["lots"] == 0
    expected_fees = sum(
        2 * minor(number(config.lot) * number(price) * number(config.taker_fee))
        for price in ("100", "90")
    )
    assert final["fees_minor"] == expected_fees and final["funding_minor"] == -2_500_000
    assert final["settled_rates"] == 2 and final["realized_minor"] == -500_000_000
    assert (
        final["cash_minor"]
        == SEED + final["realized_minor"] + final["funding_minor"] - expected_fees
    )
    print("PERP_PAPER_FAULT_PASS", json.dumps(states, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
