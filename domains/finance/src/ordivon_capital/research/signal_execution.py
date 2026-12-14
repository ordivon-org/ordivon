"""Projection of a verified, closed Paper signal onto a prospective visible-book IOC."""

import re
from decimal import Decimal as D
from decimal import DecimalException, localcontext
from typing import Literal, TypedDict

from ordivon_capital.research import experiment_rules as rules
from ordivon_capital.research import freeze_evidence
from ordivon_capital.research import perp_experiment as market
from ordivon_capital.research.opportunity_execution import Plan, plan
from ordivon_capital.trading.usdm_protocol import require


class Config(TypedDict):
    symbol: str
    entry_ms: int
    exit_ms: int
    entry_limit: str
    exit_limit: str
    planned_risk_usdt: str
    latency_ms: int
    depth_fraction: str
    max_gap_ms: int


Config.__pydantic_config__ = {"extra": "forbid", "strict": True}


class Decision(TypedDict):
    state: Literal["BLOCKED", "READY"]
    reason: str | None
    signal: int
    signalCloseMs: int
    binding: str
    plan: Plan | None


def _end(spec: dict, panel: dict) -> int:
    cut = spec["cut"]
    require(
        type(cut) is int and cut >= market.HISTORY * market.DAY and cut % market.DAY == 0,
        "INVALID_CUT",
    )
    days, partial = divmod(len(panel[market.UNIVERSE[0]]), 24)
    # The first post-cut day precedes Paper admission and is warm-up only.
    require(
        not partial and 2 <= days - market.HISTORY <= market.FORWARD + 1, "FORWARD_DAY_REQUIRED"
    )
    start = cut - market.HISTORY * market.DAY
    freeze_evidence._check_shapes(panel)
    market.validate_panel(panel, start, days)
    return start + days * market.DAY


def _targets(spec: dict, panel: dict, model: dict) -> dict[str, int]:
    contract = spec["contract"]
    require(market.digest(contract) == spec["contractDigest"], "CONTRACT_MISMATCH")
    family = market.Hypothesis(spec["hypothesis"])
    if family == market.Hypothesis.PROGRAM:
        strategy = spec["program"]
        require(market.digest(strategy) == spec["programDigest"], "PROGRAM_MISMATCH")
    else:
        require("program" not in spec and "programDigest" not in spec, "PROGRAM_MISMATCH")
        strategy = family
    require(
        isinstance(model, dict)
        and (
            set(model) == set(market.UNIVERSE) if family == market.Hypothesis.RIDGE else not model
        ),
        "INVALID_SIGNAL_MODEL",
    )
    result = {}
    for symbol in market.UNIVERSE:
        product = contract["configs"][symbol]
        require(product["symbol"] == symbol, "PRODUCT_MISMATCH")
        path = market.targets(strategy, panel[symbol], model.get(symbol), D(product["taker_fee"]))
        require(
            len(path) == len(panel[symbol]) and type(path[-1]) is int and path[-1] in (-1, 0, 1),
            "INVALID_SIGNAL",
        )
        result[symbol] = path[-1]
    return result


def signals(spec: dict, panel: dict, model: dict) -> dict[str, int]:
    _end(spec, panel)
    return _targets(spec, panel, model)


def window(close_ms: int) -> tuple[int, int]:
    require(
        type(close_ms) is int and close_ms > 0 and (close_ms + 1) % market.HOUR_MS == 0,
        "INVALID_SIGNAL_CLOSE",
    )
    first = close_ms + 1 + (rules.SIGNAL_LAG - 1) * market.HOUR_MS
    return first, first + market.HOUR_MS


def derive(
    spec: dict, experiment: str, receipt: str, panel: dict, model: dict, config: Config, now_ms: int
) -> Decision:
    signal = close = 0
    binding = market.digest(["signal.ioc.v1", "INVALID_INPUT"])
    try:
        # The binding names the immutable request even if its registration window expires.
        binding = market.digest(
            [
                "signal.ioc.v1",
                experiment,
                receipt,
                spec,
                panel,
                model,
                config,
                rules.SIGNAL_LAG,
                rules.CLIP_MULTIPLIER,
            ]
        )
        require(market.digest(spec) == experiment, "EXPERIMENT_MISMATCH")
        require(
            isinstance(receipt, str) and re.fullmatch("[a-f0-9]{64}", receipt), "INVALID_RECEIPT"
        )
        require(
            isinstance(config, dict) and set(config) == Config.__required_keys__,
            "INVALID_SIGNAL_CONFIG",
        )
        symbol = config["symbol"]
        require(symbol in market.UNIVERSE, "UNSUPPORTED_SYMBOL")
        require(type(now_ms) is int and now_ms >= 0, "INVALID_CLOCK")
        end = _end(spec, panel)
        close = end - 1
        require(now_ms >= end, "SIGNAL_NOT_CLOSED")
        start, stop = window(close)
        require(now_ms < stop, "SIGNAL_WINDOW_EXPIRED")
        signal = _targets(spec, panel, model)[symbol]
        require(signal, "FLAT_SIGNAL")
        product = spec["contract"]["configs"][symbol]
        clips = product["clip_lots"]
        require(
            type(clips) is int and clips > 0 and isinstance(product["lot"], str),
            "INVALID_PRODUCT_SIZE",
        )
        with localcontext(prec=72):
            quantity = D(product["lot"]) * clips * rules.CLIP_MULTIPLIER
            terms = plan(
                experiment=experiment,
                side="LONG" if signal > 0 else "SHORT",
                quantity=format(quantity, "f"),
                **config,
            )
        require(terms["entry_ms"] > now_ms, "PAST_DECISION")
        require(
            terms["entry_ms"] >= start
            and terms["exit_ms"] + terms["latency_ms"] + terms["max_gap_ms"] < stop,
            "OUTSIDE_SIGNAL_WINDOW",
        )
    except (DecimalException, KeyError, AttributeError, IndexError, TypeError, ValueError) as exc:
        reason = str(exc)
        if not isinstance(exc, ValueError) or not re.fullmatch("[A-Z_]{3,64}", reason):
            reason = "INVALID_SIGNAL_INPUT"
        return Decision(
            state="BLOCKED",
            reason=reason,
            signal=signal,
            signalCloseMs=close,
            binding=binding,
            plan=None,
        )
    return Decision(
        state="READY", reason=None, signal=signal, signalCloseMs=close, binding=binding, plan=terms
    )
