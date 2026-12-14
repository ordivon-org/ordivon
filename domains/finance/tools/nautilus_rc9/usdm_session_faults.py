"""Native Paper fills through the USD-M PG session. Disposable database only."""

import json
import os
import signal
import subprocess
import sys
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

from ordivon_capital.applications.equity_perp_paper_product import Plan, RunConfig
from ordivon_capital.applications.paper_hourly_history import latest_complete_close
from ordivon_capital.applications.usdm_session import Session, plan_intent
from ordivon_capital.markets.equity_perp_product import Book, Rules
from ordivon_capital.trading.usdm_protocol import (
    SYMBOLS,
    Fill,
    Funding,
    Report,
    Snapshot,
    require,
)

ROOT = Path(__file__).resolve().parents[2]
NOW = 1800000010000
DSN = os.environ["ORDIVON_CAPITAL_PG_TEST_DSN"]


def cash(units):
    return format(D(units) / 100000000, "f")


class Paper:
    def __init__(self, symbol, opening, closing):
        self.symbol = symbol
        self.orders = {}
        self.fills = [opening, closing]
        self.step = 0
        self.fund = Funding(symbol, "23", NOW + 3, "0.006")

    def clock_ok(self):
        return True

    def funding(self, start, end):
        return [self.fund] if start <= self.fund.ts <= end else []

    def lookup(self, order):
        return self.orders.get(order.cid)

    def send(self, order):
        i = self.step
        require(i < 2 and order.cid == ("entry", "exit")[i], "unexpected resend")
        r = self.fills[i]
        fill = Fill(
            self.symbol,
            str(41 + i),
            str(101 + i),
            NOW + 1 + i * 4,
            order.side,
            order.leg,
            r["quantity"],
            r["price"],
            cash(r["fee_minor"]),
            "0.10" if i else "0",
        )
        self.orders[order.cid] = Report(
            fill.oid, "FILLED" if i else "EXPIRED", fill.quantity, [fill]
        )
        self.step += 1
        raise TimeoutError("ack lost")

    def snapshot(self):
        positions = {(self.symbol, "SHORT"): D("0.01")} if self.step == 1 else {}
        wallet = 10000000000 - sum(r["fee_minor"] for r in self.fills[: self.step])
        if self.step:
            wallet += 600000
        if self.step == 2:
            wallet += 10000000
        return Snapshot(NOW + self.step * 4, cash(wallet), positions, set())


def run(symbol, scope, child=False):
    cfg = RunConfig.load(ROOT / "config/equity_perp_paper" / (symbol + ".json"))
    rules = Rules(symbol, symbol[:-4], ".01", ".01", ".01", ".01", "10", "5")
    plans = [
        Plan.towards(cfg, lots, latest_complete_close(NOW), target, book, book.bid, rules)
        for lots, target, book in [
            (0, -2, Book(NOW + 1, "600.00", "600.01", "0.01", "1")),
            (-1, 0, Book(NOW + 5, "589.99", "590.00", "1", "1")),
        ]
    ]
    opening = plan_intent(cfg, plans[0], "entry")
    if child:
        v = Paper(symbol, *json.load(sys.stdin))
        with Session(DSN, scope, v, limit="500") as s:
            require(s.recover()["phase"] == "READY", "unexpected initial state")
            require(s.submit(opening)["receipt"] == "UNKNOWN", "ack not lost")
            commit = s._cash

            def kill_after_fee(db, key, amount):
                commit(db, key, amount)
                if key.endswith(":fee"):
                    os.kill(os.getpid(), signal.SIGKILL)

            s._cash = kill_after_fee
            s.recover()
        raise RuntimeError("crash injection missed")
    from equity_perp_native_fill import match

    fills = [match(cfg, plan) for plan in plans]
    require(
        fills[0]["canceled_lots"] == cfg.clip_lots - 1
        and fills[0]["side"] == -1
        and fills[1]["side"] == 1,
        "partial expected",
    )
    crashed = subprocess.run(
        [sys.executable, __file__, symbol, scope], input=json.dumps(fills), text=True, timeout=45
    )
    require(crashed.returncode == -signal.SIGKILL, "child exited before crash point")
    v = Paper(symbol, *fills)
    # Reconstruct the independent exchange history after the client's process died.
    try:
        v.send(opening)
    except TimeoutError:
        pass
    with Session(DSN, scope, v, limit="500") as s:
        require(
            s.db.execute(
                "SELECT count(*) FROM ordivon_capital.usdm_facts WHERE scope=%s", (s.scope,)
            ).fetchone()
            == (0,),
            "partial transaction leaked",
        )
        mid = s.recover()
        require(
            mid["positions"] == {symbol + ":SHORT": "0.01"} and mid["phase"] == "READY",
            "replay failed",
        )
        require(
            mid["reinvestable_minor"] == -fills[0]["fee_minor"] and mid["deferred_minor"] == 600000,
            "unclosed credit increased the budget",
        )
        s.submit(plan_intent(cfg, plans[1], "exit"))
        final = s.recover()
        require(
            final["reinvestable_minor"] == final["wallet_minor"] - 10000000000
            and final["deferred_minor"] == 0,
            "closed net missing from risk budget",
        )
        require(
            final["phase"] == "READY" and final["fills"] == 2 and not final["positions"],
            "exit failed",
        )
    with Session(DSN, scope, v) as s:
        require(s.recover() == final == s.recover(), "non-idempotent recovery")
    return dict(
        symbol=symbol,
        crashAfterFee=True,
        canceledLots=fills[0]["canceled_lots"],
        restartStable=True,
        **final,
    )


if __name__ == "__main__":
    if len(sys.argv) == 3:
        run(*sys.argv[1:], child=True)
    else:
        print(json.dumps([run(symbol, uuid4().hex) for symbol in sorted(SYMBOLS)]))
