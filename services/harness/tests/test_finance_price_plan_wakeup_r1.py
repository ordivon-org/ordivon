from __future__ import annotations

import sys
import unittest
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from finance_price_plan_wakeup import prepare_finance_review_wakeup  # noqa: E402


def _event(event_ts=1792310399999):
    plan = {"planId":"soxl-level-review-r1", "symbol":"SOXLUSDT", "interval":"4h", "direction":"ABOVE", "level":"100", "action":"WAKE_REVIEW", "maxAgeMs":600_000}
    digest = "sha256:" + sha256(json.dumps(plan, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    identity = f"{digest}|SOXLUSDT|4h|{event_ts}".encode()
    return {
        "schemaVersion": 1,
        "kind": "ordivon.capital.markets.closed-price-plan-event",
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
        "maxAgeMs": 600_000,
        "priorClose": "99",
        "currentClose": "101",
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


class FinanceWakeFalsifierTests(unittest.TestCase):
    def test_plan_age_expired_before_whole_four_hour_interval_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "expired|stale"):
            prepare_finance_review_wakeup({**_event(), "observedAtMs": _event()["triggerCloseTimeMs"] + 600_002})

    def test_forged_direction_prices_kind_or_plan_digest_cannot_wake(self):
        for change in [
            {"kind": "ordivon.capital.markets.open-interest-change"},
            {"direction": "BELOW"},
            {"priorClose": "101"},
            {"currentClose": "99"},
            {"level": "NaN"},
            {"maxAgeMs": 700_000},
            {"maxAgeMs": True},
            {"maxAgeMs": None},
            {"maxAgeMs": 14_400_001},
            {"triggerCloseTimeMs": _event()["triggerCloseTimeMs"] + 123},
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                prepare_finance_review_wakeup({**_event(), **change})
