"""Continuous public capture. Network receipts and exchange timestamps remain distinct."""

import fcntl
import json
import signal
import threading
import time
import uuid
from urllib.parse import quote

from websockets.sync.client import connect

from ordivon_capital.applications.usdm_screen import discover
from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets.paper_network_binding import load_public_binding
from ordivon_capital.markets.usdm_public import BINDING
from ordivon_capital.markets.usdm_tape import (
    CHANNELS,
    ROOT,
    capacity,
    commit,
    health,
    identity,
    writer,
)
from ordivon_capital.markets.usdm_universe import capture_budget

WS = ("binanceUsdmWs", "fstream.binance.com", "finance-binance-usdm-ws")


class Roster:
    _plan: tuple[frozenset[str], frozenset[str]] = (frozenset(), frozenset())

    def adopt(self, snapshot: dict, selected: dict[str, str]) -> None:
        plan = capture_budget(snapshot, selected)
        self._plan = frozenset(plan["websocket"]), frozenset(plan["restTrades"])

    def __call__(self) -> frozenset[str]:
        return self._plan[0]

    def rest(self) -> frozenset[str]:
        return self._plan[1]


def contracts(root, stop, active):
    db = writer(root)
    db.executescript(selection.DDL)
    due = 0
    while not stop.is_set():
        now = time.time_ns() // 1000000
        if not capacity(root):
            health(db, "contracts", "DISK_RESERVE")
            stop.wait(60)
            continue
        current = selection.latest(db, now)
        if current:
            active.adopt(current, selection.active(db, current, now))
        if time.monotonic() >= due:
            try:
                ns, snapshot, records = discover()
                selection.publish(db, ns, snapshot, records)
                active.adopt(snapshot, selection.active(db, snapshot, ns // 1000000))
                health(db, "contracts", "READY")
                due = time.monotonic() + snapshot["policy"]["refreshSec"]
            except Exception as exc:
                health(db, "contracts", "BACKOFF", type(exc).__name__)
                due = time.monotonic() + 65
        stop.wait(1)
    db.close()


def channels(symbols, source):
    return [s.lower() + "@" + key for s in sorted(symbols) for key in CHANNELS[source]]


def capture(root, source, stop, active):
    db = writer(root)
    failures = 0
    while not stop.is_set():
        symbols = active()
        if not symbols:
            health(db, source, "WAITING_FOR_UNIVERSE")
            stop.wait(1)
            continue
        # Bootstrap one symbol. The normal subscription diff joins the rest without
        # encoding an unbounded roster in the HTTP upgrade request.
        symbols = frozenset({min(symbols)})
        url = f"wss://fstream.binance.com/{source}/stream?streams=" + quote(
            "/".join(channels(symbols, source)), safe="/@"
        )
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
                epochs = {s: epoch for s in symbols}
                for s in symbols:
                    health(db, source + ":" + s, "RECEIVING", epoch)
                pending = {}
                request_id = 0
                check = started
                while not stop.is_set() and time.monotonic() - started < 23 * 3600:
                    if time.monotonic() >= check:
                        check = time.monotonic() + 0.5
                        desired = active()
                        if not desired:
                            break
                        if pending and min(pending.values()) < time.monotonic():
                            raise TimeoutError("SUBSCRIPTION_ACK")
                        if symbols != desired and not pending:
                            commit(db, source, epoch, rows)
                            for op, names in (
                                ("UNSUBSCRIBE", symbols - desired),
                                ("SUBSCRIBE", desired - symbols),
                            ):
                                if names:
                                    request_id += 1
                                    pending[request_id] = time.monotonic() + 10
                                    ws.send(
                                        json.dumps(
                                            dict(
                                                method=op,
                                                params=channels(names, source),
                                                id=request_id,
                                            ),
                                            ensure_ascii=False,
                                        )
                                    )
                            for s in symbols - desired:
                                epochs.pop(s)
                                health(db, source + ":" + s, "PAUSED")
                            for s in desired - symbols:
                                epochs[s] = uuid.uuid4().hex
                                health(db, source + ":" + s, "RECEIVING", epochs[s])
                            symbols = desired
                    try:
                        raw = ws.recv(timeout=0.5)
                    except TimeoutError:
                        raw = None
                    if raw is not None:
                        ns = time.time_ns()
                        seen = time.monotonic()
                        packet = json.loads(raw)
                        if "id" in packet:
                            if (
                                packet["id"] not in pending
                                or packet.get("result", False) is not None
                            ):
                                raise ValueError("SUBSCRIPTION_FAILED")
                            del pending[packet["id"]]
                            continue
                        symbol = identity(source, packet)[2]["s"]
                        if symbol not in epochs:
                            continue
                        packet["_epoch"] = epochs[symbol]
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
        active = Roster()
        jobs = [
            threading.Thread(target=capture, args=(ROOT, source, stop, active))
            for source in CHANNELS
        ]
        from ordivon_capital.markets.usdm_prints import collect

        jobs.append(threading.Thread(target=contracts, args=(ROOT, stop, active)))
        jobs.append(
            threading.Thread(
                target=collect, args=(ROOT, stop, active.rest), kwargs={"parallelism": 3}
            )
        )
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
