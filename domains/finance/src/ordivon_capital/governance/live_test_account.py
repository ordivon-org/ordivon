"""Evaluate a single normalized account snapshot without granting financial effects."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from ordivon_capital.trading.binance_key_permission import TRADING_GRANT

from .decision_inputs import (
    DECISION_IMPLEMENTATION,
    PolicyDecisionError,
    _decimal,
    _load_json,
    _require_local_implementation,
)

READ_AUTHORITY_ATTESTED = "READ_ATTESTED"


def _test_order_feasibility(*, max_test_notional: Any, venue_min_notional: Any) -> dict[str, Any]:
    """Pre-trade capital check: the venue minimum must fit inside the test envelope.

    Reference: SEC Rule 15c3-5 pre-trade controls. A cap below the venue minimum
    makes a matching-engine order unreachable; say so instead of admitting an
    account that can never send one.
    """
    if max_test_notional is None or venue_min_notional is None:
        return {
            "feasible": False,
            "reason": "venue-minimum-not-supplied",
            "maxTestNotional": None
            if max_test_notional is None
            else format(_decimal(max_test_notional), "f"),
            "venueMinNotional": None
            if venue_min_notional is None
            else format(_decimal(venue_min_notional), "f"),
        }
    cap = _decimal(max_test_notional)
    minimum = _decimal(venue_min_notional)
    if cap <= 0 or minimum <= 0:
        return {
            "feasible": False,
            "reason": "venue-minimum-invalid",
            "maxTestNotional": format(cap, "f"),
            "venueMinNotional": format(minimum, "f"),
        }
    feasible = minimum <= cap
    return {
        "feasible": feasible,
        "reason": None if feasible else "capital-envelope-below-venue-minimum",
        "maxTestNotional": format(cap, "f"),
        "venueMinNotional": format(minimum, "f"),
    }


def _live_test_account_decision(facts: dict[str, Any]) -> dict[str, Any]:
    reasons: list[str] = []
    if facts.get("venue") != "BINANCE":
        reasons.append("unsupported-venue")
    if facts.get("readAttested") is not True:
        reasons.append("read-authority-not-attested")
    if facts.get("externalFinancialWriteAttempted") is not False:
        reasons.append("reality-not-readonly")
    if facts.get("clockPassed") is not True:
        reasons.append("clock-gate-not-passed")
    if facts.get("reconciliationHealthy") is not True:
        reasons.append("reconciliation-not-healthy")
    if not facts.get("requiredTradingGrant"):
        reasons.append("unsupported-product")
    elif facts.get("tradePermission") is not True:
        reasons.append("trade-permission-unverified")

    if facts.get("hasNonzeroPosition") is True:
        reasons.append("nonzero-position-present")
    if facts.get("hasOpenOrders") is True:
        reasons.append("open-order-present")
    nonquote = facts.get("nonquoteNonzeroAssets") or []
    if nonquote:
        reasons.append("nonquote-balance-present:" + ",".join(nonquote))
    if facts.get("quoteBalanceExceedsThreshold") is True:
        reasons.append("quote-balance-exceeds-test-threshold")
    blocking = sorted(set(reasons))
    return {"admitted": not blocking, "blockingReasons": blocking}


def evaluate_live_test_account(
    *,
    repo: Path,
    config_path: Path,
    reality: dict[str, Any],
    quote_asset: str,
    clock_passed: bool,
    reconciliation_healthy: bool,
    max_quote_balance: str = "1",
    max_test_notional: str | None = None,
    venue_min_notional: str | None = None,
) -> dict[str, Any]:
    del repo
    cfg = _load_json(config_path)
    if cfg.get("kind") != "ordivon.capital.governance.execution-policy":
        raise PolicyDecisionError("unexpected execution-policy kind")
    _require_local_implementation(cfg)

    venue = str(reality.get("venue") or "").upper()
    positions = [
        row for row in (reality.get("positions") or []) if _decimal(row.get("quantity", "0")) != 0
    ]
    max_quote = _decimal(max_quote_balance)
    quote_total = Decimal("0")
    nonquote_nonzero: list[str] = []
    for balance in reality.get("balances") or []:
        asset = str(balance.get("asset") or "")
        total = _decimal(balance.get("total", "0"))
        if total == 0:
            continue
        if asset == quote_asset:
            quote_total += total
        else:
            nonquote_nonzero.append(asset)
    nonquote_nonzero.sort()

    grants = reality.get("credentialObservedGrants")
    if not isinstance(grants, dict):
        grants = {}
    required = TRADING_GRANT.get(reality.get("product")) if venue == "BINANCE" else None
    read_attested = (
        reality.get("readAuthorityStanding") == READ_AUTHORITY_ATTESTED
        and grants.get("enableReading") is True
    )
    decision = _live_test_account_decision(
        {
            "venue": venue,
            "readAttested": read_attested,
            "externalFinancialWriteAttempted": reality.get("externalFinancialWriteAttempted"),
            "clockPassed": clock_passed,
            "reconciliationHealthy": reconciliation_healthy,
            "requiredTradingGrant": required,
            "tradePermission": grants.get(required) if required else None,
            "hasNonzeroPosition": bool(positions),
            "hasOpenOrders": bool(reality.get("openOrders")),
            "nonquoteNonzeroAssets": nonquote_nonzero,
            "quoteBalanceExceedsThreshold": quote_total > max_quote,
        }
    )
    feasibility = _test_order_feasibility(
        max_test_notional=max_test_notional,
        venue_min_notional=venue_min_notional,
    )
    admitted = decision["admitted"]
    if not admitted:
        standing = "BLOCKED"
    elif feasibility["feasible"]:
        standing = "ADMITTED_EMPTY_LIVE_TEST_ACCOUNT"
    else:
        standing = "ADMITTED_NO_FEASIBLE_ORDER"
    return {
        "schemaVersion": 4,
        "kind": "ordivon.capital.governance.live-test-account-admission",
        "decisionImplementation": DECISION_IMPLEMENTATION,
        "venue": venue,
        "standing": standing,
        "accountAdmitted": admitted,
        "orderSendable": False,
        # Account qualification never mints a separate order authority.
        "orderSubmissionAllowed": False,
        "productionTradingAuthorized": False,
        "withdrawalAuthorized": False,
        "transferAuthorized": False,
        "requiredTradingGrant": required,
        "testOrderFeasibility": feasibility,
        "quoteAsset": quote_asset,
        "observedQuoteBalance": format(quote_total, "f"),
        "maxQuoteBalance": format(max_quote, "f"),
        "nonquoteNonzeroAssets": nonquote_nonzero,
        "blockingReasons": decision["blockingReasons"],
    }
