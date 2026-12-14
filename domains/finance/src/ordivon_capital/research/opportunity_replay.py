"""Derive opportunities from the frozen candidate only when its trade digest agrees."""

from decimal import Decimal as D
from decimal import localcontext

from ordivon_capital.research.opportunity import Trip, components, total
from ordivon_capital.research.perp_experiment import (
    CAPITAL,
    HOUR_MS,
    UNIVERSE,
    Hypothesis,
    digest,
    targets,
)
from ordivon_capital.research.reversal_audit import audit_reversal
from ordivon_capital.trading.usdm_protocol import require

NS = 1000000


def reconstruct(spec: dict, panel: dict, record: dict, model: dict, source: str) -> list[dict]:
    with localcontext(prec=70):
        groups = _replay(spec, panel, record, model, source)
        if spec["hypothesis"] == Hypothesis.REVERT:
            independent = audit_reversal(spec, panel, record)["symbols"]
            for s in UNIVERSE:
                amounts = total([t for g in groups for t in g["trades"] if t["symbol"] == s])
                require(
                    all(D(v) == D(independent[s][k]) for k, v in amounts.items()), "LEG_MISMATCH"
                )
        return groups


def _replay(spec, panel, record, model, source):
    contract = spec["contract"]
    ref = record["candidate"]
    names = sorted(panel)
    require(names == UNIVERSE == sorted(contract["configs"]), "UNIVERSE_MISMATCH")
    times = [row[0] for row in panel[names[0]]]
    require(all([row[0] for row in panel[s]] == times for s in names), "BAR_ALIGNMENT")
    first = times.index(record["startMs"])
    end = record["endMs"] + 1
    last = times.index(end - HOUR_MS)
    require(
        first > 168
        and first <= last
        and all(t == times[0] + i * HOUR_MS for i, t in enumerate(times)),
        "GAP_OR_WARMUP",
    )
    slip = D(contract["slippage"])
    paths = {}
    for s in names:
        cfg = contract["configs"][s]
        rate = D(cfg["taker_fee"])
        size = D(cfg["lot"]) * cfg["clip_lots"] * 2
        paths[s] = (
            rate,
            size,
            targets(
                spec.get("program", spec["hypothesis"]), panel[s][: last + 1], model.get(s), rate
            ),
        )
    active = {}
    orders = []
    closed = []
    cash = peak = CAPITAL
    dd = D(0)

    def finish(symbol, t, price, reason, rate):
        start, qty, entry, carry = active.pop(symbol)
        value = (entry + price) * abs(qty)
        closed.append(
            Trip(
                digest([source, symbol, start]),
                symbol,
                start * NS,
                t * NS,
                qty,
                entry * abs(qty),
                price * abs(qty),
                value * rate,
                value * slip,
                carry,
                reason,
            )
        )

    for i in range(first, last + 1):
        for s in names:
            t, op, mark, funding = panel[s][i]
            op, mark = D(op), D(mark)
            rate, size, path = paths[s]
            old = active[s][1] if s in active else D(0)
            if funding and old:
                payment = -old * D(funding[1]) * D(funding[2])
                active[s][3] += payment
                cash += payment
            new = size * path[i - 2]
            if new != old:
                if old:
                    finish(s, t, op, "REVERSE" if new else "FLAT", rate)
                if new:
                    active[s] = [t, new, op, D(0)]
            if i == last and new:
                finish(s, end, mark, "FORCED_EXIT", rate)
            for price, delta in ((op, new - old), (mark, -new if i == last else D(0))):
                if delta:
                    value = abs(delta) * price
                    cash -= delta * price + value * (rate + slip)
                    orders.append(
                        [t, s, str(delta), str(price), str(value * rate), str(value * slip)]
                    )
        equity = cash + sum(x[1] * D(panel[s][i][2]) for s, x in active.items())
        peak = max(peak, equity)
        dd = max(dd, 1 - equity / peak)
    groups = components(closed)
    amounts = total(groups)
    require(not active and D(amounts["netUSDT"]) == cash - CAPITAL, "CASH_MISMATCH")
    require(all(D(v) == D(ref[k]) for k, v in amounts.items()), "FROZEN_ATTRIBUTION_MISMATCH")
    require(
        D(ref["stressedNetUSDT"])
        == cash - CAPITAL - D(amounts["feesUSDT"]) - D(amounts["slippageUSDT"]),
        "STRESS_MISMATCH",
    )
    require(
        len(orders) == ref["trades"] and digest(orders) == ref["tradeDigest"],
        "TRADE_DIGEST_MISMATCH",
    )
    require(dd.quantize(D("0.00000001")) == D(ref["maxDrawdown"]), "DRAWDOWN_MISMATCH")
    return groups
