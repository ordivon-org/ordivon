"""Boundary witnesses from frozen signed signals to independently simulated public IOC."""

from copy import deepcopy
from decimal import Decimal as D
from itertools import product

import pytest
from test_execution_realism import MS, RULES, SYM, frame, sim
from test_research_lab import CUT, REV, fixture

from ordivon_capital.applications import research_lab as lab
from ordivon_capital.research import perp_experiment as market
from ordivon_capital.research.ioc_journal import execution_ledger
from ordivon_capital.research.opportunity_execution import plan

H = market.HOUR_MS
F = CUT + 2 * market.DAY
START = F + H
END = START + H
CONFIG = {
    "symbol": SYM,
    "entry_ms": START,
    "exit_ms": START + 300,
    "entry_limit": "499",
    "exit_limit": "502",
    "latency_ms": 70,
    "max_gap_ms": 2000,
    "planned_risk_usdt": "0.05",
    "depth_fraction": "1",
}


@pytest.fixture(scope="module")
def frozen():
    spec = lab.proposal(market.Hypothesis.CURRENT, CUT + 1, REV)
    panel = fixture(CUT - market.HISTORY * market.DAY, market.HISTORY + 2)
    return dict(
        spec=spec,
        experiment=market.digest(spec),
        receipt="a" * 64,
        panel=panel,
        model={},
        config=CONFIG,
        now_ms=F,
    )


def derive(case, **kwargs):
    from ordivon_capital.research.signal_execution import derive as project

    result = project(**(case | kwargs))
    assert len(result["binding"]) == 64 and int(result["binding"], 16)
    assert (result["state"] == "BLOCKED") == (result["reason"] is not None)
    assert (result["plan"] is None) == (result["state"] == "BLOCKED")
    return result


@pytest.mark.parametrize("side", ["SHORT", "LONG"])
def test_research_to_quantity_to_visible_book_to_cash(frozen, side):
    from ordivon_capital.research.signal_execution import signals

    case = deepcopy(frozen)
    config = case["config"]
    sign = 1 if side == "LONG" else -1
    if sign == 1:
        for rows in case["panel"].values():
            for r in rows:
                r[1], r[2] = str(100 - D(r[1])), str(100 - D(r[2]))
                if r[3]:
                    r[3][2] = r[1]
        config["entry_limit"], config["exit_limit"] = "502", "499"
    expected = signals(case["spec"], case["panel"], case["model"])
    assert expected == dict.fromkeys(market.UNIVERSE, sign)
    decision = derive(case)
    assert (
        decision["state"] == "READY"
        and decision["signal"] == sign
        and decision["signalCloseMs"] == F - 1
    )
    assert decision["plan"] == plan(
        **config, experiment=case["experiment"], side=side, quantity="0.04"
    )
    assert derive(case, config=config | dict(symbol="UVXYUSDT"))["plan"]["quantity"] == "1"

    terms = dict(decision["plan"])
    terms.pop("experiment")
    levels = [
        frame(i, str(500 + i // 300), event_ms=START + i - 1, received_ns=(START + i) * MS)
        for i in range(0, 401, 100)
    ]
    evidence = sim(
        levels,
        leg=terms.pop("side"),
        decision_ns=terms.pop("entry_ms") * MS,
        exit_ns=terms.pop("exit_ms") * MS,
        **terms,
    )
    assert evidence["state"] == "CLOSED"
    assert not evidence["financialWrites"] and not evidence["fundingIncluded"]
    expectedGross = D("0.0392") if sign == 1 else D("-0.0408")
    assert D(evidence["grossUSDT"]) == expectedGross
    assert D(evidence["feesUSDT"]) == D("0.04") * D("1000.98") * D("0.0004")
    row = dict(opportunity="b" * 64, receipt="c" * 64, state="CLOSED", evidence=evidence)
    ledger = execution_ledger([row])
    assert D(ledger["realizedNetUSDT"]) == expectedGross - D(evidence["feesUSDT"])
    assert ledger["fillCount"] == 2 and ledger["unresolvedCount"] == 0
    incompatible = deepcopy(RULES)
    incompatible["filters"][3]["notional"] = "21"
    blocked = sim(
        levels,
        leg=side,
        decision_ns=START * MS,
        exit_ns=(START + 300) * MS,
        rules=incompatible,
        **terms,
    )
    assert blocked["state"] == "REJECTED" and blocked["entry"] is None


def test_window_refinement_at_closed_arrival_and_expiry_boundaries(frozen):
    for now, entry, exit_ms in product(
        (F - 1, F, START - 1, START, END),
        (START - 1, START, START + 1),
        (START + 70, START + 71, END - 2071, END - 2070),
    ):
        timing = CONFIG | dict(entry_ms=entry, exit_ms=exit_ms)
        should_run = (
            F <= now < entry and START <= entry and entry + 70 < exit_ms and exit_ms + 2070 < END
        )
        assert (derive(frozen, config=timing, now_ms=now)["state"] == "READY") == should_run


def test_aligned_forward_only_and_content_bound(frozen):
    d = derive(frozen)
    assert d == derive(frozen, now_ms=START - 1)
    panel = deepcopy(frozen["panel"])
    panel["UVXYUSDT"][10][1] = "100"
    changed = [
        derive(frozen, panel=panel),
        derive(frozen, receipt="0" * 64),
        derive(frozen, config=CONFIG | {"latency_ms": 69}),
    ]
    assert all(r["state"] == "READY" for r in changed)
    assert len({row["binding"] for row in [d, *changed]}) == 4
    panel["UVXYUSDT"][-1][0] += H
    assert derive(frozen, panel=panel)["state"] == "BLOCKED"
    hist = {s: rs[: market.HISTORY * 24] for s, rs in frozen["panel"].items()}
    early = CONFIG | dict(entry_ms=CUT + H, exit_ms=CUT + H + 300)
    assert derive(frozen, panel=hist, now_ms=CUT, config=early)["state"] == "BLOCKED"
    assert derive(frozen, experiment="0" * 64)["state"] == "BLOCKED"
    assert derive(frozen, receipt="bad")["state"] == "BLOCKED"
    spec = deepcopy(frozen["spec"])
    spec["contract"]["configs"][SYM]["clip_lots"] *= 10
    assert derive(frozen, spec=spec, experiment=market.digest(spec))["state"] == "BLOCKED"


def test_flat_signal_cannot_manufacture_opening_order(frozen):
    spec = lab.proposal(market.Hypothesis.REVERT, CUT, REV)
    r = derive(frozen, spec=spec, experiment=market.digest(spec))
    assert (r["state"], r["reason"], r["signal"]) == ("BLOCKED", "FLAT_SIGNAL", 0)


@pytest.mark.parametrize(
    "override",
    [
        {"side": "LONG"},
        {"quantity": "100"},
        {"experiment": "f" * 64},
        {"symbol": "BADUSDT"},
        {"entry_limit": "0"},
        {"exit_limit": "NaN"},
        {"latency_ms": True},
        {"max_gap_ms": -1},
        {"planned_risk_usdt": "0"},
        {"depth_fraction": "1.0001"},
        {"entry_ms": float(START)},
        {"depth_fraction": 1},
        {"symbol": []},
    ],
)
def test_reject_cross_authority_and_noncanonical_inputs(frozen, override):
    assert derive(frozen, config=CONFIG | override)["state"] == "BLOCKED"


def test_no_implicit_execution_defaults(frozen):
    for key in CONFIG:
        assert (
            derive(frozen, config={k: v for k, v in CONFIG.items() if k != key})["state"]
            == "BLOCKED"
        )


def test_program_projection_and_stale_binding(frozen):
    program = dict(
        version=1,
        rebalanceHours=6,
        conflict="FLAT",
        neutral="FLAT",
        long=[dict(op="ABOVE", hours=24)],
        short=[dict(op="BELOW", hours=24)],
    )
    spec = lab.proposal(market.Hypothesis.PROGRAM, CUT, REV, program=program)
    terms = frozen | dict(spec=spec, experiment=market.digest(spec))
    projected = derive(terms)
    assert projected["state"] == "READY" and projected["plan"]["side"] == "SHORT"
    expired = derive(terms, now_ms=END)
    assert expired["state"] == "BLOCKED" and expired["reason"] == "SIGNAL_WINDOW_EXPIRED"
    assert expired["binding"] == projected["binding"]
    bad = deepcopy(spec)
    bad["program"]["short"][0]["hours"] = 12
    assert derive(terms, spec=bad, experiment=market.digest(bad))["reason"] == "PROGRAM_MISMATCH"
    assert derive(terms, model={"unexpected": {}})["reason"] == "INVALID_SIGNAL_MODEL"


def test_invalid_primitive_types_cannot_change_frozen_semantics(frozen):
    from ordivon_capital.research.signal_execution import Config

    panel = deepcopy(frozen["panel"])
    panel["SPYUSDT"][-1][2] = float(panel["SPYUSDT"][-1][2])
    assert derive(frozen, panel=panel)["state"] == "BLOCKED"
    assert Config.__required_keys__ == CONFIG.keys()
    assert Config.__pydantic_config__["extra"] == "forbid"
    assert Config.__pydantic_config__["strict"] is True


def test_hourly_window_is_half_open_from_close_ms():
    from ordivon_capital.research.signal_execution import window

    assert window(F - 1) == (START, END)
    for invalid in (True, -1, float(F - 1), F - 2, F, F + 1):
        with pytest.raises(ValueError, match="INVALID_SIGNAL_CLOSE"):
            window(invalid)
