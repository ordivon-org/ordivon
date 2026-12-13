"""Read-only projection of the owner policy for Paper and external financial effects."""

import json
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel


class EffectPolicy(BaseModel):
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
    from ordivon_capital.governance.policy_decision import evaluate_execution_policy
    from ordivon_capital.trading.binance_key_permission import account_binding

    account_binding(root)

    p = json.loads((root / "config/live_test_account_policy.json").read_text())
    governance = evaluate_execution_policy(root, root / "config/execution_policy.json")
    try:
        clock = json.loads(
            subprocess.check_output(
                ["/usr/bin/bash", str(root / "scripts/check-clock-quality-gate")],
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
        )
        timing = "FRESH" if clock["privateExecutionTimingAllowed"] is True else "RECHECK_REQUIRED"
    except ValueError, KeyError, OSError, subprocess.SubprocessError:
        timing = "UNKNOWN"
    return EffectPolicy(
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
