import unittest
from unittest.mock import patch

import finance_agent_mcp as agent
import finance_runtime as runtime

from ordivon_capital.trading.usdm_protocol import Intent


class DiagnosticsTest(unittest.TestCase):
    def test_native_fills_belong_to_verified_holdout_only(self):
        from finance_equity_perp_mcp import PerpetualPaperReadback
        from finance_lab_mcp import observed_fills

        row = PerpetualPaperReadback(
            symbol="QQQUSDT", status="VERIFIED", fills=4, fill_times_ms=[1, 10, 19, 20]
        )
        self.assertEqual(observed_fills(row, 10, 20), 2)
        self.assertEqual(observed_fills(row, 21, 30), 0)
        row.status = "UNKNOWN"
        self.assertEqual(observed_fills(row, 10, 20), 0)
        self.assertNotIn("fill_times_ms", row.model_dump())

    def test_no_margin_does_not_disable_reduction(self):
        session = agent.UsdmRecovery(
            phase="READY",
            ownerPresent=True,
            positions={"QQQUSDT:SHORT": "0.01"},
            availableWithinBudgetUSDT="0",
            resume="OBSERVE_OWNER",
        )

        def reasons(leg, qty):
            return runtime.constraints(
                Intent("QQQUSDT", "diagnostic", "BUY", leg, qty, "600"), session, "605"
            )

        self.assertEqual(reasons("SHORT", "0.01"), [])
        self.assertEqual(reasons("SHORT", "0.02"), ["REDUCTION_EXCEEDS_LEG"])
        self.assertIn("FLATTEN_OPPOSITE_LEG_FIRST", reasons("LONG", "0.02"))
        session.positions = {}
        session.availableWithinBudgetUSDT = "12"
        self.assertEqual(reasons("LONG", "0.02"), ["INSUFFICIENT_AVAILABLE_BUDGET"])
        session.ownerPresent = False
        self.assertEqual(reasons("LONG", "0.02"), ["SESSION_RECONCILIATION_REQUIRED"])

    def test_unavailable_paper_never_assumes_no_position(self):
        journal = runtime.PerpetualPaperReadback(symbol="SPYUSDT", status="UNKNOWN")
        with (
            patch.object(runtime, "paper", return_value=journal),
            patch.object(runtime, "active_revision", return_value=None),
        ):
            state = runtime.inspect_paper("SPYUSDT", None, None)
        self.assertIn("VERIFY_PG_JOURNAL", state.blockers)
        self.assertIsNone(state.realizedPlusFundingLessFeesMinor)

    def test_missing_pg_status_is_explicit(self):
        with patch.dict(agent.os.environ, {}, clear=True):
            self.assertEqual(agent.finance_usdm_recovery().phase, "UNCONFIGURED")
