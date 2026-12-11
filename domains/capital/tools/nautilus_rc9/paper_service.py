"""Single-node Spot paper service: public-only data, native Sandbox, PG durable truth.

The virtual ETH reference policy is not venue execution or validated investment alpha.
Persist only completed hourly bars and the quotes used for virtual execution.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import signal
import subprocess
import time
from decimal import Decimal as D
from pathlib import Path
from urllib.parse import urlencode

import psycopg
from nautilus_trader.adapters.sandbox import (
    SandboxExecutionClientConfig,
    SandboxExecutionClientFactory,
)
from nautilus_trader.common import Environment, LoggerConfig, LogLevel
from nautilus_trader.config import DataClientConfig
from nautilus_trader.execution import FixedFeeModel
from nautilus_trader.live import LiveNode, RoutingConfig
from nautilus_trader.live.clients import DataClientFactory, MarketDataClient
from nautilus_trader.model import (
    AccountType,
    BookType,
    Currency,
    CurrencyPair,
    InstrumentId,
    Money,
    OmsType,
    OrderSide,
    Price,
    Quantity,
    QuoteTick,
    Symbol,
    TraderId,
    Venue,
)
from nautilus_trader.trading import Strategy
from websockets.asyncio.client import connect

from ordivon_capital.accounting.postgres_ledger import PostgresAccountingLedger
from ordivon_capital.applications.paper_execution_journal import (
    FEE,
    LOT,
    SEED,
    SYMBOL,
    FrozenQuote,
    Intent,
    Journal,
    load_execution,
    lock_key,
    minor,
    require,
)
from ordivon_capital.applications.paper_hourly_history import catch_up, latest_complete_close
from ordivon_capital.markets.crypto_public_streaming import BINANCE_URL
from ordivon_capital.markets.websocket_proxy_lifecycle import NetworkV2ProxyClientConnection
from ordivon_capital.research.paper_hourly_policy import HourlyPaperState

V = Venue("PAPER")
I = InstrumentId.from_str(SYMBOL)
USD = Currency.from_str("USDT")
STREAM = "finance-eth-spot-hourly-v1"


def log(kind: str, **data) -> None:
    print(kind, json.dumps(data, sort_keys=True), flush=True)


def load_binding(path: Path) -> dict:
    d = json.loads(path.read_text())
    require(d.get("kind") == "ordivon.capital.markets.network-v2-public-data-binding"
            and d.get("publicReadOnly") is True and d.get("directFallback") is False, "invalid public binding")
    body = {k: v for k, v in d.items() if k != "bindingDigest"}
    digest = "sha256:" + hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    require(d["bindingDigest"] == digest, "public binding digest mismatch")
    for name, host, profile in (
        ("binanceSpotRest", "data-api.binance.vision", "finance-binance-spot-public"),
        ("binanceSpotWs", "data-stream.binance.vision", "finance-binance-spot-public-ws"),
    ):
        a = d["authorities"][name]
        require(a["host"] == host and a["profile"] == profile and a["port"] == 443,
                "unexpected public authority")
        require(a["proxy"].startswith("http://127.0.0.1:"), "non-loopback authority")
        require("sha256:" + hashlib.sha256(Path(a["authorityFile"]).read_bytes()).hexdigest() == a["authorityDigest"],
                "installed public authority changed")
    transport = d["transportConfig"]
    require("sha256:" + hashlib.sha256(Path(transport["file"]).read_bytes()).hexdigest() == transport["digest"],
            "installed Network transport changed")
    return d


class BinancePublic:
    def __init__(self, binding: Path):
        self.binding = binding
        self._read()

    def _read(self):
        b = load_binding(self.binding)["authorities"]
        self.rest_proxy, self.ws_proxy = b["binanceSpotRest"]["proxy"], b["binanceSpotWs"]["proxy"]

    def rest(self, path: str, params: dict | None = None):
        self._read()
        require(path in ("/api/v3/time", "/api/v3/klines"), "only public time and klines")
        url = "https://data-api.binance.vision" + path + ("?" + urlencode(params) if params else "")
        p = subprocess.run(
            ["/usr/bin/curl", "-q", "-fsS", "--noproxy", "", "--proxy", self.rest_proxy,
             "--connect-timeout", "4", "--max-time", "15", url],
            capture_output=True, text=True, timeout=20, check=True,
        )
        return json.loads(p.stdout)

    def now_ms(self) -> int:
        t = self.rest("/api/v3/time")["serverTime"]
        require(type(t) is int and abs(t - time.time_ns() // 1000000) <= 10000, "venue clock drift")
        return t

    def page(self, start: int, end: int, limit: int) -> list:
        return self.rest("/api/v3/klines", dict(symbol="ETHUSDT", interval="1h", startTime=start, endTime=end, limit=limit))

    async def quotes(self):
        self._read()
        last_fresh = time.monotonic()
        async with connect(BINANCE_URL, proxy=self.ws_proxy, open_timeout=10, ping_interval=20,
                           ping_timeout=20, close_timeout=5, max_size=2**20,
                           create_connection=NetworkV2ProxyClientConnection) as ws:
            while True:
                row = json.loads(await asyncio.wait_for(ws.recv(), 30)).get("data", {})
                require(time.monotonic() - last_fresh <= 30, "no fresh public quote")
                if row.get("s") != "ETHUSDT" or not all(row.get(k) for k in ("b", "a", "B", "A", "E")):
                    continue
                ts = int(row["E"]) * 1000000
                if not 0 <= time.time_ns() - ts <= 10_000_000_000:
                    continue
                last_fresh = time.monotonic()
                yield FrozenQuote.parse(dict(ts=ts, bid=row["b"], ask=row["a"], bid_size=row["B"], ask_size=row["A"]))


class Policy:
    def __init__(self, journal: Journal):
        self.journal = journal
        self.state = HourlyPaperState()
        # Independent replay of policy history: no execution occurs while catching up.
        for _seq, identity, _pred, raw, delta in journal.rows():
            doc = json.loads(raw)
            require(doc["kind"] == "closed_hour" and identity == "bar:" + str(doc["close_ms"]) and delta == 0,
                    "invalid policy history")
            state, reason = self.state.step(doc["close_ms"], D(doc["price"]))
            require(state.document() == doc["state"] and reason == doc["reason"]
                    and reason not in ("DUPLICATE", "GAP_EXIT_INTENT"), "policy replay mismatch")
            self.state = state

    def refresh(self, source) -> int:
        count = 0

        def commit(end, price, state, reason):
            nonlocal count
            self.journal.append("bar:" + str(end), dict(kind="closed_hour", close_ms=end,
                                 price=str(price), state=state.document(), reason=reason))
            count += 1

        self.state = catch_up(self.state, source.now_ms(), source.page, commit)
        if count:
            log("POLICY_CURRENT", bars_committed=count, last_close_ms=self.state.last_close_ms,
                target=self.state.target, locked=self.state.locked)
        return count


class PaperStrategy(Strategy):
    def __init__(self):
        super().__init__()
        self.active = None
        self.submitted = False
        self.ack = asyncio.Event()
        self.observed = None
        self.error = None

    def on_start(self):
        self.subscribe_quotes(I)

    def native_cash(self):
        return minor(self.portfolio.account(V).balance_total(USD).as_decimal())

    def native_pos(self):
        return D(str(self.portfolio.net_position(I)))

    def on_quote(self, tick):
        intent = self.active
        if intent is None or self.submitted or tick.ts_event != intent.quote.ts:
            return
        try:
            require(D(str(tick.bid_price)) == D(intent.quote.bid)
                    and D(str(tick.ask_price)) == D(intent.quote.ask), "native quote mismatch")
            self.submitted = True
            self.submit_order(self.order_factory.market(I, OrderSide.BUY if intent.side == 1 else OrderSide.SELL,
                                                       Quantity.from_str(format(LOT, ".8f"))))
        except Exception as exc:
            self.error = exc
            self.ack.set()

    def on_order_filled(self, event):
        try:
            require(self.active is not None and self.submitted and self.observed is None, "unexpected native fill")
            intent = self.active
            side = 1 if event.order_side == OrderSide.BUY else -1
            expected = intent.expected_fill()
            require(event.instrument_id == I and side == intent.side and D(str(event.last_qty)) == LOT
                    and D(str(event.last_px)) == D(expected["px"])
                    and event.commission.as_decimal() == FEE, "native fill differs from frozen simulation contract")
            self.observed = expected
        except Exception as exc:
            self.error = exc
        self.ack.set()

    def on_order_rejected(self, _event):
        self.error = RuntimeError("native Sandbox order rejected")
        self.ack.set()

    def on_order_denied(self, _event):
        self.error = RuntimeError("native Sandbox order denied")
        self.ack.set()


class Session:
    def __init__(self, dsn: str, stream: str, source, owner):
        self.source, self.owner = source, owner
        self.ledger = PostgresAccountingLedger(dsn, paper_events=True)
        self.execution = Journal(dsn, stream + ":execution", self.ledger)
        self.policy = Policy(Journal(dsn, stream + ":policy", self.ledger))
        self.settled, self.pending, self.committed_cash, self.committed_units = load_execution(self.execution)
        self.cash, self.units = SEED, 0
        self.count = len(self.settled)
        self.strategy = PaperStrategy()
        self.finished = asyncio.Event()
        self.failure = None
        self.last_quote = 0

    def check_owner(self):
        require(self.owner.execute("SELECT 1").fetchone() == (1,), "paper owner connection lost")

    async def refresh(self):
        self.check_owner()
        task = asyncio.create_task(asyncio.to_thread(self.policy.refresh, self.source))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # Hold the PG owner connection until the last committing worker exits.
            await task
            raise

    @staticmethod
    def tick(quote: FrozenQuote):
        return QuoteTick(I, Price.from_str(quote.bid), Price.from_str(quote.ask), Quantity.from_str(quote.bid_size),
                         Quantity.from_str(quote.ask_size), quote.ts, time.time_ns())

    async def apply_native(self, client, intent: Intent, *, committed: bool):
        self.check_owner()
        s = self.strategy
        require(s.active is None, "another order active")
        s.active, s.submitted, s.observed, s.error = intent, False, None, None
        s.ack.clear()
        client._handle_data(self.tick(intent.quote))
        await asyncio.wait_for(s.ack.wait(), 15)
        if s.error:
            raise s.error
        require(s.observed == intent.expected_fill(), "missing native full fill")
        cash, units = self.cash + minor(intent.cash_delta()), self.units + intent.side
        async with asyncio.timeout(3):
            while s.native_cash() != cash or s.native_pos() != LOT * units:
                await asyncio.sleep(.01)
        if not committed:
            # This single existing PG transaction is the economic commit point.
            self.check_owner()
            self.execution.append("fill:" + intent.identity, s.observed, minor(intent.cash_delta()))
            self.count += 1
            log("PAPER_FILL", identity=intent.identity, side=intent.side, px=s.observed["px"],
                qty=str(LOT), fee=str(FEE), cash_minor=cash, position_units=units)
        self.cash, self.units = cash, units
        self.last_quote = max(self.last_quote, intent.quote.ts)
        s.active = None

    async def feed(self, client):
        try:
            for intent in self.settled:
                await self.apply_native(client, intent, committed=True)
            require((self.cash, self.units) == (self.committed_cash, self.committed_units), "replayed state mismatch")
            if self.pending is not None:
                await self.apply_native(client, self.pending, committed=False)
                log("PENDING_INTENT_RECOVERED", identity=self.pending.identity)
            require(self.execution.balance() == self.cash, "post-replay cash mismatch")
            await self.refresh()
            log("PAPER_READY", cash_minor=self.cash, position_units=self.units,
                policy_close=self.policy.state.last_close_ms, replayed=len(self.settled))
            next_refresh = time.monotonic() + 30
            next_status = 0.
            async for quote in self.source.quotes():
                if time.monotonic() >= next_refresh:
                    await self.refresh()
                    next_refresh = time.monotonic() + 30
                    continue  # discard the quote that preceded potentially slow backfill
                if quote.ts <= self.last_quote:
                    continue
                # At the hour boundary, do not apply yesterday's target before the new bar is committed.
                if self.policy.state.last_close_ms != latest_complete_close(quote.ts // 1000000):
                    continue
                target = self.policy.state.target
                if self.units != target:
                    side = 1 if target > self.units else -1
                    if D(quote.ask_size if side == 1 else quote.bid_size) >= LOT:
                        intent = Intent(f"intent:{self.count + 1}", self.policy.state.last_close_ms,
                                        target, side, quote)
                        require(self.cash + minor(intent.cash_delta()) >= 0, "insufficient virtual cash")
                        self.check_owner()
                        self.execution.append(intent.identity, intent.document())
                        await self.apply_native(client, intent, committed=False)
                    else:
                        client._handle_data(self.tick(quote))
                else:
                    client._handle_data(self.tick(quote))
                self.last_quote = quote.ts
                if time.monotonic() >= next_status:
                    log("PAPER_OBSERVATION", quote_ns=quote.ts, bid=quote.bid, ask=quote.ask,
                        target=target, position_units=self.units, cash_minor=self.cash)
                    next_status = time.monotonic() + 60
            self.finished.set()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.failure = exc
            self.finished.set()


class PublicQuotes(MarketDataClient):
    def __init__(self, session: Session, **kwargs):
        super().__init__(**kwargs, venue=V)
        self.session, self.task = session, None

    async def _connect(self):
        self._handle_instrument(CurrencyPair(I, Symbol("ETHUSDT"), Currency.from_str("ETH"), USD,
                                             8, 8, Price.from_str(".00000001"), Quantity.from_str(".00000001"), 0, 0))

    async def _disconnect(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def _subscribe_quotes(self, command):
        require(list(command.instrument_ids) == [I], "unexpected quote instrument")
        if self.task is None:
            self.task = self.create_task(self.session.feed(self), "paper-public-bbo")

    async def _unsubscribe_quotes(self, _command):
        await self._disconnect()
        self.task = None


async def run(dsn: str, stream: str, source):
    # Native PG session lock prevents two independent Sandbox owners of this stream.
    with psycopg.connect(dsn, autocommit=True) as owner:
        require(owner.execute("SELECT pg_try_advisory_lock(%s)", (lock_key(stream),)).fetchone()[0],
                "paper service stream already owned")
        session = Session(dsn, stream, source, owner)

        class Factory(DataClientFactory):
            @staticmethod
            def create(*, name, config, cache, clock):
                return PublicQuotes(session, name=name, config=config, cache=cache, clock=clock)

        builder = LiveNode.builder("capital-paper", TraderId("PAPER-001"), Environment.SANDBOX)
        builder = builder.with_reconciliation(False).with_logging(LoggerConfig(stdout_level=LogLevel.ERROR))
        builder = builder.add_data_client("PAPER-DATA", Factory, DataClientConfig(), RoutingConfig(default=True))
        builder = builder.add_simulated_exec_client("PAPER", SandboxExecutionClientFactory(),
            SandboxExecutionClientConfig(venue=V, starting_balances=[Money.from_str("10000 USDT")],
                base_currency=USD, oms_type=OmsType.NETTING, account_type=AccountType.CASH,
                book_type=BookType.L1_MBP, fee_model=FixedFeeModel(Money.from_str("0.01 USDT"))))
        node = builder.build()
        require(node.environment == Environment.SANDBOX, "non-sandbox environment")
        node.add_strategy(session.strategy)
        handle = node.handle()
        task = asyncio.create_task(node.run_async())
        done = asyncio.create_task(session.finished.wait())
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        stopped = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait((task, done, stopped), return_when=asyncio.FIRST_COMPLETED)
            if task.done():
                await task
                require(session.finished.is_set() or stop.is_set(), "native node unexpectedly stopped")
            if session.failure is not None:
                raise session.failure
        finally:
            handle.stop()
            done.cancel()
            stopped.cancel()
            await asyncio.gather(done, stopped, return_exceptions=True)
            await task
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.remove_signal_handler(sig)
        log("PAPER_STOPPED", cash_minor=session.execution.balance(), cursor=session.execution.cursor)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binding", type=Path, required=True)
    args = parser.parse_args()
    dsn = os.environ["ORDIVON_CAPITAL_PAPER_PG_DSN"]
    cfg = psycopg.conninfo.conninfo_to_dict(dsn)
    require(cfg.get("host") == "127.0.0.1" and cfg.get("dbname") == "ordivon_paper"
            and cfg.get("user") == "ordivon_capital_paper", "dedicated paper database required")
    asyncio.run(run(dsn, STREAM, BinancePublic(args.binding)))


if __name__ == "__main__":
    main()
