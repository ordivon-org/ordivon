"""A second interpreter and event-level cash ledger over frozen inputs."""

import hashlib
import json
import math
from decimal import Context, localcontext
from decimal import Decimal as D
from typing import Literal, TypedDict


class OracleResult(TypedDict):
    matched: bool
    scope: Literal["FULL", "FROZEN_MODEL", "UNSUPPORTED"]
    digest: str | None


def _hash(obj):
    text = json.dumps(obj, separators=(",", ":"), sort_keys=True, allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def _check(ok, tag):
    if not ok:
        raise ValueError("INDEPENDENT_" + tag)


def _amount(value):
    _check(isinstance(value, str), "DECIMAL")
    n = D(value)
    _check(n.is_finite(), "DECIMAL")
    return n


def _bounds(spec, metrics):
    day = 86_400_000
    cut = spec["cut"]
    first, last = metrics["startMs"], metrics["endMs"]
    _check(all(type(x) is int for x in (first, last, cut)), "WINDOW")
    origin = cut - 60 * day
    _check(origin >= 0 and not (origin % day or first % day or (last + 1) % day), "WINDOW")
    a, b = (first - origin) // day, (last + 1 - origin) // day
    _check((a, b) in ((30, 44), (44, 60)) or a == 61 and 61 < b <= 75, "WINDOW")
    return origin, a * 24, b * 24


def _prefix(rows, origin, stop):
    _check(len(rows) >= stop, "SHORT_PREFIX")
    result = []
    for i in range(stop):
        timestamp, op, close, f = rows[i]
        _check(type(timestamp) is int and timestamp == origin + i * 3_600_000, "CLOCK")
        opening, closing = _amount(op), _amount(close)
        _check(min(opening, closing) > 0, "PRICE")
        if i % 8 == 0:
            _check(
                f is not None
                and len(f) == 3
                and type(f[0]) is int
                and timestamp <= f[0] < timestamp + 60_000,
                "FUNDING_TIME",
            )
            rate, mark = _amount(f[1]), _amount(f[2])
            _check(abs(rate) < 1 and mark > 0, "FUNDING_AMOUNT")
            carry = rate * mark
        else:
            _check(f is None, "FUNDING_TIME")
            carry = D(0)
        result.append((timestamp, opening, closing, carry))
    return result


def _integer_prices(prices):
    # One common exact scale. All order and z predicates are scale invariant.
    fractions = [value.as_integer_ratio() for value in prices]
    scale = math.lcm(*(q for _, q in fractions))
    return [p * (scale // q) for p, q in fractions]


def _outlier(window, sigma):
    n = len(window)
    if sigma * sigma >= n - 1:
        return 0
    # Sum of deviations from the latest close avoids a rounded square root.
    gaps = [window[-1] - p for p in window]
    offset = sum(gaps)
    scatter = n * sum(x * x for x in gaps) - offset * offset
    if offset * offset <= sigma * sigma * scatter:
        return 0
    return 1 if offset > 0 else -1


def _predicate(code):
    _check(type(code) is list and 1 <= len(code) <= 32, "EXPRESSION")
    tokens = iter(reversed(code))

    def parse():
        token = next(tokens)
        name = token["op"]
        if name in ("AND", "OR", "NOT"):
            _check(set(token) == {"op"}, "CONNECTIVE")
            right, r = parse()
            if name == "NOT":
                return (lambda p, i: not right(p, i)), r
            left, l = parse()
            if name == "AND":
                return (lambda p, i: left(p, i) and right(p, i)), max(l, r)
            return (lambda p, i: left(p, i) or right(p, i)), max(l, r)
        h = token["hours"]
        _check(type(h) is int and 1 <= h <= 168, "LOOKBACK")
        if name in ("Z_ABOVE", "Z_BELOW"):
            k = token["sigma"]
            _check(
                set(token) == {"op", "hours", "sigma"} and type(k) is int and k > 0 and h >= 2,
                "SIGMA",
            )
            sign = 1 if name == "Z_ABOVE" else -1
            return (lambda p, i: _outlier(p[i + 1 - h : i + 1], k) == sign), h - 1
        _check(set(token) == {"op", "hours"}, "OPERAND")
        comparisons = {
            "ABOVE": lambda p, i: p[i] > p[i - h],
            "BELOW": lambda p, i: p[i] < p[i - h],
            "BREAK_HIGH": lambda p, i: p[i] > max(p[i - h : i]),
            "BREAK_LOW": lambda p, i: p[i] < min(p[i - h : i]),
        }
        return comparisons[name], h

    result = parse()
    _check(not list(tokens), "STACK")
    return result


def _program(program, prices):
    _check(
        set(program) == {"version", "conflict", "neutral", "rebalanceHours", "long", "short"},
        "PROGRAM",
    )
    step = program["rebalanceHours"]
    _check(
        type(program["version"]) is int
        and program["version"] == 1
        and program["conflict"] == "FLAT"
        and program["neutral"] in ("HOLD", "FLAT")
        and type(step) is int
        and 1 <= step <= 24,
        "PROGRAM",
    )
    buy, b = _predicate(program["long"])
    sell, s = _predicate(program["short"])
    prices = _integer_prices(prices)
    position = 0
    for i in range(len(prices)):
        if i >= max(b, s) and (i + 1) % step == 0:
            long, short = buy(prices, i), sell(prices, i)
            if long or short or program["neutral"] == "FLAT":
                position = int(long) - int(short)
        yield position


def _direction(prices):
    held = 0
    paused = False
    for i, close in enumerate(prices):
        if i >= 168:
            window = prices[i - 23 : i + 1]
            hi, lo = max(window), min(window)
            if (held == 1 and 100 * close <= 97 * hi) or (held == -1 and 100 * close >= 103 * lo):
                paused = True
                held = 0
            elif i % 24 == 0:
                upper = max(prices[i - 24], prices[i - 168])
                lower = min(prices[i - 24], prices[i - 168])
                if close > upper and (not paused or 100 * close >= 99 * hi):
                    held, paused = 1, False
                elif close < lower and (not paused or 100 * close <= 101 * lo):
                    held, paused = -1, False
                else:
                    held = 0
        yield held


def _ridge(window, params, cost):
    vals = list(map(float, window))
    returns = [math.log(b) - math.log(a) for a, b in zip(vals, vals[1:])]

    def deviation(xs):
        center = math.fsum(xs) / len(xs)
        return math.sqrt(math.fsum((x - center) ** 2 for x in xs) / len(xs))

    vol = max(1e-7, deviation(returns))
    features = [math.fsum(returns[-h:]) / (vol * math.sqrt(h)) for h in (1, 6, 24, 72, 168)]
    features.extend((deviation(returns[-24:]) / vol, vol, vals[-1] / max(vals) - 1))
    terms = [params["bias"]]
    for x, mean, scale, w in zip(
        features, params["mean"], params["scale"], params["coef"], strict=True
    ):
        _check(scale > 0, "SCALE")
        terms.append(w * min(4.0, max(-4.0, (x - mean) / scale)))
    score = math.fsum(terms)
    _check(math.isfinite(score), "MODEL_SCORE")
    return (1 if score > 0 else -1) if abs(score) > float(cost * 2) else 0


def _positions(family, program, prices, params, cost):
    if family == "HOLD":
        return [1] * len(prices)
    if family == "DIRECTIONAL_V2":
        return list(_direction(prices))
    if family == "PROGRAM_V1":
        return list(_program(program, prices))
    _check(family in ("BREAKOUT_72H", "REVERSAL_24H", "RIDGE_6H"), "FAMILY")
    if family == "REVERSAL_24H":
        prices = _integer_prices(prices)
    result = [0] * len(prices)
    held = 0
    for i in range(173, len(prices), 6):
        if family == "RIDGE_6H":
            held = _ridge(prices[i - 168 : i + 1], params, cost)
        elif family == "REVERSAL_24H":
            held = -_outlier(prices[i - 23 : i + 1], 2)
        else:
            prior = prices[i - 72 : i]
            current = prices[i]
            if current > max(prior):
                held = 1
            elif current < min(prior):
                held = -1
            elif (held == 1 and current < min(prior[-24:])) or (
                held == -1 and current > max(prior[-24:])
            ):
                held = 0
        result[i : i + 6] = [held] * min(6, len(prices) - i)
    return result


def _ledger(family, spec, bars, model, start, stop):
    # Per-symbol cash trajectories are combined only at a common UTC close.
    trajectory = [D(100)] * (stop - start)
    trading_cash = fees = slip = flow = funding = D(0)
    tape = []
    spread = _amount(spec["contract"]["slippage"])
    _check(spread >= 0, "SLIPPAGE")
    for symbol, rows in bars.items():
        cfg = spec["contract"]["configs"][symbol]
        unit = _amount(cfg["lot"])
        commission = _amount(cfg["taker_fee"])
        _check(
            cfg["symbol"] == symbol
            and type(cfg["clip_lots"]) is int
            and cfg["clip_lots"] > 0
            and unit > 0
            and commission >= 0,
            "PRODUCT",
        )
        scale = unit * (2 * cfg["clip_lots"])
        positions = _positions(
            family,
            spec.get("program"),
            [r[2] for r in rows],
            model.get(symbol),
            commission + spread,
        )
        balance = held = D(0)
        for i in range(start, stop):
            stamp, opening, close, carry = rows[i]
            paid = held * carry
            funding -= paid
            balance -= paid
            wanted = positions[i - 2] * scale
            fills = [(opening, wanted)]
            if i + 1 == stop:
                fills.append((close, D(0)))
            for price, goal in fills:
                if goal == held:
                    continue
                delta = goal - held
                held = goal
                cash = -delta * price
                value = abs(cash)
                fee = value * commission
                impact = value * spread
                trading_cash += cash
                fees += fee
                slip += impact
                flow += value
                balance += cash - fee - impact
                tape.append([stamp, symbol, str(delta), str(price), str(fee), str(impact)])
            trajectory[i - start] += balance + held * close
        _check(held == 0, "INVENTORY")
    peak = D(100)
    worst = D(0)
    for equity in trajectory:
        peak = max(peak, equity)
        worst = max(worst, (peak - equity) / peak)
    net = trajectory[-1] - 100
    _check(net == trading_cash + funding - fees - slip, "UNBALANCED")
    tape.sort(key=lambda change: (change[0], change[1]))
    return dict(
        netUSDT=net,
        grossUSDT=trading_cash,
        feesUSDT=fees,
        slippageUSDT=slip,
        fundingUSDT=funding,
        turnoverUSDT=flow,
        trades=len(tape),
        stressedNetUSDT=net - (fees + slip),
        maxDrawdown=worst.quantize(D("0.00000001")),
        tradeDigest=_hash(tape),
    )


def _verify(spec, panel, metrics, model):
    family = spec["hypothesis"]
    benchmark = "DIRECTIONAL_V2"
    roles = dict(candidate=family, hold="HOLD", directional=benchmark)
    _check(set(metrics) == {"startMs", "endMs", *roles}, "EVALUATION")
    origin, start, stop = _bounds(spec, metrics)
    bars = _validated(spec, panel, model, origin, stop)
    return _compare(spec, panel, bars, model, start, stop, metrics, roles)


def _validated(spec, panel, model, origin, stop):
    family = spec["hypothesis"]
    spec_symbols = spec["contract"]["universe"]
    _check(
        sorted(panel) == spec_symbols == sorted(spec["contract"]["configs"]) and len(panel) > 0,
        "SYMBOLS",
    )
    _check((set(model) == set(panel)) if family == "RIDGE_6H" else model == {}, "MODEL")
    return {symbol: _prefix(panel[symbol], origin, stop) for symbol in spec_symbols}


def _compare(spec, panel, bars, model, start, stop, metrics, roles):
    family = spec["hypothesis"]
    results = {}
    for role, f in roles.items():
        if f not in results:
            results[f] = _ledger(f, spec, bars, model, start, stop)
        expected = results[f]
        received = metrics[role]
        _check(set(expected) == set(received), "FIELDS")
        for field, value in expected.items():
            reported = received[field]
            if isinstance(value, D):
                equal = _amount(reported) == value
            else:
                equal = type(reported) is type(value) and reported == value
            _check(equal, "METRIC_MISMATCH")
    scope = "FROZEN_MODEL" if family == "RIDGE_6H" else "FULL"
    prefix = {s: panel[s][:stop] for s in bars}
    witness = _hash(["finance.oracle.v1", scope, spec, model, prefix, metrics])
    return OracleResult(matched=True, scope=scope, digest=witness)


def _latest(spec, panel, model):
    day = 86_400_000
    count = len(next(iter(panel.values())))
    _check(
        62 * 24 <= count <= 75 * 24
        and count % 24 == 0
        and all(len(v) == count for v in panel.values()),
        "FORWARD_LENGTH",
    )
    origin = spec["cut"] - 60 * day
    _check(type(origin) is int and origin >= 0 and origin % day == 0, "WINDOW")
    bars = _validated(spec, panel, model, origin, count)
    slip = _amount(spec["contract"]["slippage"])
    result = {}
    for symbol, rows in bars.items():
        cfg = spec["contract"]["configs"][symbol]
        fee = _amount(cfg["taker_fee"])
        _check(cfg["symbol"] == symbol and fee >= 0 and slip >= 0, "PRODUCT")
        result[symbol] = _positions(
            spec["hypothesis"],
            spec.get("program"),
            [r[2] for r in rows],
            model.get(symbol),
            fee + slip,
        )[-1]
    return result


def _checked(fn, *args):
    try:
        with localcontext(Context(prec=72)):
            return fn(*args)
    except ValueError as exc:
        if str(exc).startswith("INDEPENDENT_"):
            raise
        raise ValueError("INDEPENDENT_INPUT") from None
    except LookupError, ArithmeticError, StopIteration, TypeError, AttributeError:
        raise ValueError("INDEPENDENT_INPUT") from None


def verify(spec: dict, panel: dict, metrics: dict, model: dict) -> OracleResult:
    return _checked(_verify, spec, panel, metrics, model)


def latest_signals(spec: dict, panel: dict, model: dict) -> dict[str, int]:
    return _checked(_latest, spec, panel, model)
