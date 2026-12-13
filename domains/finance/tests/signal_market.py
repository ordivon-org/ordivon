"""Offline USD-M screen, contract snapshots and receipt-ordered depth blocks for Paper."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path

from test_usdm_universe import BASE, book, instrument, ticker

from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.markets.usdm_universe import screen
from ordivon_capital.research.paper_hourly_policy import HOUR_MS
from ordivon_capital.research.signal_execution import Config

SYMBOL = "UVXYUSDT"
MS = 1_000_000


def terms(end: int) -> Config:
    entry = end + HOUR_MS + 1000
    return Config(
        symbol=SYMBOL,
        entry_ms=entry,
        exit_ms=entry + 3000,
        entry_limit="99.99",
        exit_limit="100.02",
        planned_risk_usdt="1",
        latency_ms=100,
        depth_fraction="1",
        max_gap_ms=2000,
    )


def _market(at):
    return screen(
        [
            instrument(
                SYMBOL,
                underlyingType="EQUITY",
                contractType="TRADIFI_PERPETUAL",
                onboardDate=1,
                deliveryDate=4_102_444_800_000,
            )
        ],
        [ticker(SYMBOL, count=10_000, closeTime=at)],
        [book(SYMBOL, bidPrice="100.00", askPrice="100.01", bidQty="10", askQty="10", time=at)],
        at,
        replace(BASE, paperTakerFee="0.000400"),
    )


def _frame(at, uid):
    depth = dict(
        e="depthUpdate",
        s=SYMBOL,
        E=at,
        T=at,
        U=uid,
        u=uid,
        pu=uid - 1,
        b=[["100.00", "10"]],
        a=[["100.01", "10"]],
    )
    return [
        at * MS,
        uid * 100 * MS,
        dict(stream=SYMBOL.lower() + "@depth20@100ms", data=depth, _epoch="joined"),
    ]


def prepare(root: Path, now_ms: int) -> None:
    root.mkdir(parents=True, exist_ok=True)
    with closing(tape.writer(root)) as db:
        db.executescript(selection.DDL)
        selection.publish(db, now_ms * MS, *_market(now_ms))
        tape.health(db, "public", "RECEIVING", "session")
        tape.health(db, "public:" + SYMBOL, "RECEIVING", "joined")
        tape.commit(db, "public", "session", [_frame(now_ms, 10)])


def complete(root: Path, config: Config) -> None:
    assert config["symbol"] == SYMBOL
    start = config["entry_ms"]
    stop = config["exit_ms"] + config["latency_ms"]
    with closing(tape.writer(root)) as db:
        # The original contract may already be one hour old when the IOC reaches the book.
        _, contracts = _market(start)
        tape.archive_contracts(db, start * MS, contracts)
        tape.commit(
            db,
            "public",
            "session",
            [_frame(t, uid) for uid, t in enumerate(range(start, stop + 100, 100), 11)],
        )
