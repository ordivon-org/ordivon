import json
import os
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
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
        self.observation(0)

    def observation(self, age):
        at = datetime.now(UTC) - timedelta(seconds=age)
        row = {
            "accountRead": {"result": "OK"},
            "minimum": "5",
            "hasPosition": False,
            "orderTest": {"result": "ERROR", "code": -4164, "quoteNotional": "0.99"},
        }
        self.path.write_text(
            json.dumps({"usdm": {"observedAt": at.isoformat(), "instruments": {"DOGEUSDT": row}}})
        )

    def test_all_reference_products_and_normal_writes(self):
        for product in finance.SAMPLES:
            for action in ("open", "close", "buy", "sell"):
                for budget in map(Decimal, ("0.01", "1", "5", "6", "100")):
                    with self.subTest(product=product, action=action, budget=budget):
                        status = finance.finance_reachability(product, action, budget).status
                        self.assertIn(status, {"BLOCKED", "UNSUPPORTED"})

    def test_independent_read_close_and_order_test(self):
        query = lambda action: finance.finance_reachability("usd_m", action)
        self.assertEqual(query("account_read").status, "OBSERVED_OK")
        self.assertIn("BELOW_VENUE_MINIMUM", query("open").reasons)
        self.assertIn("NO_POSITION_OR_FREE_BASE_TO_CLOSE", query("close").reasons)
        self.assertNotIn("BELOW_VENUE_MINIMUM", query("close").reasons)
        self.assertEqual(query("order_test").providerCode, -4164)
        self.assertEqual(
            finance.finance_reachability("usd_m", "order_test", Decimal(5)).status, "UNKNOWN"
        )

    def test_absent_stale_future_observations_are_not_current(self):
        for age in (901, -60):
            self.observation(age)
            self.assertEqual(
                finance.finance_reachability("usd_m", "account_read").status, "UNKNOWN"
            )
        self.path.unlink()
        self.assertEqual(finance.finance_reachability("usd_m", "account_read").status, "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
