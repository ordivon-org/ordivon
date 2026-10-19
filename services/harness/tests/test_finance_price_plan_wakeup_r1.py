from __future__ import annotations

import sys
import unittest
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from finance_price_plan_wakeup import prepare_finance_review_wakeup  # noqa: E402


def _event(event_ts=1792310399999):
    digest = "sha256:" + "1" * 64
    identity = f"{digest}|SOXLUSDT|4h|{event_ts}".encode()
    return {
        "standing": "WAKE_REVIEW",
        "sourceClass": "BINANCE_OFFICIAL_USDM_TRADE_KLINE_GET",
        "effectAllowed": False,
        "orderSubmissionAttempted": False,
        "eventId": "sha256:" + sha256(identity).hexdigest(),
        "planDigest": digest,
        "planId": "soxl-level-review-r1",
        "instrumentId": "SOXLUSDT",
        "interval": "4h",
        "direction": "ABOVE",
        "level": "100",
        "observedAtMs": event_ts + 1000,
        "triggerCloseTimeMs": event_ts,
        "action": "WAKE_REVIEW",
    }


class FinancePricePlanWakeTests(unittest.TestCase):
    def test_repeat_yields_same_uuid7_and_no_order_authority(self):
        a = prepare_finance_review_wakeup(_event())
        b = prepare_finance_review_wakeup(_event())
        self.assertEqual(a, b)
        import uuid
        self.assertEqual(uuid.UUID(a["turnRequestId"]).version, 7)
        self.assertEqual(a["workflowType"], "ordivon.agent.continue")
        self.assertEqual(a["workflowOwner"], "BROWSERLESS_AGENT_AUTOMATION_ONLY")
        self.assertEqual(a["financeDispatchStanding"], "HOLD_OWNER_AGENT_BINDING_UNQUALIFIED")
        self.assertFalse(a["dispatchEligible"])
        self.assertFalse(a["executionAuthorized"])
        self.assertIn("仅做只读复核", a["prompt"])

    def test_no_trigger_or_offline_fixture_never_dispatch(self):
        for variant in [
            {"standing": "NO_EVENT"},
            {"sourceClass": "OFFLINE_FIXTURE"},
            {"sourceClass": "BINANCE_USDM_MARK_HEALTH_ONLY"},
            {"effectAllowed": True},
            {"orderSubmissionAttempted": True},
            {"action": "ORDER_CREATE"},
            {"eventId": "sha256:" + "f" * 64},
        ]:
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                prepare_finance_review_wakeup({**_event(), **variant})

    def test_distinct_close_time_creates_distinct_turn_identity(self):
        a = prepare_finance_review_wakeup(_event(1792310399999))
        b = prepare_finance_review_wakeup(_event(1792324799999))
        self.assertNotEqual(a["turnRequestId"], b["turnRequestId"])


if __name__ == "__main__":
    unittest.main()
