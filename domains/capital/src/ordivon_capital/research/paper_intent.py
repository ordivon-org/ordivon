"""Only disclose an executable strategy projection when the frozen engine is known."""

from decimal import Decimal
from typing import Literal, TypedDict

from ordivon_capital.research import experiment_rules as rules
from ordivon_capital.research.paper_hourly_policy import WINDOW
from ordivon_capital.research.perp_experiment import (
    FORWARD,
    HISTORY,
    TRAIN,
    VALID,
    Hypothesis,
    digest,
)
from ordivon_capital.research.strategy_program import Program


class Instrument(TypedDict):
    takerFee: str
    size: str


class Reversal(TypedDict):
    family: Literal["REVERSAL_24H"]
    windowHours: int
    rebalanceHours: int
    longBelowSigma: int
    shortAboveSigma: int
    sigmaDDoF: Literal[0]
    includeSignalClose: Literal[True]
    insideBand: Literal["FLAT_AT_REBALANCE"]


class Directional(TypedDict):
    family: Literal["DIRECTIONAL_V2"]
    momentumHours: list[int]
    long: Literal["ALL_POSITIVE"]
    short: Literal["ALL_NEGATIVE"]
    onDisagreement: Literal["FLAT_AT_REBALANCE"]
    riskExitFraction: str
    riskLookbackHours: int
    reentryExtremeTolerance: str
    rebalanceHours: int


class Breakout(TypedDict):
    family: Literal["BREAKOUT_72H"]
    channelHours: int
    exitChannelHours: int
    rebalanceHours: int


class Ridge(TypedDict):
    family: Literal["RIDGE_6H"]
    trainOnly: Literal[True]
    labelHours: int
    threshold: Literal["ROUND_TRIP_COST"]
    rebalanceHours: int


class Windows(TypedDict):
    train: int
    validation: int
    historicalOOS: int
    forward: int


class Stress(TypedDict):
    fees: Literal[2]
    slippage: Literal[2]
    funding: Literal[1]


class Formula(TypedDict):
    family: Literal["PROGRAM_V1"]
    program: Program
    programDigest: str
    firstEligibleIndex: int


class Intent(TypedDict):
    stressMultipliers: Stress
    directionalBenchmark: Directional
    contractDigest: str
    cutExclusiveMs: int
    signal: Reversal | Directional | Breakout | Ridge | Formula
    instruments: dict[str, Instrument]
    windowsDays: Windows
    gates: list[rules.Gate]
    slippagePerSide: str
    funding: Literal["CARRIED_BEFORE_REBALANCE"]
    executionLagBars: int
    windowExit: Literal["FINAL_CLOSE"]
    metricsTradesUnit: Literal["NONZERO_QUANTITY_CHANGE"]
    ledgerTradeCountUnit: Literal["CLOSED_ROUND_TRIP"]
    historicalScope: Literal["EXPLORATORY"]
    paperMode: Literal["FORWARD_BAR_SIMULATION"]


def signal(family: Hypothesis):
    match family:
        case Hypothesis.REVERT:
            return Reversal(
                family="REVERSAL_24H",
                windowHours=rules.REVERSAL_WINDOW,
                rebalanceHours=rules.REBALANCE_HOURS,
                longBelowSigma=-rules.REVERSAL_SIGMA,
                shortAboveSigma=rules.REVERSAL_SIGMA,
                sigmaDDoF=0,
                includeSignalClose=True,
                insideBand="FLAT_AT_REBALANCE",
            )
        case Hypothesis.CURRENT:
            return Directional(
                family="DIRECTIONAL_V2",
                momentumHours=[24, WINDOW - 1],
                long="ALL_POSITIVE",
                short="ALL_NEGATIVE",
                riskExitFraction="0.03",
                onDisagreement="FLAT_AT_REBALANCE",
                riskLookbackHours=24,
                reentryExtremeTolerance="0.01",
                rebalanceHours=24,
            )
        case Hypothesis.CHANNEL:
            return Breakout(
                family="BREAKOUT_72H",
                channelHours=rules.CHANNEL_ENTRY,
                exitChannelHours=rules.CHANNEL_EXIT,
                rebalanceHours=rules.REBALANCE_HOURS,
            )
        case Hypothesis.RIDGE:
            return Ridge(
                family="RIDGE_6H",
                trainOnly=True,
                labelHours=6,
                threshold="ROUND_TRIP_COST",
                rebalanceHours=rules.REBALANCE_HOURS,
            )
    raise ValueError("UNKNOWN_HYPOTHESIS")


def intent(spec: dict) -> Intent:
    contract = spec["contract"]
    instruments = {
        s: Instrument(
            takerFee=c["taker_fee"],
            size=str(Decimal(c["lot"]) * c["clip_lots"] * rules.CLIP_MULTIPLIER),
        )
        for s, c in contract["configs"].items()
    }
    if spec["hypothesis"] == Hypothesis.PROGRAM:
        from ordivon_capital.research.strategy_program import warmup

        rule = Formula(
            family="PROGRAM_V1",
            program=spec["program"],
            programDigest=spec["programDigest"],
            firstEligibleIndex=warmup(spec["program"]),
        )
    else:
        rule = signal(Hypothesis(spec["hypothesis"]))
    return Intent(
        stressMultipliers=Stress(fees=2, slippage=2, funding=1),
        directionalBenchmark=signal(Hypothesis.CURRENT),
        contractDigest=digest(contract),
        cutExclusiveMs=spec["cut"],
        signal=rule,
        instruments=instruments,
        windowsDays=Windows(
            train=TRAIN, validation=VALID - TRAIN, historicalOOS=HISTORY - VALID, forward=FORWARD
        ),
        gates=list(rules.GATES),
        slippagePerSide=contract["slippage"],
        funding="CARRIED_BEFORE_REBALANCE",
        executionLagBars=rules.SIGNAL_LAG,
        windowExit="FINAL_CLOSE",
        metricsTradesUnit="NONZERO_QUANTITY_CHANGE",
        ledgerTradeCountUnit="CLOSED_ROUND_TRIP",
        historicalScope="EXPLORATORY",
        paperMode="FORWARD_BAR_SIMULATION",
    )
