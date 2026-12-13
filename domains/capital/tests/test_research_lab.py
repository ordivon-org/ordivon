"""State-space and cashflow checks. All passing investment examples here are synthetic."""

import copy
import os
from decimal import Decimal as D

import psycopg
import pytest

from ordivon_capital.applications import research_lab as lab
from ordivon_capital.research import perp_experiment as e

CUT = 20500 * e.DAY
REV = "a" * 40


def fixture(start, days):
    def series():
        result = []
        for i in range(days * 24):
            ts = start + i * e.HOUR_MS
            n = (ts - CUT) // e.HOUR_MS
            op = D("50") - D(n) / 100
            funding = [ts + 1, "0", str(op)] if i % 8 == 0 else None
            result.append([ts, str(op), str(op - D(".01")), funding])
        return result

    return {s: series() for s in e.UNIVERSE}


def test_transition_graph_is_total_on_nonterminals_and_live_has_no_shortcut():
    reached = {e.Phase.PROPOSED}
    paths = [(e.Phase.PROPOSED,)]
    while paths:
        path = paths.pop()
        node = path[-1]
        if node == e.Phase.LIVE_ELIGIBLE:
            assert path == tuple(
                e.Phase(k)
                for k in [
                    "PROPOSED",
                    "FROZEN",
                    "VALIDATED",
                    "OOS_PASSED",
                    "PAPER",
                    "LIVE_REVIEW",
                    "LIVE_ELIGIBLE",
                ]
            )
        if node not in e.EDGES:
            assert node in [e.Phase.ELIMINATED, e.Phase.LIVE_ELIGIBLE]
            continue
        for child in e.EDGES[node][1]:
            reached.add(child)
            if child in path:
                assert node == child == e.Phase.PAPER
            else:
                paths.append((*path, child))
    assert reached == set(e.Phase)
    assert set(a for a, _ in e.EDGES.values()) == set(e.Action)


def test_decisions_are_prefix_causal_and_fit_does_not_see_validation():
    panel = fixture(CUT, 60)
    changed = copy.deepcopy(panel)
    for rows in changed.values():
        for r in rows[720:]:
            r[1] = r[2] = "9000"
    fit = e.fit(e.Hypothesis.RIDGE, panel)
    assert fit == e.fit(e.Hypothesis.RIDGE, changed)
    symbol = e.UNIVERSE[0]
    for strategy in e.Hypothesis:

        def path(p):
            return e.targets(strategy, p[symbol], fit[symbol], D("0.0004"))

        assert path(panel)[:720] == path(changed)[:720]


@pytest.mark.parametrize("issue", ["missing", "duplicates", "funding", "bad_price", "incomplete"])
def test_no_gaps_or_silent_funding_imputation(issue):
    p = fixture(CUT, 1)
    rows = p[e.UNIVERSE[0]]
    if issue == "missing":
        rows.pop()
    elif issue == "duplicates":
        rows[1] = rows[0]
    elif issue == "funding":
        rows[8][3] = None
    elif issue == "incomplete":
        p.pop(e.UNIVERSE[1])
    else:
        rows[-1][2] = "NaN"
    with pytest.raises(ValueError):
        e.validate_panel(p, CUT, 1)


def test_costs_and_funding_use_carried_position_only():
    p = fixture(CUT, 1)
    for rows in p.values():
        for r in rows:
            r[1] = r[2] = "100"
            if r[3]:
                r[3][1:] = ["0.001", "100"]
    cfg = {s: dict(lot="0.01", taker_fee="0.0004", clip_lots=1) for s in p}
    m = e.score(p, cfg, "HOLD", {}, 8, 24)
    assert D(m["grossUSDT"]) == 0 and m["trades"] == 6
    assert D(m["feesUSDT"]) == D(".0048") and D(m["slippageUSDT"]) == D(".0024")
    assert D(m["fundingUSDT"]) == D("-.006")
    assert D(m["netUSDT"]) == D("-.0132")
    assert D(m["stressedNetUSDT"]) == D("-.0204")


@pytest.mark.skipif(not os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PostgreSQL")
@pytest.mark.parametrize("win", [False, True])
def test_pg_restart_idempotent_receipts_and_forward_only_promotion(monkeypatch, win):
    dsn = os.environ["ORDIVON_CAPITAL_PG_TEST_DSN"]
    at = CUT + 1000
    monkeypatch.setattr(lab, "now_ms", lambda: at)
    monkeypatch.setattr(lab, "capture", fixture)
    with psycopg.connect(dsn) as db:
        db.execute(lab.DDL)

    def call(op, **params):
        with psycopg.connect(dsn) as db:
            return lab.execute(db, op, params, REV, lambda: dict(blockers=blocks, revision=REV))

    blocks = ["NO_AVAILABLE_BUDGET"]
    family = e.Hypothesis.CURRENT if win else e.Hypothesis.REVERT
    head = call("propose", hypothesis=family)
    assert call("propose", hypothesis=family) == head
    eid = head["experiment"]

    def step(action, proof=None):
        return call("advance", experiment=eid, action=action, expected=proof or head["receipt"])

    assert step("REVIEW_LIVE")["reasons"] == ["ILLEGAL_ACTION"]
    assert step("FREEZE", "0" * 64)["reasons"] == ["STALE_RECEIPT"]
    prev = head["receipt"]
    head = step("FREEZE")
    assert head == step("FREEZE", prev) == call("status", experiment=eid)
    assert head["paperStartMs"] == CUT + e.DAY
    head = step("VALIDATE")
    assert "historicalOOS" not in head
    head = step("TEST")
    assert call("replay", experiment=eid)["matched"]
    assert not head["financialWrites"]
    if not win:
        assert head["phase"] == "ELIMINATED" and not head["nextAction"]
        assert step("ADMIT_PAPER")["phase"] == "ELIMINATED"
        return
    assert head["phase"] == "OOS_PASSED"
    head = step("ADMIT_PAPER")
    assert head["phase"] == "PAPER"
    wait = step("OBSERVE_PAPER")
    assert wait["receipt"] == head["receipt"] and wait["reasons"] == ["WAIT_FOR_CLOSED_UTC_DAY"]
    import runpy
    from pathlib import Path

    sweep = runpy.run_path(str(Path(__file__).parents[1] / "tools/finance_forward_paper.py"))[
        "sweep"
    ]

    def tick():
        with psycopg.connect(dsn, autocommit=True) as db:
            return [r for r in sweep(db, REV) if r["experiment"] == eid]

    assert tick()[0]["receipt"] == head["receipt"]
    at = CUT + 3 * e.DAY
    assert tick()[0]["paperDays"] == 2
    head = step("OBSERVE_PAPER")
    assert head["paperDays"] == 2 and head["phase"] == "PAPER"
    at = CUT + 15 * e.DAY
    head = step("OBSERVE_PAPER")
    assert head["paperDays"] == 14 and head["phase"] == "LIVE_REVIEW"
    assert tick() == []
    assert step("REVIEW_LIVE")["reasons"] == blocks
    blocks = []
    head = step("REVIEW_LIVE")
    assert head["phase"] == "LIVE_ELIGIBLE" and not head["financialWrites"]
    assert call("replay", experiment=eid)["matched"]
    with psycopg.connect(dsn) as db:
        db.execute(
            "UPDATE public.research_events SET body=body-'data' WHERE experiment=%s AND seq=2",
            (eid,),
        )
    with pytest.raises(ValueError, match="CORRUPT_CHAIN"):
        call("status", experiment=eid)
