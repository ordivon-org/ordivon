"""Read-only projection of the owner policy for Paper and external financial effects."""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel


class EffectPolicy(BaseModel):
    paperStrategy: str
    paperEffect: Literal["SIMULATED_ONLY"]
    executionLane: str
    externalWritePolicyStanding: str
    paperLaneAdmitted: bool
    providerWriterBound: bool
    effectVerifier: str
    executorBindingStanding: str
    generalOrderAdmission: str
    standingCapQuote: str
    nonMatchingValidationAuthorized: bool
    smokeSymbols: list[str]
    smokeScope: str
    smokeMaxQuote: str
    accountEvidence: Literal["SIGNED_ON_DEMAND_15_MINUTES"] = "SIGNED_ON_DEMAND_15_MINUTES"
    catalogEvidence: Literal["MARKET_METADATA_ONLY"] = "MARKET_METADATA_ONLY"
    precheckEffect: Literal["NON_MATCHING"] = "NON_MATCHING"


def effect_policy(root: Path) -> EffectPolicy:
    from ordivon_capital.governance.policy_decision import evaluate_execution_policy

    p = json.loads((root / "config/live_test_account_policy.json").read_text())
    governance = evaluate_execution_policy(root, root / "config/execution_policy.json")
    smoke = p["canaryModes"]["liveSmokeTest"]
    return EffectPolicy(
        paperStrategy="finance-eth-spot-hourly-v1",
        paperEffect="SIMULATED_ONLY",
        executionLane=governance["currentLane"],
        externalWritePolicyStanding=governance["externalWritePolicyStanding"],
        paperLaneAdmitted=governance["allowNonLive"],
        providerWriterBound=governance["providerWriteCapabilityBound"],
        effectVerifier=governance["externalWriteVerifier"],
        executorBindingStanding=(
            "DECLARED_PATH"
            if p["venues"]["BINANCE"]["executorCredentialBinding"].startswith("/")
            else p["venues"]["BINANCE"]["executorCredentialBinding"]
        ),
        generalOrderAdmission=p["orderSubmissionAdmission"],
        standingCapQuote=p["maxTestNotionalQuote"],
        nonMatchingValidationAuthorized=p["canaryModes"]["nonMatchingValidation"]["authorized"],
        smokeSymbols=smoke["allowedSymbols"] if smoke["authorized"] else [],
        smokeScope=smoke["scope"],
        smokeMaxQuote=smoke["maxNotionalQuote"],
    )
