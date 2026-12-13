"""Network-free contract with the pinned generated USD-M SDK."""

import json
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from ordivon_capital.applications import binance_usdm_gateway as gateway
from ordivon_capital.trading.usdm_protocol import Intent, Snapshot

try:
    from binance_common.configuration import ConfigurationRestAPI
    from binance_sdk_derivatives_trading_usds_futures.derivatives_trading_usds_futures import (
        DerivativesTradingUsdsFutures,
    )
    from requests import Response
except ImportError:
    ConfigurationRestAPI = None


@unittest.skipIf(ConfigurationRestAPI is None, "requires pinned Binance SDK interpreter")
class WireTest(unittest.TestCase):
    @patch("socket.socket.connect", side_effect=AssertionError("network forbidden"))
    def test_dispatch_once_lookup_fill_funding_and_cancel(self, _):
        order = Intent("QQQUSDT", "fixture", "SELL", "LONG", "0.02", "600.01")
        g = gateway.BinanceGateway.__new__(gateway.BinanceGateway)
        g.api = DerivativesTradingUsdsFutures(
            config_rest_api=ConfigurationRestAPI(api_key="fixture", api_secret="fixture", retries=0)
        ).rest_api
        g.clock = SimpleNamespace(valid=lambda: True)
        g.socket = SimpleNamespace(state=gateway.State.OPEN)
        g.bound = None
        g.can_trade = True
        g.checked = Snapshot(200, "10", {(order.symbol, "LONG"): Decimal(".02")}, set())
        sent = []

        def respond(req, **kwargs):
            parsed = urlsplit(req.url)
            params = parse_qs(parsed.query)
            if req.body:
                params.update(parse_qs(req.body))
            route = parsed.path
            if req.method in ("POST", "DELETE"):
                self.assertEqual(route, "/fapi/v1/order")
                sent.append(req.method)
                self.assertEqual(params["symbol"], [order.symbol])
                if req.method == "POST":
                    for key, value in dict(
                        side="SELL",
                        positionSide="LONG",
                        type="LIMIT",
                        timeInForce="IOC",
                        quantity=order.quantity,
                        price=order.price,
                        newClientOrderId=order.cid,
                    ).items():
                        self.assertEqual(params[key], [value])
                else:
                    self.assertEqual(params["origClientOrderId"], [order.cid])
                payload = {"orderId": 42}
            elif route == "/fapi/v1/order":
                payload = dict(
                    symbol=order.symbol,
                    side=order.side,
                    positionSide=order.leg,
                    price=order.price,
                    orderId=42,
                    origQty=order.quantity,
                    clientOrderId=order.cid,
                    type="LIMIT",
                    timeInForce="IOC",
                    executedQty="0.01",
                    status="CANCELED",
                )
            elif route == "/fapi/v1/userTrades":
                payload = (
                    [
                        dict(
                            symbol=order.symbol,
                            orderId=42,
                            id=123,
                            time=150,
                            side=order.side,
                            positionSide=order.leg,
                            price=order.price,
                            qty="0.01",
                            commissionAsset="USDT",
                            commission="0.00240004",
                            realizedPnl="0.0001",
                        )
                    ]
                    if params["symbol"] == [order.symbol]
                    else []
                )
            elif route == "/fapi/v1/income":
                payload = (
                    [
                        dict(
                            symbol="",
                            tranId=112,
                            time=160,
                            asset="USDT",
                            income="12",
                            incomeType="TRANSFER",
                        )
                    ]
                    if params["incomeType"] == ["TRANSFER"]
                    else [
                        dict(
                            symbol=order.symbol,
                            tranId=112,
                            time=160,
                            asset="USDT",
                            income="0.002",
                            incomeType="FUNDING_FEE",
                        )
                    ]
                )
            elif route == "/fapi/v1/premiumIndex":
                payload = dict(symbol=order.symbol, markPrice="100.00", time=200)
            elif route == "/fapi/v1/exchangeInfo":
                payload = {
                    "symbols": [
                        dict(
                            symbol=order.symbol,
                            contractType="TRADIFI_PERPETUAL",
                            underlyingType="EQUITY",
                            marginAsset="USDT",
                            quoteAsset="USDT",
                            status="TRADING",
                            orderTypes=["LIMIT"],
                            timeInForce=["IOC"],
                            filters=[
                                dict(filterType="MIN_NOTIONAL", notional="5"),
                                dict(
                                    filterType="LOT_SIZE", minQty=".01", maxQty="10", stepSize=".01"
                                ),
                                dict(
                                    filterType="PRICE_FILTER",
                                    minPrice=".01",
                                    maxPrice="10000",
                                    tickSize=".01",
                                ),
                            ],
                        )
                    ]
                }
            else:
                self.fail(route)
            resp = Response()
            resp.status_code = 200
            resp._content = json.dumps(payload).encode()
            resp.headers["Content-Type"] = "application/json"
            return resp

        with (
            patch.object(g.api._session, "send", side_effect=respond),
            patch.object(gateway, "live_cap", return_value=Decimal("100")),
            patch.object(gateway, "probe_or_unavailable", return_value={}),
            patch.object(
                gateway,
                "permission_facts",
                return_value={"enableReading": True, "enableFutures": True},
            ),
            patch.object(g, "snapshot", side_effect=lambda: g.checked),
        ):
            previous = g.checked
            buy = Intent(order.symbol, "opening", "BUY", "LONG", "1.00", "100.00")
            g.available = Decimal(100)
            g.marks = {}
            g.checked = Snapshot(200, "100", {}, set(), {})
            net = 0
            session = SimpleNamespace(limit=Decimal(100), confirmed_net=lambda venue: net)
            with self.assertRaisesRegex(ValueError, "checkpoint"):
                g.preflight(buy, cancel=False, limit=Decimal(100))
            g.preflight(buy, cancel=False, limit=Decimal(100), session=session)
            with patch.object(gateway, "live_cap", return_value=Decimal(0)):
                with self.assertRaisesRegex(ValueError, "authority"):
                    g.send(buy)
            net = -1
            with self.assertRaisesRegex(ValueError, "exhausted"):
                g.preflight(buy, cancel=False, limit=Decimal(100), session=session)
            with self.assertRaisesRegex(ValueError, "mandate"):
                g.preflight(buy, cancel=False, limit=Decimal(101), session=session)
            net = 100000000
            g.available = Decimal(101)
            bigger = Intent(order.symbol, "compound", "BUY", "LONG", "1.01", "100.00")
            g.preflight(bigger, cancel=False, limit=Decimal(100), session=session)
            net -= 1
            with self.assertRaisesRegex(ValueError, "exhausted"):
                g.preflight(bigger, cancel=False, limit=Decimal(100), session=session)
            g.checked = previous
            g.preflight(order, cancel=False, limit=Decimal(1))
            g.send(order)
            with self.assertRaises(ValueError):
                g.send(order)
            g.checked.open_orders.add((order.symbol, order.cid))
            g.preflight(order, cancel=True, limit=Decimal(1))
            g.cancel(order)
            with self.assertRaises(ValueError):
                g.cancel(order)
            self.assertEqual(sent, ["POST", "DELETE"])
            report = g.lookup(order)
            self.assertEqual(report.status, "CANCELED")
            self.assertEqual(report.validate(order), g.history(100, 200))
            self.assertEqual(g.funding(100, 200)[0].amount, "0.002")
            self.assertEqual(g.capital_flows(100, 200)[0].amount, "12")


if __name__ == "__main__":
    unittest.main()
