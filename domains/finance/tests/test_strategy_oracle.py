import ast
import copy
import math
import sys
from decimal import Decimal as D
from pathlib import Path

import pytest
from test_research_lab import CUT, REV, fixture

from ordivon_capital.applications import research_lab as lab
from ordivon_capital.research import perp_experiment as primary


def oracle():
    from ordivon_capital.research import strategy_oracle

    return strategy_oracle


@pytest.fixture(scope="module")
def setup():
    spec = lab.proposal("BREAKOUT_72H", CUT, REV)
    panel = fixture(CUT - 60 * primary.DAY, 65)
    for j, rows in enumerate(panel.values()):
        for i, bar in enumerate(rows):
            signal = 75 + 20 * math.cos(i * 0.028 + j) + 3 * math.sin(i / 4)
            bar[1] = f"{signal:.6f}"
            bar[2] = f"{signal + (6 if i % 102 == 5 else -0.7):.6f}"
            if bar[3]:
                bar[3][1:] = ["0.0000837" if i % 16 else "-0.000103", bar[1]]
    return spec, panel


def run(setup, family, window=(44, 60), model=None):
    spec, panel = setup
    evaluation = primary.evaluate(panel, spec["contract"]["configs"], family, model or {}, *window)
    return spec | dict(hypothesis=family), panel, evaluation, model or {}


@pytest.mark.parametrize("family", ["HOLD", "BREAKOUT_72H", "REVERSAL_24H", "DIRECTIONAL_V2"])
@pytest.mark.parametrize("window", [(30, 44), (44, 60), (61, 65)])
def test_exact_ledger_for_three_paths_and_windows(setup, family, window):
    args = run(setup, family, window)
    proof = oracle().verify(*args)
    assert proof["scope"] == "FULL" and proof["matched"] is True
    assert len(proof["digest"]) == 64
    assert args[2]["candidate"]["trades"] > 0
    assert D(args[2]["candidate"]["fundingUSDT"])


def test_ridge_frozen_weights_only(setup):
    _, panel = setup
    model = primary.fit("RIDGE_6H", panel)
    args = run(setup, "RIDGE_6H", model=model)
    proof = oracle().verify(*args)
    assert proof["scope"] == "FROZEN_MODEL" and proof["matched"]
    assert args[2]["candidate"]["trades"]
    bad = copy.deepcopy(model)
    for m in bad.values():
        m["bias"] = 50
    with pytest.raises(ValueError, match="INDEPENDENT_"):
        oracle().verify(*args[:3], bad)


def test_program_stack_neutral_hold_and_lookback(setup):
    spec, panel, metrics, _ = run(setup, "HOLD")
    program = dict(
        version=1,
        rebalanceHours=6,
        neutral="HOLD",
        conflict="FLAT",
        long=[
            {"op": "BREAK_HIGH", "hours": 24},
            {"op": "BREAK_HIGH", "hours": 24},
            {"op": "NOT"},
            {"op": "OR"},
        ],
        short=[
            {"op": "Z_BELOW", "hours": 24, "sigma": 2},
            {"op": "Z_ABOVE", "hours": 24, "sigma": 2},
            {"op": "AND"},
        ],
    )
    candidate = spec | dict(hypothesis="PROGRAM_V1", program=program)
    assert oracle().verify(candidate, panel, metrics, {})["matched"]
    program["short"] = program["long"]
    with pytest.raises(ValueError, match="INDEPENDENT_"):
        oracle().verify(candidate, panel, metrics, {})


@pytest.mark.parametrize(
    "field",
    [
        "tradeDigest",
        "netUSDT",
        "grossUSDT",
        "feesUSDT",
        "slippageUSDT",
        "fundingUSDT",
        "turnoverUSDT",
        "trades",
        "maxDrawdown",
        "stressedNetUSDT",
    ],
)
def test_mutations_rejected_in_all_paths(setup, field):
    spec, panel, metrics, model = run(setup, "REVERSAL_24H")
    for role in ("hold", "candidate", "directional"):
        mutated = copy.deepcopy(metrics)
        old = mutated[role][field]
        mutated[role][field] = (
            "0" * 64
            if field == "tradeDigest"
            else old + 1
            if field == "trades"
            else str(D(old) + D(".00000000000000000001"))
        )
        with pytest.raises(ValueError, match="INDEPENDENT_"):
            oracle().verify(spec, panel, mutated, model)


def test_balanced_deception_and_timestamp_gap(setup):
    spec, panel, metrics, model = run(setup, "DIRECTIONAL_V2")
    fake = copy.deepcopy(metrics)
    for field in ("feesUSDT", "grossUSDT"):
        fake["candidate"][field] = str(D(fake["candidate"][field]) + 1)
    with pytest.raises(ValueError, match="INDEPENDENT_"):
        oracle().verify(spec, panel, fake, model)
    gap = copy.deepcopy(panel)
    next(iter(gap.values()))[719][0] += 1
    with pytest.raises(ValueError, match="INDEPENDENT_"):
        oracle().verify(spec, gap, metrics, model)


def test_cannot_shift_window_or_read_held_out_suffix(setup):
    spec, panel, metrics, model = run(setup, "BREAKOUT_72H", (30, 44))
    before = oracle().verify(spec, panel, metrics, model)
    hidden = {s: rows[: 44 * 24] + [None] * 24 for s, rows in panel.items()}
    assert before == oracle().verify(spec, hidden, metrics, model)
    with pytest.raises(ValueError, match="INDEPENDENT_"):
        oracle().verify(spec, panel, dict(metrics, startMs=metrics["startMs"] + primary.DAY), model)


def test_no_shared_engine_even_with_caller_monkeypatch(setup, monkeypatch):
    args = run(setup, "REVERSAL_24H")
    for name in ("targets", "score", "evaluate", "fit", "features", "validate_panel", "digest"):
        monkeypatch.setattr(primary, name, None)
    mod = oracle()
    assert mod.verify(*args)["matched"]
    tree = ast.parse(Path(mod.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module.split(".")[0] in sys.stdlib_module_names
        if isinstance(node, ast.Import):
            assert all(n.name.split(".")[0] in sys.stdlib_module_names for n in node.names)


@pytest.mark.parametrize("step,neutral", [(1, "FLAT"), (6, "HOLD"), (24, "HOLD")])
def test_compiled_program_is_independently_replayable(setup, step, neutral):
    spec, panel = setup

    def leg(name, trigger, relative):
        return [
            dict(op=name, hours=168),
            dict(op=trigger, hours=24, sigma=2),
            dict(op="NOT"),
            dict(op="AND"),
            dict(op=relative, hours=72),
            dict(op="OR"),
        ]

    program = dict(
        version=1,
        rebalanceHours=step,
        conflict="FLAT",
        neutral=neutral,
        long=leg("ABOVE", "Z_ABOVE", "BREAK_HIGH"),
        short=leg("BELOW", "Z_BELOW", "BREAK_LOW"),
    )
    evaluation = primary.evaluate(panel, spec["contract"]["configs"], program, {}, 44, 60)
    assert evaluation["candidate"]["trades"] > 0
    bound = spec | dict(hypothesis="PROGRAM_V1", program=program)
    proof = oracle().verify(bound, panel, evaluation, {})
    assert proof["matched"] and proof["scope"] == "FULL"
    swapped = program | dict(long=program["short"], short=program["long"])
    with pytest.raises(ValueError, match="INDEPENDENT_"):
        oracle().verify(bound | dict(program=swapped), panel, evaluation, {})


def test_exact_z_strict_boundary_and_trigger_epsilon():
    from ordivon_capital.research.strategy_program import targets

    # For h=6 and sigma=1 the final sample 2 is exactly one sigma above the mean 1.5.
    program = dict(
        version=1,
        rebalanceHours=1,
        neutral="FLAT",
        conflict="FLAT",
        long=[dict(op="Z_ABOVE", hours=6, sigma=1)],
        short=[dict(op="Z_BELOW", hours=6, sigma=1)],
    )
    for edge, last in (("2", 0), ("2." + "0" * 85 + "1", 1)):
        prices = ["1", "2", "1", "2", "1", edge]
        rows = [[i * 3600000, p, p, None] for i, p in enumerate(prices)]
        actual = targets(program, rows)
        assert actual[-1] == last
        assert list(oracle()._program(program, list(map(D, prices)))) == actual


def test_latest_closed_targets_include_unfilled_last_signal(setup):
    spec, panel = setup
    program = dict(
        version=1,
        rebalanceHours=1,
        neutral="FLAT",
        conflict="FLAT",
        long=[dict(op="ABOVE", hours=1)],
        short=[dict(op="BELOW", hours=1)],
    )
    spec = spec | dict(hypothesis="PROGRAM_V1", program=program)
    high = copy.deepcopy(panel)
    low = copy.deepcopy(panel)
    for s in panel:
        high[s][-1][2] = "999"
        low[s][-1][2] = "1"
    assert oracle().latest_signals(spec, high, {}) == {s: 1 for s in high}
    assert oracle().latest_signals(spec, low, {}) == {s: -1 for s in low}
    for s in panel:
        long_path = primary.targets(program, high[s], {}, D("0.0004"))
        short_path = primary.targets(program, low[s], {}, D("0.0004"))
        assert long_path[:-1] == short_path[:-1] and (long_path[-1], short_path[-1]) == (1, -1)
    with pytest.raises(ValueError, match="INDEPENDENT_"):
        oracle().latest_signals(spec, {s: rows[:-1] for s, rows in high.items()}, {})
    with pytest.raises(ValueError, match="INDEPENDENT_"):
        oracle().latest_signals(spec, {s: rows[: 61 * 24] for s, rows in high.items()}, {})
