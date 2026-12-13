"""Read-only projection of the owner policy for Paper and external financial effects."""

import json
from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel


@cache
def current_clock():
    from ordivon_capital.governance.session_clock import SessionClock

    return SessionClock()


class SourceTime(BaseModel):
    rttMs: int
    offsetMinMs: int
    offsetMaxMs: int
    ageMs: int


class ClockEvidence(BaseModel):
    standing: Literal["FRESH", "RECHECK_REQUIRED"]
    observedAtMs: int
    hostHealthy: bool
    sources: dict[str, SourceTime]
    privateExecutionTimingAllowed: bool
    overallPrivateExecutionAllowed: Literal[False]


def finance_clock_refresh() -> ClockEvidence:
    """Measure both exchange clocks and host synchronization for this process only."""
    clock = current_clock()
    clock.refresh()
    return ClockEvidence(**clock.evidence)


class UsdmPolicy(BaseModel):
    executionLane: Literal["LIVE", "NON_LIVE"]
    orderSubmissionAdmission: Literal["ADMITTED", "NOT_ADMITTED"]
    account: Literal["binance-primary"] = "binance-primary"
    symbols: list[str]
    orderType: Literal["HEDGE_LIMIT_IOC"] = "HEDGE_LIMIT_IOC"
    initialRiskUSDT: str
    reinvestment: Literal["CLOSED_NET_ONLY"] = "CLOSED_NET_ONLY"
    transferAuthorized: Literal[False] = False
    withdrawalAuthorized: Literal[False] = False


class EffectPolicy(BaseModel):
    binanceUsdm: UsdmPolicy
    spotPaperStream: str
    paperEffect: Literal["SIMULATED_ONLY"]
    sessionClock: Literal["FRESH", "RECHECK_REQUIRED", "UNKNOWN"]
    executionLane: str
    externalWritePolicyStanding: str
    paperLaneAdmitted: bool
    providerWriterBound: bool
    effectVerifier: str
    binanceAccountBinding: Literal["SHARED"]
    transferAuthorized: bool
    withdrawalAuthorized: bool
    generalOrderAdmission: str
    standingCapQuote: str
    nonMatchingValidationAuthorized: bool
    accountEvidence: Literal["SIGNED_ON_DEMAND_15_MINUTES"] = "SIGNED_ON_DEMAND_15_MINUTES"
    catalogEvidence: Literal["MARKET_METADATA_ONLY"] = "MARKET_METADATA_ONLY"
    precheckEffect: Literal["NON_MATCHING"] = "NON_MATCHING"


def effect_policy(root: Path) -> EffectPolicy:
    from ordivon_capital.governance.policy_decision import evaluate_execution_policy, usdm_cap
    from ordivon_capital.trading.binance_key_permission import account_binding
    from ordivon_capital.trading.usdm_protocol import SYMBOLS

    cap = usdm_cap(root, account_binding(root), SYMBOLS)

    p = json.loads((root / "config/live_test_account_policy.json").read_text())
    governance = evaluate_execution_policy(root, root / "config/execution_policy.json")
    timing = "FRESH" if current_clock().valid() else "RECHECK_REQUIRED"
    return EffectPolicy(
        binanceUsdm=UsdmPolicy(
            executionLane="LIVE" if cap else "NON_LIVE",
            orderSubmissionAdmission="ADMITTED" if cap else "NOT_ADMITTED",
            symbols=sorted(SYMBOLS),
            initialRiskUSDT=str(cap),
        ),
        sessionClock=timing,
        spotPaperStream="finance-eth-spot-hourly-v1",
        paperEffect="SIMULATED_ONLY",
        executionLane=governance["currentLane"],
        externalWritePolicyStanding=governance["externalWritePolicyStanding"],
        paperLaneAdmitted=governance["allowNonLive"],
        providerWriterBound=governance["providerWriteCapabilityBound"],
        effectVerifier=governance["externalWriteVerifier"],
        binanceAccountBinding="SHARED",
        transferAuthorized=p["transferAuthorized"],
        withdrawalAuthorized=p["withdrawalAuthorized"],
        generalOrderAdmission=p["orderSubmissionAdmission"],
        standingCapQuote=p["maxTestNotionalQuote"],
        nonMatchingValidationAuthorized=p["canaryModes"]["nonMatchingValidation"]["authorized"],
    )
