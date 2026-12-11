"""Trading envelope for a test account. No permission logic, no invented limits.

Permission is not decided here. A caller passes the authority facts that
``trading/credential_authority.py`` already established; this module consumes them
and never re-derives, re-classifies or narrows them.

Nor does it own numbers. Every figure -- the quote balance ceiling, the test notional
cap, the venue minimum -- is an explicit caller input, because a default is a policy
decision in disguise and the last one (one quote unit) silently contradicted the
venue minimum and the canary it was supposed to admit.

What remains is a single question: can this account carry the order the lane intends
without holding anything else? Data freshness, clock quality and reconciliation health
are caller concerns and are deliberately absent.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ordivon_capital.trading.credential_authority import READ_ATTESTED

from .decision_inputs import DECISION_IMPLEMENTATION, PolicyDecisionError, _decimal


def _test_order_feasibility(
    *, max_test_notional: str, venue_min_notional: str
) -> dict[str, Any]:
    """Pre-trade capital check: the venue minimum must fit inside the test envelope.

    Reference: SEC Rule 15c3-5 pre-trade controls. A cap below the venue minimum
    makes a matching-engine order unreachable; say so instead of admitting an
    account that can never send one.
    """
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


def evaluate_account_envelope(
    *,
    reality: dict[str, Any],
    authority: dict[str, Any],
    quote_asset: str,
    max_quote_balance: str,
    max_test_notional: str,
    venue_min_notional: str,
) -> dict[str, Any]:
    numbers = {
        "max_quote_balance": max_quote_balance,
        "max_test_notional": max_test_notional,
        "venue_min_notional": venue_min_notional,
    }
    for name, value in numbers.items():
        if value is None:
            raise PolicyDecisionError(
                f"account envelope requires an explicit {name}; this module invents no limits"
            )
    if not isinstance(authority, dict):
        raise PolicyDecisionError("account envelope requires authority facts")

    venue = str(reality.get("venue") or "").upper()
    reasons: list[str] = []
    if venue not in {"OKX", "BINANCE"}:
        reasons.append("unsupported-venue")
    if authority.get("readAuthority") != READ_ATTESTED:
        reasons.append("read-authority-not-attested")
    if reality.get("externalFinancialWriteAttempted") is not False:
        reasons.append("reality-not-readonly")

    positions = [
        row for row in (reality.get("positions") or []) if _decimal(row.get("quantity", "0")) != 0
    ]
    if positions:
        reasons.append("nonzero-position-present")
    if reality.get("openOrders"):
        reasons.append("open-order-present")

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
    if nonquote_nonzero:
        reasons.append("nonquote-balance-present:" + ",".join(nonquote_nonzero))

    max_quote = _decimal(max_quote_balance)
    if quote_total > max_quote:
        reasons.append("quote-balance-exceeds-envelope")

    feasibility = _test_order_feasibility(
        max_test_notional=max_test_notional,
        venue_min_notional=venue_min_notional,
    )
    blocking = sorted(set(reasons))
    satisfied = not blocking
    if not satisfied:
        standing = "ENVELOPE_BLOCKED"
    elif feasibility["feasible"]:
        standing = "ENVELOPE_SATISFIED"
    else:
        standing = "ENVELOPE_SATISFIED_NO_FEASIBLE_ORDER"
    return {
        "schemaVersion": 1,
        "kind": "ordivon.capital.governance.account-envelope",
        "decisionImplementation": DECISION_IMPLEMENTATION,
        "venue": venue,
        "standing": standing,
        "accountEnvelopeSatisfied": satisfied,
        "orderSendable": satisfied and feasibility["feasible"],
        # An envelope never mints order authority.
        "orderSubmissionAllowed": False,
        "productionTradingAuthorized": False,
        "withdrawalAuthorized": False,
        "transferAuthorized": False,
        "authority": {
            "readAuthority": authority.get("readAuthority"),
            "offVenueEgress": authority.get("offVenueEgress"),
            "keyIdentity": authority.get("keyIdentity"),
        },
        "testOrderFeasibility": feasibility,
        "quoteAsset": quote_asset,
        "observedQuoteBalance": format(quote_total, "f"),
        "maxQuoteBalance": format(max_quote, "f"),
        "nonquoteNonzeroAssets": nonquote_nonzero,
        "blockingReasons": blocking,
    }
