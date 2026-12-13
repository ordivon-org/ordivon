"""Binance USD-M transport. Private stream connectivity never grants order authority."""

from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager
from decimal import Decimal as D

from websockets.protocol import State
from websockets.sync.client import connect

from ordivon_capital.binance_sdk import unwrap_sdk_oneof
from ordivon_capital.governance.policy_decision import usdm_cap
from ordivon_capital.governance.session_clock import ROOT, SessionClock, routes
from ordivon_capital.risk.risk_limit_evaluation import opening_capacity
from ordivon_capital.trading.binance_key_permission import (
    account_binding,
    permission_facts,
    probe_or_unavailable,
)
from ordivon_capital.trading.binance_usdm_execution import query
from ordivon_capital.trading.binance_usdm_private_capture import _open_observer, _order_trades
from ordivon_capital.trading.usdm_protocol import (
    SYMBOLS,
    Fill,
    Funding,
    Intent,
    Report,
    Snapshot,
    decimal,
    require,
)


def data(response):
    require(response.status == 200, "provider response unavailable")
    return unwrap_sdk_oneof(response.data())


def live_cap(binding):
    if binding != account_binding(ROOT):
        return D(0)
    return usdm_cap(ROOT, binding, SYMBOLS)


def check_rules(order, record):
    require(
        record["symbol"] == order.symbol
        and record["status"] == "TRADING"
        and record["contract_type"] == "TRADIFI_PERPETUAL"
        and record["underlying_type"] == "EQUITY"
        and record["margin_asset"] == record["quote_asset"] == "USDT",
        "inactive instrument",
    )
    require(
        "IOC" in record["time_in_force"] and "LIMIT" in record["order_types"],
        "unsupported execution type",
    )
    filters = {
        r["filter_type"]: r
        for row in record["filters"]
        for r in [row.get("actual_instance") or row]
    }
    lot = filters["LOT_SIZE"]
    tick = filters["PRICE_FILTER"]
    size, price = decimal(order.quantity), decimal(order.price)
    require(
        decimal(lot["min_qty"]) <= size <= decimal(lot["max_qty"])
        and not size % decimal(lot["step_size"]),
        "invalid quantity",
    )
    require(
        decimal(tick["min_price"]) <= price <= decimal(tick["max_price"])
        and not price % decimal(tick["tick_size"]),
        "invalid price",
    )
    if order.opening:
        require(size * price >= decimal(filters["MIN_NOTIONAL"]["notional"]), "below venue minimum")


class BinanceGateway:
    external = True

    def __init__(self):
        self.spec = routes("binanceUsdmRest", "binanceWalletRest", "binanceUsdmWs")
        self.bound = account_binding(ROOT)
        self.api = _open_observer(
            self.bound, usdm_proxy_host="127.0.0.1", usdm_proxy_port=19287, retries=0
        )
        self.clock = SessionClock()
        self.socket = None
        self.permit = None
        self.checked = None

    def clock_ok(self):
        return self.socket is not None and self.socket.state is State.OPEN and self.clock.valid()

    @contextmanager
    def stream(self):
        require(self.clock.refresh(), "clock gate failed")
        key = data(self.api.start_user_data_stream())["listen_key"]
        require(
            isinstance(key, str) and re.fullmatch("[A-Za-z0-9_-]+", key),
            "invalid private stream response",
        )
        spec = self.spec["binanceUsdmWs"]
        require(spec["host"] == "fstream.binance.com", "private stream authority drift")
        # POST may return an existing shared stream. Close our socket only.
        with connect(
            "wss://fstream.binance.com/private/ws/" + key,
            proxy=spec["proxy"],
            open_timeout=10,
            close_timeout=3,
            ping_interval=20,
            ping_timeout=10,
        ) as sock:
            self.socket = sock
            self.renew = time.monotonic() + 1800
            self.rotate = time.monotonic() + 23 * 3600
            try:
                yield self
            finally:
                self.socket = None
                self.permit = None
                self.checked = None

    def receive(self, timeout):
        if time.monotonic() >= self.rotate:
            raise ConnectionError("rotate stream")
        if time.monotonic() >= self.renew:
            require(self.api.keepalive_user_data_stream().status == 200, "renewal failed")
            self.renew = time.monotonic() + 1800
        if not self.clock.valid():
            require(self.clock.refresh(), "session clock expired")
        try:
            raw = self.socket.recv(timeout=timeout)
        except TimeoutError:
            return None
        self.checked = None
        self.permit = None
        doc = json.loads(raw)
        msg = doc.get("data", doc)
        if msg.get("e") == "listenKeyExpired":
            raise ConnectionError("expired stream")
        return msg

    def snapshot(self):
        require(self.clock_ok(), "stream or clock unavailable")
        cfg = data(self.api.futures_account_configuration(recv_window=5000))
        require(cfg["dual_side_position"] is True, "hedge mode required")
        account = data(self.api.account_information_v3(recv_window=5000))
        usd = next(r for r in account["assets"] if r["asset"] == "USDT")
        self.available = decimal(account["available_balance"])
        self.can_trade = cfg["can_trade"]
        positions = {}
        entries = {}
        self.marks = {}
        for row in data(self.api.position_information_v3(recv_window=5000)):
            qty = decimal(row["position_amt"])
            if qty:
                leg = row["position_side"]
                require(
                    leg in {"LONG", "SHORT"} and (qty > 0) == (leg == "LONG"),
                    "invalid position leg",
                )
                positions[row["symbol"], leg] = abs(qty)
                entries[row["symbol"], leg] = decimal(row["entry_price"])
                self.marks[row["symbol"], leg] = decimal(row["mark_price"])
        orders = {
            (r["symbol"], r["client_order_id"])
            for r in data(self.api.current_all_open_orders(recv_window=5000))
        }
        require(
            data(self.api.current_all_algo_open_orders(recv_window=5000)) == [],
            "conditional orders require review",
        )
        ts = data(self.api.check_server_time())["server_time"]
        self.checked = Snapshot(ts, usd["wallet_balance"], positions, orders, entries)
        return self.checked

    def history(self, start, end):
        require(end - start <= 90 * 86400000, "trade recovery horizon exceeded")

        def read(symbol, left, right):
            rows = data(
                self.api.account_trade_list(
                    symbol=symbol, start_time=left, end_time=right, limit=1000, recv_window=5000
                )
            )
            require(isinstance(rows, list), "incomplete trade page")
            if len(rows) >= 1000:
                require(left < right, "ambiguous trade page")
                mid = (left + right) // 2
                return read(symbol, left, mid) + read(symbol, mid + 1, right)
            require(
                all(r["symbol"] == symbol and left <= r["time"] <= right for r in rows),
                "unscoped trade",
            )
            return [Fill.rest(row) for row in rows]

        trades = []
        while start <= end:
            right = min(end, start + 6 * 86400000)
            for symbol in sorted(SYMBOLS):
                trades.extend(read(symbol, start, right))
            start = right + 1
        return trades

    def funding(self, start, end):
        require(end - start <= 90 * 86400000, "income retention exceeded")
        rates = []
        while start <= end:
            right = min(end, start + 6 * 86400000)
            for page in range(1, 101):
                rows = data(
                    self.api.get_income_history(
                        income_type="FUNDING_FEE",
                        start_time=start,
                        end_time=right,
                        limit=1000,
                        page=page,
                        recv_window=5000,
                    )
                )
                require(isinstance(rows, list), "incomplete income page")
                for row in rows:
                    require(
                        row["asset"] == "USDT"
                        and row["income_type"] == "FUNDING_FEE"
                        and start <= row["time"] <= right,
                        "unscoped funding",
                    )
                    rates.append(
                        Funding(row["symbol"], str(row["tran_id"]), row["time"], row["income"])
                    )
                if len(rows) < 1000:
                    break
            else:
                raise ValueError("incomplete funding history")
            start = right + 1
        return rates

    def lookup(self, order):
        row = query(self.api, symbol=order.symbol, client_id=order.cid)
        if row is None:
            return None
        require(
            (row["symbol"], row["client_order_id"], row["side"], row["position_side"])
            == (order.symbol, order.cid, order.side, order.leg)
            and decimal(row["orig_qty"]) == decimal(order.quantity)
            and decimal(row["price"]) == decimal(order.price)
            and row["type"] == "LIMIT"
            and row["time_in_force"] == "IOC",
            "order identity mismatch",
        )
        rows = _order_trades(self.api, order.symbol, row)
        if rows is None:
            return None
        return Report(
            str(row["order_id"]), row["status"], row["executed_qty"], [Fill.rest(t) for t in rows]
        )

    def preflight(self, order: Intent, *, cancel, limit, session=None):
        self.permit = None
        cap = live_cap(self.bound)
        require(cap > 0 and order.symbol in SYMBOLS, "external writes disabled")
        require(self.clock_ok() and self.checked is not None, "stale private state")
        if not cancel and order.opening:
            require(0 < limit <= cap, "mandate exceeded")
            require(session is not None and session.limit == limit, "missing settlement checkpoint")
            settled_minor = session.confirmed_net(self)
        before = self.checked
        grants = permission_facts(probe_or_unavailable(self.bound))
        require(
            grants.get("enableReading") is True and grants.get("enableFutures") is True,
            "missing trading grant",
        )
        if not cancel:
            rules = next(
                r
                for r in data(self.api.exchange_information())["symbols"]
                if r["symbol"] == order.symbol
            )
            check_rules(order, rules)
        fresh = self.snapshot()
        require(
            before.cash == fresh.cash
            and before.positions == fresh.positions
            and before.entries == fresh.entries
            and before.open_orders == fresh.open_orders,
            "account changed during preflight",
        )
        require(self.can_trade is True, "trading unavailable")
        if cancel:
            require((order.symbol, order.cid) in fresh.open_orders, "order no longer open")
        elif order.opening:
            price = data(self.api.mark_price(symbol=order.symbol))
            mark = decimal(price["mark_price"])
            require(
                price["symbol"] == order.symbol
                and mark > 0
                and abs(price["time"] - fresh.ts) <= 5000,
                "invalid mark",
            )
            cost = max(mark, decimal(order.price)) * decimal(order.quantity)
            remaining = opening_capacity(
                limit, settled_minor, fresh.positions, fresh.entries, self.marks
            )
            require(cost <= remaining, "shared risk budget exhausted")
            require(
                not fresh.open_orders and self.available >= cost,
                "insufficient collateral",
            )
        else:
            require(
                fresh.positions.get((order.symbol, order.leg), D(0)) >= decimal(order.quantity),
                "close exceeds position",
            )
        self.permit = (order, cancel, time.monotonic(), cap)

    def _consume(self, order, cancel):
        permit, self.permit = self.permit, None
        require(
            permit
            and permit[:2] == (order, cancel)
            and time.monotonic() - permit[2] < 2
            and self.clock_ok()
            and self.checked is not None
            and live_cap(self.bound) == permit[3],
            "order has no current dispatch authority",
        )

    def send(self, order):
        self._consume(order, False)
        return data(self.api.new_order(**order.wire()))

    def cancel(self, order):
        self._consume(order, True)
        return data(
            self.api.cancel_order(
                symbol=order.symbol, orig_client_order_id=order.cid, recv_window=5000
            )
        )
