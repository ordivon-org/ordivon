import random
from decimal import Decimal

import pytest

from ordivon_capital.research.paper_hourly_policy import HOUR_MS, HourlyPaperState


def ts(i):
    return (i + 1) * HOUR_MS - 1


def test_gap_and_restart():
    state = HourlyPaperState()
    for i in range(169):
        state, reason = state.step(ts(i), Decimal(100 + i))
    assert (state.target, reason) == (2, "REBALANCE")
    state, reason = state.step(ts(169), Decimal(200))
    assert (state.target, state.locked, reason) == (0, True, "RISK_EXIT")
    state, reason = state.step(ts(171), Decimal(210))
    assert (state.target, state.locked, reason, len(state.prices)) == (0, True, "GAP_EXIT_INTENT", 1)
    assert HourlyPaperState.restore(state.document()) == state
    same, reason = state.step(ts(171), Decimal(210))
    assert same == state and reason == "DUPLICATE"
    with pytest.raises(ValueError, match="conflicting"):
        state.step(ts(171), Decimal(211))
    with pytest.raises(ValueError, match="out-of-order"):
        state.step(ts(170), Decimal(210))
    for i in range(172, 339):
        state, reason = state.step(ts(i), Decimal(210 + i))
        assert state.target == 0 and reason == "WARMUP"
    assert len(state.prices) == 168
    for i in range(339, 361):
        state, reason = state.step(ts(i), Decimal(210 + i))
        state = HourlyPaperState.restore(state.document())
    assert state.target == 2 and not state.locked


@pytest.mark.parametrize("bad", [Decimal("NaN"), Decimal("Infinity"), Decimal(0), Decimal(-1)])
def test_invalid_prices(bad):
    with pytest.raises(ValueError):
        HourlyPaperState().step(ts(0), bad)


def test_frozen_r5_rule_equivalence():
    rng = random.Random(1337)
    prices = [Decimal(100)]
    for _ in range(2000):
        prices.append(prices[-1] * (1 + Decimal(rng.randrange(-500, 501)) / 10000))
    state = HourlyPaperState()
    target, locked = 0, False
    for i, price in enumerate(prices):
        state, reason = state.step(ts(i), price)
        if i < 168:
            assert reason == "WARMUP"
            continue
        peak = max(prices[i-23:i+1])
        positive = [price > prices[i-24], price > prices[i-168]]
        expected = "HOLD"
        if target > 0 and price <= peak * Decimal(".97"):
            target, locked, expected = 0, True, "RISK_EXIT"
        elif (i-168) % 24 == 0:
            if locked:
                if all(positive) and price >= peak * Decimal(".99"):
                    locked, target, expected = False, 2, "REENTRY"
            else:
                target, expected = sum(positive), "REBALANCE"
        assert (state.target, state.locked, reason) == (target, locked, expected)
        assert HourlyPaperState.restore(state.document()) == state
