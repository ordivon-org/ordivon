import json
import os
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import finance_agent_mcp as finance


class FinanceReachabilityTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "observations.json"
        env = patch.dict(os.environ, ORDIVON_FINANCE_OBSERVATIONS=str(self.path))
        env.start()
        self.addCleanup(env.stop)
        item = SimpleNamespace(symbol="QQQUSDT", underlying_type="EQUITY", form="perpetual")
        catalog = patch.object(
            finance, "finance_list_instruments", return_value=SimpleNamespace(instruments=[item])
        )
        catalog.start()
        self.addCleanup(catalog.stop)
        self.observation(0)

    def observation(self, age):
        at = datetime.now(UTC) - timedelta(seconds=age)
        row = {
            "accountRead": {"result": "OK"},
            "minimum": "5",
            "openOrderCount": 0,
            "algoOrderCount": 1,
            "hasPosition": False,
            "positiveMargin": False,
            "hedgeMode": True,
            "positionSides": [],
            "orderTest": {"result": "ERROR", "code": -4164, "quoteNotional": "0.99"},
        }
        self.path.write_text(
            json.dumps({"usdm": {"observedAt": at.isoformat(), "instruments": {"QQQUSDT": row}}})
        )

    def test_discover_distinguishes_history_from_paper_candidates(self):
        runs = finance.finance_discover().paperEquityPerpetuals
        self.assertTrue(
            {"QQQUSDT", "SPYUSDT", "UVXYUSDT"}
            <= {x.symbol for x in runs if x.mode == "TECHNICAL_PAPER"}
        )

    def test_account_transfer_is_independent_of_the_product_trade_grant(self):
        data = json.loads(self.path.read_text())
        for futures in (True, False, None):
            reasons = []
            for transfer in (True, False):
                data["usdm"]["grants"] = {
                    "enableFutures": futures,
                    "enableSpotAndMarginTrading": True,
                    "permitsUniversalTransfer": transfer,
                }
                self.path.write_text(json.dumps(data))
                result = finance.finance_reachability("equity_perp", "open_long", symbol="QQQUSDT")
                self.assertIs(result.providerTradeFlag, futures)
                self.assertIs(result.grants.permitsUniversalTransfer, transfer)
                self.assertEqual("TRADE_GRANT_DISABLED" in result.reasons, futures is False)
                self.assertEqual("TRADE_GRANT_UNVERIFIED" in result.reasons, futures is None)
                reasons.append(result.reasons)
            self.assertEqual(*reasons)

    def test_admission_and_affordability_only_qualify_for_preflight(self):
        data = json.loads(self.path.read_text())
        data["usdm"]["grants"] = {"enableReading": True, "enableFutures": True}
        data["usdm"]["instruments"]["QQQUSDT"].update(
            positiveMargin=True, accountCanTrade=True, marketStatus="TRADING"
        )
        self.path.write_text(json.dumps(data))
        ready = finance.UsdmRecovery(
            phase="READY",
            ownerPresent=True,
            resume="OBSERVE_OWNER",
            reinvestableMinor=0,
            positions={},
            availableWithinBudgetUSDT="25",
        )
        with (
            patch("ordivon_capital.governance.policy_decision.usdm_cap", return_value=Decimal(100)),
            patch.object(finance, "finance_usdm_recovery", return_value=ready),
            patch("finance_effect_policy.current_clock") as clock,
        ):
            clock.return_value.valid.return_value = True
            view = finance.finance_reachability(
                "equity_perp", "open_long", Decimal(25), symbol="QQQUSDT"
            )
            self.assertEqual(view.status, "PREFLIGHT_REQUIRED")
            self.assertFalse(view.submissionAllowed)
            self.assertEqual(view.reasons, [])

    def test_live_cap_is_specific_to_three_named_hedge_contracts(self):
        with patch(
            "ordivon_capital.governance.policy_decision.usdm_cap", return_value=Decimal(100)
        ):
            policy = finance.finance_discover()
            self.assertEqual(policy.binanceUsdm.orderSubmissionAdmission, "ADMITTED")
            self.assertTrue(policy.paperLaneAdmitted)
            self.assertFalse(policy.transferAuthorized or policy.withdrawalAuthorized)
            query = lambda n: finance.finance_reachability(
                "equity_perp", "open_short", Decimal(n), symbol="QQQUSDT"
            )
            self.assertNotIn("GENERAL_ORDER_NOT_ADMITTED", query(100).reasons)
            self.assertNotIn("ABOVE_STANDING_OWNER_CAP", query(100).reasons)
            self.assertEqual(policy.binanceUsdm.initialRiskUSDT, "100")
            self.assertEqual(policy.binanceUsdm.reinvestment, "CLOSED_NET_ONLY")
            ready = finance.UsdmRecovery(
                phase="READY",
                ownerPresent=True,
                resume="OBSERVE_OWNER",
                reinvestableMinor=1000000000,
            )
            with patch.object(finance, "finance_usdm_recovery", return_value=ready):
                self.assertEqual(query(110).standingCapQuote, "110")
                self.assertNotIn("ABOVE_STANDING_OWNER_CAP", query(110).reasons)
                self.assertIn("ABOVE_STANDING_OWNER_CAP", query("110.00000001").reasons)
                ready.positions = {"QQQUSDT:LONG": "0.01"}
                ready.availableWithinBudgetUSDT = "12"
                self.assertIn("FLATTEN_OPPOSITE_LEG_FIRST", query(10).reasons)
                self.assertIn("INSUFFICIENT_AVAILABLE_BUDGET", query(13).reasons)
                self.assertNotIn("INSUFFICIENT_AVAILABLE_BUDGET", query(12).reasons)
                self.assertEqual(query(12).availableWithinBudgetUSDT, "12")
                close = finance.finance_reachability(
                    "equity_perp", "close_long", Decimal(30), symbol="QQQUSDT"
                )
                self.assertNotIn("INSUFFICIENT_AVAILABLE_BUDGET", close.reasons)
                ready.ownerPresent = False
                self.assertIsNone(query(110).standingCapQuote)
                self.assertIn("SESSION_RECONCILIATION_REQUIRED", query(110).reasons)
            for product, symbol, action in [
                ("spot", "QQQUSDT", "buy"),
                ("usd_m", "BTCUSDT", "open_long"),
                ("equity_perp", "QQQUSDT", "cancel_algo"),
            ]:
                self.assertIn(
                    "GENERAL_ORDER_NOT_ADMITTED",
                    finance.finance_reachability(product, action, symbol=symbol).reasons,
                )

    def test_symbol_and_leg_scoping(self):
        self.assertEqual(
            finance.finance_reachability("equity_perp", "open").reasons, ["SYMBOL_REQUIRED"]
        )
        wrong = finance.finance_reachability("equity_perp", "account_read", symbol="SPYUSDT")
        self.assertEqual(wrong.status, "UNKNOWN")
        for side in ("long", "short"):
            opening = finance.finance_reachability("equity_perp", "open_" + side, symbol="QQQUSDT")
            closing = finance.finance_reachability("equity_perp", "close_" + side, symbol="QQQUSDT")
            self.assertIn("NO_FREE_MARGIN", opening.reasons)
            self.assertNotIn("NO_FREE_MARGIN", closing.reasons)
            self.assertNotIn("BELOW_VENUE_MINIMUM", closing.reasons)
            self.assertIn("NO_POSITION_OR_FREE_BASE_TO_CLOSE", closing.reasons)

    def test_cancel_is_scoped_to_order_kind_and_never_requires_opening_margin(self):
        for action in ("cancel_order", "cancel_algo"):
            out = finance.finance_reachability("equity_perp", action, symbol="QQQUSDT")
            self.assertEqual("NO_OBSERVED_OPEN_ORDER" in out.reasons, action == "cancel_order")
            self.assertNotIn("NO_FREE_MARGIN", out.reasons)
            self.assertNotIn("BELOW_VENUE_MINIMUM", out.reasons)
            self.assertEqual(out.status, "BLOCKED")

    def test_independent_read_close_and_order_test(self):
        query = lambda action: finance.finance_reachability("usd_m", action, symbol="QQQUSDT")
        self.assertEqual(query("account_read").status, "OBSERVED_OK")
        self.assertIn("BELOW_VENUE_MINIMUM", query("open").reasons)
        self.assertIn("NO_POSITION_OR_FREE_BASE_TO_CLOSE", query("close").reasons)
        self.assertNotIn("BELOW_VENUE_MINIMUM", query("close").reasons)
        self.assertEqual(query("order_test").providerCode, -4164)
        self.assertEqual(
            finance.finance_reachability(
                "usd_m", "order_test", Decimal(5), symbol="QQQUSDT"
            ).status,
            "UNKNOWN",
        )

    def test_absent_stale_future_observations_are_not_current(self):
        for age in (901, -60):
            self.observation(age)
            self.assertEqual(
                finance.finance_reachability("usd_m", "account_read", symbol="QQQUSDT").status,
                "UNKNOWN",
            )
        self.path.unlink()
        self.assertEqual(
            finance.finance_reachability("usd_m", "account_read", symbol="QQQUSDT").status,
            "UNKNOWN",
        )


if __name__ == "__main__":
    unittest.main()
