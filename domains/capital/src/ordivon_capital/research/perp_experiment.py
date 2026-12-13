"""Finite hypothesis space and causal, signed USD-M portfolio experiments."""

import hashlib
import json
from decimal import Decimal as D
from enum import StrEnum

from ordivon_capital.research.paper_hourly_policy import HOUR_MS, HourlyPaperState
from ordivon_capital.trading.usdm_protocol import SYMBOLS, require

DAY = 24 * HOUR_MS
TRAIN, VALID, HISTORY, FORWARD = 30, 44, 60, 14
UNIVERSE = sorted(SYMBOLS)
SLIP = D("0.0002")
CAPITAL = D("100")
BENCHMARK = "DIRECTIONAL_V2"


class Hypothesis(StrEnum):
    RIDGE = "RIDGE_6H"
    CHANNEL = "BREAKOUT_72H"
    REVERT = "REVERSAL_24H"
    CURRENT = BENCHMARK


class Phase(StrEnum):
    PROPOSED = "PROPOSED"
    FROZEN = "FROZEN"
    VALIDATED = "VALIDATED"
    OOS_PASSED = "OOS_PASSED"
    ELIMINATED = "ELIMINATED"
    PAPER = "PAPER"
    LIVE_REVIEW = "LIVE_REVIEW"
    LIVE_ELIGIBLE = "LIVE_ELIGIBLE"


class Action(StrEnum):
    FREEZE = "FREEZE"
    VALIDATE = "VALIDATE"
    TEST = "TEST"
    ADMIT_PAPER = "ADMIT_PAPER"
    OBSERVE_PAPER = "OBSERVE_PAPER"
    REVIEW_LIVE = "REVIEW_LIVE"


# Only transitions backed by locally computed evidence can be committed.
EDGES = {
    Phase.PROPOSED: (Action.FREEZE, (Phase.FROZEN,)),
    Phase.FROZEN: (Action.VALIDATE, (Phase.VALIDATED,)),
    Phase.VALIDATED: (Action.TEST, (Phase.ELIMINATED, Phase.OOS_PASSED)),
    Phase.OOS_PASSED: (Action.ADMIT_PAPER, (Phase.PAPER, Phase.ELIMINATED)),
    Phase.PAPER: (Action.OBSERVE_PAPER, (Phase.PAPER, Phase.ELIMINATED, Phase.LIVE_REVIEW)),
    Phase.LIVE_REVIEW: (Action.REVIEW_LIVE, (Phase.LIVE_ELIGIBLE,)),
}


def digest(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def validate_panel(panel, start, days):
    require(set(panel) == set(UNIVERSE), "UNIVERSE_MISMATCH")
    for rows in panel.values():
        require(len(rows) == days * 24, "BAR_COUNT")
        for i, (ts, op, close, funding) in enumerate(rows):
            require(
                ts == start + i * HOUR_MS
                and all(D(x).is_finite() and D(x) > 0 for x in (op, close)),
                "BAR_GAP_OR_INVALID",
            )
            if ts % (8 * HOUR_MS) == 0:
                require(funding is not None, "MISSING_FUNDING")
                t, rate, mark = funding
                require(
                    ts <= t < ts + 60000
                    and D(mark).is_finite()
                    and D(mark) > 0
                    and abs(D(rate)) < 1,
                    "INVALID_FUNDING",
                )
            else:
                require(funding is None, "FUNDING_SCHEDULE_CHANGED")


def features(prices, i):
    # At the close of i. All transforms including volatility use only this prefix.
    import numpy as np

    segment = prices[i - 168 : i + 1]
    returns = np.diff(np.log(segment))
    vol = max(float(returns.std()), 1e-7)
    return [
        *(float(returns[-k:].sum()) / (vol * k**0.5) for k in (1, 6, 24, 72, 168)),
        float(returns[-24:].std()) / vol,
        vol,
        float(segment[-1] / segment.max() - 1),
    ]


def fit(hypothesis, panel):
    if hypothesis != Hypothesis.RIDGE:
        return {}
    import numpy as np
    from sklearn.linear_model import Ridge

    out = {}
    for symbol, rows in panel.items():
        train = rows[: TRAIN * 24]
        prices = np.asarray([float(row[2]) for row in train])
        # Last label (exit open at i+8) is strictly within train.
        indices = range(168, len(train) - 8)
        x = np.asarray([features(prices, i) for i in indices])
        y = [float(train[i + 8][1]) / float(train[i + 2][1]) - 1 for i in indices]
        mu = x.mean(axis=0)
        sigma = np.maximum(x.std(axis=0), 1e-8)
        model = Ridge(alpha=len(x) / 2).fit(((x - mu) / sigma).clip(-4, 4), y)
        out[symbol] = dict(
            mean=mu.tolist(),
            scale=sigma.tolist(),
            coef=model.coef_.tolist(),
            bias=float(model.intercept_),
        )
    return out


def targets(strategy, rows, model, fee):
    if strategy == "HOLD":
        return [1] * len(rows)
    prices = [D(row[2]) for row in rows]
    if strategy == BENCHMARK:
        state = HourlyPaperState(signed=True)
        result = []
        for i, p in enumerate(prices):
            state, _ = state.step(rows[i][0] + HOUR_MS - 1, p)
            result.append(state.target // 2)
        return result
    if strategy == Hypothesis.RIDGE:
        import numpy as np

        raw = np.asarray(prices, dtype=float)
    result = []
    pos = 0
    for i, p in enumerate(prices):
        if i >= 168 and i % 6 == 5:
            if strategy == Hypothesis.RIDGE:
                x = features(raw, i)
                score = model["bias"] + sum(
                    max(-4, min(4, (a - m) / s)) * b
                    for a, m, s, b in zip(
                        x, model["mean"], model["scale"], model["coef"], strict=True
                    )
                )
                boundary = 2 * float(fee + SLIP)
                pos = int(score > boundary) - int(score < -boundary)
            elif strategy == Hypothesis.CHANNEL:
                if p > max(prices[i - 72 : i]):
                    pos = 1
                elif p < min(prices[i - 72 : i]):
                    pos = -1
                elif (pos > 0 and p < min(prices[i - 24 : i])) or (
                    pos < 0 and p > max(prices[i - 24 : i])
                ):
                    pos = 0
            elif strategy == Hypothesis.REVERT:
                window = prices[i - 23 : i + 1]
                mean = sum(window) / 24
                sigma = (sum((x - mean) ** 2 for x in window) / 24).sqrt()
                pos = int(p < mean - 2 * sigma) - int(p > mean + 2 * sigma)
            else:
                raise ValueError("UNKNOWN_HYPOTHESIS")
        result.append(pos)
    return result


def score(panel, config, strategy, models, start, end):
    # Positions are fixed signed clips. Trading at hour t uses only closes through t-2.
    # Settle boundary funding on the carried leg, before changing inventory.
    pnl = fees = slippage = carry = turnover = D(0)
    cash = peak = CAPITAL
    drawdown = D(0)
    trades = 0
    legs = {}
    log = []
    for sym in UNIVERSE:
        cfg = config[sym]
        rate = D(cfg["taker_fee"])
        size = D(cfg["lot"]) * cfg["clip_lots"] * 2
        path = targets(strategy, panel[sym][:end], models.get(sym), rate)
        legs[sym] = (D(0), D(0), size, rate, path)
    for i in range(start, end):
        for sym in UNIVERSE:
            held, prev, size, fee, path = legs[sym]
            units = held
            ts, op, close, funding = panel[sym][i]
            op, close = D(op), D(close)
            payment = -held * D(funding[1]) * D(funding[2]) if funding else D(0)
            carry += payment
            cash += payment
            next_qty = size * path[i - 2]
            pnl += held * (op - prev) + next_qty * (close - op)
            for price, change in (
                (op, next_qty - held),
                (close, -next_qty if i == end - 1 else D(0)),
            ):
                if not change:
                    continue
                value = abs(change) * price
                trades += 1
                turnover += value
                fees += value * fee
                slippage += value * SLIP
                cash -= change * price + value * (fee + SLIP)
                units += change
                log.append([ts, sym, str(change), str(price), str(value * fee), str(value * SLIP)])
            legs[sym] = (units, close, size, fee, path)
        equity = cash + sum(v[0] * v[1] for v in legs.values())
        require(
            abs(equity - (CAPITAL + pnl + carry - fees - slippage)) < D("1e-18"),
            "CASHFLOW_MISMATCH",
        )
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
    require(all(not v[0] for v in legs.values()), "UNSETTLED_EXIT")
    net = pnl + carry - fees - slippage
    return dict(
        netUSDT=str(net),
        grossUSDT=str(pnl),
        feesUSDT=str(fees),
        slippageUSDT=str(slippage),
        fundingUSDT=str(carry),
        turnoverUSDT=str(turnover),
        trades=trades,
        maxDrawdown=str(drawdown.quantize(D("0.00000001"))),
        stressedNetUSDT=str(net - fees - slippage),
        tradeDigest=digest(log),
    )


def evaluate(panel, config, strategy, model, left, right):
    def run(name):
        return score(panel, config, name, model, left * 24, right * 24)

    current = run(BENCHMARK)
    return dict(
        candidate=current if strategy == BENCHMARK else run(strategy),
        directional=current,
        hold=run("HOLD"),
        startMs=panel[UNIVERSE[0]][left * 24][0],
        endMs=panel[UNIVERSE[0]][right * 24 - 1][0] + HOUR_MS - 1,
    )


def verdict(validation, test):
    candidate = test["candidate"]
    reasons = []
    if D(validation["candidate"]["netUSDT"]) <= 0:
        reasons.append("VALIDATION_NONPOSITIVE")
    if not candidate["trades"]:
        reasons.append("NO_TRADES")
    if D(candidate["netUSDT"]) <= 0:
        reasons.append("NET_NONPOSITIVE")
    if D(candidate["stressedNetUSDT"]) <= 0:
        reasons.append("DOUBLE_COST_FAILURE")
    if D(candidate["netUSDT"]) <= D(test["hold"]["netUSDT"]):
        reasons.append("HOLD_NOT_BEATEN")
    if D(candidate["netUSDT"]) < D(test["directional"]["netUSDT"]):
        reasons.append("BELOW_DIRECTIONAL")
    return reasons


def replay(history, config, strategy, model):
    train = {k: v[: TRAIN * 24] for k, v in history.items()}
    require(digest(fit(strategy, train)) == digest(model), "MODEL_REPLAY_MISMATCH")
    return [
        evaluate({k: v[: b * 24] for k, v in history.items()}, config, strategy, model, a, b)
        for a, b in [(TRAIN, VALID), (VALID, HISTORY)]
    ]
