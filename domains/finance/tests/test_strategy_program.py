from decimal import localcontext
from itertools import product

import pytest

from ordivon_capital.research import strategy_program as language

HOUR = 3_600_000
UP = dict(op="ABOVE", hours=1)
DOWN = dict(op="BELOW", hours=1)
BASE = dict(version=1, rebalanceHours=1, long=[UP], short=[DOWN], conflict="FLAT", neutral="FLAT")


def rows(*closes):
    return [[i * HOUR, "1", str(price), None] for i, price in enumerate(closes)]


@pytest.mark.parametrize("key", BASE)
def test_no_implicit_default(key):
    with pytest.raises(ValueError):
        language.normalize({k: v for k, v in BASE.items() if k != key})


@pytest.mark.parametrize(
    "change",
    [
        {"version": True},
        {"version": 1.0},
        {"version": 2},
        {"version": "1"},
        {"live": False},
        {"conflict": "LONG"},
        {"neutral": "LONG"},
        {"rebalanceHours": True},
        {"rebalanceHours": 0},
        {"rebalanceHours": 25},
        {"rebalanceHours": 1.0},
        {"rebalanceHours": "1"},
        {"short": None},
        {"long": (UP,)},
        {"long": []},
        {"long": [UP] + [{"op": "NOT"}] * 32},
        {"long": [UP, DOWN]},
        {"long": [{"op": "NOT"}]},
        {"long": [UP, {"op": "AND"}]},
        {"long": [{"op": "OR"}, UP, DOWN]},
        {"long": [UP | {"hours": 0}]},
        {"long": [UP | {"hours": -1}]},
        {"long": [UP | {"hours": 169}]},
        {"long": [UP | {"hours": True}]},
        {"long": [UP | {"hours": 1.5}]},
        {"long": [UP | {"lag": -1}]},
        {"long": [UP | {"sigma": 1}]},
        {"long": [UP, {"op": "NOT", "hours": 1}]},
        {"long": [{"op": "Z_ABOVE", "hours": 2}]},
        {"long": [{"op": "Z_BELOW", "hours": 1, "sigma": 1}]},
        {"long": [{"op": "Z_BELOW", "hours": 2, "sigma": 0}]},
        {"long": [{"op": "Z_BELOW", "hours": 2, "sigma": False}]},
        {"long": [{"op": "Z_BELOW", "hours": 2, "sigma": float("nan")}]},
        {"long": [{"op": "EVAL", "expr": "1+2"}]},
        {"long": [{"op": []}]},
        {"long": [None]},
        {"long": [{}]},
    ],
)
def test_invalid_program_fails_before_reading_bars(change):
    with pytest.raises(ValueError, match="^[A-Z_]+$"):
        language.targets(BASE | change, [])


def test_normal_form_is_detached_and_idempotent():
    p = BASE | dict(rebalanceHours=24, long=[UP | {"hours": 168}] + [{"op": "NOT"}] * 31)
    result = language.normalize(p)
    assert language.normalize(result) == result == p
    p["long"][0]["hours"] = 0
    assert language.warmup(result) == 168
    assert language.targets(result, rows(*range(1, 193))) == [0] * 192


@pytest.mark.parametrize(
    "bad", ["NaN", "sNaN", "Infinity", "-Infinity", "0", "-2", "", "not-a-price", True, 1.5]
)
def test_invalid_close_rejected_even_during_warmup(bad):
    with pytest.raises(ValueError):
        language.targets(BASE, [[0, "1", bad, None]])


def test_gap_or_future_shift_fails_closed():
    for bad in (0, HOUR + 1, -HOUR, 2 * HOUR, float(HOUR)):
        sample = rows(2, 3)
        sample[1][0] = bad
        with pytest.raises(ValueError):
            language.targets(BASE, sample)


def test_common_warmup_then_grid_then_hold():
    p = BASE | dict(rebalanceHours=3, long=[UP | {"hours": 3}], neutral="HOLD")
    tape = rows(5, 4, 3, 5, 1, 6, 1, 1, 1, 1, 2, 1)
    assert language.targets(p, tape) == [0] * 5 + [1] * 6 + [-1]


def test_boolean_stack_and_strict_breakout():
    p = BASE | dict(
        long=[{"op": "BREAK_HIGH", "hours": 2}, DOWN, {"op": "NOT"}, {"op": "AND"}],
        short=[{"op": "BREAK_LOW", "hours": 2}, DOWN, {"op": "OR"}],
    )
    assert language.targets(p, rows(2, 1, 2, 3, 2, 1, 1)) == [0, 0, 0, 1, -1, -1, 0]


@pytest.mark.parametrize(
    "neutral,previous,due,long,short",
    list(product(("FLAT", "HOLD"), (-1, 0, 1), (False, True), (False, True), (False, True))),
)
def test_signed_transition_relation(neutral, previous, due, long, short):
    def branch(side, enabled):
        # Unchanged final close sets the requested Boolean without changing the prior comparison.
        return [side, UP, DOWN, dict(op="OR"), dict(op="NOT"), dict(op="OR")] if enabled else [side]

    p = BASE | dict(
        long=branch(UP, long), short=branch(DOWN, short), neutral=neutral, rebalanceHours=2
    )
    if previous:
        prices = [10, 10 + previous]
        prices.extend([20, 20] if due else [10 + previous])
    else:
        prices = [20, 20] if due else [20, 20, 20]
        if not due:
            p["rebalanceHours"] = 4
    result = language.targets(p, rows(*prices))
    expected = (
        {
            (True, True): 0,
            (True, False): 1,
            (False, True): -1,
            (False, False): previous if neutral == "HOLD" else 0,
        }[long, short]
        if due
        else previous
    )
    assert result[-1] == expected
    if len(result) > 1:
        assert result[-2] == previous


def test_population_z_includes_current_strict_equality_and_no_roundoff():
    p = BASE | dict(
        long=[dict(op="Z_BELOW", hours=5, sigma=2)],
        short=[dict(op="Z_ABOVE", hours=5, sigma=2)],
    )
    assert language.warmup(p) == 4
    assert language.targets(p, rows(1, 1, 1, 1, 9, 1)) == [0] * 6
    q = p | dict(
        long=[dict(op="Z_BELOW", hours=6, sigma=2)], short=[dict(op="Z_ABOVE", hours=6, sigma=2)]
    )
    with localcontext(prec=5):
        assert language.targets(q, rows(*(["1.0000000000001"] * 5), "1.0000000000000")) == [
            0
        ] * 5 + [1]
        assert language.targets(q, rows(*(["1.0000000000001"] * 5), "1.0000000000002")) == [
            0
        ] * 5 + [-1]


def test_prefix_invariance_when_every_later_bar_changes():
    p = BASE | dict(
        long=[UP, {"op": "Z_ABOVE", "hours": 4, "sigma": 1}, {"op": "OR"}],
        short=[DOWN, {"op": "BREAK_LOW", "hours": 3}, {"op": "OR"}],
        neutral="HOLD",
        rebalanceHours=3,
    )
    data = rows(*[2 + (i * i) % 19 for i in range(60)])
    result = language.targets(p, data)
    assert {0, 1, -1} == set(result)
    for n in range(len(data) + 1):
        changed = data[:n] + [[t, "1", "900000", None] for t, *_ in data[n:]]
        assert result[:n] == language.targets(p, data[:n]) == language.targets(p, changed)[:n]


def test_short_history_dispatches_the_program_instead_of_the_legacy_warmup():
    from decimal import Decimal

    from ordivon_capital.research.perp_experiment import targets

    history = rows(1, 2, 1)
    assert targets(BASE, history, {}, Decimal(0)) == [0, 1, -1]
    with pytest.raises(ValueError, match="PROGRAM_STACK_UNDERFLOW"):
        targets(BASE | {"long": [{"op": "NOT"}]}, history, {}, Decimal(0))
