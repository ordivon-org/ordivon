"""Continuous public capture. Network receipts and exchange timestamps remain distinct."""

import fcntl
import json
import signal
import threading
import time
import uuid
from pathlib import Path

from websockets.sync.client import connect

from ordivon_capital.markets.equity_perp_paper_feed import BinancePerpPublic
from ordivon_capital.markets.paper_network_binding import load_public_binding
from ordivon_capital.markets.usdm_tape import (
    CHANNELS,
    ROOT,
    archive_contracts,
    capacity,
    commit,
    health,
    identity,
    writer,
)
from ordivon_capital.trading.usdm_protocol import SYMBOLS

BINDING = Path("/etc/ordivon-capital-paper/public-binding.json")
WS = ("binanceUsdmWs", "fstream.binance.com", "finance-binance-usdm-ws")


def contracts(root, stop):
    db = writer(root)
    while not stop.is_set():
        try:
            if not capacity(root):
                health(db, "contracts", "DISK_RESERVE")
                stop.wait(60)
                continue
            venue = BinancePerpPublic(sorted(SYMBOLS)[0], BINDING)
            rows = venue._get("/fapi/v1/exchangeInfo")["symbols"]
            records = {}
            for row in rows:
                s = row["symbol"]
                if s in SYMBOLS:
                    path = (
                        Path(__file__).resolve().parents[3]
                        / "config/equity_perp_paper"
                        / (s + ".json")
                    )
                    cfg = json.loads(path.read_text())
                    if cfg["symbol"] != s:
                        raise ValueError("FEE_CONFIG")
                    records[s] = dict(
                        instrument=row,
                        takerFee=cfg["taker_fee"],
                        feeObservedMs=cfg["fees_observed_at_ms"],
                    )
            archive_contracts(db, time.time_ns(), records)
            health(db, "contracts", "READY")
            stop.wait(900)
        except Exception as exc:
            health(db, "contracts", "BACKOFF", type(exc).__name__)
            stop.wait(60)
    db.close()


def capture(root, source, stop):
    db = writer(root)
    streams = [sym.lower() + "@" + key for sym in sorted(SYMBOLS) for key in CHANNELS[source]]
    url = f"wss://fstream.binance.com/{source}/stream?streams=" + "/".join(streams)
    failures = 0
    while not stop.is_set():
        epoch = uuid.uuid4().hex
        rows = []
        try:
            if not capacity(root):
                health(db, source, "DISK_RESERVE")
                stop.wait(60)
                continue
            health(db, source, "CONNECTING")
            proxy = load_public_binding(BINDING, (WS,))["authorities"][WS[0]]["proxy"]
            with connect(
                url,
                proxy=proxy,
                open_timeout=8,
                close_timeout=2,
                ping_interval=15,
                ping_timeout=10,
                max_queue=256,
            ) as ws:
                started = flushed = seen = time.monotonic()
                health(db, source, "RECEIVING", epoch)
                while not stop.is_set() and time.monotonic() - started < 23 * 3600:
                    try:
                        raw = ws.recv(timeout=0.5)
                    except TimeoutError:
                        raw = None
                    if raw is not None:
                        ns = time.time_ns()
                        seen = time.monotonic()
                        packet = json.loads(raw)
                        if packet["stream"] not in streams:
                            raise ValueError("UNKNOWN_STREAM")
                        identity(source, packet)
                        rows.append([ns, time.monotonic_ns(), packet])
                        failures = 0
                    if time.monotonic() - flushed >= 1 or len(rows) >= 2048:
                        if not capacity(root):
                            raise OSError("DISK_RESERVE")
                        commit(db, source, epoch, rows)
                        flushed = time.monotonic()
                    if time.monotonic() - seen > (45 if source == "public" else 300):
                        raise TimeoutError()
        except Exception as exc:
            failures += 1
            health(db, source, "BACKOFF", type(exc).__name__)
        finally:
            if capacity(root):
                commit(db, source, epoch, rows)
        stop.wait(min(60, 2 ** min(6, failures)))
    health(db, source, "STOPPED")
    db.close()


def main():
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    with (ROOT / "owner.lock").open("a") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        writer(ROOT).close()
        jobs = [threading.Thread(target=capture, args=(ROOT, source, stop)) for source in CHANNELS]
        from ordivon_capital.markets.usdm_prints import collect

        jobs.extend(threading.Thread(target=fn, args=(ROOT, stop)) for fn in (contracts, collect))
        for job in jobs:
            job.start()
        while not stop.wait(1):
            if not all(j.is_alive() for j in jobs):
                stop.set()
                raise RuntimeError("COLLECTOR_EXITED")
        for job in jobs:
            job.join()


if __name__ == "__main__":
    main()
