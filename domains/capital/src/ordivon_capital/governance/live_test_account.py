"""Real account qualification is an effect-side concern, not a portfolio risk calculation.

Capability is attested by the venue, not inferred from a successful read (see
``trading/binance_key_permission.py``). The lane keeps two credentials with
disjoint powers: an observer that can read but cannot move funds, and an executor
that can trade but cannot move funds. Requiring one key to be simultaneously
trade-capable and "read-only" was never satisfiable at the venue.

A qualified TEST account is not approval for production trading.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from ordivon_capital.trading.binance_key_permission import permission_facts

from .decision_inputs import (
    DECISION_IMPLEMENTATION,
    PolicyDecisionError,
    _decimal,
    _load_json,
    _require_local_implementation,
)

READ_AUTHORITY_ATTESTED = "READ_ATTESTED"


def _role_reasons(prefix: str, role: dict[str, Any], *, require_trading: bool) -> list[str]:
    if role.get("attested") is not True:
        return [f"{prefix}-credential-unattested"]
    grants = role.get("observed") or {}
    reasons: list[str] = []
    if grants.get("enableWithdrawals") is not False:
        reasons.append(f"{prefix}-withdraw-permission-not-proven-absent")
    if (
        grants.get("permitsUniversalTransfer") is not False
        or grants.get("enableInternalTransfer") is not False
    ):
        reasons.append(f"{prefix}-transfer-permission-not-proven-absent")
    if role.get("readAttested") is not True:
        reasons.append(f"{prefix}-read-authority-not-attested")
    if require_trading and role.get("tradingCapable") is not True:
        reasons.append(f"{prefix}-credential-not-order-capable")
    return reasons


def _test_order_feasibility(
    *, max_test_notional: Any, venue_min_notional: Any
) -> dict[str, Any]:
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
    if facts.get("venue") not in {"OKX", "BINANCE"}:
        reasons.append("unsupported-venue")
    if facts.get("readAttested") is not True:
        reasons.append("read-authority-not-attested")
    if facts.get("externalFinancialWriteAttempted") is not False:
        reasons.append("reality-not-readonly")
    if facts.get("clockPassed") is not True:
        reasons.append("clock-gate-not-passed")
    if facts.get("reconciliationHealthy") is not True:
        reasons.append("reconciliation-not-healthy")
    reasons.extend(_role_reasons("observer", facts.get("observer") or {}, require_trading=False))
    reasons.extend(_role_reasons("executor", facts.get("executor") or {}, require_trading=True))
    if facts.get("sameCredential") is True:
        reasons.append("observer-and-executor-share-credential")
    elif (
        facts.get("observerAttested") is True
        and facts.get("executorAttested") is True
        and facts.get("credentialIdentityProven") is not True
    ):
        reasons.append("observer-and-executor-identity-unproven")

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
    observer_permission: dict[str, Any],
    clock_passed: bool,
    reconciliation_healthy: bool,
    executor_permission: dict[str, Any] | None = None,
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

    observer = permission_facts(observer_permission or {})
    executor = permission_facts(executor_permission or {})
    observer_key = observer.get("fingerprint")
    executor_key = executor.get("fingerprint")
    same_credential = bool(observer_key is not None and observer_key == executor_key)
    identity_proven = bool(
        observer_key is not None and executor_key is not None and observer_key != executor_key
    )

    read_attested = (
        reality.get("readAuthorityStanding") == READ_AUTHORITY_ATTESTED
        or reality.get("permissionStanding") == "READ_ONLY_VERIFIED"
    )

    decision = _live_test_account_decision(
        {
            "venue": venue,
            "readAttested": read_attested,
            "externalFinancialWriteAttempted": reality.get("externalFinancialWriteAttempted"),
            "clockPassed": clock_passed,
            "reconciliationHealthy": reconciliation_healthy,
            "observer": observer,
            "executor": executor,
            "observerAttested": observer.get("attested") is True,
            "executorAttested": executor.get("attested") is True,
            "sameCredential": same_credential,
            "credentialIdentityProven": identity_proven,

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
        "schemaVersion": 3,
        "kind": "ordivon.capital.governance.live-test-account-admission",
        "decisionImplementation": DECISION_IMPLEMENTATION,
        "venue": venue,
        "standing": standing,
        "accountAdmitted": admitted,
        "orderSendable": admitted and feasibility["feasible"],
        # Account qualification never mints a separate order authority.
        "orderSubmissionAllowed": False,
        "productionTradingAuthorized": False,
        "withdrawalAuthorized": False,
        "transferAuthorized": False,
        "credentialRoles": {
            "observerClass": observer["class"],
            "observerFundSafe": observer["fundSafe"],
            "executorClass": executor["class"],
            "executorFundSafe": executor["fundSafe"],
            "distinctCredentials": identity_proven,
        },
        "testOrderFeasibility": feasibility,
        "quoteAsset": quote_asset,
        "observedQuoteBalance": format(quote_total, "f"),
        "maxQuoteBalance": format(max_quote, "f"),
        "nonquoteNonzeroAssets": nonquote_nonzero,
        "blockingReasons": decision["blockingReasons"],
    }
