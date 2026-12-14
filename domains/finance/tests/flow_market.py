from contextlib import closing
from pathlib import Path

from test_usdm_universe import BASE, book, instrument, ticker

from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.markets.usdm_universe import screen

SYMBOL = "SOLUSDT"
MS = 1_000_000
DEPTH = "depth20@100ms"
TRADE = "aggTrade"


def _event(at: int, uid: int, kind: str):
    data = dict(s=SYMBOL, E=at - 10, T=at - 20)
    if kind == DEPTH:
        data.update(
            e="depthUpdate",
            U=uid,
            u=uid,
            pu=uid - 1,
            b=[["100.00", "30"]] + [[f"99.{99 - i}", "30"] for i in range(19)],
            a=[[f"100.{i:02}", "10"] for i in range(1, 21)],
        )
    else:
        sell = uid % 4 == 0
        data.update(
            e=TRADE,
            a=uid,
            f=2 * uid,
            l=2 * uid + 1,
            p="100.00" if sell else "100.01",
            q="1",
            m=sell,
        )
    return [at * MS, uid * 100 * MS, dict(stream=SYMBOL.lower() + "@" + kind, data=data)]


def prepare(root: Path, now_ms: int) -> None:
    root.mkdir(parents=True, exist_ok=True)
    listing = screen(
        [instrument(SYMBOL, onboardDate=1, deliveryDate=4_102_444_800_000)],
        [ticker(SYMBOL, closeTime=now_ms)],
        [book(SYMBOL, bidQty="30", askQty="10", time=now_ms)],
        now_ms,
        BASE,
    )
    with closing(tape.writer(root)) as db:
        db.executescript(selection.DDL)
        selection.publish(db, now_ms * MS, *listing)
        for source, kind in (("public", DEPTH), ("market", TRADE)):
            epoch = f"{source}-{now_ms}"
            tape.health(db, source, "RECEIVING", epoch)
            tape.health(db, f"{source}:{SYMBOL}", "RECEIVING", epoch)
            tape.commit(
                db,
                source,
                epoch,
                [
                    _event(at, uid, kind)
                    for uid, at in enumerate(range(now_ms - 16000, now_ms + 1, 100), 1)
                ],
            )


def deliver(root: Path, spec: dict) -> None:
    assert spec["symbol"] == SYMBOL
    with closing(tape.writer(root)) as db:
        ns, uid, epoch = db.execute(
            "SELECT received_ns,update_id,epoch FROM streams WHERE name=?",
            (SYMBOL.lower() + "@" + DEPTH,),
        ).fetchone()
        assert ns < spec["entry_ms"] * MS
        stop = spec["exit_ms"] + spec["latency_ms"]
        tape.commit(
            db,
            "public",
            epoch,
            [
                _event(at, n, DEPTH)
                for n, at in enumerate(range(ns // MS + 100, stop + 100, 100), uid + 1)
            ],
        )
