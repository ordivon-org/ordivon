"""Second implementation of the 24h reversal signal and cash ledger. No simulator dependency."""

from decimal import Decimal, localcontext
from fractions import Fraction as F

from ordivon_capital.trading.usdm_protocol import require


def decimal(value):
    with localcontext() as ctx:
        ctx.prec = 60
        return format(Decimal(value.numerator) / Decimal(value.denominator), "f")


def audit_reversal(spec, data, metrics):
    record = metrics["candidate"]
    require(
        spec["hypothesis"] == "REVERSAL_24H" and set(data) == set(spec["contract"]["configs"]),
        "AUDIT_INPUT_MISMATCH",
    )
    times = [r[0] for r in next(iter(data.values()))]
    a = times.index(metrics["startMs"])
    b = times.index(metrics["endMs"] + 1 - 3600000) + 1
    require(
        168 < a < b and all([r[0] for r in rows] == times for rows in data.values()),
        "AUDIT_ALIGNMENT",
    )
    series = [F(0)] * (b - a)
    legs = {}
    for symbol, bars in data.items():
        prices = [F(r[2]) for r in bars]
        cfg = spec["contract"]["configs"][symbol]
        lot = 2 * cfg["clip_lots"] * F(cfg["lot"])
        fee = F(cfg["taker_fee"])
        slip = F(spec["contract"]["slippage"])
        turnover = net = fees = slippage = funding = gross = F(0)
        pos = 0
        trades = 0
        for t in range(a, b):
            stamp, op, close, f = bars[t]
            op, close = F(op), F(close)
            # Latest sixth hour close available with the required one-hour delay.
            j = ((t - 1) // 6) * 6
            sample = prices[j - 24 : j]
            mu = sum(sample) / 24
            diff = sample[-1] - mu
            var = sum((x - mu) ** 2 for x in sample) / 24
            dest = 0 if diff * diff <= 4 * var else -lot if diff > 0 else lot
            trade = abs(dest - pos) * op
            trades += int(dest != pos)
            if t == b - 1:
                trade += abs(dest) * close
                trades += int(dest != 0)
            funding_cost = pos * F(f[1]) * F(f[2]) if f else 0
            price_gain = (op - prices[t - 1]) * pos + (close - op) * dest
            step = price_gain - trade * (fee + slip) - funding_cost
            series[t - a] += step
            turnover += trade
            net += step
            gross += price_gain
            funding -= funding_cost
            fees += trade * fee
            slippage += trade * slip
            pos = dest
        legs[symbol] = dict(
            turnoverUSDT=turnover,
            netUSDT=net,
            grossUSDT=gross,
            feesUSDT=fees,
            slippageUSDT=slippage,
            fundingUSDT=funding,
            trades=trades,
        )
    wealth = peak = F(100)
    drawdown = F(0)
    for r in series:
        wealth += r
        peak = max(peak, wealth)
        drawdown = max(drawdown, 1 - wealth / peak)
    require(abs(drawdown - F(record["maxDrawdown"])) <= F("0.000000005"), "DRAWDOWN_MISMATCH")
    for k in next(iter(legs.values())):
        require(sum(row[k] for row in legs.values()) == F(record[k]), "CASH_ATTRIBUTION_MISMATCH")
    require(
        F(record["netUSDT"]) - F(record["feesUSDT"]) - F(record["slippageUSDT"])
        == F(record["stressedNetUSDT"]),
        "STRESS_MISMATCH",
    )
    top = max(sorted(legs), key=lambda s: legs[s]["netUSDT"])
    net = F(record["netUSDT"])
    contribution = legs[top]["netUSDT"]
    return dict(
        largestContributor=top,
        largestShareOfNet=decimal(contribution / net) if net > 0 else None,
        excludingLargestNetUSDT=decimal(net - contribution),
        maxDrawdown=decimal(drawdown),
        symbols={
            s: {k: v if k == "trades" else decimal(v) for k, v in row.items()}
            for s, row in legs.items()
        },
    )
